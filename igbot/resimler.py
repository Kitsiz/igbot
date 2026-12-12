"""Kalıcı DM fotoğraflarını seçer ve diske değmeden modele hazırlar."""
import io
import re
import warnings
from dataclasses import dataclass, field
from itertools import islice
from urllib.parse import urlsplit

from curl_cffi import Curl, CurlError, CurlInfo, CurlOpt
from PIL import Image, ImageOps


VARSAYILAN = {'etkin': True, 'kontrol_en_fazla': 10, 'cevap_en_fazla': 6, 'okul_taze_en_fazla': 4}
INDIRME_SINIRI = 6 * 1024 * 1024
ISTEM_SINIRI = 15_000_000  # Base64 kodlanmış görüntü bloklarının veri bütçesi.
ADAY_KENARI = 1440
CIKTI_KENARI = 1568
PIKSEL_SINIRI = 25_000_000
ZAMAN_ASIMI_MS = 15_000
BICIMLER = {b'image/jpeg': 'JPEG', b'image/png': 'PNG', b'image/webp': 'WEBP'}
_HOST = re.compile(r'(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+(?:cdninstagram\.com|fbcdn\.net)\Z')
_CDN_BAGLANTI = re.compile(
    r'''(?i)(?:[a-z][a-z0-9+.-]*:)?(?://)?(?:[\w-]+\.)*(?:cdninstagram\.com|fbcdn\.net)'''
    r'''(?=[:/?#\s<>"']|$)[^\s<>"']*'''
)


@dataclass(frozen=True)
class Kaynak:
    mesaj_id: str
    url: str = field(repr=False)
    ana_id: str = ''  # Ek 24: albüm elemanında asıl mesaj kimliği (`<ana_id>_<sıra>`); tek fotoğrafta boş


@dataclass(frozen=True)
class Resim:
    mesaj_id: str
    jpeg: bytes = field(repr=False)
    ana_id: str = ''


def sinir(config, komut):
    ayar = config.get('resimler', {})
    if not isinstance(ayar, dict) or ayar.get('etkin', True) is not True:
        return 0
    anahtar = f'{komut}_en_fazla'
    tavan = VARSAYILAN[anahtar]
    n = ayar.get(anahtar, tavan)
    return max(0, min(n, tavan)) if type(n) is int else 0


def cdn_url(url):
    if not isinstance(url, str) or not url.isascii() or any(ord(c) <= 32 or ord(c) == 127 or c == '\\' for c in url):
        return False
    try:
        parca = urlsplit(url)
        return (parca.scheme == 'https' and _HOST.fullmatch(parca.hostname or '') is not None
                and parca.username is None and parca.password is None
                and parca.port in (None, 443) and not parca.fragment)
    except ValueError:
        return False


def baglanti_maskele(metin):
    return _CDN_BAGLANTI.sub('[resim bağlantısı çıkarıldı]', metin)


def kaybolan(veri):
    tur = veri.get('item_type')
    mod = veri.get('view_mode')
    return (tur in ('raven_media', 'ephemeral_media', 'view_once') or bool(veri.get('raven_media'))
            or (mod is not None and mod != 'permanent')
            or any(veri.get(k) for k in ('ephemeral', 'is_ephemeral', 'ephemeral_media', 'view_once',
                                         'is_view_once', 'is_shh_mode', 'replay_expiring_at_us',
                                         'expiring_media_action_summary', 'ephemeral_media_view_mode')))


def kaybolan_fotograf(item):
    if kaybolan(item):
        return True
    for anahtar in ('media', 'visual_media'):
        medya = item.get(anahtar)
        for m in medya if isinstance(medya, list) else (medya,):
            if isinstance(m, dict) and (kaybolan(m) or (anahtar == 'visual_media' and isinstance(m.get('media'), dict)
                                                       and kaybolan(m['media']))):
                return True
    return False


def _aday(media):
    if not isinstance(media, dict) or kaybolan(media):
        return None
    tur = media.get('media_type')
    if type(tur) not in (int, str) or tur not in (1, '1') or media.get('video_versions'):
        return None
    return _en_iyi_url(media.get('image_versions2'))


def _en_iyi_url(versiyonlar):
    liste = versiyonlar.get('candidates') if isinstance(versiyonlar, dict) else None
    if not isinstance(liste, list):
        return None
    url, en_iyi = None, 0
    for aday in liste:
        if not isinstance(aday, dict):
            continue
        w, h = aday.get('width'), aday.get('height')
        if (type(w) is int and type(h) is int and 0 < min(w, h)
                and en_iyi < max(w, h) <= ADAY_KENARI and cdn_url(aday.get('url'))):
            url, en_iyi = aday['url'], max(w, h)
    return url


