"""Besu defterinin ortak yardımcıları: veri klasörü, RPC adresi, ihraççı (belediye) hesabı."""
import os
from datetime import datetime
from pathlib import Path

from eth_account import Account

DATA = Path(__file__).parent / "data" / "besu"
KEY_FILE = DATA / "issuer.key"           # belediyenin (ihraççı) Besu hesabı
RPC_URL = os.environ.get("BESU_RPC", "http://127.0.0.1:8545")
LEN = 256                                # 2048 bit grup elemanları


def b256(v: int) -> bytes:
    return v.to_bytes(LEN, "big")


def issuer_account():
    if KEY_FILE.exists():
        return Account.from_key(KEY_FILE.read_text().strip())
    acct = Account.create()
    DATA.mkdir(parents=True, exist_ok=True)
    KEY_FILE.write_text(acct.key.hex())
    KEY_FILE.chmod(0o600)
    return acct


def _iso(ts: int) -> str:
    return datetime.fromtimestamp(ts).isoformat(timespec="seconds")
