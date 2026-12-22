import os
import json
import re
import requests
from pathlib import Path
from datetime import datetime, timezone, time
from zoneinfo import ZoneInfo

# MCP 5m/15m mum teyidi (opsiyonel). Ayni klasorde mcp_mum_teyit.py ve 'mcp' paketi
# varsa kullanilir; yoksa veya veri alinamazsa eski Yahoo 5dk teyidine donulur.
try:
    from mcp_mum_teyit import mum_teyidi as _mcp_mum_teyidi
except Exception as _mcp_import_error:  # ImportError dahil her turlu yukleme hatasi
    _mcp_mum_teyidi = None
    print(f"BILGI: MCP mum teyidi modulu yuklenemedi ({type(_mcp_import_error).__name__}); Yahoo yedegi kullanilacak.")

MCP_KULLAN = os.environ.get("PARA_AKISI_MCP_KULLAN", "1").strip() != "0"

# Ön sinyal (AI Desk'ten once kisa Telegram mesaji) VARSAYILAN KAPALI: Telegram'a yalnizca
# AI Desk'in net AL karari gider. Acmak icin ortam degiskeni: PARA_AKISI_ON_SINYAL=1
ON_SINYAL_ACIK = os.environ.get("PARA_AKISI_ON_SINYAL", "0").strip() == "1"

URL = "https://borsakaynak.com/api/money-flow"
STATE_FILE = Path("alarm_state.json")

# Esikler sabit 50 milyon TL degil; hissenin tahmini gunluk islem hacmine gore hesaplanir.
# Ornek: Gunluk 1 milyar TL islem hacmi olan hissede giris esigi 5 milyon TL olur.
MIN_FLOW_TURNOVER_RATIO = 0.005       # Gunluk TL hacminin %0,50'si
MIN_CHANGE_TURNOVER_RATIO = 0.001     # 15 dakikalik artisin gunluk TL hacminin %0,10'u
MIN_FLOW_FLOOR_MN = 5.0              # Dusuk hacimli hisseler icin alt sinir (milyon TL)
MIN_CHANGE_FLOOR_MN = 2.0            # 5 dakikalik degisim alt siniri (milyon TL)
STRONG_CHANGE_MULTIPLIER = 3.0       # Esigin 3 kati yeni guclu hareket sayilir
REPEAT_ALERT_COOLDOWN_MIN = 30       # Ayni hisse/yon icin normal tekrar bekleme
STRONG_ALERT_MIN_GAP_MIN = 10          # Cok guclu yeni hareket icin asgari bekleme

GEcmis_DK = 180
MAX_HISSE_BLOK = 5

BIST_TATIL_GUNLERI = {
    "2026-01-01",
    "2026-03-19", "2026-03-20", "2026-03-21", "2026-03-22",
    "2026-04-23", "2026-05-01", "2026-05-19",
    "2026-05-26", "2026-05-27", "2026-05-28", "2026-05-29", "2026-05-30",
    "2026-07-15", "2026-08-30", "2026-10-29",
    # 2027: Diyanet takvimi ve 2429 sayili Kanun'a gore. Borsa Istanbul'un 2027
    # tatil duyurusu (genelde Aralik basinda) yayimlaninca teyit edilmeli.
    "2027-01-01",
    "2027-03-09", "2027-03-10", "2027-03-11",
    "2027-04-23", "2027-05-01",
    "2027-05-16", "2027-05-17", "2027-05-18", "2027-05-19",
    "2027-07-15", "2027-08-30", "2027-10-29",
}
# 2027-05-15 Kurban Bayrami arifesi cumartesiye denk geldigi icin listede yok.
BIST_YARIM_GUNLERI = {
    "2026-03-19", "2026-05-26", "2026-10-28",
    "2027-03-08", "2027-10-28",
}
TURKIYE = ZoneInfo("Europe/Istanbul")


