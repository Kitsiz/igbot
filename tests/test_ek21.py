"""Ek 21: günün mesajlarını da istem önbelleğine al (kesinleşmiş parça sistemde, kuyruk kullanıcı mesajında).
Model sahte; canlı config/dosya yok."""
import json
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace as Nesne
from unittest.mock import patch

from igbot import cevapci, gun_baglami
from igbot.depolama import Yollar, dizin, json_oku, json_yaz
from igbot.mesajlar import iso
from tests.sahte import SIMDI
from tests.test_ek14 import Temel as Ek14Temel

BILGI = {'etkinlikler': [], 'duyurular': []}
HEDEF = '340282366841710300000000000000000000416'
TEMIZLE = lambda m: m  # noqa: E731


def setUpModule():
    p = patch.object(cevapci, 'ozel_hitaplar', lambda *a, **k: {})
    p.start()
    unittest.addModuleCleanup(p.stop)


BAS = SIMDI.replace(hour=5, minute=0, second=0, microsecond=0)  # 2026-11-30 gün başı (UTC saat farkı önemsiz: gün anahtarı hesaplanır)


def mesaj(i):
    t = gun_baglami.gun_basi(SIMDI) + timedelta(minutes=i)
    return {'id': f'{1000 + i}', 'uid': '2', 'zaman': iso(t), 'metin': f'MSG_{i:04d} deneme'}


def veri_olustur(adet, *, ozet=None, ilk=0):
    v = gun_baglami.bos(HEDEF, SIMDI)
    v['mesajlar'] = [mesaj(i) for i in range(ilk, ilk + adet)]
    if ozet:
        v['ozet'] = ozet
    return v


def ozet(metin='OZET_METNI_A', n=50, sid='900'):
    return {'metin': metin, 'son_id': sid, 'son_zaman': iso(gun_baglami.gun_basi(SIMDI)), 'mesaj_sayisi': n,
            'zaman': iso(gun_baglami.gun_basi(SIMDI) + timedelta(hours=1))}


def item(i):
    t = gun_baglami.gun_basi(SIMDI) + timedelta(minutes=i)
    return {'item_id': f'{1000 + i}', 'user_id': '2', 'timestamp': int(t.timestamp() * 1_000_000), 'text': f'MSG_{i:04d} deneme'}


