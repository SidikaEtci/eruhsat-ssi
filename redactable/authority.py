"""Trapdoor Authority servisi. Calistir: AUTH_ID=1 DKG_SESSION=setup-1 uvicorn authority:app --port 9001
Dealer yok: ilk açılışta diğer otoritelerle GJKR DKG çalıştırır, x_i yalnızca bu serviste kalır.
DKG duyuruları Besu'daki DkgBoard sözleşmesine yazılır (besu_dkg.py). DKG_BOARD=http yalnızca
Besu'suz geliştirme içindir (board.py, dosya defteri)."""
import json, os, threading, time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel

import dkg
import kanit
import net
import sahip
import tch
from consortium import NAMES, N, T, BOARD_PORT, port

AUTH_ID = int(os.environ["AUTH_ID"])
SESSION = os.environ.get("DKG_SESSION", "setup")
DATA = Path(__file__).parent / "data"
SHARE_FILE = DATA / "shares" / f"share_{AUTH_ID}.json"
SIGN_FILE = DATA / "shares" / f"sign_{AUTH_ID}.json"  # onay imzası anahtarı (DKG payından ayrı)
BOARD_KEY_FILE = DATA / "shares" / f"besu_{AUTH_ID}.json"  # pano hesabı + gizli pay şifre anahtarı
PUB_FILE = DATA / "pub.json"
LOG = DATA / f"authority_{AUTH_ID}.log"
# Besu defterinde her kurum kaydı kendi düğümünden okur (kurum i ↔ düğüm i, RPC 8544+i)
BESU_RPC = os.environ.get("AUTHORITY_BESU_RPC") or f"http://127.0.0.1:{8544 + AUTH_ID}"

BOARD_MODE = os.environ.get("DKG_BOARD", "besu")
if BOARD_MODE not in ("besu", "http"):
    raise SystemExit(f"DKG_BOARD besu ya da http olmalı (gelen: {BOARD_MODE})")
if BOARD_MODE == "besu":
    import besu_dkg

state = {"pk": None, "x": None, "error": None, "sign": None, "identity": None}
k_sessions, k_lock = {}, threading.Lock()  # tek kullanımlık k payları


def _write_private(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj))
    os.chmod(tmp, 0o600)
    tmp.replace(path)


def _sign_key() -> kanit.SignKey:
    """Onay imzası anahtarı: açık anahtar TpchLedger kurulurken authKey[i] olarak yazılır."""
    if state["sign"] is None:
        if SIGN_FILE.exists():
            state["sign"] = kanit.SignKey.from_dict(json.loads(SIGN_FILE.read_text()))
        else:
            state["sign"] = kanit.SignKey.new()
            _write_private(SIGN_FILE, state["sign"].to_dict())
    return state["sign"]


_board, _board_lock = {"mtime": None, "obj": None}, threading.Lock()


def _identity():
    """Kurumun pano hesabı: açık kısmı DkgBoard kurulurken zincire yazılır (GET /dkgkey)."""
    if state["identity"] is None:
        if BOARD_KEY_FILE.exists():
            state["identity"] = besu_dkg.Identity.from_dict(json.loads(BOARD_KEY_FILE.read_text()))
        else:
            state["identity"] = besu_dkg.Identity.new()
            _write_private(BOARD_KEY_FILE, state["identity"].to_dict())
    return state["identity"]


def _get_board():
    """Yayın kanalı. Pano yeniden kurulursa (deploy) yeni adresi kendiliğinden alır."""
    if BOARD_MODE == "http":
        return net.HttpBroadcast(f"http://127.0.0.1:{BOARD_PORT}")
    with _board_lock:
        f = besu_dkg.DEPLOY_FILE
        mtime = f.stat().st_mtime_ns if f.exists() else None
        if _board["obj"] is None or _board["mtime"] != mtime:
            _board.update(obj=besu_dkg.load_board(BESU_RPC, AUTH_ID, _identity()), mtime=mtime)
        return _board["obj"]


def _seal(session, rnd, receiver, payload):
    return _identity().seal(_get_board(), session, rnd, AUTH_ID, receiver, payload)


priv = net.HttpPrivate(AUTH_ID, port, seal=_seal if BOARD_MODE == "besu" else None)


def _run_dkg(session: str, http_timeout: float) -> dkg.DKGResult:
    timeout = besu_dkg.PRIVATE_TIMEOUT if BOARD_MODE == "besu" else http_timeout
    return dkg.DKGParty(AUTH_ID, N, T, session, _get_board(), priv, timeout=timeout).run()


def _wait_board():
    """İlk kurulumda pano, kurum hesapları belli olduktan sonra kurulur: hazır olana kadar bekle."""
    while True:
        try:
            _get_board()
            state["error"] = None
            return
        except Exception as e:  # kurulmamış, başka kurumlara ait ya da düğüme ulaşılamıyor
            state["error"] = str(e)
            time.sleep(1)


