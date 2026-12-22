"""DkgBoard.sol ve gizli pay zarfı testleri. Sözleşme testleri canlı Besu ağı ister; yoksa atlanır."""
import os
import secrets
import threading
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


needs_besu = pytest.mark.skipif(not _besu_up(), reason=f"Besu düğümü yok ({RPC})")

eth_account = pytest.importorskip("eth_account")
import besu_dkg  # noqa: E402
import besu_rpc  # noqa: E402
import dkg  # noqa: E402
from besu_dkg import BesuBoard, BoardNotReady, Identity, decode_payload, encode_payload  # noqa: E402
from test_dkg import AnswersCorrectly, DoesNotAnswer, WrongFeldman, assert_consistent  # noqa: E402

WINDOW = 4


# ---------------------------------------------------------------- kodlama ve zarf (ağ gerekmez)
@pytest.mark.parametrize("rnd,payload", [
    (dkg.R_COMMIT, {"C": ["0x1", hex(dkg.P - 1), "0xff"]}),
    (dkg.R_COMPLAIN, {"against": [2, 5]}),
    (dkg.R_COMPLAIN, {"against": []}),
    (dkg.R_ANSWER, {"answers": {"3": ["0x7", "0x8"]}}),
    (dkg.R_FELDMAN, {"A": []}),
    (dkg.R_FCOMPLAIN, {"complaints": {}}),
    (dkg.R_RECON, {"shares": {"1": ["0x1", "0x2"], "4": ["0x3", "0x4"]}})])
def test_kodlama_gidis_donus(rnd, payload):
    assert decode_payload(rnd, encode_payload(rnd, payload)) == payload


@pytest.mark.parametrize("rnd", [1, 3, 4, 5, 6])
def test_bozuk_duyuru_bos_sayilir(rnd):
    assert decode_payload(rnd, b"\x01\x02\x03") == {}


@pytest.fixture
def box():
    ids = {i: Identity.new() for i in range(1, 4)}
    board = SimpleNamespace(chain_id=1337, address="0x" + "ab" * 20,
                            accounts={i: v.address for i, v in ids.items()},
                            enc_keys={i: v.enc_pub for i, v in ids.items()})
    return ids, board, {"s": "0x7b", "s2": hex(dkg.Q - 1)}


def test_zarf_yalnizca_aliciya_acilir(box):
    ids, board, pay = box
    env = ids[1].seal(board, "k:a", 1, 1, 2, pay)
    assert ids[2].open(board, "k:a", 1, 1, 2, env) == pay
    assert ids[2].from_dict(ids[2].to_dict()).open(board, "k:a", 1, 1, 2, env) == pay
    with pytest.raises(ValueError, match="açılamadı"):
        ids[3].open(board, "k:a", 1, 1, 2, env)  # başkasının anahtarı


def test_sahte_ve_tekrarlanan_zarf_reddedilir(box):
    ids, board, pay = box
    forged = ids[3].seal(board, "k:a", 1, 1, 2, pay)  # 3, kendini 1 gibi gösteriyor
    env = ids[1].seal(board, "k:a", 1, 1, 2, pay)
    flipped = {**env, "box": env["box"][:-2] + f"{int(env['box'][-2:], 16) ^ 1:02x}"}
    cases = [("k:a", 1, 1, forged), ("k:b", 1, 1, env), ("k:a", 2, 1, env), ("k:a", 1, 3, env),
             ("k:a", 1, 1, flipped), ("k:a", 1, 1, {}), ("k:a", 1, 1, {"box": "zz", "sig": "00"}), ("k:a", 1, 9, env)]
    for session, rnd, sender, e in cases:
        with pytest.raises(ValueError):
            ids[2].open(board, session, rnd, sender, 2, e)


# ---------------------------------------------------------------- sözleşme
@pytest.fixture(scope="module")
def net():
    rpc = besu_rpc.Rpc(RPC)
    ids = {i: Identity.new() for i in range(1, 6)}
    address, _ = besu_dkg.deploy_contract(rpc, eth_account.Account.create(),
                                          [(v.address, v.enc_pub) for v in ids.values()], window=WINDOW)
    return SimpleNamespace(rpc=rpc, ids=ids, address=address, board=lambda i: BesuBoard(RPC, address, ids[i]))


