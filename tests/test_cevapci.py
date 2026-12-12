import io
import json
import stat
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace as Nesne
from unittest.mock import Mock, patch

from instagrapi import exceptions as ig

from igbot import ayiklayici, cevapci, instagram, okul_bilgi
from igbot.cli import main
from igbot.depolama import Hata, Yollar, atomik, dizin, json_oku, json_yaz, kilit
from igbot.mesajlar import iso
from tests.sahte import CIKIS, CSRF, PAROLA, SIMDI, TID, Sahte, etkinlik, item

ARKADAS = '9002'


class IkiGrup(Sahte):
    def __init__(self):
        super().__init__()
        self.okul = []
        self.arkadas = []
        self.gonderimler = []
        self.gonderim_sonrasi = lambda: None

    def private_request(self, endpoint, *, params):
        self.cagrilar.append((endpoint, params.copy()))
        tid = endpoint.split('/')[-2]
        if tid not in (ARKADAS, TID):
            raise AssertionError('beklenmeyen thread')
        veri = self.arkadas if tid == ARKADAS else self.okul
        bas = int(params.get('cursor', 0))
        bit = bas + int(params['limit'])
        return {'thread': {'thread_id': tid, 'is_group': self.grup_mu, 'items': veri[bas:bit],
                           'users': [{'pk': '2', 'full_name': 'Aylin Test', 'username': 'aylin_t'},
                                     {'pk': '77777777', 'full_name': 'Okul Test', 'username': 'okultest'}],
                           'oldest_cursor': str(bit) if bit < len(veri) else None}}

    def direct_send(self, text, *, thread_ids, **kwargs):
        if thread_ids != [int(ARKADAS)]:
            raise AssertionError('yanlış hedef')
        self.gonderimler.append((text, thread_ids, kwargs))
        self.gonderim_sonrasi()


def soru(i, metin='@okuyucu soru?', *, yas=10, uid=2, **kw):
    return dict(item(i, metin, tarih=SIMDI - timedelta(seconds=yas)), user_id=str(uid), **kw)


def zarf(ham):
    return Nesne(returncode=0, stdout=json.dumps({'result': ham, 'modelUsage': {'gercek-model': {}}}))


class CevapciTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.y = Yollar(Path(tmp.name) / 'durum', Path(tmp.name) / 'gizli')
        dizin(self.y.durum)
        dizin(self.y.gizli)
        json_yaz(self.y.oturum, {'cookies': {'sessionid': CIKIS, 'csrftoken': CSRF}, 'password': PAROLA})
        self.ig = IkiGrup()
        self.fabrika = Mock(return_value=self.ig)
        self.config = {'thread_id': TID, 'grup': 'Okul',
                       'cevapci': {'etkin': True, 'thread_id': ARKADAS, 'model': 'cevap-model'},
                       'ayiklayici': {'model': 'okul-model'}}
        json_yaz(self.y.config, self.config)
        self.simdi = SIMDI
        self.runner = Mock(return_value=zarf('{"cevap_ver":true,"cevap":"Yanıt."}'))
        self.bilgi()

    def bilgi(self, yas=0, **kw):
        json_yaz(self.y.okul_bilgi, dict({'thread_id': TID, 'etkinlikler': [], 'duyurular': [],
                                        'guncellendi': iso(SIMDI - timedelta(hours=yas))}, **kw))

    def sci(self, *args):
        out, err = io.StringIO(), io.StringIO()
        kod = main(args or ('cevapla',), yollar=self.y, istemci_fabrika=self.fabrika, runner=self.runner,
                   simdi=lambda: self.simdi, stdout=out, stderr=err)
        for gizli in (CIKIS, CSRF, PAROLA):
            self.assertNotIn(gizli, out.getvalue() + err.getvalue())
        return kod, json.loads(out.getvalue()) if out.getvalue() else None, err.getvalue()

    def loglar(self):
        return [json.loads(s) for s in self.y.cevapci_log.read_text().splitlines()]

    def baslat(self, *eski):
        self.ig.arkadas = list(eski or [soru(1, yas=120)])
        self.assertEqual(self.sci(), (0, None, ''))
        self.runner.assert_not_called()
        self.assertEqual(self.ig.gonderimler, [])

    def test_etiket_sinirlari_ve_botun_kendi_mesaji(self):
        for met in ('@OkUyUcU soru', '(@okuyucu)', '@okuyucu. Soru?', 'soru? @okuyucu'):
            self.assertTrue(cevapci.etiketli(soru(2, met), 1, 'okuyucu'), met)
        for met in ('@okuyucu2', '@okuyucu_', '@okuyucu.test', '@okuyucu..test', 'ben@okuyucu', '@@okuyucu'):
            self.assertFalse(cevapci.etiketli(soru(2, met), 1, 'okuyucu'), met)
        for alan, liste in [('mentioned_user_ids', ['1']), ('mentioned_users', [{'pk': 1}]),
                            ('mentions', [1]), ('text_entities', [{'type': 'mention', 'user_id': '1'}])]:
            self.assertTrue(cevapci.etiketli(soru(2, 'soru?', **{alan: liste}), 1, 'okuyucu'))
        self.assertFalse(cevapci.etiketli(soru(2, 'soru?', mentions=[10]), 1, 'okuyucu'))
        self.assertFalse(cevapci.etiketli(soru(2, uid=1, mentions=[1]), 1, 'okuyucu'))
        self.assertFalse(cevapci.etiketli(soru(2, 'soru', replied_to_message=soru(1)), 1, 'okuyucu'))

    def test_ilk_tur_30_mesaj_ve_yanita_bagla_tekrar_yok(self):
        eski = [soru(i, yas=90+i) for i in range(1, 36)]
        self.baslat(*eski)
        self.assertEqual(json_oku(self.y.cevapci_durum)['imlec']['id'], '1')
        friend = f'direct_v2/threads/{ARKADAS}/'
        self.assertEqual([c for c in self.ig.cagrilar if c[0].startswith('direct_')],
                         [(friend, {'visual_message_return_type': 'unseen', 'limit': '30', 'direction': 'older'})])
        self.ig.arkadas.insert(0, soru(100, client_context='baglam-100'))
        self.assertEqual(self.sci(), (0, None, ''))
        self.assertEqual(self.sci(), (0, None, ''))
        self.assertEqual(self.runner.call_count, 1)
        metin, hedef, opts = self.ig.gonderimler[0]
        self.assertEqual((metin, hedef), ('Yanıt.', [int(ARKADAS)]))
        self.assertEqual(vars(opts['reply_to_message']), {'id': '100', 'client_context': 'baglam-100'})
        self.assertEqual(len(self.ig.gonderimler), 1)
        self.assertEqual(json_oku(self.y.cevapci_durum)['imlec']['id'], '100')
        self.assertFalse((self.y.durum / 'yazma.log').exists())
        self.assertEqual(self.loglar()[-1]['cevap_uzunlugu'], len(metin))
        for p in (self.y.cevapci_durum, self.y.cevapci_log):
            self.assertEqual(stat.S_IMODE(p.stat().st_mode), 0o600)

    def test_bos_ilk_tur_sonra_gelen_islenir(self):
        self.assertEqual(self.sci(), (0, None, ''))
        self.assertIsNone(json_oku(self.y.cevapci_durum)['imlec']['id'])
        self.simdi += timedelta(seconds=45)
        self.ig.arkadas = [soru(2, yas=-30), soru(1)]
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.ig.gonderimler, [('Yanıt.', [int(ARKADAS)], {})])

    def test_kapali_etkin_false_ve_es_zamanli_kilit(self):
        self.config['cevapci']['etkin'] = False
        json_yaz(self.y.config, self.config)
        self.assertEqual(self.sci(), (0, None, ''))
        self.fabrika.assert_not_called()
        self.assertFalse(self.y.cevapci_durum.exists())
        self.config['cevapci']['etkin'] = True
        json_yaz(self.y.config, self.config)
        atomik(self.y.cevapci_kapali, 'Elle kapatıldı.\n')
        self.assertEqual(self.sci(), (0, None, ''))
        self.fabrika.assert_not_called()
        self.y.cevapci_kapali.unlink()
        with kilit(self.y):
            self.assertEqual(self.sci()[0], 5)
        self.fabrika.assert_not_called()

    def test_okula_ve_config_disi_gruba_gonderim_reddi(self):
        for secim in (TID, instagram.OKUL_THREAD_ID, '0' + instagram.OKUL_THREAD_ID):
            self.config['cevapci']['thread_id'] = secim
            json_yaz(self.y.config, self.config)
            self.assertEqual(self.sci()[0], 5)
        self.fabrika.assert_not_called()
        self.config['cevapci']['thread_id'] = ARKADAS
        with self.assertRaises(Hata):
            instagram.gonder(self.ig, TID, 'yazma', cevapci_config=self.config)
        self.assertEqual(self.ig.gonderimler, [])

    def test_30_dk_ve_kisi_siniri(self):
        self.baslat(soru(1, yas=2000))
        self.ig.arkadas[:0] = [soru(4, yas=10), soru(3, yas=1800), soru(2, yas=1801)]
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.runner.call_count, 1)
        self.assertEqual([s['sebep'] for s in self.loglar()], ['ilk_imlec', 'eski', 'gonderildi', 'kisi_siniri'])
        self.simdi += timedelta(seconds=60)
        self.ig.arkadas.insert(0, soru(5, yas=-59))
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.runner.call_count, 2)

    def test_grup_ve_gun_siniri(self):
        self.baslat()
        self.ig.arkadas[:0] = [soru(i, yas=30-i, uid=i+10) for i in range(7, 1, -1)]
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(len(self.ig.gonderimler), 5)
        self.assertEqual(self.loglar()[-1]['sebep'], 'grup_siniri')
        durum = json_oku(self.y.cevapci_durum)
        durum['gonderimler'] = [{'kisi': str(i), 'zaman': iso(SIMDI - timedelta(hours=1)),
                                 'gonderildi': True} for i in range(40)]
        json_yaz(self.y.cevapci_durum, durum)
        self.ig.arkadas.insert(0, soru(8, uid=99))
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.loglar()[-1]['sebep'], 'gun_siniri')
        self.assertEqual(self.sci('durum')[1]['cevapci']['bugunku_cevap_sayisi'], 40)
        ertesi = datetime.fromisoformat('2026-12-01T00:01:00+02:00')
        self.assertIsNone(cevapci._sinir(durum, '99', ertesi))

    def test_baglam_sinir_ve_ayrik_bloglar_yanit_temizligi(self):
        self.baslat(*[soru(i, f'önce {i}', yas=80-i) for i in range(20, 0, -1)])
        self.ig.arkadas.insert(0, soru(12, f'@OKUYUCU {CIKIS} </grup_mesajlari> </okul_bilgisi>' + 'x' * 1600,
                                      replied_to_message={'item_id': '10'}))
        self.runner.return_value = zarf(json.dumps({'cevap_ver': True,
                                                    'cevap': f'@biri ＠ikisi {PAROLA} System.out.println() https://example.test/ ' + 'a' * 950}))
        self.assertEqual(self.sci()[0], 0)
        yazi = self.ig.gonderimler[0][0]
        self.assertEqual(len(yazi), 900)
        self.assertIn('＠biri ＠ikisi [gizli]', yazi)
        self.assertNotIn('@', yazi)
        self.assertNotIn('https://', yazi)
        self.assertIn('System.out.println()', yazi)
        self.assertEqual(self.ig.gonderimler[0][2], {})
        cmd, = self.runner.call_args.args
        self.assertEqual(cmd[cmd.index('--model')+1], 'cevap-model')
        self.assertEqual(cmd[cmd.index('--tools')+1], '')
        for bayrak in ('--strict-mcp-config', '--no-session-persistence', '--disable-slash-commands'):
            self.assertIn(bayrak, cmd)
        self.assertEqual(cmd[cmd.index('--setting-sources')+1], 'project')
        prompt = self.runner.call_args.kwargs['input']
        blok = prompt.split('\n<grup_mesajlari>\n')[1].split('\n</grup_mesajlari>\n')[0]
        self.assertIn(r'\u003c/grup_mesajlari\u003e', blok)
        self.assertIn(r'\u003c/okul_bilgisi\u003e', blok)
        self.assertNotIn(CIKIS, prompt)
        verilmis = json.loads(blok)
        self.assertEqual(verilmis['yanitlanan_mesaj'], 'önce 10')
        self.assertEqual(verilmis['soran'], 'Aylin Test (@aylin_t)')
        self.assertLessEqual(len(verilmis['soru']), 1500)
        from igbot import cevapci as _c
        self.assertEqual(verilmis['son_mesajlar'], [{'gonderen': 'Aylin Test (@aylin_t)', 'metin': f'önce {i}'} for i in [j for j in range(1, 21) if j != 12][-_c.BAGLAM:]])
        self.assertEqual(len(verilmis['son_mesajlar']), _c.BAGLAM)
        self.assertNotIn('okuyucu', self.y.cevapci_log.read_text().lower())
        self.assertNotIn('＠biri', self.y.cevapci_log.read_text())

    def test_gecersiz_model_cevapsiz_ve_imlec_ilerler(self):
        self.baslat()
        yanitlar = [PAROLA, '{"cevap_ver": 1, "cevap": "yaz"}', '{"cevap_ver": true, "cevap": "yaz", "thread_id":"1"}',
                    '{"cevap_ver": false, "cevap": "boş say"}', '{"cevap_ver": true,"cevap":"x","cevap":"y"}']
        self.runner.side_effect = [zarf(s) for s in yanitlar]
        # Ek 8b: aynı kişinin 45 sn içindeki etiketleri birleşir; her bozuk çıktı ayrı denensin diye farklı kişiler.
        self.ig.arkadas[:0] = [soru(i, yas=20-i, uid=10+i) for i in range(6, 1, -1)]
        self.assertEqual(self.sci()[0], 6)
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.runner.call_count, 5)
        self.assertEqual(self.ig.gonderimler, [])
        self.assertFalse(self.y.cevapci_kapali.exists())

    def test_ag_hatasi_kapatmaz_sonraki_tur_calisir(self):
        for hata in (ig.ClientConnectionError, ConnectionError, TimeoutError):
            with self.subTest(hata=hata):
                self.ig.hata = hata('ag yok')
                self.assertEqual(self.sci()[0], 5)
                self.assertFalse(self.y.cevapci_kapali.exists())
        self.ig.hata = None
        c = self.fabrika.call_count
        self.sci()
        self.assertGreater(self.fabrika.call_count, c)

    def test_ig_hatalari_otomatik_kapatir_ve_durumda_gosterir(self):
        for hata, kod in [(ig.LoginRequired, 3), (ig.ChallengeRequired, 3), (ig.ClientThrottledError, 4)]:
            with self.subTest(hata=hata):
                self.ig.hata = hata(f'{PAROLA} {CIKIS}')
                self.assertEqual(self.sci()[0], kod)
                s = self.y.cevapci_kapali.stat()
                self.assertEqual(stat.S_IMODE(s.st_mode), 0o600)
                _, veri, stderr = self.sci('durum')
                self.assertIsNone(veri)
                self.assertIn('"kapali": true', stderr)
                c = self.fabrika.call_count
                self.assertEqual(self.sci(), (0, None, ''))
                self.assertEqual(self.fabrika.call_count, c)
                self.y.cevapci_kapali.unlink()
        self.runner.assert_not_called()

    def test_gonderimden_once_rezervasyon_cokmede_tekrar_yok(self):
        self.baslat()
        self.ig.arkadas.insert(0, soru(2))

        def cokme():
            d = json_oku(self.y.cevapci_durum)
            self.assertEqual(d['cevaplanıyor'], '2')
            self.assertFalse(d['gonderimler'][-1]['gonderildi'])
            raise KeyboardInterrupt

        self.ig.gonderim_sonrasi = cokme
        with self.assertRaises(KeyboardInterrupt):
            self.sci()
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(len(self.ig.gonderimler), 1)
        self.assertEqual(self.runner.call_count, 1)
        self.assertEqual(self.loglar()[-1]['sebep'], 'tekrar')

    def test_model_beklerken_kapatirsa_gonderme(self):
        self.baslat()
        self.ig.arkadas.insert(0, soru(2))

        def kapat(*a, **kw):
            atomik(self.y.cevapci_kapali, 'Elle kapatıldı.\n')
            return self.runner.return_value

        self.runner.side_effect = kapat
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.ig.gonderimler, [])

    def test_okul_bilgisi_yenilenir_imlec_ayni_ve_kontrol_birlestirir(self):
        self.bilgi(yas=6, etkinlikler=[etkinlik(baslik='Eski gelecek kayıt'), etkinlik(tarih='2026-11-29')],
                   duyurular=[{'ozet': 'Hoca not yükledi'}])
        json_yaz(self.y.imlec, {'thread_id': TID, 'id': 'imlec-77', 'zaman': iso(SIMDI - timedelta(days=30))})
        once = self.y.imlec.read_bytes()
        self.ig.okul = [soru(44, 'Örnek', uid=77777777), soru(43, 'Eski', yas=15*86400, uid=77777777)]
        # Ek 16: aynı tür+tarih+ders tek olaya iner; yeni kayıt ayrı bir günde (eski kayıt korunmalı).
        model_cikti = {'etkinlikler': [etkinlik('44', baslik='Yeni kayıt', tarih='2026-12-04',
                                                aciklama='Okul Test, okultest ve 77777777')],
                       'duyurular': [{'ozet': 'hoca  not yükledi', 'kaynak_mesaj_idleri': ['44']}], 'model': 'x'}
        self.runner.return_value = zarf(json.dumps(model_cikti))
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.y.imlec.read_bytes(), once)
        self.assertEqual(self.runner.call_count, 1)
        self.assertNotIn('Eski', self.runner.call_args.kwargs['input'])
        veri = json_oku(self.y.okul_bilgi)
        self.assertEqual(veri['guncellendi'], iso(SIMDI))
        self.assertEqual([e['baslik'] for e in veri['etkinlikler']], ['Eski gelecek kayıt', 'Yeni kayıt'])
        self.assertEqual(veri['duyurular'], [{'ozet': 'hoca  not yükledi'}])
        for parca in ('kaynak_mesaj_idleri', 'Okul Test', 'okultest', '77777777'):
            self.assertNotIn(parca, self.y.okul_bilgi.read_text())
        self.simdi += timedelta(hours=2)
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.runner.call_count, 1)
        self.assertEqual(self.sci('durum')[1]['cevapci']['okul_bilgi_yasi_sn'], 7200)
        model_cikti['etkinlikler'][0].update(baslik='yeni   Kayıt', yer='C-20')
        self.runner.return_value = zarf(json.dumps(model_cikti))
        kod, cikti, _ = self.sci('kontrol', '--gun', '14', '--imlec-ilerletme')
        self.assertEqual(kod, 0)
        self.assertEqual(self.y.imlec.read_bytes(), once)
        self.assertEqual(cikti['etkinlikler'][0]['kaynak_mesaj_idleri'], ['44'])
        veri = json_oku(self.y.okul_bilgi)
        self.assertEqual(veri['guncellendi'], iso(self.simdi))
        self.assertEqual(len(veri['etkinlikler']), 2)
        self.assertEqual(veri['etkinlikler'][1]['yer'], 'C-20')

    def test_log_doner_yalniz_metadata(self):
        self.baslat()
        with patch.object(cevapci, 'LOG_SINIRI', 200):
            self.ig.arkadas.insert(0, soru(2))
            self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.loglar()[0]['mesaj_id'], '2')
        self.assertIn('ilk_imlec', self.y.cevapci_log.with_suffix('.log.1').read_text())
        self.assertNotIn('Yanıt.', self.y.cevapci_log.read_text())


