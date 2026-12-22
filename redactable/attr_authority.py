"""Attribute Authority (AA) servisi. Çalıştır: uvicorn attr_authority:app --port 9100
TPCH.AAuthSetup (FAME msk/mpk), kullanıcı kaydı (σ_uid doğrulanır) ve TPCH.UKeyGen.
AA tek başına redaction yapamaz: h1 için yine 3/5 trapdoor otoritesi gerekir (makale Teorem 5, Durum 3)."""
import json
import os
import re
import threading
from pathlib import Path

try:
    from . import abe, kaynak, tpch
except ImportError:
    import abe
    import kaynak
    import tpch

AA_PORT = 9100
DATA = Path(__file__).parent / "data" / "aa"
BESU = Path(__file__).parent / "data" / "besu"
TPCH_DEPLOY_FILE = BESU / "tpch_deployment.json"
AA_KEY_FILE = BESU / "aa.key"  # AA'nın Besu hesabı: zincire kullanıcı yalnızca bu hesapla yazılır
AA_BESU_RPC = os.environ.get("AA_BESU_RPC", "http://127.0.0.1:8545")

# Kimin hangi özniteliğe sahip olduğu: gerçekte kurumların personel sistemi; prototipte sabit tablo.
ROSTER = {
    "ayse.yilmaz": ["BELEDIYE", "DUZELTME_YETKILISI"],  # belediye düzeltme memuru
    "mehmet.kaya": ["BELEDIYE"],                          # belediye personeli, düzeltme yetkisi yok
    "zeynep.demir": ["KVK"],                              # KVK Kurulu (unutulma hakkı)
    "ali.sahip": ["VATANDAS"],                            # ruhsat sahibi; SAHIP_<ruhsatNo> belediye belgesiyle eklenir
}
DEFAULT_POLICY = "(BELEDIYE and DUZELTME_YETKILISI) or KVK"


def owner_attr(license_id: str) -> str:
    """Ruhsat sahibinin özniteliği: SAHIP_<ruhsatNo> (abe.py yalnızca harf, rakam ve _ kabul eder)."""
    return "SAHIP_" + re.sub(r"[^A-Za-z0-9]", "_", license_id).upper()


def policy_for(license_id: str) -> str:
    """Kayda özel politika: ruhsatın sahibi, KVK ya da belediye düzeltme yetkilisi."""
    return f"{owner_attr(license_id)} or {DEFAULT_POLICY}"


def keygen_msg(uid: str) -> str:
    return f"E-Ruhsat|keygen|{uid}"


class AttributeAuthority:
    def __init__(self, data_dir: Path = None, roster=None, org_dir: Path = None):
        self.dir = Path(data_dir) if data_dir else None
        self.org_dir = org_dir  # kaynak kurum anahtarları (None: data/orgs)
        self.roster = {u: list(a) for u, a in (roster if roster is not None else ROSTER).items()}
        self.users = {}  # uid -> pk_uid (açık kullanıcı dizini)
        self.lock = threading.Lock()
        if self.dir and (self.dir / "msk.json").exists():
            self.mpk = abe.mpk_from_dict(json.loads((self.dir / "mpk.json").read_text()))
            self.msk = abe.msk_from_dict(json.loads((self.dir / "msk.json").read_text()))
            if (self.dir / "users.json").exists():
                self.users = {u: int(pk, 16) for u, pk in json.loads((self.dir / "users.json").read_text()).items()}
            if (self.dir / "owners.json").exists():
                for uid, attrs in json.loads((self.dir / "owners.json").read_text()).items():
                    self.roster.setdefault(uid, ["VATANDAS"])
                    self.roster[uid] += [a for a in attrs if a not in self.roster[uid]]
        else:
            self.mpk, self.msk = abe.setup()  # TPCH.AAuthSetup
            self._save_keys()

    def _save_keys(self):
        if not self.dir:
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        (self.dir / "mpk.json").write_text(json.dumps(abe.mpk_to_dict(self.mpk)))
        tmp = self.dir / "msk.tmp"
        tmp.write_text(json.dumps(abe.msk_to_dict(self.msk)))
        os.chmod(tmp, 0o600)
        tmp.replace(self.dir / "msk.json")

    def _save_users(self):
        if self.dir:
            (self.dir / "users.json").write_text(json.dumps({u: hex(pk) for u, pk in self.users.items()}, indent=2))

    def register(self, uid: str, pk_uid: int, sig: dict):
        """Kullanıcı kaydı: σ_uid ile anahtara sahip olduğunu kanıtlar."""
        if uid not in self.roster:
            raise PermissionError(f"Tanınmayan kullanıcı: {uid}")
        if not tpch.sig_verify(pk_uid, tpch.register_msg(uid, pk_uid), sig):
            raise PermissionError("Kayıt imzası geçersiz")
        with self.lock:
            if uid in self.users and self.users[uid] != pk_uid:
                raise PermissionError(f"{uid} başka bir anahtarla kayıtlı")
            self.users[uid] = pk_uid
            self._save_users()
        return list(self.roster[uid])

    def grant_owner(self, cert: dict) -> list:
        """Belediyenin imzaladığı sahiplik belgesiyle (kaynak.owner_cert) SAHIP_<ruhsatNo> özniteliği verir.
        Kullanıcı yeni özniteliği kullanmak için anahtarını yeniden ister (ukeygen)."""
        uid, lid = cert.get("uid", ""), cert.get("license_id", "")
        if not uid or not lid or not kaynak.verify_owner_cert(cert, self.org_dir):
            raise PermissionError("Sahiplik belgesi belediye tarafından imzalanmamış")
        attr = owner_attr(lid)
        with self.lock:
            self.roster.setdefault(uid, ["VATANDAS"])  # yeni ruhsat sahibi (uid = cüzdan adresi)
            if attr not in self.roster[uid]:
                self.roster[uid].append(attr)
            if self.dir:
                f = self.dir / "owners.json"
                owners = json.loads(f.read_text()) if f.exists() else {}
                owners[uid] = sorted(set(owners.get(uid, [])) | {attr})
                f.write_text(json.dumps(owners, indent=2))
        return list(self.roster[uid])

    def ukeygen(self, uid: str, sig: dict):
        """TPCH.UKeyGen: imzayı doğrula, roster'daki özniteliklerle ABE anahtarı üret."""
        pk = self.users.get(uid)
        if pk is None:
            raise PermissionError(f"{uid} kayıtlı değil")
        if not tpch.sig_verify(pk, keygen_msg(uid), sig):
            raise PermissionError("Anahtar isteği imzası geçersiz")
        return abe.keygen(self.msk, self.roster[uid])


