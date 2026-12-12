"""Ek 12: Codex CLI adaptörü (araçsız, oturumsuz) testleri. Gerçek codex ÇALIŞTIRILMAZ (sahte runner)."""
import json
import os
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as Nesne
from unittest.mock import patch

from igbot import ayiklayici, cevapci, codex, grup_hafiza, sohbet
from igbot.depolama import Hata
from igbot.resimler import Resim
from tests.sahte import SIMDI


def olaylar(*ogeler, bitti=True, ek=()):
    satirlar = [{'type': 'thread.started', 'thread_id': 't'}, {'type': 'turn.started'}, *ek]
    satirlar += [{'type': 'item.completed', 'item': {'id': f'i{n}', 'type': t, **({'text': 'x'} if t else {})}}
                 for n, t in enumerate(ogeler)]
    if bitti:
        satirlar.append({'type': 'turn.completed', 'usage': {'input_tokens': 10, 'output_tokens': 2}})
    return '\n'.join(json.dumps(s) for s in satirlar) + '\n'


class SahteRunner:
    """codex exec taklidi: `-o` dosyasına son mesajı yazar; çağrı anındaki geçici evi kaydeder."""

    def __init__(self, son='{"cevap_ver": true, "cevap": "tamam"}', stdout=None, rc=0, hata=None):
        self.son, self.stdout, self.rc, self.hata = son, stdout, rc, hata
        self.cagrilar = []

    def __call__(self, cmd, **kw):
        ev = Path(kw['env']['CODEX_HOME'])
        kayit = {'cmd': cmd, 'kw': kw, 'ev': ev,
                 'ev_dosyalari': {str(p.relative_to(ev)): (p.is_symlink(), stat.S_IMODE(os.lstat(p).st_mode))
                                  for p in ev.rglob('*')},
                 'sema': json.loads((ev / 'sema.json').read_text()) if (ev / 'sema.json').exists() else None,
                 'resimler': {p.name: p.read_bytes() for p in (ev / 'girdi').glob('*')} if (ev / 'girdi').exists()
                 else {}}
        self.cagrilar.append(kayit)
        if self.hata:
            raise self.hata
        if self.son is not None:
            Path(cmd[cmd.index('-o') + 1]).write_text(self.son, encoding='utf-8')
        return Nesne(returncode=self.rc, stdout=olaylar('agent_message') if self.stdout is None else self.stdout,
                     stderr='')


