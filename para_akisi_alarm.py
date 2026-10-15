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
        if len(hacimler) >= 3:
            onceki_hacimler = hacimler[:-1][-5:]
            ort = sum(onceki_hacimler) / len(onceki_hacimler) if onceki_hacimler else 0
            if ort > 0:
                hacim_oran = hacimler[-1] / ort

        return {
            "price": float(fiyat) if fiyat is not None else None,
            "daily_pct": gunluk_yuzde,
            "volume_ratio": hacim_oran
        }
    except Exception as e:
        print(f"Yahoo piyasa verisi uyarisi {kod}: {e}")
        return None
