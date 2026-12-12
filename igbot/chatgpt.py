"""Ek 13: "Sign in with ChatGPT" (ChatGPT plan kullanımı) ile doğrudan Responses API adaptörü.

Resmî akış (https://developers.openai.com/siwc/token-sharing-open-source):
- Kalıcı host kimliği `urn:uuid:<uuid4>` (host.json), ilk kayıtta `client_id=dynamic_agent_client` +
  `agent_name_hint` + `ext_agent_host_id`; tarayıcıda OAuth (PKCE S256, state, nonce), geri dönüş
  `http://127.0.0.1:<port>/auth/callback`. Verilen `client_id` kod değişiminden ÖNCE kaydedilir ve sonraki girişlerde
  yeniden kullanılır. ID jetonu JWKS ile (RS256) doğrulanır; `chatgpt.tokens.use.direct` kapsamı yoksa çağrı yapılmaz.
- Çağrı: `POST https://api.openai.com/v1/responses`, `Authorization: Bearer <erişim jetonu>`, `store: false`,
  `stream: true`; başarı yalnız `response.completed` ile. Erişim jetonu 1 saat, yenileme jetonu 30 gün ve her
  yenilemede döner (rotasyon) — yenilemeler dosya kilidiyle sıralanır, yeni jeton doğrulamadan önce kaydedilir.

Güvenlik:
- Kimlik bilgileri YALNIZ `<gizli>/chatgpt/` (700) altında 600 dosyalarda (atomik yazım). Jetonlar hiçbir çıktıya,
  loga veya istisna metnine girmez: tüm hatalar içeriksiz kısa türlerle (`ModelHatasi(tur)`, `GirisHatasi(kod)`).
- ARAÇ YOK: web=False iken istekte `tools` alanı hiç yok; web=True iken yalnız barındırılan `web_search`
  (sahibin kararı: ChatGPT uygulamasındaki gibi canlı web, `external_web_access: true`; arama,
  sayfa açma, sayfada bulma OpenAI sunucusunda çalışır, Mac'e/dosyalara erişim yok). Yanıtta mesaj/akıl yürütme (ve
  web=True iken yalnız `search`/`open_page`/`find_in_page` eylemli web_search_call) dışında bir öğe görülürse yanıt
  atılır (`arac_olayi`).
- Kota/limit hatasında sessiz model/sağlayıcı geçişi YOK: `kota` döner ve 10 dk yeni istek yapılmaz.
- Codex CLI'nin kimlik dosyası okunmaz/kopyalanmaz; bu bağlantı kendi SIWC kaydıdır.
"""
import base64
import calendar
import fcntl
import hashlib
import hmac
import json
import os
import re
import secrets
import stat
import threading
import time
import uuid
from contextlib import contextmanager
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import requests
from Cryptodome.Hash import SHA256
from Cryptodome.PublicKey import RSA
from Cryptodome.Signature import pkcs1_15

from .depolama import dizin, json_yaz


@dataclass(frozen=True)
class Saglayici:
    issuer: str = 'https://auth.openai.com'
    api: str = 'https://api.openai.com/v1'


SAGLAYICI = Saglayici()  # testler sahte yerel sunucuyla değiştirir
RESOURCE = 'https://api.openai.com/v1'
KAPSAM = 'openid profile email offline_access resource.invoke chatgpt.tokens.use.direct'
PLAN_KAPSAMI = 'chatgpt.tokens.use.direct'
UYGULAMA_ADI = 'insta-grup-bot'
DINAMIK = 'dynamic_agent_client'
GERI_DONUS_YOLU = '/auth/callback'
KULLANIM_URL = 'https://chatgpt.com/settings/usage'

BAGLANTI, HOST, MODELLER, KILIT, KOTA = 'baglanti.json', 'host.json', 'modeller.json', '.kilit', 'kota-bekle.json'
YENILEME_PAYI_SN = 120
KOTA_BEKLE_SN = 600
EN_BUYUK_AKIS = 4 * 1024 * 1024
HOST_DESENI = re.compile(r'urn:uuid:[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z')
KIMLIK_DESENI = re.compile(r'[A-Za-z0-9_-]{1,200}\Z')
GUVENLI_KOD = re.compile(r'[A-Za-z0-9_][A-Za-z0-9_.:-]{0,99}\Z')
EFOR_SIRASI = ('none', 'minimal', 'low', 'medium', 'high', 'xhigh', 'max')
VARSAYILAN_EFOR = 'low'  # gpt-6.2-sol `none` kabul etmez (resmî reasoning rehberi); Ek 12'de `low` çalıştı
WEB_ARACI = {'type': 'web_search', 'external_web_access': True}
KOTA_KODLARI = frozenset({'subscription_sharing_usage_limit_exceeded'})
YENIDEN_GIRIS_KODLARI = frozenset({'invalid_grant', 'invalid_refresh_token', 'token_expired', 'refresh_token_expired',
                                   'refresh_token_invalidated', 'refresh_token_reused', 'invalid_client'})
IZINLI_OGELER = frozenset({'message', 'reasoning'})
WEB_EYLEMLERI = frozenset({'search', 'open_page', 'find_in_page', None})
DESTEKSIZ_ALANLAR = ('background', 'conversation', 'max_output_tokens', 'max_tool_calls', 'metadata', 'moderation',
                     'multi_agent', 'prompt', 'prompt_cache_retention', 'safety_identifier', 'temperature',
                     'top_logprobs', 'top_p', 'truncation', 'user', 'previous_response_id')


