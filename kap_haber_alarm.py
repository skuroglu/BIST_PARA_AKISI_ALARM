"""KAP haber alarmı — önemli şirket bildirimlerini Telegram'a erken bildirir.

Para Akışı alarmı her çalıştığında (hafta içi seans saatlerinde ~15 dk'da bir) sonunda çağrılır.
- Kaynak: KAP'ın kendi sitesindeki bildirim sorgusu (tüm şirketler, tek istek).
- Yalnız borsada işlem gören şirketler (KAP 'IGS') ve "önemli" konular; dün+bugün aralığı (akşam haberleri de).
- Aynı bildirim bir kez gönderilir (son görülen bildirim numarası alarm_state.json içinde "kap" anahtarında).
- İlk çalışmada yalnız son 18 saatin önemli haberleri gönderilir.
- Hata olursa sessizce geçer; Para Akışı alarmını asla bozmaz.

Bu bir haber bildirimidir; AL kararı değildir. Tarama aracıdır, yatırım tavsiyesi değildir.
"""
from __future__ import annotations

import json
import os
import re
import unicodedata
from pathlib import Path

import requests

STATE_FILE = Path("alarm_state.json")
LISTE_URL = "https://www.kap.org.tr/tr/api/disclosure/list/main"
BILDIRIM_URL = "https://www.kap.org.tr/tr/Bildirim/{idx}"
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept-Language": "tr", "Accept": "application/json"}
MESAJ_MAX = 10          # bir mesajda en fazla bu kadar haber
ILK_CALISMA_SAAT = 18   # ilk çalışmada geriye dönük bakılan süre (saat)

# Konu ya da özette geçerse "önemli" sayılır (küçük harfle, Türkçe karakterler sadeleştirilmiş)
ONEMLI_KELIMELER = (
    "yeni is iliskisi", "is iliskisi", "sozlesme", "ihale", "siparis", "anlasma", "mutabakat",
    "bedelsiz", "kar payi", "temettu", "geri alim programi",
    "birlesme", "devralma", "satin alma", "pay alim teklifi", "tesvik", "yatirim karari",
    "yatirim tesvik", "kapasite artis", "ihracat", "patent", "lisans", "ruhsat", "uretime basla",
    "yeni yatirim", "fiyat tespit", "ortaklik", "konsorsiyum",
)
# Bu konular hiç gönderilmez (çok sık ya da AL ile ilgisiz)
HARIC_KONULAR = (
    "devre kesici", "portfoy dagilim", "fon ", "fon sureki", "repo", "yatirimci bilgi formu",
    "izahname", "ihrac belgesi", "ihrac tavani", "derecelendirme", "piyasa yapiciligi",
    "pay disinda sermaye piyasasi araci", "sirket genel bilgi formu", "bagimsiz denetim kurulus",
    "genel kurul", "finansal tablo", "faaliyet raporu", "sorumluluk beyani", "kurumsal yonetim",
    "surdurulebilirlik", "paylarin geri alinmasina iliskin bildirim", "pay alim satim bildirimi",
    "fonun kullanim", "fon kullanim",
)
# Özette geçerse olumsuz/iptal haberi sayılır, gönderilmez
OLUMSUZ_KELIMELER = ("fesih", "iptal", "sona er", "feragat", "ceza", "dava", "iflas", "konkordato",
                     "haciz", "vazgec", "ertele", "odenmemesi", "dagitilmamasi",
                     "dagitmama", "bedelli")


def _sade(metin: str) -> str:
    """Küçük harf + Türkçe karakterleri sadeleştir (ı→i, ş→s ...)."""
    t = (metin or "").replace("İ", "i").replace("I", "ı").lower()
    t = t.translate(str.maketrans("ıçğöşü", "icgosu"))
    t = unicodedata.normalize("NFKD", t)
    return "".join(c for c in t if not unicodedata.combining(c))


def son_bildirimler(simdi=None) -> list:
    """Dün ve bugünün borsada işlem gören şirket bildirimleri (KAP 'bildirim sorgu' ile, tek istek).
    Her kayıt: subject, summary, kod, publishDate, disclosureIndex."""
    from datetime import datetime, timedelta, timezone
    from zoneinfo import ZoneInfo
    simdi = simdi or datetime.now(timezone.utc).astimezone(ZoneInfo("Europe/Istanbul"))
    govde = {"fromDate": (simdi - timedelta(days=1)).strftime("%d.%m.%Y"), "toDate": simdi.strftime("%d.%m.%Y"),
             "disclosureTypes": None, "memberTypes": ["IGS"], "mkkMemberOid": None}
    r = requests.post(LISTE_URL, json=govde, headers={**HEADERS, "Content-Type": "application/json"}, timeout=30)
    r.raise_for_status()
    veri = r.json()
    if not isinstance(veri, list):
        raise RuntimeError(f"KAP beklenmeyen yanit: {str(veri)[:200]}")
    out = []
    for x in veri:
        b = x.get("disclosureBasic") if isinstance(x, dict) else None
        if not isinstance(b, dict):
            continue
        out.append({"subject": b.get("title") or "", "summary": b.get("summary") or "",
                    "kod": (b.get("stockCode") or "").split(",")[0].strip(),
                    "publishDate": b.get("publishDate") or "", "disclosureIndex": b.get("disclosureIndex")})
    return out


