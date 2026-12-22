#!/bin/bash
# 5 yetkili servisi (9001-9005). Durdurmak: Ctrl+C
# DKG duyuruları Besu'daki DkgBoard sözleşmesine yazılır; önce: bash ~/besu-qbft/start.sh
# Pano sözleşmesi yoksa burada kurulur. Besu'suz geliştirme: DKG_BOARD=http ./run_authorities.sh
# Dealer yok: data/shares/ boşsa yetkililer açılışta GJKR DKG ile anahtar üretir.
# Sıfırdan kurulum: rm -rf data/shares data/pub.json data/chain.json
cd "$(dirname "$0")"
trap 'kill 0' EXIT
export DKG_SESSION="setup-$(date +%s)"
export DKG_BOARD="${DKG_BOARD:-besu}"
[ "$DKG_BOARD" = http ] && uvicorn board:app --port 9000 --log-level warning &
for i in 1 2 3 4 5; do
  AUTH_ID=$i uvicorn authority:app --port $((9000 + i)) --log-level warning &
done
if [ "$DKG_BOARD" = besu ]; then
  python besu_dkg.py deploy || echo "Pano kurulamadı: Besu ağı açık mı? (bash ~/besu-qbft/start.sh) Sonra: python redactable/besu_dkg.py deploy"
fi
wait
