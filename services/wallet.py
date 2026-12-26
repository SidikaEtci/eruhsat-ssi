"""Ruhsat sahibinin dijital kimlik cüzdanı.

Cüzdan bir Ethereum adresidir; gizli anahtar sahibin MetaMask'ında kalır, sunucu görmez.
  Açma:     sunucu tek kullanımlık mesaj üretir (EIP-4361), sahip MetaMask'ta imzalar → 1 saatlik oturum
  Kabul:    belediyenin gönderdiği imzalı ruhsat (VC) sahibin onayıyla cüzdana eklenir
  Gösterme: sahip bu gösterime özel mesajı imzalar → 5 dakikalık, tek kullanımlık kod
  Kontrol:  sahibin imzası + belediyenin imzası + sahiplik + defterdeki son kayıt
Ruhsatın kopyası prototipte sunucudaki cüzdan dosyasında durur (utils/wallet_storage.py)."""
import secrets
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone

from eth_account import Account
from eth_account.messages import encode_defunct
from eth_utils import is_address, is_checksum_address, to_checksum_address

import config
from utils import wallet_storage as storage
from utils.verifiable_credentials import VerifiableCredentialManager, document_type, holder_did

CHALLENGE_TTL = CODE_TTL = 300
SESSION_TTL = 3600
CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # karışan I, O, 0, 1 yok

STATUS_MESSAGES = {
    "SUSPENDED": "Bu ruhsat askıya alındı.",
    "CLOSED": "Bu ruhsat kapandı.",
}


def normalize_address(address: str) -> str:
    """0x… adresini doğrular (karışık harfliyse checksum'ıyla birlikte) ve küçük harfe çevirir."""
    address = (address or "").strip()
    mixed = address[2:] not in (address[2:].lower(), address[2:].upper())
    if not address.lower().startswith("0x") or not is_address(address) or (mixed and not is_checksum_address(address)):
        raise ValueError("Geçerli bir cüzdan adresi gerekli (MetaMask'taki 0x… adresi)")
    return address.lower()


def _signed_by(message: str, signature: str, address: str) -> bool:
    try:
        return Account.recover_message(encode_defunct(text=message), signature=signature).lower() == address
    except Exception:  # bozuk imza biçimi
        return False


class _Expiring:
    """Bellekte, süreli kayıtlar (sorgular, oturumlar, gösterim kodları). Sunucu kapanınca silinir."""

    def __init__(self, ttl: int):
        self.ttl, self._items, self._lock = ttl, {}, threading.Lock()

    def put(self, key: str, value: dict) -> None:
        now = time.monotonic()
        with self._lock:
            self._items = {k: v for k, v in self._items.items() if v[0] > now}
            self._items[key] = (now + self.ttl, value)

    def get(self, key: str) -> dict | None:
        with self._lock:
            until, value = self._items.get(key, (0, None))
            return value if until > time.monotonic() else None

    def pop(self, key: str) -> dict | None:
        with self._lock:
            until, value = self._items.pop(key, (0, None))
            return value if until > time.monotonic() else None


