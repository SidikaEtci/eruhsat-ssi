"""
Konya Büyükşehir Belediyesi e-ruhsat platformu yapılandırması (tek şehir).
"""
import os
from pathlib import Path

# Proje yolları
BASE_DIR = Path(__file__).parent
DATA_DIR = BASE_DIR / "data"
KEYS_DIR = DATA_DIR / "keys"
DOCUMENTS_DIR = DATA_DIR / "documents"
CREDENTIALS_FILE = DATA_DIR / "credentials.json"
for _d in (DATA_DIR, KEYS_DIR, DOCUMENTS_DIR):
    _d.mkdir(parents=True, exist_ok=True)

# Belediye (ihraççı)
CITY_NAME = "Konya"
ISSUER_NAME = "Konya Metropolitan Municipality"
# DID öneki: ihraççı ve kimlik alanları buradan türetilir
DID_PREFIX = "did:web:konya.bel.tr"
ISSUER_DID = DID_PREFIX
# Eski kayıtlardaki ihraççı DID'i (iptal yetkisi için aynı kurum sayılır)
LEGACY_ISSUER_DIDS = ("did:indy:tr:konya:municipality",)
# Ed25519 VC imza anahtarının tohumu — değişirse eski VC'ler doğrulanamaz
# Belediyenin ruhsat imzalama anahtarı koda yazılmaz: ilk kullanımda üretilir (utils/crypto.py)
ISSUER_KEY_FILE = KEYS_DIR / "issuer_ed25519.pem"
CREDENTIAL_CONTEXT = "https://konya.bel.tr/credentials/v1"
LICENSE_PREFIX = "KON"
LICENSE_ID_EXAMPLE = f"2026-{LICENSE_PREFIX}-001"
# Merkez ilçeler
DISTRICTS = ["Selçuklu", "Meram", "Karatay"]

APP_NAME = f"{CITY_NAME} E-License Platform"

# IPFS
IPFS_HOST = os.environ.get("IPFS_HOST", "127.0.0.1")
IPFS_PORT = int(os.environ.get("IPFS_PORT", "5001"))

# Cüzdan: MetaMask giriş mesajında yalnızca bu adresler yer alabilir (sahte site imza toplayamasın)
WALLET_DOMAINS = [d.strip() for d in os.environ.get(
    "WALLET_DOMAINS", "localhost:8000,127.0.0.1:8000").split(",") if d.strip()]

# Güvenlik
ENCRYPTION_SECRET = os.environ.get(
    "ENCRYPTION_SECRET", "turkey_elicense_encryption_secret"
)
AES_KEY_SIZE = 32


def settings_payload() -> dict:
    """Arayüz için marka ve ilçe bilgisi."""
    return {
        "app_name": APP_NAME,
        "city_name": CITY_NAME,
        "issuer_name": ISSUER_NAME,
        "license_prefix": LICENSE_PREFIX,
        "license_id_example": LICENSE_ID_EXAMPLE,
        "districts": DISTRICTS,
    }
