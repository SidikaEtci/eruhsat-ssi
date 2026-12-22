"""TpchLedger.sol testleri (canlı Besu ağı gerekir; yoksa atlanır).
Bilinen bir test trapdoor'u x (h1), bilinen kurum onay anahtarları ve bellekte çalışan bir AA ile
yeni sözleşme kurulur; redaction'ın koşulları (h1 = kurumlar, h2 = politika, σ = kullanıcı,
kaynak imzası = belgeyi düzenleyen kurum, onay imzaları = en az 3 kurum) ayrı ayrı sınanır."""
import json
import os
import secrets
from types import SimpleNamespace

import pytest
import requests

RPC = os.environ.get("BESU_RPC", "http://127.0.0.1:8545")


def _besu_up():
    try:
        requests.post(RPC, json={"jsonrpc": "2.0", "id": 1, "method": "eth_chainId", "params": []}, timeout=2)
        return True
    except requests.RequestException:
        return False


pytestmark = pytest.mark.skipif(not _besu_up(), reason=f"Besu düğümü yok ({RPC})")

eth_account = pytest.importorskip("eth_account")
import abe  # noqa: E402
import besu_rpc  # noqa: E402
import kanit  # noqa: E402
import kaynak  # noqa: E402
import tch  # noqa: E402
import tpch  # noqa: E402
from attr_authority import AttributeAuthority, keygen_msg, owner_attr, policy_for  # noqa: E402
from besu_common import b256  # noqa: E402
from besu_tpch import BesuTpchChain, PolicyDenied, schnorr_sign, sig_digest  # noqa: E402
from chain_tpch import Wallet  # noqa: E402

USERS = ("ayse.yilmaz", "mehmet.kaya", "zeynep.demir", "ali.sahip")


def h1_collide(x, h, m_new):
    k = secrets.randbelow(tch.Q)
    r = (h + pow(tch.G, k, tch.P)) % tch.Q
    return r, (k - tch.Hq(m_new, r) * x) % tch.Q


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
    x = 1 + secrets.randbelow(tch.Q - 1)
    pk = SimpleNamespace(y=pow(tch.G, x, tch.P), t=2)
    auth = {i: kanit.SignKey.new() for i in range(1, 6)}  # kurumların onay imzası anahtarları
    address, rc = besu_rpc.deploy(rpc, issuer, cid, b256(pk.y), aa_acct.address,
                                  [b256(auth[i].pk) for i in range(1, 6)], 3, name="TpchLedger")
    orgs = tmp_path_factory.mktemp("orgs")
    aa = AttributeAuthority(org_dir=orgs)  # bellekte
    wallets = {uid: _wallet(aa, uid) for uid in USERS}
    chain = BesuTpchChain(rpc_url=RPC, pk=pk, account=issuer, mpk=aa.mpk,
                          deployment={"address": address, "chain_id": cid, "block": int(rc["blockNumber"], 16)})
    kaynak.register_on_chain(chain.c, issuer, cid, base=orgs)
    for uid in ("ayse.yilmaz", "mehmet.kaya", "ali.sahip"):  # zeynep.demir bilerek zincire yazılmaz
        chain.c.transact(aa_acct, cid, "registerUser", uid, b256(wallets[uid].user.pk))
    return SimpleNamespace(rpc=rpc, cid=cid, issuer=issuer, aa_acct=aa_acct, x=x, pk=pk, aa=aa, auth=auth,
                           orgs=orgs, w=wallets, chain=chain, c=chain.c, address=address)


def _source(env, lid, new_cid, new_doc, org="BELEDIYE", doc_type="DUZELTILMIS_RUHSAT"):
    return kaynak.sign_source(org, doc_type, env.cid, env.address, lid, new_doc, new_cid, base=env.orgs)


