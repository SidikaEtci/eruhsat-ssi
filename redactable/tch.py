"""Esikli (t-of-n) RSA Chameleon Hash (Wang vd. TCH, Shoup esikli RSA tabanli).
Sadece Python stdlib. Python >= 3.8."""
import hashlib
import math
import secrets
from dataclasses import dataclass

L1 = 128  # ZK kanit hash uzunlugu (bit)

# ---------------- asal uretimi ----------------
_SMALL = [p for p in range(3, 3000) if all(p % q for q in range(2, int(p ** 0.5) + 1))]


def _mr(n, rounds=30):
    if n < 2:
        return False
    for p in [2] + _SMALL[:10]:
        if n % p == 0:
            return n == p
    d, s = n - 1, 0
    while d % 2 == 0:
        d //= 2
        s += 1
    for _ in range(rounds):
        a = secrets.randbelow(n - 3) + 2
        x = pow(a, d, n)
        if x in (1, n - 1):
            continue
        for _ in range(s - 1):
            x = x * x % n
            if x == n - 1:
                break
        else:
            return False
    return True


def safe_prime(bits):
    """p = 2q+1 (p, q asal). Doner (p, q)."""
    while True:
        q = secrets.randbits(bits - 1) | (1 << (bits - 2)) | 1
        p = 2 * q + 1
        if any(q % s == 0 or p % s == 0 for s in _SMALL):
            continue
        if pow(2, q - 1, q) != 1 or pow(2, p - 1, p) != 1:
            continue
        if _mr(q) and _mr(p):
            return p, q


# ---------------- yardimcilar ----------------
@dataclass
class PublicKey:
    N: int
    e: int
    v: int
    vks: list
    n: int
    t: int

    def to_dict(self):
        return {"N": hex(self.N), "e": self.e, "v": hex(self.v),
                "vks": [hex(x) for x in self.vks], "n": self.n, "t": self.t}

    @staticmethod
    def from_dict(d):
        return PublicKey(int(d["N"], 16), d["e"], int(d["v"], 16),
                         [int(x, 16) for x in d["vks"]], d["n"], d["t"])


def _H(pk, m: str) -> int:
    """Full-domain hash: mesaj -> Z_N"""
    need = (pk.N.bit_length() + 7) // 8 + 16
    out, ctr = b"", 0
    while len(out) < need:
        out += hashlib.sha256(ctr.to_bytes(4, "big") + m.encode()).digest()
        ctr += 1
    return int.from_bytes(out, "big") % pk.N


def _hc(*ints) -> int:
    h = hashlib.sha256()
    for x in ints:
        b = x.to_bytes((x.bit_length() + 7) // 8 or 1, "big")
        h.update(len(b).to_bytes(4, "big") + b)
    return int.from_bytes(h.digest()[: L1 // 8], "big")


def _egcd(a, b):
    if b == 0:
        return a, 1, 0
    g, x, y = _egcd(b, a % b)
    return g, y, x - (a // b) * y


def _x(pk, h, m_new):
    return h * pow(_H(pk, m_new), -1, pk.N) % pk.N


# ---------------- 1) Anahtar uretimi (dealer) ----------------
def keygen(n=5, t=2, bits=1024):
    """Doner (pk, {i: s_i}). Ozel us d fonksiyondan disari cikmaz."""
    while True:
        p, p1 = safe_prime(bits // 2)
        q, q1 = safe_prime(bits // 2)
        if p != q:
            break
    N, M = p * q, p1 * q1
    e = 65537
    assert e > n and math.gcd(e, M) == 1
    d = pow(e, -1, M)
    coeffs = [d] + [secrets.randbelow(M) for _ in range(t)]
    shares = {i: sum(c * pow(i, k, M) for k, c in enumerate(coeffs)) % M
              for i in range(1, n + 1)}
    v = secrets.randbelow(N) ** 2 % N
    vks = [pow(v, shares[i], N) for i in range(1, n + 1)]
    return PublicKey(N, e, v, vks, n, t), shares


# ---------------- 2) Chameleon hash ----------------
def hash_(pk, m: str):
    """h = H(m) * r^e mod N. Doner (h, r)."""
    while True:
        r = secrets.randbelow(pk.N - 2) + 2
        if math.gcd(r, pk.N) == 1:
            break
    return _H(pk, m) * pow(r, pk.e, pk.N) % pk.N, r


def verify(pk, m: str, h: int, r: int) -> bool:
    return 1 < r < pk.N and h == _H(pk, m) * pow(r, pk.e, pk.N) % pk.N


# ---------------- 3) Kismi uyarlama (her yetkili) ----------------
def par_adapt(pk, i, s_i, h, m_new):
    """Yetkili i'nin kismi payi + dogruluk kaniti (Fiat-Shamir)."""
    delta = math.factorial(pk.n)
    x = _x(pk, h, m_new)
    xt = pow(x, 4 * delta, pk.N)
    ri = pow(x, 2 * delta * s_i, pk.N)
    rnd = secrets.randbits(pk.N.bit_length() + 2 * L1)
    v1, x1 = pow(pk.v, rnd, pk.N), pow(xt, rnd, pk.N)
    c = _hc(i, pk.v, xt, pk.vks[i - 1], ri * ri % pk.N, v1, x1)
    z = s_i * c + rnd
    return {"i": i, "r": hex(ri), "c": hex(c), "z": hex(z)}


def par_verify(pk, st, h, m_new) -> bool:
    try:
        i, ri, c, z = st["i"], int(st["r"], 16), int(st["c"], 16), int(st["z"], 16)
        delta = math.factorial(pk.n)
        xt = pow(_x(pk, h, m_new), 4 * delta, pk.N)
        vk = pk.vks[i - 1]
        ri2 = ri * ri % pk.N
        v1 = pow(pk.v, z, pk.N) * pow(vk, -c, pk.N) % pk.N
        x1 = pow(xt, z, pk.N) * pow(ri2, -c, pk.N) % pk.N
        return c == _hc(i, pk.v, xt, vk, ri2, v1, x1)
    except Exception:
        return False


# ---------------- 4) Birlestirme (modifier) ----------------
def combine(pk, shares, h, m_new) -> int:
    """>= t+1 gecerli paydan yeni r uretir."""
    if len(shares) < pk.t + 1:
        raise ValueError(f"Yetersiz onay: {len(shares)} pay var, en az {pk.t + 1} gerekli")
    for s in shares:
        if not par_verify(pk, s, h, m_new):
            raise ValueError(f"Gecersiz kismi pay: yetkili {s.get('i')}")
    uniq = {s["i"]: s for s in shares}
    if len(uniq) < pk.t + 1:
        raise ValueError("Ayni yetkiliden tekrarlanan paylar sayilmaz")
    S = sorted(uniq)[: pk.t + 1]
    delta = math.factorial(pk.n)
    w = 1
    for i in S:
        num, den = delta, 1
        for j in S:
            if j != i:
                num *= j
                den *= (j - i)
        lam = num // den
        w = w * pow(int(uniq[i]["r"], 16), 2 * lam, pk.N) % pk.N
    x = _x(pk, h, m_new)
    g, a, b = _egcd(pk.e, 4 * delta * delta)
    assert g == 1
    r_new = pow(x, a, pk.N) * pow(w, b, pk.N) % pk.N
    if not verify(pk, m_new, h, r_new):
        raise ValueError("Birlestirme basarisiz")
    return r_new
