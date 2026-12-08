"""Defter seçimi: REDACTABLE_BACKEND = besu | file | auto (varsayılan).
auto: Besu sözleşmesi kuruluysa (data/besu/deployment.json) Besu, değilse dosya defteri."""
import os

try:
    from .chain import RedactableChain
    from .besu_chain import DEPLOY_FILE, BesuRedactableChain
except ImportError:
    from chain import RedactableChain
    from besu_chain import DEPLOY_FILE, BesuRedactableChain


def backend_name() -> str:
    mode = os.environ.get("REDACTABLE_BACKEND", "auto").lower()
    if mode == "auto":
        return "besu" if DEPLOY_FILE.exists() else "file"
    if mode not in ("besu", "file"):
        raise ValueError(f"REDACTABLE_BACKEND: besu | file | auto (gelen: {mode})")
    return mode


def get_chain():
    return BesuRedactableChain() if backend_name() == "besu" else RedactableChain()
