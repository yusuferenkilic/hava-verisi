"""
history.py birim testleri (ağ gerektirmez; indirme işlevi sahtedir).

Çalıştırma (weather-data klasöründe):
    python -m unittest discover -s tests -v
    python -m unittest tests.test_history -v
"""
import datetime as dt
import json
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import history as H  # noqa: E402

UTC = dt.timezone.utc


def utc(s):
    return dt.datetime.strptime(s, "%Y-%m-%dT%H:%M").replace(tzinfo=UTC)


def points_doc(start, n, fn=None, places=("merkez",)):
    """Sentetik nokta dosyası. fn(k) -> alan geçersiz kılmaları. Varsayılan: t=k, p=0.5, c=3, w=k, h=50."""
    out = {"v": 1, "start": start, "hours": n, "places": {}}
    for name in places:
        arrs = {f: [] for f in ("t", "a", "pp", "p", "c", "w", "g", "h", "u", "d", "wd")}
        for k in range(n):
            o = {"t": float(k), "a": 0, "pp": 0, "p": 0.5, "c": 3, "w": k, "g": 0, "h": 50,
                 "u": 0, "d": 1, "wd": 0}
            if fn:
                o.update(fn(k))
            for key in arrs:
                arrs[key].append(o[key])
        out["places"][name] = arrs
    return out


def at(doc, place, field, local):
    """Arşiv belgesinde yerel saat metnine ('YYYY-MM-DDTHH:00') karşılık gelen değer."""
    i = H.hours_between(H.parse_local(doc["start"]), H.parse_local(local))
    return doc["places"][place][field][i]


# 2026-12-16 12:20 UTC = yerel 15:20 -> now_hour = 2026-12-16T15:00
NOW = utc("2026-12-16T12:20")
NOW_H = H.local_now_hour(NOW)


class TimeHelpers(unittest.TestCase):
    def test_local_now_hour(self):
        self.assertEqual(NOW_H, dt.datetime(2026, 12, 16, 15, 0))
        # gece yarısı geçişi: 22:30 UTC = ertesi gün 01:30 yerel
        self.assertEqual(H.local_now_hour(utc("2026-12-16T22:30")), dt.datetime(2026, 12, 17, 1, 0))

    def test_window_start_is_10_days_back_midnight(self):
        self.assertEqual(H.window_start(NOW_H), dt.datetime(2026, 12, 6, 0, 0))
        self.assertEqual(H.window_start(dt.datetime(2026, 12, 16, 0, 0)), dt.datetime(2026, 12, 6, 0, 0))
        self.assertEqual(H.window_start(dt.datetime(2026, 12, 16, 23, 0)), dt.datetime(2026, 12, 6, 0, 0))


class MergeFirstRun(unittest.TestCase):
    def setUp(self):
        # ICON-EU çalıştırması 06Z = yerel 09:00; şimdi yerel 15:00 -> k=6 şimdi
        self.pts = points_doc("2026-12-16T09:00", 240)
        self.doc = H.merge_province(None, self.pts, NOW_H, "G")

    def test_window_and_length(self):
        self.assertEqual(self.doc["start"], "2026-12-06T00:00")
        self.assertEqual(self.doc["v"], 1)
        # en son gerçekleşmiş saat: 15:00 (k=6); pencere başından 10 gün + 15 saat + 1
        self.assertEqual(self.doc["hours"], 10 * 24 + 15 + 1)
        for f in H.FIELDS:
            self.assertEqual(len(self.doc["places"]["merkez"][f]), self.doc["hours"])

    def test_only_realized_hours(self):
        # 09:00 (k=0) .. 15:00 (k=6) dolu; 16:00 ve sonrası yok; öncesi null
        self.assertEqual(at(self.doc, "merkez", "t", "2026-12-16T09:00"), 0.0)
        self.assertEqual(at(self.doc, "merkez", "t", "2026-12-16T15:00"), 6.0)
        self.assertIsNone(at(self.doc, "merkez", "t", "2026-12-16T08:00"))
        self.assertEqual(self.doc["hours"], H.hours_between(
            H.parse_local(self.doc["start"]), H.parse_local("2026-12-16T15:00")) + 1)

    def test_first_hour_precip_skipped(self):
        self.assertIsNone(at(self.doc, "merkez", "p", "2026-12-16T09:00"))
        self.assertEqual(at(self.doc, "merkez", "p", "2026-12-16T10:00"), 0.5)

    def test_fields_copied(self):
        self.assertEqual(at(self.doc, "merkez", "c", "2026-12-16T12:00"), 3)
        self.assertEqual(at(self.doc, "merkez", "w", "2026-12-16T12:00"), 3)
        self.assertEqual(at(self.doc, "merkez", "h", "2026-12-16T12:00"), 50)

    def test_json_is_strict(self):
        s = H.dumps_compact(self.doc)  # allow_nan=False: NaN/inf varsa ValueError
        back = json.loads(s)
        self.assertTrue(H.valid_doc(back))
        self.assertIn("null", s)

    def test_fill_lead_limit(self):
        # şimdi k=20 olsa bile yalnızca k<=12 alınır
        late = H.local_now_hour(utc("2026-12-17T02:20"))  # yerel 05:20 ertesi gün -> k=20
        d = H.merge_province(None, self.pts, late, "G")
        self.assertEqual(at(d, "merkez", "t", "2026-12-16T21:00"), 12.0)  # k=12
        self.assertEqual(d["hours"], H.hours_between(H.parse_local(d["start"]), H.parse_local("2026-12-16T21:00")) + 1)  # k=13 yok

    def test_nothing_when_points_in_future(self):
        pts = points_doc("2026-12-16T18:00", 24)  # çalıştırma şimdiden sonra (bozuk saat) -> alınacak şey yok
        d = H.merge_province(None, pts, NOW_H, "G")
        self.assertEqual(d["hours"], 0)
        self.assertEqual(d["places"]["merkez"]["t"], [])