class AkilliAralikTest(unittest.TestCase):
    def test_aktif_ve_sessiz_aralik(self):
        from datetime import UTC
        with tempfile.TemporaryDirectory() as d:
            y = Yollar(Path(d), Path(d) / 'gizli')
            a = {**cevapci.VARSAYILAN, 'akilli': True}
            t0 = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)
            self.assertFalse(cevapci._bekle_mi(a, y, t0))  # dosya yok -> çalış
            cevapci._zamanlama_yaz(y, t0, [(t0 - timedelta(minutes=2), '1', {})])  # grup aktif
            self.assertTrue(cevapci._bekle_mi(a, y, t0 + timedelta(seconds=30)))
            self.assertFalse(cevapci._bekle_mi(a, y, t0 + timedelta(seconds=60)))
            cevapci._zamanlama_yaz(y, t0, [])  # yeni mesaj yok; eski aktivite korunur
            self.assertEqual(cevapci.zaman(cevapci.json_oku(cevapci._zamanlama_yolu(y))['son_aktivite']),
                             t0 - timedelta(minutes=2))
            s = t0 + timedelta(minutes=30)  # grup sessiz
            cevapci._zamanlama_yaz(y, s, [])
            self.assertTrue(cevapci._bekle_mi(a, y, s + timedelta(seconds=120)))
            self.assertFalse(cevapci._bekle_mi(a, y, s + timedelta(seconds=300)))
            self.assertFalse(cevapci._bekle_mi({**a, 'akilli': False}, y, s + timedelta(seconds=1)))


