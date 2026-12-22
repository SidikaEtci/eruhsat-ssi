"""Uçtan uca: gerçek kurum servisleri (run_authorities.sh) + Besu + TpchLedger.
Kurumların kural motoru (gerekçe türü ↔ kaynak kurum, kaynak imzası, talep edenin imzası) ve
onay imzaları burada sınanır. Besu ya da kurum servisleri yoksa atlanır. Kurumlar kaydı kendi
düğümlerinden okur: tek düğümlü test ağında AUTHORITY_BESU_RPC=http://127.0.0.1:8545 ile başlatın."""
import os
import secrets
from types import SimpleNamespace

import pytest
import requests

RPC = os.environ.get("BESU_RPC", "http://127.0.0.1:8545")


def _up():
    try:
        requests.post(RPC, json={"jsonrpc": "2.0", "id": 1, "method": "eth_chainId", "params": []}, timeout=2)
        return all(requests.get(f"http://127.0.0.1:{9000 + i}/signkey", timeout=2).ok for i in range(1, 6))
    except requests.RequestException:
        return False


pytestmark = pytest.mark.skipif(not _up(), reason="Besu ya da kurum servisleri (9001-9005) yok")

eth_account = pytest.importorskip("eth_account")
import eth_account.messages  # noqa: E402
import kaynak  # noqa: E402
import sahip  # noqa: E402
import tpch  # noqa: E402
import besu_rpc  # noqa: E402
from attr_authority import AttributeAuthority, keygen_msg  # noqa: E402
from besu_common import b256  # noqa: E402
from besu_tpch import BesuTpchChain, RedactionDenied, authority_keys  # noqa: E402
from chain import PK  # noqa: E402
from chain_tpch import Wallet  # noqa: E402


def _wallet(aa, uid, u=None):
    if u is None:
        u, sig = tpch.user_setup(uid)
        aa.register(uid, u.pk, sig)
    return Wallet(u, aa.ukeygen(uid, tpch.sign(u, keygen_msg(uid))), aa.roster[uid])


@pytest.fixture(scope="module")
def env(tmp_path_factory):
    rpc = besu_rpc.Rpc(RPC)
    cid = rpc.chain_id()
    issuer, aa_acct = eth_account.Account.create(), eth_account.Account.create()
    address, rc = besu_rpc.deploy(rpc, issuer, cid, b256(PK.y), aa_acct.address,
                                  [b256(k) for k in authority_keys()], PK.t + 1, name="TpchLedger")
    orgs = tmp_path_factory.mktemp("orgs")
    aa = AttributeAuthority(org_dir=orgs)
    w = {uid: _wallet(aa, uid) for uid in ("ayse.yilmaz", "ali.sahip")}
    chain = BesuTpchChain(rpc_url=RPC, account=issuer, mpk=aa.mpk,
                          deployment={"address": address, "chain_id": cid, "block": int(rc["blockNumber"], 16)})
    kaynak.register_on_chain(chain.c, issuer, cid, base=orgs)
    for uid in w:
        chain.c.transact(aa_acct, cid, "registerUser", uid, b256(w[uid].user.pk))
    return SimpleNamespace(cid=cid, address=address, aa=aa, aa_acct=aa_acct, w=w, chain=chain, orgs=orgs)


def _src(env, lid, cid, doc, org, doc_type):
    return kaynak.sign_source(org, doc_type, env.cid, env.address, lid, doc, cid, base=env.orgs)


def test_belediye_memuru_yanlis_kaydi_duzeltir(env):
    lid = f"2026-KON-E{secrets.randbelow(10**6)}"
    env.chain.add_license_record(lid, "QmYanlis", "aa" * 32, env.w["ayse.yilmaz"])
    out = env.chain.redact_license_record(lid, "QmDogru", "bb" * 32, "Adres yanlis yazilmis", env.w["ayse.yilmaz"],
                                          source=_src(env, lid, "QmDogru", "bb" * 32, "BELEDIYE", "DUZELTILMIS_RUHSAT"))
    assert out["chain_valid"] and len(out["approved_by"]) == 3
    ev = env.chain.redactions()[out["block_number"]][0]
    assert ev["approved_by"] == out["approved_by"] and ev["source"]["org"] == "BELEDIYE"


