import argparse
import json
import logging
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

from . import (ayiklayici, cevapci, dinleyici, grup_hafiza, hafiza_snapshot, instagram, kisi_kart, mesajlar, okul_bilgi, resim_hafiza,
               resimler, sohbet)
from .depolama import HEMEN_BEKLE_KODU, HEMEN_KILIT_KODU, Hata, KilitMesgul, Temizle, Yollar, json_oku, json_yaz, kilit


IL_GUN = 120
IL_TUM_GUN = 36_500  # Ek 16 `--tum`: botun görebildiği tüm geçmiş (Instagram has_older=false olana dek).
IL_PARTI, IL_PARTI_KARAKTER, IL_ORTAK = 200, 60_000, 8
KILIT_BEKLE_SN = 60


class Argumanlar(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, allow_abbrev=False, **kwargs)

    def error(self, _):
        self.exit(2, 'Geçersiz komut veya seçenek; yardım için --help kullan.\n')


def pozitif(deger):
    n = int(deger)
    if not 1 <= n <= 365_000:
        raise argparse.ArgumentTypeError('Geçersiz gün sayısı.')
    return n


def argumanlar():
    a = Argumanlar(prog='igbot.py', description='Okul Instagram sohbeti CLI')
    komutlar = a.add_subparsers(dest='komut', required=True)
    komutlar.add_parser('durum', help='Oturum ve seçili grup')
    komutlar.add_parser('gruplar', help='Grup sohbetleri (JSON)')
    cevap = komutlar.add_parser('cevapla', help='Arkadaş grubu için tek cevapçı turu')
    cevap.add_argument('--hemen', action='store_true', help='Yalnız zamanlama beklemesini atla.')
    komutlar.add_parser('dinle', help='Arkadaş grubu için anlık mesaj zili')
    komutlar.add_parser('grup-sec', help='Bir grup seç').add_argument('thread_id')
    for komut in ('tara', 'kontrol'):
        k = komutlar.add_parser(komut, help='Ham mesajlar (JSON)' if komut == 'tara' else 'Ayıklanmış okul bilgisi (JSON)')
        k.add_argument('--gun', type=pozitif, help='İmleçten bağımsız geçmiş aralığı; imleci değiştirmez.')
        k.add_argument('--imlec-ilerletme', action='store_true', help='Okuma sonunda imleci değiştirme.')
        if komut == 'kontrol':
            k.add_argument('--model', help='Bu çağrı için model adı')
            k.add_argument('--yol', help='Bu çağrı için ayıklayıcı yolu')
    d = komutlar.add_parser('iletisim-doldur', help='Okul grubu geçmişinden hoca/okul iletişim bilgisi ekle')
    d.add_argument('--gun', type=pozitif, default=IL_GUN, help=f'Geriye bakılacak gün (varsayılan {IL_GUN}); imleç değişmez.')
    d.add_argument('--tum', action='store_true', help='Görünen tüm geçmiş (sayfalı, partili); imleç değişmez.')
    d.add_argument('--model', help='Bu çağrı için model adı')
    d.add_argument('--yol', help='Bu çağrı için ayıklayıcı yolu')
    t = komutlar.add_parser('okul-temizle', help='okul-bilgi.json tekrar etkinlik/iletişim kayıtlarını birleştir (kuru)')
    t.add_argument('--yaz', action='store_true', help='Kuru çalışma yerine dosyaya yaz')
    kd = komutlar.add_parser('kart-doldur', help='Kişi kartlarını grup hafızası + günlük bağlamdan oluştur (Instagram yok)')
    kd.add_argument('--kuru', action='store_true', help='Yazmadan önizle (kartları yazdırır)')
    kd.add_argument('--uyeler', type=Path, help='Üye listesi JSON ([{uid, kullanici, ad}]); yoksa kart dosyasındaki')
    h = komutlar.add_parser('hafiza', help='Arkadaş grubu hafızasını yerelde yönet')
    islemler = h.add_subparsers(dest='hafiza_islem', required=True)
    islemler.add_parser('listele')
    islemler.add_parser('sil').add_argument('kayit_id')
    islemler.add_parser('temizle').add_argument('--onay', action='store_true', required=True)
    s = komutlar.add_parser('sohbet', help='Arkadaş grubunda günlük sohbet özelliklerini aç/kapat (Ek 11)')
    s.add_argument('islem', choices=('ac', 'kapat'))
    s.add_argument('ozellik', nargs='?', default='hepsi', choices=(*sohbet.ANAHTARLAR, 'hepsi'))
    y = komutlar.add_parser('yaz', help='Önizle veya tek mesaj gönder')
    y.add_argument('--metin-dosyasi', required=True, type=Path)
    y.add_argument('--gonder', action='store_true', help='Önizleme yerine gerçekten gönder')
    return a


