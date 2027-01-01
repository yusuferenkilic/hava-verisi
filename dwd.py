"""
DWD ICON-EU (v1, üçgen ağ) GRIB2 dosyaları için ortak yardımcılar.

Ağ isteği yapmaz; indirme işlevi (`fetch(url) -> bytes`) çağıran betik tarafından verilir.
"""
import numpy as np
from scipy.spatial import Delaunay

from dwd_url import BASE, file_url  # noqa: F401  (dwd.file_url olarak kullanılır)

GRID_LAT = (29.5, 70.5)
GRID_LON = (-23.5, 62.5)
GRID_D = 0.0625


def grid_axes(lat_range=GRID_LAT, lon_range=GRID_LON):
    """Düzenli hedef ızgaranın artan float64 `(lats, lons)` eksenlerini döndürür."""
    n_lat = round((lat_range[1] - lat_range[0]) / GRID_D) + 1
    n_lon = round((lon_range[1] - lon_range[0]) / GRID_D) + 1
    lats = lat_range[0] + np.arange(n_lat, dtype="float64") * GRID_D
    lons = lon_range[0] + np.arange(n_lon, dtype="float64") * GRID_D
    return lats, lons


def decode_values(raw):
    """Tek mesajlık GRIB2 baytlarından tek boyutlu float64 değer dizisini okur."""
    if not raw or raw[:4] != b"GRIB":
        raise ValueError("Geçerli GRIB2 verisi değil (sunucu hata sayfası döndürmüş olabilir)")

    import eccodes

    h = eccodes.codes_new_from_message(raw)
    try:
        vals = np.asarray(eccodes.codes_get_values(h), dtype="float64").reshape(-1).copy()
        if eccodes.codes_get(h, "bitmapPresent"):
            missing = eccodes.codes_get(h, "missingValue")
            vals[vals == missing] = np.nan
        return vals
    finally:
        eccodes.codes_release(h)


class Regridder:
    """Üçgen (unstructured) ağ hücrelerini barisentrik doğrusal yöntemle düzenli ızgaraya çevirir."""

    def __init__(self, clat, clon, lats, lons):
        clat = np.asarray(clat, dtype="float64").reshape(-1)
        clon = np.asarray(clon, dtype="float64").reshape(-1)
        if clat.shape != clon.shape:
            raise ValueError("CLAT ve CLON uzunlukları uyuşmuyor")

        self.lats = np.asarray(lats, dtype="float64").reshape(-1)
        self.lons = np.asarray(lons, dtype="float64").reshape(-1)
        self.n_cells = int(clat.size)

        pad = 0.25
        mask = (
            (clat >= self.lats.min() - pad)
            & (clat <= self.lats.max() + pad)
            & (clon >= self.lons.min() - pad)
            & (clon <= self.lons.max() + pad)
        )
        sub = np.flatnonzero(mask)
        if sub.size < 3:
            raise ValueError("Hedef alan çevresinde yeterli kaynak hücre yok")

        tri = Delaunay(np.column_stack((clon[sub], clat[sub])))

        lat2d, lon2d = np.meshgrid(self.lats, self.lons, indexing="ij")
        q = np.column_stack((lon2d.ravel(), lat2d.ravel()))

        simp = tri.find_simplex(q)
        if np.any(simp < 0):
            n_out = int(np.sum(simp < 0))
            raise ValueError(f"{n_out} hedef nokta kaynak ağ kapsamının dışında kaldı")

        # Barisentrik ağırlıklar: T @ (x - r2) -> (w0, w1), w2 = 1 - w0 - w1
        t_inv = tri.transform[simp, :2, :]
        diff = q - tri.transform[simp, 2, :]
        b01 = np.einsum("mij,mj->mi", t_inv, diff)
        b2 = 1.0 - b01.sum(axis=1, keepdims=True)

        self.idx = sub[tri.simplices[simp]].astype(np.int32)
        self.w = np.hstack((b01, b2)).astype(np.float32)

    def apply(self, values):
        """Tek boyutlu hücre değerlerini `(nlat, nlon)` float32 ızgaraya dönüştürür."""
        v = np.asarray(values, dtype="float64").reshape(-1)
        if v.size != self.n_cells:
            raise ValueError(f"Beklenen hücre sayısı {self.n_cells}, gelen {v.size}")

        out = (
            v[self.idx[:, 0]] * self.w[:, 0]
            + v[self.idx[:, 1]] * self.w[:, 1]
            + v[self.idx[:, 2]] * self.w[:, 2]
        )
        return out.reshape(self.lats.size, self.lons.size).astype(np.float32)


def load_regridder(run, fetch, lats, lons):
    """Çalıştırmanın CLAT ve CLON (adım 0) dosyalarını indirip Regridder döndürür."""
    clat = decode_values(fetch(file_url(run, "CLAT", 0)))
    clon = decode_values(fetch(file_url(run, "CLON", 0)))
    return Regridder(clat, clon, lats, lons)
