"""TPCH defterinin Besu arka ucu (besu/TpchLedger.sol).

Dosya tabanlı TPCH defterinin (chain_tpch.TpchChain) zincir üzerindeki karşılığı. Sözleşme
her yazmada iki chameleon hash'i ve kullanıcı imzasını kendisi doğrular:
  h1  — 5 kurumun DKG anahtarı (3/5 eşik)           → kurumların onayı
  h2  — kayda özel geçici anahtar, trapdoor CP-ABE'de → politikayı sağlayan kullanıcı
  σ   — kullanıcının Schnorr imzası, pk'si zincire AA tarafından yazılır → kim yaptı
Redaction'da ayrıca:
  kaynak imzası — yeni belgeyi düzenlemeye yetkili kurum (kaynak.py) → uyduruk belge giremez
  onay imzaları — pay veren en az 3 kurum (gerekçe, tür ve kaynak bu imzalara bağlı)
CP-ABE şifreli metni RecordAppended olayında durur; sözleşmede yalnızca SHA-256 özeti tutulur.

Kurulum (DKG ve AA hazır olduktan sonra):  python besu_tpch.py deploy
Durum:                                     python besu_tpch.py status"""
import hashlib
import json
import secrets
import sys
import time
from datetime import datetime
from types import SimpleNamespace

import requests

try:
    from . import abe, besu_rpc, kanit, kaynak, tch, tpch
    from .attr_authority import AA_PORT, TPCH_DEPLOY_FILE, aa_besu_account, policy_for
    from .besu_common import DATA, RPC_URL, _iso, b256, issuer_account
    from .chain import PK, RedactionDenied, threshold_collision  # noqa: F401 (RedactionDenied: çağıranlar için)
    from .chain_tpch import PolicyDenied, Wallet  # noqa: F401
    from .consortium import N, port
    from .kanit import schnorr_sign, schnorr_verify, sig_digest, tpch_msg  # noqa: F401 (dışa açık)
except ImportError:
    import abe
    import besu_rpc
    import kanit
    import kaynak
    import tch
    import tpch
    from attr_authority import AA_PORT, TPCH_DEPLOY_FILE, aa_besu_account, policy_for
    from besu_common import DATA, RPC_URL, _iso, b256, issuer_account
    from chain import PK, RedactionDenied, threshold_collision  # noqa: F401
    from chain_tpch import PolicyDenied, Wallet  # noqa: F401
    from consortium import N, port
    from kanit import schnorr_sign, schnorr_verify, sig_digest, tpch_msg  # noqa: F401

G, P, Q = tch.G, tch.P, tch.Q
DEPLOY_FILE = TPCH_DEPLOY_FILE
REASONS_FILE = DATA / "tpch_reasons.json"
AA = f"http://127.0.0.1:{AA_PORT}"
NAME = "TpchLedger"


REASON_NAMES = {v: k for k, v in kanit.REASON_TYPES.items()}


# ---------------------------------------------------------------- kodlamalar (sözleşmeyle aynı: kanit.py)
def link(t: dict, ct_digest: bytes) -> bytes:
    """Kaydın değişmez kimliği (tpch.link_hash'in zincir karşılığı)."""
    return hashlib.sha256(t["h1"] + t["h2"] + t["pk_etd"] + ct_digest).digest()


def _t_tuple(t):
    return tuple(t[k] for k in ("h1", "r1", "s1", "h2", "r2", "s2", "pk_etd"))


# ---------------------------------------------------------------- kurulum
def authority_keys() -> list[int]:
    """Kurumların onay imzası açık anahtarları (çalışan kurum servislerinden, sırayla 1..N)."""
    keys = []
    for i in range(1, N + 1):
        try:
            keys.append(int(requests.get(f"http://127.0.0.1:{port(i)}/signkey", timeout=5).json()["pk"], 16))
        except (requests.RequestException, KeyError, ValueError) as e:
            raise RuntimeError(f"Kurum {i} onay anahtarı alınamadı (run_authorities.sh çalışıyor mu?): {e}") from e
    return keys


