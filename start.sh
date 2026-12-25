#!/usr/bin/env bash
set -euo pipefail

# Ensure Python output streams immediately to platform logs
export PYTHONUNBUFFERED=1

PORT_VALUE="${PORT:-8000}"

WORKER_PID=""
API_PID=""
SHUTTING_DOWN=0

cleanup() {
  local sig="${1:-TERM}"
  if [ "$SHUTTING_DOWN" -eq 1 ]; then
    return
  fi
  SHUTTING_DOWN=1

  for pid in "$API_PID" "$WORKER_PID"; do
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
      kill -"$sig" "$pid" 2>/dev/null || true
    fi
  done

  # Wait briefly for graceful shutdown, then force-kill any stragglers
  for _ in 1 2 3 4 5; do
    local alive=0
    for pid in "$API_PID" "$WORKER_PID"; do
      if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
        alive=1
      fi
    done
    if [ "$alive" -eq 0 ]; then
      break
    fi
    sleep 1
  done

  for pid in "$API_PID" "$WORKER_PID"; do
    if [ -n "$pid" ] && kill -0 "$pid" 2>/dev/null; then
      kill -KILL "$pid" 2>/dev/null || true
    fi
  done

  # Reap children to prevent zombies/orphans
  for pid in "$API_PID" "$WORKER_PID"; do
    if [ -n "$pid" ]; then
      wait "$pid" 2>/dev/null || true
    fi
  done
}

on_signal() {
  cleanup TERM
  exit 0
}

trap on_signal SIGTERM SIGINT

echo "[start.sh] Starting Voqalize Cortex worker..."
python -m backend.voice.agent_brain &
WORKER_PID=$!

echo "[start.sh] Starting FastAPI server on 0.0.0.0:${PORT_VALUE}..."
python -m uvicorn backend.main:app --host 0.0.0.0 --port "${PORT_VALUE}" --workers 1 &
API_PID=$!

# Monitor both processes; if either exits, shut down the other and return non-zero
EXIT_CODE=0
set +e
wait -n "$WORKER_PID" "$API_PID"
EXIT_CODE=$?
set -e

if ! kill -0 "$WORKER_PID" 2>/dev/null; then
  echo "[start.sh] Voqalize Cortex worker (PID ${WORKER_PID}) exited with code ${EXIT_CODE}." >&2
fi
if ! kill -0 "$API_PID" 2>/dev/null; then
  echo "[start.sh] FastAPI server (PID ${API_PID}) exited with code ${EXIT_CODE}." >&2
fi

cleanup TERM

if [ "$EXIT_CODE" -eq 0 ]; then
  echo "[start.sh] A required service exited unexpectedly (code 0); returning non-zero." >&2
  exit 1
fi
exit "$EXIT_CODE"
