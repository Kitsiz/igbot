import logging
import random
import re
import time
from datetime import datetime, timedelta
from types import SimpleNamespace

import requests
from instagrapi import Client
from instagrapi import exceptions as ig

from .depolama import Hata, Temizle, gizli_degerler, json_oku, json_yaz, oturum_oku


OTURUM = 'Oturum yok veya geçersiz; giris_form.py ile yeniden giriş yap.'
DOGRULAMA = 'Instagram doğrulama istiyor; giris_form.py ile yeniden giriş yap.'
HIZ = 'Instagram hız sınırı veya geçici engel uyguladı; daha sonra dene.'
AG = 'Instagram ağına erişilemedi; daha sonra dene.'


def hata_cevir(hata):
    if isinstance(hata, Hata):
        return hata
    if isinstance(hata, ig.ChallengeError):
        return Hata(3, DOGRULAMA)
    if isinstance(hata, (ig.LoginRequired, ig.ClientLoginRequired, ig.ClientUnauthorizedError, ig.TwoFactorRequired)):
        return Hata(3, OTURUM)
    if isinstance(hata, (ig.RateLimitError, ig.FeedbackRequired, ig.PleaseWaitFewMinutes,
                         ig.ClientThrottledError, ig.ClientForbiddenError, ig.AccountSuspended)):
        return Hata(4, HIZ)
    if isinstance(hata, (ig.ClientConnectionError, ig.ClientRequestTimeout, ig.ClientIncompleteReadError,
                         ConnectionError, TimeoutError, requests.Timeout, requests.ConnectionError)):
        return Hata(5, AG)
    if isinstance(hata, (ig.DirectThreadNotFound, ig.ClientNotFoundError)):
        return Hata(5, 'Grup bulunamadı veya bu hesap gruba erişemiyor.')
    return Hata(5, 'İşlem tamamlanamadı.')


def sessiz_log():
    log = logging.Logger('igbot.sessiz')
    log.addHandler(logging.NullHandler())
    return log


# instagrapi'de `request_timeout` HTTP zaman aşımı DEĞİL, her istekten önceki sabit uykudur
# (`time.sleep(self.request_timeout)`). 15 verilince her istek 15 sn bekliyordu. Uyku 0; gerçek
# HTTP zaman aşımı aşağıda requests oturumuna ayrıca verilir, istekler arası aralığı biz uygularız.
ISTEK_ONCESI_UYKU = 0
HTTP_ZAMAN_ASIMI = (5, 20)  # bağlanma, okuma (sn)
ARALIK_SN = (1, 3)  # aynı süreçte art arda iki istek arası rastgele bekleme
HESAP_ONBELLEK_SURESI = timedelta(hours=6)


def _http_zaman_asimi(oturum):
    if oturum is None or getattr(oturum, '_igbot_zaman_asimi', False):
        return
    asil = oturum.request

    def request(method, url, **kw):
        if kw.get('timeout') is None:
            kw['timeout'] = HTTP_ZAMAN_ASIMI
        return asil(method, url, **kw)

    oturum.request = request
    oturum._igbot_zaman_asimi = True


class OturumIstemcisi(Client):
    """Sabit kitaplık sürümünün çağrılarını bir istekle sınırla, otomatik challenge/retry yok."""

    _son_istek = None

    def private_request(self, endpoint, *, data=None, params=None, login=False,
                        with_signature=True, headers=None, extra_sig=None, domain=None):
        if login:
            raise Hata(3, OTURUM)
        self.request_timeout = ISTEK_ONCESI_UYKU
        _http_zaman_asimi(getattr(self, 'private', None))
        # Art arda isteklerde insan benzeri aralık; model beklemesi gibi zaten ≥3 sn geçtiyse ek uyku yok.
        if self.private_requests_count and (self._son_istek is None or time.monotonic() - self._son_istek < ARALIK_SN[1]):
            time.sleep(random.uniform(*ARALIK_SN))
        headers = dict(headers or {})
        if self.authorization and not any(k.lower() == 'authorization' for k in headers):
            headers['Authorization'] = self.authorization
        self.private_requests_count += 1
        try:
            self._send_private_request(endpoint, data=data, params=params, login=False,
                                       with_signature=with_signature, headers=headers,
                                       extra_sig=extra_sig, domain=domain)
        finally:
            self._son_istek = time.monotonic()
        return self.last_json


