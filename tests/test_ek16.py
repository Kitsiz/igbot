"""Ek 16: hoca/personel adları, tüm geçmişten iletişim doldurma, tekrar kayıtların birleştirilmesi."""
import hashlib
import io
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace as Nesne
from unittest.mock import Mock

from igbot import ayiklayici, cevapci, okul_bilgi
from igbot.cli import main
from igbot.depolama import Temizle, Yollar, dizin, json_oku, json_yaz
from igbot.mesajlar import iso
from tests.sahte import CIKIS, SIMDI, TID, Sahte, etkinlik, item

TEMIZLE = Temizle([CIKIS])
OOP = 'oop.lab.hoca@gmail.com'


def msg(i, metin, gun=0, kim='ogrenci'):
    return {'id': str(i), 'zaman': iso(SIMDI - timedelta(days=gun)), 'gonderen': kim, 'metin': metin, 'ekler': []}


def kayit(tur='ad', deger='Doç. Aksoy', kisi='ELEC hocası', ids=('1',), ders='Basic Electronics',
          guven='grupta_paylasildi'):
    return {'kisi': kisi, 'ders': ders, 'tur': tur, 'deger': deger, 'kaynak_mesaj_idleri': list(ids), 'guven': guven}


def zarf(ham):
    return Nesne(returncode=0, stdout=json.dumps({'result': ham, 'modelUsage': {'gercek-model': {}}}))


def saklanan(tur='e-posta', deger='a@okul.example', kisi='Hoca', ders=None, tarih='2026-11-01', guven='grupta_paylasildi'):
    return {'kisi': kisi, 'ders': ders, 'tur': tur, 'deger': deger, 'kaynak_tarih': tarih, 'guven': guven}


def olay(**kw):
    e = {'tur': 'ders_degisikligi', 'ders': 'Math', 'baslik': 'Math dersi', 'tarih': '2026-12-04', 'baslangic': '16:00',
         'bitis': None, 'yer': None, 'aciklama': '', 'guven': 'orta'}
    return dict(e, **kw)


def gecici_yollar(test):
    tmp = tempfile.TemporaryDirectory()
    test.addCleanup(tmp.cleanup)
    y = Yollar(Path(tmp.name) / 'durum', Path(tmp.name) / 'gizli')
    dizin(y.durum)
    dizin(y.gizli)
    return y


