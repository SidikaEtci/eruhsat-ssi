#!/bin/bash
# 5 yetkili servisini 9001-9005 portlarinda baslatir. Durdurmak: Ctrl+C
cd "$(dirname "$0")"
trap 'kill 0' EXIT
for i in 1 2 3 4 5; do
  AUTH_ID=$i uvicorn authority:app --port $((9000 + i)) --log-level warning &
done
wait
