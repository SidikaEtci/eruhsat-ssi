"""Ali'nin kafesi: ruhsat cüzdana gider, yalnızca Ali açar, düzeltilince eski kopya geçersiz olur."""
import json

import pytest
from eth_account import Account
from eth_account.messages import encode_defunct

LID = "2026-KON-001"
YANLIS, DOGRU = b"%PDF yanlis adres", b"%PDF dogru adres"


class MetaMask:
    """Sahibin tarayıcısı: gizli anahtar yalnızca burada."""

    def __init__(self, client):
        self.client, self.key, self.headers = client, Account.create(), {}
        self.address = self.key.address

    def sign(self, message):
        return "0x" + self.key.sign_message(encode_defunct(text=message)).signature.hex().removeprefix("0x")

    def login(self, address=None):
        q = self.client.post("/api/wallet/login/challenge", data={"address": address or self.address}).json()
        r = self.client.post("/api/wallet/login", data={"nonce": q["nonce"], "signature": self.sign(q["message"])})
        if r.status_code == 200:
            self.headers = {"Authorization": "Bearer " + r.json()["token"]}
        return r

    def wallet(self):
        return self.client.get("/api/wallet", headers=self.headers).json()

    def accept(self):
        offer = self.wallet()["offers"][0]["offer_id"]
        return self.client.post(f"/api/wallet/accept/{offer}", headers=self.headers)

    def request(self, lid=LID):
        return self.client.post("/api/wallet/present/request", data={"license_id": lid}, headers=self.headers)

    def code(self):
        q = self.request().json()
        return self.client.post("/api/wallet/present", headers=self.headers,
                                data={"nonce": q["nonce"], "signature": self.sign(q["message"])}).json()["code"]


def issue(env, holder, lid=LID, token=None, pdf=YANLIS):
    return env.client.post("/api/issue", files={"pdf_file": ("r.pdf", pdf)}, data={
        "license_id": lid, "license_type": "Cafe Operating License", "owner_name": "Ali Kaya",
        "business_name": "Ali Cafe", "address": "Yanlis Mah. 1", "citizen_id": "12345678901", "region": "Meram",
        "issue_date": "2026-01-01", "expiry_date": "2099-01-01", "holder_id": holder,
        "token": env.admin if token is None else token})


def redact(env, pdf=DOGRU, **fields):
    return env.client.post("/api/redact", files={"pdf_file": ("r.pdf", pdf)}, data={
        "license_id": LID, "reason": "Adres yanlis yazilmis", "token": env.admin, **fields})


def status(env, value, token=None):
    return env.client.post("/api/license/status",
                           data={"license_id": LID, "status": value, "token": token or env.admin})


def check(env, code):
    return env.client.post("/api/wallet/verify", data={"code": code}).json()


@pytest.fixture
def ali(env):
    mm = MetaMask(env.client)
    assert issue(env, mm.address).status_code == 200
    assert mm.login().status_code == 200
    assert mm.accept().json()["owner_right"] == "granted"
    return mm


# ── Güvenli gönderim ─────────────────────────────────────────────────────────
def test_ruhsat_cuzdana_gider_ve_zabita_dogrular(env, ali):
    assert env.granted == [(LID, ali.address.lower())]  # redaction hakkı
    w = ali.wallet()
    assert not w["offers"] and w["credentials"][0]["valid"]
    assert w["credentials"][0]["document_type"] == "İş Yeri Ruhsatı"
    code = ali.code()
    r = check(env, code.lower())
    assert r["valid"] and r["license"]["business_name"] == "Ali Cafe"
    assert r["license"]["document_type"] == "İş Yeri Ruhsatı"
    assert check(env, code)["reason"] == "code_invalid"  # tek kullanımlık


@pytest.mark.parametrize("who, expected", [("", 401), ("sahte", 401), ("officer", 403)])
def test_yalnizca_gorevli_ruhsat_verir(env, who, expected):
    token = env.officer if who == "officer" else who
    assert issue(env, Account.create().address, token=token).status_code == expected
    assert not env.ledger.recs


@pytest.mark.parametrize("holder", ["0x123", "did:key:ali", "0x" + "zz" * 20,
                                    "0x52908400098527886E0F7030069857D2E4169Ee7"])  # son: checksum bozuk
