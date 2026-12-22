"""Ali'nin kafesi, baştan sona: ruhsat verilir, cüzdana gider, zabıtaya gösterilir, düzeltilir, askıya alınır.
Ali'nin MetaMask'ı yerine bu betikte üretilen bir anahtar imza atar.
Önce:      bash scripts/start_services.sh
Çalıştır:  .venv/bin/python scripts/demo_wallet.py"""
import sys
import time
from pathlib import Path

import requests
from eth_account import Account
from eth_account.messages import encode_defunct

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
API = "http://127.0.0.1:8000"
LID = f"2026-KON-C{time.strftime('%m%d%H%M%S')}"


def call(method, path, expect=200, **kw):
    r = requests.request(method, API + path, timeout=180, **kw)
    if r.status_code != expect:
        sys.exit(f"HATA {path}: {r.status_code} (beklenen {expect}) {r.text}")
    return r.json()


def check(ok, text):
    print(f"   {'✅' if ok else '❌'} {text}")
    if not ok:
        sys.exit(1)


class MetaMask:
    def __init__(self):
        self.key, self.headers = Account.create(), {}

    def sign(self, message):
        return "0x" + self.key.sign_message(encode_defunct(text=message)).signature.hex().removeprefix("0x")

    def login(self, address=None, expect=200):
        q = call("POST", "/api/wallet/login/challenge", data={"address": address or self.key.address})
        r = call("POST", "/api/wallet/login", expect, data={"nonce": q["nonce"], "signature": self.sign(q["message"])})
        self.headers = {"Authorization": f"Bearer {r.get('token')}"}

    def wallet(self):
        return call("GET", "/api/wallet", headers=self.headers)

    def accept(self):
        offer = next(o for o in self.wallet()["offers"] if o["license_id"] == LID)
        return call("POST", f"/api/wallet/accept/{offer['offer_id']}", headers=self.headers)

    def code(self):
        q = call("POST", "/api/wallet/present/request", data={"license_id": LID}, headers=self.headers)
        return call("POST", "/api/wallet/present", headers=self.headers,
                    data={"nonce": q["nonce"], "signature": self.sign(q["message"])})["code"]

    def ask_correction(self, **fields):
        q = call("POST", "/api/wallet/correction/request", data={"license_id": LID, **fields}, headers=self.headers)
        call("POST", "/api/wallet/correction", headers=self.headers,
             data={"nonce": q["nonce"], "signature": self.sign(q["message"])})


def zabita(code):
    r = call("POST", "/api/wallet/verify", data={"code": code})
    print(f"   zabıta {code}: {r['message']}")
    return r


ali, veli = MetaMask(), MetaMask()
admin = call("POST", "/api/login", data={"username": "admin", "password": "admin123"})["token"]

print(f"1) Belediye {LID} numaralı ruhsatı verir ve Ali'nin cüzdanına gönderir")
call("POST", "/api/issue", files={"pdf_file": ("r.pdf", f"%PDF-1.4 {LID} yanlis adres".encode())}, data={
    "license_id": LID, "license_type": "Cafe Operating License", "owner_name": "Ali Kaya",
    "business_name": "Ali Cafe", "address": "Yanlış Mah. 1", "citizen_id": "12345678901", "region": "Meram",
    "issue_date": "2026-01-01", "expiry_date": "2030-01-01", "holder_id": ali.key.address, "token": admin})

print("2) Veli, Ali'nin cüzdanını açmaya çalışır")
veli.login(address=ali.key.address, expect=401)
check(True, "Veli'nin imzası reddedildi")

print("3) Ali cüzdanını açar ve ruhsatı kabul eder")
ali.login()
right = ali.accept()["owner_right"]
check(ali.wallet()["credentials"][0]["valid"], f"ruhsat cüzdanda, redaction hakkı: {right}")

print("4) Ali ruhsatı zabıtaya gösterir")
code = ali.code()
check(zabita(code)["valid"], "geçerli")
check(not zabita(code)["valid"], "aynı kod ikinci kez kullanılamadı")

print("5) Adres yanlışmış: Ali cüzdanından düzeltme ister, belediye doğru belgeyi imzalar, 3/5 kurum onaylar")
old_code = ali.code()
ali.ask_correction(address="Doğru Mah. 5", note="Kapı numarası yanlış")
pending = call("GET", "/api/corrections", headers={"Authorization": f"Bearer {admin}"})["requests"]
request_id = next(q["request_id"] for q in pending if q["license_id"] == LID)
r = call("POST", f"/api/corrections/{request_id}/approve", data={"token": admin},
         files={"pdf_file": ("r.pdf", f"%PDF-1.4 {LID} dogru adres".encode())})
if right == "granted":
    check(r["modifier"] == ali.key.address.lower(), "zincirde düzelten kişi: Ali")
check(r["chain_valid"] and r["wallet"] == "sent", f"zincir geçerli, onaylayan kurumlar {r['approved_by']}")
check(zabita(old_code)["reason"] == "superseded", "eski kopya geçersiz")
ali.accept()
check(zabita(ali.code())["license"]["address"] == "Doğru Mah. 5", "yeni ruhsatta doğru adres yazıyor")

if right == "granted":
    print("6) Ali'nin redaction hakkı: kaydın şifreli anahtarını kendi özniteliğiyle çözebilir mi?")
    from redactable import abe
    from redactable.backend import get_chain
    from redactable.chain_tpch import Wallet
    chain = get_chain()
    w = Wallet.enroll(ali.key.address.lower())
    x = abe.decrypt(chain.mpk, w.abe_key, abe.ct_from_dict(chain.ciphertext(chain.find(LID))))
    check(bool(x), f"çözebildi, öznitelikleri: {w.attrs}")

print("7) Ruhsat askıya alınır, yeniden açılır")
code = ali.code()
call("POST", "/api/license/status", data={"license_id": LID, "status": "SUSPENDED", "token": admin})
check(zabita(code)["reason"] == "suspended", "askıdaki ruhsat geçersiz")
call("POST", "/api/license/status", data={"license_id": LID, "status": "ACTIVE", "token": admin})
check(zabita(ali.code())["valid"], "yeniden geçerli")

print("8) Unutulma hakkı: kişisel bilgiler ve cüzdandaki kopya silinir")
r = call("POST", "/api/redact", files={"pdf_file": ("r.pdf", f"%PDF-1.4 {LID} anonim".encode())}, data={
    "license_id": LID, "reason": "KVKK silme talebi", "reason_type": "UNUTULMA", "token": admin})
check(r["wallet"] == "removed" and not ali.wallet()["credentials"], "cüzdanda kopya kalmadı")
print("\nDemo tamamlandı.")
