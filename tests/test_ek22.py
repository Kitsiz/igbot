"""Ek 22: hafıza/kart değişiklikleri sabit (önbellekli) sistem istemini hemen bozmasın: snapshot + delta. Model sahte;
canlı config/dosya yok."""
import io
import json
import re
import unittest
from datetime import timedelta
from unittest.mock import patch

from igbot import cevapci, gun_baglami, grup_hafiza, hafiza_snapshot, kisi_kart
from igbot.cli import main
from igbot.depolama import json_oku, json_yaz
from igbot.mesajlar import iso
from tests.sahte import SIMDI
from tests.test_ek14 import Temel as Ek14Temel
from tests.test_ek21 import BILGI, HEDEF, TEMIZLE, Duzen, item, setUpModule as _  # noqa: F401
from tests.test_ek21 import ozet, veri_olustur
from tests.test_cevapci import zarf


def setUpModule():
    p = patch.object(cevapci, 'ozel_hitaplar', lambda *a, **k: {})
    p.start()
    unittest.addModuleCleanup(p.stop)


def kayit(i, metin=None, *, dk=0, gecerlilik=None, tur='bilgi'):
    t = iso(SIMDI - timedelta(days=1) + timedelta(minutes=dk))
    return {'id': f'h{i}', 'metin': metin or f'HAFIZA_{i}_METNI', 'tur': tur, 'tarih': '2026-11-29', 'gecerlilik': gecerlilik,
            'eklendi': t, 'guncellendi': t, 'kaynak_mesaj_idleri': ['m1']}


def kart(u, metin=None):
    return {'kullanici': u, 'ad': u.upper(), 'metin': metin or f'KART_{u}_METNI', 'guncellendi': iso(SIMDI),
            'kaynak_mesaj_idleri': ['m1']}


class Duzen22(Duzen):
    """`c(veri, kayitlar=, kartlar=)`: Ek 21 çağrısı + hafıza/kart + hedef; dönüş (sistem, kullanıcı, kullanım)."""

    def setUp(self):
        super().setUp()
        self.ayar22()

    def ayar22(self, **kw):
        ek = dict(gun_onbellegi=True, gun_onbellegi_n=50, onbellek_ttl='1h', hafiza_snapshot=True)
        ek.update(kw)
        self.ayar(**ek)

    def c(self, veri, *, kayitlar, kartlar=None, simdi=None, hata=False, soru_no=None, web=False, hedef=HEDEF, runner=None):
        ms = veri['mesajlar']
        s = len(ms) - 1 if soru_no is None else soru_no
        sayi = lambda m: int(m['id']) - 1000  # noqa: E731
        oncekiler = [item(sayi(m)) for m in ms[max(0, s - 15):s]]
        soru = item(sayi(ms[s]))
        icerik = {'soran': 'A (@a)', 'soru': 'neydi', 'yanitlanan_gonderen': '', 'yanitlanan_mesaj': '',
                  'son_mesajlar': [{'gonderen': 'A', 'metin': m['text']} for m in oncekiler]}
        kayit_ = {}
        icerik = gun_baglami.baglama_ekle(icerik, veri, oncekiler, soru, [], None, 30000, TEMIZLE, kayit_)
        r = runner or ((lambda cmd, **kw: __import__('types').SimpleNamespace(returncode=1, stdout='')) if hata else self.runner)
        kul = {}
        try:
            cevapci.model_cevabi(icerik, BILGI, simdi or self.simdi, 'm1', 'claude-code', self.y, r, TEMIZLE,
                                 kayitlar=kayitlar, kartlar=kartlar, web=web, kullanim=kul, gun_kayit=kayit_, hedef=hedef)
        except cevapci.Hata:
            if not hata:
                raise
        if hata:
            return None, None, kul
        sistem, kullanici = self.cagrilar[-1]
        return sistem, kullanici, kul


def sayi(metin, parca):
    return metin.count(parca)


