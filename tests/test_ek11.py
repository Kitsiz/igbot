"""Ek 11: günlük sohbete katılma (yanıta cevap, sohbet açıcı, ayak uydurma). Varsayılan hepsi kapalı."""
import io
import json
from contextlib import redirect_stderr
import stat
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import Mock, patch

from igbot import cevapci, instagram, sohbet
from igbot.cli import main
from igbot.depolama import Yollar, atomik, dizin, json_oku, json_yaz, kilit
from igbot.mesajlar import iso
from tests.sahte import CIKIS, SIMDI, TID
from tests.test_cevapci import ARKADAS, IkiGrup, soru, zarf

BOT = 1  # Sahte.account_info: pk=1, username=okuyucu
ACICI_METNI = 'Bu akşam maç var mı lan, yoksa yine ders mi çalışıyoruz?'
KATIL_METNI = 'İkiniz de yanılıyorsunuz, sınav perşembe.'


def bot_mesaji(i, metin='Botun eski cevabı', *, yas=10, **kw):
    return soru(i, metin, yas=yas, uid=BOT, **kw)


def ayir(cmd, input, **_):
    if 'sohbeti açacak' in input:
        return 'acici'
    if 'sohbete katılıp katılmayacağına' in input:
        return 'katil'
    return 'cevap'


class Temel(unittest.TestCase):
    SOHBET = None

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
        json_yaz(self.y.okul_bilgi, {'thread_id': TID, 'etkinlikler': [], 'duyurular': [], 'guncellendi': iso(SIMDI)})
        self.simdi = SIMDI  # 17:00 yerel
        self.cevaplar = {'acici': json.dumps({'gonder': True, 'mesaj': ACICI_METNI}),
                         'katil': json.dumps({'katil': True, 'mesaj': KATIL_METNI}),
                         'cevap': '{"cevap_ver":true,"cevap":"Yanıt."}'}
        self.model_sirasinda = lambda tur: None
        self.runner = Mock(side_effect=self._runner)
        p = patch.object(sohbet, '_plan_dk', return_value=0)  # açıcı saati penceresinin başı
        p.start()
        self.addCleanup(p.stop)

    def _runner(self, cmd, input, **kw):
        tur = ayir(cmd, input)
        self.model_sirasinda(tur)
        return zarf(self.cevaplar[tur])

    def simdiki(self, i, metin='x', *, yas=0, uid=2, **kw):
        """Şu anki saate (self.simdi) göre yaşlı mesaj."""
        return soru(i, metin, yas=yas - int((self.simdi - SIMDI).total_seconds()), uid=uid, **kw)

    def sohbet_ac(self, **kw):
        self.config['cevapci']['sohbet'] = kw
        json_yaz(self.y.config, self.config)

    def sci(self, *args):
        out, err = io.StringIO(), io.StringIO()
        kod = main(args or ('cevapla',), yollar=self.y, istemci_fabrika=self.fabrika, runner=self.runner,
                   simdi=lambda: self.simdi, stdout=out, stderr=err)
        return kod, out.getvalue(), err.getvalue()

    def loglar(self):
        return [json.loads(s) for s in self.y.cevapci_log.read_text().splitlines()]

    def sohbet_loglari(self):
        return [s['sohbet'] for s in self.loglar() if 'sohbet' in s]

    def baslat(self, *eski):
        self.ig.arkadas = list(eski or [soru(1, 'merhaba', yas=7 * 3600)])
        self.assertEqual(self.sci()[0], 0)
        self.runner.reset_mock()

    def turler(self):
        return [ayir(c.args[0], c.kwargs['input']) for c in self.runner.call_args_list]

    def sohbet_durumu(self):
        return json_oku(self.y.durum / 'cevapci-sohbet.json')


