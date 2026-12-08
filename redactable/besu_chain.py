"""Redakte edilebilir defterin Besu arka ucu (besu/RedactableLedger.sol).

Dosya defteriyle (chain.RedactableChain) aynı arayüz: add_license_record, redact_license_record,
find, blocks, verify_chain. Fark: kayıtlar 5 düğümlü QBFT ağındaki sözleşmede durur ve
sözleşme her yazmada chameleon hash'i kendisi doğrular. Redaction için zincire yalnızca
3/5 kurumun birlikte ürettiği (r', s') gönderilir; sözleşme oy saymaz, çakışmayı doğrular.

Kurulum (bir kez, DKG bittikten sonra):  python besu_chain.py deploy
Durum:                                   python besu_chain.py status"""
import hashlib
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path

from eth_account import Account

try:
    from . import besu_rpc, tch
    from .chain import PK, threshold_collision
except ImportError:
    import besu_rpc
    import tch
    from chain import PK, threshold_collision

DATA = Path(__file__).parent / "data" / "besu"
DEPLOY_FILE = DATA / "deployment.json"
KEY_FILE = DATA / "issuer.key"           # belediyenin (ihraççı) Besu hesabı
REASONS_FILE = DATA / "reasons.json"     # gerekçe metinleri zincir dışında (özet zincirde)
RPC_URL = os.environ.get("BESU_RPC", "http://127.0.0.1:8545")
LEN = 256


def b256(v: int) -> bytes:
    return v.to_bytes(LEN, "big")


def onchain_msg(chain_id, address, idx, version, license_id, cid, doc_hash, status, prev_h) -> str:
    """RedactableLedger.buildMessage ile bayt bayt aynı. prev_h: önceki kaydın h'si (bayt) ya da None."""
    def ns(s):
        return f"{len(s.encode())}:{s},"
    prev = hashlib.sha256(prev_h).hexdigest() if prev_h is not None else "0" * 64
    return (f"E-Ruhsat|besu-v1|chain={chain_id}|ledger={address[2:].lower()}|idx={idx}|ver={version}|"
            f"{ns(license_id)}{ns(cid)}{ns(doc_hash)}{ns(status)}|prev={prev}")


def issuer_account():
    if KEY_FILE.exists():
        return Account.from_key(KEY_FILE.read_text().strip())
    acct = Account.create()
    DATA.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_text(acct.key.hex())
    KEY_FILE.chmod(0o600)
    return acct


def deploy(rpc_url=RPC_URL) -> dict:
    """Sözleşmeyi DKG açık anahtarı y ile kurar, adresi data/besu/deployment.json'a yazar."""
    rpc = besu_rpc.Rpc(rpc_url)
    chain_id, acct = rpc.chain_id(), issuer_account()
    address, rc = besu_rpc.deploy(rpc, acct, chain_id, b256(PK.y))
    dep = {"address": address, "chain_id": chain_id, "issuer": acct.address,
           "block": int(rc["blockNumber"], 16), "tx": rc["transactionHash"],
           "gas_used": int(rc["gasUsed"], 16),
           "pk_digest": hashlib.sha256(b256(PK.y)).hexdigest(),
           "deployed_at": datetime.now().isoformat(timespec="seconds")}
    DATA.mkdir(parents=True, exist_ok=True)
    DEPLOY_FILE.write_text(json.dumps(dep, indent=2))
    return dep


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds")


