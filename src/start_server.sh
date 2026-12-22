#!/bin/bash
# Запускає локальний сервер програми (якщо ще не запущений) і відкриває його в браузері.
RES="$(cd "$(dirname "$0")" && pwd)"; [ -f "$RES/dashboard.py" ] || RES="$(cd "$(dirname "$0")/../Resources" && pwd)"
STATE="$HOME/Library/Application Support/Pixel Backup"
PORT=8777
mkdir -p "$STATE"
# інша папка даних (напр. перенесений старий бекап) — шлях у файлі data_dir
if [ -f "$STATE/data_dir" ]; then D="$(cat "$STATE/data_dir")"; [ -d "$D" ] && STATE="$D"; fi
PY=/usr/bin/python3
if ! "$PY" -c 'import sys' >/dev/null 2>&1; then
  osascript -e 'display dialog "Для роботи потрібен Python 3 з Command Line Tools від Apple. Зараз macOS запропонує їх встановити — після встановлення відкрийте програму ще раз." buttons {"OK"} default button 1 with title "Pixel Backup"'
  xcode-select --install >/dev/null 2>&1
  exit 0
fi
# порт може займати інша програма: наша відповідь завжди має state_dir
OURS=$(curl -s -m 20 "http://127.0.0.1:$PORT/api/setup")
if [ -n "$OURS" ] && ! grep -q state_dir <<<"$OURS"; then exit 3; fi
if [ -z "$OURS" ] && lsof -nP -iTCP:$PORT -sTCP:LISTEN >/dev/null 2>&1 && ! curl -s -m 20 "http://127.0.0.1:$PORT/api/setup" | grep -q state_dir; then exit 3; fi
if [ -z "$OURS" ]; then
  # журнал сервера не росте безмежно: старий — в архів (одна копія)
  [ -f "$STATE/server.txt" ] && [ "$(stat -f %z "$STATE/server.txt")" -gt 2000000 ] && mv -f "$STATE/server.txt" "$STATE/server.old.txt"
  cd "$RES"
  PB_STATE="$STATE" PB_PORT=$PORT nohup "$PY" "$RES/dashboard.py" >>"$STATE/server.txt" 2>&1 &
  for i in $(seq 1 40); do curl -s -o /dev/null "http://127.0.0.1:$PORT/api/setup" && break; sleep 0.25; done
fi
[ -z "$PB_NO_BROWSER" ] && open "http://127.0.0.1:$PORT/"
exit 0