class GirisHatasi(Exception):
    """Giriş/yenileme hatası. `kod` kısa ve içeriksizdir (jeton/kod/URL taşımaz)."""

    def __init__(self, kod, aciklama='', *, gecici=False, durum=None):
        super().__init__(kod)
        self.kod, self.aciklama, self.gecici, self.durum = kod, aciklama, gecici, durum


def _model_hatasi(tur):
    from .ayiklayici import ModelHatasi
    return ModelHatasi(tur)


# ----------------------------------------------------------------------------------------------- depolama

def klasor(yollar):
    return yollar.gizli / 'chatgpt'


def _hazirla(k):
    dizin(k.parent)
    dizin(k)


def _oku(yol):
    """600 + sahibi biz + düzenli dosya değilse OSError. Yoksa None."""
    try:
        fd = os.open(yol, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, encoding='utf-8') as f:
        s = os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or stat.S_IMODE(s.st_mode) != 0o600 or s.st_uid != os.getuid():
            raise OSError('ChatGPT kimlik dosyası izinleri geçersiz.')
        try:
            veri = json.load(f)
        except ValueError:
            raise OSError('ChatGPT kimlik dosyası okunamadı.') from None
    if not isinstance(veri, dict):
        raise OSError('ChatGPT kimlik dosyası okunamadı.')
    return veri


def _dizin_guvenli(k):
    d = k.lstat()
    if not stat.S_ISDIR(d.st_mode) or stat.S_IMODE(d.st_mode) != 0o700 or d.st_uid != os.getuid():
        raise OSError('ChatGPT kimlik dizini izinleri geçersiz.')


@contextmanager
def _kilit(k, bekle=45):
    fd = os.open(k / KILIT, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        son = time.monotonic() + bekle
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= son:
                    raise GirisHatasi('depolama_mesgul', 'Başka bir süreç ChatGPT bağlantısını güncelliyor.',
                                      gecici=True) from None
                time.sleep(0.1)
        yield
    finally:
        os.close(fd)


def host_kimligi(k):
    v = _oku(k / HOST)
    if v is None:
        kimlik = f'urn:uuid:{uuid.uuid4()}'
        json_yaz(k / HOST, {'surum': 1, 'id': kimlik})
        return kimlik
    if v.get('surum') != 1 or not isinstance(v.get('id'), str) or not HOST_DESENI.fullmatch(v['id']):
        raise GirisHatasi('host_gecersiz', 'host.json bozuk; silinmeden önce incelenmeli.')
    return v['id']


def _jetonsuz(kayit, durum):
    """Yenilenemeyen/çıkış: jetonları sil, kaydı (client_id, subject, host) koru."""
    sakla = {a: kayit[a] for a in ('surum', 'issuer', 'client_id', 'ext_agent_host_id', 'subject', 'email')
             if a in kayit}
    return {**sakla, 'durum': durum, 'scopes': [], 'kaydedildi': _zaman()}


def _zaman():
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())


def durum(yollar):
    """İçeriksiz bağlantı özeti (jeton yok)."""
    k = klasor(yollar)
    try:
        _dizin_guvenli(k)
        kayit = _oku(k / BAGLANTI) or {}
    except FileNotFoundError:
        kayit = {}
    except OSError:
        return {'bagli': False, 'plan': False, 'sebep': 'depolama'}
    plan = (kayit.get('durum') == 'bagli' and PLAN_KAPSAMI in (kayit.get('scopes') or [])
            and bool(kayit.get('refresh_token') or kayit.get('access_token')))
    return {'bagli': plan, 'plan': plan, 'kayitli': bool(kayit.get('client_id')),
            'durum': kayit.get('durum'), 'erisim_kalan_sn': int(kayit.get('expires_at', 0) - time.time()) if plan else None}


# --------------------------------------------------------------------------------------------- ağ yardımcıları

def _oturum():
    s = requests.Session()
    s.trust_env = False  # .netrc / ortam vekili / OPENAI_* başlıkları devreye girmez
    s.headers['User-Agent'] = f'{UYGULAMA_ADI}/ek13'
    return s


def _koken(url):
    p = urlsplit(url)
    return p.scheme, p.netloc


def _guvenli(deger, uzunluk=100):
    return deger if isinstance(deger, str) and len(deger) <= uzunluk and GUVENLI_KOD.fullmatch(deger) else None


def _hata_kodu(govde):
    """OAuth `{"error":"kod"}` veya Responses `{"error":{"code":..}}`; `detail` metni kod sayılmaz."""
    d = govde if isinstance(govde, dict) else {}
    for _ in range(4):
        if isinstance(d.get('error'), dict):
            d = d['error']
        elif isinstance(d.get('detail'), dict):
            d = d['detail']
        elif isinstance(d.get('response'), dict) and isinstance(d['response'].get('error'), dict):
            d = d['response']['error']
        else:
            break
    return _guvenli(d.get('error') if isinstance(d.get('error'), str) else d.get('code'))


_KESIF = {}


