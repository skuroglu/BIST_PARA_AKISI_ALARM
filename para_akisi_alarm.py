
import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin

URL = "https://borsakaynak.com/"
HEADERS = {"User-Agent": "Mozilla/5.0"}

def show_context(text, keyword, limit=4, radius=700):
    start = 0
    found = 0

    while found < limit:
        pos = text.casefold().find(keyword.casefold(), start)
        if pos < 0:
            break

        print(f"\n--- {keyword} | konum {pos} ---")
        print(text[max(0, pos-radius):pos+radius].replace("\n", " ")[:1400])

        start = pos + len(keyword)
        found += 1

    if found == 0:
        print(f"{keyword}: bulunamadi")

def main():
    s = requests.Session()
    s.headers.update(HEADERS)

    r = s.get(URL, timeout=25)
    r.raise_for_status()
    html = r.text
    soup = BeautifulSoup(html, "html.parser")

    print("ANA SAYFA HTTP:", r.status_code)
    print("HTML BOYUTU:", len(html))

    for key in [
        "const donustur",
        "akisApiData",
        "j.inflow",
        "fetch(",
        "XMLHttpRequest",
        "inflow:",
        "outflow:",
        "akis-inflow"
    ]:
        show_context(html, key)

    print("\n--- SCRIPT DOSYALARI ---")
    for tag in soup.find_all("script", src=True):
        src = urljoin(URL, tag["src"])
        print("\nSCRIPT:", src)

        if "canli-hareket" in src.casefold():
            try:
                js = s.get(src, timeout=25)
                print("SCRIPT HTTP:", js.status_code)
                show_context(js.text, "fetch(")
                show_context(js.text, "inflow")
                show_context(js.text, "outflow")
                show_context(js.text, "/api/")
            except Exception as e:
                print("SCRIPT HATASI:", repr(e))

    print("\nTEST BITTI; TELEGRAM MESAJI GONDERILMEDI.")

if __name__ == "__main__":
    main()
