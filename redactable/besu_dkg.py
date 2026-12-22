"""DKG yayın kanalının Besu gerçeklemesi (besu/DkgBoard.sol).

Duyurular (taahhüt, şikâyet, cevap) sözleşmeye yazılır; her kurum kendi hesabıyla imzalar ve
kendi düğümünden okur. Gizli paylar zincire yazılmaz: kurumdan kuruma, gönderenin Besu hesabıyla
imzalanıp alıcının X25519 anahtarıyla şifrelenerek gider (Identity.seal / Identity.open).

Kurulum (kurum servisleri çalışırken):  python besu_dkg.py deploy [--force]
Durum:                                  python besu_dkg.py status"""
import json
import os
import sys
import threading
import time
from datetime import datetime

import requests
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from eth_abi import decode
from eth_account import Account
from eth_account.messages import encode_defunct
from eth_utils import keccak, to_checksum_address

try:
    from . import besu_rpc, dkg
    from .besu_common import DATA, LEN, RPC_URL, issuer_account
    from .consortium import N, port
except ImportError:
    import besu_rpc
    import dkg
    from besu_common import DATA, LEN, RPC_URL, issuer_account
    from consortium import N, port

NAME = "DkgBoard"
DEPLOY_FILE = DATA / "dkg_board.json"
WINDOW = 10            # blok: kapalı kurum en çok bu kadar beklenir (2 sn'lik blokla ~20 sn)
PRIVATE_TIMEOUT = 8.0  # sn: gizli pay beklemesi pencereden kısa olmalı ki şikâyet tura yetişsin


class BoardNotReady(RuntimeError):
    """Pano sözleşmesi kurulmamış ya da bu kurumun hesabını tanımıyor."""


# ---------------------------------------------------------------- duyuruların bayt kodlaması
# Sabit biçim: hileli bir kurum çözülemeyen veri yazarsa boş duyuru sayılır, kimse hata almaz.
_ELEMS = {dkg.R_COMMIT: "C", dkg.R_FELDMAN: "A"}                                        # 256 bayt × (t+1)
_PAIRS = {dkg.R_ANSWER: "answers", dkg.R_FCOMPLAIN: "complaints", dkg.R_RECON: "shares"}  # id ‖ s ‖ s'


def _pack(x: str) -> bytes:
    return int(x, 16).to_bytes(LEN, "big")


def _unpack(b: bytes) -> list:
    return [hex(int.from_bytes(b[k:k + LEN], "big")) for k in range(0, len(b), LEN)]


def encode_payload(rnd: int, payload: dict) -> bytes:
    if rnd in _ELEMS:
        return b"".join(map(_pack, payload[_ELEMS[rnd]]))
    if rnd == dkg.R_COMPLAIN:
        return bytes(payload["against"])
    return b"".join(bytes([int(i)]) + _pack(s) + _pack(s2) for i, (s, s2) in payload[_PAIRS[rnd]].items())


def decode_payload(rnd: int, raw: bytes) -> dict:
    if rnd in _ELEMS:
        return {_ELEMS[rnd]: _unpack(raw)} if len(raw) % LEN == 0 else {}
    if rnd == dkg.R_COMPLAIN:
        return {"against": list(raw)}
    size = 1 + 2 * LEN
    if len(raw) % size:
        return {}
    return {_PAIRS[rnd]: {str(raw[k]): _unpack(raw[k + 1:k + size]) for k in range(0, len(raw), size)}}


# ---------------------------------------------------------------- kurum kimliği
def _raw(pub) -> bytes:
    return pub.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


