"""
KAYAN GEÇMİŞ ARŞİVİ: il/ilçe başına GERÇEKLEŞMİŞ saatlik değerleri biriktirir (son 10 gün).

Open-Meteo arşiv API'sine (ticari kullanıma kapalı) bağımlılığı kaldırmak için yazıldı; uygulamadaki
"10 günlük geçmiş + tahmin" grafiğinin geçmiş yarısını besler. `points.py` her çalıştığında ileri dönük
tahmin üretir ve geçmişi tutmaz; bu betik her çalışmada o tahminin "gerçekleşmiş" başını arşive ekler.

TASARIM (neden böyle):
  * Her çalışmada yalnızca nokta dosyasının BAŞI alınır. ICON-EU çalıştırması 6 saatte bir gelir ve
    dosyanın k. saati çalıştırmadan k saat sonradır; k küçükken değerler analize çok yakındır.
      - k <  6 (OVERWRITE_LEAD): arşivdeki değerin ÜZERİNE yazılır (daha yeni/daha kısa vadeli olan kazanır)
      - 6 <= k <= 12 (FILL_LEAD): yalnızca arşivde boşsa doldurulur (yeni çalıştırma henüz gelmediyse
        saat boşluk kalmasın; sonra gelen çalıştırmanın kısa vadeli değeri üzerine yazar)
      - "şimdi"den ileri saatler asla alınmaz (gerçekleşmemiş)
      - yağış (`p`) k=0'da alınmaz: dosyada k. değer (k-1, k] saatinin toplamıdır ama k=0 için önceki
        saat yoktur, ilk bloktan kopyalanmıştır (ileriye dönük)
  * Yeni çalıştırma, başlangıcından önceki saatleri içermez. Veri 6 saatte bir üretildiğinden önceki
    yayının nokta dosyası da indirilir ve aradaki saatler (k = 4, 5 ...) ondan alınır.
  * Saatlik depolama (günlük toplam değil): aynı saati tekrar okumak (aynı çalıştırma iki kez)
    idempotent olur, boşluklar sonra dolar, bugünün kısmi verisi tahminle birleştirilebilir.
  * Kalıcılık: Actions her çalışmada temiz başlar ve site/ sıfırlanır. Önceki arşiv, YAYINLANMIŞ
    sitedeki `history/<il>.json` dosyalarından HISTORY_PREV_URL ile indirilip yeni değerlerle
    birleştirilir. Ek izin, depo kaydı, artifact/cache kotası gerekmez. Dosya yoksa (404) arşiv o il için
    boş başlar (ilk yayın). Ağ/sunucu hatasında betik HATAYLA çıkar: iş akışı yayınlamadan durur,
    önceki yayın (ve arşiv) yerinde kalır, sonraki çalışma yeniden dener. Sessizce boş başlayıp
    10 günlük birikimi silmekten iyidir.

Çıktı (OUT_DIR/history/):
  index.json       özet (il listesi, pencere)
  <ilId>.json      {"v":1,"generated","start":"YYYY-MM-DDT00:00","hours":N,"places":{yer:{t,p,c,w,h}}}
                   start: Türkiye yerel saati (UTC+3), pencere başı = bugünden 10 gün önce 00:00;
                   her dizi N uzunlukta, kayıp saat null. t °C, p mm/sa (önceki saatin toplamı),
                   c WMO kodu, w km/sa, h %.

Kullanım (points.py'den SONRA; OUT_DIR/points/ gerekir):
  HISTORY_PREV_URL=https://KULLANICI.github.io/DEPO py history.py
Ortam değişkenleri: OUT_DIR (varsayılan site), HISTORY_PREV_URL (boşsa önceki arşiv aranmaz),
HISTORY_NOW (ISO UTC, yalnızca deneme için "şimdi" yerine).
"""
import datetime as dt
import json
import math
import os
import shutil
import sys
import time
from concurrent.futures import ThreadPoolExecutor

SCHEMA_VERSION = 1
TR_OFFSET_H = 3  # Türkiye yerel saati = UTC+3 (yaz saati yok)
KEEP_DAYS = 10  # uygulamanın grafiği 10 geçmiş gün ister
OVERWRITE_LEAD = 6  # bu saatten küçük k: üzerine yaz
FILL_LEAD = 12  # bu saate kadar (dahil) k: yalnızca boşsa doldur
FIELDS = ("t", "p", "c", "w", "h")
HOUR = dt.timedelta(hours=1)
OUT = os.environ.get("OUT_DIR", "site")


def log(*a):
    print(*a, flush=True)


class PrevFetchError(RuntimeError):
    """Önceki arşiv indirilemedi (404 dışı hata): yayınlamadan dur, arşivi silme."""


# ─── Zaman yardımcıları (hepsi "yerel saat, saf datetime") ─────────────────────
def parse_local(s):
    """'YYYY-MM-DDTHH[:MM]' -> saf datetime (saat başı)."""
    return dt.datetime.strptime(s[:13], "%Y-%m-%dT%H")


