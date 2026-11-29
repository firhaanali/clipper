# Clipper

Cuts long campaign videos into vertical, subtitled clips for CPM clipping campaigns.

1. New long videos from the creator's YouTube channel are downloaded automatically, or you drop one into the campaign's Google Drive folder.
2. Whisper transcribes it with word timestamps, locally or through Groq.
3. One LLM call picks the best moments on sentence boundaries, with a score and a reason.
4. Each clip is rendered 9:16, cropped on the speaker's face, with short subtitles and a hook.
5. Automatic QC, then one Telegram message per clip with approve and reject buttons.
6. Approved clips become YouTube Shorts and TikTok upload packs, with the campaign's required tags added.
7. `/views` and `/report` in Telegram track views and estimated earnings per campaign.

Specification: [docs/PRD-CLIPPER.md](docs/PRD-CLIPPER.md).

## Requirements

Python 3.11, FFmpeg, PostgreSQL, Redis, a Telegram bot, and an Anthropic or OpenRouter API key. Deno for YouTube channel sources, a Google Drive service account for Drive sources, and optionally a Groq API key for fast transcription.

## Setup

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env            # fill in the keys
createdb clipper                # match DATABASE_URL
alembic upgrade head
```

Add a campaign to `config/campaigns.yaml`:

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
  required_text: "#campaigntag @creator"
  rules: "Credit the creator. No added music."
```

`youtube_channels` is checked every 15 minutes; only the latest `channel_recent` videos per channel are considered and anything shorter than three times `max_duration_s` is skipped. `drive_folder_id` is optional.

For fast transcription set `TRANSCRIBE_PROVIDER=groq` and `GROQ_API_KEY` in `.env`; the default `local` runs faster-whisper on the CPU.

Check everything:

```bash
python -m scripts.preflight
```

## Run

```bash
scripts/run.sh start     # worker, beat, Telegram polling
scripts/run.sh status
scripts/run.sh stop
```

Packs land in `media/youtube_ready/` and `media/tiktok_ready/` and are also sent to Telegram.

Telegram commands (approvers only):

| Command | Effect |
| --- | --- |
| `/views 12 tiktok 15300` | Record views of clip 12 |
| `/report` | Clips, views and estimated earnings per campaign |
| `/ping` | Health check |

A weekly report is sent every Monday at 09:00.

## Tests

```bash
pytest -q
python scripts/e2e_dryrun.py --videos 2
```

Keep `DRY_RUN=true` while testing.
