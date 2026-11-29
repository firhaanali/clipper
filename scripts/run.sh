#!/usr/bin/env bash
# Local process manager: scripts/run.sh start|stop|status
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p logs .run
PY=.venv/bin/python
CELERY=.venv/bin/celery

procs() {
  echo "worker|$CELERY -A sebar.celery_app worker -Q heavy,light,celery --loglevel=info --concurrency=2"
  echo "beat|$CELERY -A sebar.celery_app beat --loglevel=info --schedule .run/celerybeat-schedule"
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
  *) echo "usage: scripts/run.sh start|stop|status"; exit 1 ;;
esac