class WalletService:
    def __init__(self):
        self.logins = _Expiring(CHALLENGE_TTL)
        self.sessions = _Expiring(SESSION_TTL)
        self.requests = _Expiring(CHALLENGE_TTL)
        self.codes = _Expiring(CODE_TTL)

    # ── Açma: MetaMask imzasıyla oturum ──────────────────────────────────────
    def login_challenge(self, address: str, domain: str) -> dict:
        """İmzalanacak giriş mesajı (EIP-4361): MetaMask alan adı uyuşmazsa kullanıcıyı uyarır."""
        holder = normalize_address(address)
        if domain not in config.WALLET_DOMAINS:
            raise ValueError(f"Bu adresten cüzdan açılamaz: {domain} (WALLET_DOMAINS ayarına ekleyin)")
        nonce = secrets.token_hex(16)
        now = datetime.now(timezone.utc)
        iso = lambda t: t.isoformat(timespec="seconds").replace("+00:00", "Z")  # noqa: E731
        message = (f"{domain} wants you to sign in with your Ethereum account:\n"
                   f"{to_checksum_address(holder)}\n\n"
                   "E-Ruhsat cuzdanini ac. Bu imza ucretsizdir, para transferi yapmaz.\n\n"
                   f"URI: http://{domain}/wallet\nVersion: 1\nChain ID: 1\nNonce: {nonce}\n"
                   f"Issued At: {iso(now)}\nExpiration Time: {iso(now + timedelta(seconds=CHALLENGE_TTL))}")
        self.logins.put(nonce, {"holder": holder, "message": message})
        return {"nonce": nonce, "message": message}

    def login(self, nonce: str, signature: str) -> dict:
        challenge = self.logins.pop(nonce)
        if not challenge:
            raise PermissionError("Giriş isteğinin süresi doldu, yeniden deneyin")
        holder = challenge["holder"]
        if not _signed_by(challenge["message"], signature, holder):
            raise PermissionError("İmza bu cüzdana ait değil")
        wallet = storage.ensure_wallet(holder)
        for lid, state in wallet.get("owner_rights", {}).items():
            if state == "pending":  # kabul sırasında öznitelik otoritesi kapalıydı
                self._grant_owner(holder, lid)
        token = secrets.token_urlsafe(32)
        self.sessions.put(token, {"holder": holder})
        return {"token": token, "holder_id": holder}

    def session_holder(self, token: str) -> str:
        session = self.sessions.get(token or "")
        if not session:
            raise PermissionError("Cüzdan oturumu yok ya da süresi doldu, MetaMask ile yeniden açın")
        return session["holder"]

    def logout(self, token: str) -> None:
        self.sessions.pop(token)

    # ── Belediye → cüzdan ────────────────────────────────────────────────────
    def offer_credential(self, holder_id: str, credential: dict, update: bool = False) -> str:
        """İmzalı ruhsatı teklif olarak gönderir; sahip kabul edince cüzdana girer."""
        offer_id = str(uuid.uuid4())
        storage.put_offer(normalize_address(holder_id), {
            "offer_id": offer_id,
            "license_id": storage.license_id_of(credential),
            "credential": credential,
            "issuer_name": credential["issuer"]["name"],
            "update": update,
            "offered_at": storage.now_iso(),
        })
        return offer_id

    def forget_license(self, holder_id: str, license_id: str) -> None:
        storage.remove_license(normalize_address(holder_id), license_id)

    # ── Sahibin işlemleri (holder her zaman oturumdan gelir) ─────────────────
    def overview(self, holder: str) -> dict:
        wallet = storage.ensure_wallet(holder)
        rights = wallet.get("owner_rights", {})
        credentials = []
        for c in wallet.get("credentials", []):
            check = self.check_credential(c, holder)
            lid = storage.license_id_of(c)
            credentials.append({**self._view(c), "stored_at": c.get("stored_at"),
                                "valid": check["valid"], "reason": check.get("reason"),
                                "message": check.get("message"), "owner_right": rights.get(lid)})
        offers = [{**self._view(o["credential"]), "offer_id": o["offer_id"],
                   "offered_at": o["offered_at"], "update": o.get("update", False)}
                  for o in wallet.get("pending_offers", [])]
        return {"holder_id": holder, "credentials": credentials, "offers": offers}

    def accept_offer(self, holder: str, offer_id: str) -> dict:
        lid = storage.accept_offer(holder, offer_id)
        if lid is None:
            raise KeyError("Teklif bulunamadı ya da daha önce kabul edildi")
        return {"license_id": lid, "owner_right": self._grant_owner(holder, lid)}

    def _grant_owner(self, holder: str, license_id: str) -> str:
        """Kabul eden sahibe SAHIP_<ruhsatNo> özniteliği (redaction hakkı). Hata kabulü bozmaz."""
        from redactable import backend
        try:
            state = "granted" if backend.grant_owner(license_id, holder) else "unavailable"
        except Exception as exc:
            print(f"   [Wallet] {license_id}: sahip özniteliği verilemedi, sonraki girişte denenecek: {exc}")
            state = "pending"
        storage.set_owner_right(holder, license_id, state)
        return state

    def ensure_owner_right(self, holder: str, license_id: str) -> None:
        """Kabulde verilemeyen öznitelik (AA kapalıydı) redaction'dan önce tamamlanır."""
        rights = storage.ensure_wallet(holder).get("owner_rights", {})
        if rights.get(license_id) not in ("granted", "unavailable"):
            if self._grant_owner(holder, license_id) == "pending":
                raise RuntimeError("Ruhsat sahibinin düzeltme hakkı tanımlanamadı (öznitelik otoritesi çalışıyor mu?)")

    # ── Gösterme ─────────────────────────────────────────────────────────────
    def request_presentation(self, holder: str, license_id: str) -> dict:
        credential = storage.get_credential(holder, license_id)
        if not credential:
            raise KeyError("Bu ruhsat cüzdanınızda yok")
        check = self.check_credential(credential, holder)
        if not check["valid"]:
            raise ValueError(check["message"])
        nonce = secrets.token_hex(16)
        message = ("E-Ruhsat: ruhsatımı görevliye gösteriyorum.\n\n"
                   f"Ruhsat: {license_id}\nBelge özeti: {credential['credentialSubject']['documentHash']}\n"
                   f"Cüzdan: {to_checksum_address(holder)}\nTek kullanımlık sayı: {nonce}\n\n"
                   "Bu imza ücretsizdir, para transferi yapmaz.")
        self.requests.put(nonce, {"holder": holder, "license_id": license_id, "message": message})
        return {"nonce": nonce, "message": message}

    def create_presentation(self, holder: str, nonce: str, signature: str) -> dict:
        request = self.requests.pop(nonce)
        if not request or request["holder"] != holder:
            raise PermissionError("Gösterim isteğinin süresi doldu, yeniden deneyin")
        if not _signed_by(request["message"], signature, holder):
            raise PermissionError("İmza bu cüzdana ait değil")
        code = "".join(secrets.choice(CODE_ALPHABET) for _ in range(10))
        self.codes.put(code, {**request, "signature": signature})
        return {"code": f"{code[:5]}-{code[5:]}", "expires_in": CODE_TTL}

    # ── Kontrol (zabıta) ─────────────────────────────────────────────────────
    def verify_presentation(self, code: str) -> dict:
        presentation = self.codes.pop("".join(ch for ch in code.upper() if ch.isalnum()))
        if not presentation:
            return self._invalid("code_invalid", "Kod yanlış, süresi dolmuş ya da daha önce kullanılmış.")
        holder = presentation["holder"]
        if not _signed_by(presentation["message"], presentation["signature"], holder):
            return self._invalid("holder_signature", "Sahibin imzası geçersiz.")
        credential = storage.get_credential(holder, presentation["license_id"])
        if not credential:
            return self._invalid("not_in_wallet", "Ruhsat sahibinin cüzdanında yok.")
        check = self.check_credential(credential, holder)
        if not check["valid"]:
            return check
        return {"valid": True, "message": "Ruhsat geçerli.", "holder_id": holder,
                "license": self._view(credential)}

    def check_credential(self, credential: dict, holder: str) -> dict:
        """Belediyenin imzası, süre, sahiplik ve defterdeki son kayıt. Deftere ulaşılamazsa geçerli sayılmaz."""
        from redactable import backend

        ok, detail = VerifiableCredentialManager().verify_credential(credential)
        if not ok:
            if detail == "Credential expired":
                return self._invalid("expired", "Ruhsatın süresi doldu.")
            return self._invalid("issuer_signature", "Belediyenin imzası geçersiz.")
        subject = credential["credentialSubject"]
        if subject.get("id") != holder_did(holder):
            return self._invalid("holder_mismatch", "Ruhsat bu cüzdan için verilmemiş.")
        try:
            latest = backend.latest_record(subject["licenseId"])
        except Exception as exc:
            print(f"   [Wallet] Defter okunamadı: {exc}")
            return self._invalid("ledger_unavailable", "Zincirdeki kayda ulaşılamadı, ruhsat kontrol edilemedi.")
        if latest is None:
            return self._invalid("not_on_ledger", "Ruhsatın zincirde kaydı yok.")
        if not subject.get("documentHash") or latest["document_hash"] != subject["documentHash"]:
            return self._invalid("superseded", "Bu ruhsat güncellendi, eski kopya geçersiz.")
        if latest["status"] != "ACTIVE":
            return self._invalid(latest["status"].lower(),
                                 STATUS_MESSAGES.get(latest["status"], f"Ruhsatın durumu: {latest['status']}"))
        return {"valid": True}

    @staticmethod
    def _invalid(reason: str, message: str) -> dict:
        return {"valid": False, "reason": reason, "message": message}

    @staticmethod
    def _view(credential: dict) -> dict:
        s = credential.get("credentialSubject", {})
        return {"document_type": document_type(credential),
                "license_id": s.get("licenseId"), "license_type": s.get("licenseType"),
                "business_name": s.get("businessName"), "address": s.get("address"),
                "city": s.get("city"), "region": s.get("region"),
                "valid_from": s.get("validFrom"), "valid_until": s.get("validUntil"),
                "authority": credential.get("issuer", {}).get("name")}