def gruplar(istemci, hesap, temizle):
    sonuc = {}
    imlec = None
    gorulen = set()
    for _ in range(5):
        sohbetler, imlec = instagram.grup_listesi_sayfasi(istemci, imlec)
        for grup in sohbetler:
            tid = instagram.thread_id(str(grup['thread_id']))
            kisiler = {str(u['pk']) for u in grup['users'] or [] if 'pk' in u} | {str(hesap.pk)}
            sonuc[tid] = {'thread_id': tid, 'baslik': grup['thread_title'], 'uye_sayisi': len(kisiler)}
        if not imlec or imlec in gorulen:
            break
        gorulen.add(imlec)
    return temizle(list(sonuc.values()))


def _partiler(mesaj_listesi):
    """Eskiden yeniye ardışık partiler; her parti öncekinin son birkaç mesajını bağlam için tekrar eder."""
    partiler, i = [], 0
    while i < len(mesaj_listesi):
        j, harf = i, 0
        while j < len(mesaj_listesi) and j - i < IL_PARTI and (harf + len(mesaj_listesi[j]['metin']) <= IL_PARTI_KARAKTER or j == i):
            harf += len(mesaj_listesi[j]['metin'])
            j += 1
        partiler.append(mesaj_listesi[max(0, i - IL_ORTAK):j])
        i = j
    return partiler


def iletisim_doldur(args, config, yollar, istemci, hesap, tid, simdi, temizle, runner):
    """Okul grubunun son N gününü imleç değiştirmeden okur; yalnız `iletisim` birikimine ekler."""
    arkadas = cevapci.ayar(config)['thread_id']
    if isinstance(arkadas, str) and arkadas.isdecimal() and int(arkadas) == int(tid):
        raise Hata(5, 'iletisim-doldur yalnız okul grubunda çalışır.')
    model, yol = ayiklayici.secenekler(config, args.model, args.yol)
    an = simdi()
    kisiler = set()
    gun = IL_TUM_GUN if args.tum else args.gun
    okunan, eksik = mesajlar.gecmis(istemci, hesap, tid, config.get('grup') or tid, gun, an, temizle, kisiler=kisiler)
    partiler = _partiler(okunan)
    bulunan, basarisiz = {}, 0
    for parti in partiler:
        try:
            sonuc = ayiklayici.ayikla(parti, model, yol, yollar, an, temizle, runner=runner, yalniz_iletisim=True)
        except Hata as exc:
            if exc.kod != 6:
                raise
            basarisiz += 1
            continue
        yeni = sonuc.get('iletisim', [])
        if yeni:
            with kilit(yollar, bekle=KILIT_BEKLE_SN):
                okul_bilgi.iletisim_ekle(yollar, tid, yeni, an, kisiler)
            for k in yeni:
                bulunan[(k['kisi'], k['tur'], k['deger'])] = k['tur']
    toplam = len(okul_bilgi.iletisim_oku(okul_bilgi.oku(yollar, tid)))
    turler = {}
    for t in bulunan.values():
        turler[t] = turler.get(t, 0) + 1
    # Değerler/mesaj metinleri çıktıya girmez; yalnız sayılar.
    return {'gun': 'tum' if args.tum else args.gun, 'mesaj_sayisi': len(okunan),
            'en_eski': okunan[0]['zaman'][:10] if okunan else None, 'parti': len(partiler), 'basarisiz_parti': basarisiz,
            'eksik': eksik, 'bulunan': len(bulunan), 'turler': turler, 'toplam_kayit': toplam}, basarisiz