class BesuRedactableChain:
    backend = "besu"

    def __init__(self, rpc_url=None, deployment=None, pk=None, account=None):
        if deployment is None:
            if not DEPLOY_FILE.exists():
                raise FileNotFoundError("Besu sözleşmesi kurulmamış: python redactable/besu_chain.py deploy")
            deployment = json.loads(DEPLOY_FILE.read_text())
        self.pk = pk or PK
        self.dep = deployment
        self.rpc = besu_rpc.Rpc(rpc_url or RPC_URL)
        self.c = besu_rpc.Contract(self.rpc, deployment["address"])
        self.chain_id = int(deployment["chain_id"])
        self._acct = account
        if int.from_bytes(self.c.call("y"), "big") != self.pk.y:
            raise RuntimeError("Sözleşmedeki y, DKG açık anahtarıyla uyuşmuyor (DKG yenilendiyse yeniden deploy edin)")

    @property
    def account(self):
        if self._acct is None:
            self._acct = issuer_account()
        return self._acct

    # ------------------------------------------------------------------ okuma
    def _rec(self, idx) -> dict:
        lid, cid, doc, status, h, r, s, created, ver = self.c.call("getRecord", idx)
        return {"license_id": lid, "ipfs_cid": cid, "document_hash": doc, "status": status,
                "h": h, "r": r, "s": s, "created": created, "version": ver}

    def message(self, idx, rec=None, prev_h=None, **override) -> str:
        """Kaydın (ya da override ile değiştirilmiş halinin) hash mesajı, zincir dışında hesaplanır."""
        rec = {**(rec or self._rec(idx)), **override}
        if idx and prev_h is None:
            prev_h = self._rec(idx - 1)["h"]
        return onchain_msg(self.chain_id, self.dep["address"], idx, rec["version"], rec["license_id"],
                           rec["ipfs_cid"], rec["document_hash"], rec["status"], prev_h)

    def _reasons(self) -> dict:
        try:
            return json.loads(REASONS_FILE.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def redactions(self, idx=None) -> dict:
        """idx → [düzeltme kaydı] (RecordRedacted olayları + zincir dışı gerekçe metni)."""
        reasons, out, ts = self._reasons(), {}, {}
        args = () if idx is None else (idx,)
        for ev in self.c.logs("RecordRedacted", *args, from_block=hex(self.dep.get("block", 0))):
            if ev["_block"] not in ts:
                ts[ev["_block"]] = int(self.rpc("eth_getBlockByNumber", hex(ev["_block"]), False)["timestamp"], 16)
            rd = "0x" + ev["reasonDigest"].hex()
            out.setdefault(int(ev["idx"]), []).append({
                "time": _iso(ts[ev["_block"]]), "reason": reasons.get(rd, "(gerekçe metni zincir dışında)"),
                "reason_digest": rd, "approved_by": list(ev["approvedBy"]), "version": ev["version"],
                "old_digest": ev["oldMsgDigest"].hex(), "submitter": ev["submitter"],
                "besu_tx": ev["_tx"], "besu_block": ev["_block"]})
        return out

    @property
    def blocks(self) -> list:
        n = self.c.call("count")
        recs = [self._rec(i) for i in range(n)]
        reds = self.redactions()
        return [self._view(i, recs[i], recs[i - 1]["h"] if i else None, reds.get(i, [])) for i in range(n)]

    def _view(self, idx, rec, prev_h, redactions) -> dict:
        """Dosya defteriyle aynı biçim (api.py ve redact.html değişmeden çalışır)."""
        return {"block_number": idx, "timestamp": _iso(rec["created"]),
                "data": {k: rec[k] for k in ("license_id", "ipfs_cid", "document_hash", "status")},
                "previous_hash": "0x" + prev_h.hex() if prev_h else "0" * 64,
                "hash": "0x" + rec["h"].hex(), "r": "0x" + rec["r"].hex(), "s": "0x" + rec["s"].hex(),
                "version": rec["version"], "redactions": redactions,
                "besu": {"contract": self.dep["address"], "chain_id": self.chain_id}}

    def block(self, idx) -> dict:
        rec = self._rec(idx)
        prev_h = self._rec(idx - 1)["h"] if idx else None
        return self._view(idx, rec, prev_h, self.redactions(idx).get(idx, []))

    def find(self, license_id):
        found, idx = self.c.call("latestIndex", license_id)
        return idx if found else None

    def verify_chain(self):
        """Sözleşmeye güvenmeden: her kaydı zincir dışında tch.verify ile doğrula."""
        n = self.c.call("count")
        prev_h = None
        for i in range(n):
            rec = self._rec(i)
            m = self.message(i, rec, prev_h)
            h, r, s = (int.from_bytes(rec[k], "big") for k in ("h", "r", "s"))
            if not tch.verify(self.pk, m, h, r, s):
                return False, f"Kayıt {i} geçersiz (hash uyuşmuyor)"
            prev_h = rec["h"]
        return True, f"Zincir geçerli ({n} kayıt, Besu {self.dep['address'][:10]}…)"

    # ------------------------------------------------------------------ yazma
    def add_license_record(self, license_id, ipfs_cid, document_hash, status="ACTIVE"):
        for _ in range(3):  # aynı anda başka kayıt eklenirse idx eskir: yeniden dene
            idx = self.c.call("count")
            prev_h = self._rec(idx - 1)["h"] if idx else None
            m = onchain_msg(self.chain_id, self.dep["address"], idx, 0, license_id,
                            ipfs_cid, document_hash, status, prev_h)
            h, r, s = tch.hash_(self.pk, m)
            try:
                rc = self.c.transact(self.account, self.chain_id, "append", idx, license_id,
                                     ipfs_cid, document_hash, status, b256(h), b256(r), b256(s))
                break
            except besu_rpc.Reverted as e:
                if "stale index" not in str(e):
                    raise
        else:
            raise RuntimeError("Kayıt eklenemedi: sıra numarası sürekli değişiyor")
        b = self.block(idx)
        b["besu"].update({"tx": rc["transactionHash"], "block": int(rc["blockNumber"], 16),
                          "gas_used": int(rc["gasUsed"], 16)})
        return b

    def redact_license_record(self, license_id, new_cid, new_doc_hash, reason,
                              authority_ids=(1, 2, 3, 4, 5)):
        """Belge CID/özetini değiştirir; h aynı kalır. Dönüş biçimi dosya defteriyle aynı."""
        idx = self.find(license_id)
        if idx is None:
            raise KeyError(f"Zincirde kayıt yok: {license_id}")
        rec = self._rec(idx)
        prev_h = self._rec(idx - 1)["h"] if idx else None
        m_old = self.c.call("messageOf", idx)
        if m_old != self.message(idx, rec, prev_h):
            raise RuntimeError("Zincir dışı mesaj kodlaması sözleşmeyle uyuşmuyor")
        m_new = self.message(idx, rec, prev_h, version=rec["version"] + 1,
                             ipfs_cid=new_cid, document_hash=new_doc_hash)
        hx = lambda k: "0x" + rec[k].hex()  # noqa: E731
        r_new, s_new, approved, decisions = threshold_collision(
            hx("h"), hx("r"), hx("s"), m_old, m_new, reason, list(authority_ids), strict=False,
            ledger={"address": self.dep["address"], "idx": idx})

        reason_digest = hashlib.sha256(reason.encode()).digest()
        reasons = self._reasons()
        reasons["0x" + reason_digest.hex()] = reason
        DATA.mkdir(parents=True, exist_ok=True)
        REASONS_FILE.write_text(json.dumps(reasons, indent=2, ensure_ascii=False))

        rc = self.c.transact(self.account, self.chain_id, "redact", idx, new_cid, new_doc_hash,
                             b256(r_new), b256(s_new), reason_digest, approved)
        after = self._rec(idx)
        assert after["h"] == rec["h"] and self.c.call("verifyRecord", idx)
        valid, valid_msg = self.verify_chain()
        return {"hash": hx("h"), "block_number": idx,
                "old_cid": rec["ipfs_cid"], "new_cid": new_cid,
                "old_document_hash": rec["document_hash"], "new_document_hash": new_doc_hash,
                "approved_by": approved, "decisions": decisions,
                "chain_valid": valid, "chain_message": valid_msg,
                "besu": {"contract": self.dep["address"], "tx": rc["transactionHash"],
                         "block": int(rc["blockNumber"], 16), "gas_used": int(rc["gasUsed"], 16),
                         "version": after["version"]}}


def _main(argv):
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd == "deploy":
        if DEPLOY_FILE.exists() and "--force" not in argv:
            sys.exit(f"Zaten kurulu: {json.loads(DEPLOY_FILE.read_text())['address']} (yeniden: deploy --force)")
        t = time.time()
        dep = deploy()
        print(f"RedactableLedger: {dep['address']} (blok {dep['block']}, {dep['gas_used']} gas, "
              f"{time.time() - t:.1f} sn)\nİhraççı hesabı: {dep['issuer']}")
    elif cmd == "status":
        c = BesuRedactableChain()
        print(json.dumps({**c.dep, "records": c.c.call("count"), "verify": c.verify_chain()},
                         indent=2, ensure_ascii=False))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    _main(sys.argv)