class SnapshotDeltaTest(Duzen22):
    def test_kayit_eklenince_sistem_byte_ayni_kayit_deltada(self):
        k1, k2, k3 = kayit(1), kayit(2, dk=5), kayit(3, dk=6)
        kul1 = {}
        s1, u1, kul1 = self.c(veri_olustur(60), kayitlar=[k1], kartlar=[kart('ada')])
        self.assertEqual(kul1['snapshot_neden'], 'ilk')
        self.assertIn('HAFIZA_1_METNI', s1)
        self.assertNotIn(hafiza_snapshot.BLOK_AD, u1)                   # ilk çağrıda delta yok
        s2, u2, kul2 = self.c(veri_olustur(62), kayitlar=[k1, k2], kartlar=[kart('ada')])
        self.assertEqual(s1.encode(), s2.encode())                       # sistem BYTE-AYNI
        self.assertNotIn('HAFIZA_2_METNI', s2)
        self.assertEqual(u2.count('HAFIZA_2_METNI'), 1)                  # delta'da tam bir kez
        self.assertIn(f'<{hafiza_snapshot.BLOK_AD}>', u2)
        self.assertLess(u2.index(f'<{hafiza_snapshot.BLOK_AD}>'), u2.index('<grup_mesajlari>'))
        self.assertEqual((kul2['delta_kayit'], kul2['delta_kart'], kul2['snapshot_neden'], kul2['gun_neden']),
                         (1, 0, 'devam', 'devam'))
        s3, u3, kul3 = self.c(veri_olustur(64), kayitlar=[k1, k2, k3], kartlar=[kart('ada')])
        self.assertEqual(s1.encode(), s3.encode())
        self.assertEqual((u3.count('HAFIZA_2_METNI'), u3.count('HAFIZA_3_METNI'), kul3['delta_kayit']), (1, 1, 2))
        # ek 21 durumu: bu çağrılarda sistem yazma 'devam'; durum dosyasında hafıza metni yok
        self.assertNotIn('HAFIZA_', self.y.gun_onbellek.read_text())

    def test_guncellenen_kayit_deltada_guncel_surumle_eski_sistemde_isaretli(self):
        k1, k2 = kayit(1, 'ESKI_PLAN_METNI'), kayit(2)
        s1, _, _ = self.c(veri_olustur(60), kayitlar=[k1, k2])
        g1 = dict(k1, metin='YENI_PLAN_METNI', guncellendi=iso(SIMDI))
        s2, u2, kul = self.c(veri_olustur(62), kayitlar=[g1, k2])
        self.assertEqual(s1.encode(), s2.encode())
        self.assertEqual(s2.count('ESKI_PLAN_METNI'), 1)                 # eski sürüm sistemde (donmuş)
        self.assertEqual(s2.count('YENI_PLAN_METNI'), 0)
        self.assertEqual(u2.count('YENI_PLAN_METNI'), 1)                 # güncel sürüm delta'da
        blok = json.loads(u2[u2.index('{"yeni_kayitlar"') if '{"yeni_kayitlar"' in u2 else u2.index('{"guncellenen_kayitlar"'):
                          u2.index(f'</{hafiza_snapshot.BLOK_AD}>')].strip())
        self.assertEqual(blok['guncellenen_kayitlar'][0]['yerine_gecer'], 'ESKI_PLAN_METNI')
        self.assertEqual(blok['guncellenen_kayitlar'][0]['metin'], 'YENI_PLAN_METNI')
        self.assertEqual(kul['delta_kayit'], 1)
        self.assertIn('yerine_gecer', s2)                                # kural sistemde: güncel olan delta
        self.assertIn('güncel olan bu öğedir', s2)

    def test_guncellenen_kart_deltada_guncel_kart_sistemde_eski(self):
        kartlar1 = [kart('ada', 'ESKI_ADA_KARTI'), kart('bora', 'BORA_KARTI')]
        s1, _, _ = self.c(veri_olustur(60), kayitlar=[kayit(1)], kartlar=kartlar1)
        kartlar2 = [kart('ada', 'YENI_ADA_KARTI'), kart('bora', 'BORA_KARTI'), kart('cem', 'CEM_KARTI')]
        s2, u2, kul = self.c(veri_olustur(62), kayitlar=[kayit(1)], kartlar=kartlar2)
        self.assertEqual(s1.encode(), s2.encode())
        self.assertEqual(s2.count('ESKI_ADA_KARTI'), 1)
        self.assertNotIn('YENI_ADA_KARTI', s2)
        self.assertEqual(u2.count('YENI_ADA_KARTI'), 1)
        self.assertEqual(u2.count('CEM_KARTI'), 1)                       # yeni kart da delta'da
        self.assertEqual(u2.count('BORA_KARTI'), 0)                      # değişmeyen kart delta'da yok
        self.assertEqual(s2.count('BORA_KARTI'), 1)
        self.assertEqual((kul['delta_kayit'], kul['delta_kart']), (0, 2))
        self.assertIn('guncel_kartlar', u2)

    def test_her_kayit_ve_kart_istemde_tam_bir_kez(self):
        kay = [kayit(i) for i in range(1, 5)]
        kar = [kart('ada'), kart('bora')]
        self.c(veri_olustur(60), kayitlar=kay[:3], kartlar=kar)
        kay2 = kay[:3] + [kayit(4, dk=9)]
        kay2[1] = dict(kay2[1], metin='HAFIZA_2_GUNCEL')
        kar2 = [kart('ada', 'ADA_GUNCEL'), kar[1]]
        s, u, _ = self.c(veri_olustur(63), kayitlar=kay2, kartlar=kar2)
        tum = s + u
        for m in ('HAFIZA_1_METNI', 'HAFIZA_3_METNI', 'HAFIZA_4_METNI', 'HAFIZA_2_GUNCEL', 'ADA_GUNCEL', 'KART_bora_METNI'):
            self.assertEqual(tum.count(m), 1, m)
        self.assertEqual(s.count('HAFIZA_2_METNI'), 1)                   # eski sürüm sistemde bir kez; delta'da yalnız `yerine_gecer` göndermesi
        self.assertEqual(u.count('HAFIZA_2_METNI'), 1)
        self.assertEqual(tum.count('KART_ada_METNI'), 1)                 # eski kart sistemde, güncel delta'da

    def test_kural_notu_yalniz_snapshot_acikken(self):
        s, _, _ = self.c(veri_olustur(60), kayitlar=[kayit(1)])
        self.assertIn(hafiza_snapshot.KURAL, s)
        self.ayar22(hafiza_snapshot=False)
        s2, _, _ = self.c(veri_olustur(61), kayitlar=[kayit(1)])
        self.assertNotIn(hafiza_snapshot.KURAL, s2)
        self.assertNotIn('hafiza_kart_guncellemeleri', s2)