class Identity:
    """Bir kurumun Besu hesabı (duyuru ve zarf imzası) ile X25519 anahtarı (gelen gizli paylar)."""

    def __init__(self, account, enc_key: X25519PrivateKey):
        self.account, self._enc = account, enc_key
        self.address, self.enc_pub = account.address, _raw(enc_key.public_key())
        self.lock = threading.Lock()  # eşzamanlı redaction'lar aynı hesaptan yazar

    @staticmethod
    def new() -> "Identity":
        return Identity(Account.create(), X25519PrivateKey.generate())

    def to_dict(self) -> dict:
        return {"account": self.account.key.hex(), "enc": self._enc.private_bytes_raw().hex()}

    @staticmethod
    def from_dict(d: dict) -> "Identity":
        return Identity(Account.from_key(d["account"]),
                        X25519PrivateKey.from_private_bytes(bytes.fromhex(d["enc"])))

    @staticmethod
    def _context(board: "BesuBoard", session, rnd, sender, receiver) -> bytes:
        """Zarfı tek bir ağa, panoya, oturuma, tura ve gönderen–alıcı çiftine bağlar."""
        return keccak(text=f"E-Ruhsat|dkg-pay|chain={board.chain_id}|board={board.address.lower()}|"
                           f"round={int(rnd)}|from={int(sender)}|to={int(receiver)}|{session}")

    @staticmethod
    def _key(secret: bytes, eph_pub: bytes, ctx: bytes) -> bytes:
        return HKDF(hashes.SHA256(), 32, salt=eph_pub, info=ctx).derive(secret)

    def seal(self, board, session, rnd, sender, receiver, payload) -> dict:
        ctx = self._context(board, session, rnd, sender, receiver)
        eph = X25519PrivateKey.generate()
        eph_pub, nonce = _raw(eph.public_key()), os.urandom(12)
        shared = eph.exchange(X25519PublicKey.from_public_bytes(board.enc_keys[receiver]))
        ct = AESGCM(self._key(shared, eph_pub, ctx)).encrypt(nonce, _pack(payload["s"]) + _pack(payload["s2"]), ctx)
        box = eph_pub + nonce + ct
        sig = self.account.sign_message(encode_defunct(keccak(ctx + box))).signature
        return {"box": box.hex(), "sig": bytes(sig).hex()}

    def open(self, board, session, rnd, sender, receiver, env) -> dict:
        """İmza gönderen kurumun zincirdeki hesabına ait değilse ya da zarf bozuksa ValueError."""
        try:
            ctx = self._context(board, session, rnd, sender, receiver)
            box, sig = bytes.fromhex(env["box"]), bytes.fromhex(env["sig"])
            signer = Account.recover_message(encode_defunct(keccak(ctx + box)), signature=sig)
            if signer != board.accounts.get(int(sender)):
                raise ValueError("imza gönderen kuruma ait değil")
            shared = self._enc.exchange(X25519PublicKey.from_public_bytes(box[:32]))
            s, s2 = _unpack(AESGCM(self._key(shared, box[:32], ctx)).decrypt(box[32:44], box[44:], ctx))
            return {"s": s, "s2": s2}
        except InvalidTag as e:
            raise ValueError("zarf açılamadı") from e
        except ValueError:
            raise
        except Exception as e:  # eksik alan, bozuk imza biçimi
            raise ValueError(f"bozuk zarf: {e}") from e


# ---------------------------------------------------------------- yayın kanalı
class BesuBoard(dkg.BroadcastChannel):
    """DkgBoard sözleşmesine yazar, kurumun kendi düğümünden okur."""

    def __init__(self, rpc_url: str, address: str, identity: Identity | None = None):
        self.rpc = besu_rpc.Rpc(rpc_url)
        self.c = besu_rpc.Contract(self.rpc, address, name=NAME)
        self.address, self.identity = self.c.address, identity
        self.chain_id = self.rpc.chain_id()
        if self.rpc("eth_getCode", self.address, "latest") != besu_rpc.artifact(NAME)["runtime"]:
            raise BoardNotReady(f"{self.address} adresinde beklenen DkgBoard kodu yok")
        info = {i: self.c.call("authority", i) for i in range(1, self.c.call("n") + 1)}
        self.accounts = {i: to_checksum_address(a) for i, (a, _) in info.items()}
        self.enc_keys = {i: k for i, (_, k) in info.items()}

    def post(self, session, rnd, sender, payload):
        raw, sid = encode_payload(rnd, payload), keccak(text=session)
        for attempt in range(5):
            try:
                self.c.transact(self.identity.account, self.chain_id, "post", sid, rnd, raw,
                                lock=self.identity.lock)
                return
            except besu_rpc.Reverted as e:
                # yanıtı alınamayan ilk deneme bloğa girmiş olabilir
                if attempt and "already posted" in str(e):
                    return
                raise RuntimeError(f"Duyuru panoya yazılamadı (tur {rnd}): {e}") from e
            except (requests.RequestException, besu_rpc.RpcError):
                time.sleep(0.5)
        raise RuntimeError("Besu düğümüne ulaşılamadı: duyuru panoya yazılamadı")

    def round_info(self, session, rnd):
        """(açıldığı blok, yazanların bit maskesi, kapandı mı)"""
        return self.c.call("roundInfo", keccak(text=session), rnd)

    def fetch(self, session, rnd):
        opened, _, _ = self.round_info(session, rnd)
        if not opened:
            return {}
        topics = [keccak(text="Posted(bytes32,uint8,uint8,bytes)"), keccak(text=session), rnd.to_bytes(32, "big")]
        logs = self.rpc("eth_getLogs", {"address": self.address, "fromBlock": hex(opened), "toBlock": "latest",
                                        "topics": ["0x" + t.hex() for t in topics]})
        return {int(lg["topics"][3], 16): decode_payload(rnd, decode(["bytes"], bytes.fromhex(lg["data"][2:]))[0])
                for lg in logs}

    def collect(self, session, rnd, expected, timeout):
        """Turun kapanışını bekler. Kapanışı kurumun saati değil sözleşme belirler: herkes aynı listeyi alır."""
        end = time.monotonic() + 120  # yalnızca düğüm durursa
        while time.monotonic() < end:
            try:
                if self.round_info(session, rnd)[2]:
                    return {i: v for i, v in self.fetch(session, rnd).items() if i in expected}
            except (requests.RequestException, besu_rpc.RpcError):
                pass
            time.sleep(0.2)
        raise RuntimeError(f"Tur {rnd} kapanmadı: Besu blok üretmiyor ya da düğüme ulaşılamıyor")