class VarsayilanKapaliTest(Temel):
    def senaryo(self, sohbet_blogu):
        """Yanıt-bota, etiketli soru, sessiz grup ve aktif sohbetin hepsi; çıktılar karşılaştırılır."""
        self.setUp()
        if sohbet_blogu is not None:
            self.config['cevapci']['sohbet'] = sohbet_blogu
            json_yaz(self.y.config, self.config)
        self.baslat(bot_mesaji(2, yas=8 * 3600), soru(1, 'eski', yas=9 * 3600))
        sessiz = self.sci()
        self.ig.arkadas[:0] = [soru(10 + i, f'sohbet {i}', yas=300 - i * 30, uid=20 + i % 2) for i in range(6, 0, -1)]
        self.ig.arkadas.insert(0, soru(30, 'neden öyle dedin?', yas=20,
                                       replied_to_message={'item_id': '2', 'user_id': str(BOT), 'text': 'Botun eski cevabı'}))
        self.ig.arkadas.insert(0, soru(31, '@okuyucu yarın ders var mı?', yas=5, uid=5))
        self.simdi += timedelta(minutes=11)
        aktif = self.sci()
        hemen = self.sci('cevapla', '--hemen')
        log = [{k: v for k, v in s.items()} for s in self.loglar()]
        out = self.sci('durum')[1]
        return (sessiz, aktif, hemen, [c.kwargs['input'] for c in self.runner.call_args_list],
                list(self.ig.gonderimler), [c for c in self.ig.cagrilar if c[0] != 'ayar'], log,
                json_oku(self.y.cevapci_durum), json.loads(out), sorted(p.name for p in self.y.durum.iterdir()))

    def test_blok_yok_ve_hepsi_false_birebir_ayni(self):
        yok = self.senaryo(None)
        hepsi_false = self.senaryo({'acici': False, 'katil': False, 'yanita_cevap': False})
        bozuk = self.senaryo('acik')  # sözlük değil → kapalı
        self.assertEqual(yok[:8], hepsi_false[:8])
        self.assertEqual(yok[:8], bozuk[:8])
        promptlar, gonderimler, log, durum, cikti, dosyalar = yok[3], yok[4], yok[6], yok[7], yok[8], yok[9]
        self.assertEqual(len(promptlar), 1)  # yalnız etiketli soru
        self.assertNotIn('bota_yanit', promptlar[0])
        self.assertNotIn(cevapci.BOTA_YANIT_KURALI.strip(), promptlar[0])
        self.assertEqual(gonderimler, [('Yanıt.', [int(ARKADAS)], {})])
        self.assertIn('etiket_yok', [s.get('sebep') for s in log if s.get('mesaj_id') == '30'])
        self.assertFalse(any('sohbet' in s or 'tetik' in s for s in log))
        self.assertNotIn('tetik', json.dumps(durum))
        self.assertNotIn('sohbet', cikti['cevapci'])
        self.assertNotIn('cevapci-sohbet.json', dosyalar)
        self.assertIn('sohbet', hepsi_false[8]['cevapci'])  # blok varsa durumda sayaçlar görünür

    def test_istem_bota_yanit_yokken_ayni(self):
        b = {'soru': 's', 'yanitlanan_mesaj': '', 'son_mesajlar': []}
        self.assertEqual(cevapci.istem(b, {}, SIMDI), cevapci.istem(dict(b), {}, SIMDI))
        self.assertNotIn(cevapci.BOTA_YANIT_KURALI.strip(), cevapci.istem(b, {}, SIMDI))
        self.assertIn(cevapci.BOTA_YANIT_KURALI.strip(), cevapci.istem(dict(b, bota_yanit=True), {}, SIMDI))
        # Kural yalnız kodun koyduğu `True` ile; metin değeri tetiklemez.
        self.assertNotIn(cevapci.BOTA_YANIT_KURALI.strip(), cevapci.istem(dict(b, bota_yanit='True'), {}, SIMDI))

    def test_ayar_dogrulama(self):
        self.assertEqual(sohbet.ayar({}), sohbet.VARSAYILAN)
        self.assertEqual(sohbet.ayar({'sohbet': 'x'}), sohbet.VARSAYILAN)
        a = sohbet.ayar({'sohbet': {'acici': 1, 'katil': 'true', 'yanita_cevap': True, 'katil_gunluk': 0,
                                    'acici_saat': [22, 12], 'katil_aralik_dk': True, 'acici_gunluk': 2}})
        self.assertEqual((a['acici'], a['katil'], a['yanita_cevap']), (False, False, True))
        self.assertEqual((a['katil_gunluk'], a['acici_saat'], a['katil_aralik_dk'], a['acici_gunluk']), (3, [12, 22], 45, 2))


