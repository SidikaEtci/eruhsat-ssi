#!/bin/bash
# Bulletin board (9000) + 5 yetkili servisi (9001-9005). Durdurmak: Ctrl+C
# Dealer yok: data/shares/ boşsa yetkililer açılışta GJKR DKG ile anahtar üretir.
# Sıfırdan kurulum: rm -rf data/shares data/pub.json data/chain.json
cd "$(dirname "$0")"
trap 'kill 0' EXIT
export DKG_SESSION="setup-$(date +%s)"
uvicorn board:app --port 9000 --log-level warning &
for i in 1 2 3 4 5; do
  AUTH_ID=$i uvicorn authority:app --port $((9000 + i)) --log-level warning &
done
wait