def deploy(rpc_url=RPC_URL, auth_keys=None) -> dict:
    """TpchLedger'ı kurar; kaynak kurumları ve belge türü yetkilerini yazar."""
    rpc = besu_rpc.Rpc(rpc_url)
    chain_id, acct, aa = rpc.chain_id(), issuer_account(), aa_besu_account()
    auth_keys = auth_keys or authority_keys()
    address, rc = besu_rpc.deploy(rpc, acct, chain_id, b256(PK.y), aa.address,
                                  [b256(k) for k in auth_keys], PK.t + 1, name=NAME)
    kaynak.register_on_chain(besu_rpc.Contract(rpc, address, name=NAME), acct, chain_id)
    dep = {"address": address, "chain_id": chain_id, "issuer": acct.address, "attribute_authority": aa.address,
           "block": int(rc["blockNumber"], 16), "tx": rc["transactionHash"], "gas_used": int(rc["gasUsed"], 16),
           "pk_digest": hashlib.sha256(b256(PK.y)).hexdigest(), "need": PK.t + 1,
           "orgs": {org: list(types) for org, types in kanit.DOC_TYPES.items()},
           "deployed_at": datetime.now().isoformat(timespec="seconds")}
    DATA.mkdir(parents=True, exist_ok=True)
    DEPLOY_FILE.write_text(json.dumps(dep, indent=2))
    return dep


