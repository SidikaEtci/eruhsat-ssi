"""
FastAPI backend for the Turkey municipal e-license platform.
"""
from datetime import datetime
from pathlib import Path
import io
import json
import shutil
import tempfile

from fastapi import Depends, FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, StreamingResponse

from services.corrections import CorrectionService
from services.issuer import LicenseIssuer
from utils.auth import AuthManager
from utils.ipfs_manager import IPFSManager
import config

from services.wallet import WalletService

WEB_DIR = Path("web")

app = FastAPI(
    title="Konya E-License API",
    description="Blockchain-based digital license management for Konya Metropolitan Municipality",
    version="3.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

try:
    wallet_service = WalletService()
    issuer = LicenseIssuer(wallet_service)
    corrections_service = CorrectionService(issuer, wallet_service)
    ipfs = IPFSManager()
    auth_manager = AuthManager()
    print("\n   All services initialized successfully\n")
except Exception as exc:
    print(f"\n   Warning during initialization: {exc}\n")
    issuer = None
    ipfs = None
    auth_manager = None
    wallet_service = None
    corrections_service = None


def _serve_html(filename: str) -> HTMLResponse:
    html_path = WEB_DIR / filename
    if not html_path.exists():
        raise HTTPException(status_code=404, detail=f"{filename} not found")
    return HTMLResponse(html_path.read_text(encoding="utf-8"))


def _license_public_view(license_info: dict) -> dict:
    return {
        "license_id": license_info.get("license_id"),
        "license_type": license_info.get("license_type"),
        "city_name": license_info.get("city_name"),
        "owner_name": license_info.get("owner_name"),
        "business_name": license_info.get("business_name"),
        "address": license_info.get("address"),
        "region": license_info.get("region"),
        "valid_from": license_info.get("issue_date"),
        "valid_until": license_info.get("expiry_date"),
        "authority": license_info.get("authority"),
    }


def _parse_expiry_date(expiry_date_str: str) -> datetime | None:
    try:
        if "T" in expiry_date_str or "Z" in expiry_date_str:
            return datetime.fromisoformat(expiry_date_str.replace("Z", "+00:00"))
        return datetime.strptime(expiry_date_str, "%Y-%m-%d")
    except ValueError:
        try:
            return datetime.strptime(expiry_date_str[:10], "%Y-%m-%d")
        except ValueError:
            return None


STATUS_REASONS = {
    "SUSPENDED": ("suspended", "License is suspended"),
    "CLOSED": ("closed", "Business is closed, license is no longer valid"),
}


def _build_verify_response(license_info: dict) -> dict:
    if license_info.get("forgotten"):
        return {"valid": False, "reason": "forgotten",
                "message": "Personal data was erased under the right to be forgotten"}
    if license_info.get("status") in STATUS_REASONS:
        reason, message = STATUS_REASONS[license_info["status"]]
        return {"valid": False, "reason": reason, "message": message,
                "license": _license_public_view(license_info)}
    if license_info.get("revoked", False):
        return {
            "valid": False,
            "reason": "revoked",
            "message": "License has been revoked",
            "license": _license_public_view(license_info),
        }

    expiry_date_str = license_info.get("expiry_date")
    issue_date_str = license_info.get("issue_date")
    license_view = _license_public_view(license_info)

    if not expiry_date_str:
        return {
            "valid": True,
            "message": "License is valid (no expiry date on record)",
            "license": license_view,
        }

    expiry_date = _parse_expiry_date(expiry_date_str)
    if expiry_date is None:
        return {
            "valid": True,
            "message": "License is valid (expiry date could not be parsed)",
            "license": license_view,
        }

    now = datetime.now(expiry_date.tzinfo) if expiry_date.tzinfo else datetime.now()
    if now > expiry_date:
        return {
            "valid": False,
            "reason": "expired",
            "message": "License has expired",
            "license": license_view,
        }

    return {
        "valid": True,
        "message": "License is valid",
        "license": license_view,
    }


# ==================== WEB PAGES ====================

@app.get("/", response_class=HTMLResponse)
async def root():
    html_path = WEB_DIR / "index.html"
    if html_path.exists():
        return HTMLResponse(html_path.read_text(encoding="utf-8"))
    return HTMLResponse(
        "<html><body style='font-family:sans-serif;text-align:center;padding:50px'>"
        "<h1>Konya E-License Platform</h1>"
        "<p>Web interface not found. Check web/index.html</p>"
        "</body></html>"
    )


@app.get("/login.html", response_class=HTMLResponse)
async def login_page():
    return _serve_html("login.html")


@app.get("/ipfs_explorer.html", response_class=HTMLResponse)
async def ipfs_explorer():
    return _serve_html("ipfs_explorer.html")


@app.get("/blockchain_explorer.html", response_class=HTMLResponse)
async def blockchain_explorer():
    return _serve_html("blockchain_explorer.html")


@app.get("/blockchain_detailed.html", response_class=HTMLResponse)
async def blockchain_detailed():
    return _serve_html("blockchain_detailed.html")


@app.get("/redact", response_class=HTMLResponse)
async def redact_page():
    return _serve_html("redact.html")


@app.get("/besu", response_class=HTMLResponse)
async def besu_page():
    return _serve_html("besu.html")


@app.get("/verify/{license_id}", response_class=HTMLResponse)
async def verify_page(license_id: str):
    return _serve_html("verify.html")


# ==================== SETTINGS API ====================

@app.get("/api/settings")
async def get_settings():
    """Public settings for UI branding and district list."""
    return config.settings_payload()


@app.get("/web/settings.js", response_class=HTMLResponse)
async def settings_js():
    """Shared client script for branding and district list."""
    script_path = WEB_DIR / "settings.js"
    if not script_path.exists():
        raise HTTPException(status_code=404, detail="settings.js not found")
    return HTMLResponse(
        script_path.read_text(encoding="utf-8"),
        media_type="application/javascript",
    )


# ==================== AUTHENTICATION API ====================

@app.post("/api/login")
async def login(username: str = Form(...), password: str = Form(...)):
    result = auth_manager.login(username, password)
    if not result:
        raise HTTPException(status_code=401, detail="Invalid username or password")

    return {
        "success": True,
        "token": result["token"],
        "user": {
            "username": result["username"],
            "role": result["role"],
            "name": result["name"],
        },
        "expires_at": result["expires_at"],
    }


@app.post("/api/logout")
async def logout(token: str = Form(...)):
    success = auth_manager.logout(token)
    return {
        "success": success,
        "message": "Logged out" if success else "Token not found",
    }


# ==================== LICENSE MANAGEMENT API ====================

def _require_admin(token: str) -> dict:
    user = auth_manager.verify_token(token)
    if not user:
        raise HTTPException(status_code=401, detail="Invalid or expired token. Please sign in again.")
    if user["role"] != "admin":
        raise HTTPException(status_code=403, detail="Admin privileges are required")
    return user


@app.post("/api/issue")
def issue_license(
    license_id: str = Form(...),
    license_type: str = Form(...),
    owner_name: str = Form(...),
    business_name: str = Form(...),
    address: str = Form(...),
    citizen_id: str = Form(...),
    region: str = Form(...),
    issue_date: str = Form(...),
    expiry_date: str = Form(...),
    holder_id: str = Form(...),  # sahibin cüzdan adresi (MetaMask)
    token: str = Form(""),
    pdf_file: UploadFile = File(...),
):
    """Ruhsat verir (yalnızca belediye görevlisi) ve imzalı kopyayı sahibinin cüzdanına gönderir."""
    _require_admin(token)
    with tempfile.TemporaryDirectory() as tmp:  # açık belge sunucuda kalmaz, IPFS'te şifreli durur
        pdf_path = Path(tmp) / "document.pdf"
        with open(pdf_path, "wb") as file:
            shutil.copyfileobj(pdf_file.file, file)
        try:
            result = issuer.issue_license({
                "license_id": license_id,
                "license_type": license_type,
                "owner_name": owner_name,
                "business_name": business_name,
                "address": address,
                "citizen_id": citizen_id,
                "region": region,
                "issue_date": issue_date,
                "expiry_date": expiry_date,
                "holder_id": holder_id,
            }, str(pdf_path))
        except Exception as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
    return {"success": True, "message": "License issued successfully", "data": result}


@app.post("/api/license/status")
def set_license_status(license_id: str = Form(...), status: str = Form(...), token: str = Form("")):
    """Askıya alma, yeniden açma, kapanış: redaction değil, zincire yeni durum kaydı."""
    _require_admin(token)
    try:
        return {"success": True, **issuer.set_status(license_id, status)}
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc.args[0])) from exc
    except Exception as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/verify/{license_id}")
