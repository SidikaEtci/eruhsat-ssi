"""GJKR DKG senaryoları, süreç içinde (bellek içi kanallarla). Servis gerekmez.
Calistir: python redactable/demo_dkg.py [durust|hileli_cevapli|hileli_sessiz|yanlis_feldman|kapali|hepsi]
Web demosu (demo_web.py) da aynı simulate() fonksiyonunu kullanır."""
import sys
import threading

import dkg
from dkg import (R_ANSWER, R_COMMIT, R_COMPLAIN, R_FCOMPLAIN, R_FELDMAN, R_RECON)
from tch import G, P, Q


# ---------------- Hileli otoriteler (testlerdekiyle aynı davranış) ----------------
class WrongShareTo3(dkg.DKGParty):
    """3'e yanlış pay yollar."""
    def share_for(self, j):
        s, s2 = super().share_for(j)
        return ((s + 1) % Q, s2) if j == 3 else (s, s2)


class AnswersCorrectly(WrongShareTo3):
    """Şikâyet gelince doğru payı açıklar."""
    def answer_complaints(self, complainers):
        return {str(j): [hex(dkg._poly(self.a, j)), hex(dkg._poly(self.b, j))] for j in complainers}


class DoesNotAnswer(WrongShareTo3):
    """Şikâyete cevap vermez."""
    def answer_complaints(self, complainers):
        return {}


class WrongFeldman(dkg.DKGParty):
    """Adım 4'te yanlış A_i0 yayınlar."""
    def feldman_commitments(self):
        A = super().feldman_commitments()
        A[0] = A[0] * G % P
        return A


class Offline(dkg.DKGParty):
    """Hiç mesaj atmaz."""
    def run(self):
        return None


SCENARIOS = {
    "durust": ("Dürüst çalışma", {},
               "5 otorite de kurallara uyar; kimse şikâyet etmez, hepsi QUAL'a girer."),
    "hileli_cevapli": ("Hileli dağıtıcı, şikâyete doğru cevap verir", {1: AnswersCorrectly},
                       "Otorite 1, otorite 3'e yanlış pay yollar. 3 şikâyet eder (1b). "
                       "1 doğru payı panoda açıklar (1c), bu yüzden elenmez."),
    "hileli_sessiz": ("Hileli dağıtıcı, şikâyete cevap vermez", {1: DoesNotAnswer},
                      "Otorite 1, otorite 3'e yanlış pay yollar ve şikâyete cevap vermez. "
                      "1d'de diskalifiye edilir; anahtar kalan 4 otoriteyle kurulur."),
    "yanlis_feldman": ("Adım 4'te yanlış Feldman taahhüdü", {2: WrongFeldman},
                       "Otorite 2, Pedersen aşamasını dürüst geçer ama Adım 4'te yanlış A_20 yayınlar. "
                       "Diğerleri şikâyet eder, z_2 paylardan açıkça kurulur; y yine doğru çıkar."),
    "kapali": ("Kapalı otorite", {4: Offline},
               "Otorite 4 hiç mesaj atmaz. İlk turdan sonra beklenmez; anahtar 1, 2, 3, 5 ile kurulur."),
}

_short = lambda v: hex(v)[:14] + "..."


