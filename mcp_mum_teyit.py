"""BorsaMCP Streamable-HTTP istemcisi ve 5m/15m mum teyidi.

Gerekli ortam degiskenleri:
  BIST_MCP_URL        Varsayilan: https://borsa.surucu.dev/mcp
  BIST_MCP_TOKEN      (yalnizca sunucu bearer token istiyorsa)
  BIST_MCP_MUM_ZAMAN  Opsiyonel: "baslangic" (varsayilan) veya "bitis".
                      MCP'den gelen 'date' alani mumun BASLANGIC saatiyse
                      baslangic, BITIS saatiyse bitis yazin.

Gerekli paket: mcp (Python MCP SDK)

Bu modul tek basina alarm gondermez, dosya yazmaz ve AL karari uretmez.
Yalnizca 5m/15m mum verisini alir ve teyit sonucunu dondurur.

Kurallar:
  - Yalnizca TAMAMLANMIS mumlar kullanilir (acik mum dislanir).
  - Mum verisi seans acikken bayatsa sonuc UNKNOWN olur.
  - 5m yon: son 3 tamamlanmis mumun kapanisina bakilir.
  - 15m yon: son 2 tamamlanmis mumun kapanisina bakilir (ayni gun).
  - 5m/15m ikisi de YUKARI olsa bile son 3 mum hacmi onceki mumlara gore
    belirgin zayifsa sonuc MIXED olur.

Donus sozlugu eski surumle uyumludur (symbol, status, direction_5m,
direction_15m, last_5m, last_15m, source, error). Yeni alanlar eklenmistir:
price, volume_ratio_5m, volume_ok, reasons, notes, data_time.
"""
from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple
from zoneinfo import ZoneInfo

DEFAULT_MCP_URL = "https://borsa.surucu.dev/mcp"
TOOL_NAME = "get_intraday_ohlc"
ISTANBUL = ZoneInfo("Europe/Istanbul")

MUM_ZAMAN_MODU = (os.getenv("BIST_MCP_MUM_ZAMAN") or "baslangic").strip().lower()
HACIM_ORAN_MIN = 0.9      # son 3 mum ort. hacmi / onceki mumlar ort. hacmi
HACIM_ONCEKI_MUM = 12     # karsilastirma icin en fazla bu kadar onceki mum
HACIM_ONCEKI_MIN = 3      # hacim karsilastirmasi icin en az onceki mum sayisi
GECIKME_PAYI_DK = 10      # veri gecikmesi payi (bayatlik kontrolu icin)


# ---------------------------------------------------------------------------
# MCP istemcisi
# ---------------------------------------------------------------------------

def _json_from_tool_result(result: Any) -> Dict[str, Any]:
    """MCP CallToolResult icindeki JSON verisini guvenli sekilde ayiklar."""
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict):
        return structured

    content = getattr(result, "content", None) or []
    for item in content:
        text = getattr(item, "text", None)
        if not text:
            continue
        try:
            parsed = json.loads(text)
            if isinstance(parsed, dict):
                return parsed
        except (TypeError, ValueError):
            continue
    raise RuntimeError("MCP yanitinda okunabilir OHLC JSON verisi bulunamadi.")


async def _mcp_candles_async(symbol: str, interval: str, period: str) -> Dict[str, Any]:
    try:
        from mcp import ClientSession
        from mcp.client.streamable_http import streamablehttp_client
    except ImportError as exc:
        raise RuntimeError("MCP istemci paketi kurulu degil. 'pip install mcp' gerekli.") from exc

    url = (os.getenv("BIST_MCP_URL") or DEFAULT_MCP_URL).strip()
    if not url:
        raise RuntimeError("BIST_MCP_URL bos olamaz.")

    headers = {}
    token = os.getenv("BIST_MCP_TOKEN", "").strip()
    if token:
        headers["Authorization"] = f"Bearer {token}"

    # SDK surumleri headers parametresini destekler; desteklemeyen surumlerde
    # token tanimliysa acik hata verilir, kimlik dogrulama sessizce atlanmaz.
    try:
        transport = streamablehttp_client(url, headers=headers or None)
    except TypeError:
        if headers:
            raise RuntimeError("Kurulu MCP SDK headers parametresini desteklemiyor; MCP SDK guncellenmeli.")
        transport = streamablehttp_client(url)

    async with transport as streams:
        read_stream, write_stream = streams[0], streams[1]
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            result = await session.call_tool(
                TOOL_NAME,
                arguments={"symbol": symbol, "interval": interval, "period": period},
            )
            if getattr(result, "isError", False):
                raise RuntimeError(f"MCP {interval} veri hatasi: {_json_from_tool_result(result)}")
            return _json_from_tool_result(result)