def yaz(args, istemci, yollar, tid, baslik, simdi, temizle):
    try:
        with args.metin_dosyasi.open(encoding='utf-8') as f:
            metin = f.read(65_537)
    except (OSError, UnicodeError):
        raise Hata(5, 'Mesaj dosyası okunamadı.') from None
    if not metin.strip() or len(metin) > 65_536:
        raise Hata(5, 'Mesaj boş veya çok uzun.')
    guvenli_metin = temizle(metin)
    if not args.gonder:
        return {'gonderildi': False, 'grup': temizle(baslik), 'metin': guvenli_metin}
    if guvenli_metin != metin:
        raise Hata(5, 'Mesaj gizli bilgiye benziyor; gönderilmedi.')
    instagram.sayfa(istemci, tid, limit=0)  # Seçili sohbet hâlâ bir grup olmalı.
    path = yollar.durum / 'yazma.log'
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, 'a', encoding='utf-8') as f:
        os.fchmod(f.fileno(), 0o600)
        instagram.gonder(istemci, tid, metin)
        try:
            f.write(json.dumps({'zaman': mesajlar.iso(simdi()), 'metin': guvenli_metin}, ensure_ascii=False) + '\n')
            f.flush()
            os.fsync(f.fileno())
        except OSError:
            raise Hata(5, 'Mesaj gönderildi ama yazma.log kaydedilemedi; yeniden gönderme.') from None
    return {'gonderildi': True, 'grup': temizle(baslik)}


def sohbet_ayarla(args, yollar):
    """Ek 11: `cevapci.sohbet` anahtarlarını kilit altında yaz (launchd turu kilidi kısa süre tutar; bekleyerek dener)."""
    with kilit(yollar, bekle=KILIT_BEKLE_SN):
        config = json_oku(yollar.config)
        ayarlar = config.get('cevapci')
        if not isinstance(ayarlar, dict):
            raise Hata(5, 'Config içinde cevapci bloğu yok.')
        blok = ayarlar.get('sohbet') if isinstance(ayarlar.get('sohbet'), dict) else {}
        blok = {**{k: v for k, v in sohbet.VARSAYILAN.items() if k not in blok}, **blok}
        for k in (sohbet.ANAHTARLAR if args.ozellik == 'hepsi' else (args.ozellik,)):
            blok[k] = args.islem == 'ac'
        ayarlar['sohbet'] = blok
        json_yaz(yollar.config, config)
    return {'sohbet': sohbet.ayar(ayarlar)}


def okul_temizle(args, yollar):
    """Ek 16: Instagram'a bağlanmaz. Varsayılan kuru çalışma (yalnız sayılar); `--yaz` ana kilit altında yazar."""
    tid = json_oku(yollar.config).get('thread_id')
    if tid is None:
        raise Hata(5, 'Önce grup-sec <thread_id> ile bir grup seç.')
    tid = instagram.thread_id(tid)
    if not args.yaz:
        return okul_bilgi.tekrar_temizle(yollar, tid)
    with kilit(yollar, bekle=KILIT_BEKLE_SN):
        return okul_bilgi.tekrar_temizle(yollar, tid, yaz=True)