def _setup():
    """Pay varsa yükle; yoksa x için DKG çalıştır."""
    _sign_key()
    try:
        if SHARE_FILE.exists() and PUB_FILE.exists():
            state["x"] = int(json.loads(SHARE_FILE.read_text())["x"], 16)
            state["pk"] = tch.PublicKey.from_dict(json.loads(PUB_FILE.read_text()))
            return
        _wait_board()
        res = _run_dkg(f"x:{SESSION}", http_timeout=60)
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
    if BOARD_MODE == "besu":
        _identity()  # istekler gelmeden önce bir kez üretilsin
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
    # Besu defterinde zorunlu: kim, neden, hangi belgeyle
    reason_type: str = ""        # YANLIS_KAYIT | UNUTULMA
    uid: str = ""                # talep eden kullanıcı
    uid_sig: dict | None = None  # {"R", "s"}: kanit.request_digest üzerinde σ_uid
    source: dict | None = None   # {"org", "doc_type", "R", "s"}: kaynak kurum imzası
    new_cid: str = ""
    new_doc_hash: str = ""
    owner_request: dict | None = None  # uid cüzdan adresiyse: sahibin MetaMask ile imzaladığı talep (sahip.py)


def _deny(msg: str):
    raise HTTPException(403, f"Onay vermedi: {msg}")


def _check_ledger(q: Req, rules: bool = True) -> bytes | None:
    """Koordinatöre güvenme: isteği kurumun kendi Besu düğümündeki kayıtla karşılaştır.
    Kurallar: aynı kayıt, en güncel kayıt, gerekçe türü ↔ kaynak kurum, kaynak imzası,
    yeni mesaj isteğe uygun, talep edenin imzası. Döner: redaction bağlamı (ctx)."""
    if not q.ledger:
        return None
    try:
        import besu_rpc
        c = besu_rpc.Contract(besu_rpc.Rpc(BESU_RPC, timeout=5), q.ledger["address"])
        idx = int(q.ledger["idx"])
        on_m, on_h = c.call("messageOf", idx), c.call("thresholdHash", idx)  # TpchLedger
        lid, _cid, doc, status, _ed, _ctd, _cr, ver, _ctx = c.call("getRecord", idx)
        found, latest = c.call("latestIndex", lid)
        prev = c.call("linkOf", idx - 1) if idx else None
        chain_id = int(c.rpc("eth_chainId"), 16)
        src = q.source or {}
        org, doc_type = src.get("org", ""), src.get("doc_type", "")
        org_pk = c.call("orgKey", org) if org else b""
        allowed = c.call("canIssue", org, doc_type) if org else False
        user_pk = c.call("userKey", q.uid) if q.uid else b""
    except Exception as e:
        raise HTTPException(403, f"Kayıt kendi Besu düğümümden okunamadı: {e}")
    if on_m != q.m or int.from_bytes(on_h, "big") != int(q.h, 16):
        raise HTTPException(403, "İstek, Besu'daki kayıtla uyuşmuyor")
    if not rules:
        return None
    if not found or latest != idx:
        _deny(f"{lid} için en güncel kayıt {latest}, istek eski kayda ({idx})")
    if q.reason_type not in kanit.REASON_TYPES:
        _deny(f"gerekçe türü YANLIS_KAYIT ya da UNUTULMA olmalı (gelen: {q.reason_type or '-'})")
    if org not in kanit.REASON_SOURCES[q.reason_type]:
        _deny(f"{q.reason_type} için kaynak kurum {'/'.join(sorted(kanit.REASON_SOURCES[q.reason_type]))} olmalı")
    if not allowed or not org_pk:
        _deny(f"{org or '-'} kurumu {doc_type or '-'} türünde belge düzenleyemez")
    sd = kanit.source_digest(chain_id, q.ledger["address"], lid, doc_type, q.new_doc_hash, q.new_cid)
    try:
        src_ok = kanit.schnorr_verify(int.from_bytes(org_pk, "big"), sd, *kanit.sig_bytes(src))
    except (KeyError, ValueError):
        src_ok = False
    if not src_ok:
        _deny(f"yeni belge {org} tarafından imzalanmamış")
    if q.m_new != kanit.tpch_msg(chain_id, q.ledger["address"], idx, ver + 1, lid, q.new_cid,
                                 q.new_doc_hash, status, prev):
        _deny("yeni mesaj, istenen belgeyle uyuşmuyor")
    if sahip.is_owner(q.uid):  # sahibin anahtarı sunucuda: talebi gerçekten sahibi mi imzaladı?
        o = q.owner_request or {}
        if not sahip.verify(o, q.uid):
            _deny("ruhsat sahibinin MetaMask onayı yok ya da geçersiz")
        if o["license_id"] != lid or o["document_hash"] != doc or q.reason != sahip.reason(o["corrections"]):
            _deny("ruhsat sahibinin onayı bu kayıt için değil")
    ctx = kanit.ctx_digest(kanit.reason_digest(q.reason), kanit.REASON_TYPES[q.reason_type], sd, org)
    try:
        uid_ok = bool(user_pk) and kanit.schnorr_verify(
            int.from_bytes(user_pk, "big"), kanit.request_digest(q.m_new, ctx, q.uid), *kanit.sig_bytes(q.uid_sig or {}))
    except (KeyError, ValueError):
        uid_ok = False
    if not uid_ok:
        _deny(f"talep eden ({q.uid or '-'}) zincirde kayıtlı değil ya da imzası geçersiz")
    return ctx


