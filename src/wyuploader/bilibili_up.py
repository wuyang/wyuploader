"""Bilibili uploads through the community library bilibili-api-python (web creator API)."""
from __future__ import annotations

import asyncio
import base64
import datetime as dt
import io
import json
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import urlsplit

from .paths import secrets_dir
from .plan import Job
from .state import State

UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
COOKIE_FIELDS = ("sessdata", "bili_jct", "buvid3", "buvid4", "dedeuserid", "ac_time_value")


def _cookie_file() -> Path:
    return secrets_dir() / "bilibili_cookies.json"


def _save(cred) -> None:
    data = {k: getattr(cred, k, None) for k in COOKIE_FIELDS}
    _cookie_file().write_text(json.dumps(data, indent=2), encoding="utf-8")
    _cookie_file().chmod(0o600)


# ---------------------------------------------------------------- login
QR_API = "https://passport.bilibili.com/x/passport-login/web/qrcode"
LOGIN_COOKIES = ("SESSDATA", "bili_jct", "DedeUserID")


def _login_cookies(set_cookies: Dict[str, str], url: str) -> Dict[str, str]:
    """Login cookies from the Set-Cookie headers, or from the URL as Bilibili used to send them."""
    found = {k: v for k, v in set_cookies.items() if k in LOGIN_COOKIES and v}
    for part in urlsplit(url or "").query.split("&"):
        k, _, v = part.partition("=")
        if k in LOGIN_COOKIES and v:
            found.setdefault(k, v)
    return found


def _is_bilibili_url(url: str) -> bool:
    u = urlsplit(url or "")
    host = u.hostname or ""
    return u.scheme == "https" and any(
        host == d or host.endswith("." + d) for d in ("bilibili.com", "biligame.com"))


async def _login_qr() -> None:
    # Done here rather than with the library's QrCodeLogin: that one only reads the cookies
    # from the returned URL, where Bilibili no longer reliably puts them.
    import aiohttp
    import qrcode
    import qrcode_terminal
    from bilibili_api import Credential

    headers = {"User-Agent": UA, "Referer": "https://www.bilibili.com/"}
    png = Path(tempfile.mkdtemp(prefix="wyuploader-")) / "bilibili-login.png"
    try:
        async with aiohttp.ClientSession(headers=headers) as s:
            async with s.get(f"{QR_API}/generate") as r:
                qr = (await r.json(content_type=None))["data"]
            print(qrcode_terminal.qr_terminal_str(qr["url"]))
            qrcode.make(qr["url"]).save(str(png))
            subprocess.run(["open", str(png)], check=False)  # also show it in Preview on macOS
            print("Scan the QR code with the Bilibili app (哔哩哔哩 → 扫一扫), then confirm on the phone.")
            scanned = False
            while True:
                await asyncio.sleep(2)
                async with s.get(f"{QR_API}/poll", params={"qrcode_key": qr["qrcode_key"]}) as r:
                    data = (await r.json(content_type=None)).get("data") or {}
                    set_cookies = {k: m.value for k, m in r.cookies.items()}
                code = data.get("code")
                if code == 86101:      # not scanned yet
                    continue
                if code == 86090:      # scanned, not confirmed
                    if not scanned:
                        print("Scanned. Confirm the login on your phone…")
                        scanned = True
                    continue
                if code == 86038:
                    raise SystemExit("QR code expired. Run the login again.")
                if code == 0:
                    break
                raise SystemExit(f"Bilibili login failed ({code}: {data.get('message')}).")

            url = data.get("url") or ""
            found = _login_cookies(set_cookies, url)
            if len(found) < len(LOGIN_COOKIES) and _is_bilibili_url(url):
                # Some logins set the cookies on this follow-up page instead.
                async with s.get(url, allow_redirects=False) as r:
                    for k, v in _login_cookies({k: m.value for k, m in r.cookies.items()}, "").items():
                        found.setdefault(k, v)
    finally:
        shutil.rmtree(png.parent, ignore_errors=True)

    missing = [k for k in LOGIN_COOKIES if k not in found]
    if missing:
        raise SystemExit(
            f"Bilibili accepted the scan but did not send: {', '.join(missing)}. Nothing was saved.\n"
            f"(cookies received: {sorted(set_cookies)}; next page: {urlsplit(url).hostname})")
    cred = Credential(sessdata=found["SESSDATA"], bili_jct=found["bili_jct"],
                      dedeuserid=found["DedeUserID"], ac_time_value=data.get("refresh_token"))
    if not await cred.check_valid():
        raise SystemExit("Bilibili did not accept the new login. Nothing was saved. Try again.")
    _save(cred)
    print("Bilibili login works, and is saved in secrets/bilibili_cookies.json")


def login() -> None:
    asyncio.run(_login_qr())