def simulate(name: str, timeout: float = 1.0) -> dict:
    """Senaryoyu çalıştırır; tur tur ne olduğunu ve sonucu döndürür."""
    title, cls, explain = SCENARIOS[name]
    board, priv = dkg.MemoryBroadcast(), dkg.MemoryPrivate()
    out = {}

    def go(i):
        out[i] = cls.get(i, dkg.DKGParty)(i, 5, 2, "x", board, priv, timeout).run()

    ths = [threading.Thread(target=go, args=(i,)) for i in range(1, 6)]
    for th in ths:
        th.start()
    for th in ths:
        th.join()
    res = {i: r for i, r in out.items() if r is not None}
    rnd = lambda r: board.fetch("x", r)

    complaints = {j: v.get("against", []) for j, v in sorted(rnd(R_COMPLAIN).items()) if v.get("against")}
    answers = {i: sorted(int(j) for j in v.get("answers", {})) for i, v in rnd(R_ANSWER).items()
               if v.get("answers")}
    fcompl = {j: [i for i in sorted(int(k) for k in v.get("complaints", {})) if i != j]
              for j, v in sorted(rnd(R_FCOMPLAIN).items())}
    fcompl = {j: v for j, v in fcompl.items() if v}
    any_r = next(iter(res.values()))
    steps = [
        {"step": "1a", "title": "Pedersen-VSS: taahhüt yayını + gizli paylar",
         "detail": f"Panoya C_ik yazanlar: {sorted(rnd(R_COMMIT))}"},
        {"step": "1b", "title": "Eq. 2 kontrolü, şikâyetler",
         "detail": "; ".join(f"{j} → {a} hakkında şikâyet" for j, a in complaints.items()) or "Şikâyet yok"},
        {"step": "1c", "title": "Şikâyete cevap (payı açıklama)",
         "detail": "; ".join(f"{i}, {js} için payını açıkladı" for i, js in answers.items())
                   or ("Cevap gelmedi" if complaints else "Gerek yok")},
        {"step": "1d-2", "title": "Diskalifiye ve QUAL",
         "detail": f"Elenen: {any_r.disqualified or 'yok'} · QUAL = {any_r.pub.qual}"},
        {"step": "4a", "title": "Feldman yayını A_ik = g^a_ik",
         "detail": f"Yayınlayanlar: {sorted(i for i, v in rnd(R_FELDMAN).items() if v.get('A'))}"},
        {"step": "4b", "title": "Eq. 3 kontrolü",
         "detail": "; ".join(f"{j} → {i} hakkında şikâyet" for j, i in fcompl.items()) or "Şikâyet yok"},
        {"step": "4c", "title": "z_i'nin açıkça yeniden kurulması",
         "detail": f"Yeniden kurulan: {any_r.reconstructed}" if any_r.reconstructed else "Gerek yok"},
    ]
    for st in steps:  # dikkat çekilecek adımlar (şikâyet, eleme, yeniden kurma, eksik otorite)
        st["alert"] = (st["step"] in ("1b", "1c", "4b", "4c") and st["detail"] not in ("Şikâyet yok", "Gerek yok")) \
            or (st["step"] in ("1a", "4a") and "[1, 2, 3, 4, 5]" not in st["detail"]) \
            or (st["step"] == "1d-2" and bool(any_r.disqualified))
    ys = {r.pub.y for r in res.values()}
    return {
        "scenario": name, "title": title, "explain": explain, "steps": steps,
        "parties": {i: {"qual": r.pub.qual, "disqualified": r.disqualified,
                        "reconstructed": r.reconstructed, "y": _short(r.pub.y),
                        "vk_ok": pow(G, r.x_i, P) == r.pub.vk(i)} for i, r in sorted(res.items())},
        "offline": sorted(set(range(1, 6)) - set(res)),
        "same_y": len(ys) == 1,
        "y": _short(any_r.pub.y),
    }


def _print(d):
    print(f"\n=== {d['title']} ===\n{d['explain']}")
    for s in d["steps"]:
        print(f"  [{s['step']:>4}] {s['title']}: {s['detail']}")
    if d["offline"]:
        print(f"  Kapalı: {d['offline']}")
    print(f"  Sonuç: QUAL={next(iter(d['parties'].values()))['qual']}, "
          f"tüm otoriteler aynı y'yi buldu: {'EVET' if d['same_y'] else 'HAYIR'} (y={d['y']})")


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else "hepsi"
    names = list(SCENARIOS) if arg == "hepsi" else [arg]
    for n in names:
        if n not in SCENARIOS:
            sys.exit(f"Bilinmeyen senaryo: {n}. Seçenekler: {', '.join(SCENARIOS)}, hepsi")
        _print(simulate(n))
