import fcntl
import json
import os
import re
import stat
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote


class Hata(Exception):
    def __init__(self, kod, mesaj):
        self.kod = kod
        self.mesaj = mesaj
        super().__init__(mesaj)


class KilitMesgul(Hata):
    def __init__(self):
        super().__init__(5, 'Başka bir igbot çağrısı çalışıyor.')


@dataclass(frozen=True)
class Yollar:
    durum: Path
    gizli: Path

    @classmethod
    def ev(cls):
        """Durum ve gizli dizinleri. `IGBOT_DURUM_DIZINI` / `IGBOT_GIZLI_DIZIN` ortam değişkenleriyle değişir;
        varsayılan ~/.igbot/durum ve ~/.igbot/gizli (ikisi de 700)."""
        kok = Path.home() / '.igbot'
        durum = os.environ.get('IGBOT_DURUM_DIZINI')
        gizli = os.environ.get('IGBOT_GIZLI_DIZIN')
        return cls(Path(durum).expanduser() if durum else kok / 'durum',
                   Path(gizli).expanduser() if gizli else kok / 'gizli')

    @property
    def oturum(self):
        return self.gizli / 'session.json'

    @property
    def tarayici(self):
        return self.gizli / 'tarayici'

    @property
    def web_cerezleri(self):
        return self.gizli / 'web-cerezleri.json'

    @property
    def form_hata(self):
        return self.durum / 'form-hata.log'

    @property
    def config(self):
        return self.durum / 'config.json'

    @property
    def imlec(self):
        return self.durum / 'cursor.json'

    @property
    def cevapci_durum(self):
        return self.durum / 'cevapci-durum.json'

    @property
    def cevapci_kapali(self):
        return self.durum / 'cevapci-kapali'

    @property
    def cevapci_log(self):
        return self.durum / 'cevapci.log'

    @property
    def dinleyici_nabiz(self):
        return self.durum / 'dinleyici-nabiz.json'

    @property
    def okul_bilgi(self):
        return self.durum / 'okul-bilgi.json'

    @property
    def resim_hafiza(self):
        return self.durum / 'resim-hafiza.json'

    @property
    def grup_hafiza(self):
        return self.durum / 'grup-hafiza.json'

    @property
    def grup_hafiza_imlec(self):
        return self.durum / 'grup-hafiza-imlec.json'

    @property
    def kisi_kartlari(self):
        # Ek 18: arkadaş grubundaki kişiler için kişi başına tek metinlik kartlar (grup hafızasının yanında).
        return self.durum / 'kisi-kartlari.json'

    @property
    def gun_baglami(self):
        # Ek 14: arkadaş grubunun yalnız BUGÜNKÜ (yerel 05:00'ten beri) metin mesajları; gün dönünce silinir.
        return self.durum / 'gun-baglami.json'

    @property
    def gun_onbellek(self):
        # Ek 21: günün kesinleşmiş parçası için kontrol noktası durumu (yalnız kimlik/zaman/özet; mesaj metni YOK).
        return self.durum / 'gun-onbellek.json'

    @property
    def hafiza_snapshot(self):
        # Ek 22: sistem isteminde donmuş hafıza + kart bloğu (hafıza/kart METNİ içerir; 600, hafıza dosyasıyla aynı sınıf).
        return self.durum / 'hafiza-snapshot.json'


def dizin(path):
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink() or not path.is_dir() or path.stat().st_uid != os.getuid():
        raise OSError('Güvenli dizin değil.')
    path.chmod(0o700)


def atomik(path, metin):
    fd, gecici = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as dosya:
            os.fchmod(dosya.fileno(), 0o600)
            dosya.write(metin)
            dosya.flush()
            os.fsync(dosya.fileno())
        os.replace(gecici, path)
    finally:
        try:
            os.unlink(gecici)
        except FileNotFoundError:
            pass


def json_yaz(path, veri):
    atomik(path, json.dumps(veri, ensure_ascii=False, allow_nan=False) + '\n')


