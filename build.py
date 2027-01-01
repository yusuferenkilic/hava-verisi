"""
Dünya hava durumu harita karoları üretir.

Kaynaklar (ikisi de ücretsiz ve açık lisanslı):
  - DWD ICON-EU (CC BY 4.0), ~6,5 km: Avrupa ve Orta Doğu için yüksek çözünürlük
  - NOAA GFS (kamu malı), 0,25 derece: dünyanın geri kalanı

İki katman üst üste biner ve ICON-EU alanının kenarında yumuşakça birbirine geçer;
böylece harita hem dünyanın her yerini kaplar hem de Türkiye'de ayrıntılı görünür.

Çıktı (site/ klasörü, GitHub Pages ile yayınlanır):
  meta.json
  tiles/<param>_<adım>/<z>/<x>/<y>.webp    Avrupa/Orta Doğu karoları (ICON-EU)
  tilesg/<param>_<adım>/<z>/<x>/<y>.webp   dünya karoları (GFS)
  grid/<adım>.json                          Türkiye çevresi değer ızgarası (0.5 derece)
  gridg/<adım>.json                         dünya değer ızgarası (2.5 derece)

Kullanım:  python build.py             (varsayılan: 0..78 saat, 22 zaman karesi)
           STEPS=0,3 python build.py   (test için)

Zaman kareleri ayrı süreçlerde aynı anda üretilir (WORKERS, varsayılan: çekirdek sayısı, en çok 6).
"""
import datetime as dt
import json
import math
import os
import shutil
import sys
import tempfile
import time
import warnings
from concurrent.futures import ProcessPoolExecutor, as_completed
from multiprocessing import get_context

import numpy as np
import requests
from PIL import Image
from requests.adapters import HTTPAdapter
from scipy.ndimage import map_coordinates, spline_filter
from urllib3.util.retry import Retry

import dwd

warnings.filterwarnings("ignore")

NOMADS = "https://nomads.ncep.noaa.gov/cgi-bin/filter_gfs_0p25.pl"
NOMADS_IDX = "https://nomads.ncep.noaa.gov/pub/data/nccf/com/gfs/prod"
OUT = os.environ.get("OUT_DIR", "site")

# ICON-EU alanı (enlem 29.5-70.5, boylam -23.5-62.5)
DOM_LAT_MIN, DOM_LAT_MAX = 29.6, 70.4
DOM_LON_MIN, DOM_LON_MAX = -23.4, 62.4
FEATHER = 1.5  # ICON-EU alanı kenarında GFS'e geçiş mesafesi (derece)

# 512 piksellik karolar: aynı ayrıntı, dörtte bir dosya (barındırma yerlerinin dosya sayısı sınırı var).
# Düzeyler 256'lık karolara göre bir eksiktir: 512/z5 ile 256/z6 aynı çözünürlüktedir.
TILE_SIZE = 512

# Karo düzeyleri: dünya z1-z3, Avrupa/Orta Doğu z1-z5 (üstü otomatik ölçeklenir)
WORLD_Z = (1, 3)
EU_Z = (1, 5)

# Dokunma ızgaraları
G_LAT_MIN, G_LAT_MAX = 30.0, 53.0
G_LON_MIN, G_LON_MAX = 15.0, 56.0
GRID_STEP = 0.5
WORLD_GRID_STEP = 2.5

# İlk 48 saat 3 saatlik, sonrası 6 saatlik adımlarla yaklaşık 3 güne (78 sa) uzanır. Boyut/süre dengesi:
# adım başına ~18 MB karo; 25 adım ≈ 460 MB (GitHub Pages sınırı 1 GB).
_DEFAULT_STEPS = ",".join(str(s) for s in [*range(0, 49, 3), *range(54, 79, 6)])
STEPS = [int(s) for s in os.environ.get("STEPS", _DEFAULT_STEPS).split(",")]

BASE_ALPHA = 0.82

EU_VARS = {
    "t2m": "T_2M",
    "tp": "TOT_PREC",
    "u10": "U_10M",
    "v10": "V_10M",
    "rh": "RELHUM_2M",
}

