#!/bin/bash
# IPFS daemon, 5 yetkili servisi (9001-9005) ve API'yi (8000) arka planda başlatır.
# Kullanım: bash scripts/start_services.sh        Durdurma: bash scripts/start_services.sh stop
cd "$(dirname "$0")/.."
ROOT=$(pwd)
PY="$ROOT/.venv/bin"
IPFS=$(command -v ipfs || echo "$HOME/.local/bin/ipfs")
LOGS="$ROOT/logs"
mkdir -p "$LOGS"

up() { ss -ltn | grep -q ":$1 "; }

# Desenler ^ ile başlar: yalnızca sunucu süreçleri eşleşir, bu komutu içeren kabuklar değil
PATTERNS=("^[^ ]*python[0-9.]* [^ ]*uvicorn authority:app" "^[^ ]*python[0-9.]* api\.py" "^[^ ]*ipfs daemon")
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
[ -f redactable/data/pub.json ] || { echo "HATA: Trapdoor anahtarı yok. Önce: cd redactable && ../.venv/bin/python dealer.py --bits 2048"; exit 1; }

if up 5001; then echo "IPFS zaten çalışıyor"; else
  nohup "$IPFS" daemon --offline > "$LOGS/ipfs.log" 2>&1 < /dev/null &
  echo "IPFS başlatıldı"
fi

for i in 1 2 3 4 5; do
  if up $((9000 + i)); then continue; fi
  # exec: arada bash kalmasın (yoksa çıktı borusu açık kalır ve betik bitmez)
  (cd redactable && AUTH_ID=$i exec nohup "$PY/uvicorn" authority:app --port $((9000 + i)) \
     --log-level warning > "$LOGS/authority_$i.log" 2>&1 < /dev/null) &
done
echo "Yetkili servisleri 9001-9005"

# API IPFS'e bağlanana kadar bekle
for _ in $(seq 1 20); do up 5001 && break; sleep 1; done
if up 8000; then
  echo "UYARI: API zaten çalışıyor (eski kodla olabilir). Kod değiştiyse önce: bash scripts/start_services.sh stop"
else
  PYTHONUNBUFFERED=1 nohup "$PY/python" api.py > "$LOGS/api.log" 2>&1 < /dev/null &
  echo "API başlatıldı (log: logs/api.log)"
fi

all_up() { for p in 5001 9001 9002 9003 9004 9005 8000; do up $p || return 1; done; }
for _ in $(seq 1 30); do all_up && break; sleep 1; done
for p in 5001 9001 9002 9003 9004 9005 8000; do
  up $p && echo "  ✅ port $p" || echo "  ❌ port $p (logs/ klasörüne bakın)"
done
