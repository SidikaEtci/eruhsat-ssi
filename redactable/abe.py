"""FAME CP-ABE (Agrawal–Chase, CCS 2017), k=2, BLS12-381 üzerinde.
Wang vd. (TDSC 2025) TPCH'de geçici trapdoor'u bu şemayla şifreler. Pairing için py_ecc (saf Python).
Hibrit: rastgele GT elemanı M → SHA-256 → XOR akış şifresi + HMAC (şifrele-sonra-MAC).
Not: Makaledeki IND-CCA2 varyantı (Fujisaki–Okamoto) yerine KEM+DEM kullanıldı; prototip içindir.
Politika: öznitelik, and, or, parantez. Örn: "(BELEDIYE and DUZELTME_YETKILISI) or KVK"."""
import hashlib
import hmac
import json
import re
import secrets
from functools import lru_cache

from py_ecc.bls.hash_to_curve import hash_to_G1
from py_ecc.bls.point_compression import compress_G1, compress_G2, decompress_G1, decompress_G2
from py_ecc.fields import optimized_bls12_381_FQ12 as FQ12
from py_ecc.optimized_bls12_381 import (G1, G2, Z1, add, curve_order as R, final_exponentiate,
                                        multiply, neg, pairing)

K = 2  # FAME: k=2 (DLIN), anahtar/şifre metni bileşenleri k+1 = 3
DST = b"E-RUHSAT-FAME-H2G1"


class PolicyNotSatisfied(PermissionError):
    """Kullanıcının öznitelikleri politikayı sağlamıyor."""


def _rand() -> int:
    return 1 + secrets.randbelow(R - 1)


@lru_cache(maxsize=4096)
def _H(label: str):
    """Rastgele kâhin H: {0,1}* → G1 (log'u bilinmeyen nokta)."""
    return hash_to_G1(label.encode(), DST, hashlib.sha256)


def _msm(pairs):
    """Σ k_i·P_i (G1 veya G2)."""
    acc = None
    for P, k in pairs:
        k %= R
        if k:
            T = multiply(P, k)
            acc = T if acc is None else add(acc, T)
    return acc if acc is not None else Z1


# ---------------- Politika → MSP (Lewko–Waters) ----------------
_TOK = re.compile(r"\s*(\(|\)|[A-Za-z0-9_]+)")


def parse(policy: str):
    """Ağaç: ("attr", AD) | ("and", sol, sağ) | ("or", sol, sağ)."""
    toks, pos = [], 0
    policy = policy.strip()
    while pos < len(policy):
        mt = _TOK.match(policy, pos)
        if not mt:
            raise ValueError(f"Politika çözümlenemedi: {policy[pos:]!r}")
        toks.append(mt.group(1))
        pos = mt.end()
    it = iter(toks + [None])
    cur = [next(it)]

    def eat():
        t, cur[0] = cur[0], next(it)
        return t

    def factor():
        t = eat()
        if t == "(":
            node = expr()
            if eat() != ")":
                raise ValueError("Politika: ')' eksik")
            return node
        if t is None or t in (")",) or t.lower() in ("and", "or"):
            raise ValueError(f"Politika: beklenmeyen {t!r}")
        return ("attr", t.upper())

    def term():
        node = factor()
        while cur[0] is not None and cur[0].lower() == "and":
            eat()
            node = ("and", node, factor())
        return node

    def expr():
        node = term()
        while cur[0] is not None and cur[0].lower() == "or":
            eat()
            node = ("or", node, term())
        return node

    tree = expr()
    if cur[0] is not None:
        raise ValueError(f"Politika: fazladan {cur[0]!r}")
    return tree


def msp(tree):
    """Lewko–Waters: her yaprak bir satır. Döner (satırlar{öznitelik: vektör}, sütun sayısı).
    Seçilen yaprakların satır toplamı (1,0,...,0) olur; katsayılar hep 1."""
    rows, c = {}, [1]

    def walk(node, v):
        if node[0] == "attr":
            if node[1] in rows:
                raise ValueError(f"Politikada tekrar eden öznitelik: {node[1]}")
            rows[node[1]] = v
        elif node[0] == "or":
            walk(node[1], v)
            walk(node[2], v)
        else:  # and
            v = v + [0] * (c[0] - len(v))
            left, right = v + [1], [0] * c[0] + [-1]
            c[0] += 1
            walk(node[1], left)
            walk(node[2], right)

    walk(tree, [1])
    return {a: v + [0] * (c[0] - len(v)) for a, v in rows.items()}, c[0]


