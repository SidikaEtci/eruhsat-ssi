"""Besu JSON-RPC için küçük istemci (web3.py gerekmez: eth_abi + eth_account + requests).
Sözleşmelerin derlenmiş ABI'leri besu/<Ad>.json'dan okunur (besu/build.py)."""
import json
import time
from contextlib import nullcontext
from pathlib import Path

import requests
from eth_abi import decode, encode
from eth_utils import keccak, to_checksum_address

BUILD = Path(__file__).parent / "besu"
_ERROR_SELECTOR = bytes.fromhex("08c379a0")  # Error(string)


class RpcError(RuntimeError):
    pass


class Reverted(RuntimeError):
    """İşlem sözleşme tarafından reddedildi (require)."""


def artifact(name="TpchLedger"):
    return json.loads((BUILD / f"{name}.json").read_text())


def _abi_type(p):
    if p["type"].startswith("tuple"):
        return "(" + ",".join(_abi_type(c) for c in p["components"]) + ")" + p["type"][5:]
    return p["type"]


def _revert_reason(err: dict) -> str:
    data = err.get("data")
    if isinstance(data, str) and data.startswith("0x"):
        raw = bytes.fromhex(data[2:])
        if raw[:4] == _ERROR_SELECTOR:
            try:
                return decode(["string"], raw[4:])[0]
            except Exception:
                pass
    return err.get("message", "reverted")


class Rpc:
    def __init__(self, url: str, timeout: float = 30):
        self.url, self.timeout, self._id = url, timeout, 0
        self.session = requests.Session()

    def __call__(self, method: str, *params):
        self._id += 1
        resp = self.session.post(self.url, timeout=self.timeout, json={
            "jsonrpc": "2.0", "id": self._id, "method": method, "params": list(params)})
        out = resp.json()
        if "error" in out:
            err = out["error"]
            if "revert" in str(err.get("message", "")).lower() or err.get("data"):
                raise Reverted(_revert_reason(err))
            raise RpcError(f"{method}: {err.get('message')}")
        return out["result"]

    def chain_id(self) -> int:
        return int(self("eth_chainId"), 16)

    def wait_receipt(self, tx_hash: str, timeout: float = 60) -> dict:
        end = time.time() + timeout
        while time.time() < end:
            rc = self("eth_getTransactionReceipt", tx_hash)
            if rc:
                return rc
            time.sleep(0.4)
        raise RpcError(f"İşlem {timeout} sn içinde bloğa girmedi: {tx_hash}")

    def send_tx(self, account, to, data: bytes, chain_id: int, gas: int | None = None,
                lock=None) -> dict:
        """lock: aynı hesaptan eşzamanlı gönderimlerde nonce çakışmasın (makbuz beklenirken bırakılır)."""
        call = {"from": account.address, "data": "0x" + data.hex()}
        if to:
            call["to"] = to
        if gas is None:  # revert'ü göndermeden önce yakalar
            gas = int(int(self("eth_estimateGas", call), 16) * 1.25) + 50_000
        with lock or nullcontext():
            tx = {"nonce": int(self("eth_getTransactionCount", account.address, "pending"), 16),
                  "gasPrice": 0, "gas": gas, "value": 0, "data": data, "chainId": chain_id}
            if to:
                tx["to"] = to
            signed = account.sign_transaction(tx)
            tx_hash = self("eth_sendRawTransaction", "0x" + signed.raw_transaction.hex())
        rc = self.wait_receipt(tx_hash)
        if rc.get("status") != "0x1":
            raise Reverted(f"İşlem başarısız: {rc['transactionHash']}")
        return rc


class Contract:
    def __init__(self, rpc: Rpc, address: str, abi=None, name="TpchLedger"):
        self.rpc, self.address = rpc, to_checksum_address(address)
        self.abi = abi or artifact(name)["abi"]
        self.fns = {f["name"]: f for f in self.abi if f["type"] == "function"}
        self.events = {e["name"]: e for e in self.abi if e["type"] == "event"}

    def _calldata(self, name, args) -> bytes:
        f = self.fns[name]
        types = [_abi_type(i) for i in f["inputs"]]
        return keccak(text=f"{name}({','.join(types)})")[:4] + encode(types, list(args))

    def call(self, name, *args, block="latest"):
        raw = self.rpc("eth_call", {"to": self.address, "data": "0x" + self._calldata(name, args).hex()}, block)
        out = decode([_abi_type(o) for o in self.fns[name]["outputs"]], bytes.fromhex(raw[2:]))
        return out[0] if len(out) == 1 else out

    def transact(self, account, chain_id, name, *args, gas=None, lock=None) -> dict:
        return self.rpc.send_tx(account, self.address, self._calldata(name, args), chain_id, gas, lock)

    def logs(self, event: str, *indexed_topics, from_block="0x0"):
        """Olay kayıtları (yalnızca indeksli uint256 filtre destekli)."""
        e = self.events[event]
        sig = f"{event}({','.join(_abi_type(i) for i in e['inputs'])})"
        topics = ["0x" + keccak(text=sig).hex()]
        topics += ["0x" + int(t).to_bytes(32, "big").hex() for t in indexed_topics]
        raw = self.rpc("eth_getLogs", {"address": self.address, "fromBlock": from_block,
                                       "toBlock": "latest", "topics": topics})
        idx_in = [i for i in e["inputs"] if i["indexed"]]
        data_in = [i for i in e["inputs"] if not i["indexed"]]
        out = []
        for lg in raw:
            vals = dict(zip([i["name"] for i in data_in],
                            decode([_abi_type(i) for i in data_in], bytes.fromhex(lg["data"][2:]))))
            for i, t in zip(idx_in, lg["topics"][1:]):
                vals[i["name"]] = decode([_abi_type(i)], bytes.fromhex(t[2:]))[0]
            vals.update({"_tx": lg["transactionHash"], "_block": int(lg["blockNumber"], 16)})
            out.append(vals)
        return out


def deploy(rpc: Rpc, account, chain_id: int, *ctor_args, name="TpchLedger") -> tuple[str, dict]:
    art = artifact(name)
    ctor = next((x for x in art["abi"] if x["type"] == "constructor"), {"inputs": []})
    data = bytes.fromhex(art["bytecode"][2:]) + encode([_abi_type(i) for i in ctor["inputs"]], list(ctor_args))
    rc = rpc.send_tx(account, None, data, chain_id)
    return to_checksum_address(rc["contractAddress"]), rc
