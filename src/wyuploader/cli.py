"""Command line: wyuploader <command> ..."""
from __future__ import annotations

import argparse
import json
import datetime as dt
import sys
import time
import warnings

# macOS's built-in Python 3.9 makes Google's libraries print end-of-life / LibreSSL warnings.
warnings.filterwarnings("ignore", category=FutureWarning)
warnings.filterwarnings("ignore", message=".*OpenSSL.*")
from pathlib import Path
from typing import List

from .plan import (BILIBILI_MAX_AHEAD, IMAGE_EXTS, PLATFORMS, VIDEO_EXTS, Job, PlanError,
                   load_plan, too_far_ahead, validate)
from .state import State


def _fmt_time(t) -> str:
    return t.strftime("%a %m-%d %H:%M %z") if t else "right away"


def _select(jobs: List[Job], platform: str, only: List[str]) -> List[Job]:
    out = [j for j in jobs if platform in ("all", j.platform)]
    if only:
        out = [j for j in out if j.vid in only]
    return out


def _check(jobs: List[Job], state: State, quiet_done: bool = True) -> int:
    """Print problems; return the number of blocking errors among jobs not yet done."""
    n_err = 0
    for j in jobs:
        if quiet_done and state.get(j.key).get("done"):
            continue
        errors, warns = validate(j)
        # Once the video itself is uploaded, a past publish time no longer matters.
        if state.get(j.key).get("video_id") or state.get(j.key).get("bvid"):
            errors = [e for e in errors if "publish_at" not in e and "scheduled time" not in e]
        for e in errors:
            print(f"  ERROR  {j.key}: {e}")
        for w in warns:
            print(f"  warn   {j.key}: {w}")
        n_err += len(errors)
    return n_err


def _waiting(jobs: List[Job], state: State) -> List[Job]:
    """Videos not uploaded yet that are too far ahead for Bilibili to schedule."""
    return [j for j in jobs if not state.get(j.key).get("bvid") and too_far_ahead(j)]


def _print_waiting(waiting: List[Job]) -> None:
    if not waiting:
        return
    times = [j.publish_at - BILIBILI_MAX_AHEAD for j in waiting]
    print(f"\n{len(waiting)} Bilibili video(s) are more than 15 days ahead, so they wait for a later run:")
    print(f"  {waiting[0].vid} ... {waiting[-1].vid}" if len(waiting) > 1 else f"  {waiting[0].vid}")
    print(f"  The next one can be uploaded from {min(times).astimezone():%a %Y-%m-%d %H:%M} (this Mac's time), "
          f"all of them from {max(times).astimezone():%a %Y-%m-%d %H:%M}.")
    print("  Run the same upload command again then.")


def _table(jobs: List[Job], state: State) -> None:
    print(f"  {'video':<16} {'platform':<9} {'publish':<21} {'status':<10} title")
    for j in jobs:
        st = state.get(j.key)
        if st.get("done"):
            status = "done"
        elif st.get("video_id") or st.get("bvid"):
            status = "partial"
        else:
            status = "todo"
        title = j.title if len(j.title) <= 40 else j.title[:39] + "…"
        print(f"  {j.vid:<16} {j.platform:<9} {_fmt_time(j.publish_at):<21} {status:<10} {title}")
        if st.get("url"):
            print(f"  {'':<16} {'':<9} {st['url']}")


# ------------------------------------------------------------------ commands
def cmd_login(a) -> None:
    if a.platform == "youtube":
        from . import youtube_up
        youtube_up.login()
    else:
        from . import bilibili_up
        bilibili_up.login()


def cmd_check(a) -> None:
    plan = load_plan(a.plan)
    state = State(plan.state_path)
    jobs = _select(plan.jobs, a.platform, a.only)
    _table(jobs, state)
    print()
    n = _check(jobs, state)
    _print_waiting(_waiting(jobs, state))
    print("\nAll good." if n == 0 else f"\n{n} error(s). Fix the plan before uploading.")
    sys.exit(1 if n else 0)


def cmd_status(a) -> None:
    plan = load_plan(a.plan)
    _table(_select(plan.jobs, a.platform, a.only), State(plan.state_path))