def satisfy(tree, attrs):
    """Politikayı sağlayan en küçük yaprak kümesi (yoksa None)."""
    if tree[0] == "attr":
        return [tree[1]] if tree[1] in attrs else None
    a, b = satisfy(tree[1], attrs), satisfy(tree[2], attrs)
    if tree[0] == "and":
        return a + b if a is not None and b is not None else None
    cands = [x for x in (a, b) if x is not None]
    return min(cands, key=len) if cands else None


# ---------------- FAME ----------------
def setup():
    """Döner (mpk, msk)."""
    a = [_rand() for _ in range(K)]
    b = [_rand() for _ in range(K)]
    d = [_rand() for _ in range(K + 1)]
    e_gh = pairing(G2, G1)
    mpk = {"h_A": [multiply(G2, a[i]) for i in range(K)] + [G2],
           "e_gh_kA": [e_gh ** ((d[i] * a[i] + d[K]) % R) for i in range(K)]}
    msk = {"g_k": [multiply(G1, x) for x in d], "A": a, "B": b}
    return mpk, msk


def keygen(msk, attrs):
    """Kullanıcı anahtarı sk_{uid,A}. attrs: öznitelik listesi."""
    attrs = sorted({x.upper() for x in attrs})
    r = [_rand() for _ in range(K)]
    Br = [msk["B"][i] * r[i] % R for i in range(K)] + [sum(r) % R]
    inv_a = [pow(x, -1, R) for x in msk["A"]]
    key_K = {}
    for attr in attrs:
        sig = _rand()
        comp = [_msm([(_H(f"{attr}|{l}|{t}"), Br[l] * inv_a[t]) for l in range(K + 1)]
                     + [(G1, sig * inv_a[t])]) for t in range(K)]
        key_K[attr] = comp + [multiply(G1, (-sig) % R)]
    sigma = _rand()
    Kp = [add(msk["g_k"][t], _msm([(_H(f"0|1|{l}|{t}"), Br[l] * inv_a[t]) for l in range(K + 1)]
                                  + [(G1, sigma * inv_a[t])])) for t in range(K)]
    Kp.append(add(msk["g_k"][K], multiply(G1, (-sigma) % R)))
    return {"attrs": attrs, "K0": [multiply(G2, x) for x in Br], "K": key_K, "Kp": Kp}


def _kdf(M, policy: str):
    seed = hashlib.sha256(b"FAME-KEM|" + json.dumps([int(c) for c in M.coeffs]).encode()
                          + b"|" + policy.encode()).digest()
    return (hashlib.sha256(seed + b"|enc").digest(), hashlib.sha256(seed + b"|mac").digest())


