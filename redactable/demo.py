"""Redaction demosu. Önce: bash redactable/run_authorities.sh
Calistir: python redactable/demo.py            (5 otorite açık)
          python redactable/demo.py --kapali 4 (otorite 4'ü önce kapatın: pkill -f "port 9004")"""
import argparse
import copy

import chain
from chain import RedactableChain, RedactionDenied

ap = argparse.ArgumentParser()
ap.add_argument("--kapali", type=int, choices=range(1, 6), help="kapalı otoritenin numarası")
kapali = ap.parse_args().kapali
acik = [i for i in range(1, 6) if i != kapali]

# Demo ayrı dosyada çalışır; gerçek ruhsat zinciri (chain.json) sıfırlanmaz
chain.CHAIN_FILE = chain.DATA / "demo_chain.json"

short = lambda x: x[:14] + "..."
c = RedactableChain(reset=True)
c.add_block({"license_id": "2026-KON-001", "business": "Tekinler Cafe", "address": "YANLIS ADRES, Selcuklu"})
c.add_block({"license_id": "2026-KON-002", "business": "Meram Kebap", "address": "Meram, Konya"})
c.add_block({"license_id": "2026-KON-003", "business": "Karatay Pide", "address": "Karatay, Konya"})
print("1) Zincir:", c.verify_chain()[1])
if kapali:
    print(f"   Otorite {kapali} kapalı: her redaction'da k-DKG onu ~20 sn (10 blok) bekler, sonra onsuz devam eder.")

b = c.blocks[0]
h_before, r_before, s_before = b["hash"], b["r"], b["s"]
print("\n2) Yetkisiz degisiklik (veriyi dogrudan ezmek):")
bak = copy.deepcopy(c.blocks)
c.blocks[0]["data"]["address"] = "SAHTE"
print("  ->", c.verify_chain()[1])
c.blocks = bak

iki = acik[:2]
print(f"\n3) Sadece 2 onayla redaksiyon (yetkililer {iki}, esik 3):")
try:
    c.redact(0, {**b["data"], "address": "Ardicli Mah., Selcuklu"}, "Adres duzeltme", iki)
except ValueError as e:
    print("  -> REDDEDILDI:", e)

print("\n4) Gerekcesiz istek (yetkili 3 onay vermez):")
try:
    c.redact(0, {**b["data"], "address": "x"}, "", acik[:3])
except RuntimeError as e:
    print("  -> REDDEDILDI:", e)

if kapali:  # kapalı otorite önce sorulur ki "ulaşılamadı" görünsün
    ids = [kapali] + acik
    print(f"\n5) Redaksiyon, yetkililere sırayla soruluyor: {ids}")
    try:
        decisions = c.redact(0, {**b["data"], "address": "Ardicli Mah., Selcuklu"},
                             "Adres hatasi duzeltme", ids, strict=False)
    except RedactionDenied as e:
        decisions = e.decisions
    labels = {"approved": "ONAYLADI", "rejected": "REDDETTI", "unreachable": "ULASILAMADI",
              "skipped": "SORULMADI (esik doldu)"}
    for d in decisions:
        print(f"  Yetkili {d['id']}: {labels[d['status']]}")
else:
    print("\n5) 3 onayla redaksiyon (yetkililer 1, 3, 5):")
    c.redact(0, {**b["data"], "address": "Ardicli Mah., Selcuklu"}, "Adres hatasi duzeltme", [1, 3, 5])
b = c.blocks[0]
print("  hash once :", short(h_before))
print("  hash sonra:", short(b["hash"]), "(AYNI)" if b["hash"] == h_before else "(DEGISTI!)")
print("  r once    :", short(r_before))
print("  r sonra   :", short(b["r"]), "(yeni)" if b["r"] != r_before else "(degismedi)")
print("  s once    :", short(s_before))
print("  s sonra   :", short(b["s"]), "(yeni)" if b["s"] != s_before else "(degismedi)")
print("  veri      :", b["data"]["address"])
if b["redactions"]:
    print("  kayit     :", b["redactions"][0]["approved_by"], b["redactions"][0]["reason"])
print("  Zincir    :", c.verify_chain()[1])
