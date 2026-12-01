"""Chameleon hash + eşikli redaction testleri (4–6)."""
import pytest

import dkg
import tch
from tch import G, P, Q


@pytest.fixture(scope="module")
def setup():
    xr = dkg.run_local(session="x")
    kr = dkg.run_local(session="k-1")
    pk, kpub = xr[1].pub, kr[1].pub
    m, m_new = "ruhsat: YANLIS ADRES", "ruhsat: Ardicli Mah."
    hsh, r, s = tch.hash_(pk, m)
    shares = {i: tch.partial_adapt(pk, kpub, i, xr[i].x_i, kr[i].x_i, hsh, m_new) for i in xr}
    return pk, kpub, xr, kr, m, m_new, hsh, r, s, shares


def test_hash_verify(setup):
    pk, _, _, _, m, m_new, hsh, r, s, _ = setup
    assert tch.verify(pk, m, hsh, r, s)
    assert not tch.verify(pk, m_new, hsh, r, s)


# 4) 3/5 onay yeter, 2/5 yetmez
def test_redaction_threshold(setup):
    pk, kpub, _, _, m, m_new, hsh, r, s, shares = setup
    r2, s2 = tch.combine(pk, kpub, [shares[1], shares[3], shares[5]], hsh, m_new)
    assert tch.verify(pk, m_new, hsh, r2, s2)
    assert tch.verify(pk, m, hsh, r, s)  # eski kayıt da hâlâ geçerli (çakışma)
    with pytest.raises(ValueError, match="Yetersiz"):
        tch.combine(pk, kpub, [shares[1], shares[2]], hsh, m_new)
    with pytest.raises(ValueError, match="Yetersiz"):  # tekrar eden pay sayılmaz
        tch.combine(pk, kpub, [shares[1], shares[2], shares[2]], hsh, m_new)


# 5) Yanlış kısmi pay partial_verify'dan geçmez
def test_wrong_partial_rejected(setup):
    pk, kpub, _, _, _, m_new, hsh, _, _, shares = setup
    for i in shares:
        assert tch.partial_verify(pk, kpub, shares[i], hsh, m_new)
    bad = {"i": 2, "s": hex((int(shares[2]["s"], 16) + 1) % Q)}
    assert not tch.partial_verify(pk, kpub, bad, hsh, m_new)
    assert not tch.partial_verify(pk, kpub, {**shares[2], "i": 3}, hsh, m_new)
    assert not tch.partial_verify(pk, kpub, shares[2], hsh, m_new + "x")
    with pytest.raises(ValueError, match="Gecersiz"):
        tch.combine(pk, kpub, [shares[1], bad, shares[4]], hsh, m_new)


# 6) Anahtar ifşası yok
def test_no_key_exposure(setup):
    """Krawczyk–Rabin CH'de (g^m h^r) tek bir çakışma x = (m−m')/(r'−r) verir.
    Ateniese–de Medeiros'ta çakışma bir Schnorr imzası (e', s') gibidir: s' = k − e'x.
    Her çakışmada k taze (yeni DKG oturumu) olduğundan, iki çakışma gören biri
    2 denklem / 3 bilinmeyen (x, k1, k2) elde eder; x'i bulmak DLog çözmeyi gerektirir.
    (Aynı k iki kez kullanılırsa x = (s1−s2)/(e2−e1) sızar; bu yüzden k tek kullanımlık.)
    Aşağıda bu 'naif' saldırının taze k ile başarısız olduğu gösterilir."""
    pk, kpub, xr, kr, m, m_new, hsh, _, _, shares = setup
    r1, s1 = tch.combine(pk, kpub, [shares[i] for i in (1, 2, 3)], hsh, m_new)
    kr2 = dkg.run_local(session="k-2")
    kpub2 = kr2[1].pub
    m3 = "ruhsat: ucuncu surum"
    sh2 = [tch.partial_adapt(pk, kpub2, i, xr[i].x_i, kr2[i].x_i, hsh, m3) for i in (2, 4, 5)]
    r2, s2 = tch.combine(pk, kpub2, sh2, hsh, m3)
    assert tch.verify(pk, m_new, hsh, r1, s1) and tch.verify(pk, m3, hsh, r2, s2)
    e1, e2 = tch.Hq(m_new, r1), tch.Hq(m3, r2)
    guess = (s1 - s2) * pow(e2 - e1, -1, Q) % Q
    assert pow(G, guess, P) != pk.y