class Duzen(unittest.TestCase):
    """`cagri(adet)`: gün dosyasında `adet` mesaj varken soru olarak SON mesajı soran bir cevap çağrısı."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.y = Yollar(Path(tmp.name) / 'durum', Path(tmp.name) / 'gizli')
        dizin(self.y.durum)
        dizin(self.y.gizli)
        self.ayar(gun_onbellegi=True, gun_onbellegi_n=10, onbellek_ttl='1h')
        self.cagrilar = []
        self.simdi = SIMDI

    def ayar(self, **kw):
        json_yaz(self.y.config, {'cevapci': dict({'model': 'm1'}, **kw)})

    def runner(self, cmd, **kw):
        sistem = cmd[cmd.index('--append-system-prompt') + 1] if '--append-system-prompt' in cmd else None
        self.cagrilar.append((sistem, kw['input']))
        sonuc = {'result': '{"cevap_ver": true, "cevap": "tamam"}', 'modelUsage': {'m1': {}}, 'is_error': False}
        return Nesne(returncode=0, stdout=json.dumps(sonuc))

    def cagri(self, veri, *, soru_no=None, simdi=None, kayitlar=None, hata=False, kul=None):
        """Son mesaj (ya da `soru_no`) soru; ondan önceki 15 mesaj pencere; geri kalanı gün bağlamı adayı."""
        ms = veri['mesajlar']
        s = len(ms) - 1 if soru_no is None else soru_no
        sayi = lambda m: int(m['id']) - 1000  # noqa: E731
        oncekiler = [item(sayi(m)) for m in ms[max(0, s - 15):s]]
        soru = item(sayi(ms[s]))
        icerik = {'soran': 'A (@a)', 'soru': 'neydi', 'yanitlanan_gonderen': '', 'yanitlanan_mesaj': '',
                  'son_mesajlar': [{'gonderen': 'A', 'metin': m['text']} for m in oncekiler]}
        kayit = {}
        icerik = gun_baglami.baglama_ekle(icerik, veri, oncekiler, soru, [], None, 30000, TEMIZLE, kayit)
        runner = (lambda cmd, **kw: Nesne(returncode=1, stdout='')) if hata else self.runner
        try:
            cevapci.model_cevabi(icerik, BILGI, simdi or self.simdi, 'm1', 'claude-code', self.y, runner, TEMIZLE,
                                 kayitlar=kayitlar, web=False, kullanim=kul, gun_kayit=kayit)
        except cevapci.Hata:
            if not hata:
                raise
        return None if hata else self.cagrilar[-1]

    @staticmethod
    def gorulen(sistem, kullanici):
        """MSG_xxxx numaraları, sistem + kullanıcı mesajı birleşiminde göründükleri sırayla (tekrarlarıyla)."""
        import re
        return [int(x) for x in re.findall(r'MSG_(\d{4})', (sistem or '') + '\n' + kullanici)]


class KontrolNoktasiTest(Duzen):
    def test_ilerlemeden_iki_cagrida_sistem_byte_ayni(self):
        s1, k1 = self.cagri(veri_olustur(60))   # ilk çağrı: hepsi kesinleşir
        s2, k2 = self.cagri(veri_olustur(63))   # 3 yeni mesaj, kuyruk < N
        s3, k3 = self.cagri(veri_olustur(66))
        self.assertEqual(s1.encode(), s2.encode())
        self.assertEqual(s2.encode(), s3.encode())
        self.assertNotEqual(k1, k2)
        self.assertNotEqual(k2, k3)

    def test_ilerleyince_sistem_degisir_eski_sistemin_oneki_degil_ama_icerik_dogru(self):
        s1, _ = self.cagri(veri_olustur(60))
        s2, k2 = self.cagri(veri_olustur(66))           # kuyruk 6
        sonuc = []
        kul = {}
        s3, k3 = self.cagri(veri_olustur(80), kul=kul)  # kuyruk 20 >= N=10: tümü kesinleşir
        self.assertEqual(kul['gun_neden'], 'esik')
        self.assertNotEqual(s3, s1)
        self.assertFalse(s3.startswith(s1))
        self.assertFalse(s3.startswith(s1[:-1]))
        # yeni kesin parça: aday = 79 - 15 = 64 mesaj (MSG_0000..0063) sistemde, kuyruk kullanıcı mesajında boş
        gor = self.gorulen(s3, k3)
        self.assertEqual(sorted(gor), sorted(set(gor)))      # çiftlenme yok
        self.assertEqual(sorted(set(gor)), list(range(0, 79)))   # kayıp yok (aday + pencere; soru ayrı alanda)
        self.assertEqual(kul['gun_kesin'], 64)
        self.assertEqual(kul['gun_kuyruk'], 0)

    def test_her_mesaj_tam_bir_kez_ve_sira_ozet_eski_yeni_soru(self):
        v = veri_olustur(70, ozet=ozet())
        self.cagri(veri_olustur(60, ozet=ozet()))
        # kuyrukta mesaj var: 60 -> 70 arası (aday 44 -> 54, cp 44'te: kuyruk 10 >= N)... N'i büyüt, kuyruk kalsın
        self.ayar(gun_onbellegi=True, gun_onbellegi_n=50, onbellek_ttl='1h')
        s, k = self.cagri(v)
        gor = self.gorulen(s, k)
        self.assertEqual(sorted(gor), list(range(0, 69)))    # tam bir kez (soru hariç)
        self.assertEqual(gor, sorted(gor))                    # eskiden yeniye (sistem → kuyruk → son_mesajlar)
        # özet sistemde ve kesin mesajlardan ÖNCE; kuyruk kullanıcı mesajında, son_mesajlar'dan önce
        self.assertLess(s.index('OZET_METNI_A'), s.index('MSG_0000'))
        self.assertNotIn('OZET_METNI_A', k)
        self.assertIn('"gunun_mesajlari"', k)                 # kuyruk var
        self.assertLess(k.index('"gunun_mesajlari"'), k.index('"son_mesajlar"'))
        self.assertTrue(s.rstrip().endswith('</gunun_kesin_kismi>'))  # gün bloğu sistemin en sonunda

    def test_kuyruk_sistemde_yok_kesin_kisim_kullanici_mesajinda_yok(self):
        self.cagri(veri_olustur(60))
        s, k = self.cagri(veri_olustur(66))
        sistem_gun = s[s.index('<gunun_kesin_kismi>'):]
        kullanici_gun = k[k.index('<grup_mesajlari>'):]
        n_s = {int(x) for x in __import__('re').findall(r'MSG_(\d{4})', sistem_gun)}
        n_k = {int(x) for x in __import__('re').findall(r'MSG_(\d{4})', kullanici_gun)}
        self.assertFalse(n_s & n_k)
        self.assertEqual(n_s | n_k, set(range(65)))

    def test_durum_dosyasi_yalniz_kimlik_ve_zaman_icerir(self):
        self.cagri(veri_olustur(60, ozet=ozet()))
        ham = self.y.gun_onbellek.read_text(encoding='utf-8')
        self.assertNotIn('MSG_', ham)
        self.assertNotIn('OZET_METNI', ham)
        d = json.loads(ham)
        self.assertEqual(set(d), {'surum', 'gun', 'ozet', 'sabit', 'son_cagri', 'cp_id', 'cp_zaman'})
        self.assertEqual(oct(self.y.gun_onbellek.stat().st_mode & 0o777), '0o600')

    def test_durum_kaybolunca_bozulunca_hepsi_kesinlesir_mesaj_kaybi_yok(self):
        self.cagri(veri_olustur(60))
        self.y.gun_onbellek.write_text('{bozuk', encoding='utf-8')
        kul = {}
        s, k = self.cagri(veri_olustur(62), kul=kul)
        self.assertEqual(kul['gun_neden'], 'ilk')
        self.assertEqual(sorted(self.gorulen(s, k)), list(range(61)))

    def test_sikistirma_ozet_degisince_yeniden_kurulur(self):
        self.ayar(gun_onbellegi=True, gun_onbellegi_n=50, onbellek_ttl='1h')
        self.cagri(veri_olustur(70))
        # sıkıştırma: ilk 40 mesaj özete gitti, geri kalan ham; özet anahtarı değişti
        yeni = veri_olustur(30, ozet=ozet('OZET_METNI_B', n=40, sid='1039'), ilk=40)
        kul = {}
        s, k = self.cagri(yeni, kul=kul)
        self.assertEqual(kul['gun_neden'], 'ozet')
        gor = self.gorulen(s, k)
        self.assertEqual(sorted(gor), list(range(40, 69)))   # özetlenenler bir daha yok, kalanlar bir kez
        self.assertIn('OZET_METNI_B', s)
        self.assertNotIn('OZET_METNI_A', s + k)
        # sıkıştırmadan sonra ilerlemeden aynı sistem
        s2, _ = self.cagri(veri_olustur(33, ozet=ozet('OZET_METNI_B', n=40, sid='1039'), ilk=40))
        self.assertEqual(s2, s)

    def test_gun_donusu_05_00_sifirlamasi(self):
        self.cagri(veri_olustur(60))
        yarin = SIMDI + timedelta(days=1)
        v = gun_baglami.bos(HEDEF, yarin)
        v['mesajlar'] = [{'id': f'{5000 + i}', 'uid': '2', 'zaman': iso(gun_baglami.gun_basi(yarin) + timedelta(minutes=i)),
                          'metin': f'YENIGUN_{i:04d}'} for i in range(25)]
        oncekiler = [{'item_id': m['id'], 'user_id': '2', 'text': m['metin'],
                      'timestamp': int(gun_baglami._z(m['zaman']).timestamp() * 1_000_000)} for m in v['mesajlar'][9:24]]
        soru = {'item_id': v['mesajlar'][24]['id'], 'user_id': '2', 'text': 'x',
                'timestamp': int(gun_baglami._z(v['mesajlar'][24]['zaman']).timestamp() * 1_000_000)}
        kayit = {}
        icerik = gun_baglami.baglama_ekle({'soran': 'A', 'soru': 'x', 'son_mesajlar': []}, v, oncekiler, soru, [], None, 30000,
                                          TEMIZLE, kayit)
        kul = {}
        cevapci.model_cevabi(icerik, BILGI, yarin, 'm1', 'claude-code', self.y, self.runner, TEMIZLE, kullanim=kul, gun_kayit=kayit)
        self.assertEqual(kul['gun_neden'], 'gun')
        s, k = self.cagrilar[-1]
        self.assertNotIn('MSG_', s + k)
        yeni_gun = [int(x) for x in __import__('re').findall(r'YENIGUN_(\d{4})', s + k)]
        self.assertEqual(sorted(yeni_gun), list(range(0, 9)))   # yeni günün adayları (pencere öncesi 0..8; BAGLAM=15), her biri bir kez
        # gün başı temizliği durum dosyasını da siler
        json_yaz(self.y.gun_baglami, gun_baglami.bos(HEDEF, SIMDI))
        self.assertTrue(self.y.gun_onbellek.exists())
        self.assertTrue(gun_baglami.temizlik(self.y, {'gun_baglami': True, 'thread_id': HEDEF}, lambda: yarin))
        self.assertFalse(self.y.gun_onbellek.exists())

    def test_sure_dolunca_bedava_ilerler_dolmadan_ilerlemez(self):
        self.ayar(gun_onbellegi=True, gun_onbellegi_n=50, onbellek_ttl='1h')
        self.cagri(veri_olustur(60))
        kul = {}
        self.cagri(veri_olustur(66), simdi=SIMDI + timedelta(minutes=30), kul=kul)
        self.assertEqual(kul['gun_neden'], 'devam')
        self.assertEqual(kul['gun_kuyruk'], 6)
        self.cagri(veri_olustur(68), simdi=SIMDI + timedelta(minutes=30 + 59), kul=kul)   # son çağrıdan 59 dk: 1h'ye 2 dk marj içinde
        self.assertEqual(kul['gun_neden'], 'sure')
        self.assertEqual(kul['gun_kuyruk'], 0)
        # 5m TTL: 4 dk sonra hâlâ yaşıyor, 4 dk 10 sn... marj 2 dk olduğundan 3 dk sonrası "doldu" sayılır
        self.ayar(gun_onbellegi=True, gun_onbellegi_n=50, onbellek_ttl='5m')
        t0 = SIMDI + timedelta(hours=2)
        self.cagri(veri_olustur(70), simdi=t0)
        self.cagri(veri_olustur(72), simdi=t0 + timedelta(minutes=2), kul=kul)
        self.assertEqual(kul['gun_neden'], 'devam')
        self.cagri(veri_olustur(74), simdi=t0 + timedelta(minutes=2) + timedelta(minutes=3, seconds=30), kul=kul)
        self.assertEqual(kul['gun_neden'], 'sure')

    def test_hafiza_degisince_sistem_zaten_yazilacak_bedava_ilerler(self):
        self.ayar(gun_onbellegi=True, gun_onbellegi_n=50, onbellek_ttl='1h')
        kay = [{'id': 'h1', 'metin': 'Plan 1', 'tur': 'plan', 'tarih': None, 'gecerlilik': None, 'eklendi': iso(SIMDI),
                'guncellendi': iso(SIMDI), 'kaynak_mesaj_idleri': ['m1']}]
        self.cagri(veri_olustur(60), kayitlar=kay)
        kul = {}
        self.cagri(veri_olustur(66), kayitlar=kay, kul=kul)
        self.assertEqual((kul['gun_neden'], kul['gun_kuyruk']), ('devam', 6))
        kay2 = kay + [dict(kay[0], id='h2', metin='Plan 2', eklendi=iso(SIMDI + timedelta(minutes=1)))]
        self.cagri(veri_olustur(68), kayitlar=kay2, kul=kul)
        self.assertEqual((kul['gun_neden'], kul['gun_kuyruk']), ('sabit', 0))

    def test_karakter_esigi_uzun_mesajlarda_ilerletir(self):
        self.ayar(gun_onbellegi=True, gun_onbellegi_n=500, gun_onbellegi_k=1000, onbellek_ttl='1h')
        v = veri_olustur(60)
        self.cagri(v)
        v2 = veri_olustur(64)
        for m in v2['mesajlar']:
            m['metin'] = m['metin'] + ' ' + 'u' * 300
        kul = {}
        # önceki kesin parça farklı metin → içerik değişti ama kimlik aynı; kuyruk 4 mesaj × ~360 karakter >= 1000? hayır (1440)
        self.cagri(v2, kul=kul)
        self.assertEqual(kul['gun_neden'], 'esik')

    def test_eski_soru_gerideyken_durum_ilerlemez_tum_aday_kesin(self):
        self.ayar(gun_onbellegi=True, gun_onbellegi_n=50, onbellek_ttl='1h')
        v = veri_olustur(80)
        self.cagri(v)                                       # cp = aday sonu (63)
        d0 = json_oku(self.y.gun_onbellek)
        kul = {}
        s, k = self.cagri(v, soru_no=40, kul=kul)           # arka plandaki eski soru: aday 24 mesaj, hepsi cp'den eski
        self.assertEqual((kul['gun_neden'], kul['gun_kuyruk']), ('devam', 0))
        d1 = json_oku(self.y.gun_onbellek)
        self.assertEqual((d1['cp_id'], d1['cp_zaman']), (d0['cp_id'], d0['cp_zaman']))
        self.assertEqual(sorted(self.gorulen(s, k)), list(range(0, 40)))

    def test_basarisiz_cagri_durumu_ilerletmez(self):
        self.cagri(veri_olustur(60))
        d0 = self.y.gun_onbellek.read_text()
        self.cagri(veri_olustur(90), hata=True)
        self.assertEqual(self.y.gun_onbellek.read_text(), d0)

    def test_web_yeniden_denemesi_ayni_bolunmeyi_kullanir(self):
        self.cagri(veri_olustur(60))
        yanitlar = ['düz metin', '{"cevap_ver": true, "cevap": "tamam"}']
        cagrilar = []

        def runner(cmd, **kw):
            cagrilar.append(cmd[cmd.index('--append-system-prompt') + 1])
            return Nesne(returncode=0, stdout=json.dumps({'result': yanitlar[len(cagrilar) - 1], 'modelUsage': {'m1': {}}}))

        v = veri_olustur(80)
        oncekiler = [item(i) for i in range(64, 79)]
        kayit = {}
        icerik = gun_baglami.baglama_ekle({'soran': 'A', 'soru': 'x', 'son_mesajlar': []}, v, oncekiler, item(79), [], None, 30000,
                                          TEMIZLE, kayit)
        kul = {}
        cevapci.model_cevabi(icerik, BILGI, SIMDI, 'm1', 'claude-code', self.y, runner, TEMIZLE, web=True, kullanim=kul, gun_kayit=kayit)
        self.assertEqual(len(cagrilar), 2)
        gun1 = cagrilar[0][cagrilar[0].index('<gunun_kesin_kismi>'):]
        gun2 = cagrilar[1][cagrilar[1].index('<gunun_kesin_kismi>'):]
        self.assertEqual(gun1, gun2)
        self.assertIn(cevapci.WEB_KURALI.strip()[:40], cagrilar[0])
        self.assertNotIn(cevapci.WEB_KURALI.strip()[:40], cagrilar[1])
        self.assertIn('web’e bakamıyorsun', cagrilar[1])


class KapaliVeKurallarTest(Duzen):
    def test_kapaliyken_ek20_ile_ayni_istem_ve_durum_dosyasi_yok(self):
        self.ayar(gun_onbellegi=False)
        v = veri_olustur(80, ozet=ozet())
        s, k = self.cagri(v)
        self.assertNotIn('<gunun_kesin_kismi>', s)
        self.assertIn('OZET_METNI_A', k)
        self.assertEqual(sorted(set(self.gorulen(s, k))), list(range(79)))
        self.assertFalse(self.y.gun_onbellek.exists())
        # Ek 20 istemiyle birebir
        oncekiler = [item(i) for i in range(64, 79)]
        kayit = {}
        icerik = gun_baglami.baglama_ekle({'soran': 'A (@a)', 'soru': 'neydi', 'yanitlanan_gonderen': '', 'yanitlanan_mesaj': '',
                                           'son_mesajlar': [{'gonderen': 'A', 'metin': m['text']} for m in oncekiler]},
                                          v, oncekiler, item(79), [], None, 30000, TEMIZLE, kayit)
        self.assertEqual((s, k), cevapci.istem_parcali(icerik, BILGI, SIMDI, cevapci.ders_programi(self.y)))
        # bayrak hiç yoksa da (varsayılan) aynı
        self.y.config.write_text(json.dumps({'cevapci': {'model': 'm1'}}), encoding='utf-8')
        self.assertEqual(self.cagri(v), (s, k))

    def test_onbellek_istemi_kapaliysa_gun_onbellegi_de_calismaz(self):
        self.ayar(gun_onbellegi=True, onbellek_istemi=False)
        v = veri_olustur(80)
        self.cagri(v)
        self.assertFalse(self.y.gun_onbellek.exists())

    def test_gun_alani_yoksa_ek20_sistemi(self):
        v = veri_olustur(0)
        s, k = self.cagri(dict(v, mesajlar=[mesaj(0)]))
        self.assertNotIn('<gunun_kesin_kismi>', s)

    def test_kurallar_sisteme_tasinir_metin_ayni(self):
        s, k = self.cagri(veri_olustur(80))
        self.assertIn(cevapci._WEB_YOK.strip(), s)
        self.assertNotIn(cevapci._WEB_YOK.strip(), k)
        self.assertIn(cevapci.GUN_KURALI_SISTEM, s)
        self.assertNotIn(cevapci.GUN_KURALI, s + k)
        for parca in (cevapci.GRUP_MIZAHI, cevapci._KISA_NOTU, cevapci._SON_NOTU):
            self.assertIn(parca, s)
        import hashlib
        from tests.test_ek20 import GRUP_MIZAHI_MD5
        self.assertEqual(hashlib.md5(cevapci.GRUP_MIZAHI.encode()).hexdigest(), GRUP_MIZAHI_MD5)

    def test_ayar_dogrulama(self):
        self.ayar(gun_onbellegi=True, gun_onbellegi_n=0, gun_onbellegi_k='x', onbellek_ttl='9m')
        self.assertEqual(cevapci.gun_onbellegi(self.y), (True, 3600, gun_baglami.KONTROL_N, gun_baglami.KONTROL_K))
        self.ayar(gun_onbellegi='true')
        self.assertFalse(cevapci.gun_onbellegi(self.y)[0])
        self.ayar(gun_onbellegi=True, gun_onbellegi_n=25, gun_onbellegi_k=5000, onbellek_ttl='5m')
        self.assertEqual(cevapci.gun_onbellegi(self.y), (True, 300, 25, 5000))

    def test_log_yalniz_sayilar_ve_sabit_etiket(self):
        kul = {'onbellek_okunan': 1, 'onbellek_yazilan': 2, 'gun_kesin': 7, 'gun_kuyruk': 3, 'gun_neden': 'esik'}
        cevapci.log(self.y, SIMDI, 'm1', 'cevap', 'gonderildi', 5, kullanim=kul)
        satir = json.loads(self.y.cevapci_log.read_text(encoding='utf-8').splitlines()[-1])
        self.assertEqual((satir['gun_kesin'], satir['gun_kuyruk'], satir['gun_neden']), (7, 3, 'esik'))
        cevapci.log(self.y, SIMDI, 'm2', 'cevap', 'gonderildi', 5, kullanim={'gun_neden': 'MSG_0001 gizli metin'})
        satir = json.loads(self.y.cevapci_log.read_text(encoding='utf-8').splitlines()[-1])
        self.assertNotIn('gun_neden', satir)


class KontrolNoktasiSafTest(unittest.TestCase):
    def kayit(self, adet, ilk=0):
        return {'gun': 'g', 'ozet_anahtar': '', 'kimlikler': [f'{1000 + i}' for i in range(ilk, ilk + adet)],
                'zamanlar': [iso(SIMDI + timedelta(minutes=i)) for i in range(ilk, ilk + adet)]}

    def test_kaymayan_cp_kesin_adedi_sayar_ve_deterministik(self):
        d = None
        kes = []
        for adet in (5, 9, 14, 30, 31, 31):
            kay = self.kayit(adet)
            k, yeni, neden = gun_baglami.kontrol_noktasi(d or {}, kay, [10] * adet, 'h', SIMDI, 3600, n=10, k=10 ** 6)
            kes.append((k, neden))
            d = yeni
        # ilk: hepsi (5); 9: kuyruk 4 devam; 14: kuyruk 9 devam; 30: kuyruk 25 ≥ 10 → eşik (hepsi 30); 31, 31: kuyruk 1 devam
        self.assertEqual(kes, [(5, 'ilk'), (5, 'devam'), (5, 'devam'), (30, 'esik'), (30, 'devam'), (30, 'devam')])
        # aynı girdi → aynı karar (saf)
        a = gun_baglami.kontrol_noktasi(d, self.kayit(31), [10] * 31, 'h', SIMDI, 3600)
        b = gun_baglami.kontrol_noktasi(d, self.kayit(31), [10] * 31, 'h', SIMDI, 3600)
        self.assertEqual(a, b)

    def test_cp_adaylarin_disinda_kalirsa(self):
        d = {'surum': 1, 'gun': 'g', 'ozet': '', 'sabit': 'h', 'son_cagri': iso(SIMDI), 'cp_id': '1500',
             'cp_zaman': iso(SIMDI + timedelta(minutes=500))}
        k, yeni, neden = gun_baglami.kontrol_noktasi(d, self.kayit(20), [10] * 20, 'h', SIMDI, 3600, n=10)
        self.assertEqual((k, neden, yeni['cp_id']), (20, 'devam', '1500'))   # cp daha yeni: hepsi kesin, durum geri gitmez
        d['cp_id'], d['cp_zaman'] = '999', iso(SIMDI - timedelta(minutes=5))
        k, yeni, neden = gun_baglami.kontrol_noktasi(d, self.kayit(20), [10] * 20, 'h', SIMDI, 3600, n=10)
        self.assertEqual((k, neden, yeni['cp_id']), (20, 'esik', '1019'))    # cp daha eski: hepsi kuyruk ≥ n → yeniden kur


class UcdanUcaTest(Ek14Temel):
    """Gerçek `cevapla` turu (sahte Instagram + sahte model): gün bağlamı açık, Ek 21 açık/kapalı."""

    def sistemler(self):
        return [c.args[0][c.args[0].index('--append-system-prompt') + 1] for c in self.runner.call_args_list
                if '--append-system-prompt' in c.args[0] and 'cevap' == __import__('tests.test_ek14', fromlist=['ayir']).ayir(c.args[0], c.kwargs['input'])]

    def sor(self, i, metin):
        self.simdi += timedelta(minutes=1)
        self.yeni(i, metin)
        self.assertEqual(self.sci()[0], 0)

    def test_art_arda_cevaplarda_sistem_ayni_kuyruk_buyur_esikte_ilerler_log_sayilari(self):
        self.gun_ac(gun_onbellegi=True, gun_onbellegi_n=8)
        self.enterContext(patch.object(gun_baglami, 'SESSIZ', timedelta(days=2)))
        self.baslat(*self.gecmis(60, bas_yas=8 * 3600))
        self.sor(500, '@okuyucu sabah ilk ne yazılmıştı?')   # ilk çağrı: hepsi kesinleşir
        self.sor(501, '@okuyucu bir daha')                    # kuyruk 1-2
        self.sor(502, '@okuyucu bir daha')
        s = self.sistemler()
        self.assertEqual(len(s), 3)
        self.assertEqual(s[0], s[1])
        self.assertEqual(s[1], s[2])
        self.assertIn('<gunun_kesin_kismi>', s[0])
        girdiler = self.istemler()
        self.assertEqual(len(girdiler), 3)
        self.assertNotEqual(girdiler[0], girdiler[1])
        # 7+ yeni mesaj daha: eşik aşılır, sistem değişir; mesajlar bir kez
        for i in range(503, 512):
            self.yeni(i, f'sohbet {i}')
        self.sor(520, '@okuyucu son soru')
        s = self.sistemler()
        self.assertNotEqual(s[-1], s[0])
        loglar = [l for l in self.loglar() if l.get('karar') == 'cevap']
        self.assertEqual([l.get('gun_neden') for l in loglar], ['ilk', 'devam', 'devam', 'esik'])
        self.assertTrue(all(isinstance(l['gun_kesin'], int) and isinstance(l['gun_kuyruk'], int) for l in loglar))
        # günlük/durum dosyalarında mesaj metni yok
        self.assertNotIn('sabah mesajı', self.y.gun_onbellek.read_text())
        self.assertNotIn('sabah mesajı', self.y.cevapci_log.read_text())
        # her gün mesajı son istemde tam bir kez (sistem + kullanıcı)
        son = s[-1] + self.istemler()[-1]
        for i in range(1, 61):
            self.assertEqual(son.count(f'"sabah mesajı {i}"'), 1, i)

    def test_kapaliyken_ek20_istemi_ve_durum_dosyasi_yok(self):
        self.gun_ac()
        self.enterContext(patch.object(gun_baglami, 'SESSIZ', timedelta(days=2)))
        self.baslat(*self.gecmis(60, bas_yas=8 * 3600))
        self.sor(500, '@okuyucu sabah ilk ne yazılmıştı?')
        self.assertNotIn('<gunun_kesin_kismi>', self.sistemler()[0])
        self.assertIn('"gunun_mesajlari"', self.istemler()[0])
        self.assertFalse(self.y.gun_onbellek.exists())
        self.assertNotIn('gun_neden', json.dumps(self.loglar()))


if __name__ == '__main__':
    unittest.main()