ALBUM_HEDEF = 'instagram://media_viewer'


def album_elemanlari(item):
    """Ek 24: tek seferde gönderilen çoklu fotoğraf (albüm) = `generic_xma` listesi. Yalnız `target_url`'i
    `instagram://media_viewer` ile başlayan VE dolu `image_versions2.candidates` taşıyan elemanlar sayılır
    (çıkartma, gönderi/reel paylaşımı, bağlantı önizlemesi hariç; `sticker_type` doluysa asla).
    Dönüş: [(eleman sırası, indirilebilir CDN url'si veya None)]."""
    if not isinstance(item, dict) or kaybolan(item) or item.get('item_type') not in (None, 'generic_xma'):
        return []
    liste = item.get('generic_xma')
    sonuc = []
    for sira, e in enumerate(liste if isinstance(liste, list) else ()):
        if not isinstance(e, dict) or e.get('sticker_type') or kaybolan(e):
            continue
        hedef = e.get('target_url')
        versiyonlar = e.get('image_versions2')
        if (isinstance(hedef, str) and hedef.startswith(ALBUM_HEDEF) and isinstance(versiyonlar, dict)
                and isinstance(versiyonlar.get('candidates'), list) and versiyonlar['candidates']):
            sonuc.append((sira, _en_iyi_url(versiyonlar) or _album_yedek_url(versiyonlar)))
    return sonuc


def _album_yedek_url(versiyonlar):
    """Ek 24b: albüm elemanları çoğu zaman yalnız tam boy aday taşır (canlıda 2480x3307, tek aday); 1440 px sınırı
    hepsini eliyordu. Yedek: piksel sınırı içindeki en küçük aday (indirme 6 MB ile sınırlı, çıktı 1568 px'e küçülür)."""
    liste = versiyonlar.get('candidates') if isinstance(versiyonlar, dict) else None
    url, en_kucuk = None, None
    for aday in liste if isinstance(liste, list) else ():
        if not isinstance(aday, dict):
            continue
        w, h = aday.get('width'), aday.get('height')
        if (type(w) is int and type(h) is int and 0 < min(w, h) and w * h <= PIKSEL_SINIRI
                and cdn_url(aday.get('url')) and (en_kucuk is None or w * h < en_kucuk)):
            url, en_kucuk = aday['url'], w * h
    return url


def album_mi(item):
    return bool(album_elemanlari(item))


def adaylar(item):
    yield from _tek_adaylar(item)
    if isinstance(item, dict) and not kaybolan(item):
        for _, url in album_elemanlari(item):
            if url:
                yield url


def _tek_adaylar(item):
    if not isinstance(item, dict) or kaybolan(item):
        return
    tur = item.get('item_type')
    # Tür eksik olabilir (özellikle alıntıda), ama açıkça başka bir türü fotoğraf sayma.
    for anahtar in ('media', 'visual_media') if tur is None else (tur,):
        if anahtar not in ('media', 'visual_media'):
            continue
        veri = item.get(anahtar)
        for media in veri if isinstance(veri, list) else (veri,):
            if anahtar == 'visual_media':
                if not isinstance(media, dict) or media.get('view_mode') != 'permanent' or kaybolan(media):
                    continue
                media = media.get('media')
            if url := _aday(media):
                yield url


def kaynaklar(item, mesaj_id):
    """Tek fotoğraf anahtarı değişmez (`mesaj_id`); albüm elemanı `<mesaj_id>_<sıra>` (örn. 1234_0, 1234_1)."""
    if isinstance(item, dict) and not kaybolan(item):
        for sira, url in album_elemanlari(item):
            if url:
                yield Kaynak(f'{mesaj_id}_{sira}', url, mesaj_id)
    yield from (Kaynak(mesaj_id, url) for url in dict.fromkeys(_tek_adaylar(item)))


