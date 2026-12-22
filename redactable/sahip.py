"""Ruhsat sahibinin düzeltme talebi: MetaMask ile imzalanan mesaj ve doğrulaması.

Sahibin TPCH anahtarı prototipte sunucuda durur. Bu yüzden kurumlar, uid'si cüzdan adresi olan bir
redaction'ı yalnızca o cüzdanın imzaladığı taleple onaylar: sunucu Ali'nin adına kendi başına talep açamaz.
Talep: {"license_id", "document_hash", "corrections", "note", "nonce", "signature"}
document_hash düzeltilecek belgenin özetidir; düzeltmeden sonra değiştiği için talep ikinci kez kullanılamaz."""
import re

ADDRESS_RE = re.compile(r"0x[0-9a-f]{40}")
FIELDS = {"address": "Adres", "business_name": "İşletme adı", "owner_name": "İşletme sahibi", "region": "İlçe"}
MAX_VALUE, MAX_NOTE = 200, 500


def is_owner(uid: str) -> bool:
    return bool(ADDRESS_RE.fullmatch(uid or ""))


def reason(corrections: dict) -> str:
    """Kurumlara giden ve herkesin gördüğü gerekçe: yalnızca alan adları, kişisel veri yok."""
    return "Ruhsat sahibinin düzeltme talebi: " + ", ".join(FIELDS[k] for k in FIELDS if k in corrections)


def _line(value, limit: int) -> str:
    # Satır sonu ve görünmez karakterler mesajda sahte satır oluşturabilir
    if not isinstance(value, str) or not value.isprintable() or len(value) > limit:
        raise ValueError(f"Metin tek satır ve en fazla {limit} karakter olmalı")
    return value


def message(req: dict, uid: str) -> str:
    """MetaMask'ta görünen metin; aynı talep her yerde bayt bayt aynı mesajı verir."""
    from eth_utils import to_checksum_address
    fixes = req["corrections"]
    if not fixes or set(fixes) - set(FIELDS):
        raise ValueError("Düzeltilecek en az bir bilgi yazın")
    lines = [f"Doğru {FIELDS[k]}: {_line(fixes[k], MAX_VALUE)}" for k in FIELDS if k in fixes]
    if req.get("note"):
        lines.append(f"Açıklama: {_line(req['note'], MAX_NOTE)}")
    return "\n".join(["E-Ruhsat: ruhsatımdaki yanlış bilginin düzeltilmesini istiyorum.", "",
                      f"Ruhsat: {_line(req['license_id'], MAX_VALUE)}", *lines,
                      f"Yanlış belgenin özeti: {_line(req['document_hash'], MAX_VALUE)}",
                      f"Cüzdan: {to_checksum_address(uid)}", f"Tek kullanımlık sayı: {_line(req['nonce'], 64)}", "",
                      "Bu imza ücretsizdir, para transferi yapmaz."])


def verify(req: dict | None, uid: str) -> bool:
    """Talebi uid adresli cüzdan mı imzaladı?"""
    from eth_account import Account
    from eth_account.messages import encode_defunct
    try:
        text = message(req, uid)
        return Account.recover_message(encode_defunct(text=text), signature=req["signature"]).lower() == uid
    except Exception:  # eksik alan ya da bozuk imza biçimi
        return False
