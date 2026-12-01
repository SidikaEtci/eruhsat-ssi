"""TPCH demosu: redaction için hem 3/5 otorite onayı hem politikaya uyan kullanıcı gerekir.
Önce:      bash redactable/run_tpch.sh   (bulletin board + 5 otorite + attribute authority)
Calistir:  python redactable/demo_tpch.py"""
import copy

import chain_tpch
from attr_authority import DEFAULT_POLICY
from chain import RedactionDenied
from chain_tpch import PolicyDenied, TpchChain, Wallet

chain_tpch.CHAIN_FILE = chain_tpch.DATA / "demo_chain_tpch.json"  # gerçek defter sıfırlanmaz
short = lambda x: x[:14] + "..."  # noqa: E731

print("0) Kullanıcılar AA'ya kayıt olur (σ_uid) ve öznitelik anahtarı alır:")
w = {uid: Wallet.enroll(uid) for uid in ("ayse.yilmaz", "mehmet.kaya", "zeynep.demir")}
for uid, x in w.items():
    print(f"   {uid:13s} -> {x.attrs}")
print(f"   Kayıt politikası: {DEFAULT_POLICY}")

c = TpchChain(reset=True)
c.add_block({"license_id": "2026-KON-001", "business": "Tekinler Cafe", "address": "YANLIS ADRES, Selcuklu"},
            DEFAULT_POLICY, w["ayse.yilmaz"])
c.add_block({"license_id": "2026-KON-002", "business": "Meram Kebap", "address": "Meram, Konya"},
            DEFAULT_POLICY, w["ayse.yilmaz"])
print("\n1) Zincir:", c.verify_chain()[1])

b = c.blocks[0]
before = copy.deepcopy(b)
new_data = {**b["data"], "address": "Ardicli Mah., Selcuklu"}

print("\n2) Yetkisiz degisiklik (veriyi dogrudan ezmek):")
bak = copy.deepcopy(c.blocks)
c.blocks[0]["data"]["address"] = "SAHTE"
print("   ->", c.verify_chain()[1])
c.blocks = bak

print("\n3) mehmet.kaya (yalnızca BELEDIYE) dener, 5 otorite hazır:")
try:
    c.redact(0, new_data, "Adres hatasi duzeltme", w["mehmet.kaya"])
except PolicyDenied as e:
    print("   -> REDDEDILDI (politika):", e)

print("\n4) ayse.yilmaz (politikaya uyar) dener, ama yalnızca otorite 1 ve 2 erişilebilir:")
try:
    c.redact(0, new_data, "Adres hatasi duzeltme", w["ayse.yilmaz"], authority_ids=(1, 2))
except RedactionDenied as e:
    print("   -> REDDEDILDI (eşik):", e)

print("\n5) ayse.yilmaz + otoriteler 1, 3, 5:")
c.redact(0, new_data, "Adres hatasi duzeltme", w["ayse.yilmaz"], authority_ids=(1, 3, 5))
b = c.blocks[0]
for k in ("h1", "h2"):
    print(f"   {k} once/sonra: {short(before['tpch'][k])} / {short(b['tpch'][k])}",
          "(AYNI)" if b["tpch"][k] == before["tpch"][k] else "(DEGISTI!)")
print("   blok hash   :", short(b["hash"]), "(AYNI)" if b["hash"] == before["hash"] else "(DEGISTI!)")
print("   r1, r2      : yeni" if (b["tpch"]["r1"], b["tpch"]["r2"]) != (before["tpch"]["r1"], before["tpch"]["r2"])
      else "   r1, r2      : degismedi")
print("   veri        :", b["data"]["address"])
red = b["redactions"][-1]
print(f"   kayit       : degistiren={red['modifier']}, onaylayan={red['approved_by']}, '{red['reason']}'")
print("   Zincir      :", c.verify_chain()[1])