def kart_doldur(args, yollar, runner, simdi):
    """Ek 18: Instagram'a gitmeden grup-hafiza.json + gun-baglami.json'dan kişi kartları. Model çağrısı kilit
    dışında; yazma (--kuru değilse) ana kilit altında GÜNCEL kartlara uygulanır."""
    config = json_oku(yollar.config)
    ayarlar = cevapci.ayar(config)
    hedef = instagram.thread_id(ayarlar['thread_id'])
    okul = config.get('thread_id')
    if okul is not None and str(okul) == str(hedef):
        raise Hata(5, 'kart-doldur yalnız arkadaş grubunda çalışır.')
    model, yol = ayiklayici.secenekler({'ayiklayici': ayarlar})
    hesap = json_oku(yollar.cevapci_durum.with_name('hesap-onbellek.json'))
    bot = kisi_kart.kullanici_adi(hesap.get('username'))
    bot_pk = hesap.get('pk')
    if args.uyeler is not None:
        try:
            uyeler = kisi_kart.uyeler_dosyadan(json.loads(args.uyeler.read_text(encoding='utf-8')))
        except (OSError, ValueError):
            raise Hata(5, 'Üye listesi dosyası okunamadı.') from None
    else:
        uyeler = kisi_kart.uyeler_dosyadan(kisi_kart.oku(yollar, hedef)['uyeler'])
    uyeler = [u for u in uyeler if u['kullanici'] != bot and (not bot_pk or u['uid'] != str(bot_pk))]
    if not uyeler:
        raise Hata(5, 'Üye listesi yok: cevapci.kisi_kartlari açıkken bir periyodik tur bekle veya --uyeler ver.')
    an = simdi()
    temizle = Temizle()
    kartlar, sayilar = kisi_kart.doldur(yollar, hedef, ayarlar, uyeler, bot, bot_pk, an, model, yol, runner, temizle)
    kurucu = kisi_kart.kurucu_adi(ayarlar)
    sonuc = {'kuru': bool(args.kuru), **sayilar, 'kart_sayisi': len(kartlar),
             'uzunluklar': {k: len(v['metin']) for k, v in sorted(kartlar.items())},
             'kurucu': kurucu, 'kurucu_aday': kisi_kart.kurucu_adayi(uyeler, ayarlar.get('kurucu_ad'))}
    if args.kuru:
        sonuc['kartlar'] = kartlar
        return sonuc
    with kilit(yollar, bekle=KILIT_BEKLE_SN):
        veri = kisi_kart.oku(yollar, hedef)
        # Model sonucu dosyadaki GÜNCEL kartlara yeniden uygulanmaz; arada değişen kart varsa yalnız eksikler eklenir.
        guncel = {**kartlar, **{k: v for k, v in veri['kartlar'].items() if k not in kartlar}}
        imlec = veri.get('imlec') or {k: v for k, v in grup_hafiza.imlec_oku(yollar, hedef).items()
                                      if k in ('id', 'zaman')} or None
        kisi_kart.kaydet(yollar, hedef, {**veri, 'kartlar': dict(list(guncel.items())[:kisi_kart.KART_SAYISI]),
                                         'uyeler': uyeler, 'imlec': imlec})
    return sonuc


