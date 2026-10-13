
import os
import json
import requests
from pathlib import Path
from datetime import datetime, timezone
from openpyxl import load_workbook

URL = "https://borsakaynak.com/api/money-flow"
STATE_FILE = Path("alarm_state.json")
EXCEL_FILE = Path("BIST100_Takip_Hisseleri.xlsx")

# Baslangic esikleri (API tutar birimi milyon TL varsayilir)
MIN_GIRIS_MN = 50.0
MIN_CIKIS_MN = 50.0
MIN_DEGISIM_MN = 20.0

# Gunluk islem tutarina gore baslangic oranlari
NORMAL_ORAN = 5.0
GUCLU_ORAN = 10.0

# Son kayit karsilastirmasinda kabul edilen zaman toleransi
TOLERANS_DK = 7
GEcmis_DK = 180


def takip_listesi_oku():
    if not EXCEL_FILE.exists():
        raise FileNotFoundError(
            f"Takip Excel dosyasi bulunamadi: {EXCEL_FILE}"
        )

    wb = load_workbook(
        EXCEL_FILE, read_only=True, data_only=True
    )

    try:
        if "HISSELERIM" not in wb.sheetnames:
            raise ValueError(
                "Excel icinde HISSELERIM sayfasi bulunamadi."
            )

        ws = wb["HISSELERIM"]
        hisseler = set()

        for row in ws.iter_rows(
            min_col=1, max_col=1, values_only=True
        ):
            if row[0] is None:
                continue

            kod = str(row[0]).strip().upper().replace(".IS", "")

            if kod not in {
                "HISSE", "HİSSE", "HISSE KODU",
                "HİSSE KODU", "KOD"
            } and kod:
                hisseler.add(kod)

        if not hisseler:
            raise ValueError("Excel takip listesi bos.")

        return hisseler

    finally:
        wb.close()


def telegram_gonder(mesaj):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()

    if not token or not chat_id:
        raise RuntimeError("Telegram Secrets eksik.")

    r = requests.post(
        f"https://api.telegram.org/bot{token}/sendMessage",
        json={
            "chat_id": chat_id,
            "text": mesaj,
            "disable_web_page_preview": True
        },
        timeout=25
    )
    r.raise_for_status()

    if not r.json().get("ok"):
        raise RuntimeError("Telegram mesaj gonderilemedi.")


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
        durum = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        durum.setdefault("history", [])
        durum.setdefault("active", [])
        durum.setdefault("last_alert", {})
        return durum
    except (OSError, ValueError):
        return {
            "history": [],
            "active": [],
            "last_alert": {}
        }


def yahoo_gunluk_tutar_mn(kod):
    """Yaklasik gunluk islem tutari: gunluk lot x fiyat."""
    url = (
        "https://query1.finance.yahoo.com/v8/finance/chart/"
        f"{kod}.IS?interval=1d&range=5d"
    )

    try:
        r = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=12
        )
        r.raise_for_status()
        sonuc_listesi = r.json()["chart"]["result"]

        if not sonuc_listesi:
            return None

        sonuc = sonuc_listesi[0]
        meta = sonuc.get("meta", {})
        fiyat = meta.get("regularMarketPrice")
        hacim = meta.get("regularMarketVolume")

        if fiyat is None or hacim is None:
            return None

        return float(fiyat) * float(hacim) / 1_000_000

    except Exception as e:
        print(f"Yahoo veri uyarisi {kod}: {e}")
        return None


def eski_snapshot(history, dakika, simdi):
    hedef = simdi.timestamp() - dakika * 60
    adaylar = []

    for kayit in history:
        try:
            ts = datetime.fromisoformat(
                kayit["time"]
            ).timestamp()
            fark_dk = (simdi.timestamp() - ts) / 60

            if fark_dk > 0 and abs(ts - hedef) <= TOLERANS_DK * 60:
                adaylar.append((abs(ts - hedef), kayit))
        except (KeyError, ValueError, TypeError):
            continue

    if not adaylar:
        return None

    adaylar.sort(key=lambda x: x[0])
    return adaylar[0][1]