class BesuTpchChain:
    backend = "besu-tpch"

    def __init__(self, rpc_url=None, deployment=None, pk=None, account=None, mpk=None, aa_url=AA):
        if deployment is None:
            if not DEPLOY_FILE.exists():
                raise FileNotFoundError("TpchLedger kurulmamış: python redactable/besu_tpch.py deploy")
            deployment = json.loads(DEPLOY_FILE.read_text())
        self.pk, self.dep, self.aa_url = pk or PK, deployment, aa_url
        self.rpc = besu_rpc.Rpc(rpc_url or RPC_URL)
        self.c = besu_rpc.Contract(self.rpc, deployment["address"], name=NAME)
        self.chain_id = int(deployment["chain_id"])
        self._acct, self._mpk = account, mpk
        if int.from_bytes(self.c.call("y"), "big") != self.pk.y:
            raise RuntimeError("Sözleşmedeki y, DKG açık anahtarıyla uyuşmuyor (yeniden deploy edin)")

    @property
    def account(self):
        if self._acct is None:
            self._acct = issuer_account()
        return self._acct

    @property
    def mpk(self):
        if self._mpk is None:
            self._mpk = abe.mpk_from_dict(self._aa("GET", "/mpk"))
        return self._mpk

    def _aa(self, method, path, body=None):
        resp = requests.request(method, self.aa_url + path, json=body, timeout=60)
        if resp.status_code != 200:
            raise PermissionError(f"AA: {resp.json().get('detail')}")
        return resp.json()

    # ------------------------------------------------------------ okuma
    def _meta(self, idx) -> dict:
        lid, cid, doc, status, editor, ctd, created, ver, ctx = self.c.call("getRecord", idx)
        return {"license_id": lid, "ipfs_cid": cid, "document_hash": doc, "status": status,
                "editor": editor, "ct_digest": ctd, "created": created, "version": ver, "ctx": ctx}

    def _hashes(self, idx) -> dict:
        return dict(zip(("h1", "r1", "s1", "h2", "r2", "s2", "pk_etd"), self.c.call("getHashes", idx)))

    def _link(self, idx) -> bytes:
        return self.c.call("linkOf", idx)

    def _appended(self, idx) -> dict:
        evs = self.c.logs("RecordAppended", idx, from_block=hex(self.dep.get("block", 0)))
        if not evs:
            raise KeyError(f"Kayıt {idx} için RecordAppended olayı yok")
        return evs[0]

    def ciphertext(self, idx) -> dict:
        """CP-ABE şifreli metni olaydan alır, sözleşmedeki özetle karşılaştırır."""
        ct = self._appended(idx)["ct"]
        if hashlib.sha256(ct).digest() != self._meta(idx)["ct_digest"]:
            raise RuntimeError(f"Kayıt {idx}: şifreli metin özeti uyuşmuyor")
        return json.loads(ct)

    def message(self, idx, meta=None, prev_link=None, **override) -> str:
        meta = {**(meta or self._meta(idx)), **override}
        if idx and prev_link is None:
            prev_link = self._link(idx - 1)
        return tpch_msg(self.chain_id, self.dep["address"], idx, meta["version"], meta["license_id"],
                        meta["ipfs_cid"], meta["document_hash"], meta["status"], prev_link)

    def find(self, license_id):
        found, idx = self.c.call("latestIndex", license_id)
        return idx if found else None

    def _reasons(self) -> dict:
        try:
            return json.loads(REASONS_FILE.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def redactions(self, idx=None) -> dict:
        reasons, out, ts = self._reasons(), {}, {}
        args = () if idx is None else (idx,)
        for ev in self.c.logs("RecordRedacted", *args, from_block=hex(self.dep.get("block", 0))):
            if ev["_block"] not in ts:
                ts[ev["_block"]] = int(self.rpc("eth_getBlockByNumber", hex(ev["_block"]), False)["timestamp"], 16)
            rd = "0x" + ev["reasonDigest"].hex()
            out.setdefault(int(ev["idx"]), []).append({
                "time": _iso(ts[ev["_block"]]), "reason": reasons.get(rd, "(gerekçe metni zincir dışında)"),
                "reason_digest": rd, "modifier": ev["editor"], "approved_by": list(ev["approvedBy"]),
                "reason_type": REASON_NAMES.get(ev["reasonType"], str(ev["reasonType"])),
                "source": {"org": ev["sourceOrg"], "doc_type": ev["docType"]},
                "version": ev["version"], "old_digest": ev["oldMsgDigest"].hex(),
                "besu_tx": ev["_tx"], "besu_block": ev["_block"]})
        return out

    def block(self, idx, redactions=None) -> dict:
        meta, t, ev = self._meta(idx), self._hashes(idx), self._appended(idx)
        prev = self._link(idx - 1) if idx else None
        if redactions is None:
            redactions = self.redactions(idx).get(idx, [])
        hx = lambda b: "0x" + b.hex()  # noqa: E731
        return {"block_number": idx, "timestamp": _iso(meta["created"]),
                "data": {k: meta[k] for k in ("license_id", "ipfs_cid", "document_hash", "status")},
                "previous_hash": hx(prev) if prev else "0" * 64, "hash": hx(self._link(idx)),
                "tpch": {**{k: hx(v) for k, v in t.items()}, "uid": meta["editor"], "creator": ev["creator"],
                         "policy": ev["policy"], "ct_digest": meta["ct_digest"].hex()},
                "version": meta["version"], "redactions": redactions,
                "besu": {"contract": self.dep["address"], "chain_id": self.chain_id}}

    @property
    def blocks(self) -> list:
        reds = self.redactions()
        return [self.block(i, reds.get(i, [])) for i in range(self.c.call("count"))]

    def verify_chain(self):
        """Sözleşmeye güvenmeden: h1 (DKG anahtarı), h2 (pk_etd), σ (zincirdeki pk_uid), bağ, C özeti."""
        prev = None
        n = self.c.call("count")
        for i in range(n):
            meta, t = self._meta(i), self._hashes(i)
            m = self.message(i, meta, prev)
            I = lambda k: int.from_bytes(t[k], "big")  # noqa: E731
            if not tch.verify(self.pk, m, I("h1"), I("r1"), I("s1")):
                return False, f"Kayıt {i}: h1 geçersiz"
            if not tch.verify(SimpleNamespace(y=I("pk_etd")), m, I("h2"), I("r2"), I("s2")):
                return False, f"Kayıt {i}: h2 geçersiz"
            if hashlib.sha256(self._appended(i)["ct"]).digest() != meta["ct_digest"]:
                return False, f"Kayıt {i}: şifreli metin özeti uyuşmuyor"
            pk_uid = self.c.call("userKey", meta["editor"])
            R, s = self.c.call("getSig", i)
            if not pk_uid or not schnorr_verify(int.from_bytes(pk_uid, "big"),
                                                sig_digest(m, meta["ct_digest"], t, meta["editor"], meta["ctx"]), R, s):
                return False, f"Kayıt {i}: {meta['editor']} imzası geçersiz"
            prev = link(t, meta["ct_digest"])
            if prev != self._link(i):
                return False, f"Kayıt {i}: bağ uyuşmuyor"
        return True, f"Zincir geçerli ({n} kayıt, TPCH, Besu {self.dep['address'][:10]}…)"

    # ------------------------------------------------------------ yazma
    def ensure_user(self, uid: str):
        """Kullanıcının pk'si zincirde yoksa AA'dan yazmasını iste (koordinatör kendisi yazamaz)."""
        if not self.c.call("userKey", uid):
            self._aa("POST", "/onchain/register", {"uid": uid})

    def add_license_record(self, license_id, ipfs_cid, document_hash, w: Wallet,
                           policy=None, status="ACTIVE"):
        """TPCH.Hash: h1 (DKG), h2 (yeni geçici anahtar), C = ABE.Enc(x_etd, politika), σ_uid.
        Politika verilmezse kayda özeldir: ruhsat sahibi, KVK ya da belediye düzeltme yetkilisi."""
        policy = policy or policy_for(license_id)
        self.ensure_user(w.user.uid)
        for _ in range(3):
            idx = self.c.call("count")
            prev = self._link(idx - 1) if idx else None
            m = tpch_msg(self.chain_id, self.dep["address"], idx, 0, license_id, ipfs_cid,
                         document_hash, status, prev)
            h1, r1, s1 = tch.hash_(self.pk, m)
            x_etd = 1 + secrets.randbelow(Q - 1)
            pk_etd = pow(G, x_etd, P)
            h2, r2, s2 = tch.hash_(SimpleNamespace(y=pk_etd), m)
            ct = json.dumps(abe.ct_to_dict(abe.encrypt(self.mpk, policy, b256(x_etd))), sort_keys=True).encode()
            del x_etd  # geçici trapdoor yalnızca C içinde yaşar
            t = dict(zip(("h1", "r1", "s1", "h2", "r2", "s2", "pk_etd"), map(b256, (h1, r1, s1, h2, r2, s2, pk_etd))))
            R, s = schnorr_sign(w.user, sig_digest(m, hashlib.sha256(ct).digest(), t, w.user.uid))
            q = (license_id, ipfs_cid, document_hash, status, policy, ct, w.user.uid, _t_tuple(t), (R, s))
            try:
                rc = self.c.transact(self.account, self.chain_id, "append", idx, q)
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

    def sign_source(self, license_id, new_cid, new_doc_hash, reason_type="YANLIS_KAYIT", org=None, doc_type=None):
        """Prototip: kaynak kurumun imza servisi yerine (kaynak.py). Gerçekte belgeyi kurum imzalar."""
        d_org, d_type = kanit.DEFAULT_SOURCE[reason_type]
        return kaynak.sign_source(org or d_org, doc_type or d_type, self.chain_id, self.dep["address"],
                                  license_id, new_doc_hash, new_cid)

    def redact_license_record(self, license_id, new_cid, new_doc_hash, reason, w: Wallet,
                              authority_ids=(1, 2, 3, 4, 5), reason_type="YANLIS_KAYIT", source=None,
                              owner_request=None):
        """Önce politika (kullanıcı C'yi kendi makinesinde çözebiliyor mu), sonra 3/5 kurum payı.
        source: yeni belgeyi düzenleyen kurumun imzası {"org", "doc_type", "R", "s"} (kaynak.sign_source).
        owner_request: uid bir cüzdan adresiyse sahibin MetaMask ile imzaladığı talep (sahip.py), kurumlar doğrular.
        Hata: PolicyDenied | RedactionDenied(decisions) | ValueError (eksik tür ya da kaynak)."""
        if reason_type not in kanit.REASON_TYPES:
            raise ValueError(f"Gerekçe türü YANLIS_KAYIT ya da UNUTULMA olmalı (gelen: {reason_type})")
        if not source:
            raise ValueError("Yeni belge için kaynak kurum imzası gerekli (kaynak.sign_source)")
        idx = self.find(license_id)
        if idx is None:
            raise KeyError(f"Zincirde kayıt yok: {license_id}")
        meta, t = self._meta(idx), self._hashes(idx)
        try:  # politika: kurumlara gitmeden
            x_etd = int.from_bytes(abe.decrypt(self.mpk, w.abe_key, abe.ct_from_dict(self.ciphertext(idx))), "big")
        except abe.PolicyNotSatisfied as e:
            raise PolicyDenied(f"{w.user.uid}: {e}") from None
        if pow(G, x_etd, P) != int.from_bytes(t["pk_etd"], "big"):
            raise RuntimeError("Çözülen geçici trapdoor pk_etd ile uyuşmuyor")

        prev = self._link(idx - 1) if idx else None
        m_old = self.c.call("messageOf", idx)
        if m_old != self.message(idx, meta, prev):
            raise RuntimeError("Zincir dışı mesaj kodlaması sözleşmeyle uyuşmuyor")
        m_new = self.message(idx, meta, prev, version=meta["version"] + 1,
                             ipfs_cid=new_cid, document_hash=new_doc_hash)
        uid, rt = w.user.uid, kanit.REASON_TYPES[reason_type]
        reason_digest = kanit.reason_digest(reason)
        sd = kanit.source_digest(self.chain_id, self.dep["address"], license_id, source["doc_type"],
                                 new_doc_hash, new_cid)
        ctx = kanit.ctx_digest(reason_digest, rt, sd, source["org"])
        self.ensure_user(uid)  # kurumlar talep edenin imzasını zincirdeki anahtarla doğrular
        extra = {"reason_type": reason_type, "uid": uid, "source": source, "new_cid": new_cid,
                 "new_doc_hash": new_doc_hash, "owner_request": owner_request,
                 "uid_sig": kanit.sig_hex(schnorr_sign(w.user, kanit.request_digest(m_new, ctx, uid)))}
        hx = lambda k: "0x" + t[k].hex()  # noqa: E731
        r1, s1, approved, decisions, approvals = threshold_collision(
            hx("h1"), hx("r1"), hx("s1"), m_old, m_new, reason, list(authority_ids), strict=False,
            ledger={"address": self.dep["address"], "idx": idx}, extra=extra)
        r2, s2 = tpch._etd_adapt(x_etd, int.from_bytes(t["h2"], "big"), m_new)
        del x_etd
        t_new = {**t, "r1": b256(r1), "s1": b256(s1), "r2": b256(r2), "s2": b256(s2)}
        R, s = schnorr_sign(w.user, sig_digest(m_new, meta["ct_digest"], t_new, uid, ctx))

        reasons = self._reasons()
        reasons["0x" + reason_digest.hex()] = reason
        DATA.mkdir(parents=True, exist_ok=True)
        REASONS_FILE.write_text(json.dumps(reasons, indent=2, ensure_ascii=False))

        q = (new_cid, new_doc_hash, t_new["r1"], t_new["s1"], t_new["r2"], t_new["s2"],
             uid, (R, s), reason_digest, rt,
             (source["doc_type"], source["org"], kanit.sig_bytes(source)),
             [(int(a["id"]), kanit.sig_bytes(a)) for a in approvals])
        rc = self.c.transact(self.account, self.chain_id, "redact", idx, q)
        assert self._link(idx) == link(t, meta["ct_digest"]) and self.c.call("verifyRecord", idx)
        valid, valid_msg = self.verify_chain()
        return {"hash": "0x" + self._link(idx).hex(), "block_number": idx,
                "old_cid": meta["ipfs_cid"], "new_cid": new_cid,
                "old_document_hash": meta["document_hash"], "new_document_hash": new_doc_hash,
                "approved_by": approved, "decisions": decisions, "modifier": uid,
                "reason_type": reason_type, "source": {"org": source["org"], "doc_type": source["doc_type"]},
                "chain_valid": valid, "chain_message": valid_msg,
                "besu": {"contract": self.dep["address"], "tx": rc["transactionHash"],
                         "block": int(rc["blockNumber"], 16), "gas_used": int(rc["gasUsed"], 16),
                         "version": meta["version"] + 1}}


def _main(argv):
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd == "deploy":
        if DEPLOY_FILE.exists() and "--force" not in argv:
            sys.exit(f"Zaten kurulu: {json.loads(DEPLOY_FILE.read_text())['address']} (yeniden: deploy --force)")
        t = time.time()
        dep = deploy()
        print(f"TpchLedger: {dep['address']} (blok {dep['block']}, {dep['gas_used']} gas, {time.time() - t:.1f} sn)\n"
              f"İhraççı: {dep['issuer']}\nÖznitelik otoritesi: {dep['attribute_authority']}")
    elif cmd == "status":
        c = BesuTpchChain()
        print(json.dumps({**c.dep, "records": c.c.call("count"), "verify": c.verify_chain()},
                         indent=2, ensure_ascii=False))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    _main(sys.argv)