class YanitaCevapTest(Temel):
    def setUp(self):
        super().setUp()
        self.baslat(bot_mesaji(2, yas=600), soru(1, 'eski', yas=900))
        self.sohbet_ac(yanita_cevap=True)

    def test_botun_mesajina_yanit_etiket_gibi(self):
        self.ig.arkadas.insert(0, soru(5, 'neden öyle dedin?', client_context='bg-5',
                                       replied_to_message={'item_id': '2', 'user_id': BOT, 'text': 'Botun eski cevabı'}))
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.turler(), ['cevap'])
        prompt = self.runner.call_args.kwargs['input']
        self.assertIn(cevapci.BOTA_YANIT_KURALI.strip(), prompt)
        self.assertIn('"bota_yanit": true', prompt)
        self.assertIn('Botun eski cevabı', prompt)  # yanıtlanan mesaj bağlamda
        metin, hedef, opts = self.ig.gonderimler[0]
        self.assertEqual((metin, hedef, opts['reply_to_message'].id), ('Yanıt.', [int(ARKADAS)], '5'))
        son = self.loglar()[-1]
        self.assertEqual((son['sebep'], son['tetik']), ('gonderildi', 'yanit'))
        self.assertEqual(json_oku(self.y.cevapci_durum)['gonderimler'][-1]['tetik'], 'yanit')
        self.assertEqual(json.loads(self.sci('durum')[1])['cevapci']['sohbet']['bugun_yanita_cevap'], 1)

    def test_yalniz_botun_mesajina_yanit(self):
        self.ig.arkadas[:0] = [
            soru(7, 'başkasına yanıt', uid=3, replied_to_message={'item_id': '1', 'user_id': '2'}),
            soru(6, 'kendi mesajına', uid=4, replied_to_message={'item_id': '6', 'user_id': '4'}),
            bot_mesaji(5, 'bot kendine', replied_to_message={'item_id': '2', 'user_id': BOT}),
            soru(4, 'başka thread', uid=5, replied_to_message={'item_id': '2', 'user_id': BOT, 'thread_id': TID}),
        ]
        self.assertEqual(self.sci()[0], 0)
        self.runner.assert_not_called()
        self.assertEqual(self.ig.gonderimler, [])
        self.assertEqual([s['sebep'] for s in self.loglar()[-3:]], ['etiket_yok'] * 3)

    def test_user_id_yoksa_sayfadaki_mesajdan_bulunur(self):
        self.assertTrue(cevapci.bota_yanit(soru(5, replied_to_message={'item_id': '2'}), BOT, ARKADAS, [bot_mesaji(2)]))
        self.assertFalse(cevapci.bota_yanit(soru(5, replied_to_message={'item_id': '1'}), BOT, ARKADAS, [soru(1)]))
        self.assertTrue(cevapci.bota_yanit(soru(5, replied_to_message={'user': {'pk': 1}}), BOT))
        self.assertFalse(cevapci.bota_yanit(soru(5, replied_to_message={'user_id': True}), BOT))
        self.assertFalse(cevapci.bota_yanit(soru(5), BOT))
        self.ig.arkadas.insert(0, soru(5, 'hmm?', replied_to_message={'item_id': '2'}))
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(len(self.ig.gonderimler), 1)

    def test_ek8b_devam_mesaji_birlesir_ve_sinirlar_aynen(self):
        self.ig.arkadas[:0] = [soru(6, 'ikinci satır', yas=5), soru(5, 'ne demek bu', yas=10,
                                                                     replied_to_message={'item_id': '2', 'user_id': BOT})]
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.runner.call_count, 1)
        self.assertIn('ne demek bu\\nikinci satır', self.runner.call_args.kwargs['input'])
        self.assertEqual([s['sebep'] for s in self.loglar()[-2:]], ['gonderildi', 'birlesti'])
        # Kişi aralığı (20 sn) yanıt tetikleyicisinde de geçerli.
        self.ig.arkadas.insert(0, soru(8, 'bir daha', yas=3, replied_to_message={'item_id': '2', 'user_id': BOT}))
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.loglar()[-1]['sebep'], 'kisi_siniri')