def seans_kontrolu(simdi_utc):
    yerel = simdi_utc.astimezone(TURKIYE)
    tarih = yerel.date().isoformat()
    if not any(gun.startswith(f"{yerel.year}-") for gun in BIST_TATIL_GUNLERI):
        print(
            f"UYARI: {yerel.year} yili icin BIST tatil listesi tanimli degil; "
            "BIST_TATIL_GUNLERI ve BIST_YARIM_GUNLERI guncellenmeli."
        )
    if yerel.weekday() >= 5:
        return False, f"Hafta sonu ({yerel:%d.%m.%Y}); alarm calistirilmadi."
    if tarih in BIST_TATIL_GUNLERI:
        return False, f"BIST resmi tatil ({yerel:%d.%m.%Y}); alarm calistirilmadi."
    kapanis = time(13, 0) if tarih in BIST_YARIM_GUNLERI else time(18, 0)
    yerel_saat = yerel.time().replace(tzinfo=None)
    if yerel_saat < time(10, 0) or yerel_saat >= kapanis:
        return False, f"Seans saati disi ({yerel:%d.%m.%Y %H:%M}); alarm calistirilmadi."
    return True, f"Seans kontrolu uygun ({yerel:%d.%m.%Y %H:%M})."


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



def ai_desk_tetikle(candidates):
    """Guclu para akisi adaylarini BIST AI Trading Desk'e gonderir."""
    token = os.environ.get("AI_DESK_DISPATCH_TOKEN", "").strip()
    if not token:
        raise RuntimeError("AI_DESK_DISPATCH_TOKEN Secret bulunamadi.")

    url = "https://api.github.com/repos/skuroglu/BIST_AI_TRADING_DESK/dispatches"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "X-GitHub-Api-Version": "2022-11-28",
        "Content-Type": "application/json",
    }
    payload = {
        "event_type": "para_akisi_adaylari",
        "client_payload": {"candidates": candidates},
    }
    response = requests.post(url, headers=headers, json=payload, timeout=30)
    if response.status_code != 204:
        raise RuntimeError(
            f"AI Desk tetikleme basarisiz: HTTP {response.status_code} - "
            f"{response.text[:500]}"
        )
    print("AI Desk tetiklendi. Gonderilen aday:", len(candidates))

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


def gunluk_yuzde(item, piy=None):
    """Gunluk fiyat degisimini once BorsaKaynak farkP alanindan alir."""
    try:
        deger = item.get("farkP")
        if deger is not None:
            return float(str(deger).replace(",", "."))
    except (TypeError, ValueError):
        pass

    if piy:
        return piy.get("daily_pct")

    return None


def durum_oku():
    try:
        durum = json.loads(STATE_FILE.read_text(encoding="utf-8"))
        durum.setdefault("history", [])
        durum.setdefault("active", {})
        durum.setdefault("last_alert", {})
        durum.setdefault("last_alert_amount", {})
        return durum
    except (OSError, ValueError):
        return {"history": [], "active": {}, "last_alert": {}, "last_alert_amount": {}}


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


# 5 dakikalik fiyat teyidi: yalnizca para akisi esigini gecen IN adaylarinda cagrilir.
INTRADAY_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}.IS?interval=5m&range=1d"


def yahoo_5dk_fiyat_teyidi(kod):
    """Son tamamlanmis 5dk mumlarda yukari momentum ve sureklilik arar (Yahoo yedegi)."""
    try:
        url = INTRADAY_URL.format(symbol=kod)
        response = requests.get(
            url,
            headers={"User-Agent": "Mozilla/5.0"},
            timeout=15
        )
        response.raise_for_status()
        results = response.json().get("chart", {}).get("result") or []
        if not results:
            return {"ok": False, "reason": "5dk veri donmedi"}

        result = results[0]
        timestamps = result.get("timestamp") or []
        quote = (result.get("indicators", {}).get("quote") or [{}])[0]
        closes = quote.get("close") or []
        now_epoch = datetime.now(timezone.utc).timestamp()

        # Acik olan son mum kullanilmaz; yalnizca kapanmis 5dk mumlar degerlendirilir.
        completed = []
        for stamp, close in zip(timestamps, closes):
            if stamp is None or close is None:
                continue
            if float(stamp) + 300 <= now_epoch:
                completed.append((int(stamp), float(close)))

        if len(completed) < 3:
            return {"ok": False, "reason": "Yeterli tamamlanmis 5dk mum yok"}

        last_three = completed[-3:]
        c1, c2, c3 = [item[1] for item in last_three]
        # Son kapanis iki mum oncekinden yuksek ve son mumda geri donus olmamali.
        rising = c3 > c1 and c3 >= c2
        change_pct = ((c3 / c1) - 1) * 100 if c1 else 0.0
        return {
            "ok": rising,
            "reason": "5dk fiyat momentumu pozitif" if rising else "5dk fiyat yukari teyidi yok",
            "last_close": c3,
            "change_pct": change_pct,
            "candles": len(completed),
            "last_candle_utc": datetime.fromtimestamp(completed[-1][0], timezone.utc).isoformat()
        }
    except Exception as error:
        print(f"5dk fiyat teyidi hatasi {kod}: {error}")
        return {"ok": False, "reason": f"5dk veri alinamadi: {type(error).__name__}"}


