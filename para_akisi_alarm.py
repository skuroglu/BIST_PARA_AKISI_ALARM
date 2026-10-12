
import requests
from bs4 import BeautifulSoup
from datetime import datetime
from zoneinfo import ZoneInfo

URL = "https://borsakaynak.com/"

def main():
    print("BIST PARA AKISI - VERI OKUMA TESTI")
    print("Saat:", datetime.now(ZoneInfo("Europe/Istanbul")).strftime("%d.%m.%Y %H:%M:%S"))

    response = requests.get(
        URL,
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=25
    )
    print("HTTP:", response.status_code)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")

    print("Sayfa basligi:", soup.title.get_text(" ", strip=True) if soup.title else "Bulunamadi")

    # Sayfadaki tablo satirlarini kontrol et
    rows = soup.find_all("tr")
    print("HTML tablo satiri sayisi:", len(rows))

    for row in rows[:15]:
        text = row.get_text(" | ", strip=True)
        if text:
            print("TABLO:", text[:300])

    # Para akisiyla ilgili metinleri ara
    page_text = soup.get_text(" ", strip=True)
    for keyword in ["Para Girişi", "Para Çıkışı", "Milyon TL", "SAHOL", "ASELS"]:
        print(f"'{keyword}' bulundu:", keyword.casefold() in page_text.casefold())

    print("TEST TAMAMLANDI - Henuz Telegram mesaji gonderilmedi.")

if __name__ == "__main__":
    main()
