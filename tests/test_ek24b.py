import unittest

from igbot import resimler

CDN = 'https://instagram.fsof11-1.fna.fbcdn.net/v/t1/{}.jpg'


def eleman(adaylar):
    return {'xma_layout_type': 9, 'target_url': 'instagram://media_viewer//x',
            'image_versions2': {'candidates': [{'width': w, 'height': h, 'url': CDN.format(i)} for i, (w, h) in enumerate(adaylar)]}}


class Ek24b(unittest.TestCase):
    def test_yalniz_tam_boy_aday_varsa_yine_okunur(self):
        item = {'item_type': 'generic_xma', 'item_id': '9', 'generic_xma': [eleman([(2480, 3307)]), eleman([(2480, 3307)])]}
        kaynak = list(resimler.kaynaklar(item, '9'))
        self.assertEqual([k.mesaj_id for k in kaynak], ['9_0', '9_1'])
        self.assertTrue(all(k.url for k in kaynak))

    def test_kucuk_aday_varsa_o_secilir(self):
        item = {'item_type': 'generic_xma', 'item_id': '9', 'generic_xma': [eleman([(2480, 3307), (1080, 1440), (640, 853)])]}
        self.assertEqual(next(resimler.kaynaklar(item, '9')).url, CDN.format(1))

    def test_piksel_siniri_asan_tek_aday_okunmaz(self):
        item = {'item_type': 'generic_xma', 'item_id': '9', 'generic_xma': [eleman([(6000, 6000)])]}
        self.assertEqual(list(resimler.kaynaklar(item, '9')), [])

    def test_tek_fotograf_davranisi_degismez(self):
        item = {'item_type': 'media', 'item_id': '5', 'media': {'media_type': 1, 'image_versions2': {'candidates': [
            {'width': 2480, 'height': 3307, 'url': CDN.format(0)}]}}}
        self.assertEqual(list(resimler.kaynaklar(item, '5')), [])


if __name__ == '__main__':
    unittest.main()
