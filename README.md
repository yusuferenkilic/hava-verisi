# Hava durumu harita verisi

Bu klasör, uygulamadaki harita katmanlarını (sıcaklık, yağış, rüzgar, nem) üretir.
İki açık veri kaynağını birleştirir:

- **DWD ICON-EU** (yaklaşık 6,5 km): Avrupa ve Orta Doğu, yani Türkiye için yüksek çözünürlük.
- **NOAA GFS** (0,25°, kamu malı): dünyanın geri kalanı.

Veriyi **harita karolarına (tile)** çevirir ve **GitHub Pages** ile ücretsiz yayınlar. İki katman
üst üste biner, ICON-EU alanının kenarında yumuşakça birbirine geçer. Uygulama harita zemini gibi
yalnızca ekranda görünen karoları indirir; katman her yakınlaştırma düzeyinde dünyanın her yerini
kesintisiz kaplar.

22 zaman karesi × 4 katman üretilir (512 piksellik karolar).

Veri lisansları: DWD ICON-EU CC BY 4.0, NOAA GFS kamu malı. Uygulamada şu atıf görünmelidir:
"Contains modified data from Deutscher Wetterdienst (DWD), ICON-EU" ve "NOAA GFS".

## Kurulum (bir kez)

1. GitHub'da **herkese açık (public)** bir depo aç.
2. Bu klasörün **içindeki her şeyi** (`.github` dahil) deponun köküne yükle. `site/` yüklenmez.
3. **Settings → Pages → Source: GitHub Actions** seç.
4. **Actions → Hava verisini güncelle → Run workflow** de.
5. Bitince `https://KULLANICI.github.io/DEPO/meta.json` açılıyorsa yayın çalışıyor demektir.
6. Uygulamada `EXPO_PUBLIC_WEATHER_DATA_URL` değerini `https://KULLANICI.github.io/DEPO` yap.

İş akışı günde 12 kez bakar (`yeni_veri.py`), yalnızca yeni ICON-EU çalıştırması varsa (6 saatte bir) üretir.
Depoda 60 gün hiç değişiklik olmazsa GitHub zamanlanmış işleri durdurabilir; Actions sekmesinden yeniden açılır.

## Yerelde deneme

```
pip install -r requirements.txt
python build.py                 # site/ klasörünü üretir (birkaç dakika)
STEPS=0,3 python build.py       # hızlı test
```

## Notlar

- Kareler: model çalıştırmasından itibaren 0–78 saat (`STEPS` ile değişir).
- Paletler `build.py` içinde ve uygulamadaki `constants/mapLayers.ts` ile aynı olmalı.

## Nokta tahminleri (`points.py`)

Türkiye'deki **81 il ve 1002 ilçe** için saatlik tahmin üretir; Open-Meteo API'sine bağımlılığı
kaldırmak içindir. Çıktı statik JSON'dur, uygulama CDN'den (GitHub Pages) indirir; API ücreti ya da
limiti yoktur. Kaynaklar yalnızca ticari kullanıma uygun açık veridir: DWD ICON-EU (CC BY 4.0) ve
NOAA GFS (kamu malı). `build.py`'den sonra çalışır (`site/` klasörünü o sıfırlar); iş akışında
ayrı bir adımdır.

```
python points.py                          # 81 il, 240 saat
PROVINCES=istanbul,ankara,rize HOURS=48 BLEND=18,30 python points.py   # hızlı deneme
python points.py --export-places          # places.json'ı turkeyData.ts'den yeniden üretir
```