class AciciTest(Temel):
    def setUp(self):
        super().setUp()
        self.baslat(soru(1, 'son laf', yas=7 * 3600))
        self.sohbet_ac(acici=True)

    def test_sessiz_grupta_bir_kez_acar_icerik_loglanmaz(self):
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.turler(), ['acici'])
        self.assertEqual(self.ig.gonderimler, [(ACICI_METNI, [int(ARKADAS)], {})])
        cmd = self.runner.call_args.args[0]
        self.assertEqual(cmd[cmd.index('--tools') + 1], '')  # web_arama kapalı → web yok
        self.assertIn(('direct_v2/threads/9002/', {'visual_message_return_type': 'unseen', 'direction': 'older',
                                                    'limit': '10'}), self.ig.cagrilar)  # gönderim öncesi taze sayfa
        self.assertEqual(self.sohbet_loglari(), [{'tur': 'acici', 'karar': 'gonder', 'sebep': 'gonderildi',
                                                  'uzunluk': len(ACICI_METNI)}])
        self.assertNotIn('maç', self.y.cevapci_log.read_text())
        self.assertNotIn('son laf', self.y.cevapci_log.read_text())
        yol = self.y.durum / 'cevapci-sohbet.json'
        self.assertEqual(stat.S_IMODE(yol.stat().st_mode), 0o600)
        self.assertNotIn('son laf', yol.read_text())
        # Aynı gün ikinci kez yok (grup hâlâ sessiz olsa bile; günlük 1).
        self.ig.arkadas = [soru(1, 'son laf', yas=8 * 3600)]
        self.simdi += timedelta(hours=1)
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.runner.call_count, 1)
        durum = json.loads(self.sci('durum')[1])['cevapci']['sohbet']
        self.assertEqual((durum['acici'], durum['bugun_acici'], durum['bugun_katil']), (True, 1, 0))

    def test_son_mesaj_bot_ise_acmaz_ve_onceki_aciciler_istemde(self):
        self.assertEqual(self.sci()[0], 0)
        self.ig.arkadas.insert(0, bot_mesaji(2, ACICI_METNI, yas=-1))
        self.simdi += timedelta(days=1)
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.runner.call_count, 1)  # cevapsız açıcının üstüne konuşmaz
        self.ig.arkadas.insert(0, soru(3, 'cevap', yas=7 * 3600 - 86400))  # biri yazdı, sonra yine sessizlik
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.runner.call_count, 2)
        self.assertIn(ACICI_METNI[:60], self.runner.call_args.kwargs['input'].split('<onceki_acicilar>')[1])

    def test_saat_gece_ve_aktif_grupta_yok(self):
        for an, yas in ((datetime.fromisoformat('2026-11-30T10:30:00+02:00'), 7 * 3600),  # acici_saat öncesi
                        (datetime.fromisoformat('2026-11-30T22:10:00+02:00'), 7 * 3600),  # pencere sonrası
                        (SIMDI, 3600)):  # sessizlik < 6 saat
            self.simdi = an
            self.ig.arkadas = [soru(1, 'son laf', yas=yas + int((SIMDI - an).total_seconds()))]
            self.assertEqual(self.sci()[0], 0)
        self.sohbet_ac(acici=True, acici_saat=[0, 24])
        self.simdi = datetime.fromisoformat('2026-11-30T03:00:00+02:00')  # gece (2-8)
        self.ig.arkadas = [soru(1, 'son laf', yas=7 * 3600 + int((SIMDI - self.simdi).total_seconds()))]
        self.assertEqual(self.sci()[0], 0)
        self.runner.assert_not_called()
        self.assertEqual(self.ig.gonderimler, [])

    def test_model_false_gondermez_ve_90_dk_bekler(self):
        self.cevaplar['acici'] = '{"gonder": false, "mesaj": ""}'
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual((self.runner.call_count, self.ig.gonderimler), (1, []))
        self.assertEqual(self.sohbet_loglari()[-1], {'tur': 'acici', 'karar': 'atla', 'sebep': 'model_sessiz', 'uzunluk': 0})
        self.simdi += timedelta(minutes=60)
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.runner.call_count, 1)
        self.simdi += timedelta(minutes=31)
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.runner.call_count, 2)

    def test_bozuk_cikti_gondermez_ve_30_dk_geri_cekilir(self):
        for bozuk in ('düz metin', '{"gonder": "evet", "mesaj": "x"}', '{"gonder": true}',
                      '{"gonder": true, "mesaj": "x", "ek": 1}'):
            self.cevaplar['acici'] = bozuk
            self.assertEqual(self.sci()[0], 0)
            self.assertEqual(self.ig.gonderimler, [])
            self.assertIn('hata', self.sohbet_loglari()[-1])
            self.assertNotIn('mesaj', json.dumps(self.sohbet_loglari()[-1]))
            n = self.runner.call_count
            self.simdi += timedelta(minutes=20)
            self.assertEqual(self.sci()[0], 0)
            self.assertEqual(self.runner.call_count, n)  # geri çekilme
            self.simdi += timedelta(minutes=11)
        self.assertIn('sohbet_hata', json_oku(self.y.durum / 'cevapci-arka.json'))

    def test_hemen_turunda_calismaz(self):
        for _ in range(3):
            self.assertEqual(self.sci('cevapla', '--hemen')[0], 0)
        self.runner.assert_not_called()
        self.assertEqual(self.ig.gonderimler, [])

    def test_mention_link_kirpma(self):
        self.cevaplar['acici'] = json.dumps({'gonder': True, 'mesaj': '@ada bak https://x.test/a ' + 'uzun laf. ' * 50})
        self.assertEqual(self.sci()[0], 0)
        metin = self.ig.gonderimler[0][0]
        self.assertLessEqual(len(metin), sohbet.MESAJ_SINIRI)
        self.assertNotIn('@', metin)
        self.assertNotIn('x.test', metin)
        self.assertTrue(metin.startswith('＠ada bak'))

    def test_model_calisirken_biri_yazarsa_bayat(self):
        self.model_sirasinda = lambda tur: self.ig.arkadas.insert(0, soru(9, 'selam', yas=0))
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.ig.gonderimler, [])
        self.assertEqual(self.sohbet_loglari()[-1]['sebep'], 'bayat')

    def test_web_yalniz_web_arama_acikken_aciciya(self):
        self.config['cevapci']['web_arama'] = True
        json_yaz(self.y.config, self.config)
        self.assertEqual(self.sci()[0], 0)
        cmd = self.runner.call_args.args[0]
        self.assertEqual((cmd[cmd.index('--tools') + 1], cmd[cmd.index('--allowedTools') + 1]), ('WebSearch', 'WebSearch'))