def calistir(args, yollar, istemci_fabrika, runner, simdi, stdout, stderr):
    komut = args.komut
    config = json_oku(yollar.config)
    if komut == 'hafiza':
        hedef = instagram.thread_id(cevapci.ayar(config)['thread_id'])
        kayitlar = grup_hafiza.oku(yollar, hedef)
        if args.hafiza_islem == 'listele':
            sonuc = {'kayitlar': kayitlar}
        else:
            kalan = [] if args.hafiza_islem == 'temizle' else [k for k in kayitlar if k['id'] != args.kayit_id]
            if kalan != kayitlar:
                grup_hafiza.kaydet(yollar, hedef, kalan)
                hafiza_snapshot.gecersiz_kil(yollar)  # Ek 22: silinen kayıt sistemdeki dondurulmuş hafızada da kalmasın
            sonuc = {'silinen': len(kayitlar) - len(kalan)}
        print(json.dumps(sonuc, ensure_ascii=False), file=stdout)
        return
    if komut == 'cevapla':
        return cevapci.tur(config, yollar, istemci_fabrika, runner, simdi, hemen=args.hemen)
    tid = config.get('thread_id')
    baslik = config.get('grup') or tid
    istemci, hesap, temizle = instagram.oturum_ac(yollar, istemci_fabrika)
    if komut == 'durum':
        # Durum tek bir hafif istekle biter.
        print(json.dumps(temizle({'oturum_dosyasi': True, 'gecerli': True, 'grup': baslik,
                                  'thread_id': tid, 'cevapci': cevapci.durum(config, yollar, simdi())}),
                         ensure_ascii=False), file=stdout)
        return
    kayit = None
    if komut == 'gruplar':
        sonuc = gruplar(istemci, hesap, temizle)
    elif komut == 'grup-sec':
        tid = instagram.thread_id(args.thread_id)
        grup = instagram.sayfa(istemci, tid, limit=0)
        baslik = temizle(grup.get('thread_title') or tid)
        config.update(thread_id=tid, grup=baslik)
        config.setdefault('ayiklayici', dict(ayiklayici.VARSAYILAN))
        json_yaz(yollar.config, config)
        sonuc = {'thread_id': tid, 'grup': baslik}
    else:
        if tid is None:
            raise Hata(5, 'Önce grup-sec <thread_id> ile bir grup seç.')
        tid = instagram.thread_id(tid)
        if komut == 'yaz':
            sonuc = yaz(args, istemci, yollar, tid, baslik, simdi, temizle)
        elif komut == 'iletisim-doldur':
            sonuc, basarisiz = iletisim_doldur(args, config, yollar, istemci, hesap, tid, simdi, temizle, runner)
            print(json.dumps(temizle(sonuc), ensure_ascii=False), file=stdout, flush=True)
            if basarisiz:
                raise Hata(6, f'{basarisiz} parti için geçerli model yanıtı alınamadı; kalanlar eklendi, yeniden çalıştırabilirsin.')
            return
        else:
            if komut == 'kontrol':
                model, yol = ayiklayici.secenekler(config, args.model, args.yol)
            onceki = json_oku(yollar.imlec) if args.gun is None else {}
            an = simdi()
            kisiler = set() if komut == 'kontrol' else None
            limit = resimler.sinir(config, 'kontrol') if komut == 'kontrol' else 0
            foto_kaynaklari = [] if limit else None
            hafiza = resim_hafiza.Hafiza(yollar, tid, an) if limit else None
            ham, aday = mesajlar.tara(istemci, hesap, tid, baslik, onceki, args.gun, an, temizle,
                                      kisiler=kisiler, foto_kaynaklari=foto_kaynaklari, hafiza=hafiza)
            sonuc = ham
            if komut == 'kontrol':
                fotograflar = resimler.hazirla(foto_kaynaklari, limit) if foto_kaynaklari else ()
                ozetler = {}
                sonuc = ayiklayici.ayikla(ham['mesajlar'], model, yol, yollar, an, temizle,
                                          runner=runner, resimler=fotograflar, resim_ozetleri=ozetler)
                if hafiza and ozetler:
                    hafiza.ekle(ozetler, simdi())
                arkadas = cevapci.ayar(config)['thread_id']
                if not isinstance(arkadas, str) or not arkadas.isdecimal() or int(arkadas) != int(tid):
                    okul_bilgi.birlestir(yollar, tid, sonuc, an, kisiler)
                if ham.get('eksik'):
                    print('Tarama eksik: tarama sınırında önceki aralığın tamamına ulaşılamadı.', file=stderr)
                if ham['devam_var'] and args.gun is None and not args.imlec_ilerletme:
                    print('Taranacak mesaj kaldı; devam etmek için kontrol komutunu yeniden çalıştır.', file=stderr)
                elif ham['devam_var']:
                    print('Bu önizlemede 300 mesajlık sınır uygulandı; imleç değişmedi.', file=stderr)
            if args.gun is None and not args.imlec_ilerletme:
                kayit = aday
    cikti = json.dumps(temizle(sonuc), ensure_ascii=False, allow_nan=False)
    print(cikti, file=stdout, flush=True)
    if kayit is not None:
        json_yaz(yollar.imlec, kayit)


