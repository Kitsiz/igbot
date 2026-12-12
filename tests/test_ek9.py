"""Ek 9 (hız/hata düzeltmesi) ve Ek 8b (art arda mesajlar) testleri."""
import io
import json
import stat
import subprocess
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace as Nesne
from unittest.mock import Mock, patch

import requests
from instagrapi.mixins import private as ig_private

from igbot import ayiklayici, cevapci, dinleyici, grup_hafiza, instagram
from igbot.cli import main
from igbot.depolama import (HEMEN_BEKLE_KODU, Hata, KilitMesgul, Yollar, dizin, json_oku, json_yaz, kilit)
from igbot.mesajlar import iso
from tests.sahte import CIKIS, SIMDI, TID, Sahte, item
from tests.test_cevapci import ARKADAS, IkiGrup, soru, zarf


def yapili(veri, result='düz metin, JSON değil'):
    return Nesne(returncode=0, stdout=json.dumps({'result': result, 'structured_output': veri,
                                                  'modelUsage': {'gercek-model': {}}}))


class InstagramHizTest(unittest.TestCase):
    def test_request_timeout_uyku_degil_ve_sifir(self):
        c = instagram.istemci_olustur()
        self.assertEqual(c.request_timeout, 0)
        c.request_timeout = 15  # eski oturum dosyasından gelse bile
        yanit = Mock(status_code=200, headers={}, url='u')
        yanit.json.return_value = {'status': 'ok'}
        self.assertIs(ig_private.time, instagram.time)
        with patch.object(c.private, 'get', return_value=yanit), patch.object(instagram.time, 'sleep') as uyku:
            self.assertEqual(c.private_request('direct_v2/test/', params={'limit': '1'}), {'status': 'ok'})
        # İlk istekte jitter yok; kitaplığın istek öncesi uykusu 0 (eskiden 15 sn).
        self.assertEqual([a.args[0] for a in uyku.call_args_list], [0])

    def test_http_zaman_asimi_ve_ag_hatasi(self):
        oturum = Nesne(request=Mock(return_value='r'))
        asil = oturum.request
        instagram._http_zaman_asimi(oturum)
        instagram._http_zaman_asimi(oturum)  # iki kez sarmaz
        self.assertEqual(oturum.request('GET', 'u'), 'r')
        asil.assert_called_once_with('GET', 'u', timeout=instagram.HTTP_ZAMAN_ASIMI)
        oturum.request('GET', 'u', timeout=3)
        self.assertEqual(asil.call_args.kwargs['timeout'], 3)
        for hata in (requests.ReadTimeout('x'), requests.ConnectTimeout('x'), requests.ConnectionError('x')):
            self.assertEqual((instagram.hata_cevir(hata).kod, instagram.hata_cevir(hata).mesaj), (5, instagram.AG))

    def test_model_beklemesinden_sonra_ek_uyku_yok(self):
        c = instagram.istemci_olustur()
        saat = iter([100.0, 100.5, 101.0, 110.0, 110.0])
        with patch.object(c, '_send_private_request'), patch.object(instagram.time, 'sleep') as uyku, \
                patch.object(instagram.time, 'monotonic', side_effect=lambda: next(saat)):
            c.private_request('a/', params={})  # ilk istek: uyku yok
            c.private_request('b/', params={})  # 0,5 sn sonra: 1-3 sn aralık
            c.private_request('c/', params={})  # 9 sn sonra (model çalıştı): ek uyku yok
        self.assertEqual(uyku.call_count, 1)
        self.assertTrue(1 <= uyku.call_args.args[0] <= 3)

    def test_hesap_onbellegi_alti_saat(self):
        with tempfile.TemporaryDirectory() as d:
            y = Yollar(Path(d) / 'durum', Path(d) / 'gizli')
            dizin(y.durum)
            dizin(y.gizli)
            json_yaz(y.oturum, {'cookies': {'sessionid': CIKIS}})
            ig = Sahte()
            yol = y.durum / 'hesap-onbellek.json'
            for gecen, istek in ((0, 1), (60, 0), (6 * 3600, 1)):
                ig.cagrilar.clear()
                _, hesap, _ = instagram.oturum_ac(y, lambda: ig, hesap_onbellegi=yol,
                                                  simdi=SIMDI + timedelta(seconds=gecen))
                self.assertEqual((str(hesap.pk), hesap.username), ('1', 'okuyucu'))
                self.assertEqual(ig.cagrilar.count(('hesap',)), istek, gecen)
            self.assertEqual(stat.S_IMODE(yol.stat().st_mode), 0o600)
            json_yaz(yol, dict(json_oku(yol), pk='999'))  # başka hesap: önbellek yok sayılır
            ig.cagrilar.clear()
            instagram.oturum_ac(y, lambda: ig, hesap_onbellegi=yol, simdi=SIMDI + timedelta(hours=6, seconds=1))
            self.assertEqual(ig.cagrilar.count(('hesap',)), 1)
            self.assertNotIn(CIKIS, yol.read_text())