def mcp_fiyat_teyidi(kod):
    """MCP 5m/15m mum teyidi. Kullanilamazsa None doner (Yahoo yedegine gecilir).

    Gecis kurali (eski 5dk kuralindan gevsek degil):
      - MCP 5dk yon YUKARI olmali (eski Yahoo kuraliyla ayni olcut)
      - MCP 15dk yon ASAGI ise aday engellenir
    Hacim zayifligi ve 5m/15m karisikligi burada engel degildir; AI Desk
    tarafindaki MCP katmani AL'i AL ADAYI'na indirir veya RED'e ceker.
    """
    if not MCP_KULLAN or _mcp_mum_teyidi is None:
        return None
    try:
        sonuc = _mcp_mum_teyidi(kod)
    except Exception as error:
        print(f"MCP teyidi hatasi {kod}: {error}; Yahoo yedegine geciliyor.")
        return None

    if not isinstance(sonuc, dict) or str(sonuc.get("status", "UNKNOWN")).upper() == "UNKNOWN":
        hata = sonuc.get("error") if isinstance(sonuc, dict) else None
        print(f"MCP verisi yok/bayat {kod} ({hata}); Yahoo yedegine geciliyor.")
        return None

    d5 = sonuc.get("direction_5m")
    d15 = sonuc.get("direction_15m")
    oklar = {"UP": "↑", "DOWN": "↓", "FLAT": "→"}
    oran = sonuc.get("volume_ratio_5m")
    etiket = f"5m{oklar.get(d5, '?')} 15m{oklar.get(d15, '?')}"
    if oran is not None:
        etiket += f" hacim {float(oran):.1f}x".replace(".", ",")

    ok = d5 == "UP" and d15 != "DOWN"
    if ok:
        neden = "MCP 5dk yukari, 15dk ters degil"
    elif d5 != "UP":
        neden = "MCP 5dk yukari teyidi yok"
    else:
        neden = "MCP 15dk asagi yonlu"

    return {
        "ok": ok,
        "reason": neden,
        "source": "MCP",
        "label": etiket,
        "mcp_status": sonuc.get("status"),
        "direction_5m": d5,
        "direction_15m": d15,
        "volume_ratio_5m": oran,
        "last_close": sonuc.get("price"),
        "change_pct": None,  # MCP sonucu 3 mumluk degisimi vermez
    }


def fiyat_teyidi_al(kod):
    """5dk fiyat teyidi: once MCP, yoksa Yahoo yedegi."""
    mcp = mcp_fiyat_teyidi(kod)
    if mcp is not None:
        return mcp
    yahoo = yahoo_5dk_fiyat_teyidi(kod)
    yahoo.setdefault("source", "YAHOO")
    return yahoo


def iso_zaman(deger):
    """ISO bicimli zamani UTC bilgili datetime'a cevirir; olmazsa None."""
    try:
        if deger is None or deger == "":
            return None
        zaman = datetime.fromisoformat(str(deger).replace("Z", "+00:00"))
        if zaman.tzinfo is None:
            zaman = zaman.replace(tzinfo=timezone.utc)
        return zaman
    except (TypeError, ValueError):
        return None


def tr_saat_metni(zaman, saniye=True):
    if zaman is None:
        return "—"
    try:
        bicim = "%H:%M:%S" if saniye else "%H:%M"
        return zaman.astimezone(TURKIYE).strftime(bicim)
    except Exception:
        return "—"