class YenilemeTest(Duzen22):
    def test_kontrol_noktasi_ilerleyince_snapshot_yenilenir_delta_bosalir(self):
        self.ayar22(gun_onbellegi_n=10)
        k1, k2 = kayit(1), kayit(2, dk=3)
        s1, _, _ = self.c(veri_olustur(60), kayitlar=[k1])
        s2, u2, kul2 = self.c(veri_olustur(62), kayitlar=[k1, k2])
        self.assertEqual((s1, kul2['snapshot_neden']), (s2, 'devam'))
        self.assertIn('HAFIZA_2_METNI', u2)
        s3, u3, kul3 = self.c(veri_olustur(80), kayitlar=[k1, k2])      # kuyruk ≥ 10: kontrol noktası ilerler
        self.assertEqual((kul3['gun_neden'], kul3['snapshot_neden']), ('esik', 'esik'))
        self.assertNotEqual(s3, s1)
        self.assertIn('HAFIZA_2_METNI', s3)                              # snapshot yeni kaydı içerir
        self.assertNotIn('HAFIZA_2_METNI', u3)                           # delta boşaldı
        self.assertNotIn(hafiza_snapshot.BLOK_AD, u3)
        self.assertEqual((kul3['delta_kayit'], kul3['delta_kart']), (0, 0))
        self.assertEqual(sorted(json_oku(self.y.hafiza_snapshot)['kayitlar']), ['h1', 'h2'])
        # yenilemeden sonra yine sabit
        s4, _, kul4 = self.c(veri_olustur(82), kayitlar=[k1, k2])
        self.assertEqual((s4, kul4['snapshot_neden']), (s3, 'devam'))

    def test_ttl_dolunca_yenilenir_dolmadan_yenilenmez(self):
        k1, k2 = kayit(1), kayit(2, dk=3)
        s1, _, _ = self.c(veri_olustur(60), kayitlar=[k1])
        s2, _, kul = self.c(veri_olustur(62), kayitlar=[k1, k2], simdi=SIMDI + timedelta(minutes=30))
        self.assertEqual((s2, kul['snapshot_neden'], kul['delta_kayit']), (s1, 'devam', 1))
        s3, u3, kul = self.c(veri_olustur(64), kayitlar=[k1, k2], simdi=SIMDI + timedelta(minutes=30 + 59))
        self.assertEqual((kul['gun_neden'], kul['snapshot_neden'], kul['delta_kayit']), ('sure', 'sure', 0))
        self.assertIn('HAFIZA_2_METNI', s3)
        self.assertNotIn('HAFIZA_2_METNI', u3)

    def test_gun_donusu_05_00_snapshot_yenilenir(self):
        k1, k2 = kayit(1), kayit(2, dk=3)
        self.c(veri_olustur(60), kayitlar=[k1])
        yarin = SIMDI + timedelta(days=1)
        v = gun_baglami.bos(HEDEF, yarin)
        v['mesajlar'] = [{'id': f'{5000 + i}', 'uid': '2', 'zaman': iso(gun_baglami.gun_basi(yarin) + timedelta(minutes=i)),
                          'metin': f'YENIGUN_{i:04d}'} for i in range(25)]
        z = lambda m: int(gun_baglami._z(m['zaman']).timestamp() * 1_000_000)  # noqa: E731
        oncekiler = [{'item_id': m['id'], 'user_id': '2', 'text': m['metin'], 'timestamp': z(m)} for m in v['mesajlar'][9:24]]
        soru = {'item_id': v['mesajlar'][24]['id'], 'user_id': '2', 'text': 'x', 'timestamp': z(v['mesajlar'][24])}
        kayit_ = {}
        icerik = gun_baglami.baglama_ekle({'soran': 'A', 'soru': 'x', 'son_mesajlar': []}, v, oncekiler, soru, [], None, 30000,
                                          TEMIZLE, kayit_)
        kul = {}
        cevapci.model_cevabi(icerik, BILGI, yarin, 'm1', 'claude-code', self.y, self.runner, TEMIZLE, kayitlar=[k1, k2],
                             kullanim=kul, gun_kayit=kayit_, hedef=HEDEF)
        self.assertEqual((kul['gun_neden'], kul['snapshot_neden']), ('gun', 'gun'))
        s, u = self.cagrilar[-1]
        self.assertIn('HAFIZA_2_METNI', s)
        self.assertNotIn('HAFIZA_2_METNI', u)

    def test_sikistirma_ozet_degisince_yenilenir(self):
        k1, k2 = kayit(1), kayit(2, dk=3)
        self.c(veri_olustur(70), kayitlar=[k1])
        _, u, kul = self.c(veri_olustur(30, ozet=ozet('OZET_METNI_B', n=40, sid='1039'), ilk=40), kayitlar=[k1, k2])
        self.assertEqual((kul['gun_neden'], kul['snapshot_neden']), ('ozet', 'ozet'))
        self.assertNotIn('HAFIZA_2_METNI', u)

    def test_sabit_kisim_okul_bilgisi_degisince_yenilenir(self):
        k1, k2 = kayit(1), kayit(2, dk=3)
        self.c(veri_olustur(60), kayitlar=[k1])
        kul = {}
        v = veri_olustur(62)
        ms = v['mesajlar']
        oncekiler = [item(int(m['id']) - 1000) for m in ms[47:61]]
        icerik = {'soran': 'A (@a)', 'soru': 'x', 'son_mesajlar': []}
        kayit_ = {}
        icerik = gun_baglami.baglama_ekle(icerik, v, oncekiler, item(61), [], None, 30000, TEMIZLE, kayit_)
        bilgi = {'etkinlikler': [{'ders': 'YENI_DUYURU_DERSI'}], 'duyurular': []}
        cevapci.model_cevabi(icerik, bilgi, self.simdi, 'm1', 'claude-code', self.y, self.runner, TEMIZLE,
                             kayitlar=[k1, k2], kullanim=kul, gun_kayit=kayit_, hedef=HEDEF)
        self.assertEqual((kul['gun_neden'], kul['snapshot_neden']), ('sabit', 'sabit'))
        s, u = self.cagrilar[-1]
        self.assertIn('HAFIZA_2_METNI', s)
        self.assertNotIn('HAFIZA_2_METNI', u)

    def test_delta_esigi_asilinca_zorla_yenilenir(self):
        self.ayar22(hafiza_snapshot_esik=600)
        k1 = kayit(1)
        s1, _, _ = self.c(veri_olustur(60), kayitlar=[k1])
        kucuk = kayit(2, 'KUCUK_KAYIT', dk=3)
        s2, u2, kul = self.c(veri_olustur(62), kayitlar=[k1, kucuk])
        self.assertEqual((s2, kul['snapshot_neden']), (s1, 'devam'))
        buyuk = kayit(3, 'BUYUK_KAYIT ' + 'x' * 700, dk=4)
        s3, u3, kul = self.c(veri_olustur(64), kayitlar=[k1, kucuk, buyuk])
        self.assertEqual(kul['snapshot_neden'], 'delta')
        self.assertEqual(kul['gun_neden'], 'sabit')                      # sistem zaten yeniden yazılıyor: kontrol noktası da bedava ilerler
        self.assertNotEqual(s3, s1)
        self.assertIn('BUYUK_KAYIT', s3)
        self.assertIn('KUCUK_KAYIT', s3)
        self.assertNotIn('BUYUK_KAYIT', u3)
        self.assertEqual((kul['delta_kayit'], kul['delta_kart'], kul['gun_kuyruk']), (0, 0, 0))
        # yenileme sonrası yine sabit
        s4, _, kul = self.c(veri_olustur(66), kayitlar=[k1, kucuk, buyuk])
        self.assertEqual((s4, kul['snapshot_neden']), (s3, 'devam'))

    def test_esik_varsayilan_8000_ve_dogrulama(self):
        self.assertEqual(hafiza_snapshot.ayar(self.y), (True, 8000))
        for kotu in (True, 'x', 10, 10 ** 7, 3.5, None):
            self.ayar22(hafiza_snapshot_esik=kotu)
            self.assertEqual(hafiza_snapshot.ayar(self.y)[1], 8000, kotu)
        self.ayar22(hafiza_snapshot_esik=4000)
        self.assertEqual(hafiza_snapshot.ayar(self.y)[1], 4000)
        for kapali in (False, 'true', 1, None):
            self.ayar22(hafiza_snapshot=kapali)
            self.assertFalse(hafiza_snapshot.ayar(self.y)[0], kapali)
        self.ayar(gun_onbellegi=True)
        self.assertFalse(hafiza_snapshot.ayar(self.y)[0])               # varsayılan KAPALI

    def test_buyuk_kart_guncellemesi_esigi_asar(self):
        self.ayar22(hafiza_snapshot_esik=1500)
        s1, _, _ = self.c(veri_olustur(60), kayitlar=[kayit(1)], kartlar=[kart('ada'), kart('bora')])
        kul = {}
        s2, u2, kul = self.c(veri_olustur(62), kayitlar=[kayit(1)], kartlar=[kart('ada', 'A' * 1200), kart('bora', 'B' * 900)])
        self.assertEqual(kul['snapshot_neden'], 'delta')
        self.assertIn('A' * 1200, s2)
        self.assertNotIn('A' * 1200, u2)