def test_sahip_unutulma_hakkini_kvk_belgesiyle_kullanir(env):
    lid = f"2026-KON-S{secrets.randbelow(10**6)}"
    env.chain.add_license_record(lid, "QmKisisel", "aa" * 32, env.w["ayse.yilmaz"])
    env.aa.grant_owner(kaynak.owner_cert(lid, "ali.sahip", base=env.orgs))
    ali = _wallet(env.aa, "ali.sahip", env.w["ali.sahip"].user)
    out = env.chain.redact_license_record(lid, "QmAnonim", "cc" * 32, "Kisisel verilerimin silinmesini istiyorum",
                                          ali, reason_type="UNUTULMA",
                                          source=_src(env, lid, "QmAnonim", "cc" * 32, "KVK", "ANONIM_BELGE"))
    assert out["chain_valid"] and out["modifier"] == "ali.sahip" and out["reason_type"] == "UNUTULMA"


def test_kurumlar_yanlis_kaynagi_reddeder(env):
    """Unutulma hakkında yeni belgeyi KVK imzalamalı; belediye imzası kurumlarca reddedilir."""
    lid = f"2026-KON-R{secrets.randbelow(10**6)}"
    env.chain.add_license_record(lid, "QmKisisel", "aa" * 32, env.w["ayse.yilmaz"])
    with pytest.raises(RedactionDenied) as e:
        env.chain.redact_license_record(lid, "QmAnonim", "cc" * 32, "Kisisel veriler silinsin", env.w["ayse.yilmaz"],
                                        reason_type="UNUTULMA",
                                        source=_src(env, lid, "QmAnonim", "cc" * 32, "BELEDIYE", "DUZELTILMIS_RUHSAT"))
    details = [d["detail"] for d in e.value.decisions if d["status"] == "rejected"]
    assert len(details) == 5 and all("kaynak kurum KVK" in d for d in details)
    assert env.chain._meta(env.chain.find(lid))["version"] == 0


def test_kurumlar_sahibin_metamask_onayini_arar(env):
    """uid cüzdan adresiyse sunucudaki anahtar yetmez: talebi o cüzdan bu ruhsat ve belge için imzalamış olmalı."""
    key = eth_account.Account.create()
    uid = key.address.lower()

    def request(lid, doc="aa" * 32, signer=key):
        r = {"license_id": lid, "document_hash": doc, "corrections": {"address": "Dogru Mah. 5"}, "note": "",
             "nonce": secrets.token_hex(16)}
        text = eth_account.messages.encode_defunct(text=sahip.message(r, uid))
        return {**r, "signature": signer.sign_message(text).signature.hex()}

    lid = f"2026-KON-M{secrets.randbelow(10**6)}"
    env.chain.add_license_record(lid, "QmYanlis", "aa" * 32, env.w["ayse.yilmaz"])
    env.aa.grant_owner(kaynak.owner_cert(lid, uid, base=env.orgs))
    ali = _wallet(env.aa, uid)
    env.chain.c.transact(env.aa_acct, env.cid, "registerUser", uid, b256(ali.user.pk))
    reason = sahip.reason({"address": ""})

    def redact(owner_request, why=reason):
        return env.chain.redact_license_record(
            lid, "QmDogru", "bb" * 32, why, ali, owner_request=owner_request,
            source=_src(env, lid, "QmDogru", "bb" * 32, "BELEDIYE", "DUZELTILMIS_RUHSAT"))

    bad = [(None, reason), (request(lid, signer=eth_account.Account.create()), reason),
           (request("2026-KON-BASKA"), reason), (request(lid, doc="cc" * 32), reason),
           (request(lid), "Baska bir gerekce")]
    for owner_request, why in bad:
        with pytest.raises(RedactionDenied) as e:
            redact(owner_request, why)
        assert all("onayı" in d["detail"] for d in e.value.decisions)
    out = redact(request(lid))
    assert out["modifier"] == uid and out["chain_valid"] and len(out["approved_by"]) == 3
