"""GJKR DKG testleri (1–3). Süreç içi kanallarla, 5 otorite, t=2."""
import dkg
import tch
from tch import G, P, Q


def recover(res, S):
    """Yalnızca test: x'i t+1 paydan kur."""
    lam = tch.lagrange_at_zero(S)
    return sum(lam[i] * res[i].x_i for i in S) % Q


def assert_consistent(res):
    pubs = [r.pub for r in res.values()]
    assert all(p.y == pubs[0].y and p.qual == pubs[0].qual for p in pubs)
    y = pubs[0].y
    assert pow(G, recover(res, [1, 2, 3]), P) == y
    assert recover(res, [1, 2, 3]) == recover(res, [2, 4, 5])
    for i in res:  # g^{x_i} Feldman değerlerinden doğru hesaplanıyor
        assert pubs[0].vk(i) == pow(G, res[i].x_i, P)
    return pubs[0]


# 1) Dürüst çalışma
def test_honest_run():
    res = dkg.run_local()
    pub = assert_consistent(res)
    assert pub.qual == [1, 2, 3, 4, 5]


# 2) Hileli dağıtıcı: otorite 1, otorite 3'e yanlış pay yollar
class WrongShareTo3(dkg.DKGParty):
    def share_for(self, j):
        s, s2 = super().share_for(j)
        return ((s + 1) % Q, s2) if j == 3 else (s, s2)


class AnswersCorrectly(WrongShareTo3):
    def answer_complaints(self, complainers):  # 1c'de DOĞRU payı açıklar
        return {str(j): [hex(dkg._poly(self.a, j)), hex(dkg._poly(self.b, j))]
                for j in complainers}


class DoesNotAnswer(WrongShareTo3):
    def answer_complaints(self, complainers):
        return {}


def test_cheating_dealer_answers_stays_in_qual():
    res = dkg.run_local(party_cls={1: AnswersCorrectly})
    pub = assert_consistent(res)
    assert pub.qual == [1, 2, 3, 4, 5]


def test_cheating_dealer_silent_is_disqualified():
    res = dkg.run_local(party_cls={1: DoesNotAnswer})
    pub = assert_consistent(res)
    assert pub.qual == [2, 3, 4, 5]
    assert res[2].disqualified == [1]


# 3) Adım 4 hilesi: otorite 2 yanlış A_ik yayınlar → z_2 açıkça kurulur
class WrongFeldman(dkg.DKGParty):
    def feldman_commitments(self):
        A = super().feldman_commitments()
        A[0] = A[0] * G % P
        return A


def test_wrong_feldman_reconstructed():
    res = dkg.run_local(party_cls={2: WrongFeldman})
    pub = assert_consistent(res)  # y yine g^x
    assert pub.qual == [1, 2, 3, 4, 5]
    assert res[1].reconstructed == [2]


# Ek: kapalı otorite (hiç mesaj atmaz) → elenir, kalan 4 ile anahtar kurulur
class Offline(dkg.DKGParty):
    def run(self):
        return None


def test_offline_party_disqualified():
    res = dkg.run_local(party_cls={4: Offline}, timeout=1.0)
    res = {i: r for i, r in res.items() if r is not None}
    pubs = [r.pub for r in res.values()]
    assert all(p.y == pubs[0].y and p.qual == [1, 2, 3, 5] for p in pubs)
    assert pow(G, recover(res, [1, 3, 5]), P) == pubs[0].y
