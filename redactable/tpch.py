"""Eşikli politika tabanlı chameleon hash — TPCH (Wang vd., IEEE TDSC 2025, Şekil 3).
  h1: eşikli TCH (tch.py, uzun dönemli trapdoor x, 3/5 otoritede DKG payı)
  h2: kayda özel geçici CH (aynı DL grubu; trapdoor x_etd yalnızca CP-ABE ile şifreli tutulur)
  σ_uid: kaydı oluşturan / değiştiren kullanıcının Schnorr imzası (makalede BLS)
Redaction = 3/5 otorite payı (h1) + politikaya uyan kullanıcı (h2). Biri eksikse çakışma yok."""
import hashlib
import json
import secrets
from dataclasses import dataclass
from types import SimpleNamespace

try:
    from . import abe, tch
except ImportError:
    import abe
    import tch

G, P, Q, Hq = tch.G, tch.P, tch.Q, tch.Hq  # aynı DL grubu

_XLEN = (Q.bit_length() + 7) // 8


# ---------------- Schnorr imza (σ_uid) ----------------
@dataclass
class UserKey:
    uid: str
    sk: int
    pk: int

    def to_dict(self):
        return {"uid": self.uid, "sk": hex(self.sk), "pk": hex(self.pk)}

    @staticmethod
    def from_dict(d):
        return UserKey(d["uid"], int(d["sk"], 16), int(d["pk"], 16))


def _e(R_: int, pk: int, msg: str) -> int:
    d = hashlib.sha256(f"{R_:x}|{pk:x}|".encode() + msg.encode()).digest()
    return int.from_bytes(d, "big") % Q


def sign(user: UserKey, msg: str) -> dict:
    k = 1 + secrets.randbelow(Q - 1)
    R_ = pow(G, k, P)
    return {"R": hex(R_), "s": hex((k + _e(R_, user.pk, msg) * user.sk) % Q)}


def sig_verify(pk: int, msg: str, sig: dict) -> bool:
    try:
        R_, s = int(sig["R"], 16), int(sig["s"], 16)
        if not (1 < R_ < P and 0 <= s < Q and 1 < pk < P and pow(pk, Q, P) == 1):
            return False
        return pow(G, s, P) == R_ * pow(pk, _e(R_, pk, msg), P) % P
    except Exception:
        return False


def user_setup(uid: str):
    """TPCH.USetup: (pk_uid, sk_uid) ve kayıt imzası σ_uid. Anahtarı kullanıcı kendisi üretir."""
    sk = 1 + secrets.randbelow(Q - 1)
    u = UserKey(uid, sk, pow(G, sk, P))
    return u, sign(u, register_msg(uid, u.pk))


def register_msg(uid: str, pk: int) -> str:
    return f"E-Ruhsat|register|{uid}|{pk:x}"


# ---------------- Geçici CH (h2) ----------------
def _etd_adapt(x_etd: int, h2: int, m_new: str):
    """Trapdoor bilinince çakışma: r' = h2 + (g^k mod p), s' = k − H(m', r')·x_etd."""
    k = secrets.randbelow(Q)
    r = (h2 + pow(G, k, P)) % Q
    return r, (k - Hq(m_new, r) * x_etd) % Q


# ---------------- TPCH ----------------
def ct_digest(ct: dict) -> str:
    return hashlib.sha256(json.dumps(ct, sort_keys=True).encode()).hexdigest()


def link_hash(rec: dict) -> str:
    """Bloğun değişmez kimliği: h1, h2, pk_etd ve şifreli trapdoor'a bağlı.
    pk_etd/C sabitlenmezse saldırgan kendi geçici anahtarını koyup h2'yi çakıştırabilirdi."""
    s = "|".join([rec["h1"], rec["h2"], rec["pk_etd"], ct_digest(rec["ct"])])
    return hashlib.sha256(s.encode()).hexdigest()


def _sig_msg(m: str, rec: dict) -> str:
    keys = ("h1", "r1", "s1", "h2", "r2", "s2", "pk_etd", "uid")
    return json.dumps({"m": m, "ct": ct_digest(rec["ct"]), **{k: rec[k] for k in keys}}, sort_keys=True)


def hash_(pk_T, mpk, policy: str, m: str, user: UserKey) -> dict:
    """TPCH.Hash: h1 (TCH), h2 (yeni geçici anahtarla CH), C = ABE.Enc(x_etd, politika), σ_uid."""
    h1, r1, s1 = tch.hash_(pk_T, m)
    x_etd = 1 + secrets.randbelow(Q - 1)
    pk_etd = pow(G, x_etd, P)
    h2, r2, s2 = tch.hash_(SimpleNamespace(y=pk_etd), m)
    ct = abe.ct_to_dict(abe.encrypt(mpk, policy, x_etd.to_bytes(_XLEN, "big")))
    del x_etd  # geçici trapdoor yalnızca C içinde yaşar
    rec = {"h1": hex(h1), "r1": hex(r1), "s1": hex(s1), "h2": hex(h2), "r2": hex(r2), "s2": hex(s2),
           "pk_etd": hex(pk_etd), "ct": ct, "uid": user.uid}
    rec["sig"] = sign(user, _sig_msg(m, rec))
    return rec


def verify(pk_T, rec: dict, m: str, pk_uid: int) -> bool:
    """TPCH.Verify: iki hash + imzalayanın σ_uid'si."""
    try:
        i = lambda k: int(rec[k], 16)  # noqa: E731
        return (tch.verify(pk_T, m, i("h1"), i("r1"), i("s1"))
                and tch.verify(SimpleNamespace(y=i("pk_etd")), m, i("h2"), i("r2"), i("s2"))
                and sig_verify(pk_uid, _sig_msg(m, rec), rec["sig"]))
    except Exception:
        return False


def adapt(pk_T, kpub, mpk, rec: dict, m_new: str, shares, abe_key, user: UserKey) -> dict:
    """TPCH.Adapt: C'yi çöz (politika), h2 çakışması; ≥ t+1 paydan h1 çakışması; yeni σ_uid.
    Hata: abe.PolicyNotSatisfied (politika) | ValueError (eşik ya da geçersiz pay)."""
    x_etd = int.from_bytes(abe.decrypt(mpk, abe_key, abe.ct_from_dict(rec["ct"])), "big")
    if pow(G, x_etd, P) != int(rec["pk_etd"], 16):
        raise ValueError("Çözülen geçici trapdoor pk_etd ile uyuşmuyor")
    r2, s2 = _etd_adapt(x_etd, int(rec["h2"], 16), m_new)
    r1, s1 = tch.combine(pk_T, kpub, shares, int(rec["h1"], 16), m_new)
    new = {**rec, "r1": hex(r1), "s1": hex(s1), "r2": hex(r2), "s2": hex(s2), "uid": user.uid}
    new["sig"] = sign(user, _sig_msg(m_new, new))
    return new
