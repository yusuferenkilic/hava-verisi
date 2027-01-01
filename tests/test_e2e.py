"""
Uçtan uca deneme (GERÇEK veri, ağ gerekir): points.py'yi çalıştırır, çıktıyı şemaya göre
doğrular ve dosya boyutlarını raporlar.

Varsayılan olarak ATLANIR. Çalıştırma (weather-data klasöründe):

    POINTS_E2E=1 python -m unittest tests.test_e2e -v        # İstanbul, Ankara, Rize; 240 saat
    POINTS_E2E=1 POINTS_E2E_HOURS=48 POINTS_E2E_BLEND=18,30 python -m unittest tests.test_e2e -v   # hızlı

Var olan bir çıktı klasörünü (örn. 81 il tam çalıştırma) doğrulamak için:

    python tests/test_e2e.py <OUT_DIR>          # OUT_DIR/points/ içindeki tüm dosyalar
"""
import glob
import gzip
import json
import os
import re
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.normpath(os.path.join(HERE, ".."))
sys.path.insert(0, ROOT)
import points as P  # noqa: E402

FIELDS = ["t", "a", "pp", "p", "c", "w", "g", "h", "u", "d", "wd"]
FALLBACK_CODES = {0, 1, 2, 3, 45, 48, 51, 53, 55, 56, 57, 61, 63, 65, 66, 67, 71, 73, 75, 77,
                  80, 81, 82, 85, 86, 95, 96, 99}


def valid_codes():
    """constants/weatherCodes.ts içindeki kodlar (dosya yoksa sabit küme)."""
    path = os.path.normpath(os.path.join(ROOT, "..", "constants", "weatherCodes.ts"))
    if os.path.exists(path):
        with open(path, encoding="utf8") as f:
            txt = f.read()
        body = txt[txt.index("WEATHER_CODES"):]
        codes = {int(m) for m in re.findall(r"^\s{2}(\d+):\s*\{", body, re.M)}
        if codes:
            return codes
    return FALLBACK_CODES


def _no_nan(x):
    raise ValueError(f"JSON içinde {x}")


