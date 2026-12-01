"""Tek seferlik kurulum: anahtari uretir, 5 payi dagitir. d hicbir dosyaya yazilmaz."""
import argparse, json, os, time
from pathlib import Path
import tch

ap = argparse.ArgumentParser()
ap.add_argument("--bits", type=int, default=1024, help="RSA modulus boyutu (demo 1024, tez icin 2048)")
ap.add_argument("--n", type=int, default=5)
ap.add_argument("--t", type=int, default=2, help="esik: t+1 onay gerekir")
a = ap.parse_args()

t0 = time.time()
print(f"Anahtar uretiliyor (RSA-{a.bits}, n={a.n}, t={a.t})...")
pk, shares = tch.keygen(a.n, a.t, a.bits)

data = Path(__file__).parent / "data"
(data / "shares").mkdir(parents=True, exist_ok=True)
(data / "pub.json").write_text(json.dumps(pk.to_dict(), indent=2))
for i, s in shares.items():
    f = data / "shares" / f"share_{i}.json"
    f.write_text(json.dumps({"i": i, "s": hex(s)}))
    os.chmod(f, 0o600)
print(f"Tamam ({time.time() - t0:.1f} sn). Pay dosyalari data/shares/ altinda: "
      "gercekte her biri ilgili kurumun sunucusuna gider, burada silinmelidir.")
