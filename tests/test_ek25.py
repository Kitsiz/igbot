import json
import unittest
from types import SimpleNamespace as Nesne

from igbot import ayiklayici, cevapci


class Ek25(unittest.TestCase):
    def cagir(self, fotograflar):
        alinan = {}

        def adaptor(prompt, model, yollar, runner, *, sema, zaman_asimi, **ek):
            alinan['sema'] = sema
            return json.dumps({'cevap_ver': True, 'cevap': 'ok'}), model

        eski = ayiklayici.ADAPTORLER['claude-code']
        ayiklayici.ADAPTORLER['claude-code'] = adaptor
        try:
            cevapci._tek_cevap('p', 'm1', 'claude-code', None, None, lambda x: x, fotograflar, [], False, 10)
        finally:
            ayiklayici.ADAPTORLER['claude-code'] = eski
        return alinan['sema']

    def test_resimli_ve_resimsiz_sema_ayni(self):
        resim = Nesne(mesaj_id='7', jpeg=b'x', ana_id='')
        self.assertEqual(self.cagir(()), self.cagir((resim,)))
        self.assertIn('resim_ozetleri', self.cagir(())['properties'])
        self.assertIn('resim_ozetleri', self.cagir(())['required'])  # Ek 26: zorunlu


if __name__ == '__main__':
    unittest.main()
