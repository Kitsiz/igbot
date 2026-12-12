"""Ek 20: istem önbelleği (sabit kısım sistem istemine, değişen kısım kullanıcı mesajına). Model sahte; canlı config/dosya yok."""
import hashlib
import inspect
import json
import random
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace as Nesne
from unittest.mock import patch

from igbot import ayiklayici, cevapci, chatgpt, codex, grup_hafiza, gun_baglami, kisi_kart, okul_bilgi, sohbet
from igbot.depolama import Yollar, dizin, json_yaz
from igbot.mesajlar import iso
from tests.sahte import SIMDI

BILGI = {'etkinlikler': [{'tarih': '2026-12-20', 'ders': 'WEBP', 'baslik': 'Sınav'}], 'duyurular': [{'ozet': 'Duyuru A'}]}
PROGRAM = 'Pazartesi 10:00 WEBP (oda 2101)'


def setUpModule():
    # karakter() canlı config'teki ozel_hitaplar'ı okur; testler canlı yapılandırmaya bağlı olmasın.
    p = patch.object(cevapci, 'ozel_hitaplar', lambda *a, **k: {})
    p.start()
    unittest.addModuleCleanup(p.stop)


def kayit(i, eklendi=None, metin=None):
    return {'id': f'id{i:03d}', 'metin': metin or f'Plan {i}', 'tur': 'plan' if i % 2 else 'bilgi', 'tarih': '2026-12-0%d' % (1 + i % 8),
            'gecerlilik': None, 'eklendi': eklendi or iso(SIMDI + timedelta(minutes=i)),
            'guncellendi': iso(SIMDI + timedelta(minutes=i)), 'kaynak_mesaj_idleri': ['m1']}


def kartlar():
    return [{'kullanici': k, 'ad': ad, 'metin': m, 'guncellendi': iso(SIMDI), 'kaynak_mesaj_idleri': []}
            for k, ad, m in (('zeynep', 'Zeynep A', 'Fenerli, CS oynar'), ('aylin_t', 'Aylin Test', 'Lakap: Adoş'),
                             ('berk.k', 'Berk Kaya', 'Berkoş; basket'))]


def baglam(soru, soran='Aylin Test (@aylin_t)', son=('selam',), **ek):
    return dict({'soran': soran, 'soru': soru, 'yanitlanan_gonderen': '', 'yanitlanan_mesaj': '',
                 'son_mesajlar': [{'gonderen': 'X (@x)', 'metin': m, 'saat': '12:00'} for m in son]}, **ek)


def parcali(b, simdi=SIMDI, **kw):
    kw.setdefault('kayitlar', [kayit(i) for i in range(6)])
    kw.setdefault('kartlar', kartlar())
    return cevapci.istem_parcali(b, BILGI, simdi, PROGRAM, **kw)