class MergeWithPrevious(unittest.TestCase):
    def test_carry_over_and_extend(self):
        first = H.merge_province(None, points_doc("2026-12-16T09:00", 240, lambda k: {"t": 100.0 + k}),
                                 NOW_H, "G1")
        # 3 saat sonra, aynı çalıştırma
        now2 = H.local_now_hour(utc("2026-12-16T15:20"))  # yerel 18:00
        second = H.merge_province(first, points_doc("2026-12-16T09:00", 240, lambda k: {"t": 100.0 + k}),
                                  now2, "G2")
        self.assertEqual(second["hours"], first["hours"] + 3)
        self.assertEqual(at(second, "merkez", "t", "2026-12-16T18:00"), 109.0)
        self.assertEqual(at(second, "merkez", "t", "2026-12-16T09:00"), 100.0)

    def test_idempotent(self):
        pts = points_doc("2026-12-16T09:00", 240)
        a = H.merge_province(None, pts, NOW_H, "G")
        b = H.merge_province(a, pts, NOW_H, "G")
        self.assertEqual(a["places"], b["places"])
        self.assertEqual(a["hours"], b["hours"])

    def test_older_run_older_hours_overwritten_for_short_lead(self):
        # önceki arşiv: 09:00 için değer 999 (örn. eski çalıştırmanın uzun vadeli değeri)
        old = H.merge_province(None, points_doc("2026-12-16T06:00", 240, lambda k: {"t": 999.0}),
                               NOW_H, "G")
        new = H.merge_province(old, points_doc("2026-12-16T09:00", 240, lambda k: {"t": float(k)}),
                               NOW_H, "G")
        # 09:00 yeni çalıştırmada k=0 (<6): üzerine yazılır
        self.assertEqual(at(new, "merkez", "t", "2026-12-16T09:00"), 0.0)
        # 15:00 yeni çalıştırmada k=6 (>=6, fill): eski değer (999) korunur
        self.assertEqual(at(new, "merkez", "t", "2026-12-16T15:00"), 999.0)

    def test_fill_only_fills_gaps(self):
        # 12:00-15:00 arası yeni çalıştırmada k=3..6 ; k=6 yalnızca boşsa doldurulur
        old = H.merge_province(None, points_doc("2026-12-16T06:00", 240, lambda k: {"t": 999.0}),
                               H.local_now_hour(utc("2026-12-16T06:20")), "G")  # yerel 09:00'a kadar
        self.assertLess(old["hours"], 10 * 24 + 16)  # 15:00 henüz yok
        new = H.merge_province(old, points_doc("2026-12-16T09:00", 240, lambda k: {"t": float(k)}),
                               NOW_H, "G")
        self.assertEqual(at(new, "merkez", "t", "2026-12-16T15:00"), 6.0)  # boştu -> doldu

    def test_precip_hour0_filled_from_prev_run(self):
        # önceki çalıştırma 09:00 saatinin yağışını k=3'te biliyordu (p=7.0); yeni çalıştırmada k=0 atlanır
        old = H.merge_province(None, points_doc("2026-12-16T06:00", 240, lambda k: {"p": 7.0}),
                               NOW_H, "G")
        new = H.merge_province(old, points_doc("2026-12-16T09:00", 240, lambda k: {"p": 0.5}),
                               NOW_H, "G")
        self.assertEqual(at(new, "merkez", "p", "2026-12-16T09:00"), 7.0)
        self.assertEqual(at(new, "merkez", "p", "2026-12-16T10:00"), 0.5)

    def test_trim_old_hours(self):
        pts = points_doc("2026-12-16T09:00", 240)
        old = H.merge_province(None, pts, NOW_H, "G")
        # 3 gün sonra: pencere 3 gün ileri kayar, ilk 72 saat atılır
        later = H.local_now_hour(utc("2026-12-19T12:20"))
        pts2 = points_doc("2026-12-19T09:00", 240, lambda k: {"t": 500.0 + k})
        d = H.merge_province(old, pts2, later, "G")
        self.assertEqual(d["start"], "2026-12-09T00:00")
        self.assertIsNone(at(d, "merkez", "t", "2026-12-09T00:00"))
        self.assertEqual(at(d, "merkez", "t", "2026-12-16T12:00"), 3.0)  # eski gün korundu
        self.assertEqual(at(d, "merkez", "t", "2026-12-19T15:00"), 506.0)
        # aradaki (çalışmayan) saatler null
        self.assertIsNone(at(d, "merkez", "t", "2026-12-17T12:00"))
        for f in H.FIELDS:
            self.assertEqual(len(d["places"]["merkez"][f]), d["hours"])

    def test_prev_older_than_window_is_dropped(self):
        old = H.merge_province(None, points_doc("2026-11-01T00:00", 240), H.local_now_hour(utc("2026-11-01T10:00")), "G")
        d = H.merge_province(old, points_doc("2026-12-16T09:00", 240), NOW_H, "G")
        self.assertEqual(d["start"], "2026-12-06T00:00")
        self.assertEqual(sum(1 for v in d["places"]["merkez"]["t"] if v is not None), 7)  # yalnızca yeni 7 saat

    def test_new_and_vanished_places(self):
        old = H.merge_province(None, points_doc("2026-12-16T09:00", 240, places=("merkez", "eski")), NOW_H, "G")
        d = H.merge_province(old, points_doc("2026-12-16T09:00", 240, places=("merkez", "yeni")), NOW_H, "G")
        self.assertEqual(set(d["places"]), {"merkez", "eski", "yeni"})
        self.assertEqual(at(d, "eski", "t", "2026-12-16T12:00"), 3.0)

    def test_nonfinite_ignored(self):
        pts = points_doc("2026-12-16T09:00", 240, lambda k: {"t": float("nan") if k == 2 else float(k)})
        d = H.merge_province(None, pts, NOW_H, "G")
        self.assertIsNone(at(d, "merkez", "t", "2026-12-16T11:00"))
        H.dumps_compact(d)  # NaN içermemeli