def main(argv=None, *, yollar=None, istemci_fabrika=instagram.istemci_olustur,
         runner=subprocess.run, simdi=lambda: datetime.now(UTC), stdout=None, stderr=None):
    args = argumanlar().parse_args(argv)
    yollar = yollar or Yollar.ev()
    stdout = sys.stdout if stdout is None else stdout
    stderr = sys.stderr if stderr is None else stderr
    logging.disable(logging.CRITICAL)
    try:
        if args.komut == 'dinle':
            with dinleyici.durma_sinyali() as dur:
                return dinleyici.dinle(yollar, istemci_fabrika, simdi, dur=dur)
        if args.komut == 'cevapla' and (cevapci.kapali(yollar) or
                                      cevapci.ayar(json_oku(yollar.config))['etkin'] is not True):
            # Ek 14: bot kapalıyken de dünün günlük bağlamı 05:00'ten sonra silinir (dosya yoksa no-op).
            if os.path.lexists(yollar.gun_baglami):
                try:
                    cevapci.gun_temizlik(yollar, cevapci.ayar(json_oku(yollar.config)), simdi)
                except (Hata, OSError, ValueError):
                    pass
            return 0
        if args.komut == 'sohbet':
            print(json.dumps(sohbet_ayarla(args, yollar), ensure_ascii=False), file=stdout)
            return 0
        if args.komut == 'kart-doldur':
            # Instagram'a bağlanmaz; uzun model çağrısı boyunca ana kilit tutulmaz (yazarken alınır).
            with kilit(yollar, '.arka-kilit', bekle=KILIT_BEKLE_SN):
                print(json.dumps(kart_doldur(args, yollar, runner, simdi), ensure_ascii=False), file=stdout)
            return 0
        if args.komut == 'okul-temizle':
            print(json.dumps(okul_temizle(args, yollar), ensure_ascii=False), file=stdout)
            return 0
        if args.komut == 'durum':
            calistir(args, yollar, istemci_fabrika, runner, simdi, stdout, stderr)
        elif args.komut == 'iletisim-doldur':
            # Uzun okuma/model süresi boyunca ana kilit tutulmaz (cevaplar beklemesin); yazma anında alınır.
            with kilit(yollar, '.arka-kilit'):
                calistir(args, yollar, istemci_fabrika, runner, simdi, stdout, stderr)
        else:
            with kilit(yollar):
                sonuc = calistir(args, yollar, istemci_fabrika, runner, simdi, stdout, stderr)
            if args.komut == 'cevapla' and sonuc is not None:
                # Cevaplar gönderildi, ana kilit bırakıldı; arka plan işi anlık turları bekletmez.
                arka, hata, bekle = sonuc
                if arka is not None:
                    arka()
                if hata is not None:
                    raise hata
                if bekle and args.hemen:
                    return HEMEN_BEKLE_KODU
    except Exception as exc:
        h = instagram.hata_cevir(exc)
        if args.komut == 'durum' and h.kod == 3:
            var = os.path.lexists(yollar.oturum)
            h = Hata(h.kod, f'Oturum dosyası {"var" if var else "yok"}, geçerli oturum yok. {h.mesaj}')
        ek = ''
        if args.komut == 'durum':
            try:
                config = json_oku(yollar.config)
                if 'cevapci' in config or cevapci.kapali(yollar):
                    ek = ' Cevapçı: ' + json.dumps(cevapci.durum(config, yollar, simdi()), ensure_ascii=False)
            except (OSError, ValueError, TypeError, Hata):
                pass
        print(h.mesaj + ek, file=stderr)
        if args.komut == 'cevapla' and args.hemen and isinstance(exc, KilitMesgul):
            return HEMEN_KILIT_KODU
        return h.kod
    return 0
