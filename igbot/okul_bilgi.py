"""İmleçten ayrı, kaynak kimliği içermeyen okul bilgisi önbelleği."""
import re
import unicodedata
from datetime import UTC, date, datetime, timedelta

from . import ayiklayici, mesajlar
from .depolama import json_oku, json_yaz

ALANLAR = ayiklayici.ETKINLIK - {'kaynak_mesaj_idleri'}
YENILE = timedelta(hours=6)
ILETISIM_ALANLARI = ayiklayici.ILETISIM_KAYIT
ILETISIM_SINIRI = ayiklayici.ILETISIM_SINIRI


def an(veri):
    deger = veri.get('guncellendi')
    try:
        tarih = datetime.fromisoformat(deger)
    except (TypeError, ValueError):
        return None
    return tarih.astimezone(UTC) if tarih.tzinfo else None


def oku(yollar, tid):
    veri = json_oku(yollar.okul_bilgi)
    return veri if veri.get('thread_id', tid) == tid else {}


def _maske(kisiler):
    adlar = {s for s in kisiler if isinstance(s, str) and s.strip()}
    if not adlar:
        return lambda s: s
    desen = re.compile(r'(?<!\w)(?:' + '|'.join(re.escape(s) for s in sorted(adlar, key=len, reverse=True))
                       + r')(?!\w)', re.IGNORECASE)
    return lambda s: desen.sub('[gönderen]', s) if isinstance(s, str) else s


def _anahtar(metin):
    return ' '.join(unicodedata.normalize('NFKC', metin or '').casefold().split())


# Ek 16: ders takma adları. Birleştirme anahtarı bunlarla normalleşir (görünen `ders` metni değişmez).
# `ders-programi.md` içindeki "Dersler:" satırı (ör. "DB = Databases; ...") bu tabloya eklenir.
DERS_TAKMA = {
    'Mathematics III': ('Math 3', 'Math', 'Maths', 'Mathematics', 'Matematik', 'Matematik 3', 'Mat'),
    'Basic Electronics': ('ELEC', 'Electronics', 'Electronic', 'Elektronik', 'Temel elektronik', 'Elektronik devreler'),
    'Physics': ('PHY', 'Fizik', 'Fizik 1'),
    'Algorithms': ('ALG', 'Algoritmalar', 'Algoritma analizi'),
    'Web Programming': ('WEBP', 'Web programlama'),
    'Spor': ('Sport', 'Sports', 'Spor dersi', 'Beden eğitimi', 'PE'),
}
_DOLGU = {'dersi', 'ders', 'course', 'class'}  # lab/tut/lec anahtarda kalır: aynı gün lab ve ders ayrı olaylardır.
_SIRA = {'1', '2', '3', '4', 'i', 'ii', 'iii', 'iv'}


def _ders_norm(metin):
    metin = unicodedata.normalize('NFKD', unicodedata.normalize('NFKC', metin or '').casefold())
    metin = ''.join(c for c in metin if not unicodedata.combining(c))
    return ' '.join(re.sub(r'[\W_]+', ' ', metin).split())


def _ders_adaylari(metin):
    """Normalleşmiş aday anahtarlar: tümü, parantez öncesi/içi; dolgu ve sıra sözcükleri atılmış hâlleri."""
    parcalar = [metin, re.sub(r'\(.*?\)', ' ', metin), *re.findall(r'\((.*?)\)', metin)]
    adaylar = []
    for p in parcalar:
        n = _ders_norm(p)
        sade = [w for w in n.split() if w not in _DOLGU]
        for a in (n, ' '.join(sade), ' '.join(sade[:-1] if len(sade) > 1 and sade[-1] in _SIRA else sade)):
            if a and a not in adaylar:
                adaylar.append(a)
    return adaylar


