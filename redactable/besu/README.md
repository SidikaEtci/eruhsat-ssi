# Redakte edilebilir defter — Besu sözleşmesi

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

## Ölçümler (5 düğüm, QBFT, blok süresi 2 sn)

| İşlem | Gas |
|---|---|
| Sözleşme kurulumu | ~2.44 M |
| `append` (CH doğrulama + kayıt) | ~1.86 M |
| `redact` (CH doğrulama + güncelleme) | ~1.22 M |
| Tek CH doğrulaması (`chVerify`) | ~0.85 M |

Ağda gas fiyatı 0 olduğu için burada belirleyici olan para değil, blok gas kapasitesi ve süredir.
Maliyetin çoğu `g^s mod p` işleminden gelir (2047 bit üs).

## Kullanım

```bash
bash ~/besu-qbft/start.sh                         # 5 düğüm (RPC 8545-8549)
cd redactable && ../.venv/bin/python besu/build.py # yalnızca .sol değişirse (solc 0.8.24)
../.venv/bin/python besu_chain.py deploy          # DKG'den sonra bir kez (data/besu/deployment.json)
../.venv/bin/python besu_chain.py status
cd .. && bash scripts/start_services.sh && bash scripts/test_redaction.sh
```

`REDACTABLE_BACKEND=besu|file|auto` (varsayılan `auto`): sözleşme kuruluysa Besu, kurulu değilse dosya defteri kullanılır.
DKG yenilenirse `y` değişir. Bu durumda `deploy --force` ile yeni sözleşme kurulmalıdır.

## Sınırlar

- Besu'da blok geçmişi değişmez. `append` işleminin calldata'sında eski CID ve belge özeti kalır.
  Unutulma hakkı bu yüzden şu üç önleme dayanır: zincire kişisel veri yazılmaz, belge şifreli
  olarak IPFS'te durur ve redaction sonrasında eski CID IPFS'ten silinir (unpin + GC). Sözleşme
  yalnızca güncel durumu düzeltir. Bu sınır tezde tartışılmalıdır.
- TPCH katmanı (h2, σ_uid) henüz zincire taşınmadı. Aynı `DLChameleon.verify` fonksiyonu
  kayda özel `pk_etd` ile h2 için de, Schnorr imzası için de kullanılabilir.