def kesif(ot, s):
    if s.issuer in _KESIF:
        return _KESIF[s.issuer]
    try:
        r = ot.get(s.issuer + '/.well-known/openid-configuration', timeout=(10, 20), allow_redirects=False)
        veri = r.json() if r.status_code == 200 else None
    except (requests.RequestException, ValueError):
        raise GirisHatasi('kesif', 'OpenAI giriş yapılandırması alınamadı.', gecici=True) from None
    if not isinstance(veri, dict) or veri.get('issuer') != s.issuer:
        raise GirisHatasi('kesif', 'OpenAI giriş yapılandırması doğrulanamadı.', gecici=True)
    for a in ('authorization_endpoint', 'token_endpoint', 'jwks_uri', 'revocation_endpoint'):
        v = veri.get(a)
        if a == 'revocation_endpoint' and v is None:
            continue
        if not isinstance(v, str) or _koken(v) != _koken(s.issuer):
            raise GirisHatasi('kesif', 'OpenAI giriş yapılandırması doğrulanamadı.', gecici=True)
    _KESIF[s.issuer] = veri
    return veri


def _b64(s):
    if not isinstance(s, str) or not re.fullmatch(r'[A-Za-z0-9_-]*', s):
        raise ValueError
    return base64.urlsafe_b64decode(s + '=' * (-len(s) % 4))


def kimlik_dogrula(ot, s, kes, id_token, client_id, *, nonce=None, simdi=None):
    """ID jetonu: RS256 imza (JWKS), iss, aud/azp, exp, iat, sub, nonce. Dönen: {sub, email}."""
    gecersiz = GirisHatasi('kimlik_gecersiz', 'ChatGPT kimliği doğrulanamadı.')
    try:
        p0, p1, p2 = id_token.split('.')
        baslik, yuk, imza = json.loads(_b64(p0)), json.loads(_b64(p1)), _b64(p2)
    except (ValueError, AttributeError):
        raise gecersiz from None
    if not isinstance(baslik, dict) or not isinstance(yuk, dict) or baslik.get('alg') != 'RS256':
        raise gecersiz
    try:
        r = ot.get(kes['jwks_uri'], timeout=(10, 15), allow_redirects=False)
        anahtarlar = r.json().get('keys') if r.status_code == 200 else None
    except (requests.RequestException, ValueError, AttributeError):
        anahtarlar = None
    if not isinstance(anahtarlar, list):
        raise GirisHatasi('kimlik_servisi', 'Kimlik doğrulama anahtarları alınamadı.', gecici=True)
    adaylar = [a for a in anahtarlar if isinstance(a, dict) and a.get('kty') == 'RSA'
               and a.get('use', 'sig') == 'sig' and (baslik.get('kid') is None or a.get('kid') == baslik.get('kid'))]
    dogru = False
    for a in adaylar:
        try:
            anahtar = RSA.construct((int.from_bytes(_b64(a['n']), 'big'), int.from_bytes(_b64(a['e']), 'big')))
            pkcs1_15.new(anahtar).verify(SHA256.new(f'{p0}.{p1}'.encode('ascii')), imza)
            dogru = True
            break
        except (ValueError, TypeError, KeyError):
            continue
    if not dogru:
        raise gecersiz
    simdi = time.time() if simdi is None else simdi
    aud = yuk.get('aud')
    aud_tamam = aud == client_id or (isinstance(aud, list) and client_id in aud
                                     and (len(aud) == 1 or yuk.get('azp') == client_id))
    if (yuk.get('iss') != s.issuer or not aud_tamam or ('azp' in yuk and yuk['azp'] != client_id)
            or not isinstance(yuk.get('exp'), (int, float)) or yuk['exp'] < simdi - 5
            or not isinstance(yuk.get('iat'), (int, float))
            or not isinstance(yuk.get('sub'), str) or not yuk['sub']
            or (nonce is not None and not (isinstance(yuk.get('nonce'), str)
                                           and hmac.compare_digest(yuk['nonce'], nonce)))):
        raise gecersiz
    return {'sub': yuk['sub'], **({'email': yuk['email']} if isinstance(yuk.get('email'), str) else {})}


def _token_istegi(ot, kes, alanlar):
    try:
        r = ot.post(kes['token_endpoint'], data=alanlar, headers={'Accept': 'application/json'},
                    timeout=(10, 30), allow_redirects=False)
    except requests.RequestException:
        raise GirisHatasi('ag', 'OpenAI giriş sunucusuna ulaşılamadı.', gecici=True) from None
    try:
        veri = r.json()
    except ValueError:
        veri = None
    if r.status_code != 200:
        kod = _hata_kodu(veri) or f'http_{r.status_code}'
        raise GirisHatasi(kod, 'Jeton isteği reddedildi.', gecici=r.status_code >= 500, durum=r.status_code)
    if not isinstance(veri, dict):
        raise GirisHatasi('token_yaniti', 'Jeton yanıtı geçersiz.')
    return veri


def _zaman_damgasi(v):
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return float(v)
    if isinstance(v, str):
        try:
            return float(calendar.timegm(time.strptime(v[:19], '%Y-%m-%dT%H:%M:%S')))  # UTC
        except ValueError:
            return None
    return None


