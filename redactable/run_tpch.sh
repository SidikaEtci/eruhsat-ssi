#!/bin/bash
# run_authorities.sh + Attribute Authority (9100). Durdurmak: Ctrl+C
# AA anahtarları: data/aa/ (sıfırlamak: rm -rf data/aa data/wallet)
cd "$(dirname "$0")"
trap 'kill 0' EXIT
uvicorn attr_authority:app --port 9100 --log-level warning &
./run_authorities.sh &
wait