async def verify_license(license_id: str):
    try:
        license_info = issuer.get_license_info(license_id)
        if not license_info:
            return {
                "valid": False,
                "reason": "not_found",
                "message": "License not found",
            }
        return _build_verify_response(license_info)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.get("/api/licenses")
async def get_all_licenses():
    # Herkese açık liste: TCKN, cüzdan adresi ve imzalı ruhsat (VC) dönmez
    fields = ("license_id", "license_type", "city_name", "owner_name", "region", "status", "issued_at")
    return {"licenses": [{k: lic.get(k) for k in fields} for lic in issuer.list_licenses()]}


# ==================== BLOCKCHAIN API ====================

@app.get("/api/blockchain")
async def get_blockchain():
    from utils.blockchain_logger import BlockchainLogger

    blockchain = BlockchainLogger()
    return {
        "ledger": blockchain.get_ledger(),
        "stats": blockchain.get_stats(),
    }


@app.get("/api/contract/stats")
async def get_contract_stats():
    return {"success": True, "stats": issuer.contract_stats()}


# ==================== IPFS API ====================

@app.get("/api/ipfs-files")
async def get_ipfs_files():
    files = [
        {
            "license_id": lic["license_id"],
            "license_type": lic["license_type"],
            "city_name": lic.get("city_name"),
            "ipfs_hash": lic["ipfs_hash"],
            "document_hash": lic.get("document_hash", ""),
            "created_at": lic.get("created_at", ""),
        }
        for lic in issuer.list_licenses()
        if lic.get("ipfs_hash")
    ]
    return {"files": files}


