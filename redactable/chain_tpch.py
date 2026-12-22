"""TPCH tabanlı redakte edilebilir defter (mevcut chain.py'ye dokunmaz, ayrı dosya: data/chain_tpch.json).
Blok kimliği = link_hash(h1, h2, pk_etd, C); redaction'da değişmez."""
import json
import time
import hashlib
import secrets
from pathlib import Path

import requests

try:
    from . import abe, tch, tpch
    from .attr_authority import AA_PORT, keygen_msg
    from .chain import PK, RedactionDenied, _start_k_dkg, msg
    from .consortium import port
except ImportError:
    import abe, tch, tpch  # noqa: E401
    from attr_authority import AA_PORT, keygen_msg
    from chain import PK, RedactionDenied, _start_k_dkg, msg
    from consortium import port

DATA = Path(__file__).parent / "data"
CHAIN_FILE = DATA / "chain_tpch.json"
WALLET = DATA / "wallet"
AA = f"http://127.0.0.1:{AA_PORT}"
GENESIS_PREV = "0" * 64


class PolicyDenied(PermissionError):
    """Kullanıcının öznitelikleri kaydın politikasını sağlamıyor."""


def _aa(path, body=None):
    resp = requests.post(AA + path, json=body, timeout=30) if body is not None else requests.get(AA + path, timeout=30)
    if resp.status_code != 200:
        raise PermissionError(f"AA: {resp.json().get('detail')}")
    return resp.json()


def mpk():
    return abe.mpk_from_dict(_aa("/mpk"))


class Wallet:
    """Kullanıcının cüzdanı: Schnorr anahtarı + ABE anahtarı (yalnızca kullanıcının makinesinde)."""

    def __init__(self, user: tpch.UserKey, abe_key, attrs):
        self.user, self.abe_key, self.attrs = user, abe_key, attrs

    @staticmethod
    def enroll(uid: str, refresh: bool = False):
        """USetup → AA'ya kayıt → UKeyGen. Cüzdan varsa yükler.
        refresh=True: aynı Schnorr anahtarıyla ABE anahtarını yeniden ister (örn. SAHIP_ özniteliği eklendi)."""
        f = WALLET / f"{uid}.json"
        if f.exists():
            d = json.loads(f.read_text())
            u = tpch.UserKey.from_dict(d["user"])
            if not refresh:
                return Wallet(u, abe.key_from_dict(d["abe"]), d["abe"]["attrs"])
            attrs = _aa("/register", {"uid": uid, "pk": hex(u.pk), "sig": tpch.sign(u, tpch.register_msg(uid, u.pk))})["attrs"]
        else:
            u, sig = tpch.user_setup(uid)
            attrs = _aa("/register", {"uid": uid, "pk": hex(u.pk), "sig": sig})["attrs"]
        key = _aa("/keygen", {"uid": uid, "sig": tpch.sign(u, keygen_msg(uid))})
        WALLET.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps({"user": u.to_dict(), "abe": key}))
        f.chmod(0o600)
        return Wallet(u, abe.key_from_dict(key), attrs)


class TpchChain:
    def __init__(self, reset=False):
        self.blocks = [] if reset or not CHAIN_FILE.exists() else json.loads(CHAIN_FILE.read_text())
        self._mpk = None

    @property
    def mpk(self):
        if self._mpk is None:
            self._mpk = mpk()
        return self._mpk

    def save(self):
        CHAIN_FILE.write_text(json.dumps(self.blocks, indent=2, ensure_ascii=False))

    def add_block(self, data: dict, policy: str, w: Wallet):
        prev = self.blocks[-1]["hash"] if self.blocks else GENESIS_PREV
        b = {"block_number": len(self.blocks), "timestamp": time.strftime("%Y-%m-%dT%H:%M:%S"),
             "data": data, "previous_hash": prev}
        b["tpch"] = tpch.hash_(PK, self.mpk, policy, msg(b), w.user)
        b.update({"hash": tpch.link_hash(b["tpch"]), "redactions": []})
        self.blocks.append(b)
        self.save()
        return b

    def verify_chain(self):
        users = {u: int(pk, 16) for u, pk in _aa("/users").items()}
        for k, b in enumerate(self.blocks):
            rec = b["tpch"]
            if rec["uid"] not in users:
                return False, f"Blok {k}: imzalayan {rec['uid']} AA'da kayıtlı değil"
            if tpch.link_hash(rec) != b["hash"] or not tpch.verify(PK, rec, msg(b), users[rec["uid"]]):
                return False, f"Blok {k} gecersiz (TPCH/imza uyusmuyor)"
            prev = self.blocks[k - 1]["hash"] if k else GENESIS_PREV
            if b["previous_hash"] != prev:
                return False, f"Blok {k} zincir bagi kopuk"
        return True, "Zincir gecerli"

    def redact(self, idx, new_data, reason, w: Wallet, authority_ids=(1, 2, 3, 4, 5)):
        """Önce politika (kullanıcı yerelde C'yi çözebiliyor mu), sonra 3/5 otorite payı.
        Hata: PolicyDenied | RedactionDenied(decisions). Döner: kararlar."""
        b = self.blocks[idx]
        rec = b["tpch"]
        try:  # politika kontrolü otoritelere gitmeden, kullanıcının makinesinde
            abe.decrypt(self.mpk, w.abe_key, abe.ct_from_dict(rec["ct"]))
        except abe.PolicyNotSatisfied as e:
            raise PolicyDenied(f"{w.user.uid}: {e}") from None
        m_old, m_new = msg(b), msg({**b, "data": new_data})
        h1 = int(rec["h1"], 16)
        req = {"session": secrets.token_hex(16), "m": m_old, "m_new": m_new,
               "h": rec["h1"], "r": rec["r1"], "s": rec["s1"], "reason": reason}
        kpub = _start_k_dkg(req)
        need, shares, decisions = PK.t + 1, [], []
        for i in authority_ids:
            if len(shares) == need:
                decisions.append({"id": i, "status": "skipped", "detail": "Eşik doldu, sorulmadı"})
                continue
            try:
                resp = requests.post(f"http://127.0.0.1:{port(i)}/partial", timeout=10, json=req)
            except requests.RequestException:
                decisions.append({"id": i, "status": "unreachable", "detail": "Servise ulaşılamadı"})
                continue
            sh = resp.json() if resp.status_code == 200 else None
            if sh is None or not tch.partial_verify(PK, kpub, sh, h1, m_new):
                detail = resp.json().get("detail") if sh is None else "Geçersiz kısmi pay"
                decisions.append({"id": i, "status": "rejected", "detail": detail})
                continue
            shares.append(sh)
            decisions.append({"id": i, "status": "approved", "detail": "Onayladı, kısmi pay geçerli"})
        if len(shares) < need:
            raise RedactionDenied(f"Yetersiz onay ({len(shares)}/{need}): değişiklik yapılmadı", decisions)
        b["tpch"] = tpch.adapt(PK, kpub, self.mpk, rec, m_new, shares, w.abe_key, w.user)
        b["data"] = new_data
        b["redactions"].append({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "reason": reason,
                                "modifier": w.user.uid, "approved_by": [s["i"] for s in shares],
                                "old_digest": hashlib.sha256(m_old.encode()).hexdigest()})
        self.save()
        return decisions
