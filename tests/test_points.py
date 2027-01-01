"""
points.py birim testleri (ağ gerektirmez).

Çalıştırma (weather-data klasöründe):
    python -m unittest discover -s tests -v
"""
import json
import os
import sys
import unittest

import numpy as np

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import points as P  # noqa: E402


def scalar(x):
    return float(np.asarray(x).reshape(-1)[0])


class ApparentTemperature(unittest.TestCase):
    def test_wind_chill_reference(self):
        # Kanada formülü: -5 C, 30 km/sa -> yaklaşık -13.0 C
        a = P.apparent_temperature(-5.0, 60.0, 30.0)
        self.assertAlmostEqual(float(a), -13.0, delta=0.4)

    def test_wind_chill_only_cools(self):
        a = P.apparent_temperature(np.array([-10, 0, 5, 10, 15]), 50.0, 40.0)
        self.assertTrue(np.all(a <= np.array([-10, 0, 5, 10, 15]) + 1e-9))

    def test_heat_index_reference(self):
        # NWS tablosu: 90 F (32.2 C), %70 -> ~106 F (41.1 C); 100 F, %40 -> ~109 F (42.8 C)
        self.assertAlmostEqual(float(P.apparent_temperature(32.2, 70.0, 5.0)), 41.1, delta=0.7)
        self.assertAlmostEqual(float(P.apparent_temperature(37.8, 40.0, 5.0)), 42.8, delta=0.7)

    def test_mild_no_change(self):
        a = P.apparent_temperature(19.0, 50.0, 10.0)
        self.assertAlmostEqual(float(a), 19.0, delta=0.05)

    def test_calm_wind_no_chill(self):
        a = P.apparent_temperature(2.0, 60.0, 0.5)
        self.assertAlmostEqual(float(a), 2.0, delta=0.01)

    def test_continuity_in_temperature(self):
        # Sıcaklık 0.1'lik adımlarla taranınca hissedilen sıcaklıkta sıçrama olmamalı
        t = np.arange(-20, 40, 0.1)  # 40 C üstü: Rothfusz regresyonunun doğal dik eğimi
        for rh in (20, 60, 95):
            for w in (0, 3, 5, 15, 40):
                a = P.apparent_temperature(t, rh, w)
                # sıçrama yok: 0.1 derecelik adımda en çok ~0.8 (sıcaklık indeksinin kendi eğimi)
                self.assertLess(np.max(np.abs(np.diff(a))), 0.8, (rh, w))

    def test_continuity_in_wind(self):
        v = np.arange(0, 60, 0.1)
        a = P.apparent_temperature(-3.0, 70.0, v)
        self.assertLess(np.max(np.abs(np.diff(a))), 0.2)


