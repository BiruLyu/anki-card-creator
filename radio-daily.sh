#!/bin/bash
# Daily Anki Radio episode (LaunchAgent com.birulyu.anki-radio, 4:00). Extra args go to
# radio.py, e.g. `radio-daily.sh --tomorrow` for a preview. Log: ~/Library/Logs/anki-radio.log
export PATH="/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"
DIR="$(cd "$(dirname "$0")" && pwd)"
OUT="$HOME/Library/Mobile Documents/com~apple~CloudDocs/Anki Radio"
PY="$(ls "$HOME"/.pyenv/shims/python3 /opt/homebrew/bin/python3 /usr/bin/python3 2>/dev/null | head -1)"
MODE="${1:---today}"; NAME="$(date +%F)"
if [ "$MODE" = --tomorrow ]; then NAME="$NAME-preview-tomorrow"; fi
fail() { echo "FAILED: $1"; osascript -e "display notification \"$1\" with title \"Anki Radio failed\""; exit 1; }
echo "== $(date '+%F %T') $MODE"
if [ "$MODE" = --today ]; then sleep 90; fi       # let Anki's day roll over at 4:00
up() { curl -s -m 5 -o /dev/null http://127.0.0.1:8765; }
up || { open -ga Anki; for _ in $(seq 30); do sleep 2; up && break; done; }
up || fail "Anki is not reachable"
"$PY" "$DIR/ankicli.py" sync || echo "sync failed - using the local collection"
"$PY" "$DIR/radio.py" "$MODE" --title "Anki Radio $NAME" --out "$OUT/$NAME.m4a" || fail "Could not build the episode, see anki-radio.log"
# keep 30 days of daily episodes; only touches files named YYYY-MM-DD.m4a
find "$OUT" -maxdepth 1 -name '20[0-9][0-9]-[0-9][0-9]-[0-9][0-9].m4a' -mtime +30 -delete