# ==================== PDF DOWNLOAD ====================

@app.post("/api/download-pdf")
async def download_pdf_endpoint(license_id: str = Form(...), token: str = Form(...)):
    user = auth_manager.verify_token(token)
    if not user:
        raise HTTPException(
            status_code=401,
            detail="Invalid or expired token. Please sign in again.",
        )

    if user["role"] not in ("officer", "admin"):
        raise HTTPException(
            status_code=403,
            detail="Officer or admin privileges are required for this action",
        )

    info = issuer.get_license_info(license_id)
    if not info:
        raise HTTPException(status_code=404, detail="License not found")
    if not info.get("ipfs_hash"):
        raise HTTPException(status_code=404, detail="No PDF document for this license")

    output_file = config.DOCUMENTS_DIR / f"{license_id}_decrypted.pdf"
    try:
        success = ipfs.download_and_decrypt(
            info["ipfs_hash"],
            license_id,
            str(output_file),
        )
        if not success:
            raise HTTPException(
                status_code=500,
                detail="Could not download or decrypt the document",
            )

        with open(output_file, "rb") as file:
            pdf_data = file.read()
        output_file.unlink(missing_ok=True)

        return StreamingResponse(
            io.BytesIO(pdf_data),
            media_type="application/pdf",
            headers={"Content-Disposition": f'attachment; filename="{license_id}.pdf"'},
        )
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Download failed: {exc}") from exc

# ==================== REDACTION (ADMIN) ====================

def _authority_ids(value: str) -> list[int]:
    from redactable.consortium import NAMES
    try:
        ids = [int(x) for x in value.split(",") if x.strip()]
    except ValueError:
        raise HTTPException(status_code=400, detail="authority_ids: ör. 1,3,5")
    if not ids or any(i not in NAMES for i in ids):
        raise HTTPException(status_code=400, detail="authority_ids yalnızca 1-5 arası olabilir")
    return ids


def _redact_with(pdf_file: UploadFile, uid: str, fn) -> dict:
    """Yüklenen PDF'i geçici dosyaya yazar, fn(yol) ile redaction'ı çalıştırır, hataları arayüze çevirir."""
    from redactable.chain_tpch import PolicyDenied
    with tempfile.TemporaryDirectory() as tmp:
        new_pdf = Path(tmp) / "document.pdf"
        with open(new_pdf, "wb") as file:
            shutil.copyfileobj(pdf_file.file, file)
        try:
            return fn(str(new_pdf))
        except PolicyDenied as exc:
            # Kullanıcı kaydın şifreli trapdoor'unu çözemedi: kurumlara hiç gidilmedi
            raise HTTPException(status_code=403, detail={
                "stage": "policy", "message": str(exc), "uid": uid, "decisions": [],
            }) from exc
        except PermissionError as exc:
            # Eşik sağlanamadı: arayüz her kurumun kararını gösterir
            raise HTTPException(status_code=403, detail={
                "stage": "threshold", "message": str(exc), "decisions": getattr(exc, "decisions", []),
            }) from exc
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Redaction failed: {exc}") from exc


