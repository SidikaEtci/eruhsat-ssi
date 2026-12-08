// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "./DLChameleon.sol";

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
            "E-Ruhsat|besu-v1|chain=", LedgerText.dec(block.chainid),
            "|ledger=", LedgerText.hexOf(abi.encodePacked(address(this))),
            "|idx=", LedgerText.dec(idx),
            "|ver=", LedgerText.dec(version),
            "|", LedgerText.ns(licenseId), LedgerText.ns(cid), LedgerText.ns(docHash), LedgerText.ns(status),
            "|prev=", LedgerText.hexOf(abi.encodePacked(prev))
        );
    }

    function messageOf(uint256 idx) public view returns (string memory) {
        Record storage x = recs[idx];
        return buildMessage(idx, x.version, x.licenseId, x.cid, x.docHash, x.status);
    }

    /// Eşikli (kurumların) hash'i: kurum servisleri hangi defter olursa olsun bunu okur.
    function thresholdHash(uint256 idx) external view returns (bytes memory) {
        return recs[idx].h;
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
}