class AdaptorSemaTest(unittest.TestCase):
    def test_json_schema_bayragi_ve_structured_output(self):
        with tempfile.TemporaryDirectory() as d:
            y = Nesne(durum=Path(d))
            runner = Mock(return_value=yapili({'cevap_ver': True, 'cevap': 'x'}))
            ham, gercek = ayiklayici.claude_code('p', 'm', y, runner, sema={'type': 'object'}, zaman_asimi=7)
            self.assertEqual((json.loads(ham), gercek), ({'cevap_ver': True, 'cevap': 'x'}, 'gercek-model'))
            cmd = runner.call_args.args[0]
            self.assertEqual(json.loads(cmd[cmd.index('--json-schema') + 1]), {'type': 'object'})
            self.assertEqual(runner.call_args.kwargs['timeout'], 7)
            self.assertEqual(cmd[cmd.index('--tools') + 1], '')
            for stdout, tur in (('bozuk', 'zarf'), (json.dumps({'is_error': True}), 'hata_sonucu'),
                                (json.dumps({'result': 'x', 'modelUsage': {}}), 'model_kullanim')):
                runner.return_value = Nesne(returncode=0, stdout=stdout)
                with self.assertRaises(ayiklayici.ModelHatasi) as h:
                    ayiklayici.claude_code('p', 'm', y, runner)
                self.assertEqual(h.exception.tur, tur)
            self.assertEqual(ayiklayici.hata_turu(subprocess.TimeoutExpired('c', 1)), 'zaman_asimi')


