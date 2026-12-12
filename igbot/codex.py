"""Ek 12: Codex CLI adaptörü (ör. `gpt-6.2-sol`) — araçsız, oturum dosyasız.

Güvenlik (GÜVENLİK KAPISI, Ek 12):
- Her çağrı kendi geçici CODEX_HOME'unda (700) çalışır; içinde yalnız ~/.codex/auth.json'a (ve kilit dosyalarına)
  sembolik bağ + bu modülün yazdığı katalog/talimat/şema dosyaları bulunur. Kullanıcının config.toml'u, AGENTS.md'si,
  eklentileri, MCP sunucuları, becerileri ve kuralları yüklenmez. Dizin iş bitince silinir.
- Araçlar kod tarafında kapatılır: `--disable` (kabuk, unified exec, code mode, view_image, eklentiler, uygulamalar,
  tarayıcı, bilgisayar kullanımı, hedefler, alt ajanlar...) + yerel model kataloğu (code-mode/apply_patch/deneysel
  araç yok, `shell_type: disabled`) + `agents.enabled=false` + istek-kullanıcı-girdisi kapalı. Sahte sağlayıcıyla
  modele giden istekte araç listesinin BOŞ olduğu doğrulandı. Bilinmeyen bir özellik adı codex'i hata ile durdurur
  (kapalı kalma yönünde başarısız olur).
- web=True: yalnız Responses API barındırılan `web_search` aracı, `web_search="cached"` (external_web_access=false:
  canlı sayfa açma/fetch yok). web=False: `web_search="disabled"`, hiç araç yok.
- `--json` olay akışı denetlenir: ajan mesajı/akıl yürütme (ve web=True iken web araması) dışında HERHANGİ bir öğe
  (komut, dosya değişikliği, MCP, araç çağrısı...) görülürse yanıt atılır (`arac_olayi`).
- Hata türleri içeriksizdir: `zaman_asimi` (TimeoutExpired), `cikis_kodu`, `zarf`, `hata_sonucu`, `arac_olayi`,
  `sonuc_yok`, `json`, `giris_yok`.
"""
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path

from .depolama import Hata, dizin

CODEX = Path(os.environ.get('IGBOT_CODEX_BIN') or shutil.which('codex') or Path.home() / '.local' / 'bin' / 'codex')
CODEX_KAYNAK = Path.home() / '.codex'  # yalnız auth.json'a başvuru (sembolik bağ); hiçbir şey kopyalanmaz
AUTH_DOSYALARI = ('auth.json', 'auth.json.lock', 'auth.lock')
ESKI_EV_SN = 600

KAPALI_OZELLIKLER = (
    'code_mode_host', 'code_mode_host_grpc', 'shell_tool', 'unified_exec', 'unified_exec_tty', 'shell_snapshot',
    'view_image', 'goals', 'sleep_tool', 'multi_agent', 'multi_agent_v2', 'apps', 'plugins', 'remote_plugin',
    'browser_use', 'browser_use_external', 'in_app_browser', 'computer_use', 'image_generation', 'hooks',
    'tool_suggest', 'skill_search', 'skill_mcp_dependency_install', 'memories', 'daemon_auto_start',
)

TALIMAT = ('Yalnız metin üreten bir yanıtlayıcısın. Hiç aracın yok: dosya okuyamaz, komut çalıştıramaz, eklenti, MCP '
           'veya alt ajan kullanamazsın. Kullanıcı iletisindeki kurallara uy ve yalnız istenen JSON nesnesini döndür. '
           'Web araması yaparsan metne bağlantı, kaynak listesi, atıf veya Markdown ekleme.')

# Barındırılan web aramasının cevaba eklediği Markdown atıfları: "([site](https://...))" ve "[metin](https://...)".
ATIF_PARANTEZ = re.compile(r'\s*\(\[[^\]\n]{0,200}\]\(https?://[^\s)]{1,2000}\)\)')
ATIF_BAG = re.compile(r'\[([^\]\n]{1,200})\]\(https?://[^\s)]{1,2000}\)')


def atif_temizle(veri):
    if isinstance(veri, str):
        return ATIF_BAG.sub(r'\1', ATIF_PARANTEZ.sub('', veri))
    if isinstance(veri, list):
        return [atif_temizle(v) for v in veri]
    if isinstance(veri, dict):
        return {k: atif_temizle(v) for k, v in veri.items()}
    return veri

