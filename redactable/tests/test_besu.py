"""RedactableLedger.sol testleri (canlı Besu ağı gerekir; yoksa atlanır).
Her oturumda bilinen bir test trapdoor'u (x) ile yeni sözleşme kurulur; böylece eşik
servisleri olmadan çakışma üretilip sözleşmenin kuralları tek tek sınanır.
Ağ: bash ~/besu-qbft/start.sh     RPC: $BESU_RPC (varsayılan http://127.0.0.1:8545)"""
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
import tch  # noqa: E402
import besu_rpc  # noqa: E402
from besu_chain import BesuRedactableChain, b256, onchain_msg  # noqa: E402


def collide(x, h, m_new):
    """Trapdoor bilinince çakışma (eşikli sürümün tek parça karşılığı)."""
    k = secrets.randbelow(tch.Q)
    r = (h + pow(tch.G, k, tch.P)) % tch.Q
    return r, (k - tch.Hq(m_new, r) * x) % tch.Q


@pytest.fixture(scope="module")
def env():
    rpc = besu_rpc.Rpc(RPC)
    cid = rpc.chain_id()
    acct = eth_account.Account.create()
    x = 1 + secrets.randbelow(tch.Q - 1)
    pk = SimpleNamespace(y=pow(tch.G, x, tch.P))
    address, rc = besu_rpc.deploy(rpc, acct, cid, b256(pk.y))
    chain = BesuRedactableChain(rpc_url=RPC, pk=pk, account=acct,
                                deployment={"address": address, "chain_id": cid, "block": int(rc["blockNumber"], 16)})
    return SimpleNamespace(rpc=rpc, cid=cid, acct=acct, x=x, pk=pk, chain=chain, c=chain.c, address=address)


def _redact_args(env, idx, new_cid, new_doc, r, s):
    return (idx, new_cid, new_doc, b256(r), b256(s), b"\x00" * 32, [1, 3, 5])


def test_mesaj_kodlamasi_sozlesmeyle_ayni(env):
    b = env.chain.add_license_record("2026-KON-001", "QmEski", "ab" * 32)
    rec = env.chain._rec(b["block_number"])
    assert env.c.call("messageOf", b["block_number"]) == env.chain.message(b["block_number"], rec)
    # UTF-8 uzunluk önekleri (Türkçe karakter), boş alan, sürüm > 0
    n = env.c.call("count")
    prev = env.chain._rec(n - 1)["h"]
    assert env.c.call("buildMessage", n, 3, "2026-KON-ŞĞÜ", "", "x", "AKTİF") == \
        onchain_msg(env.cid, env.address, n, 3, "2026-KON-ŞĞÜ", "", "x", "AKTİF", prev)


def test_chverify_python_ile_ayni(env):
    for _ in range(3):
        m = "m-" + secrets.token_hex(6)
        h, r, s = tch.hash_(env.pk, m)
        assert env.c.call("chVerify", m.encode(), b256(h), b256(r), b256(s))
        assert not env.c.call("chVerify", (m + "!").encode(), b256(h), b256(r), b256(s))
        assert not env.c.call("chVerify", m.encode(), b256(h), b256(r), b256((s + 1) % tch.Q))
    # aralık dışı r (>= q) reddedilir
    assert not env.c.call("chVerify", b"m", b256(1), b256(tch.Q), b256(1))


def test_gecersiz_hash_ile_kayit_eklenemez(env):
    n = env.c.call("count")
    h, r, s = tch.hash_(env.pk, "yanlis mesaj")
    with pytest.raises(besu_rpc.Reverted, match="invalid chameleon hash"):
        env.c.transact(env.acct, env.cid, "append", n, "2026-KON-X", "Qm", "00", "ACTIVE", b256(h), b256(r), b256(s))


def test_yalnizca_ihracci_kayit_ekler_ve_sira_korunur(env):
    n = env.c.call("count")
    prev = env.chain._rec(n - 1)["h"] if n else None
    m = onchain_msg(env.cid, env.address, n, 0, "2026-KON-Y", "Qm", "00", "ACTIVE", prev)
    h, r, s = tch.hash_(env.pk, m)
    other = eth_account.Account.create()
    with pytest.raises(besu_rpc.Reverted, match="only issuer"):
        env.c.transact(other, env.cid, "append", n, "2026-KON-Y", "Qm", "00", "ACTIVE", b256(h), b256(r), b256(s))
    with pytest.raises(besu_rpc.Reverted, match="stale index"):
        env.c.transact(env.acct, env.cid, "append", n + 1, "2026-KON-Y", "Qm", "00", "ACTIVE", b256(h), b256(r), b256(s))


