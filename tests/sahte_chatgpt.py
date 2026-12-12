"""Ek 13 testleri için sahte OpenAI yetkilendirme + Responses sunucusu (yalnız 127.0.0.1, gerçek ağ yok).

- /.well-known/openid-configuration, /oauth/authorize (302 → geri dönüş), /oauth/token (PKCE denetimli),
  /jwks (RS256), /v1/models, /v1/responses (SSE). Davranışlar öznitelikle değiştirilir; tüm istekler kaydedilir.
"""
import base64
import hashlib
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

import requests
from Cryptodome.Hash import SHA256
from Cryptodome.PublicKey import RSA
from Cryptodome.Signature import pkcs1_15

ANAHTAR = RSA.generate(2048)
YABANCI_ANAHTAR = RSA.generate(2048)
ISTEMCI = 'oaiapp_sahte123'
SUB = 'kullanici-1'


def b64(b):
    return base64.urlsafe_b64encode(b).rstrip(b'=').decode('ascii')


def jwt(yuk, anahtar=ANAHTAR, kid='k1'):
    bas = b64(json.dumps({'alg': 'RS256', 'kid': kid, 'typ': 'JWT'}).encode())
    gov = b64(json.dumps(yuk).encode())
    imza = pkcs1_15.new(anahtar).sign(SHA256.new(f'{bas}.{gov}'.encode()))
    return f'{bas}.{gov}.{b64(imza)}'


def sse(*olaylar):
    return ''.join(f'event: {o.get("type")}\ndata: {json.dumps(o)}\n\n' for o in olaylar).encode()


def tamam_olaylari(metin='{"cevap_ver": true, "cevap": "tamam"}', ogeler=None, model='gpt-6.2-sol'):
    ogeler = ogeler if ogeler is not None else [
        {'type': 'reasoning', 'id': 'rs1', 'summary': []},
        {'type': 'message', 'id': 'm1', 'role': 'assistant',
         'content': [{'type': 'output_text', 'text': metin, 'annotations': []}]}]
    olaylar = [{'type': 'response.created', 'response': {'id': 'r1', 'status': 'in_progress'}}]
    for o in ogeler:
        olaylar.append({'type': 'response.output_item.added', 'item': o})
        if o['type'] == 'message':
            olaylar.append({'type': 'response.output_text.delta', 'delta': metin})
        olaylar.append({'type': 'response.output_item.done', 'item': o})
    olaylar.append({'type': 'response.completed', 'response': {
        'id': 'r1', 'status': 'completed', 'model': model, 'output': ogeler,
        'usage': {'input_tokens': 100, 'output_tokens': 7, 'input_tokens_details': {'cached_tokens': 50}}}})
    return sse(*olaylar)


