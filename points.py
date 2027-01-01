"""
Türkiye'deki tüm il ve ilçeler için saatlik NOKTA TAHMİNİ üretir (statik JSON).

Open-Meteo API'sine bağımlılığı kaldırmak için yazıldı. Yalnızca ticari kullanıma uygun,
ücretsiz açık veriler kullanılır:
  - DWD ICON-EU (CC BY 4.0), ~6,5 km, saatlik (0-78 sa), sonra 3 saatlik (81-120 sa)
  - NOAA GFS (kamu malı), 0,25 derece, 3 saatlik (NOMADS "grib filter", alt bölge)

Zaman çizelgesi (t = ICON-EU çalıştırmasından itibaren saat):
  0 .. B0          yalnızca ICON-EU
  B0 .. B1         ICON-EU ile GFS arasında yumuşak (smoothstep) geçiş  (varsayılan 102..120)
  B1 .. ufuk       yalnızca GFS (3 saatlik adımlar saatliğe genişletilir)
ICON-EU uzun çalıştırmaları yalnızca 00/06/12/18 UTC'de 120 saate ulaşır (03/09/15/21
çalıştırmaları 48 saatte biter), bu yüzden yalnızca 00/06/12/18 çalıştırmaları kullanılır.
Dizinin ilk saati ICON çalıştırma anıdır (örn. 00Z çalıştırması -> yerel 03:00).

Çıktı (OUT_DIR/points/):
  index.json           çalıştırma bilgisi
  <ilId>.json          il merkezi ("merkez") + tüm ilçeler; şema README.md içinde

Kullanım:
  py points.py                      tam çalıştırma (81 il, 240 saat)
  PROVINCES=istanbul,ankara,rize HOURS=48 BLEND=18,30 py points.py   hızlı deneme
  py points.py --export-places      weather-data/places.json kopyasını yeniden üretir

Ortam değişkenleri: OUT_DIR (varsayılan site), PROVINCES (virgüllü il id listesi),
HOURS (varsayılan 240), BLEND ("B0,B1", varsayılan "102,120"; B1 <= 120), WORKERS.

Türkiye'de yaz saati yok: yerel saat = UTC+3 sabit.
"""
import datetime as dt
import json
import math
import os
import re
import shutil
import sys
import time
import warnings
from concurrent.futures import ProcessPoolExecutor
from multiprocessing import get_context

import numpy as np
import requests
from requests.adapters import HTTPAdapter
from scipy.ndimage import convolve, map_coordinates, spline_filter
from urllib3.util.retry import Retry

import dwd

warnings.filterwarnings("ignore")

HERE = os.path.dirname(os.path.abspath(__file__))
NOMADS = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl"
NOMADS_IDX = "https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/prod"
OUT = os.environ.get("OUT_DIR", "site")

TR_OFFSET_H = 3  # Türkiye yerel saati = UTC+3 (yaz saati yok)
SCHEMA_VERSION = 1

# Türkiye çevresi kırpma kutusu (derece). İlçeler 35.9-42.1 N, 25.9-44.6 E aralığında;
# komşuluk yarıçapı ve kübik örnekleme için kenarlarda pay bırakıldı.
BOX_LAT = (35.5, 42.5)
BOX_LON = (25.5, 45.5)

# ICON-EU değişkenleri: kısa ad -> DWD v1 değişken adı
ICON_VARS = {
    "t": "T_2M",
    "u": "U_10M",
    "v": "V_10M",
    "rh": "RELHUM_2M",
    "tp": "TOT_PREC",  # çalıştırma başından birikimli (kg/m2)
    "cc": "CLCT",  # toplam bulut örtüsü %
    "gust": "VMAX_10M",  # son aralıktaki azami 10 m rüzgar (hamle), m/s
    "cape": "CAPE_ML",  # J/kg
}
ICON_LAST_STEP = 120

# Yağış ihtimali (komşuluk olasılığı) parametreleri
PP_RADIUS_DEG = 0.25  # yaklaşık 25 km
PP_THRESHOLD_MM = 0.1  # mm/sa

# Sınıflandırma eşikleri (ayrıntılı açıklama weather_code içinde)
UV_MAX = 11.5

SESSION = requests.Session()
_retry = Retry(total=6, backoff_factor=2, status_forcelist=[429, 500, 502, 503, 504])
SESSION.mount("https://", HTTPAdapter(max_retries=_retry))


def log(*a):
    print(*a, flush=True)


# ─── Yerler (il / ilçe) ───────────────────────────────────────────────────────
def parse_turkey_ts(text):
    """constants/turkeyData.ts (JSON biçimli TypeScript) -> TURKEY_DATA listesi."""
    i = text.index("TURKEY_DATA")
    j = text.index("[", text.index("=", i))
    data, _ = json.JSONDecoder().raw_decode(text[j:])
    return data


def normalize_places(data):
    """
    -> [{"id","name","places":[(anahtar, ad, enlem, boylam), ...]}]
    Anahtar "merkez" il merkezidir; ilçe id'leri olduğu gibi kullanılır. "merkez" ilçesi
    olmayan illerde (örn. Denizli) il koordinatı "merkez" olarak eklenir.
    """
    out = []
    for p in data:
        districts = p.get("districts", [])
        places = []
        seen = set()
        center = None
        for d in districts:
            if d["id"] == "merkez":
                center = ("merkez", d["name"], float(d["lat"]), float(d["lon"]))
        if center is None:
            center = ("merkez", p["name"], float(p["lat"]), float(p["lon"]))
        places.append(center)
        seen.add("merkez")
        for d in districts:
            if d["id"] in seen:
                continue
            seen.add(d["id"])
            places.append((d["id"], d["name"], float(d["lat"]), float(d["lon"])))
        out.append({"id": p["id"], "name": p["name"], "places": places})
    return out


def places_json_path():
    return os.path.join(HERE, "places.json")


def turkey_ts_path():
    return os.path.normpath(os.path.join(HERE, "..", "constants", "turkeyData.ts"))


