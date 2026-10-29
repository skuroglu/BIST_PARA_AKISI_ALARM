import os
import json
import requests
from pathlib import Path
from datetime import datetime, timezone, time
from zoneinfo import ZoneInfo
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

# Borsa Istanbul 2026 resmi tatilleri (Pay Piyasasi).
# Yil degistikce bu takvim guncellenmelidir.
BIST_TATIL_GUNLERI = {
    "2026-01-01",
    "2026-03-19", "2026-03-20", "2026-03-21", "2026-03-22",
    "2026-04-23", "2026-05-01", "2026-05-19",
    "2026-05-26", "2026-05-27", "2026-05-28", "2026-05-29", "2026-05-30",
    "2026-07-15", "2026-08-30", "2026-10-29",
}
# Yari gun seanslari: normalde 13:00'te biter.
BIST_YARIM_GUNLERI = {"2026-03-19", "2026-05-26", "2026-10-28"}
TURKIYE = ZoneInfo("Europe/Istanbul")


def seans_kontrolu(simdi_utc):
    """Piyasa kapaliysa API'ye gitmeden alarmi sonlandirir."""
    yerel = simdi_utc.astimezone(TURKIYE)
    tarih = yerel.date().isoformat()
    if yerel.weekday() >= 5:
        return False, f"Hafta sonu ({yerel:%d.%m.%Y}); alarm calistirilmadi."
    if tarih in BIST_TATIL_GUNLERI:
        return False, f"BIST resmi tatil ({yerel:%d.%m.%Y}); alarm calistirilmadi."
    kapanis = time(13, 0) if tarih in BIST_YARIM_GUNLERI else time(18, 0)
    if yerel.time().replace(tzinfo=None) < time(10, 0) or yerel.time().replace(tzinfo=None) >= kapanis:
        return False, f"Seans saati disi ({yerel:%d.%m.%Y %H:%M}); alarm calistirilmadi."
    return True, f"Seans kontrolu uygun ({yerel:%d.%m.%Y %H:%M})."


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


