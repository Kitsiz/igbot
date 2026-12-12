from datetime import UTC, datetime, timedelta
from types import SimpleNamespace as Nesne


SIMDI = datetime(2026, 11, 30, 15, 0, tzinfo=UTC)
PAROLA = 'sahte-parola-A7t933-test'
CIKIS = 'sahte-cerez-C6j311-test'
CSRF = 'sahte-csrf-Wms771-test'
TID = '340282366841710300000000000000000000254'


def item(i, metin=None, *, tarih=None):
    t = tarih or SIMDI - timedelta(hours=1) + timedelta(seconds=i)
    return {'item_id': str(i), 'user_id': '2', 'timestamp': int(t.timestamp() * 1_000_000),
            'text': metin if metin is not None else f'Mesaj {i}'}


class Sahte:
    user_id = 1
    authorization = 'Bearer test-fake-header-8367'
    sessionid = CIKIS
    token = CSRF

    def __init__(self, items=None, hata=None):
        self.items = list(items or [])
        self.hata = hata
        self.cagrilar = []
        self.grup_mu = True

    def set_settings(self, ayarlar):
        self.cagrilar.append(('ayar',))
        self.ayarlar = ayarlar

    def account_info(self):
        self.cagrilar.append(('hesap',))
        if self.hata:
            raise self.hata
        return Nesne(pk=1, username='okuyucu')

    def private_request(self, endpoint, *, params):
        self.cagrilar.append((endpoint, params.copy()))
        if endpoint == 'direct_v2/inbox/':
            grup = {'is_group': True, 'users': [{'pk': '2'}, {'pk': '1'}], 'thread_id': TID,
                    'thread_title': 'Okul', 'last_activity_at': SIMDI}
            dm = {'is_group': False, 'thread_id': '22222', 'thread_title': 'Gizli DM başlığı',
                  'items': [{'text': 'Çıktıya girmemesi gereken DM metni'}]}
            return {'inbox': {'threads': [grup, dm], 'oldest_cursor': 'ikinci' if not params.get('cursor') else None}}
        bas = int(params.get('cursor', 0))
        bit = bas + int(params['limit'])
        items = self.items[bas:bit]
        return {'thread': {'thread_id': TID, 'thread_title': 'Okul', 'is_group': self.grup_mu,
                           'users': [{'pk': '2', 'username': 'ogrenci'}],
                           'oldest_cursor': str(bit) if bit < len(self.items) else None, 'items': items}}

    def direct_send(self, text, *, thread_ids):
        self.cagrilar.append(('gonder', text, thread_ids))
        return Nesne(id='123')


def etkinlik(i='5', **kw):
    e = {'tur': 'sinav', 'ders': 'Matematik', 'baslik': 'Matematik ara sınavı', 'tarih': '2026-12-03',
         'baslangic': '10:00', 'bitis': None, 'yer': 'B-204', 'aciklama': '',
         'kaynak_mesaj_idleri': [i], 'guven': 'yuksek'}
    return dict(e, **kw)
