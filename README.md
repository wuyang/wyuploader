# wyuploader

Upload a week (or more) of videos to **YouTube** and **Bilibili** in one go, each scheduled to
publish on its own day. You write one plan file per week. It holds the title, description, tags,
cover, publish time, playlist / 合集 and options for each video. Run one command at the
weekend, and the videos go public on schedule.

- Settings combine in layers. Put shared settings in `defaults`, then override per video or per platform
  (e.g. a Chinese title on Bilibili, an English one on YouTube).
- `check` finds problems before you upload: missing files, titles that are too long, a time in the
  past, Bilibili's 2-hour/15-day scheduling window, tag limits, cover size.
- It can safely be re-run. Progress is saved after every step, so if the upload stops (network, YouTube daily
  quota, Ctrl-C), run the same command again and it continues. Nothing is uploaded twice.
- `--dry-run` shows exactly what would be sent, without uploading.

| | YouTube | Bilibili |
|---|---|---|
| How | Official YouTube Data API v3 | [bilibili-api-python](https://github.com/Nemo2011/bilibili-api) (unofficial web API) |
| Login | Google OAuth (browser) | QR code scanned with the Bilibili app |
| Scheduled publish | Yes, any future time | Yes, 2 hours to 15 days ahead (定时发布) |
| Cover | Thumbnail, jpg/png ≤ 50 MB | 封面 (required) |
| Tags | Yes (≤ 500 chars total) | 1–10 tags, ≤ 20 chars each |
| Collections | Playlists (by name or ID; can auto-create) | 合集 / sections (**experimental**) |
| Other options | category, made-for-kids, license, language, embeddable, notify subscribers, synthetic-media flag, recording date | 分区 tid, 自制/转载 + source, 禁止转载, 二创, close comments/danmaku, 精选评论, 粉丝动态, 话题, Dolby, lossless audio, upload line |

---

## 1. Install (once)

```bash
cd /Users/wuyang/work/wyuploader
python3 -m venv .venv
.venv/bin/pip install -e .
```

Then either activate the environment in each terminal (`source .venv/bin/activate`) and use
`wyuploader ...`, or call `.venv/bin/wyuploader ...` directly. The examples below assume it's activated.

> This works with the Python 3.9 that comes with macOS, but Google has stopped supporting 3.9.
> When convenient, install Python 3.12+ from <https://www.python.org/downloads/macos/>, then
> recreate the environment: `rm -rf .venv && python3.12 -m venv .venv && .venv/bin/pip install -e .`

Login files are stored in `secrets/` (ignored by git). Don't share that folder: it gives full
upload access to your channels.

## 2. YouTube setup (once, ~15 minutes)

1. Open <https://console.cloud.google.com/>, create a project (e.g. "wyuploader").
2. **APIs & Services → Library** → search **YouTube Data API v3** → **Enable**.
3. **APIs & Services → OAuth consent screen** (Google Auth Platform):
   - User type **External**, app name "wyuploader", your email as support/developer contact.
   - **Audience → Test users**: add the Google account that owns your YouTube channel.
   - Then **Publish app** (status "In production"). If you leave it in "Testing", the login
     expires every 7 days and you'd have to log in again each weekend. You don't need Google's
     verification for personal use. You'll just see an "unverified app" warning when logging in.
4. **APIs & Services → Credentials → Create credentials → OAuth client ID** → type
   **Desktop app** → Create → **Download JSON**.
5. Save that file as `secrets/client_secret.json` in this project.
6. Log in (opens your browser; pick the account/channel; on the "unverified app" warning click
   **Advanced → Go to wyuploader**):

   ```bash
   wyuploader login youtube
   ```

### YouTube limits (checked December 2026)

- **API quota:** a project gets 100 uploads per day by default. Covers and playlist additions use a
  separate 10,000 units/day (about 50 each). The quota resets at midnight Pacific Time.
  See [quota costs](https://developers.google.com/youtube/v3/determine_quota_cost).
- **Channel limit:** YouTube also limits how many videos a channel can upload per day. It varies by
  channel, and verifying your phone number at <https://www.youtube.com/verify> may help.
- **No audit needed:** uploads from unaudited API projects are
  [no longer locked to private](https://developers.google.com/youtube/v3/guides/quota_and_compliance_audits),
  so scheduled videos can go public normally. An audit is only needed to raise the quota.

If a limit is reached, the tool stops YouTube, continues with Bilibili, and tells you. Run the same
command the next day to upload the rest.

## 3. Bilibili setup (once)

```bash
wyuploader login bilibili
```

A QR code appears in the terminal (and opens in Preview). Scan it with the Bilibili app
(首页右上角 → 扫一扫) and confirm. The tool saves the cookies and refreshes them
automatically. If they expire, run the login again.

Notes:
- Bilibili has no official upload API for personal accounts. This uses the same web API as
  the creator site (member.bilibili.com) through a popular open-source library. It can break
  when Bilibili changes its site. If so, update the library: `.venv/bin/pip install -U bilibili-api-python`.
- Every submission goes through Bilibili's review (审核) before it's public. Scheduled videos
  are published at `publish_at` if they pass review.
- Scheduled time must be **at least 2 hours and at most 15 days** after you submit. A plan can
  be longer: `upload` sends what fits now, lists the rest, and picks them up when you run the
  same command again later.
- Covers are sent as a JPEG of at most 1920x1080. Your original file isn't changed.
- The tool waits 30 s between Bilibili submissions to avoid "投稿过于频繁"
  (change with `--bili-pause`).
- Find your zone (分区) id with `wyuploader bilibili-zones` (e.g. `21` 日常, `250` 出行).
- **合集 (season) is experimental.** The library doesn't support it, so the tool calls the
  creator-center API directly. Bilibili may refuse to add videos still under review. If it fails, the upload
  still counts as done, the 合集 step is retried on the next run, and you can always add it in
  创作中心 → 合集管理. Use `wyuploader bilibili-seasons` to see your 合集 names/ids.

## 4. Weekly routine (every weekend)

```bash
source .venv/bin/activate

# 1. Put next week's videos (and covers with the same file name: mon.mp4 + mon.jpg) in a folder,
#    then generate a plan: one video per day at 18:00, starting Monday.
wyuploader new plans/2026-12-21.yaml --folder ~/Movies/next-week --start 2026-12-21 --time 18:00

# 2. Edit plans/2026-12-21.yaml: titles, descriptions, tags, per-platform overrides.

# 3. Check it (no upload).
wyuploader check plans/2026-12-21.yaml

# 4. Optional: see exactly what will be sent.
wyuploader upload plans/2026-12-21.yaml --dry-run

# 5. Upload. It shows a summary and asks before starting.
wyuploader upload plans/2026-12-21.yaml

# 6. See results / links any time.
wyuploader status plans/2026-12-21.yaml
```

If anything stops halfway (quota, network), just run step 5 again.

Two videos per day? `--time 12:00,20:00`. Want to upload two weeks at once? Put 14 videos
in the folder. For Bilibili, videos more than 15 days ahead wait for a later run.

## 5. The plan file

See [plans/example.yaml](plans/example.yaml) for every option with comments. The shape:

```yaml
timezone: Asia/Shanghai      # publish_at times without an offset are in this zone
base_dir: ../videos          # relative file/cover paths start here (relative to the plan file)

defaults:                    # applies to every video
  tags: [vlog]
  description_suffix: |      # appended to every description
    Thanks for watching!
  youtube:                   # applies to every video on YouTube
    category_id: 22
    made_for_kids: false
    playlist: Daily Vlog
  bilibili:                  # applies to every video on Bilibili
    tid: 21
    original: true

videos:
  - id: mon
    file: mon.mp4
    cover: mon.jpg
    title: Monday at home
    description: What I did today.
    tags: [home, cooking]
    publish_at: 2026-12-21 18:00
    youtube:                 # only for YouTube
      title: "Monday at home | Vlog"
    bilibili:                # only for Bilibili
      title: 周一｜在家的一天
      tags: [日常, vlog]
    # platforms: [youtube]   # limit this video to one platform
```

Settings are merged in this order (later wins):
`defaults` → `defaults.<platform>` → video → `video.<platform>`.
Any shared field (`title`, `description`, `description_suffix`, `tags`, `cover`, `publish_at`) can
be overridden inside a platform block.

Leave out `publish_at` to publish immediately (YouTube uses `privacy:`; Bilibili publishes after review).

**Different time zones per platform:** set `timezone` inside a platform block. The same
`publish_at: 2026-12-30 20:00` then means 20:00 New York on YouTube and 20:00 Beijing on Bilibili:

```yaml
timezone: America/New_York
defaults:
  bilibili:
    timezone: Asia/Shanghai
```

`check` shows each time with its UTC offset (`-0500` New York in winter, `+0800` Beijing).

### YouTube options

| key | default | meaning |
|---|---|---|
| `privacy` | `public` | `public` / `unlisted` / `private`. Ignored when `publish_at` is set (the video goes public then) |
| `category_id` | `22` | 22 People & Blogs, 19 Travel & Events, 24 Entertainment, 27 Education, 28 Science & Tech, 10 Music, 20 Gaming, 26 Howto & Style, 17 Sports |
| `made_for_kids` | `false` | COPPA "made for kids" |
| `notify_subscribers` | `true` | send the new-video notification |
| `playlist` | – | playlist name or ID, or a list of them |
| `create_playlist_if_missing` | `false` | create the playlist when the name isn't found |
| `playlist_privacy` | `public` | privacy of a playlist the tool creates |
| `license` | `youtube` | or `creativeCommon` |
| `embeddable` | `true` | allow embedding |
| `public_stats_viewable` | `true` | show like/view stats |
| `default_language` / `default_audio_language` | – | e.g. `zh-CN`, `en` |
| `contains_synthetic_media` | – | altered/synthetic content disclosure |
| `recording_date` | – | `2026-12-20` |

### Bilibili options

| key | default | meaning |
|---|---|---|
| `tid` | **required** | zone (分区) id: `wyuploader bilibili-zones` |
| `original` | `true` | 自制; `false` = 转载 (then set `source`) |
| `source` | – | repost source URL/text |
| `no_reprint` | `true` | 未经作者授权禁止转载 |
| `allow_recreate` | `false` | 允许二创 |
| `close_reply` / `close_danmu` | `false` | turn off comments / danmaku |
| `selection_reply` | `false` | 精选评论 |
| `dynamic` | `""` | 粉丝动态 text (≤ 233 chars) |
| `topic_id` / `mission_id` | – | 话题 / 活动 |
| `season` / `section` | – | 合集 name or id / section name or id (experimental) |
| `dolby` / `lossless_music` | `false` | 杜比音效 / 无损音质 |
| `line` | auto | upload line: `QN`, `WS` or `BLDSA` |

## 6. Commands

| command | what it does |
|---|---|
| `wyuploader login youtube\|bilibili` | log in (once) |
| `wyuploader new PLAN --folder DIR --start DATE [--time 18:00[,21:00]]` | write a plan skeleton from a folder |
| `wyuploader check PLAN` | validate, upload nothing |
| `wyuploader upload PLAN [--dry-run] [-y] [--platform youtube\|bilibili] [--only ID]` | upload what isn't done yet |
| `wyuploader status PLAN` | show progress and links |
| `wyuploader bilibili-zones` | list Bilibili zone ids |
| `wyuploader bilibili-seasons` | list your 合集 and sections |
| `wyuploader youtube-playlists` | list your playlists |

## 7. How re-running works

Next to each plan, a progress file `PLAN.state.json` records each video's YouTube ID / Bilibili
BV number and which extra steps (thumbnail, playlists, 合集) are done. `upload` skips anything
finished. To upload a video again from scratch, delete its entry (e.g. `"mon/youtube"`) from
that file. **Edits to a plan after a video is uploaded are not applied to the uploaded video.** Change
it in YouTube Studio / 创作中心.

## 8. Troubleshooting

- **YouTube video stays private after its publish time**: check its schedule and any
  restrictions in YouTube Studio → Content.
- **"YouTube quota/upload limit reached"**: run the same command tomorrow (see section 2). New
  channels also have a daily upload limit of their own.
- **"YouTube login expired"**: run `wyuploader login youtube`. If it happens weekly, publish
  the OAuth app to "In production" (2, step 3).
- **Thumbnail failed**: custom thumbnails need a verified channel
  (<https://www.youtube.com/verify>). It's retried on the next run.
- **"Bilibili login has expired"**: run `wyuploader login bilibili`.
- **Bilibili error 21070 / 投稿过于频繁 / captcha**: wait a while, then re-run; increase
  `--bili-pause`.
- **Bilibili upload errors after a Bilibili site change**: `.venv/bin/pip install -U bilibili-api-python`.

## Project layout

```
pyproject.toml
plans/example.yaml          # documented example plan
secrets/                    # client_secret.json, youtube_token.json, bilibili_cookies.json (git-ignored)
src/wyuploader/
  cli.py                    # commands
  plan.py                   # plan loading, merging, validation
  state.py                  # progress file (re-run safety)
  youtube_up.py             # YouTube Data API upload, thumbnail, playlists
  bilibili_up.py            # Bilibili upload, cover, scheduling, 合集
```
