"""Ek 6: aynı sentetik fotoğrafla iki Claude çağrısı; Instagram/CDN/gerçek gönderim yok."""
import argparse
import io
import json
import subprocess
import tempfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

from igbot import resimler
from igbot.cli import main
from igbot.depolama import Yollar, dizin, json_oku, json_yaz
from igbot.mesajlar import iso
from tests.sahte import SIMDI, TID
from tests.test_cevapci import ARKADAS, IkiGrup, soru
from tests.test_resimler import foto


def tek_cagri():
    yapildi = False

    def runner(*args, **kwargs):
        nonlocal yapildi
        if yapildi:
            raise ValueError('Kuru deneme çağrı sınırı.')
        yapildi = True
        return subprocess.run(*args, **kwargs)

    return runner


def main_deneme(komut):
    im = Image.new('RGB', (900, 360), 'white')
    font = ImageFont.load_default(size=48)
    ImageDraw.Draw(im).multiline_text((55, 40), 'WEBP exam\n14 Dec 2026 - 10:00\nRoom 4302', fill='black', font=font, spacing=18)
    with io.BytesIO() as buf:
        im.save(buf, 'PNG')
        jpeg = resimler.jpeg_yap(buf.getvalue(), 'PNG')
    assert jpeg is not None
    with tempfile.TemporaryDirectory() as tmp, patch.object(resimler, 'indir', return_value=jpeg):
        y = Yollar(Path(tmp) / 'durum', Path(tmp) / 'gizli')
        dizin(y.durum)
        dizin(y.gizli)
        json_yaz(y.oturum, {'cookies': {'ds_user_id': '1'}})
        json_yaz(y.config, {'thread_id': TID, 'grup': 'Sahte okul grubu',
                            'cevapci': {'etkin': True, 'thread_id': ARKADAS}})
        sahte = IkiGrup()
        sahte.okul = [foto(3), soru(2, 'Merhaba.', yas=11), soru(1, 'Hoca notları paylaştı.', yas=12)]
        ortak = dict(yollar=y, istemci_fabrika=lambda: sahte, simdi=lambda: SIMDI)
        okul = main(['kontrol', '--gun', '14'], runner=tek_cagri(), **ortak) if komut != 'cevapla' else None
        arkadas = None
        if komut != 'kontrol':
            # Arkadaş denemesinde cevabı okul önbelleğinden değil görselden çıkar.
            json_yaz(y.okul_bilgi, {'thread_id': TID, 'guncellendi': iso(SIMDI)})
            json_yaz(y.cevapci_durum, {'thread_id': ARKADAS, 'imlec': {'id': '1', 'zaman': iso(SIMDI)},
                                      'gonderimler': [], 'cevaplanan': []})
            sahte.account_info = lambda: SimpleNamespace(pk=1, username='ornek_bot')
            sahte.arkadas = [foto(2, '@ornek_bot bu ne diyor?'), soru(1, 'Merhaba.', yas=15)]
            arkadas = main(['cevapla'], runner=tek_cagri(), **ortak)
        hafiza = json_oku(y.resim_hafiza)
        print(json.dumps({'kontrol_cikis': okul, 'cevapla_cikis': arkadas,
                          'sahte_gonderim': sahte.gonderimler[0][0] if sahte.gonderimler else None,
                          'okul_ozeti_saklandi': f'{TID}:3' in hafiza,
                          'arkadas_ozeti_saklandi': f'{ARKADAS}:2' in hafiza}, ensure_ascii=False))
        return okul or arkadas or int(komut != 'kontrol' and not sahte.gonderimler)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('komut', nargs='?', choices=('ikisi', 'kontrol', 'cevapla'), default='ikisi')
    raise SystemExit(main_deneme(parser.parse_args().komut))
