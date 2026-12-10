"""Defter seçimi: REDACTABLE_BACKEND = tpch | besu | file | auto (varsayılan).
auto: TpchLedger kuruluysa TPCH, RedactableLedger kuruluysa Besu (TCH), değilse dosya defteri.

TPCH'de her yazma bir kullanıcının cüzdanıyla imzalanır:
  ihraç     → TPCH_ISSUER_UID (varsayılan: belediye düzeltme yetkilisi)
  redaction → işlemi yapan kullanıcı; politikayı sağlamıyorsa PolicyDenied."""
import os

try:
    from . import abe
    from .attr_authority import DEFAULT_POLICY, ROSTER, TPCH_DEPLOY_FILE
    from .besu_chain import DEPLOY_FILE, BesuRedactableChain
    from .chain import RedactableChain
except ImportError:
    import abe
    from attr_authority import DEFAULT_POLICY, ROSTER, TPCH_DEPLOY_FILE
    from besu_chain import DEPLOY_FILE, BesuRedactableChain
    from chain import RedactableChain

TPCH_ISSUER_UID = os.environ.get("TPCH_ISSUER_UID", "ayse.yilmaz")
# E-Ruhsat oturum kullanıcısı → TPCH kullanıcısı (prototip: cüzdanlar sunucuda)
STAFF_UID = {"admin": "ayse.yilmaz"}


def backend_name() -> str:
    mode = os.environ.get("REDACTABLE_BACKEND", "auto").lower()
    if mode == "auto":
        if TPCH_DEPLOY_FILE.exists():
            return "tpch"
        return "besu" if DEPLOY_FILE.exists() else "file"
    if mode not in ("tpch", "besu", "file"):
        raise ValueError(f"REDACTABLE_BACKEND: tpch | besu | file | auto (gelen: {mode})")
    return mode


def get_chain():
    name = backend_name()
    if name == "tpch":
        try:
            from .besu_tpch import BesuTpchChain
        except ImportError:
            from besu_tpch import BesuTpchChain
        return BesuTpchChain()
    return BesuRedactableChain() if name == "besu" else RedactableChain()


def is_tpch(chain) -> bool:
    return getattr(chain, "backend", "") == "besu-tpch"


def wallet(uid: str):
    """Kullanıcının cüzdanı (AA'ya kayıt + öznitelik anahtarı; varsa dosyadan)."""
    if uid not in ROSTER:
        raise KeyError(f"Bilinmeyen TPCH kullanıcısı: {uid}")
    try:
        from .chain_tpch import Wallet
    except ImportError:
        from chain_tpch import Wallet
    return Wallet.enroll(uid)


def tpch_users(policy: str = DEFAULT_POLICY) -> list:
    """Arayüz için: kullanıcılar, öznitelikleri ve politikayı sağlayıp sağlamadıkları."""
    tree = abe.parse(policy)
    return [{"uid": uid, "attrs": list(attrs), "satisfies": abe.satisfy(tree, attrs) is not None}
            for uid, attrs in ROSTER.items()]
