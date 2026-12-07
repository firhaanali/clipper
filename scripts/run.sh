#!/usr/bin/env bash
# Local process manager: scripts/run.sh start|stop|status
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p logs .run
PY=.venv/bin/python
CELERY=.venv/bin/celery
LABEL=com.clipper.watchdog
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
PORT=8000

procs() {
  echo "worker|$CELERY -A sebar.celery_app worker -Q heavy,light,celery --loglevel=info --concurrency=2"
  echo "beat|$CELERY -A sebar.celery_app beat --loglevel=info --schedule .run/celerybeat-schedule"
  if command -v caffeinate >/dev/null; then
    echo "awake|caffeinate -is"
  fi
  if grep -q '^STATUS_TOKEN=.' .env 2>/dev/null; then
    echo "web|$PY -m uvicorn app:app --host 127.0.0.1 --port $PORT"
  fi
  if grep -q '^TELEGRAM_BOT_TOKEN=.' .env 2>/dev/null; then
    echo "poll|$PY -m scripts.telegram_poll"
  fi
}

alive() { [ -f ".run/$1.pid" ] && kill -0 "$(cat ".run/$1.pid")" 2>/dev/null; }

case "${1:-}" in
  start)
    if ! redis-cli ping >/dev/null 2>&1; then
      redis-server --daemonize yes >/dev/null
    fi
    procs | while IFS='|' read -r name cmd; do
      if alive "$name"; then echo "$name: already running"; continue; fi
      nohup $cmd >> "logs/$name.log" 2>&1 &
      echo $! > ".run/$name.pid"
      echo "$name: started"
    done
    if alive web; then
      url=$(tailscale serve status 2>/dev/null | grep -o 'https://[^ ]*' | head -1 || true)
      echo "upload page: ${url:-http://localhost:$PORT}/upload"
    fi
    ;;
  stop)
    procs | while IFS='|' read -r name _; do
      if alive "$name"; then kill "$(cat ".run/$name.pid")"; echo "$name: stopped"; fi
      rm -f ".run/$name.pid"
    done
    ;;
  status)
    redis-cli ping >/dev/null 2>&1 && echo "redis: up" || echo "redis: down"
    procs | while IFS='|' read -r name _; do
      alive "$name" && echo "$name: up" || echo "$name: down"
    done
    ;;
  watch)
    down=$("$0" status | grep ': down' | cut -d: -f1 | paste -sd, - || true)
    if [ -n "$down" ]; then
      "$0" start >/dev/null
      msg="$down mati, sudah dinyalakan ulang"
      echo "$(date '+%F %T') $msg" >> logs/watchdog.log
      osascript -e "display notification \"$msg\" with title \"Clipper\"" >/dev/null 2>&1 || true
    fi
    ;;
  watch-install)
    # AbandonProcessGroup keeps restarted workers alive after the check exits; launchd's PATH lacks Homebrew (ffmpeg, redis).
    cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array><string>/bin/bash</string><string>$PWD/scripts/run.sh</string><string>watch</string></array>
  <key>StartInterval</key><integer>300</integer>
  <key>RunAtLoad</key><true/>
  <key>AbandonProcessGroup</key><true/>
  <key>EnvironmentVariables</key><dict><key>PATH</key><string>$PATH</string></dict>
  <key>StandardErrorPath</key><string>$PWD/logs/watchdog.err</string>
</dict>
</plist>
EOF
    launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || true
    launchctl bootstrap "gui/$(id -u)" "$PLIST"
    echo "watchdog: installed, checks every 5 minutes"
    ;;
  watch-remove)
    launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null || true
    rm -f "$PLIST"
    echo "watchdog: removed"
    ;;
  *) echo "usage: scripts/run.sh start|stop|status|watch|watch-install|watch-remove"; exit 1 ;;
esac
