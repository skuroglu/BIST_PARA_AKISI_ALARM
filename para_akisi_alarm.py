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

# Esikler sabit 50 milyon TL degil; hissenin tahmini gunluk islem hacmine gore hesaplanir.
# Ornek: Gunluk 1 milyar TL islem hacmi olan hissede giris esigi 5 milyon TL olur.
MIN_FLOW_TURNOVER_RATIO = 0.005       # Gunluk TL hacminin %0,50'si
MIN_CHANGE_TURNOVER_RATIO = 0.001     # 5 dakikalik artisin gunluk TL hacminin %0,10'u
MIN_FLOW_FLOOR_MN = 5.0              # Dusuk hacimli hisseler icin alt sinir (milyon TL)
MIN_CHANGE_FLOOR_MN = 2.0            # 5 dakikalik degisim alt siniri (milyon TL)
STRONG_CHANGE_MULTIPLIER = 2.0       # Esigin 2 kati yeni guclu hareket sayilir
REPEAT_ALERT_COOLDOWN_MIN = 15       # Ayni devam eden harekette guclu yeni alarm icin bekleme

GEcmis_DK = 180
MAX_HISSE_BLOK = 5

BIST_TATIL_GUNLERI = {
    "2026-01-01",
    "2026-03-19", "2026-03-20", "2026-03-21", "2026-03-22",
    "2026-04-23", "2026-05-01", "2026-05-19",
    "2026-05-26", "2026-05-27", "2026-05-28", "2026-05-29", "2026-05-30",
    "2026-07-15", "2026-08-30", "2026-10-29",
}
BIST_YARIM_GUNLERI = {"2026-03-19", "2026-05-26", "2026-10-28"}
TURKIYE = ZoneInfo("Europe/Istanbul")


def seans_kontrolu(simdi_utc):
    yerel = simdi_utc.astimezone(TURKIYE)
    tarih = yerel.date().isoformat()
    if yerel.weekday() >= 5:
        return False, f"Hafta sonu ({yerel:%d.%m.%Y}); alarm calistirilmadi."
    if tarih in BIST_TATIL_GUNLERI:
        return False, f"BIST resmi tatil ({yerel:%d.%m.%Y}); alarm calistirilmadi."
    kapanis = time(13, 0) if tarih in BIST_YARIM_GUNLERI else time(18, 0)
    yerel_saat = yerel.time().replace(tzinfo=None)
    if yerel_saat < time(10, 0) or yerel_saat >= kapanis:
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
        durum.setdefault("active", {})
        durum.setdefault("last_alert", {})
        return durum
    except (OSError, ValueError):
        return {"history": [], "active": {}, "last_alert": {}}


def yahoo_piyasa_verisi(kod):
    """Yahoo Finance'tan gunluk yuzde, gunluk TL islem hacmi ve hacim orani."""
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
        hacimler = [
            float(v) for v in (quote.get("volume") or [])
            if v is not None and float(v) > 0
        ]
        kapanislar = [
            float(v) for v in (quote.get("close") or [])
            if v is not None and float(v) > 0
        ]

        gunluk_tl_hacim_mn = None
        if hacimler and kapanislar:
            # Son seans hacmi x son kapanis; milyon TL cinsinden yaklasik deger.
            gunluk_tl_hacim_mn = (hacimler[-1] * kapanislar[-1]) / 1_000_000

        hacim_oran = None
        if len(hacimler) >= 3:
            onceki_hacimler = hacimler[:-1][-5:]
            ort = sum(onceki_hacimler) / len(onceki_hacimler) if onceki_hacimler else 0
            if ort > 0:
                hacim_oran = hacimler[-1] / ort

        return {
            "price": float(fiyat) if fiyat is not None else None,
            "daily_pct": gunluk_yuzde,
            "daily_turnover_mn": gunluk_tl_hacim_mn,
            "volume_ratio": hacim_oran
        }
    except Exception as e:
        print(f"Yahoo piyasa verisi uyarisi {kod}: {e}")
        return None


