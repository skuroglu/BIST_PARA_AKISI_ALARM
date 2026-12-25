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
BEKLEYEN_MAX = 40       # tepkisi henüz belli olmayan, izlenen en fazla haber
# Filtre (kullanıcı isteği): yalnız 🟢 (haber + fiyat artıda + hacim yüksek) haberler gönderilir.
# 🔴 (fiyat düşüyor) haber YALNIZ elindeki hisselerdeyse (HISSELERIM) gönderilir.
# 🟡/⏳ haberler gönderilmez; o seans boyunca izlenir, 🟢'ye dönerse o an gönderilir.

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


def piyasa_tepkisi(kod: str, simdi=None):
    """Haberin fiyat/hacim tepkisi (Yahoo, ~15 dk gecikmeli). Gün içi hacim, seansın geçen payına göre ölçeklenir.
    (günlük %, ölçekli hacim oranı, etiket) döner; veri yoksa (None, None, '⚪ veri yok')."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    try:
        r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{kod}.IS?interval=1d&range=10d",
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=12)
        r.raise_for_status()
        res = (r.json().get("chart", {}).get("result") or [None])[0]
        meta = res.get("meta", {})
        # DİKKAT: chartPreviousClose, 10 günlük aralığın ÖNCESİNDEKİ kapanıştır; dünkü kapanış değildir.
        kapanislar = [float(c) for c in ((res.get("indicators", {}).get("quote") or [{}])[0].get("close") or [])
                      if c is not None]
        fiyat = meta.get("regularMarketPrice")
        onceki = meta.get("previousClose") or (kapanislar[-2] if len(kapanislar) >= 2 else None)
        gunluk = (float(fiyat) / float(onceki) - 1) * 100 if fiyat and onceki else None
        hac = [float(v) for v in ((res.get("indicators", {}).get("quote") or [{}])[0].get("volume") or [])
               if v is not None and float(v) > 0]
        oran = None
        if len(hac) >= 3:
            ort = sum(hac[:-1][-5:]) / len(hac[:-1][-5:])
            oran = hac[-1] / ort if ort > 0 else None
        simdi = simdi or datetime.now(timezone.utc).astimezone(ZoneInfo("Europe/Istanbul"))
        dk = simdi.hour * 60 + simdi.minute - (10 * 60 + 15)   # 10:00 açılış + ~15 dk gecikme
        pay = max(min(dk / 465, 1.0), 0.0) ** 0.7 if simdi.weekday() < 5 else 1.0
        if oran is not None and 0 < pay < 1:
            oran = oran / max(pay, 0.15)
    except Exception:
        return None, None, "⚪ fiyat verisi yok"
    if gunluk is None:
        etiket = "⚪ fiyat verisi yok"
    elif gunluk <= -1.0:
        etiket = "🔴 piyasa olumsuz karşılıyor"
    elif gunluk >= 1.0 and (oran or 0) >= 1.3:
        etiket = "🟢 piyasa olumlu karşılıyor (fiyat + hacim)"
    elif gunluk >= 1.0:
        etiket = "🟡 fiyat artıda ama hacim zayıf"
    else:
        etiket = "🟡 henüz belirgin tepki yok"
    return gunluk, oran, etiket


def haber_sonrasi(kod: str, yayin):
    """(anlık fiyat, haberden beri %). Seans içi haberde baz = haberden önceki son 5 dk mumu;
    seans dışı haberde baz = haberden önceki son resmi kapanış (Yahoo, ~15 dk gecikmeli). Veri yoksa (None, None)."""
    from datetime import datetime, time
    from zoneinfo import ZoneInfo
    tz = ZoneInfo("Europe/Istanbul")
    pub = _tarih(yayin)
    if pub is None:
        return None, None

    def _grafik(aralik, sure):
        r = requests.get(f"https://query1.finance.yahoo.com/v8/finance/chart/{kod}.IS?interval={aralik}&range={sure}",
                         headers={"User-Agent": "Mozilla/5.0"}, timeout=12)
        r.raise_for_status()
        res = (r.json().get("chart", {}).get("result") or [None])[0]
        kap = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
        return res.get("meta", {}), [(datetime.fromtimestamp(t, tz), float(c))
                                     for t, c in zip(res.get("timestamp") or [], kap) if c is not None]
    try:
        seans_ici = pub.weekday() < 5 and time(10, 0) <= pub.time() < time(17, 55)
        if seans_ici:
            meta, mumlar = _grafik("5m", "5d")
            hedef = pub.replace(tzinfo=tz)
            once = [c for t, c in mumlar if t.timestamp() + 300 <= hedef.timestamp()]
        else:
            meta, mumlar = _grafik("1d", "1mo")
            sinir = pub.date() if pub.time() >= time(18, 0) else None
            once = [c for t, c in mumlar if (t.date() <= sinir if sinir else t.date() < pub.date())]
        fiyat = meta.get("regularMarketPrice")
        fiyat = float(fiyat) if fiyat else None
        baz = once[-1] if once else None
        return fiyat, ((fiyat / baz - 1) * 100 if fiyat and baz else None)
    except Exception:
        return None, None


def _tepki_olculur_mu(yayin, simdi=None) -> bool:
    """Haber, şu anki seansta fiyata yansıyabildiyse True (seans 10:00-18:00, hafta içi)."""
    from datetime import datetime, time, timezone
    from zoneinfo import ZoneInfo
    pub = _tarih(yayin)
    simdi = simdi or datetime.now(timezone.utc).astimezone(ZoneInfo("Europe/Istanbul")).replace(tzinfo=None)
    if pub is None or simdi.weekday() >= 5 or not (time(10, 15) <= simdi.time() <= time(18, 15)):
        return False
    if pub.date() == simdi.date():
        return pub.time() < time(18, 0)           # bugün seans bitmeden yayınlandı
    return pub < simdi                              # önceki gün/gece haberi: bugünkü seans tepkisi geçerli


def _tepki(h, tepki=piyasa_tepkisi, cache=None, simdi=None):
    """Haberin şu anki tepkisi: (sınıf, günlük %, hacim, etiket). sınıf: yesil / kirmizi / bekle."""
    if not _tepki_olculur_mu(h.get("publishDate"), simdi):
        return "bekle", None, None, "⏳ seans dışı"
    kod = h["kod"]
    if cache is not None and kod in cache:
        gunluk, oran, etiket = cache[kod]
    else:
        gunluk, oran, etiket = tepki(kod)
        if cache is not None:
            cache[kod] = (gunluk, oran, etiket)
    sinif = "yesil" if etiket.startswith("🟢") else ("kirmizi" if etiket.startswith("🔴") else "bekle")
    return sinif, gunluk, oran, etiket


def _son_gun(yayin):
    """Haberin tepkisinin izlendiği son gün: 17:00 öncesi seans haberi → o gün;
    17:00 sonrası / akşam / hafta sonu haberi → sonraki iş günü de izlenir (fiyata yansıma süresi az kaldığı için)."""
    from datetime import time, timedelta
    pub = _tarih(yayin)
    if pub is None:
        return None
    gun = pub.date()
    if pub.weekday() < 5 and pub.time() < time(17, 0):
        return gun
    gun += timedelta(days=1)
    while gun.weekday() >= 5:
        gun += timedelta(days=1)
    return gun


def _satir(h, gunluk, oran, etiket, not_=""):
    saat = str(h.get("publishDate", ""))[-8:-3]
    ozet = re.sub(r"\s+", " ", str(h.get("summary", "")).strip())[:160]
    oz = []
    fiyat, beri = h.get("_anlik") or (None, None)
    if fiyat is not None:
        oz.append(f"fiyat {fiyat:.2f}".replace(".", ","))
    if beri is not None and (gunluk is None or abs(beri - gunluk) > 0.05):   # gece haberinde ikisi aynıdır
        oz.append(f"haberden beri %{beri:+.2f}".replace(".", ","))
    if gunluk is not None:
        oz.append(f"bugün %{gunluk:+.2f}".replace(".", ","))
    if oran is not None:
        oz.append(f"hacim {oran:.1f}x".replace(".", ","))
    return [f"▶ {h['kod']} · {saat} · {h.get('subject', '')}{not_}", ozet,
            etiket + (f" ({' · '.join(oz)})" if oz else ""), BILDIRIM_URL.format(idx=h["idx"]), ""]


def mesaj_metni(yesil: list, kirmizi: list) -> str:
    """yesil/kirmizi: [(haber, günlük, hacim, etiket, not)]"""
    satirlar = []
    if yesil:
        satirlar += [f"📰🟢 KAP – LİSTEDEKİ HİSSEDE OLUMLU HABER ({len(yesil)})", ""]
        for x in yesil[:MESAJ_MAX]:
            satirlar += _satir(*x)
        if len(yesil) > MESAJ_MAX:
            satirlar += [f"... ve {len(yesil) - MESAJ_MAX} haber daha (kap.org.tr)", ""]
    if kirmizi:
        satirlar += [f"⚠️🔴 KAP – ELİNDEKİ HİSSEDE OLUMSUZ TEPKİ ({len(kirmizi)})", ""]
        for x in kirmizi[:MESAJ_MAX]:
            satirlar += _satir(*x)
    satirlar.append("Yatırım tavsiyesi değildir.")
    return "\n".join(satirlar)


def elindeki_hisseler():
    """HISSELERIM listesi (para_akisi_alarm ile aynı kaynak). Okunamazsa None."""
    try:
        import para_akisi_alarm
        return para_akisi_alarm.takip_listesini_oku()
    except Exception as e:
        print(f"KAP: elindeki hisseler okunamadi ({type(e).__name__}: {e}).")
        return None


ROBOT_REPO = "skuroglu/BIST100_ROBOT"
ERKEN_DOSYA = "BIST100_Erken_Sinyaller.csv"
IZLENEN_DOSYA = "BIST100_Izlenenler.json"
ERKEN_PENCERE_GUN = 5   # son 5 işgününde ERKEN sinyali almış hisseler "ilgili" sayılır


def _robot_dosya(ad):
    """Robot reposundan (özel) dosya okur; PORTFOY_READ_TOKEN kullanır. Okunamazsa None."""
    token = os.environ.get("PORTFOY_READ_TOKEN", "").strip()
    if not token:
        return None
    try:
        r = requests.get(f"https://api.github.com/repos/{ROBOT_REPO}/contents/{ad}",
                         headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github.raw+json",
                                  "X-GitHub-Api-Version": "2022-11-28"}, params={"ref": "main"}, timeout=30)
        if r.status_code == 404:
            return ""
        r.raise_for_status()
        return r.content.decode("utf-8-sig")
    except Exception as e:
        print(f"KAP: robot dosyasi okunamadi ({ad}: {type(e).__name__}: {e}).")
        return None


def ilgili_hisseler(simdi=None, erken_metin=None, izlenen_metin=None):
    """{hisse: neden}: son 5 işgününün ERKEN sinyalleri + robotun ③ Sonuç / ② Gelişme listesi.
    Hiçbiri okunamazsa None."""
    from datetime import datetime, timedelta, timezone
    from zoneinfo import ZoneInfo
    simdi = simdi or datetime.now(timezone.utc).astimezone(ZoneInfo("Europe/Istanbul")).replace(tzinfo=None)
    erken_metin = _robot_dosya(ERKEN_DOSYA) if erken_metin is None else erken_metin
    izlenen_metin = _robot_dosya(IZLENEN_DOSYA) if izlenen_metin is None else izlenen_metin
    if erken_metin is None and izlenen_metin is None:
        return None
    bas, gun = simdi.date(), 0
    while gun < ERKEN_PENCERE_GUN:
        bas -= timedelta(days=1)
        if bas.weekday() < 5:
            gun += 1
    sonuc = {}
    for satir in (erken_metin or "").strip().splitlines()[1:]:
        p = satir.split(",")
        try:
            t = datetime.strptime(p[0].strip(), "%Y-%m-%d").date()
        except Exception:
            continue
        if bas <= t <= simdi.date():
            sonuc[p[2].strip().upper()] = f"🚀 ERKEN {t.strftime('%d.%m')}"
    try:
        iz = json.loads(izlenen_metin) if izlenen_metin else {}
        t = datetime.strptime(str(iz.get("tarih", "")), "%Y-%m-%d").date() if iz.get("tarih") else None
        if t and (simdi.date() - t).days <= 4:
            for h in iz.get("gelisme") or []:
                sonuc.setdefault(str(h).upper(), "② Gelişme")
            for h in iz.get("sonuc") or []:
                sonuc[str(h).upper()] = "③ Sonuç"
    except Exception as e:
        print(f"KAP: izlenen listesi okunamadi ({type(e).__name__}: {e}).")
    return sonuc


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
    from datetime import datetime as _dt, time as _time, timezone as _tz
    from zoneinfo import ZoneInfo as _Z
    _simdi = _dt.now(_tz.utc).astimezone(_Z("Europe/Istanbul"))
    if _simdi.weekday() < 5 and _simdi.time() < _time(10, 15):
        # Gece/sabah haberleri, açılıştaki fiyat tepkisiyle birlikte 10:15 sonrası ilk turda gönderilir.
        print("KAP: 10:15 oncesi; gece haberleri acilis tepkisiyle birlikte sonraki turda gonderilecek.")
        return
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
        print("KAP: yeni bildirim yok; izlenen haberlerin tepkisi kontrol ediliyor.")
        _filtrele_gonder(kap, [], gonder, durum)
        return
    haberler = secilenler(bildirimler, son_index)
    print(f"KAP: {en_buyuk - son_index} yeni bildirim numarasi, {len(haberler)} onemli haber.")
    kap["son_index"] = en_buyuk
    _filtrele_gonder(kap, haberler, gonder, durum)


def _filtrele_gonder(kap, haberler, gonder, durum, tepki=piyasa_tepkisi, elinde=elindeki_hisseler, simdi=None,
                     anlik=haber_sonrasi, ilgili=None):
    """Yeni + bekleyen haberleri değerlendirir; 🟢'leri ve elindeki hisselerin 🔴'lerini gönderir."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo
    simdi = simdi or datetime.now(timezone.utc).astimezone(ZoneInfo("Europe/Istanbul")).replace(tzinfo=None)
    bekleyen = [h for h in (kap.get("bekleyen") or []) if isinstance(h, dict)]
    bekleyen = [h for h in bekleyen if _son_gun(h.get("publishDate")) and _son_gun(h.get("publishDate")) >= simdi.date()]
    gorulen = {h["idx"] for h in bekleyen}
    adaylar = bekleyen + [{k: h.get(k) for k in ("idx", "kod", "subject", "summary", "publishDate")}
                          for h in haberler if h["idx"] not in gorulen]
    cache, yesil, kirmizi, kalan = {}, [], [], []
    portfoy = None
    ilgili_set = ilgili if ilgili is not None else "oku"
    for h in adaylar:
        sinif, gunluk, oran, etiket = _tepki(h, tepki, cache, simdi)
        not_ = "" if h["idx"] not in gorulen else " (önceki haber, tepki şimdi geldi)"
        if sinif == "yesil":
            # Filtre (kullanıcı isteği): 🟢 yalnız ERKEN / ③ Sonuç / ② Gelişme listesindeki hisseler için gelir.
            if ilgili_set == "oku":
                ilgili_set = ilgili_hisseler(simdi)
                if ilgili_set is None:
                    print("KAP: ERKEN/robot listesi okunamadi; 🟢 haberler bekletiliyor.")
                    ilgili_set = {}
            neden = ilgili_set.get(h["kod"])
            if neden:
                yesil.append((h, gunluk, oran, etiket, f"{not_} · {neden}"))
                continue
            kalan.append(h)   # listede değil: o seans izlenir (sonradan listeye girerse gönderilir)
            continue
        if sinif == "kirmizi" and not h.get("kirmizi_gonderildi"):
            if portfoy is None:
                portfoy = elinde() or set()
            if h["kod"] in portfoy:
                kirmizi.append((h, gunluk, oran, etiket, " · ELİNDEKİ HİSSE"))
                h = {**h, "kirmizi_gonderildi": True}
        kalan.append(h)   # 🟡 / ⏳ / portföy dışı 🔴: o seans boyunca izlenir (🟢'ye dönerse gönderilir)
    if yesil or kirmizi:
        for liste in (yesil, kirmizi):
            for i, x in enumerate(liste):
                liste[i] = ({**x[0], "_anlik": anlik(x[0]["kod"], x[0].get("publishDate"))},) + tuple(x[1:])
        try:
            gonder(mesaj_metni(yesil, kirmizi))
            print("KAP mesaji gonderildi:", ", ".join(x[0]["kod"] for x in yesil + kirmizi))
        except Exception as e:
            print(f"KAP mesaji gonderilemedi; tekrar denenecek ({type(e).__name__}: {e}).")
            return   # durum ilerletilmez
    else:
        print(f"KAP: gonderilecek (🟢 / elindeki 🔴) haber yok; izlenen {len(kalan)} haber.")
    kap["bekleyen"] = sorted(kalan, key=lambda x: x["idx"])[-BEKLEYEN_MAX:]
    durum["kap"] = kap
    _durum_yaz(durum)


if __name__ == "__main__":
    calistir()
