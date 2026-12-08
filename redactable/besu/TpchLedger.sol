// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "./DLChameleon.sol";

/// @title TPCH tabanlı redakte edilebilir ruhsat defteri (Wang vd., IEEE TDSC 2025)
/// @notice Her kayıt iki chameleon hash taşır:
///   h1: 5 kurumun DKG anahtarı y ile (trapdoor x, 3/5 eşik)
///   h2: kayda özel geçici anahtar pkEtd ile (trapdoor x_etd yalnızca CP-ABE şifreli metninde)
///   σ_uid: kaydı oluşturan / değiştiren kullanıcının Schnorr imzası
/// Redaction için sözleşme üç şeyi birlikte doğrular: h1 çakışması (≥3 kurum), h2 çakışması
/// (x_etd'yi çözebilen, yani politikayı sağlayan kullanıcı) ve σ_uid (kim yaptı). Politika
/// zincirde değerlendirilmez; h2 çakışması politikanın sağlandığının kanıtıdır.
contract TpchLedger {
    struct Hashes {
        bytes h1;
        bytes r1;
        bytes s1;
        bytes h2;
        bytes r2;
        bytes s2;
        bytes pkEtd;
    }

    struct Sig {
        bytes R;
        bytes s;
    }

    struct NewRecord {
        string licenseId;
        string cid;
        string docHash;
        string status;
        string policy;
        bytes ct; // CP-ABE(x_etd, policy), JSON
        string uid;
        Hashes t;
        Sig sig;
    }

    struct Meta {
        string licenseId;
        string cid;
        string docHash;
        string status;
        string editor;
        bytes32 ctDigest;
        uint64 createdAt;
        uint32 version;
    }

    struct Redaction {
        string newCid;
        string newDocHash;
        bytes r1;
        bytes s1;
        bytes r2;
        bytes s2;
        string uid;
        Sig sig;
        bytes32 reasonDigest;
        uint8[] approvedBy;
    }

    struct Record {
        string licenseId;
        string cid;
        string docHash;
        string status;
        bytes h1; // 4. alan: kurum servisleri thresholdHash ile okur
        bytes r1;
        bytes s1;
        bytes h2;
        bytes r2;
        bytes s2;
        bytes pkEtd;
        bytes32 ctDigest; // CP-ABE şifreli metninin SHA-256'sı (metnin kendisi RecordAppended olayında)
        string editor;  // son imzalayan kullanıcı (uid)
        bytes sigR;     // editor'ün son σ_uid'si (zincir dışı bağımsız doğrulama için)
        bytes sigS;
        uint64 createdAt;
        uint32 version;
    }

    bytes public y;
    address public immutable issuer;
    address public immutable attributeAuthority;
    Record[] private recs;
    mapping(bytes32 => uint256) private latestPlus1;
    mapping(string => bytes) private userPk; // uid → pk_uid (yalnızca AA yazar)

    event UserRegistered(string uid, bytes32 pkDigest);
    event RecordAppended(uint256 indexed idx, string licenseId, string status, string policy,
                         bytes ct, string creator, bytes32 link);
    event RecordRedacted(uint256 indexed idx, string licenseId, uint32 version, string editor,
                         bytes32 oldMsgDigest, bytes32 newMsgDigest, bytes32 reasonDigest,
                         uint8[] approvedBy, address submitter);

    constructor(bytes memory y_, address attributeAuthority_) {
        require(y_.length == DLChameleon.LEN, "y length");
        y = y_;
        issuer = msg.sender;
        attributeAuthority = attributeAuthority_;
    }

    // ------------------------------------------------------------------ kullanıcılar
    /// AA, σ_uid ile anahtar sahipliğini zincir dışında doğruladıktan sonra yazar.
    function registerUser(string calldata uid, bytes calldata pk) external {
        require(msg.sender == attributeAuthority, "only attribute authority");
        require(pk.length == DLChameleon.LEN, "pk length");
        bytes storage cur = userPk[uid];
        require(cur.length == 0 || keccak256(cur) == keccak256(pk), "uid has another key");
        if (cur.length == 0) {
            userPk[uid] = pk;
            emit UserRegistered(uid, sha256(pk));
        }
    }

    function userKey(string calldata uid) external view returns (bytes memory) {
        return userPk[uid];
    }

    // ------------------------------------------------------------------ okuma
    function count() external view returns (uint256) {
        return recs.length;
    }

    /// Kaydın alanları (iki hash ayrı: getHashes; ABI kodlayıcının yığın sınırı nedeniyle)
    function getRecord(uint256 idx) external view returns (Meta memory) {
        Record storage x = recs[idx];
        return Meta(x.licenseId, x.cid, x.docHash, x.status, x.editor, x.ctDigest, x.createdAt, x.version);
    }

    function getSig(uint256 idx) external view returns (Sig memory) {
        return Sig(recs[idx].sigR, recs[idx].sigS);
    }

    function getHashes(uint256 idx) external view returns (Hashes memory) {
        Record storage x = recs[idx];
        return Hashes(x.h1, x.r1, x.s1, x.h2, x.r2, x.s2, x.pkEtd);
    }

    function thresholdHash(uint256 idx) external view returns (bytes memory) {
        return recs[idx].h1;
    }

    function latestIndex(string calldata licenseId) external view returns (bool found, uint256 idx) {
        uint256 v = latestPlus1[keccak256(bytes(licenseId))];
        return (v != 0, v == 0 ? 0 : v - 1);
    }

    /// Kaydın değişmez kimliği: h1, h2, pkEtd ve şifreli trapdoor'a bağlı (tpch.link_hash).
    /// pkEtd ve C sabitlenmezse saldırgan kendi geçici anahtarını koyup h2'yi çakıştırabilirdi.
    function linkOf(uint256 idx) public view returns (bytes32) {
        Record storage x = recs[idx];
        return _link(x.h1, x.h2, x.pkEtd, x.ctDigest);
    }

    function buildMessage(
        uint256 idx,
        uint32 version,
        string memory licenseId,
        string memory cid,
        string memory docHash,
        string memory status
    ) public view returns (string memory) {
        bytes32 prev = idx == 0 ? bytes32(0) : linkOf(idx - 1);
        return string.concat(
            "E-Ruhsat|besu-tpch-v1|chain=", LedgerText.dec(block.chainid),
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

    /// σ_uid'nin imzaladığı özet: mesaj, şifreli metin ve iki hash'in tüm açılımı.
    /// sha256("E-Ruhsat|tpch-sig|" ‖ H(m) ‖ H(C) ‖ sha256(h1‖r1‖s1) ‖ sha256(h2‖r2‖s2‖pkEtd) ‖ uid)
    function sigDigest(bytes32 msgDigest, bytes32 ctDigest, Hashes memory t, string memory uid)
        public pure returns (bytes32)
    {
        bytes32 a = sha256(abi.encodePacked(t.h1, t.r1, t.s1));
        bytes32 b = sha256(abi.encodePacked(t.h2, t.r2, t.s2, t.pkEtd));
        return sha256(abi.encodePacked("E-Ruhsat|tpch-sig|", msgDigest, ctDigest, a, b, uid));
    }

    function verifyRecord(uint256 idx) external view returns (bool) {
        Record storage x = recs[idx];
        Hashes memory t = Hashes(x.h1, x.r1, x.s1, x.h2, x.r2, x.s2, x.pkEtd);
        bytes memory m = bytes(messageOf(idx));
        return DLChameleon.verify(y, m, t.h1, t.r1, t.s1) && DLChameleon.verify(t.pkEtd, m, t.h2, t.r2, t.s2);
    }

    // ------------------------------------------------------------------ yazma
    function append(uint256 idx, NewRecord calldata q) external {
        require(msg.sender == issuer, "only issuer");
        require(idx == recs.length, "stale index");
        require(bytes(q.licenseId).length > 0, "empty licenseId");
        bytes memory m = bytes(buildMessage(idx, 0, q.licenseId, q.cid, q.docHash, q.status));
        require(DLChameleon.verify(y, m, q.t.h1, q.t.r1, q.t.s1), "invalid h1");
        require(DLChameleon.verify(q.t.pkEtd, m, q.t.h2, q.t.r2, q.t.s2), "invalid h2");
        bytes32 ctDigest = sha256(q.ct);
        _requireSig(q.uid, sigDigest(sha256(m), ctDigest, q.t, q.uid), q.sig);

        Record storage x = recs.push();
        x.licenseId = q.licenseId;
        x.cid = q.cid;
        x.docHash = q.docHash;
        x.status = q.status;
        x.h1 = q.t.h1;
        x.r1 = q.t.r1;
        x.s1 = q.t.s1;
        x.h2 = q.t.h2;
        x.r2 = q.t.r2;
        x.s2 = q.t.s2;
        x.pkEtd = q.t.pkEtd;
        x.ctDigest = ctDigest;
        x.editor = q.uid;
        x.sigR = q.sig.R;
        x.sigS = q.sig.s;
        x.createdAt = uint64(block.timestamp);
        latestPlus1[keccak256(bytes(q.licenseId))] = idx + 1;
        _emitAppended(idx, q, ctDigest);
    }

    function _emitAppended(uint256 idx, NewRecord calldata q, bytes32 ctDigest) private {
        emit RecordAppended(idx, q.licenseId, q.status, q.policy, q.ct, q.uid,
                            _link(q.t.h1, q.t.h2, q.t.pkEtd, ctDigest));
    }

    /// Yalnızca CID ve belge özeti değişir; h1, h2, pkEtd, C ve bağ sabittir.
    /// Herkes gönderebilir: yetki kriptografiktir (h1 çakışması + h2 çakışması + σ_uid).
    function redact(uint256 idx, Redaction calldata q) external {
        require(idx < recs.length, "no record");
        Record storage x = recs[idx];
        bytes32 oldDigest = sha256(bytes(messageOf(idx)));
        uint32 v = x.version + 1;
        bytes memory m = bytes(buildMessage(idx, v, x.licenseId, q.newCid, q.newDocHash, x.status));
        require(DLChameleon.verify(y, m, x.h1, q.r1, q.s1), "no h1 collision (threshold)");
        require(DLChameleon.verify(x.pkEtd, m, x.h2, q.r2, q.s2), "no h2 collision (policy)");
        Hashes memory t = Hashes(x.h1, q.r1, q.s1, x.h2, q.r2, q.s2, x.pkEtd);
        _requireSig(q.uid, sigDigest(sha256(m), x.ctDigest, t, q.uid), q.sig);

        x.cid = q.newCid;
        x.docHash = q.newDocHash;
        x.r1 = q.r1;
        x.s1 = q.s1;
        x.r2 = q.r2;
        x.s2 = q.s2;
        x.editor = q.uid;
        x.sigR = q.sig.R;
        x.sigS = q.sig.s;
        x.version = v;
        emit RecordRedacted(idx, x.licenseId, v, q.uid, oldDigest, sha256(m), q.reasonDigest,
                            q.approvedBy, msg.sender);
    }

    // ------------------------------------------------------------------ yardımcılar
    function _requireSig(string calldata uid, bytes32 digest, Sig calldata sig) private view {
        bytes memory pk = userPk[uid];
        require(pk.length != 0, "unknown user");
        require(DLChameleon.schnorrVerify(pk, digest, sig.R, sig.s), "invalid user signature");
    }

    function _link(bytes memory h1, bytes memory h2, bytes memory pkEtd, bytes32 ctDigest)
        private pure returns (bytes32)
    {
        return sha256(abi.encodePacked(h1, h2, pkEtd, ctDigest));
    }
}