def main():
    print("BIST PARA AKISI ALARMI - YENI SURUM")

    simdi = datetime.now(timezone.utc)
    takip = takip_listesi_oku()
    print("Excel takip hisse sayisi:", len(takip))

    r = requests.get(
        URL,
        headers={
            "User-Agent": "Mozilla/5.0",
            "Referer": "https://borsakaynak.com/"
        },
        timeout=25
    )
    print("API HTTP:", r.status_code)
    r.raise_for_status()
    data = r.json()

    if data.get("success") is not True:
        raise RuntimeError("API basari bilgisi dogrulanamadi.")

    if data.get("veriDurdu") is True:
        raise RuntimeError("Kaynak verisi durmus; islem durduruldu.")

    girisler = data.get("inflow")
    cikislar = data.get("outflow")

    if not isinstance(girisler, list) or not isinstance(cikislar, list):
        raise RuntimeError("API giris/cikis listeleri bulunamadi.")

    seans_acik = data.get("seansAcik") is True
    print("Seans acik:", seans_acik)
    print("Para girisi hissesi:", len(girisler))
    print("Para cikisi hissesi:", len(cikislar))

    durum = durum_oku()
    history = durum.get("history", [])
    active_once = set(durum.get("active", []))
    last_alert = durum.get("last_alert", {})

    # API snapshot'ini kaydet.
    giris_map = {}
    cikis_map = {}

    for item in girisler:
        kod = sembol(item)
        tutar = miktar(item)
        if kod and tutar is not None:
            giris_map[kod] = tutar

    for item in cikislar:
        kod = sembol(item)
        tutar = miktar(item)
        if kod and tutar is not None:
            cikis_map[kod] = tutar

    history.append({
        "time": simdi.isoformat(),
        "inflow": giris_map,
        "outflow": cikis_map
    })

    # Eski kayitlari temizle.
    history = [
        h for h in history
        if (simdi - datetime.fromisoformat(h["time"])).total_seconds()
        <= GEcmis_DK * 60
    ]

    onceki30 = eski_snapshot(history[:-1], 30, simdi)
    onceki60 = eski_snapshot(history[:-1], 60, simdi)

    giris_alarmlari = []
    cikis_alarmlari = []
    yeni_active = set()
    kontrol_edilecek = {}

    # Para girisi: sabit esik + gunluk islem tutarina gore oran.
    for item in girisler:
        kod = sembol(item)
        tutar = miktar(item)
        if not kod or tutar is None:
            continue

        anahtar = "IN:" + kod
        gunluk_mn = None
        oran = None

        if tutar >= MIN_GIRIS_MN:
            gunluk_mn = yahoo_gunluk_tutar_mn(kod)
            if gunluk_mn and gunluk_mn > 0:
                oran = 100 * tutar / gunluk_mn

            normal = tutar >= MIN_GIRIS_MN
            guclu = oran is not None and oran >= GUCLU_ORAN

            if normal:
                yeni_active.add(anahtar)

                # Ayni alarm aktif kaldigi surece tekrar yollama.
                if anahtar not in active_once:
                    seviye = "💪 GÜÇLÜ" if guclu else "🟢 NORMAL"
                    oncelik = "⭐ TAKİP HİSSEN" if kod in takip else ""
                    detay = (
                        f"\nGunluk islem tutari: {gunluk_mn:.2f} milyon TL"
                        f"\nAkis/gunluk tutar: %{oran:.2f}"
                    ) if oran is not None else (
                        "\nGunluk hacim karsilastirmasi: veri yok"
                    )

                    giris_alarmlari.append(
                        f"{seviye} PARA GİRİŞ ALARMI {oncelik}\n"
                        f"{kod} - {ad(item)}\n"
                        f"Para akisi: {tutar:.2f} milyon TL"
                        f"{detay}"
                    )

        # Son 30/60 dakika kümülatif akış değişimi.
        for aralik, eski_snapshot_kayit in (
            (30, onceki30), (60, onceki60)
        ):
            if not seans_acik or not eski_snapshot_kayit:
                continue

            eski_tutar = eski_snapshot_kayit.get("inflow", {}).get(kod)
            if eski_tutar is None:
                continue

            artis = tutar - float(eski_tutar)
            delta_key = f"{anahtar}:{aralik}"
            onceki_alarm_zamani = last_alert.get(delta_key)

            izin = True
            if onceki_alarm_zamani:
                try:
                    gecen = (
                        simdi - datetime.fromisoformat(onceki_alarm_zamani)
                    ).total_seconds() / 60
                    izin = gecen >= aralik
                except (ValueError, TypeError):
                    pass

            if artis >= MIN_DEGISIM_MN and izin:
                giris_alarmlari.append(
                    f"⚡ SON {aralik} DAKİKA PARA GİRİŞİ ARTTI\n"
                    f"{kod} - {ad(item)}\n"
                    f"Artış: +{artis:.2f} milyon TL"
                )
                last_alert[delta_key] = simdi.isoformat()

    # Para cikisi.
    for item in cikislar:
        kod = sembol(item)
        tutar = miktar(item)
        if not kod or tutar is None:
            continue

        anahtar = "OUT:" + kod

        if tutar >= MIN_CIKIS_MN:
            yeni_active.add(anahtar)

            if anahtar not in active_once:
                gunluk_mn = yahoo_gunluk_tutar_mn(kod)
                oran = (
                    100 * tutar / gunluk_mn
                    if gunluk_mn and gunluk_mn > 0 else None
                )
                guclu = oran is not None and oran >= GUCLU_ORAN
                seviye = "💪 GÜÇLÜ" if guclu else "🔴 NORMAL"
                oncelik = "⭐ TAKİP HİSSEN" if kod in takip else ""
                detay = (
                    f"\nGunluk islem tutari: {gunluk_mn:.2f} milyon TL"
                    f"\nAkis/gunluk tutar: %{oran:.2f}"
                ) if oran is not None else (
                    "\nGunluk hacim karsilastirmasi: veri yok"
                )

                cikis_alarmlari.append(
                    f"{seviye} PARA ÇIKIŞ ALARMI {oncelik}\n"
                    f"{kod} - {ad(item)}\n"
                    f"Para akisi: {tutar:.2f} milyon TL"
                    f"{detay}"
                )

        for aralik, eski_snapshot_kayit in (
            (30, onceki30), (60, onceki60)
        ):
            if not seans_acik or not eski_snapshot_kayit:
                continue

            eski_tutar = eski_snapshot_kayit.get("outflow", {}).get(kod)
            if eski_tutar is None:
                continue

            artis = tutar - float(eski_tutar)
            delta_key = f"{anahtar}:{aralik}"
            onceki_alarm_zamani = last_alert.get(delta_key)

            izin = True
            if onceki_alarm_zamani:
                try:
                    gecen = (
                        simdi - datetime.fromisoformat(onceki_alarm_zamani)
                    ).total_seconds() / 60
                    izin = gecen >= aralik
                except (ValueError, TypeError):
                    pass

            if artis >= MIN_DEGISIM_MN and izin:
                cikis_alarmlari.append(
                    f"⚡ SON {aralik} DAKİKA PARA ÇIKIŞI ARTTI\n"
                    f"{kod} - {ad(item)}\n"
                    f"Artış: +{artis:.2f} milyon TL"
                )
                last_alert[delta_key] = simdi.isoformat()

    mesaj_bolumleri = []

    if giris_alarmlari:
        mesaj_bolumleri.append(
            "🟢 PARA GİRİŞ ALARMI\n\n"
            + "\n\n".join(giris_alarmlari)
        )

    if cikis_alarmlari:
        mesaj_bolumleri.append(
            "🔴 PARA ÇIKIŞ ALARMI\n\n"
            + "\n\n".join(cikis_alarmlari)
        )

    print("Giris alarmi:", len(giris_alarmlari))
    print("Cikis alarmi:", len(cikis_alarmlari))

    if mesaj_bolumleri:
        telegram_gonder(
            "📊 BIST PARA AKIŞI RAPORU\n\n"
            + "\n\n━━━━━━━━━━━━\n\n".join(mesaj_bolumleri)
        )
        print("Telegram mesaji gonderildi.")
    else:
        print("Yeni alarm yok; Telegram mesaji gonderilmedi.")

    yeni_durum = {
        "history": history,
        "active": sorted(yeni_active),
        "last_alert": last_alert
    }

    STATE_FILE.write_text(
        json.dumps(yeni_durum, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )

    print("Durum dosyasi yazildi.")
    print("ALARM KONTROLU TAMAMLANDI")


if __name__ == "__main__":
    main()