class SilmeTest(Duzen22):
    def test_cli_hafiza_sil_sonrasi_silinen_kayit_ne_sistemde_ne_deltada(self):
        k1, k2 = kayit(1), kayit(2, 'SILINECEK_KAYIT', dk=3)
        json_yaz(self.y.config, {'cevapci': {'model': 'm1', 'thread_id': HEDEF, 'gun_onbellegi': True, 'gun_onbellegi_n': 50,
                                             'onbellek_ttl': '1h', 'hafiza_snapshot': True}})
        grup_hafiza.kaydet(self.y, HEDEF, [k1, k2])
        s1, _, _ = self.c(veri_olustur(60), kayitlar=[k1, k2])
        self.assertIn('SILINECEK_KAYIT', s1)
        out = io.StringIO()
        self.assertEqual(main(['hafiza', 'sil', 'h2'], yollar=self.y, stdout=out, stderr=io.StringIO(), simdi=lambda: SIMDI), 0)
        self.assertEqual(json.loads(out.getvalue()), {'silinen': 1})
        self.assertNotIn('SILINECEK_KAYIT', self.y.hafiza_snapshot.read_text())    # içerik atıldı
        kalan = grup_hafiza.oku(self.y, HEDEF)
        self.assertEqual([k['id'] for k in kalan], ['h1'])
        s2, u2, kul = self.c(veri_olustur(62), kayitlar=kalan)
        self.assertEqual(kul['snapshot_neden'], 'silindi')
        self.assertNotIn('SILINECEK_KAYIT', s2 + u2)
        self.assertEqual(kul['delta_kayit'], 0)
        s3, _, kul = self.c(veri_olustur(64), kayitlar=kalan)
        self.assertEqual((s3, kul['snapshot_neden']), (s2, 'devam'))

    def test_cli_hafiza_temizle(self):
        json_yaz(self.y.config, {'cevapci': {'model': 'm1', 'thread_id': HEDEF, 'gun_onbellegi': True, 'hafiza_snapshot': True}})
        grup_hafiza.kaydet(self.y, HEDEF, [kayit(1), kayit(2)])
        self.c(veri_olustur(60), kayitlar=[kayit(1), kayit(2)])
        self.assertEqual(main(['hafiza', 'temizle', '--onay'], yollar=self.y, stdout=io.StringIO(), stderr=io.StringIO(),
                              simdi=lambda: SIMDI), 0)
        s, u, kul = self.c(veri_olustur(62), kayitlar=[])
        self.assertEqual(kul['snapshot_neden'], 'silindi')
        self.assertNotIn('HAFIZA_', s + u)

    def test_cli_snapshot_yoksa_dosya_olusturmaz(self):
        json_yaz(self.y.config, {'cevapci': {'model': 'm1', 'thread_id': HEDEF}})
        grup_hafiza.kaydet(self.y, HEDEF, [kayit(1)])
        main(['hafiza', 'sil', 'h1'], yollar=self.y, stdout=io.StringIO(), stderr=io.StringIO(), simdi=lambda: SIMDI)
        self.assertFalse(self.y.hafiza_snapshot.exists())

    def test_kod_yolundan_silinen_kayit_ve_kart_da_yakalanir(self):
        k1, k2 = kayit(1), kayit(2, 'SILINECEK_KAYIT', dk=3)
        self.c(veri_olustur(60), kayitlar=[k1, k2], kartlar=[kart('ada', 'ADA_KARTI'), kart('bora', 'SILINECEK_KART')])
        s, u, kul = self.c(veri_olustur(62), kayitlar=[k1], kartlar=[kart('ada', 'ADA_KARTI'), kart('bora', 'SILINECEK_KART')])
        self.assertEqual(kul['snapshot_neden'], 'silindi')
        self.assertNotIn('SILINECEK_KAYIT', s + u)
        s, u, kul = self.c(veri_olustur(64), kayitlar=[k1], kartlar=[kart('ada', 'ADA_KARTI')])
        self.assertEqual(kul['snapshot_neden'], 'silindi')
        self.assertNotIn('SILINECEK_KART', s + u)

    def test_deltadaki_kayit_silinirse_yenileme_olmaz_ve_gorunmez(self):
        k1, k2 = kayit(1), kayit(2, 'SONRADAN_EKLENEN', dk=3)
        s1, _, _ = self.c(veri_olustur(60), kayitlar=[k1])
        _, u, _ = self.c(veri_olustur(62), kayitlar=[k1, k2])
        self.assertIn('SONRADAN_EKLENEN', u)
        s3, u3, kul = self.c(veri_olustur(64), kayitlar=[k1])
        self.assertEqual((s3, kul['snapshot_neden']), (s1, 'devam'))
        self.assertNotIn('SONRADAN_EKLENEN', s3 + u3)

    def test_suresi_dolan_kayit_snapshotta_kalabilir_zararsiz(self):
        eski_tarih = (SIMDI - timedelta(days=45)).date().isoformat()
        k1, kz = kayit(1), kayit(2, 'SURESI_DOLAN_PLAN', dk=3, gecerlilik=eski_tarih, tur='plan')
        s1, _, _ = self.c(veri_olustur(60), kayitlar=[k1, kz])
        s2, u2, kul = self.c(veri_olustur(62), kayitlar=[k1])            # `buda` kaydı attı
        self.assertEqual((s2, kul['snapshot_neden']), (s1, 'devam'))      # yenileme yok: sistem aynı kalır
        self.assertIn('SURESI_DOLAN_PLAN', s2)                            # bir sonraki yenilemeye kadar sistemde
        s3, u3, kul = self.c(veri_olustur(64), kayitlar=[k1], simdi=SIMDI + timedelta(minutes=59))
        self.assertEqual(kul['snapshot_neden'], 'sure')
        self.assertNotIn('SURESI_DOLAN_PLAN', s3 + u3)                    # yenilemede gitti