def test_gecersiz_cuzdan_adresi_reddedilir(env, holder):
    assert issue(env, holder).status_code == 400 and not env.ledger.recs


def test_zincir_kapaliysa_ruhsat_verilmez_ve_tekrar_denenebilir(env):
    mm = MetaMask(env.client)
    env.ledger.down = True
    assert issue(env, mm.address).status_code == 400
    assert not env.ipfs.files and not list((env.dir / "wallets").glob("*.json"))
    env.ledger.down = False
    assert issue(env, mm.address).status_code == 200
    assert issue(env, mm.address).status_code == 400  # aynı numara ikinci kez verilemez


def test_belediye_anahtari_kodda_degil(env, ali):
    import config
    assert not hasattr(config, "ISSUER_SEED")
    assert config.ISSUER_KEY_FILE.stat().st_mode & 0o077 == 0


def test_kisisel_veri_herkese_acik_yerlere_yazilmaz(env, ali):
    public = env.client.get("/api/licenses").text + env.client.get("/api/blockchain").text
    assert "12345678901" not in public and ali.address.lower() not in public.lower()
    assert "Yanlis Mah" not in public
    assert not list((env.dir / "documents").iterdir())  # açık PDF kalmaz


# ── Ali'nin imzası ───────────────────────────────────────────────────────────
def test_baskasi_alinin_cuzdanini_acamaz(env, ali):
    veli = MetaMask(env.client)
    assert veli.login(address=ali.address).status_code == 401
    assert env.client.get("/api/wallet").status_code == 401
    assert veli.login().status_code == 200
    assert veli.wallet()["credentials"] == [] and veli.request().status_code == 404


def test_giris_mesaji_bir_kez_kullanilir_ve_alan_adina_baglidir(env, ali):
    q = env.client.post("/api/wallet/login/challenge", data={"address": ali.address}).json()
    body = {"nonce": q["nonce"], "signature": ali.sign(q["message"])}
    assert env.client.post("/api/wallet/login", data=body).status_code == 200
    assert env.client.post("/api/wallet/login", data=body).status_code == 401
    r = env.client.post("/api/wallet/login/challenge", data={"address": ali.address}, headers={"host": "kotu.site"})
    assert r.status_code == 400


def test_teklifi_ve_gosterimi_baskasi_kullanamaz(env, ali):
    veli = MetaMask(env.client)
    veli.login()
    issue(env, ali.address, lid="2026-KON-002")
    offer = ali.wallet()["offers"][0]["offer_id"]
    assert env.client.post(f"/api/wallet/accept/{offer}", headers=veli.headers).status_code == 404
    q = ali.request().json()
    r = env.client.post("/api/wallet/present", headers=ali.headers,
                        data={"nonce": q["nonce"], "signature": veli.sign(q["message"])})
    assert r.status_code == 401


# ── Güncellik ────────────────────────────────────────────────────────────────
def test_duzeltilince_eski_kopya_gecersiz_yenisi_gelir(env, ali):
    code = ali.code()  # düzeltmeden önce alınan kod
    r = redact(env, address="Dogru Mah. 5")
    assert r.status_code == 200 and r.json()["wallet"] == "sent"
    assert check(env, code)["reason"] == "superseded"
    w = ali.wallet()
    assert not w["credentials"][0]["valid"] and w["offers"][0]["update"]
    assert ali.request().status_code == 400
    ali.accept()
    w = ali.wallet()
    assert len(w["credentials"]) == 1 and w["credentials"][0]["address"] == "Dogru Mah. 5"
    assert check(env, ali.code())["valid"]
    state = json.loads((env.dir / "contract_state.json").read_text())
    assert state[LID]["address"] == "Dogru Mah. 5"


def test_eski_belgeye_donulemez(env, ali):
    assert redact(env, address="Dogru Mah. 5").status_code == 200
    assert "daha önce kullanılmış" in redact(env, pdf=YANLIS).json()["detail"]


def test_gecersiz_duzeltme_hicbir_seyi_degistirmez(env, ali):
    assert redact(env, expiry_date="2020-01-01").status_code == 400
    assert ali.wallet()["credentials"][0]["valid"] and len(env.ipfs.files) == 1


