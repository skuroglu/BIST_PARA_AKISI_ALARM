
import requests
from bs4 import BeautifulSoup
from urllib.parse import urljoin

URL = "https://borsakaynak.com/"
HEADERS = {"User-Agent": "Mozilla/5.0"}

def inspect(label, text):
    print(f"\n--- {label} ---")
    for key in ["inflow", "outflow", "fetch(", "api/", "akis-inflow",
                "akis-outflow", "setInterval", "XMLHttpRequest"]:
        start = 0
        count = 0
        while True:
            pos = text.casefold().find(key.casefold(), start)
            if pos < 0:
                break
            print(f"\n[{key}]")
            print(text[max(0, pos-250):pos+500].replace("\n", " ")[:750])
            start = pos + len(key)
            count += 1
            if count >= 2:
                break

def main():
    session = requests.Session()
    session.headers.update(HEADERS)

    response = session.get(URL, timeout=25)
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "html.parser")

    inspect("ANA HTML", response.text)

    for script in soup.find_all("script", src=True):
        src = urljoin(URL, script["src"])
        if "canli-hareket" not in src.casefold():
            continue

        print("\nSCRIPT ADRESI:", src)
        try:
            r = session.get(src, timeout=25)
            print("SCRIPT HTTP:", r.status_code)
            r.raise_for_status()
            inspect("CANLI HAREKET JAVASCRIPT", r.text)
        except Exception as exc:
            print("SCRIPT OKUMA HATASI:", repr(exc))

    print("\nINCELEME BITTI; HENUZ ALARM GONDERILMEDI.")

if __name__ == "__main__":
    main()
