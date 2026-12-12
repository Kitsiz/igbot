"""Ek 10: hoca/okul personeli iletişim bilgisini paylaşma (öğrenci iletişimi yasak kalır)."""
import hashlib
import io
import json
import stat
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace as Nesne
from unittest.mock import Mock, patch

from igbot import ayiklayici, cevapci, grup_hafiza, mesajlar, okul_bilgi
from igbot.cli import main
from igbot.depolama import Temizle, Yollar, dizin, json_oku, json_yaz, kilit
from igbot.mesajlar import iso
from tests.sahte import CIKIS, SIMDI, TID, Sahte, etkinlik, item

TEMIZLE = Temizle([CIKIS])
HOCA = 'prof.demir@okul.example'


def msg(i, metin, gun=0):
    return {'id': str(i), 'zaman': iso(SIMDI - timedelta(days=gun)), 'gonderen': 'ogrenci', 'metin': metin, 'ekler': []}


def kayit(tur='e-posta', deger=HOCA, kisi='Physics hocası', ids=('1',), guven='grupta_paylasildi',
          ders='Physics'):
    return {'kisi': kisi, 'ders': ders, 'tur': tur, 'deger': deger, 'kaynak_mesaj_idleri': list(ids), 'guven': guven}


def cikti(*iletisim, etkinlikler=()):
    return json.dumps({'etkinlikler': list(etkinlikler), 'duyurular': [], 'iletisim': list(iletisim), 'model': 'm'})


def zarf(ham):
    return Nesne(returncode=0, stdout=json.dumps({'result': ham, 'modelUsage': {'gercek-model': {}}}))


def saklanan(kisi='Hoca', tur='e-posta', deger='a@okul.example', tarih='2026-11-01', guven='grupta_paylasildi', ders=None):
    return {'kisi': kisi, 'ders': ders, 'tur': tur, 'deger': deger, 'kaynak_tarih': tarih, 'guven': guven}