def _parallel(fns):
    out, errs = {}, []

    def go(k, f):
        try:
            out[k] = f()
        except Exception as e:
            errs.append(e)
    ths = [threading.Thread(target=go, args=kv) for kv in fns.items()]
    [t.start() for t in ths]
    [t.join() for t in ths]
    if errs:
        raise errs[0]
    return out


def _dkg(net, party_cls=None, offline=()):
    session, priv = secrets.token_hex(8), dkg.MemoryPrivate()
    return _parallel({i: (party_cls or {}).get(i, dkg.DKGParty)(
        i, 5, 2, session, net.board(i), priv, 3.0).run for i in net.ids if i not in offline})


@needs_besu
def test_durust_dkg(net):
    assert assert_consistent(_dkg(net)).qual == [1, 2, 3, 4, 5]


@needs_besu
def test_hileli_dagitici(net):
    """Şikâyet, cevap ve yeniden kurma turları da zincir üzerinden aynı sonucu verir."""
    runs = _parallel({"cevapli": lambda: _dkg(net, {1: AnswersCorrectly}),
                      "sessiz": lambda: _dkg(net, {1: DoesNotAnswer}),
                      "feldman": lambda: _dkg(net, {2: WrongFeldman})})
    assert assert_consistent(runs["cevapli"]).qual == [1, 2, 3, 4, 5]
    assert assert_consistent(runs["sessiz"]).qual == [2, 3, 4, 5]
    assert assert_consistent(runs["feldman"]).qual == [1, 2, 3, 4, 5]
    assert runs["feldman"][1].reconstructed == [2]


@needs_besu
def test_kapali_kurum_ve_gec_duyuru(net):
    res = _dkg(net, offline=(4,))
    pubs = [r.pub for r in res.values()]
    assert all(p.y == pubs[0].y and p.qual == [1, 2, 3, 5] for p in pubs)

    session = secrets.token_hex(8)
    net.board(1).post(session, 1, 1, {"C": []})
    assert net.board(1).collect(session, 1, [1, 2, 3, 4, 5], 0) == {1: {"C": []}}  # pencere doldu
    with pytest.raises(RuntimeError, match="round closed"):
        net.board(4).post(session, 1, 4, {"C": []})
    net.board(1).post(session, 2, 1, {"against": []})
    with pytest.raises(RuntimeError, match="not in session"):
        net.board(4).post(session, 2, 4, {"against": []})


@needs_besu
def test_pano_kurallari(net):
    session, b1 = secrets.token_hex(8), net.board(1)
    with pytest.raises(RuntimeError, match="not an authority"):
        BesuBoard(RPC, net.address, Identity.new()).post(session, 1, 1, {"C": []})
    b1.post(session, 1, 1, {"C": ["0x5"]})
    with pytest.raises(RuntimeError, match="already posted"):
        b1.post(session, 1, 1, {"C": ["0x6"]})
    with pytest.raises(RuntimeError, match="previous round open"):
        b1.post(session, 2, 1, {"against": []})
    # sender alanı ne derse desin duyuru, imzalayan hesabın adına yazılır
    net.board(2).post(session, 1, 3, {"C": ["0x9"]})
    assert b1.fetch(session, 1) == {1: {"C": ["0x5"]}, 2: {"C": ["0x9"]}}
    for rnd in (0, 7):
        with pytest.raises(besu_rpc.Reverted, match="bad round"):
            b1.c.transact(net.ids[1].account, b1.chain_id, "post", b"\x00" * 32, rnd, b"")


@needs_besu
def test_kurum_yanlis_panoyu_reddeder(net, tmp_path, monkeypatch):
    f = tmp_path / "dkg_board.json"
    monkeypatch.setattr(besu_dkg, "DEPLOY_FILE", f)
    with pytest.raises(BoardNotReady, match="kurulmamış"):
        besu_dkg.load_board(RPC, 1, net.ids[1])
    f.write_text(f'{{"address": "{net.address}"}}')
    assert besu_dkg.load_board(RPC, 1, net.ids[1]).accounts[1] == net.ids[1].address
    with pytest.raises(BoardNotReady, match="tanımıyor"):
        besu_dkg.load_board(RPC, 1, Identity.new())
    f.write_text('{"address": "0x%s"}' % ("11" * 20))
    with pytest.raises(BoardNotReady, match="beklenen DkgBoard kodu yok"):
        besu_dkg.load_board(RPC, 1, net.ids[1])
