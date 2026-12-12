"""Offline Playwright page/context doubles; no credentials or requests leave tests."""
import time

from igbot.tarayici import GIRIS, KOD, KULLANICI, PAROLA as PAROLA_SECICI
from tests.sahte import CIKIS, PAROLA


class Dugum:
    def __init__(self, sayfa, tur, ad=None):
        self.sayfa, self.tur, self.ad = sayfa, tur, ad

    @property
    def first(self):
        return self

    def filter(self, **kwargs):
        return self

    def is_visible(self):
        return self.ad in self.sayfa.dugmeler if self.tur == 'dugme' else self.tur == self.sayfa.asama

    def inner_text(self, **kwargs):
        return {'onay': 'Check your notifications to approve this login',
                'bildirim': 'Turn on notifications', 'kaydet': 'Save login info'}.get(self.sayfa.asama, '')

    def evaluate_all(self, js):
        if self.tur == 'dugmeler':
            return self.sayfa.dugmeler
        assert self.tur == 'parola'
        return bool(self.sayfa.parola)

    def fill(self, deger, **kwargs):
        if self.ad == 'parola':
            if deger or self.sayfa.senaryo != 'dolu':
                self.sayfa.parola = deger
        elif self.tur == 'form':
            assert deger == 'ogrenci'
        elif self.tur == 'kod':
            self.sayfa.kod = deger
        else:
            raise AssertionError('Bilinmeyen alan')

    def click(self, **kwargs):
        assert self.is_visible()
        self.sayfa.tikla(self.ad)


class Sayfa:
    def __init__(self, senaryo):
        self.senaryo = senaryo
        self.asama = 'cerez'
        self.gonderim = self.resimler = self.onay_turlari = 0
        self.parola = self.kod = ''
        self.url = 'about:blank'
        self.frames = [self]

    @property
    def dugmeler(self):
        return {'cerez': ['Allow all cookies'], 'form': ['Log in'], 'kod': ['Confirm'],
                'secim': ['Devam et <güvenli>'], 'kaydet': ['Not Now'], 'bildirim': ['Not Now']}.get(self.asama, [])

    def goto(self, url, **kwargs):
        assert url == GIRIS
        self.url = url

    def cookies(self, url):
        cerez = lambda name, value, domain: {'name': name, 'value': value, 'domain': domain, 'path': '/'}
        if self.asama not in {'kaydet', 'bildirim', 'tamam'}:
            return [cerez('ds_user_id', '123', '.instagram.com')]
        return [cerez('sessionid', CIKIS, '.instagram.com'), cerez('ds_user_id', '123', '.instagram.com'),
                cerez('sessionid', 'not-instagram', 'instagram.com.example')]

    def locator(self, secici):
        if secici == KULLANICI:
            return Dugum(self, 'form')
        if secici == PAROLA_SECICI + ':visible':
            return Dugum(self, 'form' if self.asama == 'form' else 'secim', 'parola')
        if secici == PAROLA_SECICI:
            return Dugum(self, 'parola')
        if secici == KOD:
            return Dugum(self, 'kod')
        return Dugum(self, 'dugmeler' if secici.startswith('button') else 'diger')

    def get_by_role(self, rol, *, name, exact):
        assert rol == 'button' and exact
        return Dugum(self, 'dugme', name)

    def tikla(self, ad):
        if ad == 'Allow all cookies':
            self.asama = 'form'
        elif ad == 'Log in':
            assert self.parola == PAROLA
            self.gonderim += 1
            self.asama = 'secim' if self.senaryo == 'dolu' else self.senaryo
            if self.senaryo != 'dolu':
                self.parola = ''
        elif ad == 'Confirm':
            assert self.kod == '654321'
            self.asama = 'kaydet'
        elif ad == 'Devam et <güvenli>':
            self.asama = 'kaydet'
        elif ad == 'Not Now':
            self.asama = 'bildirim' if self.asama == 'kaydet' else 'tamam'
        else:
            raise AssertionError('Bilinmeyen düğme')

    def wait_for_timeout(self, ms):
        if self.asama == 'onay':
            self.onay_turlari += 1
            if self.onay_turlari == 2:
                self.asama = 'kaydet'
        else:
            time.sleep(ms / 1000)

    def screenshot(self, **kwargs):
        assert not self.parola
        assert kwargs['type'] == 'jpeg' and kwargs['mask']
        self.resimler += 1
        return b'tiny fake jpeg'
