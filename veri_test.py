
import requests
from datetime import datetime, timezone

URL = (
    "https://query1.finance.yahoo.com/v8/finance/chart/"
    "ISCTR.IS?interval=5m&range=1d"
)

try:
    r = requests.get(
        URL,
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=20
    )
    print("HTTP:", r.status_code)
    r.raise_for_status()

    sonuc = r.json()["chart"]["result"][0]
    mumlar = sonuc["indicators"]["quote"][0]
    zamanlar = sonuc.get("timestamp", [])

    fiyatlar = mumlar.get("close", [])
    hacimler = mumlar.get("volume", [])

    simdi = datetime.now(timezone.utc).timestamp()

    hacim30 = 0
    hacim60 = 0
    gecerli30 = 0
    gecerli60 = 0

    for zaman, fiyat, hacim in zip(
        zamanlar, fiyatlar, hacimler
    ):
        if fiyat is None or hacim is None:
            continue

        dakika = (simdi - zaman) / 60

        if 0 <= dakika <= 30:
            hacim30 += hacim
            gecerli30 += 1

        if 0 <= dakika <= 60:
            hacim60 += hacim
            gecerli60 += 1

    meta = sonuc.get("meta", {})
    gunluk_lot = meta.get("regularMarketVolume")

    print("Hisse: ISCTR")
    print("Son fiyat:", fiyatlar[-1] if fiyatlar else None)
    print("30 dakika hacmi (lot):", hacim30)
    print("30 dk veri sayisi:", gecerli30)
    print("60 dakika hacmi (lot):", hacim60)
    print("60 dk veri sayisi:", gecerli60)
    print("Gunluk hacim (lot):", gunluk_lot)
    print("VERI TESTI TAMAMLANDI")

except Exception as e:
    print("TEST HATASI:", e)