# Uygulamadaki constants/mapLayers.ts ile aynı paletler (değer, renk)
PALETTES = {
    "t2m": [(-15, "#5b2a9e"), (-5, "#2f55c9"), (3, "#2b9bd8"), (10, "#34c4a0"), (16, "#9ad94a"),
            (22, "#ffd93a"), (29, "#ff8a2a"), (35, "#e0352b"), (42, "#8c1650")],
    "tp": [(0, "#5c6078"), (0.1, "#9bd3ff"), (0.5, "#4aa8ff"), (1.5, "#2fc77a"), (4, "#e8d83a"),
           (10, "#f08a2b"), (25, "#d22e5a")],
    "wind": [(0, "#3b4cc0"), (6, "#2f9bd8"), (14, "#34c4a0"), (22, "#a6d854"), (32, "#ffd92f"),
             (46, "#fc8d3c"), (62, "#e34a33"), (85, "#8e1b4a")],
    "rh": [(10, "#b5651d"), (30, "#e3c35a"), (50, "#7fd36b"), (70, "#2fb5c9"), (90, "#3b5bdb"),
           (100, "#5b2a9e")],
}

# Sunucular zaman zaman yavaşlar: yeniden deneme + uzun zaman aşımı
SESSION = requests.Session()
_retry = Retry(total=6, backoff_factor=2, status_forcelist=[429, 500, 502, 503, 504])
SESSION.mount("https://", HTTPAdapter(max_retries=_retry))


def log(*a):
    print(*a, flush=True)


def head_ok(url):
    try:
        return SESSION.head(url, timeout=60).status_code == 200
    except requests.RequestException:
        return False


# ─── ICON-EU ──────────────────────────────────────────────────────────────────
def eu_url(run, var, step):
    return dwd.file_url(run, EU_VARS[var], step)


def find_eu_run(max_step):
    now = dt.datetime.now(dt.timezone.utc).replace(minute=0, second=0, microsecond=0)
    run = now.replace(hour=now.hour - now.hour % 3)
    for _ in range(8):
        if (
            all(head_ok(eu_url(run, v, max_step)) for v in EU_VARS)
            and head_ok(dwd.file_url(run, "CLAT", 0))
            and head_ok(dwd.file_url(run, "CLON", 0))
        ):
            return run
        run -= dt.timedelta(hours=3)
    sys.exit("Uygun ICON-EU çalıştırması bulunamadı")


_eu_cache = {}
_eu_regridder = {}


def _get_eu_bytes(url):
    r = SESSION.get(url, timeout=(30, 240))
    r.raise_for_status()
    return r.content


def _regridder_for(run):
    reg = _eu_regridder.get(run)
    if reg is None:
        log("ICON-EU üçgen ağ dönüştürücüsü kuruluyor (CLAT/CLON)...")
        lats, lons = dwd.grid_axes()
        reg = dwd.load_regridder(run, _get_eu_bytes, lats, lons)
        _eu_regridder[run] = reg
    return reg


def load_eu(run, var, step):
    key = (var, step)
    if key in _eu_cache:
        return _eu_cache[key]

    reg = _regridder_for(run)
    vals = reg.apply(dwd.decode_values(_get_eu_bytes(eu_url(run, var, step))))
    out = (reg.lats, reg.lons, vals)
    _eu_cache[key] = out
    return out


# ─── GFS ──────────────────────────────────────────────────────────────────────
def gfs_idx(run, step):
    return (
        f"{NOMADS_IDX}/gfs.{run:%Y%m%d}/{run:%H}/atmos/"
        f"gfs.t{run:%H}z.pgrb2.0p25.f{step:03d}.idx"
    )


def gfs_url(run, step):
    f = f"gfs.t{run:%H}z.pgrb2.0p25.f{step:03d}"
    return (
        f"{NOMADS}?dir=%2Fgfs.{run:%Y%m%d}%2F{run:%H}%2Fatmos&file={f}"
        "&var_TMP=on&var_UGRD=on&var_VGRD=on&var_RH=on&var_PRATE=on"
        "&lev_2_m_above_ground=on&lev_10_m_above_ground=on&lev_surface=on"
    )


