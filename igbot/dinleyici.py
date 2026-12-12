"""MQTT yalnız zil çalar; mesaj okuma/gönderme mevcut cevapla komutunda kalır."""
import json
import os
import select
import signal
import subprocess
import sys
import time
from contextlib import contextmanager, suppress
from pathlib import Path

from instagrapi.realtime.mqttot import write_pingreq_packet

from . import cevapci, instagram, mesajlar
from .depolama import HEMEN_BEKLE_KODU, HEMEN_KILIT_KODU, Yollar, atomik, json_oku, json_yaz, kilit

PING_SN = 12
OKUMA_SN = 8
YENILE_SN = 6 * 60 * 60
BIRLESTIR_SN = 2.5  # Ek 8b: art arda mesajları tek tura topla
TUR_ARALIGI_SN = 4
KILIT_ARALIGI_SN = 3
KILIT_TEKRAR = 5
BEKLE_ARALIGI_SN = 5  # yalnız "@bot" yazılıp devamı beklenirken yeniden deneme aralığı
COCUK_LOG_SINIRI = 256 * 1024


def _log(yollar, saat, olay, **sayilar):
    cevapci._log_satiri(yollar, json.dumps({'zaman': mesajlar.iso(saat()), 'dinleyici': olay, **sayilar}))


def zil_mi(payload, hedef, bot):
    mesaj = payload.get('message') if isinstance(payload, dict) else None
    if not isinstance(mesaj, dict):
        return False
    tid = mesaj.get('thread_id')
    if type(tid) not in (str, int) or str(tid) != hedef or mesaj.get('op') != 'add':
        return False
    uid = mesaj.get('user_id')
    return type(uid) not in (str, int) or str(uid) != bot


def _okunabilir(sock, bekle):
    # TLS daha önce çektiği baytları çekirdek soketi hazır olmadan da verebilir.
    return sock.pending() > 0 or bool(select.select([sock], [], [], bekle)[0])