def on_sinyal_mesaji(giris_detay, fiyat_bilgisi, api_veri_zamani, simdi):
    """AI Desk teyidinden once gonderilen kisa on sinyal mesaji (duz metin).

    giris_detay   : {kod: (tutar, ad, detaylar)}
    fiyat_bilgisi : kod -> 5dk fiyat teyidi sozlugu (intraday)
    api_veri_zamani: BorsaKaynak'in bildirdigi son veri zamani (datetime ya da None)
    """
    satirlar = [
        f"⚡ ÖN SİNYAL | {tr_saat_metni(simdi)}",
        "Güçlü para girişi + fiyat teyidi. AI Desk (8 uzman + MCP) sonucu bekleniyor.",
        f"Para akışı veri zamanı: {tr_saat_metni(api_veri_zamani)}",
    ]
    sirali = sorted(giris_detay.items(), key=lambda kv: -kv[1][0])[:MAX_HISSE_BLOK]
    for kod, (_tutar, hisse_adi, detaylar) in sirali:
        satirlar.append(f"\n{kod} - {hisse_adi}")
        for satir in detaylar:
            if satir.startswith("🟢") or satir.startswith("Karar:"):
                continue
            satirlar.append(f"  • {satir}")
        bilgi = fiyat_bilgisi(kod) or {}
        mum = iso_zaman(bilgi.get("last_candle_utc"))
        if mum is not None:
            mum_bitis = mum.timestamp() + 300  # Yahoo mum zamani baslangictir; 5dk mum
            gecikme_dk = max(0, int((simdi.timestamp() - mum_bitis) // 60))
            satirlar.append(
                f"  • Son tamamlanmış 5dk mum: {tr_saat_metni(mum, saniye=False)} "
                f"(veri gecikmesi ~{gecikme_dk} dk)"
            )
    if len(giris_detay) > MAX_HISSE_BLOK:
        satirlar.append(f"\n… ve {len(giris_detay) - MAX_HISSE_BLOK} diğer aday")
    satirlar.append("\nNot: Bu alım sinyali değildir. AI Desk sonucu ayrı mesajla gelecek.")
    return "\n".join(satirlar)


def esikleri_hesapla(piy):
    """Hisseye ozel giris/cikis ve 15 dakikalik degisim esikleri."""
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



# Takip listesi: BIST_ROBOT_SONAY deposundaki Excel'den her calismada okunur.
TAKIP_REPO = "skuroglu/BIST_ROBOT_SONAY"
TAKIP_DOSYA = "BIST100_Takip_Hisseleri.xlsx"
TAKIP_SAYFA = "HISSELERIM"


def _xlsx_hisse_kodlarini_oku(dosya_bytes):
    """XLSX dosyasini ek paket gerektirmeden okuyup HISSELERIM kodlarini bulur."""
    import zipfile
    import posixpath
    import xml.etree.ElementTree as ET
    from io import BytesIO

    ns = {
        "main": "http://schemas.openxmlformats.org/spreadsheetml/2006/main",
        "rel": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
        "pkg": "http://schemas.openxmlformats.org/package/2006/relationships",
    }

    with zipfile.ZipFile(BytesIO(dosya_bytes)) as z:
        names = set(z.namelist())
        shared = []
        if "xl/sharedStrings.xml" in names:
            root = ET.fromstring(z.read("xl/sharedStrings.xml"))
            for si in root.findall("main:si", ns):
                shared.append("".join(t.text or "" for t in si.findall(".//main:t", ns)))

        workbook = ET.fromstring(z.read("xl/workbook.xml"))
        sheet_rel_id = None
        for sheet in workbook.findall("main:sheets/main:sheet", ns):
            if (sheet.attrib.get("name") or "").strip().upper() == TAKIP_SAYFA:
                sheet_rel_id = sheet.attrib.get(
                    "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"
                )
                break
        if not sheet_rel_id:
            raise RuntimeError(f"Excel icinde {TAKIP_SAYFA} sayfasi bulunamadi.")

        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        target = None
        for rel in rels.findall("pkg:Relationship", ns):
            if rel.attrib.get("Id") == sheet_rel_id:
                target = rel.attrib.get("Target")
                break
        if not target:
            raise RuntimeError("Takip Excel sayfasi yolu bulunamadi.")

        sheet_path = target.lstrip("/")
        if not sheet_path.startswith("xl/"):
            sheet_path = posixpath.normpath(posixpath.join("xl", sheet_path))
        if sheet_path not in names:
            raise RuntimeError("Takip Excel sayfa dosyasi bulunamadi.")

        sheet_root = ET.fromstring(z.read(sheet_path))
        rows = []
        for row in sheet_root.findall(".//main:sheetData/main:row", ns):
            values = {}
            for cell in row.findall("main:c", ns):
                ref = cell.attrib.get("r", "")
                col = re.match(r"[A-Z]+", ref)
                if not col:
                    continue
                col_name = col.group(0)
                cell_type = cell.attrib.get("t")
                value_node = cell.find("main:v", ns)
                value = value_node.text if value_node is not None else ""
                if cell_type == "s" and value != "":
                    value = shared[int(value)]
                elif cell_type == "inlineStr":
                    value = "".join(t.text or "" for t in cell.findall(".//main:t", ns))
                values[col_name] = str(value or "").strip()
            rows.append(values)

    if not rows:
        raise RuntimeError("Takip Excel sayfasi bos.")

    header_row = None
    symbol_col = "A"
    for i, row in enumerate(rows[:10]):
        for col, value in row.items():
            normalized = value.strip().lower().replace("ı", "i")
            if normalized in {"hisse", "hisse kodu", "sembol", "kod"}:
                header_row = i
                symbol_col = col
                break
        if header_row is not None:
            break

    start = (header_row + 1) if header_row is not None else 0
    symbols = set()
    for row in rows[start:]:
        code = str(row.get(symbol_col, "")).strip().upper()
        if code and code not in {"HISSE", "HISSE KODU", "SEMBOL", "KOD"}:
            if code.replace(".", "").isalnum():
                symbols.add(code)

    if not symbols:
        raise RuntimeError("HISSELERIM sayfasinda hisse kodu bulunamadi.")
    return symbols


def takip_listesini_oku():
    """Portfoy Excel'ini GitHub'dan okur. Hata halinde None doner (cikislar kapali)."""
    token = os.environ.get("PORTFOY_READ_TOKEN", "").strip()
    if not token:
        print("UYARI: PORTFOY_READ_TOKEN yok; portfoy listesi okunamadi.")
        return None

    url = f"https://api.github.com/repos/{TAKIP_REPO}/contents/{TAKIP_DOSYA}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    try:
        response = requests.get(url, headers=headers, params={"ref": "main"}, timeout=30)
        response.raise_for_status()
        result = response.json()
        if result.get("encoding") != "base64" or not result.get("content"):
            raise RuntimeError("GitHub Excel icerigi base64 olarak donmedi.")
        import base64
        raw = base64.b64decode(result["content"])
        symbols = _xlsx_hisse_kodlarini_oku(raw)
        print(f"Takip listesi okundu: {len(symbols)} hisse ({', '.join(sorted(symbols))})")
        return symbols
    except Exception as error:
        print(f"UYARI: Takip Excel'i okunamadi: {error}")
        print("Guvenlik nedeniyle portfoy disi para cikislari gonderilmeyecek.")
        return None


def main():
    print("BIST PARA AKISI ALARMI - HISSEYE OZEL ESİK / 15 DK AKIS + 5 DK FIYAT TEYIDI (MCP / Yahoo yedek)")
    simdi = datetime.now(timezone.utc)
    calis, neden = seans_kontrolu(simdi)
    print(neden)
    if not calis:
        print("Telegram mesaji gonderilmedi; API ve eski veriler kontrol edilmedi.")
        return

    print(
        "Fiyat teyidi kaynagi:",
        "MCP (yedek: Yahoo)" if (MCP_KULLAN and _mcp_mum_teyidi is not None) else "Yahoo (MCP kapali/yuklu degil)"
    )

    # BorsaKaynak gecici olarak cevap vermezse veya eski veri bildirirse
    # bu tur guvenli sekilde atlanir. Boylece GitHub Actions gereksiz yere
    # kirmiziya dusmez ve eski veriden Telegram alarmi uretilmez.
    try:
        r = requests.get(
            URL,
            headers={"User-Agent": "Mozilla/5.0", "Referer": "https://borsakaynak.com/"},
            timeout=25
        )
        print("API HTTP:", r.status_code)
        r.raise_for_status()
        data = r.json()
    except requests.RequestException as error:
        print(
            "UYARI: BorsaKaynak API gecici olarak erisilemiyor; "
            f"bu tur atlandi ({type(error).__name__}). Telegram alarmi gonderilmedi."
        )
        return
    except ValueError:
        print(
            "UYARI: BorsaKaynak API gecerli JSON dondurmedi; "
            "bu tur atlandi. Telegram alarmi gonderilmedi."
        )
        return

    if not isinstance(data, dict) or data.get("success") is not True:
        print(
            "UYARI: BorsaKaynak API veri basarisini dogrulamadi; "
            "bu tur atlandi. Telegram alarmi gonderilmedi."
        )
        return

    # API'nin eski surumdeki boolean alani ve yeni nested durum alani birlikte desteklenir.
    veri_durumu = data.get("veriDurumu")
    durum_durdu = (
        isinstance(veri_durumu, dict)
        and veri_durumu.get("durdu") is True
    )
    if data.get("veriDurdu") is True or durum_durdu:
        son_veri = veri_durumu.get("sonVeriUtc") if isinstance(veri_durumu, dict) else None
        neden = veri_durumu.get("neden") if isinstance(veri_durumu, dict) else None
        print(
            "UYARI: BorsaKaynak verisi guncel degil; bu tur guvenlik nedeniyle atlandi. "
            f"Son veri: {son_veri or 'bilinmiyor'}; neden: {neden or 'kaynak eski veri bildirdi'}. "
            "Telegram alarmi gonderilmedi."
        )
        return

    girisler = data.get("inflow")
    cikislar = data.get("outflow")
    if not isinstance(girisler, list) or not isinstance(cikislar, list):
        print(
            "UYARI: BorsaKaynak giris/cikis listeleri eksik; "
            "bu tur atlandi. Telegram alarmi gonderilmedi."
        )
        return

    if data.get("seansAcik") is not True:
        print("API seansi kapali bildiriyor; eski verilerle alarm uretilmedi.")
        return

    print("Para girisi hissesi:", len(girisler))
    print("Para cikisi hissesi:", len(cikislar))

    # Para girisleri tum hisselerde izlenir; para cikislari yalnizca portfoydekilerde.
    takip_hisseleri = takip_listesini_oku()

    durum = durum_oku()
    history = durum.get("history", [])
    active_once = durum.get("active", {})
    if isinstance(active_once, list):  # Eski surum state dosyasi uyumlulugu
        active_once = {key: {"since": simdi.isoformat(), "amount": None} for key in active_once}
    last_alert = durum.get("last_alert", {})
    last_alert_amount = durum.get("last_alert_amount", {})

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
    MAX_SNAPSHOT_AGE_MIN = 25  # 15 dk Cron araligi + olasi GitHub/Cron gecikmesi
    onceki_gecerli = (
        onceki is not None
        and onceki_yas_dk is not None
        and 0 <= onceki_yas_dk <= MAX_SNAPSHOT_AGE_MIN
    )
    print(
        "15 dk karsilastirmasi:",
        "uygun" if onceki_gecerli else "onceki 15 dk kaydi yok/eskimis"
    )

    piyasa_cache = {}

    def piyasa(kod):
        if kod not in piyasa_cache:
            piyasa_cache[kod] = yahoo_piyasa_verisi(kod)
        return piyasa_cache[kod]

    intraday_cache = {}

    def intraday(kod):
        if kod not in intraday_cache:
            intraday_cache[kod] = fiyat_teyidi_al(kod)
        return intraday_cache[kod]

    giris_detay, cikis_detay = {}, {}
    yeni_active = {}

    def hareketi_degerlendir(kod, yon, tutar, item):
        # Portfoy disindaki cikislar tamamen atlanir; girislerde boyle bir filtre yoktur.
        if yon == "OUT" and (takip_hisseleri is None or kod not in takip_hisseleri):
            print(f"{kod}: Portfoyde degil veya takip listesi okunamadi; para cikisi bildirimi atlandi.")
            return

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

        degisim_15dk = (tutar - onceki_tutar) if onceki_tutar is not None else None
        fiyat_yuzde = gunluk_yuzde(item, piy)
        fiyat_teyit = (
            fiyat_yuzde is not None
            and ((fiyat_yuzde > 0) if yon == "IN" else (fiyat_yuzde < 0))
        )

        if tutar < flow_esigi:
            return

        # Para girisi tek basina yeterli degil: son tamamlanmis 5dk mumlar fiyatla teyit etmeli.
        # Kaynak once MCP 5m/15m, kullanilamazsa Yahoo 5dk.
        intraday_info = None
        if yon == "IN":
            intraday_info = intraday(kod)
            print(f"{kod}: fiyat teyidi kaynagi={intraday_info.get('source')} ok={intraday_info.get('ok')} ({intraday_info.get('reason')})")
            if not intraday_info.get("ok"):
                print(f"{kod}: AL alarmi engellendi - {intraday_info.get('reason', '5dk teyit yok')}.")
                return

        ani_hareket = degisim_15dk is not None and degisim_15dk >= degisim_esigi
        onceki_durum = active_once.get(anahtar)
        devam_eden = onceki_durum is not None

        # Ilk alarm: son 15 dk'da esik ustu artis veya iki ard arda kontrolde esik ustu akim + fiyat teyidi.
        onceki_akim = onceki_tutar is not None and onceki_tutar >= flow_esigi
        devam_teyidi = onceki_gecerli and onceki_akim and fiyat_teyit
        ilk_alarm_kosulu = (ani_hareket or devam_teyidi) and fiyat_teyit

        # Ayni hisse/yon icin normal tekrar 30 dakika engellenir.
        # Son bildirime gore ek hareket cok buyukse, en erken 10 dakika sonra istisna verilir.
        onceki_alarm = last_alert.get(anahtar)
        if isinstance(onceki_alarm, dict):
            zaman = durum_zamani(onceki_alarm.get("time"))
        else:  # Eski state dosyalariyla uyumluluk
            zaman = durum_zamani(onceki_alarm)
        gecen = (simdi - zaman).total_seconds() / 60 if zaman else None

        normal_tekrar_izni = gecen is None or gecen >= REPEAT_ALERT_COOLDOWN_MIN
        onceki_bildirilen_tutar = last_alert_amount.get(anahtar)
        if onceki_bildirilen_tutar is None and isinstance(onceki_alarm, dict):
            onceki_bildirilen_tutar = onceki_alarm.get("amount")
        try:
            onceki_bildirilen_tutar = float(onceki_bildirilen_tutar)
        except (TypeError, ValueError):
            onceki_bildirilen_tutar = None

        cok_guclu_yeni_hareket = (
            devam_eden
            and ani_hareket
            and degisim_15dk >= degisim_esigi * STRONG_CHANGE_MULTIPLIER
            and (
                onceki_bildirilen_tutar is None
                or tutar - onceki_bildirilen_tutar >= degisim_esigi * STRONG_CHANGE_MULTIPLIER
            )
            and (gecen is None or gecen >= STRONG_ALERT_MIN_GAP_MIN)
        )

        yeni_alarm = (
            (ilk_alarm_kosulu and normal_tekrar_izni)
            or cok_guclu_yeni_hareket
        )

        # Hareket halen esik ustundeyse aktif tut; boylece sonraki 15 dk kontrollerinde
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
            f"15 dk degisim esigi: {degisim_esigi:.1f} M TL",
            f"Guncel para {'girisi' if yon == 'IN' else 'cikisi'}: {tutar:.1f} M TL"
        ]
        if degisim_15dk is not None:
            detaylar.append(f"Son 15 dk kontrolu sonrasi degisim: {degisim_15dk:+.1f} M TL")
        if fiyat_yuzde is not None:
            detaylar.append(f"Gunluk fiyat degisimi: {fiyat_yuzde:+.2f}%")
        if yon == "IN" and intraday_info:
            if intraday_info.get("source") == "MCP":
                son_fiyat = intraday_info.get("last_close")
                son_fiyat_metni = f"{son_fiyat:.2f}" if son_fiyat is not None else "—"
                detaylar.append(
                    f"MCP 5m/15m teyidi: {intraday_info.get('label', '—')} | Son fiyat: {son_fiyat_metni}"
                )
            else:
                degisim_metni = (
                    f"{intraday_info['change_pct']:+.2f}%"
                    if intraday_info.get("change_pct") is not None else "—"
                )
                detaylar.append(
                    f"5dk fiyat teyidi: POZITIF | Son fiyat: {intraday_info['last_close']:.2f} | "
                    f"Son 3 tamamlanmis mum degisimi: {degisim_metni}"
                )
        if piy.get("volume_ratio") is not None:
            detaylar.append(f"Hacim / onceki gunler ort.: {piy['volume_ratio']:.2f}x")
        if yon == "IN":
            detaylar.insert(0, "🟢 GÜÇLÜ PARA GİRİŞİ")
            detaylar.append("Karar: PARA GIRISI ALARMI - tek basina alim sinyali degildir.")
            giris_detay[kod] = (tutar, ad(item), detaylar)
        else:
            detaylar.insert(0, "🔴 GÜÇLÜ PARA ÇIKIŞI")
            detaylar.append("Karar: RISK UYARISI - yeni alimda temkinli ol.")
            cikis_detay[kod] = (tutar, ad(item), detaylar)

        last_alert[anahtar] = simdi.isoformat()
        last_alert_amount[anahtar] = tutar

    for kod, tutar in giris_map.items():
        hareketi_degerlendir(kod, "IN", tutar, giris_itemleri[kod])

    for kod, tutar in cikis_map.items():
        hareketi_degerlendir(kod, "OUT", tutar, cikis_itemleri[kod])

    def bolum_yaz(baslik, kayitlar):
        if not kayitlar:
            return ""
        sirali = sorted(kayitlar.items(), key=lambda kv: -kv[1][0])[:MAX_HISSE_BLOK]
        satirlar = [baslik]
        for kod, (_, hisse_adi, detaylar) in sirali:
            satirlar.append(f"\n{kod} - {hisse_adi}\n" + "\n".join(f"  • {d}" for d in detaylar))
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
        # Yalnizca alarm kosulunu gecen hisseler AI Desk'e aktarilir.
        ai_candidates = []
        for kod, (tutar, hisse_adi, _detaylar) in giris_detay.items():
            piy = piyasa(kod) or {}
            onceki_tutar = (onceki or {}).get("inflow", {}).get(kod) if onceki_gecerli else None
            degisim = (tutar - float(onceki_tutar)) if onceki_tutar is not None else None
            gunluk = gunluk_yuzde(giris_itemleri[kod], piy)
            teyit = intraday(kod)
            teyit_degisim = teyit.get("change_pct")
            teyit_fiyat = teyit.get("last_close")
            ai_candidates.append({
                "symbol": kod,
                "name": hisse_adi,
                "direction": "IN",
                "amount_mn": round(tutar, 2),
                "change_5m_mn": round(degisim, 2) if degisim is not None else None,
                "daily_pct": round(gunluk, 2) if gunluk is not None else None,
                "volume_ratio": round(piy["volume_ratio"], 2) if piy.get("volume_ratio") is not None else None,
                "intraday_5m_confirmed": True,
                "intraday_5m_change_pct": round(teyit_degisim, 3) if teyit_degisim is not None else None,
                "intraday_5m_last_close": round(teyit_fiyat, 4) if teyit_fiyat is not None else None,
                "intraday_source": teyit.get("source"),
                "mcp_status": teyit.get("mcp_status"),
                "mcp_direction_15m": teyit.get("direction_15m"),
            })
        # AI Desk'e yalnizca guclu PARA GIRISI adaylari gonderilir.
        # PARA CIKISI sinyalleri bu dosyada izlenmeye devam eder ancak
        # AI Desk tarafinda zaten RED olacagi icin 8 uzmanli analizi tetiklemez.
        # Boylece para cikisi hareketleri gereksiz Actions dakikasi tuketmez.
        #
        # Aday listesi bos ise repository_dispatch gonderilmez.
        # Para Akisi Alarm'in 15 dakikalik kontrolu ve state kaydi aynen surer.
        # Ön sinyal: AI Desk'i beklemeden kisa Telegram mesaji (hata olursa akis durmaz).
        if ON_SINYAL_ACIK and giris_detay:
            try:
                api_zamani = iso_zaman(
                    veri_durumu.get("sonVeriUtc") if isinstance(veri_durumu, dict) else None
                )
                telegram_gonder(on_sinyal_mesaji(giris_detay, intraday, api_zamani, simdi))
                print("On sinyal mesaji gonderildi:", len(giris_detay), "hisse")
            except Exception as e:
                print(f"On sinyal mesaji gonderilemedi: {e}")

        if ai_candidates:
            try:
                ai_desk_tetikle(ai_candidates)
            except Exception as e:
                print(f"AI Desk gonderim hatasi: {e}")
        else:
            print("AI Desk'e gonderilecek guclu para girisi adayi yok; tetikleme yapilmadi.")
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
        "last_alert": last_alert,
        "last_alert_amount": last_alert_amount
    }
    # Para akisi disi kayitlar (or. KAP haber alarmi "kap") korunur.
    for anahtar, deger in durum.items():
        if anahtar not in yeni_durum:
            yeni_durum[anahtar] = deger
    STATE_FILE.write_text(
        json.dumps(yeni_durum, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )
    print("Durum dosyasi yazildi.")
    print("ALARM KONTROLU TAMAMLANDI")


if __name__ == "__main__":
    try:
        main()
    finally:
        # KAP haber alarmi: ayri modul; hata verse bile para akisi alarmini etkilemez.
        if seans_kontrolu(datetime.now(timezone.utc))[0]:
            try:
                import kap_haber_alarm
                kap_haber_alarm.calistir()
            except Exception as kap_hata:
                print(f"KAP haber kontrolu yapilamadi: {type(kap_hata).__name__}: {kap_hata}")