class KatilTest(Temel):
    def setUp(self):
        super().setUp()
        self.baslat(soru(1, 'eski', yas=3600))
        self.sohbet_ac(katil=True)
        self.assertEqual(self.sci()[0], 0)  # ilk tur: katılım imleci kurulur, model yok
        self.runner.assert_not_called()
        self.assertEqual(self.sohbet_durumu()['katil']['imlec']['id'], '1')
        self.simdi += timedelta(minutes=11)
        self.n = 100

    def konus(self, adet=6, *, son_yas=30):
        for i in range(adet):
            self.n += 1
            kayma = int((self.simdi - SIMDI).total_seconds())
            self.ig.arkadas.insert(0, soru(self.n, f'muhabbet {self.n}', yas=son_yas + (adet - i) * 20 - kayma,
                                           uid=20 + i % 2))

    def test_aktif_sohbette_katilir_web_yok(self):
        self.config['cevapci']['web_arama'] = True
        json_yaz(self.y.config, self.config)
        self.konus()
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.turler(), ['katil'])
        cmd = self.runner.call_args.args[0]
        self.assertEqual(cmd[cmd.index('--tools') + 1], '')
        self.assertNotIn('--allowedTools', cmd)
        self.assertEqual(self.ig.gonderimler, [(KATIL_METNI, [int(ARKADAS)], {})])
        self.assertIn('muhabbet 106', self.runner.call_args.kwargs['input'])
        self.assertEqual(self.sohbet_loglari(), [{'tur': 'katil', 'karar': 'gonder', 'sebep': 'gonderildi',
                                                  'uzunluk': len(KATIL_METNI)}])
        self.assertNotIn('muhabbet', self.y.cevapci_log.read_text() + (self.y.durum / 'cevapci-sohbet.json').read_text())

    def test_az_mesaj_kontrol_araligi_ve_son_bot(self):
        self.konus(4)
        self.assertEqual(self.sci()[0], 0)  # 4 < katil_min_yeni
        self.konus(2)
        self.ig.arkadas.insert(0, self.simdiki(150, yas=1, uid=BOT))
        self.assertEqual(self.sci()[0], 0)  # son mesaj bot
        self.runner.assert_not_called()
        self.ig.arkadas.pop(0)
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.runner.call_count, 1)
        self.konus(6)
        self.simdi += timedelta(minutes=5)
        self.assertEqual(self.sci()[0], 0)  # 10 dk kontrol aralığı + 45 dk katılım aralığı
        self.assertEqual(self.runner.call_count, 1)

    def test_model_false_gondermez_imlec_ilerler(self):
        self.cevaplar['katil'] = '{"katil": false, "mesaj": "yine de bir şey"}'
        self.konus()
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual((self.runner.call_count, self.ig.gonderimler), (1, []))
        self.assertEqual(self.sohbet_durumu()['katil']['imlec']['id'], str(self.n))
        self.simdi += timedelta(minutes=11)
        self.assertEqual(self.sci()[0], 0)  # aynı mesajlar ikinci kez sorulmaz
        self.assertEqual(self.runner.call_count, 1)

    def test_bozuk_cikti_gondermez(self):
        self.cevaplar['katil'] = '{"katil": true, "mesaj": 5}'
        self.konus()
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.ig.gonderimler, [])
        self.assertEqual(self.sohbet_loglari()[-1], {'tur': 'katil', 'hata': 'bicim'})

    def test_gunluk_ve_aralik_siniri(self):
        for tur in range(5):
            self.konus()
            self.assertEqual(self.sci()[0], 0)
            self.simdi += timedelta(minutes=50)
        self.assertEqual(len(self.ig.gonderimler), 3)  # katil_gunluk 3
        self.assertEqual(self.runner.call_count, 3)
        self.sohbet_ac(katil=True, katil_aralik_dk=240, katil_gunluk=10)
        self.konus()
        self.simdi += timedelta(minutes=11)
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.runner.call_count, 3)  # son katılımdan 240 dk geçmedi

    def test_gece_yok(self):
        self.simdi = datetime.fromisoformat('2026-12-01T03:00:00+02:00')
        self.konus()
        self.assertEqual(self.sci()[0], 0)
        self.runner.assert_not_called()

    def test_etiket_cevabindan_sonra_10_dk_yok(self):
        self.konus(5)
        self.n += 1
        self.ig.arkadas.insert(0, soru(self.n, '@okuyucu kim haklı?', yas=5, uid=9))
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.turler(), ['cevap'])
        self.assertEqual(len(self.ig.gonderimler), 1)

    def test_hemen_turunda_calismaz(self):
        self.konus()
        self.assertEqual(self.sci('cevapla', '--hemen')[0], 0)
        self.runner.assert_not_called()

    def test_konu_kayarsa_gondermez(self):
        self.konus()
        self.model_sirasinda = lambda tur: [self.ig.arkadas.insert(0, self.simdiki(200 + j, 'yeni', uid=3))
                                            for j in range(3)]
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.ig.gonderimler, [])
        self.assertEqual(self.sohbet_loglari()[-1]['sebep'], 'bayat')


