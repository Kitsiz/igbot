"""Test ortamı: gerçek durum dizinine, gerçek gruplara veya makinenin saat dilimine bağlı kalmaz."""
import os
import tempfile

_KOK = tempfile.mkdtemp(prefix='igbot-test-')
os.environ['IGBOT_DURUM_DIZINI'] = os.path.join(_KOK, 'durum')
os.environ['IGBOT_GIZLI_DIZIN'] = os.path.join(_KOK, 'gizli')
os.environ['IGBOT_TZ'] = 'Europe/Athens'  # testlerdeki saatler UTC+2/+3 (EET/EEST) varsayar
os.environ['IGBOT_OKUL_THREAD_ID'] = '340282366841710300000000000000000000901'  # sahte okul grubu kimliği
os.environ['IGBOT_SEHIR'] = 'İstanbul'