def cmd_upload(a) -> None:
    plan = load_plan(a.plan)
    state = State(plan.state_path)
    jobs = _select(plan.jobs, a.platform, a.only)
    todo = [j for j in jobs if not state.get(j.key).get("done")]
    if not todo:
        print("Nothing to do: everything in this plan is already uploaded.")
        return
    waiting = _waiting(todo, state)
    todo = [j for j in todo if j not in waiting]
    if not todo:
        print("Nothing to upload right now.")
        _print_waiting(waiting)
        return

    _table(todo, state)
    print()
    if _check(todo, state):
        sys.exit("Fix the errors above first (run: wyuploader check PLAN).")
    _print_waiting(waiting)

    if a.dry_run:
        from . import bilibili_up, youtube_up
        for j in todo:
            print(f"\n=== {j.key}  file={j.file}")
            print(youtube_up.describe(j) if j.platform == "youtube" else bilibili_up.describe(j))
        print("\nDry run: nothing was uploaded.")
        return

    if not a.yes:
        ans = input(f"Upload {len(todo)} item(s) now? [y/N] ").strip().lower()
        if ans not in ("y", "yes"):
            print("Cancelled.")
            return

    yt = bili = None
    blocked: set = set()
    failures: List[str] = []
    last_bili_submit = 0.0
    for j in todo:
        if j.platform in blocked:
            continue
        try:
            if j.platform == "youtube":
                from .youtube_up import QuotaExceeded, YouTube
                yt = yt or YouTube()
                try:
                    yt.upload(j, state)
                except QuotaExceeded as e:
                    print(f"  ! YouTube quota/upload limit reached ({e}). "
                          "Run the same command again tomorrow to continue; finished videos are skipped.")
                    blocked.add("youtube")
                    failures.append(f"{j.key}: YouTube quota")
            else:
                from .bilibili_up import Bilibili
                bili = bili or Bilibili()
                wait = a.bili_pause - (time.time() - last_bili_submit)
                if last_bili_submit and wait > 0:
                    print(f"  (waiting {wait:.0f}s between Bilibili submissions)")
                    time.sleep(wait)
                bili.upload(j, state)
                last_bili_submit = time.time()
        except KeyboardInterrupt:
            print("\nStopped. Run the same command again to continue.")
            sys.exit(130)
        except SystemExit:
            raise
        except Exception as e:
            print(f"  ! {j.key} failed: {e}")
            failures.append(f"{j.key}: {e}")
    if bili:
        bili.close()

    print("\nSummary:")
    _table(jobs, state)
    if failures:
        print("\nNot finished:")
        for f in failures:
            print(f"  - {f}")
        print("Re-run the same command to retry; finished steps are skipped.")
        sys.exit(1)


