"""TPCH demosu, Besu üzerinde. Redaction için sözleşme beş koşulu birlikte doğrular:
h1 çakışması (3/5 kurum), h2 çakışması (politikayı sağlayan kullanıcı), σ_uid (kim yaptı),
kaynak imzası (yeni belgeyi düzenleyen kurum) ve en az 3 kurumun onay imzası.
Senaryo: ruhsat sahibi Ali, ruhsatındaki yanlış adresin düzeltilmesini ister.
Önce:      bash ~/besu-qbft/start.sh && bash scripts/start_services.sh
           python redactable/besu_tpch.py deploy       (bir kez; sözleşme değiştiyse deploy --force)
Çalıştır:  python redactable/demo_tpch_besu.py"""
import time

import besu_rpc
import kanit
import kaynak
from attr_authority import policy_for
from besu_common import b256
from besu_tpch import BesuTpchChain, PolicyDenied, RedactionDenied, Wallet

short = lambda x: x[:14] + "…"  # noqa: E731
lid = f"2026-KON-B{time.strftime('%m%d%H%M%S')}"  # her çalıştırmada yeni ruhsat
REASON = "Adres yanlis yazilmis, tapu kaydina gore duzeltme"

c = BesuTpchChain()
print(f"TpchLedger {c.dep['address']} (Besu, zincir {c.chain_id})")

print("\n0) Kullanıcılar: AA'ya kayıt (σ_uid), öznitelik anahtarı; pk_uid'yi zincire AA yazar")
w = {uid: Wallet.enroll(uid) for uid in ("ayse.yilmaz", "mehmet.kaya", "zeynep.demir", "ali.sahip")}
for uid in w:
    c.ensure_user(uid)

print(f"\n1) ayse.yilmaz (belediye) ruhsat kaydı ekler: {lid}")
b = c.add_license_record(lid, "QmYanlisBelge", "aa" * 32, w["ayse.yilmaz"])
idx = b["block_number"]
print(f"   kayıt {idx}, bağ {short(b['hash'])}, {b['besu']['gas_used']} gas")
print(f"   kayda özel politika: {policy_for(lid)}")
before = c.block(idx)

print("\n2) Belediye, Ali'nin bu ruhsatın sahibi olduğunu imzalar; AA Ali'ye SAHIP_ özniteliği verir")
c._aa("POST", "/owner", kaynak.owner_cert(lid, "ali.sahip"))
w["ali.sahip"] = Wallet.enroll("ali.sahip", refresh=True)
for uid, x in w.items():
    print(f"   {uid:13s} {x.attrs}")

print("\n3) Eski (r, s) ile doğrudan değiştirme denemesi (trapdoor yok):")
t = c._hashes(idx)
try:
    c.c.transact(c.account, c.chain_id, "redact", idx,
                 ("QmSahte", "00", t["r1"], t["s1"], t["r2"], t["s2"], "ayse.yilmaz", (b256(2), b256(1)),
                  b"\x00" * 32, 1, ("DUZELTILMIS_RUHSAT", "BELEDIYE", (b256(2), b256(1))), []))
except besu_rpc.Reverted as e:
    print("   -> SÖZLEŞME REDDETTİ:", e)

print("\n4) mehmet.kaya (belediye personeli, düzeltme yetkisi yok) dener:")
try:
    c.redact_license_record(lid, "QmDogruBelge", "bb" * 32, REASON, w["mehmet.kaya"],
                            source=c.sign_source(lid, "QmDogruBelge", "bb" * 32))
except PolicyDenied as e:
    print("   -> REDDEDİLDİ (politika, kurumlara gidilmedi):", e)

print("\n5) Ali kendi hazırladığı belgeyi 'BELEDIYE imzalı' diye sunar (uyduruk belge):")
fake_d = kanit.source_digest(c.chain_id, c.dep["address"], lid, "DUZELTILMIS_RUHSAT", "ee" * 32, "QmUyduruk")
fake = {"org": "BELEDIYE", "doc_type": "DUZELTILMIS_RUHSAT",
        **kanit.sig_hex(kanit.schnorr_sign(w["ali.sahip"].user, fake_d))}
try:
    c.redact_license_record(lid, "QmUyduruk", "ee" * 32, REASON, w["ali.sahip"], source=fake)
except RedactionDenied as e:
    print("   -> KURUMLAR REDDETTİ:", e.decisions[0]["detail"])

print("\n6) Belediye doğru belgeyi imzalar; Ali gönderir, yalnızca kurum 1 ve 2 ulaşılabilir:")
src = c.sign_source(lid, "QmDogruBelge", "bb" * 32)  # BELEDIYE · DUZELTILMIS_RUHSAT
try:
    c.redact_license_record(lid, "QmDogruBelge", "bb" * 32, REASON, w["ali.sahip"], authority_ids=(1, 2), source=src)
except (RedactionDenied, RuntimeError) as e:
    print("   -> REDDEDİLDİ (eşik):", e)

print("\n7) Ali + belediye imzalı belge + kurum 1, 3, 5:")
out = c.redact_license_record(lid, "QmDogruBelge", "bb" * 32, REASON, w["ali.sahip"],
                              authority_ids=(1, 3, 5), source=src)
after = c.block(idx)
for k in ("h1", "h2"):
    print(f"   {k}: {short(before['tpch'][k])} -> {short(after['tpch'][k])}",
          "(AYNI)" if before["tpch"][k] == after["tpch"][k] else "(DEĞİŞTİ!)")
print(f"   bağ: {'AYNI' if before['hash'] == after['hash'] else 'DEĞİŞTİ!'}")
print(f"   CID: {before['data']['ipfs_cid']} -> {after['data']['ipfs_cid']}, sürüm {after['version']}, "
      f"değiştiren {after['tpch']['uid']}, onaylayan {out['approved_by']}, kaynak {out['source']['org']}")
print(f"   Besu tx {short(out['besu']['tx'])}, {out['besu']['gas_used']} gas")

print("\n8) Ali unutulma hakkını kullanır: KVK anonim belgeyi imzalar (kurum 2, 3, 4):")
src = c.sign_source(lid, "", "", "UNUTULMA")  # KVK · ANONIM_BELGE; belge bağlantısı silinir
out = c.redact_license_record(lid, "", "", "KVKK md.7 silme talebi", w["ali.sahip"], authority_ids=(2, 3, 4),
                              reason_type="UNUTULMA", source=src)
after = c.block(idx)
print(f"   CID: '{after['data']['ipfs_cid']}', sürüm {after['version']}, değiştiren {after['tpch']['uid']}, "
      f"kaynak {out['source']['org']}, bağ {'AYNI' if before['hash'] == after['hash'] else 'DEĞİŞTİ!'}")

print("\n9) Bağımsız doğrulama (sözleşmeye güvenmeden, zincir dışında):", c.verify_chain()[1])
for r in after["redactions"]:
    print(f"   düzeltme v{r['version']}: {r['modifier']}, {r['reason_type']}, belge {r['source']['org']}, "
          f"onaylayan {r['approved_by']}, '{r['reason']}'")