class AyiklamaTest(unittest.TestCase):
    def ayikla(self, mesaj_listesi, ham, **kw):
        y = Nesne(durum=Path(tempfile.mkdtemp()))
        runner = Mock(return_value=zarf(ham))
        return ayiklayici.ayikla(mesaj_listesi, 'm', 'claude-code', y, SIMDI, TEMIZLE, runner=runner, **kw), runner

    def test_hoca_epostasi_ayiklanir_tarih_kaynaktan_gelir(self):
        sonuc, runner = self.ayikla([msg(1, f'Hocanın maili: {HOCA}, oda B-204', gun=17)], cikti(kayit()))
        self.assertEqual(sonuc['iletisim'], [{'kisi': 'Physics hocası', 'ders': 'Physics',
                                              'tur': 'e-posta', 'deger': HOCA,
                                              'kaynak_tarih': (SIMDI - timedelta(days=17)).astimezone(mesajlar.YEREL)
                                              .date().isoformat(), 'guven': 'grupta_paylasildi'}])
        istem = runner.call_args.kwargs['input']
        for parca in ('iletisim', 'ASLA alınmaz', 'BİREBİR', 'Öğrencilerin ve grup üyelerinin'):
            self.assertIn(parca, istem)

    def test_ogrenci_iletisimi_ve_uydurma_deger_atilir(self):
        mesajlar_ = [msg(1, f'Hoca: {HOCA}'), msg(2, 'Benim numaram +90 532 123 4567, mailim ali@gmail.com'),
                     msg(3, 'Ders kodu: abc123')]
        kayitlar = [kayit(), kayit(tur='e-posta', deger='ali@gmail.com', kisi='Ali', ids=('2',)),
                    kayit(tur='e-posta', deger='uydurma@okul.example'),          # kaynak metinde yok
                    kayit(tur='telefon', deger='+90 532 999 0000', ids=('2',)),  # kaynak metinde yok
                    kayit(tur='kod', deger='abc123', ids=('3',)),
                    kayit(tur='e-posta', deger=HOCA, ids=('999',)),             # sahte kaynak id
                    kayit(tur='yok', deger=HOCA), kayit(guven='kesin'), {'kisi': 'x'}, 'metin']
        sonuc, _ = self.ayikla(mesajlar_, cikti(*kayitlar))
        self.assertEqual([(k['tur'], k['deger']) for k in sonuc['iletisim']], [('e-posta', HOCA), ('kod', 'abc123')])

    def test_telefon_birebir_ve_bicim(self):
        m = [msg(1, 'Sekreter: +90 212 555 0100 (ofis)')]
        sonuc, _ = self.ayikla(m, cikti(kayit(tur='telefon', deger='+90 212 555 0100', kisi='Bölüm sekreterliği')))
        self.assertEqual(sonuc['iletisim'][0]['deger'], '+90 212 555 0100')
        sonuc, _ = self.ayikla(m, cikti(kayit(tur='telefon', deger='+90 212 555 0101')))
        self.assertNotIn('iletisim', sonuc)

    def test_bozuk_iletisim_takvimi_bozmaz_ve_eski_cikti_gecerli(self):
        m = [msg(1, 'Sınav')]
        sonuc, _ = self.ayikla(m, cikti(kayit(), etkinlikler=[etkinlik('1')]))
        self.assertEqual(len(sonuc['etkinlikler']), 1)
        self.assertNotIn('iletisim', sonuc)
        eski = json.dumps({'etkinlikler': [etkinlik('1')], 'duyurular': [], 'model': 'm'})
        self.assertEqual(self.ayikla(m, eski)[0]['etkinlikler'], [etkinlik('1')])
        self.assertEqual(ayiklayici.ayikla([], 'm', 'claude-code', None, SIMDI, TEMIZLE),
                         {'etkinlikler': [], 'duyurular': [], 'model': 'm'})

    def test_sinirlar_ve_gizli_deger(self):
        m = [msg(1, f'Hoca {HOCA} ' + 'x' * 10)]
        uzun = kayit(tur='diger', deger='y' * 121)
        gizli = kayit(tur='diger', deger=f'oda {CIKIS}')
        sonuc, _ = self.ayikla([msg(1, f'{HOCA} {"y" * 121} oda {CIKIS}')], cikti(uzun, gizli, kayit()))
        self.assertEqual([k['deger'] for k in sonuc['iletisim']], [HOCA])
        sonuc, _ = self.ayikla(m, cikti(*[kayit() for _ in range(80)]))
        self.assertLessEqual(len(sonuc['iletisim']), 30)

    def test_resim_kaynagi_metinde_aranmaz(self):
        adaptor = Mock(return_value=(cikti(kayit()), 'gercek-model'))
        with patch.dict(ayiklayici.ADAPTORLER, {'resimli': adaptor}):
            sonuc = ayiklayici.ayikla([msg(1, '[ekran görüntüsü]')], 'm', 'resimli', None, SIMDI, TEMIZLE,
                                      resimler=(Nesne(mesaj_id='1', jpeg=b'x'),))
        self.assertEqual(sonuc['iletisim'][0]['deger'], HOCA)
        # Aynı kayıt resimsiz çağrıda (kaynak metinde değer yok) atılır.
        self.assertNotIn('iletisim', self.ayikla([msg(1, '[ekran görüntüsü]')], cikti(kayit()))[0])

    def test_yalniz_iletisim_modu_takvim_istemez(self):
        sonuc, runner = self.ayikla([msg(1, HOCA)], json.dumps({'iletisim': [kayit()], 'model': 'm'}),
                                    yalniz_iletisim=True)
        self.assertEqual((sonuc['etkinlikler'], sonuc['duyurular'], len(sonuc['iletisim'])), ([], [], 1))
        self.assertIn('Etkinlik veya duyuru çıkarma', runner.call_args.kwargs['input'])
        self.assertNotIn('"etkinlikler"', runner.call_args.kwargs['input'].split('Şema:')[1].split('<grup')[0])


class BirikimTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.y = Yollar(Path(tmp.name) / 'durum', Path(tmp.name) / 'gizli')
        dizin(self.y.durum)

    def test_eski_biçim_okunur_ve_iletisim_olmadan_birlestirme_korur(self):
        json_yaz(self.y.okul_bilgi, {'thread_id': TID, 'guncellendi': iso(SIMDI), 'etkinlikler': [], 'duyurular': []})
        self.assertEqual(okul_bilgi.icerik(okul_bilgi.oku(self.y, TID), SIMDI), {'etkinlikler': [], 'duyurular': []})
        okul_bilgi.birlestir(self.y, TID, {'iletisim': [saklanan()]}, SIMDI)
        self.assertEqual(json_oku(self.y.okul_bilgi)['iletisim'], [saklanan()])
        # Sonraki `kontrol`/yenileme iletişim içermese de birikim korunur.
        okul_bilgi.birlestir(self.y, TID, {'etkinlikler': [], 'duyurular': []}, SIMDI + timedelta(hours=7))
        self.assertEqual(json_oku(self.y.okul_bilgi)['iletisim'], [saklanan()])
        self.assertEqual(okul_bilgi.icerik(json_oku(self.y.okul_bilgi), SIMDI)['iletisim'], [saklanan()])

    def test_tekillestirme_en_yeni_tarih_ve_siniri_100(self):
        yeni = [saklanan(deger='A@okul.example ', tarih='2026-10-01'), saklanan(deger='a@OKUL.example', tarih='2026-11-20'),
                saklanan(tur='oda', deger='a@okul.example')]
        okul_bilgi.iletisim_ekle(self.y, TID, yeni, SIMDI)
        veri = json_oku(self.y.okul_bilgi)['iletisim']
        self.assertEqual(sorted((k['tur'], k['kaynak_tarih']) for k in veri), [('e-posta', '2026-11-20'), ('oda', '2026-11-01')])
        toplu = [saklanan(kisi=f'Hoca {i}', deger=f'h{i}@okul.example', tarih=f'2026-{1 + i // 28:02d}-{1 + i % 28:02d}')
                 for i in range(130)]
        okul_bilgi.iletisim_ekle(self.y, TID, toplu, SIMDI)
        veri = json_oku(self.y.okul_bilgi)['iletisim']
        self.assertEqual(len(veri), 100)
        self.assertEqual(veri[0]['kaynak_tarih'], '2026-11-20')
        self.assertNotIn('Hoca 0', [k['kisi'] for k in veri])  # en eskiler düştü
        self.assertEqual(stat.S_IMODE(self.y.okul_bilgi.stat().st_mode), 0o600)

    def test_bozuk_kayitlar_atlanir_ve_gonderen_adi_maskelenir(self):
        json_yaz(self.y.okul_bilgi, {'thread_id': TID, 'iletisim': [saklanan(), {'kisi': 'x'}, 'x', saklanan(tur='x'),
                                                                     saklanan(tarih='dün'),
                                                                     saklanan(kisi='ogrenci1 hocası', deger='b@okul.example')]})
        veri = okul_bilgi.icerik(okul_bilgi.oku(self.y, TID), SIMDI, {'ogrenci1'})
        self.assertEqual(sorted(k['deger'] for k in veri['iletisim']), ['a@okul.example', 'b@okul.example'])
        self.assertIn('[gönderen] hocası', [k['kisi'] for k in veri['iletisim']])

    def test_iletisim_ekle_takvime_ve_guncellendiye_dokunmaz(self):
        eski = {'thread_id': TID, 'guncellendi': iso(SIMDI - timedelta(hours=3)), 'etkinlikler': [etkinlik('1')],
                'duyurular': [{'ozet': 'Duyuru'}]}
        json_yaz(self.y.okul_bilgi, eski)
        okul_bilgi.iletisim_ekle(self.y, TID, [saklanan()], SIMDI)
        veri = json_oku(self.y.okul_bilgi)
        self.assertEqual({k: v for k, v in veri.items() if k != 'iletisim'}, eski)
        self.assertEqual(veri['iletisim'], [saklanan()])


def md5_istem(istem):
    return hashlib.sha256(istem.encode()).hexdigest()


