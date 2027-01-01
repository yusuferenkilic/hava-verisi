"""
dwd.py birim testleri (ağ gerektirmez).

Çalıştırma (weather-data klasöründe):
    python -m unittest discover -s tests -v
"""
import datetime as dt
import os
import pickle
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import dwd  # noqa: E402


def _scattered_cells(lat_range, lon_range, n=2000, seed=42):
    """Hedef kutuyu örten sabit tohumlu dağınık hücreler (+ kutu dışı yem hücreler)."""
    rng = np.random.default_rng(seed)
    la0, la1 = lat_range
    lo0, lo1 = lon_range
    # Kutu dışında bırakılacak yem hücreler: orijinal dizin eşlemesini sınar
    decoy_lat = np.array([50.0, 51.0, 52.0, 53.0])
    decoy_lon = np.array([50.0, 51.0, 52.0, 53.0])
    # 0.25 derece payı içinde 4 köşe: hedef dikdörtgen kesinlikle dışbükey örtü içinde kalır
    corners_lat = np.array([la0 - 0.2, la0 - 0.2, la1 + 0.2, la1 + 0.2])
    corners_lon = np.array([lo0 - 0.2, lo1 + 0.2, lo0 - 0.2, lo1 + 0.2])
    rand_lat = rng.uniform(la0 - 0.2, la1 + 0.2, n)
    rand_lon = rng.uniform(lo0 - 0.2, lo1 + 0.2, n)
    clat = np.concatenate([decoy_lat, corners_lat, rand_lat])
    clon = np.concatenate([decoy_lon, corners_lon, rand_lon])
    return clat, clon


class DwdUrlAndAxes(unittest.TestCase):
    def test_file_url_format(self):
        run = dt.datetime(2026, 12, 24, 12, 0, tzinfo=dt.timezone.utc)
        self.assertEqual(
            dwd.file_url(run, "T_2M", 6),
            "https://opendata.dwd.de/weather/nwp/v1/m/icon-eu/p/T_2M/r/2026-12-24T12%3A00/s/PT006H00M.grib2",
        )
        self.assertEqual(
            dwd.file_url(run, "CLAT", 0),
            "https://opendata.dwd.de/weather/nwp/v1/m/icon-eu/p/CLAT/r/2026-12-24T12%3A00/s/PT000H00M.grib2",
        )

    def test_grid_axes_default(self):
        lats, lons = dwd.grid_axes()
        self.assertEqual((len(lats), len(lons)), (657, 1377))
        self.assertEqual(lats.dtype, np.float64)
        self.assertEqual(lons.dtype, np.float64)
        self.assertAlmostEqual(lats[0], 29.5, places=12)
        self.assertAlmostEqual(lats[-1], 70.5, places=12)
        self.assertAlmostEqual(lons[0], -23.5, places=12)
        self.assertAlmostEqual(lons[-1], 62.5, places=12)
        self.assertTrue(np.all(np.diff(lats) > 0))
        self.assertTrue(np.all(np.diff(lons) > 0))


class RegridderTests(unittest.TestCase):
    def test_linear_field_recovered(self):
        lats, lons = dwd.grid_axes((36.0, 38.0), (28.0, 30.0))
        clat, clon = _scattered_cells((36.0, 38.0), (28.0, 30.0))
        reg = dwd.Regridder(clat, clon, lats, lons)

        vals = 2.0 * clat - 3.0 * clon + 5.0
        grid = reg.apply(vals)

        self.assertEqual(grid.shape, (len(lats), len(lons)))
        self.assertEqual(grid.dtype, np.float32)
        la2d, lo2d = np.meshgrid(lats, lons, indexing="ij")
        expected = 2.0 * la2d - 3.0 * lo2d + 5.0
        self.assertTrue(np.allclose(grid, expected, atol=1e-3))

    def test_target_outside_coverage_raises(self):
        lats, lons = dwd.grid_axes((36.0, 38.0), (28.0, 30.0))
        clat, clon = _scattered_cells((36.0, 37.0), (28.0, 29.0), n=300)
        with self.assertRaises(ValueError):
            dwd.Regridder(clat, clon, lats, lons)

    def test_wrong_length_raises(self):
        lats, lons = dwd.grid_axes((36.0, 37.0), (28.0, 29.0))
        clat, clon = _scattered_cells((36.0, 37.0), (28.0, 29.0), n=300)
        reg = dwd.Regridder(clat, clon, lats, lons)
        with self.assertRaises(ValueError):
            reg.apply(np.zeros(reg.n_cells - 1))

    def test_pickle_roundtrip(self):
        lats, lons = dwd.grid_axes((36.0, 37.0), (28.0, 29.0))
        clat, clon = _scattered_cells((36.0, 37.0), (28.0, 29.0), n=300)
        reg = dwd.Regridder(clat, clon, lats, lons)
        vals = 2.0 * clat - 3.0 * clon + 5.0

        restored = pickle.loads(pickle.dumps(reg))
        np.testing.assert_array_equal(reg.apply(vals), restored.apply(vals))


class DecodeValuesTests(unittest.TestCase):
    def test_non_grib_bytes_raises(self):
        with self.assertRaises(ValueError):
            dwd.decode_values(b"<html>404 Not Found</html>")
        with self.assertRaises(ValueError):
            dwd.decode_values(b"")


if __name__ == "__main__":
    unittest.main()
