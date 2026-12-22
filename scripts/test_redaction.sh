#!/bin/bash
# Uçtan uca test: ruhsat ver -> IPFS -> redakte zincir -> 3/5 onaylı belge düzeltme -> eski CID silindi mi.
# TPCH defterinde ayrıca: politikaya uymayan kullanıcı reddedilir, düzelten kişi kayda geçer.
# Önce: bash scripts/start_services.sh      Kullanım: bash scripts/test_redaction.sh
cd "$(dirname "$0")/.."
PY=.venv/bin/python
IPFS=$(command -v ipfs || echo "$HOME/.local/bin/ipfs")
API=http://127.0.0.1:8000
TMP=$(mktemp -d)
LIC="2026-KON-T$(date +%m%d%H%M%S)"     # her çalıştırmada yeni test ruhsatı
PASS=0; FAIL=0

ok()   { echo "  ✅ $1"; PASS=$((PASS + 1)); }
bad()  { echo "  ❌ $1"; FAIL=$((FAIL + 1)); }
check() { if [ "$1" = "$2" ]; then ok "$3"; else bad "$3 (beklenen $2, gelen $1)"; fi; }
json() { $PY -c "import sys,json; d=json.load(sys.stdin); print($1)"; }
step() { echo; echo "── $1"; }

# Hazırlık
for p in 5001 8000 9000 9100 9001 9002 9003 9004 9005; do
  ss -ltn | grep -q ":$p " || { echo "Port $p kapalı. Önce: bash scripts/start_services.sh"; exit 1; }
done
$PY - "$TMP" <<'EOF'
import sys
# Tek sayfalık en küçük geçerli PDF (dış kütüphane gerekmez)
def pdf(text):
    stream = f"BT /F1 14 Tf 40 100 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 600 200] /Contents 4 0 R "
            b"/Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    out += b"".join(b"%010d 00000 n \n" % o for o in offs)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return out
for name, text in [("orig", "Adres: YANLIS ADRES, Selcuklu"), ("fixed", "Adres: Ardicli Mah., Selcuklu")]:
    open(f"{sys.argv[1]}/{name}.pdf", "wb").write(pdf(text))
EOF
login() { curl -s -X POST -F username=$1 -F password=$2 $API/api/login | json "d['token']"; }
ADMIN=$(login admin admin123); OFFICER=$(login zabita zabita123)
HOLDER=$($PY -c "from eth_account import Account; print(Account.create().address)")  # test cüzdanı
echo "Test ruhsatı: $LIC"

step "1) Ruhsat ver (PDF şifrelenip IPFS'e yüklenir)"
R=$(curl -s -X POST $API/api/issue -F license_id=$LIC -F license_type=Restoran -F "owner_name=Test Sahibi" \
  -F "business_name=Test Cafe" -F "address=YANLIS ADRES" -F citizen_id=12345678901 -F region=Selçuklu \
  -F issue_date=2026-01-01 -F expiry_date=2030-01-01 -F holder_id=$HOLDER -F token=$ADMIN -F pdf_file=@$TMP/orig.pdf)
