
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
    meta = sonuc.get("meta", {})
    mumlar = sonuc["indicators"]["quote"][0]
    zamanlar = sonuc.get("timestamp", [])
    fiyatlar = mumlar.get("close", [])
    hacimler = mumlar.get("volume", [])

    print("Hisse: ISCTR")
    print("Borsa saat dilimi:", meta.get("exchangeTimezoneName"))
    print("Son fiyat:", meta.get("regularMarketPrice"))
    print("Gunluk hacim (lot):", meta.get("regularMarketVolume"))
    print("Gelen mum sayisi:", len(zamanlar))

    if zamanlar:
        son_zaman = datetime.fromtimestamp(
            zamanlar[-1], timezone.utc
        )
        print("Son mum UTC:", son_zaman.isoformat())

    simdi = datetime.now(timezone.utc)
    print("Sunucu UTC:", simdi.isoformat())

    for aralik in (30, 60):
        toplam = 0
        sayi = 0

        for zaman, fiyat, hacim in zip(
            zamanlar, fiyatlar, hacimler
        ):
            if fiyat is None or hacim is None:
                continue

            dakika = (
                simdi.timestamp() - zaman
            ) / 60

            if 0 <= dakika <= aralik:
                toplam += hacim
                sayi += 1

        print(f"{aralik} dakika hacmi (lot):", toplam)
        print(f"{aralik} dk mum sayisi:", sayi)

    print("VERI TESTI TAMAMLANDI")

except Exception as e:
    print("TEST HATASI:", repr(e))