def export_places(dst=None):
    """TURKEY_DATA'dan weather-data/places.json üretir (depoda yalnızca weather-data varsa)."""
    dst = dst or places_json_path()
    with open(turkey_ts_path(), encoding="utf8") as f:
        data = parse_turkey_ts(f.read())
    slim = [
        {
            "id": p["id"], "name": p["name"], "lat": p["lat"], "lon": p["lon"],
            "districts": [
                {"id": d["id"], "name": d["name"], "lat": d["lat"], "lon": d["lon"]}
                for d in p["districts"]
            ],
        }
        for p in data
    ]
    with open(dst, "w", encoding="utf8") as f:
        json.dump(slim, f, ensure_ascii=False, separators=(",", ":"))
    return dst


def load_places():
    """
    Önce weather-data/places.json aranır (depoda yalnızca weather-data varsa tek kaynak);
    ../constants/turkeyData.ts places.json'dan daha yeniyse (koordinat düzeltmesi sonrası
    eski kopya kullanılmasın diye) o tercih edilir.
    """
    pj, ts = places_json_path(), turkey_ts_path()
    use_ts = os.path.exists(ts) and (
        not os.path.exists(pj) or os.path.getmtime(ts) > os.path.getmtime(pj)
    )
    if use_ts:
        if os.path.exists(pj):
            log("Uyarı: places.json, turkeyData.ts'den eski; turkeyData.ts kullanılıyor "
                "(yenilemek için: py points.py --export-places)")
        with open(ts, encoding="utf8") as f:
            data = parse_turkey_ts(f.read())
    elif os.path.exists(pj):
        with open(pj, encoding="utf8") as f:
            data = json.load(f)
    else:
        sys.exit("Yer listesi bulunamadı (weather-data/places.json ya da ../constants/turkeyData.ts)")
    return normalize_places(data)


# ─── GRIB okuma (eccodes, bellekte) ───────────────────────────────────────────
def split_grib(raw):
    """Birden çok GRIB2 mesajı içeren baytları mesajlara böler."""
    pos = 0
    while pos < len(raw):
        if raw[pos:pos + 4] != b"GRIB":
            raise ValueError("GRIB değil (sunucu hata sayfası döndürmüş olabilir)")
        ln = int.from_bytes(raw[pos + 8:pos + 16], "big")
        yield raw[pos:pos + ln]
        pos += ln


def _axis(first, inc, n, positive):
    return first + (np.arange(n) * inc if positive else -np.arange(n) * inc)


def decode_message(msg, box=True):
    """
    Tek GRIB2 mesajı -> dict(short, level_type, level, step_type, start, end, lats, lons, vals)
    Enlem ve boylam artan sırada; boylam -180..180; `box` ise Türkiye kutusuna kırpılır.
    """
    import eccodes

    h = eccodes.codes_new_from_message(msg)
    try:
        g = lambda k: eccodes.codes_get(h, k)
        ni, nj = int(g("Ni")), int(g("Nj"))
        lats = _axis(g("latitudeOfFirstGridPointInDegrees"), g("jDirectionIncrementInDegrees"),
                     nj, bool(g("jScansPositively")))
        lons = _axis(g("longitudeOfFirstGridPointInDegrees"), g("iDirectionIncrementInDegrees"),
                     ni, not bool(g("iScansNegatively")))
        lons = ((lons + 180.0) % 360.0) - 180.0
        vals = eccodes.codes_get_values(h).reshape(nj, ni)
        info = {
            "short": g("shortName"), "level_type": g("typeOfLevel"), "level": int(g("level")),
            "step_type": g("stepType"),
            "start": int(eccodes.codes_get_long(h, "startStep")),
            "end": int(eccodes.codes_get_long(h, "endStep")),
        }
    finally:
        eccodes.codes_release(h)
    if lats[0] > lats[-1]:
        lats, vals = lats[::-1], vals[::-1, :]
    if np.any(np.diff(lons) < 0):
        order = np.argsort(lons)
        lons, vals = lons[order], vals[:, order]
    if box:
        m = 0.001
        ri = np.where((lats >= BOX_LAT[0] - m) & (lats <= BOX_LAT[1] + m))[0]
        ci = np.where((lons >= BOX_LON[0] - m) & (lons <= BOX_LON[1] + m))[0]
        lats, lons = lats[ri[0]:ri[-1] + 1], lons[ci[0]:ci[-1] + 1]
        vals = vals[ri[0]:ri[-1] + 1, ci[0]:ci[-1] + 1]
    info.update(lats=lats, lons=lons, vals=vals.astype("float32"))
    return info


def http_get(url, tries=4, timeout=(30, 240)):
    last = None
    for i in range(tries):
        try:
            r = SESSION.get(url, timeout=timeout)
            r.raise_for_status()
            return r.content
        except requests.RequestException as e:
            last = e
            time.sleep(2 * (i + 1))
    raise RuntimeError(f"İndirilemedi: {url}: {last}")


def head_ok(url):
    try:
        return SESSION.head(url, timeout=60).status_code == 200
    except requests.RequestException:
        return False


# ─── ICON-EU ──────────────────────────────────────────────────────────────────
def icon_native_steps(last):
    """
    ICON-EU uzun çalıştırma adımları: 0-78 saatlik, 81-120 üç saatlik. `last` saatini
    kapsayan en küçük adım kümesi (last'ten büyük ilk adım dahil).
    """
    allsteps = list(range(0, 79)) + list(range(81, ICON_LAST_STEP + 1, 3))
    out = [s for s in allsteps if s <= last]
    nxt = [s for s in allsteps if s >= last]
    if nxt and nxt[0] not in out:
        out.append(nxt[0])
    return out


def icon_url(run, var, step):
    return dwd.file_url(run, ICON_VARS[var], step)