class Ek9CevapciTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.y = Yollar(Path(tmp.name) / 'durum', Path(tmp.name) / 'gizli')
        dizin(self.y.durum)
        dizin(self.y.gizli)
        json_yaz(self.y.oturum, {'cookies': {'sessionid': CIKIS}})
        self.ig = IkiGrup()
        self.fabrika = Mock(return_value=self.ig)
        self.config = {'thread_id': TID, 'grup': 'Okul',
                       'cevapci': {'etkin': True, 'thread_id': ARKADAS, 'model': 'cevap-model'},
                       'ayiklayici': {'model': 'okul-model'}}
        json_yaz(self.y.config, self.config)
        self.simdi = SIMDI
        self.runner = Mock(return_value=zarf('{"cevap_ver":true,"cevap":"Yanıt."}'))
        json_yaz(self.y.okul_bilgi, {'thread_id': TID, 'etkinlikler': [], 'duyurular': [], 'guncellendi': iso(SIMDI)})

    def sci(self, *args):
        out, err = io.StringIO(), io.StringIO()
        kod = main(args or ('cevapla',), yollar=self.y, istemci_fabrika=self.fabrika, runner=self.runner,
                   simdi=lambda: self.simdi, stdout=out, stderr=err)
        return kod, err.getvalue()

    def loglar(self):
        return [json.loads(s) for s in self.y.cevapci_log.read_text().splitlines()]

    def baslat(self, *eski):
        self.ig.arkadas = list(eski or [soru(1, 'merhaba', yas=120)])
        self.assertEqual(self.sci(), (0, ''))
        self.runner.reset_mock()

    def istekler(self):
        return [c for c in self.ig.cagrilar if c[0] != 'ayar']

    def config_yaz(self, **kw):
        self.config['cevapci'].update(kw)
        json_yaz(self.y.config, self.config)

    def test_hemen_turu_tek_istek_arka_plan_yok(self):
        self.baslat()
        self.config_yaz(grup_hafiza=True)  # özet vadesi gelmiş (hiç özet yok)
        json_yaz(self.y.okul_bilgi, {'thread_id': TID, 'guncellendi': iso(SIMDI - timedelta(hours=7))})
        okul_once = self.y.okul_bilgi.read_bytes()
        self.ig.cagrilar.clear()
        self.ig.arkadas.insert(0, soru(2, '@okuyucu soru?'))
        self.assertEqual(self.sci('cevapla', '--hemen'), (0, ''))
        # Hesap önbellekten: yalnız arkadaş grubu sayfası (+ gönderim), okul/hafıza yok.
        self.assertEqual([c[0] for c in self.istekler()], [f'direct_v2/threads/{ARKADAS}/'])
        self.assertEqual(len(self.ig.gonderimler), 1)
        self.runner.assert_called_once()
        self.assertEqual(self.y.okul_bilgi.read_bytes(), okul_once)
        self.assertFalse(self.y.grup_hafiza_imlec.exists())

    def test_hemen_turu_periyodik_saati_ertelemez(self):
        self.config_yaz(akilli=True)
        json_yaz(self.y.dinleyici_nabiz, {'zaman': iso(SIMDI)})
        self.baslat()
        kontrol = json_oku(cevapci._zamanlama_yolu(self.y))['son_kontrol']
        for gecen in (100, 200, 290):
            self.simdi = SIMDI + timedelta(seconds=gecen)
            json_yaz(self.y.dinleyici_nabiz, {'zaman': iso(self.simdi)})
            self.ig.arkadas.insert(0, soru(gecen, 'sohbet', yas=-gecen + 1))
            self.assertEqual(self.sci('cevapla', '--hemen'), (0, ''))
        z = json_oku(cevapci._zamanlama_yolu(self.y))
        self.assertEqual(z['son_kontrol'], kontrol)
        self.assertEqual(z['son_aktivite'], iso(SIMDI + timedelta(seconds=289)))
        a = cevapci.ayar(self.config)
        self.assertTrue(cevapci._bekle_mi(a, self.y, SIMDI + timedelta(seconds=299)))
        self.assertFalse(cevapci._bekle_mi(a, self.y, SIMDI + timedelta(seconds=300)))

    def test_periyodik_turda_once_cevap_sonra_kilitsiz_arka_plan(self):
        self.baslat()
        json_yaz(self.y.okul_bilgi, {'thread_id': TID, 'guncellendi': iso(SIMDI - timedelta(hours=7))})
        self.ig.okul = [soru(44, 'Okul duyurusu', uid=77777777)]
        sira = []

        def model(cmd, **kw):
            if '<grup_mesajlari>' in kw['input'] and 'Sen bir okul grubu' in kw['input']:
                with kilit(self.y):  # ana kilit arka plan sırasında boşta olmalı
                    sira.append('okul')
                return zarf('{"etkinlikler":[],"duyurular":[],"model":"m"}')
            sira.append('cevap')
            return zarf('{"cevap_ver":true,"cevap":"Yanıt."}')

        self.runner.side_effect = model
        self.ig.arkadas.insert(0, soru(2, '@okuyucu soru?'))
        self.assertEqual(self.sci(), (0, ''))
        self.assertEqual(sira, ['cevap', 'okul'])
        self.assertEqual(json_oku(self.y.okul_bilgi)['guncellendi'], iso(SIMDI))

    def test_okul_model_hatasi_turu_dusurmez_30_dk_bekler(self):
        json_yaz(self.y.okul_bilgi, {'thread_id': TID, 'guncellendi': iso(SIMDI - timedelta(hours=7))})
        self.ig.okul = [soru(44, 'Okul duyurusu', uid=77777777)]
        self.baslat()  # ilk tur: okul ayıklayıcısı çağrıldı ve bozuk yanıt verdi (varsayılan cevap JSON'u)
        self.assertEqual(self.loglar()[-1]['okul_bilgi'], {'hata': 'model'})
        self.simdi += timedelta(minutes=29)
        self.assertEqual(self.sci(), (0, ''))
        self.runner.assert_not_called()
        self.simdi += timedelta(minutes=2)
        self.assertEqual(self.sci(), (0, ''))
        self.assertEqual(self.runner.call_count, 2)  # ayıklayıcı kendi içinde iki dener
        self.assertNotIn('Okul duyurusu', self.y.cevapci_log.read_text())

    def test_hafiza_hatasi_once_cevap_tur_ve_geri_cekilme(self):
        self.config_yaz(grup_hafiza=True)
        json_yaz(self.y.okul_bilgi, {'thread_id': TID, 'guncellendi': iso(SIMDI + timedelta(days=1))})
        self.ig.arkadas = [soru(1, 'merhaba', yas=120)]
        self.runner.return_value = zarf('{"ekle":[],"guncelle":[],"sil":[]}')
        self.assertEqual(self.sci(), (0, ''))
        self.simdi += timedelta(hours=6)
        self.ig.arkadas.insert(0, soru(2, '@okuyucu soru?', yas=-6 * 3600 + 5))
        sira = []

        def model(cmd, **kw):
            if 'kalıcı bilgileri özetle' in kw['input']:
                sira.append('ozet')
                return zarf('Özet yazamıyorum, düz metin.')
            sira.append('cevap')
            return zarf('{"cevap_ver":true,"cevap":"Yanıt."}')

        self.runner.side_effect = model
        self.assertEqual(self.sci(), (0, ''))
        self.assertEqual(sira, ['cevap', 'ozet'])
        self.assertEqual(len(self.ig.gonderimler), 1)
        self.assertEqual(self.loglar()[-1]['grup_hafiza'], {'hata': 'json'})
        once = self.y.grup_hafiza_imlec.read_bytes()
        self.simdi += timedelta(minutes=10)
        self.assertEqual(self.sci(), (0, ''))
        self.assertEqual(sira, ['cevap', 'ozet'])  # 30 dk dolmadan yeniden denenmez
        self.assertEqual(self.y.grup_hafiza_imlec.read_bytes(), once)
        self.simdi += timedelta(minutes=21)
        self.runner.side_effect = None
        self.runner.return_value = zarf('{"ekle":[],"guncelle":[],"sil":[]}')
        self.assertEqual(self.sci(), (0, ''))
        self.assertEqual(grup_hafiza.imlec_oku(self.y, ARKADAS)['id'], '2')
        self.assertNotIn('hafiza_hata', json_oku(self.y.durum / 'cevapci-arka.json'))

    def test_hafiza_sayimi_on_dakikada_bir_sayfa(self):
        self.config_yaz(grup_hafiza=True)
        self.runner.return_value = zarf('{"ekle":[],"guncelle":[],"sil":[]}')
        self.ig.arkadas = [soru(1, 'merhaba', yas=120)]
        self.assertEqual(self.sci(), (0, ''))
        self.ig.arkadas[:0] = [item(i, tarih=SIMDI - timedelta(seconds=100 - i)) for i in range(45, 1, -1)]
        # 44 yeni: 2. sayfa gerekir ama 60'tan az
        for dakika, sayfa in ((1, 2), (5, 1), (12, 2)):
            self.simdi = SIMDI + timedelta(minutes=dakika)
            self.ig.cagrilar.clear()
            self.assertEqual(self.sci(), (0, ''))
            self.assertEqual(len([c for c in self.istekler() if c[0].startswith('direct_')]), sayfa, dakika)
        self.runner.assert_called_once()  # yalnız ilk turun özeti

    def test_web_bozuk_yanit_websiz_bir_kez_yeniden_denenir_ve_tur_loglanir(self):
        self.config_yaz(web_arama=True)
        self.baslat()
        self.runner.side_effect = [zarf('Tamam, maç 2-1 bitti.'), zarf('{"cevap_ver":true,"cevap":"2-1."}')]
        self.ig.arkadas.insert(0, soru(2, '@okuyucu maç kaç kaç?'))
        self.assertEqual(self.sci(), (0, ''))
        ilk, ikinci = (c.args[0] for c in self.runner.call_args_list)
        self.assertEqual(ilk[ilk.index('--tools') + 1], 'WebSearch')
        self.assertEqual(ikinci[ikinci.index('--tools') + 1], '')
        self.assertIn('--json-schema', ilk)
        self.assertEqual(self.ig.gonderimler[0][0], '2-1.')
        self.runner.side_effect = [zarf('düz metin'), subprocess.TimeoutExpired('c', 45)]
        self.ig.arkadas.insert(0, soru(3, '@okuyucu yine?', uid=5))
        kod, hata = self.sci()
        self.assertEqual(kod, 6)
        son = self.loglar()[-1]
        self.assertEqual((son['sebep'], son['hata']), ('model_hatasi', 'json,zaman_asimi'))
        self.assertNotIn('yine', self.y.cevapci_log.read_text())

    def test_structured_output_duz_metin_result_yerine_kullanilir(self):
        self.baslat()
        self.runner.return_value = yapili({'cevap_ver': True, 'cevap': 'Şemadan.'})
        self.ig.arkadas.insert(0, soru(2, '@okuyucu soru?'))
        self.assertEqual(self.sci(), (0, ''))
        self.assertEqual(self.ig.gonderimler[0][0], 'Şemadan.')
        cmd = self.runner.call_args.args[0]
        sema = json.loads(cmd[cmd.index('--json-schema') + 1])
        self.assertEqual(sorted(sema['properties']), ['cevap', 'cevap_ver', 'resim_ozetleri'])  # Ek 25: şema hep aynı
        self.assertFalse(sema['additionalProperties'])

    # --- Ek 8b ---
    def soru_metni(self):
        prompt = self.runner.call_args.kwargs['input']
        return json.loads(prompt.split('\n<grup_mesajlari>\n')[1].split('\n</grup_mesajlari>\n')[0])['soru']

    def test_yalniz_etiket_devam_mesajiyla_birlesir(self):
        self.baslat()
        self.ig.arkadas[:0] = [soru(23, 'başka kişi', yas=1, uid=9), soru(22, 'kaç kaç bitti?', yas=5),
                               soru(21, 'maç', yas=8), soru(20, '@okuyucu', yas=10)]
        self.assertEqual(self.sci(), (0, ''))
        self.runner.assert_called_once()
        self.assertEqual(self.soru_metni(), '@okuyucu\nmaç\nkaç kaç bitti?')
        sebepler = {s['mesaj_id']: s['sebep'] for s in self.loglar() if 'mesaj_id' in s}
        self.assertEqual([sebepler[k] for k in '20 21 22 23'.split()], ['gonderildi', 'birlesti', 'birlesti', 'etiket_yok'])
        self.assertIn('22', json_oku(self.y.cevapci_durum)['cevaplanan'])

    def test_devam_en_cok_uc(self):
        self.baslat()
        self.ig.arkadas[:0] = [soru(13, 'd5', yas=2), soru(12, 'd4', yas=3), soru(11, 'd3', yas=4),
                               soru(10, 'd2', yas=5), soru(9, 'd1', yas=6), soru(8, '@okuyucu soru', yas=7)]
        self.assertEqual(self.sci(), (0, ''))
        self.assertEqual(self.soru_metni(), '@okuyucu soru\nd1\nd2\nd3')

    def test_devam_araya_baska_gonderen_girince_eklenmez(self):
        self.baslat()
        self.ig.arkadas[:0] = [soru(23, 'devam', yas=2), soru(22, 'araya', yas=3, uid=9),
                               soru(21, '@okuyucu soru', yas=7), soru(20, '45 sn dışı', yas=60)]
        self.assertEqual(self.sci(), (0, ''))
        self.assertEqual(self.soru_metni(), '@okuyucu soru')

    def test_yalniz_etiket_genc_ise_bekler_sonra_cevaplanir(self):
        self.baslat()
        self.ig.arkadas.insert(0, soru(2, '@okuyucu', yas=5))
        self.assertEqual(self.sci('cevapla', '--hemen'), (HEMEN_BEKLE_KODU, ''))
        self.runner.assert_not_called()
        self.assertEqual(json_oku(self.y.cevapci_durum)['imlec']['id'], '1')
        self.simdi += timedelta(seconds=16)  # artık 21 sn
        self.assertEqual(self.sci('cevapla', '--hemen'), (0, ''))
        self.runner.assert_called_once()
        self.assertEqual(json_oku(self.y.cevapci_durum)['imlec']['id'], '2')
        # Alıntılı yalnız etiket beklemez (soru alıntıdadır).
        self.ig.arkadas.insert(0, soru(3, '@okuyucu', yas=1, uid=7, replied_to_message={'item_id': '1'}))
        self.assertEqual(self.sci('cevapla', '--hemen'), (0, ''))
        self.assertEqual(self.runner.call_count, 2)

    def test_ayni_kisiden_seri_etiket_tek_cevap_farkli_kisiler_ayri(self):
        self.baslat()
        self.ig.arkadas[:0] = [soru(5, '@okuyucu c?', yas=3, uid=8), soru(4, '@okuyucu b?', yas=5),
                               soru(3, 'arada', yas=10, uid=8), soru(2, '@okuyucu a?', yas=40)]
        self.assertEqual(self.sci(), (0, ''))
        self.assertEqual(self.runner.call_count, 2)
        self.assertEqual(len(self.ig.gonderimler), 2)
        sebepler = {s['mesaj_id']: s['sebep'] for s in self.loglar() if 'mesaj_id' in s}
        self.assertEqual((sebepler['2'], sebepler['4'], sebepler['5']), ('gonderildi', 'birlesti', 'gonderildi'))
        ilk = json.loads(self.runner.call_args_list[0].kwargs['input'].split('\n<grup_mesajlari>\n')[1]
                         .split('\n</grup_mesajlari>\n')[0])['soru']
        self.assertEqual(ilk, '@okuyucu a?\n@okuyucu b?')
        # 45 sn dışındaki ikinci etiket ayrı soru sayılır (kişi sınırı yine geçerli).
        self.ig.arkadas[:0] = [soru(7, '@okuyucu yeni', yas=-60)]
        self.simdi += timedelta(seconds=61)
        self.assertEqual(self.sci(), (0, ''))
        self.assertEqual(self.runner.call_count, 3)


class DinleyiciBekleTest(unittest.TestCase):
    def test_bekle_kodu_bes_saniye_sonra_ve_zil_gelirse_once(self):
        turlar = dinleyici._Turlar()
        baslangiclar = []
        kodlar = [HEMEN_BEKLE_KODU, 0, HEMEN_BEKLE_KODU, 0]

        def baslat():
            baslangiclar.append(t)
            return Mock(poll=Mock(return_value=kodlar.pop(0) if kodlar else 0))

        log = Mock()
        turlar.zil(0.0)
        for t in [x / 4 for x in range(0, 100)]:
            if t in (12.0, 16.0):
                turlar.zil(t)
            turlar.ilerlet(t, baslat, log)
        # 2,5 sn birleştirme; bekle kodu -> 5 sn sonra yeniden; beklerken zil gelirse 2,5 sn sonra.
        self.assertEqual(baslangiclar, [2.5, 7.75, 14.5, 18.5])
        self.assertEqual([c.kwargs['kod'] for c in log.call_args_list], [HEMEN_BEKLE_KODU, 0, HEMEN_BEKLE_KODU, 0])


if __name__ == '__main__':
    unittest.main()
