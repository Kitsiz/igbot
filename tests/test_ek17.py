"""Ek 17: taze okul okumasında (Ek 15) okul grubunun okunmamış fotoğrafları da okunur."""
import hashlib
import json
from datetime import timedelta
from unittest.mock import call, patch

from igbot import cevapci, resimler
from igbot.depolama import json_oku, json_yaz
from igbot.mesajlar import iso
from tests.sahte import SIMDI, TID, etkinlik
from tests.test_cevapci import soru
from tests.test_ek15 import HAM, Ek15Taban
from tests.test_resimler import JPEG, URL, foto, medya, url

OKUL_UID = 77777777
OZET = 'FOTO_OZETI_Z7 ELEC sınavı 11 Aralık 10:00 oda 2101'


def okul_foto(i, yas, **kw):
    return foto(i, uid=OKUL_UID, yas=yas, **kw)


def akis(ham):
    """Görselli claude-code çağrısının stream-json çıktısı."""
    from types import SimpleNamespace as Nesne
    sonuc = {'type': 'result', 'is_error': False, 'result': ham, 'modelUsage': {'gercek-model': {}}}
    return Nesne(returncode=0, stdout=json.dumps({'type': 'system', 'subtype': 'init'}) + '\n'
                 + json.dumps(sonuc) + '\n', stderr=URL)


class Ek17Taban(Ek15Taban):
    def setUp(self):
        super().setUp()
        self.indir = self.enterContext(patch.object(resimler, 'indir', return_value=JPEG))
        self.okul_resimli = []  # her okul çağrısında görüntü sayısı
        self.gorsel_hata = False
        self.okul_cikti['resim_ozetleri'] = {}

    def _runner(self, cmd, **kw):
        model = cmd[cmd.index('--model') + 1]
        if model != 'okul-model' or '--input-format' not in cmd:
            if model == 'okul-model':
                self.okul_resimli.append(0)
                cikti = {k: v for k, v in self.okul_cikti.items() if k != 'resim_ozetleri'}
                self.cagrilar.append(('okul', kw['input'], kw.get('timeout')))
                from tests.test_cevapci import zarf
                return zarf('bozuk' if self.okul_hata else json.dumps(cikti))
            return super()._runner(cmd, **kw)
        # Görselli okul çağrısı: tek satır stream-json kullanıcı mesajı, araç yok.
        self.assertEqual(cmd[cmd.index('--tools') + 1], '')
        veri = json.loads(kw['input'])
        blok = veri['message']['content']
        self.okul_resimli.append(sum(1 for b in blok if b.get('type') == 'image'))
        self.assertNotIn(URL, kw['input'])
        self.cagrilar.append(('okul', blok[0]['text'], kw.get('timeout')))
        if self.gorsel_hata or self.okul_hata:
            return akis('bozuk')
        return akis(json.dumps(self.okul_cikti))

    def ozetler(self, **kw):
        self.okul_cikti['resim_ozetleri'] = {k.lstrip('m'): v for k, v in kw.items()}

    def hafiza(self):
        return json_oku(self.y.resim_hafiza) if self.y.resim_hafiza.exists() else {}

    def log_temiz(self):
        metin = self.y.cevapci_log.read_text()
        for parca in (URL, 'sentinel-url', 'FOTO_OZETI_Z7', 'HAM_OKUL_METNI_Q9', 'oda 2101'):
            self.assertNotIn(parca, metin)