def token_alanlari(veri, *, onceki_kapsam=None, yenileme=False):
    kapsam = veri.get('scope', ' '.join(onceki_kapsam) if onceki_kapsam is not None else None)
    if not isinstance(kapsam, str):
        raise GirisHatasi('token_yaniti', 'Verilen izinler doğrulanamadı.')
    kapsamlar = sorted(set(kapsam.split()))
    erisim = veri.get('access_token')
    if not isinstance(erisim, str) or not erisim:
        if yenileme or 'offline_access' in kapsamlar or PLAN_KAPSAMI in kapsamlar:
            raise GirisHatasi('token_yaniti', 'İstenen kimlik bilgileri dönmedi.')
        return {'scopes': kapsamlar}
    sure = veri.get('expires_in')
    yenile = veri.get('refresh_token')
    if (not isinstance(veri.get('token_type'), str) or veri['token_type'].lower() != 'bearer'
            or not isinstance(sure, (int, float)) or isinstance(sure, bool) or not 0 < sure < 10 ** 7
            or ((yenileme or 'offline_access' in kapsamlar) and (not isinstance(yenile, str) or not yenile))):
        raise GirisHatasi('token_yaniti', 'Kimlik bilgileri eksik döndü.')
    alan = {'access_token': erisim, 'token_type': 'Bearer', 'expires_at': time.time() + sure, 'scopes': kapsamlar}
    if isinstance(yenile, str) and yenile:
        alan['refresh_token'] = yenile
    en_erken = _zaman_damgasi(veri.get('earliest_refresh_at'))
    if en_erken is not None:
        alan['earliest_refresh_at'] = en_erken
    return alan


def model_listesi(ot, s, erisim):
    try:
        r = ot.get(s.api + '/models', headers={'Authorization': f'Bearer {erisim}', 'Accept': 'application/json'},
                   timeout=(10, 30), allow_redirects=False)
        veri = r.json() if r.status_code == 200 else None
    except (requests.RequestException, ValueError):
        raise GirisHatasi('model_listesi', 'Model listesi alınamadı.', gecici=True) from None
    if r.status_code != 200:
        raise GirisHatasi(f'model_listesi_http_{r.status_code}', 'Model listesi alınamadı.', durum=r.status_code)
    if not isinstance(veri, dict) or not isinstance(veri.get('models'), list):
        raise GirisHatasi('model_listesi', 'Model listesi beklenmeyen biçimde.')
    sonuc = []
    for m in veri['models']:
        if not isinstance(m, dict) or m.get('visibility') != 'list':
            continue
        slug, ad = m.get('slug'), m.get('display_name')
        if not isinstance(slug, str) or not GUVENLI_KOD.fullmatch(slug) or len(slug) > 200:
            continue
        seviyeler = []
        for sv in m.get('supported_reasoning_levels') or []:
            e = sv.get('effort') if isinstance(sv, dict) else sv
            if e in EFOR_SIRASI:
                seviyeler.append(e)
        sonuc.append({'slug': slug, 'ad': ad if isinstance(ad, str) else slug, 'efor': seviyeler})
    return sonuc


# ------------------------------------------------------------------------------------------- tarayıcı girişi

class _GeriDonus:
    """127.0.0.1 geri dönüş dinleyicisi: yalnız GET /auth/callback, Host ve state (sabit zamanlı) doğrulanır.
    İlgisiz istekler bekleyen girişi tüketmez. İstek satırı (kod içerir) hiçbir yere yazılmaz."""

    def __init__(self, state, kayitli_client_id, port=0):
        self.state, self.kayitli = state, kayitli_client_id
        self.sonuc, self.olay = None, threading.Event()
        ust = self

        class Isleyici(BaseHTTPRequestHandler):
            def log_message(self, *a):  # stderr'e istek satırı (kod) yazılmasın
                pass

            def _yanit(self, kod, metin):
                govde = metin.encode('utf-8')
                self.send_response(kod)
                self.send_header('Content-Type', 'text/html; charset=utf-8')
                self.send_header('Cache-Control', 'no-store')
                self.send_header('Referrer-Policy', 'no-referrer')
                self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'")
                self.send_header('Content-Length', str(len(govde)))
                self.end_headers()
                self.wfile.write(govde)

            def do_GET(self):  # noqa: N802
                ust._isle(self)

        self.sunucu = HTTPServer(('127.0.0.1', port), Isleyici)
        self.port = self.sunucu.server_address[1]
        self.redirect_uri = f'http://127.0.0.1:{self.port}{GERI_DONUS_YOLU}'
        self.is_parcacigi = threading.Thread(target=self.sunucu.serve_forever, kwargs={'poll_interval': 0.2},
                                             daemon=True)
        self.is_parcacigi.start()

    def _isle(self, h):
        p = urlsplit(h.path)
        if h.headers.get('Host') != f'127.0.0.1:{self.port}' or p.path != GERI_DONUS_YOLU or self.olay.is_set():
            h._yanit(404, 'Bulunamadı')
            return
        q = parse_qs(p.query, keep_blank_values=True)
        st = q.get('state', [])
        if len(st) != 1 or not hmac.compare_digest(st[0].encode(), self.state.encode()):
            h._yanit(400, 'Geçersiz giriş durumu. Girişi başlatan sekmeye dön.')
            return
        h._yanit(200, '<!doctype html><meta charset="utf-8"><title>insta-grup-bot</title>'
                      '<h1>ChatGPT girişi alındı</h1><p>Bu sekmeyi kapatabilirsin; kurulum kendini tamamlayacak.</p>')
        if 'error' in q:
            hata = _guvenli(q['error'][0]) or 'oauth'
            self._bitir(GirisHatasi('izin_verilmedi' if hata == 'access_denied' else f'oauth_{hata}',
                                    'Tarayıcıda izin verilmedi veya giriş tamamlanmadı.'))
            return
        kod, cid = q.get('code', []), q.get('client_id', [])
        client_id = cid[0] if len(cid) == 1 else self.kayitli
        if (len(kod) != 1 or not kod[0] or len(cid) > 1 or not client_id or client_id == DINAMIK
                or not KIMLIK_DESENI.fullmatch(client_id)
                or (self.kayitli is not None and cid and cid[0] != self.kayitli)):
            self._bitir(GirisHatasi('kayit_tamamlanmadi', 'ChatGPT uygulama kaydını tamamlamadı; yeniden dene.'))
            return
        self._bitir((kod[0], client_id))

    def _bitir(self, sonuc):
        if not self.olay.is_set():
            self.sonuc = sonuc
            self.olay.set()

    def bekle(self, sure):
        if not self.olay.wait(sure):
            raise GirisHatasi('zaman_asimi', f'{int(sure)} sn içinde tarayıcı onayı gelmedi.')
        if isinstance(self.sonuc, GirisHatasi):
            raise self.sonuc
        return self.sonuc

    def kapat(self):
        self.sunucu.shutdown()
        self.sunucu.server_close()


