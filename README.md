# Clipper

Cuts long campaign videos into vertical, subtitled clips for CPM clipping campaigns.

1. New long videos from the creator's YouTube channel are downloaded automatically, or you drop one into the campaign's Google Drive folder.
2. Whisper transcribes it with word timestamps, locally or through Groq.
3. One LLM call picks the best moments on sentence boundaries, with a score and a reason.
4. Each clip is rendered 9:16, cropped on the speaker's face, with short subtitles and a hook.
5. Automatic QC, then approval: automatic by score (default) or one Telegram message per clip.
6. Approved clips are uploaded to YouTube Shorts and Instagram Reels on a schedule of up to three a day per platform, and become TikTok upload packs in a Google Drive folder, with the campaign's required tags added.
7. YouTube and Instagram views are synced daily into a report file in the same Drive folder, with estimated earnings per campaign.

Specification: [docs/PRD-CLIPPER.md](docs/PRD-CLIPPER.md).

## Requirements

Python 3.11, FFmpeg, PostgreSQL, Redis, and an Anthropic or OpenRouter API key. A Google OAuth client for YouTube uploads and Drive packs, and optionally a Telegram bot. Deno for YouTube channel sources, a Google Drive service account for Drive sources, and optionally a Groq API key for fast transcription.

## Setup

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # fill in the keys
createdb clipper                # match DATABASE_URL
alembic upgrade head
```

Add your campaigns to `config/campaigns.local.yaml` (gitignored; used instead of the example `config/campaigns.yaml` when it exists):

```yaml
MYCAMPAIGN:
  name: My Campaign
  youtube_channels: ["@creatorhandle"]
  channel_recent: 2
  drive_folder_id: ""
  language: id
  cpm_usd: 1.0
  min_duration_s: 20
  max_duration_s: 60
  max_clips: 8
  min_score: 50
  source_urls: []
  required_text: "Full episode on the creator's channel"
  platform_text:
    youtube: "@creator-yt"
    instagram: "@creator.ig"
    tiktok: "@creator_tt"
  rules: "Credit the creator. No added music."
  whop_url: "https://contentrewards.com/c/campaigns/..."
```

`youtube_channels` is checked every 15 minutes; only the latest `channel_recent` videos per channel are considered and anything shorter than three times `max_duration_s` is skipped. `source_urls` takes direct links to source videos, such as the Dropbox files a campaign provides; each is downloaded once. `drive_folder_id` is optional. `required_text` goes on every platform and `platform_text` adds each platform's own tag.

For fast transcription set `TRANSCRIBE_PROVIDER=groq` and `GROQ_API_KEY` in `.env`; the default `local` runs faster-whisper on the CPU.

Check everything:

```bash
python -m scripts.preflight
```

## Google account

YouTube uploads, Drive packs and view syncing use one OAuth login to the channel's Google account:

```bash
python -m scripts.youtube_oauth   # paste the printed YOUTUBE_REFRESH_TOKEN into .env
```

Publish the OAuth consent screen ("In production") so the refresh token does not expire after seven days. YouTube keeps API uploads from unaudited Google Cloud projects private, so leave `YOUTUBE_API_UPLOAD=false` until the project passes the YouTube API audit; Shorts then go to the Drive folder as packs too. Set `YOUTUBE_PRIVACY=public` when uploads are enabled.

## Instagram Reels

Needs an Instagram Creator or Business account linked to a Facebook Page and a Meta app with the Instagram content publishing and insights permissions; the app can stay in development mode for your own account. Put a never-expiring system-user token in `INSTAGRAM_ACCESS_TOKEN` and `TOKEN_ENCRYPTION_KEY` in `.env`, then:

```bash
python -m scripts.instagram_connect   # stores the account and encrypted token
```

Set `INSTAGRAM_API_UPLOAD=true`. Clips created after that get an Instagram version (at most five hashtags) and are published at the `instagram` times in `config/peak_times.yaml`.

## Approval

`APPROVAL_MODE=auto` approves clips whose score reaches the campaign's `auto_approve_score` and rejects the rest. With YouTube or Instagram uploads on, at most `AUTO_QUEUE_DAYS` days of upload slots (`config/peak_times.yaml`) are queued, best clips first; clips waiting longer than `CLIP_EXPIRE_DAYS` are dropped. `APPROVAL_MODE=telegram` sends each clip to the approvers instead.

## Run

```bash
scripts/run.sh start     # worker, beat, and Telegram polling when a bot token is set
scripts/run.sh status
scripts/run.sh stop
scripts/run.sh watch-install   # macOS: restart anything that stopped every 5 minutes, with a notification
```

With `STATUS_TOKEN` set, `start` also runs the web server on `127.0.0.1:8000` and keeps the Mac from sleeping while the screen turns off. To reach it from a phone anywhere, install Tailscale on both devices with the same account and run `tailscale serve --bg 8000` once; `start` then prints the `https://<machine>.<tailnet>.ts.net/upload` address. Sign in once per device with the token. Per platform it lists the clips not yet posted, best first, with the video, a download button and the caption to copy. After posting by hand, paste the post link: it goes to the Setor tab, where each link is ticked once it is submitted on the campaign page, and to the submit list. View counts can be entered on the same page. Run `alembic upgrade head` once after updating.

Packs land in `media/youtube_ready/` and `media/tiktok_ready/`, in the `PACK_DRIVE_FOLDER` Drive folder, and in Telegram when a bot is configured. The report file `Laporan Clipper.txt` in that folder is refreshed every day at 08:00.

`Link Setor Whop.txt` in the same folder is refreshed every hour: per campaign, the YouTube and Instagram links of clips published in the last three days, ready to paste into the campaign's Whop page (`whop_url` in `config/campaigns.yaml`), plus the TikTok packs to upload by hand and submit.

Record TikTok views and print the report from the terminal:

```bash
python -m scripts.views 12 tiktok 15300
python -m scripts.views
```

With Telegram, `/views 12 tiktok 15300`, `/report` and `/ping` do the same for approvers, and a weekly report is sent every Monday at 09:00.

## Tests

```bash
pytest -q
python scripts/e2e_dryrun.py --videos 2
```

Keep `DRY_RUN=true` while testing.
