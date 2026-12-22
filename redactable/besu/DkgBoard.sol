// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title DKG yayın kanalı (GJKR 1999, "broadcast channel")
/// @notice Kurumlar ortak anahtarı (x) ve her redaction'ın tek kullanımlık anahtarını (k) üretirken
///         duyurularını buraya yazar. Sözleşme DKG hesabı yapmaz, yalnızca kanalın kurallarını uygular:
///         kim yazdı (msg.sender), bir turda tek duyuru, turların sırası ve herkes için aynı kapanış anı.
///         Gizli paylar buraya YAZILMAZ; kurumdan kuruma imzalı ve şifreli gider (besu_dkg.Identity).
contract DkgBoard {
    uint8 public constant ROUNDS = 6; // dkg.py: R_COMMIT .. R_RECON

    struct Authority {
        address account; // duyuruları ve gizli pay zarflarını imzalayan hesap
        bytes32 encKey;  // X25519 açık anahtarı: bu kuruma giden paylar bununla şifrelenir
    }

    struct Round {
        uint64 openedAt; // ilk duyurunun bloğu (0: açılmadı)
        uint8 posted;    // bit i-1: kurum i yazdı
    }

    // immutable değil: kurumlar zincirdeki kodu derlenmiş kodla bire bir karşılaştırır
    uint8 public n;
    uint64 public window; // tur, ilk duyurudan bu kadar blok sonra eksik olsa da kapanır
    mapping(uint8 => Authority) public authority;
    mapping(address => uint8) public idOf;
    mapping(bytes32 => mapping(uint8 => Round)) private rounds;

    event Posted(bytes32 indexed session, uint8 indexed round, uint8 indexed sender, bytes payload);

    constructor(address[] memory accounts, bytes32[] memory encKeys, uint64 window_) {
        require(accounts.length > 0 && accounts.length <= 8, "authority count");
        require(accounts.length == encKeys.length, "enc keys");
        require(window_ > 0, "window");
        n = uint8(accounts.length);
        window = window_;
        for (uint256 i = 0; i < accounts.length; i++) {
            uint8 id = uint8(i + 1);
            require(accounts[i] != address(0) && idOf[accounts[i]] == 0, "duplicate account");
            idOf[accounts[i]] = id;
            authority[id] = Authority(accounts[i], encKeys[i]);
        }
    }

    /// closed olduktan sonra turun duyuru listesi bir daha değişmez: herkes aynı listeyi görür.
    function roundInfo(bytes32 session, uint8 round)
        public view returns (uint64 openedAt, uint8 posted, bool closed)
    {
        Round storage x = rounds[session][round];
        openedAt = x.openedAt;
        posted = x.posted;
        // 1. turda herkes, sonraki turlarda yalnızca 1. tura katılanlar beklenir
        uint256 expected = round == 1 ? (uint256(1) << n) - 1 : rounds[session][1].posted;
        closed = openedAt != 0 && (posted == expected || block.number > uint256(openedAt) + window);
    }

    function post(bytes32 session, uint8 round, bytes calldata payload) external {
        uint8 id = idOf[msg.sender];
        require(id != 0, "not an authority");
        require(round >= 1 && round <= ROUNDS, "bad round");
        uint8 bit = uint8(1 << (id - 1));
        if (round > 1) {
            (, , bool prevClosed) = roundInfo(session, round - 1);
            require(prevClosed, "previous round open");
            require(rounds[session][1].posted & bit != 0, "not in session");
        }
        (uint64 openedAt, uint8 posted, bool closed) = roundInfo(session, round);
        require(posted & bit == 0, "already posted");
        require(!closed, "round closed");
        rounds[session][round] = Round(openedAt == 0 ? uint64(block.number) : openedAt, posted | bit);
        emit Posted(session, round, id, payload);
    }
}