class TazeFotoTest(Ek17Taban):
    def test_taze_okuma_fotografi_okur_ve_ozetini_hafizaya_yazar(self):
        self.ig.okul = [okul_foto(45, 300), soru(44, HAM, uid=OKUL_UID, yas=600)]
        self.okul_cikti['etkinlikler'] = [etkinlik('45', baslik='Fotoğraftaki sınav')]
        self.ozetler(m45=OZET)
        self.baslat()
        self.assertEqual(self.sor('@okuyucu okul grubuna bak'), (0, ''))
        self.assertEqual([t for t, _, _ in self.cagrilar], ['okul', 'cevap'])
        self.assertEqual(self.okul_resimli, [1])
        self.indir.assert_called_once_with(url(45))
        self.assertLessEqual(self.cagrilar[0][2], cevapci.OKUL_TAZE_SURE_SN)
        self.assertEqual(self.hafiza()[f'{TID}:45']['ozet'], OZET)
        ist = self.cevap_istemleri()[0]
        self.assertIn('Fotoğraftaki sınav', ist.split('<okul_bilgisi>')[1])
        self.assertNotIn('FOTO_OZETI_Z7', ist)  # cevapçı yalnız okul-bilgi özetini görür, ham özet/görüntü değil
        self.assertNotIn('okunamadı', ist)
        self.assertEqual([(v['okul_taze'], v['foto_okunan'], v['foto_onbellek'], v.get('foto'))
                          for v in self.taze_loglari()], [('yenilendi', 1, 0, None)])
        self.assertEqual(len(self.ig.gonderimler), 1)
        self.log_temiz()
        self.guvenlik()

    def test_ikinci_taze_okumada_ayni_fotograf_indirilmez(self):
        self.ig.okul = [okul_foto(45, 300), soru(44, HAM, uid=OKUL_UID, yas=600)]
        self.ozetler(m45=OZET)
        self.baslat()
        self.sor('@okuyucu okul grubuna bak')
        self.simdi += timedelta(minutes=11)
        self.bilgi(yas=1)
        self.ozetler(m45='değiştirilmemeli')
        self.sor('@okuyucu okul grubuna bak', i=3, uid=3)
        self.assertEqual(len(self.okul_okumalari()), 2)
        self.indir.assert_called_once()
        self.assertEqual(self.okul_resimli, [1, 0])
        okul_istemleri = [ist for t, ist, _ in self.cagrilar if t == 'okul']
        self.assertIn(f'[resim mesaj_id=45 (önceden okundu)]: {OZET}', okul_istemleri[1])
        self.assertEqual(self.hafiza()[f'{TID}:45']['ozet'], OZET)
        self.assertEqual([(v['foto_okunan'], v['foto_onbellek']) for v in self.taze_loglari()], [(1, 0), (0, 1)])
        self.log_temiz()
        self.guvenlik()

    def test_sinir_dort_en_yeniler_once(self):
        self.ig.okul = [okul_foto(50 + i, 100 + 60 * (6 - i)) for i in range(6, 0, -1)]  # 56 en yeni
        self.ozetler(**{f'm{50 + i}': f'Özet {i}' for i in range(1, 7)})
        self.baslat()
        self.sor('@okuyucu okul grubuna bak')
        self.assertEqual(self.indir.call_args_list, [call(url(i)) for i in (56, 55, 54, 53)])
        self.assertEqual(self.okul_resimli, [4])
        self.assertEqual(sorted(self.hafiza()), sorted(f'{TID}:{i}' for i in (53, 54, 55, 56)))
        self.assertEqual(self.taze_loglari()[0]['foto_okunan'], 4)
        ist = self.cevap_istemleri()[0]
        self.assertIn('son fotoğraflardan 2 tanesi okunamadı', ist)
        self.guvenlik()

    def test_sinir_ayari_ve_tavan(self):
        self.assertEqual(resimler.sinir({}, 'okul_taze'), 4)
        self.assertEqual(resimler.sinir({'resimler': {'okul_taze_en_fazla': 2}}, 'okul_taze'), 2)
        self.assertEqual(resimler.sinir({'resimler': {'okul_taze_en_fazla': 99}}, 'okul_taze'), 4)
        self.assertEqual(resimler.sinir({'resimler': {'etkin': False}}, 'okul_taze'), 0)

    def test_resimler_kapaliysa_indirme_yok_metinle_okur(self):
        self.config['resimler'] = {'etkin': False}
        json_yaz(self.y.config, self.config)
        self.ig.okul = [okul_foto(45, 300)]
        self.baslat()
        self.sor('@okuyucu okul grubuna bak')
        self.indir.assert_not_called()
        self.assertEqual(self.okul_resimli, [0])
        self.assertFalse(self.y.resim_hafiza.exists())
        self.assertEqual([v['okul_taze'] for v in self.taze_loglari()], ['yenilendi'])

    def test_kaybolan_video_okunmaz(self):
        kaybolan = okul_foto(46, 200, is_shh_mode=True)
        tek_gosterim = soru(47, '', uid=OKUL_UID, yas=210, item_type='visual_media',
                            visual_media={'view_mode': 'once', 'media': medya(47)})
        video = soru(48, '', uid=OKUL_UID, yas=220, item_type='media', media=medya(48, media_type=2))
        self.ig.okul = [kaybolan, tek_gosterim, video, soru(44, HAM, uid=OKUL_UID, yas=600)]
        self.ozetler(m46='x', m47='y', m48='z')
        self.baslat()
        self.assertEqual(self.sor('@okuyucu okul grubuna bak'), (0, ''))
        self.indir.assert_not_called()
        self.assertEqual(self.okul_resimli, [0])
        self.assertFalse(self.y.resim_hafiza.exists() and self.hafiza())
        self.assertNotIn('okunamadı', self.cevap_istemleri()[0])
        self.guvenlik()

    def test_indirme_hatasi_metinle_devam_ve_yine_cevap(self):
        self.indir.return_value = None
        self.ig.okul = [okul_foto(45, 300), soru(44, HAM, uid=OKUL_UID, yas=600)]
        self.baslat()
        self.assertEqual(self.sor('@okuyucu okul grubuna bak'), (0, ''))
        self.indir.assert_called_once()
        self.assertEqual(self.okul_resimli, [0])
        self.assertEqual([(v['okul_taze'], v.get('foto'), v['foto_okunan']) for v in self.taze_loglari()],
                         [('yenilendi', 'hata', 0)])
        ist = self.cevap_istemleri()[0]
        self.assertIn('az önce yeniden okundu', ist)
        self.assertIn('son fotoğraflardan 1 tanesi okunamadı', ist)
        self.assertEqual(len(self.ig.gonderimler), 1)
        self.log_temiz()
        self.guvenlik()

    def test_indirme_istisnasi_okumayi_dusurmez(self):
        self.ig.okul = [okul_foto(45, 300)]
        self.indir.side_effect = RuntimeError(URL)  # beklenmeyen istisna (metninde URL) okumayı düşürmez
        self.baslat()
        self.assertEqual(self.sor('@okuyucu okul grubuna bak'), (0, ''))
        self.assertEqual(self.okul_resimli, [0])
        self.assertEqual([(v['okul_taze'], v.get('foto')) for v in self.taze_loglari()], [('yenilendi', 'hata')])
        self.assertEqual(len(self.ig.gonderimler), 1)
        self.log_temiz()

    def test_sure_yetmezse_foto_atlanir_metinle_devam(self):
        self.ig.okul = [okul_foto(45, 300), soru(44, HAM, uid=OKUL_UID, yas=600)]
        self.baslat()
        with patch.object(cevapci, 'OKUL_TAZE_FOTO_MODEL_SN', cevapci.OKUL_TAZE_SURE_SN):
            self.assertEqual(self.sor('@okuyucu okul grubuna bak'), (0, ''))
        self.indir.assert_not_called()
        self.assertEqual(self.okul_resimli, [0])
        self.assertEqual([(v['okul_taze'], v.get('foto')) for v in self.taze_loglari()],
                         [('yenilendi', 'atlandi_sure')])
        self.assertIn('son fotoğraflardan 1 tanesi okunamadı', self.cevap_istemleri()[0])
        self.assertEqual(len(self.ig.gonderimler), 1)
        self.guvenlik()

    def test_ilk_indirmeden_sonra_sure_biterse_kalanlar_atlanir(self):
        self.ig.okul = [okul_foto(50 + i, 100 + 60 * (3 - i)) for i in range(3, 0, -1)]
        self.ozetler(**{f'm{50 + i}': f'Özet {i}' for i in range(1, 4)})
        saat = [0.0]
        self.indir.side_effect = lambda u: (saat.__setitem__(0, saat[0] + 40), JPEG)[1]  # yavaş indirme
        self.baslat()
        with patch.object(cevapci, '_mono', lambda: saat[0]):
            self.assertEqual(self.sor('@okuyucu okul grubuna bak'), (0, ''))
        self.indir.assert_called_once_with(url(53))
        self.assertEqual(self.okul_resimli, [1])
        self.assertEqual([(v['okul_taze'], v.get('foto'), v['foto_okunan']) for v in self.taze_loglari()],
                         [('yenilendi', 'atlandi_sure', 1)])
        self.assertLessEqual(self.cagrilar[0][2], cevapci.OKUL_TAZE_SURE_SN - 40)

    def test_gorselli_model_hatasi_metinle_yeniden_dener(self):
        self.gorsel_hata = True
        self.ig.okul = [okul_foto(45, 300), soru(44, HAM, uid=OKUL_UID, yas=600)]
        self.ozetler(m45=OZET)
        self.baslat()
        self.assertEqual(self.sor('@okuyucu okul grubuna bak'), (0, ''))
        self.assertEqual(self.okul_resimli, [1, 1, 0])  # ayıklayıcının iki görselli denemesi, sonra metin
        self.assertEqual([(v['okul_taze'], v.get('foto'), v['foto_okunan']) for v in self.taze_loglari()],
                         [('yenilendi', 'hata', 0)])
        self.assertFalse(self.hafiza())
        self.assertEqual(json_oku(self.y.okul_bilgi)['guncellendi'], iso(SIMDI))
        self.assertEqual(len(self.ig.gonderimler), 1)
        self.guvenlik()

    def test_model_tumden_hatali_yine_cevap(self):
        self.okul_hata = True
        self.ig.okul = [okul_foto(45, 300)]
        self.baslat()
        self.assertEqual(self.sor('@okuyucu okul grubuna bak'), (0, ''))
        self.assertEqual([(v['okul_taze'], v.get('hata')) for v in self.taze_loglari()], [('hata', 'model')])
        self.assertIn('Okul grubu şu an okunamadı', self.cevap_istemleri()[0])
        self.assertEqual(len(self.ig.gonderimler), 1)
        self.guvenlik()