def mcp_mum_verisi(symbol: str, interval: str, period: str = "1d") -> Dict[str, Any]:
    symbol = str(symbol or "").strip().upper().replace(".IS", "")
    if not symbol or not symbol.replace(".", "").isalnum():
        raise ValueError("Gecersiz BIST hisse kodu.")
    if interval not in ("5m", "15m"):
        raise ValueError("interval yalnizca 5m veya 15m olabilir.")
    if period not in ("1d", "5d"):
        raise ValueError("period yalnizca 1d veya 5d olabilir.")
    return asyncio.run(_mcp_candles_async(symbol, interval, period))


# ---------------------------------------------------------------------------
# Mum temizleme / zaman
# ---------------------------------------------------------------------------

def _valid_candles(payload: Dict[str, Any]) -> List[Dict[str, Any]]:
    rows = payload.get("data")
    if not isinstance(rows, list):
        raise RuntimeError("MCP yanitinda data mum listesi bulunamadi.")
    cleaned = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            zaman = None
            for alan in ("date", "time", "datetime", "timestamp"):
                if row.get(alan) is not None:
                    zaman = row.get(alan)
                    break
            candle = {
                "date": zaman,
                "open": float(row["open"]),
                "high": float(row["high"]),
                "low": float(row["low"]),
                "close": float(row["close"]),
                "volume": float(row.get("volume") or 0),
            }
        except (KeyError, TypeError, ValueError):
            continue
        cleaned.append(candle)
    if not cleaned:
        raise RuntimeError("MCP mum verisi bos veya okunamadi.")
    return cleaned