# `error` öğesi bilgilendirmedir (ör. WebSocket'ten HTTPS'e geri dönüş), araç değildir.
IZINLI_OGELER = frozenset({'agent_message', 'reasoning', 'error'})
# web_search öğesinin izinli eylemleri ('other' = başlangıç olayındaki boş eylem). open_page/find_in_page yok.
WEB_EYLEMLERI = frozenset({'search', 'other', None})


def _katalog(model):
    """Yerel model kataloğu: code-mode, apply_patch, deneysel araçlar ve kabuk YOK."""
    return {'models': [{
        'slug': model, 'display_name': model, 'description': '',
        'default_reasoning_level': 'low',
        'supported_reasoning_levels': [{'effort': 'low', 'description': 'low'}],
        'shell_type': 'disabled', 'visibility': 'list', 'supported_in_api': True, 'priority': 1,
        'input_modalities': ['text', 'image'], 'context_window': 400000,
        'truncation_policy': {'mode': 'tokens', 'limit': 10000},
        'experimental_supported_tools': [], 'supports_parallel_tool_calls': False,
        'support_verbosity': True, 'default_verbosity': 'low',
        'supports_reasoning_summary_parameter': False, 'default_reasoning_summary': 'none',
        'base_instructions': TALIMAT,
    }]}


def _toml(s):
    return json.dumps(str(s), ensure_ascii=False)  # TOML temel dize ile uyumlu kaçış


def ayarlar(web, katalog, talimat):
    """`-c` geçersiz kılmaları (sıra önemli değil). web yalnız `True` ise önbellekli arama açılır."""
    kv = [
        f'model_catalog_json={_toml(katalog)}', f'model_instructions_file={_toml(talimat)}',
        'agents.enabled=false', 'tools.experimental_request_user_input={enabled=false}',
        'skills.include_instructions=false', 'skills.bundled.enabled=false',
        'include_environment_context=false', 'include_permissions_instructions=false',
        'include_apps_instructions=false', 'include_collaboration_mode_instructions=false',
        'project_doc_max_bytes=0', 'mcp_servers={}', 'history.persistence="none"',
        'analytics.enabled=false', 'feedback.enabled=false', 'check_for_update_on_startup=false',
        'approval_policy="never"', 'model_reasoning_effort="low"',
        'shell_environment_policy.inherit="none"',
        'web_search="cached"' if web is True else 'web_search="disabled"',
    ]
    return [x for a in kv for x in ('-c', a)]


def komut(model, ev, cwd, *, web=False, sema_yolu=None, resim_yollari=()):
    cmd = [str(CODEX), 'exec', '--ephemeral', '--skip-git-repo-check', '--ignore-user-config', '--ignore-rules',
           '--json', '-s', 'read-only', '-C', str(cwd), '-m', model, '-o', str(ev / 'son.txt')]
    for ozellik in KAPALI_OZELLIKLER:
        cmd.extend(['--disable', ozellik])
    cmd.extend(ayarlar(web, ev / 'katalog.json', ev / 'talimat.md'))
    if sema_yolu is not None:
        cmd.extend(['--output-schema', str(sema_yolu)])
    for yol in resim_yollari:  # en sonda: `-i` değer alır; istem stdin'den (konumsal argüman yok)
        cmd.extend(['-i', str(yol)])
    return cmd


# --- Katı (strict) JSON şeması: OpenAI yapılandırılmış çıktı tüm alanları zorunlu ister, harita kabul etmez. ---

def _bos_olabilir(s):
    s = dict(s)
    t = s.get('type')
    if isinstance(t, str):
        s['type'] = [t, 'null']
    elif isinstance(t, list):
        s['type'] = t if 'null' in t else [*t, 'null']
    else:
        return {'anyOf': [s, {'type': 'null'}]}
    if isinstance(s.get('enum'), list) and None not in s['enum']:
        s['enum'] = [*s['enum'], None]
    return s


def _harita_mi(s):
    return isinstance(s, dict) and 'properties' not in s and isinstance(s.get('additionalProperties'), dict)