def yahoo_piyasa_verisi(kod):
    """Yahoo Finance'tan gunluk fiyat degisimi ve yaklasik hacim teyidi."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{kod}.IS?interval=1d&range=10d"
    try:
        r = requests.get(url, headers={"User-Agent": "Mozilla/5.0"}, timeout=12)
        r.raise_for_status()
        results = r.json().get("chart", {}).get("result") or []
        if not results:
            return None
        result = results[0]
        meta = result.get("meta", {})
        fiyat = meta.get("regularMarketPrice")
        onceki_kapanis = meta.get("chartPreviousClose") or meta.get("previousClose")
        gunluk_yuzde = None
        if fiyat is not None and onceki_kapanis:
            gunluk_yuzde = (float(fiyat) / float(onceki_kapanis) - 1) * 100

        quote = (result.get("indicators", {}).get("quote") or [{}])[0]
        hacimler = [float(v) for v in (quote.get("volume") or []) if v is not None and float(v) > 0]
        hacim_oran = None
        # Son hacim devam eden seansa ait olabilir; onceki tamamlanmis gunlerin ortalamasi ile karsilastirilir.
        if len(hacimler) >= 3:
            onceki_hacimler = hacimler[:-1][-5:]
            ort = sum(onceki_hacimler) / len(onceki_hacimler) if onceki_hacimler else 0
            if ort > 0:
                hacim_oran = hacimler[-1] / ort
        return {"price": float(fiyat) if fiyat is not None else None,
                "daily_pct": gunluk_yuzde, "volume_ratio": hacim_oran}
    except Exception as e:
        print(f"Yahoo piyasa verisi uyarisi {kod}: {e}")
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
    print("BIST PARA AKISI ALARMI - DEVAMLILIK VE FIYAT TEYIDI")
    simdi = datetime.now(timezone.utc)
    calis, neden = seans_kontrolu(simdi)
    print(neden)
    if not calis:
        print("Telegram mesaji gonderilmedi; API ve eski veriler kontrol edilmedi.")
        return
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
    if not seans_acik:
        print("API seansi kapali bildiriyor; eski verilerle alarm uretilmedi.")
        return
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

    onceki_history = list(history)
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
    onceki_snapshot = onceki_history[-1] if onceki_history else None

    # Ilk sinyal icin devamli para akisi ve pozitif fiyat teyidi aranir.
    # Ayni olumlu durum surerken tekrar mesaj gonderilmez.
    def onceki_akis_kontrol(kod, yon):
        if len(onceki_history) < 2:
            return False
        oncekiler = onceki_history[-2:]
        if len(oncekiler) < 2:
            return False
        alan = "inflow" if yon == "IN" else "outflow"
        degerler = []
        for snap in oncekiler:
            v = snap.get(alan, {}).get(kod)
            if v is None:
                return False
            degerler.append(float(v))
        return all(v >= MIN_GIRIS_MN for v in degerler) if yon == "IN" else all(v >= MIN_CIKIS_MN for v in degerler)

    # API listelerinde sadece gorunen hisseler bulunabildigi icin eksik semboller sifir kabul edilmez.
    piyasa_cache = {}
    def piyasa(kod):
        if kod not in piyasa_cache:
            piyasa_cache[kod] = yahoo_piyasa_verisi(kod)
        return piyasa_cache[kod]

    for kod, tutar in giris_map.items():
        item = giris_itemleri[kod]
        anahtar = "IN:" + kod
        if tutar < MIN_GIRIS_MN:
            continue
        # 30/60 dakika akisi gucleniyorsa veya iki onceki snapshot'ta da akim varsa devamlilik kabul edilir.
        akis_artisi = False
        artislar = []
        for aralik, eski in ((30, onceki30), (60, onceki60)):
            if eski is not None and eski.get("inflow", {}).get(kod) is not None:
                artis = tutar - float(eski["inflow"][kod])
                if artis >= MIN_DEGISIM_MN:
                    akis_artisi = True
                    artislar.append(f"{aralik} dk akış: +{artis:.1f} M TL")
        devam = onceki_akis_kontrol(kod, "IN")
        piy = piyasa(kod)
        yuzde = piy.get("daily_pct") if piy else None
        hacim_oran = piy.get("volume_ratio") if piy else None
        fiyat_olumlu = yuzde is not None and yuzde > 0
        hacim_destek = hacim_oran is not None and hacim_oran >= 1.0
        # Bildirim icin akisin surekliligi/artisi ve pozitif gunluk fiyat teyidi birlikte aranir.
        uygun = (devam or akis_artisi) and fiyat_olumlu
        if not uygun or anahtar in active_once:
            continue
        yeni_active.add(anahtar)
        detaylar = ["🟢 Para akışı pozitif ve devamlı"]
        detaylar.append(f"Günlük değişim: {'+' if yuzde >= 0 else ''}%{yuzde:.2f}")
        detaylar.extend(artislar)
        if hacim_oran is not None:
            detaylar.append(f"Hacim / önceki günler ort.: {hacim_oran:.2f}x" + (" 🟢" if hacim_destek else ""))
        else:
            detaylar.append("Hacim teyidi: veri yok")
        detaylar.append(f"Güncel para girişi listesi: {tutar:.1f} M TL")
        if kod in takip:
            detaylar.append("⭐ TAKİP HİSSEN")
        detaylar.append("Karar: ALIM ADAYI — fiyatı ve riski ayrıca kontrol et")
        giris_detay[kod] = (tutar, ad(item), detaylar, kod in takip)

    for kod, tutar in cikis_map.items():
        item = cikis_itemleri[kod]
        anahtar = "OUT:" + kod
        if tutar < MIN_CIKIS_MN:
            continue
        # Cikis uyarisi da sadece yeni durum basladiginda verilir; 30/60 dk belirgin artis varsa da yeni alarm olabilir.
        akis_artisi = False
        artislar = []
        for aralik, eski in ((30, onceki30), (60, onceki60)):
            if eski is not None and eski.get("outflow", {}).get(kod) is not None:
                artis = tutar - float(eski["outflow"][kod])
                if artis >= MIN_DEGISIM_MN and alarm_izni(last_alert, f"{anahtar}:{aralik}", aralik, simdi):
                    akis_artisi = True
                    artislar.append(f"{aralik} dk çıkış artışı: +{artis:.1f} M TL")
                    last_alert[f"{anahtar}:{aralik}"] = simdi.isoformat()
        piy = piyasa(kod)
        yuzde = piy.get("daily_pct") if piy else None
        fiyat_zayif = yuzde is not None and yuzde < 0
        if anahtar not in active_once and (fiyat_zayif or akis_artisi):
            yeni_active.add(anahtar)
            detaylar = ["🔴 Para çıkışı yüksek"]
            if yuzde is not None:
                detaylar.append(f"Günlük değişim: {'+' if yuzde >= 0 else ''}%{yuzde:.2f}")
            else:
                detaylar.append("Günlük değişim: veri yok")
            detaylar.extend(artislar)
            detaylar.append(f"Güncel para çıkışı listesi: {tutar:.1f} M TL")
            if kod in takip:
                detaylar.append("⭐ TAKİP HİSSEN")
            detaylar.append("Karar: RİSK — yeni alımda temkinli ol")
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
