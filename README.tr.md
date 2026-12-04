<h1 align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="assets/brand/readme-header-dark.svg">
    <source media="(prefers-color-scheme: light)" srcset="assets/brand/readme-header-light.svg">
    <img alt="seisgate" src="assets/brand/readme-header-light.svg" width="800">
  </picture>
</h1>

<p align="center"><a href="README.md">English</a> · <b>Türkçe</b></p>

**Proje durumu:** 0.1.0, ilk açık sürüm. API, komut satırı arayüzü ve kayıt modeli 1.0'dan önce
değişebilir; hata `code` değerleri kararlı sözleşmedir. Ayrıntılı belgeler İngilizcedir; bu
sayfa kısa bir Türkçe giriştir.

seisgate, kuvvetli yer hareketi deprem kayıtları için açık kaynaklı bir Python API'si ve komut
satırı aracıdır. Kayıtları resmî sağlayıcılardan sizin belirlediğiniz ölçütlerle getirir, tek
bir ortak kayıt modeline dönüştürür, yapılan her işlemin kaydını (provenance) tutar ve kayıtları
işler:

- birim dönüşümü, taban çizgisi düzeltmesi, Butterworth süzgeci, yeniden örnekleme ve integral;
- en büyük değerler, Arias şiddeti, belirgin süreler ve CAV;
- elastik tepki spektrumları;
- TBDY 2018'e göre kayıt seçimi ve genlik ölçekleme;
- PEER AT2, CSV ve JSON biçimlerinde dışa aktarma.

**Ücretsiz bir API, ücretsiz veri değil.** Hesap gerektiren bir sağlayıcı için her istekle
**kendi** kimlik bilgilerinizi gönderirsiniz. Bu bilgiler yalnızca o istek için kullanılır ve
hiçbir yerde saklanmaz. Sağlayıcının istek sınırları ve retleri olduğu gibi size iletilir;
yeniden denenmez, aşılmaya çalışılmaz. seisgate kayıt dosyalarının kopyasını tutmaz.

seisgate şunlar değildir:

- bir veri aynası ya da önbellek;
- bir tehlike hizmeti: tasarım spektrumu parametrelerini siz verirsiniz;
- bir spektral uyuşum aracı: yalnızca genlik ölçekleme yapılır; dalgacık düzeltmesi ya da
  yapay kayıt yoktur;
- bir sağlayıcının erişim kurallarını aşmanın bir yolu.

## Sağlayıcılar

| Sağlayıcı | Tür | Ne sunar | Kimlik doğrulama | Sınırlar |
|-----------|-----|----------|------------------|----------|
| AFAD TADAS (`tadas`) | canlı | Türkiye kuvvetli yer hareketi ağı; arama ve indirme (asc2) | gerekmez (AFAD'ın herkese açık misafir girişi) | misafir: bir indirme isteğinde en çok 10 kayıt |
| ESM (`esm`) | canlı | Engineering Strong Motion veritabanı (ORFEUS / INGV); arama ve indirme (DYNA 1.2) | arama açık; indirme için kendi ESM hesabınız ya da ESM jetonunuz | eventdata: istek başına en çok 1000 veri |
| PEER NGA-West2 (`peer`) | içe aktarma | ZIP dosyasını PEER'den tarayıcınızla siz indirirsiniz; seisgate onu içe aktarır | seisgate'te yok (PEER hesabınız sizde kalır) | PEER'in kendi sınırları: iki haftada yaklaşık 200, ayda 400 kayıt |

**Durum (Aralık 2026):** AFAD TADAS hizmetine 13 Kasım 2026'dan beri erişilemiyor; bu bir
sağlayıcı kesintisidir (1 Aralık 2026'da tarayıcıdan da doğrulandı; son kontrol 4 Aralık 2026).
AFAD'ın hizmeti geri gelene kadar seisgate, TADAS'ı `seisgate doctor` ve `GET /providers`
üzerinden "broken" olarak bildirir. ESM araması ve indirmesi 4 Aralık 2026'da canlı olarak
doğrulandı.

PEER'in oturum açma sayfası bir CAPTCHA arkasındadır ve seisgate bunu aşmaya çalışmaz; bu yüzden
PEER'e hiç bağlanmaz. İçe aktarılan kayıtlar diğerleri gibi işlenir, spektrumu hesaplanır ve
seçimde kullanılır. Ayrıntılar: [docs/providers/peer.md](docs/providers/peer.md).

## Hızlı başlangıç

Bir klondan kurulum (Python 3.11 ya da daha yenisi):

```bash
git clone https://github.com/ogunc/seisgate.git
cd seisgate
python -m pip install .
seisgate providers                     # kayıtlı sağlayıcılar, kimlik doğrulama, sınırlar
seisgate api                           # http://127.0.0.1:8000 adresinde HTTP API (/docs)
```

İlk istek olarak hesap gerektirmeyen bir ESM araması: 6 Şubat 2023 Mw 7.7 Pazarcık depreminin
25 km içindeki kayıtları:

```bash
curl "http://localhost:8000/search/esm?start_time=2023-02-06T01:00:00Z&end_time=2023-02-06T02:00:00Z&min_magnitude=7.5&max_distance_km=25"
```

Kayıt işleme ve içe aktarma:

```bash
seisgate process record.json --op units:to=g --op filter:bandpass,0.1,25 --force \
    --out record.AT2 --format at2
seisgate import peer peer_indirmem.zip --out records/
```

Docker ile: `docker build -t seisgate .` ve `docker run --rm -p 8000:8000 seisgate`. Tüm
yollar, örnekler ve hata sözlüğü: [docs/api.md](docs/api.md).

## TBDY 2018 kayıt seçimi

seisgate, TBDY 2018 yatay ve düşey tasarım spektrumlarını SDS ve SD1'den (ya da SS, S1 ve zemin
sınıfından) hesaplar ve kayıtları Bölüm 2.5 kurallarına göre seçip yalnızca genlik ölçekleme ile
hedef spektruma uydurur. İndirme sayısı sağlayıcının belgelenmiş sınırını hiçbir zaman aşmaz;
küme tamamlanamazsa sonuç "yetersiz küme" olarak bildirilir. Ayrıntılar:
[docs/selection.md](docs/selection.md).

## Veri ve atıf

seisgate hiçbir sağlayıcı verisini yeniden dağıtmaz; bu depodaki test verileri yapaydır.
seisgate ile edindiğiniz kayıtlar sağlayıcılarına aittir: kullandığınızda AFAD, ESM ya da PEER'e
atıf yapın ve sağlayıcının koşullarına uyun. Atıf metinleri [ATTRIBUTION.md](ATTRIBUTION.md)
dosyasındadır; seisgate'e atıf için [CITATION.cff](CITATION.cff).

## Katkı ve lisans

Katkı kuralları [CONTRIBUTING.md](CONTRIBUTING.md), güvenlik bildirimleri
[SECURITY.md](SECURITY.md), değişiklikler [CHANGELOG.md](CHANGELOG.md) dosyasındadır. Lisans:
MIT, bkz. [LICENSE](LICENSE).
