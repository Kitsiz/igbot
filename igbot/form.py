import base64
import hmac
import ipaddress
import logging
import os
import re
import secrets
import socket
import stat
import threading
import time
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, quote_plus

from .depolama import Hata, Temizle, Yollar, atomik, dizin, json_yaz
from .instagram import hata_cevir
from .tarayici import GirisSonucu, SureDoldu, instagram_giris

SURE = 15 * 60
VARSAYILAN_IP = '127.0.0.1'  # başka cihazdan açmak için BIND_IP ile özel ağ adresi ver
TAILNET = (ipaddress.ip_network('100.64.0.0/10'), ipaddress.ip_network('fd7a:115c:a1e0::/48'))
HATALI = 'Geçersiz istek.'
KOD = re.compile(r'[0-9]{4,10}\Z')


def sifresiz(nesne, parola, kodlar=()):
    if isinstance(nesne, dict):
        return {k: sifresiz(v, parola, kodlar) for k, v in nesne.items()
                if not re.search(r'pass(?:word|wd)|verification_code|security_code', k, re.I)}
    if isinstance(nesne, list):
        return [sifresiz(n, parola, kodlar) for n in nesne]
    if isinstance(nesne, str) and (
        nesne in (parola, *kodlar) or any(len(s) >= 6 and s in nesne for s in
                                        {parola, quote(parola, safe=''), quote_plus(parola)})
    ):
        raise ValueError('Oturum verisi güvenle kaydedilemedi.')
    return nesne