@app.post("/api/redact")
def redact_document_endpoint(
    license_id: str = Form(...),
    reason: str = Form(""),  # boş olabilir: gerekçeyi kurumlar değerlendirir
    token: str = Form(...),
    authority_ids: str = Form("1,2,3,4,5"),
    pdf_file: UploadFile = File(...),
    uid: str = Form(""),  # TPCH: düzeltmeyi yapan kullanıcı (boşsa oturum kullanıcısının karşılığı)
    reason_type: str = Form("YANLIS_KAYIT"),  # TPCH: YANLIS_KAYIT | UNUTULMA
    # Ruhsatta düzeltilen alanlar (boş: değişmedi); cüzdana giden yeni ruhsatta bunlar yazar
    owner_name: str = Form(""),
    business_name: str = Form(""),
    address: str = Form(""),
    region: str = Form(""),
    license_type: str = Form(""),
    issue_date: str = Form(""),
    expiry_date: str = Form(""),
):
    """Belgeyi 3/5 yetkili onayıyla değiştirir; blok hash'i aynı kalır.
    TPCH defterinde ayrıca uid'nin öznitelikleri kaydın politikasını sağlamalıdır."""
    user = _require_admin(token)
    if not pdf_file.filename:
        raise HTTPException(status_code=400, detail="pdf_file is required")
    ids = _authority_ids(authority_ids)
    info = issuer.get_license_info(license_id)
    if not info:
        raise HTTPException(status_code=404, detail="License not found")

    from redactable import backend
    from redactable.attr_authority import ROSTER
    uid = uid.strip() or backend.STAFF_UID.get(user["username"], "")
    if uid and uid not in ROSTER:
        raise HTTPException(status_code=400, detail=f"Bilinmeyen kullanıcı: {uid}")

    corrections = {k: v.strip() for k, v in {
        "owner_name": owner_name, "business_name": business_name, "address": address, "region": region,
        "license_type": license_type, "issue_date": issue_date, "expiry_date": expiry_date,
    }.items() if v.strip()}
    result = _redact_with(pdf_file, uid, lambda path: issuer.redact_document(
        license_id, path, reason, ids, uid=uid or None, reason_type=reason_type, corrections=corrections))
    return {"success": True, "redacted_by": user["username"], "uid": uid or None, **result}


# Ruhsat sahiplerinin cüzdandan gönderdiği düzeltme talepleri

@app.get("/api/corrections")
def list_corrections(authorization: str = Header("")):
    """Belediyede bekleyen talepler (kişisel veri içerir: yalnızca admin)."""
    _require_admin(authorization.removeprefix("Bearer "))
    return {"requests": corrections_service.pending()}


@app.post("/api/corrections/{request_id}/approve")
def approve_correction(request_id: str, token: str = Form(...), authority_ids: str = Form("1,2,3,4,5"),
                       pdf_file: UploadFile = File(...)):
    """Belediye doğru belgeyi yükler ve imzalar; redaction'ı yapan, talebi imzalayan ruhsat sahibidir."""
    _require_admin(token)
    ids = _authority_ids(authority_ids)
    result = _redact_with(pdf_file, "", lambda path: corrections_service.approve(request_id, path, ids))
    return {"success": True, **result}


@app.post("/api/corrections/{request_id}/reject")
def reject_correction(request_id: str, token: str = Form(...), answer: str = Form("")):
    _require_admin(token)
    return {"success": True, **_wallet_call(corrections_service.reject, request_id, answer)}


@app.get("/api/tpch/users")
def tpch_users():
    """TPCH kullanıcıları, öznitelikleri ve kaydın politikasını sağlayıp sağlamadıkları."""
    from redactable import backend
    from redactable.attr_authority import DEFAULT_POLICY
    try:
        name = backend.backend_name()
    except ValueError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return {"enabled": name == "tpch", "backend": name, "policy": DEFAULT_POLICY,
            "issuer_uid": backend.TPCH_ISSUER_UID, "default_uid": backend.STAFF_UID.get("admin"),
            "users": backend.tpch_users()}


def _load_chain():
    """Seçili redakte defteri (REDACTABLE_BACKEND: tpch | file | auto) ve DKG açık anahtarı."""
    try:
        from redactable.backend import get_chain
        from redactable.chain import PK
        return get_chain(), PK
    except FileNotFoundError as exc:  # DKG kurulumu ya da Besu deploy yapılmamış
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except Exception as exc:  # Besu düğümüne ulaşılamadı vb.
        raise HTTPException(status_code=503, detail=f"Redakte defteri açılamadı: {exc}") from exc