class SabitKisimTest(unittest.TestCase):
    def test_farkli_soru_soran_saat_mesajla_byte_ayni(self):
        s0, _ = parcali(baglam('okul grubuna bak yeni duyuru var mı'))
        varyantlar = [
            (baglam('Berk ne zaman geliyor?', 'Berk Kaya (@berk.k)', son=('a', 'b', 'c')), SIMDI + timedelta(minutes=7), {}),
            (baglam('hava nasıl', 'Zeynep A (@zeynep)', bota_yanit=True, gunun_mesajlari=[{'m': 'x'}], gunun_ozeti='ö'),
             SIMDI + timedelta(hours=30), {'web': True}),
            (baglam('Plan 3 nedir'), SIMDI - timedelta(days=3), {'okul': {'guncellendi': SIMDI, 'yenilendi': True, 'onbellek': True,
                                                                           'okunamadi': True, 'foto_okunamadi': 2}}),
        ]
        for b, t, kw in varyantlar:
            s, k = parcali(b, t, **kw)
            self.assertEqual(s.encode(), s0.encode())
            self.assertNotEqual(k, '')

    def test_sabit_kisimda_degisen_hicbir_sey_yok(self):
        b = baglam('ÖZEL_SORU_Q7', 'Soran Kisi (@soran_q7)', son=('SON_MESAJ_Z9',), yanitlanan_mesaj='ALINTI_K3')
        t = SIMDI.replace(minute=17, second=42, microsecond=123456)
        s, k = parcali(b, t, web=True, okul={'guncellendi': SIMDI, 'yenilendi': True})
        for parca in ('ÖZEL_SORU_Q7', 'soran_q7', 'SON_MESAJ_Z9', 'ALINTI_K3', '123456', '2026-11-30T15:17', 'okul_notu', 'az önce yeniden okundu',
                      cevapci.WEB_KURALI.strip()[:40], 'grup_mesajlari>\n{'):
            self.assertNotIn(parca, s, parca)
        self.assertNotIn('<grup_mesajlari>\n{', s)

    def test_degisken_kisimda_saat_soru_ve_cagriya_ozel_notlar(self):
        b = baglam('ÖZEL_SORU_Q7', 'Soran Kisi (@soran_q7)', bota_yanit=True)
        t = SIMDI.replace(minute=17, second=42, microsecond=123456)
        _, k = parcali(b, t, web=True, okul={'guncellendi': SIMDI, 'okunamadi': True})
        self.assertTrue(k.startswith('Şu an 2026-11-30T17:17+02:00, Pazartesi (Europe/Athens).'))  # dakika düzeyi, saniye/mikrosaniye yok
        self.assertNotIn('42', k.splitlines()[0])
        for parca in ('ÖZEL_SORU_Q7', '@soran_q7', cevapci.BOTA_YANIT_KURALI.strip(), cevapci.WEB_KURALI.strip(),
                      'Okul grubu şu an okunamadı', '<grup_mesajlari>', cevapci.KULLANICI_SONU):
            self.assertIn(parca, k)
        _, k2 = parcali(baglam('x'), web=False)
        self.assertIn('web’e bakamıyorsun', k2)
        self.assertNotIn(cevapci.WEB_KURALI.strip(), k2)

    def test_icerik_ve_kurallar_ayni_yer_degistirir(self):
        b = baglam('Plan 2?')
        s, k = parcali(b)
        eski = cevapci.istem(b, BILGI, SIMDI, PROGRAM, kayitlar=[kayit(i) for i in range(6)], kartlar=kartlar())
        for parca in (cevapci.karakter(), cevapci.GRUP_MIZAHI, cevapci._KISA_NOTU, cevapci._SON_NOTU, cevapci.KART_KURALI.strip(),
                      ayiklayici.RESIM_KURALI, grup_hafiza.SEMA, grup_hafiza.YASAK, PROGRAM, '<okul_bilgisi>', '<kisi_kartlari>',
                      '<grup_hafizasi>'):
            self.assertIn(parca, s, parca)
            self.assertIn(parca, eski, parca)
        # GRUP_MIZAHI metni değişmedi (sabit karma)
        self.assertEqual(hashlib.md5(cevapci.GRUP_MIZAHI.encode()).hexdigest(), GRUP_MIZAHI_MD5)

    def test_hafiza_kapaliyken_hafiza_ve_kart_bloklari_yok(self):
        s, _ = cevapci.istem_parcali(baglam('x'), BILGI, SIMDI, '', kayitlar=None, kartlar=kartlar())
        self.assertNotIn('<grup_hafizasi>', s)
        self.assertNotIn('<kisi_kartlari>', s)
        self.assertNotIn('hafiza_ekle', s)


