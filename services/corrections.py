"""Ruhsat sahibinin düzeltme talepleri: sahip ister, belediye doğru belgeyi imzalar, 3/5 kurum onaylar.

  İsteme:  sahip cüzdanında doğru bilgiyi yazar ve MetaMask ile imzalar (redactable/sahip.py)
  Onay:    belediye yeni PDF'i yükler; redaction sahibin kimliğiyle (uid = cüzdan adresi) yapılır.
           Belediye sahibin yazdığı bilgileri değiştiremez, uygun değilse talebi reddeder.
Her ruhsatın son talebi sahibin cüzdan dosyasında durur; unutulma hakkında ruhsatla birlikte silinir."""
import secrets
import uuid

from redactable import sahip
from services.wallet import CHALLENGE_TTL, WalletService, _Expiring
from utils import wallet_storage as storage


class CorrectionService:
    def __init__(self, issuer, wallets: WalletService):
        self.issuer, self.wallets = issuer, wallets
        self.challenges = _Expiring(CHALLENGE_TTL)

    # ── Sahip (holder her zaman cüzdan oturumundan gelir) ────────────────────
    def prepare(self, holder: str, license_id: str, fields: dict, note: str = "") -> dict:
        """İsteme 1/2: MetaMask'ta imzalanacak mesaj. Yalnızca gerçekten değişen alanlar talebe girer."""
        credential = storage.get_credential(holder, license_id)
        info = self.issuer.get_license(license_id)
        if not credential or not info or info.get("holder_id") != holder:
            raise KeyError("Bu ruhsat cüzdanınızda yok")
        check = self.wallets.check_credential(credential, holder)
        if not check["valid"]:
            raise ValueError(check["message"])
        clean = {k: " ".join(v.split()) for k, v in fields.items()}
        corrections = {k: v for k, v in clean.items() if v and v != (info.get(k) or "")}
        request = {"license_id": license_id, "document_hash": credential["credentialSubject"]["documentHash"],
                   "corrections": corrections, "note": " ".join(note.split()), "nonce": secrets.token_hex(16)}
        message = sahip.message(request, holder)
        self.issuer.check_corrections(info, corrections)
        self.challenges.put(request["nonce"], {"holder": holder, "request": request})
        return {"nonce": request["nonce"], "message": message}

    def submit(self, holder: str, nonce: str, signature: str) -> dict:
        """İsteme 2/2: imza doğruysa talep belediyeye düşer; bekleyen eski talebin yerine geçer."""
        challenge = self.challenges.pop(nonce)
        if not challenge or challenge["holder"] != holder:
            raise PermissionError("Düzeltme isteğinin süresi doldu, yeniden deneyin")
        request = {**challenge["request"], "signature": signature}
        if not sahip.verify(request, holder):
            raise PermissionError("İmza bu cüzdana ait değil")
        with self.issuer.lock:  # belediye tam bu anda eski talebi işliyor olabilir
            info = self.issuer.get_license(request["license_id"]) or {}
            if info.get("document_hash") != request["document_hash"]:
                raise ValueError("Ruhsat bu arada güncellendi, cüzdanınızı yenileyin")
            storage.set_request(holder, {**request, "request_id": str(uuid.uuid4()), "status": "pending",
                                         "created_at": storage.now_iso()})
        return {"license_id": request["license_id"], "status": "pending"}

    def decorate(self, holder: str, overview: dict) -> dict:
        """Cüzdan görünümüne form için sahibin adını ve son talebin durumunu ekler."""
        requests = (storage.get_wallet(holder) or {}).get("correction_requests", {})
        for c in overview["credentials"]:
            info = self.issuer.get_license(c["license_id"]) or {}
            c["owner_name"] = info.get("owner_name") if info.get("holder_id") == holder else None
            r = requests.get(c["license_id"])
            c["correction"] = r and {k: r.get(k) for k in ("status", "corrections", "note", "answer", "created_at")}
        return overview

    # ── Belediye ─────────────────────────────────────────────────────────────
    def pending(self) -> list:
        """Bekleyen talepler, ruhsattaki şimdiki bilgilerle yan yana."""
        out = []
        for holder, r in storage.all_requests():
            info = self.issuer.get_license(r["license_id"]) or {}
            if r["status"] != "pending":
                continue
            out.append({"request_id": r["request_id"], "license_id": r["license_id"], "holder_id": holder,
                        "business_name": info.get("business_name"), "note": r["note"], "created_at": r["created_at"],
                        "changes": [{"field": sahip.FIELDS[k], "old": info.get(k), "new": v}
                                    for k, v in r["corrections"].items()]})
        return sorted(out, key=lambda x: x["created_at"])

    def _find(self, request_id: str) -> tuple[str, dict]:
        for holder, r in storage.all_requests():
            if r["request_id"] == request_id and r["status"] == "pending":
                return holder, r
        raise KeyError("Talep bulunamadı: sonuçlanmış ya da sahibi yenisini göndermiş olabilir")

    def approve(self, request_id: str, pdf_path: str, authority_ids) -> dict:
        """Belediye yeni belgeyi imzalar, redaction sahibin adına 3/5 kurum onayıyla yapılır.
        Kurumlar onaylamazsa talep beklemede kalır."""
        with self.issuer.lock:
            holder, r = self._find(request_id)
            if not sahip.verify(r, holder):
                raise ValueError("Talepteki sahip imzası geçersiz")
            if (self.issuer.get_license(r["license_id"]) or {}).get("document_hash") != r["document_hash"]:
                raise ValueError("Ruhsat talepten sonra güncellenmiş, sahibinin yeniden istemesi gerekir")
            self.wallets.ensure_owner_right(holder, r["license_id"])
            out = self.issuer.redact_document(r["license_id"], pdf_path, sahip.reason(r["corrections"]),
                                              authority_ids, uid=holder, corrections=r["corrections"],
                                              owner_request=r)
        return {**out, "license_id": r["license_id"]}

    def reject(self, request_id: str, answer: str) -> dict:
        answer = answer.strip()
        if not answer:
            raise ValueError("Ruhsat sahibine nedenini yazın")
        with self.issuer.lock:
            holder, r = self._find(request_id)
            storage.set_request(holder, {**r, "status": "rejected", "answer": answer[:sahip.MAX_NOTE]})
        return {"license_id": r["license_id"], "status": "rejected"}