def load_board(rpc_url: str, me: int, identity: Identity) -> BesuBoard:
    """Kurulu panoyu açar; kod beklenen kod değilse ya da bu kurumun anahtarları yazılı değilse reddeder."""
    if not DEPLOY_FILE.exists():
        raise BoardNotReady("DkgBoard kurulmamış: python redactable/besu_dkg.py deploy")
    b = BesuBoard(rpc_url, json.loads(DEPLOY_FILE.read_text())["address"], identity)
    if b.accounts.get(me) != identity.address or b.enc_keys.get(me) != identity.enc_pub:
        raise BoardNotReady("DkgBoard bu kurumun hesabını tanımıyor: python redactable/besu_dkg.py deploy")
    return b


# ---------------------------------------------------------------- kurulum
def authority_ids(wait: float = 60) -> list:
    """Çalışan kurum servislerinden [(hesap, X25519 açık anahtarı)], sırayla 1..N."""
    out, end = [], time.monotonic() + wait
    for i in range(1, N + 1):
        while True:
            try:
                d = requests.get(f"http://127.0.0.1:{port(i)}/dkgkey", timeout=5).json()
                out.append((d["address"], bytes.fromhex(d["enc"])))
                break
            except (requests.RequestException, KeyError, ValueError) as e:
                if time.monotonic() >= end:
                    raise RuntimeError(f"Kurum {i} pano anahtarı alınamadı (servis çalışıyor mu?): {e}") from e
                time.sleep(0.5)
    return out


def deploy_contract(rpc, account, ids, window=WINDOW):
    return besu_rpc.deploy(rpc, account, rpc.chain_id(), [a for a, _ in ids], [k for _, k in ids], window, name=NAME)


def deploy(rpc_url=RPC_URL, force=False) -> tuple:
    """Panoyu kurar. Kurulu pano bu kurumlara aitse dokunmaz. Döner: (kurulum bilgisi, yeni mi)."""
    ids = authority_ids()
    if DEPLOY_FILE.exists() and not force:
        dep = json.loads(DEPLOY_FILE.read_text())
        try:
            b = BesuBoard(rpc_url, dep["address"])
            if [(b.accounts[i], b.enc_keys[i]) for i in sorted(b.accounts)] == ids:
                return dep, False
        except BoardNotReady:  # ağ sıfırlanmış
            pass
    acct, rpc = issuer_account(), besu_rpc.Rpc(rpc_url)
    address, rc = deploy_contract(rpc, acct, ids)
    dep = {"address": address, "chain_id": rpc.chain_id(), "issuer": acct.address, "window": WINDOW,
           "block": int(rc["blockNumber"], 16), "tx": rc["transactionHash"], "gas_used": int(rc["gasUsed"], 16),
           "authorities": [a for a, _ in ids], "deployed_at": datetime.now().isoformat(timespec="seconds")}
    DATA.mkdir(parents=True, exist_ok=True)
    tmp = DEPLOY_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(dep, indent=2))
    tmp.replace(DEPLOY_FILE)
    return dep, True


def _main(argv):
    cmd = argv[1] if len(argv) > 1 else "status"
    if cmd == "deploy":
        dep, new = deploy(force="--force" in argv)
        print(f"DkgBoard {'kuruldu' if new else 'zaten kurulu'}: {dep['address']} (blok {dep['block']}, {dep['gas_used']} gas)")
    elif cmd == "status":
        if not DEPLOY_FILE.exists():
            sys.exit("DkgBoard kurulmamış: python redactable/besu_dkg.py deploy")
        dep = json.loads(DEPLOY_FILE.read_text())
        BesuBoard(RPC_URL, dep["address"])  # kod ve kurum listesi okunabiliyor mu
        print(json.dumps(dep, indent=2, ensure_ascii=False))
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    try:
        _main(sys.argv)
    except (RuntimeError, requests.RequestException) as e:
        sys.exit(f"HATA: {e}")