class SiralamaTest(unittest.TestCase):
    def test_kayit_sirasi_deterministik_ve_soru_bagimsiz(self):
        kayitlar = [kayit(i) for i in range(30)]
        karisik = list(kayitlar)
        random.Random(5).shuffle(karisik)
        a = grup_hafiza.sabit_blok(kayitlar)
        self.assertEqual(a, grup_hafiza.sabit_blok(karisik))
        self.assertEqual(a, grup_hafiza.sabit_blok(list(reversed(kayitlar))))
        veri = json.loads(a)
        self.assertEqual([v['metin'] for v in veri], [f'Plan {i}' for i in range(30)])  # eklendi sırası
        # eski seçim soruya göre değişir (bu yüzden sabit kısımda kullanılmaz)
        kucuk = [kayit(i, metin='kelime%d ' % i + 'x' * 500) for i in range(40)]
        self.assertNotEqual(grup_hafiza.cevap_blogu(kucuk, 'kelime39'), grup_hafiza.cevap_blogu(kucuk, 'kelime0'))
        self.assertEqual(grup_hafiza.sabit_blok(kucuk), grup_hafiza.sabit_blok(kucuk))

    def test_eklendi_esitse_id_ile_siralar_ve_yeni_kayit_sona_eklenir(self):
        ayni = iso(SIMDI)
        k = [kayit(2, ayni), kayit(1, ayni), kayit(3, ayni)]
        self.assertEqual([v['metin'] for v in json.loads(grup_hafiza.sabit_blok(k))], ['Plan 1', 'Plan 2', 'Plan 3'])
        once = grup_hafiza.sabit_blok([kayit(i) for i in range(5)])
        sonra = grup_hafiza.sabit_blok([kayit(i) for i in range(6)])
        self.assertTrue(sonra.startswith(once[:-1]))  # öncesi ortak: önbellek ön eki bozulmaz

    def test_butce_asilirsa_en_eski_duser_kalanlar_eskiden_yeniye(self):
        k = [kayit(i, metin=f'{i:03d} ' + 'y' * 296) for i in range(200)]
        blok = grup_hafiza.sabit_blok(k)
        self.assertLessEqual(len(blok), grup_hafiza.SABIT_BUTCE)
        veri = json.loads(blok)
        self.assertTrue(veri[-1]['metin'].startswith('199'))
        self.assertEqual([v['metin'][:3] for v in veri], sorted(v['metin'][:3] for v in veri))
        self.assertLess(len(veri), 200)
        self.assertEqual(json.loads(grup_hafiza.sabit_blok(k[:5])), [grup_hafiza._ozet(x) for x in k[:5]])

    def test_kartlar_hepsi_kullanici_sirasinda_soranla_degismez(self):
        s1, _ = parcali(baglam('x', 'Berk Kaya (@berk.k)'))
        s2, _ = parcali(baglam('Zeynep kimdir', 'Aylin Test (@aylin_t)'))
        self.assertEqual(s1, s2)
        blok = s1.split('<kisi_kartlari>\n')[1].split('\n</kisi_kartlari>')[0]
        self.assertEqual([c['kullanici'] for c in json.loads(blok)], ['aylin_t', 'berk.k', 'zeynep'])
        ters, _ = parcali(baglam('x'), kartlar=list(reversed(kartlar())))
        self.assertEqual(ters, s1)

    def test_okul_taze_istegi_sabit_kismi_degistirmez(self):
        s1, _ = parcali(baglam('okul grubuna bak, yeni duyuru var mı?'))
        s2, _ = parcali(baglam('bugün ne yiyelim'))
        self.assertEqual(s1, s2)
        self.assertIn('<kisi_kartlari>', s1)


class EskiIstemTest(unittest.TestCase):
    def test_eski_istem_byte_ayni(self):
        """istem() bu değişiklikten önceki (Ek 19 öncesi git 2efdfc7) çıktıyla birebir aynı (sahte girdilerle)."""
        t = SIMDI.replace(second=5, microsecond=123456)
        cikti = []
        for b in (baglam('x'), baglam('okul grubuna bak', bota_yanit=True, gunun_mesajlari=[])):
            for kw in ({}, {'kayitlar': [kayit(i) for i in range(6)]},
                       {'kayitlar': [kayit(i) for i in range(6)], 'kartlar': kartlar(), 'web': True,
                        'okul': {'guncellendi': SIMDI, 'yenilendi': True}}):
                cikti.append(cevapci.istem(b, BILGI, t, PROGRAM, **kw))
        self.assertEqual(hashlib.md5('\n=====\n'.join(cikti).encode()).hexdigest(), ESKI_ISTEM_MD5)
        self.assertIn('2026-11-30T17:00:05.123456+02:00', cikti[0])  # eski istem hâlâ mikro saniyeli saat taşır


class ClaudeomutuTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.y = Yollar(Path(tmp.name) / 'durum', Path(tmp.name) / 'gizli')
        dizin(self.y.durum)
        dizin(self.y.gizli)
        json_yaz(self.y.config, {'cevapci': {'model': 'm1', 'claude_efor': 'medium'}})
        self.cagrilar = []

    def runner(self, cmd, **kw):
        self.cagrilar.append((cmd, kw))
        sonuc = {'result': '{"cevap_ver": true, "cevap": "tamam"}', 'modelUsage': {'m1': {}}, 'is_error': False,
                 'usage': {'input_tokens': 2, 'cache_read_input_tokens': 123, 'cache_creation_input_tokens': 45, 'output_tokens': 9}}
        return Nesne(returncode=0, stdout=json.dumps(sonuc))

    def test_sistem_argumani_komutta(self):
        sistem = 'SABIT KISIM ' * 2000
        ayiklayici.claude_code('degisen', 'm1', self.y, self.runner, sistem=sistem)
        cmd, kw = self.cagrilar[0]
        self.assertEqual(cmd[cmd.index('--append-system-prompt') + 1], sistem)
        self.assertEqual(kw['input'], 'degisen')  # değişen kısım stdin'de
        self.assertIn('--no-session-persistence', cmd)
        self.assertEqual(cmd[cmd.index('--tools') + 1], '')

    def test_sistem_yoksa_eski_komutla_ayni(self):
        for kw in ({}, {'sistem': None}, {'sistem': ''}):
            self.cagrilar.clear()
            ayiklayici.claude_code('p', 'm1', self.y, self.runner, sema={'type': 'object'}, **kw)
            cmd = self.cagrilar[0][0]
            self.assertNotIn('--append-system-prompt', cmd)
            self.assertEqual(cmd[1:], ['-p', '--model', 'm1', '--tools', '', '--strict-mcp-config', '--no-session-persistence',
                                       '--setting-sources', 'project', '--disable-slash-commands', '--effort', 'medium',
                                       '--json-schema', '{"type":"object"}', '--output-format', 'json'])

    def test_resimli_stream_json_yolunda_da_sistem_var(self):
        from igbot.resimler import Resim
        sonuc = {'type': 'result', 'result': '{"cevap_ver": true, "cevap": "x"}', 'modelUsage': {'m1': {}}, 'is_error': False}
        self.cagrilar.clear()
        runner = lambda cmd, **kw: (self.cagrilar.append((cmd, kw)), Nesne(returncode=0, stdout=json.dumps(sonuc)))[1]
        ayiklayici.claude_code('degisen', 'm1', self.y, runner, resimler=(Resim('7', b'\xff\xd8x'),), sistem='SABIT')
        cmd, kw = self.cagrilar[0]
        self.assertEqual(cmd[cmd.index('--append-system-prompt') + 1], 'SABIT')
        self.assertIn('stream-json', cmd)
        self.assertNotIn('SABIT', kw['input'])
        self.assertIn('degisen', kw['input'])

    def test_onbellek_ttl_yalniz_ayarliysa_ortama_gecer(self):
        json_yaz(self.y.config, {'cevapci': {'model': 'm1'}})
        ayiklayici.claude_code('p', 'm1', self.y, self.runner)
        self.assertNotIn('CLAUDE_CODE_PROMPT_CACHE_TTL', self.cagrilar[-1][1]['env'])  # ayar yok: CLI varsayılanı
        for deger, beklenen in (('5m', '5m'), ('1h', '1h'), ('2h', None), (5, None), (None, None)):
            json_yaz(self.y.config, {'cevapci': {'model': 'm1', 'onbellek_ttl': deger}})
            ayiklayici.claude_code('p', 'm1', self.y, self.runner)
            kw = self.cagrilar[-1][1]
            if beklenen:
                self.assertEqual(kw['env']['CLAUDE_CODE_PROMPT_CACHE_TTL'], beklenen)
            else:
                self.assertNotIn('CLAUDE_CODE_PROMPT_CACHE_TTL', kw['env'])
        # başka modelde (okul ayıklayıcısı) uygulanmaz
        json_yaz(self.y.config, {'cevapci': {'model': 'baska', 'onbellek_ttl': '1h'}})
        ayiklayici.claude_code('p', 'm1', self.y, self.runner)
        self.assertNotIn('CLAUDE_CODE_PROMPT_CACHE_TTL', self.cagrilar[-1][1]['env'])

    def test_kullanim_sayilari_yazilir(self):
        kul = {}
        ayiklayici.claude_code('p', 'm1', self.y, self.runner, kullanim=kul)
        self.assertEqual(kul, {'onbellek_okunan': 123, 'onbellek_yazilan': 45, 'girdi': 2, 'cikti': 9})

    def test_model_cevabi_sistem_ve_kullanici_ayri_web_yeniden_denemesinde_de(self):
        yanitlar = ['düz metin, json değil', '{"cevap_ver": true, "cevap": "tamam"}']
        cagrilar = []

        def runner(cmd, **kw):
            cagrilar.append((cmd, kw['input']))
            sonuc = {'result': yanitlar[len(cagrilar) - 1], 'modelUsage': {'m1': {}}, 'is_error': False}
            return Nesne(returncode=0, stdout=json.dumps(sonuc))

        kul = {}
        json_yaz(self.y.config, {'cevapci': {'model': 'm1'}})
        b = baglam('ÖZEL_SORU_Q7')
        metin, _ = cevapci.model_cevabi(b, BILGI, SIMDI, 'm1', 'claude-code', self.y, runner, lambda m: m,
                                        kayitlar=[kayit(1)], kartlar=kartlar(), web=True, kullanim=kul)
        self.assertEqual(metin, 'tamam')
        self.assertEqual(len(cagrilar), 2)
        sistemler = []
        for cmd, girdi in cagrilar:
            sistem = cmd[cmd.index('--append-system-prompt') + 1]
            sistemler.append(sistem)
            self.assertNotIn('ÖZEL_SORU_Q7', sistem)
            self.assertIn('ÖZEL_SORU_Q7', girdi)
            self.assertNotIn(cevapci.GRUP_MIZAHI, girdi)
        self.assertEqual(sistemler[0], sistemler[1])  # web yeniden denemesi aynı sabit kısmı kullanır
        self.assertEqual(cagrilar[0][0][cagrilar[0][0].index('--tools') + 1], 'WebSearch')
        self.assertEqual(cagrilar[1][0][cagrilar[1][0].index('--tools') + 1], '')

    def test_onbellek_istemi_kapaliysa_eski_tek_parca(self):
        json_yaz(self.y.config, {'cevapci': {'model': 'm1', 'onbellek_istemi': False}})
        cagrilar = []

        def runner(cmd, **kw):
            cagrilar.append((cmd, kw['input']))
            return Nesne(returncode=0, stdout=json.dumps({'result': '{"cevap_ver": true, "cevap": "ok"}', 'modelUsage': {'m1': {}}}))

        b = baglam('x')
        cevapci.model_cevabi(b, BILGI, SIMDI, 'm1', 'claude-code', self.y, runner, lambda m: m)
        cmd, girdi = cagrilar[0]
        self.assertNotIn('--append-system-prompt', cmd)
        self.assertEqual(girdi, cevapci.istem(b, BILGI, SIMDI, cevapci.ders_programi(self.y)))


