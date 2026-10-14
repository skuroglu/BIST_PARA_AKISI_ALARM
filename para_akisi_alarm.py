import os
import json
import requests
from pathlib import Path
from datetime import datetime, timezone
from openpyxl import load_workbook

URL = "https://borsakaynak.com/api/money-flow"
STATE_FILE = Path("alarm_state.json")
EXCEL_FILE = Path("BIST100_Takip_Hisseleri.xlsx")

# Kaynaktaki tutar degerleri milyon TL olarak ele alinir.
MIN_GIRIS_MN = 50.0
MIN_CIKIS_MN = 50.0
MIN_DEGISIM_MN = 20.0
GUCLU_ORAN = 10.0

# 30 dk hedefi icin 20-40 dk; 60 dk hedefi icin 45-75 dk onceki kayit aranir.
PENCERELER = {30: (20, 40), 60: (45, 75)}
GEcmis_DK = 180
MAX_HISSE_BLOK = 5


def takip_listesi_oku():
    if not EXCEL_FILE.exists():
        raise FileNotFoundError(f"Takip Excel dosyasi bulunamadi: {EXCEL_FILE}")
    wb = load_workbook(EXCEL_FILE, read_only=True, data_only=True)
    try:
        if "HISSELERIM" not in wb.sheetnames:
            raise ValueError("Excel icinde HISSELERIM sayfasi bulunamadi.")
        ws = wb["HISSELERIM"]
        hisseler = set()
        for row in ws.iter_rows(min_col=1, max_col=1, values_only=True):
            if row[0] is None:
                continue
            kod = str(row[0]).strip().upper().replace(".IS", "")
            if kod and kod not in {"HISSE", "HİSSE", "HISSE KODU", "HİSSE KODU", "KOD"}:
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
        json={"chat_id": chat_id, "text": mesaj, "disable_web_page_preview": True},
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
            continue
    return None


def sembol(item):
    return str(item.get("sem") or item.get("symbol") or item.get("kod") or "").strip().upper()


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
        return {"history": [], "active": [], "last_alert": {}}