class ArkaPlanTest(Ek17Taban):
    def test_arka_plan_indirmez_onbellek_ozetini_salt_okur(self):
        eski = iso(SIMDI - timedelta(days=200))  # budanacak kayıt: salt okunur olduğu için dosya yine değişmez
        json_yaz(self.y.resim_hafiza, {f'{TID}:45': {'ozet': OZET, 'zaman': iso(SIMDI - timedelta(days=1))},
                                       f'{TID}:9': {'ozet': 'eski', 'zaman': eski}})
        md5 = hashlib.md5(self.y.resim_hafiza.read_bytes()).hexdigest()
        self.ig.okul = [okul_foto(46, 200), okul_foto(45, 300), soru(44, HAM, uid=OKUL_UID, yas=600)]
        self.bilgi(yas=7)  # 6 saatlik arka plan okumasının vadesi gelmiş
        self.ig.arkadas = [soru(1, 'merhaba', yas=120)]
        self.assertEqual(self.sci(), (0, ''))
        self.assertEqual(len(self.okul_okumalari()), 1)
        self.indir.assert_not_called()
        self.assertEqual(self.okul_resimli, [0])
        ist = [i for t, i, _ in self.cagrilar if t == 'okul'][0]
        self.assertIn(f'[resim mesaj_id=45 (önceden okundu)]: {OZET}', ist)
        self.assertEqual(hashlib.md5(self.y.resim_hafiza.read_bytes()).hexdigest(), md5)
        self.assertEqual(json_oku(self.y.okul_bilgi)['guncellendi'], iso(SIMDI))
        self.assertEqual(self.taze_loglari(), [])
        self.guvenlik()

    def test_arka_plan_hafiza_dosyasi_yoksa_olusturmaz(self):
        self.ig.okul = [okul_foto(45, 300)]
        self.bilgi(yas=7)
        self.ig.arkadas = [soru(1, 'merhaba', yas=120)]
        self.assertEqual(self.sci(), (0, ''))
        self.assertEqual(len(self.okul_okumalari()), 1)
        self.indir.assert_not_called()
        self.assertFalse(self.y.resim_hafiza.exists())


