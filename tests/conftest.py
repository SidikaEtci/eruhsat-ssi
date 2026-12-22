"""E-Ruhsat API'si, geçici veri klasörü, bellekte IPFS ve bellekte defterle.
Gerçek Besu/IPFS/kurum servisleriyle uçtan uca hikâye: scripts/demo_wallet.py"""
import hashlib
import itertools
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import config  # noqa: E402


class FakeIPFS:
    def __init__(self):
        self.files, self._n = {}, itertools.count()

    def upload_encrypted_document(self, path, license_id):
        cid = f"Qm{next(self._n)}"
        self.files[cid] = Path(path).read_bytes()
        return {"ipfs_hash": cid, "document_hash": hashlib.sha256(self.files[cid]).hexdigest()}

    def unpin_and_gc(self, cid):
        return self.files.pop(cid, None) is not None


class FakeLedger:
    """BesuTpchChain arayüzünün kullanılan kısmı; kriptografi redactable/tests altında sınanır."""
    backend = "besu-tpch"

    def __init__(self):
        self.recs, self.down, self.calls = [], False, []

    def find(self, license_id):
        if self.down:
            raise ConnectionError("Besu kapalı")
        return next((i for i in reversed(range(len(self.recs))) if self.recs[i]["license_id"] == license_id), None)

    def _meta(self, idx):
        return self.recs[idx]

    def add_license_record(self, license_id, cid, doc, w, status="ACTIVE"):
        if self.down:
            raise ConnectionError("Besu kapalı")
        self.recs.append({"license_id": license_id, "ipfs_cid": cid, "document_hash": doc, "status": status})
        return {"block_number": len(self.recs) - 1, "hash": "0x" + "ab" * 32}

    def sign_source(self, *a):
        return {}

    def redact_license_record(self, license_id, cid, doc, reason, w, authority_ids, **kw):
        rec = self.recs[self.find(license_id)]
        old = rec["ipfs_cid"]
        self.calls.append({"uid": w, "reason": reason, **kw})
        rec.update(ipfs_cid=cid, document_hash=doc)
        return {"old_cid": old, "new_cid": cid}


@pytest.fixture
def env(tmp_path, monkeypatch):
    for d in ("keys", "documents", "wallets"):
        (tmp_path / d).mkdir()
    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "KEYS_DIR", tmp_path / "keys")
    monkeypatch.setattr(config, "DOCUMENTS_DIR", tmp_path / "documents")
    monkeypatch.setattr(config, "CREDENTIALS_FILE", tmp_path / "credentials.json")
    monkeypatch.setattr(config, "ISSUER_KEY_FILE", tmp_path / "keys" / "issuer_ed25519.pem")
    monkeypatch.setattr(config, "WALLET_DOMAINS", ["testserver"])

    import services.issuer
    import utils.auth
    from redactable import backend
    from utils import ipfs_manager, wallet_storage
    ipfs, ledger, granted = FakeIPFS(), FakeLedger(), []
    monkeypatch.setattr(utils.auth, "DATA_DIR", tmp_path)
    monkeypatch.setattr(wallet_storage, "WALLETS_DIR", tmp_path / "wallets")
    monkeypatch.setattr(ipfs_manager, "IPFSManager", lambda: ipfs)
    monkeypatch.setattr(services.issuer, "IPFSManager", lambda: ipfs)
    monkeypatch.setattr(backend, "get_chain", lambda: ledger)
    monkeypatch.setattr(backend, "wallet", lambda uid: uid)
    monkeypatch.setattr(backend, "grant_owner", lambda lid, uid: granted.append((lid, uid)) or True)

    import api
    from services.corrections import CorrectionService
    from services.wallet import WalletService
    from fastapi.testclient import TestClient
    wallets = WalletService()
    monkeypatch.setattr(api, "wallet_service", wallets)
    monkeypatch.setattr(api, "issuer", services.issuer.LicenseIssuer(wallets))
    monkeypatch.setattr(api, "corrections_service", CorrectionService(api.issuer, wallets))
    monkeypatch.setattr(api, "auth_manager", utils.auth.AuthManager())
    client = TestClient(api.app)
    token = lambda u, p: client.post("/api/login", data={"username": u, "password": p}).json()["token"]  # noqa: E731
    return SimpleNamespace(client=client, ledger=ledger, ipfs=ipfs, granted=granted, dir=tmp_path, wallets=wallets,
                           admin=token("admin", "admin123"), officer=token("zabita", "zabita123"))