class GuvenlikTest(Temel):
    def test_okul_grubuna_asla(self):
        self.sohbet_ac(acici=True, katil=True, yanita_cevap=True)
        for secim in (TID, instagram.OKUL_THREAD_ID):
            self.config['cevapci']['thread_id'] = secim
            json_yaz(self.y.config, self.config)
            self.assertEqual(self.sci()[0], 5)
        self.fabrika.assert_not_called()
        self.runner.assert_not_called()

    def test_dm_veya_kapatma_gonderimi_engeller(self):
        self.baslat(soru(1, 'son laf', yas=7 * 3600))
        self.sohbet_ac(acici=True)
        self.model_sirasinda = lambda tur: setattr(self.ig, 'grup_mu', False)  # taze sayfa grup değil
        self.assertNotEqual(self.sci()[0], 0)
        self.assertEqual(self.ig.gonderimler, [])
        self.y.cevapci_kapali.unlink(missing_ok=True)
        self.ig.grup_mu = True
        json_yaz(self.y.durum / 'cevapci-arka.json', {})
        json_yaz(self.y.durum / 'cevapci-sohbet.json', {})
        # Model çalışırken kapatılırsa (botu sustur) gönderilmez.
        self.model_sirasinda = lambda tur: atomik(self.y.cevapci_kapali, 'Elle kapatıldı.\n')
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.ig.gonderimler, [])
        # Model çalışırken sohbet kapatılırsa da gönderilmez.
        self.y.cevapci_kapali.unlink()
        json_yaz(self.y.durum / 'cevapci-sohbet.json', {})

        def kapat(_):
            self.config['cevapci']['sohbet'] = {'acici': False}
            json_yaz(self.y.config, self.config)
        self.model_sirasinda = kapat
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(self.ig.gonderimler, [])
        self.assertEqual(self.sohbet_loglari()[-1]['sebep'], 'kapali')

    def test_gonderim_kilit_altinda_ve_rezervasyon(self):
        self.baslat(soru(1, 'son laf', yas=7 * 3600))
        self.sohbet_ac(acici=True)
        kilitli = []

        def kontrol():
            try:
                with kilit(self.y):
                    kilitli.append(False)
            except Exception:
                kilitli.append(True)
            d = json_oku(self.y.durum / 'cevapci-sohbet.json')
            kilitli.append(d['acici']['gonderimler'][-1]['gonderildi'])
        self.ig.gonderim_sonrasi = kontrol
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(kilitli, [True, False])  # ana kilit tutuluyor; gönderimden önce rezervasyon yazılmış
        self.assertTrue(self.sohbet_durumu()['acici']['gonderimler'][-1]['gonderildi'])

    def test_model_cagrisinda_ana_kilit_tutulmaz(self):
        self.baslat(soru(1, 'son laf', yas=7 * 3600))
        self.sohbet_ac(acici=True)
        durumlar = []

        def dene(_):
            try:
                with kilit(self.y):
                    durumlar.append('serbest')
            except Exception:
                durumlar.append('kilitli')
        self.model_sirasinda = dene
        self.assertEqual(self.sci()[0], 0)
        self.assertEqual(durumlar, ['serbest'])