class SahteSunucu:
    def __init__(self):
        self.istekler = []  # (yol, yöntem, başlıklar, gövde)
        self.yetki_parametreleri = []
        self.token_istekleri = []
        self.yanit_govdeleri = []
        self.kodlar = {}
        self.sayac = 0
        # davranışlar
        self.yetki_davranisi = 'normal'  # normal | red | client_id_yok | yanlis_state
        self.kapsam = 'chatgpt.tokens.use.direct email offline_access openid profile resource.invoke'
        self.token_hatasi = None  # (durum, gövde) — authorization_code için
        self.yenileme_hatasi = None  # (durum, gövde)
        self.yenileme_id_token = True
        self.yenileme_sub = SUB
        self.id_anahtar = ANAHTAR
        self.id_nonce_boz = False
        self.sure = 3600
        self.yanitlar = []  # sıradaki /v1/responses yanıtları: (durum, gövde baytları, içerik türü) veya callable
        self.modeller = [{'slug': 'gpt-6.2-sol', 'display_name': 'GPT-6.2 Sol', 'visibility': 'list',
                          'supported_reasoning_levels': [{'effort': 'low'}, {'effort': 'medium'}]},
                         {'slug': 'gizli-model', 'display_name': 'x', 'visibility': 'hide'}]
        self.gecerli_erisim = set()
        self.hep_401 = False
        sunucu = self

        class Isleyici(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *a):
                pass

            def _gonder(self, kod, govde=b'', tur='application/json', ek=None):
                self.send_response(kod)
                self.send_header('Content-Type', tur)
                self.send_header('Content-Length', str(len(govde)))
                for a, v in (ek or {}).items():
                    self.send_header(a, v)
                self.end_headers()
                self.wfile.write(govde)

            def _json(self, kod, veri):
                self._gonder(kod, json.dumps(veri).encode())

            def do_GET(self):  # noqa: N802
                sunucu._kaydet(self, b'')
                sunucu.get(self)

            def do_POST(self):  # noqa: N802
                n = int(self.headers.get('Content-Length') or 0)
                govde = self.rfile.read(n)
                sunucu._kaydet(self, govde)
                sunucu.post(self, govde)

        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), Isleyici)
        self.httpd.handle_error = lambda *a: None  # istemcinin kestiği bağlantı gürültüsü
        self.taban = f'http://127.0.0.1:{self.httpd.server_address[1]}'
        threading.Thread(target=self.httpd.serve_forever, kwargs={'poll_interval': 0.05}, daemon=True).start()

    def kapat(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def _kaydet(self, h, govde):
        self.istekler.append((urlsplit(h.path).path, h.command, dict(h.headers), govde))

    # ----- GET
    def get(self, h):
        p = urlsplit(h.path)
        if p.path == '/.well-known/openid-configuration':
            h._json(200, {'issuer': self.taban, 'authorization_endpoint': self.taban + '/oauth/authorize',
                          'token_endpoint': self.taban + '/oauth/token', 'jwks_uri': self.taban + '/jwks',
                          'revocation_endpoint': self.taban + '/oauth/revoke'})
        elif p.path == '/jwks':
            pub = ANAHTAR.publickey()
            h._json(200, {'keys': [{'kty': 'RSA', 'kid': 'k1', 'use': 'sig', 'alg': 'RS256',
                                    'n': b64(pub.n.to_bytes((pub.n.bit_length() + 7) // 8, 'big')),
                                    'e': b64(pub.e.to_bytes(3, 'big'))}]})
        elif p.path == '/oauth/authorize':
            q = {a: v[0] for a, v in parse_qs(p.query).items()}
            self.yetki_parametreleri.append(q)
            hedef = {'state': q['state'] if self.yetki_davranisi != 'yanlis_state' else 'baska'}
            if self.yetki_davranisi == 'red':
                hedef['error'] = 'access_denied'
            else:
                self.sayac += 1
                kod = f'kod-{self.sayac}'
                cid = ISTEMCI if q['client_id'] == 'dynamic_agent_client' else q['client_id']
                self.kodlar[kod] = {**q, 'issued': cid}
                hedef.update(code=kod, scope=self.kapsam)
                if q['client_id'] == 'dynamic_agent_client' and self.yetki_davranisi != 'client_id_yok':
                    hedef['client_id'] = cid
            h._gonder(302, b'', ek={'Location': q['redirect_uri'] + '?' + urlencode(hedef)})
        elif p.path == '/v1/models':
            if not self._yetkili(h):
                return h._json(401, {'error': {'code': 'invalid_token'}})
            h._json(200, {'models': self.modeller})
        else:
            h._gonder(404)

    def _yetkili(self, h):
        a = h.headers.get('Authorization', '')
        return a.startswith('Bearer ') and a[7:] in self.gecerli_erisim

    def _tokenler(self, cid, nonce=None, sub=SUB, id_token=True):
        self.sayac += 1
        erisim = f'ERISIM-{self.sayac}-' + 'a' * 20
        self.gecerli_erisim.add(erisim)
        veri = {'access_token': erisim, 'refresh_token': f'YENILE-{self.sayac}-' + 'r' * 20, 'token_type': 'Bearer',
                'expires_in': self.sure, 'scope': self.kapsam}
        if id_token:
            simdi = int(time.time())
            yuk = {'iss': self.taban, 'aud': cid, 'sub': sub, 'iat': simdi, 'exp': simdi + 3600,
                   'email': 'ben@example.com'}
            if nonce is not None:
                yuk['nonce'] = 'bozuk' if self.id_nonce_boz else nonce
            veri['id_token'] = jwt(yuk, self.id_anahtar)
        return veri

    # ----- POST
    def post(self, h, govde):
        p = urlsplit(h.path)
        if p.path == '/oauth/token':
            q = {a: v[0] for a, v in parse_qs(govde.decode()).items()}
            self.token_istekleri.append(q)
            if q.get('grant_type') == 'authorization_code':
                if self.token_hatasi:
                    return h._json(*self.token_hatasi)
                kayit = self.kodlar.pop(q.get('code'), None)
                beklenen = b64(hashlib.sha256(q.get('code_verifier', '').encode()).digest())
                if (not kayit or kayit['code_challenge'] != beklenen or kayit['redirect_uri'] != q.get('redirect_uri')
                        or kayit['issued'] != q.get('client_id') or q.get('resource') != 'https://api.openai.com/v1'):
                    return h._json(400, {'error': 'invalid_grant'})
                return h._json(200, self._tokenler(q['client_id'], nonce=kayit['nonce']))
            if q.get('grant_type') == 'refresh_token':
                if self.yenileme_hatasi:
                    return h._json(*self.yenileme_hatasi)
                return h._json(200, self._tokenler(q['client_id'], sub=self.yenileme_sub,
                                                   id_token=self.yenileme_id_token))
            return h._json(400, {'error': 'unsupported_grant_type'})
        if p.path == '/v1/responses':
            self.yanit_govdeleri.append(json.loads(govde))
            if self.hep_401 or not self._yetkili(h):
                return h._json(401, {'error': {'code': 'subscription_sharing_invalid_user'}})
            yanit = self.yanitlar.pop(0) if self.yanitlar else (200, tamam_olaylari(), 'text/event-stream')
            if callable(yanit):
                return yanit(h)
            h._gonder(yanit[0], yanit[1], yanit[2])
            return None
        h._gonder(404)


def sahte_tarayici(url):
    """Kullanıcının tarayıcıda onaylamasının yerine: yetki URL'sini aç, yönlendirmeyi geri dönüşe kadar izle."""
    with requests.Session() as s:
        s.trust_env = False
        s.get(url, allow_redirects=True, timeout=10)
