import sys
from contextlib import contextmanager
from pathlib import Path

from igbot.depolama import Hata, Yollar
from igbot.form import sun
from igbot.tarayici import GirisSonucu, instagram_giris
from tests.sahte import CIKIS, PAROLA
from tests.sahte_tarayici import Sayfa


def giris(senaryo, kullanici, parola, akis, yollar):
    if kullanici == 'hatali':
        raise RuntimeError(f'{parola} {CIKIS} Cookie: baska-gizli-deger')
    assert kullanici == 'ogrenci' and parola == PAROLA
    sayfa = Sayfa('kod' if senaryo == 'api-hata' else senaryo)

    @contextmanager
    def tarayici(yollar, akis):
        try:
            yield sayfa, sayfa
        finally:
            (yollar.gizli.parent / 'tarayici-kapandi').touch()

    def dogrula(yollar, degerler, kullanici):
        assert degerler == {'sessionid': CIKIS, 'ds_user_id': '123'}
        if senaryo == 'api-hata':
            raise Hata(5, 'Web oturumu Instagram API’sinde doğrulanamadı.') from RuntimeError(CIKIS)
        return {'cookies': {'sessionid': CIKIS}, 'password': parola,
                'nested': {'verification_code': '654321'}, 'uuids': {'uuid': 'sabit-cihaz'}}

    sonuc = instagram_giris(kullanici, parola, akis, yollar, tarayici=tarayici, dogrula=dogrula)
    assert isinstance(sonuc, GirisSonucu)
    assert sayfa.gonderim == 1
    if senaryo in ('secim', 'dolu'):
        assert sayfa.resimler == (1 if senaryo == 'secim' else 0)
    return sonuc


if __name__ == '__main__':
    p = Path(sys.argv[1])
    senaryo = sys.argv[3] if len(sys.argv) > 3 else 'kod'
    raise SystemExit(sun('127.0.0.1', 0, p / 'url', yollar=Yollar(p / 'durum', p / 'gizli'),
                         giris=lambda *args: giris(senaryo, *args), sure=float(sys.argv[2]), yerel=True))
