"""Web demosu. Önce Besu ağı ve otoriteler: bash ~/besu-qbft/start.sh; bash redactable/run_authorities.sh
Sonra:  python redactable/demo_web.py   → tarayıcıda http://localhost:8080
Ruhsat zincirine dokunmaz: data/demo_chain.json kullanır."""
import copy
import importlib
import json
import os
import stat
import subprocess
import sys
import threading
from pathlib import Path

import requests
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from pydantic import BaseModel

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import besu_rpc  # noqa: E402
import demo_dkg  # noqa: E402
from consortium import NAMES, N, T, BOARD_PORT, port  # noqa: E402

DATA = HERE / "data"
PUB_FILE = DATA / "pub.json"
app = FastAPI(title="E-Ruhsat Redactable Blockchain Demo")
_lock = threading.Lock()
_chain = {"mod": None, "mtime": None}
short = lambda h: h[:14] + "..."


def chain_mod():
    """chain.py açılışta pub.json'u okur; DKG yenilenirse modülü yeniden yükle."""
    if not PUB_FILE.exists():
        raise HTTPException(409, "Anahtar yok: önce run_authorities.sh ile DKG kurulumunu yapın")
    mt = PUB_FILE.stat().st_mtime
    if _chain["mod"] is None or _chain["mtime"] != mt:
        import chain
        _chain["mod"] = importlib.reload(chain) if _chain["mod"] else chain
        _chain["mtime"] = mt
    m = _chain["mod"]
    m.CHAIN_FILE = DATA / "demo_chain.json"
    return m


def _get(url):
    try:
        r = requests.get(url, timeout=1.5)
        return r.json() if r.status_code == 200 else None
    except requests.RequestException:
        return None


@app.get("/")
def index():
    return FileResponse(HERE / "web" / "index.html")


def _board() -> dict:
    """DKG yayın kanalı: Besu'daki DkgBoard ya da (DKG_BOARD=http) board.py."""
    if os.environ.get("DKG_BOARD") == "http":
        return {"kind": "http", "up": _get(f"http://127.0.0.1:{BOARD_PORT}/get?session=ping&round=0") is not None}
    import besu_dkg
    if not besu_dkg.DEPLOY_FILE.exists():
        return {"kind": "besu", "up": False}
    address = json.loads(besu_dkg.DEPLOY_FILE.read_text())["address"]
    try:
        code = besu_rpc.Rpc(besu_dkg.RPC_URL, timeout=1.5)("eth_getCode", address, "latest")
        return {"kind": "besu", "up": code != "0x", "address": address}
    except (requests.RequestException, RuntimeError):
        return {"kind": "besu", "up": False, "address": address}


@app.get("/api/status")
def status():
    auths = []
    for i in range(1, N + 1):
        h = _get(f"http://127.0.0.1:{port(i)}/health")
        auths.append({"id": i, "name": NAMES[i], "port": port(i), "up": h is not None,
                      "ready": bool(h and h.get("ready")), "error": h and h.get("error")})
    board = _board()
    pub = None
    if PUB_FILE.exists():
        d = json.loads(PUB_FILE.read_text())
        pub = {"y": short(d["y"]), "qual": d["qual"], "n": d["n"], "t": d["t"], "keys": list(d)}
    return {"authorities": auths, "board": board, "pub": pub, "n": N, "t": T}


@app.get("/api/keys")
def keys():
    """Pay dosyalarının yalnızca adı, izni ve boyutu (içerik ASLA gösterilmez)."""
    files = []
    sdir = DATA / "shares"
    if sdir.exists():
        for f in sorted(sdir.glob("share_*.json")):
            st = f.stat()
            files.append({"name": f"data/shares/{f.name}", "mode": stat.filemode(st.st_mode),
                          "size": st.st_size})
    return {"shares": files, "pub_exists": PUB_FILE.exists()}


def _pattern(i):
    return f"authority:app --port {port(i)}"


@app.post("/api/authority/{i}/stop")
def stop(i: int):
    if not 1 <= i <= N:
        raise HTTPException(404)
    subprocess.run(["pkill", "-f", _pattern(i)])
    return {"ok": True}


@app.post("/api/authority/{i}/start")
def start(i: int):
    if not 1 <= i <= N:
        raise HTTPException(404)
    if _get(f"http://127.0.0.1:{port(i)}/health"):
        return {"ok": True, "already": True}
    if not (DATA / "shares" / f"share_{i}.json").exists():
        raise HTTPException(409, "Bu otoritenin payı yok; tüm kurulumu run_authorities.sh ile yapın")
    # Payını dosyadan yükler, yeni DKG yapmaz
    subprocess.Popen([sys.executable, "-m", "uvicorn", "authority:app", "--port", str(port(i)),
                      "--log-level", "warning"], cwd=HERE, env={**os.environ, "AUTH_ID": str(i)})
    return {"ok": True}


