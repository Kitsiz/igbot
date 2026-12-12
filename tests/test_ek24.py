"""Ek 24: tek seferde gönderilen çoklu fotoğraf (albüm, `generic_xma`) fotoğraf olarak okunur."""
import base64
import hashlib
import io
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import Mock, call, patch

from igbot import cevapci, mesajlar, resimler
from igbot.cli import main
from igbot.depolama import Yollar, dizin, json_oku, json_yaz
from igbot.mesajlar import iso
from tests.sahte import SIMDI, TID
from tests.test_cevapci import ARKADAS, IkiGrup, soru
from tests.test_ek15 import HAM
from tests.test_ek17 import OKUL_UID, Ek17Taban
from tests.test_resimler import JPEG, URL, foto, url, zarf


def eleman(i, **kw):
    """Gerçek gözlemin şekli: layout 9, media_viewer hedefi, iç içe image_versions2, preview_url yok."""
    veri = dict(xma_layout_type=9, target_url=f'instagram://media_viewer/{i}?sig=sentinel-url',
                preview_media_fbid=900000 + hash(str(i)) % 1000, preview_url=None,
                preview_url_info={'url': f'{URL}-onizleme-{i}', 'width': 100, 'height': 100},
                original_image_width=2480, original_image_height=3307,
                image_versions2={'candidates': [{'width': 1080, 'height': 1440, 'url': url(i)},
                                                 {'width': 2480, 'height': 3307, 'url': url(f'{i}-buyuk')}]})
    veri.update(kw)
    return veri


def album(i, *elemanlar, metin='', yas=10, **kw):
    return soru(i, metin, yas=yas, item_type='generic_xma', generic_xma=list(elemanlar), **kw)


def cikartma(i, **kw):
    return soru(i, '', item_type='generic_xma', generic_xma=[{
        'xma_layout_type': 0, 'sticker_type': 'cutout_sticker', 'attachment_id': 'cutout_photo_123',
        'preview_url': f'{URL}-cikartma-{i}', 'target_url': None}], **kw)


def gonderi_paylasimi(i, **kw):
    return soru(i, '', item_type='generic_xma', generic_xma=[{
        'xma_layout_type': 0, 'target_url': 'https://www.instagram.com/p/ABC123/',
        'preview_url': f'{URL}-gonderi-{i}'}], **kw)


