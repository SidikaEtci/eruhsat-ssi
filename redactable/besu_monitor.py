"""Besu ağının canlı izlenmesi (web/besu.html için): düğümler, bloklar, sözleşme işlemleri ve olaylar.
Yalnızca okur; düğümlere JSON-RPC ile bağlanır. Düğüm 1 kapalıysa açık olan ilk düğüm kullanılır."""
import json
import os
from pathlib import Path

import requests
from eth_abi import decode
from eth_utils import keccak

try:
    from . import besu_rpc
    from .consortium import NAMES
except ImportError:
    import besu_rpc
    from consortium import NAMES

DATA = Path(__file__).parent / "data" / "besu"
HOST = os.environ.get("BESU_HOST", "127.0.0.1")
PORTS = [int(p) for p in os.environ.get("BESU_PORTS", "8545,8546,8547,8548,8549").split(",")]

# Sözleşmeler: (görünen ad, ABI dosyası, kurulum dosyası, gerekçe dosyası)
CONTRACTS = [
    ("TPCH defteri", "TpchLedger", "tpch_deployment.json", "tpch_reasons.json"),
    ("DKG panosu", "DkgBoard", "dkg_board.json", "-"),
]
FN_LABELS = {"append": "Kayıt ekleme", "redact": "Düzeltme (redaction)", "registerUser": "Kullanıcı kaydı",
             "post": "Ortak anahtar duyurusu (DKG)"}

_session = requests.Session()


def _url(port: int) -> str:
    return f"http://{HOST}:{port}"


def _rpc(port: int, method: str, *params, timeout: float = 1.5):
    out = _session.post(_url(port), timeout=timeout, json={
        "jsonrpc": "2.0", "id": 1, "method": method, "params": list(params)}).json()
    if "error" in out:
        raise RuntimeError(out["error"].get("message"))
    return out["result"]


def _batch(port: int, calls: list, timeout: float = 3):
    """Tek HTTP isteğinde birden çok RPC çağrısı; sonuçlar çağrı sırasıyla döner."""
    body = [{"jsonrpc": "2.0", "id": i, "method": m, "params": list(p)} for i, (m, p) in enumerate(calls)]
    res = {r["id"]: r.get("result") for r in _session.post(_url(port), json=body, timeout=timeout).json()}
    return [res.get(i) for i in range(len(calls))]


def _h(x) -> int:
    return int(x, 16) if isinstance(x, str) else 0


def _nodes() -> list:
    nodes = []
    for i, port in enumerate(PORTS, 1):
        node = {"id": i, "name": f"Node-{i}", "port": port, "online": False}
        try:
            block, peers, syncing = _batch(port, [("eth_blockNumber", []), ("net_peerCount", []),
                                                  ("eth_syncing", [])], timeout=1.5)
            node.update(online=block is not None, block=_h(block), peers=_h(peers), syncing=bool(syncing))
        except (requests.RequestException, ValueError):
            pass
        nodes.append(node)
    return nodes


def _primary(nodes: list):
    return next((n["port"] for n in nodes if n["online"]), None)


_cache = {"key": None, "value": []}


def _contracts() -> list:
    """Kurulu sözleşmeler (dosyalar değişmedikçe önbellekten)."""
    files = [DATA / name for _, _, dep, rs in CONTRACTS for name in (dep, rs)]
    key = tuple(f.stat().st_mtime if f.exists() else None for f in files)
    if key != _cache["key"]:
        _cache.update(key=key, value=_load_contracts())
    return _cache["value"]