def _stream(key: bytes, n: int) -> bytes:
    out = b"".join(hashlib.sha256(key + i.to_bytes(4, "big")).digest() for i in range((n + 31) // 32))
    return out[:n]


def encrypt(mpk, policy: str, payload: bytes):
    rows, ncols = msp(parse(policy))
    s = [_rand() for _ in range(K)]
    h_A = mpk["h_A"]
    C0 = [multiply(h_A[i], s[i]) for i in range(K)] + [multiply(h_A[K], sum(s) % R)]
    C = {}
    for attr, row in rows.items():
        C[attr] = [_msm([(_msm([(_H(f"{attr}|{l}|{t}"), 1)]
                              + [(_H(f"0|{j + 1}|{l}|{t}"), row[j]) for j in range(ncols) if row[j]]),
                          s[t]) for t in range(K)]) for l in range(K + 1)]
    M = mpk["e_gh_kA"][0] ** _rand()  # rastgele GT elemanı (KEM anahtarı)
    Cp = M
    for i in range(K):
        Cp = Cp * mpk["e_gh_kA"][i] ** s[i]
    k_enc, k_mac = _kdf(M, policy)
    body = bytes(x ^ y for x, y in zip(payload, _stream(k_enc, len(payload))))
    tag = hmac.new(k_mac, policy.encode() + b"|" + body, hashlib.sha256).digest()
    return {"policy": policy, "C0": C0, "C": C, "Cp": Cp, "body": body, "tag": tag}


def decrypt(mpk, key, ct) -> bytes:
    leaves = satisfy(parse(ct["policy"]), set(key["attrs"]))
    if leaves is None:
        raise PolicyNotSatisfied(f"Öznitelikler {key['attrs']} politikayı sağlamıyor: {ct['policy']}")
    f = FQ12.one()
    for i in range(K + 1):
        prod_H = _msm([(key["K"][a][i], 1) for a in leaves])
        prod_G = _msm([(ct["C"][a][i], 1) for a in leaves])
        f = f * pairing(key["K0"][i], prod_G, final_exponentiate=False)
        f = f * pairing(ct["C0"][i], neg(add(key["Kp"][i], prod_H)), final_exponentiate=False)
    M = ct["Cp"] * final_exponentiate(f)
    k_enc, k_mac = _kdf(M, ct["policy"])
    want = hmac.new(k_mac, ct["policy"].encode() + b"|" + ct["body"], hashlib.sha256).digest()
    if not hmac.compare_digest(want, ct["tag"]):
        raise ValueError("ABE şifre metni bozuk (MAC tutmadı)")
    return bytes(x ^ y for x, y in zip(ct["body"], _stream(k_enc, len(ct["body"]))))


# ---------------- JSON serileştirme ----------------
def _g1(P):
    return hex(compress_G1(P))


def _g2(P):
    return [hex(x) for x in compress_G2(P)]


def _gt(x):
    return [hex(int(c)) for c in x.coeffs]


def _G1(s):
    return decompress_G1(int(s, 16))


def _G2(s):
    return decompress_G2((int(s[0], 16), int(s[1], 16)))


def _GT(s):
    return FQ12([int(c, 16) for c in s])


def mpk_to_dict(m):
    return {"h_A": [_g2(P) for P in m["h_A"]], "e_gh_kA": [_gt(x) for x in m["e_gh_kA"]]}


def mpk_from_dict(d):
    return {"h_A": [_G2(s) for s in d["h_A"]], "e_gh_kA": [_GT(s) for s in d["e_gh_kA"]]}


def msk_to_dict(m):
    return {"g_k": [_g1(P) for P in m["g_k"]], "A": [hex(x) for x in m["A"]], "B": [hex(x) for x in m["B"]]}


def msk_from_dict(d):
    return {"g_k": [_G1(s) for s in d["g_k"]], "A": [int(x, 16) for x in d["A"]],
            "B": [int(x, 16) for x in d["B"]]}


def key_to_dict(k):
    return {"attrs": k["attrs"], "K0": [_g2(P) for P in k["K0"]], "Kp": [_g1(P) for P in k["Kp"]],
            "K": {a: [_g1(P) for P in v] for a, v in k["K"].items()}}


def key_from_dict(d):
    return {"attrs": d["attrs"], "K0": [_G2(s) for s in d["K0"]], "Kp": [_G1(s) for s in d["Kp"]],
            "K": {a: [_G1(s) for s in v] for a, v in d["K"].items()}}


def ct_to_dict(c):
    return {"policy": c["policy"], "C0": [_g2(P) for P in c["C0"]],
            "C": {a: [_g1(P) for P in v] for a, v in c["C"].items()},
            "Cp": _gt(c["Cp"]), "body": c["body"].hex(), "tag": c["tag"].hex()}


def ct_from_dict(d):
    return {"policy": d["policy"], "C0": [_G2(s) for s in d["C0"]],
            "C": {a: [_G1(s) for s in v] for a, v in d["C"].items()},
            "Cp": _GT(d["Cp"]), "body": bytes.fromhex(d["body"]), "tag": bytes.fromhex(d["tag"])}