class TanimaTest(unittest.TestCase):
    def test_iki_elemanli_album_iki_fotograf_ve_anahtarlar(self):
        item = album(10, eleman('a'), eleman('b'))
        self.assertEqual(list(resimler.adaylar(item)), [url('a'), url('b')])
        kaynaklar = list(resimler.kaynaklar(item, '10'))
        self.assertEqual([(k.mesaj_id, k.url, k.ana_id) for k in kaynaklar],
                         [('10_0', url('a'), '10'), ('10_1', url('b'), '10')])
        self.assertEqual(len({k.mesaj_id for k in kaynaklar}), 2)
        self.assertTrue(resimler.album_mi(item))

    def test_tek_fotograf_anahtari_degismedi(self):
        self.assertEqual(list(resimler.kaynaklar(foto(1), '1')), [resimler.Kaynak('1', url(1))])
        self.assertFalse(resimler.album_mi(foto(1)))

    def test_cikartma_fotograf_degil(self):
        for item in (cikartma(5),
                     # çıkartma image_versions2 taşısa ve media_viewer hedefi olsa da sticker_type varsa asla
                     album(6, eleman('s', sticker_type='cutout_sticker')),
                     album(7, eleman('t', xma_layout_type=0, target_url=None)),
                     album(8, eleman('u', image_versions2=None)),
                     album(9, eleman('v', image_versions2={'candidates': []}))):
            with self.subTest(item=item['item_id']):
                self.assertEqual(list(resimler.adaylar(item)), [])
                self.assertEqual(list(resimler.kaynaklar(item, item['item_id'])), [])
                self.assertFalse(resimler.album_mi(item))
                self.assertNotIn('resim', mesajlar.mesaj(item, SIMDI, {}, lambda x: x))

    def test_https_gonderi_ve_reel_paylasimi_fotograf_degil(self):
        for hedef in ('https://www.instagram.com/p/ABC123/', 'https://www.instagram.com/reel/XYZ/',
                      'https://example.com/haber'):
            with self.subTest(hedef=hedef):
                item = album(11, eleman('p', target_url=hedef))  # image_versions2 olsa bile
                self.assertEqual(list(resimler.adaylar(item)), [])
                self.assertFalse(resimler.album_mi(item))
        self.assertEqual(list(resimler.adaylar(gonderi_paylasimi(12))), [])

    def test_baska_tur_alani_album_sayilmaz(self):
        item = album(13, eleman('x'))
        item['item_type'] = 'xma_share'
        self.assertEqual(list(resimler.adaylar(item)), [])
        item['item_type'] = 'media_share'
        self.assertEqual(list(resimler.adaylar(item)), [])

    def test_kaybolan_album_elemani_okunmaz(self):
        item = album(14, eleman('k1', view_mode='once'), eleman('k2'), eleman('k3', is_ephemeral=True))
        self.assertEqual([k.mesaj_id for k in resimler.kaynaklar(item, '14')], ['14_1'])  # sıra korunur
        raven = album(15, eleman('r1'), eleman('r2'), view_mode='once')
        self.assertEqual(list(resimler.adaylar(raven)), [])
        self.assertTrue(resimler.kaybolan_fotograf(raven))
        item_raven = album(16, eleman('r3'))
        item_raven['item_type'] = 'raven_media'
        self.assertEqual(list(resimler.adaylar(item_raven)), [])

    def test_etiket(self):
        self.assertEqual(list(mesajlar.ekler(album(20, eleman('a'), eleman('b')))),
                         [{'tur': 'medya', 'ad': 'Fotoğraf (2)'}])
        self.assertEqual(list(mesajlar.ekler(album(21, eleman('a')))), [{'tur': 'medya', 'ad': 'Fotoğraf'}])
        self.assertEqual(list(mesajlar.ekler(cikartma(22))), [{'tur': 'paylasim', 'ad': 'Paylaşım'}])
        self.assertEqual(list(mesajlar.ekler(gonderi_paylasimi(23))), [{'tur': 'paylasim', 'ad': 'Paylaşım'}])
        # karışık: albüm elemanları fotoğraf, çıkartma elemanı Paylaşım kalır
        karisik = album(24, eleman('a'), eleman('b', sticker_type='cutout_sticker'), eleman('c'))
        self.assertEqual(list(mesajlar.ekler(karisik)),
                         [{'tur': 'medya', 'ad': 'Fotoğraf (2)'}, {'tur': 'paylasim', 'ad': 'Paylaşım'}])
        cikti = mesajlar.mesaj(album(20, eleman('a'), eleman('b')), SIMDI, {'2': 'ada'}, lambda x: x)
        self.assertTrue(cikti['resim'])
        self.assertNotIn(URL, json.dumps(cikti))
        self.assertNotIn('sentinel-url', json.dumps(cikti))
        self.assertEqual(list(mesajlar.ekler(foto(1))), [{'tur': 'medya', 'ad': 'Fotoğraf veya video'}])


