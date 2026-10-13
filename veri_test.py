
import requests

url = (
    "https://query1.finance.yahoo.com/v8/finance/chart/"
    "ISCTR.IS?interval=5m&range=1d"
)

try:
    r = requests.get(
        url,
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=20
    )
    print("HTTP:", r.status_code)
    r.raise_for_status()

    data = r.json()["chart"]["result"]

    if not data:
        print("VERI YOK")
    else:
        sonuc = data[0]
        mumlar = sonuc["indicators"]["quote"][0]
        print("Hisse: ISCTR")
        print("Son fiyat:", mumlar["close"][-1])
        print("Son 5 dk hacim:", mumlar["volume"][-1])
        print("Günlük hacim:", sonuc["meta"].get("regularMarketVolume"))
        print("VERI TESTI TAMAMLANDI")

except Exception as e:
    print("TEST HATASI:", e)
