import copy
import chain
from chain import RedactableChain
import tch

# Demo ayrı dosyada çalışır; gerçek ruhsat zinciri (chain.json) sıfırlanmaz
chain.CHAIN_FILE = chain.DATA / "demo_chain.json"

short = lambda x: x[:14] + "..."
c = RedactableChain(reset=True)
c.add_block({"license_id": "2026-KON-001", "business": "Tekinler Cafe", "address": "YANLIS ADRES, Selcuklu"})
c.add_block({"license_id": "2026-KON-002", "business": "Meram Kebap", "address": "Meram, Konya"})
c.add_block({"license_id": "2026-KON-003", "business": "Karatay Pide", "address": "Karatay, Konya"})
print("1) Zincir:", c.verify_chain()[1])

b = c.blocks[0]
h_before, r_before, s_before = b["hash"], b["r"], b["s"]
print("\n2) Yetkisiz degisiklik (veriyi dogrudan ezmek):")
bak = copy.deepcopy(c.blocks)
c.blocks[0]["data"]["address"] = "SAHTE"
print("  ->", c.verify_chain()[1])
c.blocks = bak

print("\n3) Sadece 2 onayla redaksiyon (esik 3):")
try:
    c.redact(0, {**b["data"], "address": "Ardicli Mah., Selcuklu"}, "Adres duzeltme", [1, 2])
except ValueError as e:
    print("  -> REDDEDILDI:", e)

print("\n4) Gerekcesiz istek (yetkili 3 onay vermez):")
try:
    c.redact(0, {**b["data"], "address": "x"}, "", [1, 2, 3])
except RuntimeError as e:
    print("  -> REDDEDILDI:", e)

print("\n5) 3 onayla redaksiyon (yetkililer 1, 3, 5):")
c.redact(0, {**b["data"], "address": "Ardicli Mah., Selcuklu"}, "Adres hatasi duzeltme", [1, 3, 5])
b = c.blocks[0]
print("  hash once :", short(h_before))
print("  hash sonra:", short(b["hash"]), "(AYNI)" if b["hash"] == h_before else "(DEGISTI!)")
print("  r once    :", short(r_before))
print("  r sonra   :", short(b["r"]), "(yeni)")
print("  s once    :", short(s_before))
print("  s sonra   :", short(b["s"]), "(yeni)")
print("  veri      :", b["data"]["address"])
print("  kayit     :", b["redactions"][0]["approved_by"], b["redactions"][0]["reason"])
print("  Zincir    :", c.verify_chain()[1])