Ortam değişkenleri: `OUT_DIR` (varsayılan `site`), `PROVINCES` (virgüllü il id'leri), `HOURS`
(varsayılan 240), `BLEND` (`B0,B1`; varsayılan `102,120`), `WORKERS` (indirme işlem sayısı).

### Yer listesi

`points.py` il/ilçe koordinatlarını `weather-data/places.json` dosyasından okur (depoda yalnızca
`weather-data` varsa tek kaynak budur). Depoda `../constants/turkeyData.ts` de varsa ve
`places.json`'dan yeniyse o kullanılır. **`turkeyData.ts` değişince** `python points.py
--export-places` ile `places.json`'ı yenile ve ikisini birlikte yükle.

### Çıktı (`site/points/`)

`index.json` (çalıştırma bilgisi) ve her il için `<ilId>.json` (il merkezi + bütün ilçeler):

```
{
 "v": 1,
 "run": "2026-11-06T00:00:00Z",   // ICON-EU çalıştırması (UTC)
 "generated": "...Z",
 "start": "2026-11-06T03:00",     // ilk saat, Türkiye yerel saati (UTC+3, yaz saati yok), saat başı
 "hours": 240,                    // her dizinin uzunluğu
 "places": { "merkez": {...}, "<ilceId>": {...}, ... }
}
```

`merkez` ilin merkezidir (`turkeyData.ts` içindeki `merkez` ilçesi; Denizli'de böyle bir ilçe
olmadığı için il koordinatı kullanılır). İlçe id'leri iller arasında tekrar edebilir, bu yüzden
dosyalar il bazlıdır. Her yer için saatlik, eşit uzunlukta diziler:

| Alan | Anlam |
|------|-------|
| `t` | sıcaklık °C (1 ondalık) |
| `a` | hissedilen sıcaklık °C (1 ondalık) |
| `pp` | yağış ihtimali % (tam sayı) |
| `p` | saatlik yağış mm (1 ondalık); `start`'tan itibaren k. değer, k-1 ile k arasındaki saatin toplamıdır |
| `c` | WMO hava kodu (`constants/weatherCodes.ts` kümesinden) |
| `w` | rüzgar km/sa (tam sayı), `g` rüzgar hamlesi km/sa (tam sayı) |
| `wd` | rüzgarın estiği yön, derece (tam sayı 0-359; meteorolojik: kuzeyden esen 0, doğudan 90, güneyden 180, batıdan 270). `w`'nin U/V bileşenlerinden hesaplanır; ICON-EU/GFS karışımı bileşen düzeyinde yapıldığından yön de karışmış bileşenlerden çıkar. Rüzgar bileşenleri tam sıfırsa (pratikte hiç) 0; `w`=0 iken bile yön anlamlıdır (hız yuvarlanmıştır). Alan sonradan eklendi (şema `v:1` kalır): eski dosyalarda yoktur, okuyucu yoksa 0 varsaymalı |
| `h` | bağıl nem % (tam sayı) |
| `u` | UV indeksi (1 ondalık) |
| `d` | gündüz mü (1/0) |

İlk değer, ICON-EU çalıştırma anıdır (yerel saatle çalıştırma + 3 sa); önceki saatler yoktur.

### Kaynaklar ve zaman çizelgesi

- **ICON-EU** (`opendata.dwd.de`), değişkenler: `T_2M`, `U_10M`, `V_10M`, `RELHUM_2M`, `TOT_PREC`
  (birikimli; saatlik farkı alınır), `CLCT` (bulut), `VMAX_10M` (hamle), `CAPE_ML`. Dosyalar yeni
  `v1` adresinden üçgen ağda gelir; `dwd.py` bunları 0,0625° ızgaraya barisentrik doğrusal yöntemle
  çevirir. Yalnızca **00/06/12/18 UTC** çalıştırmaları 120 saate ulaşır (03/09/15/21 yalnızca 48
  saat), bu yüzden yalnız onlar kullanılır. 0-78 saat saatlik, 81-120 saat 3 saatlik adımlardır;
  3 saatlik kısım saatliğe doğrusal (yağış için eşit paylaştırarak) genişletilir.
- **GFS** (NOMADS grib filter, Türkiye alt bölgesi, her dosya ~35 KB): `TMP` 2 m, `UGRD`/`VGRD` 10 m,
  `RH` 2 m, `PRATE` yüzey (ortalama), `TCDC` tüm atmosfer, `GUST` yüzey, `CAPE` yüzey. 3 saatlik
  adımlardır, saatliğe genişletilir. GFS'in 6 saatlik ortalama pencereleri 3 saatlik bloğa ayrılır.
- ICON-EU 0-102. saat, **102-120. saat arasında ICON-EU'dan GFS'e smoothstep ağırlıklı geçiş**,
  120. saatten sonra yalnızca GFS (toplam 240 saat). ICON-EU 120 saatte bittiği için geçiş
  penceresi 114-126 yerine 102-120 seçildi. GFS alınamazsa ufuk 121 saate düşer (ICON-EU yalnız).
- Hücre değerleri il/ilçe koordinatlarında örneklenir: sıcaklık, rüzgar bileşenleri ve nem için
  önceden süzülmüş kübik, yağış/bulut/hamle/CAPE için doğrusal.

### Türetilen alanlar ve sınırları (hepsi YAKLAŞIK)

- **Yağış ihtimali (`pp`) gerçek bir olasılık değildir.** Modelde (topluluk/ensemble olmadan)
  doğrudan olasılık yok. "Komşuluk olasılığı" uygulanır: ilgili saat için yerin ±0,25° (~25 km)
  yarıçaplı komşuluğundaki model hücrelerinden ≥ 0,1 mm/sa yağış verenlerin oranı, zamanda ±1 saat
  kutu ortalamasıyla yumuşatılır. Bu, yağışın *alansal yaygınlığını* gösterir; tekil model
  çalıştırmasının yer ve zaman hatasını (kaymasını) yansıtmaz, güvenilirlik (kalibrasyon) garantisi
  yoktur ve ayrıntılı günlerde (3 saatlik GFS bloklarında, 5 hücrelik komşulukla) kabadır.
  Tek bir yağmur hücresi 4-5 gün sonrası için "%100" demek değildir.
- **Hava kodu (`c`)** kural tabanlıdır: yağış yoksa bulut örtüsünden (<15: 0, <40: 1, <70: 2,
  ≥70: 3); sis (45/48) yalnız yağış yok + nem ≥ 97 + rüzgar < 8 km/sa + bulut ≥ 80 + gece/sabah
  (21-09) hepsi birlikte sağlanırsa; yağışta 2 m sıcaklık ≤ 0,5 °C ise kar (71/73/75), değilse
  çisenti (51/53) ve yağmur (61/63/65). CAPE ≥ 100 J/kg ve yağış ≥ 0,5 mm/sa ise sağanak
  (80/81/82; karda 85/86), CAPE ≥ 800 J/kg ve yağış ≥ 1 mm/sa ise gök gürültüsü (95).
  Üretilmeyenler: 56/57, 66/67 (dondurucu), 77, 96, 99 (dolu). 0,5-2 °C arasında karla yağmur
  karışımı için uygun WMO kodu olmadığından yağmur kodu verilir; yağış türü yalnız 2 m sıcaklığa
  bakar (soğuk katman, ıslak termometre sıcaklığı vb. yok). Model CAPE'i konvektif sağanağı
  kabaca yakalar; bölgesel gök gürültüsü kaçırılabilir ya da fazla bildirilebilir.
- **Hissedilen sıcaklık (`a`)**: T ≤ 10 °C'de rüzgar soğuması (Kanada/NWS formülü), T ≥ 27 °C'de
  sıcaklık indeksi (NWS Steadman/Rothfusz); arada (10-18 ve 20-27 °C) doğrusal geçiş, 18-20 °C
  arası sıcaklığın kendisi. Güneş ışınımı ve rakım hesaba katılmaz. Sıcaklık indeksi çok nemli ve
  sıcak havada Open-Meteo'nun hissedilen sıcaklığından belirgin yüksek çıkabilir.
- **UV (`u`)** ölçüm değil, tahmindir: açık gökyüzü UVI ≈ 12,5·cos(zenit)^2,42 (11,5 ile
  kırpılır), × (1 − 0,75·bulut^3,4). Ozon, rakım, kar yansıması yok sayılır.
- **Gündüz (`d`)**: güneş merkezi ufkun üstündeyse 1 (kırılma yok; Spencer yaklaşımı, ~0,3°).
- Sıcaklık ve diğer alanlarda **rakım düzeltmesi yoktur**: yer, model ızgarasının (ICON-EU ~6,5 km,
  GFS ~25 km) yüksekliğindeki değeri alır. Dağlık ilçelerde (örn. vadi ile yayla) gerçek sıcaklık
  birkaç derece farklı olabilir. ICON-EU ile GFS arasındaki sistematik farklar 102-120. saat
  geçişinde hafif görünebilir.

### Geçmiş arşivi (`history.py`)

Uygulamadaki "10 günlük geçmiş + tahmin" grafiğinin **geçmiş** yarısı için kayan arşiv; Open-Meteo arşiv
API'sine (ticari kullanıma kapalı) bağımlılığı kaldırır. `points.py`'den SONRA çalışır ve her il için
`site/history/<ilId>.json` ile `site/history/index.json` yazar.

**Nasıl biriktirir:** her çalışmada nokta dosyasının yalnızca *gerçekleşmiş başı* alınır (ICON-EU
çalıştırma anından "şimdi"ye kadar, en çok 12 saat): ilk 6 saat (k < 6) arşivdeki değerin üzerine yazar,
6-12. saatler yalnızca boşluğu doldurur (yeni çalıştırma gelmediyse saat boş kalmasın; sonra gelen
kısa vadeli değer üzerine yazar). Dosyanın ilk saatinin yağışı alınmaz (gerçekleşmiş değil). Aynı saat
tekrar okunsa sonuç aynıdır (aynı çalıştırma iki kez), yani betik tekrar çalıştırmaya dayanıklıdır.
Saatlik tutulur, günlük toplamları uygulama hesaplar (bugün: arşivdeki ön saatler + tahmin).

**Önceki arşiv nasıl taşınır:** Actions her çalışmada temiz başlar ve `site/` sıfırlanır. Bu yüzden
`HISTORY_PREV_URL` (iş akışında `https://<sahip>.github.io/<depo>`; özel alan adı ya da
`<sahip>.github.io` deposu için depo değişkeni `PAGES_URL`) adresindeki YAYINLANMIŞ `history/<il>.json`
dosyaları çalışmanın başında indirilip yeni değerlerle birleştirilir, 10 günden eski saatler atılır.
Ek izin, depo kaydı ya da cache/artifact kotası gerekmez. Dosya yoksa (404; ilk yayın) o il boş başlar.
Ağ/sunucu hatasında (404 dışı) betik HATA verir, deploy çalışmaz: önceki yayın (arşiv) yerinde kalır,
sonraki çalışma yeniden dener; sessizce boş başlayıp birikimi silmek yerine bu tercih edildi.

