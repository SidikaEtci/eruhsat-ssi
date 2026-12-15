# Redakte edilebilir defter — Besu sözleşmeleri

| Sözleşme | Python arka ucu | Redaction koşulu |
|---|---|---|
| `RedactableLedger.sol` (TCH) | `besu_chain.py` | 3/5 kurum (h1) |
| `TpchLedger.sol` (TPCH) | `besu_tpch.py` | 3/5 kurum (h1), politikayı sağlayan kullanıcı (h2) ve kullanıcı imzası (σ_uid) |

İkisi de `DLChameleon.sol` kütüphanesini kullanır (2048 bit CH doğrulaması ve Schnorr).

## TCH defteri

`RedactableLedger.sol`, Python prototipindeki (`chain.py`) defteri 5 düğümlü Besu QBFT ağına taşır.
Sözleşme her yazmada Ateniese–de Medeiros chameleon hash'ini **kendisi doğrular**. Redaction için
oy toplamaz. Bunun yerine aynı `h` için geçerli yeni bir `(r', s')` ister. Trapdoor `x`, 5 kurum
arasında GJKR DKG ile 3/5 eşikle paylaşıldığı için böyle bir çakışmayı üretebilmek, en az 3 kurumun
birlikte çalıştığını kanıtlar. Sözleşme açılımı doğrular ama hangi kurumların onay verdiğini doğrulamaz.
`approvedBy` alanı yalnızca bilgi amaçlı olay verisidir.

| | Dosya defteri (`chain.py`) | Besu (`besu_chain.py`) |
|---|---|---|
| Kayıt yeri | `data/chain.json` | `RedactableLedger` sözleşmesi |
| CH doğrulaması | Python | Sözleşme (MODEXP ön derlemesi) ve zincir dışında Python |
| Kurumun gördüğü kayıt | Koordinatörün gönderdiği | Kurum *i*, kendi düğümünden okur (RPC 8544+*i*) |
| Eski açılımın tekrar oynatılması | Engel yok | `version` mesajda olduğu için reddedilir |

## Hash'e giren mesaj

```
E-Ruhsat|besu-v1|chain=<chainId>|ledger=<adres>|idx=<n>|ver=<sürüm>|<ns(ruhsatNo)><ns(cid)><ns(özet)><ns(durum)>|prev=<sha256(önceki h)>
ns(x) = <UTF-8 bayt uzunluğu>:<x>,
```

- `chain` ve `ledger` alanları, aynı açılımın başka bir ağa ya da sözleşmeye taşınmasını engeller.
- `prev` alanı kayıtları birbirine bağlar. Redaction `h`'yi değiştirmediği için sonraki kayıtların bağı korunur.
- `ver` her redaction'da artar. Redaction'dan sonra eski `(cid, r, s)` hâlâ eski mesajın geçerli bir
  açılımıdır. `ver` olmasaydı bu eski kayıt herkes tarafından zincire geri yazılabilirdi
  (`test_eski_acilim_tekrar_oynatilamaz`).
- Redaction yalnızca `cid` ve `docHash` alanlarını değiştirebilir. Ruhsat numarası ve durum sabittir.
  Devir, kapanış gibi durum değişiklikleri yeni kayıt (`append`) olarak eklenir.
- Gerekçe metni kişisel veri içerebileceği için zincire yalnızca SHA-256 özeti yazılır. Metnin kendisi
  zincir dışında `data/besu/reasons.json` dosyasında ve kurumların kayıtlarında durur.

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

| İşlem | TCH | TPCH |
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
../.venv/bin/python besu_chain.py deploy          # TCH, DKG'den sonra bir kez (data/besu/deployment.json)
../.venv/bin/python besu_tpch.py deploy           # TPCH (data/besu/tpch_deployment.json, AA hesabı aa.key)
cd .. && bash scripts/start_services.sh           # IPFS, pano, 5 kurum, AA (9100), API
bash scripts/test_redaction.sh                    # E-Ruhsat uçtan uca (TCH)
cd redactable && ../.venv/bin/python demo_tpch_besu.py   # TPCH senaryoları
```

`REDACTABLE_BACKEND=tpch|besu|file|auto` (varsayılan `auto`): TpchLedger kuruluysa TPCH, RedactableLedger
kuruluysa TCH, ikisi de kurulu değilse dosya defteri kullanılır.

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

## Sınırlar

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
