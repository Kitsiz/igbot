"""Fotoğraf baytlarını değil, doğrulanmış kısa açıklamaları saklar."""
import re
from datetime import timedelta, datetime

from .depolama import json_oku, json_yaz
from .mesajlar import iso


KAPASITE = 1000
OMUR = timedelta(days=90)
OZET_SINIRI = 600
_ANAHTAR = re.compile(r'[0-9]{1,64}:[a-zA-Z0-9_:-]{1,128}\Z')


class Hafiza:
    def __init__(self, yollar, thread_id, simdi, *, salt_okunur=False):
        self.yol = yollar.resim_hafiza
        self.thread_id = thread_id
        self.simdi = simdi
        try:
            eski = json_oku(self.yol)
        except (ValueError, RecursionError):
            eski = {}
        self.veri = self._buda(eski)
        if not salt_okunur and self.veri != eski:
            json_yaz(self.yol, self.veri)

    def _buda(self, veri):
        secilenler = []
        for anahtar, kayit in veri.items():
            if not _ANAHTAR.fullmatch(anahtar) or not isinstance(kayit, dict):
                continue
            ozet, zaman = kayit.get('ozet'), kayit.get('zaman')
            if not isinstance(ozet, str) or not ozet.strip() or not isinstance(zaman, str):
                continue
            try:
                tarih = datetime.fromisoformat(zaman)
                if tarih.tzinfo is None or tarih < self.simdi - OMUR:
                    continue
            except (ValueError, OverflowError):
                continue
            secilenler.append((tarih, anahtar, {'ozet': ozet[:OZET_SINIRI], 'zaman': zaman}))
        # Eşit zamanda dosyadaki kayıt sırasını koru; eklenenler en yeni sayılır.
        return {k: v for _, k, v in sorted(secilenler, key=lambda x: x[0])[-KAPASITE:]}

    def _anahtar(self, mid):
        return f'{self.thread_id}:{mid}'

    def var(self, mid):
        return self._anahtar(mid) in self.veri

    def metin(self, mid):
        kayit = self.veri.get(self._anahtar(mid))
        if kayit:
            return f'[resim mesaj_id={mid} (önceden okundu)]: {kayit["ozet"]}'
        return None

    def ekle(self, ozetler, simdi):
        yeni = dict(self.veri)
        zaman = iso(simdi)
        for mid, ozet in ozetler.items():
            yeni.setdefault(self._anahtar(mid), {'ozet': ozet, 'zaman': zaman})
        if yeni != self.veri:
            self.veri = self._buda(yeni)
            json_yaz(self.yol, self.veri)