def _redaction(env, idx, new_cid="QmDogru", new_doc="dd" * 32, uid="ayse.yilmaz", h1_x=None, x_etd=None,
               reader="ayse.yilmaz", reason="Adres yanlis yazilmis", reason_type=1, src=None,
               approvers=(1, 3, 5), approval_ctx=None):
    """idx kaydının yeni sürümü için redact() argümanı: h1/h2 çakışması, kaynak, onaylar ve σ."""
    meta, t = env.chain._meta(idx), env.chain._hashes(idx)
    lid = meta["license_id"]
    m_new = env.chain.message(idx, meta, version=meta["version"] + 1, ipfs_cid=new_cid, document_hash=new_doc)
    if x_etd is None:  # okuyucu politikayı sağlar: C'yi çözer
        ct = abe.ct_from_dict(env.chain.ciphertext(idx))
        x_etd = int.from_bytes(abe.decrypt(env.aa.mpk, env.w[reader].abe_key, ct), "big")
    r1, s1 = h1_collide(env.x if h1_x is None else h1_x, int.from_bytes(t["h1"], "big"), m_new)
    r2, s2 = tpch._etd_adapt(x_etd, int.from_bytes(t["h2"], "big"), m_new)
    t_new = {**t, "r1": b256(r1), "s1": b256(s1), "r2": b256(r2), "s2": b256(s2)}
    src = src or _source(env, lid, new_cid, new_doc)
    rd = kanit.reason_digest(reason)
    sd = kanit.source_digest(env.cid, env.address, lid, src["doc_type"], new_doc, new_cid)
    ctx = kanit.ctx_digest(rd, reason_type, sd, src["org"])
    ad = kanit.approval_digest(m_new, approval_ctx or ctx, uid)
    approvals = [(i, schnorr_sign(env.auth[i], ad)) for i in approvers]
    R, s = schnorr_sign(env.w[uid].user, sig_digest(m_new, meta["ct_digest"], t_new, uid, ctx))
    return (new_cid, new_doc, t_new["r1"], t_new["s1"], t_new["r2"], t_new["s2"], uid, (R, s), rd, reason_type,
            (src["doc_type"], src["org"], kanit.sig_bytes(src)), approvals)


def _prepare(env, lid, **kw):
    b = env.chain.add_license_record(lid, "QmYanlis", "aa" * 32, env.w["ayse.yilmaz"])
    idx = b["block_number"]
    return idx, _redaction(env, idx, **kw)


def _redact(env, idx, q):
    return env.c.transact(env.issuer, env.cid, "redact", idx, q)


def test_kayit_ve_bagimsiz_dogrulama(env):
    b = env.chain.add_license_record("2026-KON-001", "QmA", "11" * 32, env.w["ayse.yilmaz"])
    idx = b["block_number"]
    assert env.c.call("messageOf", idx) == env.chain.message(idx)
    assert env.c.call("verifyRecord", idx)
    assert b["tpch"]["policy"] == policy_for("2026-KON-001") and b["tpch"]["creator"] == "ayse.yilmaz"
    assert owner_attr("2026-KON-001") == "SAHIP_2026_KON_001"
    assert env.chain.verify_chain()[0]
    print(f"\n  append gas: {b['besu']['gas_used']}")


def test_kurum_kayitlarini_yalnizca_issuer_yazar(env):
    assert env.c.call("canIssue", "KVK", "ANONIM_BELGE") and not env.c.call("canIssue", "ITFAIYE", "ANONIM_BELGE")
    with pytest.raises(besu_rpc.Reverted, match="only issuer"):
        env.c.transact(env.aa_acct, env.cid, "setDocType", "ITFAIYE", "ANONIM_BELGE", True)
    with pytest.raises(besu_rpc.Reverted, match="only issuer"):
        env.c.transact(env.aa_acct, env.cid, "registerOrg", "SAHTE", b256(kanit.SignKey.new().pk))


def test_kullanici_dizinini_yalnizca_aa_yazar(env):
    u = env.w["zeynep.demir"].user
    with pytest.raises(besu_rpc.Reverted, match="only attribute authority"):
        env.c.transact(env.issuer, env.cid, "registerUser", "zeynep.demir", b256(u.pk))
    with pytest.raises(besu_rpc.Reverted, match="uid has another key"):
        env.c.transact(env.aa_acct, env.cid, "registerUser", "ayse.yilmaz", b256(u.pk))


def test_tum_kosullar_saglaninca_redaction(env):
    idx, q = _prepare(env, "2026-KON-100")
    link_before = env.chain._link(idx)
    rc = _redact(env, idx, q)
    after = env.chain._meta(idx)
    assert after["ipfs_cid"] == "QmDogru" and after["version"] == 1 and after["editor"] == "ayse.yilmaz"
    assert env.chain._link(idx) == link_before and env.c.call("verifyRecord", idx)
    assert env.chain.verify_chain()[0]
    ev = env.chain.redactions(idx)[idx][0]
    assert ev["approved_by"] == [1, 3, 5] and ev["reason_type"] == "YANLIS_KAYIT"
    assert ev["source"] == {"org": "BELEDIYE", "doc_type": "DUZELTILMIS_RUHSAT"}
    print(f"\n  redact gas: {int(rc['gasUsed'], 16)}")