def onemli_mi(b: dict) -> bool:
    konu, ozet = _sade(b.get("subject", "")), _sade(b.get("summary", ""))
    if any(h in konu for h in HARIC_KONULAR):
        return False
    if any(o in ozet for o in OLUMSUZ_KELIMELER):
        return False
    metin = konu + " " + ozet
    return any(k in metin for k in ONEMLI_KELIMELER)


def secilenler(bildirimler: list, son_index: int) -> list:
    out = []
    for b in bildirimler:
        try:
            idx = int(b.get("disclosureIndex"))
        except (TypeError, ValueError):
            continue
        if idx <= son_index:
            continue
        if not b.get("kod") or not onemli_mi(b):
            continue
        out.append({**b, "idx": idx})
    return sorted(out, key=lambda x: x["idx"])


def mesaj_metni(haberler: list) -> str:
    satirlar = [f"📰 KAP – ÖNEMLİ HABER ({len(haberler)})", ""]
    for h in haberler[:MESAJ_MAX]:
        saat = str(h.get("publishDate", ""))[-8:-3]
        ozet = re.sub(r"\s+", " ", str(h.get("summary", "")).strip())[:160]
        satirlar += [f"▶ {h['kod']} · {saat} · {h.get('subject', '')}",
                     ozet,
                     BILDIRIM_URL.format(idx=h["idx"]), ""]
    if len(haberler) > MESAJ_MAX:
        satirlar += [f"... ve {len(haberler) - MESAJ_MAX} haber daha (kap.org.tr)", ""]
    satirlar.append("Haber bildirimidir, AL kararı değildir. Fiyat tepkisini ve robot listesini kontrol et. "
                    "Tarama aracıdır, yatırım tavsiyesi değildir.")
    return "\n".join(satirlar)


def telegram_gonder(mesaj: str) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        raise RuntimeError("Telegram Secrets eksik.")
    r = requests.post(f"https://api.telegram.org/bot{token}/sendMessage",
                      json={"chat_id": chat_id, "text": mesaj[:3900], "disable_web_page_preview": True},
                      timeout=25)
    r.raise_for_status()
    if not r.json().get("ok"):
        raise RuntimeError("Telegram mesaj gonderilemedi.")


def _tarih(metin):
    """'22.12.2026 18:42:09' → datetime (İstanbul yerel, saat dilimsiz)."""
    from datetime import datetime
    try:
        return datetime.strptime(str(metin).strip(), "%d.%m.%Y %H:%M:%S")
    except (TypeError, ValueError):
        return None


def _durum_oku() -> dict:
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _durum_yaz(durum: dict) -> None:
    STATE_FILE.write_text(json.dumps(durum, ensure_ascii=False, indent=2), encoding="utf-8")


def calistir(gonder=telegram_gonder) -> None:
    print("KAP HABER KONTROLU")
    durum = _durum_oku()
    kap = durum.get("kap") if isinstance(durum.get("kap"), dict) else {}
    try:
        bildirimler = son_bildirimler()
    except Exception as e:
        print(f"KAP listesi alinamadi; bu tur atlandi ({type(e).__name__}: {e}).")
        return
    if not bildirimler:
        print("KAP listesi bos; bu tur atlandi.")
        return
    en_buyuk = max(int(b.get("disclosureIndex") or 0) for b in bildirimler)
    son_index = int(kap.get("son_index") or 0)
    if son_index <= 0:
        # İlk çalışma: yalnız son İLK_CALISMA_SAAT saatin haberleri gönderilir (dünkü akşam haberleri dahil).
        from datetime import datetime, timedelta
        from zoneinfo import ZoneInfo
        sinir = datetime.now(ZoneInfo("Europe/Istanbul")).replace(tzinfo=None) - timedelta(hours=ILK_CALISMA_SAAT)
        eski = [int(b["disclosureIndex"]) for b in bildirimler
                if _tarih(b.get("publishDate")) and _tarih(b.get("publishDate")) < sinir]
        son_index = max(eski) if eski else min(int(b.get("disclosureIndex") or 0) for b in bildirimler) - 1
        print(f"KAP ilk calisma: son {ILK_CALISMA_SAAT} saatin haberleri kontrol edilecek.")
    if en_buyuk <= son_index:
        print("KAP: yeni bildirim yok.")
        return
    haberler = secilenler(bildirimler, son_index)
    print(f"KAP: {en_buyuk - son_index} yeni bildirim numarasi, {len(haberler)} onemli haber.")
    if haberler:
        try:
            gonder(mesaj_metni(haberler))
            print("KAP haber mesaji gonderildi:", ", ".join(h["kod"] for h in haberler))
        except Exception as e:
            print(f"KAP haber mesaji gonderilemedi; tekrar denenecek ({type(e).__name__}: {e}).")
            return   # son_index ilerletilmez: bir sonraki turda tekrar denenir
    kap["son_index"] = en_buyuk
    durum["kap"] = kap
    _durum_yaz(durum)


if __name__ == "__main__":
    calistir()