def giris(yollar, tarayici_ac, *, saglayici=None, sure=600, ilerleme=print, port=0):
    """Tarayıcıda SIWC girişi. Dönen: model listesi (yalnız kimlik/ad/efor). Jetonlar yalnız diske gider."""
    s = saglayici or SAGLAYICI
    k = klasor(yollar)
    _hazirla(k)
    with _kilit(k, bekle=10):
        host = host_kimligi(k)
        onceki = _oku(k / BAGLANTI) or {}
    if onceki.get('issuer') not in (None, s.issuer):
        raise GirisHatasi('saglayici_uyusmuyor', 'Kayıtlı bağlantı başka bir sağlayıcıya ait.')
    kayitli = onceki.get('client_id') if isinstance(onceki.get('client_id'), str) else None
    if kayitli is not None and not KIMLIK_DESENI.fullmatch(kayitli):
        raise GirisHatasi('kayit_bozuk', 'Kayıtlı client_id geçersiz.')
    with _oturum() as ot:
        kes = kesif(ot, s)
        state, nonce, dogrulayici = (secrets.token_urlsafe(32) for _ in range(3))
        dinleyici = _GeriDonus(state, kayitli, port)
        try:
            parametre = {
                'client_id': kayitli or DINAMIK, 'response_type': 'code', 'redirect_uri': dinleyici.redirect_uri,
                'scope': KAPSAM, 'resource': RESOURCE, 'state': state, 'nonce': nonce,
                'code_challenge_method': 'S256',
                'code_challenge': base64.urlsafe_b64encode(hashlib.sha256(dogrulayici.encode()).digest())
                .rstrip(b'=').decode('ascii'),
                'ext_agent_host_id': host,
            }
            if kayitli is None:
                parametre['agent_name_hint'] = UYGULAMA_ADI
            elif isinstance(onceki.get('email'), str):
                parametre['login_hint'] = onceki['email']
            # id_token_hint bilerek gönderilmez: `open` URL'yi süreç argümanında gösterir (DevKit de göndermiyor).
            ilerleme('TARAYICI_ACILIYOR')
            tarayici_ac(kes['authorization_endpoint'] + '?' + urlencode(parametre))
            ilerleme(f'ONAY_BEKLENIYOR en_cok_sn={int(sure)}')
            kod, client_id = dinleyici.bekle(sure)
        finally:
            dinleyici.kapat()
        ilerleme('GERI_DONUS_ALINDI')
        if kayitli is None:  # verilen client_id kod değişiminden ÖNCE kaydedilir (kod bozulursa yeni kayıt açılmasın)
            with _kilit(k):
                json_yaz(k / BAGLANTI, {'surum': 1, 'issuer': s.issuer, 'client_id': client_id,
                                         'ext_agent_host_id': host, 'durum': 'kayitli', 'scopes': [],
                                         'kaydedildi': _zaman()})
        veri = _token_istegi(ot, kes, {'grant_type': 'authorization_code', 'client_id': client_id, 'code': kod,
                                       'code_verifier': dogrulayici, 'redirect_uri': dinleyici.redirect_uri,
                                       'resource': RESOURCE})
        if not isinstance(veri.get('id_token'), str) or not veri['id_token']:
            raise GirisHatasi('kimlik_gecersiz', 'ChatGPT doğrulanabilir kimlik döndürmedi.')
        kimlik = kimlik_dogrula(ot, s, kes, veri['id_token'], client_id, nonce=nonce)
        if onceki.get('subject') and kimlik['sub'] != onceki['subject']:
            raise GirisHatasi('hesap_uyusmuyor', 'Bu giriş farklı bir ChatGPT hesabı döndürdü.')
        alan = token_alanlari(veri)
        plan = PLAN_KAPSAMI in alan['scopes'] and 'access_token' in alan
        kayit = {'surum': 1, 'issuer': s.issuer, 'client_id': client_id, 'ext_agent_host_id': host,
                 'subject': kimlik['sub'], **({'email': kimlik['email']} if 'email' in kimlik else {}),
                 'id_token': veri['id_token'], **alan, 'durum': 'bagli' if plan else 'plan_kapali',
                 'kaydedildi': _zaman()}
        if not plan:
            kayit = {a: v for a, v in kayit.items() if a not in ('access_token', 'refresh_token')}
        with _kilit(k):
            json_yaz(k / BAGLANTI, kayit)
            _kota_temizle(k)
        if not plan:
            raise GirisHatasi('plan_izni_yok', 'Giriş tamam ama "ChatGPT planını kullan" izni verilmedi.')
        ilerleme('KIMLIK_DOGRULANDI')
        modeller = model_listesi(ot, s, kayit['access_token'])
        json_yaz(k / MODELLER, {'alindi': _zaman(), 'modeller': modeller})
        return modeller