def test_gecerli_cakisma_ile_redaction_hash_ve_bag_sabit(env):
    a = env.chain.add_license_record("2026-KON-100", "QmYanlis", "11" * 32)
    nxt = env.chain.add_license_record("2026-KON-101", "QmSonraki", "22" * 32)
    idx = a["block_number"]
    rec = env.chain._rec(idx)
    h = int.from_bytes(rec["h"], "big")
    m_new = env.chain.message(idx, rec, version=1, ipfs_cid="QmDogru", document_hash="33" * 32)
    r2, s2 = collide(env.x, h, m_new)
    rc = env.c.transact(env.acct, env.cid, "redact", *_redact_args(env, idx, "QmDogru", "33" * 32, r2, s2))
    after = env.chain._rec(idx)
    assert after["h"] == rec["h"] and after["ipfs_cid"] == "QmDogru" and after["version"] == 1
    assert env.c.call("verifyRecord", idx) and env.c.call("verifyRecord", nxt["block_number"])
    assert env.chain.verify_chain()[0]
    ev = env.chain.redactions(idx)[idx][-1]
    assert ev["approved_by"] == [1, 3, 5] and ev["besu_tx"] == rc["transactionHash"]
    print(f"\n  redact gas: {int(rc['gasUsed'], 16)}")


def test_eski_acilim_tekrar_oynatilamaz(env):
    """Redaction'dan sonra eski (CID, r, s) hâlâ eski mesaj için geçerli bir açılım;
    version mesajın içinde olduğu için sözleşme onu yeni sürüm olarak kabul etmez."""
    a = env.chain.add_license_record("2026-KON-200", "QmV0", "aa" * 32)
    idx = a["block_number"]
    v0 = env.chain._rec(idx)
    h = int.from_bytes(v0["h"], "big")
    m1 = env.chain.message(idx, v0, version=1, ipfs_cid="QmV1", document_hash="bb" * 32)
    r1, s1 = collide(env.x, h, m1)
    env.c.transact(env.acct, env.cid, "redact", *_redact_args(env, idx, "QmV1", "bb" * 32, r1, s1))
    old_r, old_s = int.from_bytes(v0["r"], "big"), int.from_bytes(v0["s"], "big")
    with pytest.raises(besu_rpc.Reverted, match="no valid collision"):
        env.c.transact(env.acct, env.cid, "redact", *_redact_args(env, idx, "QmV0", "aa" * 32, old_r, old_s))
    with pytest.raises(besu_rpc.Reverted, match="no valid collision"):  # aynı açılım ikinci kez
        env.c.transact(env.acct, env.cid, "redact", *_redact_args(env, idx, "QmV1", "bb" * 32, r1, s1))


def test_trapdoorsuz_cakisma_reddedilir(env):
    a = env.chain.add_license_record("2026-KON-300", "QmA", "cc" * 32)
    idx = a["block_number"]
    rec = env.chain._rec(idx)
    m_new = env.chain.message(idx, rec, version=1, ipfs_cid="QmB", document_hash="dd" * 32)
    wrong_x = (env.x + 1) % tch.Q  # yanlış trapdoor (ör. 2 kurumun payıyla tahmin)
    r2, s2 = collide(wrong_x, int.from_bytes(rec["h"], "big"), m_new)
    with pytest.raises(besu_rpc.Reverted, match="no valid collision"):
        env.c.transact(env.acct, env.cid, "redact", *_redact_args(env, idx, "QmB", "dd" * 32, r2, s2))
    # durum alanı redaction ile değiştirilemez: mesaj status'u sabit tutar
    m_status = env.chain.message(idx, rec, version=1, status="CLOSED")
    r3, s3 = collide(env.x, int.from_bytes(rec["h"], "big"), m_status)
    with pytest.raises(besu_rpc.Reverted, match="no valid collision"):
        env.c.transact(env.acct, env.cid, "redact", *_redact_args(env, idx, "QmA", "cc" * 32, r3, s3))