def cmd_new(a) -> None:
    """Write a plan skeleton: one video per day from a folder of videos."""
    out = Path(a.plan).expanduser().resolve()
    if out.exists() and not a.force:
        sys.exit(f"{out} already exists (use --force to overwrite).")
    folder = Path(a.folder).expanduser().resolve()
    videos = sorted(p for p in folder.iterdir() if p.suffix.lower() in VIDEO_EXTS
                    and not p.name.startswith("."))
    if not videos:
        sys.exit(f"No video files in {folder}")
    start = dt.date.fromisoformat(a.start)
    times = [t.strip() for t in a.time.split(",")]
    per_day = len(times)

    def rel(p: Path) -> str:
        try:
            return str(p.relative_to(out.parent))
        except ValueError:
            return str(p)

    lines = [
        "# Upload plan. Edit titles/descriptions/tags, then run:",
        f"#   wyuploader check {out.name}",
        f"#   wyuploader upload {out.name}",
        f"timezone: {a.timezone}",
        "",
        "defaults:",
        "  tags: [vlog]",
        "  description_suffix: |",
        "    ——",
        "    Thanks for watching!",
        "  youtube:",
        "    category_id: 22            # 22 = People & Blogs",
        "    made_for_kids: false",
        "    # playlist: My daily videos",
        "  bilibili:",
        "    tid: 21                    # 日常. List zones: wyuploader bilibili-zones",
        "    original: true",
        "    # season: 我的合集          # 合集 name (experimental)",
        "",
        "videos:",
    ]
    for i, v in enumerate(videos):
        day = start + dt.timedelta(days=i // per_day)
        when = f"{day.isoformat()} {times[i % per_day]}"
        cover = next((v.with_suffix(e) for e in sorted(IMAGE_EXTS) if v.with_suffix(e).exists()), None)
        if cover is None:
            cover = next((v.with_suffix(e.upper()) for e in sorted(IMAGE_EXTS)
                          if v.with_suffix(e.upper()).exists()), None)
        lines += [
            f"  - id: \"{day.strftime('%m%d')}{'' if per_day == 1 else '-' + str(i % per_day + 1)}\"",
            f"    file: {json.dumps(rel(v), ensure_ascii=False)}",
            f"    cover: {json.dumps(rel(cover), ensure_ascii=False)}" if cover
            else "    cover:            # TODO: cover image",
            f"    title: {json.dumps(v.stem, ensure_ascii=False)}",
            "    description: |",
            f"      {v.stem}",
            f"    publish_at: {when}",
            "",
        ]
    out.write_text("\n".join(lines), encoding="utf-8")
    print(f"Wrote {out} with {len(videos)} video(s), starting {start}.")


def cmd_zones(a) -> None:
    from .bilibili_up import zones
    for parent in zones():
        print(f"{parent.get('id'):>5}  {parent.get('name')}")
        for c in parent.get("children", []):
            print(f"      {c.get('id'):>5}  {c.get('name')}  {c.get('desc', '')[:40]}")


def cmd_seasons(a) -> None:
    from .bilibili_up import Bilibili
    b = Bilibili()
    try:
        for s in b.seasons():
            print(f"{s['id']:>10}  {s['title']}")
            for sec in s["sections"]:
                print(f"            section {sec['id']}: {sec['title']}")
    finally:
        b.close()


def cmd_playlists(a) -> None:
    from .youtube_up import YouTube
    for title, pid in YouTube().my_playlists().items():
        print(f"{pid}  {title}")


def main(argv=None) -> None:
    p = argparse.ArgumentParser(prog="wyuploader",
                                description="Schedule a week of videos to YouTube and Bilibili.")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("login", help="log in to a platform (once; saved in secrets/)")
    s.add_argument("platform", choices=PLATFORMS)
    s.set_defaults(func=cmd_login)

    def plan_args(s):
        s.add_argument("plan", help="plan file, e.g. plans/2026-12-21.yaml")
        s.add_argument("--platform", choices=("all",) + PLATFORMS, default="all")
        s.add_argument("--only", action="append", default=[], metavar="ID",
                       help="only this video id (repeatable)")

    s = sub.add_parser("check", help="validate a plan without uploading")
    plan_args(s)
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("upload", help="upload everything in a plan that isn't done yet")
    plan_args(s)
    s.add_argument("--dry-run", action="store_true", help="show what would be sent; upload nothing")
    s.add_argument("-y", "--yes", action="store_true", help="don't ask for confirmation")
    s.add_argument("--bili-pause", type=int, default=30,
                   help="seconds between Bilibili submissions (default 30)")
    s.set_defaults(func=cmd_upload)

    s = sub.add_parser("status", help="show what has been uploaded")
    plan_args(s)
    s.set_defaults(func=cmd_status)

    s = sub.add_parser("new", help="create a plan from a folder of videos, one per day")
    s.add_argument("plan", help="plan file to write")
    s.add_argument("--folder", required=True, help="folder with the week's videos")
    s.add_argument("--start", required=True, help="first publish date, e.g. 2026-12-21")
    s.add_argument("--time", default="18:00",
                   help="publish time each day; comma list for several per day (18:00,21:00)")
    s.add_argument("--timezone", default="Asia/Shanghai")
    s.add_argument("--force", action="store_true")
    s.set_defaults(func=cmd_new)

    sub.add_parser("bilibili-zones", help="list Bilibili zone ids (tid)").set_defaults(func=cmd_zones)
    sub.add_parser("bilibili-seasons", help="list your Bilibili 合集").set_defaults(func=cmd_seasons)
    sub.add_parser("youtube-playlists", help="list your YouTube playlists").set_defaults(func=cmd_playlists)

    a = p.parse_args(argv)
    try:
        a.func(a)
    except PlanError as e:
        sys.exit(f"Plan error: {e}")


if __name__ == "__main__":
    main()