class CliTest(Temel):
    def test_sohbet_ac_kapat_kilitli_yazim(self):
        kod, out, err = self.sci('sohbet', 'ac', 'katil')
        self.assertEqual((kod, err), (0, ''))
        self.assertEqual(json.loads(out)['sohbet']['katil'], True)
        c = json_oku(self.y.config)['cevapci']
        self.assertEqual((c['sohbet']['katil'], c['sohbet']['acici'], c['sohbet']['yanita_cevap']), (True, False, False))
        self.assertEqual(c['sohbet']['katil_gunluk'], 3)
        self.assertEqual(c['model'], 'cevap-model')  # diğer anahtarlar korunur
        c['sohbet']['katil_gunluk'] = 7
        self.config['cevapci'] = c
        json_yaz(self.y.config, self.config)
        self.assertEqual(self.sci('sohbet', 'ac')[0], 0)
        c = json_oku(self.y.config)['cevapci']['sohbet']
        self.assertTrue(all(c[k] for k in sohbet.ANAHTARLAR))
        self.assertEqual(c['katil_gunluk'], 7)  # elle ayarlanan sayı korunur
        self.assertEqual(self.sci('sohbet', 'kapat', 'hepsi')[0], 0)
        self.assertFalse(any(json_oku(self.y.config)['cevapci']['sohbet'][k] for k in sohbet.ANAHTARLAR))
        self.fabrika.assert_not_called()  # Instagram'a bağlanmaz
        with self.assertRaises(SystemExit) as h, redirect_stderr(io.StringIO()):
            self.sci('sohbet', 'ac', 'yok')
        self.assertEqual(h.exception.code, 2)

    def test_kilit_mesgulse_bekler_sonra_hata(self):
        from igbot import cli
        with patch.object(cli, 'KILIT_BEKLE_SN', 0.3), kilit(self.y):
            kod, _, err = self.sci('sohbet', 'ac')
        self.assertNotEqual(kod, 0)
        self.assertNotIn('sohbet', json_oku(self.y.config)['cevapci'])


