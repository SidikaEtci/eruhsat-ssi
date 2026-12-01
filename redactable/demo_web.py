"""Web demosu. Önce otoriteler: bash redactable/run_authorities.sh
Sonra:  python redactable/demo_web.py   → tarayıcıda http://localhost:8080
Ruhsat zincirine dokunmaz: data/demo_chain.json kullanır."""
import copy
import importlib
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


@app.get("/api/status")
def status():
    auths = []
    for i in range(1, N + 1):
        h = _get(f"http://127.0.0.1:{port(i)}/health")
        auths.append({"id": i, "name": NAMES[i], "port": port(i), "up": h is not None,
                      "ready": bool(h and h.get("ready")), "error": h and h.get("error")})
    board_up = _get(f"http://127.0.0.1:{BOARD_PORT}/get?session=ping&round=0") is not None
    pub = None
    if PUB_FILE.exists():
        import json
        d = json.loads(PUB_FILE.read_text())
        pub = {"y": short(d["y"]), "qual": d["qual"], "n": d["n"], "t": d["t"], "keys": list(d)}
    return {"authorities": auths, "board_up": board_up, "pub": pub, "n": N, "t": T}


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


if __name__ == "__main__":
    import uvicorn
    print("Web demo: http://localhost:8080")
    uvicorn.run(app, host="127.0.0.1", port=8080, log_level="warning")