class DigerAdaptorlerTest(unittest.TestCase):
    def test_yardimci_basa_ekler(self):
        self.assertEqual(ayiklayici.sistemi_basa_ekle('p', 'S'), 'S\n\np')
        self.assertEqual(ayiklayici.sistemi_basa_ekle('p', None), 'p')
        self.assertEqual(ayiklayici.sistemi_basa_ekle('p', ''), 'p')

    def _yollar(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        y = Yollar(Path(tmp.name) / 'durum', Path(tmp.name) / 'gizli')
        dizin(y.durum)
        dizin(y.gizli)
        return y

    def test_codex_sistemi_basa_ekler(self):
        y = self._yollar()
        alinan = []

        def runner(cmd, **kw):
            alinan.append(kw['input'])
            raise OSError('durdur')

        for sistem, beklenen in (('SABIT', 'SABIT\n\nDEGISEN'), (None, 'DEGISEN')):
            alinan.clear()
            with self.assertRaises(OSError):
                codex.codex('DEGISEN', 'gpt-test', y, runner, sistem=sistem)
            self.assertEqual(alinan, [beklenen])

    def test_chatgpt_sistemi_basa_ekler(self):
        y = self._yollar()
        alinan = []

        def govde(prompt, *a, **kw):
            alinan.append(prompt)
            raise RuntimeError('durdur')

        for sistem, beklenen in (('SABIT', 'SABIT\n\nDEGISEN'), (None, 'DEGISEN')):
            alinan.clear()
            with patch.object(chatgpt, 'istek_govdesi', govde), self.assertRaises(RuntimeError):
                chatgpt.chatgpt('DEGISEN', 'gpt-test', y, None, sistem=sistem)
            self.assertEqual(alinan, [beklenen])


class KapsamTest(unittest.TestCase):
    def test_okul_ve_hafiza_cagrilari_sistem_kullanmaz(self):
        """Okul taze okuma, hafıza özeti, kart güncelleme, gün özeti, sohbet çağrıları aynı kaldı (sistem= yok)."""
        for modul in (okul_bilgi, grup_hafiza, kisi_kart, gun_baglami, sohbet):
            self.assertNotIn('sistem=', inspect.getsource(modul), modul.__name__)
        # ayıklayıcı (okul) çağrısı: ADAPTORLER[yol](prompt, model, yollar, runner, **ek) — ek'te sistem yok
        self.assertNotIn('sistem', inspect.getsource(ayiklayici.ayikla) if hasattr(ayiklayici, 'ayikla') else '')
        self.assertIn("cmd.extend(['--append-system-prompt', sistem])", inspect.getsource(ayiklayici.claude_code))

    def test_okul_istemi_ayni(self):
        self.assertIn('Ders programı soruları', cevapci.istem(baglam('x'), BILGI, SIMDI, PROGRAM))
        self.assertTrue(callable(ayiklayici.istem))

    def test_log_yalniz_sayi_yazar(self):
        with tempfile.TemporaryDirectory() as d:
            y = Yollar(Path(d) / 'durum', Path(d) / 'gizli')
            dizin(y.durum)
            cevapci.log(y, SIMDI, 'm1', 'cevap', 'gonderildi', 7,
                        kullanim={'onbellek_okunan': 100, 'onbellek_yazilan': 5, 'girdi': 2, 'ozel': 'METIN', 'cikti': 'x'})
            cevapci.log(y, SIMDI, 'm2', 'atla', 'etiket_yok')
            satirlar = [json.loads(s) for s in y.cevapci_log.read_text().splitlines()]
            self.assertEqual((satirlar[0]['onbellek_okunan'], satirlar[0]['onbellek_yazilan']), (100, 5))
            self.assertEqual(set(satirlar[0]) - {'zaman', 'mesaj_id', 'karar', 'sebep', 'cevap_uzunlugu'},
                             {'onbellek_okunan', 'onbellek_yazilan'})
            self.assertNotIn('onbellek_okunan', satirlar[1])
            self.assertNotIn('METIN', y.cevapci_log.read_text())


GRUP_MIZAHI_MD5 = '22d053145f3f6f3bc5dfc337bd42d547'
ESKI_ISTEM_MD5 = '3fd40b25033af248e86c6c133754493b'  # herkese açık sürüm: nötr karakter metniyle sabitlendi

if __name__ == '__main__':
    unittest.main()