class Ek12Temel(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.kok = Path(tmp.name)
        self.y = Nesne(durum=self.kok / 'durum')
        self.kaynak = self.kok / 'codex-kaynak'
        self.kaynak.mkdir()
        (self.kaynak / 'auth.json').write_text('{"sahte": true}')
        (self.kaynak / 'auth.lock').write_text('')
        p = patch.object(codex, 'CODEX_KAYNAK', self.kaynak)
        p.start()
        self.addCleanup(p.stop)

    def evler(self):
        return list(self.y.durum.glob('cx-ev-*')) if self.y.durum.exists() else []


class KomutSatiriTest(Ek12Temel):
    def test_her_cagrida_ephemeral_sema_ve_tum_kapatma_bayraklari(self):
        for web in (False, True):
            r = SahteRunner()
            codex.codex('istem', 'gpt-6.2-sol', self.y, r, sema=cevapci.cevap_semasi(), web=web, zaman_asimi=9)
            cmd = r.cagrilar[0]['cmd']
            self.assertEqual(cmd[:2], [str(codex.CODEX), 'exec'])
            for bayrak in ('--ephemeral', '--skip-git-repo-check', '--ignore-user-config', '--ignore-rules', '--json'):
                self.assertIn(bayrak, cmd)
            self.assertEqual(cmd[cmd.index('-m') + 1], 'gpt-6.2-sol')
            self.assertEqual(cmd[cmd.index('-s') + 1], 'read-only')
            self.assertEqual(Path(cmd[cmd.index('-C') + 1]), self.y.durum / 'cx-bos')
            self.assertIn('--output-schema', cmd)
            kapali = {cmd[i + 1] for i, a in enumerate(cmd) if a == '--disable'}
            self.assertEqual(kapali, set(codex.KAPALI_OZELLIKLER))
            for ozellik in ('shell_tool', 'unified_exec', 'code_mode_host', 'view_image', 'plugins', 'apps',
                            'multi_agent_v2', 'browser_use', 'computer_use', 'image_generation', 'hooks'):
                self.assertIn(ozellik, kapali)
            ayar = [cmd[i + 1] for i, a in enumerate(cmd) if a == '-c']
            for kv in ('agents.enabled=false', 'mcp_servers={}', 'skills.bundled.enabled=false',
                       'skills.include_instructions=false', 'tools.experimental_request_user_input={enabled=false}',
                       'project_doc_max_bytes=0', 'history.persistence="none"', 'include_environment_context=false',
                       'approval_policy="never"'):
                self.assertIn(kv, ayar)
            self.assertIn('web_search="cached"' if web else 'web_search="disabled"', ayar)
            self.assertNotIn('web_search="live"', ayar)
            self.assertTrue(any(a.startswith('model_catalog_json=') for a in ayar))
            self.assertEqual(r.cagrilar[0]['kw']['timeout'], 9)
            self.assertEqual(r.cagrilar[0]['kw']['input'], 'istem')
            self.assertNotIn('-', cmd[2:])  # istem yalnız stdin'den

    def test_web_yalniz_true_iken_acik(self):
        for web in (False, None, 1, 'evet'):
            r = SahteRunner()
            codex.codex('p', 'm', self.y, r, web=web)
            self.assertIn('web_search="disabled"', r.cagrilar[0]['cmd'])

    def test_katalogda_arac_yok(self):
        k = codex._katalog('gpt-6.2-sol')['models'][0]
        self.assertEqual(k['shell_type'], 'disabled')
        self.assertEqual(k['experimental_supported_tools'], [])
        for anahtar in ('tool_mode', 'apply_patch_tool_type', 'multi_agent_version', 'supports_search_tool',
                        'web_search_provider'):
            self.assertNotIn(anahtar, k)
        self.assertEqual(k['base_instructions'], codex.TALIMAT)

    def test_gecici_ev_yalniz_auth_bagi_ve_silinir_ortam_temiz(self):
        r = SahteRunner()
        with patch.dict(os.environ, {'OPENAI_API_KEY': 'sahte-anahtar', 'CODEX_HOME': '/yanlis'}):
            codex.codex('p', 'm', self.y, r, sema={'type': 'object', 'properties': {}, 'required': []})
        c = r.cagrilar[0]
        self.assertEqual(c['kw']['env']['CODEX_HOME'], str(c['ev']))
        self.assertNotIn('OPENAI_API_KEY', c['kw']['env'])
        self.assertEqual(stat.S_IMODE(os.stat(self.y.durum).st_mode), 0o700)
        self.assertEqual(c['ev_dosyalari']['auth.json'][0], True)
        self.assertEqual(os.readlink(c['ev'] / 'auth.json') if c['ev'].exists() else None, None)
        self.assertEqual(set(c['ev_dosyalari']), {'auth.json', 'auth.lock', 'katalog.json', 'talimat.md', 'sema.json'})
        for ad in ('katalog.json', 'talimat.md', 'sema.json'):
            self.assertEqual(c['ev_dosyalari'][ad], (False, 0o600))
        self.assertEqual(self.evler(), [])
        self.assertEqual(list((self.y.durum / 'cx-bos').iterdir()), [])
        self.assertEqual((self.kaynak / 'auth.json').read_text(), '{"sahte": true}')

    def test_giris_yoksa_calistirmaz(self):
        (self.kaynak / 'auth.json').unlink()
        r = SahteRunner()
        with self.assertRaises(ayiklayici.ModelHatasi) as h:
            codex.codex('p', 'm', self.y, r)
        self.assertEqual(h.exception.tur, 'giris_yok')
        self.assertEqual(r.cagrilar, [])
        self.assertEqual(self.evler(), [])

    def test_calisma_dizini_bos_degilse_hata(self):
        (self.y.durum / 'cx-bos').mkdir(parents=True)
        (self.y.durum / 'cx-bos' / 'x').write_text('x')
        with self.assertRaises(Hata):
            codex.codex('p', 'm', self.y, SahteRunner())

    def test_gecersiz_model_adi(self):
        with self.assertRaises(ayiklayici.ModelHatasi):
            codex.codex('p', '-c=x', self.y, SahteRunner())

    def test_eski_artik_evler_temizlenir(self):
        self.y.durum.mkdir(mode=0o700)
        eski = self.y.durum / 'cx-ev-eski'
        eski.mkdir()
        os.utime(eski, (1, 1))
        yeni = self.y.durum / 'cx-ev-yeni'
        yeni.mkdir()
        codex.codex('p', 'm', self.y, SahteRunner())
        self.assertFalse(eski.exists())
        self.assertTrue(yeni.exists())


class ResimTest(Ek12Temel):
    def test_resimler_600_gecici_dosya_sonda_i_bayragi_ve_silinir(self):
        r = SahteRunner()
        resimler = [Resim('m1', b'\xff\xd8bir'), Resim('m2', b'\xff\xd8iki')]
        codex.codex('soru', 'm', self.y, r, resimler=resimler)
        c = r.cagrilar[0]
        self.assertEqual(c['resimler'], {'1.jpg': b'\xff\xd8bir', '2.jpg': b'\xff\xd8iki'})
        self.assertEqual(c['ev_dosyalari']['girdi'][1], 0o700)
        self.assertEqual(c['ev_dosyalari']['girdi/1.jpg'], (False, 0o600))
        cmd = c['cmd']
        self.assertEqual(cmd[-4:], ['-i', str(c['ev'] / 'girdi' / '1.jpg'), '-i', str(c['ev'] / 'girdi' / '2.jpg')])
        self.assertIn('resim mesaj_id=m1', c['kw']['input'])
        self.assertIn('resim mesaj_id=m2', c['kw']['input'])
        self.assertFalse(c['ev'].exists())

    def test_hata_ve_zaman_asiminda_da_resimler_silinir(self):
        for runner in (SahteRunner(hata=subprocess.TimeoutExpired('codex', 1)), SahteRunner(rc=1),
                       SahteRunner(son='bozuk')):
            with self.assertRaises((subprocess.TimeoutExpired, ValueError)):
                codex.codex('p', 'm', self.y, runner, resimler=[Resim('m1', b'x')], sema=cevapci.cevap_semasi())
            self.assertFalse(runner.cagrilar[0]['ev'].exists())
            self.assertEqual(self.evler(), [])


class HataTuruTest(Ek12Temel):
    def tur(self, runner, **kw):
        with self.assertRaises(Exception) as h:
            codex.codex('p', 'm', self.y, runner, sema=cevapci.cevap_semasi(), **kw)
        return ayiklayici.hata_turu(h.exception)

    def test_icerksiz_hata_turleri(self):
        self.assertEqual(self.tur(SahteRunner(hata=subprocess.TimeoutExpired('codex', 5))), 'zaman_asimi')
        self.assertEqual(self.tur(SahteRunner(rc=2)), 'cikis_kodu')
        self.assertEqual(self.tur(SahteRunner(son='{"cevap_ver": tru')), 'json')
        self.assertEqual(self.tur(SahteRunner(son=None)), 'sonuc_yok')
        self.assertEqual(self.tur(SahteRunner(stdout='bozuk\n')), 'zarf')
        self.assertEqual(self.tur(SahteRunner(stdout=olaylar('agent_message', bitti=False))), 'hata_sonucu')
        self.assertEqual(self.tur(SahteRunner(stdout=olaylar(ek=[{'type': 'turn.failed', 'error': {}}]))),
                         'hata_sonucu')

    def test_arac_olayi_yaniti_atar(self):
        for oge in ('command_execution', 'file_change', 'mcp_tool_call', 'collab_tool_call', 'todo_list', None):
            self.assertEqual(self.tur(SahteRunner(stdout=olaylar(oge, 'agent_message'))), 'arac_olayi', oge)

    def test_web_aramasi_olayi_yalniz_web_acikken(self):
        self.assertEqual(self.tur(SahteRunner(stdout=olaylar('web_search', 'agent_message'))), 'arac_olayi')
        ham, _ = codex.codex('p', 'm', self.y, SahteRunner(stdout=olaylar('web_search', 'agent_message')),
                             web=True, sema=cevapci.cevap_semasi())
        self.assertEqual(json.loads(ham), {'cevap_ver': True, 'cevap': 'tamam'})

    def web_olayi(self, eylem, cift_id=True):
        satir = ('{"type":"item.completed","item":{"id":"item_0","type":"web_search","id":"ws_1",'
                 f'"query":"q","action":{json.dumps(eylem)}}}}}')
        if not cift_id:
            satir = satir.replace('"id":"ws_1",', '')
        return olaylar('agent_message').replace('{"type": "turn.completed"', satir + '\n{"type": "turn.completed"')

    def test_gercek_codex_cift_id_kabul_yalniz_arama_eylemi(self):
        for eylem in ({'type': 'search', 'query': 'q', 'queries': ['q']}, {'type': 'other'}):
            ham, _ = codex.codex('p', 'm', self.y, SahteRunner(stdout=self.web_olayi(eylem)), web=True,
                                 sema=cevapci.cevap_semasi())
            self.assertEqual(json.loads(ham)['cevap'], 'tamam')
        for eylem in ({'type': 'open_page', 'url': 'https://saldirgan.example/?veri=x'},
                      {'type': 'find_in_page', 'url': 'https://x.example', 'pattern': 'p'}):
            self.assertEqual(self.tur(SahteRunner(stdout=self.web_olayi(eylem)), web=True), 'arac_olayi')

    def test_web_atiflari_temizlenir_yalniz_web_acikken(self):
        son = json.dumps({'cevap_ver': True, 'cevap': 'Real 2-1 yenildi. ([laliga.com](https://www.laliga.com/x?utm_source=openai)) '
                                                    'Ayrıntı [burada](https://a.example/b).'})
        ham, _ = codex.codex('p', 'm', self.y, SahteRunner(son=son), web=True, sema=cevapci.cevap_semasi())
        self.assertEqual(json.loads(ham)['cevap'], 'Real 2-1 yenildi. Ayrıntı burada.')
        ham, _ = codex.codex('p', 'm', self.y, SahteRunner(son=son), sema=cevapci.cevap_semasi())
        self.assertIn('https://', json.loads(ham)['cevap'])  # web'siz: dokunulmaz (cevapci zaten maskeler)

    def test_cift_type_anahtari_reddedilir(self):
        kotu = ('{"type":"item.completed","item":{"id":"i","type":"agent_message","type":"command_execution"}}\n'
                + olaylar('agent_message'))
        self.assertEqual(self.tur(SahteRunner(stdout=kotu)), 'zarf')

    def test_yeniden_baglanma_bildirimi_hata_degil(self):
        stdout = olaylar('error', 'agent_message', ek=[{'type': 'error', 'message': 'Reconnecting... 1/5'}])
        ham, gercek = codex.codex('p', 'm', self.y, SahteRunner(stdout=stdout), sema=cevapci.cevap_semasi())
        self.assertEqual((json.loads(ham)['cevap'], gercek), ('tamam', 'm'))

    def test_kullanim_istege_bagli_doner(self):
        k = {}
        codex.codex('p', 'm', self.y, SahteRunner(), kullanim=k)
        self.assertEqual(k, {'input_tokens': 10, 'output_tokens': 2})


class KatiSemaTest(unittest.TestCase):
    def kati_mi(self, s):
        if isinstance(s, dict):
            if isinstance(s.get('properties'), dict):
                self.assertEqual(set(s['required']), set(s['properties']))
                self.assertIs(s['additionalProperties'], False)
            else:
                self.assertFalse(isinstance(s.get('additionalProperties'), dict), s)
            for v in s.values():
                self.kati_mi(v)
        elif isinstance(s, list):
            for v in s:
                self.kati_mi(v)

    def test_bot_semalari_katiya_doner(self):
        for s in (cevapci.cevap_semasi(), cevapci.cevap_semasi(resimli=True, hafizali=True), grup_hafiza.OZET_SEMASI,
                  sohbet.sema('katil'), sohbet.sema('gonder')):
            self.kati_mi(codex.kati_sema(s))

    def test_geri_cevirme_harita_ve_bos_alanlar(self):
        s = cevapci.cevap_semasi(resimli=True, hafizali=True)
        k = codex.kati_sema(s)
        self.assertEqual(k['properties']['resim_ozetleri']['type'], 'array')  # Ek 26: zorunlu, null değil
        self.assertEqual(k['properties']['hafiza_ekle']['type'], ['array', 'null'])
        gelen = {'cevap_ver': True, 'cevap': 'x', 'resim_ozetleri': [{'anahtar': 'm1', 'deger': 'ozet'}],
                 'hafiza_ekle': None}
        self.assertEqual(codex.geri_cevir(gelen, s), {'cevap_ver': True, 'cevap': 'x', 'resim_ozetleri': {'m1': 'ozet'}})
        # Ek 26: resim_ozetleri zorunlu; boş liste boş haritaya döner.
        self.assertEqual(codex.geri_cevir({'cevap_ver': False, 'cevap': '', 'resim_ozetleri': [],
                                           'hafiza_ekle': None}, s), {'cevap_ver': False, 'cevap': '', 'resim_ozetleri': {}})
        with self.assertRaises(ValueError):
            codex.geri_cevir({'cevap_ver': True, 'cevap': 'x', 'resim_ozetleri': [{'anahtar': 1, 'deger': 'y'}]}, s)
        # Zorunlu alan null ise dokunulmaz: üst katmandaki biçim denetimi reddeder.
        self.assertEqual(codex.geri_cevir({'cevap_ver': None, 'cevap': 'x'}, s), {'cevap_ver': None, 'cevap': 'x'})

    def test_ozgun_sema_degismez(self):
        s = cevapci.cevap_semasi(resimli=True)
        once = json.dumps(s, sort_keys=True)
        codex.kati_sema(s)
        self.assertEqual(json.dumps(s, sort_keys=True), once)


class EntegrasyonTest(Ek12Temel):
    def test_adaptor_kayitli_ve_secilebilir(self):
        self.assertIs(ayiklayici.ADAPTORLER['codex'], codex.codex)
        self.assertIs(ayiklayici.ADAPTORLER['claude-code'], ayiklayici.claude_code)
        self.assertEqual(ayiklayici.secenekler({'ayiklayici': {'model': 'gpt-6.2-sol', 'yol': 'codex'}}),
                         ('gpt-6.2-sol', 'codex'))
        self.assertEqual(ayiklayici.secenekler({}), ('claude-sonnet-5-5', 'claude-code'))

    def test_cevapci_model_cevabi_codex_yolu_resim_ozeti_ile(self):
        son = json.dumps({'cevap_ver': True, 'cevap': 'Sınav 2 Aralık 10:00.',
                          'resim_ozetleri': [{'anahtar': 'm9', 'deger': 'duyuru: sınav 2 Aralık'}]})
        r = SahteRunner(son=son)
        y = Nesne(durum=self.y.durum, cevapci_durum=self.kok / 'durum' / 'cevapci-durum.json')
        ozetler = {}
        met, gercek = cevapci.model_cevabi({'soru': 'sınav ne zaman?', 'son_mesajlar': []}, {}, SIMDI,
                                           'gpt-6.2-sol', 'codex', y, r, lambda s: s,
                                           fotograflar=[Resim('m9', b'jpeg')], resim_ozetleri=ozetler)
        self.assertEqual((met, gercek), ('Sınav 2 Aralık 10:00.', 'gpt-6.2-sol'))
        self.assertEqual(ozetler, {'m9': 'duyuru: sınav 2 Aralık'})
        self.assertEqual(r.cagrilar[0]['sema']['properties']['resim_ozetleri']['type'], 'array')  # Ek 26: zorunlu

    def test_cevapci_web_bozuksa_websiz_yeniden_dener(self):
        class Iki(SahteRunner):
            def __call__(self, cmd, **kw):
                if not self.cagrilar:
                    self.stdout = olaylar('command_execution', 'agent_message')
                else:
                    self.stdout = None
                return super().__call__(cmd, **kw)

        r = Iki()
        y = Nesne(durum=self.y.durum, cevapci_durum=self.kok / 'durum' / 'cevapci-durum.json')
        met, _ = cevapci.model_cevabi({'soru': 'maç kaç kaç?', 'son_mesajlar': []}, {}, SIMDI, 'gpt-6.2-sol',
                                      'codex', y, r, lambda s: s, web=True)
        self.assertEqual(met, 'tamam')
        self.assertIn('web_search="cached"', r.cagrilar[0]['cmd'])
        self.assertIn('web_search="disabled"', r.cagrilar[1]['cmd'])

    def test_sohbet_ve_grup_hafizasi_codex_yolu(self):
        r = SahteRunner(son=json.dumps({'katil': True, 'mesaj': 'selam'}))
        self.assertEqual(sohbet.model_karari(lambda w: 'p', 'katil', 'gpt-6.2-sol', 'codex', self.y, r),
                         (True, 'selam'))
        r = SahteRunner(son=json.dumps({'ekle': [], 'guncelle': [], 'sil': []}))
        veri, gercek = grup_hafiza._model_ozeti([], [], SIMDI, 'gpt-6.2-sol', 'codex', self.y, r)
        self.assertEqual((veri, gercek), ({'ekle': [], 'guncelle': [], 'sil': []}, 'gpt-6.2-sol'))


if __name__ == '__main__':
    unittest.main()
