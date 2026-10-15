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
