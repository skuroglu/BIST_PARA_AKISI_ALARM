        try:
            onceki_bildirilen_tutar = float(onceki_bildirilen_tutar)
        except (TypeError, ValueError):
            onceki_bildirilen_tutar = None

        cok_guclu_yeni_hareket = (
            devam_eden
            and ani_hareket
            and degisim_5dk >= degisim_esigi * STRONG_CHANGE_MULTIPLIER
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
        sirali = sorted(kayitlar.items(), key=lambda kv: (not kv[1][3], -kv[1][0]))[:MAX_HISSE_BLOK]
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
        "last_alert": last_alert,
        "last_alert_amount": last_alert_amount
    }
    STATE_FILE.write_text(
        json.dumps(yeni_durum, ensure_ascii=False, indent=2),
        encoding="utf-8"
    )
    print("Durum dosyasi yazildi.")
    print("ALARM KONTROLU TAMAMLANDI")


if __name__ == "__main__":
    main()