class EngelBirimTest(unittest.TestCase):
    """Kod frenleri doğrudan (gece, sınırlar, son mesaj bot)."""

    def setUp(self):
        self.hesap = type('H', (), {'pk': 1, 'username': 'okuyucu'})()
        self.ayarlar = cevapci.ayar({})

    def yeniler(self, *mesajlar):
        return cevapci._yeni_mesajlar({'items': list(reversed(mesajlar))})

    def test_katil_engelleri(self):
        s = sohbet.ayar({'sohbet': {'katil': True}})
        msj = [soru(i, f'm{i}', yas=600 - i * 60, uid=2 + i % 2) for i in range(1, 7)]
        d = {'katil': {'imlec': {'id': '0', 'zaman': iso(SIMDI - timedelta(hours=1))}}, 'acici': {}}
        self.assertIsNone(sohbet.katil_engeli(s, self.ayarlar, d, self.yeniler(*msj), self.hesap, SIMDI, {}))
        gece = datetime.fromisoformat('2026-11-30T02:30:00+02:00')
        self.assertEqual(sohbet.katil_engeli(s, self.ayarlar, d, self.yeniler(*msj), self.hesap, gece, {}), 'gece')
        self.assertEqual(sohbet.katil_engeli(s, self.ayarlar, d, self.yeniler(*msj, bot_mesaji(9, yas=1)),
                                             self.hesap, SIMDI, {}), 'son_bot')
        cevap = {'gonderimler': [{'zaman': iso(SIMDI - timedelta(minutes=9)), 'kisi': '2', 'gonderildi': True}]}
        self.assertEqual(sohbet.katil_engeli(s, self.ayarlar, d, self.yeniler(*msj), self.hesap, SIMDI, cevap), 'etiket')
        d['katil']['gonderimler'] = [{'zaman': iso(SIMDI - timedelta(minutes=44)), 'gonderildi': True}]
        self.assertEqual(sohbet.katil_engeli(s, self.ayarlar, d, self.yeniler(*msj), self.hesap, SIMDI, {}), 'aralik')
        d['katil']['gonderimler'] = [{'zaman': iso(SIMDI - timedelta(hours=h)), 'gonderildi': False} for h in (1, 2, 3)]
        self.assertEqual(sohbet.katil_engeli(s, self.ayarlar, d, self.yeniler(*msj), self.hesap, SIMDI, {}), 'gun_siniri')
        d['katil']['gonderimler'] = []
        eski = [soru(i, f'm{i}', yas=3600 + i) for i in range(1, 7)]
        self.assertEqual(sohbet.katil_engeli(s, self.ayarlar, d, self.yeniler(*eski), self.hesap, SIMDI, {}), 'az')
        self.assertEqual(sohbet.katil_engeli(sohbet.ayar({}), self.ayarlar, d, self.yeniler(*msj), self.hesap, SIMDI, {}),
                         'kapali')

    def test_acici_engelleri(self):
        s = sohbet.ayar({'sohbet': {'acici': True, 'acici_gunluk': 2}})
        d = {'acici': {}, 'katil': {}}
        sessiz = self.yeniler(soru(1, yas=7 * 3600))
        with patch.object(sohbet, '_plan_dk', return_value=0):
            self.assertIsNone(sohbet.acici_engeli(s, self.ayarlar, d, sessiz, self.hesap, SIMDI, {}))
            d['acici']['gonderimler'] = [{'zaman': iso(SIMDI - timedelta(hours=h)), 'gonderildi': True} for h in (1, 2)]
            self.assertEqual(sohbet.acici_engeli(s, self.ayarlar, d, sessiz, self.hesap, SIMDI, {}), 'gun_siniri')
            d['acici']['gonderimler'] = []
            self.assertEqual(sohbet.acici_engeli(s, self.ayarlar, d, self.yeniler(bot_mesaji(1, yas=9 * 3600)),
                                                 self.hesap, SIMDI, {}), 'son_bot')
            self.assertEqual(sohbet.acici_engeli(s, self.ayarlar, d, [], self.hesap, SIMDI, {}), 'bos')
        # Günün rastgele planı gelmeden açmaz.
        d = {'acici': {}, 'katil': {}}
        with patch.object(sohbet, '_plan_dk', return_value=8 * 60):  # 20:00 yerel
            self.assertEqual(sohbet.acici_engeli(s, self.ayarlar, d, sessiz, self.hesap, SIMDI, {}), 'plan')
        self.assertEqual(d['acici']['plan']['an'], '2026-11-30T20:00:00+02:00')
        with patch.object(sohbet, '_plan_dk', return_value=0):  # aynı gün plan değişmez
            self.assertEqual(sohbet.acici_engeli(s, self.ayarlar, d, sessiz, self.hesap, SIMDI, {}), 'plan')
        for _ in range(50):
            self.assertTrue(0 <= sohbet._plan_dk(12, 22) <= 540)

    def test_temiz_mesaj(self):
        t = lambda x: x
        self.assertEqual(sohbet.temiz_mesaj('  selam\n\n@herkes  www.x.test bak\x07 ', t), 'selam ＠herkes bak')
        uzun = sohbet.temiz_mesaj('Bir. ' * 100, t)
        self.assertTrue(len(uzun) <= 300 and uzun.endswith('.'))
        self.assertEqual(sohbet.temiz_mesaj('https://a.test', t), '')


if __name__ == '__main__':
    unittest.main()
