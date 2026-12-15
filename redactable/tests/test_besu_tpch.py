"""TpchLedger.sol testleri (canlı Besu ağı gerekir; yoksa atlanır).
Bilinen bir test trapdoor'u x (h1) ve bellekte çalışan bir AA ile yeni sözleşme kurulur;
redaction'ın üç koşulu (h1 = kurumlar, h2 = politika, σ = kullanıcı) ayrı ayrı sınanır."""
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
import tch  # noqa: E402
import tpch  # noqa: E402
from attr_authority import DEFAULT_POLICY, AttributeAuthority, keygen_msg  # noqa: E402
from besu_common import b256  # noqa: E402
from besu_tpch import BesuTpchChain, PolicyDenied, schnorr_sign, sig_digest  # noqa: E402
from chain_tpch import Wallet  # noqa: E402

USERS = ("ayse.yilmaz", "mehmet.kaya", "zeynep.demir")


def h1_collide(x, h, m_new):
    k = secrets.randbelow(tch.Q)
    r = (h + pow(tch.G, k, tch.P)) % tch.Q
    return r, (k - tch.Hq(m_new, r) * x) % tch.Q


@pytest.fixture(scope="module")
def env():
    rpc = besu_rpc.Rpc(RPC)
    cid = rpc.chain_id()
    issuer, aa_acct = eth_account.Account.create(), eth_account.Account.create()
    x = 1 + secrets.randbelow(tch.Q - 1)
    pk = SimpleNamespace(y=pow(tch.G, x, tch.P), t=2)
    address, rc = besu_rpc.deploy(rpc, issuer, cid, b256(pk.y), aa_acct.address, name="TpchLedger")
    aa = AttributeAuthority()  # bellekte
    wallets = {}
    for uid in USERS:
        u, sig = tpch.user_setup(uid)
        attrs = aa.register(uid, u.pk, sig)
        wallets[uid] = Wallet(u, aa.ukeygen(uid, tpch.sign(u, keygen_msg(uid))), attrs)
    chain = BesuTpchChain(rpc_url=RPC, pk=pk, account=issuer, mpk=aa.mpk,
                          deployment={"address": address, "chain_id": cid, "block": int(rc["blockNumber"], 16)})
    for uid in ("ayse.yilmaz", "mehmet.kaya"):  # zeynep.demir bilerek zincire yazılmaz
        chain.c.transact(aa_acct, cid, "registerUser", uid, b256(wallets[uid].user.pk))
    return SimpleNamespace(rpc=rpc, cid=cid, issuer=issuer, aa_acct=aa_acct, x=x, pk=pk, aa=aa,
                           w=wallets, chain=chain, c=chain.c)


def _prepare(env, lid, new_cid="QmDogru", new_doc="dd" * 32, uid="ayse.yilmaz", h1_x=None, x_etd=None):
    """Kayıt ekle; yeni sürüm için h1/h2 çakışması ve σ üret. Döner: (idx, redact argümanı, meta, t)."""
    b = env.chain.add_license_record(lid, "QmYanlis", "aa" * 32, env.w["ayse.yilmaz"])
    idx = b["block_number"]
    meta, t = env.chain._meta(idx), env.chain._hashes(idx)
    m_new = env.chain.message(idx, meta, version=meta["version"] + 1, ipfs_cid=new_cid, document_hash=new_doc)
    if x_etd is None:  # ayse politikayı sağlar: C'yi çözer
        ct = abe.ct_from_dict(env.chain.ciphertext(idx))
        x_etd = int.from_bytes(abe.decrypt(env.aa.mpk, env.w["ayse.yilmaz"].abe_key, ct), "big")
    r1, s1 = h1_collide(env.x if h1_x is None else h1_x, int.from_bytes(t["h1"], "big"), m_new)
    r2, s2 = tpch._etd_adapt(x_etd, int.from_bytes(t["h2"], "big"), m_new)
    t_new = {**t, "r1": b256(r1), "s1": b256(s1), "r2": b256(r2), "s2": b256(s2)}
    R, s = schnorr_sign(env.w[uid].user, sig_digest(m_new, meta["ct_digest"], t_new, uid))
    q = (new_cid, new_doc, t_new["r1"], t_new["s1"], t_new["r2"], t_new["s2"], uid, (R, s), b"\x00" * 32, [1, 3, 5])
    return idx, q, meta, t