def _load_contracts() -> list:
    """Kurulu sözleşmeler: adres, ABI, fonksiyon seçicileri, olay imzaları."""
    out = []
    for label, abi_name, dep_file, reasons_file in CONTRACTS:
        path = DATA / dep_file
        if not path.exists():
            continue
        dep = json.loads(path.read_text())
        abi = besu_rpc.artifact(abi_name)["abi"]
        sel, topics = {}, {}
        for item in abi:
            types = ",".join(besu_rpc._abi_type(i) for i in item.get("inputs", []))
            if item["type"] == "function":
                sel["0x" + keccak(text=f"{item['name']}({types})")[:4].hex()] = item["name"]
            elif item["type"] == "event":
                topics["0x" + keccak(text=f"{item['name']}({types})").hex()] = item
        rpath = DATA / reasons_file
        out.append({"label": label, "abi_name": abi_name, "address": dep["address"],
                    "deploy_block": dep.get("block", 0), "deploy_tx": dep.get("tx"),
                    "abi": abi, "selectors": sel, "topics": topics,
                    "reasons": json.loads(rpath.read_text()) if rpath.exists() else {}})
    return out


def _active_backend() -> str:
    try:
        from .backend import backend_name
    except ImportError:
        from backend import backend_name
    try:
        return backend_name()
    except ValueError:
        return "?"


def status() -> dict:
    nodes = _nodes()
    port = _primary(nodes)
    info = {"nodes": nodes, "online": sum(n["online"] for n in nodes), "total": len(nodes),
            "backend": _active_backend(), "contracts": []}
    contracts = _contracts()
    if port is None:
        info["contracts"] = [{"label": c["label"], "address": c["address"]} for c in contracts]
        return info
    try:
        chain_id, validators, latest = _batch(port, [
            ("eth_chainId", []), ("qbft_getValidatorsByBlockNumber", ["latest"]),
            ("eth_getBlockByNumber", ["latest", False])])
        info.update(chain_id=_h(chain_id), validators=validators or [],
                    head={"number": _h(latest["number"]), "timestamp": _h(latest["timestamp"]),
                          "hash": latest["hash"]} if latest else None)
    except (requests.RequestException, ValueError, TypeError):
        pass
    for c in contracts:
        entry = {"label": c["label"], "contract": c["abi_name"], "address": c["address"],
                 "deploy_block": c["deploy_block"], "deploy_tx": c["deploy_tx"]}
        try:
            code = _rpc(port, "eth_getCode", c["address"], "latest")
            entry["code_bytes"] = (len(code) - 2) // 2
            raw = _rpc(port, "eth_call", {"to": c["address"],
                                          "data": "0x" + keccak(text="count()")[:4].hex()}, "latest")
            entry["records"] = decode(["uint256"], bytes.fromhex(raw[2:]))[0]
        except (requests.RequestException, RuntimeError, ValueError):
            pass
        info["contracts"].append(entry)
    return info