def _hata_gunlugu(yollar, hata, mesaj, sirlar):
    # Playwright/HTTP hata nesneleri DOM değerleri, istek başlıkları ve ham çerezler içerebilir.
    # Bunların ham metni asla yazılmaz: tür + uygulamanın kısa, güvenli açıklaması.
    kaynak = hata.__cause__ or hata
    temizle = Temizle([s for s in sirlar if s])
    metin = ' '.join(temizle(mesaj).split())[:400]
    dizin(yollar.durum)
    fd = os.open(yollar.form_hata, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        s = os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid != os.getuid() or s.st_nlink != 1:
            return
        os.fchmod(fd, 0o600)
        os.write(fd, f'{type(kaynak).__module__}.{type(kaynak).__name__}: {metin}\n'.encode('utf-8', 'replace'))
    finally:
        os.close(fd)


class Akis:
    def __init__(self, yollar, giris, son):
        self.yollar, self.giris, self.son = yollar, giris, son
        self.kosul = threading.Condition()
        self.asama, self.mesaj = 'form', ''
        self.secenekler, self.resim, self.yanit = {}, None, None
        self.kodlar = set()
        self.isci = None
        self.durdur = threading.Event()
        self.kapali = threading.Event()

    def kalan(self):
        sure = self.son - time.monotonic()
        if self.kapali.is_set() or sure <= 0:
            raise SureDoldu
        return sure

    def _degistir(self, asama, mesaj='', secenekler=None, resim=None):
        self.asama, self.mesaj = asama, mesaj
        self.secenekler, self.resim = secenekler or {}, resim
        self.kosul.notify_all()

    def iste(self, asama, mesaj, *, secenekler=(), resim=None):
        with self.kosul:
            self.kalan()
            temiz = {secrets.token_urlsafe(12): ad for ad in secenekler
                     if not any(s in ad for s in self.kodlar)}
            self._degistir(asama, mesaj, temiz, resim)
            if not self.kosul.wait_for(lambda: self.yanit is not None or self.kapali.is_set(), self.kalan()):
                raise SureDoldu
            self.kalan()
            yanit, self.yanit = self.yanit, None
            return yanit

    def _calis(self, kullanici, parola):
        try:
            sonuc = self.giris(kullanici, parola, self, self.yollar)
            if not isinstance(sonuc, GirisSonucu) or not sonuc.ayarlar or not sonuc.cerezler:
                raise ValueError('Oturum verisi eksik.')
            ayar = sifresiz(sonuc.ayarlar, parola, self.kodlar)
            cerez = sifresiz(sonuc.cerezler, parola, self.kodlar)
            with self.kosul:
                self.kalan()
                dizin(self.yollar.gizli)
                json_yaz(self.yollar.web_cerezleri, cerez)
                json_yaz(self.yollar.oturum, ayar)
                self.kodlar.clear()
                self._degistir('tamam', 'giriş tamam')
        except Exception as exc:
            mesaj = 'Giriş süresi doldu.' if isinstance(exc, SureDoldu) else hata_cevir(exc).mesaj
            try:
                _hata_gunlugu(self.yollar, exc, mesaj, [parola, *self.kodlar])
            except OSError:
                pass
            with self.kosul:
                self.kodlar.clear()
                self._degistir('hata', mesaj)

    def al(self, alanlar):
        with self.kosul:
            if time.monotonic() >= self.son or self.kapali.is_set():
                return False
            if self.asama in {'form', 'hata'} and set(alanlar) == {'kullanici', 'parola'}:
                kullanici, parola = alanlar['kullanici'].strip(), alanlar['parola']
                if not kullanici or len(kullanici) > 150 or not parola or len(parola) > 1024:
                    return False
                self._degistir('bekle')
                self.isci = threading.Thread(target=self._calis, args=(kullanici, parola))
                self.isci.start()
            elif self.asama == 'kod' and set(alanlar) == {'kod'} and KOD.fullmatch(alanlar['kod'].strip()):
                self.yanit = alanlar['kod'].strip()
                self.kodlar.add(self.yanit)
                self._degistir('bekle')
            elif self.asama == 'onay' and alanlar == {'onay': 'devam'}:
                self.yanit = True
                self._degistir('bekle')
            elif self.asama == 'secim' and set(alanlar) == {'secim'} and alanlar['secim'] in self.secenekler:
                self.yanit = self.secenekler[alanlar['secim']]
                self._degistir('bekle')
            else:
                return False
            self.kosul.wait_for(lambda: self.asama != 'bekle' or self.kapali.is_set(),
                                max(0, min(3, self.son - time.monotonic())))
            return True

    def kapat(self):
        with self.kosul:
            self.kapali.set()
            self.kosul.notify_all()
        if self.isci is not None:
            self.isci.join()


class FormSunucu(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        pass


class FormIPv6(FormSunucu):
    address_family = socket.AF_INET6


def _isleyici(yol, akis):
    class Form(BaseHTTPRequestHandler):
        def setup(self):
            super().setup()
            self.connection.settimeout(10)

        def log_message(self, *_):
            pass

        def _yanit(self, durum, govde):
            veri = govde.encode('utf-8')
            self.send_response(durum)
            self.send_header('Content-Type', 'text/html; charset=utf-8')
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Content-Security-Policy', "default-src 'none'; img-src data:; form-action 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Length', str(len(veri)))
            self.end_headers()
            self.wfile.write(veri)

        def send_error(self, code, *_args, **_kwargs):
            self._yanit(code, HATALI)

        def _dogru_yol(self):
            if not hmac.compare_digest(self.path.encode('utf-8'), yol.encode('ascii')):
                self._yanit(404, 'Sayfa yok.')
                return False
            return True

        def _sayfa(self):
            with akis.kosul:
                asama, mesaj, secenekler, resim = akis.asama, akis.mesaj, akis.secenekler, akis.resim
            form, ek = '', ''
            if asama in {'form', 'hata'}:
                form = ('<label>Kullanıcı adı <input name="kullanici" required autocomplete="username"></label><br>'
                        '<label>Şifre <input type="password" name="parola" required autocomplete="off"></label><br>'
                        '<button>Gönder</button>')
            elif asama == 'kod':
                form = ('<label>Kod <input name="kod" inputmode="numeric" required autocomplete="one-time-code"></label><br>'
                        '<button>Gönder</button>')
            elif asama == 'onay':
                form = '<button name="onay" value="devam">Devam</button>'
            elif asama == 'secim':
                if resim:
                    ek = f'<img width="480" alt="Instagram ekranı" src="data:image/jpeg;base64,{base64.b64encode(resim).decode("ascii")}">'
                form = ''.join(f'<button name="secim" value="{kimlik}">{escape(ad)}</button>'
                               for kimlik, ad in secenekler.items())
                if not secenekler:
                    mesaj = 'Instagram bu formda devam edilemeyen bir ekran gösterdi. Kurulum sorumlusuna bildir.'
            elif asama == 'bekle':
                ek = f'<meta http-equiv="refresh" content="2;url={yol}">'
                mesaj = 'Instagram yanıtı bekleniyor. Tekrar gönderme.'
            if form:
                form = f'<form method="post" action="{yol}" autocomplete="off">{form}</form>'
            self._yanit(400 if asama == 'hata' else 200,
                        f'<!doctype html><meta charset="utf-8"><title>Instagram girişi</title>'
                        f'<h1>Instagram girişi</h1><p>{escape(mesaj)}</p>{ek}{form}')
            if asama == 'tamam':
                akis.durdur.set()

        def do_GET(self):
            if self._dogru_yol():
                self._sayfa()

        def do_POST(self):
            if not self._dogru_yol():
                return
            try:
                n = int(self.headers.get('Content-Length', ''))
                if not 0 < n <= 8192 or self.headers.get_content_type() != 'application/x-www-form-urlencoded':
                    raise ValueError
                ham = self.rfile.read(n)
                if len(ham) != n:
                    raise ValueError
                veri = parse_qs(ham.decode('utf-8'), strict_parsing=True,
                                keep_blank_values=True, max_num_fields=3, errors='strict')
                if any(len(v) != 1 for v in veri.values()):
                    raise ValueError
            except (ValueError, OSError):
                return self._yanit(400, HATALI)
            if not akis.al({k: v[0] for k, v in veri.items()}):
                return self._yanit(400, HATALI)
            self._sayfa()

    return Form


def sun(bind_ip, port, url_dosyasi, *, yollar, giris=instagram_giris, sure=SURE, yerel=False):
    ip = ipaddress.ip_address(bind_ip)
    if not (any(ip in net for net in TAILNET) or (yerel and ip.is_loopback)):
        return 5
    logging.disable(logging.CRITICAL)
    son = time.monotonic() + sure
    akis = Akis(yollar, giris, son)
    yol = '/' + secrets.token_urlsafe(32)
    sinif = FormIPv6 if ip.version == 6 else FormSunucu
    try:
        with sinif((str(ip), port), _isleyici(yol, akis)) as srv:
            adres = f'[{ip}]' if ip.version == 6 else str(ip)
            atomik(url_dosyasi, f'http://{adres}:{srv.server_port}{yol}\n')
            while not akis.durdur.is_set() and time.monotonic() < son:
                srv.timeout = max(0, min(0.15, son - time.monotonic()))
                srv.handle_request()
    finally:
        akis.kapat()
    return 0 if akis.durdur.is_set() else 2


def main(argv):
    # Playwright protokol tanılaması kimlik bilgisi içerebilir; bu süreçte kapalı.
    for ad in ('DEBUG', 'PWDEBUG', 'DEBUG_FILE', 'NODE_DEBUG', 'SSLKEYLOGFILE'):
        os.environ.pop(ad, None)
    os.umask(0o077)
    if len(argv) != 1:
        return 2
    try:
        return sun(os.getenv('BIND_IP', VARSAYILAN_IP), int(os.getenv('PORT', '8765')), Path(argv[0]), yollar=Yollar.ev(),
                   yerel=True)  # yalnız bu makine (127.0.0.1) veya Tailscale ağı (100.64.0.0/10)
    except (OSError, ValueError, KeyboardInterrupt):
        return 5
