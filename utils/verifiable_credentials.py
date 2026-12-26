"""
W3C Verifiable Credentials for Turkish municipal e-licenses.
"""
import hashlib
import json
import uuid
from datetime import datetime, timezone
from typing import Dict, List, Tuple

import config
from utils.crypto import CryptoManager


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def holder_did(address: str) -> str:
    """Sahibin DID'i cüzdan adresinden türetilir (did:pkh). TCKN'den türetilmez: 11 haneli numara özetinden bulunabilir."""
    return f"did:pkh:eip155:1:{address.lower()}"


# Belgenin türü ruhsatın imzalı "type" alanından okunur: sonradan değiştirilirse belediye imzası bozulur
DOCUMENT_TYPES = {"LicenseCredential": "İş Yeri Ruhsatı"}


def document_type(credential: dict) -> str | None:
    return next((DOCUMENT_TYPES[t] for t in credential.get("type", []) if t in DOCUMENT_TYPES), None)


class VerifiableCredentialManager:
    """Creates and verifies W3C Verifiable Credentials for the municipality."""

    def __init__(self):
        self.private_key, self.public_key = CryptoManager.issuer_keypair()
        self.issuer_did = config.ISSUER_DID

    def create_credential(self, license_data: dict) -> dict:
        credential_subject = {
            "id": holder_did(license_data["holder_id"]),
            "licenseId": license_data["license_id"],
            "licenseType": license_data["license_type"],
            "businessName": license_data.get("business_name"),
            "city": config.CITY_NAME,
            "region": license_data["region"],
            "address": license_data.get("address"),
            "validFrom": license_data["issue_date"],
            "validUntil": license_data["expiry_date"],
            # Zincirdeki son kaydın belge özetiyle karşılaştırılır: belge düzeltilirse bu kopya geçersiz olur
            "documentHash": license_data["document_hash"],
        }

        credential = {
            "id": f"urn:uuid:{uuid.uuid4()}",
            "@context": [
                "https://www.w3.org/2018/credentials/v1",
                config.CREDENTIAL_CONTEXT,
            ],
            "type": ["VerifiableCredential", "LicenseCredential"],
            "issuer": {
                "id": self.issuer_did,
                "name": config.ISSUER_NAME,
            },
            "issuanceDate": _now(),
            "expirationDate": f"{license_data['expiry_date'][:10]}T23:59:59+03:00",
            "credentialSubject": credential_subject,
        }
        credential["proof"] = self._create_proof(credential)
        return credential

    def _create_proof(self, credential: dict) -> dict:
        canonical = json.dumps(credential, sort_keys=True, ensure_ascii=False)
        signature = CryptoManager.sign_data(canonical, self.private_key)
        return {
            "type": "Ed25519Signature2020",
            "created": datetime.now().isoformat() + "Z",
            "verificationMethod": f"{self.issuer_did}#keys-1",
            "proofPurpose": "assertionMethod",
            "proofValue": signature,
        }

    def verify_credential(self, credential: dict) -> Tuple[bool, str]:
        try:
            proof = credential.get("proof")
            if not proof:
                return False, "No proof found"

            # stored_at cüzdana kabulde eklenir, imzalı içeriğe dahil değil
            credential_copy = {k: v for k, v in credential.items() if k not in ("proof", "stored_at")}
            canonical = json.dumps(credential_copy, sort_keys=True, ensure_ascii=False)

            if not CryptoManager.verify_signature(
                canonical, proof["proofValue"], self.public_key
            ):
                return False, "Invalid signature"

            expiration = credential.get("expirationDate")
            if expiration:
                exp_date = datetime.fromisoformat(expiration.replace("Z", "+00:00"))
                if datetime.now(timezone.utc) > exp_date:
                    return False, "Credential expired"

            return True, "Credential valid"
        except Exception as exc:
            return False, f"Verification error: {exc}"

    def create_presentation(
        self, credential: dict, disclosed_attributes: List[str]
    ) -> dict:
        full_subject = credential["credentialSubject"]
        disclosed_subject = {
            key: value
            for key, value in full_subject.items()
            if key in disclosed_attributes or key == "id"
        }

        presentation = {
            "@context": ["https://www.w3.org/2018/credentials/v1"],
            "type": ["VerifiablePresentation"],
            "verifiableCredential": [{**credential, "credentialSubject": disclosed_subject}],
            "holder": full_subject["id"],
        }
        presentation["proof"] = self._create_presentation_proof(presentation)
        return presentation

    def _create_presentation_proof(self, presentation: dict) -> dict:
        canonical = json.dumps(presentation, sort_keys=True, ensure_ascii=False)
        signature = CryptoManager.sign_data(canonical, self.private_key)
        return {
            "type": "Ed25519Signature2020",
            "created": datetime.now().isoformat() + "Z",
            "verificationMethod": f"{self.issuer_did}#keys-1",
            "proofPurpose": "authentication",
            "challenge": hashlib.sha256(str(datetime.now()).encode()).hexdigest(),
            "proofValue": signature,
        }