class WeatherCode(unittest.TestCase):
    VALID = {0, 1, 2, 3, 45, 48, 51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 71, 73, 75, 77,
             80, 81, 82, 85, 86, 95, 96, 99}

    def code(self, p=0.0, t=15.0, cloud=0.0, rh=50.0, wind=10.0, hour=12, cape=None):
        return int(P.weather_code(p, t, cloud, rh, wind, hour, cape=cape))

    def test_cloud_classes(self):
        self.assertEqual(self.code(cloud=5), 0)
        self.assertEqual(self.code(cloud=14.9), 0)
        self.assertEqual(self.code(cloud=15), 1)
        self.assertEqual(self.code(cloud=39), 1)
        self.assertEqual(self.code(cloud=40), 2)
        self.assertEqual(self.code(cloud=69), 2)
        self.assertEqual(self.code(cloud=70), 3)
        self.assertEqual(self.code(cloud=100), 3)

    def test_rain_intensity(self):
        self.assertEqual(self.code(p=0.2, cloud=100), 51)
        self.assertEqual(self.code(p=0.4, cloud=100), 53)
        self.assertEqual(self.code(p=1.0, cloud=100), 61)
        self.assertEqual(self.code(p=3.0, cloud=100), 63)
        self.assertEqual(self.code(p=9.0, cloud=100), 65)

    def test_below_threshold_is_dry(self):
        self.assertEqual(self.code(p=0.04, cloud=100), 3)  # 0.0'a yuvarlanır

    def test_snow(self):
        self.assertEqual(self.code(p=0.3, t=-2, cloud=100), 71)
        self.assertEqual(self.code(p=1.0, t=-2, cloud=100), 73)
        self.assertEqual(self.code(p=3.0, t=0.5, cloud=100), 75)
        # 0.5-2 derece arası: yağmur kodu (karla karışık için ayrı kod yok)
        self.assertEqual(self.code(p=1.0, t=1.5, cloud=100), 61)

    def test_showers_need_cape(self):
        self.assertEqual(self.code(p=1.0, cloud=100, cape=None), 61)
        self.assertEqual(self.code(p=1.0, cloud=100, cape=50), 61)
        self.assertEqual(self.code(p=1.0, cloud=100, cape=300), 80)
        self.assertEqual(self.code(p=4.0, cloud=100, cape=300), 81)
        self.assertEqual(self.code(p=10.0, cloud=100, cape=300), 82)

    def test_thunder_only_with_cape(self):
        self.assertEqual(self.code(p=3.0, cloud=100, cape=None), 63)
        self.assertEqual(self.code(p=3.0, cloud=100, cape=1500), 95)
        self.assertEqual(self.code(p=0.5, cloud=100, cape=1500), 80)  # yağış < 1 mm/sa
        # CAPE yüksek ama kuru: gök gürültüsü yok
        self.assertEqual(self.code(p=0.0, cloud=100, cape=3000), 3)

    def test_snow_showers(self):
        self.assertEqual(self.code(p=0.8, t=-3, cloud=100, cape=200), 85)
        self.assertEqual(self.code(p=2.0, t=-3, cloud=100, cape=200), 86)

    def test_fog_rules(self):
        base = dict(cloud=95, rh=98, wind=3, hour=5)
        self.assertEqual(self.code(**base), 45)
        self.assertEqual(self.code(t=-3, **base), 48)
        # her koşul tek başına bozulunca sis olmaz
        self.assertEqual(self.code(**{**base, "rh": 94}), 3)
        self.assertEqual(self.code(**{**base, "wind": 12}), 3)
        self.assertEqual(self.code(**{**base, "cloud": 50}), 2)
        self.assertEqual(self.code(**{**base, "hour": 14}), 3)
        # yağış varsa sis yok
        self.assertEqual(self.code(p=0.5, **base), 61)

    def test_no_forbidden_codes_and_vectorized(self):
        rng = np.random.default_rng(1)
        n = 20000
        c = P.weather_code(
            rng.gamma(0.3, 2.0, n), rng.uniform(-20, 40, n), rng.uniform(0, 100, n),
            rng.uniform(20, 100, n), rng.uniform(0, 60, n), rng.integers(0, 24, n),
            cape=rng.gamma(0.5, 500, n))
        self.assertTrue(set(np.unique(c)) <= self.VALID)
        # CAPE yoksa konvektif ve gök gürültüsü kodları asla çıkmaz
        c2 = P.weather_code(
            rng.gamma(0.3, 2.0, n), rng.uniform(-20, 40, n), rng.uniform(0, 100, n),
            rng.uniform(20, 100, n), rng.uniform(0, 60, n), rng.integers(0, 24, n), cape=None)
        self.assertFalse(set(np.unique(c2)) & {80, 81, 82, 85, 86, 95, 96, 99})


