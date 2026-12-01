"""GJKR güvenli DKG (Gennaro–Jarecki–Krawczyk–Rabin 1999, Şekil 2 "Protocol DKG").
Joint-Feldman (Şekil 1) DEĞİL: önce Pedersen-VSS ile taahhüt, sonra Feldman ile y çıkarımı.
Hem trapdoor x hem her redaction için tek kullanımlık k bu modülle üretilir.
Sadece Python stdlib."""
import secrets
import threading
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass

import tch
from tch import P, Q, G, H_PED

# Tur numaraları (her tur bir senkron adım)
R_COMMIT, R_COMPLAIN, R_ANSWER, R_FELDMAN, R_FCOMPLAIN, R_RECON = range(1, 7)


# ---------------- İletişim arayüzleri ----------------
class BroadcastChannel(ABC):
    """Herkesin aynısını gördüğü yayın kanalı (bulletin board; ileride Besu sözleşmesi)."""

    @abstractmethod
    def post(self, session: str, rnd: int, sender: int, payload: dict): ...

    @abstractmethod
    def fetch(self, session: str, rnd: int) -> dict:
        """{sender: payload}; her göndericinin ilk mesajı geçerlidir."""

    def collect(self, session, rnd, expected, timeout) -> dict:
        """expected kümesinin tamamı gelene ya da zaman aşımına kadar bekler."""
        end = time.monotonic() + timeout
        while True:
            got = self.fetch(session, rnd)
            if set(expected) <= set(got) or time.monotonic() >= end:
                return {i: v for i, v in got.items() if i in expected}
            time.sleep(0.02)


class PrivateChannel(ABC):
    """Otoriteler arası noktadan noktaya gizli kanal (gerçekte TLS/mTLS)."""

    @abstractmethod
    def send(self, session: str, rnd: int, sender: int, receiver: int, payload: dict): ...

    @abstractmethod
    def fetch(self, session: str, rnd: int, receiver: int) -> dict: ...

    def collect(self, session, rnd, receiver, expected, timeout) -> dict:
        end = time.monotonic() + timeout
        while True:
            got = self.fetch(session, rnd, receiver)
            if set(expected) <= set(got) or time.monotonic() >= end:
                return {i: v for i, v in got.items() if i in expected}
            time.sleep(0.02)


class MemoryBroadcast(BroadcastChannel):
    """Süreç içi bulletin board (testler için)."""

    def __init__(self):
        self._d, self._lock = {}, threading.Lock()

    def post(self, session, rnd, sender, payload):
        with self._lock:
            self._d.setdefault((session, rnd), {}).setdefault(int(sender), payload)

    def fetch(self, session, rnd):
        with self._lock:
            return dict(self._d.get((session, rnd), {}))


class MemoryPrivate(PrivateChannel):
    """Süreç içi özel kanal (testler için)."""

    def __init__(self):
        self._d, self._lock = {}, threading.Lock()

    def send(self, session, rnd, sender, receiver, payload):
        with self._lock:
            self._d.setdefault((session, rnd, int(receiver)), {}).setdefault(int(sender), payload)

    def fetch(self, session, rnd, receiver):
        with self._lock:
            return dict(self._d.get((session, rnd, int(receiver)), {}))


# ---------------- Yardımcılar ----------------
def _h(x: int) -> str:
    return hex(x)


def _i(x: str) -> int:
    return int(x, 16)


def _poly(coeffs, x):
    return sum(c * pow(x, k, Q) for k, c in enumerate(coeffs)) % Q


def _eq2(C_row, j, s, s2) -> bool:
    """Eq.2: g^{s_ij} h^{s'_ij} == Π_k C_ik^{j^k} mod p"""
    return pow(G, s, P) * pow(H_PED, s2, P) % P == tch.feldman_eval(C_row, j)


def _eq3(A_row, j, s) -> bool:
    """Eq.3: g^{s_ij} == Π_k A_ik^{j^k} mod p"""
    return pow(G, s, P) == tch.feldman_eval(A_row, j)