def json_oku(path):
    try:
        with path.open(encoding='utf-8') as dosya:
            veri = json.load(dosya)
    except FileNotFoundError:
        return {}
    if not isinstance(veri, dict):
        raise ValueError('JSON nesnesi gerekli.')
    return veri


def oturum_oku(yollar):
    d = yollar.gizli.lstat()
    if not stat.S_ISDIR(d.st_mode) or stat.S_IMODE(d.st_mode) != 0o700 or d.st_uid != os.getuid():
        raise OSError('Oturum dizini izinleri geçersiz.')
    fd = os.open(yollar.oturum, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, encoding='utf-8') as dosya:
        s = os.fstat(dosya.fileno())
        if not stat.S_ISREG(s.st_mode) or stat.S_IMODE(s.st_mode) != 0o600 or s.st_uid != os.getuid():
            raise OSError('Oturum dosyası izinleri geçersiz.')
        veri = json.load(dosya)
    if not isinstance(veri, dict) or not veri:
        raise ValueError('Oturum dosyası geçersiz.')
    return veri


# --hemen alt sürecinde yalnız gerçek kilit çakışmasını ayırt etmek için.
HEMEN_KILIT_KODU = 75
# --hemen: yalnız etiketten ibaret taze mesaj devamını bekliyor; dinleyici birkaç saniye sonra yeniden dener.
HEMEN_BEKLE_KODU = 76


@contextmanager
def kilit(yollar, dosya='.kilit', *, bekle=0, uyu=time.sleep, saat=time.monotonic):
    """Bloklamayan kilit; `bekle` > 0 ise o kadar saniye kısa aralıklarla yeniden dener."""
    dizin(yollar.durum)
    fd = os.open(yollar.durum / dosya, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        son = saat() + bekle
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if saat() >= son:
                    raise KilitMesgul() from None
                uyu(0.2)
        yield
    finally:
        os.close(fd)


_GIZLI_AD = re.compile(r'(?i)(?:session[_ -]?id|csrf[_ -]?token|password|passwd|şifre|authorization|ig_did|csrftoken|access_token|refresh_token)')
_GIZLI_ATAMA = re.compile(
    r'''(?ix)(?:session[_ -]?id|csrf[_ -]?token|password|passwd|şifre|authorization|ig_did|access_token|refresh_token)
    ["']?\s*(?:[=:]|%3d)\s*(?:"[^"\r\n]*"|'[^'\r\n]*'|(?:Bearer\s+)?[^\s;&,}\]]+)'''
)


def gizli_degerler(veri, anahtar='', tumu=False):
    """Yalnız çıktı temizliği için; kimlik numaraları sır sayılmaz."""
    if isinstance(veri, dict):
        for ad, deger in veri.items():
            yield from gizli_degerler(deger, ad, tumu or ad == 'cookies')
    elif isinstance(veri, str) and veri and (tumu or _GIZLI_AD.fullmatch(anahtar)):
        # Kısa çerez değerleri (dpr=2, wd=...) sır değildir; maskelenirse thread_id gibi sayılar bozulur.
        if tumu and not _GIZLI_AD.fullmatch(anahtar) and len(veri) < 16:
            return
        if anahtar not in {'ds_user_id', 'ig_direct_region_hint'}:
            yield veri
            yield unquote(veri)
            yield quote(veri, safe='')


class Temizle:
    def __init__(self, degerler=()):
        sirlar = sorted({s for s in degerler if s}, key=lambda s: (-len(s), s))
        self.desen = re.compile('|'.join(re.escape(s) for s in sirlar)) if sirlar else None

    def __call__(self, nesne):
        if isinstance(nesne, str):
            metin = self.desen.sub('[gizli]', nesne) if self.desen else nesne
            return _GIZLI_ATAMA.sub('[gizli]', metin)
        if isinstance(nesne, list):
            return [self(x) for x in nesne]
        if isinstance(nesne, dict):
            return {k: self(v) for k, v in nesne.items()}
        return nesne
