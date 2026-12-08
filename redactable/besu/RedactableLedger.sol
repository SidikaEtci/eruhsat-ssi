// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

/// @title 2048-bit modüler aritmetik ve DL tabanlı chameleon hash doğrulaması
/// @notice Grup: RFC 3526 2048-bit MODP, p = 2q + 1, g = 4 (redactable/tch.py ile aynı).
///         Üs alma MODEXP ön derlemesiyle (0x05, EIP-198/EIP-2565) yapılır. EVM'de 2048-bit
///         çarpma olmadığı için a·b mod p = ((a+b)² − (a−b)²) / 4 özdeşliği kullanılır:
///         kareler MODEXP ile, toplama/çıkarma/ikiye bölme 9 limb'lik (little-endian) dizilerle.
library DLChameleon {
    bytes internal constant P =
        hex"ffffffffffffffffc90fdaa22168c234c4c6628b80dc1cd129024e088a67cc74020bbea63b139b22514a08798e3404ddef9519b3cd3a431b302b0a6df25f14374fe1356d6d51c245e485b576625e7ec6f44c42e9a637ed6b0bff5cb6f406b7edee386bfb5a899fa5ae9f24117c4b1fe649286651ece45b3dc2007cb8a163bf0598da48361c55d39a69163fa8fd24cf5f83655d23dca3ad961c62f356208552bb9ed529077096966d670c354e4abc9804f1746c08ca18217c32905e462e36ce3be39e772c180e86039b2783a2ec07a28fb5c55df06f4c52c9de2bcbf6955817183995497cea956ae515d2261898fa051015728e5a8aacaa68ffffffffffffffff";
    bytes internal constant Q =
        hex"7fffffffffffffffe487ed5110b4611a62633145c06e0e68948127044533e63a0105df531d89cd9128a5043cc71a026ef7ca8cd9e69d218d98158536f92f8a1ba7f09ab6b6a8e122f242dabb312f3f637a262174d31bf6b585ffae5b7a035bf6f71c35fdad44cfd2d74f9208be258ff324943328f6722d9ee1003e5c50b1df82cc6d241b0e2ae9cd348b1fd47e9267afc1b2ae91ee51d6cb0e3179ab1042a95dcf6a9483b84b4b36b3861aa7255e4c0278ba3604650c10be19482f23171b671df1cf3b960c074301cd93c1d17603d147dae2aef837a62964ef15e5fb4aac0b8c1ccaa4be754ab5728ae9130c4c7d02880ab9472d455655347fffffffffffffff";
    uint256 internal constant LEN = 256; // grup elemanı / skaler uzunluğu (bayt)

    // ------------------------------------------------------------------ limb aritmetiği
    function fromBytes(bytes memory b) internal pure returns (uint256[9] memory x) {
        require(b.length == LEN, "DLCH: length");
        for (uint256 k = 0; k < 8; k++) {
            uint256 w;
            uint256 off = 32 + (7 - k) * 32;
            assembly { w := mload(add(b, off)) }
            x[k] = w;
        }
    }

    function toBytes(uint256[9] memory x, uint256 nl) internal pure returns (bytes memory b) {
        b = new bytes(32 * nl);
        for (uint256 k = 0; k < nl; k++) {
            uint256 w = x[k];
            uint256 off = 32 + (nl - 1 - k) * 32;
            assembly { mstore(add(b, off), w) }
        }
        if (nl < 9) require(x[8] == 0 && (nl == 8 || x[nl] == 0), "DLCH: truncate");
    }

    function add(uint256[9] memory a, uint256[9] memory b) internal pure returns (uint256[9] memory c) {
        uint256 carry;
        unchecked {
            for (uint256 k = 0; k < 9; k++) {
                uint256 s = a[k] + b[k];
                uint256 c1 = s < a[k] ? 1 : 0;
                uint256 s2 = s + carry;
                c[k] = s2;
                carry = c1 + (s2 < s ? 1 : 0);
            }
        }
        require(carry == 0, "DLCH: overflow");
    }

    /// a >= b varsayılır
    function sub(uint256[9] memory a, uint256[9] memory b) internal pure returns (uint256[9] memory c) {
        uint256 borrow;
        unchecked {
            for (uint256 k = 0; k < 9; k++) {
                uint256 d = a[k] - b[k];
                uint256 b1 = a[k] < b[k] ? 1 : 0;
                c[k] = d - borrow;
                borrow = b1 + (d < borrow ? 1 : 0);
            }
        }
        require(borrow == 0, "DLCH: underflow");
    }

    function cmp(uint256[9] memory a, uint256[9] memory b) internal pure returns (int256) {
        for (uint256 k = 9; k > 0; k--) {
            if (a[k - 1] > b[k - 1]) return 1;
            if (a[k - 1] < b[k - 1]) return -1;
        }
        return 0;
    }

    function shr1(uint256[9] memory a) internal pure returns (uint256[9] memory c) {
        for (uint256 k = 0; k < 9; k++) {
            c[k] = (a[k] >> 1) | (k < 8 ? a[k + 1] << 255 : 0);
        }
    }

    /// x / 2 mod p  (x < p)
    function halfMod(uint256[9] memory x, uint256[9] memory p) internal pure returns (uint256[9] memory) {
        return (x[0] & 1) == 0 ? shr1(x) : shr1(add(x, p));
    }

    // ------------------------------------------------------------------ MODEXP
    function modexp(bytes memory base, bytes memory e, bytes memory m) internal view returns (bytes memory r) {
        bytes memory input = abi.encodePacked(base.length, e.length, m.length, base, e, m);
        r = new bytes(m.length);
        bool ok;
        assembly {
            ok := staticcall(gas(), 0x05, add(input, 32), mload(input), add(r, 32), mload(m))
        }
        require(ok, "DLCH: modexp");
    }

    /// a · b mod p  (a, b < p, 256 bayt)
    function mulModP(bytes memory a, bytes memory b) internal view returns (bytes memory) {
        bytes memory pb = P;
        uint256[9] memory p = fromBytes(pb);
        uint256[9] memory A = fromBytes(a);
        uint256[9] memory B = fromBytes(b);
        bytes memory two = hex"02";
        uint256[9] memory X = fromBytes(modexp(toBytes(add(A, B), 9), two, pb));
        uint256[9] memory d = cmp(A, B) >= 0 ? sub(A, B) : sub(B, A);
        uint256[9] memory Z = fromBytes(modexp(toBytes(d, 8), two, pb));
        uint256[9] memory D = cmp(X, Z) >= 0 ? sub(X, Z) : sub(add(X, p), Z); // 4ab mod p
        return toBytes(halfMod(halfMod(D, p), p), 8);
    }

    // ------------------------------------------------------------------ chameleon hash
    /// H(m, r) = SHA-256(len(m) ‖ m ‖ r) mod q   (tch.Hq ile aynı; SHA-256 < q olduğundan mod gereksiz)
    function hq(bytes memory m, bytes memory r) internal pure returns (bytes32) {
        return sha256(abi.encodePacked(uint64(m.length), m, r));
    }

    /// Ateniese–de Medeiros: h == (r − (y^H(m,r) · g^s mod p)) mod q
    function verify(bytes memory y, bytes memory m, bytes memory h, bytes memory r, bytes memory s)
        internal view returns (bool)
    {
        if (y.length != LEN || h.length != LEN || r.length != LEN || s.length != LEN) return false;
        bytes memory qb = Q;
        uint256[9] memory q = fromBytes(qb);
        uint256[9] memory H = fromBytes(h);
        if (cmp(H, q) >= 0 || cmp(fromBytes(r), q) >= 0 || cmp(fromBytes(s), q) >= 0) return false;

        bytes memory ye = modexp(y, abi.encodePacked(hq(m, r)), P);
        bytes memory gs = modexp(hex"04", s, P);
        bytes memory v = mulModP(ye, gs);
        // h ≡ r − v (mod q)  ⇔  (h + (v mod q)) mod q == r
        uint256[9] memory vq = fromBytes(modexp(v, hex"01", qb));
        bytes memory lhs = modexp(toBytes(add(H, vq), 9), hex"01", qb);
        return keccak256(lhs) == keccak256(r);
    }
}

