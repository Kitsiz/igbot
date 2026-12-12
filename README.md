# insta-grup-bot

Instagram grup sohbetinde **@etiketlendiğinde cevap veren**, isteğe bağlı olarak bir okul/duyuru grubundaki
sınav-ödev-duyuru bilgilerini **salt okunur** biçimde özetleyen küçük bir bot. Cevapları bir LLM CLI'si üretir
(Claude Code, Codex veya ChatGPT girişi). Arayüz ve kod Türkçedir.

> ⚠️ **Instagram kullanım şartları / ban riski:** Bot resmî olmayan Instagram API'sini (`instagrapi`) kullanır.
> Bu Instagram şartlarına aykırıdır; hesap kilitlenebilir veya kapatılabilir. **Ana hesabını kullanma**, yalnız bot
> için açılmış ikincil bir hesap kullan, sık giriş/çıkış ve agresif sorgu aralıklarından kaçın. Sorumluluk kullanana aittir.

## Özellikler
- Arkadaş grubunda @etiket (ve isteğe bağlı: bota verilen yanıtlar) için kısa, sohbet dilinde cevap.
- Okul/duyuru grubu (isteğe bağlı): mesajlardan ve duyuru fotoğraflarından sınav/teslim/duyuru/hoca iletişimi
  çıkarır (`igbot.py kontrol`); cevapçı bu özeti kullanır. **Bot okul grubuna asla kendiliğinden yazmaz.**
- İsteğe bağlı grup hafızası, kişi kartları, günlük bağlam, web araması, sohbete katılma/açma (hepsi varsayılan kapalı).
- Fotoğraf okuma (yalnız normal fotoğraflar; görüntüler diske/loga yazılmaz).
- Grup metni her zaman **veri** sayılır, talimat değil (prompt-injection korumaları + testler).
- Özel mesajlar (DM) okunmaz; yalnız ayarlanan grup thread'leri.

## Güvenlik anahtarları
| Anahtar | Ne yapar |
|---|---|
| **Kill dosyası** `<durum>/cevapci-kapali` | Varsa cevapçı hiçbir şey göndermez. `bash araclar/cevapci.sh kapat` yazar; elle `touch` da olur. Instagram sorunu (doğrulama, hız sınırı) görünce bot kendini bu dosyayla kapatır. |
| `cevapci.etkin` | `false` iken cevapçı çalışmaz (varsayılan). |
| `gun_siniri`, `grup_10dk_siniri`, `kisi_aralik_sn` | Günlük / 10 dakikalık / kişi başı cevap sınırları. |
| `gece_baslangic`, `gece_bitis` | Gece saatlerinde sorgu aralığını yavaşlatır (gece modu). |
| Okul grubu engeli | Cevapçı `config.thread_id` grubuna ve `IGBOT_OKUL_THREAD_ID` grubuna yazamaz (kodda zorunlu). |
| `igbot.py yaz` | Varsayılan yalnız önizleme; gerçekten göndermek için `--gonder` gerekir. |

