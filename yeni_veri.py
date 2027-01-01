"""
Yeni ICON-EU çalıştırması çıktı mı? İş akışının ilk ve ucuz adımı.

Yalnızca standart kütüphane kullanır (paket kurulumu gerekmez). DWD'deki en yeni tam çalıştırmayı
yayındaki meta.json ile karşılaştırır ve GITHUB_OUTPUT'a yazar:
  yeni=evet|hayir   uzun üretim gerekli mi
  site=<adres>      yayın adresi (geçmiş arşivi buradan okunur)

Ortam değişkenleri: GITHUB_REPOSITORY ("sahip/depo"), PAGES_URL (özel alan adı varsa),
ZORLA (doluysa veri aynı olsa da yeniden üretir).
"""
import datetime as dt
import json
import os
import sys
import time
import urllib.error
import urllib.request

from dwd_url import file_url

LAST_STEP = 120  # points.py 120. saate kadar ister; bu dosya varsa çalıştırma tamamdır
NAMES = ("T_2M", "U_10M", "V_10M", "RELHUM_2M", "TOT_PREC", "CLCT", "VMAX_10M", "CAPE_ML")
ALARM_HOURS = 24  # yayındaki veri bundan eskiyse ve DWD'de veri bulunamıyorsa iş hata verir


def exists(url, tries=3):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, method="HEAD")
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status == 200
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return False
        except OSError:
            pass
        time.sleep(3 * (i + 1))
    return False


def latest_run(now, ok=exists):
    """120. saati yayınlanmış en yeni 00/06/12/18 çalıştırması; yoksa None."""
    run = now.replace(hour=now.hour - now.hour % 6, minute=0, second=0, microsecond=0)
    for _ in range(4):
        if all(ok(file_url(run, name, LAST_STEP)) for name in NAMES):
            return run
        run -= dt.timedelta(hours=6)
    return None


def site_url(repository, pages_url=""):
    if pages_url:
        return pages_url.rstrip("/")
    owner, _, repo = repository.partition("/")
    host = f"{owner.lower()}.github.io"
    return f"https://{host}" if repo.lower() == host else f"https://{host}/{repo}"


def published_run(base):
    """Yayındaki verinin çalıştırma zamanı; site henüz yoksa ya da okunamıyorsa None."""
    try:
        with urllib.request.urlopen(f"{base}/meta.json?cb={int(time.time())}", timeout=60) as r:
            run = json.load(r)["run"]
        return dt.datetime.strptime(run, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
    except (OSError, ValueError, KeyError, TypeError):
        return None


def decide(now, new, old, force=False):
    """-> (üretilsin mi, açıklama). DWD uzun süre veri vermiyorsa SystemExit."""
    if new is None:
        if old is None or now - old > dt.timedelta(hours=ALARM_HOURS):
            sys.exit("HATA: DWD'de tamamlanmış ICON-EU çalıştırması bulunamadı. Adres değişmiş olabilir (dwd_url.py).")
        return False, "DWD'de tamamlanmış çalıştırma yok, sonra yeniden denenecek"
    if force:
        return True, "elle başlatıldı"
    if old is None:
        return True, "yayında veri yok (ilk çalışma)"
    return new > old, "yeni veri var" if new > old else "yayındaki veri güncel"


def main():
    now = dt.datetime.now(dt.timezone.utc)
    site = site_url(os.environ.get("GITHUB_REPOSITORY", "sahip/depo"), os.environ.get("PAGES_URL", "").strip())
    new, old = latest_run(now), published_run(site)
    build, why = decide(now, new, old, bool(os.environ.get("ZORLA", "").strip()))
    print(f"DWD: {new} | yayında: {old} | {why}")
    out = os.environ.get("GITHUB_OUTPUT")
    if out:
        with open(out, "a", encoding="utf8") as f:
            f.write(f"yeni={'evet' if build else 'hayir'}\nsite={site}\n")


if __name__ == "__main__":
    main()
