import io
import json
import stat
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from instagrapi import exceptions as ig
from instagrapi.realtime.mqttot import write_pingreq_packet

from igbot import cevapci, dinleyici, instagram
from igbot.cli import main
from igbot.depolama import HEMEN_KILIT_KODU, Yollar, dizin, json_oku, json_yaz, kilit
from igbot.mesajlar import iso
from tests.sahte import CIKIS, SIMDI, TID
from tests.test_cevapci import ARKADAS, IkiGrup, soru, zarf


class SahteSaat:
    an = 0

    def simdi(self):
        return SIMDI + timedelta(seconds=self.an)


class SahteRealtime:
    def __init__(self, saat, olaylar):
        self.saat = saat
        self.olaylar = list(olaylar)
        self.transport = SimpleNamespace(sock=Mock(), send=Mock(), disconnect=Mock())
        self.pingler = []
        self.transport.send.side_effect = lambda paket: self.pingler.append((saat.an, paket))
        self.connect, self.disconnect, self.iris_subscribe = Mock(), Mock(), Mock()
        self.handlers = {}

    def on(self, ad, isleyici):
        self.handlers[ad] = isleyici

    def hazir(self, sock, bekle):
        assert sock is self.transport.sock
        if self.olaylar and self.olaylar[0][0] <= self.saat.an + bekle:
            self.saat.an = self.olaylar[0][0]
            return True
        self.saat.an += bekle
        return False

    def read_once(self):
        _, payload = self.olaylar.pop(0)
        if isinstance(payload, Exception):
            raise payload
        self.handlers['message'](payload)


GIZLI_PAYLOAD = 'SENTETIK-DM-METNI-VE-MEDYA-URL'


def olay(tid=ARKADAS, op='add', uid=2):
    return {'message': {'thread_id': tid, 'op': op, 'user_id': uid,
                        'text': GIZLI_PAYLOAD, 'media': {'url': GIZLI_PAYLOAD}}}


class DinleyiciTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.y = Yollar(Path(tmp.name) / 'durum', Path(tmp.name) / 'gizli')
        dizin(self.y.durum)
        dizin(self.y.gizli)
        json_yaz(self.y.oturum, {'cookies': {'sessionid': CIKIS}})
        self.config = {'thread_id': TID, 'cevapci': {'etkin': True, 'thread_id': ARKADAS}}
        json_yaz(self.y.config, self.config)
        self.saat = SahteSaat()
        self.istemci = IkiGrup()
        self.istemci.realtime_client = Mock()
        self.orijinal_istek = self.istemci.private_request
        self.inbox = {'seq_id': 123, 'snapshot_at_ms': 456,
                      'inbox': {'threads': [{'is_group': False, 'items': [{'text': GIZLI_PAYLOAD}]}]}}
        self.istemci.private_request = Mock(side_effect=self.istek)
        self.istemci.direct_threads = Mock(side_effect=AssertionError('DM ayrıştırılmamalı'))
        self.fabrika = Mock(return_value=self.istemci)
        self.uyu = Mock()
        self.turlar = []
        self.baslat = Mock(side_effect=self.cocuk)
        self.kodlar = []

    def istek(self, endpoint, *, params):
        if endpoint == 'direct_v2/inbox/':
            return self.inbox
        return self.orijinal_istek(endpoint, params=params)

    def cocuk(self):
        with kilit(self.y):  # Dinleyici genel kilidi yaşam süresi boyunca tutmaz.
            self.turlar.append(self.saat.an)
        return Mock(poll=Mock(return_value=self.kodlar.pop(0) if self.kodlar else 0))

    def calistir(self, olaylar=(), *, son=30, once=None, **kw):
        rt = SahteRealtime(self.saat, olaylar)
        self.istemci.realtime_client.return_value = rt
        if once:
            once(rt)
        kod = dinleyici.dinle(self.y, self.fabrika, self.saat.simdi, an=lambda: self.saat.an,
                              uyu=self.uyu, baslat=self.baslat, hazir=rt.hazir,
                              dur=lambda: self.saat.an >= son, **kw)
        return kod, rt

    def loglar(self):
        return [json.loads(s) for s in self.y.cevapci_log.read_text().splitlines()]

    def cli(self, *args, **kw):
        out, err = io.StringIO(), io.StringIO()
        kod = main(args, yollar=self.y, istemci_fabrika=self.fabrika,
                   simdi=self.saat.simdi, stdout=out, stderr=err, **kw)
        return kod, out.getvalue(), err.getvalue()

    def test_sadece_arkadas_add_zil_birlesir_ve_en_az_dort_saniye(self):
        kod, rt = self.calistir([(0.1, olay('9003')), (0.2, olay(TID)), (0.3, olay(op='replace')),
                                  (0.4, olay(uid='1')), (0.5, None), (1, olay()), (2, olay()),
                                  (3, olay()), (4, olay()), (6.6, olay())])
        self.assertEqual(kod, 0)
        self.assertEqual(self.turlar, [3.5, 7.5])  # Ek 8b: 2,5 sn birleştirme
        self.assertEqual(list(rt.handlers), ['message'])
        rt.connect.assert_called_once()
        rt.iris_subscribe.assert_called_once_with(seq_id=123, snapshot_at_ms=456)
        rt.disconnect.assert_called_once()
        self.istemci.direct_threads.assert_not_called()
        self.assertEqual([(a.args[0], a.kwargs['params'].get('thread_message_limit') or a.kwargs['params']['limit'])
                          for a in self.istemci.private_request.call_args_list],
                         [(f'direct_v2/threads/{ARKADAS}/', '0'), ('direct_v2/inbox/', '0')])
        self.assertEqual([s['dinleyici'] for s in self.loglar()].count('zil'), 5)
        for p in self.y.durum.iterdir():
            if p.is_file():
                self.assertNotIn(GIZLI_PAYLOAD.encode(), p.read_bytes())
        self.assertFalse(self.y.dinleyici_nabiz.exists())
        self.assertFalse(self.y.imlec.exists())

    def test_ayarlanmis_dm_ve_okul_reddedilir(self):
        self.istemci.grup_mu = False
        self.assertEqual(self.calistir()[0], 1)
        self.istemci.realtime_client.assert_not_called()
        self.istemci.private_request.reset_mock()
        self.config['cevapci']['thread_id'] = instagram.OKUL_THREAD_ID
        json_yaz(self.y.config, self.config)
        self.assertEqual(self.calistir()[0], 1)
        self.istemci.private_request.assert_not_called()
        self.baslat.assert_not_called()

    def test_kilit_icin_bes_tekrar_diger_hata_icin_yok(self):
        self.kodlar = [HEMEN_KILIT_KODU] * 6 + [5]
        code, _ = self.calistir([(1, olay()), (2.9, olay()), (23, olay())], son=36)
        self.assertEqual(code, 0)
        self.assertEqual(self.turlar, [3.5, 6.75, 10.0, 13.25, 16.5, 19.75, 25.5])
        self.assertEqual([s['tekrar'] for s in self.loglar() if s['dinleyici'] == 'tur'], [*range(6), 0])

    def test_okuma_timeoutu_ve_ping_nabiz_dosyasi(self):
        orijinal = dinleyici.json_yaz
        nabizlar = []

        def yaz(path, veri):
            orijinal(path, veri)
            self.assertEqual(path, self.y.dinleyici_nabiz)
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
            nabizlar.append(json_oku(path))

        with patch.object(dinleyici, 'json_yaz', side_effect=yaz):
            kod, rt = self.calistir([(8, TimeoutError(GIZLI_PAYLOAD)), (17, TimeoutError()),
                                      (18, olay())])
        self.assertEqual(kod, 0)
        self.assertEqual(self.turlar, [20.5])
        self.assertEqual(rt.pingler, [(12, write_pingreq_packet()), (24, write_pingreq_packet())])
        self.assertEqual(nabizlar, [{'zaman': iso(SIMDI + timedelta(seconds=t))} for t in (12, 24)])
        rt.transport.sock.settimeout.assert_called_once_with(8)
        self.assertFalse(self.y.dinleyici_nabiz.exists())

    def test_cocuk_uzun_surse_de_ping_ve_ziller_surer(self):
        def cocuk():
            t = self.saat.an
            self.turlar.append(t)
            return Mock(poll=Mock(side_effect=lambda: None if self.saat.an < t + 15 else 0))

        self.baslat.side_effect = cocuk
        kod, rt = self.calistir([(1, olay()), (5, olay()), (10, olay())], son=34)
        self.assertEqual(kod, 0)
        self.assertEqual(self.turlar, [3.5, 18.5])
        self.assertEqual(rt.pingler, [(12, write_pingreq_packet()), (24, write_pingreq_packet())])

    def test_okuma_hatasi_nabzi_siler_ve_gecici_hata_kapatmaz(self):
        kod, rt = self.calistir([(13, ConnectionResetError(GIZLI_PAYLOAD))])
        self.assertEqual(kod, 1)
        self.assertEqual(len(rt.pingler), 1)
        rt.disconnect.assert_called_once()
        self.assertFalse(self.y.dinleyici_nabiz.exists())
        self.assertFalse(self.y.cevapci_kapali.exists())
        self.assertNotIn(GIZLI_PAYLOAD, self.y.cevapci_log.read_text())

    def test_connect_hatasi_ve_challenge_hiz_sonucu(self):
        for exc, sonuc, neden in ((OSError(GIZLI_PAYLOAD), 1, None),
                                   (ig.ChallengeRequired(GIZLI_PAYLOAD), 3, instagram.DOGRULAMA),
                                   (ig.RateLimitError(GIZLI_PAYLOAD), 4, instagram.HIZ)):
            with self.subTest(sonuc=sonuc):
                self.y.cevapci_kapali.unlink(missing_ok=True)
                json_yaz(self.y.dinleyici_nabiz, {'zaman': iso(SIMDI)})
                kod, rt = self.calistir(once=lambda rt: setattr(rt.connect, 'side_effect', exc))
                self.assertEqual(kod, sonuc)
                rt.disconnect.assert_called_once()
                self.assertFalse(self.y.dinleyici_nabiz.exists())
                if neden:
                    self.assertEqual(self.y.cevapci_kapali.read_text().strip(), neden)
                else:
                    self.assertFalse(self.y.cevapci_kapali.exists())
                self.assertNotIn(GIZLI_PAYLOAD, self.y.cevapci_log.read_text())

    def test_kapaliyken_60_saniye_bekler_ve_ag_yok(self):
        self.config['cevapci']['etkin'] = False
        json_yaz(self.y.config, self.config)
        self.assertEqual(self.calistir()[0], 0)
        self.config['cevapci']['etkin'] = True
        json_yaz(self.y.config, self.config)
        self.y.cevapci_kapali.touch()
        self.assertEqual(self.calistir()[0], 0)
        self.assertEqual([c.args for c in self.uyu.call_args_list], [(60,), (60,)])
        self.fabrika.assert_not_called()
        self.baslat.assert_not_called()

    def test_planli_yenileme_yeni_abonelik_ve_bekleyen_zil_korunur(self):
        rt1 = SahteRealtime(self.saat, [(19, olay())])
        rt2 = SahteRealtime(self.saat, [])
        self.istemci.realtime_client.side_effect = [rt1, rt2]

        def hazir(sock, bekle):
            return (rt1 if sock is rt1.transport.sock else rt2).hazir(sock, bekle)

        with patch.object(dinleyici, 'YENILE_SN', 20):
            kod = dinleyici.dinle(self.y, self.fabrika, self.saat.simdi, an=lambda: self.saat.an,
                                  uyu=self.uyu, baslat=self.baslat, hazir=hazir,
                                  dur=lambda: self.saat.an >= 35)
        self.assertEqual(kod, 0)
        self.assertEqual(self.turlar, [21.5])
        for rt in (rt1, rt2):
            rt.connect.assert_called_once()
            rt.iris_subscribe.assert_called_once()
            rt.disconnect.assert_called_once()

    def test_cli_dinle_ve_alt_surec_komutu(self):
        with patch.object(dinleyici, 'dinle', return_value=1) as dinle:
            self.assertEqual(self.cli('dinle'), (1, '', ''))
            self.assertIs(dinle.call_args.args[0], self.y)
            self.assertFalse(dinle.call_args.kwargs['dur']())
        with patch.object(dinleyici.subprocess, 'Popen') as popen:
            self.assertIs(dinleyici._cevapla(self.y), popen.return_value)
        args = popen.call_args.args[0]
        self.assertEqual(Path(args[1]).name, 'igbot.py')
        self.assertEqual(args[2:], ['cevapla', '--hemen'])
        # Ek 9: çocuk stderr'i 600 izinli, boyutu sınırlı dinleyici-cocuk.log'a; stdout atılır.
        self.assertEqual(popen.call_args.kwargs['stdout'], subprocess.DEVNULL)
        self.assertIsInstance(popen.call_args.kwargs['stderr'], int)
        self.assertNotEqual(popen.call_args.kwargs['stderr'], subprocess.DEVNULL)
        log = self.y.durum / 'dinleyici-cocuk.log'
        self.assertEqual(stat.S_IMODE(log.stat().st_mode), 0o600)
        log.write_bytes(b'x' * (dinleyici.COCUK_LOG_SINIRI + 1))
        with patch.object(dinleyici.subprocess, 'Popen'):
            dinleyici._cevapla(self.y)
        self.assertEqual(log.stat().st_size, 0)
        self.assertTrue(log.with_suffix('.log.1').exists())

    def test_hemen_zamanlamayi_atlar_ama_etiket_tekrar_kilit_kapatma_okul_ayni(self):
        self.config['cevapci'].update(akilli=True)
        json_yaz(self.y.config, self.config)
        json_yaz(self.y.okul_bilgi, {'thread_id': TID, 'guncellendi': iso(SIMDI)})
        json_yaz(self.y.imlec, {'id': 'okul-imleci', 'zaman': iso(SIMDI)})
        imlec = self.y.imlec.read_bytes()
        self.istemci.arkadas = [soru(1, yas=120)]
        model = Mock(return_value=zarf('{"cevap_ver":true,"cevap":"Yanıt."}'))
        self.assertEqual(self.cli('cevapla', runner=model)[0], 0)
        self.istemci.arkadas[:0] = [soru(3), soru(2, 'etiket yok', yas=11)]
        self.assertEqual(self.cli('cevapla', runner=model)[0], 0)
        model.assert_not_called()
        with kilit(self.y):
            self.assertEqual(self.cli('cevapla', '--hemen', runner=model)[0], HEMEN_KILIT_KODU)
        self.assertEqual(self.cli('cevapla', '--hemen', runner=model)[0], 0)
        self.assertEqual(self.cli('cevapla', '--hemen', runner=model)[0], 0)
        model.assert_called_once()
        self.assertEqual(len(self.istemci.gonderimler), 1)
        self.config['cevapci']['thread_id'] = TID
        json_yaz(self.y.config, self.config)
        self.assertEqual(self.cli('cevapla', '--hemen', runner=model)[0], 5)
        self.y.cevapci_kapali.touch()
        self.assertEqual(self.cli('cevapla', '--hemen', runner=model)[0], 0)
        self.assertEqual(self.y.imlec.read_bytes(), imlec)

    def test_nabiz_60_saniye_siniri_ve_gece_araligi(self):
        self.config['cevapci'].update(akilli=True, aktif_aralik_sn=20)
        a = cevapci.ayar(self.config)
        gunduz = datetime.fromisoformat('2026-11-30T12:00:00+02:00')
        gece = datetime.fromisoformat('2026-11-30T03:00:00+02:00')
        for bas, zamanlama in ((gunduz, gunduz), (gece, gece - timedelta(hours=1))):
            json_yaz(cevapci._zamanlama_yolu(self.y), {'son_kontrol': iso(bas), 'son_aktivite': iso(zamanlama)})
            simdi = bas + timedelta(seconds=59 if bas == gunduz else 450)
            json_yaz(self.y.dinleyici_nabiz, {'zaman': iso(simdi - timedelta(seconds=59))})
            self.assertTrue(cevapci._bekle_mi(a, self.y, simdi))
            self.assertEqual(cevapci.durum(self.config, self.y, simdi)['dinleyici']['nabiz_yasi_sn'], 59)
            self.assertEqual(cevapci._bekle_mi(a, self.y, simdi + timedelta(seconds=1)), bas == gece)
        json_yaz(cevapci._zamanlama_yolu(self.y), {'son_kontrol': iso(gunduz), 'son_aktivite': iso(gunduz)})
        for gecen, bekle in ((99, True), (100, False)):
            simdi = gunduz + timedelta(seconds=gecen)
            json_yaz(self.y.dinleyici_nabiz, {'zaman': iso(simdi)})
            self.assertEqual(cevapci._bekle_mi({**a, 'yedek_aralik_sn': 100}, self.y, simdi), bekle)
        self.assertTrue(cevapci._bekle_mi({**a, 'akilli': False}, self.y, simdi))
        self.y.dinleyici_nabiz.write_text('bozuk')
        self.assertFalse(cevapci._bekle_mi(a, self.y, simdi))