async def credential():
    from bilibili_api import Credential

    if not _cookie_file().exists():
        raise SystemExit("Not logged in to Bilibili. Run: wyuploader login bilibili")
    data = json.loads(_cookie_file().read_text(encoding="utf-8"))
    if not data.get("sessdata") or not data.get("bili_jct"):
        raise SystemExit("The saved Bilibili login is empty. Run: wyuploader login bilibili")
    cred = Credential(**{k: v for k, v in data.items() if v})
    if not await cred.check_valid():
        raise SystemExit("Bilibili login has expired. Run: wyuploader login bilibili")
    try:
        if cred.ac_time_value and await cred.check_refresh():
            await cred.refresh()
            _save(cred)
            print("  (refreshed Bilibili login)")
    except Exception as e:  # refresh is best-effort; the current cookie still works
        print(f"  (could not refresh Bilibili cookie: {e})")
    return cred


# ---------------------------------------------------------------- metadata
def build_meta(job: Job) -> Dict[str, Any]:
    o = job.options
    original = bool(o.get("original", True))
    meta: Dict[str, Any] = {
        "title": job.title,
        "copyright": 1 if original else 2,
        "tid": int(o.get("tid", 0)),
        "tag": ",".join(job.tags),
        "desc_format_id": 9999,
        "desc": job.description,
        "dynamic": str(o.get("dynamic", "")),
        "recreate": 1 if o.get("allow_recreate", False) else -1,
        "interactive": 0,
        "act_reserve_create": 0,
        "no_disturbance": 0,
        "no_reprint": 1 if o.get("no_reprint", True) else 0,
        "subtitle": {"open": 0, "lan": ""},
        "dolby": 1 if o.get("dolby", False) else 0,
        "lossless_music": 1 if o.get("lossless_music", False) else 0,
        "up_selection_reply": bool(o.get("selection_reply", False)),
        "up_close_reply": bool(o.get("close_reply", False)),
        "up_close_danmu": bool(o.get("close_danmu", False)),
        "web_os": 1,
        "watermark": {"state": 1 if o.get("watermark", False) else 0},
    }
    if not original:
        meta["source"] = str(o.get("source", ""))
    if job.publish_at is not None:
        meta["dtime"] = int(job.publish_at.timestamp())
    if o.get("topic_id"):
        meta["topic_id"] = int(o["topic_id"])
        meta["topic_detail"] = {"from_topic_id": int(o["topic_id"]), "from_source": "arc.web.recommend"}
        if o.get("mission_id"):
            meta["mission_id"] = int(o["mission_id"])
    if o.get("neutral_mark"):
        meta["neutral_mark"] = str(o["neutral_mark"])
    return meta


def describe(job: Job) -> str:
    return json.dumps(
        {"meta": build_meta(job), "cover": str(job.cover) if job.cover else None,
         "season": job.options.get("season"), "section": job.options.get("section")},
        ensure_ascii=False, indent=2,
    )


# ---------------------------------------------------------------- 合集 (seasons)
# bilibili-api-python has no 合集 support, so these call the creator-center web API
# directly. Bilibili does not document it; it may change.
async def _member_api(cred, method: str, url: str, **kw) -> Any:
    import aiohttp

    cookies = {"SESSDATA": cred.sessdata, "bili_jct": cred.bili_jct}
    if cred.dedeuserid:
        cookies["DedeUserID"] = cred.dedeuserid
    if cred.buvid3:
        cookies["buvid3"] = cred.buvid3
    headers = {"User-Agent": UA, "Referer": "https://member.bilibili.com/"}
    async with aiohttp.ClientSession(cookies=cookies, headers=headers) as s:
        async with s.request(method, url, **kw) as r:
            data = await r.json(content_type=None)
    if data.get("code") != 0:
        raise RuntimeError(f"Bilibili API error {data.get('code')}: {data.get('message')}")
    return data.get("data")


async def list_seasons(cred) -> List[Dict[str, Any]]:
    """[{id, title, sections: [{id, title}]}] for the logged-in account."""
    out = []
    pn = 1
    while True:
        data = await _member_api(cred, "GET", "https://member.bilibili.com/x2/creative/web/seasons",
                                 params={"pn": pn, "ps": 30})
        items = (data or {}).get("seasons") or []
        for it in items:
            season = it.get("season", {})
            secs = ((it.get("sections") or {}).get("sections")) or []
            out.append({"id": season.get("id"), "title": season.get("title"),
                        "sections": [{"id": s.get("id"), "title": s.get("title")} for s in secs]})
        if len(items) < 30:
            break
        pn += 1
    return out


async def _resolve_section(cred, season: Any, section: Any) -> int:
    seasons = await list_seasons(cred)
    match = next((s for s in seasons if str(s["id"]) == str(season) or s["title"] == str(season)), None)
    if match is None:
        raise RuntimeError(f"No 合集 named {season!r}. Create it in 创作中心 → 合集管理 first.")
    if not match["sections"]:
        raise RuntimeError(f"合集 {season!r} has no section")
    if section is None:
        return int(match["sections"][0]["id"])
    sec = next((x for x in match["sections"]
                if str(x["id"]) == str(section) or x["title"] == str(section)), None)
    if sec is None:
        raise RuntimeError(f"合集 {season!r} has no section {section!r}")
    return int(sec["id"])


