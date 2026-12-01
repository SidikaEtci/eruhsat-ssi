"""Eşikli, anahtar ifşası olmayan chameleon hash (Ateniese–de Medeiros, SCN 2004).
Ayrık logaritma tabanlı; trapdoor x, GJKR DKG ile paylaşılır (bkz. dkg.py).
Sadece Python stdlib. Python >= 3.8."""
import hashlib
import secrets
from dataclasses import dataclass, field

# ---------------- Grup: RFC 3526, 2048-bit MODP (p = 2q + 1) ----------------
P = int(
    "FFFFFFFFFFFFFFFFC90FDAA22168C234C4C6628B80DC1CD129024E088A67CC74"
    "020BBEA63B139B22514A08798E3404DDEF9519B3CD3A431B302B0A6DF25F1437"
    "4FE1356D6D51C245E485B576625E7EC6F44C42E9A637ED6B0BFF5CB6F406B7ED"
    "EE386BFB5A899FA5AE9F24117C4B1FE649286651ECE45B3DC2007CB8A163BF05"
    "98DA48361C55D39A69163FA8FD24CF5F83655D23DCA3AD961C62F356208552BB"
    "9ED529077096966D670C354E4ABC9804F1746C08CA18217C32905E462E36CE3B"
    "E39E772C180E86039B2783A2EC07A28FB5C55DF06F4C52C9DE2BCBF695581718"
    "3995497CEA956AE515D2261898FA051015728E5A8AACAA68FFFFFFFFFFFFFFFF", 16)
Q = (P - 1) // 2
G = 4  # q mertebeli alt grubun üreteci (karekök kalanı)


def _hash_to_group(label: str) -> int:
    """Kimsenin log_G'sini bilmediği üreteç: (SHA-256(label) mod p)^2 mod p."""
    return pow(int.from_bytes(hashlib.sha256(label.encode()).digest(), "big") % P, 2, P)


H_PED = _hash_to_group("E-Ruhsat-pedersen-h")  # Pedersen-VSS ikinci üreteci

_RLEN = (Q.bit_length() + 7) // 8


def Hq(m: str, r: int) -> int:
    """H(m, r): SHA-256 → mod q (uzunluk önekli kodlama)."""
    mb = m.encode()
    d = hashlib.sha256(len(mb).to_bytes(8, "big") + mb + (r % Q).to_bytes(_RLEN, "big")).digest()
    return int.from_bytes(d, "big") % Q


def lagrange_at_zero(S, q=Q) -> dict:
    """λ_i (i ∈ S): f(0) = Σ λ_i f(i) mod q."""
    lam = {}
    for i in S:
        num, den = 1, 1
        for j in S:
            if j != i:
                num = num * (-j) % q
                den = den * (i - j) % q
        lam[i] = num * pow(den, -1, q) % q
    return lam


def feldman_eval(A_row, j: int) -> int:
    """Π_k A_k^(j^k) mod p  (= g^{f(j)})."""
    acc = 1
    for k, A in enumerate(A_row):
        acc = acc * pow(A, pow(j, k, Q), P) % P
    return acc


# ---------------- Açık anahtar (DKG çıktısı) ----------------
@dataclass
class PublicKey:
    """DKG'nin açık çıktısı. x için y = g^x; k için aynı yapı K = g^k taşır."""
    y: int
    n: int
    t: int
    qual: list
    A: dict  # i -> [A_i0..A_it] (Feldman, Adım 4)
    _vk: dict = field(default_factory=dict, repr=False, compare=False)

    def vk(self, i: int) -> int:
        """g^{x_i} = Π_{j∈QUAL} Π_k A_jk^{i^k}  (kısmi pay doğrulaması için)."""
        if i not in self._vk:
            acc = 1
            for j in self.qual:
                acc = acc * feldman_eval(self.A[j], i) % P
            self._vk[i] = acc
        return self._vk[i]

    def to_dict(self):
        return {"y": hex(self.y), "n": self.n, "t": self.t, "qual": list(self.qual),
                "A": {str(i): [hex(a) for a in row] for i, row in self.A.items()}}

    @staticmethod
    def from_dict(d):
        return PublicKey(int(d["y"], 16), d["n"], d["t"], list(d["qual"]),
                         {int(i): [int(a, 16) for a in row] for i, row in d["A"].items()})


# ---------------- Chameleon hash ----------------
def _core(pk, m, r, s) -> int:
    return (r - pow(pk.y, Hq(m, r), P) * pow(G, s, P) % P) % Q


def hash_(pk, m: str):
    """Rastgele r, s ∈ Z_q; hsh = (r − (y^e · g^s mod p)) mod q. Döner (hsh, r, s)."""
    r, s = secrets.randbelow(Q), secrets.randbelow(Q)
    return _core(pk, m, r, s), r, s


def verify(pk, m: str, hsh: int, r: int, s: int) -> bool:
    return 0 <= r < Q and 0 <= s < Q and 0 <= hsh < Q and hsh == _core(pk, m, r, s)


# ---------------- Eşikli çakışma (collision) ----------------
def new_r(hsh: int, kpub) -> int:
    """r' = (hsh + (K mod p)) mod q."""
    return (hsh + kpub.y) % Q


def partial_adapt(pk, kpub, i: int, x_i: int, k_i: int, hsh: int, m_new: str) -> dict:
    """Yetkili i'nin kısmi payı: s'_i = k_i − e'·x_i mod q."""
    e = Hq(m_new, new_r(hsh, kpub))
    return {"i": i, "s": hex((k_i - e * x_i) % Q)}


def partial_verify(pk, kpub, share: dict, hsh: int, m_new: str) -> bool:
    """g^{s'_i} == g^{k_i} · (g^{x_i})^{−e'}"""
    try:
        i, s_i = int(share["i"]), int(share["s"], 16)
        if not (1 <= i <= pk.n and 0 <= s_i < Q):
            return False
        e = Hq(m_new, new_r(hsh, kpub))
        return pow(G, s_i, P) == kpub.vk(i) * pow(pk.vk(i), Q - e, P) % P
    except Exception:
        return False


def combine(pk, kpub, shares, hsh: int, m_new: str):
    """>= t+1 geçerli kısmi paydan (r', s') üretir."""
    uniq = {}
    for sh in shares:
        if not partial_verify(pk, kpub, sh, hsh, m_new):
            raise ValueError(f"Gecersiz kismi pay: yetkili {sh.get('i')}")
        uniq[int(sh["i"])] = int(sh["s"], 16)
    if len(uniq) < pk.t + 1:
        raise ValueError(f"Yetersiz onay: {len(uniq)} pay var, en az {pk.t + 1} gerekli")
    S = sorted(uniq)[: pk.t + 1]
    lam = lagrange_at_zero(S)
    s_new = sum(lam[i] * uniq[i] for i in S) % Q
    r_new = new_r(hsh, kpub)
    if not verify(pk, m_new, hsh, r_new, s_new):
        raise ValueError("Birlestirme basarisiz")
    return r_new, s_new
