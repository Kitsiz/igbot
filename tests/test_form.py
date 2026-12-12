import json
import re
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import ProxyHandler, Request, build_opener

from types import SimpleNamespace

from igbot.depolama import Hata, Yollar, dizin, json_yaz
from igbot.form import sun
from igbot.instagram import web_oturumu
from tests.sahte import CIKIS, PAROLA


class FormTest(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.y = Yollar(self.root / 'durum', self.root / 'gizli')
        self.open = build_opener(ProxyHandler({})).open

    def baslat(self, sure, senaryo='kod'):
        with (self.root / 'stdout').open('wb') as out, (self.root / 'stderr').open('wb') as err:
            p = subprocess.Popen([sys.executable, '-m', 'tests.form_sahte_surec', str(self.root), str(sure), senaryo],
                                 stdout=out, stderr=err)
        self.addCleanup(self.kapat, p)
        son = time.monotonic() + 5
        while time.monotonic() < son and not (self.root / 'url').exists() and p.poll() is None:
            time.sleep(0.02)
        return p, (self.root / 'url').read_text().strip()

    @staticmethod
    def kapat(p):
        if p.poll() is None:
            p.kill()
            p.wait(timeout=5)

    def istek(self, url, veri=None):
        r = Request(url, data=urlencode(veri).encode() if veri is not None else None)
        try:
            sonuc = self.open(r, timeout=5)
        except HTTPError as exc:
            sonuc = exc
        with sonuc:
            self.assertEqual(sonuc.headers['Cache-Control'], 'no-store')
            govde = sonuc.read().decode()
            self.assertNotIn(PAROLA, govde)
            self.assertNotIn(CIKIS, govde)
            return sonuc.code, govde

    def test_http_200_404_400_kod_basarida_surec_kapanir_sir_yok(self):
        p, url = self.baslat(15)
        self.assertEqual(stat.S_IMODE((self.root / 'url').stat().st_mode), 0o600)
        self.assertEqual(self.istek(url)[0], 200)
        self.assertEqual(self.istek(url.rsplit('/', 1)[0] + '/yok')[0], 404)
        self.assertEqual(self.istek(url, {'kullanici': 'ogrenci'})[0], 400)
        self.assertEqual(self.istek(url, {'kullanici': 'hatali', 'parola': PAROLA})[0], 400)
        self.assertEqual(stat.S_IMODE(self.y.form_hata.stat().st_mode), 0o600)
        log = self.y.form_hata.read_text()
        self.assertIn('builtins.RuntimeError: İşlem tamamlanamadı.', log)
        self.assertNotIn(CIKIS, log)
        self.assertNotIn('baska-gizli-deger', log)
        kod, govde = self.istek(url, {'kullanici': 'ogrenci', 'parola': PAROLA})
        self.assertEqual(kod, 200)
        self.assertIn('name="kod"', govde)
        self.assertEqual(self.istek(url, {'kod': '<yanlış>'})[0], 400)
        kod, govde = self.istek(url, {'kod': '654321'})
        self.assertEqual(kod, 200)
        self.assertIn('giriş tamam', govde)
        self.assertEqual(p.wait(timeout=5), 0)
        self.assertEqual(stat.S_IMODE(self.y.gizli.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.y.oturum.stat().st_mode), 0o600)
        self.assertEqual(json.loads(self.y.oturum.read_text()), {'cookies': {'sessionid': CIKIS}, 'nested': {},
                                                               'uuids': {'uuid': 'sabit-cihaz'}})
        self.assertEqual(stat.S_IMODE(self.y.web_cerezleri.stat().st_mode), 0o600)
        self.assertEqual({c['name']: c['value'] for c in json.loads(self.y.web_cerezleri.read_text())},
                         {'sessionid': CIKIS, 'ds_user_id': '123'})
        for kanal in ('stdout', 'stderr'):
            self.assertEqual((self.root / kanal).stat().st_size, 0)
        for aranan in (PAROLA, '654321'):
            g = subprocess.run(['grep', '-rFl', '--', aranan, str(self.root)], capture_output=True, text=True)
            self.assertEqual((g.returncode, g.stdout, g.stderr), (1, '', ''))

    def test_suresi_dolunca_kapanir(self):
        p, url = self.baslat(0.4)
        self.assertEqual(urlsplit(url).hostname, '127.0.0.1')
        self.assertEqual(p.wait(timeout=5), 2)
        self.assertFalse(self.y.oturum.exists())

    def test_uretimde_loopback_ve_wildcard_engellenir(self):
        for ip in ('127.0.0.1', '::1', '0.0.0.0', '::', '192.168.1.2'):
            self.assertEqual(sun(ip, 0, self.root / 'url', yollar=self.y), 5)
        self.assertFalse((self.root / 'url').exists())

    def test_onay_ayni_tarayicida_devam_eder(self):
        p, url = self.baslat(15, 'onay')
        kod, govde = self.istek(url, {'kullanici': 'ogrenci', 'parola': PAROLA})
        self.assertEqual(kod, 200)
        self.assertIn('uygulamadan onay istiyor', govde)
        self.assertIn('Devam (uygulamada onayladım)', govde)
        secim = re.search(r'name="secim" value="([\w-]+)">Devam \(uygulamada', govde).group(1)
        self.assertEqual(self.istek(url, {'kod': '654321'})[0], 400)
        self.assertEqual(self.istek(url, {'kullanici': 'ogrenci', 'parola': PAROLA})[0], 400)
        self.assertEqual(self.istek(url, {'onay': 'devam'})[0], 400)
        self.assertIn('giriş tamam', self.istek(url, {'secim': secim})[1])
        self.assertEqual(p.wait(timeout=5), 0)
        self.assertTrue((self.root / 'tarayici-kapandi').exists())

    def test_bilinmeyen_ekran_secimi_ve_parola_doluyken_resim_yok(self):
        for senaryo in ('secim', 'dolu'):
            with self.subTest(senaryo=senaryo):
                (self.root / 'url').unlink(missing_ok=True)
                p, url = self.baslat(25, senaryo)
                kod, govde = self.istek(url, {'kullanici': 'ogrenci', 'parola': PAROLA})
                self.assertEqual(kod, 200)
                son = time.monotonic() + 8
                while 'name="secim"' not in govde and time.monotonic() < son:
                    time.sleep(0.1)
                    kod, govde = self.istek(url)
                    self.assertEqual(kod, 200)
                self.assertIn('Devam et &lt;güvenli&gt;', govde)
                self.assertEqual('data:image/jpeg;base64,' in govde, senaryo == 'secim')
                secim = re.search(r'name="secim" value="([\w-]+)"', govde).group(1)
                self.assertEqual(self.istek(url, {'secim': 'sahte-dugme'})[0], 400)
                self.assertIn('giriş tamam', self.istek(url, {'secim': secim})[1])
                self.assertEqual(p.wait(timeout=5), 0)

    def test_aktif_dogrulamada_sure_dolunca_tarayici_kapanir(self):
        p, url = self.baslat(2, 'kod')
        self.assertIn('name="kod"', self.istek(url, {'kullanici': 'ogrenci', 'parola': PAROLA})[1])
        self.assertEqual(p.wait(timeout=5), 2)
        self.assertTrue((self.root / 'tarayici-kapandi').exists())
        self.assertFalse(self.y.oturum.exists())
        self.assertFalse(self.y.web_cerezleri.exists())
        self.assertIn('SureDoldu', self.y.form_hata.read_text())

    def test_api_dogrulanmazsa_var_olan_oturum_degismez(self):
        dizin(self.y.gizli)
        eski = {'cookies': {'sessionid': 'onceki-oturum'}}
        json_yaz(self.y.oturum, eski)
        eski_cerezler = [{'name': 'sessionid', 'value': 'onceki-oturum'}]
        json_yaz(self.y.web_cerezleri, eski_cerezler)
        p, url = self.baslat(15, 'api-hata')
        self.assertIn('name="kod"', self.istek(url, {'kullanici': 'ogrenci', 'parola': PAROLA})[1])
        kod, govde = self.istek(url, {'kod': '654321'})
        self.assertEqual(kod, 400)
        self.assertIn('doğrulanamadı', govde)
        self.assertTrue((self.root / 'tarayici-kapandi').exists())
        self.assertEqual(json.loads(self.y.oturum.read_text()), eski)
        self.assertEqual(json.loads(self.y.web_cerezleri.read_text()), eski_cerezler)
        self.assertNotIn(CIKIS, self.y.form_hata.read_text())

    def test_web_cerezleri_tek_hesap_istegiyle_dogrulanir(self):
        dizin(self.y.gizli)
        json_yaz(self.y.oturum, {'uuids': {'uuid': 'sabit'}, 'cookies': {'sessionid': 'eski'},
                                'authorization_data': {'sessionid': 'eski'}})
        cerezler = {'sessionid': CIKIS, 'ds_user_id': '123'}

        class Istemci:
            user_id = 123
            cagrilar = 0
            kullanici = 'ogrenci'

            def set_settings(self, settings):
                self.ayar = settings

            def account_info(self):
                self.cagrilar += 1
                return SimpleNamespace(pk=123, username=self.kullanici)

            def get_settings(self):
                return self.ayar

        c = Istemci()
        ayar = web_oturumu(self.y, cerezler, 'Ogrenci', fabrika=lambda: c)
        self.assertEqual(c.cagrilar, 1)
        self.assertEqual(ayar['cookies'], cerezler)
        self.assertEqual(ayar['authorization_data']['sessionid'], CIKIS)
        self.assertEqual(ayar['uuids'], {'uuid': 'sabit'})
        c.kullanici = 'diger'
        with self.assertRaisesRegex(Hata, 'başka hesap'):
            web_oturumu(self.y, cerezler, 'ogrenci', fabrika=lambda: c)