def _parse_time(value: Any) -> Optional[datetime]:
    """Mum zamanini UTC datetime'a cevirir; cevrilemezse None."""
    if value is None or value == "":
        return None
    try:
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            number = float(value)
        elif isinstance(value, str) and value.strip().isdigit() and len(value.strip()) >= 10:
            number = float(value.strip())
        else:
            number = None

        if number is not None:
            if number > 1e11:  # milisaniye
                number /= 1000.0
            return datetime.fromtimestamp(number, timezone.utc)

        text = str(value).strip().replace("Z", "+00:00")
        parsed = datetime.fromisoformat(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=ISTANBUL)  # saat dilimsiz zaman TR saati varsayilir
        return parsed.astimezone(timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def _seans_acik(now: datetime) -> bool:
    yerel = now.astimezone(ISTANBUL)
    if yerel.weekday() >= 5:
        return False
    dakika = yerel.hour * 60 + yerel.minute
    return 10 * 60 <= dakika < 18 * 60


def _tamamlanmis_mumlar(
    candles: List[Dict[str, Any]], dakika: int, now: datetime
) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Yalnizca kapanmis mumlari dondurur. Zaman okunamazsa son mum acik sayilir."""
    notlar: List[str] = []
    parsed = [(c, _parse_time(c.get("date"))) for c in candles]

    if any(t is not None for _, t in parsed):
        sonuc = []
        for candle, t in parsed:
            if t is None:
                continue
            bitis = t if MUM_ZAMAN_MODU == "bitis" else t + timedelta(minutes=dakika)
            if bitis <= now:
                kopya = dict(candle)
                kopya["_bitis"] = bitis
                sonuc.append(kopya)
        sonuc.sort(key=lambda c: c["_bitis"])
        return sonuc, notlar

    notlar.append(f"{dakika}dk mum zamani okunamadi")
    sonuc = [dict(c) for c in candles]
    if _seans_acik(now) and sonuc:
        sonuc = sonuc[:-1]
        notlar.append(f"{dakika}dk son mum acik varsayildi ve dislandi")
    return sonuc, notlar


def _ayni_gun(candles: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Son mumla ayni Istanbul gununde olan mumlari tutar (gun arasi kiyas yapilmaz)."""
    if not candles or candles[-1].get("_bitis") is None:
        return candles
    son_gun = (candles[-1]["_bitis"] - timedelta(seconds=1)).astimezone(ISTANBUL).date()
    return [
        c for c in candles
        if c.get("_bitis") is not None
        and (c["_bitis"] - timedelta(seconds=1)).astimezone(ISTANBUL).date() == son_gun
    ]


def _taze_mi(candles: List[Dict[str, Any]], dakika: int, now: datetime) -> bool:
    """Seans aciksa son tamamlanmis mum cok eskiyse veri bayat sayilir."""
    if not _seans_acik(now):
        return True
    son = candles[-1].get("_bitis") if candles else None
    if son is None:
        return True  # zaman bilinmiyorsa bayatlik olculemez
    return (now - son) <= timedelta(minutes=dakika * 2 + GECIKME_PAYI_DK)


# ---------------------------------------------------------------------------
# Yon ve hacim
# ---------------------------------------------------------------------------

def _yon_5dk(candles: List[Dict[str, Any]]) -> str:
    """Son 3 tamamlanmis 5dk mumun kapanisina gore yon."""
    c1, c2, c3 = (c["close"] for c in candles[-3:])
    if c3 > c1 and c3 >= c2:
        return "UP"
    if c3 < c1 and c3 <= c2:
        return "DOWN"
    return "FLAT"


def _yon_15dk(candles: List[Dict[str, Any]]) -> str:
    """Son iki tamamlanmis 15dk mumun kapanis yonu."""
    previous, latest = candles[-2], candles[-1]
    if latest["close"] > previous["close"] and latest["close"] >= latest["open"]:
        return "UP"
    if latest["close"] < previous["close"] and latest["close"] <= latest["open"]:
        return "DOWN"
    return "FLAT"


def _hacim_orani(candles: List[Dict[str, Any]]) -> Optional[float]:
    """Son 3 mum ortalama hacmi / ondeki mumlarin ortalamasi. Yetersizse None."""
    son3 = [c["volume"] for c in candles[-3:]]
    onceki = [c["volume"] for c in candles[:-3][-HACIM_ONCEKI_MUM:]]
    if len(onceki) < HACIM_ONCEKI_MIN:
        return None
    onceki_ort = sum(onceki) / len(onceki)
    if onceki_ort <= 0:
        return None
    return (sum(son3) / len(son3)) / onceki_ort


def _temiz(candle: Dict[str, Any]) -> Dict[str, Any]:
    """Cikti sozlugune konacak mumdan ic alanlari ayirir."""
    sonuc = {k: v for k, v in candle.items() if not k.startswith("_")}
    if candle.get("_bitis") is not None:
        sonuc["end_utc"] = candle["_bitis"].isoformat()
    return sonuc


# ---------------------------------------------------------------------------
# Ana degerlendirme
# ---------------------------------------------------------------------------

def _degerlendir(
    symbol: str,
    ham5: List[Dict[str, Any]],
    ham15: List[Dict[str, Any]],
    now: datetime,
) -> Dict[str, Any]:
    notes: List[str] = []
    reasons: List[str] = []

    five, n5 = _tamamlanmis_mumlar(ham5, 5, now)
    fifteen, n15 = _tamamlanmis_mumlar(ham15, 15, now)
    notes += n5 + n15

    five = _ayni_gun(five)
    fifteen = _ayni_gun(fifteen)

    if len(five) < 3:
        raise RuntimeError(f"Yeterli tamamlanmis 5dk mum yok ({len(five)}/3).")
    if len(fifteen) < 2:
        raise RuntimeError(f"Yeterli tamamlanmis 15dk mum yok ({len(fifteen)}/2).")
    if not _taze_mi(five, 5, now):
        raise RuntimeError("5dk mum verisi bayat (seans acikken son mum cok eski).")
    if not _taze_mi(fifteen, 15, now):
        raise RuntimeError("15dk mum verisi bayat (seans acikken son mum cok eski).")

    dir5 = _yon_5dk(five)
    dir15 = _yon_15dk(fifteen)
    reasons.append(f"5dk yon={dir5}")
    reasons.append(f"15dk yon={dir15}")

    oran = _hacim_orani(five)
    hacim_ok: Optional[bool] = None
    if oran is not None:
        hacim_ok = oran >= HACIM_ORAN_MIN
        reasons.append(f"5dk hacim orani={oran:.2f}x")

    if dir5 == "UP" and dir15 == "UP":
        status = "CONFIRMED_UP"
        if hacim_ok is False:
            status = "MIXED"
            reasons.append("Yukari yon var ama hacim destegi zayif")
    elif dir5 == "DOWN" and dir15 == "DOWN":
        status = "CONFIRMED_DOWN"
    else:
        status = "MIXED"

    return {
        "symbol": symbol,
        "status": status,
        "direction_5m": dir5,
        "direction_15m": dir15,
        "price": five[-1]["close"],
        "volume_ratio_5m": round(oran, 3) if oran is not None else None,
        "volume_ok": hacim_ok,
        "last_5m": _temiz(five[-1]),
        "last_15m": _temiz(fifteen[-1]),
        "data_time": (five[-1].get("_bitis").isoformat() if five[-1].get("_bitis") else None),
        "reasons": reasons,
        "notes": notes,
        "source": "BorsaMCP:get_intraday_ohlc",
        "error": None,
    }


def mum_teyidi(symbol: str, now: Optional[datetime] = None) -> Dict[str, Any]:
    """5m + 15m yonlerini karsilastirir; veri yoksa/bayatsa UNKNOWN dondurur.

    CONFIRMED_UP:   5m ve 15m yukari (hacim de yeterli)
    CONFIRMED_DOWN: 5m ve 15m asagi
    MIXED:          karisik yon veya zayif hacim
    UNKNOWN:        veri/servis hatasi, yetersiz veya bayat mum
    """
    symbol = str(symbol or "").strip().upper().replace(".IS", "")
    simdi = now or datetime.now(timezone.utc)
    try:
        ham5 = _valid_candles(mcp_mum_verisi(symbol, "5m", "1d"))
        ham15 = _valid_candles(mcp_mum_verisi(symbol, "15m", "5d"))
        return _degerlendir(symbol, ham5, ham15, simdi)
    except Exception as exc:
        return {
            "symbol": symbol,
            "status": "UNKNOWN",
            "direction_5m": None,
            "direction_15m": None,
            "price": None,
            "volume_ratio_5m": None,
            "volume_ok": None,
            "last_5m": None,
            "last_15m": None,
            "data_time": None,
            "reasons": [],
            "notes": [],
            "source": "BorsaMCP:get_intraday_ohlc",
            "error": str(exc),
        }


# ---------------------------------------------------------------------------
# Cevrimdisi deneme (internet/MCP gerektirmez)
# ---------------------------------------------------------------------------

def _demo() -> None:
    now = datetime(2026, 11, 24, 14, 30, 5, tzinfo=timezone.utc)  # 17:30 TR, sali

    def seri(dakika: int, adet: int, baslangic: float, adim: float, son_hacim: float):
        yerel = now.astimezone(ISTANBUL)
        taban = yerel.replace(second=0, microsecond=0)
        taban = taban - timedelta(minutes=taban.minute % dakika)
        mumlar = []
        for k in range(adet):
            baslangic_zamani = taban - timedelta(minutes=(adet - k) * dakika)
            kapanis = baslangic + adim * k
            hacim = son_hacim if k >= adet - 3 else 1000.0
            mumlar.append({
                "date": baslangic_zamani.isoformat(),
                "open": kapanis - adim, "high": max(kapanis, kapanis - adim),
                "low": min(kapanis, kapanis - adim), "close": kapanis, "volume": hacim,
            })
        # acik (henuz tamamlanmamis) mum; dislanmali
        mumlar.append({
            "date": taban.isoformat(), "open": 99.0, "high": 99.0, "low": 1.0,
            "close": 1.0, "volume": 1.0,
        })
        return mumlar

    senaryolar = {
        "YUKSELIS": (seri(5, 15, 10.0, 0.02, 1600.0), seri(15, 6, 10.0, 0.08, 1600.0)),
        "DUSUS": (seri(5, 15, 10.0, -0.02, 1600.0), seri(15, 6, 10.0, -0.08, 1600.0)),
        "ZAYIF HACIM": (seri(5, 15, 10.0, 0.02, 100.0), seri(15, 6, 10.0, 0.08, 100.0)),
    }
    for ad, (m5, m15) in senaryolar.items():
        sonuc = _degerlendir("DEMO", m5, m15, now)
        print(f"{ad}: {sonuc['status']} | {sonuc['reasons']} | fiyat={sonuc['price']:.2f}")


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="BorsaMCP 5m/15m mum teyidi")
    parser.add_argument("symbol", nargs="?", help="BIST kodu, or. AKSA")
    parser.add_argument("--demo", action="store_true", help="Sahte verilerle cevrimdisi deneme")
    args = parser.parse_args()

    if args.demo:
        _demo()
    elif args.symbol:
        print(json.dumps(mum_teyidi(args.symbol), ensure_ascii=False, indent=2, default=str))
    else:
        parser.error("Hisse kodu verin veya --demo kullanin.")