def esikleri_hesapla(piy):
    """Hisseye ozel giris/cikis ve 5 dakikalik degisim esikleri."""
    if not piy or not piy.get("daily_turnover_mn") or piy["daily_turnover_mn"] <= 0:
        return None
    gunluk_hacim = piy["daily_turnover_mn"]
    return {
        "flow": max(MIN_FLOW_FLOOR_MN, gunluk_hacim * MIN_FLOW_TURNOVER_RATIO),
        "change": max(MIN_CHANGE_FLOOR_MN, gunluk_hacim * MIN_CHANGE_TURNOVER_RATIO),
    }


def durum_zamani(zaman):
    try:
        return datetime.fromisoformat(zaman)
    except (TypeError, ValueError):
        return None


def son_snapshot(history):
    for kayit in reversed(history):
        zaman = durum_zamani(kayit.get("time"))
        if zaman:
            return kayit
    return None


def main():
    print("BIST PARA AKISI ALARMI - HISSEYE OZEL ESİK / 5 DK HAREKET")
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

    if data.get("seansAcik") is not True:
        print("API seansi kapali bildiriyor; eski verilerle alarm uretilmedi.")
        return

    print("Para girisi hissesi:", len(girisler))
    print("Para cikisi hissesi:", len(cikislar))

    durum = durum_oku()
    history = durum.get("history", [])
    active_once = durum.get("active", {})
    if isinstance(active_once, list):  # Eski surum state dosyasi uyumlulugu
        active_once = {key: {"since": simdi.isoformat(), "amount": None} for key in active_once}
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

    onceki = son_snapshot(history)
    onceki_zaman = durum_zamani(onceki.get("time")) if onceki else None
    onceki_yas_dk = (simdi - onceki_zaman).total_seconds() / 60 if onceki_zaman else None
    onceki_gecerli = onceki is not None and onceki_yas_dk is not None and 0 <= onceki_yas_dk <= 10
    print("5 dk karsilastirmasi:", "uygun" if onceki_gecerli else "onceki 5 dk kaydi yok/eskimis")

    piyasa_cache = {}

    def piyasa(kod):
        if kod not in piyasa_cache:
            piyasa_cache[kod] = yahoo_piyasa_verisi(kod)
        return piyasa_cache[kod]

    giris_detay, cikis_detay = {}, {}
    yeni_active = {}

    def hareketi_degerlendir(kod, yon, tutar, item):
        alan = "inflow" if yon == "IN" else "outflow"
        anahtar = f"{yon}:{kod}"
        piy = piyasa(kod)
        esik = esikleri_hesapla(piy)

        if esik is None:
            print(f"{kod}: Gunluk TL hacmi alinamadi; guvenli tarafta kalinarak alarm atlandi.")
            return

        flow_esigi = esik["flow"]
        degisim_esigi = esik["change"]
        onceki_tutar = None

        if onceki_gecerli:
            onceki_tutar = onceki.get(alan, {}).get(kod)
            if onceki_tutar is not None:
                onceki_tutar = float(onceki_tutar)

        degisim_5dk = (tutar - onceki_tutar) if onceki_tutar is not None else None
        yonlu_degisim = degisim_5dk if yon == "IN" else degisim_5dk

        fiyat_yuzde = piy.get("daily_pct")
        fiyat_teyit = (
            fiyat_yuzde is not None
            and ((fiyat_yuzde > 0) if yon == "IN" else (fiyat_yuzde < 0))
        )

        if tutar < flow_esigi:
            return

        ani_hareket = yonlu_degisim is not None and yonlu_degisim >= degisim_esigi
        onceki_durum = active_once.get(anahtar)
        devam_eden = onceki_durum is not None

        # Ilk alarm: 5 dk'da esik ustu artis veya iki ard arda kontrolde esik ustu akim + fiyat teyidi.
        onceki_akim = onceki_tutar is not None and onceki_tutar >= flow_esigi
        devam_teyidi = onceki_gecerli and onceki_akim and fiyat_teyit
        ilk_alarm_kosulu = (ani_hareket or devam_teyidi) and fiyat_teyit

        # Ayni aktif hareket tekrar mesaj atmaz. Ancak 5 dk'da esigin 2 kati yeni artis
        # olursa, 15 dakikalik bekleme sonrasi guclu devam alarmi verebilir.
        guclu_yeni_hareket = (
            devam_eden
            and ani_hareket
            and degisim_5dk >= degisim_esigi * STRONG_CHANGE_MULTIPLIER
        )
        tekrar_izni = True
        onceki_alarm = last_alert.get(anahtar)
        if onceki_alarm:
            zaman = durum_zamani(onceki_alarm)
            if zaman:
                gecen = (simdi - zaman).total_seconds() / 60
                tekrar_izni = gecen >= REPEAT_ALERT_COOLDOWN_MIN

        yeni_alarm = (
            (not devam_eden and ilk_alarm_kosulu)
            or (guclu_yeni_hareket and tekrar_izni and fiyat_teyit)
        )

        # Hareket halen esik ustundeyse aktif tut; boylece sonraki 5 dk kontrollerinde
        # ayni olay tekrar tekrar Telegram'a gitmez.
        yeni_active[anahtar] = {
            "since": (onceki_durum or {}).get("since", simdi.isoformat()),
            "amount": tutar,
            "threshold": round(flow_esigi, 2)
        }

        if not yeni_alarm:
            return

        detaylar = [
            f"Gunluk TL islem hacmi: {piy['daily_turnover_mn']:.1f} M TL",
            f"Hisseye ozel akim esigi: {flow_esigi:.1f} M TL",
            f"5 dk degisim esigi: {degisim_esigi:.1f} M TL",
            f"Guncel para {'girisi' if yon == 'IN' else 'cikisi'}: {tutar:.1f} M TL"
        ]
        if degisim_5dk is not None:
            detaylar.append(f"Son kontrol sonrasi degisim: {degisim_5dk:+.1f} M TL")
        if fiyat_yuzde is not None:
            detaylar.append(f"Gunluk fiyat degisimi: {fiyat_yuzde:+.2f}%")
        if piy.get("volume_ratio") is not None:
            detaylar.append(f"Hacim / onceki gunler ort.: {piy['volume_ratio']:.2f}x")
        if kod in takip:
            detaylar.append("⭐ TAKIP HISSEN")
        if yon == "IN":
            detaylar.insert(0, "🟢 GÜÇLÜ PARA GİRİŞİ")
            detaylar.append("Karar: PARA GIRISI ALARMI - tek basina alim sinyali degildir.")
            giris_detay[kod] = (tutar, ad(item), detaylar, kod in takip)
        else:
            detaylar.insert(0, "🔴 GÜÇLÜ PARA ÇIKIŞI")
            detaylar.append("Karar: RISK UYARISI - yeni alimda temkinli ol.")
            cikis_detay[kod] = (tutar, ad(item), detaylar, kod in takip)

        last_alert[anahtar] = simdi.isoformat()

    for kod, tutar in giris_map.items():
        hareketi_degerlendir(kod, "IN", tutar, giris_itemleri[kod])

    for kod, tutar in cikis_map.items():
        hareketi_degerlendir(kod, "OUT", tutar, cikis_itemleri[kod])

    def bolum_yaz(baslik, kayitlar):
        if not kayitlar:
            return ""
        sirali = sorted(kayitlar.items(), key=lambda kv: (not kv[1][3], -kv[1][0]))[:MAX_HISSE_BLOK]
        satirlar = [baslik]
        for kod, (_, hisse_adi, detaylar, takipte) in sirali:
            yildiz = " ⭐" if takipte else ""
            satirlar.append(f"\n{kod} - {hisse_adi}{yildiz}\n" + "\n".join(f"  • {d}" for d in detaylar))
        if len(kayitlar) > MAX_HISSE_BLOK:
            satirlar.append(f"\n… ve {len(kayitlar) - MAX_HISSE_BLOK} diger alarm")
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
        print("Yeni guclu hareket yok; Telegram mesaji gonderilmedi.")

    # API listesinde artik gorunmeyen veya esik altina inen aktif hareketler
    # yeni_active icinde tutulmaz; tekrar esik ustune cikarsa yeni olay sayilir.
    history.append({
        "time": simdi.isoformat(),
        "inflow": giris_map,
        "outflow": cikis_map
    })

    temiz_history = []
    for kayit in history:
        zaman = durum_zamani(kayit.get("time"))
        if zaman:
            yas = (simdi - zaman).total_seconds()
            if 0 <= yas <= GEcmis_DK * 60:
                temiz_history.append(kayit)

    yeni_durum = {
        "history": temiz_history,
        "active": yeni_active,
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