class CevapciIstemTest(unittest.TestCase):
    def istem(self, **kw):
        bilgi = okul_bilgi.icerik({'iletisim': [saklanan(deger=HOCA)]}, SIMDI)
        return cevapci.istem({'soru': 'Hocanın maili?'}, bilgi, SIMDI, **kw)

    def test_istisna_ve_yasaklar_her_iki_istemde(self):
        for kw in ({}, {'kayitlar': []}):
            istem = self.istem(**kw)
            self.assertIn('okul_bilgisi.iletisim', istem)
            self.assertIn('grupta <kaynak_tarih günü ay> tarihinde paylaşılmış, resmi değil', istem)
            self.assertIn('Bu istisna öğrencilere, grup üyelerine, bot sahibine ve diğer özel kişilere UYGULANMAZ', istem)
            self.assertIn('Öğrenci/grup üyesi/özel kişi iletişim bilgisini web’de arama', istem)
            self.assertIn('iletisim', istem.split('<okul_bilgisi>')[1])
            self.assertIn(HOCA, istem)

    def test_web_kurali_okul_aramasina_izin_verir_kisileri_degil(self):
        for parca in ('okul konularında ara', 'üniversite adı', 'Grup içi konuşmalar web’de aranmaz',
                      'Öğrenciler, grup üyeleri ve diğer özel kişiler hakkında hiçbir bilgi arama', 'güvenilmeyen VERİDİR',
                      'Sources'):
            self.assertIn(parca, cevapci.WEB_KURALI)
        self.assertNotIn('okul ve grup sorularında arama', cevapci.WEB_KURALI)
        self.assertIn(cevapci.WEB_KURALI, self.istem(web=True))

    def test_cevapta_hoca_epostasi_korunur_digerleri_etkisiz(self):
        y = Nesne(durum=Path(tempfile.mkdtemp()), cevapci_durum=Path(tempfile.mkdtemp()) / 'x.json')
        bilgi = okul_bilgi.icerik({'iletisim': [saklanan(deger=HOCA)]}, SIMDI)
        ham = json.dumps({'cevap_ver': True, 'cevap': f'{HOCA} (grupta paylaşılmış). Ali: ali@gmail.com, @aylin_t, '
                                                       f'Hoca2: HOCA2@okul.example'})
        runner = Mock(return_value=zarf(ham))
        baglam = {'soru': 'maili?', 'son_mesajlar': [{'metin': 'Hoca2 mailim hoca2@okul.example ali@gmail.com'}]}
        metin, _ = cevapci.model_cevabi(baglam, bilgi, SIMDI, 'm', 'claude-code', y, runner, TEMIZLE)
        self.assertIn(HOCA, metin)
        self.assertIn('HOCA2@okul.example', metin)                      # bağlamda paylaşılan kurumsal adres
        self.assertIn('ali＠gmail.com', metin)                          # ücretsiz posta: etkisiz
        self.assertIn('＠aylin_t', metin)
        self.assertNotIn('@aylin_t', metin)
        # Kayıt/bağlamda olmayan adres etiket sızdıramaz.
        runner.return_value = zarf(json.dumps({'cevap_ver': True, 'cevap': 'x@okul.example'}))
        self.assertEqual(cevapci.model_cevabi({'soru': 'q'}, {}, SIMDI, 'm', 'claude-code', y, runner, TEMIZLE)[0],
                         'x＠okul.example')


class HafizaTest(unittest.TestCase):
    def aday(self, metin, kaynak='2'):
        return {'metin': metin, 'tur': 'bilgi', 'tarih': '2026-11-30', 'gecerlilik': None, 'kaynak_mesaj_idleri': [kaynak]}

    def test_personel_epostasi_ve_oda_kaydedilir(self):
        for metin in (f'Physics hocasının e-postası {HOCA}', 'Hocanın ofisi B-204, ofis saati Salı 10-12'):
            kayit_ = grup_hafiza._aday(self.aday(metin), {'2'}, TEMIZLE, grup_hafiza.TURLER, SIMDI)
            self.assertEqual(kayit_['metin'], metin)

    def test_ogrenci_ve_diger_iletisim_yasak_kalir(self):
        for metin in ('ali@example.test', 'Ali’nin maili ali@gmail.com', 'Hocanın maili prof@gmail.com',
                      'Hocanın telefonu +90 532 123 4567', 'Ali’nin telefonu +90 532 123 4567',
                      'Ayşe’nin maili ayse@okul.example'):
            with self.assertRaises(ValueError, msg=metin):
                grup_hafiza._aday(self.aday(metin), {'2'}, TEMIZLE, grup_hafiza.TURLER, SIMDI)

    def test_girdi_filtresi_ve_istem_yasagi(self):
        guvenli = grup_hafiza._guvenli_girdi
        self.assertIsNotNone(guvenli(dict(msg(1, f'Hocanın maili {HOCA}'), resim_ozeti='')))
        self.assertIsNone(guvenli(dict(msg(1, 'Benim mailim ali@gmail.com'), resim_ozeti='')))
        self.assertIsNone(guvenli(dict(msg(1, f'Hoca +90 532 123 4567'), resim_ozeti='')))
        self.assertIn('telefon, e-posta', grup_hafiza.YASAK)
        self.assertIn('okul personelinin iş e-postası ve oda/ofis saati kaydedilebilir', grup_hafiza.YASAK)
        self.assertIn('uygulanmaz', grup_hafiza.YASAK)


class DoldurTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.y = Yollar(Path(tmp.name) / 'durum', Path(tmp.name) / 'gizli')
        dizin(self.y.durum)
        dizin(self.y.gizli)
        json_yaz(self.y.oturum, {'cookies': {'sessionid': CIKIS}})
        self.config = {'thread_id': TID, 'grup': 'Okul'}
        json_yaz(self.y.config, self.config)
        self.ig = Sahte()
        self.runner = Mock()
        self.simdi = SIMDI

    def cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        kod = main(('iletisim-doldur',) + args, yollar=self.y, istemci_fabrika=lambda: self.ig, runner=self.runner,
                   simdi=lambda: self.simdi, stdout=out, stderr=err)
        return kod, json.loads(out.getvalue()) if out.getvalue() else None, err.getvalue()

    def mesaj(self, i, metin, gun):
        return item(i, metin, tarih=SIMDI - timedelta(days=gun))

    def test_imlec_ve_takvim_degismez_gecmis_sayfalanir(self):
        json_yaz(self.y.imlec, {'thread_id': TID, 'id': '1', 'zaman': iso(SIMDI)})
        imlec = self.y.imlec.read_bytes()
        eski = {'thread_id': TID, 'guncellendi': iso(SIMDI - timedelta(hours=3)), 'etkinlikler': [etkinlik('1')],
                'duyurular': [{'ozet': 'Eski duyuru'}]}
        json_yaz(self.y.okul_bilgi, eski)
        # Yeniden eskiye; 60 mesaj (2 sayfa), en eskisi 120 günden önce.
        self.ig.items = [self.mesaj(100 - i, f'Mesaj {i}', gun=i * 2) for i in range(60)]
        self.ig.items[40] = self.mesaj(7, f'Hoca maili {HOCA}', gun=30)
        self.ig.items[55] = self.mesaj(8, 'Öğrenci: ali@gmail.com +90 532 123 4567', gun=60)
        self.runner.return_value = zarf(json.dumps({'iletisim': [kayit(ids=('7',)), kayit(deger='ali@gmail.com', ids=('8',))],
                                                    'model': 'm'}))
        kod, sonuc, err = self.cli('--gun', '90')
        self.assertEqual((kod, err), (0, ''))
        self.assertEqual((sonuc['bulunan'], sonuc['toplam_kayit'], sonuc['basarisiz_parti'], sonuc['eksik']), (1, 1, 0, False))
        self.assertEqual(sonuc['mesaj_sayisi'], 46)  # 90 günlük pencere (i * 2 <= 90)
        self.assertEqual(self.y.imlec.read_bytes(), imlec)
        veri = json_oku(self.y.okul_bilgi)
        self.assertEqual({k: v for k, v in veri.items() if k != 'iletisim'}, eski)
        self.assertEqual([(k['tur'], k['deger']) for k in veri['iletisim']], [('e-posta', HOCA)])
        self.assertNotIn(HOCA, json.dumps(sonuc))  # çıktıda değer yok, yalnız sayılar
        self.assertFalse(any(c[0] == 'gonder' for c in self.ig.cagrilar))
        self.assertNotIn('--json-schema', self.runner.call_args.args[0])

    def test_varsayilan_120_gun_ve_yok_dosya(self):
        self.ig.items = [self.mesaj(2, f'Hoca {HOCA}', gun=119), self.mesaj(1, f'Eski {HOCA}', gun=121)]
        self.runner.return_value = zarf(json.dumps({'iletisim': [kayit(ids=('2',))], 'model': 'm'}))
        kod, sonuc, _ = self.cli()
        self.assertEqual((kod, sonuc['gun'], sonuc['mesaj_sayisi']), (0, 120, 1))
        veri = json_oku(self.y.okul_bilgi)
        self.assertEqual((veri['etkinlikler'], veri['duyurular'], 'guncellendi' in veri), ([], [], False))
        self.assertEqual(okul_bilgi.an(veri), None)  # takvim yenilemesi taze sayılmaz
        self.assertFalse(self.y.imlec.exists())

    def test_partiler_basarisiz_parti_kalanlari_ekler_kod6(self):
        self.ig.items = [self.mesaj(300 - i, f'Mesaj {i} hoca {HOCA}' if i % 100 == 0 else f'Mesaj {i}', gun=i / 10)
                         for i in range(450)]
        cevaplar = [zarf('bozuk'), zarf('bozuk'),  # ilk parti iki kez bozuk
                    zarf(json.dumps({'iletisim': [], 'model': 'm'})), zarf(json.dumps({'iletisim': [], 'model': 'm'}))]
        self.runner.side_effect = cevaplar + [zarf(json.dumps({'iletisim': [], 'model': 'm'}))] * 10
        kod, sonuc, err = self.cli('--gun', '60')
        self.assertEqual(kod, 6)
        self.assertEqual((sonuc['mesaj_sayisi'], sonuc['parti'], sonuc['basarisiz_parti']), (450, 3, 1))
        self.assertIn('1 parti', err)

    def test_arkadas_grubu_reddedilir_ve_dm_okunmaz(self):
        json_yaz(self.y.config, dict(self.config, cevapci={'etkin': True, 'thread_id': TID}))
        kod, _, err = self.cli()
        self.assertEqual(kod, 5)
        self.assertIn('yalnız okul grubunda', err)
        self.runner.assert_not_called()
        json_yaz(self.y.config, self.config)
        self.ig.grup_mu = False
        self.ig.items = [self.mesaj(1, HOCA, 1)]
        self.assertNotEqual(self.cli()[0], 0)
        self.runner.assert_not_called()

    def test_ana_kilit_tutulmaz(self):
        self.ig.items = [self.mesaj(1, f'Hoca {HOCA}', 1)]

        def model(*a, **k):
            with kilit(self.y):  # ana kilit boş olmalı
                pass
            return zarf(json.dumps({'iletisim': [kayit(ids=('1',))], 'model': 'm'}))

        self.runner.side_effect = model
        self.assertEqual(self.cli()[0], 0)

    def test_cevapla_kontrol_yoluyla_iletisim_okul_bilgisine_girer(self):
        self.ig.items = [item(5, f'Hoca {HOCA}')]
        self.runner.return_value = zarf(cikti(kayit(ids=('5',)), etkinlikler=[etkinlik('5')]))
        out, err = io.StringIO(), io.StringIO()
        kod = main(('kontrol',), yollar=self.y, istemci_fabrika=lambda: self.ig, runner=self.runner,
                   simdi=lambda: SIMDI, stdout=out, stderr=err)
        self.assertEqual(kod, 0, err.getvalue())
        self.assertEqual(json.loads(out.getvalue())['iletisim'][0]['deger'], HOCA)
        veri = json_oku(self.y.okul_bilgi)
        self.assertEqual((len(veri['etkinlikler']), veri['iletisim'][0]['deger']), (1, HOCA))