def istemci_olustur():
    istemci = OturumIstemcisi(logger=sessiz_log(), request_timeout=ISTEK_ONCESI_UYKU, session_retry_total=0)
    istemci.with_challenge_flow = False
    istemci.private_request_logger = sessiz_log()
    return istemci


def web_oturumu(yollar, cerezler, kullanici, *, fabrika=istemci_olustur):
    """Tarayıcı çerezlerinden mevcut CLI biçimini kur; tek hesap isteğiyle doğrula."""
    try:
        eski = oturum_oku(yollar)
    except (OSError, ValueError):
        eski = {}
    # Cihazı koru, eski oturum/çerezleri ve kimlik doğrulama başlıklarını taşıma.
    ayarlar = {k: eski[k] for k in ('uuids', 'device_settings', 'user_agent', 'locale', 'country',
                                   'country_code', 'timezone_offset', 'timezone_name', 'usdid') if k in eski}
    uid, sid = cerezler['ds_user_id'], cerezler['sessionid']
    ayarlar.update(cookies=cerezler, authorization_data={
        'ds_user_id': uid, 'sessionid': sid, 'should_use_header_over_cookies': True,
    }, request_timeout=ISTEK_ONCESI_UYKU, session_retry_total=0, tls_verify=True)
    istemci = fabrika()
    istemci.set_settings(ayarlar)
    try:
        hesap = istemci.account_info()
    except Exception as exc:
        raise Hata(5, 'Web oturumu Instagram API’sinde doğrulanamadı.') from exc
    if not hesap or str(hesap.pk) != uid or str(istemci.user_id) != uid:
        raise Hata(5, 'Web oturumu Instagram API’sinde doğrulanamadı.')
    if hesap.username.casefold() != kullanici.casefold():
        raise Hata(5, 'Tarayıcıda başka hesap açık. Kurulum sorumlusuna bildir.')
    return istemci.get_settings()


def oturum_ac(yollar, fabrika, *, hesap_onbellegi=None, simdi=None):
    """`hesap_onbellegi` (yol) verilirse 6 saat içinde doğrulanmış hesap adı/pk yeniden kullanılır:
    her turda ayrı bir account_info isteği yapılmaz. Oturum geçersizse sonraki grup isteği zaten
    login_required ile düşer (aynı kapatma yolu)."""
    try:
        ayarlar = oturum_oku(yollar)
        ayarlar.update(session_retry_total=0, request_timeout=ISTEK_ONCESI_UYKU, tls_verify=True)
        istemci = fabrika()
        istemci.set_settings(ayarlar)
        if not istemci.user_id:
            raise ValueError
    except (OSError, ValueError, TypeError, AttributeError, KeyError):
        raise Hata(3, OTURUM) from None
    hesap = _onbellekten(hesap_onbellegi, istemci, simdi) if hesap_onbellegi is not None and simdi else None
    if hesap is None:
        hesap = istemci.account_info()  # Tek hafif GET; login() çağrılmaz.
        if not hesap or str(hesap.pk) != str(istemci.user_id):
            raise Hata(3, OTURUM)
        if hesap_onbellegi is not None and simdi and isinstance(hesap.username, str):
            json_yaz(hesap_onbellegi, {'pk': str(hesap.pk), 'username': hesap.username, 'zaman': simdi.isoformat()})
    ek = [getattr(istemci, ad, None) for ad in ('authorization', 'sessionid', 'token')]
    return istemci, hesap, Temizle([*gizli_degerler(ayarlar), *(s for s in ek if isinstance(s, str))])


KULLANICI_ADI = re.compile(r'[A-Za-z0-9._]{1,30}\Z')


def _onbellekten(yol, istemci, simdi):
    try:
        veri = json_oku(yol)
        zaman = datetime.fromisoformat(veri['zaman'])
        yas = simdi - zaman
        if (str(veri['pk']) != str(istemci.user_id) or not KULLANICI_ADI.fullmatch(veri['username'])
                or not timedelta(0) <= yas < HESAP_ONBELLEK_SURESI):
            return None
        return SimpleNamespace(pk=str(veri['pk']), username=veri['username'])
    except (OSError, ValueError, TypeError, KeyError):
        return None