def test_unutulma_hakki_cuzdandan_ve_dosyalardan_siler(env, ali):
    r = redact(env, reason_type="UNUTULMA")
    assert r.status_code == 200 and r.json()["wallet"] == "removed"
    assert ali.wallet()["credentials"] == [] and ali.wallet()["offers"] == []
    for f in env.dir.rglob("*.json"):
        text = f.read_text()
        for secret in ("12345678901", "Ali Kaya", "Ali Cafe", "Yanlis Mah"):
            assert secret not in text, (f.name, secret)
    assert env.client.get(f"/api/verify/{LID}").json()["reason"] == "forgotten"


def test_aski_yeniden_acma_ve_kapanis(env, ali):
    assert status(env, "SUSPENDED", env.officer).status_code == 403
    code = ali.code()
    assert status(env, "SUSPENDED").status_code == 200
    assert check(env, code)["message"] == "Bu ruhsat askıya alındı."
    assert env.client.get(f"/api/verify/{LID}").json()["reason"] == "suspended"
    assert status(env, "ACTIVE").status_code == 200 and check(env, ali.code())["valid"]
    assert status(env, "CLOSED").status_code == 200
    assert ali.wallet()["credentials"][0]["message"] == "Bu ruhsat kapandı."
    assert status(env, "ACTIVE").status_code == 400  # kapanış geri alınamaz
    assert len(env.ledger.recs) == 4  # her değişiklik yeni kayıt


# ── Belge türü ───────────────────────────────────────────────────────────────
def test_belge_turu_teklifte_gorunur_ve_degistirilemez(env, ali):
    issue(env, ali.address, lid="2026-KON-002")
    assert ali.wallet()["offers"][0]["document_type"] == "İş Yeri Ruhsatı"
    f = env.dir / "wallets" / f"{ali.address.lower()}.json"
    f.write_text(f.read_text().replace('"LicenseCredential"', '"BaskaBelge"'))
    assert ali.wallet()["credentials"][0]["reason"] == "issuer_signature"


# ── Sahte ruhsat ─────────────────────────────────────────────────────────────
def test_degistirilmis_ya_da_sahte_imzali_ruhsat_reddedilir(env, ali):
    from cryptography.hazmat.primitives.asymmetric import ed25519
    from utils.crypto import CryptoManager
    f = env.dir / "wallets" / f"{ali.address.lower()}.json"
    original = f.read_text()
    f.write_text(original.replace("Ali Cafe", "Sahte Cafe"))
    assert ali.wallet()["credentials"][0]["reason"] == "issuer_signature"
    # eskiden GitHub'da duran tohumla imzalanan ruhsat
    leaked = ed25519.Ed25519PrivateKey.from_private_bytes(b"konya_municipality_license_seed0")
    wallet = json.loads(original)
    vc = wallet["credentials"][0]
    body = {k: v for k, v in vc.items() if k not in ("proof", "stored_at")}
    vc["proof"]["proofValue"] = CryptoManager.sign_data(json.dumps(body, sort_keys=True, ensure_ascii=False), leaked)
    f.write_text(json.dumps(wallet))
    assert ali.wallet()["credentials"][0]["reason"] == "issuer_signature"


def test_baskasinin_ruhsati_kopyalanamaz(env, ali):
    veli = MetaMask(env.client)
    veli.login()
    veli.wallet()
    wallets = env.dir / "wallets"
    copy = json.loads((wallets / f"{ali.address.lower()}.json").read_text())
    (wallets / f"{veli.address.lower()}.json").write_text(json.dumps(copy))
    assert veli.wallet()["credentials"][0]["reason"] == "holder_mismatch"


def test_deftere_ulasilamazsa_gecerli_sayilmaz(env, ali):
    code = ali.code()
    env.ledger.down = True
    assert check(env, code)["reason"] == "ledger_unavailable"


def test_oznitelik_otoritesi_kapaliysa_hak_sonraki_giriste_verilir(env, monkeypatch):
    from redactable import backend
    mm = MetaMask(env.client)
    issue(env, mm.address)
    mm.login()
    grant = backend.grant_owner

    def down(*a):
        raise ConnectionError("AA kapalı")
    monkeypatch.setattr(backend, "grant_owner", down)
    assert mm.accept().json()["owner_right"] == "pending"
    monkeypatch.setattr(backend, "grant_owner", grant)
    mm.login()
    assert mm.wallet()["credentials"][0]["owner_right"] == "granted"