class HocaAdiTest(unittest.TestCase):
    def ayikla(self, mesaj_listesi, *kayitlar, **kw):
        y = Nesne(durum=Path(tempfile.mkdtemp()))
        ham = json.dumps({'iletisim': list(kayitlar), 'model': 'm'} if kw.get('yalniz_iletisim') else
                         {'etkinlikler': [], 'duyurular': [], 'iletisim': list(kayitlar), 'model': 'm'})
        runner = Mock(return_value=zarf(ham))
        sonuc = ayiklayici.ayikla(mesaj_listesi, 'm', 'claude-code', y, SIMDI, TEMIZLE, runner=runner, **kw)
        return sonuc.get('iletisim', []), runner.call_args.kwargs['input']

    def test_hoca_adi_ders_ile_kaydedilir_istemde_kural_var(self):
        il, istem = self.ayikla([msg(1, 'ELEC hocası Doç. Aksoy sınavı 11 Aralık’ta yapacakmış')], kayit())
        self.assertEqual([(k['tur'], k['deger'], k['kisi'], k['ders']) for k in il],
                         [('ad', 'Doç. Aksoy', 'ELEC hocası', 'Basic Electronics')])
        for parca in ('Hoca/personel ADI', '`tur` "ad"', 'ASLA `ad` kaydı olmaz', '"tur":"ad|e-posta'):
            self.assertIn(parca, istem)
        # Yalnız iletişim modu (iletisim-doldur) da adları ister.
        il, istem = self.ayikla([msg(1, 'OOP lab asistanı Georgiev')], kayit(deger='Georgiev', kisi='OOP lab asistanı',
                                                                           ders='OOP'), yalniz_iletisim=True)
        self.assertEqual([k['deger'] for k in il], ['Georgiev'])
        self.assertIn('Hoca/personel ADI', istem)

    def test_soru_kaynagi_ile_ad_kabul(self):
        m = [msg(1, 'Physics hocasının adı neydi?'), msg(2, 'Yalcin')]
        self.assertEqual([k['deger'] for k in self.ayikla(m, kayit(deger='Yalcin', ids=('1', '2')))[0]], ['Yalcin'])

    def test_ogrenci_ve_uye_adlari_asla(self):
        m = [msg(1, 'Maria yarın derse gelmiyor', kim='deniz.k'),           # personel rolü yok
             msg(2, 'Georgi Petrov hocaya sordu, sınav 11’inde', kim='georgi_petrov'),  # ad = gönderen
             msg(3, 'Hoca Demirel dedi ki', kim='ali'),
             msg(4, 'Hocanın adı Dimitrova', kim='dimitrova.e')]             # gönderenin kullanıcı adıyla örtüşür
        kayitlar = [kayit(deger='Maria', ids=('1',)), kayit(deger='Georgi Petrov', ids=('2',)),
                    kayit(deger='Aksoy', ids=('3',)),                        # kaynakta yok: uydurma
                    kayit(deger='Demirel 2', ids=('3',)), kayit(deger='ali@okul.example', ids=('3',)),
                    kayit(deger='Dimitrova', ids=('4',))]
        self.assertEqual(self.ayikla(m, *kayitlar)[0], [])

    def test_resim_kaynagi_ad_icin_yetmez(self):
        adaptor = Mock(return_value=(json.dumps({'etkinlikler': [], 'duyurular': [], 'model': 'm',
                                                 'iletisim': [kayit(ids=('1',))]}), 'g'))
        with unittest.mock.patch.dict(ayiklayici.ADAPTORLER, {'resimli': adaptor}):
            sonuc = ayiklayici.ayikla([msg(1, '[ekran görüntüsü]')], 'm', 'resimli', None, SIMDI, TEMIZLE,
                                      resimler=(Nesne(mesaj_id='1', jpeg=b'x'),))
        self.assertNotIn('iletisim', sonuc)

    def test_birikimde_uye_adi_maskelenen_ad_kaydi_atilir(self):
        y = gecici_yollar(self)
        yeni = [saklanan(tur='ad', deger='Ivan Petrov', kisi='ALG hocası', ders='ALG'),
                saklanan(tur='ad', deger='Doç. Aksoy', kisi='ELEC hocası', ders='ELEC')]
        okul_bilgi.iletisim_ekle(y, TID, yeni, SIMDI, {'Ivan Petrov', 'ivan.p'})
        self.assertEqual([k['deger'] for k in json_oku(y.okul_bilgi)['iletisim']], ['Doç. Aksoy'])
        # Eski kayıt sonraki yazımda yeni üye listesiyle yeniden denetlenir.
        okul_bilgi.birlestir(y, TID, {'etkinlikler': [], 'duyurular': []}, SIMDI, {'Aksoy'})
        self.assertEqual(json_oku(y.okul_bilgi)['iletisim'], [])

    def test_cevapci_ad_kaydini_gorur_ve_kural_istemde(self):
        bilgi = okul_bilgi.icerik({'iletisim': [saklanan(tur='ad', deger='Doç. Aksoy', kisi='ELEC hocası',
                                                         ders='Basic Electronics')]}, SIMDI)
        self.assertEqual(bilgi['iletisim'][0]['deger'], 'Doç. Aksoy')
        for kw in ({}, {'kayitlar': []}):
            istem = cevapci.istem({'soru': 'ELEC hocasının adı ne?'}, bilgi, SIMDI, **kw)
            self.assertIn('Doç. Aksoy', istem.split('<okul_bilgisi>')[1])
            self.assertIn('Hoca/personel ADI', istem)
            self.assertIn('asla hoca/personel adı diye verme', istem)

    def test_eski_dosya_bicimi_okunur(self):
        eski = {'thread_id': TID, 'etkinlikler': [], 'duyurular': [],
                'iletisim': [saklanan(), saklanan(tur='ad', deger='Yalcin', ders='PHY'), saklanan(tur='ad', deger='x1')]}
        veri = okul_bilgi.icerik(eski, SIMDI)
        self.assertEqual(sorted(k['deger'] for k in veri['iletisim']), ['Yalcin', 'a@okul.example'])


