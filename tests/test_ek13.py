"""Ek 13: SIWC + doğrudan Responses API adaptörü testleri. Yalnız 127.0.0.1 sahte sunucu; gerçek OpenAI'a gidilmez."""
import io
import json
import os
import re
import stat
import subprocess
import tempfile
import time
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

from igbot import ayiklayici, cevapci, chatgpt, sohbet
from igbot.depolama import Hata, Temizle, Yollar, json_yaz
from igbot.resimler import Resim
from tests import sahte_chatgpt as sc
from tests.sahte import SIMDI

KOK = Path(__file__).resolve().parents[1]
SEMA = cevapci.cevap_semasi()


def calistirma(*a, **k):
    raise AssertionError('alt süreç çağrılmamalı')


def _yukle(ad):
    import importlib.util
    spec = importlib.util.spec_from_file_location(ad, KOK / 'araclar' / f'{ad}.py')
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return m


class Ek13Temel(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.kok = Path(tmp.name)
        self.y = Yollar(self.kok / 'durum', self.kok / 'gizli')
        self.s = sc.SahteSunucu()
        self.addCleanup(self.s.kapat)
        self.sag = chatgpt.Saglayici(issuer=self.s.taban, api=self.s.taban + '/v1')
        p = patch.object(chatgpt, 'SAGLAYICI', self.sag)
        p.start()
        self.addCleanup(p.stop)
        chatgpt._KESIF.clear()
        self.addCleanup(chatgpt._KESIF.clear)
        self.k = chatgpt.klasor(self.y)
        self.ilerleme = []

    def giris(self, **kw):
        return chatgpt.giris(self.y, kw.pop('tarayici', sc.sahte_tarayici), sure=kw.pop('sure', 10),
                             ilerleme=self.ilerleme.append, **kw)

    def kayit(self):
        return json.loads((self.k / 'baglanti.json').read_text())

    def kayit_yaz(self, **degis):
        k = {**self.kayit(), **degis}
        json_yaz(self.k / 'baglanti.json', k)

    def cagir(self, prompt='soru', **kw):
        kw.setdefault('sema', SEMA)
        return chatgpt.chatgpt(prompt, 'gpt-6.2-sol', self.y, calistirma, **kw)

    def tur(self, **kw):
        with self.assertRaises(ayiklayici.ModelHatasi) as c:
            self.cagir(**kw)
        return c.exception.tur

    def gizliler(self):
        """Sunucunun verdiği tüm jeton/kod değerleri."""
        d = set(self.s.gecerli_erisim)
        for q in self.s.token_istekleri:
            d.update(v for a, v in q.items() if a in ('code', 'refresh_token', 'code_verifier'))
        k = self.kayit() if (self.k / 'baglanti.json').exists() else {}
        d.update(v for a, v in k.items() if a in ('access_token', 'refresh_token', 'id_token') and v)
        return {x for x in d if x}


class GirisTest(Ek13Temel):
    def test_ilk_giris_kayit_host_ve_izinler(self):
        modeller = self.giris()
        self.assertEqual([m['slug'] for m in modeller], ['gpt-6.2-sol'])  # yalnız visibility=list
        q = self.s.yetki_parametreleri[0]
        self.assertEqual(q['client_id'], 'dynamic_agent_client')
        self.assertEqual(q['agent_name_hint'], 'insta-grup-bot')
        self.assertRegex(q['ext_agent_host_id'], chatgpt.HOST_DESENI)
        self.assertEqual(q['scope'], 'openid profile email offline_access resource.invoke chatgpt.tokens.use.direct')
        self.assertEqual(q['resource'], 'https://api.openai.com/v1')
        self.assertEqual(q['code_challenge_method'], 'S256')
        self.assertRegex(q['redirect_uri'], r'^http://127\.0\.0\.1:\d+/auth/callback$')
        self.assertNotIn('id_token_hint', q)
        t = self.s.token_istekleri[0]
        self.assertEqual((t['grant_type'], t['client_id']), ('authorization_code', sc.ISTEMCI))
        k = self.kayit()
        self.assertEqual((k['client_id'], k['subject'], k['durum']), (sc.ISTEMCI, sc.SUB, 'bagli'))
        self.assertIn('chatgpt.tokens.use.direct', k['scopes'])
        # izinler: dizin 700, tüm dosyalar 600
        self.assertEqual(stat.S_IMODE(self.k.stat().st_mode), 0o700)
        for p in self.k.iterdir():
            self.assertEqual(stat.S_IMODE(p.lstat().st_mode), 0o600, p.name)
        self.assertEqual(chatgpt.durum(self.y)['bagli'], True)
        self.assertNotIn('access_token', json.dumps(chatgpt.durum(self.y)))

    def test_ikinci_giris_kayitli_client_id_ve_ayni_host(self):
        self.giris()
        host = json.loads((self.k / 'host.json').read_text())['id']
        self.giris()
        q = self.s.yetki_parametreleri[1]
        self.assertEqual(q['client_id'], sc.ISTEMCI)
        self.assertNotIn('agent_name_hint', q)
        self.assertEqual(q['ext_agent_host_id'], host)
        self.assertEqual(q['login_hint'], 'ben@example.com')
        self.assertEqual(self.s.token_istekleri[1]['client_id'], sc.ISTEMCI)

    def test_client_id_kod_degisiminden_once_saklanir(self):
        self.s.token_hatasi = (400, {'error': 'invalid_grant'})
        with self.assertRaises(chatgpt.GirisHatasi) as c:
            self.giris()
        self.assertEqual(c.exception.kod, 'invalid_grant')
        self.assertEqual(self.kayit()['client_id'], sc.ISTEMCI)
        self.assertEqual(self.kayit()['durum'], 'kayitli')
        self.s.token_hatasi = None
        self.giris()
        self.assertEqual(self.s.yetki_parametreleri[1]['client_id'], sc.ISTEMCI)  # yeni kayıt açılmadı

    def test_red_plan_izni_yok_client_id_yok(self):
        self.s.yetki_davranisi = 'red'
        with self.assertRaises(chatgpt.GirisHatasi) as c:
            self.giris()
        self.assertEqual(c.exception.kod, 'izin_verilmedi')
        self.assertEqual(self.s.token_istekleri, [])
        self.s.yetki_davranisi = 'client_id_yok'
        with self.assertRaises(chatgpt.GirisHatasi) as c:
            self.giris()
        self.assertEqual(c.exception.kod, 'kayit_tamamlanmadi')
        self.s.yetki_davranisi = 'normal'
        self.s.kapsam = 'email offline_access openid profile'
        with self.assertRaises(chatgpt.GirisHatasi) as c:
            self.giris()
        self.assertEqual(c.exception.kod, 'plan_izni_yok')
        k = self.kayit()
        self.assertEqual(k['durum'], 'plan_kapali')
        self.assertNotIn('access_token', k)
        self.assertNotIn('refresh_token', k)
        self.assertEqual(self.tur(), 'giris_gerekli')

    def test_yanlis_state_tuketmez_ve_zaman_asimi(self):
        self.s.yetki_davranisi = 'yanlis_state'
        t0 = time.monotonic()
        with self.assertRaises(chatgpt.GirisHatasi) as c:
            self.giris(sure=1)
        self.assertEqual(c.exception.kod, 'zaman_asimi')
        self.assertLess(time.monotonic() - t0, 5)
        self.assertEqual(self.s.token_istekleri, [])

    def test_kimlik_imzasi_ve_nonce(self):
        self.s.id_anahtar = sc.YABANCI_ANAHTAR
        with self.assertRaises(chatgpt.GirisHatasi) as c:
            self.giris()
        self.assertEqual(c.exception.kod, 'kimlik_gecersiz')
        self.assertNotEqual(self.kayit().get('durum'), 'bagli')
        self.s.id_anahtar = sc.ANAHTAR
        self.s.id_nonce_boz = True
        with self.assertRaises(chatgpt.GirisHatasi) as c:
            self.giris()
        self.assertEqual(c.exception.kod, 'kimlik_gecersiz')

    def test_geri_donus_dinleyicisi_host_yol_denetimi(self):
        d = chatgpt._GeriDonus('durum-x', None)
        self.addCleanup(d.kapat)
        import requests
        with requests.Session() as s:
            s.trust_env = False
            r1 = s.get(f'http://127.0.0.1:{d.port}/callback?state=durum-x&code=a&client_id=oaiapp_1')
            r2 = s.get(f'http://127.0.0.1:{d.port}/auth/callback?state=durum-x&code=a&client_id=oaiapp_1',
                       headers={'Host': 'localhost'})
            r3 = s.get(f'http://127.0.0.1:{d.port}/auth/callback?state=baska&code=a&client_id=oaiapp_1')
            self.assertEqual((r1.status_code, r2.status_code, r3.status_code), (404, 404, 400))
            self.assertFalse(d.olay.is_set())
            r4 = s.get(f'http://127.0.0.1:{d.port}/auth/callback?state=durum-x&code=a&client_id=dynamic_agent_client')
            self.assertEqual(r4.status_code, 200)
        with self.assertRaises(chatgpt.GirisHatasi) as c:
            d.bekle(1)
        self.assertEqual(c.exception.kod, 'kayit_tamamlanmadi')

    def test_bozuk_izinli_dosya_reddedilir(self):
        self.giris()
        os.chmod(self.k / 'baglanti.json', 0o644)
        self.assertEqual(self.tur(), 'depolama')
        os.chmod(self.k / 'baglanti.json', 0o600)
        os.chmod(self.k, 0o755)
        self.assertEqual(self.tur(), 'depolama')


class GirisBetigiTest(Ek13Temel):
    def calistir(self, *argv, tarayici=sc.sahte_tarayici):
        m = _yukle('chatgpt_giris')
        satirlar, hata = [], io.StringIO()
        with redirect_stderr(hata), redirect_stdout(hata):
            kod = m.main(list(argv), yollar=self.y, saglayici=self.sag, tarayici=tarayici, yaz=satirlar.append)
        return kod, satirlar, hata.getvalue()

    def test_basarili_cikti_jetonsuz(self):
        kod, satirlar, diger = self.calistir('--sure', '10')
        self.assertEqual(kod, 0)
        self.assertIn('BASARILI', satirlar)
        self.assertIn('MODELLER gpt-6.2-sol', satirlar)
        self.assertIn('HEDEF gpt-6.2-sol var', satirlar)
        hepsi = '\n'.join(satirlar) + diger
        for g in self.gizliler():
            self.assertNotIn(g, hepsi)
        for yasak in ('code=', 'state=', 'Bearer', 'kod-', 'ERISIM', 'YENILE', 'http://127.0.0.1'):
            self.assertNotIn(yasak, hepsi)
        self.assertEqual(diger, '')  # dinleyici stderr'e istek satırı yazmaz

    def test_cikis_kodlari(self):
        self.s.yetki_davranisi = 'yanlis_state'
        kod, satirlar, _ = self.calistir('--sure', '1')
        self.assertEqual(kod, 2)
        self.assertTrue(satirlar[-1].startswith('HATA zaman_asimi'))
        self.s.yetki_davranisi = 'red'
        self.assertEqual(self.calistir('--sure', '5')[0], 3)
        self.s.yetki_davranisi = 'normal'
        self.s.kapsam = 'openid profile email offline_access'
        self.assertEqual(self.calistir('--sure', '5')[0], 4)

        def bozuk_tarayici(url):
            raise _yukle('chatgpt_giris').TarayiciHatasi('tarayici', 'açılamadı')
        self.assertEqual(self.calistir('--sure', '5', tarayici=bozuk_tarayici)[0], 7)

    def test_sistem_tarayicisi_yalniz_openai_adresi(self):
        m = _yukle('chatgpt_giris')
        with patch.object(m.subprocess, 'run', side_effect=calistirma):
            with self.assertRaises(m.TarayiciHatasi):
                m.sistem_tarayicisi('https://evil.example/api/accounts/authorize?x=1')
        cagri = []
        with patch.object(m.subprocess, 'run', side_effect=lambda cmd, **k: cagri.append(cmd) or
                          subprocess.CompletedProcess(cmd, 0)):
            m.sistem_tarayicisi('https://auth.openai.com/api/accounts/authorize?x=1')
        self.assertEqual(cagri, [['open', 'https://auth.openai.com/api/accounts/authorize?x=1']])

    def test_codex_kimligi_kullanilmaz(self):
        for ad in ('igbot/chatgpt.py', 'araclar/chatgpt_giris.py', 'araclar/hiz_olcum.py'):
            metin = (KOK / ad).read_text()
            self.assertIsNone(re.search(r"[/~]\.codex|'\.codex'|auth\.json|CODEX_HOME", metin), ad)
        self.assertNotIn('codex', {a for a in vars(chatgpt) if a.isupper()})


class IstekTest(Ek13Temel):
    def setUp(self):
        super().setUp()
        self.giris()

    def test_websiz_govde_arac_yok_store_false_sema(self):
        ham, gercek = self.cagir()
        self.assertEqual(json.loads(ham), {'cevap_ver': True, 'cevap': 'tamam'})
        self.assertEqual(gercek, 'gpt-6.2-sol')
        g = self.s.yanit_govdeleri[-1]
        self.assertNotIn('tools', g)
        self.assertIs(g['store'], False)
        self.assertIs(g['stream'], True)
        self.assertEqual(g['reasoning'], {'effort': 'low'})
        self.assertEqual(g['text']['format']['type'], 'json_schema')
        self.assertIs(g['text']['format']['strict'], True)
        self.assertEqual(g['text']['format']['schema'], chatgpt_kati(SEMA))
        self.assertEqual(g['input'], [{'type': 'message', 'role': 'user',
                                       'content': [{'type': 'input_text', 'text': 'soru'}]}])
        self.assertTrue(g['instructions'])
        for alan in chatgpt.DESTEKSIZ_ALANLAR:
            self.assertNotIn(alan, g)
        self.assertNotIn('system', json.dumps(g['input']))
        yol, _, basliklar, _ = [i for i in self.s.istekler if i[0] == '/v1/responses'][-1]
        b = {a.lower(): v for a, v in basliklar.items()}
        self.assertTrue(b['authorization'].startswith('Bearer ERISIM-'))
        self.assertEqual(b['accept'], 'text/event-stream')
        self.assertNotIn('openai-organization', b)
        self.assertNotIn('openai-project', b)

    def test_web_yalniz_arama_araci(self):
        self.cagir(web=True)
        self.assertEqual(self.s.yanit_govdeleri[-1]['tools'], [{'type': 'web_search', 'external_web_access': True}])

    def test_resim_base64_girdi(self):
        self.cagir(resimler=[Resim('m7', b'\xff\xd8jpeg')], sema=cevapci.cevap_semasi(resimli=True))
        icerik = self.s.yanit_govdeleri[-1]['input'][0]['content']
        self.assertEqual(icerik[1], {'type': 'input_text', 'text': '[resim mesaj_id=m7]'})
        self.assertEqual(icerik[2]['type'], 'input_image')
        self.assertEqual(icerik[2]['image_url'], 'data:image/jpeg;base64,/9hqcGVn')

    def test_en_dusuk_efor_katalogdan(self):
        self.s.modeller[0]['supported_reasoning_levels'] = [{'effort': 'medium'}, {'effort': 'minimal'}]
        self.giris()
        self.cagir()
        self.assertEqual(self.s.yanit_govdeleri[-1]['reasoning'], {'effort': 'minimal'})

    def test_config_efor_destekleniyorsa_kullanilir(self):
        self.s.modeller[0]['supported_reasoning_levels'] = [{'effort': 'low'}, {'effort': 'medium'}]
        self.giris()
        self.y.config.parent.mkdir(parents=True, exist_ok=True)
        self.y.config.write_text(json.dumps({'cevapci': {'efor': 'medium'}}), encoding='utf-8')
        self.cagir()
        self.assertEqual(self.s.yanit_govdeleri[-1]['reasoning'], {'effort': 'medium'})
        self.y.config.write_text(json.dumps({'cevapci': {'efor': 'none'}}), encoding='utf-8')  # desteklenmiyor
        self.cagir()
        self.assertEqual(self.s.yanit_govdeleri[-1]['reasoning'], {'effort': 'low'})
        self.y.config.write_text(json.dumps({'cevapci': {'efor': 'cok'}}), encoding='utf-8')  # geçersiz
        self.cagir()
        self.assertEqual(self.s.yanit_govdeleri[-1]['reasoning'], {'effort': 'low'})

    def test_kullanim_ve_atif_temizligi(self):
        metin = '{"cevap_ver": true, "cevap": "Skor 2-1 ([as.com](https://as.com/x))."}'
        self.s.yanitlar.append((200, sc.tamam_olaylari(metin), 'text/event-stream'))
        kul = {}
        ham, _ = self.cagir(web=True, kullanim=kul)
        self.assertEqual(json.loads(ham)['cevap'], 'Skor 2-1.')
        self.assertEqual(kul['input_tokens'], 100)
        self.assertEqual(kul['input_tokens_details.cached_tokens'], 50)

    def test_katı_sema_geri_cevrilir(self):
        sema = cevapci.cevap_semasi(resimli=True)
        metin = json.dumps({'cevap_ver': True, 'cevap': 'x', 'resim_ozetleri': [{'anahtar': 'm1', 'deger': 'ö'}]})
        self.s.yanitlar.append((200, sc.tamam_olaylari(metin), 'text/event-stream'))
        ham, _ = self.cagir(sema=sema)
        self.assertEqual(json.loads(ham)['resim_ozetleri'], {'m1': 'ö'})


def chatgpt_kati(s):
    from igbot.codex import kati_sema
    return kati_sema(s)


class HataTurleriTest(Ek13Temel):
    def test_giris_yokken_ag_yok(self):
        self.assertEqual(self.tur(), 'giris_gerekli')
        self.assertEqual(self.s.istekler, [])

    def setUp(self):
        super().setUp()
        if self._testMethodName != 'test_giris_yokken_ag_yok':
            self.giris()

    def test_http_kodlari(self):
        self.s.yanitlar.append((500, b'{"error":{"code":"server_error"}}', 'application/json'))
        self.assertEqual(self.tur(), 'http_500')
        self.s.yanitlar.append((400, b'{"error":{"code":"subscription_sharing_unsupported_capability",'
                                     b'"param":"tools"}}', 'application/json'))
        self.assertEqual(self.tur(), 'http_400')
        self.s.yanitlar.append((403, b'{"detail":"region"}', 'application/json'))
        self.assertEqual(self.tur(), 'http_403')

    def test_401_bir_kez_yeniler_sonra_giris_gerekli(self):
        self.s.hep_401 = True  # sunucu yenilenen jetonu da kabul etmiyor
        self.assertEqual(self.tur(), 'giris_gerekli')
        yenile = [t for t in self.s.token_istekleri if t['grant_type'] == 'refresh_token']
        self.assertEqual(len(yenile), 1)
        self.assertEqual(len(self.s.yanit_govdeleri), 2)

    def test_401_yenileme_sonrasi_basarili(self):
        eski = self.kayit()['access_token']
        self.s.gecerli_erisim.discard(eski)
        ham, _ = self.cagir()
        self.assertEqual(json.loads(ham)['cevap'], 'tamam')
        self.assertNotEqual(self.kayit()['access_token'], eski)

    def test_akis_hatalari(self):
        def tek(*olaylar):
            self.s.yanitlar.append((200, sc.sse(*olaylar), 'text/event-stream'))
        tek({'type': 'response.created'}, {'type': 'response.failed', 'response': {'error': {'code': 'server_error'}}})
        self.assertEqual(self.tur(), 'hata_sonucu')
        tek({'type': 'response.incomplete', 'response': {}})
        self.assertEqual(self.tur(), 'eksik')
        tek({'type': 'response.created'}, {'type': 'response.output_text.delta', 'delta': '{"cevap_ver"'})
        self.assertEqual(self.tur(), 'kesildi')
        self.s.yanitlar.append((200, b'data: {bozuk\n\n', 'text/event-stream'))
        self.assertEqual(self.tur(), 'zarf')
        self.s.yanitlar.append((200, sc.tamam_olaylari('düz metin'), 'text/event-stream'))
        self.assertEqual(self.tur(), 'json')
        self.s.yanitlar.append((200, b'{"x":1}', 'application/json'))
        self.assertEqual(self.tur(), 'zarf')

    def test_arac_ogeleri_reddedilir(self):
        cagri = {'type': 'function_call', 'id': 'f1', 'name': 'exec', 'arguments': '{}'}
        self.s.yanitlar.append((200, sc.tamam_olaylari(ogeler=[cagri]), 'text/event-stream'))
        self.assertEqual(self.tur(), 'arac_olayi')
        ws = {'type': 'web_search_call', 'id': 'w1', 'status': 'completed', 'action': {'type': 'search', 'query': 'q'}}
        self.s.yanitlar.append((200, sc.tamam_olaylari(ogeler=[ws]), 'text/event-stream'))
        self.assertEqual(self.tur(), 'arac_olayi')  # web=False iken arama da yok
        bilinmeyen = {**ws, 'action': {'type': 'download_file', 'url': 'https://x'}}
        self.s.yanitlar.append((200, sc.tamam_olaylari(ogeler=[bilinmeyen]), 'text/event-stream'))
        self.assertEqual(self.tur(web=True), 'arac_olayi')
        acma = {**ws, 'action': {'type': 'open_page', 'url': 'https://x'}}
        self.s.yanitlar.append((200, sc.tamam_olaylari(ogeler=[acma]), 'text/event-stream'))
        self.assertEqual(self.tur(), 'arac_olayi')  # web=False iken sayfa açma da yok
        for eylem in ({'type': 'open_page', 'url': 'https://x'}, {'type': 'find_in_page', 'url': 'https://x', 'pattern': 'p'}):
            mesaj0 = {'type': 'message', 'id': 'm0', 'role': 'assistant',
                      'content': [{'type': 'output_text', 'text': '{"cevap_ver": false, "cevap": ""}'}]}
            self.s.yanitlar.append((200, sc.tamam_olaylari(ogeler=[{**ws, 'action': eylem}, mesaj0]), 'text/event-stream'))
            self.assertEqual(json.loads(self.cagir(web=True)[0])['cevap_ver'], False)  # canlı web (sahibin kararı)
        mesaj = {'type': 'message', 'id': 'm', 'role': 'assistant',
                 'content': [{'type': 'output_text', 'text': '{"cevap_ver": false, "cevap": ""}'}]}
        self.s.yanitlar.append((200, sc.tamam_olaylari(ogeler=[ws, mesaj]), 'text/event-stream'))
        self.assertEqual(json.loads(self.cagir(web=True)[0])['cevap_ver'], False)

    def test_zaman_asimi(self):
        def yavas(h):
            h.send_response(200)
            h.send_header('Content-Type', 'text/event-stream')
            h.send_header('Content-Length', '100000')
            h.end_headers()
            h.wfile.write(b'data: {"type":"response.created"}\n\n')
            h.wfile.flush()
            time.sleep(3)
        self.s.yanitlar.append(yavas)
        t0 = time.monotonic()
        self.assertEqual(self.tur(zaman_asimi=1), 'zaman_asimi')
        self.assertLess(time.monotonic() - t0, 3)

    def test_kota_gecis_yok_ve_bekleme(self):
        self.s.yanitlar.append((429, b'{"error":{"code":"subscription_sharing_usage_limit_exceeded"}}',
                                'application/json'))
        self.assertEqual(self.tur(), 'kota')
        n = len(self.s.istekler)
        self.assertEqual(self.tur(), 'kota')  # 10 dk bekleme: yeni istek yok
        self.assertEqual(len(self.s.istekler), n)
        self.assertEqual(stat.S_IMODE((self.k / 'kota-bekle.json').stat().st_mode), 0o600)

    def test_akista_kota(self):
        self.s.yanitlar.append((200, sc.sse({'type': 'response.created'}, {
            'type': 'response.failed', 'response': {'error': {'code': 'subscription_sharing_usage_limit_exceeded'}}}),
            'text/event-stream'))
        self.assertEqual(self.tur(), 'kota')

    def test_cevapci_kotada_websiz_yeniden_denemez_ve_saglayici_degismez(self):
        self.s.yanitlar.append((429, b'{"error":{"code":"subscription_sharing_usage_limit_exceeded"}}',
                                'application/json'))
        baglam = {'soran': 'Ali', 'soru': '@bot soru?', 'yanitlanan_gonderen': '', 'yanitlanan_mesaj': '',
                  'son_mesajlar': []}
        self.y.durum.mkdir(mode=0o700)
        with self.assertRaises(Hata) as c:
            cevapci.model_cevabi(baglam, {}, SIMDI, 'gpt-6.2-sol', 'chatgpt', self.y, calistirma, Temizle(), web=True)
        self.assertEqual(c.exception.tur, 'kota')
        self.assertEqual(len(self.s.yanit_govdeleri), 1)  # web'siz ikinci deneme yok

    def test_sohbet_kotada_yeniden_denemez(self):
        self.s.yanitlar.append((429, b'{"error":{"code":"subscription_sharing_usage_limit_exceeded"}}',
                                'application/json'))
        with self.assertRaises(sohbet.ModelHatasi) as c:
            sohbet.model_karari(lambda w: 'istem', 'gonder', 'gpt-6.2-sol', 'chatgpt', self.y, calistirma, web=True)
        self.assertEqual(c.exception.tur, 'kota')
        self.assertEqual(len(self.s.yanit_govdeleri), 1)

    def test_hata_mesajlarinda_jeton_yok(self):
        istisnalar = []
        for yanit in [(500, b'{"error":{"code":"x","message":"ERISIM-1"}}', 'application/json'),
                      (200, b'data: {bozuk\n\n', 'text/event-stream')]:
            self.s.yanitlar.append(yanit)
            try:
                self.cagir()
            except ayiklayici.ModelHatasi as e:
                istisnalar.append(e)
        self.s.yenileme_hatasi = (400, {'error': 'invalid_grant'})
        self.kayit_yaz(expires_at=time.time() - 10)
        gizli = self.gizliler()
        try:
            self.cagir()
        except ayiklayici.ModelHatasi as e:
            istisnalar.append(e)
        self.assertEqual([e.tur for e in istisnalar], ['http_500', 'zarf', 'giris_gerekli'])
        for e in istisnalar:
            metin = str(e) + repr(e) + repr(e.args) + repr(e.__cause__)
            for g in gizli:
                self.assertNotIn(g, metin)


class YenilemeTest(Ek13Temel):
    def setUp(self):
        super().setUp()
        self.giris()
        self.eski = self.kayit()

    def test_suresi_dolunca_yenilenir_ve_doner(self):
        self.kayit_yaz(expires_at=time.time() + 30)
        self.cagir()
        t = [t for t in self.s.token_istekleri if t['grant_type'] == 'refresh_token']
        self.assertEqual(len(t), 1)
        self.assertEqual(t[0]['client_id'], sc.ISTEMCI)
        self.assertEqual(t[0]['refresh_token'], self.eski['refresh_token'])
        self.assertEqual(t[0]['resource'], 'https://api.openai.com/v1')
        self.assertNotIn('scope', t[0])
        k = self.kayit()
        self.assertNotEqual(k['refresh_token'], self.eski['refresh_token'])  # rotasyon saklandı
        self.assertNotEqual(k['access_token'], self.eski['access_token'])
        self.assertGreater(k['expires_at'], time.time() + 3000)
        self.assertNotIn('bekleyen', k)
        self.assertEqual(stat.S_IMODE((self.k / 'baglanti.json').stat().st_mode), 0o600)
        self.cagir()  # taze jeton: ikinci yenileme yok
        self.assertEqual(len([t for t in self.s.token_istekleri if t['grant_type'] == 'refresh_token']), 1)

    def test_id_tokensiz_yenileme(self):
        self.s.yenileme_id_token = False
        self.kayit_yaz(expires_at=time.time() - 1)
        self.cagir()
        self.assertEqual(self.kayit()['id_token'], self.eski['id_token'])

    def test_kalici_yenileme_hatasi_jetonlari_siler_kaydi_korur(self):
        for kod in ('invalid_grant', 'refresh_token_reused'):
            self.giris()
            self.s.yenileme_hatasi = (400, {'error': kod})
            self.kayit_yaz(expires_at=time.time() - 1)
            self.assertEqual(self.tur(), 'giris_gerekli')
            k = self.kayit()
            self.assertEqual((k['durum'], k['client_id'], k['subject']), ('yeniden_giris', sc.ISTEMCI, sc.SUB))
            for a in ('access_token', 'refresh_token', 'id_token'):
                self.assertNotIn(a, k)
            self.s.yenileme_hatasi = None

    def test_gecici_hata_gecerli_jetonla_devam(self):
        self.s.yenileme_hatasi = (503, {'detail': 'x'})
        self.kayit_yaz(expires_at=time.time() + 60)  # yenileme payı içinde ama geçerli
        self.cagir()
        self.assertEqual(self.kayit()['refresh_token'], self.eski['refresh_token'])
        self.kayit_yaz(expires_at=time.time() - 1)
        self.assertEqual(self.tur(), 'http_503')
        self.assertEqual(self.kayit()['refresh_token'], self.eski['refresh_token'])  # silinmedi

    def test_farkli_hesap_kimligi_reddedilir(self):
        self.s.yenileme_sub = 'baska-kisi'
        self.kayit_yaz(expires_at=time.time() - 1)
        self.assertEqual(self.tur(), 'giris_gerekli')
        self.assertNotIn('refresh_token', self.kayit())

    def test_bekleyen_rotasyon_dogrulanamazsa_kullanilmaz_sonra_tamamlanir(self):
        self.kayit_yaz(expires_at=time.time() - 1)
        gercek = chatgpt.kimlik_dogrula
        with patch.object(chatgpt, 'kimlik_dogrula',
                          side_effect=chatgpt.GirisHatasi('kimlik_servisi', gecici=True)):
            self.assertEqual(self.tur(), 'kimlik_dogrulanamadi')
        k = self.kayit()
        self.assertIn('bekleyen', k)  # yeni (dönmüş) jeton diske yazıldı
        yeni_yenileme = k['bekleyen']['refresh_token']
        with patch.object(chatgpt, 'kimlik_dogrula', side_effect=gercek):
            self.cagir()
        k = self.kayit()
        self.assertNotIn('bekleyen', k)
        self.assertEqual(k['refresh_token'], yeni_yenileme)
        self.assertEqual(len([t for t in self.s.token_istekleri if t['grant_type'] == 'refresh_token']), 1)

    def test_baska_surec_yenilediyse_tekrar_yenilemez(self):
        self.kayit_yaz(expires_at=time.time() - 1)
        k = self.kayit()
        with chatgpt._kilit(self.k):
            pass
        # başka süreç kilit altında yeniledi: erişim değişti → zorla çağrısı mevcut jetonu döndürür
        self.kayit_yaz(access_token='ERISIM-baska', expires_at=time.time() + 3600)
        import requests
        with requests.Session() as ot:
            j = chatgpt.erisim_jetonu(self.y, self.sag, ot, zorla=True, kullanilan=k['access_token'])
        self.assertEqual(j, 'ERISIM-baska')
        self.assertEqual([t for t in self.s.token_istekleri if t['grant_type'] == 'refresh_token'], [])


class KayitVeOlcumTest(Ek13Temel):
    def test_en_erken_yenileme_utc(self):
        self.assertEqual(chatgpt._zaman_damgasi('2026-12-01T00:00:00Z'), 1796083200.0)
        self.assertEqual(chatgpt._zaman_damgasi(1796083200), 1796083200.0)
        self.assertIsNone(chatgpt._zaman_damgasi('dün'))

    def test_adaptor_kayitli_ve_secilebilir(self):
        self.assertIs(ayiklayici.ADAPTORLER['chatgpt'], chatgpt.chatgpt)
        self.assertEqual(ayiklayici.secenekler({'ayiklayici': {'model': 'gpt-6.2-sol', 'yol': 'chatgpt'}}),
                         ('gpt-6.2-sol', 'chatgpt'))

    def test_hiz_olcum_giris_yokken_temiz_cikar(self):
        m = _yukle('hiz_olcum')
        satirlar = []
        kod = m.main([], gizli=self.kok / 'gizli', runner=calistirma, yaz=satirlar.append)
        self.assertEqual(kod, 3)
        self.assertEqual(len(satirlar), 1)
        self.assertTrue(satirlar[0].startswith('HATA giris_gerekli'))
        self.assertEqual(self.s.istekler, [])

    def test_hiz_olcum_yalniz_sure_ve_basari(self):
        m = _yukle('hiz_olcum')
        self.giris()
        metin = '{"cevap_ver": true, "cevap": "GIZLI-CEVAP-METNI"}'

        def sahte_adaptor(prompt, model, yollar, runner, **kw):
            if 'resim' in kw:
                raise AssertionError
            return ('{"cevap": "GIZLI-CEVAP-METNI"}' if 'hız ölçümü' in prompt else metin), model

        sayac = iter(range(1000))
        satirlar = []
        with patch.dict(ayiklayici.ADAPTORLER, {'codex': sahte_adaptor, 'claude-code': sahte_adaptor}):
            self.s.yanitlar = [(200, sc.tamam_olaylari('{"cevap": "GIZLI-CEVAP-METNI"}' if i % 2 == 0 else metin),
                                'text/event-stream') for i in range(4)]
            g = self.kok / 'gizli'
            y = Yollar(self.kok / 'olc', g)
            y.durum.mkdir(mode=0o700)
            sonuc = m.olc(['chatgpt', 'codex', 'claude-code'], 2, y, calistirma, yaz=satirlar.append,
                          saat=lambda: next(sayac) * 0.5)
        self.assertEqual(len(sonuc), 12)
        self.assertTrue(all(s['basari'] for s in sonuc), satirlar)
        ozet = [s for s in satirlar if s.startswith('OZET')]
        self.assertEqual(len(ozet), 6)
        self.assertIn('OZET adaptor=chatgpt model=gpt-6.2-sol vaka=kisa basari=2/2 medyan_sn=0.50 min_sn=0.50 '
                      'max_sn=0.50', ozet)
        self.assertNotIn('GIZLI-CEVAP-METNI', '\n'.join(satirlar))


if __name__ == '__main__':
    unittest.main()