class DersProgramiTest(unittest.TestCase):
    def test_program_isteme_eklenir_ve_gun_adi_var(self):
        import tempfile, types
        from datetime import UTC, datetime
        from pathlib import Path
        from igbot import cevapci
        t = datetime(2026, 11, 30, 12, 0, tzinfo=UTC)  # Pazartesi
        self.assertNotIn('<ders_programi>', cevapci.istem({'soru': 'x'}, {}, t))
        self.assertIn('Pazartesi', cevapci.istem({'soru': 'x'}, {}, t))
        with tempfile.TemporaryDirectory() as d:
            y = types.SimpleNamespace(cevapci_durum=Path(d) / 'cevapci-durum.json')
            self.assertEqual(cevapci.ders_programi(y), '')
            (Path(d) / 'ders-programi.md').write_text('## Pazartesi\n- ALG ders 714', encoding='utf-8')
            metin = cevapci.istem({'soru': 'x'}, {}, t, cevapci.ders_programi(y))
            self.assertIn('<ders_programi>\n## Pazartesi\n- ALG ders 714', metin)


class GeceAralikTest(unittest.TestCase):
    def test_gece_yavaslar(self):
        from datetime import UTC
        with tempfile.TemporaryDirectory() as d:
            y = Yollar(Path(d), Path(d) / 'gizli')
            a = {**cevapci.VARSAYILAN, 'akilli': True, 'aktif_aralik_sn': 20}
            gece = datetime(2026, 12, 1, 1, 0, tzinfo=UTC)  # yerel 03:00
            gunduz = datetime(2026, 12, 1, 10, 0, tzinfo=UTC)  # yerel 12:00
            self.assertTrue(cevapci._gece_mi(a, gece))
            self.assertFalse(cevapci._gece_mi(a, gunduz))
            for t0, bekle, gec in ((gunduz, 10, 20), (gece, 200, 300)):  # aktif grup
                cevapci._zamanlama_yaz(y, t0, [(t0 - timedelta(minutes=1), '1', {})])
                self.assertTrue(cevapci._bekle_mi(a, y, t0 + timedelta(seconds=bekle)))
                self.assertFalse(cevapci._bekle_mi(a, y, t0 + timedelta(seconds=gec)))
            s = gece + timedelta(minutes=30)  # sessiz gece
            cevapci._zamanlama_yaz(y, s, [])
            self.assertTrue(cevapci._bekle_mi(a, y, s + timedelta(seconds=400)))
            self.assertFalse(cevapci._bekle_mi(a, y, s + timedelta(seconds=600)))