def hafiza_ayir(item, mesaj_id, hafiza):
    """Ek 24: (önceden okunmuş özet metni | None, okunmamış Kaynak listesi). Tek fotoğrafta özet mesaj kimliğiyle,
    albümde eleman başına (`<mesaj_id>_<sıra>`) aranır; okunmuş eleman yeniden indirilmez."""
    kaynak = list(kaynaklar(item, mesaj_id))
    if not any(k.ana_id for k in kaynak):
        if hafiza is not None and (ozet := hafiza.metin(mesaj_id)):
            return ozet, []
        return None, kaynak
    ozetler, bekleyen = [], []
    for k in kaynak:
        if k.ana_id and hafiza is not None and (ozet := hafiza.metin(k.mesaj_id)):
            ozetler.append(ozet)
        else:
            bekleyen.append(k)
    return (' '.join(ozetler) or None), bekleyen


def indir(url):
    """Yönlendirme, proxy, çerez veya hesap oturumu kullanmadan tek HTTPS isteği."""
    if not cdn_url(url):
        return None
    govde = bytearray()
    asildi = False

    def al(parca):
        nonlocal asildi
        if asildi or len(govde) + len(parca) > INDIRME_SINIRI:
            asildi = True
            return 0  # libcurl aktarımı keser.
        govde.extend(parca)
        return len(parca)

    curl = Curl()
    try:
        for secenek, deger in ((CurlOpt.URL, url), (CurlOpt.PROTOCOLS_STR, 'https'),
                                (CurlOpt.FOLLOWLOCATION, 0), (CurlOpt.PROXY, ''), (CurlOpt.NETRC, 0),
                                (CurlOpt.TIMEOUT_MS, ZAMAN_ASIMI_MS), (CurlOpt.SSL_VERIFYPEER, 1),
                                (CurlOpt.SSL_VERIFYHOST, 2), (CurlOpt.MAXFILESIZE_LARGE, INDIRME_SINIRI),
                                (CurlOpt.WRITEFUNCTION, al)):
            curl.setopt(secenek, deger)
        curl.perform()
        if asildi or curl.getinfo(CurlInfo.RESPONSE_CODE) != 200:
            return None
        mime = curl.getinfo(CurlInfo.CONTENT_TYPE)
        bicim = BICIMLER.get(mime.partition(b';')[0].strip().lower()) if isinstance(mime, bytes) else None
        return jpeg_yap(govde, bicim) if bicim else None
    except (CurlError, OSError, ValueError):
        # Hata metni CDN URL'sini içerebilir; loglama veya hata çıktısı yok.
        return None
    finally:
        curl.close()


def jpeg_yap(veri, bicim):
    with warnings.catch_warnings():
        warnings.simplefilter('error', Image.DecompressionBombWarning)
        try:
            with Image.open(io.BytesIO(veri), formats=[bicim]) as resim:
                if resim.width * resim.height > PIKSEL_SINIRI or getattr(resim, 'n_frames', 1) != 1:
                    return None
                resim.verify()
            with Image.open(io.BytesIO(veri), formats=[bicim]) as resim:
                resim = ImageOps.exif_transpose(resim).convert('RGB')
                resim.thumbnail((CIKTI_KENARI, CIKTI_KENARI), Image.Resampling.LANCZOS)
                resim.info.clear()
                with io.BytesIO() as cikti:
                    resim.save(cikti, 'JPEG', quality=85)
                    return cikti.getvalue()
        except (OSError, SyntaxError, ValueError, OverflowError, Image.DecompressionBombError,
                Image.DecompressionBombWarning):
            return None


def hazirla(kaynaklar, limit, *, devam=None, durum=None):
    """`devam` (Ek 17): verilirse her indirmeden önce sorulur; False ise kalanlar atlanır (`durum['atlandi']`).
    `durum` (dict) verilirse içeriksiz sayaçlar yazılır: denenen, basarisiz, atlandi."""
    toplam = 0
    sonuc = []
    if durum is not None:
        durum.update(denenen=0, basarisiz=0, atlandi=False)
    # Sınır başarısız istekleri de kapsar (başka bir resimle tekrar denenmez).
    for kaynak in islice(kaynaklar, limit):
        if devam is not None and not devam():
            if durum is not None:
                durum['atlandi'] = True
            break
        jpeg = indir(kaynak.url)
        if durum is not None:
            durum['denenen'] += 1
        if not jpeg:
            if durum is not None:
                durum['basarisiz'] += 1
            continue
        b64_boyut = 4 * ((len(jpeg) + 2) // 3)
        if toplam + b64_boyut > ISTEM_SINIRI:
            continue
        toplam += b64_boyut
        sonuc.append(Resim(kaynak.mesaj_id, jpeg, kaynak.ana_id))
    return sonuc
