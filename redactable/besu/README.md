# Redakte edilebilir defter — Besu sözleşmesi

| Sözleşme | Python arka ucu | Redaction koşulu |
|---|---|---|
| `TpchLedger.sol` (TPCH) | `besu_tpch.py` | 3/5 kurum (h1), politikayı sağlayan kullanıcı (h2), kullanıcı imzası (σ_uid), yeni belgeyi düzenleyen kurumun kaynak imzası ve en az 3 kurumun onay imzası |
| `DkgBoard.sol` (DKG yayın kanalı) | `besu_dkg.py` | yok: kurumların anahtar üretirken yaptığı duyurular burada durur |

Sözleşme `DLChameleon.sol` kütüphanesini kullanır (2048 bit CH doğrulaması ve Schnorr). Ortak
yardımcılar (`DATA`, `RPC_URL`, ihraççı hesabı) `besu_common.py` dosyasındadır.

Sözleşme her yazmada chameleon hash'leri **kendisi doğrular**. Redaction için oy toplamaz. Bunun yerine
aynı hash'ler için geçerli yeni açılımlar ister. h1'in trapdoor'u `x`, 5 kurum arasında GJKR DKG ile 3/5
eşikle paylaşıldığı için h1 çakışmasını üretebilmek, en az 3 kurumun birlikte çalıştığını kanıtlar.
Kurum *i*, redaction isteğindeki kaydı koordinatöre güvenmeden kendi düğümünden okur (RPC 8544+*i*).

İlk aşamadaki yalnızca h1'li TCH defteri (`RedactableLedger.sol`, `besu_chain.py`) kaldırıldı. TPCH'nin
h1 katmanı aynı eşikli chameleon hash'tir (`tch.py`, `chain.py`). Sözleşme zincirde kalmaya devam eder
ama proje artık onu kullanmaz; kodu git geçmişinde durur.

## Redaction'ı kim yapar, ne kontrol edilir?

Örnek: ruhsat sahibi Ali, ruhsatındaki yanlış adresin düzeltilmesini ister.

1. **Talep eden:** Kayıt politikası kayda özeldir: `SAHIP_<ruhsatNo> or (BELEDIYE and DUZELTME_YETKILISI) or KVK`.
   Ali'ye `SAHIP_` özniteliğini AA, belediyenin imzaladığı sahiplik belgesiyle verir (`POST /owner`,
   `kaynak.owner_cert`). Politikayı sağlayan kullanıcı h2 çakışmasını üretir ve talebi imzalar.
2. **Kaynak kurum:** Yeni belgenin özetini, o türü düzenlemeye yetkili kurum imzalar (`kaynak.py`).
   Kurum anahtarları ve kurum ↔ belge türü yetkileri deploy sırasında zincire yazılır (`registerOrg`,
   `setDocType`, yalnızca issuer). Ali kendi hazırladığı belgeyi koyamaz.
3. **Kurumlar (3/5):** Her kurum kaydı kendi düğümünden okur ve kural motorunu uygular
   (`authority._check_ledger`): en güncel kayıt mı, gerekçe türü ↔ kaynak kurum (YANLIS_KAYIT: BELEDIYE
   ya da ITFAIYE, UNUTULMA: KVK), kaynak imzası, yeni mesaj, talep edenin imzası. Onaylayan kurum h1 payıyla
   birlikte bir onay imzası verir.
4. **Sözleşme:** h1 ve h2 çakışmasını, σ_uid'yi, kaynak imzasını ve en az `need` (3) farklı kurumun onay
   imzasını doğrular, eski kayıtları (`not latest record`) reddeder. `approvedBy` imzalardan çıkarılır;
   gerekçe özeti, gerekçe türü ve kaynak, onay imzalarına ve σ_uid'ye bağlıdır (`kanit.py`).

İmzalanan özetler (`kanit.py`, sözleşmeyle bayt bayt aynı):

```
kaynak = sha256("E-Ruhsat|kaynak|chain=..|ledger=..|" ns(ruhsatNo) ns(tür) ns(özet) ns(cid))
ctx    = sha256("E-Ruhsat|redact-ctx|" gerekçeÖzeti ‖ tür ‖ kaynak ‖ kurum)
onay   = sha256("E-Ruhsat|onay|" H(m_yeni) ‖ ctx ‖ uid)
σ_uid  = sha256("E-Ruhsat|tpch-sig|" H(m) ‖ H(C) ‖ açılımlar ‖ ctx ‖ uid)   (eklemede ctx = 0)
```

Redaction yaklaşık 6,8 milyon gas tüketir (beş ek Schnorr doğrulamasıyla). Sözleşmenin depolama düzeni
değiştiği için eski kurulumlar `python besu_tpch.py deploy --force` ile yeniden kurulur.