def fmt_local(d):
    return d.strftime("%Y-%m-%dT%H:00")


def local_now_hour(now_utc):
    """UTC an -> Türkiye yerel saati, saat başına yuvarlanmış, saf datetime."""
    d = now_utc.astimezone(dt.timezone.utc) + dt.timedelta(hours=TR_OFFSET_H)
    return d.replace(minute=0, second=0, microsecond=0, tzinfo=None)


def window_start(now_hour):
    """Pencere başı: bugünden KEEP_DAYS gün önce yerel 00:00."""
    return now_hour.replace(hour=0) - dt.timedelta(days=KEEP_DAYS)


def hours_between(a, b):
    return int(round((b - a).total_seconds() / 3600.0))


def finite(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


# ─── Arşiv belgesi ────────────────────────────────────────────────────────────
def valid_doc(doc):
    """Önceki arşiv belgesi şemaya uyuyor mu (dizi uzunlukları dahil)?"""
    try:
        if not isinstance(doc, dict) or doc.get("v") != SCHEMA_VERSION:
            return False
        n = doc["hours"]
        if not isinstance(n, int) or isinstance(n, bool) or n < 0:
            return False
        parse_local(doc["start"])
        places = doc["places"]
        if not isinstance(places, dict):
            return False
        for arrs in places.values():
            if not isinstance(arrs, dict):
                return False
            for f in FIELDS:
                a = arrs.get(f)
                if not isinstance(a, list) or len(a) != n:
                    return False
        return True
    except (KeyError, ValueError, TypeError):
        return False


def valid_points(doc):
    """Önceki yayının nokta dosyası birleştirilebilir mi?"""
    try:
        parse_local(doc["start"])
        places = doc["places"]
        return isinstance(places, dict) and all(
            isinstance(pl, dict) and isinstance(pl.get("t"), list) for pl in places.values()
        )
    except (KeyError, ValueError, TypeError):
        return False


def merge_province(prev, pts, now_hour, generated):
    """
    Önceki arşiv belgesi (None olabilir) + yeni nokta dosyası -> yeni arşiv belgesi.
    `now_hour`: yerel saat başı (saf datetime). Saf fonksiyon: girdiyi değiştirmez.
    """
    new_start = window_start(now_hour)
    p_start = parse_local(pts["start"])

    # Nokta dosyasından alınacak son k: şimdiden ileri ve FILL_LEAD'den büyük saat yok
    k_max = min(FILL_LEAD, hours_between(p_start, now_hour))
    t_len = max((len(pl.get("t", [])) for pl in pts["places"].values()), default=0)
    k_max = min(k_max, t_len - 1)

    ends = []
    if k_max >= 0:
        ends.append(p_start + k_max * HOUR)
    prev_ok = prev is not None
    if prev_ok:
        prev_start = parse_local(prev["start"])
        if prev["hours"] > 0:
            ends.append(prev_start + (prev["hours"] - 1) * HOUR)
    n = max(0, hours_between(new_start, max(ends)) + 1) if ends else 0

    names = list(pts["places"].keys())
    if prev_ok:
        names += [k for k in prev["places"] if k not in pts["places"]]

    places = {}
    for name in names:
        arrs = {f: [None] * n for f in FIELDS}
        if prev_ok and name in prev["places"]:
            off = hours_between(new_start, prev_start)
            for f in FIELDS:
                src = prev["places"][name][f]
                for i, v in enumerate(src):
                    j = i + off
                    if 0 <= j < n and finite(v):
                        arrs[f][j] = v
        pl = pts["places"].get(name)
        if pl is not None:
            for k in range(k_max + 1):
                j = hours_between(new_start, p_start + k * HOUR)
                if j < 0 or j >= n:
                    continue
                for f in FIELDS:
                    if f == "p" and k == 0:
                        continue
                    a = pl.get(f)
                    if a is None or k >= len(a):
                        continue
                    v = a[k]
                    if not finite(v):
                        continue
                    if k < OVERWRITE_LEAD or arrs[f][j] is None:
                        arrs[f][j] = v
        places[name] = arrs

    return {
        "v": SCHEMA_VERSION,
        "generated": generated,
        "start": fmt_local(new_start),
        "hours": n,
        "places": places,
    }


def coverage(doc):
    """(dolu değer sayısı, toplam hücre) yalnızca sıcaklık dizisi için; günlük rapor."""
    have = total = 0
    for arrs in doc["places"].values():
        have += sum(1 for v in arrs["t"] if v is not None)
        total += len(arrs["t"])
    return have, total


def dumps_compact(obj):
    return json.dumps(obj, separators=(",", ":"), ensure_ascii=False, allow_nan=False)


# ─── Önceki arşivi yayınlanmış siteden indirme ────────────────────────────────
def default_fetch(url, tries=5):
    """
    JSON indirir. 404 -> None (dosya yok). Ağ hatası, 5xx, 403, JSON olmayan 200 yanıtı geçici sayılır,
    yeniden denenir; hâlâ olmazsa PrevFetchError.
    """
    import requests

    last = None
    for i in range(tries):
        try:
            r = requests.get(url, timeout=(15, 60))
            if r.status_code == 404:
                return None
            if r.status_code == 200:
                try:
                    return r.json()
                except ValueError as e:
                    last = e
            else:
                last = RuntimeError(f"HTTP {r.status_code}")
        except requests.RequestException as e:
            last = e
        time.sleep(2 * (i + 1))
    raise PrevFetchError(f"Önceki arşiv indirilemedi: {url}: {last}")


def fetch_previous(base_url, province_ids, fetch=default_fetch, now_utc=None, workers=8,
                   folder="history", valid=valid_doc):
    """
    -> {ilId: belge ya da None}. Adres boşsa hepsi None (arşiv sıfırdan başlar).
    Belge geçersizse (şema bozuk) uyarı verilip None sayılır.
    """
    if not base_url:
        log("Uyarı: HISTORY_PREV_URL boş; önceki arşiv aranmıyor (arşiv sıfırdan başlıyor)")
        return {pid: None for pid in province_ids}
    base = base_url.rstrip("/")
    bust = int((now_utc or dt.datetime.now(dt.timezone.utc)).timestamp())  # CDN önbelleğini atla

    def one(pid):
        doc = fetch(f"{base}/{folder}/{pid}.json?cb={bust}")
        if doc is None:
            return None
        if not valid(doc):
            log(f"Uyarı: {pid}: önceki {folder} dosyası şemaya uymuyor, yok sayıldı")
            return None
        return doc

    with ThreadPoolExecutor(max_workers=workers) as ex:
        results = list(ex.map(one, province_ids))  # PrevFetchError burada yükselir
    return dict(zip(province_ids, results))


# ─── Ana akış ─────────────────────────────────────────────────────────────────
def run(out_dir, prev_url, now_utc=None, fetch=default_fetch):
    now_utc = now_utc or dt.datetime.now(dt.timezone.utc)
    points_dir = os.path.join(out_dir, "points")
    with open(os.path.join(points_dir, "index.json"), encoding="utf8") as f:
        index = json.load(f)
    pids = list(index["provinces"])
    now_hour = local_now_hour(now_utc)
    generated = now_utc.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    prev = fetch_previous(prev_url, pids, fetch=fetch, now_utc=now_utc)
    prev_pts = (fetch_previous(prev_url, pids, fetch=fetch, now_utc=now_utc, folder="points", valid=valid_points)
                if prev_url else {})
    n_prev = sum(1 for d in prev.values() if d is not None)
    log(f"Önceki arşiv: {n_prev}/{len(pids)} il bulundu; şimdi (yerel) {fmt_local(now_hour)}")

    outdir = os.path.join(out_dir, "history")
    shutil.rmtree(outdir, ignore_errors=True)
    os.makedirs(outdir)

    have = total = size = 0
    for pid in pids:
        with open(os.path.join(points_dir, f"{pid}.json"), encoding="utf8") as f:
            pts = json.load(f)
        doc, old = prev[pid], prev_pts.get(pid)
        if old is not None and parse_local(old["start"]) < parse_local(pts["start"]):
            doc = merge_province(doc, old, now_hour, generated)
        doc = merge_province(doc, pts, now_hour, generated)
        h, t = coverage(doc)
        have += h
        total += t
        s = dumps_compact(doc)
        size += len(s.encode("utf8"))
        with open(os.path.join(outdir, f"{pid}.json"), "w", encoding="utf8") as f:
            f.write(s)

    idx = {
        "v": SCHEMA_VERSION,
        "generated": generated,
        "start": fmt_local(window_start(now_hour)),
        "days": KEEP_DAYS,
        "provinces": pids,
        "note": "Saatlik gerçekleşmiş değerler (analiz/ilk saatler); ayrıntı için history.py",
    }
    with open(os.path.join(outdir, "index.json"), "w", encoding="utf8") as f:
        json.dump(idx, f, ensure_ascii=False, indent=2)
    log(f"Tamam: {outdir} | {len(pids)} il, {size / 1e6:.1f} MB ham | "
        f"sıcaklık doluluğu {have}/{total}")


def main():
    try:  # Windows konsollarında Türkçe karakterler bozulmasın
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
    now_env = os.environ.get("HISTORY_NOW", "").strip()
    now_utc = (dt.datetime.strptime(now_env, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.timezone.utc)
               if now_env else None)
    try:
        run(OUT, os.environ.get("HISTORY_PREV_URL", "").strip(), now_utc=now_utc)
    except PrevFetchError as e:
        sys.exit(f"HATA: {e}\nYayın durduruldu: önceki arşiv korunur, sonraki çalışma yeniden dener.")


if __name__ == "__main__":
    main()