def find_gfs_run(eu_run, max_step):
    """EU çalıştırmasından önceki en yeni GFS çalıştırması (6 saatlik) ve gerekli adım aralığı."""
    base = eu_run.replace(hour=eu_run.hour - eu_run.hour % 6)
    run = base
    for _ in range(6):
        offset = int((eu_run - run).total_seconds() // 3600)
        if head_ok(gfs_idx(run, offset + max_step)):
            return run
        run -= dt.timedelta(hours=6)
    sys.exit("Uygun GFS çalıştırması bulunamadı")


_gfs_cache = {}


def load_gfs(run, step):
    """Küresel alanlar: dict(t2m,u10,v10,rh,prate) ve (lats artan, lons -180..180 artan)."""
    if step in _gfs_cache:
        return _gfs_cache[step]

    r = SESSION.get(gfs_url(run, step), timeout=(30, 240))
    r.raise_for_status()
    with tempfile.NamedTemporaryFile(suffix=".grib2", delete=False) as f:
        f.write(r.content)
        path = f.name
    try:
        import cfgrib

        dss = cfgrib.open_datasets(path, backend_kwargs={"indexpath": ""})
        fields = {}
        best_window = math.inf
        lats = lons = None
        for ds in dss:
            for name in ds.data_vars:
                da = ds[name]
                if lats is None:
                    lats, lons = da["latitude"].values, da["longitude"].values
                v = da.values.astype("float32")
                if name == "prate":
                    # Birden çok pencere varsa en kısasını seç
                    a = da.attrs
                    w = a.get("GRIB_endStep", 0) - a.get("GRIB_startStep", 0)
                    w = w if w and w > 0 else 99
                    if w < best_window:
                        best_window, fields["prate"] = w, v
                elif name in ("t2m", "u10", "v10", "r2"):
                    fields["rh" if name == "r2" else name] = v
        for ds in dss:
            ds.close()
    finally:
        os.unlink(path)

    # Enlemi artan, boylamı -180..180 artan sıraya diz
    if lats[0] > lats[-1]:
        lats = lats[::-1]
        fields = {k: v[::-1, :] for k, v in fields.items()}
    lons = np.where(lons > 180, lons - 360, lons)
    order = np.argsort(lons)
    lons = lons[order]
    fields = {k: v[:, order] for k, v in fields.items()}

    out = (fields, lats, lons)
    _gfs_cache[step] = out
    return out


# ─── Örnekleme ve renklendirme ────────────────────────────────────────────────
class Field:
    """Düzenli ızgara; (lat, lon) noktalarında hızlı kübik örnekleme (önceden süzülmüş)."""

    def __init__(self, lats, lons, vals, cubic=True, wrap=False):
        if wrap:
            # Boylam çevriminde (±180) kesintisiz olması için uçlara karşı tarafı ekle
            pad = 8
            vals = np.concatenate([vals[:, -pad:], vals, vals[:, :pad]], axis=1)
            lons = np.concatenate([lons[-pad:] - 360, lons, lons[:pad] + 360])
        self.lat0, self.lon0 = float(lats[0]), float(lons[0])
        self.dlat = float((lats[-1] - lats[0]) / (len(lats) - 1))
        self.dlon = float((lons[-1] - lons[0]) / (len(lons) - 1))
        self.cubic = cubic
        v = vals.astype("float64")
        self.data = spline_filter(v, order=3, mode="nearest") if cubic else v

    def at(self, lat2d, lon2d):
        fr = (lat2d - self.lat0) / self.dlat
        fc = (lon2d - self.lon0) / self.dlon
        return map_coordinates(
            self.data, [fr, fc], order=3 if self.cubic else 1, mode="nearest", prefilter=False
        )


def hex_rgb(h):
    h = h.lstrip("#")
    return [int(h[i:i + 2], 16) for i in (0, 2, 4)]


def eu_fade(lat2d, lon2d):
    """ICON-EU alanının içinde 1, kenarına doğru 0'a inen yumuşak çarpan (smoothstep)."""
    d = np.minimum.reduce([
        lat2d - DOM_LAT_MIN, DOM_LAT_MAX - lat2d, lon2d - DOM_LON_MIN, DOM_LON_MAX - lon2d,
    ])
    t = np.clip(d / FEATHER, 0, 1)
    return t * t * (3 - 2 * t)


def alpha_of(values, key):
    if key == "tp":
        return np.clip(values / 0.6, 0, 1) * 0.85
    return np.full(values.shape, BASE_ALPHA)


def colorize(values, key, alpha01):
    stops = PALETTES[key]
    xs = [s[0] for s in stops]
    cols = np.array([hex_rgb(s[1]) for s in stops], dtype="float64")
    rgba = np.zeros(values.shape + (4,), dtype="uint8")
    for c in range(3):
        rgba[..., c] = np.interp(values, xs, cols[:, c]).round().astype("uint8")
    rgba[..., 3] = (np.clip(alpha01, 0, 1) * 255).round().astype("uint8")
    return rgba


# ─── Harita karoları ──────────────────────────────────────────────────────────
def tile_range(z, lat_min, lat_max, lon_min, lon_max):
    n = 2 ** z

    def ty(lat):
        return int((1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2 * n)

    x0 = int((lon_min + 180) / 360 * n)
    x1 = int((lon_max + 180) / 360 * n)
    y0, y1 = ty(lat_max), ty(lat_min)
    return range(max(x0, 0), min(x1, n - 1) + 1), range(max(y0, 0), min(y1, n - 1) + 1)


def tile_coords(z, x, y):
    n = 2 ** z
    f = (np.arange(TILE_SIZE) + 0.5) / TILE_SIZE
    lon = (x + f) / n * 360 - 180
    ym = math.pi * (1 - 2 * (y + f) / n)
    lat = np.degrees(np.arctan(np.sinh(ym)))
    lon2d, lat2d = np.meshgrid(lon, lat)
    return lat2d, lon2d


def tile_list(zrange, eu_only):
    jobs = []
    for z in range(zrange[0], zrange[1] + 1):
        if eu_only:
            xs, ys = tile_range(z, DOM_LAT_MIN, DOM_LAT_MAX, DOM_LON_MIN, DOM_LON_MAX)
        else:
            xs, ys = range(2 ** z), range(2 ** z)
        jobs += [(z, x, y) for x in xs for y in ys]
    return jobs


def save_tile(base, z, x, y, rgba):
    d = f"{base}/{z}/{x}"
    os.makedirs(d, exist_ok=True)
    Image.fromarray(rgba, "RGBA").save(f"{d}/{y}.webp", "WEBP", quality=80, alpha_quality=100, method=2)


def write_eu_tiles(key, step, eu, jobs, clip_min):
    base = f"{OUT}/tiles/{key}_{step}"
    n = 0
    for z, x, y in jobs:
        lat2d, lon2d = tile_coords(z, x, y)
        fade = eu_fade(lat2d, lon2d)
        if fade.max() <= 0:
            continue
        vals = eu.at(lat2d, lon2d)
        if clip_min is not None:
            vals = np.clip(vals, clip_min, None)
        a = alpha_of(vals, key) * fade
        if a.max() <= 0:
            continue
        save_tile(base, z, x, y, colorize(vals, key, a))
        n += 1
    return n


def write_world_tiles(key, step, eu, world, jobs, clip_min):
    """
    Dünya karoları: ICON-EU'nun örttüğü yerde şeffaflaşır (üstüne EU karosu biner).
    Üst üste binme bölgesinde toplam saydamlık tek katmanla aynı kalacak şekilde
    ayarlanır: (1 - a_dünya) * (1 - a_eu) = 1 - A.
    """
    base = f"{OUT}/tilesg/{key}_{step}"
    n = 0
    for z, x, y in jobs:
        lat2d, lon2d = tile_coords(z, x, y)
        vals = world.at(lat2d, lon2d)
        if clip_min is not None:
            vals = np.clip(vals, clip_min, None)
        a_full = alpha_of(vals, key)

        fade = eu_fade(lat2d, lon2d)
        if fade.max() > 0:
            ev = eu.at(lat2d, lon2d)
            if clip_min is not None:
                ev = np.clip(ev, clip_min, None)
            a_eu = alpha_of(ev, key) * fade
            a = 1 - (1 - a_full) / np.maximum(1 - a_eu, 1e-3)
            a = np.where(a_eu >= 0.999 * a_full, 0, a)
        else:
            a = a_full
        a = np.clip(a, 0, 1)
        if a.max() <= 0.002:
            continue
        save_tile(base, z, x, y, colorize(vals, key, a))
        n += 1
    return n


# ─── Tek zaman karesi ─────────────────────────────────────────────────────────
def _init_worker(run, regridder):
    warnings.filterwarnings("ignore")
    _eu_regridder[run] = regridder


def build_step(eu_run, gfs_run, gfs_offset, step):
    """Bir zaman karesinin karolarını ve ızgaralarını yazar. -> (adım, karo sayısı, saniye)"""
    t0 = time.time()
    n_tiles = 0
    eu_jobs = tile_list(EU_Z, eu_only=True)
    world_jobs = tile_list(WORLD_Z, eu_only=False)

    g_lat = np.arange(G_LAT_MIN, G_LAT_MAX + 1e-6, GRID_STEP)
    g_lon = np.arange(G_LON_MIN, G_LON_MAX + 1e-6, GRID_STEP)
    g_lon2d, g_lat2d = np.meshgrid(g_lon, g_lat)
    w_lat = np.arange(-90, 90 + 1e-6, WORLD_GRID_STEP)
    w_lon = np.arange(-180, 180 - 1e-6, WORLD_GRID_STEP)
    w_lon2d, w_lat2d = np.meshgrid(w_lon, w_lat)

    _eu_cache.clear()
    _gfs_cache.clear()

    # ICON-EU
    lt, ln, t2m = load_eu(eu_run, "t2m", step)
    _, _, u = load_eu(eu_run, "u10", step)
    _, _, v = load_eu(eu_run, "v10", step)
    _, _, rh = load_eu(eu_run, "rh", step)
    prev, cur = (step - 1, step) if step > 0 else (0, 1)
    _, _, a0 = load_eu(eu_run, "tp", prev)
    _, _, a1 = load_eu(eu_run, "tp", cur)
    tp = np.clip(a1 - a0, 0, None)  # saatlik yağış (mm)

    t_c = t2m - 273.15
    u_k, v_k = u * 3.6, v * 3.6
    eu_wind = np.hypot(u_k, v_k)
    rh = np.clip(rh, 0, 100)

    eu_fields = {
        "t2m": (Field(lt, ln, t_c), None),
        "tp": (Field(lt, ln, tp, cubic=False), 0),
        "wind": (Field(lt, ln, eu_wind), 0),
        "rh": (Field(lt, ln, rh), None),
    }

    # GFS (aynı geçerlilik zamanı)
    gf, glat, glon = load_gfs(gfs_run, step + gfs_offset)
    g_t = gf["t2m"] - 273.15
    g_uk, g_vk = gf["u10"] * 3.6, gf["v10"] * 3.6
    g_wind = np.hypot(g_uk, g_vk)
    g_tp = np.clip(gf["prate"] * 3600.0, 0, None)  # kg/m2/s -> mm/saat
    g_rh = np.clip(gf["rh"], 0, 100)

    world_fields = {
        "t2m": (Field(glat, glon, g_t, wrap=True), None),
        "tp": (Field(glat, glon, g_tp, cubic=False, wrap=True), 0),
        "wind": (Field(glat, glon, g_wind, wrap=True), 0),
        "rh": (Field(glat, glon, g_rh, wrap=True), None),
    }

    for key in ("t2m", "tp", "wind", "rh"):
        eu_f, clip_min = eu_fields[key]
        w_f, _ = world_fields[key]
        ne = write_eu_tiles(key, step, eu_f, eu_jobs, clip_min)
        nw = write_world_tiles(key, step, eu_f, w_f, world_jobs, clip_min)
        n_tiles += ne + nw

    # Dokunma / rüzgar çizgisi ızgaraları
    def sample(arr, lat_arr, lon_arr, lat2, lon2, wrap=False):
        return np.round(
            Field(lat_arr, lon_arr, arr, cubic=False, wrap=wrap).at(lat2, lon2), 1
        ).flatten().tolist()

    grid = {
        "rows": len(g_lat), "cols": len(g_lon), "latMin": G_LAT_MIN, "lonMin": G_LON_MIN,
        "d": GRID_STEP,
        "t": sample(t_c, lt, ln, g_lat2d, g_lon2d), "p": sample(tp, lt, ln, g_lat2d, g_lon2d),
        "u": sample(u_k, lt, ln, g_lat2d, g_lon2d), "v": sample(v_k, lt, ln, g_lat2d, g_lon2d),
        "rh": sample(rh, lt, ln, g_lat2d, g_lon2d),
    }
    with open(f"{OUT}/grid/{step}.json", "w") as f:
        json.dump(grid, f, separators=(",", ":"))

    wgrid = {
        "rows": len(w_lat), "cols": len(w_lon), "latMin": -90.0, "lonMin": -180.0,
        "d": WORLD_GRID_STEP,
        "t": sample(g_t, glat, glon, w_lat2d, w_lon2d, True),
        "p": sample(g_tp, glat, glon, w_lat2d, w_lon2d, True),
        "u": sample(g_uk, glat, glon, w_lat2d, w_lon2d, True),
        "v": sample(g_vk, glat, glon, w_lat2d, w_lon2d, True),
        "rh": sample(g_rh, glat, glon, w_lat2d, w_lon2d, True),
    }
    with open(f"{OUT}/gridg/{step}.json", "w") as f:
        json.dump(wgrid, f, separators=(",", ":"))

    return step, n_tiles, time.time() - t0


# ─── Ana akış ─────────────────────────────────────────────────────────────────
def main():
    eu_run = find_eu_run(max(STEPS))
    gfs_run = find_gfs_run(eu_run, max(STEPS))
    gfs_offset = int((eu_run - gfs_run).total_seconds() // 3600)
    log("ICON-EU çalıştırması:", eu_run.isoformat(), "| GFS çalıştırması:", gfs_run.isoformat())

    shutil.rmtree(OUT, ignore_errors=True)
    for d in ("tiles", "tilesg", "grid", "gridg"):
        os.makedirs(f"{OUT}/{d}")

    # spawn: alt süreçler açık ağ bağlantılarını miras almasın (Linux'ta fork bunu yapar)
    workers = int(os.environ.get("WORKERS", str(min(6, os.cpu_count() or 2))))
    regridder = _regridder_for(eu_run)
    log(f"{len(STEPS)} zaman karesi, {workers} süreç")
    n_tiles = 0
    with ProcessPoolExecutor(workers, mp_context=get_context("spawn"),
                             initializer=_init_worker, initargs=(eu_run, regridder)) as ex:
        jobs = [ex.submit(build_step, eu_run, gfs_run, gfs_offset, step) for step in STEPS]
        try:
            for i, job in enumerate(as_completed(jobs), 1):
                step, n, sec = job.result()
                n_tiles += n
                log(f"  [{i}/{len(STEPS)}] +{step} sa: {n} karo, {sec:.0f} sn")
        except BaseException:
            ex.shutdown(wait=False, cancel_futures=True)  # kalan kareleri boşuna üretme
            raise

    meta = {
        "run": eu_run.strftime("%Y-%m-%dT%H:00:00Z"),
        "generated": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "steps": STEPS,
        "tileSize": TILE_SIZE,
        "params": ["t2m", "tp", "wind", "rh"],
        "eu": {"minZ": EU_Z[0], "maxNativeZ": EU_Z[1]},
        "world": {"minZ": WORLD_Z[0], "maxNativeZ": WORLD_Z[1]},
        "attribution": (
            "Contains modified data from Deutscher Wetterdienst (DWD), ICON-EU, CC BY 4.0; "
            "NOAA/NCEP GFS (public domain)"
        ),
    }
    with open(f"{OUT}/meta.json", "w") as f:
        json.dump(meta, f, indent=2)
    log(f"Tamam: {OUT} | {n_tiles} karo")


if __name__ == "__main__":
    main()
