"""
Issuer service — Konya Büyükşehir Belediyesi için dijital ruhsat ihracı.
"""
import hashlib
import json
import re
import threading
from datetime import datetime
from pathlib import Path

import config
from contracts.license_contract import LicenseContract
from redactable import backend
from services.wallet import WalletService, normalize_address
from utils import wallet_storage as storage
from utils.blockchain_logger import BlockchainLogger
from utils.crypto import CryptoManager
from utils.ipfs_manager import IPFSManager
from utils.verifiable_credentials import VerifiableCredentialManager

# Büyük harf, rakam ve tire: dosya adlarında ve SAHIP_<ruhsatNo> özniteliğinde çakışma olmasın
LICENSE_ID_RE = re.compile(r"[A-Z0-9]+(-[A-Z0-9]+)*")
CORRECTABLE_FIELDS = ("license_type", "owner_name", "business_name", "address", "region", "issue_date", "expiry_date")
STATUSES = ("ACTIVE", "SUSPENDED", "CLOSED")


class LicenseIssuer:
    """Ruhsat ihracı: akıllı sözleşme kuralları, şifreli IPFS, VC, redakte edilebilir zincir."""

    def __init__(self, wallets: WalletService | None = None):
        self.ipfs = IPFSManager()
        self.wallets = wallets or WalletService()
        self.lock = threading.RLock()  # JSON dosyalarını aynı anda iki işlem yazmasın
        print(f"   License Issuer initialized ({config.CITY_NAME})")

    # ------------------------------------------------------------------ #
    # ISSUE
    # ------------------------------------------------------------------ #
    def issue_license(self, license_data: dict, pdf_path: str | None = None) -> dict:
        """Ruhsatı verir ve imzalı kopyasını sahibinin cüzdanına gönderir.
        Belge yüklenemez ya da zincir kaydı yazılamazsa ruhsat verilmez, cüzdana da bir şey gitmez."""
        license_id = str(license_data.get("license_id") or "").strip()
        if not LICENSE_ID_RE.fullmatch(license_id):
            raise ValueError(f"License No must look like {config.LICENSE_ID_EXAMPLE} (A-Z, 0-9 and '-')")
        if not pdf_path or not Path(pdf_path).exists():
            raise ValueError("PDF document is required")
        license_data = {
            **license_data,
            "license_id": license_id,
            "holder_id": normalize_address(license_data.get("holder_id")),
            "city_name": config.CITY_NAME,
            "authority": config.ISSUER_NAME,
        }

        with self.lock:
            print(f"\n--- ISSUING LICENSE: {license_id} ---")
            contract = LicenseContract()
            self._check_rules(contract, license_data)

            # 1. IPFS (şifreli) + redakte edilebilir zincir (CID + belge özeti)
            res = self.ipfs.upload_encrypted_document(pdf_path, license_id)
            ipfs_hash, document_hash = res["ipfs_hash"], res["document_hash"]
            license_data["document_hash"] = document_hash
            try:
                chain = backend.get_chain()
                if chain.find(license_id) is not None:
                    raise ValueError(f"License {license_id} is already registered on the ledger")
                b = backend.add_record(chain, license_id, ipfs_hash, document_hash)
            except Exception:
                if not self._cid_in_use(ipfs_hash):
                    self.ipfs.unpin_and_gc(ipfs_hash)
                raise
            print(f"   Redactable chain [{chain.backend}]: kayıt {b['block_number']} ({b['hash'][:18]}...)")

            # 2. Akıllı sözleşme durumu ve belediyenin imzaladığı ruhsat (VC)
            contract_result = contract.issue_license(license_data, config.ISSUER_DID)
            if not contract_result.get("success"):
                raise Exception(f"Smart Contract: {contract_result.get('message')}")
            credential = VerifiableCredentialManager().create_credential(license_data)
            self._log("ISSUE_LICENSE", license_id, credential, ipfs_hash=ipfs_hash)

            # 3. Veritabanı, ardından cüzdana teklif
            now = datetime.now().isoformat()
            self._save_record({
                **license_data,
                "status": "ACTIVE",
                "ipfs_hash": ipfs_hash,
                "document_hashes": [document_hash],
                "verifiable_credential": credential,
                "issued_at": now,
                "created_at": now,
            })
            self.wallets.offer_credential(license_data["holder_id"], credential)

        return {
            "license_id": license_id,
            "city_name": config.CITY_NAME,
            "ipfs_hash": ipfs_hash,
            "document_hash": document_hash,
            "holder_id": license_data["holder_id"],
            "issued_at": now,
        }

    # ------------------------------------------------------------------ #
    # HOOKS / HELPERS
    # ------------------------------------------------------------------ #
    @staticmethod
    def _check_rules(contract: LicenseContract, license_data: dict, check_duplicate: bool = True):
        failure = contract._validate_issue_rules(license_data, config.ISSUER_DID, check_duplicate)
        if failure:
            raise ValueError(f"Smart Contract: {failure['message']}")

    @staticmethod
    def _log(action: str, license_id: str, credential: dict | None = None, **extra):
        """Silinemeyen günlüğe yalnızca ruhsat numarası ve VC özeti yazılır, kişisel veri yazılmaz."""
        if credential:
            canonical = json.dumps(credential, sort_keys=True, ensure_ascii=False)
            extra["credential_hash"] = hashlib.sha256(canonical.encode()).hexdigest()
        BlockchainLogger().add_block({"action": action, "license_id": license_id, **extra})

    # ------------------------------------------------------------------ #
    # REDACT
    # ------------------------------------------------------------------ #
    def redact_document(
        self,
        license_id: str,
        new_pdf_path: str,
        reason: str,
        authority_ids=(1, 2, 3, 4, 5),
        uid: str | None = None,
        reason_type: str = "YANLIS_KAYIT",
        corrections: dict | None = None,
        owner_request: dict | None = None,
    ) -> dict:
        """Yeni belgeyi IPFS'e yükler, 3/5 yetkili onayıyla zincir kaydını günceller,
        eski CID'i siler. Blok hash'i değişmez.
        TPCH defterinde uid (işlemi yapan kullanıcı) kaydın politikasını da sağlamalıdır;
        sağlamıyorsa kurumlara gidilmeden PolicyDenied fırlatılır. Yeni belgenin özetini gerekçe
        türüne uygun kurum imzalar (YANLIS_KAYIT: belediye, UNUTULMA: KVK). Prototipte bu servis
        belgeyi yükleyen kurumun yerine geçer ve imzayı redactable/kaynak.py atar.
        corrections: ruhsatta düzeltilen alanlar (CORRECTABLE_FIELDS). Yanlış kayıtta sahibin cüzdanına
        yeniden imzalanmış ruhsat gider; unutulma hakkında cüzdandaki kopya ve kişisel alanlar silinir.
        owner_request: uid ruhsat sahibinin cüzdanıysa MetaMask ile imzaladığı talep (redactable/sahip.py);
        kurumlar bu imza olmadan sahip adına redaction'ı onaylamaz."""
        with self.lock:
            return self._redact_document(license_id, new_pdf_path, reason, authority_ids, uid, reason_type,
                                         corrections or {}, owner_request)

    def check_corrections(self, info: dict, corrections: dict):
        """Düzeltilmiş haliyle ruhsat, ihraç kurallarına hâlâ uyuyor mu?"""
        self._check_rules(LicenseContract(), {**info, **corrections}, check_duplicate=False)

    def _redact_document(self, license_id, new_pdf_path, reason, authority_ids, uid, reason_type, corrections,
                         owner_request):
        info = self.get_license(license_id)
        if not info:
            raise KeyError(f"Ruhsat bulunamadı: {license_id}")
        if info.get("forgotten"):
            raise ValueError("Bu ruhsatın kişisel verileri unutulma hakkıyla silinmiş, artık düzeltilemez")
        forget = reason_type == "UNUTULMA"
        unknown = set(corrections) - set(CORRECTABLE_FIELDS)
        if unknown:
            raise ValueError(f"Düzeltilemeyen alanlar: {', '.join(sorted(unknown))}")
        if forget and corrections:
            raise ValueError("Unutulma hakkında alan düzeltilmez, kişisel alanlar silinir")
        contract = LicenseContract()
        if corrections:
            self.check_corrections(info, corrections)
        used = info.get("document_hashes") or [info.get("document_hash")]
        if CryptoManager.calculate_hash(new_pdf_path) in used:
            # Aynı belge özetine dönülürse cüzdandaki eski kopya yeniden geçerli görünürdü
            raise ValueError("Bu belge bu ruhsat için daha önce kullanılmış, düzeltilmiş yeni belgeyi yükleyin")

        res = self.ipfs.upload_encrypted_document(new_pdf_path, license_id)
        new_cid, new_doc_hash = res["ipfs_hash"], res["document_hash"]

        try:
            chain = backend.get_chain()
            if backend.is_tpch(chain):
                if not uid:
                    raise ValueError("TPCH defterinde düzeltmeyi yapan kullanıcı (uid) gerekli")
                source = chain.sign_source(license_id, new_cid, new_doc_hash, reason_type)
                out = chain.redact_license_record(
                    license_id, new_cid, new_doc_hash, reason, backend.wallet(uid), authority_ids,
                    reason_type=reason_type, source=source, owner_request=owner_request,
                )
            else:
                out = chain.redact_license_record(
                    license_id, new_cid, new_doc_hash, reason, authority_ids
                )
            out["backend"] = chain.backend
        except Exception:
            self.ipfs.unpin_and_gc(new_cid)   # onay yoksa yeni yüklemeyi geri al
            raise

        # Zincir dışı kopyaları ve cüzdanı güncelle
        holder = info.get("holder_id")
        info.update({
            **corrections,
            "ipfs_hash": new_cid,
            "document_hash": new_doc_hash,
            "document_hashes": [*used, new_doc_hash],
            "redacted_at": datetime.now().isoformat(),
        })
        out["wallet"] = "none"  # cüzdansız eski kayıt
        if forget:
            if holder:
                self.wallets.forget_license(holder, license_id)
                out["wallet"] = "removed"
            for key in (*LicenseContract.PERSONAL_FIELDS, "verifiable_credential"):
                info.pop(key, None)
            info["forgotten"] = True
        elif holder:
            info["verifiable_credential"] = VerifiableCredentialManager().create_credential(info)
        contract.update_license(license_id, corrections, forget=forget)
        (config.DOCUMENTS_DIR / f"{license_id}.pdf").unlink(missing_ok=True)  # eski sürümün bıraktığı açık kopya
        self._save_record(info)
        self._log("FORGET_LICENSE" if forget else "REDACT_LICENSE", license_id, info.get("verifiable_credential"))
        if holder and not forget:
            self.wallets.offer_credential(holder, info["verifiable_credential"], update=True)
            storage.close_request(holder, license_id, "done" if owner_request else "superseded")
            out["wallet"] = "sent"

        # Eski belgeyi IPFS'ten kaldır (başka kayıt kullanmıyorsa)
        old_cid = out["old_cid"]
        out["old_cid_removed"] = False
        if old_cid and old_cid != new_cid and not self._cid_in_use(old_cid):
            out["old_cid_removed"] = self.ipfs.unpin_and_gc(old_cid)
        return out

    # ------------------------------------------------------------------ #
    # DURUM (redaction değildir: zincire yeni kayıt eklenir)
    # ------------------------------------------------------------------ #
    def set_status(self, license_id: str, status: str) -> dict:
        """Askıya alma, yeniden açma ve kapanış. Belge aynı kalır, cüzdandaki kopya yeni durumu gösterir."""
        if status not in STATUSES:
            raise ValueError(f"Durum {', '.join(STATUSES)} olmalı (gelen: {status})")
        with self.lock:
            info = self.get_license(license_id)
            chain = backend.get_chain()
            latest = backend.latest_record(license_id, chain)
            if not info or latest is None:
                raise KeyError(f"Ruhsat ya da zincir kaydı bulunamadı: {license_id}")
            if latest["status"] == "CLOSED":
                raise ValueError("Kapanan ruhsatın durumu değiştirilemez")
            if latest["status"] == status:
                raise ValueError(f"Ruhsat zaten bu durumda: {status}")
            b = backend.add_record(chain, license_id, latest["ipfs_cid"], latest["document_hash"], status=status)
            info["status"] = status
            self._save_record(info)
            LicenseContract().update_license(license_id, {"status": status})
            self._log("STATUS_CHANGE", license_id, status=status)
        return {"license_id": license_id, "status": status, "previous": latest["status"],
                "block_number": b["block_number"]}

    def _cid_in_use(self, cid: str) -> bool:
        return any(lic.get("ipfs_hash") == cid for lic in self.list_licenses())

    def _save_record(self, data: dict):
        db = self.list_licenses()
        for i, item in enumerate(db):
            if str(item.get("license_id")) == str(data.get("license_id")):
                db[i] = data
                break
        else:
            db.append(data)
        with open(config.CREDENTIALS_FILE, "w", encoding="utf-8") as f:
            json.dump(db, f, indent=4, ensure_ascii=False)

    # ------------------------------------------------------------------ #
    # QUERY
    # ------------------------------------------------------------------ #
    def get_license(self, license_id: str) -> dict | None:
        for item in self.list_licenses():
            if str(item.get("license_id", "")).strip() == str(license_id).strip():
                return item
        return None

    # api.py ve main.py bu adı çağırıyor
    def get_license_info(self, license_id: str) -> dict | None:
        return self.get_license(license_id)

    def list_licenses(self) -> list:
        if not config.CREDENTIALS_FILE.exists():
            return []
        try:
            with open(config.CREDENTIALS_FILE, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as exc:
            print(f"   Database error: {exc}")
            return []

    def contract_stats(self) -> dict:
        licenses = self.list_licenses()
        return {
            "total_issued": len(licenses),
            "latest_issue": licenses[-1].get("issued_at") if licenses else None,
        }