class TumGecmisTest(unittest.TestCase):
    """300+ mesajlık sahte geçmiş: tümü sayfalanıp partilere bölünür; imleç değişmez."""

    def setUp(self):
        self.y = gecici_yollar(self)
        json_yaz(self.y.oturum, {'cookies': {'sessionid': CIKIS}})
        json_yaz(self.y.config, {'thread_id': TID, 'grup': 'Okul'})
        json_yaz(self.y.imlec, {'thread_id': TID, 'id': '1', 'zaman': iso(SIMDI)})
        self.ig = Sahte()
        # Yeniden eskiye 650 mesaj, ~242 gün (Nisan başına kadar). Mayıs'ta OOP lab hocası e-postası iki kez.
        self.ig.items = [item(10_000 - i, f'Mesaj {i}', tarih=SIMDI - timedelta(hours=i * 9)) for i in range(650)]
        for i, metin in ((560, 'OOP lab hocasının maili var mı?'), (559, OOP), (500, f'OOP lab hocası tekrar: {OOP}')):
            self.ig.items[i] = item(10_000 - i, metin, tarih=SIMDI - timedelta(hours=i * 9))
        self.partiler = []

        def model(cmd, input, **kw):
            veri = json.loads(input.split('<grup_mesajlari>\n')[1].split('\n</grup_mesajlari>')[0])
            self.partiler.append([m['id'] for m in veri])
            ids = {m['metin']: m['id'] for m in veri}
            iletisim = []
            if OOP in ids and 'OOP lab hocasının maili var mı?' in ids:
                iletisim.append(kayit(tur='e-posta', deger=OOP, kisi='OOP lab hocası', ders='OOP',
                                      ids=(ids['OOP lab hocasının maili var mı?'], ids[OOP])))
            if f'OOP lab hocası tekrar: {OOP}' in ids:
                iletisim.append(kayit(tur='e-posta', deger=OOP.upper(), kisi='Fundamentals of Programming lab hocası',
                                      ders=None, ids=(ids[f'OOP lab hocası tekrar: {OOP}'],)))
            return zarf(json.dumps({'iletisim': iletisim, 'model': 'm'}))

        self.runner = Mock(side_effect=model)

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        kod = main(('iletisim-doldur',) + args, yollar=self.y, istemci_fabrika=lambda: self.ig, runner=self.runner,
                   simdi=lambda: SIMDI, stdout=out, stderr=err)
        return kod, json.loads(out.getvalue()) if out.getvalue() else None, err.getvalue()

    def test_tum_gecmis_partili_ve_imlec_degismez(self):
        once = hashlib.md5(self.y.imlec.read_bytes()).hexdigest()
        kod, sonuc, err = self.cli('--tum')
        self.assertEqual((kod, err), (0, ''))
        self.assertEqual((sonuc['gun'], sonuc['mesaj_sayisi'], sonuc['eksik'], sonuc['basarisiz_parti']), ('tum', 650, False, 0))
        self.assertGreater(sonuc['mesaj_sayisi'], 300)
        self.assertEqual(sonuc['en_eski'], (SIMDI - timedelta(hours=649 * 9)).astimezone(okul_bilgi.mesajlar.YEREL)
                         .date().isoformat())
        self.assertEqual(sonuc['parti'], 4)
        self.assertEqual(self.runner.call_count, 4)
        # Her mesaj en az bir partide; partiler eskiden yeniye ve 200 + 8 bağlam sınırında.
        goruldu = {i for p in self.partiler for i in p}
        self.assertEqual(len(goruldu), 650)
        self.assertTrue(all(len(p) <= 208 for p in self.partiler))
        # Instagram: yalnız thread sayfaları, 50'lik, ek bekleme yok; 650/50 = 13 istek.
        sayfalar = [c for c in self.ig.cagrilar if isinstance(c[0], str) and c[0].startswith('direct_v2/threads/')]
        self.assertEqual(len(sayfalar), 13)
        self.assertTrue(all(c[1]['limit'] == '50' for c in sayfalar))
        self.assertFalse(any(c[0] in ('gonder', 'direct_v2/inbox/') for c in self.ig.cagrilar))
        self.assertEqual(hashlib.md5(self.y.imlec.read_bytes()).hexdigest(), once)
        # Mayıs'ta iki kez paylaşılan adres tek kayıt (büyük/küçük harf ve farklı kişi adına rağmen).
        veri = json_oku(self.y.okul_bilgi)['iletisim']
        self.assertEqual([(k['tur'], k['deger'].casefold(), k['ders']) for k in veri], [('e-posta', OOP, 'OOP')])
        self.assertTrue(veri[0]['kaynak_tarih'].startswith('2026-05'))
        self.assertNotIn(OOP, json.dumps(sonuc))

    def test_gun_260_ayni_sonuc_120_eski_mayisi_gormez(self):
        kod, sonuc, _ = self.cli('--gun', '260')
        self.assertEqual((kod, sonuc['mesaj_sayisi'], sonuc['gun']), (0, 650, 260))
        self.assertEqual(len(json_oku(self.y.okul_bilgi)['iletisim']), 1)
        self.y.okul_bilgi.unlink()
        kod, sonuc, _ = self.cli()
        self.assertEqual((kod, sonuc['gun'], sonuc['mesaj_sayisi']), (0, 120, 321))
        self.assertEqual(json_oku(self.y.okul_bilgi).get('iletisim', []), [])