def find_icon_run(last_step, now=None):
    """Tüm değişkenlerde `last_step` dosyası hazır olan en yeni 00/06/12/18 UTC çalıştırması."""
    now = (now or dt.datetime.now(dt.timezone.utc)).replace(minute=0, second=0, microsecond=0)
    run = now.replace(hour=now.hour - now.hour % 6)
    for _ in range(6):
        if (
            all(head_ok(icon_url(run, v, last_step)) for v in ICON_VARS)
            and head_ok(dwd.file_url(run, "CLAT", 0))
            and head_ok(dwd.file_url(run, "CLON", 0))
        ):
            return run
        run -= dt.timedelta(hours=6)
    sys.exit("Uygun ICON-EU (00/06/12/18) çalıştırması bulunamadı")


_WORKER_REGRIDDER = None


def _init_icon_worker(regridder):
    global _WORKER_REGRIDDER
    _WORKER_REGRIDDER = regridder


def fetch_icon(url):
    """(url) -> (lats, lons, vals, indirilen bayt) Türkiye kutusuna örneklenmiş alan. İşlem havuzunda çalışır."""
    raw = http_get(url)
    vals = _WORKER_REGRIDDER.apply(dwd.decode_values(raw))
    return _WORKER_REGRIDDER.lats, _WORKER_REGRIDDER.lons, vals, len(raw)


# ─── GFS ──────────────────────────────────────────────────────────────────────
def gfs_idx(run, fh):
    return (
        f"{NOMADS_IDX}/gfs.{run:%Y%m%d}/{run:%H}/atmos/"
        f"gfs.t{run:%H}z.pgrb2.0p25.f{fh:03d}.idx"
    )


def gfs_url(run, fh):
    """
    NOMADS grib filter, Türkiye alt bölgesi. Doğrulanan değişkenler (GRIB kısa adı):
    TMP 2 m (2t), UGRD/VGRD 10 m (10u/10v), RH 2 m (2r), PRATE surface (prate; hem anlık
    hem ortalama gelir, ortalama kullanılır), TCDC entire atmosphere (tcc), GUST surface
    (gust), CAPE surface (cape).
    """
    f = f"gfs.t{run:%H}z.pgrb2.0p25.f{fh:03d}"
    return (
        f"{NOMADS}?dir=%2Fgfs.{run:%Y%m%d}%2F{run:%H}%2Fatmos&file={f}"
        "&var_TMP=on&var_UGRD=on&var_VGRD=on&var_RH=on&var_PRATE=on&var_TCDC=on"
        "&var_GUST=on&var_CAPE=on"
        "&lev_2_m_above_ground=on&lev_10_m_above_ground=on&lev_surface=on"
        "&lev_entire_atmosphere=on"
        f"&subregion=&leftlon={BOX_LON[0]}&rightlon={BOX_LON[1]}"
        f"&toplat={BOX_LAT[1]}&bottomlat={BOX_LAT[0]}"
    )