class Sim(BaseModel):
    scenario: str


@app.post("/api/dkg/simulate")
def simulate(q: Sim):
    if q.scenario not in demo_dkg.SCENARIOS:
        raise HTTPException(404, "Bilinmeyen senaryo")
    return demo_dkg.simulate(q.scenario)


@app.get("/api/dkg/scenarios")
def scenarios():
    return [{"id": k, "title": v[0]} for k, v in demo_dkg.SCENARIOS.items()]


def _view(c):
    m = chain_mod()
    ok, message = c.verify_chain()
    blocks = []
    for b in c.blocks:
        valid = m.tch.verify(m.PK, m.msg(b), *m._hrs(b))
        blocks.append({"n": b["block_number"], "data": b["data"], "hash": short(b["hash"]),
                       "r": short(b["r"]), "s": short(b["s"]), "prev": short(b["previous_hash"]),
                       "valid": valid, "redactions": b["redactions"]})
    return {"valid": ok, "message": message, "blocks": blocks}


@app.get("/api/chain")
def get_chain():
    m = chain_mod()
    with _lock:
        return _view(m.RedactableChain())


@app.post("/api/chain/reset")
def reset():
    m = chain_mod()
    with _lock:
        c = m.RedactableChain(reset=True)
        c.add_block({"license_id": "2026-KON-001", "business": "Tekinler Cafe",
                     "address": "YANLIS ADRES, Selcuklu"})
        c.add_block({"license_id": "2026-KON-002", "business": "Meram Kebap", "address": "Meram, Konya"})
        c.add_block({"license_id": "2026-KON-003", "business": "Karatay Pide", "address": "Karatay, Konya"})
        return _view(c)


class Tamper(BaseModel):
    idx: int
    address: str = "SAHTE ADRES"


@app.post("/api/chain/tamper")
def tamper(q: Tamper):
    """Veriyi anahtarsız değiştirir, doğrular; dosyaya YAZMAZ."""
    m = chain_mod()
    with _lock:
        c = m.RedactableChain()
        c.blocks = copy.deepcopy(c.blocks)
        c.blocks[q.idx]["data"]["address"] = q.address
        return _view(c)


class Redact(BaseModel):
    idx: int
    address: str
    reason: str
    authorities: list[int]


@app.post("/api/redact")
def redact(q: Redact):
    m = chain_mod()
    with _lock:
        c = m.RedactableChain()
        if not 0 <= q.idx < len(c.blocks):
            raise HTTPException(404, "Blok yok")
        b = c.blocks[q.idx]
        before = {"hash": short(b["hash"]), "r": short(b["r"]), "s": short(b["s"]),
                  "address": b["data"].get("address")}
        try:
            decisions = c.redact(q.idx, {**b["data"], "address": q.address}, q.reason,
                                 q.authorities, strict=False)
            ok, msg_ = True, "Redaction yapıldı"
        except m.RedactionDenied as e:
            decisions, ok, msg_ = e.decisions, False, str(e)
        except RuntimeError as e:  # k-DKG için yeterli otorite yok
            decisions, ok, msg_ = [], False, str(e)
        b = c.blocks[q.idx]
        after = {"hash": short(b["hash"]), "r": short(b["r"]), "s": short(b["s"]),
                 "address": b["data"].get("address")}
        return {"ok": ok, "message": msg_, "decisions": decisions, "before": before,
                "after": after, "chain": _view(c)}


# ---------------- TPCH (politika + eşik) ----------------
_tp = {"mod": None, "mtime": None, "wallets": {}}
TPCH_USERS = ("ayse.yilmaz", "mehmet.kaya", "zeynep.demir")


def tpch_mod():
    """chain_tpch, chain'deki PK'yı açılışta alır; DKG yenilenince onu da yeniden yükle."""
    chain_mod()
    try:
        import chain_tpch
    except ImportError as e:
        raise HTTPException(409, f"TPCH modülleri yüklenemedi ({e}). Kurun: pip install -r requirements-tpch.txt")
    if _tp["mod"] is None or _tp["mtime"] != _chain["mtime"]:
        _tp["mod"] = importlib.reload(chain_tpch) if _tp["mod"] else chain_tpch
        _tp["mtime"], _tp["wallets"] = _chain["mtime"], {}
    m = _tp["mod"]
    m.CHAIN_FILE = DATA / "demo_chain_tpch.json"
    return m


def _aa_up():
    return _get("http://127.0.0.1:9100/health") is not None


def _need_aa():
    if not _aa_up():
        raise HTTPException(409, "Attribute Authority (9100) kapalı. run_authorities.sh yerine: bash redactable/run_tpch.sh")