class ValidDoc(unittest.TestCase):
    def good(self):
        return H.merge_province(None, points_doc("2026-12-16T09:00", 240), NOW_H, "G")

    def test_valid(self):
        self.assertTrue(H.valid_doc(self.good()))

    def test_invalid(self):
        for mut in (
            lambda d: d.update(v=2),
            lambda d: d.update(hours=3),  # uzunluk uyuşmuyor
            lambda d: d.update(start="bozuk"),
            lambda d: d.update(places=[]),
            lambda d: d["places"]["merkez"].pop("t"),
        ):
            d = self.good()
            mut(d)
            self.assertFalse(H.valid_doc(d))
        self.assertFalse(H.valid_doc(None))
        self.assertFalse(H.valid_doc("x"))


class FetchPrevious(unittest.TestCase):
    def test_empty_url_means_fresh_start(self):
        self.assertEqual(H.fetch_previous("", ["a", "b"], fetch=self.fail), {"a": None, "b": None})

    def test_404_and_invalid_and_ok(self):
        good = H.merge_province(None, points_doc("2026-12-16T09:00", 24), NOW_H, "G")
        urls = []

        def fetch(url):
            urls.append(url)
            if "/a.json" in url:
                return good
            if "/b.json" in url:
                return None
            return {"v": 9}

        res = H.fetch_previous("https://x.github.io/repo/", ["a", "b", "c"], fetch=fetch, now_utc=NOW)
        self.assertIs(res["a"], good)
        self.assertIsNone(res["b"])
        self.assertIsNone(res["c"])  # şemaya uymuyor
        self.assertTrue(all(u.startswith("https://x.github.io/repo/history/") and "?cb=" in u for u in urls))

    def test_network_error_propagates(self):
        def fetch(url):
            raise H.PrevFetchError("ağ yok")

        with self.assertRaises(H.PrevFetchError):
            H.fetch_previous("https://x", ["a"], fetch=fetch)


