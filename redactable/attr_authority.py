"""Attribute Authority (AA) servisi. Çalıştır: uvicorn attr_authority:app --port 9100
TPCH.AAuthSetup (FAME msk/mpk), kullanıcı kaydı (σ_uid doğrulanır) ve TPCH.UKeyGen.
AA tek başına redaction yapamaz: h1 için yine 3/5 trapdoor otoritesi gerekir (makale Teorem 5, Durum 3)."""
import json
import os
import threading
from pathlib import Path

try:
    from . import abe, tpch
except ImportError:
    import abe
    import tpch

AA_PORT = 9100
DATA = Path(__file__).parent / "data" / "aa"

# Kimin hangi özniteliğe sahip olduğu: gerçekte kurumların personel sistemi; prototipte sabit tablo.
ROSTER = {
    "ayse.yilmaz": ["BELEDIYE", "DUZELTME_YETKILISI"],  # belediye düzeltme memuru
    "mehmet.kaya": ["BELEDIYE"],                          # belediye personeli, düzeltme yetkisi yok
    "zeynep.demir": ["KVK"],                              # KVK Kurulu (unutulma hakkı)
}
DEFAULT_POLICY = "(BELEDIYE and DUZELTME_YETKILISI) or KVK"


def keygen_msg(uid: str) -> str:
    return f"E-Ruhsat|keygen|{uid}"


class AttributeAuthority:
    def __init__(self, data_dir: Path = None, roster=None):
        self.dir = Path(data_dir) if data_dir else None
        self.roster = roster if roster is not None else ROSTER
        self.users = {}  # uid -> pk_uid (açık kullanıcı dizini)
        self.lock = threading.Lock()
        if self.dir and (self.dir / "msk.json").exists():
            self.mpk = abe.mpk_from_dict(json.loads((self.dir / "mpk.json").read_text()))
            self.msk = abe.msk_from_dict(json.loads((self.dir / "msk.json").read_text()))
            if (self.dir / "users.json").exists():
                self.users = {u: int(pk, 16) for u, pk in json.loads((self.dir / "users.json").read_text()).items()}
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

    def ukeygen(self, uid: str, sig: dict):
        """TPCH.UKeyGen: imzayı doğrula, roster'daki özniteliklerle ABE anahtarı üret."""
        pk = self.users.get(uid)
        if pk is None:
            raise PermissionError(f"{uid} kayıtlı değil")
        if not tpch.sig_verify(pk, keygen_msg(uid), sig):
            raise PermissionError("Anahtar isteği imzası geçersiz")
        return abe.keygen(self.msk, self.roster[uid])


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
            return {"uid": q.uid, "attrs": _get().register(q.uid, int(q.pk, 16), q.sig)}
        except PermissionError as e:
            raise HTTPException(403, str(e))

    @app.post("/keygen")
    def keygen(q: KeyReq):
        try:
            return abe.key_to_dict(_get().ukeygen(q.uid, q.sig))
        except PermissionError as e:
            raise HTTPException(403, str(e))
