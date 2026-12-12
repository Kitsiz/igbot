"""Instagram'ın web giriş ekranı; web formundan ve CLI'den ayrı."""
import fcntl
import os
import re
import time
from contextlib import contextmanager
from dataclasses import dataclass
from urllib.parse import urlsplit

from playwright.sync_api import Error as PlaywrightHatasi, sync_playwright

from .mesajlar import TZ_ADI
from .depolama import Hata, dizin, json_oku, json_yaz
from .instagram import web_oturumu

IG = 'https://www.instagram.com'
GIRIS = IG + '/accounts/login/'
UA = ('Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 '
      '(KHTML, like Gecko) Chrome/149.0.0.0 Safari/537.36')
KULLANICI = ('input[name="username"]:visible, input[name="email"]:visible, '
             'input[autocomplete~="username"]:visible')
PAROLA = 'input[type="password"]'
KOD = ', '.join(s + ':visible' for s in (
    'input[autocomplete="one-time-code"]', 'input[name="verificationCode"]',
    'input[name="security_code"]', 'input[name="securityCode"]',
    'input[name="confirmationCode"]', 'input[name="verification_code"]',
))
ONAY = re.compile(r'check (?:your notifications|your (?:other )?device)|check (?:the|your) instagram app|'
                  r'approve (?:this|the|your) login|confirm .*?(?:another device|in the app)|'
                  r'waiting for approval|we sent a notification')
KOD_METNI = re.compile(r'(?:enter|type) (?:the |your |a )?(?:\d.digit |security |verification |confirmation )?code')
YANLIS_PAROLA = re.compile(r'incorrect password|password (?:you entered )?(?:isn.t|is not) correct|'
                           r'incorrect username|username you entered doesn.t belong')
CEREZ_DUGMELERI = ('Allow all cookies', 'Allow essential and optional cookies', 'Accept all cookies',
                   'Allow only essential cookies', 'Decline optional cookies')


class SureDoldu(Exception):
    pass


@dataclass
class GirisSonucu:
    ayarlar: dict
    cerezler: list


def _instagram_url(url):
    try:
        u = urlsplit(url)
        return u.scheme == 'https' and u.netloc in {'instagram.com', 'www.instagram.com'}
    except ValueError:
        return False