class EndToEnd(unittest.TestCase):
    def make_site(self, root, start, provinces=("ankara", "rize")):
        pdir = os.path.join(root, "points")
        os.makedirs(pdir, exist_ok=True)
        with open(os.path.join(pdir, "index.json"), "w", encoding="utf8") as f:
            json.dump({"v": 1, "provinces": list(provinces)}, f)
        for pid in provinces:
            with open(os.path.join(pdir, f"{pid}.json"), "w", encoding="utf8") as f:
                json.dump(points_doc(start, 240, places=("merkez", "cankaya")), f)

    def test_two_runs_accumulate_via_published_site(self):
        with tempfile.TemporaryDirectory() as td:
            site1, site2 = os.path.join(td, "s1"), os.path.join(td, "s2")
            self.make_site(site1, "2026-12-16T09:00")
            # ilk yayın: önceki site yok (404)
            H.run(site1, "https://x/repo", now_utc=utc("2026-12-16T12:20"), fetch=lambda url: None)
            with open(os.path.join(site1, "history", "index.json"), encoding="utf8") as f:
                idx = json.load(f)
            self.assertEqual(idx["provinces"], ["ankara", "rize"])
            self.assertEqual(idx["days"], 10)

            # ikinci çalışma (yeni, temiz site/): önceki arşiv birinci yayından indirilir
            def published(url):
                name = url.split("https://x/repo/")[1].split("?")[0]
                p = os.path.join(site1, *name.split("/"))
                with open(p, encoding="utf8") as f:
                    return json.load(f)

            self.make_site(site2, "2026-12-16T15:00")  # yeni ICON çalıştırması (yerel 15:00)
            H.run(site2, "https://x/repo", now_utc=utc("2026-12-16T15:20"), fetch=published)
            with open(os.path.join(site2, "history", "ankara.json"), encoding="utf8") as f:
                doc = json.load(f)
            self.assertTrue(H.valid_doc(doc))
            self.assertIn("cankaya", doc["places"])
            # 09:00-15:00 birinci çalışmadan, 15:00-18:00 ikinciden
            self.assertEqual(at(doc, "cankaya", "t", "2026-12-16T09:00"), 0.0)
            self.assertEqual(at(doc, "cankaya", "t", "2026-12-16T12:00"), 3.0)
            self.assertEqual(at(doc, "cankaya", "t", "2026-12-16T18:00"), 3.0)  # yeni dosyada k=3
            self.assertEqual(at(doc, "cankaya", "t", "2026-12-16T15:00"), 0.0)  # k=0 < 6: yeni değer yazar
            self.assertEqual(doc["hours"], 10 * 24 + 18 + 1)

    def test_no_gap_between_six_hourly_runs(self):
        """06Z verisi 09:40'ta, 12Z verisi 15:40'ta işlenir: 13:00 ve 14:00 (yerel) önceki yayından dolar."""
        with tempfile.TemporaryDirectory() as td:
            site1, site2 = os.path.join(td, "s1"), os.path.join(td, "s2")
            self.make_site(site1, "2026-12-16T09:00")
            H.run(site1, "https://x/repo", now_utc=utc("2026-12-16T09:40"), fetch=lambda url: None)

            def published(url):
                name = url.split("https://x/repo/")[1].split("?")[0]
                with open(os.path.join(site1, *name.split("/")), encoding="utf8") as f:
                    return json.load(f)

            self.make_site(site2, "2026-12-16T15:00")
            H.run(site2, "https://x/repo", now_utc=utc("2026-12-16T15:40"), fetch=published)
            with open(os.path.join(site2, "history", "rize.json"), encoding="utf8") as f:
                doc = json.load(f)
            got = [at(doc, "merkez", "t", f"2026-12-16T{h:02d}:00") for h in range(9, 19)]
            self.assertEqual(got, [0.0, 1.0, 2.0, 3.0, 4.0, 5.0, 0.0, 1.0, 2.0, 3.0])

    def test_fetch_failure_aborts_without_writing_history(self):
        with tempfile.TemporaryDirectory() as td:
            self.make_site(td, "2026-12-16T09:00")

            def fetch(url):
                raise H.PrevFetchError("ağ yok")

            with self.assertRaises(H.PrevFetchError):
                H.run(td, "https://x/repo", now_utc=NOW, fetch=fetch)
            self.assertFalse(os.path.exists(os.path.join(td, "history", "ankara.json")))

    def test_no_prev_url_starts_fresh(self):
        with tempfile.TemporaryDirectory() as td:
            self.make_site(td, "2026-12-16T09:00")
            H.run(td, "", now_utc=NOW, fetch=self.fail)
            with open(os.path.join(td, "history", "rize.json"), encoding="utf8") as f:
                self.assertTrue(H.valid_doc(json.load(f)))


if __name__ == "__main__":
    unittest.main()
