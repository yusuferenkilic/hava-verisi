"""yeni_veri.py birim testleri (ağ gerektirmez)."""
import datetime as dt
import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
import yeni_veri as Y  # noqa: E402


def utc(d, h, m=0):
    return dt.datetime(2026, 12, d, h, m, tzinfo=dt.timezone.utc)


class YeniVeri(unittest.TestCase):
    def test_latest_run_skips_incomplete(self):
        ready = utc(31, 6)
        ok = lambda url: "2026-12-31T06" in url  # noqa: E731
        self.assertEqual(Y.latest_run(utc(31, 14, 7), ok), ready)
        self.assertIsNone(Y.latest_run(utc(31, 14, 7), lambda url: False))

    def test_site_url(self):
        self.assertEqual(Y.site_url("Biri/Hava-durumu"), "https://biri.github.io/Hava-durumu")
        self.assertEqual(Y.site_url("Biri/biri.github.io"), "https://biri.github.io")
        self.assertEqual(Y.site_url("a/b", "https://veri.ornek.com/"), "https://veri.ornek.com")

    def test_decide(self):
        now = utc(31, 14)
        self.assertTrue(Y.decide(now, utc(31, 6), None)[0])
        self.assertTrue(Y.decide(now, utc(31, 6), utc(31, 0))[0])
        self.assertFalse(Y.decide(now, utc(31, 6), utc(31, 6))[0])
        self.assertTrue(Y.decide(now, utc(31, 6), utc(31, 6), force=True)[0])
        self.assertFalse(Y.decide(now, None, utc(31, 0))[0])
        with self.assertRaises(SystemExit):
            Y.decide(now, None, utc(29, 0))


if __name__ == "__main__":
    unittest.main()