# ---------------- Besu: kullanıcı dizininin zincirdeki kopyası ----------------
def aa_besu_account():
    from eth_account import Account
    if AA_KEY_FILE.exists():
        return Account.from_key(AA_KEY_FILE.read_text().strip())
    acct = Account.create()
    BESU.mkdir(parents=True, exist_ok=True)
    AA_KEY_FILE.write_text(acct.key.hex())
    AA_KEY_FILE.chmod(0o600)
    return acct


def onchain_register(aa: "AttributeAuthority", uid: str) -> str:
    """Kayıtlı kullanıcının pk_uid'sini TpchLedger'a yazar (yalnızca AA hesabı yapabilir)."""
    try:
        from . import besu_rpc
    except ImportError:
        import besu_rpc
    pk = aa.users.get(uid)
    if pk is None:
        raise PermissionError(f"{uid} AA'da kayıtlı değil")
    dep = json.loads(TPCH_DEPLOY_FILE.read_text())
    c = besu_rpc.Contract(besu_rpc.Rpc(AA_BESU_RPC), dep["address"], name="TpchLedger")
    pk_b = pk.to_bytes(256, "big")
    if c.call("userKey", uid) == pk_b:
        return "zaten kayıtlı"
    rc = c.transact(aa_besu_account(), dep["chain_id"], "registerUser", uid, pk_b)
    return rc["transactionHash"]


# ---------------- HTTP servisi ----------------
try:
    from fastapi import FastAPI, HTTPException
    from pydantic import BaseModel
except ImportError:  # testler FastAPI olmadan da çalışsın
    FastAPI = None

if FastAPI:
    app = FastAPI(title="Attribute Authority")
    _aa = {}

    def _get():
        if "x" not in _aa:
            _aa["x"] = AttributeAuthority(DATA)
        return _aa["x"]

    class RegReq(BaseModel):
        uid: str
        pk: str
        sig: dict

    class KeyReq(BaseModel):
        uid: str
        sig: dict

    @app.get("/health")
    def health():
        return {"ready": True, "users": sorted(_get().users)}

    @app.get("/mpk")
    def mpk():
        return abe.mpk_to_dict(_get().mpk)

    @app.get("/users")
    def users():
        return {u: hex(pk) for u, pk in _get().users.items()}

    @app.post("/register")
    def register(q: RegReq):
        try:
            attrs = _get().register(q.uid, int(q.pk, 16), q.sig)
        except PermissionError as e:
            raise HTTPException(403, str(e))
        onchain = None
        if TPCH_DEPLOY_FILE.exists():  # Besu defteri kuruluysa zincirdeki dizine de yaz
            try:
                onchain = onchain_register(_get(), q.uid)
            except Exception as e:
                onchain = f"hata: {e}"
        return {"uid": q.uid, "attrs": attrs, "onchain": onchain}

    class UidReq(BaseModel):
        uid: str

    @app.post("/onchain/register")
    def onchain_register_ep(q: UidReq):
        """Daha önce kaydolmuş kullanıcıyı zincire yazar (sözleşme sonradan kurulduysa)."""
        if not TPCH_DEPLOY_FILE.exists():
            raise HTTPException(503, "TpchLedger kurulmamış")
        try:
            return {"uid": q.uid, "tx": onchain_register(_get(), q.uid)}
        except PermissionError as e:
            raise HTTPException(403, str(e))
        except Exception as e:
            raise HTTPException(502, f"Besu: {e}")

    class OwnerReq(BaseModel):
        license_id: str
        uid: str
        R: str
        s: str

    @app.post("/owner")
    def owner(q: OwnerReq):
        """Belediye: "uid bu ruhsatın sahibidir" (imzalı). Prototipte e-Devlet doğrulamasının yerine.
        uid, demo kullanıcısı ya da sahibin cüzdan adresidir."""
        try:
            return {"uid": q.uid, "attrs": _get().grant_owner(q.model_dump())}
        except PermissionError as e:
            raise HTTPException(403, str(e))

    @app.post("/keygen")
    def keygen(q: KeyReq):
        try:
            return abe.key_to_dict(_get().ukeygen(q.uid, q.sig))
        except PermissionError as e:
            raise HTTPException(403, str(e))
