
import requests
from datetime import datetime
from zoneinfo import ZoneInfo

URL = "https://borsakaynak.com/"

def main():
    print("BIST PARA AKISI - BAGLANTI TESTI")
    print("Saat:", datetime.now(ZoneInfo("Europe/Istanbul")).strftime("%d.%m.%Y %H:%M:%S"))

    try:
        response = requests.get(
            URL,
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=20
        )
        print("HTTP durumu:", response.status_code)
        print("Sayfa boyutu:", len(response.text), "karakter")

        if response.ok:
            print("Sayfa basligi icin kontrol:", "<title" in response.text.lower())
            print("BorsaKaynak sayfasina erisim BASARILI.")
            print("Bu test henuz para akisi verilerini cikartmaz.")
        else:
            print("Sayfaya erisim basarisiz.")

    except Exception as exc:
        print("BAGLANTI HATASI:", repr(exc))
        raise

if __name__ == "__main__":
    main()