class KapaliVeDurumTest(Duzen22):
    def dizi(self, **ayar):
        self.ayar22(**ayar)
        self.cagrilar.clear()
        k1, k2 = kayit(1), kayit(2, dk=3)
        kar = [kart('ada')]
        sonuc = []
        for veri, kay, k in ((veri_olustur(60), [k1], kar), (veri_olustur(62), [k1, k2], kar),
                             (veri_olustur(64), [k1, k2], [kart('ada', 'ADA_YENI')])):
            sonuc.append(self.c(veri, kayitlar=kay, kartlar=k)[:2])
        return sonuc

    def test_kapaliyken_ek21_ile_byte_ayni_istem_ve_dosya_yok(self):
        self.ayar22(hafiza_snapshot=False)
        k1, k2 = kayit(1), kayit(2, dk=3)
        kar = [kart('ada')]
        # Ek 21 referansı: `hedef` verilmeyen çağrı (Ek 21 çağıranı)
        ref = []
        for veri, kay, k in ((veri_olustur(60), [k1], kar), (veri_olustur(62), [k1, k2], kar),
                             (veri_olustur(64), [k1, k2], [kart('ada', 'ADA_YENI')])):
            self.c(veri, kayitlar=kay, kartlar=k, hedef=None)
            ref.append(self.cagrilar[-1])
        self.y.gun_onbellek.unlink()
        self.cagrilar.clear()
        for ayar in ({'hafiza_snapshot': False}, {'hafiza_snapshot': None}):
            self.y.gun_onbellek.unlink(missing_ok=True)
            self.ayar22(**ayar)
            cikti = [self.c(veri, kayitlar=kay, kartlar=k)[:2] for veri, kay, k in
                     ((veri_olustur(60), [k1], kar), (veri_olustur(62), [k1, k2], kar),
                      (veri_olustur(64), [k1, k2], [kart('ada', 'ADA_YENI')]))]
            for (s, u), (rs, ru) in zip(cikti, ref):
                self.assertEqual(s.encode(), rs.encode())
                self.assertEqual(u.encode(), ru.encode())
        self.assertFalse(self.y.hafiza_snapshot.exists())
        self.assertNotIn(hafiza_snapshot.BLOK_AD, ''.join(u for _, u in ref))
        # Ek 21'de hafıza değişince sistem değişir (Ek 22'nin çözdüğü sorun)
        self.assertNotEqual(ref[0][0], ref[1][0])

    def test_ek22_acikken_ayni_dizide_sistem_sabit(self):
        c = self.dizi()
        self.assertEqual(c[0][0], c[1][0])
        self.assertEqual(c[1][0], c[2][0])

    def test_snapshot_gun_onbellegi_kapaliyken_calismaz(self):
        self.ayar(gun_onbellegi=False, hafiza_snapshot=True)
        s, u, kul = self.c(veri_olustur(60), kayitlar=[kayit(1)])
        self.assertNotIn('snapshot_neden', kul)
        self.assertFalse(self.y.hafiza_snapshot.exists())
        self.assertNotIn(hafiza_snapshot.KURAL, s)

    def test_hafiza_kapaliyken_snapshot_yok(self):
        s, u, kul = self.c(veri_olustur(60), kayitlar=None)
        self.assertNotIn('snapshot_neden', kul)
        self.assertFalse(self.y.hafiza_snapshot.exists())

    def test_hedef_yoksa_snapshot_yok(self):
        _, _, kul = self.c(veri_olustur(60), kayitlar=[kayit(1)], hedef=None)
        self.assertNotIn('snapshot_neden', kul)
        self.assertFalse(self.y.hafiza_snapshot.exists())

    def test_dosya_600_ve_basarisiz_cagri_yazmaz(self):
        self.c(veri_olustur(60), kayitlar=[kayit(1)])
        self.assertEqual(oct(self.y.hafiza_snapshot.stat().st_mode & 0o777), '0o600')
        a, b = self.y.hafiza_snapshot.read_text(), self.y.gun_onbellek.read_text()
        self.c(veri_olustur(90), kayitlar=[kayit(1), kayit(2)], hata=True, simdi=SIMDI + timedelta(minutes=70))
        self.assertEqual((self.y.hafiza_snapshot.read_text(), self.y.gun_onbellek.read_text()), (a, b))

    def test_bozuk_snapshot_ya_da_baska_grup_taze_snapshot(self):
        self.c(veri_olustur(60), kayitlar=[kayit(1)])
        self.y.hafiza_snapshot.write_text('{bozuk', encoding='utf-8')
        s, _, kul = self.c(veri_olustur(62), kayitlar=[kayit(1), kayit(2)])
        self.assertEqual(kul['snapshot_neden'], 'ilk')
        self.assertIn('HAFIZA_2_METNI', s)
        d = json_oku(self.y.hafiza_snapshot)
        d['thread_id'] = 'baska'
        json_yaz(self.y.hafiza_snapshot, d)
        _, _, kul = self.c(veri_olustur(64), kayitlar=[kayit(1), kayit(2)])
        self.assertEqual(kul['snapshot_neden'], 'ilk')

    def test_kart_yokken_snapshotta_kart_yok_sonradan_gelen_kart_zorla_yeniler(self):
        s1, _, _ = self.c(veri_olustur(60), kayitlar=[kayit(1)], kartlar=None)
        self.assertNotIn('<kisi_kartlari>', s1)
        s2, u2, kul = self.c(veri_olustur(62), kayitlar=[kayit(1)], kartlar=[kart('ada')])
        self.assertEqual(kul['snapshot_neden'], 'delta')
        self.assertIn('<kisi_kartlari>', s2)                              # kart kuralı/kisisel metin sistemde olsun
        self.assertNotIn('KART_ada_METNI', u2)

    def test_web_yeniden_denemesi_ayni_snapshot_ve_delta(self):
        k1, k2 = kayit(1), kayit(2, dk=3)
        self.c(veri_olustur(60), kayitlar=[k1], web=True)
        yanitlar = ['düz metin', '{"cevap_ver": true, "cevap": "tamam"}']
        cagrilar = []

        def runner(cmd, **kw):
            cagrilar.append((cmd[cmd.index('--append-system-prompt') + 1], kw['input']))
            from types import SimpleNamespace as N
            return N(returncode=0, stdout=json.dumps({'result': yanitlar[len(cagrilar) - 1], 'modelUsage': {'m1': {}}}))

        _, _, kul = self.c(veri_olustur(62), kayitlar=[k1, k2], web=True, runner=runner)
        self.assertEqual(len(cagrilar), 2)
        (s1, u1), (s2, u2) = cagrilar
        h = lambda s: s[s.index('<grup_hafizasi>'):s.index('</grup_hafizasi>')]  # noqa: E731
        self.assertEqual(h(s1), h(s2))
        d = lambda u: u[u.index(f'<{hafiza_snapshot.BLOK_AD}>'):u.index(f'</{hafiza_snapshot.BLOK_AD}>')]  # noqa: E731
        self.assertEqual(d(u1), d(u2))
        self.assertEqual(kul['delta_kayit'], 1)

    def test_log_yalniz_sayilar_ve_sabit_etiket(self):
        yollar = self.y
        kul = {'delta_kayit': 2, 'delta_kart': 1, 'snapshot_neden': 'delta', 'gun_neden': 'sabit'}
        cevapci.log(yollar, SIMDI, 'm1', 'cevap', 'gonderildi', 10, kullanim=kul)
        satir = json.loads(yollar.cevapci_log.read_text().splitlines()[-1])
        self.assertEqual((satir['delta_kayit'], satir['delta_kart'], satir['snapshot_neden']), (2, 1, 'delta'))
        cevapci.log(yollar, SIMDI, 'm2', 'cevap', 'gonderildi', 10,
                    kullanim={'snapshot_neden': 'ICERIK <x>', 'delta_kayit': 'HAFIZA', 'delta_kart': True})
        satir = json.loads(yollar.cevapci_log.read_text().splitlines()[-1])
        self.assertNotIn('snapshot_neden', satir)
        self.assertNotIn('delta_kayit', satir)
        self.assertNotIn('delta_kart', satir)  # bool sayı değildir (`type is int` filtresi)


