"""Ali cüzdanından düzeltme ister, belediye belgeyi imzalar, redaction Ali'nin kimliğiyle yapılır."""
import pytest
from eth_account import Account

from redactable import sahip
from tests.test_wallet_flow import DOGRU, LID, MetaMask, ali, issue, redact  # noqa: F401 (ali: fixture)


def prepare(mm, lid=LID, **fields):
    return mm.client.post("/api/wallet/correction/request", data={"license_id": lid, **fields}, headers=mm.headers)


def ask(mm, signer=None, **fields):
    q = prepare(mm, **fields).json()
    return mm.client.post("/api/wallet/correction", headers=mm.headers,
                          data={"nonce": q["nonce"], "signature": (signer or mm).sign(q["message"])})


def pending(env, token=None):
    r = env.client.get("/api/corrections", headers={"Authorization": f"Bearer {token or env.admin}"})
    return r.json().get("requests", r.status_code)


def approve(env, request_id, token=None, pdf=DOGRU):
    return env.client.post(f"/api/corrections/{request_id}/approve", data={"token": token or env.admin},
                           files={"pdf_file": ("r.pdf", pdf)})


def reject(env, request_id, answer="Tapu kaydında adres farklı"):
    return env.client.post(f"/api/corrections/{request_id}/reject", data={"token": env.admin, "answer": answer})


def test_sahip_ister_belediye_imzalar_yeni_ruhsat_cuzdana_gelir(env, ali):  # noqa: F811
    q = prepare(ali, address="Dogru Mah. 5", business_name="Ali Cafe", note="Kapı\nno yanlış").json()
    assert "Doğru Adres: Dogru Mah. 5" in q["message"] and "İşletme adı" not in q["message"]  # değişmeyen alan girmez
    assert ask(ali, address="Dogru Mah. 5", note="Kapı no yanlış").status_code == 200
    assert ali.wallet()["credentials"][0]["correction"]["status"] == "pending"
    assert not env.ledger.calls  # belediye onaylamadan zincire gidilmez
    [r] = pending(env)
    assert r["changes"] == [{"field": "Adres", "old": "Yanlis Mah. 1", "new": "Dogru Mah. 5"}]
    out = approve(env, r["request_id"])
    assert out.status_code == 200 and out.json()["wallet"] == "sent"
    [call] = env.ledger.calls
    assert call["uid"] == ali.address.lower()  # düzelten kişi: ruhsat sahibi
    assert sahip.verify(call["owner_request"], call["uid"]) and call["reason"] == sahip.reason({"address": ""})
    assert "Dogru" not in call["reason"]
    assert ali.wallet()["credentials"][0]["correction"]["status"] == "done"
    ali.accept()
    assert ali.wallet()["credentials"][0]["address"] == "Dogru Mah. 5"
    assert pending(env) == [] and approve(env, r["request_id"]).status_code == 400  # ikinci kez kullanılamaz


def test_baskasi_alinin_adina_isteyemez(env, ali):  # noqa: F811
    veli = MetaMask(env.client)
    veli.login()
    assert prepare(veli, address="Veli Mah. 1").status_code == 404
    assert ask(ali, signer=veli, address="Veli Mah. 1").status_code == 401
    assert env.client.post("/api/wallet/correction/request", data={"license_id": LID, "address": "x"}).status_code == 401
    assert pending(env) == []


def test_talepleri_yalnizca_admin_gorur_ve_isler(env, ali):  # noqa: F811
    ask(ali, address="Dogru Mah. 5")
    assert pending(env, env.officer) == 403 and pending(env, "sahte") == 401
    assert approve(env, pending(env)[0]["request_id"], env.officer).status_code == 403


@pytest.mark.parametrize("fields", [{}, {"address": "Yanlis Mah. 1"}, {"region": "Ankara"},
                                    {"address": "A\u202eB"}, {"address": "x" * 201}])
def test_gecersiz_istek(env, ali, fields):  # noqa: F811
    assert prepare(ali, **fields).status_code == 400


def test_belediye_nedenini_yazarak_reddeder(env, ali):  # noqa: F811
    ask(ali, address="Dogru Mah. 5")
    rid = pending(env)[0]["request_id"]
    assert reject(env, rid, " ").status_code == 400
    assert reject(env, rid).status_code == 200
    c = ali.wallet()["credentials"][0]
    assert c["valid"] and c["correction"]["answer"] == "Tapu kaydında adres farklı"
    assert ask(ali, address="Dogru Mah. 7").status_code == 200 and len(pending(env)) == 1  # yeniden isteyebilir


def test_bu_arada_duzeltilen_ruhsatin_talebi_kapanir(env, ali):  # noqa: F811
    q = prepare(ali, address="Dogru Mah. 7").json()
    ask(ali, address="Dogru Mah. 5")
    assert redact(env, address="Baska Mah. 9").status_code == 200
    assert pending(env) == []
    late = env.client.post("/api/wallet/correction", headers=ali.headers,
                           data={"nonce": q["nonce"], "signature": ali.sign(q["message"])})
    assert late.status_code == 400


def test_kurumlar_onaylamazsa_talep_bekler(env, ali, monkeypatch):  # noqa: F811
    ask(ali, address="Dogru Mah. 5")

    def denied(*a, **k):
        raise PermissionError("Yetersiz onay (2/3)")
    monkeypatch.setattr(env.ledger, "redact_license_record", denied)
    assert approve(env, pending(env)[0]["request_id"]).status_code == 403
    assert len(pending(env)) == 1 and ali.wallet()["credentials"][0]["valid"]


def test_unutulma_hakki_talebi_de_siler(env, ali):  # noqa: F811
    ask(ali, address="Gizli Mah. 5")
    assert redact(env, reason_type="UNUTULMA").status_code == 200
    assert pending(env) == []
    assert not any("Gizli Mah" in f.read_text() for f in env.dir.rglob("*.json"))


def test_talep_imzasi_icerige_baglidir():
    key = Account.create()
    uid = key.address.lower()
    req = {"license_id": LID, "document_hash": "aa" * 32, "corrections": {"address": "Dogru 5"}, "note": "",
           "nonce": "n"}
    mm = MetaMask.__new__(MetaMask)
    mm.key = key
    req["signature"] = mm.sign(sahip.message(req, uid))
    assert sahip.verify(req, uid)
    for change in ({"corrections": {"address": "Baska 9"}}, {"license_id": "2026-KON-002"}, {"document_hash": "bb" * 32},
                   {"note": "ek"}, {"signature": "0x00"}, {"corrections": {"citizen_id": "1"}}):
        assert not sahip.verify({**req, **change}, uid)
    assert not sahip.verify(None, uid) and not sahip.verify(req, Account.create().address.lower())
