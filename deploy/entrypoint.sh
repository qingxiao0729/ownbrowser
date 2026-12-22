#!/usr/bin/env bash
set -euo pipefail

PIDS=()

cleanup() {
  for pid in "${PIDS[@]:-}"; do
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
      kill -TERM "$pid" 2>/dev/null || true
    fi
  done
  wait 2>/dev/null || true
}

trap cleanup SIGTERM SIGINT

DISPLAY_MODE="${OB_DISPLAY_MODE:-headless}"
SCREEN_SIZE="${OB_SCREEN_SIZE:-1920x1080}"
NOVNC_PORT="${OB_NOVNC_PORT:-6080}"
PORT="${OB_PORT:-8765}"

if [ "$DISPLAY_MODE" = "xvfb" ]; then
  export DISPLAY=:99
  export OB_DISPLAY=:99
  export OB_HEADLESS="${OB_HEADLESS:-off}"

  rm -f /tmp/.X99-lock /tmp/.X11-unix/X99
  Xvfb :99 -screen 0 "${SCREEN_SIZE}x24" -ac +extension GLX +render -noreset &
  PIDS+=("$!")

  for _ in $(seq 1 50); do
    if [ -S /tmp/.X11-unix/X99 ]; then
      break
    fi
    sleep 0.1
  done

  fluxbox >/dev/null 2>&1 &
  PIDS+=("$!")

  if [ -n "${OB_VNC_PASSWORD:-}" ]; then
    x11vnc -display :99 -rfbport 5900 -forever -shared -passwd "${OB_VNC_PASSWORD}" >/dev/null 2>&1 &
    PIDS+=("$!")
  else
    echo "[warn] OB_VNC_PASSWORD is empty; binding x11vnc to localhost only (-nopw -localhost)." >&2
    x11vnc -display :99 -rfbport 5900 -forever -shared -nopw -localhost >/dev/null 2>&1 &
    PIDS+=("$!")
  fi

  websockify --web /usr/share/novnc "${NOVNC_PORT}" 127.0.0.1:5900 >/dev/null 2>&1 &
  PIDS+=("$!")
  echo "[cloud] Xvfb (${SCREEN_SIZE}) + noVNC ready on port ${NOVNC_PORT}"
else
  export OB_HEADLESS="${OB_HEADLESS:-new}"
  echo "[cloud] Running in headless mode (OB_HEADLESS=${OB_HEADLESS})"
fi

python3 -m ob serve --host 0.0.0.0 --port "${PORT}" "$@" &
OB_PID="$!"
PIDS+=("$OB_PID")

wait "$OB_PID"