## Hash'e giren mesaj

```
E-Ruhsat|besu-tpch-v1|chain=<chainId>|ledger=<adres>|idx=<n>|ver=<sürüm>|<ns(ruhsatNo)><ns(cid)><ns(özet)><ns(durum)>|prev=<önceki kaydın bağı>
ns(x) = <UTF-8 bayt uzunluğu>:<x>,
```

- `chain` ve `ledger` alanları, aynı açılımın başka bir ağa ya da sözleşmeye taşınmasını engeller.
- `prev` alanı kayıtları birbirine bağlar. Redaction h1, h2 ve bağı değiştirmediği için sonraki kayıtların bağı korunur.
- `ver` her redaction'da artar. Redaction'dan sonra eski `(cid, r, s)` hâlâ eski mesajın geçerli bir
  açılımıdır. `ver` olmasaydı bu eski kayıt herkes tarafından zincire geri yazılabilirdi
  (`test_eski_acilim_tekrar_oynatilamaz`).
- Redaction yalnızca `cid` ve `docHash` alanlarını değiştirebilir. Ruhsat numarası ve durum sabittir.
  Devir, kapanış gibi durum değişiklikleri yeni kayıt (`append`) olarak eklenir.
- Gerekçe metni kişisel veri içerebileceği için zincire yalnızca SHA-256 özeti yazılır. Metnin kendisi
  zincir dışında `data/besu/tpch_reasons.json` dosyasında ve kurumların kayıtlarında durur.

## DKG panosu (`DkgBoard.sol`)

