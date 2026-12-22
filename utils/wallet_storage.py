"""Cüzdan dosyaları: data/wallets/<adres>.json (kabul edilen ruhsatlar ve bekleyen teklifler)."""
import json
import threading
from datetime import datetime, timezone
from pathlib import Path

import config

WALLETS_DIR = config.DATA_DIR / "wallets"
WALLETS_DIR.mkdir(parents=True, exist_ok=True)
LOCK = threading.RLock()  # oku-değiştir-yaz işlemleri aynı anda çalışmasın


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def license_id_of(credential: dict) -> str | None:
    return credential.get("credentialSubject", {}).get("licenseId")


def _wallet_path(address: str) -> Path:
    return WALLETS_DIR / f"{address.lower()}.json"


def get_wallet(address: str) -> dict | None:
    path = _wallet_path(address)
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8"))


def save_wallet(address: str, wallet: dict) -> None:
    path = _wallet_path(address)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(wallet, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def ensure_wallet(address: str) -> dict:
    with LOCK:
        wallet = get_wallet(address)
        if wallet is None:
            wallet = {"holder_id": address.lower(), "credentials": [], "pending_offers": [],
                      "created_at": now_iso()}
            save_wallet(address, wallet)
        return wallet


def put_offer(address: str, offer: dict) -> None:
    """Teklifi ekler; aynı ruhsatın bekleyen eski teklifinin yerine geçer."""
    with LOCK:
        wallet = ensure_wallet(address)
        wallet["pending_offers"] = [o for o in wallet.get("pending_offers", [])
                                    if o["license_id"] != offer["license_id"]] + [offer]
        save_wallet(address, wallet)


def accept_offer(address: str, offer_id: str) -> str | None:
    """Teklifi cüzdana taşır; aynı ruhsatın eski kopyasının yerine geçer. Döner: ruhsat no."""
    with LOCK:
        wallet = get_wallet(address) or {}
        offer = next((o for o in wallet.get("pending_offers", []) if o["offer_id"] == offer_id), None)
        if offer is None:
            return None
        lid = offer["license_id"]
        wallet["pending_offers"].remove(offer)
        wallet["credentials"] = [c for c in wallet.get("credentials", []) if license_id_of(c) != lid]
        wallet["credentials"].append({**offer["credential"], "stored_at": now_iso()})
        save_wallet(address, wallet)
        return lid


def get_credential(address: str, license_id: str) -> dict | None:
    for credential in (get_wallet(address) or {}).get("credentials", []):
        if license_id_of(credential) == license_id:
            return credential
    return None


def remove_license(address: str, license_id: str) -> None:
    """Unutulma hakkı: ruhsatın kopyasını ve bekleyen teklifini siler."""
    with LOCK:
        wallet = get_wallet(address)
        if wallet is None:
            return
        wallet["credentials"] = [c for c in wallet.get("credentials", []) if license_id_of(c) != license_id]
        wallet["pending_offers"] = [o for o in wallet.get("pending_offers", []) if o["license_id"] != license_id]
        wallet.get("owner_rights", {}).pop(license_id, None)
        wallet.get("correction_requests", {}).pop(license_id, None)
        save_wallet(address, wallet)


def set_owner_right(address: str, license_id: str, state: str) -> None:
    with LOCK:
        wallet = ensure_wallet(address)
        wallet.setdefault("owner_rights", {})[license_id] = state
        save_wallet(address, wallet)


# ── Sahibin düzeltme talepleri (her ruhsat için sonuncusu) ───────────────────
def set_request(address: str, request: dict) -> None:
    with LOCK:
        wallet = ensure_wallet(address)
        wallet.setdefault("correction_requests", {})[request["license_id"]] = request
        save_wallet(address, wallet)


def close_request(address: str, license_id: str, status: str) -> None:
    """Ruhsat düzeltilince bekleyen talep de sonuçlanır."""
    with LOCK:
        request = (get_wallet(address) or {}).get("correction_requests", {}).get(license_id)
        if request and request["status"] == "pending":
            set_request(address, {**request, "status": status})


def all_requests() -> list[tuple[str, dict]]:
    """[(cüzdan adresi, talep)]"""
    with LOCK:
        wallets = [json.loads(p.read_text(encoding="utf-8")) for p in sorted(WALLETS_DIR.glob("0x*.json"))]
    return [(w["holder_id"], r) for w in wallets if "holder_id" in w
            for r in w.get("correction_requests", {}).values()]
