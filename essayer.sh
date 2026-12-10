#!/usr/bin/env bash
# Lance l'appli en local (Mac) et la tient à jour toute seule :
# toutes les 15 s, récupère les nouveautés de GitHub ; uvicorn se relance dès qu'un fichier change.
# Usage : ./essayer.sh        (Ctrl+C pour arrêter)
set -euo pipefail
cd "$(dirname "$0")"
PORT=${PORT:-8000}
export STATION_DATA=${STATION_DATA:-/tmp/atelier}

[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt

(
  while sleep 15; do
    avant=$(git rev-parse HEAD)
    if git pull -q --ff-only 2>/dev/null && [ "$(git rev-parse HEAD)" != "$avant" ]; then
      echo "↻ $(date +%H:%M:%S) mise à jour : $(git log -1 --format=%s)"
      .venv/bin/pip install -q -r requirements.txt
      touch app/main.py   # force la relance même si seuls le HTML/CSS/JS ont changé
    fi
  done
) &
SURVEILLANCE=$!
trap 'kill $SURVEILLANCE 2>/dev/null' EXIT

echo "Appli : http://localhost:$PORT   ·   iPhone : http://$(scutil --get LocalHostName 2>/dev/null || hostname).local:$PORT"
.venv/bin/uvicorn app.main:app --host 0.0.0.0 --port "$PORT" --reload --reload-dir app
