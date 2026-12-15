"""TPCH demosu, Besu üzerinde: redaction için sözleşme üç koşulu birlikte doğrular:
h1 çakışması (3/5 kurum), h2 çakışması (politikayı sağlayan kullanıcı), σ_uid (kim yaptı).
Önce:      bash ~/besu-qbft/start.sh && bash scripts/start_services.sh
           python redactable/besu_tpch.py deploy       (bir kez)
Çalıştır:  python redactable/demo_tpch_besu.py"""
import time

import besu_rpc
from attr_authority import DEFAULT_POLICY
from besu_common import b256
from besu_tpch import BesuTpchChain, PolicyDenied, RedactionDenied, Wallet

short = lambda x: x[:14] + "…"  # noqa: E731
lid = f"2026-KON-B{time.strftime('%m%d%H%M%S')}"  # her çalıştırmada yeni ruhsat

c = BesuTpchChain()
print(f"TpchLedger {c.dep['address']} (Besu, zincir {c.chain_id})")

print("\n0) Kullanıcılar: AA'ya kayıt (σ_uid), öznitelik anahtarı; pk_uid'yi zincire AA yazar")
w = {uid: Wallet.enroll(uid) for uid in ("ayse.yilmaz", "mehmet.kaya", "zeynep.demir")}
for uid, x in w.items():
    c.ensure_user(uid)
    print(f"   {uid:13s} {x.attrs}")
print(f"   Kayıt politikası: {DEFAULT_POLICY}")

print(f"\n1) ayse.yilmaz ruhsat kaydı ekler: {lid}")
b = c.add_license_record(lid, "QmYanlisBelge", "aa" * 32, w["ayse.yilmaz"])
idx = b["block_number"]
print(f"   kayıt {idx}, bağ {short(b['hash'])}, {b['besu']['gas_used']} gas")
before = c.block(idx)

print("\n2) Eski (r, s) ile doğrudan değiştirme denemesi (trapdoor yok):")
t = c._hashes(idx)
try:
    c.c.transact(c.account, c.chain_id, "redact", idx,
                 ("QmSahte", "00", t["r1"], t["s1"], t["r2"], t["s2"], "ayse.yilmaz",
                  (b256(2), b256(1)), b"\x00" * 32, []))
except besu_rpc.Reverted as e:
    print("   -> SÖZLEŞME REDDETTİ:", e)

print("\n3) mehmet.kaya (yalnızca BELEDIYE) dener, 5 kurum hazır:")
try:
    c.redact_license_record(lid, "QmDogruBelge", "bb" * 32, "Adres hatasi duzeltme", w["mehmet.kaya"])
except PolicyDenied as e:
    print("   -> REDDEDİLDİ (politika, kurumlara gidilmedi):", e)

print("\n4) ayse.yilmaz (politikaya uyar), yalnızca kurum 1 ve 2:")
try:
    c.redact_license_record(lid, "QmDogruBelge", "bb" * 32, "Adres hatasi duzeltme",
                            w["ayse.yilmaz"], authority_ids=(1, 2))
except (RedactionDenied, RuntimeError) as e:
    print("   -> REDDEDİLDİ (eşik):", e)

print("\n5) ayse.yilmaz + kurum 1, 3, 5:")
out = c.redact_license_record(lid, "QmDogruBelge", "bb" * 32, "Adres hatasi duzeltme",
                              w["ayse.yilmaz"], authority_ids=(1, 3, 5))
after = c.block(idx)
for k in ("h1", "h2"):
    print(f"   {k}: {short(before['tpch'][k])} -> {short(after['tpch'][k])}",
          "(AYNI)" if before["tpch"][k] == after["tpch"][k] else "(DEĞİŞTİ!)")
print(f"   bağ: {'AYNI' if before['hash'] == after['hash'] else 'DEĞİŞTİ!'}, "
      f"r1/r2 yeni: {before['tpch']['r1'] != after['tpch']['r1'] and before['tpch']['r2'] != after['tpch']['r2']}")
print(f"   CID: {before['data']['ipfs_cid']} -> {after['data']['ipfs_cid']}, sürüm {after['version']}, "
      f"değiştiren {after['tpch']['uid']}, onaylayan {out['approved_by']}")
print(f"   Besu tx {short(out['besu']['tx'])}, {out['besu']['gas_used']} gas")

print("\n6) zeynep.demir (KVK) unutulma hakkı: belge bağlantısı silinir (kurum 2, 3, 4):")
out = c.redact_license_record(lid, "", "", "KVKK md.7 silme talebi", w["zeynep.demir"], authority_ids=(2, 3, 4))
after = c.block(idx)
print(f"   CID: '{after['data']['ipfs_cid']}', sürüm {after['version']}, değiştiren {after['tpch']['uid']}, "
      f"bağ {'AYNI' if before['hash'] == after['hash'] else 'DEĞİŞTİ!'}")

print("\n7) Bağımsız doğrulama (sözleşmeye güvenmeden, zincir dışında):", c.verify_chain()[1])
for r in after["redactions"]:
    print(f"   düzeltme v{r['version']}: {r['modifier']}, onaylayan {r['approved_by']}, '{r['reason']}'")