def validate_dir(case, outdir, expect_ids=None):
    """Şema ve değer denetimleri. Dönen: {il: (ham bayt, gzip bayt)}"""
    pdir = os.path.join(outdir, "points")
    case.assertTrue(os.path.isdir(pdir), pdir)
    with open(os.path.join(pdir, "index.json"), encoding="utf8") as f:
        idx = json.load(f)
    for k in ("v", "run", "generated", "start", "hours", "provinces"):
        case.assertIn(k, idx)
    provs = {p["id"]: p for p in P.load_places()}
    ids = expect_ids or idx["provinces"]
    case.assertEqual(sorted(ids), sorted(idx["provinces"]))
    codes = valid_codes()
    sizes = {}
    for pid in ids:
        with open(os.path.join(pdir, f"{pid}.json"), "rb") as f:
            raw = f.read()
        sizes[pid] = (len(raw), len(gzip.compress(raw, 9)))
        doc = json.loads(raw.decode("utf8"), parse_constant=_no_nan)
        case.assertEqual(doc["v"], 1)
        case.assertRegex(doc["run"], r"^\d{4}-\d\d-\d\dT\d\d:00:00Z$")
        case.assertRegex(doc["generated"], r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
        case.assertRegex(doc["start"], r"^\d{4}-\d\d-\d\dT\d\d:00$")
        case.assertEqual(doc["run"], idx["run"])
        case.assertEqual(doc["hours"], idx["hours"])
        n = doc["hours"]
        case.assertGreater(n, 0)
        keys = [k for k, *_ in provs[pid]["places"]]
        case.assertEqual(sorted(doc["places"]), sorted(keys), pid)
        case.assertIn("merkez", doc["places"])
        for key, pl in doc["places"].items():
            case.assertEqual(sorted(pl), sorted(FIELDS), (pid, key))
            for f in FIELDS:
                case.assertEqual(len(pl[f]), n, (pid, key, f))
            ints = ("pp", "c", "w", "g", "h", "d", "wd")
            for f in ints:
                case.assertTrue(all(isinstance(v, int) for v in pl[f]), (pid, key, f))
            case.assertTrue(all(-40 <= v <= 55 for v in pl["t"]), (pid, key, "t", min(pl["t"]), max(pl["t"])))
            case.assertTrue(all(-60 <= v <= 70 for v in pl["a"]), (pid, key, "a"))
            case.assertTrue(all(0 <= v <= 100 for v in pl["pp"]), (pid, key, "pp"))
            case.assertTrue(all(0 <= v <= 150 for v in pl["p"]), (pid, key, "p"))
            case.assertTrue(all(round(v, 1) == v for v in pl["p"] + pl["t"] + pl["a"] + pl["u"]))
            case.assertTrue(set(pl["c"]) <= codes, (pid, key, set(pl["c"]) - codes))
            case.assertTrue(all(0 <= v <= 200 for v in pl["w"]), (pid, key, "w"))
            case.assertTrue(all(g >= w for g, w in zip(pl["g"], pl["w"])), (pid, key, "g>=w"))
            case.assertTrue(all(0 <= v <= 100 for v in pl["h"]), (pid, key, "h"))
            case.assertTrue(all(0 <= v <= 359 for v in pl["wd"]), (pid, key, "wd"))
            case.assertTrue(all(0 <= v <= 12 for v in pl["u"]), (pid, key, "u"))
            case.assertTrue(set(pl["d"]) <= {0, 1})
            # gece UV = 0, gündüz olmayan saatlerde UV sıfır
            case.assertTrue(all(u == 0 for u, d in zip(pl["u"], pl["d"]) if d == 0), (pid, key, "uv gece"))
            # yağış kodu ile saatlik yağış tutarlılığı: yağmur/kar kodu varsa p >= 0.1
            wet_codes = codes & {51, 53, 55, 61, 63, 65, 71, 73, 75, 80, 81, 82, 85, 86, 95}
            case.assertTrue(all(p >= 0.1 for c, p in zip(pl["c"], pl["p"]) if c in wet_codes), (pid, key))
        # gece/gündüz döngüsü: her tam gün için en az bir gündüz ve gece saati
        m = doc["places"]["merkez"]
        case.assertTrue(0.3 < sum(m["d"]) / n < 0.7, (pid, sum(m["d"]) / n))
    return sizes


class EndToEnd(unittest.TestCase):
    @unittest.skipUnless(os.environ.get("POINTS_E2E") == "1", "gerçek veri denemesi: POINTS_E2E=1")
    def test_real_data_three_provinces(self):
        ids = os.environ.get("POINTS_E2E_PROVINCES", "istanbul,ankara,rize").split(",")
        out = os.environ.get("POINTS_E2E_OUT") or tempfile.mkdtemp(prefix="points_e2e_")
        env = dict(os.environ, OUT_DIR=out, PROVINCES=",".join(ids), PYTHONIOENCODING="utf-8")
        env.setdefault("HOURS", os.environ.get("POINTS_E2E_HOURS", "240"))
        if os.environ.get("POINTS_E2E_BLEND"):
            env["BLEND"] = os.environ["POINTS_E2E_BLEND"]
        res = subprocess.run([sys.executable, os.path.join(ROOT, "points.py")], env=env,
                             capture_output=True, text=True, encoding="utf8")
        print(res.stdout)
        self.assertEqual(res.returncode, 0, res.stderr[-2000:])
        sizes = validate_dir(self, out, expect_ids=ids)

        # İstanbul ilçeleri birbirinden hafifçe farklı olmalı
        with open(os.path.join(out, "points", "istanbul.json"), encoding="utf8") as f:
            doc = json.load(f)
        pl = doc["places"]
        self.assertGreaterEqual(len(pl), 39)
        c = pl["merkez"]["t"]
        differ = 0
        mean_abs = []
        for k, v in pl.items():
            if k == "merkez":
                continue
            dif = [abs(a - b) for a, b in zip(v["t"], c)]
            if max(dif) > 0:
                differ += 1
            mean_abs.append(sum(dif) / len(dif))
            self.assertLess(max(dif), 8.0, k)  # aynı şehirde aşırı fark olmamalı
        self.assertGreaterEqual(differ / (len(pl) - 1), 0.9)
        print(f"İstanbul ilçe-merkez ortalama |dT|: min {min(mean_abs):.2f} "
              f"ort {sum(mean_abs) / len(mean_abs):.2f} maks {max(mean_abs):.2f} C")

        # Boyut
        for pid, (raw, gz) in sizes.items():
            print(f"{pid}: ham {raw / 1024:.0f} KB, gzip {gz / 1024:.0f} KB")
        self.assertLessEqual(sizes["istanbul"][1], 250 * 1024)
        if len(sizes) > 1:
            self.assertEqual(max(sizes, key=lambda k: sizes[k][0]), "istanbul")


class ValidateExisting(unittest.TestCase):
    def test_validate(self):
        if not os.environ.get("POINTS_VALIDATE_DIR"):
            self.skipTest("POINTS_VALIDATE_DIR gerekli")
        sizes = validate_dir(self, os.environ["POINTS_VALIDATE_DIR"])
        raw = sum(s[0] for s in sizes.values())
        gz = sum(s[1] for s in sizes.values())
        print(f"{len(sizes)} il: ham {raw / 1e6:.1f} MB, gzip {gz / 1e6:.1f} MB; "
              f"en büyük {max(sizes, key=lambda k: sizes[k][1])} "
              f"gzip {max(s[1] for s in sizes.values()) / 1024:.0f} KB")


if __name__ == "__main__":
    if len(sys.argv) == 2 and os.path.isdir(sys.argv[1]):
        # Var olan çıktıyı doğrula (unittest dekoratörleri import anında değerlendirildiği için
        # doğrudan çağrılır)
        os.environ["POINTS_VALIDATE_DIR"] = sys.argv[1]
        case = ValidateExisting("test_validate")
        res = unittest.TextTestRunner(verbosity=2).run(case)
        sys.exit(0 if res.wasSuccessful() else 1)
    unittest.main()