def ders_programi_takma(yollar):
    """`ders-programi.md` "Dersler:" satır(lar)ından {kısa ad: tam ad}; dosya yok/bozuksa boş."""
    try:
        metin = (yollar.durum / 'ders-programi.md').read_text(encoding='utf-8')[:20000]
    except (OSError, UnicodeError, AttributeError, TypeError):
        return {}
    blok, iceride = [], False
    for satir in metin.splitlines():
        if re.match(r'\s*Dersler\s*:', satir):
            iceride = True
            blok.append(satir.split(':', 1)[1])
        elif iceride and satir.strip() and not re.match(r'\s*[^\s:=;]+\s*:', satir) and not satir.lstrip().startswith('#'):
            blok.append(satir)
        else:
            iceride = False
    sonuc = {}
    for parca in ';'.join(blok).split(';'):
        if '=' in parca:
            kisa, _, tam = parca.partition('=')
            kisa, tam = kisa.strip(' .'), tam.strip(' .')
            if kisa and tam and len(kisa) <= 80 and len(tam) <= 120:
                sonuc[kisa] = tam
    return sonuc


def takma_tablosu(yollar=None):
    """Normalleşmiş takma ad -> kanonik anahtar (ders tam adının normal hâli)."""
    tablo = {}

    def ekle(tam, *takmalar):
        kanonik = _ders_norm(tam)
        for t in (tam, *takmalar):
            for a in _ders_adaylari(t):
                tablo.setdefault(a, kanonik)

    dosya = ders_programi_takma(yollar) if yollar is not None else {}
    for kisa, tam in dosya.items():
        # Dosyadaki tam ad yerleşik bir dersin takma adıysa onun kanonik anahtarına bağlanır.
        hedef = next((k for k, v in DERS_TAKMA.items() if _ders_norm(tam) in {_ders_norm(x) for x in (k, *v)}), tam)
        ekle(hedef, kisa, tam)
    for tam, takmalar in DERS_TAKMA.items():
        ekle(tam, *takmalar)
    return tablo


_YERLESIK = takma_tablosu()


def ders_anahtar(ders, tablo=None):
    """Ders adını kanonik birleştirme anahtarına çevirir (Math/Matematik/Math 3 -> mathematics iii). Boşsa None."""
    if not isinstance(ders, str) or not ders.strip():
        return None
    tablo = _YERLESIK if tablo is None else tablo
    adaylar = _ders_adaylari(ders)
    return next((tablo[a] for a in adaylar if a in tablo), adaylar[0] if adaylar else None)


GUVEN_SIRA = {'dusuk': 0, 'orta': 1, 'yuksek': 2}


def _etkinlik_birles(grup):
    """Aynı olayın kayıtları: en yüksek güven + en dolu kayıt esas; boş saat/yer diğerlerinden; en uzun açıklama."""
    # Eşitlikte sonraki (daha yeni gözlem) kazanır: birleştirmede eski dosya önce, yeni sonuç sonra gelir.
    esas = max(reversed(grup), key=lambda e: (GUVEN_SIRA.get(e.get('guven'), 0),
                                              sum(e.get(k) is not None for k in ('baslangic', 'bitis', 'yer'))))
    sonuc = dict(esas)
    sirali = sorted(grup, key=lambda e: -GUVEN_SIRA.get(e.get('guven'), 0))
    for alan in ('baslangic', 'bitis', 'yer', 'ders'):
        if sonuc.get(alan) is None:
            sonuc[alan] = next((e[alan] for e in sirali if e.get(alan) is not None), None)
    sonuc['aciklama'] = max((e.get('aciklama') or '' for e in reversed(grup)), key=len)
    if 'kaynak_mesaj_idleri' in esas:
        sonuc['kaynak_mesaj_idleri'] = list(dict.fromkeys(i for e in grup for i in e.get('kaynak_mesaj_idleri') or []))
    return sonuc


def etkinlik_birlestir(liste, tablo=None):
    """Aynı tür + tarih + (takma adı normalleşmiş) ders olaylarını tek kayıtta toplar. Başlangıç saatleri farklıysa
    (ikisi de dolu) ayrı olay sayılır. Dersi olmayan olaylarda başlık da anahtara girer."""
    gruplar = []
    for e in liste:
        dk = ders_anahtar(e.get('ders'), tablo)
        anahtar = (e.get('tur'), e.get('tarih'), dk) if dk else (e.get('tur'), e.get('tarih'), None, _anahtar(e.get('baslik')))
        for g in gruplar:
            if g[0] == anahtar and (g[1] is None or e.get('baslangic') is None or g[1] == e.get('baslangic')):
                g[2].append(e)
                g[1] = g[1] or e.get('baslangic')
                break
        else:
            gruplar.append([anahtar, e.get('baslangic'), [e]])
    return sorted((_etkinlik_birles(g[2]) for g in gruplar), key=lambda e: (e['tarih'], e['baslangic'] or ''))