OLD_CID=$(echo "$R" | json "d['data']['ipfs_hash']")
[ -n "$OLD_CID" ] && ok "ipfs_hash dolu: $OLD_CID" || bad "ipfs_hash boş: $R"
$IPFS pin ls --type=recursive | grep -q "$OLD_CID" && ok "CID IPFS'te pinli" || bad "CID pinli değil"
DB_CID=$($PY -c "
import json, config
print(next(x['ipfs_hash'] for x in json.load(open(config.CREDENTIALS_FILE)) if x['license_id']=='$LIC'))")
check "$DB_CID" "$OLD_CID" "credentials.json'daki ipfs_hash"

chain_info() { $PY -c "
import sys; sys.path.insert(0, 'redactable')
from redactable.backend import get_chain
c = get_chain(); i = c.find('$LIC'); b = c.block(i) if hasattr(c, 'block') else c.blocks[i]
print($1)"; }
BACKEND=$(chain_info "c.backend")
echo "Redakte defteri: $BACKEND"
HASH_BEFORE=$(chain_info "b['hash']")
if [ "$BACKEND" = besu-tpch ]; then
  H1_BEFORE=$(chain_info "b['tpch']['h1']"); H2_BEFORE=$(chain_info "b['tpch']['h2']")
  check "$(chain_info "b['tpch']['creator']")" ayse.yilmaz "Kaydı ihraç eden personel imzalamış (σ_uid)"
fi
[ -n "$HASH_BEFORE" ] && ok "Redakte zincirde blok var (hash ${HASH_BEFORE:0:18}...)" || bad "Zincirde blok yok"

redact() {  # $1 token, $2 gerekçe, $3 yetkililer, $4 TPCH kullanıcısı (ops.) -> HTTP kodu
  curl -s -o $TMP/resp.json -w "%{http_code}" -X POST $API/api/redact -F license_id=$LIC \
    -F "reason=$2" -F authority_ids=$3 -F token=$1 -F "uid=${4:-}" -F pdf_file=@$TMP/fixed.pdf; }

step "2) Yetkisiz istekler reddedilmeli"
check "$(redact "$OFFICER" 'Adres hatasi duzeltme' 1,2,3,4,5)" 403 "Zabıta (officer) -> 403"
check "$(redact bogus 'Adres hatasi duzeltme' 1,2,3,4,5)" 401 "Geçersiz token -> 401"
check "$(redact "$ADMIN" 'x' 1,2,3,4,5)" 403 "Gerekçesiz istek -> 403 (yetkililer onay vermez)"
check "$(redact "$ADMIN" 'Adres hatasi duzeltme' 1,2)" 403 "Sadece 2 yetkili -> 403 (eşik 3)"
echo "     $(json "d['detail']['message'] if isinstance(d['detail'], dict) else d['detail']" < $TMP/resp.json)"
if [ "$BACKEND" = besu-tpch ]; then
  check "$(redact "$ADMIN" 'Adres hatasi duzeltme' 1,2,3,4,5 mehmet.kaya)" 403 "Politikaya uymayan kullanıcı (mehmet.kaya) -> 403"
  check "$(json "d['detail']['stage']" < $TMP/resp.json)" policy "Ret aşaması: politika (kurumlara gidilmedi)"
  check "$(chain_info "b['data']['ipfs_cid']")" "$OLD_CID" "Reddedilen taleplerden sonra kayıt aynı"
fi

step "3) 3/5 onayla belge düzeltme (yetkili 1, 3, 5)"
check "$(redact "$ADMIN" 'Adres hatasi duzeltme' 1,3,5)" 200 "Redaksiyon -> 200"
NEW_CID=$(json "d['new_cid']" < $TMP/resp.json)
echo "     Eski CID: $OLD_CID"
echo "     Yeni CID: $NEW_CID"
echo "     Onaylayan: $(json "d['approved_by']" < $TMP/resp.json)"

step "4) Sonuç doğrulama"
check "$(chain_info "b['hash']")" "$HASH_BEFORE" "Blok hash'i DEĞİŞMEDİ (chameleon hash)"
check "$(chain_info "c.verify_chain()[0]")" True "Zincir bütünlüğü geçerli"
check "$(chain_info "b['data']['ipfs_cid']")" "$NEW_CID" "Zincirdeki CID yeni belgeyi gösteriyor"
if [[ "$BACKEND" == besu* ]]; then
  check "$(chain_info "c.c.call('verifyRecord', i)")" True "Besu sözleşmesi kaydı doğruluyor (verifyRecord)"
  check "$(chain_info "b['version']")" 1 "Kayıt sürümü 1 (eski (r, s) artık geçersiz)"
  echo "     Besu tx: $(json "d['besu']['tx']" < $TMP/resp.json) — $(json "d['besu']['gas_used']" < $TMP/resp.json) gas"
fi
if [ "$BACKEND" = besu-tpch ]; then
  check "$(chain_info "b['tpch']['h1']")" "$H1_BEFORE" "h1 (kurum hash'i) değişmedi"
  check "$(chain_info "b['tpch']['h2']")" "$H2_BEFORE" "h2 (politika hash'i) değişmedi"
  check "$(chain_info "b['tpch']['uid']")" ayse.yilmaz "Düzelten kullanıcı kayıtta (ayse.yilmaz)"
  check "$(chain_info "b['redactions'][-1]['approved_by']")" "[1, 3, 5]" "Onaylayan kurumlar olayda"
fi
$IPFS pin ls --type=recursive | grep -q "$OLD_CID" && bad "Eski CID hâlâ pinli" || ok "Eski CID pinden çıkarıldı"
timeout 5 $IPFS block stat "$OLD_CID" >/dev/null 2>&1 && bad "Eski belge hâlâ IPFS'te" || ok "Eski belge IPFS'ten silindi (GC)"
curl -s -o $TMP/dl.pdf -X POST $API/api/download-pdf -F license_id=$LIC -F token=$ADMIN
cmp -s $TMP/dl.pdf $TMP/fixed.pdf && ok "İndirilen PDF = düzeltilmiş PDF" || bad "İndirilen PDF farklı"

echo; echo "════════ SONUÇ: $PASS başarılı, $FAIL başarısız ════════"
rm -rf "$TMP"
[ $FAIL -eq 0 ]
