"""Defter seçimi: REDACTABLE_BACKEND = tpch | file | auto (varsayılan).
auto: TpchLedger Besu'da kuruluysa TPCH, değilse dosya defteri (Besu'suz geliştirme için).

TPCH'de her yazma bir kullanıcının cüzdanıyla imzalanır:
  ihraç     → TPCH_ISSUER_UID (varsayılan: belediye düzeltme yetkilisi)
  redaction → işlemi yapan kullanıcı; politikayı sağlamıyorsa PolicyDenied."""
import os

try:
    from . import abe, sahip
    from .attr_authority import DEFAULT_POLICY, ROSTER, TPCH_DEPLOY_FILE
    from .chain import RedactableChain
except ImportError:
    import abe
    import sahip
    from attr_authority import DEFAULT_POLICY, ROSTER, TPCH_DEPLOY_FILE
    from chain import RedactableChain

TPCH_ISSUER_UID = os.environ.get("TPCH_ISSUER_UID", "ayse.yilmaz")
# E-Ruhsat oturum kullanıcısı → TPCH kullanıcısı (prototip: cüzdanlar sunucuda)
STAFF_UID = {"admin": "ayse.yilmaz"}


def backend_name() -> str:
    mode = os.environ.get("REDACTABLE_BACKEND", "auto").lower()
    if mode == "auto":
        return "tpch" if TPCH_DEPLOY_FILE.exists() else "file"
    if mode not in ("tpch", "file"):
        raise ValueError(f"REDACTABLE_BACKEND: tpch | file | auto (gelen: {mode})")
    return mode


def get_chain():
    name = backend_name()
    if name == "tpch":
        try:
            from .besu_tpch import BesuTpchChain
        except ImportError:
            from besu_tpch import BesuTpchChain
        return BesuTpchChain()
    return RedactableChain()


def is_tpch(chain) -> bool:
    return getattr(chain, "backend", "") == "besu-tpch"


def wallet(uid: str):
    """Kullanıcının cüzdanı (AA'ya kayıt + öznitelik anahtarı; varsa dosyadan)."""
    if uid not in ROSTER and not sahip.is_owner(uid):  # sahip: uid = cüzdan adresi (grant_owner)
        raise KeyError(f"Bilinmeyen TPCH kullanıcısı: {uid}")
    try:
        from .chain_tpch import Wallet
    except ImportError:
        from chain_tpch import Wallet
    return Wallet.enroll(uid)


def add_record(chain, license_id, ipfs_cid, document_hash, status="ACTIVE") -> dict:
    """Yeni kayıt (ihraç ya da durum değişikliği); TPCH'de belediye görevlisinin cüzdanıyla imzalanır."""
    args = (wallet(TPCH_ISSUER_UID),) if is_tpch(chain) else ()
    return chain.add_license_record(license_id, ipfs_cid, document_hash, *args, status=status)


def latest_record(license_id: str, chain=None) -> dict | None:
    """Ruhsatın defterdeki son kaydı: {"ipfs_cid", "document_hash", "status"}; kayıt yoksa None."""
    chain = chain or get_chain()
    idx = chain.find(license_id)
    if idx is None:
        return None
    if is_tpch(chain):  # sözleşme her yazmada açılımları doğrular
        d = chain._meta(idx)
    else:
        try:
            from . import chain as file_chain, tch
        except ImportError:
            import chain as file_chain
            import tch
        b = chain.blocks[idx]
        if not tch.verify(file_chain.PK, file_chain.msg(b), *file_chain._hrs(b)):
            raise RuntimeError(f"Blok {idx}: hash uyuşmuyor")
        d = b["data"]
    return {k: d[k] for k in ("ipfs_cid", "document_hash", "status")}


def grant_owner(license_id: str, uid: str) -> bool:
    """Belediye sahiplik belgesini imzalar, AA SAHIP_<ruhsatNo> özniteliğini verir (uid = cüzdan adresi).
    Dosya defterinde öznitelik yoktur: False döner."""
    if backend_name() != "tpch":
        return False
    try:
        from . import chain_tpch, kaynak
    except ImportError:
        import chain_tpch
        import kaynak
    chain_tpch._aa("/owner", kaynak.owner_cert(license_id, uid))
    chain_tpch.Wallet.enroll(uid, refresh=True)
    return True


def tpch_users(policy: str = DEFAULT_POLICY) -> list:
    """Arayüz için: kullanıcılar, öznitelikleri ve politikayı sağlayıp sağlamadıkları."""
    tree = abe.parse(policy)
    return [{"uid": uid, "attrs": list(attrs), "satisfies": abe.satisfy(tree, attrs) is not None}
            for uid, attrs in ROSTER.items()]
