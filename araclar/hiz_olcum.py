#!/usr/bin/env python3
"""Ek 13 hız ölçümü: aynı kısa istem ve aynı tam bot istemi (SAHTE bağlam) ile chatgpt (SIWC, doğrudan Responses
API) vs codex (Codex CLI) vs claude-code adaptörleri; her biri N kez (varsayılan 5), sıra her turda döner.
Yalnız süre + başarı yazdırır (cevap metni yazdırılmaz). Instagram'a bağlanmaz, hiçbir şey göndermez; canlı durum
dizinine dokunmaz (geçici durum dizini). Gerçek kota harcar: 3 adaptör × 2 vaka × N çağrı.

    .venv/bin/python araclar/hiz_olcum.py [--tekrar 5] [--adaptorler chatgpt,codex,claude-code] [--web]
    .venv/bin/python araclar/hiz_olcum.py --gun-baglami --tekrar 3 --adaptorler chatgpt   # Ek 14

Ek 14 (`--gun-baglami`): `bot` vakasına ek olarak `gun` vakası = aynı soru + SAHTE 400 mesajlık bir gün
(`gun_baglami.baglama_ekle` ile, canlıdaki gibi `gunun_mesajlari` + son 15). Her vaka için bir kez
`ISTEM vaka=… karakter=… tahmini_token=…` yazar; chatgpt adaptöründe gerçek `girdi_token` (API kullanımı) da
OLCUM satırına eklenir. Yine yalnız sayılar; istem/cevap metni yazdırılmaz.

chatgpt girişi yoksa hiçbir model çağrılmadan `HATA giris_gerekli` ile çıkar (kod 3).
"""
import argparse
import json
import statistics
import subprocess
import sys
import tempfile
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from igbot import ayiklayici, cevapci, chatgpt, gun_baglami, mesajlar, okul_bilgi  # noqa: E402
from igbot.depolama import Hata, Temizle, Yollar  # noqa: E402

MODELLER = {'chatgpt': 'gpt-6.2-sol', 'codex': 'gpt-6.2-sol', 'claude-code': 'claude-sonnet-5-5'}
KISA_ISTEM = 'Bu bir hız ölçümüdür. Yalnız {"cevap": "tamam"} JSON nesnesini döndür.'
KISA_SEMA = {'type': 'object', 'properties': {'cevap': {'type': 'string'}}, 'required': ['cevap'],
             'additionalProperties': False}
PROGRAM = '''# ORNEK 2. sınıf güz (SAHTE ölçüm programı)
| Gün | Saat | Ders | Grup | Oda |
|---|---|---|---|---|
| Salı | 09:15-11:00 | ALG (ders) | hepsi | 4302 |
| Salı | 13:15-15:00 | Java (lab) | 1. grup | 1503 |
| Perşembe | 09:15-11:00 | WEBP (ders) | hepsi | 2140 |
'''
SON = [{'gonderen': 'Berk', 'metin': 'akşam kim online'}, {'gonderen': 'Deniz', 'metin': 'ben 9 gibi'},
       {'gonderen': 'Ali', 'metin': 'alg çalışan var mı ya'}]


# Ek 14: sahte gün (gerçek grup içeriği DEĞİL). 400 mesaj, 4 kişi + bot, kısa günlük sohbet satırları.
UYELER = [{'pk': '11', 'full_name': 'Berk Sahte', 'username': 'berk_sahte'},
          {'pk': '12', 'full_name': 'Deniz Sahte', 'username': 'deniz_sahte'},
          {'pk': '13', 'full_name': 'Ali Sahte', 'username': 'ali_sahte'},
          {'pk': '14', 'full_name': 'Ece Sahte', 'username': 'ece_sahte'}]
BOT_PK = '99'
SATIRLAR = ('akşam kim online', 'ben 9 gibi gelirim', 'alg çalışan var mı ya', 'yarınki lab kaçta başlıyordu',
            'sanırım 13:15te, 1503 numaralı labda', 'hocaya mail atan oldu mu ödev için',
            'maç kaç kaç bitti dün', 'bence bu hafta sınav yok ama emin değilim', 'kantinde tost bitti yine',
            'cuma halı saha var mı', 'var 20:00de, 6 kişiyiz şu an', 'java ödevinde 3. soruyu anlayan',
            'arraylist mi kullanıyoruz linkedlist mi', 'ikisi de olur bence ama hocanın örneği arraylist',
            'otobüs yine gelmedi', 'webp notları drivea yüklendi mi', 'yükledim az önce, 4. hafta eksik',
            'bugün yemekhane ne var', 'mercimek ve pilav', 'kim gelir kütüphaneye 3te')