def _describe_tx(tx: dict, contracts: list) -> dict:
    to = (tx.get("to") or "").lower()
    c = next((c for c in contracts if c["address"].lower() == to), None)
    fn = c["selectors"].get(tx["input"][:10]) if c else None
    if not tx.get("to"):
        what = "Sözleşme kurulumu"
    elif fn:
        what = FN_LABELS.get(fn, fn)
    else:
        what = "Diğer işlem"
    return {"hash": tx["hash"], "from": tx["from"], "to": tx.get("to"),
            "contract": c["label"] if c else None, "function": fn, "label": what,
            "input_bytes": (len(tx["input"]) - 2) // 2}


def blocks(count: int = 15) -> dict:
    nodes = _nodes()
    port = _primary(nodes)
    if port is None:
        return {"blocks": [], "error": "Hiçbir Besu düğümüne ulaşılamadı"}
    head = _h(_rpc(port, "eth_blockNumber"))
    nums = range(head, max(-1, head - count), -1)
    raw = _batch(port, [("eth_getBlockByNumber", [hex(n), True]) for n in nums])
    contracts = _contracts()
    # İşlemli blokların makbuzları (gas, başarı)
    txs = [tx for b in raw if b for tx in b["transactions"]]
    receipts = dict(zip([t["hash"] for t in txs],
                        _batch(port, [("eth_getTransactionReceipt", [t["hash"]]) for t in txs]) if txs else []))
    out = []
    for b in raw:
        if not b:
            continue
        items = []
        for tx in b["transactions"]:
            d = _describe_tx(tx, contracts)
            rc = receipts.get(tx["hash"]) or {}
            d.update(gas_used=_h(rc.get("gasUsed")), success=rc.get("status") == "0x1", logs=len(rc.get("logs", [])))
            items.append(d)
        out.append({"number": _h(b["number"]), "hash": b["hash"], "timestamp": _h(b["timestamp"]),
                    "proposer": b.get("miner"), "gas_used": _h(b["gasUsed"]), "gas_limit": _h(b["gasLimit"]),
                    "size": _h(b.get("size")), "transactions": items})
    return {"head": head, "blocks": out}


def _decode_event(c: dict, lg: dict):
    ev = c["topics"].get(lg["topics"][0]) if lg["topics"] else None
    if not ev:
        return None
    idx_in = [i for i in ev["inputs"] if i["indexed"]]
    data_in = [i for i in ev["inputs"] if not i["indexed"]]
    vals = dict(zip([i["name"] for i in data_in],
                    decode([besu_rpc._abi_type(i) for i in data_in], bytes.fromhex(lg["data"][2:]))))
    for i, t in zip(idx_in, lg["topics"][1:]):
        vals[i["name"]] = decode([besu_rpc._abi_type(i)], bytes.fromhex(t[2:]))[0]
    for k, v in list(vals.items()):  # JSON'a uygun hale getir
        if isinstance(v, bytes):
            vals[k] = "0x" + v.hex() if len(v) <= 32 else {"bytes": len(v)}
        elif isinstance(v, (list, tuple)):
            vals[k] = list(v)
    e = {"event": ev["name"], "contract": c["label"], "block": _h(lg["blockNumber"]),
         "tx": lg["transactionHash"], "log_index": _h(lg["logIndex"]), "args": vals}
    if ev["name"] == "RecordRedacted":
        e["approvers"] = [{"id": a, "name": NAMES.get(a, f"Kurum {a}")} for a in vals.get("approvedBy", [])]
        e["reason"] = c["reasons"].get(vals.get("reasonDigest"), "(gerekçe metni zincir dışında)")
    return e


def events(limit: int = 30) -> dict:
    nodes = _nodes()
    port = _primary(nodes)
    if port is None:
        return {"events": [], "error": "Hiçbir Besu düğümüne ulaşılamadı"}
    out = []
    for c in _contracts():
        if c["abi_name"] == "DkgBoard":  # her redaction'da 25 duyuru: blok listesinde görünür, akışı boğmasın
            continue
        logs = _rpc(port, "eth_getLogs", {"address": c["address"], "fromBlock": hex(c["deploy_block"]),
                                          "toBlock": "latest"}, timeout=5)
        out += [e for e in (_decode_event(c, lg) for lg in logs) if e]
    out.sort(key=lambda e: (e["block"], e["log_index"]), reverse=True)
    out = out[:limit]
    # Olay bloklarının zamanı
    blocks_needed = sorted({e["block"] for e in out})
    if blocks_needed:
        ts = dict(zip(blocks_needed, _batch(port, [("eth_getBlockByNumber", [hex(n), False])
                                                    for n in blocks_needed])))
        for e in out:
            b = ts.get(e["block"])
            e["timestamp"] = _h(b["timestamp"]) if b else None
    return {"events": out}


def tx(tx_hash: str) -> dict:
    port = _primary(_nodes())
    if port is None:
        raise RuntimeError("Hiçbir Besu düğümüne ulaşılamadı")
    t, rc = _batch(port, [("eth_getTransactionByHash", [tx_hash]), ("eth_getTransactionReceipt", [tx_hash])])
    if not t:
        return {}
    contracts = _contracts()
    d = _describe_tx(t, contracts)
    c = next((c for c in contracts if c["address"].lower() == (t.get("to") or "").lower()), None)
    d.update(block=_h(t["blockNumber"]), gas_used=_h((rc or {}).get("gasUsed")),
             success=(rc or {}).get("status") == "0x1",
             events=[e for e in (_decode_event(c, lg) for lg in (rc or {}).get("logs", [])) if e] if c else [])
    return d