class ArkadasTaban(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.y = Yollar(Path(tmp.name) / 'durum', Path(tmp.name) / 'gizli')
        dizin(self.y.durum)
        dizin(self.y.gizli)
        json_yaz(self.y.oturum, {'cookies': {'ds_user_id': '1'}})
        self.config = {'thread_id': TID, 'cevapci': {'etkin': True, 'thread_id': ARKADAS}}
        json_yaz(self.y.config, self.config)
        json_yaz(self.y.okul_bilgi, {'thread_id': TID, 'guncellendi': iso(SIMDI)})
        self.ig = IkiGrup()
        self.runner = Mock(side_effect=AssertionError('beklenmeyen model çağrısı'))
        self.indir = self.enterContext(patch.object(resimler, 'indir', return_value=JPEG))

    def cli(self, *komut, kod=0):
        out, err = io.StringIO(), io.StringIO()
        gercek = main(komut, yollar=self.y, istemci_fabrika=lambda: self.ig, runner=self.runner,
                      simdi=lambda: SIMDI, stdout=out, stderr=err)
        basilan = out.getvalue() + err.getvalue()
        for parca in (URL, 'sentinel-url', base64.b64encode(JPEG).decode()):
            self.assertNotIn(parca, basilan)
        self.assertEqual(gercek, kod, basilan)
        return json.loads(out.getvalue()) if out.getvalue() else None

    def model_yaniti(self, veri, **kw):
        self.runner.side_effect = None
        self.runner.return_value = zarf(veri, **kw)

    def blok(self):
        kw = self.runner.call_args.kwargs
        veri = json.loads(kw['input'])
        self.assertNotIn(URL, kw['input'])
        return veri['message']['content']

    def etiketler(self):
        return [b['text'] for b in self.blok()[1::2]]

    def hafiza(self):
        return json_oku(self.y.resim_hafiza) if self.y.resim_hafiza.exists() else {}

    def hazir(self, *eskiler):
        self.ig.arkadas = [soru(1, 'Eski mesaj', yas=100), *eskiler]
        self.cli('cevapla')  # ilk imleç: eski mesajlara cevap yok
        self.runner.assert_not_called()

    def log_temiz(self):
        metin = self.y.cevapci_log.read_text() if self.y.cevapci_log.exists() else ''
        for parca in (URL, 'sentinel-url', 'FOTO_OZETI'):
            self.assertNotIn(parca, metin)


class ArkadasAlbumTest(ArkadasTaban):
    def test_baglamdaki_album_iki_fotograf_okunur_onbellek_eleman_basina_yeniden_indirilmez(self):
        self.hazir()
        self.ig.arkadas[:0] = [soru(3, '@okuyucu şu iki fotoğrafta ne yazıyor?', yas=5),
                               album(2, eleman('a'), eleman('b'), yas=20)]
        self.model_yaniti({'cevap_ver': True, 'cevap': 'Birinde A, ötekinde B yazıyor.', 'resim_ozetleri': {
            '2_0': 'FOTO_OZETI birinci: ELEC sınavı 11 Aralık', '2_1': 'FOTO_OZETI ikinci: WEBP teslim 14 Aralık',
            '2': 'albümün kendisi için sahte', '2_9': 'sahte eleman'}})
        self.cli('cevapla')
        self.assertEqual(self.indir.call_args_list, [call(url('a')), call(url('b'))])
        self.assertEqual(self.etiketler(), ['[resim mesaj_id=2_0]', '[resim mesaj_id=2_1]'])
        istem = self.blok()[0]['text'].replace(' ', '')
        self.assertIn('"resim_mesaj_idleri":["2_0","2_1"]', istem)
        self.assertNotIn('"resim_mesaj_id":', istem)
        kayit = self.hafiza()
        self.assertEqual(sorted(kayit), [f'{ARKADAS}:2_0', f'{ARKADAS}:2_1'])  # eleman başına, farklı anahtar
        self.assertIn('ELEC sınavı', kayit[f'{ARKADAS}:2_0']['ozet'])
        self.assertIn('WEBP teslim', kayit[f'{ARKADAS}:2_1']['ozet'])
        self.assertEqual(self.ig.gonderimler[0][0], 'Birinde A, ötekinde B yazıyor.')
        # ikinci soru: yeniden indirme yok, özetler elemanlarla birlikte metin olarak gider
        self.ig.arkadas.insert(0, soru(4, '@okuyucu ikincisi neydi?', uid=3, yas=3))
        self.model_yaniti({'cevap_ver': False, 'cevap': ''}, stream=False)
        self.cli('cevapla')
        self.assertEqual(self.indir.call_count, 2)
        prompt = self.runner.call_args.kwargs['input']
        self.assertIn('[resim mesaj_id=2_0 (önceden okundu)]: FOTO_OZETI birinci', prompt)
        self.assertIn('[resim mesaj_id=2_1 (önceden okundu)]: FOTO_OZETI ikinci', prompt)
        self.assertNotIn('resim_mesaj_idleri', prompt)
        self.log_temiz()

    def test_yarim_okunmus_album_yalniz_eksik_eleman_indirilir(self):
        self.hazir()
        json_yaz(self.y.resim_hafiza, {f'{ARKADAS}:2_0': {'ozet': 'FOTO_OZETI ilk', 'zaman': iso(SIMDI)}})
        self.ig.arkadas[:0] = [soru(3, '@okuyucu bunlar ne?', yas=5), album(2, eleman('a'), eleman('b'), yas=20)]
        self.model_yaniti({'cevap_ver': True, 'cevap': 'Ok.', 'resim_ozetleri': {'2_1': 'FOTO_OZETI ikinci'}})
        self.cli('cevapla')
        self.assertEqual(self.indir.call_args_list, [call(url('b'))])
        self.assertEqual(self.etiketler(), ['[resim mesaj_id=2_1]'])
        self.assertIn('resim_mesaj_idleri', self.blok()[0]['text'])
        self.assertEqual(sorted(self.hafiza()), [f'{ARKADAS}:2_0', f'{ARKADAS}:2_1'])

    def test_eski_tek_fotograf_onbellegi_gecerli_kalir(self):
        self.hazir()
        json_yaz(self.y.resim_hafiza, {f'{ARKADAS}:2': {'ozet': 'FOTO_OZETI eski tek', 'zaman': iso(SIMDI)}})
        self.ig.arkadas[:0] = [soru(3, '@okuyucu bu ne?', yas=5), foto(2, yas=20)]
        self.model_yaniti({'cevap_ver': True, 'cevap': 'Ok.'}, stream=False)
        self.cli('cevapla')
        self.indir.assert_not_called()
        self.assertIn('[resim mesaj_id=2 (önceden okundu)]: FOTO_OZETI eski tek', self.runner.call_args.kwargs['input'])

    def test_cikartma_ve_gonderi_paylasimi_indirilmez(self):
        self.hazir()
        self.ig.arkadas[:0] = [soru(5, '@okuyucu bunlar ne?', yas=5), gonderi_paylasimi(4, yas=8),
                               cikartma(3, yas=12), album(2, eleman('x', sticker_type='cutout_sticker'), yas=20)]
        self.model_yaniti({'cevap_ver': True, 'cevap': 'Ok.'}, stream=False)
        self.cli('cevapla')
        self.indir.assert_not_called()
        self.assertEqual(self.runner.call_args.args[0][-2:], ['--output-format', 'json'])  # görselsiz çağrı
        self.assertNotIn('resim_mesaj_id', self.runner.call_args.kwargs['input'])
        self.assertFalse(self.y.resim_hafiza.exists())

    def test_album_ve_tek_fotograflar_karisik_en_fazla_alti_en_yeni_once(self):
        self.hazir()
        self.ig.arkadas[:0] = [soru(9, '@okuyucu hepsine bak', yas=3), foto(8, yas=5), foto(7, yas=8),
                               foto(6, yas=11), album(5, *(eleman(f'e{i}') for i in range(4)), yas=15)]
        self.model_yaniti({'cevap_ver': True, 'cevap': 'Ok.'})
        self.cli('cevapla')
        # en yeni mesaj önce (8, 7, 6), sonra albüm elemanları sırayla; toplam 6 (5_3 sınır dışı)
        self.assertEqual(self.indir.call_args_list, [call(url(8)), call(url(7)), call(url(6)),
                                                     call(url('e0')), call(url('e1')), call(url('e2'))])
        self.assertEqual(self.etiketler(), ['[resim mesaj_id=8]', '[resim mesaj_id=7]', '[resim mesaj_id=6]',
                                            '[resim mesaj_id=5_0]', '[resim mesaj_id=5_1]', '[resim mesaj_id=5_2]'])

    def alinti_albumu(self, tam):
        self.hazir()
        alinti = {'item_id': '5', 'item_type': 'generic_xma'}
        if tam:
            alinti['generic_xma'] = [eleman(f'e{i}') for i in range(4)]
        self.ig.arkadas = [soru(100, '@okuyucu şunlar ne?', yas=3, replied_to_message=alinti),
                           *(foto(i, yas=20 - i) for i in range(9, 5, -1)),  # 9 en yeni ... 6
                           album(5, *(eleman(f'e{i}') for i in range(4)), yas=40), soru(1, 'Eski', yas=100)]
        self.model_yaniti({'cevap_ver': True, 'cevap': 'Ok.'})
        self.cli('cevapla')
        # alıntı albümün 4 elemanı önce, kalan 2 yer bağlamdaki en yeni tek fotoğraflara
        self.assertEqual(self.indir.call_args_list,
                         [call(url(f'e{i}')) for i in range(4)] + [call(url(9)), call(url(8))])
        self.assertEqual(self.etiketler()[:4], [f'[resim mesaj_id=5_{i}]' for i in range(4)])
        self.assertIn('"yanitlanan_mesaj_id":"5"', self.blok()[0]['text'].replace(' ', ''))

    def test_yanitlanan_mesaj_albumse_elemanlari_onceliklidir_kesik_alinti(self):
        self.alinti_albumu(tam=False)  # replied_to_message elemansız: asıl mesaj bağlamdan bulunur

    def test_yanitlanan_mesaj_albumse_elemanlari_onceliklidir_tam_alinti(self):
        self.alinti_albumu(tam=True)

    def test_alinti_cikartma_veya_gonderi_ise_fotograf_sayilmaz(self):
        self.hazir()
        for item in (cikartma(5, yas=40), gonderi_paylasimi(5, yas=40)):
            with self.subTest(item=item['generic_xma'][0].get('sticker_type') or 'gonderi'):
                self.indir.reset_mock()
                self.ig.arkadas = [soru(7, '@okuyucu bu ne?', yas=3, replied_to_message={
                    'item_id': '5', 'item_type': 'generic_xma'}), item, soru(1, 'Eski', yas=100)]
                self.model_yaniti({'cevap_ver': True, 'cevap': 'Ok.'}, stream=False)
                self.cli('cevapla')
                self.indir.assert_not_called()

    def test_kaybolan_album_elemani_okunmaz(self):
        self.hazir()
        self.ig.arkadas[:0] = [soru(3, '@okuyucu bunlar ne?', yas=5),
                               album(2, eleman('a', view_mode='once'), eleman('b'), yas=20)]
        self.model_yaniti({'cevap_ver': True, 'cevap': 'Ok.'})
        self.cli('cevapla')
        self.assertEqual(self.indir.call_args_list, [call(url('b'))])
        self.assertEqual(self.etiketler(), ['[resim mesaj_id=2_1]'])

    def test_kaybolan_tum_album_baglamdan_cikar_indirme_yok(self):
        self.hazir()
        self.ig.arkadas[:0] = [soru(3, '@okuyucu bunlar ne?', yas=5),
                               album(2, eleman('a'), eleman('b'), yas=20, view_mode='once')]
        self.model_yaniti({'cevap_ver': True, 'cevap': 'Ok.'}, stream=False)
        self.cli('cevapla')
        self.indir.assert_not_called()

    def test_resimler_kapaliysa_album_indirilmez(self):
        self.hazir()
        json_yaz(self.y.config, {**self.config, 'resimler': {'etkin': False}})
        self.ig.arkadas[:0] = [soru(3, '@okuyucu bunlar ne?', yas=5), album(2, eleman('a'), eleman('b'), yas=20)]
        self.model_yaniti({'cevap_ver': True, 'cevap': 'Ok.'}, stream=False)
        self.cli('cevapla')
        self.indir.assert_not_called()

    def test_istem_notu_album_kimligini_anlatir(self):
        self.assertIn('resim_mesaj_idleri', cevapci._RESIM_NOTU)
        self.assertIn('<mesaj_id>_<sıra>', cevapci._RESIM_NOTU)


class OkulAlbumTest(Ek17Taban):
    def okul_album(self, i, yas, n, **kw):
        return dict(album(i, *(eleman(f'{i}-{k}') for k in range(n)), yas=yas, uid=OKUL_UID), **kw)

    def hafiza(self):
        return json_oku(self.y.resim_hafiza) if self.y.resim_hafiza.exists() else {}

    def test_okul_taze_dort_sinir_album_elemanlari_tek_tek_ve_yeniden_indirilmez(self):
        self.ig.okul = [self.okul_album(61, 120, 3), self.okul_album(60, 240, 3), soru(44, HAM, uid=OKUL_UID, yas=600)]
        self.ozetler(**{f'm{i}-{k}': f'Özet {i}-{k}' for i in (60, 61) for k in range(3)})
        self.okul_cikti['resim_ozetleri'] = {f'{i}_{k}': f'FOTO_OZETI {i}_{k}' for i in (60, 61) for k in range(3)}
        self.baslat()
        self.assertEqual(self.sor('@okuyucu okul grubuna bak'), (0, ''))
        # en yeni mesaj önce: 61'in 3 elemanı + 60'ın ilk elemanı = 4
        self.assertEqual(self.indir.call_args_list, [call(url('61-0')), call(url('61-1')), call(url('61-2')),
                                                     call(url('60-0'))])
        self.assertEqual(self.okul_resimli, [4])
        self.assertEqual(sorted(self.hafiza()), sorted(f'{TID}:{k}' for k in ('61_0', '61_1', '61_2', '60_0')))
        self.assertEqual(self.taze_loglari()[0]['foto_okunan'], 4)
        self.assertIn('2 tanesi okunamadı', self.cevap_istemleri()[0])
        self.assertEqual(self.taze_loglari()[0].get('foto'), None)
        # ikinci okuma: önbellekteki 4 eleman yeniden indirilmez, kalan 2 okunur
        self.simdi += timedelta(minutes=11)
        self.bilgi(yas=1)
        self.indir.reset_mock()
        self.sor('@okuyucu okul grubuna bak', i=3, uid=3)
        self.assertEqual(self.indir.call_args_list, [call(url('60-1')), call(url('60-2'))])
        self.assertEqual(len(self.hafiza()), 6)
        okul_istemleri = [ist for t, ist, _ in self.cagrilar if t == 'okul']
        self.assertIn(f'[resim mesaj_id=61_0 (önceden okundu)]: FOTO_OZETI 61_0', okul_istemleri[1])
        self.log_temiz()
        self.guvenlik()

    def test_arka_plan_yenilemesi_album_indirmez_onbellek_ozetini_salt_okur(self):
        json_yaz(self.y.resim_hafiza, {f'{TID}:61_0': {'ozet': 'FOTO_OZETI ilk', 'zaman': iso(SIMDI - timedelta(days=1))}})
        md5 = hashlib.md5(self.y.resim_hafiza.read_bytes()).hexdigest()
        self.ig.okul = [self.okul_album(61, 120, 2), soru(44, HAM, uid=OKUL_UID, yas=600)]
        self.bilgi(yas=7)
        self.ig.arkadas = [soru(1, 'merhaba', yas=120)]
        self.assertEqual(self.sci(), (0, ''))
        self.indir.assert_not_called()
        self.assertEqual(self.okul_resimli, [0])
        ist = [i for t, i, _ in self.cagrilar if t == 'okul'][0]
        self.assertIn('[resim mesaj_id=61_0 (önceden okundu)]: FOTO_OZETI ilk', ist)
        self.assertEqual(hashlib.md5(self.y.resim_hafiza.read_bytes()).hexdigest(), md5)
        self.assertEqual(self.taze_loglari(), [])
        self.guvenlik()

    def test_okul_cikartma_ve_gonderi_indirilmez(self):
        self.ig.okul = [dict(cikartma(62, yas=100), user_id=str(OKUL_UID)),
                        dict(gonderi_paylasimi(63, yas=200), user_id=str(OKUL_UID)),
                        soru(44, HAM, uid=OKUL_UID, yas=600)]
        self.baslat()
        self.assertEqual(self.sor('@okuyucu okul grubuna bak'), (0, ''))
        self.indir.assert_not_called()
        self.assertEqual(self.okul_resimli, [0])

    def test_kontrol_album_elemanlarini_okur(self):
        yol = self.y
        self.ig.okul = [self.okul_album(61, 120, 2)]
        self.okul_cikti['resim_ozetleri'] = {'61_0': 'FOTO_OZETI birinci', '61_1': 'FOTO_OZETI ikinci', '61': 'sahte'}
        self.okul_cikti['duyurular'] = [{'ozet': 'Albümden duyuru', 'kaynak_mesaj_idleri': ['61']}]
        out, err = io.StringIO(), io.StringIO()
        kod = main(('kontrol', '--gun', '1'), yollar=yol, istemci_fabrika=self.fabrika, runner=self.runner,
                   simdi=lambda: SIMDI, stdout=out, stderr=err)
        self.assertEqual(kod, 0, err.getvalue())
        self.assertEqual(self.indir.call_args_list, [call(url('61-0')), call(url('61-1'))])
        self.assertEqual(self.okul_resimli, [2])
        self.assertEqual(sorted(self.hafiza()), [f'{TID}:61_0', f'{TID}:61_1'])
        self.assertEqual(json.loads(out.getvalue())['duyurular'][0]['kaynak_mesaj_idleri'], ['61'])
        for parca in (URL, 'sentinel-url'):
            self.assertNotIn(parca, out.getvalue() + err.getvalue())


if __name__ == '__main__':
    unittest.main()