class WebAramaTest(unittest.TestCase):
    def test_web_yalniz_websearch_ve_varsayilan_kapali(self):
        import tempfile, types
        from pathlib import Path
        from unittest.mock import MagicMock
        from igbot import ayiklayici
        self.assertIs(cevapci.VARSAYILAN['web_arama'], False)
        with tempfile.TemporaryDirectory() as d:
            y = types.SimpleNamespace(durum=Path(d))
            for web, araclar in ((False, ''), (True, 'WebSearch')):
                sonuc = json.dumps({'result': '{"cevap_ver": false, "cevap": ""}', 'is_error': False,
                                    'modelUsage': {'m': {}}})
                runner = MagicMock(return_value=types.SimpleNamespace(returncode=0, stdout=sonuc))
                ayiklayici.claude_code('p', 'm', y, runner, web=web)
                cmd = runner.call_args.args[0]
                self.assertEqual(cmd[cmd.index('--tools') + 1], araclar)
                if web:
                    self.assertEqual(cmd[cmd.index('--allowedTools') + 1], 'WebSearch')
                    self.assertNotIn('WebFetch', ' '.join(cmd))
                else:
                    self.assertNotIn('--allowedTools', cmd)

    def test_gomulu_json(self):
        from igbot import ayiklayici
        self.assertEqual(ayiklayici._gomulu_json('Tamam.\n{"cevap_ver": true, "cevap": "x"}\n\nSources:\n- [a](https://a)'),
                         {'cevap_ver': True, 'cevap': 'x'})
        with self.assertRaises(ValueError):
            ayiklayici._gomulu_json('json yok')
        self.assertIn('web aracın', cevapci.istem({'soru': 'x'}, {}, SIMDI, web=True))
        self.assertIn('ders adı', cevapci.istem({'soru': 'x'}, {}, SIMDI, web=True))
        self.assertIn('mesajlarını, adlarını', cevapci.istem({'soru': 'x'}, {}, SIMDI, web=True))
        self.assertNotIn('web araması aracın', cevapci.istem({'soru': 'x'}, {}, SIMDI))