def kati_sema(s):
    if not isinstance(s, dict):
        return s
    if _harita_mi(s):
        return {'type': 'array', 'items': {
            'type': 'object', 'properties': {'anahtar': {'type': 'string'},
                                             'deger': kati_sema(s['additionalProperties'])},
            'required': ['anahtar', 'deger'], 'additionalProperties': False}}
    s = dict(s)
    if isinstance(s.get('properties'), dict):
        zorunlu = set(s.get('required') or [])
        s['properties'] = {k: (kati_sema(v) if k in zorunlu else _bos_olabilir(kati_sema(v)))
                           for k, v in s['properties'].items()}
        s['required'] = list(s['properties'])
        s['additionalProperties'] = False
    if isinstance(s.get('items'), dict):
        s['items'] = kati_sema(s['items'])
    return s


def geri_cevir(veri, s):
    """Katı şemaya göre gelen yanıtı özgün şekle döndür (boş isteğe bağlı alan düşer, liste -> harita)."""
    if not isinstance(s, dict):
        return veri
    if _harita_mi(s):
        if not isinstance(veri, list):
            raise ValueError
        sonuc = {}
        for oge in veri:
            if not isinstance(oge, dict) or set(oge) != {'anahtar', 'deger'} or not isinstance(oge['anahtar'], str):
                raise ValueError
            sonuc[oge['anahtar']] = geri_cevir(oge['deger'], s['additionalProperties'])
        return sonuc
    if isinstance(s.get('properties'), dict) and isinstance(veri, dict):
        zorunlu = set(s.get('required') or [])
        sonuc = {}
        for k, v in veri.items():
            if k not in s['properties']:
                sonuc[k] = v  # şema dışı alan: üst katmandaki biçim denetimi reddeder
            elif v is None and k not in zorunlu:
                continue
            else:
                sonuc[k] = geri_cevir(v, s['properties'][k])
        return sonuc
    if isinstance(s.get('items'), dict) and isinstance(veri, list):
        return [geri_cevir(v, s['items']) for v in veri]
    return veri


def _olay_nesnesi(ciftler):
    """Codex olay satırları web_search öğesinde `id` anahtarını iki kez yazıyor; bu tolere edilir.
    `type` (ve `item`) anahtarının tekrarı ise reddedilir (öğe türü gizlenemesin)."""
    nesne = {}
    for k, v in ciftler:
        if k in nesne and k in ('type', 'item'):
            raise ValueError
        nesne[k] = v
    return nesne


def _olay_json(satir):
    def gecersiz(_):
        raise ValueError

    return json.loads(satir, object_pairs_hook=_olay_nesnesi, parse_constant=gecersiz)


def olaylari_denetle(stdout, web):
    """--json olay akışı: izinli olmayan her öğe türü reddedilir. Dönen: (öğe türleri, kullanım)."""
    from .ayiklayici import ModelHatasi
    izinli = IZINLI_OGELER | ({'web_search'} if web is True else frozenset())
    turler, kullanim, bitti = [], None, False
    for satir in (stdout or '').split('\n'):
        if not satir.strip():
            continue
        try:
            olay = _olay_json(satir)
        except (ValueError, RecursionError):
            raise ModelHatasi('zarf') from None
        if not isinstance(olay, dict):
            raise ModelHatasi('zarf')
        tip = olay.get('type')
        if tip == 'turn.failed':
            raise ModelHatasi('hata_sonucu')
        # Üst düzey `error` olayları yeniden bağlanma bildirimleridir; sonuç yine `turn.completed` ile belirlenir.
        if isinstance(tip, str) and tip.startswith('item.'):
            oge = olay.get('item')
            oge_turu = oge.get('type') if isinstance(oge, dict) else None
            if oge_turu not in izinli:
                raise ModelHatasi('arac_olayi')
            if oge_turu == 'web_search':
                eylem = oge.get('action')
                eylem_turu = eylem.get('type') if isinstance(eylem, dict) else None
                if eylem_turu not in WEB_EYLEMLERI:  # yalnız arama: sayfa açma/sayfada bulma yanıtı düşürür
                    raise ModelHatasi('arac_olayi')
            turler.append(oge_turu)
        if tip == 'turn.completed':
            bitti = True
            kullanim = olay.get('usage') if isinstance(olay.get('usage'), dict) else None
    if not bitti:
        raise ModelHatasi('hata_sonucu')
    return turler, kullanim