class TekrarTest(unittest.TestCase):
    def test_takma_adlar_normallesir(self):
        a = okul_bilgi.ders_anahtar
        self.assertEqual({a(d) for d in ('Math', 'Matematik', 'Math 3', 'Mathematics III', 'math dersi')},
                         {'mathematics iii'})
        self.assertEqual({a(d) for d in ('ELEC', 'Basic electronics', 'Temel elektronik')}, {'basic electronics'})
        self.assertEqual({a(d) for d in ('WEBP', 'WEBP (Web Programming)',
                                         'Web Programming')},
                         {'web programming'})
        self.assertEqual(a('Sport'), a('Spor'))
        self.assertNotEqual(a('WEBP lab'), a('WEBP'))
        self.assertEqual(a('Chemistry 2'), 'chemistry 2')
        self.assertIsNone(a(None))

    def test_ders_programi_dersler_satiri_okunur(self):
        y = gecici_yollar(self)
        (y.durum / 'ders-programi.md').write_text(
            '# Program\nDersler: Math 3 = Mathematics III; OOP = Fundamentals of Programming Languages;\n'
            'DB = Databases.\nTürler: lec. = ders\n', encoding='utf-8')
        self.assertEqual(okul_bilgi.ders_programi_takma(y), {'Math 3': 'Mathematics III',
                                                             'OOP': 'Fundamentals of Programming Languages',
                                                             'DB': 'Databases'})
        tablo = okul_bilgi.takma_tablosu(y)
        self.assertEqual(okul_bilgi.ders_anahtar('OOP', tablo), okul_bilgi.ders_anahtar('Fundamentals of Programming Languages', tablo))
        self.assertEqual(okul_bilgi.ders_anahtar('Matematik', tablo), 'mathematics iii')
        self.assertEqual(okul_bilgi.ders_programi_takma(Nesne(durum=Path('/yok/yok'))), {})

    def test_math_matematik_tek_olay_en_bilgili_kalir(self):
        liste = [olay(ders='Math', baslik='Math dersi Cuma günü (16-18 arası)', bitis='18:00'),
                 olay(ders='Matematik', baslik='Matematik dersi Cuma günü', aciklama='Salı günü ders yok; Cuma 16-18.'),
                 olay(ders='Math', guven='yuksek', baslik='Math dersi Cuma'),
                 olay(ders='Math 3', baslangic=None)]
        sonuc = okul_bilgi.etkinlik_birlestir(liste)
        self.assertEqual(len(sonuc), 1)
        e = sonuc[0]
        self.assertEqual((e['guven'], e['baslik'], e['baslangic'], e['bitis'], e['aciklama']),
                         ('yuksek', 'Math dersi Cuma', '16:00', '18:00', 'Salı günü ders yok; Cuma 16-18.'))

    def test_farkli_olaylar_ayri_kalir(self):
        liste = [olay(tur='sinav', ders='ELEC', tarih='2026-12-11', baslangic=None),
                 olay(tur='sinav', ders='Basic electronics', tarih='2026-12-11', baslangic=None, guven='dusuk'),
                 olay(tur='sinav', ders='ELEC', tarih='2026-12-12', baslangic=None),       # başka gün
                 olay(tur='diger', ders='ELEC', tarih='2026-12-11', baslangic=None),       # başka tür
                 olay(ders='Math', baslangic='10:00'), olay(ders='Math', baslangic='16:00'),  # iki farklı saat
                 olay(ders=None, baslik='Bölüm toplantısı'), olay(ders=None, baslik='Kayıt yenileme'),
                 olay(ders='WEBP lab'), olay(ders='WEBP')]
        sonuc = okul_bilgi.etkinlik_birlestir(liste)
        self.assertEqual(len(sonuc), 9)

    def test_birlestir_canli_benzeri_dosyayi_kendiliginden_temizler(self):
        y = gecici_yollar(self)
        tekrarlar = [olay(ders='Math', baslik='Math dersi Cuma günü (16-18 arası)', bitis='18:00'),
                     olay(ders='Matematik', baslik='Matematik dersi Cuma günü (bugün ders yok)', bitis='18:00'),
                     olay(ders='Math', baslik='Math dersi Cuma günü', bitis='18:00'),
                     olay(ders='Math', baslik='Matematik dersi Cuma günü', bitis='18:00'),
                     olay(tur='sinav', ders='ELEC', baslik='ELEC sınavı (öğrenci aktarımı)', tarih='2026-12-11',
                          baslangic=None, guven='dusuk'),
                     olay(tur='sinav', ders='ELEC', baslik='ELEC sınavı', tarih='2026-12-11', baslangic=None),
                     olay(tur='diger', ders='Spor', baslik='Spor dersi (her Çarşamba)', tarih='2026-12-02',
                          baslangic='12:50', guven='yuksek'),
                     olay(tur='diger', ders='Sport', baslik='Spor dersi', tarih='2026-12-02', baslangic='12:50')]
        il = [saklanan(kisi='WEBP hocası', ders='WEBP', deger='Ela.X@gmail.com', tarih='2026-12-01'),
              saklanan(kisi='WEBP (Web Programming) hocası',
                       ders='Web Programming', deger='ela.x@gmail.com', tarih='2026-12-01'),
              saklanan(tur='oda', deger='714', ders='ALG'), saklanan(tur='oda', deger='714', ders='PHY')]
        json_yaz(y.okul_bilgi, {'thread_id': TID, 'guncellendi': iso(SIMDI), 'etkinlikler': tekrarlar,
                                'duyurular': [], 'iletisim': il})
        okul_bilgi.birlestir(y, TID, {'etkinlikler': [dict(olay(ders='Matematik 3', baslik='Mat Cuma'),
                                                           kaynak_mesaj_idleri=['9'])], 'duyurular': []}, SIMDI)
        veri = json_oku(y.okul_bilgi)
        self.assertEqual([(e['tur'], e['tarih']) for e in veri['etkinlikler']],
                         [('diger', '2026-12-02'), ('ders_degisikligi', '2026-12-04'), ('sinav', '2026-12-11')])
        spor, mat, se = veri['etkinlikler']
        self.assertEqual((spor['guven'], se['guven'], mat['bitis']), ('yuksek', 'orta', '18:00'))
        self.assertNotIn('kaynak_mesaj_idleri', json.dumps(veri))
        self.assertEqual(sorted((k['tur'], k['deger'].casefold(), k['ders']) for k in veri['iletisim']),
                         [('e-posta', 'ela.x@gmail.com', 'Web Programming'),
                          ('oda', '714', 'ALG'), ('oda', '714', 'PHY')])

    def test_ayni_eposta_iki_adla_tek_kayit_resmi_guven_ve_ders_korunur(self):
        sonuc = okul_bilgi.iletisim_birlestir(
            [saklanan(kisi='Math hocası', ders='Math', deger='mdi@okul.example', tarih='2026-10-23', guven='resmi_duyuru'),
             saklanan(kisi='Matematik öğretmeni', ders=None, deger='MDI@okul.example ', tarih='2026-11-02')])
        self.assertEqual(len(sonuc), 1)
        self.assertEqual((sonuc[0]['kisi'], sonuc[0]['ders'], sonuc[0]['guven'], sonuc[0]['kaynak_tarih']),
                         ('Matematik öğretmeni', 'Math', 'resmi_duyuru', '2026-11-02'))
        # Aynı hoca adı iki yazılışlı ders adıyla tek; farklı derste ayrı.
        adlar = okul_bilgi.iletisim_birlestir([saklanan(tur='ad', deger='Yalcin', ders='PHY'),
                                               saklanan(tur='ad', deger='yalcin', ders='Physics'),
                                               saklanan(tur='ad', deger='Yalcin', ders='ALG')])
        self.assertEqual(len(adlar), 2)