class UcdanUcaTest(Ek14Temel):
    """Gerçek `cevapla` turu (sahte Instagram + sahte model): cevabın kendi `hafiza_ekle` kaydı sonraki cevabın sistemini bozmaz."""

    def _runner(self, cmd, input, **kw):
        if 'kalıcı bilgileri özetle' in input:
            return zarf('{"ekle":[],"guncelle":[],"sil":[]}')
        return super()._runner(cmd, input, **kw)

    def sistemler(self):
        return [c.args[0][c.args[0].index('--append-system-prompt') + 1] for c in self.runner.call_args_list
                if '--append-system-prompt' in c.args[0] and 'cevap' == __import__('tests.test_ek14', fromlist=['ayir']).ayir(c.args[0], c.kwargs['input'])]

    def sor(self, i, metin):
        self.simdi += timedelta(minutes=1)
        self.yeni(i, metin)
        self.assertEqual(self.sci()[0], 0)

    def kur(self, **ek):
        from tests.test_cevapci import ARKADAS
        self.config['cevapci'].update(grup_hafiza=True, kisi_kartlari=True, gun_baglami=True, gun_onbellegi=True,
                                      gun_onbellegi_n=50, onbellek_ttl='1h', **ek)
        json_yaz(self.y.config, self.config)
        t = iso(SIMDI - timedelta(days=1))
        json_yaz(self.y.grup_hafiza, {'thread_id': ARKADAS, 'kayitlar': [
            {'id': 'e1', 'metin': 'E2E_ESKI_KAYIT', 'tur': 'bilgi', 'tarih': '2026-11-29', 'gecerlilik': None,
             'eklendi': t, 'guncellendi': t, 'kaynak_mesaj_idleri': ['1']}]})
        kisi_kart.kaydet(self.y, ARKADAS, {'kartlar': {'aylin_t': {'kullanici': 'aylin_t', 'ad': 'Aylin Test', 'metin': 'E2E_ADA_KARTI',
                                                                   'guncellendi': t, 'kaynak_mesaj_idleri': ['1']}},
                                           'imlec': None, 'bekleyen': [], 'uyeler': [{'uid': '2', 'kullanici': 'aylin_t', 'ad': 'Aylin Test'}]})
        self.enterContext(patch.object(gun_baglami, 'SESSIZ', timedelta(days=2)))
        self.baslat(*self.gecmis(60, bas_yas=8 * 3600))

    def test_cevabin_hafiza_ekle_kaydi_sistemi_bozmaz_sonraki_istemde_delta(self):
        self.kur(hafiza_snapshot=True)
        self.cevaplar['cevap'] = json.dumps({'cevap_ver': True, 'cevap': 'Yanıt.', 'hafiza_ekle': [
            {'metin': 'E2E_YENI_KAYIT', 'tur': 'bilgi', 'tarih': '2026-11-30', 'gecerlilik': None,
             'kaynak_mesaj_idleri': ['500']}]})
        self.sor(500, '@okuyucu cuma planı ne?')
        self.cevaplar['cevap'] = '{"cevap_ver":true,"cevap":"Yanıt."}'
        self.assertIn('E2E_YENI_KAYIT', self.y.grup_hafiza.read_text())          # kayıt eklendi
        self.sor(501, '@okuyucu yeni kayıt neydi?')
        self.sor(502, '@okuyucu bir daha')
        s = self.sistemler()
        self.assertEqual(len(s), 3)
        self.assertEqual(s[0].encode(), s[1].encode())                            # kayıt eklendi ama sistem aynı
        self.assertEqual(s[1].encode(), s[2].encode())
        self.assertIn('E2E_ESKI_KAYIT', s[0])
        self.assertIn('E2E_ADA_KARTI', s[0])
        self.assertNotIn('E2E_YENI_KAYIT', s[1])
        girdiler = self.istemler()
        self.assertNotIn('E2E_YENI_KAYIT', girdiler[0])
        self.assertEqual(girdiler[1].count('E2E_YENI_KAYIT'), 1)
        self.assertEqual(girdiler[2].count('E2E_YENI_KAYIT'), 1)
        loglar = [l for l in self.loglar() if l.get('karar') == 'cevap']
        self.assertEqual([l.get('snapshot_neden') for l in loglar], ['ilk', 'devam', 'devam'])
        self.assertEqual([l.get('delta_kayit') for l in loglar], [0, 1, 1])
        self.assertEqual([l.get('delta_kart') for l in loglar], [0, 0, 0])
        self.assertNotIn('E2E_', self.y.cevapci_log.read_text())                  # log içeriksiz
        self.assertNotIn('E2E_', self.y.gun_onbellek.read_text())
        self.assertEqual(oct(self.y.hafiza_snapshot.stat().st_mode & 0o777), '0o600')

    def test_kapaliyken_ek21_gibi_sistem_degisir_ve_snapshot_yok(self):
        self.kur()
        self.cevaplar['cevap'] = json.dumps({'cevap_ver': True, 'cevap': 'Yanıt.', 'hafiza_ekle': [
            {'metin': 'E2E_YENI_KAYIT', 'tur': 'bilgi', 'tarih': '2026-11-30', 'gecerlilik': None,
             'kaynak_mesaj_idleri': ['500']}]})
        self.sor(500, '@okuyucu cuma planı ne?')
        self.cevaplar['cevap'] = '{"cevap_ver":true,"cevap":"Yanıt."}'
        self.sor(501, '@okuyucu yeni kayıt neydi?')
        s = self.sistemler()
        self.assertNotEqual(s[0], s[1])
        self.assertIn('E2E_YENI_KAYIT', s[1])
        self.assertNotIn(hafiza_snapshot.BLOK_AD, self.istemler()[1])
        self.assertFalse(self.y.hafiza_snapshot.exists())
        self.assertNotIn('snapshot_neden', json.dumps(self.loglar()))


if __name__ == '__main__':
    unittest.main()
