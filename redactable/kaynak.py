"""Kaynak kurumlar: yeni belgeye kefil olan imzalar (uyduruk belgeye karşı).

Ruhsat sahibi redaction başlatabilir ama belgeyi kendisi hazırlayamaz: yeni belgenin özeti, o
belge türünü düzenlemeye yetkili kurumca imzalanmış olmalıdır. TpchLedger bu imzayı ve
kurum ↔ belge türü yetkisini (kanit.DOC_TYPES, deploy'da zincire yazılır) kendisi doğrular.

Prototipte kurumların imza anahtarları data/orgs/<KURUM>.json dosyalarındadır ve imzayı bu modül
atar. Gerçek sistemde her kurum kendi anahtarını kendi imza servisinde tutar."""
import json
import os
from pathlib import Path

try:
    from . import kanit
except ImportError:
    import kanit

ORG_DIR = Path(__file__).parent / "data" / "orgs"


def org_key(org: str, base: Path | None = None) -> kanit.SignKey:
    """Kurumun imza anahtarı (yoksa üretilir)."""
    if org not in kanit.DOC_TYPES:
        raise KeyError(f"Bilinmeyen kaynak kurum: {org}")
    d = Path(base) if base else ORG_DIR
    f = d / f"{org}.json"
    if f.exists():
        return kanit.SignKey.from_dict(json.loads(f.read_text()))
    key = kanit.SignKey.new()
    d.mkdir(parents=True, exist_ok=True)
    tmp = f.with_suffix(".tmp")
    tmp.write_text(json.dumps(key.to_dict()))
    os.chmod(tmp, 0o600)
    tmp.replace(f)
    return key


def sign_source(org, doc_type, chain_id, address, license_id, doc_hash, cid, base=None) -> dict:
    """Kurum, ruhsat için hazırladığı belgenin özetini imzalar. Yetkisi olmayan türü imzalamaz."""
    if doc_type not in kanit.DOC_TYPES.get(org, ()):
        raise PermissionError(f"{org}, {doc_type} türünde belge düzenleyemez")
    d = kanit.source_digest(chain_id, address, license_id, doc_type, doc_hash, cid)
    return {"org": org, "doc_type": doc_type, **kanit.sig_hex(kanit.schnorr_sign(org_key(org, base), d))}


def register_on_chain(contract, account, chain_id, base=None):
    """Kurum anahtarlarını ve belge türü yetkilerini sözleşmeye yazar (yalnızca issuer)."""
    for org, types in kanit.DOC_TYPES.items():
        contract.transact(account, chain_id, "registerOrg", org, kanit.b256(org_key(org, base).pk))
        for t in types:
            contract.transact(account, chain_id, "setDocType", org, t, True)


# ---------------------------------------------------------------- sahiplik belgesi
def owner_digest(license_id: str, uid: str) -> bytes:
    return kanit.sha(f"E-Ruhsat|sahip|{kanit._ns(license_id)}{kanit._ns(uid)}".encode())


def owner_cert(license_id: str, uid: str, base=None) -> dict:
    """Belediye: "uid, license_id ruhsatının sahibidir" (AA bu belgeyle SAHIP_ özniteliği verir)."""
    sig = kanit.schnorr_sign(org_key("BELEDIYE", base), owner_digest(license_id, uid))
    return {"license_id": license_id, "uid": uid, **kanit.sig_hex(sig)}


def verify_owner_cert(cert: dict, base=None) -> bool:
    try:
        R, s = kanit.sig_bytes(cert)
        return kanit.schnorr_verify(org_key("BELEDIYE", base).pk, owner_digest(cert["license_id"], cert["uid"]), R, s)
    except (KeyError, ValueError):
        return False
