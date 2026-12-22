"""Redakte edilebilir defter: blok hash'i = chameleon hash."""
import json, time, hashlib, secrets
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import requests

try:
    from . import tch          # proje kökünden: redactable.chain
    from .consortium import N, port
except ImportError:
    import tch                 # redactable/ içinden: demo.py
    from consortium import N, port

DATA = Path(__file__).parent / "data"
PUB_FILE = DATA / "pub.json"
CHAIN_FILE = DATA / "chain.json"
GENESIS_PREV = "0" * 64
if not PUB_FILE.exists():
    raise FileNotFoundError(f"{PUB_FILE} yok: önce './run_authorities.sh' ile DKG kurulumunu yapın")
PK = tch.PublicKey.from_dict(json.loads(PUB_FILE.read_text()))


def msg(b):
    """Hash'e giren kisim (redactions/hash/r/s dahil degil)."""
    return json.dumps({k: b[k] for k in ("block_number", "timestamp", "data", "previous_hash")},
                      sort_keys=True, ensure_ascii=False)

def canonical(license_id, ipfs_cid, document_hash, status="ACTIVE") -> dict:
    """Ruhsat bloğunun veri kısmı (zincire yalnızca CID ve özet girer)."""
    return {"license_id": license_id, "ipfs_cid": ipfs_cid,
            "document_hash": document_hash, "status": status}

class RedactionDenied(PermissionError):
    """Eşik sağlanamadı; decisions her yetkilinin kararını taşır."""
    def __init__(self, message, decisions):
        super().__init__(message)
        self.decisions = decisions


def _hrs(b):
    return int(b["hash"], 16), int(b["r"], 16), int(b["s"], 16)


def _start_k_dkg(req):
    """Tüm otoritelerde aynı anda k-DKG başlatır; çoğunluğun döndürdüğü K'yı alır."""
    def call(i):
        try:
            resp = requests.post(f"http://127.0.0.1:{port(i)}/redact/start", json=req, timeout=180)
            return json.dumps(resp.json(), sort_keys=True) if resp.status_code == 200 else None
        except requests.RequestException:
            return None
    with ThreadPoolExecutor(N) as ex:
        votes = Counter(v for v in ex.map(call, range(1, N + 1)) if v)
    if not votes or votes.most_common(1)[0][1] < PK.t + 1:
        raise RuntimeError("k-DKG tamamlanamadı (yeterli otorite yok)")
    return tch.PublicKey.from_dict(json.loads(votes.most_common(1)[0][0]))


def threshold_collision(h, r, s, m_old, m_new, reason, authority_ids, strict=False, ledger=None, extra=None):
    """(h, r, s) açılımlı m_old için m_new'e çakışma: taze k-DKG + yetkililerden kısmi paylar.
    Defterden bağımsız (dosya ya da Besu). ledger verilirse yetkililer kaydı kendi
    Besu düğümlerinden okur ve kurallarını uygular; extra bu kurallar için gereken alanlardır
    (reason_type, uid, uid_sig, source, new_cid, new_doc_hash, owner_request).
    Döner: (r', s', onaylayanlar, kararlar, onay imzaları). strict=False'ta eşik yoksa RedactionDenied.
    Onay imzaları yalnızca Besu defterinde gelir: [{"id", "R", "s"}]."""
    hsh = int(h, 16)
    need = PK.t + 1
    req = {"session": secrets.token_hex(16), "m": m_old, "m_new": m_new,
           "h": h, "r": r, "s": s, "reason": reason, "ledger": ledger, **(extra or {})}
    kpub = _start_k_dkg(req)  # bu istek için taze, tek kullanımlık k
    shares, decisions = [], []
    for i in authority_ids:
        if not strict and len(shares) == need:
            decisions.append({"id": i, "status": "skipped", "detail": "Eşik doldu, sorulmadı"})
            continue
        try:
            resp = requests.post(f"http://127.0.0.1:{port(i)}/partial", timeout=10, json=req)
        except requests.RequestException as e:
            if strict:
                raise RuntimeError(f"Yetkili {i}: ulaşılamadı") from e
            decisions.append({"id": i, "status": "unreachable", "detail": "Servise ulaşılamadı"})
            continue
        if resp.status_code != 200:
            detail = resp.json().get("detail")
            if strict:
                raise RuntimeError(f"Yetkili {i}: {detail}")
            decisions.append({"id": i, "status": "rejected", "detail": detail})
            continue
        sh = resp.json()
        if not tch.partial_verify(PK, kpub, sh, hsh, m_new):
            if strict:
                raise RuntimeError(f"Yetkili {i}: geçersiz kısmi pay")
            decisions.append({"id": i, "status": "rejected", "detail": "Geçersiz kısmi pay (ZK kanıtı tutmadı)"})
            continue
        shares.append(sh)
        decisions.append({"id": i, "status": "approved", "detail": "Onayladı, kısmi pay geçerli"})
    if not strict and len(shares) < need:
        raise RedactionDenied(f"Yetersiz onay ({len(shares)}/{need}): değişiklik yapılmadı", decisions)
    r_new, s_new = tch.combine(PK, kpub, shares, hsh, m_new)
    approvals = [sh["approval"] for sh in shares if sh.get("approval")]
    return r_new, s_new, [int(sh["i"]) for sh in shares], decisions, approvals