def _interp_coeffs(points: dict, q=Q):
    """t+1 noktadan polinom katsayıları (Lagrange açılımı)."""
    xs = list(points)
    coeffs = [0] * len(xs)
    for i in xs:
        basis, den = [1], 1  # Π_{j≠i} (z − j)
        for j in xs:
            if j == i:
                continue
            basis = [((basis[k - 1] if k else 0) - j * (basis[k] if k < len(basis) else 0)) % q
                     for k in range(len(basis) + 1)]
            den = den * (i - j) % q
        f = points[i] * pow(den, -1, q) % q
        for k, b in enumerate(basis):
            coeffs[k] = (coeffs[k] + f * b) % q
    return coeffs


@dataclass
class DKGResult:
    x_i: int              # gizli pay (yalnızca bu otoritede kalır)
    xp_i: int             # Pedersen eş-payı x'_i
    pub: tch.PublicKey    # y, QUAL, Feldman A_jk
    disqualified: list    # 1d'de elenenler
    reconstructed: list   # 4c'de z_i'si açıkça kurulanlar


# ---------------- Protokol ----------------
class DKGParty:
    """Bir otoritenin DKG oturumu. Testlerde hile için alt sınıf metotları ezilir."""

    def __init__(self, idx, n, t, session, board: BroadcastChannel, priv: PrivateChannel,
                 timeout=10.0):
        assert 2 * t < n, "GJKR: t < n/2 olmalı"
        self.idx, self.n, self.t, self.session = idx, n, t, session
        self.board, self.priv, self.timeout = board, priv, timeout
        self.all = list(range(1, n + 1))
        self.alive = self.all  # 1. turda sesi çıkmayanlar sonraki turlarda beklenmez

    # ---- hile kancaları (dürüst davranış) ----
    def make_polys(self):
        self.a = [secrets.randbelow(Q) for _ in range(self.t + 1)]
        self.b = [secrets.randbelow(Q) for _ in range(self.t + 1)]

    def share_for(self, j):
        return _poly(self.a, j), _poly(self.b, j)

    def answer_complaints(self, complainers):
        """1c: şikâyet edenlerin paylarını açıkla."""
        return {str(j): [_h(v) for v in self.share_for(j)] for j in complainers}

    def feldman_commitments(self):
        return [pow(G, ak, P) for ak in self.a]

    # ---- yardımcı ----
    def _post(self, rnd, payload):
        self.board.post(self.session, rnd, self.idx, payload)

    def _collect(self, rnd):
        return self.board.collect(self.session, rnd, self.alive, self.timeout)

    # ---- akış ----
    def run(self) -> DKGResult:
        n, t, me = self.n, self.t, self.idx

        # 1a: Pedersen-VSS dağıtımı
        self.make_polys()
        C_mine = [pow(G, a, P) * pow(H_PED, b, P) % P for a, b in zip(self.a, self.b)]
        self._post(R_COMMIT, {"C": [_h(c) for c in C_mine]})
        for j in self.all:
            s, s2 = self.share_for(j)
            self.priv.send(self.session, R_COMMIT, me, j, {"s": _h(s), "s2": _h(s2)})
        bc = self._collect(R_COMMIT)
        self.alive = sorted(bc)
        C = {i: [_i(c) for c in v["C"]] for i, v in bc.items()
             if len(v.get("C", [])) == t + 1}
        pv = self.priv.collect(self.session, R_COMMIT, me, list(C), self.timeout)
        recv = {i: (_i(v["s"]), _i(v["s2"])) for i, v in pv.items()}

        # 1b: Eq.2 kontrolü, şikâyet
        bad = [i for i in C if i not in recv or not _eq2(C[i], me, *recv[i])]
        self._post(R_COMPLAIN, {"against": bad})
        compl = {i: set() for i in C}
        for j, v in self._collect(R_COMPLAIN).items():
            for i in v.get("against", []):
                if i in compl:
                    compl[i].add(j)

        # 1c: şikâyete cevap
        self._post(R_ANSWER, {"answers": self.answer_complaints(sorted(compl.get(me, ())))})
        answers = self._collect(R_ANSWER)

        # 1d: diskalifiye
        disq = set(i for i in self.all if i not in C)
        for i, js in compl.items():
            if len(js) > t:
                disq.add(i)
                continue
            ans = answers.get(i, {}).get("answers", {})
            for j in js:
                a = ans.get(str(j))
                if a is None or not _eq2(C[i], j, _i(a[0]), _i(a[1])):
                    disq.add(i)
                    break
                if j == me:  # açıklanan doğru payı kullan
                    recv[i] = (_i(a[0]), _i(a[1]))

        # 2: QUAL
        qual = sorted(i for i in self.all if i not in disq)

        # 3: paylar
        x_i = sum(recv[i][0] for i in qual) % Q
        xp_i = sum(recv[i][1] for i in qual) % Q

        # 4a: Feldman yayını
        mine = self.feldman_commitments() if me in qual else []
        self._post(R_FELDMAN, {"A": [_h(a) for a in mine]})
        fb = self._collect(R_FELDMAN)
        A = {i: [_i(a) for a in fb[i]["A"]] for i in qual
             if i in fb and len(fb[i].get("A", [])) == t + 1}

        # 4b: Eq.3 kontrolü; şikâyet = Eq.2'yi sağlayıp Eq.3'ü sağlamayan pay
        fcomp = {str(i): [_h(recv[i][0]), _h(recv[i][1])]
                 for i in qual if i in A and not _eq3(A[i], me, recv[i][0])}
        self._post(R_FCOMPLAIN, {"complaints": fcomp})
        fc = self._collect(R_FCOMPLAIN)
        need_recon = set(i for i in qual if i not in A)
        for j, v in fc.items():
            for i_s, (s, s2) in v.get("complaints", {}).items():
                i = int(i_s)
                if i in A and _eq2(C[i], j, _i(s), _i(s2)) and not _eq3(A[i], j, _i(s)):
                    need_recon.add(i)

        # 4c: z_i'yi paylardan açıkça yeniden kur (Pedersen-VSS reconstruction)
        if need_recon:
            self._post(R_RECON, {"shares": {str(i): [_h(recv[i][0]), _h(recv[i][1])]
                                            for i in sorted(need_recon)}})
            rc = self._collect(R_RECON)
            for i in sorted(need_recon):
                pts = {}
                for j, v in rc.items():
                    sh = v.get("shares", {}).get(str(i))
                    if sh and _eq2(C[i], j, _i(sh[0]), _i(sh[1])):
                        pts[j] = _i(sh[0])
                if len(pts) < t + 1:
                    raise RuntimeError(f"Oturum {self.session}: z_{i} yeniden kurulamadı")
                coeffs = _interp_coeffs(dict(list(pts.items())[: t + 1]))
                A[i] = [pow(G, c, P) for c in coeffs]  # A_i0 = y_i = g^{z_i}

        y = 1
        for i in qual:
            y = y * A[i][0] % P
        pub = tch.PublicKey(y, n, t, qual, {i: A[i] for i in qual})
        return DKGResult(x_i, xp_i, pub, sorted(disq), sorted(need_recon))


def run_local(n=5, t=2, session="x", party_cls=None, timeout=5.0):
    """Tüm otoriteleri süreç içinde (thread) çalıştırır. YALNIZCA TEST İÇİN."""
    board, priv = MemoryBroadcast(), MemoryPrivate()
    party_cls = party_cls or {}
    out, errs = {}, []

    def go(i):
        try:
            cls = party_cls.get(i, DKGParty)
            out[i] = cls(i, n, t, session, board, priv, timeout).run()
        except Exception as e:  # pragma: no cover
            errs.append(e)

    ths = [threading.Thread(target=go, args=(i,)) for i in range(1, n + 1)]
    for th in ths:
        th.start()
    for th in ths:
        th.join()
    if errs:
        raise errs[0]
    return out