@app.get("/api/authorities")
def get_authorities():
    """Konsorsiyumdaki 5 kurum, çevrimiçi durumları ve onay eşiği."""
    import requests
    from redactable.consortium import NAMES, port

    _, pk = _load_chain()
    authorities = []
    for i, name in NAMES.items():
        try:
            online = requests.get(f"http://127.0.0.1:{port(i)}/health", timeout=0.5).ok
        except requests.RequestException:
            online = False
        authorities.append({"id": i, "name": name, "port": port(i), "online": online})
    return {"authorities": authorities, "threshold": pk.t + 1, "n": pk.n}


@app.get("/api/redactable")
def list_redactable():
    """Redakte edilebilir zincirde kaydı olan ruhsatlar."""
    chain, _ = _load_chain()
    licenses = {l["license_id"]: l for l in issuer.list_licenses()}
    seen, records = set(), []
    for b in reversed(chain.blocks):
        lid = b["data"].get("license_id")
        if not lid or lid in seen:
            continue
        seen.add(lid)
        lic = licenses.get(lid, {})
        records.append({
            "license_id": lid,
            "business_name": lic.get("business_name", ""),
            "owner_name": lic.get("owner_name", ""),
            "block_number": b["block_number"],
            "has_document": bool(b["data"].get("ipfs_cid")),
            "redaction_count": len(b.get("redactions", [])),
        })
    return {"records": records, "backend": chain.backend}


@app.get("/api/redactable/{license_id}")
def get_redactable_record(license_id: str):
    """Ruhsatın zincir bloğu, düzeltme geçmişi ve zincir bütünlüğü."""
    from redactable import tch
    chain, _ = _load_chain()
    idx = chain.find(license_id)
    if idx is None:
        raise HTTPException(status_code=404, detail="Bu ruhsatın redakte edilebilir zincirde kaydı yok")
    b = chain.block(idx) if hasattr(chain, "block") else chain.blocks[idx]
    valid, valid_msg = chain.verify_chain()
    length = chain.c.call("count") if chain.backend.startswith("besu") else len(chain.blocks)
    lic = issuer.get_license_info(license_id) or {}
    return {
        "license": {k: lic.get(k) for k in (
            "license_id", "license_type", "owner_name", "business_name",
            "region", "address", "issue_date", "expiry_date")},
        "block": {
            "block_number": b["block_number"],
            "timestamp": b["timestamp"],
            "hash": b["hash"],
            "previous_hash": b["previous_hash"],
            "data": b["data"],
            "redactions": b.get("redactions", []),
            "version": b.get("version"),
            "tpch": b.get("tpch"),
        },
        "chain": {"valid": valid, "message": valid_msg, "length": length,
                  "backend": chain.backend, "besu": b.get("besu")},
        "hash_bits": (tch.Q.bit_length() + 7) // 8 * 8,
    }


# ==================== BESU İZLEME ====================

def _besu_monitor(fn, *args):
    from redactable import besu_monitor
    try:
        return getattr(besu_monitor, fn)(*args)
    except Exception as exc:  # düğümler kapalı, RPC hatası vb.
        raise HTTPException(status_code=503, detail=f"Besu okunamadı: {exc}") from exc


@app.get("/api/besu/status")
def besu_status():
    """5 düğümün blok yüksekliği ve bağlantıları, doğrulayıcılar, kurulu sözleşmeler."""
    return _besu_monitor("status")


@app.get("/api/besu/blocks")
def besu_blocks(count: int = 15):
    """Son bloklar; işlemler sözleşme fonksiyonuyla birlikte çözülmüş halde."""
    return _besu_monitor("blocks", max(1, min(count, 50)))


@app.get("/api/besu/events")
def besu_events(limit: int = 30):
    """Sözleşme olayları (kayıt ekleme, düzeltme, kullanıcı kaydı), en yeni önce."""
    return _besu_monitor("events", max(1, min(limit, 200)))


@app.get("/api/besu/tx/{tx_hash}")
def besu_tx(tx_hash: str):
    """Tek işlemin ayrıntısı: fonksiyon, gas, ürettiği olaylar."""
    result = _besu_monitor("tx", tx_hash)
    if not result:
        raise HTTPException(status_code=404, detail="İşlem bulunamadı")
    return result


# ==================== WALLET API ====================
# Sahibin işlemlerinde cüzdan adresi istekten değil, MetaMask imzasıyla açılan oturumdan alınır.

