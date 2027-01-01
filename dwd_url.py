"""DWD ICON-EU dosya adresleri. Bağımsız durur ki yeni_veri.py paket kurmadan kullanabilsin."""

BASE = "https://opendata.dwd.de/weather/nwp/v1/m/icon-eu/p"


def file_url(run, name, step):
    """DWD ICON-EU v1 GRIB2 dosya adresi (`run`: UTC datetime, `name`: büyük harfli ad)."""
    return f"{BASE}/{name}/r/{run:%Y-%m-%dT%H}%3A00/s/PT{int(step):03d}H00M.grib2"