class Uv(unittest.TestCase):
    def test_istanbul_summer_noon(self):
        # 21 Haziran 12:00 yerel = 09:00 UTC, açık gökyüzü
        times = np.array(["2026-06-21T09:00"], dtype="datetime64[m]")
        cz = P.solar_cos_zenith(np.array([41.01]), np.array([28.98]), times)
        uv = P.uv_index(cz, np.array([[0.0]]))
        self.assertGreaterEqual(scalar(uv), 8.0)
        self.assertLessEqual(scalar(uv), 11.5)

    def test_night_is_zero(self):
        times = np.array(["2026-06-21T22:00", "2026-06-21T00:00"], dtype="datetime64[m]")
        cz = P.solar_cos_zenith(np.array([41.01]), np.array([28.98]), times)
        self.assertTrue(np.all(P.uv_index(cz, np.zeros((1, 2))) == 0))
        self.assertTrue(np.all(cz < 0))

    def test_cloud_reduces(self):
        times = np.array(["2026-06-21T09:00"], dtype="datetime64[m]")
        cz = P.solar_cos_zenith(np.array([41.01]), np.array([28.98]), times)
        clear = scalar(P.uv_index(cz, np.array([[0.0]])))
        cloudy = scalar(P.uv_index(cz, np.array([[100.0]])))
        self.assertAlmostEqual(cloudy, clear * 0.25, places=6)
        self.assertLess(scalar(P.uv_index(cz, np.array([[50.0]]))), clear)

    def test_winter_lower_than_summer(self):
        w = np.array(["2026-12-21T09:00"], dtype="datetime64[m]")
        s = np.array(["2026-06-21T09:00"], dtype="datetime64[m]")
        la, lo = np.array([41.0]), np.array([29.0])
        uw = scalar(P.uv_index(P.solar_cos_zenith(la, lo, w), np.array([[0.0]])))
        us = scalar(P.uv_index(P.solar_cos_zenith(la, lo, s), np.array([[0.0]])))
        self.assertLess(uw, 2.5)
        self.assertGreater(us, uw * 3)

    def test_solar_noon_geometry(self):
        # Ekinokste (20 Mart) ekvatorda öğle güneşi tepede: cos(zenit) ~ 1
        times = np.array(["2026-03-20T12:00"], dtype="datetime64[m]")
        cz = P.solar_cos_zenith(np.array([0.0]), np.array([0.0]), times)
        self.assertGreater(scalar(cz), 0.99)

    def test_daylight_flag_istanbul_winter(self):
        # 21 Aralık İstanbul (UTC+3 sabit): gün doğumu ~08:20, batışı ~17:35 yerel
        times = np.arange(np.datetime64("2026-12-21T00:00", "m"), np.datetime64("2026-12-22T00:00", "m"),
                          np.timedelta64(60, "m"))
        cz = P.solar_cos_zenith(np.array([41.0]), np.array([29.0]), times)[0]
        local = (np.arange(24) + 0 + 3) % 24  # UTC saat i -> yerel
        day_local = [int(h) for h, c in zip(local, cz) if c > 0]
        self.assertEqual(min(day_local), 9)
        self.assertEqual(max(day_local), 17)


class Neighborhood(unittest.TestCase):
    def test_all_dry_and_all_wet(self):
        z = np.zeros((20, 20))
        self.assertEqual(P.neighborhood_fraction(z, 0.0625, 0.0625).max(), 0)
        self.assertTrue(np.allclose(P.neighborhood_fraction(z + 1, 0.0625, 0.0625), 1.0))

    def test_single_cell_icon_grid(self):
        # 0.0625 derece: yarıçap 4 hücre -> daire içinde 49 hücre
        w = np.zeros((31, 31))
        w[15, 15] = 1
        f = P.neighborhood_fraction(w, 0.0625, 0.0625)
        self.assertAlmostEqual(f[15, 15], 1 / 49, places=9)
        self.assertAlmostEqual(f[15, 19], 1 / 49, places=9)  # tam 0.25 derece uzakta (dahil)
        self.assertEqual(f[15, 20], 0)  # 0.3125 derece: dışarıda
        self.assertEqual(f[19, 19], 0)  # çapraz 0.354 derece: dışarıda
        self.assertAlmostEqual(f.sum(), 1.0, places=9)

    def test_gfs_grid_five_cells(self):
        w = np.zeros((9, 9))
        w[4, 4] = 1
        f = P.neighborhood_fraction(w, 0.25, 0.25)
        self.assertAlmostEqual(f[4, 4], 0.2, places=9)
        self.assertAlmostEqual(f[4, 5], 0.2, places=9)
        self.assertEqual(f[5, 5], 0.0)

    def test_half_plane(self):
        w = np.zeros((41, 41))
        w[:, 20:] = 1  # sağ yarı ıslak
        f = P.neighborhood_fraction(w, 0.0625, 0.0625)
        self.assertAlmostEqual(f[20, 20 - 5], 0.0, places=9)  # 5 hücre solda: yarıçap dışında
        self.assertGreater(f[20, 19], 0.0)
        self.assertLess(f[20, 19], 0.5)
        self.assertGreater(f[20, 20], 0.5)  # sınırın ıslak tarafı > 0.5
        self.assertAlmostEqual(f[20, 30], 1.0, places=9)

    def test_values_in_unit_interval(self):
        rng = np.random.default_rng(0)
        f = P.neighborhood_fraction(rng.random((50, 60)) > 0.7, 0.0625, 0.0625)
        self.assertTrue(f.min() >= 0 and f.max() <= 1)

    def test_time_smoothing(self):
        a = np.array([[0, 0, 0.9, 0, 0, 0]], dtype=float)
        s = P.smooth_time(a, 1)
        self.assertTrue(np.allclose(s[0], [0, 0.3, 0.3, 0.3, 0, 0]))
        edge = P.smooth_time(np.array([[1.0, 0.0, 0.0]]), 1)
        self.assertTrue(np.allclose(edge[0], [2 / 3, 1 / 3, 0]))