class OkulNotuTest(Ek17Taban):
    def test_yeni_metin(self):
        n = cevapci.okul_notu({'guncellendi': SIMDI, 'grup': 'Okul'})
        self.assertNotIn('yalnız bot sahibinin okul kontrolünde', n)
        self.assertNotIn('özette yoktur', n)
        self.assertIn('fotoğrafların içeriği de', n)
        self.assertIn('son fotoğrafları da okunur', n)
        self.assertNotIn('okunamadı', n)
        self.assertNotIn("'", n)  # Türkçe istem metninde tipografik ’
        n = cevapci.okul_notu({'guncellendi': SIMDI, 'yenilendi': True, 'foto_okunamadi': 3})
        self.assertIn('son fotoğraflardan 3 tanesi okunamadı', n)
        self.assertIn('uydurma', n)
        for bozuk in (0, -1, True, '2', None):
            self.assertNotIn('tanesi okunamadı', cevapci.okul_notu({'guncellendi': SIMDI, 'foto_okunamadi': bozuk}))

    def test_istem_bayrakla(self):
        ist = cevapci.istem({'soru': 'x'}, {}, SIMDI, okul={'guncellendi': SIMDI, 'foto_okunamadi': 1})
        self.assertIn('son fotoğraflardan 1 tanesi okunamadı', ist)


if __name__ == '__main__':
    import unittest
    unittest.main()
