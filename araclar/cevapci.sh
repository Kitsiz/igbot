#!/bin/bash
# macOS launchd ile cevapçıyı/dinleyiciyi açar-kapatır. Etiket öneki: IGBOT_ETIKET (varsayılan com.example.igbot).
# Şablonlar: araclar/launchd/igbot-{cevapci,dinleyici}.plist (yollar kurulumda otomatik doldurulur).
set -euo pipefail
umask 077
proje="$(cd -- "$(dirname -- "$0")/.." && pwd -P)"
cd -- "$proje"
python="$proje/.venv/bin/python"
etiket_oneki="${IGBOT_ETIKET:-com.example.igbot}"
cevapci="$etiket_oneki-cevapci"
dinleyici="$etiket_oneki-dinleyici"
alan="gui/$(id -u)"
ajanlar="$HOME/Library/LaunchAgents"

ajan_durdur() {
    local hedef="$alan/$1"
    if /bin/launchctl print "$hedef" >/dev/null 2>&1; then
        /bin/launchctl bootout "$hedef"
    fi
}

bayrak() {
    "$python" - "$1" <<'PY'
import sys
from igbot.depolama import Yollar, atomik, dizin

y = Yollar.ev()
if sys.argv[1] == 'yaz':
    dizin(y.durum)
    atomik(y.cevapci_kapali, 'Elle kapatıldı.\n')
elif sys.argv[1] == 'sil':
    y.cevapci_kapali.unlink(missing_ok=True)
else:
    y.dinleyici_nabiz.unlink(missing_ok=True)
PY
}

if [[ $# != 1 ]]; then
    printf 'Kullanım: bash araclar/cevapci.sh {ac|kapat|durum}\n' >&2
    exit 2
fi
case "$1" in
    ac)
        bayrak yaz
        ajan_durdur "$dinleyici"
        ajan_durdur "$cevapci"
        bayrak nabiz
        "$python" - "$ajanlar" "$cevapci" "$dinleyici" <<'PY'
import plistlib
import sys
from pathlib import Path
from igbot import ayiklayici, cevapci, instagram
from igbot.depolama import Yollar, atomik, json_oku, json_yaz, kilit

y = Yollar.ev()
with kilit(y):
    config = json_oku(y.config)
    ayar = cevapci.ayar(config)
    config['cevapci'] = ayar
    instagram.cevap_hedefi(config)
    ayiklayici.secenekler({'ayiklayici': ayar})
    aralik = ayar['aralik_sn']
    if type(aralik) is not int or aralik <= 0:
        raise SystemExit('cevapci.aralik_sn pozitif bir tam sayı olmalı.')
    proje = Path.cwd()
    ajanlar = Path(sys.argv[1])
    ajanlar.mkdir(mode=0o700, parents=True, exist_ok=True)
    for etiket, komut, log, sablon in ((sys.argv[2], 'cevapla', 'launchd', 'igbot-cevapci'),
                                        (sys.argv[3], 'dinle', 'dinleyici', 'igbot-dinleyici')):
        p = plistlib.loads((proje / 'araclar' / 'launchd' / f'{sablon}.plist').read_bytes())
        p.update(Label=etiket, WorkingDirectory=str(proje),
                 ProgramArguments=[str(proje / '.venv/bin/python'), str(proje / 'igbot.py'), komut],
                 StandardOutPath=str(y.durum / f'{log}-stdout.log'),
                 StandardErrorPath=str(y.durum / f'{log}-stderr.log'))
        if komut == 'cevapla':
            p['StartInterval'] = aralik
        atomik(ajanlar / f'{etiket}.plist', plistlib.dumps(p).decode())
    ayar['etkin'] = True
    json_yaz(y.config, config)
PY
        /bin/launchctl bootstrap "$alan" "$ajanlar/$cevapci.plist"
        bayrak sil
        if ! /bin/launchctl bootstrap "$alan" "$ajanlar/$dinleyici.plist"; then
            printf 'Dinleyici yüklenemedi; periyodik cevapçı açık kaldı.\n' >&2
            exit 1
        fi
        printf 'Cevapçı ve dinleyici açıldı. İmleç yoksa ilk tur yalnız başlangıç imlecini kurar.\n'
        ;;
    kapat)
        bayrak yaz
        ajan_durdur "$dinleyici"
        ajan_durdur "$cevapci"
        bayrak nabiz
        rm -f -- "$ajanlar/$cevapci.plist" "$ajanlar/$dinleyici.plist"
        printf 'Cevapçı ve dinleyici kapatıldı.\n'
        ;;
    durum)
        for etiket in "$cevapci" "$dinleyici"; do
            if /bin/launchctl print "$alan/$etiket" >/dev/null 2>&1; then
                printf '%s yüklü.\n' "$etiket"
            else
                printf '%s yüklü değil.\n' "$etiket"
            fi
        done
        "$python" - <<'PY'
import json
from datetime import UTC, datetime
from igbot.cevapci import durum
from igbot.depolama import Yollar, json_oku

y = Yollar.ev()
print(json.dumps(durum(json_oku(y.config), y, datetime.now(UTC)), ensure_ascii=False))
PY
        ;;
    *)
        printf 'Kullanım: bash araclar/cevapci.sh {ac|kapat|durum}\n' >&2
        exit 2
        ;;
esac