class Sampling(unittest.TestCase):
    def setUp(self):
        self.lats = 35.0 + 0.0625 * np.arange(40)
        self.lons = 25.0 + 0.0625 * np.arange(60)
        LA, LO = np.meshgrid(self.lats, self.lons, indexing="ij")
        self.grad = 2.0 * (LA - 35.0) + 0.5 * (LO - 25.0)  # doğrusal alan

    def test_nodes_exact(self):
        for cubic in (True, False):
            f = P.Field(self.lats, self.lons, self.grad, cubic=cubic)
            v = f.at(np.array([self.lats[5], self.lats[20]]), np.array([self.lons[7], self.lons[33]]))
            self.assertTrue(np.allclose(v, [self.grad[5, 7], self.grad[20, 33]], atol=1e-6))

    def test_between_nodes_linear_field(self):
        for cubic in (True, False):
            f = P.Field(self.lats, self.lons, self.grad, cubic=cubic)
            la, lo = 36.1234, 26.8765
            self.assertAlmostEqual(scalar(f.at(la, lo)), 2.0 * (la - 35) + 0.5 * (lo - 25), places=4)

    def test_nearby_districts_differ(self):
        rng = np.random.default_rng(3)
        field = self.grad + rng.normal(0, 0.5, self.grad.shape)
        f = P.Field(self.lats, self.lons, field, cubic=True)
        a = scalar(f.at(36.50, 27.50))
        b = scalar(f.at(36.56, 27.58))
        self.assertNotEqual(round(a, 3), round(b, 3))

    def test_edge_clamped(self):
        f = P.Field(self.lats, self.lons, self.grad, cubic=False)
        self.assertTrue(np.isfinite(f.at(50.0, 60.0)))


