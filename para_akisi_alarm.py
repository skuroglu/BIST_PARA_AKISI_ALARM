
import requests
from bs4 import BeautifulSoup

URL = "https://borsakaynak.com/"

def main():
    response = requests.get(
        URL,
        headers={"User-Agent": "Mozilla/5.0"},
        timeout=25
    )
    response.raise_for_status()

    html = response.text
    soup = BeautifulSoup(html, "html.parser")

    print("HTTP:", response.status_code)
    print("SAYFA:", soup.title.get_text(" ", strip=True) if soup.title else "Yok")

    print("\n--- PARA AKISI IFADELERININ HTML ICINDEKI YERI ---")
    for keyword in ["Para Girişi", "Para Çıkışı", "Milyon TL", "SAHOL", "ASELS"]:
        positions = []
        start = 0
        while True:
            pos = html.casefold().find(keyword.casefold(), start)
            if pos < 0:
                break
            positions.append(pos)
            start = pos + len(keyword)
            if len(positions) >= 5:
                break

        print(f"\n{keyword}: {len(positions)} eslesme")
        for pos in positions[:3]:
            print(html[max(0, pos-180):pos+300].replace("\n", " ")[:480])

    print("\n--- SAYFANIN SCRIPT KAYNAKLARI ---")
    for script in soup.find_all("script", src=True):
        print(script.get("src"))

    print("\n--- PARA AKISI ILE ILGILI LINKLER ---")
    for link in soup.find_all("a", href=True):
        text = link.get_text(" ", strip=True)
        href = link.get("href", "")
        if any(word in (text + " " + href).casefold()
               for word in ["para", "akış", "akis", "radar"]):
            print(text[:100], "|", href)

    print("\nINCELEME TAMAMLANDI")

if __name__ == "__main__":
    main()