def sahte_gun(simdi, adet=400):
    bas = gun_baglami.gun_basi(simdi)
    son = simdi - timedelta(minutes=1)
    adim = max(1, int((son - bas).total_seconds() // adet))
    veri = gun_baglami.bos('9002', simdi)
    kisiler = [u['pk'] for u in UYELER] + [BOT_PK]
    for i in range(adet):
        t = bas + timedelta(seconds=adim * i)
        metin = SATIRLAR[(i * 7) % len(SATIRLAR)] + ('' if i % 3 else f' ({i})')
        veri['mesajlar'].append({'id': f'g{i}', 'uid': kisiler[i % len(kisiler)], 'zaman': mesajlar.iso(t),
                                 'metin': metin})
    return veri


def gun_icerigi(simdi, butce=gun_baglami.VARSAYILAN_TOKEN):
    """Canlı cevap yolundaki gibi: son 15 mesaj `son_mesajlar`, gerisi `gunun_mesajlari`."""
    veri = sahte_gun(simdi)
    kim = gun_baglami._etiketci(UYELER, BOT_PK)
    son15 = veri['mesajlar'][-cevapci.BAGLAM:]
    icerik = {'soran': kim('13'), 'soru': '@ornek_bot sabah lab için ne demiştik, kaçta ve nerede?',
              'yanitlanan_gonderen': '', 'yanitlanan_mesaj': '',
              'son_mesajlar': [{'gonderen': kim(m['uid']), 'metin': m['metin']} for m in son15]}
    oncekiler = [{'item_id': m['id'], 'timestamp': int(gun_baglami._z(m['zaman']).timestamp() * 1_000_000)}
                 for m in son15]
    soru = {'item_id': 'soru', 'timestamp': int(simdi.timestamp() * 1_000_000)}
    return gun_baglami.baglama_ekle(icerik, veri, oncekiler, soru, UYELER, BOT_PK, butce, Temizle())


def istem_olcusu(icerik, bilgi, simdi, web):
    metin = cevapci.istem(icerik, bilgi, simdi, PROGRAM, web=web)
    return len(metin), gun_baglami.tahmin(metin)


def sahte_bilgi(simdi):
    yerel = simdi.astimezone(mesajlar.YEREL).date()
    return okul_bilgi.icerik({
        'etkinlikler': [{'tur': 'sinav', 'ders': 'ALG', 'baslik': 'ALG ara sınavı',
                         'tarih': (yerel + timedelta(days=3)).isoformat(), 'baslangic': '10:00', 'bitis': '12:00',
                         'yer': '4302', 'aciklama': 'Hesap makinesi serbest.', 'guven': 'yuksek'}],
        'duyurular': [{'ozet': 'Java lab ödevi Moodle üzerinden pazar 23:59a kadar yüklenecek.'}],
        'iletisim': []}, simdi)


def kisa(yol, model, yollar, runner):
    ham, _ = ayiklayici.ADAPTORLER[yol](KISA_ISTEM, model, yollar, runner, sema=KISA_SEMA, zaman_asimi=120)
    veri = ayiklayici._json(ham)
    if not isinstance(veri, dict) or not isinstance(veri.get('cevap'), str) or not veri['cevap'].strip():
        raise ayiklayici.ModelHatasi('bicim')


def bot(yol, model, yollar, runner, *, simdi, bilgi, web, baglam=None):
    baglam = baglam or {'soran': 'Ali', 'soru': '@ornek_bot ALG sınavı ne zaman?', 'yanitlanan_gonderen': '',
                        'yanitlanan_mesaj': '', 'son_mesajlar': SON}
    metin, _ = cevapci.model_cevabi(baglam, bilgi, simdi, model, yol, yollar, runner, Temizle(), web=web)
    if not metin:
        raise ayiklayici.ModelHatasi('bos_cevap')


def olc(adaptorler, tekrar, yollar, runner, *, web=False, yaz=print, saat=time.monotonic, simdi=None, gun=False):
    simdi = simdi or datetime.now(UTC)
    bilgi = sahte_bilgi(simdi)
    vakalar = {'kisa': kisa, 'bot': lambda y, m, yl, r: bot(y, m, yl, r, simdi=simdi, bilgi=bilgi, web=web)}
    sayac = []
    if gun:  # Ek 14: gün bağlamsız (son 15) vs 400 mesajlık gün; yalnız bot istemleri
        gun_baglam = gun_icerigi(simdi)
        son15 = {k: v for k, v in gun_baglam.items() if k not in ('gunun_mesajlari', 'gunun_ozeti')}
        vakalar = {'bot': lambda y, m, yl, r: bot(y, m, yl, r, simdi=simdi, bilgi=bilgi, web=web, baglam=son15),
                   'gun': lambda y, m, yl, r: bot(y, m, yl, r, simdi=simdi, bilgi=bilgi, web=web, baglam=gun_baglam)}
        for vaka, b in (('bot', son15), ('gun', gun_baglam)):
            karakter, token = istem_olcusu(b, bilgi, simdi, web)
            yaz(f'ISTEM vaka={vaka} karakter={karakter} tahmini_token={token} '
                f'gun_mesaji={len(b.get("gunun_mesajlari", []))}')
        asil = ayiklayici.ADAPTORLER['chatgpt']

        def sayacli(*a, **kw):  # gerçek girdi token sayısı (yalnız sayı)
            k = {}
            try:
                return asil(*a, kullanim=k, **kw)
            finally:
                sayac.append(k.get('input_tokens'))
    sonuc = []
    for n in range(tekrar):
        sira = adaptorler[n % len(adaptorler):] + adaptorler[:n % len(adaptorler)]
        for vaka, f in vakalar.items():
            for yol in sira:
                t0 = saat()
                hata = None
                sayac.clear()
                try:
                    if gun and yol == 'chatgpt':
                        with patch.dict(ayiklayici.ADAPTORLER, {'chatgpt': sayacli}):
                            f(yol, MODELLER[yol], yollar, runner)
                    else:
                        f(yol, MODELLER[yol], yollar, runner)
                except Hata as e:
                    hata = getattr(e, 'tur', None) or 'hata'
                except (OSError, subprocess.SubprocessError, ValueError, TypeError, RecursionError) as e:
                    hata = ayiklayici.hata_turu(e)
                sure = round(saat() - t0, 2)
                sonuc.append({'adaptor': yol, 'vaka': vaka, 'sure_sn': sure, 'basari': hata is None})
                yaz(f'OLCUM adaptor={yol} vaka={vaka} n={n + 1} sure_sn={sure} basari={"evet" if hata is None else "hayir"}'
                    + (f' hata={hata}' if hata else '')
                    + (f' girdi_token={",".join(str(x) for x in sayac)}' if gun and sayac else ''))
    for yol in adaptorler:
        for vaka in vakalar:
            k = [s for s in sonuc if s['adaptor'] == yol and s['vaka'] == vaka]
            iyi = [s['sure_sn'] for s in k if s['basari']]
            ozet = (f'medyan_sn={statistics.median(iyi):.2f} min_sn={min(iyi):.2f} max_sn={max(iyi):.2f}'
                    if iyi else 'medyan_sn=- min_sn=- max_sn=-')
            yaz(f'OZET adaptor={yol} model={MODELLER[yol]} vaka={vaka} basari={len(iyi)}/{len(k)} {ozet}')
    return sonuc


def main(argv=None, *, gizli=None, runner=subprocess.run, yaz=None):
    yaz = yaz or (lambda s: print(s, flush=True))
    a = argparse.ArgumentParser(prog='hiz_olcum.py')
    a.add_argument('--tekrar', type=int, default=5)
    a.add_argument('--adaptorler', default='chatgpt,codex,claude-code')
    a.add_argument('--web', action='store_true', help='Bot vakasında web aramasını aç (canlı cevapçı gibi).')
    a.add_argument('--gun-baglami', action='store_true', help='Ek 14: son 15 vs sahte 400 mesajlık gün bağlamı.')
    a.add_argument('--json', dest='json_yolu', help='Ham sonuçları bu dosyaya yaz (yalnız süre/başarı).')
    arg = a.parse_args(argv)
    adaptorler = [x for x in arg.adaptorler.split(',') if x]
    if not adaptorler or any(x not in MODELLER for x in adaptorler) or not 1 <= arg.tekrar <= 50:
        yaz('HATA arguman')
        return 2
    gizli = gizli or Yollar.ev().gizli
    if 'chatgpt' in adaptorler and not chatgpt.durum(Yollar(Path('/nonexistent'), gizli))['bagli']:
        yaz('HATA giris_gerekli: önce `.venv/bin/python araclar/chatgpt_giris.py` ile ChatGPT girişi yapılmalı.')
        return 3
    with tempfile.TemporaryDirectory(prefix='igbot-hiz-') as g:
        yollar = Yollar(Path(g) / 'durum', gizli)
        yollar.durum.mkdir(mode=0o700)
        (yollar.durum / 'ders-programi.md').write_text(PROGRAM, encoding='utf-8')
        sonuc = olc(adaptorler, arg.tekrar, yollar, runner, web=arg.web, yaz=yaz, gun=arg.gun_baglami)
    if arg.json_yolu:
        Path(arg.json_yolu).write_text(json.dumps(sonuc, ensure_ascii=False, indent=1), encoding='utf-8')
    return 0 if all(s['basari'] for s in sonuc) else 1


if __name__ == '__main__':
    raise SystemExit(main())