class WindDirection(unittest.TestCase):
    """wd: rüzgarın estiği yön (meteorolojik); u doğuya, v kuzeye bileşen."""

    def wd(self, u, v):
        return int(P.wind_direction_deg(u, v))

    def test_cardinal_directions(self):
        self.assertEqual(self.wd(0.0, -5.0), 0)     # güneye doğru eser -> kuzeyden
        self.assertEqual(self.wd(-5.0, 0.0), 90)    # batıya doğru eser -> doğudan
        self.assertEqual(self.wd(0.0, 5.0), 180)    # kuzeye doğru eser -> güneyden
        self.assertEqual(self.wd(5.0, 0.0), 270)    # doğuya doğru eser -> batıdan

    def test_intercardinal(self):
        self.assertEqual(self.wd(-3.0, -3.0), 45)   # kuzeydoğudan
        self.assertEqual(self.wd(-3.0, 3.0), 135)   # güneydoğudan
        self.assertEqual(self.wd(3.0, 3.0), 225)    # güneybatıdan
        self.assertEqual(self.wd(3.0, -3.0), 315)   # kuzeybatıdan

    def test_range_and_integer(self):
        rng = np.random.default_rng(1)
        u = rng.normal(0, 8, 5000)
        v = rng.normal(0, 8, 5000)
        d = P.wind_direction_deg(u, v)
        self.assertEqual(d.dtype, np.int64)
        self.assertTrue(np.all((d >= 0) & (d <= 359)))

    def test_rounding_wraps_to_zero(self):
        # 359.7 derece -> 360 değil 0
        u = -np.sin(np.radians(359.7)) * 5.0
        v = -np.cos(np.radians(359.7)) * 5.0
        self.assertEqual(self.wd(u, v), 0)

    def test_calm_is_zero(self):
        self.assertEqual(self.wd(0.0, 0.0), 0)

    def test_vectorized_shape(self):
        d = P.wind_direction_deg(np.array([[0.0, -5.0]]), np.array([[-5.0, 0.0]]))
        self.assertEqual(d.shape, (1, 2))
        self.assertEqual(d.tolist(), [[0, 90]])

    def test_blend_is_per_component_not_per_direction(self):
        # ICON 350 derece, GFS 10 derece (ikisi de kuzeye yakın), eşit ağırlık: bileşen düzeyinde
        # karışım ~0 derece verir; yönleri ortalamak 180 (güney) verirdi.
        def uv(deg, sp=5.0):
            r = np.radians(deg)
            return -sp * np.sin(r), -sp * np.cos(r)

        ui, vi = uv(350.0)
        ug, vg = uv(10.0)
        icon_u, icon_v = np.array([[ui]]), np.array([[vi]])
        gfs_u, gfs_v = np.array([[ug]]), np.array([[vg]])
        w = np.array([0.5])
        bu, bv = P.blend(icon_u, gfs_u, w), P.blend(icon_v, gfs_v, w)
        d = int(P.wind_direction_deg(bu, bv)[0, 0])
        self.assertIn(d, (0,))
        self.assertNotEqual(d, 180)

    def test_derive_emits_wd(self):
        n = 6
        run = P.dt.datetime(2026, 11, 6, 0, 0, tzinfo=P.dt.timezone.utc)
        z = np.zeros((2, n))
        h = {
            "t": z + 10.0, "rh": z + 60.0, "cc": z + 50.0, "gust": z + 20.0, "cape": z,
            "R": z, "F": z,
            # derive, process_icon/process_gfs çıktısı gibi km/sa cinsinden u/v bekler
            "u": np.vstack([np.zeros(n), np.full(n, -5.0)]),
            "v": np.vstack([np.full(n, -5.0), np.zeros(n)]),
        }
        out = P.derive(h, np.array([41.0, 40.0]), np.array([29.0, 30.0]), run, n)
        self.assertEqual(out["wd"].shape, (2, n))
        self.assertTrue(np.all(out["wd"][0] == 0))   # u=0, v=-5: kuzeyden
        self.assertTrue(np.all(out["wd"][1] == 90))  # u=-5, v=0: doğudan
        self.assertTrue(np.all(out["w"] == 5))