class RedactableChain:
    backend = "file"

    def __init__(self, reset=False):
        self.blocks = [] if reset or not CHAIN_FILE.exists() else json.loads(CHAIN_FILE.read_text())

    def save(self):
        CHAIN_FILE.write_text(json.dumps(self.blocks, indent=2, ensure_ascii=False))

    def add_block(self, data: dict):
        prev = self.blocks[-1]["hash"] if self.blocks else GENESIS_PREV
        b = {"block_number": len(self.blocks), "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
             "data": data, "previous_hash": prev}
        h, r, s = tch.hash_(PK, msg(b))
        b.update({"hash": hex(h), "r": hex(r), "s": hex(s), "redactions": []})
        self.blocks.append(b)
        self.save()
        return b

    def verify_chain(self):
        for k, b in enumerate(self.blocks):
            if not tch.verify(PK, msg(b), *_hrs(b)):
                return False, f"Blok {k} gecersiz (hash uyusmuyor)"
            prev = self.blocks[k - 1]["hash"] if k else GENESIS_PREV
            if b["previous_hash"] != prev:
                return False, f"Blok {k} zincir bagi kopuk"
        return True, "Zincir gecerli"

    def redact(self, idx, new_data, reason, authority_ids, strict=True):
        """strict=True: ilk ret hatası fırlatır (demo).
        strict=False: reddedenleri atlar, t+1 geçerli pay toplanınca durur.
        Doner: her yetkilinin kararı [{"id", "status", "detail"}]
        status: approved | rejected | unreachable | skipped (eşik doldu)."""
        b = self.blocks[idx]
        m_old = msg(b)
        m_new = msg({**b, "data": new_data})
        r_new, s_new, approved, decisions, _ = threshold_collision(
            b["hash"], b["r"], b["s"], m_old, m_new, reason, authority_ids, strict)
        b["data"], b["r"], b["s"] = new_data, hex(r_new), hex(s_new)
        b["redactions"].append({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "reason": reason,
                                "approved_by": approved,
                                "old_digest": hashlib.sha256(m_old.encode()).hexdigest()})
        self.save()
        return decisions

    # ---------------- ruhsat kayıtları ----------------
    def find(self, license_id):
        """Ruhsatın son bloğunun indeksi (yoksa None)."""
        for k in range(len(self.blocks) - 1, -1, -1):
            if self.blocks[k]["data"].get("license_id") == license_id:
                return k
        return None

    def add_license_record(self, license_id, ipfs_cid, document_hash, status="ACTIVE"):
        return self.add_block(canonical(license_id, ipfs_cid, document_hash, status))

    def redact_license_record(self, license_id, new_cid, new_doc_hash, reason,
                              authority_ids=(1, 2, 3, 4, 5)):
        """Belge CID/özetini değiştirir; blok hash'i aynı kalır.
        Doner: hash, CID/özet (eski-yeni), onaylayanlar, kararlar, zincir durumu."""
        idx = self.find(license_id)
        if idx is None:
            raise KeyError(f"Zincirde kayıt yok: {license_id}")
        b = self.blocks[idx]
        old_cid = b["data"]["ipfs_cid"]
        new_data = {**b["data"], "ipfs_cid": new_cid, "document_hash": new_doc_hash}
        old_doc_hash = b["data"]["document_hash"]
        decisions = self.redact(idx, new_data, reason, list(authority_ids), strict=False)
        assert tch.verify(PK, msg(b), *_hrs(b))
        valid, valid_msg = self.verify_chain()
        return {"hash": b["hash"], "block_number": b["block_number"],
                "old_cid": old_cid, "new_cid": new_cid,
                "old_document_hash": old_doc_hash, "new_document_hash": new_doc_hash,
                "approved_by": b["redactions"][-1]["approved_by"],
                "decisions": decisions, "chain_valid": valid, "chain_message": valid_msg}