def cocuk_log_ac(yollar):
    """Çocuğun stderr'i (yalnız sabit hata iletileri; mesaj metni basılmaz) için 600, boyutu sınırlı günlük."""
    yol = yollar.durum / 'dinleyici-cocuk.log'
    try:
        if yol.stat().st_size > COCUK_LOG_SINIRI:
            os.replace(yol, yol.with_suffix('.log.1'))
    except FileNotFoundError:
        pass
    fd = os.open(yol, os.O_WRONLY | os.O_APPEND | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    os.fchmod(fd, 0o600)
    return fd


def _cevapla(yollar=None):
    giris = Path(__file__).resolve().parents[1] / 'igbot.py'
    # stdout atılır; stderr yalnız sabit hata iletileri taşır ve dinleyici-cocuk.log'a gider.
    try:
        fd = cocuk_log_ac(yollar or Yollar.ev())
    except OSError:
        fd = None
    try:
        return subprocess.Popen([sys.executable, str(giris), 'cevapla', '--hemen'], stdin=subprocess.DEVNULL,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL if fd is None else fd)
    finally:
        if fd is not None:
            os.close(fd)


class _Turlar:
    def __init__(self):
        self.zil_zamani = None
        self.son_baslangic = float('-inf')
        self.cocuk = None
        self.tekrar_zamani = None
        self.tekrar = 0
        self.tekrar_kodu = None

    def zil(self, an):
        # İlk olay süreyi başlatır; yoğun bir akış cevabı sonsuza kadar ertelemez.
        if self.zil_zamani is None:
            self.zil_zamani = an

    def siradaki(self, an):
        if self.cocuk is not None:
            return an + 0.25
        if self.tekrar_zamani is not None:
            if self.tekrar_kodu == HEMEN_BEKLE_KODU and self.zil_zamani is not None:
                # Beklenen devam mesajı geldi: tekrar zamanını beklemeden birleştirip çalış.
                return min(self.tekrar_zamani, max(self.zil_zamani + BIRLESTIR_SN, self.son_baslangic + TUR_ARALIGI_SN))
            return self.tekrar_zamani
        if self.zil_zamani is not None:
            return max(self.zil_zamani + BIRLESTIR_SN, self.son_baslangic + TUR_ARALIGI_SN)
        return float('inf')

    def ilerlet(self, an, baslat, log):
        if self.cocuk is not None:
            kod = self.cocuk.poll()
            if kod is None:
                return
            self.cocuk = None
            log('tur', kod=kod, tekrar=self.tekrar)
            if kod in (HEMEN_KILIT_KODU, HEMEN_BEKLE_KODU) and self.tekrar < KILIT_TEKRAR:
                self.tekrar += 1
                self.tekrar_kodu = kod
                self.tekrar_zamani = an + (KILIT_ARALIGI_SN if kod == HEMEN_KILIT_KODU else BEKLE_ARALIGI_SN)
        if an >= self.siradaki(an):
            if self.tekrar_zamani is None:
                self.tekrar = 0
            # Kilit alınamadıysa, aradaki ziller de yeniden denenecek aynı tura girer.
            self.tekrar_zamani = self.zil_zamani = self.tekrar_kodu = None
            self.son_baslangic = an
            self.cocuk = baslat()

    def kapat(self):
        if self.cocuk is None or self.cocuk.poll() is not None:
            return
        self.cocuk.terminate()
        try:
            self.cocuk.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.cocuk.kill()
            self.cocuk.wait()


def dinle(yollar, istemci_fabrika, saat, *, an=time.monotonic, uyu=time.sleep,
          hazir=_okunabilir, baslat=None, dur=lambda: False):
    if baslat is None:
        def baslat():
            return _cevapla(yollar)
    # Süreç genel cevapçı kilidini tutmaz. Tek dinleyici nabzın sahibi olur.
    with kilit(yollar, '.dinleyici-kilit'):
        return _dinle(yollar, istemci_fabrika, saat, an, uyu, hazir, baslat, dur)


def _dinle(yollar, istemci_fabrika, saat, an, uyu, hazir, baslat, dur):
    turlar = _Turlar()
    nabiz = yollar.dinleyici_nabiz

    def log(olay, **sayilar):
        _log(yollar, saat, olay, **sayilar)

    def hedef_oku():
        if cevapci.kapali(yollar):
            return None
        config = json_oku(yollar.config)
        ayarlar = cevapci.ayar(config)
        if ayarlar['etkin'] is not True:
            return None
        return instagram.cevap_hedefi({**config, 'cevapci': ayarlar})

    try:
        nabiz.unlink(missing_ok=True)
        hedef = hedef_oku()
        if hedef is None:
            uyu(60)
            return 0
        while not dur() and hedef_oku() == hedef:
            rt = None
            try:
                istemci, hesap, _ = instagram.oturum_ac(yollar, istemci_fabrika)
                instagram.sayfa(istemci, hedef, limit=0)  # DM seçilmişse abone olma.
                rt = istemci.realtime_client()
                bot = str(hesap.pk)
                c_bekliyor = False

                def olay(payload):
                    # Callback yalnız bayrak kurar; payload callback dışına hiç çıkmaz.
                    nonlocal c_bekliyor
                    if zil_mi(payload, hedef, bot):
                        c_bekliyor = True

                rt.on('message', olay)
                rt.connect()
                instagram.realtime_abone_ol(istemci, rt)
                sock = rt.transport.sock
                sock.settimeout(OKUMA_SN)
                baslangic = an()
                ping, yenile = baslangic + PING_SN, baslangic + YENILE_SN
                log('baglandi')
                while not dur() and hedef_oku() == hedef:
                    simdi = an()
                    if simdi >= yenile:
                        break
                    if simdi >= ping:
                        rt.transport.send(write_pingreq_packet())
                        json_yaz(nabiz, {'zaman': mesajlar.iso(saat())})
                        ping = an() + PING_SN
                    turlar.ilerlet(an(), baslat, log)
                    simdi = an()
                    bekle = max(0, min(ping, yenile, turlar.siradaki(simdi), simdi + OKUMA_SN) - simdi)
                    if not hazir(sock, bekle):
                        continue
                    try:
                        paket = rt.read_once()
                    except TimeoutError:
                        continue
                    if getattr(paket, 'packet_type', None) == 'disconnect':
                        raise ConnectionError
                    if c_bekliyor:
                        turlar.zil(an())
                        log('zil')
                        c_bekliyor = False
            finally:
                nabiz.unlink(missing_ok=True)
                if rt is not None:
                    try:
                        rt.disconnect()
                    except Exception:
                        # Kitaplık DISCONNECT yazamazsa soketi yine de kapat.
                        with suppress(Exception):
                            rt.transport.disconnect()
                    log('kapandi')
    except Exception as exc:
        h = instagram.hata_cevir(exc)
        if h.kod in (3, 4):
            neden = h.mesaj if h.mesaj in cevapci.KAPATMA_NEDENLERI else (
                instagram.OTURUM if h.kod == 3 else instagram.HIZ)
            atomik(yollar.cevapci_kapali, neden + '\n')
        log('hata', kod=h.kod)
        return h.kod if h.kod in (3, 4) else 1
    finally:
        turlar.kapat()
    return 0


@contextmanager
def durma_sinyali():
    dur = False

    def durdur(*_):
        nonlocal dur
        dur = True

    onceki = {s: signal.signal(s, durdur) for s in (signal.SIGINT, signal.SIGTERM)}
    try:
        yield lambda: dur
    finally:
        for s, isleyici in onceki.items():
            signal.signal(s, isleyici)
