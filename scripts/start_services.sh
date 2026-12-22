#!/bin/bash
# IPFS daemon, 5 yetkili servisi (9001-9005), öznitelik otoritesi (9100)
# ve API'yi (8000) arka planda başlatır.
# Redakte defteri: TpchLedger kuruluysa Besu üzerinde TPCH (~/besu-qbft/start.sh ile ağ ayakta olmalı), değilse dosya.
# DKG duyuruları da Besu'dadır (DkgBoard; yoksa burada kurulur). Dosya defterinde HTTP pano (9000) kullanılır.
# Kullanım: bash scripts/start_services.sh        Durdurma: bash scripts/start_services.sh stop
cd "$(dirname "$0")/.."
ROOT=$(pwd)
PY="$ROOT/.venv/bin"
IPFS=$(command -v ipfs || echo "$HOME/.local/bin/ipfs")
LOGS="$ROOT/logs"
mkdir -p "$LOGS"

up() { ss -ltn | grep -q ":$1 "; }

# Desenler ^ ile başlar: yalnızca sunucu süreçleri eşleşir, bu komutu içeren kabuklar değil
PATTERNS=("^[^ ]*python[0-9.]* [^ ]*uvicorn (authority|board|attr_authority):app" "^[^ ]*python[0-9.]* api\.py" "^[^ ]*ipfs daemon")
running() { for pat in "${PATTERNS[@]}"; do pgrep -f "$pat"; done; }

if [ "$1" = "stop" ]; then
  for pat in "${PATTERNS[@]}"; do pkill -f "$pat"; done
  for _ in $(seq 1 10); do [ -z "$(running)" ] && break; sleep 1; done
  if [ -n "$(running)" ]; then          # SIGTERM yetmediyse zorla kapat
    for pat in "${PATTERNS[@]}"; do pkill -9 -f "$pat"; done
    sleep 1
  fi
  if [ -n "$(running)" ]; then
    echo "HATA: bazı servisler kapanmadı:"; ps -o pid,args -p "$(running | paste -sd,)"; exit 1
  fi
  echo "Servisler durduruldu."; exit 0
fi

[ -x "$PY/python" ] || { echo "HATA: .venv yok. Önce: python3 -m venv .venv && .venv/bin/pip install -r requirements.txt requests"; exit 1; }
[ -f redactable/data/pub.json ] || { echo "HATA: DKG anahtarı yok. Önce: cd redactable && ./run_authorities.sh (ilk açılışta GJKR DKG çalışır)"; exit 1; }

if [ -f redactable/data/besu/tpch_deployment.json ] && [ "${REDACTABLE_BACKEND:-auto}" != "file" ]; then
  RPC=${BESU_RPC:-http://127.0.0.1:8545}
  curl -s -m 3 -X POST -H 'content-type: application/json' \
    --data '{"jsonrpc":"2.0","method":"eth_blockNumber","params":[],"id":1}' "$RPC" | grep -q result \
    || { echo "HATA: Besu düğümüne ulaşılamadı ($RPC). Önce: bash ~/besu-qbft/start.sh"; exit 1; }
  echo "Redakte defteri: TPCH, Besu ($RPC)"
  export DKG_BOARD=besu
  PORTS="5001 9001 9002 9003 9004 9005 9100 8000"
else
  export DKG_BOARD=http
  PORTS="5001 9000 9001 9002 9003 9004 9005 9100 8000"
  echo "Redakte defteri: dosya (redactable/data/chain.json)"
fi

if up 5001; then echo "IPFS zaten çalışıyor"; else
  nohup "$IPFS" daemon --offline > "$LOGS/ipfs.log" 2>&1 < /dev/null &
  echo "IPFS başlatıldı"
fi

if [ "$DKG_BOARD" = http ] && ! up 9000; then  # Besu'suz geliştirme: bellek içi yayın kanalı
  (cd redactable && exec nohup "$PY/uvicorn" board:app --port 9000 \
     --log-level warning > "$LOGS/board.log" 2>&1 < /dev/null) &
fi
for i in 1 2 3 4 5; do
  if up $((9000 + i)); then continue; fi
  # exec: arada bash kalmasın (yoksa çıktı borusu açık kalır ve betik bitmez)
  (cd redactable && AUTH_ID=$i exec nohup "$PY/uvicorn" authority:app --port $((9000 + i)) \
     --log-level warning > "$LOGS/authority_$i.log" 2>&1 < /dev/null) &
done
if [ "$DKG_BOARD" = besu ]; then  # kurumlar açılınca hesaplarını sorar; pano kuruluysa dokunmaz
  (cd redactable && "$PY/python" besu_dkg.py deploy) || { echo "HATA: DKG panosu kurulamadı (logs/authority_*.log)"; exit 1; }
fi
if ! up 9100; then  # TPCH: kullanıcı kaydı, öznitelik anahtarları, zincirdeki kullanıcı dizini
  (cd redactable && exec nohup "$PY/uvicorn" attr_authority:app --port 9100 \
     --log-level warning > "$LOGS/attr_authority.log" 2>&1 < /dev/null) &
fi
echo "Yetkili servisleri 9001-9005, öznitelik otoritesi 9100"

# API IPFS'e bağlanana kadar bekle
for _ in $(seq 1 20); do up 5001 && break; sleep 1; done
if up 8000; then
  echo "UYARI: API zaten çalışıyor (eski kodla olabilir). Kod değiştiyse önce: bash scripts/start_services.sh stop"
else
  PYTHONUNBUFFERED=1 nohup "$PY/python" api.py > "$LOGS/api.log" 2>&1 < /dev/null &
  echo "API başlatıldı (log: logs/api.log)"
fi

all_up() { for p in $PORTS; do up $p || return 1; done; }
for _ in $(seq 1 30); do all_up && break; sleep 1; done
for p in $PORTS; do
  up $p && echo "  ✅ port $p" || echo "  ❌ port $p (logs/ klasörüne bakın)"
done