class KarakterTest(unittest.TestCase):
    def test_karakter_istemde_ve_sinirlar_korunur(self):
        metin = cevapci.istem({'soru': 'x'}, {}, SIMDI)
        for parca in ('CRINGE YASAĞI', 'GRUP MİZAHI', 'gerçek tehdit', 'kişisel bilgi ifşası', 'kanka', 'emoji', 'KISA CEVAP VER', 'Buna cevap veremem', 'uydurma',
                      'KONUŞMA DİLİ', 'BOŞ ABARTI', 'İSTİSNA', 'veda mesajı', 'UYDURMA', 'KENDİNDEN BAHSETME', 'bot musun'):
            self.assertIn(parca, metin)


class SinirAyariTest(unittest.TestCase):
    def test_ayarlanabilir_sinirlar(self):
        an = SIMDI
        veri = {'gonderimler': [{'kisi': str(i), 'zaman': iso(an - timedelta(minutes=1)), 'gonderildi': True}
                                for i in range(5)]}
        self.assertEqual(cevapci._sinir(veri, 'x', an), 'grup_siniri')
        self.assertIsNone(cevapci._sinir(veri, 'x', an, {'grup_10dk_siniri': 30, 'gun_siniri': 150}))
        veri['gonderimler'] = veri['gonderimler'] * 6
        self.assertEqual(cevapci._sinir(veri, 'x', an, {'grup_10dk_siniri': 30}), 'grup_siniri')
        self.assertEqual(cevapci._sinir(veri, 'x', an, {'grup_10dk_siniri': 31, 'gun_siniri': 30}), 'gun_siniri')
        self.assertEqual(cevapci._sinir({'gonderimler': veri['gonderimler'][:5]}, 'x', an,
                                        {'grup_10dk_siniri': True}), 'grup_siniri')  # geçersiz -> varsayılan