# ------------------------------------------------------------------------------------- jeton alma / yenileme

def _kullanilabilir(kayit, s):
    return (isinstance(kayit, dict) and kayit.get('issuer') == s.issuer and kayit.get('durum') == 'bagli'
            and isinstance(kayit.get('client_id'), str) and KIMLIK_DESENI.fullmatch(kayit['client_id'])
            and PLAN_KAPSAMI in (kayit.get('scopes') or [])
            and isinstance(kayit.get('access_token'), str) and isinstance(kayit.get('expires_at'), (int, float)))


def _baglanti(k, s):
    try:
        _dizin_guvenli(k)
        kayit = _oku(k / BAGLANTI)
    except FileNotFoundError:
        raise _model_hatasi('giris_gerekli') from None
    except OSError:
        raise _model_hatasi('depolama') from None
    if not _kullanilabilir(kayit, s):
        raise _model_hatasi('giris_gerekli')
    return kayit


def erisim_jetonu(yollar, s, ot, *, zorla=False, kullanilan=None):
    k = klasor(yollar)
    kayit = _baglanti(k, s)
    taze = lambda r: not r.get('bekleyen') and r['expires_at'] - time.time() > YENILEME_PAYI_SN  # noqa: E731
    if not zorla and taze(kayit):
        return kayit['access_token']
    try:
        with _kilit(k):
            kayit = _baglanti(k, s)  # başka süreç bu arada yenilemiş olabilir
            if zorla and kullanilan is not None and kayit['access_token'] != kullanilan and not kayit.get('bekleyen'):
                return kayit['access_token']
            if not zorla and taze(kayit):
                return kayit['access_token']
            en_erken = kayit.get('earliest_refresh_at')
            if (not zorla and not kayit.get('bekleyen') and isinstance(en_erken, (int, float))
                    and en_erken > time.time() and kayit['expires_at'] > time.time() + 5):
                return kayit['access_token']
            return _yenile(k, s, ot, kayit)['access_token']
    except GirisHatasi as e:
        raise _model_hatasi('kilit' if e.kod == 'depolama_mesgul' else 'giris_gerekli') from None


def _yenile(k, s, ot, kayit):
    """Kilit altında çağrılır. Dönen kayıt kullanılabilir erişim jetonu taşır; yoksa ModelHatasi."""
    gecerli = kayit['expires_at'] > time.time() + 5
    bekleyen = kayit.get('bekleyen')
    if not bekleyen and not (isinstance(kayit.get('refresh_token'), str) and kayit['refresh_token']):
        if gecerli:
            return kayit
        json_yaz(k / BAGLANTI, _jetonsuz(kayit, 'yeniden_giris'))
        raise _model_hatasi('giris_gerekli')
    try:
        kes = kesif(ot, s)
        if not bekleyen:
            veri = _token_istegi(ot, kes, {'grant_type': 'refresh_token', 'client_id': kayit['client_id'],
                                           'refresh_token': kayit['refresh_token'], 'resource': RESOURCE})
            alan = token_alanlari(veri, onceki_kapsam=kayit.get('scopes') or [], yenileme=True)
            if 'id_token' in veri and (not isinstance(veri['id_token'], str) or not veri['id_token']):
                raise GirisHatasi('kimlik_gecersiz', 'Yenilenen kimlik geçersiz.')
            if 'id_token' not in veri:
                kayit = {**kayit, **alan, 'kaydedildi': _zaman()}
                if 'earliest_refresh_at' not in alan:
                    kayit.pop('earliest_refresh_at', None)
                json_yaz(k / BAGLANTI, kayit)
                return kayit
            # Dönen yenileme jetonu eskisini geçersiz kılar: doğrulamadan ÖNCE diske yaz.
            bekleyen = {**alan, 'id_token': veri['id_token'], 'alindi': time.time()}
            kayit = {**kayit, 'bekleyen': bekleyen}
            json_yaz(k / BAGLANTI, kayit)
        kimlik = kimlik_dogrula(ot, s, kes, bekleyen['id_token'], kayit['client_id'], simdi=bekleyen['alindi'])
        if kimlik['sub'] != kayit.get('subject'):
            raise GirisHatasi('hesap_uyusmuyor', 'Yenilenen kimlik bu hesaba ait değil.')
    except GirisHatasi as e:
        if e.kod in YENIDEN_GIRIS_KODLARI or e.kod in ('kimlik_gecersiz', 'hesap_uyusmuyor', 'token_yaniti'):
            json_yaz(k / BAGLANTI, _jetonsuz(kayit, 'yeniden_giris'))
            raise _model_hatasi('giris_gerekli') from None
        if not bekleyen and gecerli:  # geçici hata, eski erişim jetonu hâlâ geçerli
            return kayit
        tur = 'kimlik_dogrulanamadi' if bekleyen else ('ag' if e.durum is None else f'http_{e.durum}')
        raise _model_hatasi(tur) from None
    yeni = {a: v for a, v in kayit.items() if a not in ('bekleyen', 'earliest_refresh_at')}
    yeni.update({a: v for a, v in bekleyen.items() if a not in ('alindi',)})
    if 'email' in kimlik:
        yeni['email'] = kimlik['email']
    yeni['kaydedildi'] = _zaman()
    json_yaz(k / BAGLANTI, yeni)
    return yeni


