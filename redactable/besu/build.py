"""Sözleşmeleri derler → TpchLedger.json, DkgBoard.json (abi + bytecode).
Çalışma zamanında solc gerekmez; derlenmiş çıktı depoda tutulur.
Kullanım: python besu/build.py   (solc: $SOLC, PATH ya da Hardhat önbelleği)"""
import glob
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).parent
CONTRACTS = ("TpchLedger", "DkgBoard")
SOURCES = ("DLChameleon.sol", "TpchLedger.sol", "DkgBoard.sol")
RUNTIME = {"DkgBoard"}  # kurumlar zincirdeki kodu bununla karşılaştırır (besu_dkg.load_board)
VERSION = "0.8.24"


def find_solc() -> str:
    cands = [os.environ.get("SOLC"), shutil.which("solc")]
    cands += sorted(glob.glob(os.path.expanduser(
        f"~/.cache/hardhat-nodejs/compilers*/linux-amd64/solc-linux-amd64-v{VERSION}*")))
    for c in cands:
        if c and os.access(c, os.X_OK):
            return c
    sys.exit("solc bulunamadı: SOLC=/yol/solc python besu/build.py")


def main():
    solc = find_solc()
    std = {
        "language": "Solidity",
        "sources": {f: {"content": (HERE / f).read_text()} for f in SOURCES},
        "settings": {
            # Ağ genesis'i berlinBlock: 0 → PUSH0/MCOPY yok
            "evmVersion": "berlin",
            "optimizer": {"enabled": True, "runs": 200},
            "viaIR": True,
            "outputSelection": {"*": {c: ["abi", "evm.bytecode.object", "evm.deployedBytecode.object"] for c in CONTRACTS}},
        },
    }
    res = json.loads(subprocess.run([solc, "--standard-json"], input=json.dumps(std),
                                    capture_output=True, text=True, check=True).stdout)
    errs = [e for e in res.get("errors", []) if e["severity"] == "error"]
    for e in res.get("errors", []):
        print(e["formattedMessage"], file=sys.stderr)
    if errs:
        sys.exit(1)
    for name in CONTRACTS:
        c = res["contracts"][f"{name}.sol"][name]
        out = {"compiler": f"solc {VERSION}", "evmVersion": "berlin",
               "abi": c["abi"], "bytecode": "0x" + c["evm"]["bytecode"]["object"]}
        if name in RUNTIME:
            out["runtime"] = "0x" + c["evm"]["deployedBytecode"]["object"]
        (HERE / f"{name}.json").write_text(json.dumps(out, indent=1))
        print(f"{name}.json: {len(c['evm']['bytecode']['object']) // 2} bayt bytecode")


if __name__ == "__main__":
    main()