def test_kayit_ve_bagimsiz_dogrulama(env):
    b = env.chain.add_license_record("2026-KON-001", "QmA", "11" * 32, env.w["ayse.yilmaz"])
    idx = b["block_number"]
    assert env.c.call("messageOf", idx) == env.chain.message(idx)
    assert env.c.call("verifyRecord", idx)
    assert b["tpch"]["policy"] == DEFAULT_POLICY and b["tpch"]["creator"] == "ayse.yilmaz"
    assert env.chain.verify_chain()[0]
    print(f"\n  append gas: {b['besu']['gas_used']}")


def test_kullanici_dizinini_yalnizca_aa_yazar(env):
    u = env.w["zeynep.demir"].user
    with pytest.raises(besu_rpc.Reverted, match="only attribute authority"):
        env.c.transact(env.issuer, env.cid, "registerUser", "zeynep.demir", b256(u.pk))
    with pytest.raises(besu_rpc.Reverted, match="uid has another key"):
        env.c.transact(env.aa_acct, env.cid, "registerUser", "ayse.yilmaz", b256(u.pk))


def test_uc_kosul_saglaninca_redaction(env):
    idx, q, meta, t = _prepare(env, "2026-KON-100")
    link_before = env.chain._link(idx)
    rc = env.c.transact(env.issuer, env.cid, "redact", idx, q)
    after = env.chain._meta(idx)
    assert after["ipfs_cid"] == "QmDogru" and after["version"] == 1 and after["editor"] == "ayse.yilmaz"
    assert env.chain._link(idx) == link_before and env.c.call("verifyRecord", idx)
    assert env.chain.verify_chain()[0]
    print(f"\n  redact gas: {int(rc['gasUsed'], 16)}")


def test_politika_yoksa_h2_cakismasi_yok(env):
    """Kurumlar onaylasa bile (h1 doğru) x_etd bilinmeden h2 çakışmaz."""
    idx, q, _, _ = _prepare(env, "2026-KON-200", x_etd=1 + secrets.randbelow(tch.Q - 1))
    with pytest.raises(besu_rpc.Reverted, match="no h2 collision"):
        env.c.transact(env.issuer, env.cid, "redact", idx, q)


def test_esik_yoksa_h1_cakismasi_yok(env):
    """Politikaya uyan kullanıcı tek başına (ya da 2 kurumla) h1'i çakıştıramaz."""
    idx, q, _, _ = _prepare(env, "2026-KON-300", h1_x=(env.x + 7) % tch.Q)
    with pytest.raises(besu_rpc.Reverted, match="no h1 collision"):
        env.c.transact(env.issuer, env.cid, "redact", idx, q)


def test_imza_baglayici(env):
    idx, q, _, _ = _prepare(env, "2026-KON-400")
    # ayse'nin imzası mehmet adına sunulursa
    with pytest.raises(besu_rpc.Reverted, match="invalid user signature"):
        env.c.transact(env.issuer, env.cid, "redact", idx, q[:6] + ("mehmet.kaya",) + q[7:])
    # zincirde kayıtlı olmayan kullanıcı
    idx2, q2, _, _ = _prepare(env, "2026-KON-401", uid="zeynep.demir")
    with pytest.raises(besu_rpc.Reverted, match="unknown user"):
        env.c.transact(env.issuer, env.cid, "redact", idx2, q2)


def test_eski_acilim_tekrar_oynatilamaz(env):
    idx, q, meta, t = _prepare(env, "2026-KON-500")
    env.c.transact(env.issuer, env.cid, "redact", idx, q)
    with pytest.raises(besu_rpc.Reverted, match="no h1 collision"):
        env.c.transact(env.issuer, env.cid, "redact", idx, q)  # aynı açılım, sürüm artık 1


def test_politikaya_uymayan_kullanici_kurumlara_gitmeden_reddedilir(env):
    env.chain.add_license_record("2026-KON-600", "QmA", "11" * 32, env.w["ayse.yilmaz"])
    with pytest.raises(PolicyDenied):  # mehmet.kaya: yalnızca BELEDIYE
        env.chain.redact_license_record("2026-KON-600", "QmB", "22" * 32, "Adres hatasi duzeltme",
                                        env.w["mehmet.kaya"])


def test_sifreli_metin_ozeti_zincirde(env):
    idx = env.chain.find("2026-KON-001")
    ct = env.chain._appended(idx)["ct"]
    assert json.loads(ct)["policy"] and env.chain.ciphertext(idx)