def test_politika_yoksa_h2_cakismasi_yok(env):
    """Kurumlar onaylasa bile (h1 doğru) x_etd bilinmeden h2 çakışmaz."""
    idx, q = _prepare(env, "2026-KON-200", x_etd=1 + secrets.randbelow(tch.Q - 1))
    with pytest.raises(besu_rpc.Reverted, match="no h2 collision"):
        _redact(env, idx, q)


def test_esik_yoksa_h1_cakismasi_yok(env):
    """Politikaya uyan kullanıcı tek başına (ya da 2 kurumla) h1'i çakıştıramaz."""
    idx, q = _prepare(env, "2026-KON-300", h1_x=(env.x + 7) % tch.Q)
    with pytest.raises(besu_rpc.Reverted, match="no h1 collision"):
        _redact(env, idx, q)


def test_imza_baglayici(env):
    idx, q = _prepare(env, "2026-KON-400")
    # ayse'nin imzası mehmet adına sunulursa (onaylar da ayse'ye bağlı)
    with pytest.raises(besu_rpc.Reverted, match="invalid approval signature"):
        _redact(env, idx, q[:6] + ("mehmet.kaya",) + q[7:])
    with pytest.raises(besu_rpc.Reverted, match="invalid user signature"):
        qm = _redaction(env, idx, uid="mehmet.kaya")  # onaylar mehmet'e bağlı, σ ayse'nin
        _redact(env, idx, qm[:7] + (q[7],) + qm[8:])
    # zincirde kayıtlı olmayan kullanıcı
    idx2, q2 = _prepare(env, "2026-KON-401", uid="zeynep.demir")
    with pytest.raises(besu_rpc.Reverted, match="unknown user"):
        _redact(env, idx2, q2)


def test_eski_acilim_tekrar_oynatilamaz(env):
    idx, q = _prepare(env, "2026-KON-500")
    _redact(env, idx, q)
    with pytest.raises(besu_rpc.Reverted, match="no h1 collision"):
        _redact(env, idx, q)  # aynı açılım, sürüm artık 1


def test_politikaya_uymayan_kullanici_kurumlara_gitmeden_reddedilir(env):
    env.chain.add_license_record("2026-KON-600", "QmA", "11" * 32, env.w["ayse.yilmaz"])
    src = _source(env, "2026-KON-600", "QmB", "22" * 32)
    with pytest.raises(PolicyDenied):  # mehmet.kaya: yalnızca BELEDIYE
        env.chain.redact_license_record("2026-KON-600", "QmB", "22" * 32, "Adres hatasi duzeltme",
                                        env.w["mehmet.kaya"], source=src)
    with pytest.raises(ValueError, match="kaynak"):  # kaynak imzası olmadan istek kurumlara gitmez
        env.chain.redact_license_record("2026-KON-600", "QmB", "22" * 32, "Adres hatasi duzeltme",
                                        env.w["ayse.yilmaz"])


def test_sifreli_metin_ozeti_zincirde(env):
    idx = env.chain.find("2026-KON-001")
    ct = env.chain._appended(idx)["ct"]
    assert json.loads(ct)["policy"] and env.chain.ciphertext(idx)


# ---------------------------------------------------------------- ruhsat sahibi
def test_sahip_kendi_ruhsatini_duzeltir_baskasininkini_duzeltemez(env):
    lid, other = "2026-KON-700", "2026-KON-701"
    idx = env.chain.add_license_record(lid, "QmYanlis", "aa" * 32, env.w["ayse.yilmaz"])["block_number"]
    idx_other = env.chain.add_license_record(other, "QmYanlis", "aa" * 32, env.w["ayse.yilmaz"])["block_number"]
    with pytest.raises(PermissionError, match="belediye"):  # kendi yazdığı belge geçmez
        env.aa.grant_owner({**kaynak.owner_cert(lid, "ali.sahip", base=env.orgs), "uid": "mehmet.kaya"})
    env.aa.grant_owner(kaynak.owner_cert(lid, "ali.sahip", base=env.orgs))
    env.w["ali.sahip"] = _wallet(env.aa, "ali.sahip", env.w["ali.sahip"].user)  # yeni öznitelikle anahtar
    assert owner_attr(lid) in env.w["ali.sahip"].attrs
    _redact(env, idx, _redaction(env, idx, uid="ali.sahip", reader="ali.sahip"))
    assert env.chain._meta(idx)["editor"] == "ali.sahip" and env.chain.verify_chain()[0]
    with pytest.raises(abe.PolicyNotSatisfied):
        abe.decrypt(env.aa.mpk, env.w["ali.sahip"].abe_key, abe.ct_from_dict(env.chain.ciphertext(idx_other)))


