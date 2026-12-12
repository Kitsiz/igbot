#!/usr/bin/env python3
"""Ek 13: "Sign in with ChatGPT" girişi (ChatGPT plan kullanımı izniyle). Sen çalıştırırsın;
açılan tarayıcıda hesabını seçip izin verir.

    .venv/bin/python araclar/chatgpt_giris.py [--sure 600]

Çıktı yalnız ilerleme satırları; başarıda `BASARILI` + model kimlikleri. Jeton/kod/URL YAZDIRILMAZ.
Kimlik bilgileri yalnız <gizli dizin>/chatgpt/ (varsayılan ~/.igbot/gizli/chatgpt/) (700 dizin, 600 dosya).
Çıkış kodları: 0 başarı, 2 zaman aşımı, 3 izin verilmedi, 4 plan izni yok, 5 ağ/sunucu, 6 kimlik doğrulama,
7 tarayıcı açılamadı, 1 diğer.
"""
import argparse
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from igbot import chatgpt  # noqa: E402
from igbot.depolama import Yollar  # noqa: E402

CIKIS = {'zaman_asimi': 2, 'izin_verilmedi': 3, 'plan_izni_yok': 4, 'kesif': 5, 'ag': 5, 'model_listesi': 5,
         'kimlik_gecersiz': 6, 'kimlik_servisi': 6, 'hesap_uyusmuyor': 6, 'kayit_tamamlanmadi': 6,
         'token_yaniti': 6, 'tarayici': 7}
HEDEF_MODEL = 'gpt-6.2-sol'


class TarayiciHatasi(chatgpt.GirisHatasi):
    pass


def sistem_tarayicisi(url):
    if urlsplit(url).scheme != 'https' or urlsplit(url).netloc != 'auth.openai.com':
        raise TarayiciHatasi('tarayici', 'Beklenmeyen giriş adresi.')
    try:
        p = subprocess.run(['open', url], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        raise TarayiciHatasi('tarayici', 'Sistem tarayıcısı açılamadı.') from None
    if p.returncode:
        raise TarayiciHatasi('tarayici', 'Sistem tarayıcısı açılamadı.')


def main(argv=None, *, yollar=None, saglayici=None, tarayici=None, yaz=None):
    yaz = yaz or (lambda s: print(s, flush=True))
    a = argparse.ArgumentParser(prog='chatgpt_giris.py', description='Sign in with ChatGPT (plan kullanımı)')
    a.add_argument('--sure', type=int, default=600, help='Tarayıcı onayı için en çok saniye (varsayılan 600).')
    arg = a.parse_args(argv)
    if not 1 <= arg.sure <= 3600:
        yaz('HATA arguman: --sure 1..3600')
        return 1
    yollar = yollar or Yollar.ev()
    yaz('BASLADI ChatGPT girişi: tarayıcıda hesabını seç ve "ChatGPT planını kullan" iznini ver.')
    try:
        modeller = chatgpt.giris(yollar, tarayici or sistem_tarayicisi, saglayici=saglayici, sure=arg.sure,
                                 ilerleme=yaz)
    except chatgpt.GirisHatasi as e:
        yaz(f'HATA {e.kod}: {e.aciklama}' if e.aciklama else f'HATA {e.kod}')
        if e.kod == 'plan_izni_yok':
            yaz('BILGI izni sonra açmak için girişi yeniden çalıştır ve plan kullanımını onayla.')
        return CIKIS.get(e.kod, 5 if e.kod.startswith(('http_', 'model_listesi')) else 1)
    except OSError:
        yaz('HATA depolama: kimlik dizini/dosyası güvenli değil veya yazılamadı.')
        return 1
    except KeyboardInterrupt:
        yaz('HATA iptal')
        return 130
    ids = [m['slug'] for m in modeller]
    yaz('BASARILI')
    yaz('MODELLER ' + (' '.join(ids) if ids else '(yok)'))
    yaz(f'HEDEF {HEDEF_MODEL} ' + ('var' if HEDEF_MODEL in ids else 'YOK'))
    yaz(f'BILGI bot istekleri ChatGPT planını kullanacak; kullanım/limit: {chatgpt.KULLANIM_URL}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