```
HISTORY_PREV_URL=https://KULLANICI.github.io/DEPO python history.py
```

Ortam değişkenleri: `OUT_DIR` (varsayılan `site`), `HISTORY_PREV_URL` (boşsa önceki arşiv aranmaz),
`HISTORY_NOW` (`2026-11-06T09:30:00Z`; yalnızca deneme).

Dosya (`site/history/<ilId>.json`): `{"v":1,"generated","start":"YYYY-MM-DDT00:00","hours":N,
"places":{"merkez":{"t":[...],"p":[...],"c":[...],"w":[...],"h":[...]}, ...}}`. `start` Türkiye yerel
saati (UTC+3), pencere başı = bugünden 10 gün önce 00:00; her dizi N uzunlukta, kayıp saat `null`.
`t` °C, `p` mm/sa (önceki saatin toplamı, `points` ile aynı), `c` WMO kodu, `w` km/sa, `h` %.
İstanbul (40 yer) dolu pencerede yaklaşık 250 KB ham.

**Uygulama:** `fetchHistory` önce bu dosyayı (ve nokta tahminini) okur; 10 geçmiş günün hepsi en az 18 saat
sıcaklık ve yağış içermiyorsa (arşiv henüz dolmadı, boşluk, bayat dosya), dosya yoksa ya da konum Türkiye dışındaysa
Open-Meteo yedeğine düşer. **Yayından önce hat çalışmaya başlamalıdır:** ilk ~10 gün grafik Open-Meteo'dan gelir.

### Maliyet

Ölçülen tam çalıştırma (81 il, 1003 nokta, 240 saat, yerel Windows makine): ICON-EU 93 adım × 8
değişken = 744 dosya (~760 MB indirme, işlem havuzuyla paralel, ~30 sn) + GFS 48 küçük istek
(~1,6 MB; NOMADS'a nazik olmak için aralarında 0,7 sn bekler, ~65 sn); toplam yaklaşık 100 sn.
Çıktı 6,7 MB ham, 1,3 MB gzip; en büyük dosya İstanbul (40 yer): 267 KB ham, 46 KB gzip.

### Testler

```
python -m unittest discover -s tests -v                       # birim testleri (ağsız; geçmiş arşivi: tests/test_history.py)
POINTS_E2E=1 python -m unittest tests.test_e2e -v             # gerçek veri: İstanbul, Ankara, Rize
POINTS_E2E=1 POINTS_E2E_HOURS=48 POINTS_E2E_BLEND=18,30 python -m unittest tests.test_e2e -v   # hızlı
python tests/test_e2e.py <OUT_DIR>                            # var olan çıktıyı (81 il) doğrula
```