class TimeAxis(unittest.TestCase):
    def test_hourly_linear(self):
        xs = [0, 3, 6]
        y = np.array([[0.0, 3.0, 9.0]])
        out = P.to_hourly_linear(xs, y, np.arange(0, 7))
        self.assertTrue(np.allclose(out[0], [0, 1, 2, 3, 5, 7, 9]))

    def test_hourly_block_preserves_sum(self):
        xs = [0, 3, 6]
        y = np.array([[np.nan, 2.0, 4.0]])  # blok değerleri: (0,3] -> 2, (3,6] -> 4
        out = P.to_hourly_block(xs, y, np.arange(0, 7))
        self.assertTrue(np.allclose(out[0], [2, 2, 2, 2, 4, 4, 4]))
        self.assertAlmostEqual(out[0, 1:].sum(), 3 * 2.0 + 3 * 4.0)

    def test_blend_weights(self):
        w = P.blend_weights(240, 102, 120)
        self.assertEqual(w[102], 0)
        self.assertEqual(w[101], 0)
        self.assertEqual(w[120], 1)
        self.assertEqual(w[239], 1)
        self.assertTrue(np.all(np.diff(w) >= -1e-12))
        self.assertAlmostEqual(w[111], 0.5, places=6)

    def test_blend_ignores_nan_outside_window(self):
        icon = np.array([[1.0, 1.0, np.nan]])
        gfs = np.array([[np.nan, 3.0, 3.0]])
        w = np.array([0.0, 0.5, 1.0])
        out = P.blend(icon, gfs, w)
        self.assertTrue(np.allclose(out[0], [1.0, 2.0, 3.0]))

    def test_icon_steps(self):
        s = P.icon_native_steps(120)
        self.assertEqual(s[0], 0)
        self.assertEqual(s[-1], 120)
        self.assertEqual(len(s), 79 + 14)
        self.assertEqual(P.icon_native_steps(80)[-3:], [77, 78, 81])
        self.assertEqual(P.icon_native_steps(10), list(range(11)))

    def test_gfs_hours(self):
        h = P.gfs_native_hours(102, 239, 0)
        self.assertEqual(h[0], 99)
        self.assertEqual(h[-1], 240)
        self.assertTrue(all(x % 3 == 0 for x in h))
        h = P.gfs_native_hours(102, 239, 6)  # GFS 6 saat yeni
        self.assertEqual(h[0], 93)
        self.assertEqual(h[-1] + 6, 240)

    def test_gfs_block_rates(self):
        # 3 saatlik pencere ve 6 saatlik pencere; birim: kg/m2/s -> mm/sa
        r1, r2 = 1.0 / 3600, 3.0 / 3600  # blok 1: 1 mm/sa, blok 2: 3 mm/sa
        a3 = np.full((2, 2), r1)  # (3,6) değil; (0,3] ortalaması
        a6 = np.full((2, 2), (r1 + r2) / 2)  # (0,6] ortalaması
        rates = P.gfs_block_rates([(0, 3, a3), (0, 6, a6)])
        self.assertTrue(np.allclose(rates[0], 1.0))
        self.assertTrue(np.allclose(rates[1], 3.0))
        # ilk eleman 6 saatliyse hesaplanamaz
        self.assertTrue(np.isnan(P.gfs_block_rates([(0, 6, a6)])[0]).all())


class Places(unittest.TestCase):
    def test_normalize(self):
        data = [
            {"id": "a", "name": "A", "lat": 1, "lon": 2,
             "districts": [{"id": "x", "name": "X", "lat": 1.1, "lon": 2.1},
                           {"id": "merkez", "name": "Merkez", "lat": 1.0, "lon": 2.0}]},
            {"id": "denizli", "name": "Denizli", "lat": 37.7, "lon": 29.0,
             "districts": [{"id": "pamukkale", "name": "Pamukkale", "lat": 37.8, "lon": 29.1}]},
        ]
        out = P.normalize_places(data)
        self.assertEqual([k for k, *_ in out[0]["places"]], ["merkez", "x"])
        self.assertEqual(out[1]["places"][0][0], "merkez")  # "merkez" ilçesi yoksa il koordinatı
        self.assertEqual(out[1]["places"][0][2:], (37.7, 29.0))

    def test_real_data(self):
        pj, ts = P.places_json_path(), P.turkey_ts_path()
        if not (os.path.exists(pj) or os.path.exists(ts)):
            self.skipTest("yer listesi yok")
        provs = P.load_places()
        self.assertEqual(len(provs), 81)
        self.assertEqual(sum(len(p["places"]) for p in provs) - 81 >= 1002 - 81, True)
        for p in provs:
            keys = [k for k, *_ in p["places"]]
            self.assertEqual(keys[0], "merkez")
            self.assertEqual(len(keys), len(set(keys)), p["id"])
            for _k, _n, la, lo in p["places"]:
                self.assertTrue(35.5 < la < 42.5 and 25.5 < lo < 45.5, (p["id"], la, lo))

    def test_places_json_matches_ts(self):
        # places.json, turkeyData.ts'in güncel kopyası olmalı (koordinat düzeltmesinden sonra
        # `python points.py --export-places` çalıştırılmadıysa bu test başarısız olur)
        pj, ts = P.places_json_path(), P.turkey_ts_path()
        if not (os.path.exists(pj) and os.path.exists(ts)):
            self.skipTest("places.json ya da turkeyData.ts yok")
        with open(pj, encoding="utf8") as f:
            a = P.normalize_places(json.load(f))
        with open(ts, encoding="utf8") as f:
            b = P.normalize_places(P.parse_turkey_ts(f.read()))
        self.assertEqual(a, b)

    def test_parse_ts(self):
        txt = 'export const X = 1;\nexport const TURKEY_DATA: Province[] = [\n  {"id":"a"}\n];\n'
        self.assertEqual(P.parse_turkey_ts(txt), [{"id": "a"}])