def _eskileri_sil(kok, simdi):
    for p in kok.glob('cx-ev-*'):
        try:
            if p.is_dir() and not p.is_symlink() and simdi - p.stat().st_mtime > ESKI_EV_SN:
                shutil.rmtree(p, ignore_errors=True)
        except OSError:
            pass


def _yaz(yol, veri, kip=0o600):
    fd = os.open(yol, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0), kip)
    with os.fdopen(fd, 'wb') as f:
        f.write(veri if isinstance(veri, bytes) else veri.encode('utf-8'))


def ev_hazirla(ev, model, sema):
    for ad in AUTH_DOSYALARI:
        hedef = CODEX_KAYNAK / ad
        if ad == 'auth.json' and not hedef.is_file():
            from .ayiklayici import ModelHatasi
            raise ModelHatasi('giris_yok')
        if hedef.exists():
            os.symlink(hedef, ev / ad)
    _yaz(ev / 'katalog.json', json.dumps(_katalog(model), ensure_ascii=False))
    _yaz(ev / 'talimat.md', TALIMAT + '\n')
    sema_yolu = None
    if sema is not None:
        sema_yolu = ev / 'sema.json'
        _yaz(sema_yolu, json.dumps(kati_sema(sema), ensure_ascii=False))
    return sema_yolu


def ortam(ev):
    env = {k: v for k, v in os.environ.items() if not k.startswith(('OPENAI_', 'CODEX_', 'ANTHROPIC_'))}
    env['CODEX_HOME'] = str(ev)
    env.setdefault('PATH', '/opt/homebrew/bin:/usr/bin:/bin')
    return env


def codex(prompt, model, yollar, runner, *, resimler=(), web=False, sema=None, zaman_asimi=180, kullanim=None,
          sistem=None):
    from .ayiklayici import MODEL, ModelHatasi, _json, sistemi_basa_ekle
    prompt = sistemi_basa_ekle(prompt, sistem)  # Ek 20: ayrı sistem kanalı yok; sabit kısım başa eklenir
    if not isinstance(model, str) or not MODEL.fullmatch(model):
        raise ModelHatasi('model_kullanim')
    dizin(yollar.durum)
    cwd = yollar.durum / 'cx-bos'
    dizin(cwd)
    if any(cwd.iterdir()):
        raise Hata(6, 'Codex çalışma dizini boş değil.')
    _eskileri_sil(yollar.durum, time.time())
    ev = Path(tempfile.mkdtemp(prefix='cx-ev-', dir=yollar.durum))  # 700
    try:
        sema_yolu = ev_hazirla(ev, model, sema)
        resim_yollari = []
        if resimler:
            girdi = ev / 'girdi'
            girdi.mkdir(mode=0o700)
            for i, resim in enumerate(resimler, 1):
                yol = girdi / f'{i}.jpg'
                _yaz(yol, resim.jpeg)
                resim_yollari.append(yol)
            prompt = prompt + '\n' + '\n'.join(f'[ekli resim {i}: resim mesaj_id={r.mesaj_id}]'
                                               for i, r in enumerate(resimler, 1))
        cmd = komut(model, ev, cwd, web=web, sema_yolu=sema_yolu, resim_yollari=resim_yollari)
        proc = runner(cmd, input=prompt, text=True, encoding='utf-8', capture_output=True, cwd=cwd,
                      timeout=zaman_asimi, env=ortam(ev))
        if proc.returncode:
            raise ModelHatasi('cikis_kodu')
        _, kul = olaylari_denetle(proc.stdout, web)
        if kullanim is not None and kul:
            kullanim.update({k: v for k, v in kul.items() if isinstance(v, int)})
        son = ev / 'son.txt'
        if son.is_symlink() or not son.is_file():
            raise ModelHatasi('sonuc_yok')
        metin = son.read_text(encoding='utf-8')
        if sema is None:
            return metin, model
        try:
            veri = geri_cevir(_json(metin), sema)
        except (ValueError, RecursionError):
            raise ModelHatasi('json') from None
        if web is True:
            veri = atif_temizle(veri)
        return json.dumps(veri, ensure_ascii=False), model
    finally:
        shutil.rmtree(ev, ignore_errors=True)
