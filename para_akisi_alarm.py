
import os
import json
import requests
from pathlib import Path
from datetime import datetime, timezone

URL = "https://borsakaynak.com/api/money-flow"
STATE_FILE = Path("alarm_state.json")

TAKIP_LISTESI = {
    "TOASO", "TATGD", "GWIND", "BERA", "REEDR",
    "BANVT", "BFREN", "ALFAS", "SMART"
}

GIRIS_ESIGI = 50.0
CIKIS_ESIGI = 50.0
GIRIS_ARTIS_ESIGI = 20.0


def telegram_gonder(mesaj):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

    if not token or not chat_id:
        raise RuntimeError("Telegram Secrets eksik.")

    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={"chat_id": chat_id, "text": mesaj},
        timeout=25
    )
    r.raise_for_status()

    sonuc = r.json()
    if not sonuc.get("ok"):
        raise RuntimeError(str(sonuc))


def miktar(item):
    for alan in ("tutar", "amount", "value"):
        try:
            return float(item[alan])
        except (KeyError, TypeError, ValueError):
            pass
    return None


def sembol(item):
    return str(
        item.get("sem") or item.get("symbol") or item.get("kod") or ""
    ).strip().upper()


def ad(item):
    return str(item.get("ad") or item.get("name") or sembol(item))


def durum_oku():
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"inflow": {}, "active": [], "checked_at": None}


def main():
    print("BIST PARA AKISI ALARMI")
    simdi = datetime.now(timezone.utc)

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
    if data.get("success") is not True:
        raise RuntimeError("API basari bilgisi dogrulanamadi.")

    if data.get("veriDurdu") is True:
        raise RuntimeError("Kaynak verisi durmus; alarm uretilmedi.")

    girisler = data.get("inflow")
    cikislar = data.get("outflow")

    if not isinstance(girisler, list) or not isinstance(cikislar, list):
        raise RuntimeError("API giris/cikis listeleri bulunamadi.")

    print("Para girisi hissesi:", len(girisler))
    print("Para cikisi hissesi:", len(cikislar))

    eski = durum_oku()
    onceki_giris = eski.get("inflow", {})
    onceki_aktif = set(eski.get("active", []))

    onceki_zaman = eski.get("checked_at")
    karsilastir = False
    if onceki_zaman:
        try:
            onceki_dt = datetime.fromisoformat(onceki_zaman)
            sure = (simdi - onceki_dt).total_seconds()
            karsilastir = 180 <= sure <= 600
        except (ValueError, TypeError):
            pass

    yeni_aktif = set()
    alarmlar = []
    yeni_giris = {}

    for item in girisler:
        kod = sembol(item)
        tutar = miktar(item)
        if not kod or tutar is None:
            continue

        yeni_giris[kod] = tutar
        anahtar = "IN:" + kod

        if tutar >= GIRIS_ESIGI:
            yeni_aktif.add(anahtar)
            if anahtar not in onceki_aktif:
                alarmlar.append(
                    f"🟢 PARA GİRİŞİ\n{kod} - {ad(item)}\n"
                    f"Tutar: {tutar:.2f} milyon TL"
                )

        if karsilastir and kod in onceki_giris:
            try:
                artis = tutar - float(onceki_giris[kod])
            except (ValueError, TypeError):
                artis = 0

            if artis >= GIRIS_ARTIS_ESIGI:
                alarmlar.append(
                    f"⚡ PARA GİRİŞİ ARTTI\n{kod} - {ad(item)}\n"
                    f"Artış: +{artis:.2f} milyon TL"
                )

    for item in cikislar:
        kod = sembol(item)
        tutar = miktar(item)
        if not kod or tutar is None:
            continue

        anahtar = "OUT:" + kod
        if tutar >= CIKIS_ESIGI:
            yeni_aktif.add(anahtar)
            if anahtar not in onceki_aktif:
                oncelik = kod in TAKIP_LISTESI
                baslik = (
                    "🚨 ÖNCELİKLİ TAKİP HİSSESİ - PARA ÇIKIŞI"
                    if oncelik else "🔴 PARA ÇIKIŞI"
                )
                alarmlar.append(
                    f"{baslik}\n{kod} - {ad(item)}\n"
                    f"Çıkış: {tutar:.2f} milyon TL"
                )

    print("Yeni alarm sayisi:", len(alarmlar))

    # Alarm gonderimi basarisiz olursa durum dosyasini guncelleme.
    if alarmlar:
        telegram_gonder("📊 BIST PARA AKIŞI ALARMI\n\n" + "\n\n".join(alarmlar))
        print("Telegram alarmi gonderildi.")
    else:
        print("Yeni esik asimi yok; mesaj gonderilmedi.")

    yeni_durum = {
        "checked_at": simdi.isoformat(),
        "inflow": yeni_giris,
        "active": sorted(yeni_aktif)
    }
    STATE_FILE.write_text(
        json.dumps(yeni_durum, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )

    print("Durum dosyasi yazildi.")
    print("ALARM KONTROLU TAMAMLANDI")


if __name__ == "__main__":
    main()