def gfs_native_hours(k_first, k_last, off):
    """
    GFS tahmin saatleri (3'ün katları) ve ICON'a göre zaman kayması `off` (GFS çalıştırması
    - ICON çalıştırması, saat). k_first'ten önce bir adım fazla alınır: 6 saatlik yağış
    ortalamasından 3 saatlik bloğu ayırmak için önceki 3 saatlik blok gerekir.
    """
    lo = max(3, ((k_first - off) // 3) * 3 - 3)
    hi = int(math.ceil((k_last - off) / 3.0)) * 3
    return list(range(lo, hi + 1, 3))


def find_gfs_run(icon_run, k_first, k_last, now=None):
    now = (now or dt.datetime.now(dt.timezone.utc)).replace(minute=0, second=0, microsecond=0)
    run = now.replace(hour=now.hour - now.hour % 6)
    for _ in range(6):
        off = int((run - icon_run).total_seconds() // 3600)
        hrs = gfs_native_hours(k_first, k_last, off)
        if hrs[-1] <= 384 and head_ok(gfs_idx(run, hrs[-1])):
            return run, off, hrs
        run -= dt.timedelta(hours=6)
    return None, 0, []


def fetch_gfs(run, fh):
    """Bir tahmin saati -> dict(t,u,v,rh,gust,cc,cape: alan; prate: (başlangıç, bitiş, alan))."""
    raw = http_get(gfs_url(run, fh), tries=5)
    out = {}
    lats = lons = None
    for msg in split_grib(raw):
        d = decode_message(msg)
        lats, lons = d["lats"], d["lons"]
        s, lt, st = d["short"], d["level_type"], d["step_type"]
        if s == "2t" and lt == "heightAboveGround":
            out["t"] = d["vals"]
        elif s == "2r" and lt == "heightAboveGround":
            out["rh"] = d["vals"]
        elif s == "10u":
            out["u"] = d["vals"]
        elif s == "10v":
            out["v"] = d["vals"]
        elif s == "gust" and st == "instant":
            out["gust"] = d["vals"]
        elif s == "cape" and lt == "surface" and st == "instant":
            out["cape"] = d["vals"]
        elif s == "tcc" and st == "instant":
            out["cc"] = d["vals"]
        elif s == "prate" and st == "avg":
            out["prate"] = (d["start"], d["end"], d["vals"])
    need = {"t", "rh", "u", "v", "gust", "cape", "cc", "prate"}
    if not need <= out.keys():
        raise RuntimeError(f"GFS f{fh:03d}: eksik değişken: {sorted(need - out.keys())}")
    out["lats"], out["lons"] = lats, lons
    out["nbytes"] = len(raw)
    return out


def gfs_block_rates(prate_list):
    """
    GFS PRATE ortalamaları (kg/m2/s) -> 3 saatlik blok yağış hızı (mm/sa).
    GFS ortalama pencereleri 6 saatlik döngüde sıfırlanır: fh%6==3 için (fh-3, fh] pencere
    (3 sa), fh%6==0 için (fh-6, fh] pencere (6 sa). 6 saatlik pencerede son 3 saatlik hız:
    r2 = 2*ort6 - r1 (r1 önceki 3 saatlik bloktur). `prate_list`: sıralı (start, end, alan).
    İlk eleman 6 saatliyse hesaplanamaz (NaN).
    """
    out = []
    for i, (a, b, f) in enumerate(prate_list):
        r = f.astype("float64") * 3600.0
        if b - a == 3:
            out.append(np.clip(r, 0, None))
        elif b - a == 6 and i > 0:
            out.append(np.clip(2.0 * r - out[i - 1], 0, None))
        elif b - a == 6:
            out.append(np.full_like(r, np.nan))
        else:  # beklenmeyen pencere: ortalamayı blok hızı say
            out.append(np.clip(r, 0, None))
    return out


# ─── Örnekleme ve yağış ihtimali ──────────────────────────────────────────────
class Field:
    """Düzenli ızgara; (lat, lon) noktalarında kübik (önceden süzülmüş) ya da doğrusal örnekleme."""

    def __init__(self, lats, lons, vals, cubic=True):
        self.lat0, self.lon0 = float(lats[0]), float(lons[0])
        self.dlat = float((lats[-1] - lats[0]) / (len(lats) - 1))
        self.dlon = float((lons[-1] - lons[0]) / (len(lons) - 1))
        self.cubic = cubic
        v = np.asarray(vals, dtype="float64")
        self.data = spline_filter(v, order=3, mode="nearest") if cubic else v

    def at(self, lat, lon):
        fr = (np.atleast_1d(np.asarray(lat, dtype="float64")) - self.lat0) / self.dlat
        fc = (np.atleast_1d(np.asarray(lon, dtype="float64")) - self.lon0) / self.dlon
        return map_coordinates(
            self.data, [fr, fc], order=3 if self.cubic else 1, mode="nearest", prefilter=False
        )


def neighborhood_fraction(wet, dlat, dlon, radius_deg=PP_RADIUS_DEG):
    """
    Komşuluk olasılığı: her hücre için, `radius_deg` yarıçaplı (derece uzayında) daire
    içindeki hücrelerden yağışlı olanların oranı (0..1). Kenarlarda en yakın değer çoğaltılır.
    ICON-EU (0,0625 derece) için yarıçap 4 hücre (49 hücre); GFS (0,25 derece) için
    merkez + 4 komşu (5 hücre).
    """
    ry = int(math.floor(radius_deg / dlat + 1e-9))
    rx = int(math.floor(radius_deg / dlon + 1e-9))
    yy, xx = np.mgrid[-ry:ry + 1, -rx:rx + 1]
    mask = ((yy * dlat) ** 2 + (xx * dlon) ** 2) <= radius_deg ** 2 + 1e-9
    kernel = mask / mask.sum()
    return convolve(np.asarray(wet, dtype="float64"), kernel, mode="nearest")


def smooth_time(a, half=1):
    """Son eksende ±half hücrelik kutu ortalaması (uçlarda en yakın değer çoğaltılır)."""
    if half <= 0:
        return a
    pad = np.concatenate(
        [np.repeat(a[..., :1], half, axis=-1), a, np.repeat(a[..., -1:], half, axis=-1)], axis=-1
    )
    acc = np.zeros_like(a, dtype="float64")
    for i in range(2 * half + 1):
        acc += pad[..., i:i + a.shape[-1]]
    return acc / (2 * half + 1)


def to_hourly_linear(xs, y, ks):
    """xs (n,) artan zamanlar, y (P, n) -> ks (m,) saatlerinde doğrusal interpolasyon."""
    xs = np.asarray(xs, dtype="float64")
    ks = np.asarray(ks, dtype="float64")
    idx = np.clip(np.searchsorted(xs, ks, side="right") - 1, 0, len(xs) - 2)
    w = np.clip((ks - xs[idx]) / (xs[idx + 1] - xs[idx]), 0, 1)
    return y[:, idx] * (1 - w) + y[:, idx + 1] * w


def to_hourly_block(xs, y, ks):
    """
    Blok değerleri: y[:, i], (xs[i-1], xs[i]] saatleri için geçerli (parçalı sabit). İlk
    elemanın bloğu tanımsızdır; xs[0] ve altı ilk gerçek blokla doldurulur.
    """
    xs = np.asarray(xs)
    idx = np.clip(np.searchsorted(xs, np.asarray(ks), side="left"), 1, len(xs) - 1)
    return y[:, idx]


# ─── Güneş konumu, gündüz, UV ─────────────────────────────────────────────────
def solar_cos_zenith(lat_deg, lon_deg, times):
    """
    Güneş zenit açısının kosinüsü (Spencer 1971 Fourier yaklaşımı; ~0,1-0,5 derece doğruluk,
    kırılma yok). lat/lon (P,) ya da (P,1), times: numpy datetime64 (UTC) (m,). -> (P, m)
    """
    t = np.asarray(times).astype("datetime64[m]")
    day = t.astype("datetime64[D]")
    year0 = t.astype("datetime64[Y]").astype("datetime64[D]")
    doy = (day - year0).astype(int)  # 0 tabanlı
    hour = (t - day.astype("datetime64[m]")).astype(float) / 60.0
    gam = 2 * np.pi / 365.0 * (doy + (hour - 12) / 24.0)
    eqt = 229.18 * (0.000075 + 0.001868 * np.cos(gam) - 0.032077 * np.sin(gam)
                    - 0.014615 * np.cos(2 * gam) - 0.040849 * np.sin(2 * gam))  # dakika
    decl = (0.006918 - 0.399912 * np.cos(gam) + 0.070257 * np.sin(gam)
            - 0.006758 * np.cos(2 * gam) + 0.000907 * np.sin(2 * gam)
            - 0.002697 * np.cos(3 * gam) + 0.00148 * np.sin(3 * gam))
    lat = np.radians(np.asarray(lat_deg, dtype="float64")).reshape(-1, 1)
    lon = np.asarray(lon_deg, dtype="float64").reshape(-1, 1)
    tst = hour * 60.0 + eqt + 4.0 * lon  # gerçek güneş saati (dakika)
    ha = np.radians(tst / 4.0 - 180.0)
    return np.sin(lat) * np.sin(decl) + np.cos(lat) * np.cos(decl) * np.cos(ha)


def uv_index(cos_zen, cloud_pct):
    """
    UV indeksi TAHMİNİ (ölçüm değil, ozon ve rakım yok sayılır):
      açık gökyüzü UVI ~ 12.5 * cos(zenit)^2.42  (zenit >= 90 derece ise 0; Allaart ve ark.
      tipi basit formül, ozon ~300 DU varsayımı), UV_MAX ile kırpılır
      bulut azaltması: 1 - 0.75 * bulut^3.4  (bulut 0..1)
    """
    mu = np.clip(cos_zen, 0, None)
    clear = np.minimum(12.5 * mu ** 2.42, UV_MAX)
    n = np.clip(np.asarray(cloud_pct, dtype="float64") / 100.0, 0, 1)
    return clear * (1.0 - 0.75 * n ** 3.4)


# ─── Türetilen alanlar ────────────────────────────────────────────────────────
def wind_direction_deg(u, v):
    """
    Rüzgarın ESTİĞİ yön (meteorolojik), derece, tam sayı 0-359: kuzeyden esen = 0, doğudan = 90,
    güneyden = 180, batıdan = 270. u doğuya, v kuzeye doğru bileşendir (ICON-EU/GFS 10 m rüzgarı).
      yön = (270 - atan2(v, u)) mod 360     örn. u=0, v=-5 (güneye doğru eser) -> 0 (kuzeyden)
    Rüzgar sakinse (|u|,|v| < 1e-6) yön tanımsızdır; 0 döner. Karışım (ICON-EU/GFS) bileşen
    düzeyinde yapıldığından yön, karışmış u/v'den hesaplanır (yönlerin kendisi ortalanmaz;
    359 ile 1 derecenin ortalaması 180 çıkmasın diye).
    """
    u = np.asarray(u, dtype="float64")
    v = np.asarray(v, dtype="float64")
    deg = np.mod(270.0 - np.degrees(np.arctan2(v, u)), 360.0)
    deg = np.where(np.hypot(u, v) < 1e-6, 0.0, deg)
    return np.mod(np.rint(deg), 360.0).astype("int64")


def heat_index_c(t_c, rh):
    """
    NWS sıcaklık indeksi (Steadman basit formülü + Rothfusz regresyonu ve NWS düzeltmeleri),
    girdi/çıktı °C. Ortalama (basit+T) düşükse (< ~80 F) basit Steadman formülü kullanılır.
    """
    t_c = np.asarray(t_c, dtype="float64")
    rh = np.clip(np.asarray(rh, dtype="float64"), 0, 100)
    tf = t_c * 9.0 / 5.0 + 32.0
    simple = 0.5 * (tf + 61.0 + (tf - 68.0) * 1.2 + rh * 0.094)
    rot = (-42.379 + 2.04901523 * tf + 10.14333127 * rh - 0.22475541 * tf * rh
           - 0.00683783 * tf ** 2 - 0.05481717 * rh ** 2 + 0.00122874 * tf ** 2 * rh
           + 0.00085282 * tf * rh ** 2 - 0.00000199 * tf ** 2 * rh ** 2)
    # NWS düzeltmeleri 80 F altında 0'dır; alt sınırda sıçrama olmasın diye 79-81 F arasında açılır
    ramp = smoothstep((tf - 79.0) / 2.0)
    adj1 = ramp * np.where(
        (rh < 13) & (tf <= 112),
        -((13 - rh) / 4.0) * np.sqrt(np.clip((17 - np.abs(tf - 95.0)) / 17.0, 0, None)), 0.0)
    adj2 = ramp * np.where((rh > 85) & (tf <= 87), ((rh - 85) / 10.0) * ((87 - tf) / 5.0), 0.0)
    # NWS: ortalama (basit+T)/2 >= 80 F ise Rothfusz. Eşikte süreksizlik olmasın diye
    # 78-82 F arasında smoothstep ile geçilir.
    s = smoothstep(((simple + tf) / 2.0 - 78.0) / 4.0)
    hi_f = simple + s * (rot + adj1 + adj2 - simple)
    return (hi_f - 32.0) * 5.0 / 9.0


def apparent_temperature(t_c, rh, wind_kmh):
    """
    Hissedilen sıcaklık (°C), YAKLAŞIK:
      - Rüzgar soğuması (Kanada/NWS): WC = 13.12 + 0.6215T - 11.37 V^0.16 + 0.3965 T V^0.16
        (V km/h). Resmî geçerlilik T <= 10 ve V > 4.8; süreksizlik olmasın diye etki
        V=2..4.8 km/h arasında 0'dan 1'e açılır, etki yalnızca soğutur (WC-T <= 0).
        Ağırlık: T <= 10'da 1, T >= 18'de 0 (arası doğrusal).
      - Sıcaklık indeksi (NWS Rothfusz/Steadman): ağırlık T <= 20'de 0, T >= 27'de 1
        (arası doğrusal).
      Arada (T 18-20) hissedilen = sıcaklık. Rakım/güneş/nem ışınımı hesaba katılmaz.
    """
    t = np.asarray(t_c, dtype="float64")
    v = np.asarray(wind_kmh, dtype="float64")
    v16 = np.maximum(v, 4.8) ** 0.16
    wc = 13.12 + 0.6215 * t - 11.37 * v16 + 0.3965 * t * v16
    f_v = np.clip((v - 2.0) / (4.8 - 2.0), 0, 1)
    wc_eff = np.minimum(wc - t, 0.0) * f_v
    w_wc = np.clip((18.0 - t) / 8.0, 0, 1)
    w_hi = np.clip((t - 20.0) / 7.0, 0, 1)
    hi = heat_index_c(t, rh)
    return t + w_wc * wc_eff + w_hi * (hi - t)


def weather_code(p, t, cloud, rh, wind, local_hour, cape=None):
    """
    WMO hava kodu türetimi (model doğrudan kod vermez; kural tabanlı YAKLAŞIM).
    Girdiler dizi (aynı şekilde): p mm/sa, t °C, cloud %, rh %, wind km/h, local_hour 0-23,
    cape J/kg (None ise konvektif/gök gürültüsü kodları HİÇ üretilmez).

    Yağış yok (p 1 ondalığa yuvarlanınca < 0.1 mm/sa):
      sis: bağıl nem >= 97 ve rüzgar < 8 km/h ve bulut >= 80 ve yerel saat 21-09 arası
           -> 45 (T < 0 ise kırağılı sis 48). Sık verilmesin diye dört koşulun hepsi gerekir.
      aksi halde bulut: <15 -> 0, <40 -> 1, <70 -> 2, >= 70 -> 3.
    Yağış var:
      T <= 0.5 (kar): p < 0.5 -> 71, < 2 -> 73, aksi 75 (p sıvı eşdeğeri);
                      CAPE >= 100 ve p >= 0.3 ise kar sağanağı 85 (p < 1.5) / 86.
      T > 0.5 (yağmur; 0.5-2 derece arası karla karışık yağmur için WMO listesinde uygun
              ayrı kod olmadığından ve 66/67 "dondurucu yağmur" yanlış anlam verdiğinden
              yağmur kodu verilir; yağmur/kar ayrımı yalnızca 2 m sıcaklığa bakar):
          p < 0.3 -> 51, < 0.5 -> 53 (çisenti), < 2.5 -> 61, < 7.6 -> 63, aksi 65;
          CAPE >= 100 ve p >= 0.5 ise sağanak: p < 2.5 -> 80, < 7.6 -> 81, aksi 82;
          CAPE >= 800 ve p >= 1 ise gök gürültülü fırtına 95.
    56/57, 77, 96, 99 üretilmez (dolu ve dondurucu çisenti modelden güvenilir çıkarılamaz).
    """
    p, t, cloud, rh, wind, local_hour = np.broadcast_arrays(
        *[np.asarray(a, dtype="float64") for a in (p, t, cloud, rh, wind, local_hour)])
    pr = np.round(p, 1)
    wet = pr >= 0.1

    code = np.select([cloud < 15, cloud < 40, cloud < 70], [0, 1, 2], default=3)
    night = (local_hour >= 21) | (local_hour <= 9)
    fog = (~wet) & (rh >= 97) & (wind < 8) & (cloud >= 80) & night
    code = np.where(fog, np.where(t < 0, 48, 45), code)

    if cape is not None:
        cape = np.broadcast_to(np.asarray(cape, dtype="float64"), pr.shape)
        conv = cape >= 100
        storm = cape >= 800
    else:
        conv = np.zeros(pr.shape, bool)
        storm = np.zeros(pr.shape, bool)

    rain = np.select([pr < 0.3, pr < 0.5, pr < 2.5, pr < 7.6], [51, 53, 61, 63], default=65)
    rain = np.where(conv & (pr >= 0.5), np.select([pr < 2.5, pr < 7.6], [80, 81], default=82), rain)
    rain = np.where(storm & (pr >= 1.0), 95, rain)

    snow = np.select([pr < 0.5, pr < 2.0], [71, 73], default=75)
    snow = np.where(conv & (pr >= 0.3), np.where(pr < 1.5, 85, 86), snow)

    wetcode = np.where(t <= 0.5, snow, rain)
    return np.where(wet, wetcode, code).astype("int64")


# ─── Zaman ekseni yardımcıları ────────────────────────────────────────────────
def smoothstep(x):
    x = np.clip(x, 0.0, 1.0)
    return x * x * (3.0 - 2.0 * x)


def blend_weights(n_hours, b0, b1):
    """GFS ağırlığı: k <= b0 -> 0, k >= b1 -> 1, arası smoothstep."""
    k = np.arange(n_hours, dtype="float64")
    if b1 <= b0:
        return (k >= b1).astype("float64")
    return smoothstep((k - b0) / float(b1 - b0))


def blend(icon, gfs, w):
    """w==0 yerlerde yalnızca icon, w==1 yerlerde yalnızca gfs (NaN taşımasın diye)."""
    w = w[None, :]
    a = np.where(w < 1, np.nan_to_num(icon), 0.0)
    b = np.where(w > 0, np.nan_to_num(gfs), 0.0)
    return (1 - w) * a + w * b


# ─── Ana akış ─────────────────────────────────────────────────────────────────
def process_icon(run, lat, lon, steps, workers):
    """ICON-EU adımları -> yerlerde değerler, dict(ad -> (P, len(steps)))."""
    t_reg = time.time()
    lats, lons = dwd.grid_axes(BOX_LAT, BOX_LON)
    regridder = dwd.load_regridder(run, http_get, lats, lons)
    log(f"  ICON-EU üçgen ağ dönüştürücüsü hazır ({len(lats)}x{len(lons)}, {time.time() - t_reg:.1f} sn)")

    jobs = [(v, s) for s in steps for v in ICON_VARS]
    urls = [icon_url(run, v, s) for v, s in jobs]
    t0 = time.time()
    results = {}
    with ProcessPoolExecutor(
        # spawn: alt süreçler açık ağ bağlantılarını miras almasın (Linux'ta fork bunu yapar)
        max_workers=workers, mp_context=get_context("spawn"),
        initializer=_init_icon_worker, initargs=(regridder,)
    ) as ex:
        for i, res in enumerate(ex.map(fetch_icon, urls, chunksize=2)):
            results[jobs[i]] = res
            if (i + 1) % 100 == 0:
                log(f"  ICON-EU {i + 1}/{len(jobs)} dosya ({time.time() - t0:.0f} sn)")
    mb = sum(r[3] for r in results.values()) / 1e6
    log(f"  ICON-EU {len(jobs)} dosya, {mb:.0f} MB indirildi/çözüldü ({time.time() - t0:.0f} sn)")

    P = len(lat)
    out = {k: np.zeros((P, len(steps))) for k in ("t", "u", "v", "rh", "cc", "gust", "cape", "R", "F")}
    prev_acc = None
    for i, s in enumerate(steps):
        la, lo, acc0, _ = results[("tp", s)]
        for name in ("t", "u", "v", "rh"):
            out[name][:, i] = Field(*results[(name, s)][:3], cubic=True).at(lat, lon)
        for name in ("cc", "gust", "cape"):
            out[name][:, i] = Field(*results[(name, s)][:3], cubic=False).at(lat, lon)
        acc = acc0.astype("float64")
        if i > 0:
            ds = s - steps[i - 1]
            rate = np.clip((acc - prev_acc) / ds, 0, None)  # mm/sa, bloğun ortalaması
            fld = Field(la, lo, rate, cubic=False)
            out["R"][:, i] = fld.at(lat, lon)
            dlat = float(la[1] - la[0])
            dlon = float(lo[1] - lo[0])
            frac = neighborhood_fraction(rate >= PP_THRESHOLD_MM, dlat, dlon)
            out["F"][:, i] = Field(la, lo, frac, cubic=False).at(lat, lon)
        prev_acc = acc
    out["t"] -= 273.15
    out["u"] *= 3.6
    out["v"] *= 3.6
    out["gust"] *= 3.6
    return out


def process_gfs(run, lat, lon, hrs):
    """GFS 3 saatlik adımlar -> yerlerde değerler, dict(ad -> (P, len(hrs)))."""
    P = len(lat)
    out = {k: np.zeros((P, len(hrs))) for k in ("t", "u", "v", "rh", "cc", "gust", "cape", "R", "F")}
    fields = []
    t0 = time.time()
    for i, fh in enumerate(hrs):
        fields.append(fetch_gfs(run, fh))
        time.sleep(0.7)  # NOMADS'a nazik ol
        if (i + 1) % 10 == 0:
            log(f"  GFS {i + 1}/{len(hrs)} dosya ({time.time() - t0:.0f} sn)")
    mb = sum(f["nbytes"] for f in fields) / 1e6
    log(f"  GFS {len(hrs)} dosya, {mb:.1f} MB indirildi ({time.time() - t0:.0f} sn)")
    rates = gfs_block_rates([f["prate"] for f in fields])
    for i, f in enumerate(fields):
        la, lo = f["lats"], f["lons"]
        for name in ("t", "u", "v", "rh"):
            out[name][:, i] = Field(la, lo, f[name], cubic=True).at(lat, lon)
        for name in ("cc", "gust", "cape"):
            out[name][:, i] = Field(la, lo, f[name], cubic=False).at(lat, lon)
        rate = rates[i]
        if np.isnan(rate).any():
            out["R"][:, i] = np.nan
            out["F"][:, i] = np.nan
            continue
        out["R"][:, i] = Field(la, lo, rate, cubic=False).at(lat, lon)
        frac = neighborhood_fraction(rate >= PP_THRESHOLD_MM, float(la[1] - la[0]), float(lo[1] - lo[0]))
        out["F"][:, i] = Field(la, lo, frac, cubic=False).at(lat, lon)
    out["t"] -= 273.15
    out["u"] *= 3.6
    out["v"] *= 3.6
    out["gust"] *= 3.6
    return out


def hourly(native, xs, ks):
    """Yerel adım dizilerini saatliğe genişlet: anlık alanlar doğrusal, hız/ihtimal blok sabit."""
    res = {}
    for name in ("t", "u", "v", "rh", "cc", "gust", "cape"):
        res[name] = to_hourly_linear(xs, native[name], ks)
    for name in ("R", "F"):
        res[name] = to_hourly_block(xs, native[name], ks)
    return res


def derive(h, lat, lon, run, n_hours):
    """Birleştirilmiş saatlik alanlardan çıktı alanlarını türet -> dict(ad -> (P, H))."""
    times = np.datetime64(run.replace(tzinfo=None), "m") + np.arange(n_hours) * np.timedelta64(60, "m")
    local_hour = (((times.astype("datetime64[h]").astype(int) % 24) + TR_OFFSET_H) % 24)[None, :]
    cos_zen = solar_cos_zenith(lat, lon, times)

    t = h["t"]
    rh = np.clip(h["rh"], 0, 100)
    cc = np.clip(h["cc"], 0, 100)
    wind = np.hypot(h["u"], h["v"])
    gust = np.maximum(h["gust"], wind)
    p = np.clip(h["R"], 0, None)
    pr = np.round(p, 1)
    pp = np.clip(smooth_time(h["F"], 1), 0, 1) * 100.0

    day = (cos_zen > 0).astype("int64")  # güneş yüksekliği > 0
    uv = uv_index(cos_zen, cc)
    code = weather_code(pr, t, cc, rh, wind, local_hour, cape=np.clip(h["cape"], 0, None))
    app = apparent_temperature(t, rh, wind)

    out = {
        "t": np.round(t, 1) + 0.0,
        "a": np.round(app, 1) + 0.0,
        "pp": np.clip(np.rint(pp), 0, 100).astype("int64"),
        "p": pr + 0.0,
        "c": code,
        "w": np.rint(wind).astype("int64"),
        "g": np.rint(gust).astype("int64"),
        "h": np.clip(np.rint(rh), 0, 100).astype("int64"),
        "u": np.round(uv, 1) + 0.0,
        "d": day,
        "wd": wind_direction_deg(h["u"], h["v"]),
    }
    for k, a in out.items():
        if not np.all(np.isfinite(a)):
            raise RuntimeError(f"Sonlu olmayan değer: {k}")
    return out


_INT_RE = re.compile(r"(\d)\.0(?=[,\]}])")


def dumps_compact(obj):
    """Sıkı JSON: 12.0 -> 12 (boyut)."""
    return _INT_RE.sub(r"\1", json.dumps(obj, separators=(",", ":"), ensure_ascii=False))


def parse_blend(s):
    b0, b1 = [int(x) for x in s.split(",")]
    if not (0 <= b0 < b1 <= ICON_LAST_STEP):
        raise SystemExit(f"BLEND geçersiz: {s} (0 <= B0 < B1 <= {ICON_LAST_STEP})")
    return b0, b1


def main():
    t_start = time.time()
    try:  # Windows konsollarında Türkçe karakterler bozulmasın
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    provinces = load_places()
    want = [x.strip() for x in os.environ.get("PROVINCES", "").split(",") if x.strip()]
    if want:
        provinces = [p for p in provinces if p["id"] in want]
        if not provinces:
            sys.exit("PROVINCES ile eşleşen il yok")
    hours = int(os.environ.get("HOURS", "240"))
    b0, b1 = parse_blend(os.environ.get("BLEND", "102,120"))
    workers = int(os.environ.get("WORKERS", str(min(16, (os.cpu_count() or 4) * 2))))

    flat = [(p["id"], key, lat, lon) for p in provinces for (key, _n, lat, lon) in p["places"]]
    lat = np.array([f[2] for f in flat])
    lon = np.array([f[3] for f in flat])
    log(f"{len(provinces)} il, {len(flat)} nokta, {hours} saat")

    icon_last_k = min(b1, hours - 1)
    icon_steps = icon_native_steps(icon_last_k)
    run = find_icon_run(icon_steps[-1])
    log("ICON-EU çalıştırması:", run.isoformat(), "| adım sayısı:", len(icon_steps))

    # GFS gerekli mi? (hours-1 >= b0)
    use_gfs = hours - 1 >= b0
    gfs_run = None
    gfs_hrs = []
    off = 0
    if use_gfs:
        gfs_run, off, gfs_hrs = find_gfs_run(run, b0, hours - 1)
        if gfs_run is None:
            log("Uyarı: GFS çalıştırması bulunamadı; yalnızca ICON-EU ufku üretilecek")
            use_gfs = False
            hours = icon_last_k + 1
            icon_steps = icon_native_steps(hours - 1)
        else:
            log("GFS çalıştırması:", gfs_run.isoformat(), "| adım sayısı:", len(gfs_hrs))

    native_icon = process_icon(run, lat, lon, icon_steps, workers)
    ks_icon = np.arange(0, min(b1, hours - 1) + 1)
    h_icon = hourly(native_icon, icon_steps, ks_icon)

    H = hours
    full_icon = {k: np.full((len(flat), H), np.nan) for k in h_icon}
    for k, a in h_icon.items():
        full_icon[k][:, :a.shape[1]] = a

    if use_gfs:
        try:
            native_gfs = process_gfs(gfs_run, lat, lon, gfs_hrs)
        except Exception as e:  # NOMADS çökmüşse ICON-EU ufkuyla devam
            log("Uyarı: GFS alınamadı:", repr(e), "-> yalnızca ICON-EU ufku")
            use_gfs = False
            hours = H = min(b1, hours - 1) + 1
            full_icon = {k: a[:, :H] for k, a in full_icon.items()}
    if use_gfs:
        ks_g = np.arange(b0, H)
        xs_g = np.array(gfs_hrs) + off
        h_gfs_part = hourly(native_gfs, xs_g, ks_g)
        full_gfs = {k: np.full((len(flat), H), np.nan) for k in h_gfs_part}
        for k, a in h_gfs_part.items():
            full_gfs[k][:, b0:] = a
        w = blend_weights(H, b0, b1)
        merged = {}
        for k in full_icon:
            merged[k] = blend(full_icon[k], full_gfs[k], w)
    else:
        merged = full_icon
    for k, a in merged.items():
        if not np.all(np.isfinite(a)):
            raise RuntimeError(f"Birleşik alanda eksik değer: {k}")

    res = derive(merged, lat, lon, run, H)

    start_local = (run + dt.timedelta(hours=TR_OFFSET_H)).strftime("%Y-%m-%dT%H:00")
    run_s = run.strftime("%Y-%m-%dT%H:00:00Z")
    gen_s = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    outdir = os.path.join(OUT, "points")
    shutil.rmtree(outdir, ignore_errors=True)
    os.makedirs(outdir)

    order = ["t", "a", "pp", "p", "c", "w", "g", "h", "u", "d", "wd"]
    total_bytes = 0
    pos = 0
    for prov in provinces:
        places = {}
        for (key, _n, _la, _lo) in prov["places"]:
            places[key] = {f: res[f][pos].tolist() for f in order}
            pos += 1
        doc = {"v": SCHEMA_VERSION, "run": run_s, "generated": gen_s, "start": start_local,
               "hours": H, "places": places}
        s = dumps_compact(doc)
        total_bytes += len(s.encode("utf8"))
        with open(os.path.join(outdir, f"{prov['id']}.json"), "w", encoding="utf8") as f:
            f.write(s)

    index = {
        "v": SCHEMA_VERSION, "run": run_s, "generated": gen_s, "start": start_local, "hours": H,
        "gfsRun": gfs_run.strftime("%Y-%m-%dT%H:00:00Z") if (use_gfs and gfs_run) else None,
        "blend": [b0, b1] if use_gfs else None,
        "provinces": [p["id"] for p in provinces],
        "attribution": (
            "Contains modified data from Deutscher Wetterdienst (DWD), ICON-EU, CC BY 4.0; "
            "NOAA/NCEP GFS (public domain)"
        ),
    }
    with open(os.path.join(outdir, "index.json"), "w", encoding="utf8") as f:
        json.dump(index, f, ensure_ascii=False, indent=2)
    log(f"Tamam: {outdir} | {len(provinces)} il, {total_bytes / 1e6:.1f} MB ham | "
        f"{time.time() - t_start:.0f} sn")


if __name__ == "__main__":
    if "--export-places" in sys.argv:
        print("Yazıldı:", export_places())
    else:
        main()