class Serialization(unittest.TestCase):
    def test_compact(self):
        s = P.dumps_compact({"a": [1.0, 2.5, -3.0, 10.0], "b": 7.0})
        self.assertEqual(s, '{"a":[1,2.5,-3,10],"b":7}')
        self.assertEqual(json.loads(s)["a"], [1, 2.5, -3, 10])

    def test_no_negative_zero(self):
        a = np.round(np.array([-0.04, 0.0]), 1) + 0.0
        self.assertEqual(P.dumps_compact(a.tolist()), "[0,0]")


class GribDecode(unittest.TestCase):
    def test_decode_and_crop(self):
        try:
            import eccodes
        except Exception:
            self.skipTest("eccodes yok")
        h = eccodes.codes_grib_new_from_samples("regular_ll_sfc_grib2")
        ni, nj = 81, 41
        eccodes.codes_set(h, "Ni", ni)
        eccodes.codes_set(h, "Nj", nj)
        eccodes.codes_set(h, "latitudeOfFirstGridPointInDegrees", 45.0)  # kuzeyden güneye
        eccodes.codes_set(h, "latitudeOfLastGridPointInDegrees", 35.0)
        eccodes.codes_set(h, "longitudeOfFirstGridPointInDegrees", 25.0)
        eccodes.codes_set(h, "longitudeOfLastGridPointInDegrees", 45.0)
        eccodes.codes_set(h, "iDirectionIncrementInDegrees", 0.25)
        eccodes.codes_set(h, "jDirectionIncrementInDegrees", 0.25)
        eccodes.codes_set(h, "jScansPositively", 0)
        eccodes.codes_set(h, "packingType", "grid_simple")
        LA = 45.0 - 0.25 * np.arange(nj)[:, None] + 0 * np.arange(ni)[None, :]
        LO = 25.0 + 0.25 * np.arange(ni)[None, :] + 0 * np.arange(nj)[:, None]
        vals = LA * 100 + LO  # her hücre konumunu kodlar
        eccodes.codes_set_values(h, vals.ravel())
        msg = eccodes.codes_get_message(h)
        eccodes.codes_release(h)
        d = P.decode_message(msg)
        self.assertTrue(np.all(np.diff(d["lats"]) > 0))  # artan enlem
        self.assertAlmostEqual(d["lats"][0], 35.5, places=6)
        self.assertAlmostEqual(d["lats"][-1], 42.5, places=6)
        self.assertAlmostEqual(d["lons"][0], 25.5, places=6)
        self.assertAlmostEqual(d["lons"][-1], 45.0, places=6)
        # değer, enlem/boylamla tutarlı (yön çevirme ve kırpma doğru)
        LAc, LOc = np.meshgrid(d["lats"], d["lons"], indexing="ij")
        self.assertTrue(np.allclose(d["vals"], LAc * 100 + LOc, atol=0.05))
        self.assertEqual(len(list(P.split_grib(msg + msg))), 2)


if __name__ == "__main__":
    unittest.main()