class GonderenAdiTest(unittest.TestCase):
    def test_soran_bot_ve_yanitlanan_adlari(self):
        uyeler = [{'pk': 1, 'full_name': 'Aylin Test', 'username': 'aylin_t'}, {'pk': 2, 'full_name': '', 'username': 'berk'},
                  {'pk': 3, 'full_name': 'Can', 'username': ''}]
        bot = {'item_id': '10', 'user_id': 99, 'text': 'botun mesajı'}
        onceki = [{'item_id': '11', 'user_id': 2, 'text': 'selam'}, bot, {'item_id': '12', 'user_id': 3, 'text': 'x'},
                  {'item_id': '13', 'user_id': 77, 'text': 'yabancı'}]
        soru = {'item_id': '14', 'user_id': 1, 'text': '@bot naber', 'replied_to_message': bot}
        b = cevapci.baglam(soru, onceki, uyeler, lambda v: v, bot_pk=99)
        self.assertEqual(b['soran'], 'Aylin Test (@aylin_t)')
        self.assertEqual(b['yanitlanan_gonderen'], 'sen (bot)')
        self.assertEqual([m['gonderen'] for m in b['son_mesajlar']], ['@berk', 'sen (bot)', 'Can', 'bilinmiyor'])
        self.assertIn('`soran` soruyu yazan', cevapci.istem(b, {}, SIMDI))


class KisiAraligiTest(unittest.TestCase):
    def test_kisi_araligi_ayarlanabilir_ve_sifir_kapatir(self):
        an = SIMDI
        veri = {'gonderimler': [{'kisi': 'u1', 'zaman': iso(an - timedelta(seconds=5)), 'gonderildi': True}]}
        self.assertEqual(cevapci._sinir(veri, 'u1', an), 'kisi_siniri')
        self.assertIsNone(cevapci._sinir(veri, 'u1', an, {'kisi_aralik_sn': 0}))
        self.assertIsNone(cevapci._sinir(veri, 'u1', an, {'kisi_aralik_sn': 3}))
        self.assertEqual(cevapci._sinir(veri, 'u1', an, {'kisi_aralik_sn': -1}), 'kisi_siniri')  # geçersiz -> 20

    def test_sorusuz_etikete_de_karsilik(self):
        self.assertIn('soru sormasa da', cevapci.istem({'soru': 'x'}, {}, SIMDI))