# Bu türlerde aynı değer tek kayıttır (kişi/ders adı farklı yazılsa da). Diğerlerinde (oda, ofis saati, ad, diğer)
# ders de anahtara girer: aynı oda numarası iki farklı dersin bilgisi olabilir.
TEKIL_DEGER = frozenset({'e-posta', 'telefon', 'kod'})


def _iletisim_anahtar(k, tablo=None):
    deger = _anahtar(k['deger'])
    if k['tur'] == 'telefon':
        deger = ''.join(c for c in deger if c.isdigit())
    elif k['tur'] not in ('diger', 'ad', 'ofis_saati'):
        deger = deger.replace(' ', '')
    if k['tur'] in TEKIL_DEGER:
        return (k['tur'], deger)
    return (k['tur'], ders_anahtar(k.get('ders'), tablo) or _anahtar(k['kisi']), deger)


def iletisim_oku(veri, maskele=lambda s: s):
    """Dosyadaki `iletisim` listesi (eski dosyalarda yok); biçimi bozuk kayıtlar sessizce atlanır."""
    liste = veri.get('iletisim', [])
    sonuc = []
    for k in liste if isinstance(liste, list) else []:
        try:
            if (not isinstance(k, dict) or k.keys() != ILETISIM_ALANLARI or k['tur'] not in ayiklayici.ILETISIM_TURLERI
                    or k['guven'] not in ayiklayici.ILETISIM_GUVEN or not isinstance(k['deger'], str)
                    or not isinstance(k['kisi'], str) or not (k['ders'] is None or isinstance(k['ders'], str))):
                continue
            date.fromisoformat(k['kaynak_tarih'])
            if k['tur'] == 'ad' and (maskele(k['deger']) != k['deger'] or not ayiklayici.ad_gecerli(k['deger'])):
                continue  # Ek 16: grup üyesi/gönderen adına benzeyen ad kaydı tutulmaz.
            sonuc.append({**k, 'kisi': maskele(k['kisi']), 'ders': maskele(k['ders']) if k['ders'] else None})
        except (ValueError, TypeError):
            continue
    return sonuc


def iletisim_birlestir(*listeler, tablo=None):
    """Ek 16: e-posta/telefon/kod tur+deger ile (büyük/küçük harf, boşluk duyarsız), diğerleri tur+ders+deger ile
    tekilleşir. En yeni kaynak_tarih esas kalır; boş ders diğer kayıttan, `resmi_duyuru` güveni korunur.
    En yeni 100 kayıt, yeniden eskiye."""
    en_yeni = {}
    for liste in listeler:
        for k in liste:
            a = _iletisim_anahtar(k, tablo)
            onceki = en_yeni.get(a)
            if onceki is None:
                en_yeni[a] = k
                continue
            esas, diger = (k, onceki) if k['kaynak_tarih'] >= onceki['kaynak_tarih'] else (onceki, k)
            en_yeni[a] = {**esas, 'ders': esas['ders'] or diger['ders'],
                          'guven': 'resmi_duyuru' if 'resmi_duyuru' in (esas['guven'], diger['guven']) else esas['guven']}
    return sorted(en_yeni.values(), key=lambda k: (k['kaynak_tarih'], k['kisi'], k['tur'], k['deger']),
                  reverse=True)[:ILETISIM_SINIRI]


def icerik(veri, simdi, kisiler=(), tablo=None):
    bugun = simdi.astimezone(mesajlar.YEREL).date()
    maskele = _maske(kisiler)
    etkinlikler = []
    for e in veri.get('etkinlikler', []):
        if date.fromisoformat(e['tarih']) >= bugun:
            etkinlikler.append({k: maskele(e[k]) if k in {'ders', 'baslik', 'yer', 'aciklama'} else e[k]
                                for k in sorted(ALANLAR)})
    cikti = {'etkinlikler': etkinlik_birlestir(etkinlikler, tablo),
             'duyurular': [{'ozet': maskele(d['ozet'])} for d in veri.get('duyurular', [])]}
    iletisim = iletisim_oku(veri, maskele)
    if iletisim:
        cikti['iletisim'] = iletisim_birlestir(iletisim, tablo=tablo)
    return cikti


