"""
Issuer service — Konya Büyükşehir Belediyesi için dijital ruhsat ihracı.
"""
import json
from datetime import datetime
from pathlib import Path

import config
from contracts.license_contract import LicenseContract
from utils.blockchain_logger import BlockchainLogger
from utils.ipfs_manager import IPFSManager
from utils.verifiable_credentials import VerifiableCredentialManager


class LicenseIssuer:
    """Ruhsat ihracı: akıllı sözleşme kuralları, şifreli IPFS, VC, redakte edilebilir zincir."""

    def __init__(self):
        self.ipfs = IPFSManager()
        print(f"   License Issuer initialized ({config.CITY_NAME})")

    # ------------------------------------------------------------------ #
    # ISSUE
    # ------------------------------------------------------------------ #
    def issue_license(self, license_data: dict, pdf_path: str | None = None) -> dict:
        license_id = license_data.get("license_id", f"LIC-{int(datetime.now().timestamp())}")
        license_data["license_id"] = license_id
        license_data["city_name"] = config.CITY_NAME
        license_data["authority"] = config.ISSUER_NAME

        print(f"\n--- ISSUING LICENSE: {license_id} ---")

        # 1. Akıllı sözleşme kuralları (tekrar, tarih, TCKN, ihraççı yetkisi)
        contract_result = LicenseContract().issue_license(license_data, config.ISSUER_DID)
        if not contract_result.get("success"):
            raise Exception(f"Smart Contract: {contract_result.get('message')}")

        # 2. IPFS (şifreli)
        ipfs_hash, document_hash = "", ""
        if pdf_path and Path(pdf_path).exists():
            try:
                res = self.ipfs.upload_encrypted_document(pdf_path, license_id)
                ipfs_hash = res["ipfs_hash"]
                document_hash = res["document_hash"]
            except Exception as exc:
                print(f"   IPFS Upload failed: {exc}")

        # 3. W3C Verifiable Credential (Ed25519)
        credential = VerifiableCredentialManager().create_credential(license_data)

        # 4. Blokzincir kaydı
        try:
            BlockchainLogger().add_block({
                "action": "ISSUE_LICENSE",
                "credential": credential,
                "ipfs_hash": ipfs_hash,
            })
        except Exception as exc:
            print(f"   Blockchain log failed: {exc}")

        # 5. Redakte edilebilir zincir (CID + belge özeti)
        self._add_redactable_record(license_id, ipfs_hash, document_hash)

        # 6. Cüzdana teklif (holder_id verildiyse)
        holder_id = (license_data.get("holder_id") or "").strip()
        if holder_id:
            try:
                from services.wallet import WalletService
                WalletService().offer_credential(holder_id, credential)
            except Exception as exc:
                print(f"   Wallet offer failed: {exc}")

        # 7. Veritabanına kaydet
        now = datetime.now().isoformat()
        record = {
            **{k: v for k, v in license_data.items() if k != "holder_id"},
            "ipfs_hash": ipfs_hash,
            "document_hash": document_hash,
            "verifiable_credential": credential,
            "issued_at": now,
            "created_at": now,
        }
        self._save_record(record)

        return {
            "license_id": license_id,
            "city_name": config.CITY_NAME,
            "ipfs_hash": ipfs_hash,
            "document_hash": document_hash,
            "holder_id": holder_id,
            "issued_at": now,
            "license_data": license_data,
        }

    # ------------------------------------------------------------------ #
    # HOOKS / HELPERS
    # ------------------------------------------------------------------ #
    def _add_redactable_record(self, license_id: str, ipfs_hash: str, document_hash: str):
        """Redakte edilebilir zincire CID + belge özeti yazar (hata ihracı durdurmaz).
        TPCH defterinde kayıt, ihraç eden personelin cüzdanıyla imzalanır ve politika ile şifrelenir."""
        try:
            from redactable import backend
            chain = backend.get_chain()
            if backend.is_tpch(chain):
                b = chain.add_license_record(license_id, ipfs_hash, document_hash,
                                             backend.wallet(backend.TPCH_ISSUER_UID))
            else:
                b = chain.add_license_record(license_id, ipfs_hash, document_hash)
            print(f"   Redactable chain [{chain.backend}]: kayıt {b['block_number']} ({b['hash'][:18]}...)")
            return b
        except Exception as exc:
            print(f"   Redactable chain kaydı başarısız: {exc}")
            return None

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
    ) -> dict:
        """Yeni belgeyi IPFS'e yükler, 3/5 yetkili onayıyla zincir kaydını günceller,
        eski CID'i siler. Blok hash'i değişmez.
        TPCH defterinde uid (işlemi yapan kullanıcı) kaydın politikasını da sağlamalıdır;
        sağlamıyorsa kurumlara gidilmeden PolicyDenied fırlatılır. Yeni belgenin özetini gerekçe
        türüne uygun kurum imzalar (YANLIS_KAYIT: belediye, UNUTULMA: KVK). Prototipte bu servis
        belgeyi yükleyen kurumun yerine geçer ve imzayı redactable/kaynak.py atar."""
        from redactable import backend

        info = self.get_license(license_id)
        if not info:
            raise KeyError(f"Ruhsat bulunamadı: {license_id}")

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
                    reason_type=reason_type, source=source,
                )
            else:
                out = chain.redact_license_record(
                    license_id, new_cid, new_doc_hash, reason, authority_ids
                )
            out["backend"] = chain.backend
        except Exception:
            self.ipfs.unpin_and_gc(new_cid)   # onay yoksa yeni yüklemeyi geri al
            raise

        # Veritabanını güncelle
        info.update({
            "ipfs_hash": new_cid,
            "document_hash": new_doc_hash,
            "redacted_at": datetime.now().isoformat(),
        })
        self._save_record(info)

        # Eski belgeyi IPFS'ten kaldır (başka kayıt kullanmıyorsa)
        old_cid = out["old_cid"]
        out["old_cid_removed"] = False
        if old_cid and old_cid != new_cid and not self._cid_in_use(old_cid):
            out["old_cid_removed"] = self.ipfs.unpin_and_gc(old_cid)
        return out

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
