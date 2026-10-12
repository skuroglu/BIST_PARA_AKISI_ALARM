
import requests
from datetime import datetime
from zoneinfo import ZoneInfo

URL = "https://borsakaynak.com/api/money-flow"

def main():
    print("BIST PARA AKISI - API TESTI")
    print("Kontrol saati:", datetime.now(
        ZoneInfo("Europe/Istanbul")
    ).strftime("%d.%m.%Y %H:%M:%S"))

    try:
        r = requests.get(
            URL,
            headers={
                "User-Agent": "Mozilla/5.0",
                "Referer": "https://borsakaynak.com/"
            },
            timeout=25
        )

        print("HTTP:", r.status_code)
        r.raise_for_status()

        data = r.json()
        print("JSON geldi: Evet")
        print("Basarili alan:", data.get("success"))
        print("Alanlar:", list(data.keys()))
        print("Kaynak zamani:", data.get("kaynakZamaniUtc"))
        print("Snapshot zamani:", data.get("snapshotAtUtc"))
        print("Veri durdu:", data.get("veriDurdu"))

        for key, label in [
            ("inflow", "PARA GIRISI"),
            ("outflow", "PARA CIKISI")
        ]:
            rows = data.get(key, [])
            print(f"\n--- {label}: {len(rows)} hisse ---")

            for item in rows[:5]:
                print(
                    item.get("sem"),
                    "|", item.get("ad"),
                    "| Tutar (M TL):", item.get("tutar"),
                    "| Degisim (%):", item.get("farkP")
                )

        if data.get("success") and data.get("inflow") is not None and data.get("outflow") is not None:
            print("\nAPI VERI TESTI BASARILI")
        else:
            print("\nAPI yanit verdi ancak veri alanlari dogrulanamadi")

    except Exception as exc:
        print("API TEST HATASI:", repr(exc))
        raise

if __name__ == "__main__":
    main()
