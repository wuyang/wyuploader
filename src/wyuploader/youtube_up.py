"""YouTube uploads through the official YouTube Data API v3."""
from __future__ import annotations

import datetime as dt
import json
import random
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .paths import secrets_dir
from .plan import Job
from .state import State

SCOPES = [
    "https://www.googleapis.com/auth/youtube.upload",
    "https://www.googleapis.com/auth/youtube",  # playlists and thumbnails
]
CHUNK = 16 * 1024 * 1024
RETRY_STATUS = {500, 502, 503, 504}


class QuotaExceeded(Exception):
    """The daily YouTube API quota (or upload limit) is used up. Re-run tomorrow."""


def _client_secret() -> Path:
    return secrets_dir() / "client_secret.json"


def _token() -> Path:
    return secrets_dir() / "youtube_token.json"


def login() -> None:
    from google_auth_oauthlib.flow import InstalledAppFlow

    cs = _client_secret()
    if not cs.exists():
        raise SystemExit(
            f"Missing {cs}\nDownload the OAuth client (Desktop app) JSON from Google Cloud "
            "Console and save it there. See README, 'YouTube setup'."
        )
    flow = InstalledAppFlow.from_client_secrets_file(str(cs), SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")
    _token().write_text(creds.to_json(), encoding="utf-8")
    _token().chmod(0o600)
    print(f"YouTube login saved to {_token()}")


def service():
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    if not _token().exists():
        raise SystemExit("Not logged in to YouTube. Run: wyuploader login youtube")
    creds = Credentials.from_authorized_user_file(str(_token()), SCOPES)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            try:
                creds.refresh(Request())
            except Exception as e:  # refresh token revoked or expired
                raise SystemExit(
                    f"YouTube login expired ({e}). Run: wyuploader login youtube\n"
                    "Tip: set your OAuth app to 'In production' so logins stop expiring after 7 days."
                )
            _token().write_text(creds.to_json(), encoding="utf-8")
        else:
            raise SystemExit("YouTube login is invalid. Run: wyuploader login youtube")
    # Use YouTube's live API definition: the copy bundled with the library can be out of
    # date (it still caps thumbnails at 2 MB, while YouTube now accepts 50 MB).
    return build("youtube", "v3", credentials=creds, cache_discovery=False, static_discovery=False)


def _reason(err) -> str:
    try:
        return json.loads(err.content.decode())["error"]["errors"][0]["reason"]
    except Exception:
        return ""


def _raise_if_quota(err) -> None:
    if _reason(err) in {"quotaExceeded", "uploadLimitExceeded", "dailyLimitExceeded"}:
        raise QuotaExceeded(_reason(err))


def build_body(job: Job) -> Dict[str, Any]:
    o = job.options
    snippet: Dict[str, Any] = {
        "title": job.title,
        "description": job.description,
        "tags": job.tags,
        "categoryId": str(o.get("category_id", 22)),
    }
    if o.get("default_language"):
        snippet["defaultLanguage"] = o["default_language"]
    if o.get("default_audio_language"):
        snippet["defaultAudioLanguage"] = o["default_audio_language"]

    status: Dict[str, Any] = {
        "selfDeclaredMadeForKids": bool(o.get("made_for_kids", False)),
        "license": o.get("license", "youtube"),            # or "creativeCommon"
        "embeddable": bool(o.get("embeddable", True)),
        "publicStatsViewable": bool(o.get("public_stats_viewable", True)),
    }
    if "contains_synthetic_media" in o:
        status["containsSyntheticMedia"] = bool(o["contains_synthetic_media"])
    if job.publish_at is not None:
        # Scheduled videos must be uploaded as private; YouTube makes them public at publishAt.
        status["privacyStatus"] = "private"
        status["publishAt"] = job.publish_at.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    else:
        status["privacyStatus"] = o.get("privacy", "public")

    body: Dict[str, Any] = {"snippet": snippet, "status": status}
    if o.get("recording_date"):
        body["recordingDetails"] = {"recordingDate": f"{o['recording_date']}T00:00:00Z"}
    return body


def _playlists(job: Job) -> List[str]:
    p = job.options.get("playlist") or job.options.get("playlists") or []
    return [p] if isinstance(p, str) else [str(x) for x in p]


def describe(job: Job) -> str:
    return json.dumps(
        {"body": build_body(job), "notifySubscribers": job.options.get("notify_subscribers", True),
         "thumbnail": str(job.cover) if job.cover else None, "playlists": _playlists(job)},
        ensure_ascii=False, indent=2,
    )


class YouTube:
    def __init__(self):
        self.yt = service()
        self._playlist_cache: Optional[Dict[str, str]] = None

    # ------------------------------------------------------------ playlists
    def my_playlists(self) -> Dict[str, str]:
        """{title: id} for the signed-in channel."""
        if self._playlist_cache is None:
            out: Dict[str, str] = {}
            token = None
            while True:
                resp = self.yt.playlists().list(
                    part="snippet", mine=True, maxResults=50, pageToken=token).execute()
                for item in resp.get("items", []):
                    out[item["snippet"]["title"]] = item["id"]
                token = resp.get("nextPageToken")
                if not token:
                    break
            self._playlist_cache = out
        return self._playlist_cache

    def resolve_playlist(self, name_or_id: str, create: bool, privacy: str) -> str:
        if name_or_id.startswith("PL") and len(name_or_id) > 20:
            return name_or_id
        lists = self.my_playlists()
        if name_or_id in lists:
            return lists[name_or_id]
        if not create:
            raise RuntimeError(
                f"No playlist named {name_or_id!r}. Create it on YouTube or set "
                "create_playlist_if_missing: true")
        resp = self.yt.playlists().insert(
            part="snippet,status",
            body={"snippet": {"title": name_or_id}, "status": {"privacyStatus": privacy}},
        ).execute()
        lists[name_or_id] = resp["id"]
        print(f"    created playlist {name_or_id!r}")
        return resp["id"]

    # --------------------------------------------------------------- upload
    def _upload_video(self, job: Job) -> str:
        from googleapiclient.errors import HttpError
        from googleapiclient.http import MediaFileUpload

        media = MediaFileUpload(str(job.file), chunksize=CHUNK, resumable=True)
        request = self.yt.videos().insert(
            part="snippet,status" + (",recordingDetails" if job.options.get("recording_date") else ""),
            body=build_body(job),
            media_body=media,
            notifySubscribers=bool(job.options.get("notify_subscribers", True)),
        )
        response = None
        retries = 0
        last_pct = -10
        while response is None:
            try:
                status, response = request.next_chunk()
                retries = 0
                if status:
                    pct = int(status.progress() * 100)
                    if pct >= last_pct + 10:
                        print(f"    {pct}%", flush=True)
                        last_pct = pct
            except HttpError as e:
                _raise_if_quota(e)
                if e.resp.status not in RETRY_STATUS:
                    raise
                retries = self._backoff(retries, e)
            except (ConnectionError, TimeoutError, OSError) as e:
                retries = self._backoff(retries, e)
        return response["id"]

    @staticmethod
    def _backoff(retries: int, err: Exception) -> int:
        retries += 1
        if retries > 8:
            raise err
        wait = min(2 ** retries, 120) + random.random()
        print(f"    network problem ({err}); retrying in {wait:.0f}s", flush=True)
        time.sleep(wait)
        return retries

    def upload(self, job: Job, state: State) -> None:
        """Upload one job. Each finished step is saved, so a re-run continues where it stopped."""
        from googleapiclient.errors import HttpError
        from googleapiclient.http import MediaFileUpload

        st = state.get(job.key)
        if not st.get("video_id"):
            print(f"  [youtube] uploading {job.file.name}")
            try:
                vid = self._upload_video(job)
            except HttpError as e:
                _raise_if_quota(e)
                raise
            state.update(job.key, video_id=vid, url=f"https://youtu.be/{vid}",
                         uploaded_at=dt.datetime.now().isoformat(timespec="seconds"))
            print(f"    uploaded: https://youtu.be/{vid}")
        vid = st["video_id"]

        if job.cover and not st.get("thumbnail_done"):
            try:
                self.yt.thumbnails().set(
                    videoId=vid, media_body=MediaFileUpload(str(job.cover))).execute()
                state.update(job.key, thumbnail_done=True)
                print("    thumbnail set")
            except HttpError as e:
                _raise_if_quota(e)
                state.update(job.key, thumbnail_error=str(e))
                print(f"    ! thumbnail failed (will retry next run): {e}")

        done = set(st.get("playlists_done", []))
        for name in _playlists(job):
            if name in done:
                continue
            try:
                pid = self.resolve_playlist(
                    name, bool(job.options.get("create_playlist_if_missing", False)),
                    job.options.get("playlist_privacy", "public"))
                self.yt.playlistItems().insert(
                    part="snippet",
                    body={"snippet": {"playlistId": pid,
                                      "resourceId": {"kind": "youtube#video", "videoId": vid}}},
                ).execute()
                done.add(name)
                state.update(job.key, playlists_done=sorted(done))
                print(f"    added to playlist {name!r}")
            except HttpError as e:
                _raise_if_quota(e)
                print(f"    ! playlist {name!r} failed (will retry next run): {e}")
            except RuntimeError as e:
                print(f"    ! {e}")

        state.update(job.key, done=self.is_complete(job, state))

    @staticmethod
    def is_complete(job: Job, state: State) -> bool:
        st = state.get(job.key)
        return bool(
            st.get("video_id")
            and (not job.cover or st.get("thumbnail_done"))
            and set(_playlists(job)) <= set(st.get("playlists_done", []))
        )