@app.get("/health")
def health():
    return {"id": AUTH_ID, "name": NAMES[AUTH_ID], "ready": state["pk"] is not None,
            "error": state["error"]}


@app.get("/pub")
def pub():
    return _ready().to_dict()


@app.get("/signkey")
def signkey():
    """Onay imzası açık anahtarı (TpchLedger kurulumunda authKey olarak yazılır)."""
    return {"id": AUTH_ID, "pk": hex(_sign_key().pk)}


@app.get("/dkgkey")
def dkgkey():
    """Pano hesabı ve gizli pay şifre anahtarının açık kısmı (DkgBoard kurulumunda yazılır)."""
    if BOARD_MODE != "besu":
        raise HTTPException(404, "DKG_BOARD=http: Besu panosu kullanılmıyor")
    return {"id": AUTH_ID, "address": _identity().address, "enc": _identity().enc_pub.hex()}


@app.post("/dkg/private")
def dkg_private(msg: PrivMsg):
    payload = msg.payload
    if BOARD_MODE == "besu":
        try:
            board = _get_board()
        except Exception as e:  # gönderen yeniden dener
            raise HTTPException(503, f"Pano hazır değil: {e}")
        try:
            payload = _identity().open(board, msg.session, msg.round, msg.sender, AUTH_ID, payload)
        except ValueError as e:
            raise HTTPException(403, f"Gizli pay reddedildi: {e}")
    priv.deliver(msg.session, msg.round, msg.sender, payload)
    return {"ok": True}


@app.post("/redact/start")
def redact_start(q: Req):
    """Bu redaction için k-DKG'ye katıl, K'yı döndür. k_i (hsh, m_new)'e bağlanır."""
    pk = _ready()
    if q.ledger and BOARD_MODE != "besu":
        raise HTTPException(409, "Besu kaydı için DKG duyuruları da Besu'da olmalı (DKG_BOARD=http ile çalışıyor)")
    h = int(q.h, 16)
    if not tch.verify(pk, q.m, h, int(q.r, 16), int(q.s, 16)):
        raise HTTPException(400, "Kayıt zincirdeki hash ile uyuşmuyor")
    _check_ledger(q, rules=False)  # kurallar /partial'da: her kurumun kararı ayrı görünsün
    try:
        _get_board()
    except Exception as e:
        raise HTTPException(503, f"DKG panosu hazır değil: {e}")
    with k_lock:
        if q.session in k_sessions:
            raise HTTPException(409, "Bu k oturumu zaten kullanıldı")
        k_sessions[q.session] = None  # yer ayır
    res = _run_dkg(f"k:{q.session}", http_timeout=20)
    with k_lock:
        k_sessions[q.session] = {"h": h, "m_new": q.m_new, "k": res.x_i, "kpub": res.pub}
    return res.pub.to_dict()


@app.post("/partial")
def partial(q: Req):
    pk = _ready()
    h = int(q.h, 16)
    if not tch.verify(pk, q.m, h, int(q.r, 16), int(q.s, 16)):
        raise HTTPException(400, "Kayıt zincirdeki hash ile uyuşmuyor")
    ctx = _check_ledger(q)
    # Gerçekte burada ayrıca insan onayı olur. Prototipte kural motoru: _check_ledger + gerekçe.
    if len(q.reason.strip()) < 5:
        _deny("gerekçe yetersiz (en az 5 karakter)")
    with k_lock:
        ks = k_sessions.get(q.session)
        if not ks or "k" not in ks:
            raise HTTPException(409, "k oturumu yok ya da zaten kullanıldı")
        if ks["h"] != h or ks["m_new"] != q.m_new:
            raise HTTPException(409, "k oturumu başka bir isteğe bağlı")
        k_i, kpub = ks.pop("k"), ks["kpub"]  # tek kullanım: k_i silinir
    share = tch.partial_adapt(pk, kpub, AUTH_ID, state["x"], k_i, h, q.m_new)
    entry = {"t": time.time(), "reason": q.reason, "h": q.h[:16]}
    if ctx is not None:  # Besu: onay imzası, sözleşme en az 3 tanesini ister
        sig = kanit.schnorr_sign(_sign_key(), kanit.approval_digest(q.m_new, ctx, q.uid))
        share["approval"] = {"id": AUTH_ID, **kanit.sig_hex(sig)}
        entry.update({"ledger": q.ledger, "uid": q.uid, "reason_type": q.reason_type,
                      "source": {"org": q.source["org"], "doc_type": q.source["doc_type"]},
                      "new_doc_hash": q.new_doc_hash, "ctx": ctx.hex()})
    with open(LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(entry, ensure_ascii=False) + "\n")
    return share