# ---------------------------------------------------------------- kaynak imzası
def test_kurum_imzasi_olmayan_belge_reddedilir(env):
    idx, _ = _prepare(env, "2026-KON-800")
    lid = "2026-KON-800"
    # sahibin kendi anahtarıyla "BELEDIYE" adına attığı imza
    fake = {"org": "BELEDIYE", "doc_type": "DUZELTILMIS_RUHSAT", **kanit.sig_hex(schnorr_sign(
        env.w["ali.sahip"].user, kanit.source_digest(env.cid, env.address, lid, "DUZELTILMIS_RUHSAT", "dd" * 32, "QmDogru")))}
    with pytest.raises(besu_rpc.Reverted, match="invalid source signature"):
        _redact(env, idx, _redaction(env, idx, src=fake))
    # itfaiye düzeltilmiş ruhsat düzenleyemez (gerçek itfaiye anahtarıyla bile)
    key = kaynak.org_key("ITFAIYE", env.orgs)
    wrong = {"org": "ITFAIYE", "doc_type": "DUZELTILMIS_RUHSAT", **kanit.sig_hex(schnorr_sign(
        key, kanit.source_digest(env.cid, env.address, lid, "DUZELTILMIS_RUHSAT", "dd" * 32, "QmDogru")))}
    with pytest.raises(besu_rpc.Reverted, match="org cannot issue doc type"):
        _redact(env, idx, _redaction(env, idx, src=wrong))
    with pytest.raises(PermissionError):
        kaynak.sign_source("ITFAIYE", "DUZELTILMIS_RUHSAT", env.cid, env.address, lid, "dd" * 32, "QmDogru",
                           base=env.orgs)


def test_kaynak_imzasi_baska_ruhsatta_ya_da_belgede_kullanilamaz(env):
    idx, _ = _prepare(env, "2026-KON-810")
    src_other = _source(env, "2026-KON-811", "QmDogru", "dd" * 32)  # başka ruhsat için
    with pytest.raises(besu_rpc.Reverted, match="invalid source signature"):
        _redact(env, idx, _redaction(env, idx, src=src_other))
    src_doc = _source(env, "2026-KON-810", "QmBaska", "ee" * 32)  # aynı ruhsat, başka belge
    with pytest.raises(besu_rpc.Reverted, match="invalid source signature"):
        _redact(env, idx, _redaction(env, idx, src=src_doc))


# ---------------------------------------------------------------- en güncel kayıt, onaylar
def test_eski_kayit_duzeltilemez(env):
    lid = "2026-KON-900"
    old = env.chain.add_license_record(lid, "QmA", "11" * 32, env.w["ayse.yilmaz"])["block_number"]
    env.chain.add_license_record(lid, "QmB", "22" * 32, env.w["ayse.yilmaz"], status="TRANSFERRED")  # devir
    with pytest.raises(besu_rpc.Reverted, match="not latest record"):
        _redact(env, old, _redaction(env, old))


def test_onaylar_imzalardan_dogrulanir(env):
    idx, q = _prepare(env, "2026-KON-910", approvers=(1, 3))
    with pytest.raises(besu_rpc.Reverted, match="not enough approvals"):
        _redact(env, idx, q)
    with pytest.raises(besu_rpc.Reverted, match="duplicate approval"):
        _redact(env, idx, _redaction(env, idx, approvers=(1, 3, 3)))
    # gerekçe özeti sonradan değiştirilirse kurumların imzası tutmaz
    q = _redaction(env, idx, approval_ctx=kanit.ctx_digest(kanit.reason_digest("baska gerekce"), 1,
                                                           b"\x00" * 32, "BELEDIYE"))
    with pytest.raises(besu_rpc.Reverted, match="invalid approval signature"):
        _redact(env, idx, q)
    with pytest.raises(besu_rpc.Reverted, match="bad reason type"):
        _redact(env, idx, _redaction(env, idx, reason_type=3))
    _redact(env, idx, _redaction(env, idx, approvers=(2, 4, 5)))
    assert env.chain.redactions(idx)[idx][0]["approved_by"] == [2, 4, 5]
