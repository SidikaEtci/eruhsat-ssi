// SPDX-License-Identifier: MIT
pragma solidity ^0.8.24;

import "./DLChameleon.sol";

/// @title TPCH tabanlı redakte edilebilir ruhsat defteri (Wang vd., IEEE TDSC 2025)
/// @notice Her kayıt iki chameleon hash taşır:
///   h1: 5 kurumun DKG anahtarı y ile (trapdoor x, 3/5 eşik)
///   h2: kayda özel geçici anahtar pkEtd ile (trapdoor x_etd yalnızca CP-ABE şifreli metninde)
///   σ_uid: kaydı oluşturan / değiştiren kullanıcının Schnorr imzası
/// Redaction için sözleşme beş şeyi birlikte doğrular: h1 çakışması (≥3 kurum), h2 çakışması
/// (x_etd'yi çözebilen, yani politikayı sağlayan kullanıcı), σ_uid (kim yaptı), yeni belgeyi
/// düzenleyen kurumun kaynak imzası (uyduruk belge giremez) ve en az `need` kurumun onay imzası
/// (gerekçe ve onaylayanlar sonradan değiştirilemez). Politika zincirde değerlendirilmez;
/// h2 çakışması politikanın sağlandığının kanıtıdır.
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

    /// Yeni belgeye kefil olan kurum: docType türünde belgeyi düzenlemeye yetkili olmalı
    struct Source {
        string docType;
        string org;
        Sig sig;
    }

    /// Kurum i'nin bu redaction için onay imzası (authKey[i] ile)
    struct Approval {
        uint8 id;
        Sig sig;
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
        bytes32 ctx; // son redaction'ın bağlamı (gerekçe, tür, kaynak); eklemede 0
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
        uint8 reasonType; // 1 = YANLIS_KAYIT, 2 = UNUTULMA
        Source src;
        Approval[] approvals;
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
        bytes32 ctx;    // editor'ün imzaladığı redaction bağlamı (eklemede 0)
        uint64 createdAt;
        uint32 version;
    }

    uint8 public constant YANLIS_KAYIT = 1;
    uint8 public constant UNUTULMA = 2;

    bytes public y;
    address public immutable issuer;
    address public immutable attributeAuthority;
    Record[] private recs;
    mapping(bytes32 => uint256) private latestPlus1;
    mapping(string => bytes) private userPk; // uid → pk_uid (yalnızca AA yazar)
    uint8 public immutable authorities; // kurum sayısı (5)
    uint8 public immutable need;        // gereken onay sayısı (t+1 = 3)
    mapping(uint8 => bytes) private authPk;   // kurum i → onay imzası açık anahtarı
    mapping(string => bytes) private orgPk;   // kaynak kurum → Schnorr açık anahtarı (issuer yazar)
    mapping(bytes32 => bool) private issues;  // keccak(kurum, belge türü) → yetkili mi

    event UserRegistered(string uid, bytes32 pkDigest);
    event OrgRegistered(string org, bytes32 pkDigest);
    event DocTypeSet(string org, string docType, bool allowed);
    event RecordAppended(uint256 indexed idx, string licenseId, string status, string policy,
                         bytes ct, string creator, bytes32 link);
    event RecordRedacted(uint256 indexed idx, string licenseId, uint32 version, string editor,
                         bytes32 oldMsgDigest, bytes32 newMsgDigest, bytes32 reasonDigest,
                         uint8 reasonType, string docType, string sourceOrg,
                         uint8[] approvedBy, address submitter);

    /// authKeys_[i-1]: kurum i'nin onay imzası açık anahtarı; need_: gereken onay sayısı
    constructor(bytes memory y_, address attributeAuthority_, bytes[] memory authKeys_, uint8 need_) {
        require(y_.length == DLChameleon.LEN, "y length");
        require(authKeys_.length > 0 && authKeys_.length < 256, "authority count");
        require(need_ > 0 && need_ <= authKeys_.length, "need");
        y = y_;
        issuer = msg.sender;
        attributeAuthority = attributeAuthority_;
        authorities = uint8(authKeys_.length);
        need = need_;
        for (uint256 i = 0; i < authKeys_.length; i++) {
            require(authKeys_[i].length == DLChameleon.LEN, "auth key length");
            authPk[uint8(i + 1)] = authKeys_[i];
        }
    }

    function authorityKey(uint8 id) external view returns (bytes memory) {
        return authPk[id];
    }

    // ------------------------------------------------------------------ kaynak kurumlar
    /// Prototipte kurum ve belge türü kayıtlarını sözleşmeyi kuran hesap yazar.
    function registerOrg(string calldata org, bytes calldata pk) external {
        require(msg.sender == issuer, "only issuer");
        require(bytes(org).length > 0 && pk.length == DLChameleon.LEN, "org key");
        orgPk[org] = pk;
        emit OrgRegistered(org, sha256(pk));
    }

    function setDocType(string calldata org, string calldata docType, bool allowed) external {
        require(msg.sender == issuer, "only issuer");
        require(orgPk[org].length != 0, "unknown org");
        issues[keccak256(abi.encode(org, docType))] = allowed;
        emit DocTypeSet(org, docType, allowed);
    }

    function orgKey(string calldata org) external view returns (bytes memory) {
        return orgPk[org];
    }

    function canIssue(string calldata org, string calldata docType) public view returns (bool) {
        return issues[keccak256(abi.encode(org, docType))];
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
        return Meta(x.licenseId, x.cid, x.docHash, x.status, x.editor, x.ctDigest, x.createdAt, x.version, x.ctx);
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

    /// σ_uid'nin imzaladığı özet: mesaj, şifreli metin, iki hash'in tüm açılımı ve redaction bağlamı.
    /// sha256("E-Ruhsat|tpch-sig|" ‖ H(m) ‖ H(C) ‖ sha256(h1‖r1‖s1) ‖ sha256(h2‖r2‖s2‖pkEtd) ‖ ctx ‖ uid)
    function sigDigest(bytes32 msgDigest, bytes32 ctDigest, Hashes memory t, bytes32 ctx, string memory uid)
        public pure returns (bytes32)
    {
        bytes32 a = sha256(abi.encodePacked(t.h1, t.r1, t.s1));
        bytes32 b = sha256(abi.encodePacked(t.h2, t.r2, t.s2, t.pkEtd));
        return sha256(abi.encodePacked("E-Ruhsat|tpch-sig|", msgDigest, ctDigest, a, b, ctx, uid));
    }

    /// Kaynak kurumun imzaladığı özet: hangi ruhsat için hangi türde hangi belge.
    /// Zincir ve sözleşme adresi içinde olduğu için başka bir ağda ya da defterde kullanılamaz.
    function sourceDigest(string memory licenseId, string memory docType, string memory docHash, string memory cid)
        internal view returns (bytes32)
    {
        return sha256(bytes(string.concat(
            "E-Ruhsat|kaynak|chain=", LedgerText.dec(block.chainid),
            "|ledger=", LedgerText.hexOf(abi.encodePacked(address(this))),
            "|", LedgerText.ns(licenseId), LedgerText.ns(docType), LedgerText.ns(docHash), LedgerText.ns(cid)
        )));
    }

    /// Redaction bağlamı: gerekçe özeti, gerekçe türü, kaynak belge özeti ve kaynak kurum.
    function ctxDigest(bytes32 reasonDigest, uint8 reasonType, bytes32 srcDigest, string memory org)
        internal pure returns (bytes32)
    {
        return sha256(abi.encodePacked("E-Ruhsat|redact-ctx|", reasonDigest, reasonType, srcDigest, org));
    }

    /// Kurumların imzaladığı onay özeti: yeni mesaj (kayıt, sürüm, yeni belge), bağlam ve talep eden.
    function approvalDigest(bytes32 newMsgDigest, bytes32 ctx, string memory uid) internal pure returns (bytes32) {
        return sha256(abi.encodePacked("E-Ruhsat|onay|", newMsgDigest, ctx, uid));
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
        _requireSig(q.uid, sigDigest(sha256(m), ctDigest, q.t, bytes32(0), q.uid), q.sig);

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
    /// Herkes gönderebilir: yetki kriptografiktir (h1 + h2 çakışması, σ_uid, kaynak ve onay imzaları).
    function redact(uint256 idx, Redaction calldata q) external {
        require(idx < recs.length, "no record");
        Record storage x = recs[idx];
        require(latestPlus1[keccak256(bytes(x.licenseId))] == idx + 1, "not latest record");
        require(q.reasonType == YANLIS_KAYIT || q.reasonType == UNUTULMA, "bad reason type");
        bytes32 oldDigest = sha256(bytes(messageOf(idx)));
        uint32 v = x.version + 1;
        bytes memory m = bytes(buildMessage(idx, v, x.licenseId, q.newCid, q.newDocHash, x.status));
        require(DLChameleon.verify(y, m, x.h1, q.r1, q.s1), "no h1 collision (threshold)");
        require(DLChameleon.verify(x.pkEtd, m, x.h2, q.r2, q.s2), "no h2 collision (policy)");
        bytes32 ctx = _requireSource(x.licenseId, q);
        uint8[] memory approvedBy = _requireApprovals(sha256(m), ctx, q);
        Hashes memory t = Hashes(x.h1, q.r1, q.s1, x.h2, q.r2, q.s2, x.pkEtd);
        _requireSig(q.uid, sigDigest(sha256(m), x.ctDigest, t, ctx, q.uid), q.sig);

        x.cid = q.newCid;
        x.docHash = q.newDocHash;
        x.r1 = q.r1;
        x.s1 = q.s1;
        x.r2 = q.r2;
        x.s2 = q.s2;
        x.editor = q.uid;
        x.sigR = q.sig.R;
        x.sigS = q.sig.s;
        x.ctx = ctx;
        x.version = v;
        emit RecordRedacted(idx, x.licenseId, v, q.uid, oldDigest, sha256(m), q.reasonDigest,
                            q.reasonType, q.src.docType, q.src.org, approvedBy, msg.sender);
    }

    /// Yeni belge, bu türü düzenlemeye yetkili kurumca imzalanmış mı? Döner: redaction bağlamı.
    function _requireSource(string storage licenseId, Redaction calldata q) private view returns (bytes32) {
        require(canIssue(q.src.org, q.src.docType), "org cannot issue doc type");
        bytes32 sd = sourceDigest(licenseId, q.src.docType, q.newDocHash, q.newCid);
        require(DLChameleon.schnorrVerify(orgPk[q.src.org], sd, q.src.sig.R, q.src.sig.s),
                "invalid source signature");
        return ctxDigest(q.reasonDigest, q.reasonType, sd, q.src.org);
    }

    /// En az `need` farklı kurumun geçerli onay imzası. Onaylayanlar listesi imzalardan çıkarılır.
    function _requireApprovals(bytes32 newMsgDigest, bytes32 ctx, Redaction calldata q)
        private view returns (uint8[] memory ids)
    {
        require(q.approvals.length >= need, "not enough approvals");
        bytes32 d = approvalDigest(newMsgDigest, ctx, q.uid);
        ids = new uint8[](q.approvals.length);
        uint256 seen;
        for (uint256 k = 0; k < q.approvals.length; k++) {
            uint8 id = q.approvals[k].id;
            require(id >= 1 && id <= authorities, "unknown authority");
            require(seen & (1 << id) == 0, "duplicate approval");
            seen |= 1 << id;
            require(DLChameleon.schnorrVerify(authPk[id], d, q.approvals[k].sig.R, q.approvals[k].sig.s),
                    "invalid approval signature");
            ids[k] = id;
        }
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