# -------------------------------------------------------------------------------------------- kota beklemesi

def _kota_temizle(k):
    try:
        os.unlink(k / KOTA)
    except FileNotFoundError:
        pass


def _kota_beklemede(k):
    try:
        v = _oku(k / KOTA)
    except OSError:
        return False
    return bool(v) and isinstance(v.get('bitis'), (int, float)) and v['bitis'] > time.time()


def _kota_yaz(k):
    try:
        json_yaz(k / KOTA, {'bitis': time.time() + KOTA_BEKLE_SN})
    except OSError:
        pass


# ------------------------------------------------------------------------------------------------- istek

def _istenen_efor(yollar):
    """config.json `cevapci.efor` (ör. "medium"); yoksa/geçersizse None."""
    try:
        c = json.loads(yollar.config.read_text(encoding='utf-8'))
    except (OSError, ValueError, AttributeError):
        return None
    e = (c.get('cevapci') or {}).get('efor') if isinstance(c, dict) and isinstance(c.get('cevapci'), dict) else None
    return e if e in EFOR_SIRASI else None


def efor(yollar, model):
    """`cevapci.efor` ayarı model destekliyorsa o; yoksa katalogdaki desteklenen EN DÜŞÜK düzey; katalog yoksa
    istenen düzey (varsa) ya da `low`."""
    try:
        v = _oku(klasor(yollar) / MODELLER) or {}
    except OSError:
        v = {}
    istenen = _istenen_efor(yollar)
    for m in v.get('modeller') or []:
        if isinstance(m, dict) and m.get('slug') == model:
            dz = [e for e in EFOR_SIRASI if e in (m.get('efor') or [])]
            if istenen in dz:
                return istenen
            if dz:
                return dz[0]
    return istenen or VARSAYILAN_EFOR


def istek_govdesi(prompt, model, *, resimler=(), web=False, sema=None, efor_duzeyi=VARSAYILAN_EFOR):
    from .codex import TALIMAT, kati_sema
    icerik = [{'type': 'input_text', 'text': prompt}]
    for r in resimler:
        icerik.append({'type': 'input_text', 'text': f'[resim mesaj_id={r.mesaj_id}]'})
        icerik.append({'type': 'input_image', 'detail': 'auto',
                       'image_url': 'data:image/jpeg;base64,' + base64.b64encode(r.jpeg).decode('ascii')})
    govde = {'model': model, 'instructions': TALIMAT,
             'input': [{'type': 'message', 'role': 'user', 'content': icerik}],
             'store': False, 'stream': True, 'reasoning': {'effort': efor_duzeyi}}
    if sema is not None:
        govde['text'] = {'format': {'type': 'json_schema', 'name': 'yanit', 'schema': kati_sema(sema),
                                    'strict': True}}
    if web is True:
        govde['tools'] = [dict(WEB_ARACI)]
    return govde


class _Yetkisiz(Exception):
    pass


def _oge_denetle(oge, web):
    tur = oge.get('type') if isinstance(oge, dict) else None
    if tur in IZINLI_OGELER:
        return
    if web is True and tur == 'web_search_call':
        eylem = oge.get('action')
        if (eylem.get('type') if isinstance(eylem, dict) else None) in WEB_EYLEMLERI:
            return
    raise _model_hatasi('arac_olayi')


def _hata_turu(kod):
    return 'kota' if kod in KOTA_KODLARI else 'hata_sonucu'