def _wallet_call(fn, *args):
    try:
        return fn(*args)
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc)) from exc
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc.args[0])) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def wallet_holder(authorization: str = Header("")) -> str:
    return _wallet_call(wallet_service.session_holder, authorization.removeprefix("Bearer "))


@app.post("/api/wallet/login/challenge")
def wallet_login_challenge(request: Request, address: str = Form(...)):
    """Açma 1/2: MetaMask'ta imzalanacak tek kullanımlık mesaj."""
    return _wallet_call(wallet_service.login_challenge, address, request.headers.get("host", ""))


@app.post("/api/wallet/login")
def wallet_login(nonce: str = Form(...), signature: str = Form(...)):
    """Açma 2/2: imza doğruysa oturum anahtarı döner."""
    return _wallet_call(wallet_service.login, nonce, signature)


@app.post("/api/wallet/logout")
def wallet_logout(authorization: str = Header("")):
    wallet_service.logout(authorization.removeprefix("Bearer "))
    return {"success": True}


@app.get("/api/wallet")
def wallet_overview(holder: str = Depends(wallet_holder)):
    """Cüzdandaki ruhsatlar (zincirdeki güncel durumlarıyla) ve bekleyen teklifler."""
    return corrections_service.decorate(holder, wallet_service.overview(holder))


@app.post("/api/wallet/accept/{offer_id}")
def wallet_accept(offer_id: str, holder: str = Depends(wallet_holder)):
    """Sahip teklifi kabul eder: ruhsat cüzdana girer, redaction hakkı (SAHIP_ özniteliği) verilir."""
    return {"success": True, **_wallet_call(wallet_service.accept_offer, holder, offer_id)}


@app.post("/api/wallet/present/request")
def wallet_present_request(license_id: str = Form(...), holder: str = Depends(wallet_holder)):
    """Gösterme 1/2: bu gösterime özel, imzalanacak mesaj."""
    return _wallet_call(wallet_service.request_presentation, holder, license_id)


@app.post("/api/wallet/present")
def wallet_present(nonce: str = Form(...), signature: str = Form(...), holder: str = Depends(wallet_holder)):
    """Gösterme 2/2: imza doğruysa 5 dakikalık, tek kullanımlık kod döner."""
    return _wallet_call(wallet_service.create_presentation, holder, nonce, signature)


@app.post("/api/wallet/correction/request")
def wallet_correction_request(
    license_id: str = Form(...), address: str = Form(""), business_name: str = Form(""),
    owner_name: str = Form(""), region: str = Form(""), note: str = Form(""),
    holder: str = Depends(wallet_holder),
):
    """Düzeltme isteme 1/2: sahibin yazdığı doğru bilgileri içeren, imzalanacak mesaj."""
    fields = {"address": address, "business_name": business_name, "owner_name": owner_name, "region": region}
    return _wallet_call(corrections_service.prepare, holder, license_id, fields, note)


@app.post("/api/wallet/correction")
def wallet_correction(nonce: str = Form(...), signature: str = Form(...), holder: str = Depends(wallet_holder)):
    """Düzeltme isteme 2/2: imza doğruysa talep belediyeye gider."""
    return {"success": True, **_wallet_call(corrections_service.submit, holder, nonce, signature)}


@app.post("/api/wallet/verify")
def wallet_verify(code: str = Form(...)):
    """Zabıta: kodu kontrol eder. Belediyenin ve sahibin imzasına, zincirdeki son kayda bakılır."""
    return wallet_service.verify_presentation(code)


# ── Wallet web page ───────────────────────────────────────────────────────────

@app.get("/wallet", response_class=HTMLResponse)
async def wallet_page():
    return _serve_html("wallet.html")

if __name__ == "__main__":
    import uvicorn

    print("\n" + "=" * 70)
    print(f"  Starting {config.APP_NAME} v3.0")
    print("=" * 70)
    print("\n  Endpoints:")
    print("   • Main Page:        http://localhost:8000")
    print("   • Login:            http://localhost:8000/login.html")
    print("   • IPFS Explorer:    http://localhost:8000/ipfs_explorer.html")
    print("   • Blockchain:       http://localhost:8000/blockchain_explorer.html")
    print("   • Digital Wallet:   http://localhost:8000/wallet")
    print("   • API Docs:         http://localhost:8000/docs")
    print("\n  Default users:")
    print("   • admin / admin123")
    print("   • zabita / zabita123")
    print("\n" + "=" * 70 + "\n")

    uvicorn.run(app, host="0.0.0.0", port=8000, log_level="info")