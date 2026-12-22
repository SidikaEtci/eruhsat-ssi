"""5 düğümlü konsorsiyum: trapdoor payları bu kurumlar arasında, eşik 3/5."""
NAMES = {
    1: "Büyükşehir Belediyesi",
    2: "İlçe Belediyesi",
    3: "Merkezi İdare (Çevre, Şehircilik Bakanlığı)",
    4: "Bağımsız Denetim Kurulu (KVK Kurulu)",
    5: "Tarım ve Orman Bakanlığı (gıda işletmeleri)",
}
N, T = 5, 2          # t=2 → herhangi 3 otorite yeter
BOARD_PORT = 9000    # board.py: yalnızca Besu'suz geliştirme (DKG_BOARD=http)


def port(i: int) -> int:
    return 9000 + i