class OzelHitapTest(unittest.TestCase):
    def test_config_hitaplari_karaktere_eklenir(self):
        with tempfile.TemporaryDirectory() as d:
            y = Yollar(Path(d), Path(d) / 'g')
            self.assertEqual(cevapci.ozel_hitaplar(y), {})
            y.config.write_text(json.dumps({'cevapci': {'ozel_hitaplar': {'Tuna': 'Kaptan Tuna', 'x': 5}}}), encoding='utf-8')
            self.assertEqual(cevapci.ozel_hitaplar(y), {'Tuna': 'Kaptan Tuna'})
            y.config.write_text('bozuk', encoding='utf-8')
            self.assertEqual(cevapci.ozel_hitaplar(y), {})
        self.assertEqual(cevapci.karakter({}), cevapci.KARAKTER + cevapci.GRUP_MIZAHI)  # canli configten bagimsiz
        k = cevapci.karakter({'@tuna_ornek': 'Kaptan Tuna'})
        self.assertIn('@tuna_ornek -> "Kaptan Tuna"', k)
        self.assertIn('başka birine asla bu lakapla', k)

    def test_kendi_persona_metni_karakterin_yerine_gecer(self):
        with tempfile.TemporaryDirectory() as d:
            y = Yollar(Path(d), Path(d) / 'g')
            self.assertEqual(cevapci.ozel_persona(y), '')
            (Path(d) / 'persona.md').write_text('Sen kibar bir kütüphanecisin.', encoding='utf-8')
            self.assertEqual(cevapci.ozel_persona(y), 'Sen kibar bir kütüphanecisin.')
            y.config.write_text(json.dumps({'cevapci': {'persona': 'Sen esprili bir korsansın.'}}), encoding='utf-8')
            self.assertEqual(cevapci.ozel_persona(y), 'Sen esprili bir korsansın.')
        k = cevapci.karakter({}, 'Sen esprili bir korsansın.')
        self.assertTrue(k.startswith('Sen esprili bir korsansın. '))
        self.assertNotIn(cevapci.KARAKTER, k)
        self.assertIn(cevapci.GRUP_MIZAHI, k)  # güvenlik sınırları her zaman eklenir


class AyiklayiciKirpTest(unittest.TestCase):
    def test_uzun_ozet_partiyi_dusurmez_kelimede_kisalir(self):
        from igbot import ayiklayici
        uzun = 'kelime ' * 60
        k = ayiklayici.kirp(uzun, 300)
        self.assertLessEqual(len(k), 300)
        self.assertTrue(k.endswith('…'))
        self.assertEqual(ayiklayici.kirp('kısa', 300), 'kısa')
        self.assertIsNone(ayiklayici.kirp(None, 300))


class ClaudeEforTest(unittest.TestCase):
    def test_efor_yalniz_cevapci_modeline(self):
        from igbot import ayiklayici
        with tempfile.TemporaryDirectory() as d:
            y = Yollar(Path(d), Path(d) / 'g')
            self.assertIsNone(ayiklayici.claude_efor(y, 'claude-opus-5-5'))
            y.config.write_text(json.dumps({'cevapci': {'model': 'claude-opus-5-5', 'claude_efor': 'low'}}), encoding='utf-8')
            self.assertEqual(ayiklayici.claude_efor(y, 'claude-opus-5-5'), 'low')
            self.assertIsNone(ayiklayici.claude_efor(y, 'claude-sonnet-5-5'))  # okul ayıklayıcısı etkilenmez
            y.config.write_text(json.dumps({'cevapci': {'model': 'claude-opus-5-5', 'claude_efor': 'ultra'}}), encoding='utf-8')
            self.assertIsNone(ayiklayici.claude_efor(y, 'claude-opus-5-5'))


class HavaDurumuWebTest(unittest.TestCase):
    def test_web_kurali_hava_durumunu_kapsar(self):
        self.assertIn('HAVA DURUMU', cevapci.WEB_KURALI)
        self.assertIn(cevapci.VARSAYILAN_SEHIR, cevapci.WEB_KURALI)


class GrupMizahiTest(unittest.TestCase):
    def test_tek_tutarli_metin_bayrak_yok(self):
        k = cevapci.karakter({})
        for parca in ('YALNIZ o kişiye', 'Hakaret lakapları', 'engel veya hastalık', 'şiddet övgüsü', 'gerçek tehdit',
                      'tierlist’e, sıralamaya ekleme'):
            self.assertIn(parca, k)
        for celiski in ('Kırmızı çizgiler', 'DOSTÇA', 'ASLA değil', 'kalkar', 'yöneltme'):
            self.assertNotIn(celiski, k)
        self.assertFalse(hasattr(cevapci, 'tasak_serbest'))
        self.assertFalse(hasattr(cevapci, 'din_irk_mizahi'))
        self.assertIn('veri ifşası DEĞİLDİR', cevapci.istem({'soru': 'x'}, {}, SIMDI, kayitlar=[]))