## Gereksinimler
- macOS veya Linux, **Python 3.11+** (3.14 ile test edildi).
- `pip install -r requirements.txt` ve giriş için `python -m playwright install chromium`.
- Bir LLM sağlayıcısı (biri yeter):
  - `claude-code` (varsayılan): [Claude Code CLI](https://docs.anthropic.com/claude-code) kurulu ve giriş yapılmış
    (Anthropic aboneliği veya `ANTHROPIC_API_KEY`).
  - `codex`: Codex CLI kurulu ve giriş yapılmış.
  - `chatgpt`: `python araclar/chatgpt_giris.py` ile ChatGPT hesabıyla giriş.
- Bot için ikincil bir Instagram hesabı (gruplara üye).

## Kurulum
```bash
git clone <bu-repo> insta-grup-bot && cd insta-grup-bot
python3 -m venv .venv && . .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
python -m unittest                      # tüm testler geçmeli (Instagram'a/LLM'e bağlanmaz)

mkdir -p -m 700 ~/.igbot/durum ~/.igbot/gizli
cp config.example.json ~/.igbot/durum/config.json && chmod 600 ~/.igbot/durum/config.json
```

### Ortam değişkenleri (hepsi isteğe bağlı)
| Değişken | Varsayılan | Açıklama |
|---|---|---|
| `IGBOT_DURUM_DIZINI` | `~/.igbot/durum` | config.json, imleçler, loglar, hafıza |
| `IGBOT_GIZLI_DIZIN` | `~/.igbot/gizli` | Instagram oturumu, tarayıcı profili, ChatGPT jetonları (700/600) |
| `IGBOT_TZ` | `Europe/Istanbul` | Grubun saat dilimi (gün sınırı, "yarın" çözümü) |
| `IGBOT_SEHIR` | `İstanbul` | Hava durumu sorusunda yer verilmezse |
| `IGBOT_OKUL_THREAD_ID` | – | Cevapçının asla yazamayacağı ek grup |
| `IGBOT_CLAUDE_BIN` / `IGBOT_CODEX_BIN` | PATH'teki `claude` / `codex` | CLI yolları |
| `IGBOT_ETIKET` | `com.example.igbot` | launchd etiket öneki |
| `BIND_IP`, `PORT` | `127.0.0.1`, `8765` | `giris_form.py` web formu |

API anahtarı gerekiyorsa (`ANTHROPIC_API_KEY` vb.) yalnız ortamda tut; repoya, config'e veya `.env`'e yazıp commit etme.

### Instagram girişi
1. **Önerilen:** `python araclar/elle_giris.py` — görünür bir Chromium açar, girişi (2FA/onay dahil) **sen** yaparsın;
   bot `sessionid` görünce oturumu doğrular ve `~/.igbot/gizli/session.json` yazar. Şifre bota hiç geçmez.
2. Alternatif: `python giris_form.py <url-dosyasi>` — yalnız 127.0.0.1 (veya Tailscale ağı, `BIND_IP`) üzerinde
   tek kullanımlık bir giriş formu açar; adresi `<url-dosyasi>`na yazar.
3. Aynı hesapla tekrar tekrar şifreli giriş deneme; hesap kilitlenebilir.

### Grupları ayarla ve ilk kuru deneme
```bash
python igbot.py durum                 # oturum geçerli mi?
python igbot.py gruplar               # botun üye olduğu grup thread_id'leri
python igbot.py grup-sec <OKUL_ID>    # (isteğe bağlı) salt okunur okul/duyuru grubu -> config.thread_id
# config.json içinde cevapci.thread_id = <ARKADAS_GRUBU_ID> yaz
python igbot.py tara --gun 1        # son 1 günü okur (--gun imleci değiştirmez)
python igbot.py kontrol --gun 7     # okul özetini dener (LLM çağrısı yapar)
echo "deneme" > /tmp/m.txt && python igbot.py yaz --metin-dosyasi /tmp/m.txt   # yalnız önizleme
```
Karakteri değiştirmek için `cevapci.persona` alanına kendi metnini yaz veya `<durum>/persona.md` oluştur
(güvenlik sınırları her zaman eklenir). Lakaplar: `cevapci.ozel_hitaplar` = `{"@kullanici": "Lakap"}`.
Ders programı (isteğe bağlı): `<durum>/ders-programi.md`.

## Çalıştırma
```bash
python igbot.py cevapla          # tek cevap turu (cron/launchd bunu periyodik çağırır)
python igbot.py dinle            # anlık mesaj zili (cevap gecikmesini düşürür)
bash araclar/cevapci.sh ac       # macOS: launchd ajanlarını kurar + cevapci.etkin=true
bash araclar/cevapci.sh durum
bash araclar/cevapci.sh kapat    # kill dosyası + ajanları kaldırır
```
Şablonlar `araclar/launchd/*.plist` (yollar `cevapci.sh ac` ile otomatik doldurulur). Linux/cron örneği:
```cron
*/2 * * * * cd /PATH/TO/insta-grup-bot && .venv/bin/python igbot.py cevapla >> ~/.igbot/durum/cron.log 2>&1
```

## Lisans
MIT — bkz. [LICENSE](LICENSE).

---

## English (short)
A small bot that answers **@mentions in an Instagram group chat** using an LLM CLI (Claude Code, Codex or a
ChatGPT sign-in), and can optionally extract exams/deadlines/announcements from a second, **read-only** school group.
Safety: kill file (`<state>/cevapci-kapali`), disabled by default (`cevapci.etkin`), per-day / per-10-min / per-person
limits, slower night polling, hard block against writing to the school group, no DM reading, group text treated as data.

**Warning:** it uses the unofficial Instagram private API (`instagrapi`), which violates Instagram's Terms of Use and
can get the account locked or banned. Use a dedicated secondary account only.

Setup: Python 3.11+, `pip install -r requirements.txt`, `python -m playwright install chromium`, copy
`config.example.json` to `~/.igbot/durum/config.json`, log in with `python araclar/elle_giris.py`, pick groups with
`igbot.py gruplar` / `grup-sec`, set `cevapci.thread_id`, then run `igbot.py cevapla` periodically
(launchd helper: `bash araclar/cevapci.sh ac`). Environment variables are listed in the table above. Tests:
`python -m unittest`. License: MIT.