class OkulTemizleTest(unittest.TestCase):
    def setUp(self):
        self.y = gecici_yollar(self)
        json_yaz(self.y.config, {'thread_id': TID, 'grup': 'Okul'})
        json_yaz(self.y.okul_bilgi, {'thread_id': TID, 'guncellendi': iso(SIMDI - timedelta(hours=2)),
                                     'etkinlikler': [olay(ders='Math'), olay(ders='Matematik'), olay(ders='ELEC', tarih='2026-11-01')],
                                     'duyurular': [{'ozet': 'D'}],
                                     'iletisim': [saklanan(kisi='A'), saklanan(kisi='B', deger='A@OKUL.example')]})

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()

        def instagram_yok():
            raise AssertionError('Instagram açılmamalı')

        kod = main(('okul-temizle',) + args, yollar=self.y, istemci_fabrika=instagram_yok, runner=Mock(),
                   simdi=lambda: SIMDI, stdout=out, stderr=err)
        return kod, json.loads(out.getvalue()) if out.getvalue() else None, err.getvalue()

    def test_kuru_calisma_yazmaz_yaz_birlestirir(self):
        once = self.y.okul_bilgi.read_bytes()
        kod, sonuc, err = self.cli()
        self.assertEqual((kod, err), (0, ''))
        self.assertEqual(sonuc, {'etkinlik': [3, 2], 'iletisim': [2, 1], 'duyuru': 1, 'yazildi': False})
        self.assertEqual(self.y.okul_bilgi.read_bytes(), once)
        kod, sonuc, _ = self.cli('--yaz')
        self.assertEqual((kod, sonuc['yazildi']), (0, True))
        veri = json_oku(self.y.okul_bilgi)
        self.assertEqual((len(veri['etkinlikler']), len(veri['iletisim']), veri['duyurular']), (2, 1, [{'ozet': 'D'}]))
        self.assertEqual(veri['guncellendi'], iso(SIMDI - timedelta(hours=2)))  # tazelik damgası değişmez
        self.assertFalse(self.y.imlec.exists())
        once = self.y.okul_bilgi.read_bytes()
        self.assertFalse(self.cli('--yaz')[1]['yazildi'])  # temizse dokunmaz
        self.assertEqual(self.y.okul_bilgi.read_bytes(), once)


if __name__ == '__main__':
    unittest.main()