def _wallet(m, uid):
    if uid not in _tp["wallets"]:
        _tp["wallets"][uid] = m.Wallet.enroll(uid)
    return _tp["wallets"][uid]


def _tview(m, c):
    ok, message = c.verify_chain()
    bad = None
    if not ok and message.startswith("Blok "):
        bad = int(message.split()[1].rstrip(":"))
    blocks = []
    for b in c.blocks:
        t = b["tpch"]
        blocks.append({"n": b["block_number"], "data": b["data"], "hash": short(b["hash"]),
                       "h1": short(t["h1"]), "h2": short(t["h2"]), "r1": short(t["r1"]), "r2": short(t["r2"]),
                       "uid": t["uid"], "policy": t["ct"]["policy"], "prev": short(b["previous_hash"]),
                       "valid": b["block_number"] != bad, "redactions": b["redactions"]})
    return {"valid": ok, "message": message, "blocks": blocks}


@app.get("/api/tpch/status")
def tpch_status():
    try:
        import abe
        from attr_authority import DEFAULT_POLICY, ROSTER
    except ImportError as e:
        return {"available": False, "error": f"{e}. Kurun: pip install -r requirements-tpch.txt"}
    tree = abe.parse(DEFAULT_POLICY)
    users = [{"uid": u, "attrs": ROSTER[u], "satisfies": abe.satisfy(tree, set(ROSTER[u])) is not None}
             for u in TPCH_USERS]
    return {"available": True, "aa_up": _aa_up(), "policy": DEFAULT_POLICY, "users": users}


@app.get("/api/tpch/chain")
def tpch_chain():
    m = tpch_mod()
    _need_aa()
    with _lock:
        return _tview(m, m.TpchChain())


@app.post("/api/tpch/reset")
def tpch_reset():
    """Kullanıcıları AA'ya kaydeder (σ_uid), 2 blok ekler (oluşturan: ayse.yilmaz)."""
    m = tpch_mod()
    _need_aa()
    from attr_authority import DEFAULT_POLICY
    with _lock:
        for u in TPCH_USERS:
            _wallet(m, u)
        c = m.TpchChain(reset=True)
        w = _wallet(m, "ayse.yilmaz")
        c.add_block({"license_id": "2026-KON-001", "business": "Tekinler Cafe",
                     "address": "YANLIS ADRES, Selcuklu"}, DEFAULT_POLICY, w)
        c.add_block({"license_id": "2026-KON-002", "business": "Meram Kebap",
                     "address": "Meram, Konya"}, DEFAULT_POLICY, w)
        return _tview(m, c)


@app.post("/api/tpch/tamper")
def tpch_tamper(q: Tamper):
    m = tpch_mod()
    _need_aa()
    with _lock:
        c = m.TpchChain()
        c.blocks = copy.deepcopy(c.blocks)
        c.blocks[q.idx]["data"]["address"] = q.address
        return _tview(m, c)


class TRedact(BaseModel):
    idx: int
    address: str
    reason: str
    uid: str
    authorities: list[int]


@app.post("/api/tpch/redact")
def tpch_redact(q: TRedact):
    m = tpch_mod()
    _need_aa()
    if q.uid not in TPCH_USERS:
        raise HTTPException(404, "Bilinmeyen kullanıcı")
    with _lock:
        c = m.TpchChain()
        if not 0 <= q.idx < len(c.blocks):
            raise HTTPException(404, "Blok yok. Önce 'Zinciri sıfırla'.")
        w = _wallet(m, q.uid)
        snap = lambda b: {"address": b["data"].get("address"), "hash": short(b["hash"]),  # noqa: E731
                          **{k: short(b["tpch"][k]) for k in ("h1", "h2", "r1", "r2")}}
        before = snap(c.blocks[q.idx])
        stage, decisions = "ok", []
        try:
            decisions = c.redact(q.idx, {**c.blocks[q.idx]["data"], "address": q.address}, q.reason,
                                 w, authority_ids=tuple(q.authorities))
            msg_ = "Redaction yapıldı"
        except m.PolicyDenied as e:
            stage, msg_ = "policy", str(e)
        except m.RedactionDenied as e:
            stage, msg_, decisions = "threshold", str(e), e.decisions
        except RuntimeError as e:  # k-DKG için yeterli otorite yok
            stage, msg_ = "threshold", str(e)
        return {"ok": stage == "ok", "stage": stage, "message": msg_, "uid": q.uid, "attrs": w.attrs,
                "decisions": decisions, "before": before, "after": snap(c.blocks[q.idx]),
                "chain": _tview(m, c)}


if __name__ == "__main__":
    import uvicorn
    print("Web demo: http://localhost:8080")
    uvicorn.run(app, host="127.0.0.1", port=8080, log_level="warning")
