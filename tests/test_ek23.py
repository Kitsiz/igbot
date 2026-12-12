import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as Nesne
from unittest import mock
import json

from igbot import ayiklayici
from igbot.depolama import Yollar, json_yaz


class Ek23(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.kok = Path(self.tmp.name)
        self.cagrilar = []
        sonuc = {'is_error': False, 'result': 'ok', 'modelUsage': {'m1': {}}}
        self.runner = lambda cmd, **kw: (self.cagrilar.append((cmd, kw)), Nesne(returncode=0, stdout=json.dumps(sonuc)))[1]

    def tearDown(self):
        self.tmp.cleanup()

    def yollar(self, alt):
        y = Yollar(self.kok / alt, self.kok / 'gizli')
        y.durum.mkdir(parents=True, exist_ok=True)
        json_yaz(y.config, {'cevapci': {'model': 'm1', 'onbellek_ttl': '1h'}})
        return y

    def test_claude_md_her_cagrida_kapali(self):
        y = self.yollar('durum')
        ayiklayici.claude_code('p', 'm1', y, self.runner)
        env = self.cagrilar[-1][1]['env']
        self.assertEqual(env['CLAUDE_CODE_DISABLE_CLAUDE_MDS'], '1')
        self.assertEqual(env['CLAUDE_CODE_TOTAL_TOKENS_REMINDER'], 'off')
        self.assertEqual(env['CLAUDE_CODE_PROMPT_CACHE_TTL'], '1h')

    def test_git_disinda_dizin_degismez(self):
        y = self.yollar('durum')
        ayiklayici.claude_code('p', 'm1', y, self.runner)
        self.assertEqual(self.cagrilar[-1][1]['cwd'], y.durum / 'cc-bos')

    def test_git_icindeyse_git_disi_dizin(self):
        (self.kok / 'depo' / '.git').mkdir(parents=True)
        y = self.yollar('depo/durum')
        ev = self.kok / 'ev'
        with mock.patch.object(ayiklayici.Path, 'home', return_value=ev):
            ayiklayici.claude_code('p', 'm1', y, self.runner)
        cwd = self.cagrilar[-1][1]['cwd']
        self.assertNotEqual(cwd, y.durum / 'cc-bos')
        self.assertTrue(str(cwd).startswith(str(ev)))
        self.assertFalse(ayiklayici._git_icinde(cwd))
        self.assertTrue(cwd.is_dir())


if __name__ == '__main__':
    unittest.main()