async def add_to_season(cred, season: Any, section: Any, aid: int, cid: int, title: str) -> None:
    section_id = await _resolve_section(cred, season, section)
    body = {"sectionId": section_id,
            "episodes": [{"title": title, "aid": aid, "cid": cid, "charging_pay": 0}],
            "csrf": cred.bili_jct}
    await _member_api(cred, "POST",
                      "https://member.bilibili.com/x2/creative/web/season/section/episodes/add",
                      params={"csrf": cred.bili_jct}, json=body)


# ---------------------------------------------------------------- cover
def cover_jpeg(path: Path) -> bytes:
    """The cover as a JPEG of at most 1920x1080. The original file is not changed."""
    from PIL import Image

    with Image.open(path) as im:
        im = im.convert("RGB")
        im.thumbnail((1920, 1080))
        buf = io.BytesIO()
        im.save(buf, "JPEG", quality=92)
    return buf.getvalue()


async def _upload_cover(path: Path, cred) -> str:
    # Not the library's upload_cover: that one re-encodes to PNG, which makes 4K covers huge.
    from bilibili_api import video_uploader as vu
    from bilibili_api.utils.network import Api

    data = base64.b64encode(cover_jpeg(path)).decode("ascii")
    resp = await Api(**vu._API["cover_up"], credential=cred).update_data(
        cover=f"data:image/jpeg;base64,{data}").result
    return resp["url"]


# ---------------------------------------------------------------- upload
async def _upload(job: Job, state: State, cred) -> None:
    from bilibili_api import video_uploader as vu
    from bilibili_api.utils.picture import Picture

    st = state.get(job.key)
    o = job.options
    if not st.get("bvid"):
        print(f"  [bilibili] uploading {job.file.name}")
        # Cover first: if Bilibili rejects it, we find out before sending gigabytes of video.
        cover_url = await _upload_cover(job.cover, cred)
        print("    cover uploaded")
        page = vu.VideoUploaderPage(path=str(job.file), title=job.title, description="")
        line = vu.Lines[o["line"].upper()] if o.get("line") else None
        uploader = vu.VideoUploader(pages=[page], meta=build_meta(job), credential=cred,
                                    cover=Picture.from_file(str(job.cover)), line=line)

        async def _cover_done() -> str:
            return cover_url

        uploader._upload_cover = _cover_done
        captured: Dict[str, Any] = {}
        progress = {"last": -10}

        @uploader.on(vu.VideoUploaderEvents.AFTER_CHUNK.value)
        async def _on_chunk(data):
            pct = int((data["chunk_number"] + 1) * 100 / max(data["total_chunk_count"], 1))
            if pct >= progress["last"] + 10:
                print(f"    {pct}%", flush=True)
                progress["last"] = pct

        @uploader.on(vu.VideoUploaderEvents.PRE_SUBMIT.value)
        async def _on_submit(meta):
            captured["videos"] = meta.get("videos", [])

        result = await uploader.start()
        if not result or not result.get("bvid"):
            raise RuntimeError(f"Bilibili did not return a bvid: {result}")
        cid = (captured.get("videos") or [{}])[0].get("cid")
        state.update(job.key, bvid=result["bvid"], aid=result.get("aid"), cid=cid,
                     url=f"https://www.bilibili.com/video/{result['bvid']}",
                     uploaded_at=dt.datetime.now().isoformat(timespec="seconds"))
        print(f"    submitted: https://www.bilibili.com/video/{result['bvid']} (goes through review)")

    if o.get("season") and not st.get("season_done"):
        try:
            if not st.get("aid") or not st.get("cid"):
                raise RuntimeError("missing aid/cid from the upload")
            await add_to_season(cred, o["season"], o.get("section"), int(st["aid"]),
                                int(st["cid"]), job.title)
            state.update(job.key, season_done=True)
            print(f"    added to 合集 {o['season']!r}")
        except Exception as e:
            state.update(job.key, season_error=str(e))
            print(f"    ! 合集 failed (will retry next run; or add it in 创作中心): {e}")

    state.update(job.key, done=is_complete(job, state))


def is_complete(job: Job, state: State) -> bool:
    st = state.get(job.key)
    return bool(st.get("bvid") and (not job.options.get("season") or st.get("season_done")))


class Bilibili:
    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.cred = self.loop.run_until_complete(credential())

    def upload(self, job: Job, state: State) -> None:
        self.loop.run_until_complete(_upload(job, state, self.cred))

    def seasons(self) -> List[Dict[str, Any]]:
        return self.loop.run_until_complete(list_seasons(self.cred))

    def close(self) -> None:
        self.loop.close()


def zones() -> List[Dict[str, Any]]:
    """Zone (分区) ids bundled with bilibili-api-python."""
    import bilibili_api

    f = Path(bilibili_api.__file__).parent / "data" / "video_uploader_meta_pre.json"
    data = json.loads(f.read_text(encoding="utf-8"))
    return data.get("tid_list", [])