def yahoo_gunluk_tutar_mn(kod):
    """Yahoo verisinden yaklasik gunluk islem tutari: fiyat x gunluk hacim."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{kod}.IS?interval=1d&range=5d"
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=12)
        r.raise_for_status()
        results = r.json()["chart"]["result"]
        if not results:
            return None
        meta = results[0].get("meta", {})
        fiyat = meta.get("regularMarketPrice")
        hacim = meta.get("regularMarketVolume")
        if fiyat is None or hacim is None:
            return None
        return float(fiyat) * float(hacim) / 1_000_000
    except Exception as e:
        print(f"Yahoo veri uyarisi {kod}: {e}")
        return None


def eski_snapshot(history, dakika, simdi):
    alt, ust = PENCERELER[dakika]
    adaylar = []
    for kayit in history:
        try:
            ts = datetime.fromisoformat(kayit["time"]).timestamp()
            yas_dk = (simdi.timestamp() - ts) / 60
            if alt <= yas_dk <= ust:
                adaylar.append((abs(yas_dk - dakika), kayit))
        except (KeyError, ValueError, TypeError):
            continue
    if not adaylar:
        return None
    adaylar.sort(key=lambda x: x[0])
    return adaylar[0][1]


def alarm_izni(last_alert, anahtar, aralik, simdi):
    onceki = last_alert.get(anahtar)
    if not onceki:
        return True
    try:
        gecen = (simdi - datetime.fromisoformat(onceki)).total_seconds() / 60
        return gecen >= aralik
    except (ValueError, TypeError):
        return True


def main():
    print("BIST PARA AKISI ALARMI - GRUPLU RAPOR")
    simdi = datetime.now(timezone.utc)
    takip = takip_listesi_oku()
    print("Excel takip hisse sayisi:", len(takip))

    r = requests.get(
        URL,
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://borsakaynak.com/"},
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

    giris_map, cikis_map, giris_itemleri, cikis_itemleri = {}, {}, {}, {}
    for item in girisler:
        kod, tutar = sembol(item), miktar(item)
        if kod and tutar is not None:
            giris_map[kod], giris_itemleri[kod] = tutar, item
    for item in cikislar:
        kod, tutar = sembol(item), miktar(item)
        if kod and tutar is not None:
            cikis_map[kod], cikis_itemleri[kod] = tutar, item

    # Karsilastirma, mevcut snapshot history'ye eklenmeden once yapilir.
    onceki30 = eski_snapshot(history, 30, simdi) if seans_acik else None
    onceki60 = eski_snapshot(history, 60, simdi) if seans_acik else None
    print("30 dk icin uygun eski kayit:", "var" if onceki30 else "yok")
    print("60 dk icin uygun eski kayit:", "var" if onceki60 else "yok")

    history.append({"time": simdi.isoformat(), "inflow": giris_map, "outflow": cikis_map})
    temiz_history = []
    for h in history:
        try:
            yas = (simdi - datetime.fromisoformat(h["time"])).total_seconds()
            if 0 <= yas <= GEcmis_DK * 60:
                temiz_history.append(h)
        except (KeyError, ValueError, TypeError):
            continue
    history = temiz_history

    giris_detay, cikis_detay, yeni_active = {}, {}, set()

    for kod, tutar in giris_map.items():
        item = giris_itemleri[kod]
        anahtar = "IN:" + kod
        detaylar = []

        if tutar >= MIN_GIRIS_MN:
            yeni_active.add(anahtar)
            if anahtar not in active_once:
                gunluk_mn = yahoo_gunluk_tutar_mn(kod)
                oran = 100 * tutar / gunluk_mn if gunluk_mn and gunluk_mn > 0 else None
                seviye = "💪 GÜÇLÜ PARA GİRİŞİ" if oran is not None and oran >= GUCLU_ORAN else "🟢 PARA GİRİŞİ"
                ek = f"{seviye} · Güncel akış: {tutar:.2f} M TL"
                if kod in takip:
                    ek += " · ⭐ TAKİP HİSSEN"
                if oran is not None:
                    ek += f" · Akış/günlük işlem tutarı: %{oran:.1f}"
                detaylar.append(ek)

        for aralik, eski in ((30, onceki30), (60, onceki60)):
            if eski is None:
                continue
            eski_tutar = eski.get("inflow", {}).get(kod)
            if eski_tutar is None:
                continue
            artis = tutar - float(eski_tutar)
            delta_key = f"{anahtar}:{aralik}"
            if artis >= MIN_DEGISIM_MN and alarm_izni(last_alert, delta_key, aralik, simdi):
                detaylar.append(f"{aralik} dk: +{artis:.2f} M TL giriş")
                last_alert[delta_key] = simdi.isoformat()

        if detaylar:
            giris_detay[kod] = (tutar, ad(item), detaylar, kod in takip)

    for kod, tutar in cikis_map.items():
        item = cikis_itemleri[kod]
        anahtar = "OUT:" + kod
        detaylar = []

        if tutar >= MIN_CIKIS_MN:
            yeni_active.add(anahtar)
            if anahtar not in active_once:
                gunluk_mn = yahoo_gunluk_tutar_mn(kod)
                oran = 100 * tutar / gunluk_mn if gunluk_mn and gunluk_mn > 0 else None
                seviye = "💪 GÜÇLÜ PARA ÇIKIŞI" if oran is not None and oran >= GUCLU_ORAN else "🔴 PARA ÇIKIŞI"
                ek = f"{seviye} · Güncel akış: {tutar:.2f} M TL"
                if kod in takip:
                    ek += " · ⭐ TAKİP HİSSEN"
                if oran is not None:
                    ek += f" · Akış/günlük işlem tutarı: %{oran:.1f}"
                detaylar.append(ek)

        for aralik, eski in ((30, onceki30), (60, onceki60)):
            if eski is None:
                continue
            eski_tutar = eski.get("outflow", {}).get(kod)
            if eski_tutar is None:
                continue
            artis = tutar - float(eski_tutar)
            delta_key = f"{anahtar}:{aralik}"
            if artis >= MIN_DEGISIM_MN and alarm_izni(last_alert, delta_key, aralik, simdi):
                detaylar.append(f"{aralik} dk: +{artis:.2f} M TL çıkış")
                last_alert[delta_key] = simdi.isoformat()

        if detaylar:
            cikis_detay[kod] = (tutar, ad(item), detaylar, kod in takip)

    def bolum_yaz(baslik, kayitlar):
        if not kayitlar:
            return ""
        sirali = sorted(kayitlar.items(), key=lambda kv: (not kv[1][3], -kv[1][0]))[:MAX_HISSE_BLOK]
        satirlar = [baslik]
        for kod, (_, hisse_adi, detaylar, takipte) in sirali:
            yildiz = " ⭐" if takipte else ""
            satirlar.append(f"\n{kod} - {hisse_adi}{yildiz}\n" + "\n".join(f"  • {d}" for d in detaylar))
        if len(kayitlar) > MAX_HISSE_BLOK:
            satirlar.append(f"\n… ve {len(kayitlar) - MAX_HISSE_BLOK} diğer alarm")
        return "\n".join(satirlar)

    bolumler = []
    giris_bolum = bolum_yaz("🟢 PARA GİRİŞİ", giris_detay)
    cikis_bolum = bolum_yaz("🔴 PARA ÇIKIŞI", cikis_detay)
    if giris_bolum:
        bolumler.append(giris_bolum)
    if cikis_bolum:
        bolumler.append(cikis_bolum)

    print("Giris alarmi:", len(giris_detay))
    print("Cikis alarmi:", len(cikis_detay))
    if bolumler:
        telegram_gonder("📊 BIST PARA AKIŞI\n\n" + "\n\n━━━━━━━━━━━━\n\n".join(bolumler))
        print("Telegram mesaji gonderildi.")
    else:
        print("Yeni alarm yok; Telegram mesaji gonderilmedi.")

    yeni_durum = {"history": history, "active": sorted(yeni_active), "last_alert": last_alert}
    STATE_FILE.write_text(json.dumps(yeni_durum, ensure_ascii=False, indent=2), encoding="utf-8")
    print("Durum dosyasi yazildi.")
    print("ALARM KONTROLU TAMAMLANDI")


if __name__ == "__main__":
    main()