Kurumlar ortak anahtarı `x`'i (kurulumda bir kez) ve tek kullanımlık `k`'yı (her redaction'da) GJKR DKG ile
üretir. Protokolün yayın kanalı bu sözleşmedir; eski HTTP panosu (`board.py`, 9000) yalnızca Besu'suz
geliştirme için `DKG_BOARD=http` ile açılır ve Besu kayıtlarında kabul edilmez.

- **Kim yazdı:** gönderen `msg.sender`'dan bulunur. Kurum hesapları `data/shares/besu_<i>.json` dosyasındadır.
- **Tek duyuru:** bir kurum bir turda bir kez yazar (`already posted`).
- **Aynı liste:** tur, beklenen herkes yazınca ya da ilk duyurudan 10 blok sonra kapanır. Geç duyuru reddedilir
  (`round closed`), böylece eleme (QUAL) kararını bütün kurumlar aynı veriyle verir.
- **Sıra:** önceki tur kapanmadan yenisi açılmaz. 1. tura katılmayan sonraki turlara yazamaz.
- **Kod kontrolü:** kurumlar açılışta zincirdeki kodu derlenmiş kodla karşılaştırır ve kendi hesaplarının yazılı
  olduğunu doğrular.
- **Gizli paylar zincire yazılmaz**, şifreli olarak da. Zincirdeki veri silinemediği için ileride sızan bir anahtar eski
  payları açardı. Paylar kurumdan kuruma gider (`POST /dkg/private`): gönderenin Besu hesabıyla imzalı, alıcının X25519
  anahtarıyla şifreli (AES-256-GCM); zarf ağa, panoya, oturuma, tura ve gönderen–alıcı çiftine bağlıdır. Tek istisna
  protokolün kendisidir: şikâyet edilen pay doğrulama için açıklanır.

DKG başına ~1,24 M gas ve 25 işlem. Beş kurum açıkken ~10 sn, bir kurum kapalıyken ~32 sn sürer (2 sn blok).
Kurumların katıldığı oturumlar ve şikâyetler zincirde kalıcıdır; kişisel veri içermez.

`python besu_dkg.py deploy` panoyu kurar; kurulu pano bu kurumlara aitse dokunmaz. `x` ve `TpchLedger` etkilenmez.

## 2048 bit aritmetik

EVM'de 2048 bit çarpma işlemi olmadığı için `a·b mod p = ((a+b)² − (a−b)²)/4` özdeşliği kullanılır.
Kareler MODEXP (0x05) ile alınır. Toplama, çıkarma ve ikiye bölme işlemleri 9 limb'lik dizilerle yapılır.
Ağın genesis dosyasında `berlinBlock: 0` tanımlı olduğu için sözleşme `evmVersion: berlin` ile derlenir.

## TPCH defteri (Wang vd., IEEE TDSC 2025)

Her kayıtta iki hash bulunur. **h1** 5 kurumun DKG anahtarı `y` ile, **h2** ise kayda özel geçici
anahtar `pkEtd` ile üretilir. h2'nin trapdoor'u `x_etd` yalnızca CP-ABE ile kaydın politikasına
göre şifrelenmiş olarak saklanır. Sözleşme redaction'da şunları birlikte doğrular:

1. **h1 çakışması**: 3/5 kurumun payı olmadan üretilemez (`no h1 collision (threshold)`).
2. **h2 çakışması**: `x_etd`'yi yalnızca politikayı sağlayan kullanıcı çözebilir
   (`no h2 collision (policy)`). Politika zincirde değerlendirilmez. h2 çakışmasının kendisi,
   politikanın sağlandığının kanıtıdır.
3. **σ_uid**: değişikliği yapan kullanıcının Schnorr imzasıdır. İmza mesajı, şifreli metni ve
   iki hash'in açılımını kapsar. Kullanıcının `pk`'sini zincire **yalnızca öznitelik otoritesinin
   hesabı** yazabilir (`registerUser`). Koordinatör ya da belediye sahte kullanıcı ekleyemez.

Diğer tasarım kararları:
- Kaydın kimliği (bağ) `sha256(h1 ‖ h2 ‖ pkEtd ‖ sha256(C))` olarak tanımlıdır. `pkEtd` ve `C`
  sabitlenmeseydi, bir saldırgan kendi geçici anahtarını koyarak h2'yi çakıştırabilirdi.
- CP-ABE şifreli metni (~3.5 KB) durum belleğine yazılmaz, `RecordAppended` olayında durur.
  Sözleşme metnin SHA-256 özetini kendisi hesaplayıp saklar. Gas fiyatı 0 olsa da durum belleği
  bütün düğümlerde büyüdüğü için bu tercih edildi.
- Politika kontrolü önce kullanıcının makinesinde yapılır: kullanıcı C'yi çözemezse kurumlara hiç
  gidilmez (`PolicyDenied`).
- `demo_tpch_besu.py` iki redaction gösterir: düzeltme yetkilisi (`ayse.yilmaz`) adresi düzeltir,
  KVK Kurulu (`zeynep.demir`) unutulma hakkı için CID'i boşaltır. Her iki durumda h1, h2 ve bağ
  değişmez.

## Ölçümler (5 düğüm, QBFT, blok süresi 2 sn)

TCH sütunu, kaldırılan yalnızca h1'li defterin (`RedactableLedger`) ölçümüdür. Politika katmanının
maliyetini göstermek için karşılaştırma olarak tutuldu.

| İşlem | TCH (kaldırıldı) | TPCH |
|---|---|---|
| Sözleşme kurulumu | ~2.86 M | ~4.33 M |
| `append` | ~1.86 M | ~4.95 M (2 CH, Schnorr, 8×256 bayt durum, C olayda) |
| `redact` | ~1.17–1.22 M | ~3.18–3.27 M (2 CH, Schnorr) |
| Tek CH doğrulaması (`chVerify`) | ~0.85 M | |

Ağda gas fiyatı 0 olduğu için burada belirleyici olan para değil, blok gas kapasitesi ve süredir.
Maliyetin çoğu `g^s mod p` işleminden gelir (2047 bit üs).

## Kullanım

```bash
bash ~/besu-qbft/start.sh                         # 5 düğüm (RPC 8545-8549)
cd redactable && ../.venv/bin/python besu/build.py # yalnızca .sol değişirse (solc 0.8.24)
./run_authorities.sh                              # ilk kurulum: DkgBoard'u kurar, x için DKG çalıştırır
../.venv/bin/python besu_tpch.py deploy           # DKG'den sonra bir kez (data/besu/tpch_deployment.json, AA hesabı aa.key)
cd .. && bash scripts/start_services.sh           # IPFS, 5 kurum, DkgBoard (yoksa), AA (9100), API
bash scripts/test_redaction.sh                    # E-Ruhsat uçtan uca (25 kontrol)
cd redactable && ../.venv/bin/python demo_tpch_besu.py   # TPCH senaryoları
```

`REDACTABLE_BACKEND=tpch|file|auto` (varsayılan `auto`): TpchLedger kuruluysa TPCH, değilse Besu'suz
geliştirme için dosya defteri (`chain.py`, yalnızca h1) kullanılır.

## E-Ruhsat'ta TPCH

- **İhraç:** kayıt, ihraç eden personelin cüzdanıyla imzalanır (`TPCH_ISSUER_UID`, varsayılanı
  `ayse.yilmaz`). Kaydın geçici trapdoor'u varsayılan politikayla şifrelenir.
- **Düzeltme (`/redact`):** admin düzeltmeyi yapan kullanıcıyı seçer (`uid`). Seçim yapılmazsa
  oturum kullanıcısının karşılığı kullanılır (`admin` → `ayse.yilmaz`). Politikayı sağlamayan bir
  kullanıcının talebi, kurumlara hiç gitmeden `403 {"stage": "policy"}` ile reddedilir.
  Eşik sağlanamazsa yanıt `403 {"stage": "threshold", "decisions": [...]}` olur.
- **Kayıt detayı:** `/api/redactable/{id}` yanıtında politika, kaydı oluşturan ve son düzelten
  kullanıcı, h1/h2 değerleri ve her düzeltmeyi kimin yaptığı yer alır.
- `scripts/test_redaction.sh` TPCH defterinde 25 kontrol yapar: politika reddi, h1/h2'nin değişmemesi
  ve düzelten kişinin kayda geçmesi bunlardan bazıları.
DKG yenilenirse `y` değişir. Bu durumda `deploy --force` ile yeni sözleşme kurulmalıdır.

## Ruhsat sahibinin cüzdanı

- **İhraç:** ruhsat bir cüzdan adresine (MetaMask) verilir. Belge yüklenip zincir kaydı yazıldıktan sonra belediyenin
  imzaladığı ruhsat (VC) sahibin cüzdanına teklif olarak gider. VC, belgenin özetini (`documentHash`) içerir.
- **Açma ve gösterme:** sahip tek kullanımlık mesajları MetaMask ile imzalar (`services/wallet.py`). Zabıtaya 5 dakikalık,
  bir kez kullanılan kod gösterir.
- **Kontrol:** belediyenin imzası, sahibin imzası ve defterdeki son kayıt birlikte aranır. Belge özeti değiştiyse eski
  kopya geçersizdir (`superseded`). Askı ve kapanış yeni kayıttır (`POST /api/license/status`).
- **Kabul:** sahip ruhsatı kabul edince AA, belediyenin sahiplik belgesiyle `SAHIP_<ruhsatNo>` özniteliğini verir
  (`backend.grant_owner`, uid = cüzdan adresi).
- **Düzeltme isteme:** sahip cüzdanda doğru bilgiyi yazar ve MetaMask ile imzalar (`sahip.py`). Belediye `/redact`
  sayfasında doğru belgeyi yükleyip imzalar; redaction'ı yapan kişi (`uid`) sahibin cüzdan adresidir. Her kurum MetaMask
  imzasını, ruhsat numarasını ve düzeltilen belgenin zincirdeki özetini kendisi kontrol eder; imza yoksa onay vermez.
- Hikâyenin tamamı: `.venv/bin/python scripts/demo_wallet.py`

## Sınırlar

- Askı ya da kapanış yeni kayıt eklediği için aynı belgenin CID'i ve özeti önceki kayıtta da durur. Redaction yalnızca en
  güncel kaydı değiştirir: bu ruhsatlarda unutulma hakkı sonrasında önceki kayıtta eski CID ve özet kalır. Belgenin kendisi
  IPFS'ten silinir.
- Sahibin CP-ABE ve Schnorr anahtarları sunucudadır. MetaMask imzasını kurumlar kontrol eder, sözleşme etmez: 3 kurum
  anlaşırsa sahibin imzası olmadan da onun adına kayıt yazılabilir.
- Sahip yazdığı bilgileri imzalar, belediyenin sonradan yüklediği PDF'i değil. PDF'in içeriğine belediye kefildir.
- Sahip düzeltme yapınca cüzdan adresi zincirde ruhsatla ilişkilenir ve silinemez (`RecordRedacted.editor`).
- Ruhsatın kopyası sunucudaki cüzdan dosyasındadır; sahibin elinde olan yalnızca imza anahtarıdır.

- Besu'da blok geçmişi değişmez. `append` işleminin calldata'sında eski CID ve belge özeti kalır.
  Unutulma hakkı bu yüzden şu üç önleme dayanır: zincire kişisel veri yazılmaz, belge şifreli
  olarak IPFS'te durur ve redaction sonrasında eski CID IPFS'ten silinir (unpin + GC). Sözleşme
  yalnızca güncel durumu düzeltir. Bu sınır tezde tartışılmalıdır.
- Prototipte kullanıcı cüzdanları (`data/wallet/`) sunucuda tutuluyor ve E-Ruhsat'ta düzeltmeyi yapan
  kullanıcı arayüzden seçiliyor. Gerçek kullanımda anahtarlar kullanıcının cihazında olmalı ve
  çözme ile imzalama orada yapılmalı.
- Prototipte tek bir öznitelik otoritesi var ve roster sabit. Makaledeki çoklu otorite yapısı uygulanmadı.
- Sözleşme `approvedBy` alanını doğrulamaz, bu alan yalnızca bilgi amaçlıdır. Kurumların onay verdiğinin
  kanıtı h1 çakışmasıdır.