/// @title E-Ruhsat redakte edilebilir ruhsat defteri
/// @notice Her kayıt (ruhsat no, IPFS CID, belge özeti, durum) bir chameleon hash ile bağlanır.
///         Kaydın içeriği yalnızca aynı h için geçerli yeni bir (r, s) sunularak değiştirilebilir;
///         bunu üretmek trapdoor x'i gerektirir ve x, 5 kurum arasında GJKR DKG ile 3/5 eşikle
///         paylaşılmıştır. Yani sözleşme "kim onayladı" diye oy saymaz: geçerli çakışmanın
///         kendisi, en az 3 kurumun birlikte çalıştığının kanıtıdır. h değişmediği için sonraki
///         kayıtların bağı (prev) kopmaz.
contract RedactableLedger {
    struct Record {
        string licenseId;
        string cid;
        string docHash;
        string status;
        bytes h;
        bytes r;
        bytes s;
        uint64 createdAt;
        uint32 version; // her redaction'da artar: eski (r, s) açılımları geçersiz olur (replay koruması)
    }

    bytes public y;              // DKG ortak açık anahtarı y = g^x (256 bayt)
    address public immutable issuer;
    Record[] private recs;
    mapping(bytes32 => uint256) private latestPlus1; // keccak(licenseId) → son indeks + 1

    event RecordAppended(uint256 indexed idx, string licenseId, string status, bytes32 hDigest);
    event RecordRedacted(
        uint256 indexed idx,
        string licenseId,
        uint32 version,
        bytes32 oldMsgDigest,
        bytes32 newMsgDigest,
        bytes32 reasonDigest,
        uint8[] approvedBy,
        address submitter
    );

    constructor(bytes memory y_) {
        require(y_.length == DLChameleon.LEN, "y length");
        y = y_;
        issuer = msg.sender;
    }

    // ------------------------------------------------------------------ okuma
    function count() external view returns (uint256) {
        return recs.length;
    }

    function getRecord(uint256 idx) external view returns (Record memory) {
        return recs[idx];
    }

    function latestIndex(string calldata licenseId) external view returns (bool found, uint256 idx) {
        uint256 v = latestPlus1[keccak256(bytes(licenseId))];
        return (v != 0, v == 0 ? 0 : v - 1);
    }

    /// Hash'e giren mesaj. Zincir kimliği ve sözleşme adresi başka bir deftere taşımayı,
    /// version eski açılımların yeniden oynatılmasını, prev ise kayıtlar arası bağı engeller.
    function buildMessage(
        uint256 idx,
        uint32 version,
        string memory licenseId,
        string memory cid,
        string memory docHash,
        string memory status
    ) public view returns (string memory) {
        bytes32 prev = idx == 0 ? bytes32(0) : sha256(recs[idx - 1].h);
        return string.concat(
            "E-Ruhsat|besu-v1|chain=", _dec(block.chainid),
            "|ledger=", _hex(abi.encodePacked(address(this))),
            "|idx=", _dec(idx),
            "|ver=", _dec(version),
            "|", _ns(licenseId), _ns(cid), _ns(docHash), _ns(status),
            "|prev=", _hex(abi.encodePacked(prev))
        );
    }

    function messageOf(uint256 idx) public view returns (string memory) {
        Record storage x = recs[idx];
        return buildMessage(idx, x.version, x.licenseId, x.cid, x.docHash, x.status);
    }

    function verifyRecord(uint256 idx) external view returns (bool) {
        Record storage x = recs[idx];
        return DLChameleon.verify(y, bytes(messageOf(idx)), x.h, x.r, x.s);
    }

    /// Off-chain hesabın çapraz kontrolü için (test ve araştırma).
    function chVerify(bytes calldata m, bytes calldata h, bytes calldata r, bytes calldata s)
        external view returns (bool)
    {
        return DLChameleon.verify(y, m, h, r, s);
    }

    // ------------------------------------------------------------------ yazma
    /// Yeni ruhsat kaydı ya da durum güncellemesi (devir, kapanış...): her zaman yeni kayıt.
    function append(
        uint256 idx,
        string calldata licenseId,
        string calldata cid,
        string calldata docHash,
        string calldata status,
        bytes calldata h,
        bytes calldata r,
        bytes calldata s
    ) external {
        require(msg.sender == issuer, "only issuer");
        require(idx == recs.length, "stale index");
        require(bytes(licenseId).length > 0, "empty licenseId");
        string memory m = buildMessage(idx, 0, licenseId, cid, docHash, status);
        require(DLChameleon.verify(y, bytes(m), h, r, s), "invalid chameleon hash");
        recs.push(Record(licenseId, cid, docHash, status, h, r, s, uint64(block.timestamp), 0));
        latestPlus1[keccak256(bytes(licenseId))] = idx + 1;
        emit RecordAppended(idx, licenseId, status, sha256(h));
    }

    /// Hatalı kaydın düzeltilmesi / unutulma hakkı: yalnızca CID ve belge özeti değişebilir.
    /// Ruhsat no ve durum sabittir (durum değişikliği redaction değil, yeni kayıttır).
    /// Herkes çağırabilir; yetki kriptografiktir (geçerli çakışma = 3/5 kurum onayı).
    /// Gerekçe metni kişisel veri içerebileceği için zincire yalnızca özeti yazılır.
    function redact(
        uint256 idx,
        string calldata newCid,
        string calldata newDocHash,
        bytes calldata r2,
        bytes calldata s2,
        bytes32 reasonDigest,
        uint8[] calldata approvedBy
    ) external {
        require(idx < recs.length, "no record");
        Record storage x = recs[idx];
        string memory mOld = messageOf(idx);
        uint32 v = x.version + 1;
        string memory mNew = buildMessage(idx, v, x.licenseId, newCid, newDocHash, x.status);
        require(DLChameleon.verify(y, bytes(mNew), x.h, r2, s2), "no valid collision");
        x.cid = newCid;
        x.docHash = newDocHash;
        x.r = r2;
        x.s = s2;
        x.version = v;
        emit RecordRedacted(idx, x.licenseId, v, sha256(bytes(mOld)), sha256(bytes(mNew)),
                            reasonDigest, approvedBy, msg.sender);
    }

    // ------------------------------------------------------------------ yardımcılar
    function _ns(string memory s) private pure returns (string memory) {
        return string.concat(_dec(bytes(s).length), ":", s, ",");
    }

    function _dec(uint256 v) private pure returns (string memory) {
        if (v == 0) return "0";
        uint256 len;
        for (uint256 t = v; t != 0; t /= 10) len++;
        bytes memory b = new bytes(len);
        for (; v != 0; v /= 10) b[--len] = bytes1(uint8(48 + (v % 10)));
        return string(b);
    }

    function _hex(bytes memory d) private pure returns (string memory) {
        bytes16 sym = "0123456789abcdef";
        bytes memory b = new bytes(d.length * 2);
        for (uint256 i = 0; i < d.length; i++) {
            b[2 * i] = sym[uint8(d[i]) >> 4];
            b[2 * i + 1] = sym[uint8(d[i]) & 0x0f];
        }
        return string(b);
    }
}