def birlestir(yollar, tid, sonuc, simdi, kisiler=()):
    etkinlikler, duyurular, iletisim = [], {}, []
    eski = oku(yollar, tid)
    tablo = takma_tablosu(yollar)
    for veri in (eski, sonuc):
        icerikler = icerik(veri, simdi, kisiler, tablo)
        iletisim.extend(icerikler.get('iletisim', []))
        etkinlikler.extend(icerikler['etkinlikler'])
        for d in icerikler['duyurular']:
            duyurular[_anahtar(d['ozet'])] = d
    # Artımlı kontrol yalnız yeni gözlemleri birleştirir; var olan gelecekteki kayıtları korur.
    # Ek 16: aynı olayın tekrarları (Math/Matematik, aynı gün/tür) tek kayda iner; eski dosya da bu yazımda temizlenir.
    veri = {'thread_id': tid, 'guncellendi': mesajlar.iso(max(an(eski) or simdi, simdi)),
            'etkinlikler': etkinlik_birlestir(etkinlikler, tablo),
            'duyurular': list(duyurular.values()), 'iletisim': iletisim_birlestir(iletisim, tablo=tablo)}
    json_yaz(yollar.okul_bilgi, veri)
    return veri


def iletisim_ekle(yollar, tid, yeni, simdi, kisiler=()):
    """Yalnız `iletisim` birikimini günceller (iletisim-doldur); etkinlik, duyuru ve `guncellendi` aynen kalır."""
    eski = oku(yollar, tid)
    maskele = _maske(kisiler)
    veri = {**eski, 'thread_id': tid, 'etkinlikler': eski.get('etkinlikler', []), 'duyurular': eski.get('duyurular', [])}
    veri['iletisim'] = iletisim_birlestir(iletisim_oku(eski, maskele), iletisim_oku({'iletisim': yeni}, maskele),
                                          tablo=takma_tablosu(yollar))
    json_yaz(yollar.okul_bilgi, veri)
    return veri


def tekrar_temizle(yollar, tid, yaz=False):
    """Ek 16 `okul-temizle`: var olan dosyadaki tekrar etkinlik/iletişim kayıtlarını birleştirir. Geçmiş etkinlikler,
    duyurular ve `guncellendi` aynen kalır. `yaz=False` (kuru çalışma) dosyaya dokunmaz. Dönen: yalnız sayılar."""
    eski = oku(yollar, tid)
    tablo = takma_tablosu(yollar)
    hepsi = eski.get('etkinlikler', []) if isinstance(eski.get('etkinlikler'), list) else []
    gecerli = [e for e in hepsi if isinstance(e, dict) and ALANLAR <= e.keys()]
    yeni_etk = etkinlik_birlestir(gecerli, tablo) + [e for e in hepsi if not (isinstance(e, dict) and ALANLAR <= e.keys())]
    il_eski = iletisim_oku(eski)
    yeni_il = iletisim_birlestir(il_eski, tablo=tablo)
    sayilar = {'etkinlik': [len(hepsi), len(yeni_etk)],
               'iletisim': [len(eski.get('iletisim', []) if isinstance(eski.get('iletisim'), list) else []), len(yeni_il)],
               'duyuru': len(eski.get('duyurular', [])), 'yazildi': False}
    if yaz and eski and (sayilar['etkinlik'][0] != sayilar['etkinlik'][1] or sayilar['iletisim'][0] != sayilar['iletisim'][1]):
        json_yaz(yollar.okul_bilgi, {**eski, 'etkinlikler': yeni_etk, 'iletisim': yeni_il})
        sayilar['yazildi'] = True
    return sayilar


def ayikla(ham, model, yol, yollar, tid, simdi, temizle, runner, kisiler):
    # Cevapçıdaki otomatik okul yenilemesi metinle sınırlı; okul resimlerini kontrol okur.
    sonuc = ayiklayici.ayikla(ham['mesajlar'], model, yol, yollar, simdi, temizle, runner=runner)
    bilgi = birlestir(yollar, tid, sonuc, simdi, kisiler)
    return sonuc, bilgi