def _akis(ot, s, erisim, govde, web, zaman_asimi):
    """SSE akışı: (metin, gerçek model, kullanım). Yalnız `response.completed` başarıdır."""
    from urllib3.exceptions import ReadTimeoutError
    bitis = time.monotonic() + zaman_asimi
    basliklar = {'Authorization': f'Bearer {erisim}', 'Content-Type': 'application/json',
                 'Accept': 'text/event-stream'}
    try:
        r = ot.post(s.api + '/responses', data=json.dumps(govde, ensure_ascii=False).encode('utf-8'),
                    headers=basliklar, stream=True, timeout=(10, max(1, min(60, zaman_asimi))),
                    allow_redirects=False)
    except requests.Timeout:
        raise _model_hatasi('zaman_asimi') from None
    except requests.RequestException:
        raise _model_hatasi('ag') from None
    with r:
        if r.status_code != 200:
            try:
                kod = _hata_kodu(json.loads(r.raw.read(65536, decode_content=True) or b'null'))
            except (ValueError, OSError, requests.RequestException):
                kod = None
            if r.status_code == 401:
                raise _Yetkisiz()
            raise _model_hatasi('kota' if kod in KOTA_KODLARI else f'http_{r.status_code}')
        tip = (r.headers.get('Content-Type') or '').split(';', 1)[0].strip().lower()
        if tip and tip != 'text/event-stream':
            raise _model_hatasi('zarf')
        durum = {'delta': [], 'son': None}

        def isle(ham):
            if ham == b'[DONE]':
                return
            try:
                olay = json.loads(ham)
            except ValueError:
                raise _model_hatasi('zarf') from None
            if not isinstance(olay, dict):
                raise _model_hatasi('zarf')
            t = olay.get('type')
            if t == 'response.output_text.delta' and isinstance(olay.get('delta'), str):
                durum['delta'].append(olay['delta'])
            elif t in ('response.output_item.added', 'response.output_item.done'):
                _oge_denetle(olay.get('item'), web)
            elif t == 'response.completed':
                durum['son'] = olay.get('response') if isinstance(olay.get('response'), dict) else {}
            elif t in ('response.failed', 'error'):
                raise _model_hatasi(_hata_turu(_hata_kodu(olay)))
            elif t == 'response.incomplete':
                raise _model_hatasi('eksik')

        tampon, satirlar, toplam = b'', [], 0
        try:
            for parca in r.iter_content(chunk_size=None):
                toplam += len(parca)
                if toplam > EN_BUYUK_AKIS:
                    raise _model_hatasi('zarf')
                if time.monotonic() > bitis:
                    raise _model_hatasi('zaman_asimi')
                tampon += parca
                while b'\n' in tampon and durum['son'] is None:
                    satir, tampon = tampon.split(b'\n', 1)
                    satir = satir.rstrip(b'\r')
                    if not satir:
                        if satirlar:
                            isle(b'\n'.join(satirlar))
                            satirlar = []
                    elif satir.startswith(b'data:'):
                        satirlar.append(satir[6:] if satir.startswith(b'data: ') else satir[5:])
                if durum['son'] is not None:
                    break
            if durum['son'] is None and satirlar:
                isle(b'\n'.join(satirlar))
        except requests.RequestException as exc:
            zaman = time.monotonic() > bitis - 1 or any(isinstance(a, ReadTimeoutError) for a in exc.args) \
                or isinstance(exc, requests.Timeout)
            raise _model_hatasi('zaman_asimi' if zaman else 'kesildi') from None
    son = durum['son']
    if son is None:
        raise _model_hatasi('kesildi')
    metin = []
    for oge in son.get('output') or []:
        _oge_denetle(oge, web)
        if oge.get('type') == 'message':
            for c in oge.get('content') or []:
                if isinstance(c, dict) and c.get('type') == 'output_text' and isinstance(c.get('text'), str):
                    metin.append(c['text'])
    from .ayiklayici import MODEL
    gercek = son.get('model') if isinstance(son.get('model'), str) and MODEL.fullmatch(son['model']) else None
    kullanim = {}
    k = son.get('usage') if isinstance(son.get('usage'), dict) else {}
    for a, v in k.items():
        if isinstance(v, int) and not isinstance(v, bool):
            kullanim[a] = v
        elif isinstance(v, dict):
            kullanim.update({f'{a}.{b}': w for b, w in v.items() if isinstance(w, int) and not isinstance(w, bool)})
    return ''.join(metin) or ''.join(durum['delta']), gercek, kullanim


def chatgpt(prompt, model, yollar, runner=None, *, resimler=(), web=False, sema=None, zaman_asimi=180,
            kullanim=None, sistem=None):
    """ADAPTORLER['chatgpt']: (ham metin, gerçek model). `runner` kullanılmaz (alt süreç yok)."""
    from .ayiklayici import MODEL, _json, sistemi_basa_ekle
    prompt = sistemi_basa_ekle(prompt, sistem)  # Ek 20: ayrı sistem kanalı yok; sabit kısım başa eklenir
    from .codex import atif_temizle, geri_cevir
    if not isinstance(model, str) or not MODEL.fullmatch(model):
        raise _model_hatasi('model_kullanim')
    s = SAGLAYICI
    k = klasor(yollar)
    if _kota_beklemede(k):
        raise _model_hatasi('kota')
    govde = istek_govdesi(prompt, model, resimler=resimler, web=web, sema=sema, efor_duzeyi=efor(yollar, model))
    try:
        with _oturum() as ot:
            erisim = erisim_jetonu(yollar, s, ot)
            try:
                metin, gercek, kul = _akis(ot, s, erisim, govde, web, zaman_asimi)
            except _Yetkisiz:
                erisim = erisim_jetonu(yollar, s, ot, zorla=True, kullanilan=erisim)
                try:
                    metin, gercek, kul = _akis(ot, s, erisim, govde, web, zaman_asimi)
                except _Yetkisiz:
                    raise _model_hatasi('giris_gerekli') from None
    except Exception as exc:
        if getattr(exc, 'tur', None) == 'kota':
            _kota_yaz(k)
        raise
    if kullanim is not None:
        kullanim.update(kul)
    gercek = gercek or model
    if sema is None:
        return metin, gercek
    try:
        veri = geri_cevir(_json(metin), sema)
    except (ValueError, RecursionError):
        raise _model_hatasi('json') from None
    if web is True:
        veri = atif_temizle(veri)
    return json.dumps(veri, ensure_ascii=False), gercek
