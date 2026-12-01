"""TPCH testleri: redaction için hem 3/5 otorite hem politikaya uyan kullanıcı gerekir."""
import pytest

import abe
import dkg
import tch
import tpch
from attr_authority import DEFAULT_POLICY, AttributeAuthority, keygen_msg

M_OLD = "ruhsat: YANLIS ADRES"
M_NEW = "ruhsat: Ardicli Mah."


@pytest.fixture(scope="module")
def env():
    xr = dkg.run_local(session="x")
    pk = xr[1].pub
    aa = AttributeAuthority()  # bellekte, dosya yazmaz
    users = {}
    for uid in ("ayse.yilmaz", "mehmet.kaya", "zeynep.demir"):
        u, sig = tpch.user_setup(uid)
        aa.register(uid, u.pk, sig)
        users[uid] = (u, aa.ukeygen(uid, tpch.sign(u, keygen_msg(uid))))
    rec = tpch.hash_(pk, aa.mpk, DEFAULT_POLICY, M_OLD, users["ayse.yilmaz"][0])
    return pk, xr, aa, users, rec


def _shares(pk, xr, rec, ids, session):
    kr = dkg.run_local(session=session)
    kpub = kr[1].pub
    h1 = int(rec["h1"], 16)
    return kpub, [tch.partial_adapt(pk, kpub, i, xr[i].x_i, kr[i].x_i, h1, M_NEW) for i in ids]


def test_abe_policy():
    mpk, msk = abe.setup()
    ct = abe.encrypt(mpk, "A and (B or C)", b"gizli")
    assert abe.decrypt(mpk, abe.keygen(msk, ["A", "C"]), ct) == b"gizli"
    with pytest.raises(abe.PolicyNotSatisfied):
        abe.decrypt(mpk, abe.keygen(msk, ["B", "C"]), ct)


def test_abe_collusion_resistance():
    """İki kullanıcı anahtar bileşenlerini birleştirerek politikayı aşamaz."""
    mpk, msk = abe.setup()
    ct = abe.encrypt(mpk, "A and B", b"gizli")
    ka, kb = abe.keygen(msk, ["A"]), abe.keygen(msk, ["B"])
    mix = {**ka, "attrs": ["A", "B"], "K": {**ka["K"], **kb["K"]}}
    with pytest.raises(ValueError, match="MAC"):
        abe.decrypt(mpk, mix, ct)


def test_hash_verify(env):
    pk, _, aa, users, rec = env
    ayse = users["ayse.yilmaz"][0]
    assert tpch.verify(pk, rec, M_OLD, ayse.pk)
    assert not tpch.verify(pk, rec, M_NEW, ayse.pk)
    assert not tpch.verify(pk, rec, M_OLD, users["mehmet.kaya"][0].pk)  # yanlış imzalayan


def test_redaction_needs_both(env):
    """Politikaya uyan kullanıcı + 3/5 → başarılı; h1 ve h2 sabit, yeni imza değiştirenin."""
    pk, xr, aa, users, rec = env
    zeynep, key = users["zeynep.demir"]
    kpub, sh = _shares(pk, xr, rec, (1, 3, 5), "k-ok")
    new = tpch.adapt(pk, kpub, aa.mpk, rec, M_NEW, sh, key, zeynep)
    assert (new["h1"], new["h2"]) == (rec["h1"], rec["h2"])
    assert tpch.link_hash(new) == tpch.link_hash(rec)
    assert tpch.verify(pk, new, M_NEW, zeynep.pk)


def test_policy_not_satisfied(env):
    """3/5 onay olsa bile politikaya uymayan kullanıcı değiştiremez."""
    pk, xr, aa, users, rec = env
    mehmet, key = users["mehmet.kaya"]
    kpub, sh = _shares(pk, xr, rec, (1, 2, 3, 4, 5), "k-pol")
    with pytest.raises(abe.PolicyNotSatisfied):
        tpch.adapt(pk, kpub, aa.mpk, rec, M_NEW, sh, key, mehmet)


def test_threshold_not_met(env):
    """Politikaya uyan kullanıcı 2/5 onayla değiştiremez."""
    pk, xr, aa, users, rec = env
    ayse, key = users["ayse.yilmaz"]
    kpub, sh = _shares(pk, xr, rec, (1, 2), "k-thr")
    with pytest.raises(ValueError, match="Yetersiz"):
        tpch.adapt(pk, kpub, aa.mpk, rec, M_NEW, sh, key, ayse)


def test_authorities_alone_cannot_redact(env):
    """5/5 otorite (ABE anahtarı olmadan) yalnızca h1'i çakıştırır; h2 tutmaz."""
    pk, xr, aa, users, rec = env
    kpub, sh = _shares(pk, xr, rec, (1, 2, 3), "k-auth")
    r1, s1 = tch.combine(pk, kpub, sh, int(rec["h1"], 16), M_NEW)
    forged = {**rec, "r1": hex(r1), "s1": hex(s1)}
    ayse = users["ayse.yilmaz"][0]
    forged["sig"] = tpch.sign(ayse, tpch._sig_msg(M_NEW, forged))
    assert not tpch.verify(pk, forged, M_NEW, ayse.pk)


def test_aa_rejects_bad_registration():
    aa = AttributeAuthority()
    u, sig = tpch.user_setup("ayse.yilmaz")
    other, _ = tpch.user_setup("ayse.yilmaz")
    with pytest.raises(PermissionError):
        aa.register("ayse.yilmaz", other.pk, sig)  # imza başka anahtara ait
    with pytest.raises(PermissionError):
        aa.register("yabanci", u.pk, sig)
    aa.register("ayse.yilmaz", u.pk, sig)
    with pytest.raises(PermissionError):
        aa.ukeygen("ayse.yilmaz", tpch.sign(other, keygen_msg("ayse.yilmaz")))
