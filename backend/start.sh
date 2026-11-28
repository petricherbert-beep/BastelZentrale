#!/usr/bin/env bash
# Startet das PrezoShop-Backend (beendet alten Server auf dem Port zuerst).
cd "$(dirname "$0")" || exit 1
PORT="${PORT:-8799}"
# Alten Prozess auf dem Port beenden, falls vorhanden
if command -v fuser >/dev/null 2>&1; then
  fuser -k "${PORT}/tcp" >/dev/null 2>&1
fi
pkill -f "uvicorn main:app" >/dev/null 2>&1
sleep 1
exec python3 -m uvicorn main:app --host 127.0.0.1 --port "${PORT}" --reload