class SerbestPostaHocaTest(unittest.TestCase):
    """Ek 10b: hocanın yahoo/gmail adresi, soru-cevap kaynağı personel rolü anıyorsa alınır ve paylaşılır."""

    def dogrula(self, kaynak, ids):
        kaynaklar = {str(i): {'metin': t, 'zaman': '2026-11-13T17:27:00+02:00'} for i, t in kaynak.items()}
        oge = {'kisi': 'Physics hocası', 'ders': 'Physics', 'tur': 'e-posta',
               'deger': 's.yalcin@yahoo.com', 'kaynak_mesaj_idleri': list(ids), 'guven': 'grupta_paylasildi'}
        return ayiklayici.iletisim_dogrula([oge], kaynaklar, Temizle())

    def test_soru_kaynagi_ile_kabul(self):
        kaynak = {1: 'Does anyone have the email address the professor of physics?', 2: 's.yalcin@yahoo.com'}
        sonuc = self.dogrula(kaynak, ('1', '2'))
        self.assertEqual([(k['deger'], k['kaynak_tarih']) for k in sonuc], [('s.yalcin@yahoo.com', '2026-11-13')])

    def test_personel_rolu_yoksa_red(self):
        self.assertEqual(self.dogrula({2: 's.yalcin@yahoo.com'}, ('2',)), [])
        self.assertEqual(self.dogrula({1: 'benim mailim', 2: 's.yalcin@yahoo.com'}, ('1', '2')), [])

    def test_kayitli_serbest_adres_cevapta_calisir_baglamdaki_degil(self):
        bilgi = {'iletisim': [{'tur': 'e-posta', 'deger': 's.yalcin@yahoo.com'}]}
        izinli = cevapci.izinli_epostalar({'son_mesajlar': [{'metin': 'ali@gmail.com'}]}, bilgi)
        self.assertIn('s.yalcin@yahoo.com', izinli)
        self.assertNotIn('ali@gmail.com', izinli)
        self.assertIn('BİREBİR', ayiklayici.ILETISIM_ISTEM)
        self.assertIn('SORU mesajını', ayiklayici.ILETISIM_ISTEM)