@contextmanager
def chromium(yollar, akis):
    dizin(yollar.gizli)
    dizin(yollar.tarayici)
    fd = os.open(yollar.tarayici / '.igbot-kilit', os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Hata(5, 'Bu tarayıcı profili başka bir giriş sürecinde açık.') from exc
        profil = yollar.tarayici / 'Default'
        dizin(profil)
        tercih = profil / 'Preferences'
        ayar = json_oku(tercih)
        ayar['credentials_enable_service'] = False
        ayar.setdefault('profile', {})['password_manager_enabled'] = False
        json_yaz(tercih, ayar)
        with sync_playwright() as pw:
            try:
                ctx = pw.chromium.launch_persistent_context(
                    str(yollar.tarayici), channel='chromium', headless=True,
                    user_agent=UA, locale='en-US', timezone_id=TZ_ADI,
                    viewport={'width': 720, 'height': 540}, accept_downloads=False,
                    timeout=min(10000, max(1, int(akis.kalan() * 1000))),
                )
            except PlaywrightHatasi as exc:
                raise Hata(5, 'Chromium başlatılamadı; tarayıcı kurulumunu kontrol et.') from exc
            try:
                ctx.set_default_timeout(3500)
                ctx.set_default_navigation_timeout(10000)
                yield ctx, ctx.pages[0] if ctx.pages else ctx.new_page()
            finally:
                ctx.close()
    finally:
        os.close(fd)


class InstagramSayfasi:
    def __init__(self, ctx, sayfa, akis):
        self.ctx, self.sayfa, self.akis = ctx, sayfa, akis
        self.otomatik = set()
        self.oturum_goruldu = None

    def sure(self, ust=3500):
        return min(ust, max(1, int(self.akis.kalan() * 1000)))

    def dugme(self, ad):
        return self.sayfa.get_by_role('button', name=ad, exact=True).filter(visible=True).first

    def _girdi(self, secici):
        return self.sayfa.locator(secici).first

    def cerezler(self):
        cerezler = [c for c in self.ctx.cookies(IG + '/')
                    if c['domain'].lstrip('.') in {'instagram.com', 'www.instagram.com'}]
        degerler = {c['name']: c['value'] for c in cerezler}
        uid = degerler.get('ds_user_id', '')
        if degerler.get('sessionid') and re.fullmatch(r'[1-9][0-9]*', uid):
            return cerezler, degerler
        return None

    def _bilinen_pencere(self, metin):
        adlar = [(ad, 'cerez') for ad in CEREZ_DUGMELERI]
        if re.search(r'save (?:your )?login info', metin):
            adlar += [('Not Now', 'kaydet'), ('Not now', 'kaydet')]
        if re.search(r'turn on notifications|enable notifications', metin):
            adlar += [('Not Now', 'bildirim'), ('Not now', 'bildirim')]
        for ad, tur in adlar:
            anahtar = (ad.casefold(), tur)
            if anahtar in self.otomatik or (tur == 'cerez' and any(k[1] == 'cerez' for k in self.otomatik)):
                continue
            try:
                if not self.dugme(ad).is_visible():
                    continue
                self.otomatik.add(anahtar)
                self.dugme(ad).click(timeout=self.sure())
            except PlaywrightHatasi:
                # Pencere kapanırken düğme kaybolabilir/pasifleşebilir; bir sonraki turda ekran yeniden okunur.
                pass
            return True
        return False

    def durum(self):
        self.akis.kalan()
        if not _instagram_url(self.sayfa.url):
            return 'bilinmeyen', None
        metin = self.sayfa.locator('body').inner_text(timeout=self.sure())[:12000].casefold()
        oturum = self.cerezler()
        if self._bilinen_pencere(metin):
            return 'gecis', None
        if oturum:
            # Oturum çerezi arayüzden önce gelebilir; kaydet/bildirim pencerelerine kısa süre tanı.
            simdi = time.monotonic()
            if self.oturum_goruldu is None:
                self.oturum_goruldu = simdi
            return ('tamam', oturum) if simdi - self.oturum_goruldu >= 0.9 else ('gecis', None)
        self.oturum_goruldu = None
        kod = self._girdi(KOD)
        if not kod.is_visible() and KOD_METNI.search(metin):
            kod = self._girdi('input[inputmode="numeric"]:visible, input[type="tel"]:visible')
        if kod.is_visible():
            return 'kod', kod
        if ONAY.search(metin):
            return 'onay', None
        if YANLIS_PAROLA.search(metin):
            raise Hata(5, 'Kullanıcı adı veya şifre kabul edilmedi.')
        if self._girdi(KULLANICI).is_visible() and self._girdi(PAROLA + ':visible').is_visible():
            return 'form', None
        return 'bilinmeyen', None

    def bekle(self, onceki=None, saniye=5):
        son = time.monotonic() + min(saniye, self.akis.kalan())
        while True:
            asama, veri = self.durum()
            kalan = son - time.monotonic()
            if asama not in (onceki, 'bilinmeyen', 'gecis') or kalan <= 0:
                return asama, veri
            self.sayfa.wait_for_timeout(min(300, max(1, int(kalan * 1000))))

    def _gonder(self, girdi, adlar):
        for ad in adlar:
            dugme = self.dugme(ad)
            if dugme.is_visible():
                dugme.click(timeout=self.sure())
                return
        girdi.press('Enter', timeout=self.sure())

    def kimlik(self, kullanici, parola):
        if not _instagram_url(self.sayfa.url):
            raise Hata(5, 'Instagram giriş sayfası açılamadı.')
        self._girdi(KULLANICI).fill(kullanici, timeout=self.sure())
        alan = self._girdi(PAROLA + ':visible')
        try:
            alan.fill(parola, timeout=self.sure())
            self._gonder(alan, ('Log in', 'Log In'))
        finally:
            # Aynı belge kaldıysa şifreyi DOM'da bırakma. Ekran görüntüsünün ayrıca kendi kontrolü var.
            try:
                if _instagram_url(self.sayfa.url) and alan.is_visible():
                    alan.fill('', timeout=self.sure(1000))
            except PlaywrightHatasi:
                pass

    def kod_yaz(self, girdi, kod):
        if not _instagram_url(self.sayfa.url):
            raise Hata(5, 'Instagram doğrulama sayfası kapandı.')
        girdi.fill(kod, timeout=self.sure())
        self._gonder(girdi, ('Confirm', 'Submit', 'Verify', 'Next', 'Continue'))

    def secenekler(self):
        if not _instagram_url(self.sayfa.url):
            raise Hata(5, 'Instagram bu formda açılamayan bir doğrulama sayfasına yönlendirdi.')
        adlar = self.sayfa.locator('button:visible, [role="button"]:visible, input[type="submit"]:visible').evaluate_all(
            """es => es.slice(0, 16).map(e => e.getAttribute('aria-label') || e.value || e.innerText || '')"""
        )
        return list(dict.fromkeys(s.strip() for s in adlar if s.strip() and len(s.strip()) <= 120))

    def resim(self):
        if not _instagram_url(self.sayfa.url):
            return None
        try:
            maskeler = []
            for frame in self.sayfa.frames:
                if frame.locator(PAROLA).evaluate_all('es => es.some(e => Boolean(e.value))'):
                    return None
                maskeler.append(frame.locator('input, textarea'))
            jpg = self.sayfa.screenshot(type='jpeg', quality=35, mask=maskeler, timeout=self.sure(1800))
            return jpg if len(jpg) <= 96000 else None
        except PlaywrightHatasi:
            return None  # Parola alanının durumu doğrulanamıyorsa da görüntü verme.


def instagram_giris(kullanici, parola, akis, yollar, *, tarayici=chromium, dogrula=web_oturumu):
    with tarayici(yollar, akis) as (ctx, sayfa):
        web = InstagramSayfasi(ctx, sayfa, akis)
        try:
            sayfa.goto(GIRIS, wait_until='domcontentloaded', timeout=web.sure(10000))
            asama, veri = web.bekle()
            parola_verildi = False
            while True:
                akis.kalan()
                if asama == 'tamam':
                    cerezler, degerler = veri
                    return GirisSonucu(dogrula(yollar, degerler, kullanici), cerezler)
                if asama == 'form' and not parola_verildi:
                    parola_verildi = True
                    web.kimlik(kullanici, parola)
                    asama, veri = web.bekle('form')
                elif asama == 'kod':
                    kod = akis.iste('kod', 'Instagram güvenlik kodunu gir.')
                    web.kod_yaz(veri, kod)
                    asama, veri = web.bekle('kod')
                elif asama == 'onay':
                    devam = 'Devam (uygulamada onayladım)'
                    adlar = [ad for ad in web.secenekler()
                             if ad != parola and (len(parola) < 4 or parola not in ad)]
                    secim = akis.iste('secim', 'Instagram uygulamadan onay istiyor. Onayladıysan "Devam"a bas; '
                                      'onay takılıyorsa "Try another way" gibi başka bir yol seç.',
                                      secenekler=[devam, *adlar], resim=web.resim())
                    if secim == devam:
                        asama, veri = web.bekle('onay', 120)
                    else:
                        if _instagram_url(sayfa.url) and web.dugme(secim).is_visible():
                            web.dugme(secim).click(timeout=web.sure())
                        asama, veri = web.bekle('onay')
                elif asama == 'gecis':
                    asama, veri = web.bekle()
                elif asama == 'form':
                    raise Hata(5, 'Instagram giriş ekranından ilerlemedi; şifre yeniden gönderilmedi.')
                else:
                    adlar = [ad for ad in web.secenekler()
                             if ad != parola and (len(parola) < 4 or parola not in ad)]
                    secim = akis.iste('secim', 'Instagram farklı bir ekran gösterdi. Devam etmek için görünen bir düğmeyi seç.',
                                      secenekler=adlar, resim=web.resim())
                    if _instagram_url(sayfa.url) and web.dugme(secim).is_visible():
                        web.dugme(secim).click(timeout=web.sure())
                    asama, veri = web.bekle()
        except PlaywrightHatasi as exc:
            raise Hata(5, 'Instagram tarayıcı ekranı okunamadı veya yanıt vermedi.') from exc