ID = re.compile(r'[0-9]{1,64}\Z')


def thread_id(deger):
    if not isinstance(deger, str) or not ID.fullmatch(deger) or not int(deger):
        raise Hata(5, 'Geçerli bir grup thread_id gir.')
    return deger


def _inbox_metaverisi(istemci, limit, imlec=None):
    # instagrapi 3.2.24'ün direct_threads yolu 0 sınırını yok sayar ve mesajları ayrıştırır.
    params = {'visual_message_return_type': 'unseen', 'thread_message_limit': '0',
              'limit': str(limit), 'include_old_mrs': 'false', 'no_pending_badge': 'true',
              'is_prefetching': 'false', 'fetch_reason': 'initial_snapshot'}
    if imlec:
        params.update(cursor=imlec, direction='older', fetch_reason='page_scroll')
    return istemci.private_request('direct_v2/inbox/', params=params)


def realtime_abone_ol(istemci, rt):
    # direct_subscribe(amount=1) ile aynı IRIS aboneliği, DM mesajlarını işlemeyen başlangıç.
    veri = _inbox_metaverisi(istemci, 1)
    seq_id, snapshot = veri.get('seq_id'), veri.get('snapshot_at_ms')
    if seq_id is None or snapshot is None:
        raise RuntimeError('Realtime abonelik bilgisi yok.')
    rt.iris_subscribe(seq_id=seq_id, snapshot_at_ms=snapshot)


def grup_listesi_sayfasi(istemci, imlec=None):
    # Ham inbox'tan yalnız doğrulanmış grup metaverisini al; items alanına hiç bakma.
    inbox = _inbox_metaverisi(istemci, 20, imlec).get('inbox', {})
    gruplar = [{k: grup.get(k) for k in ('thread_id', 'thread_title', 'users')}
               for grup in inbox.get('threads', []) if isinstance(grup, dict) and grup.get('is_group') is True]
    return gruplar, inbox.get('oldest_cursor')


def sayfa(istemci, secim, imlec=None, limit=50):
    params = {'visual_message_return_type': 'unseen', 'direction': 'older', 'limit': str(limit)}
    if imlec:
        params['cursor'] = imlec
    sonuc = istemci.private_request(f'direct_v2/threads/{thread_id(secim)}/', params=params)
    return grup_dogrula(sonuc.get('thread'), secim)


def grup_dogrula(grup, secim):
    if not isinstance(grup, dict) or grup.get('is_group') is not True or str(grup.get('thread_id')) != secim:
        raise Hata(5, 'Seçilen sohbet bir grup değil veya bu hesap gruba erişemiyor.')
    return grup


# Seçim değişse bile okul grubu otomatik gönderime kapalıdır: config `thread_id` her zaman yasaktır; ek olarak
# `IGBOT_OKUL_THREAD_ID` ortam değişkeniyle sabit bir yasak grup verilebilir (config değişse bile korunur).
OKUL_THREAD_ID = (__import__('os').environ.get('IGBOT_OKUL_THREAD_ID') or '').strip()


def cevap_hedefi(config):
    hedef = thread_id(config['cevapci'].get('thread_id'))
    okul = config.get('thread_id')
    yasak = {int(OKUL_THREAD_ID)} if OKUL_THREAD_ID.isdigit() else set()
    if okul is not None:
        yasak.add(int(thread_id(okul)))
    if int(hedef) in yasak:
        raise Hata(5, 'Cevapçı okul grubuna yazamaz.')
    return hedef


def gonder(istemci, secim, metin, *, cevapci_config=None, yanit=None):
    secim = thread_id(secim)
    kwargs = {}
    if cevapci_config is not None:
        if secim != cevap_hedefi(cevapci_config):
            raise Hata(5, 'Cevapçı yalnız ayarlı arkadaş grubuna yazabilir.')
        if yanit is not None:
            baglam = yanit.get('client_context')
            if isinstance(baglam, str) and baglam:
                # instagrapi 3.2.24 yalnız bu iki alanı kullanıyor.
                kwargs['reply_to_message'] = SimpleNamespace(id=str(yanit['item_id']), client_context=baglam)
    istemci.direct_send(metin, thread_ids=[int(secim)], **kwargs)
