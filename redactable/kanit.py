"""Redaction kanıtları: TpchLedger.sol ile bayt bayt aynı özetler ve Schnorr imzası.

Hafif modül (yalnızca stdlib + tch): kurum servisleri (authority.py), kaynak kurumlar (kaynak.py)
ve Besu arka ucu (besu_tpch.py) aynı kodlamayı buradan kullanır.

Bir redaction'da imzalanan özetler:
  kaynak  — yeni belgeyi düzenleyen kurum:  sha256("E-Ruhsat|kaynak|chain=..|ledger=..|" ns(ruhsatNo) ns(tür) ns(özet) ns(cid))
  ctx     — redaction bağlamı:              sha256("E-Ruhsat|redact-ctx|" gerekçeÖzeti ‖ tür(1 bayt) ‖ kaynak ‖ kurum)
  talep   — talep eden kullanıcı (σ_uid):   sha256("E-Ruhsat|talep|" H(m_yeni) ‖ ctx ‖ uid)   (yalnızca kurumlar doğrular)
  onay    — pay veren kurum i:              sha256("E-Ruhsat|onay|"  H(m_yeni) ‖ ctx ‖ uid)
  kayıt   — kullanıcının son imzası:        sig_digest(m, H(C), açılımlar, ctx, uid)  (eklemede ctx = 0)"""
import hashlib
import secrets
from dataclasses import dataclass

try:
    from . import tch
except ImportError:
    import tch

G, P, Q = tch.G, tch.P, tch.Q
ZERO32 = b"\x00" * 32

# Gerekçe türleri (sözleşmedeki sabitlerle aynı) ve her türde kaynak imzası atabilecek kurumlar
REASON_TYPES = {"YANLIS_KAYIT": 1, "UNUTULMA": 2}
REASON_SOURCES = {"YANLIS_KAYIT": {"BELEDIYE", "ITFAIYE"}, "UNUTULMA": {"KVK"}}
# Kaynak kurum → imzalayabileceği belge türleri (deploy sırasında zincire yazılır)
DOC_TYPES = {
    "BELEDIYE": ("RUHSAT_BELGESI", "DUZELTILMIS_RUHSAT"),
    "ITFAIYE": ("YANGIN_RAPORU",),
    "KVK": ("UNUTULMA_KARARI", "ANONIM_BELGE"),
}
# Gerekçe türüne göre varsayılan kaynak (demo ve servisler için)
DEFAULT_SOURCE = {"YANLIS_KAYIT": ("BELEDIYE", "DUZELTILMIS_RUHSAT"), "UNUTULMA": ("KVK", "ANONIM_BELGE")}


def b256(v: int) -> bytes:
    return v.to_bytes(256, "big")


def _ns(s: str) -> str:
    return f"{len(s.encode())}:{s},"


def sha(b: bytes) -> bytes:
    return hashlib.sha256(b).digest()


# ---------------------------------------------------------------- mesaj
def tpch_msg(chain_id, address, idx, version, license_id, cid, doc_hash, status, prev_link) -> str:
    """TpchLedger.buildMessage. prev_link: önceki kaydın bağı (32 bayt) ya da None."""
    prev = prev_link.hex() if prev_link is not None else "0" * 64
    return (f"E-Ruhsat|besu-tpch-v1|chain={chain_id}|ledger={address[2:].lower()}|idx={idx}|ver={version}|"
            f"{_ns(license_id)}{_ns(cid)}{_ns(doc_hash)}{_ns(status)}|prev={prev}")


# ---------------------------------------------------------------- özetler
def source_digest(chain_id, address, license_id, doc_type, doc_hash, cid) -> bytes:
    return sha((f"E-Ruhsat|kaynak|chain={chain_id}|ledger={address[2:].lower()}|"
                f"{_ns(license_id)}{_ns(doc_type)}{_ns(doc_hash)}{_ns(cid)}").encode())


def reason_digest(reason: str) -> bytes:
    return sha(reason.encode())


def ctx_digest(reason_dig: bytes, reason_type: int, src_digest: bytes, org: str) -> bytes:
    return sha(b"E-Ruhsat|redact-ctx|" + reason_dig + bytes([reason_type]) + src_digest + org.encode())


def request_digest(m_new: str, ctx: bytes, uid: str) -> bytes:
    return sha(b"E-Ruhsat|talep|" + sha(m_new.encode()) + ctx + uid.encode())


def approval_digest(m_new: str, ctx: bytes, uid: str) -> bytes:
    return sha(b"E-Ruhsat|onay|" + sha(m_new.encode()) + ctx + uid.encode())


def sig_digest(m: str, ct_digest: bytes, t: dict, uid: str, ctx: bytes = ZERO32) -> bytes:
    a = sha(t["h1"] + t["r1"] + t["s1"])
    b = sha(t["h2"] + t["r2"] + t["s2"] + t["pk_etd"])
    return sha(b"E-Ruhsat|tpch-sig|" + sha(m.encode()) + ct_digest + a + b + ctx + uid.encode())


# ---------------------------------------------------------------- Schnorr (DLChameleon.schnorrVerify)
@dataclass
class SignKey:
    """Kurum ya da kullanıcı imza anahtarı (pk = G^sk mod P)."""
    sk: int
    pk: int

    @staticmethod
    def new():
        sk = 1 + secrets.randbelow(Q - 1)
        return SignKey(sk, pow(G, sk, P))

    def to_dict(self):
        return {"sk": hex(self.sk), "pk": hex(self.pk)}

    @staticmethod
    def from_dict(d):
        return SignKey(int(d["sk"], 16), int(d["pk"], 16))


def _challenge(R: int, pk: int, digest: bytes) -> int:
    return int.from_bytes(sha(b256(R) + b256(pk) + digest), "big") % Q


def schnorr_sign(key, digest: bytes) -> tuple[bytes, bytes]:
    """key: .sk ve .pk taşıyan herhangi bir anahtar (SignKey, tpch.UserKey)."""
    k = 1 + secrets.randbelow(Q - 1)
    R = pow(G, k, P)
    return b256(R), b256((k + _challenge(R, key.pk, digest) * key.sk) % Q)


def schnorr_verify(pk: int, digest: bytes, R_b: bytes, s_b: bytes) -> bool:
    R, s = int.from_bytes(R_b, "big"), int.from_bytes(s_b, "big")
    if not (1 < R < P and s < Q and 1 < pk < P):
        return False
    return pow(G, s, P) == R * pow(pk, _challenge(R, pk, digest), P) % P


def sig_hex(sig: tuple[bytes, bytes]) -> dict:
    return {"R": sig[0].hex(), "s": sig[1].hex()}


def sig_bytes(d: dict) -> tuple[bytes, bytes]:
    return bytes.fromhex(d["R"]), bytes.fromhex(d["s"])
