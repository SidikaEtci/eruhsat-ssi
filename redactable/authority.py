"""Trapdoor Authority servisi. Calistir: AUTH_ID=1 DKG_SESSION=setup-1 uvicorn authority:app --port 9001
Dealer yok: ilk açılışta diğer otoritelerle GJKR DKG çalıştırır, x_i yalnızca bu serviste kalır."""
import json, os, threading, time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

import dkg
import net
import tch
from consortium import NAMES, N, T, BOARD_PORT, port

AUTH_ID = int(os.environ["AUTH_ID"])
SESSION = os.environ.get("DKG_SESSION", "setup")
DATA = Path(__file__).parent / "data"
SHARE_FILE = DATA / "shares" / f"share_{AUTH_ID}.json"
PUB_FILE = DATA / "pub.json"
LOG = DATA / f"authority_{AUTH_ID}.log"
# Besu defterinde her kurum kaydı kendi düğümünden okur (kurum i ↔ düğüm i, RPC 8544+i)
BESU_RPC = os.environ.get("AUTHORITY_BESU_RPC") or f"http://127.0.0.1:{8544 + AUTH_ID}"

board = net.HttpBroadcast(f"http://127.0.0.1:{BOARD_PORT}")
priv = net.HttpPrivate(AUTH_ID, port)
state = {"pk": None, "x": None, "error": None}
k_sessions, k_lock = {}, threading.Lock()  # tek kullanımlık k payları


def _write_private(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def _setup():
    """Pay varsa yükle; yoksa x için DKG çalıştır."""
    try:
        if SHARE_FILE.exists() and PUB_FILE.exists():
            state["x"] = int(json.loads(SHARE_FILE.read_text())["x"], 16)
            state["pk"] = tch.PublicKey.from_dict(json.loads(PUB_FILE.read_text()))
            return
        res = dkg.DKGParty(AUTH_ID, N, T, f"x:{SESSION}", board, priv, timeout=60).run()
        _write_private(SHARE_FILE, {"i": AUTH_ID, "x": hex(res.x_i), "x2": hex(res.xp_i)})
        tmp = PUB_FILE.with_suffix(f".{AUTH_ID}.tmp")  # herkes aynı içeriği yazar
        tmp.write_text(json.dumps(res.pub.to_dict(), indent=2))
        tmp.replace(PUB_FILE)
        state["x"], state["pk"] = res.x_i, res.pub
        print(f"[{AUTH_ID}] DKG tamam. QUAL={res.pub.qual}, elenen={res.disqualified}")
    except Exception as e:
        state["error"] = str(e)
        print(f"[{AUTH_ID}] DKG hatası: {e}")


@asynccontextmanager
async def lifespan(_app):
    threading.Thread(target=_setup, daemon=True).start()
    yield


app = FastAPI(title=f"Authority {AUTH_ID}: {NAMES[AUTH_ID]}", lifespan=lifespan)


def _ready():
    if state["pk"] is None:
        raise HTTPException(503, f"DKG henüz bitmedi {state['error'] or ''}".strip())
    return state["pk"]


class PrivMsg(BaseModel):
    session: str
    round: int
    sender: int
    payload: dict


class Req(BaseModel):
    session: str  # k-DKG oturumu (redaction isteğine özel)
    m: str        # eski mesaj
    m_new: str    # yeni mesaj
    h: str        # hash (hex)
    r: str        # mevcut r (hex)
    s: str        # mevcut s (hex)
    reason: str = ""  # düzeltme gerekçesi
    ledger: dict | None = None  # Besu defteri: {"address", "idx"} (dosya defterinde yok)


def _check_ledger(q: Req):
    """Koordinatöre güvenme: eski mesaj ve h, kurumun kendi Besu düğümündeki kayıtla aynı mı?"""
    if not q.ledger:
        return
    try:
        import besu_rpc
        c = besu_rpc.Contract(besu_rpc.Rpc(BESU_RPC, timeout=5), q.ledger["address"])
        idx = int(q.ledger["idx"])
        on_m, on_h = c.call("messageOf", idx), c.call("thresholdHash", idx)  # TCH ve TPCH defterinde aynı
    except Exception as e:
        raise HTTPException(403, f"Kayıt kendi Besu düğümümden okunamadı: {e}")
    if on_m != q.m or int.from_bytes(on_h, "big") != int(q.h, 16):
        raise HTTPException(403, "İstek, Besu'daki kayıtla uyuşmuyor")


@app.get("/health")
def health():
    return {"id": AUTH_ID, "name": NAMES[AUTH_ID], "ready": state["pk"] is not None,
            "error": state["error"]}


@app.get("/pub")
def pub():
    return _ready().to_dict()


@app.post("/dkg/private")
def dkg_private(msg: PrivMsg):
    priv.deliver(msg.session, msg.round, msg.sender, msg.payload)
    return {"ok": True}


@app.post("/redact/start")
def redact_start(q: Req):
    """Bu redaction için k-DKG'ye katıl, K'yı döndür. k_i (hsh, m_new)'e bağlanır."""
    pk = _ready()
    h = int(q.h, 16)
    if not tch.verify(pk, q.m, h, int(q.r, 16), int(q.s, 16)):
        raise HTTPException(400, "Kayıt zincirdeki hash ile uyuşmuyor")
    _check_ledger(q)
    with k_lock:
        if q.session in k_sessions:
            raise HTTPException(409, "Bu k oturumu zaten kullanıldı")
        k_sessions[q.session] = None  # yer ayır
    res = dkg.DKGParty(AUTH_ID, N, T, f"k:{q.session}", board, priv, timeout=20).run()
    with k_lock:
        k_sessions[q.session] = {"h": h, "m_new": q.m_new, "k": res.x_i, "kpub": res.pub}
    return res.pub.to_dict()


@app.post("/partial")
def partial(q: Req):
    pk = _ready()
    h = int(q.h, 16)
    if not tch.verify(pk, q.m, h, int(q.r, 16), int(q.s, 16)):
        raise HTTPException(400, "Kayıt zincirdeki hash ile uyuşmuyor")
    _check_ledger(q)
    # Gercekte burada insan/kural motoru onayi olur. Prototipte: gerekce zorunlu.
    if len(q.reason.strip()) < 5:
        raise HTTPException(403, "Onay vermedi: gerekçe yetersiz (en az 5 karakter)")
    with k_lock:
        ks = k_sessions.get(q.session)
        if not ks or "k" not in ks:
            raise HTTPException(409, "k oturumu yok ya da zaten kullanıldı")
        if ks["h"] != h or ks["m_new"] != q.m_new:
            raise HTTPException(409, "k oturumu başka bir isteğe bağlı")
        k_i, kpub = ks.pop("k"), ks["kpub"]  # tek kullanım: k_i silinir
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps({"t": time.time(), "reason": q.reason, "h": q.h[:16]}, ensure_ascii=False) + "\n")
    return tch.partial_adapt(pk, kpub, AUTH_ID, state["x"], k_i, h, q.m_new)
