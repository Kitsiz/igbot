"""Bot profiliyle görünür bir Chromium açar; Instagram girişini SEN elle yaparsın (2FA/onay dahil).
sessionid görünce oturumu doğrular ve igbot'un beklediği dosyalara yazar. Şifre bu süreçten hiç geçmez."""
import sys, time, os
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from playwright.sync_api import sync_playwright
from igbot import tarayici as t
from igbot.depolama import Yollar, dizin, json_yaz, oturum_oku
from igbot.instagram import istemci_olustur
from igbot.mesajlar import TZ_ADI

y = Yollar.ev()
dizin(y.gizli); dizin(y.tarayici)
SON = time.time() + 25 * 60
with sync_playwright() as pw:
    ctx = pw.chromium.launch_persistent_context(
        str(y.tarayici), channel="chromium", headless=False, user_agent=t.UA, locale="en-US",
        timezone_id="Europe/Athens", viewport={"width": 900, "height": 800},
        args=[])
    p = ctx.pages[0] if ctx.pages else ctx.new_page()
    p.goto(t.GIRIS, wait_until="domcontentloaded", timeout=20000)
    print("HAZIR", flush=True)
    while time.time() < SON:
        c = [x for x in ctx.cookies(t.IG + "/") if x["domain"].lstrip(".") in {"instagram.com", "www.instagram.com"}]
        d = {x["name"]: x["value"] for x in c}
        if d.get("sessionid") and d.get("ds_user_id", "").isdigit():
            time.sleep(4)  # "bilgileri kaydet" vb. pencerelere zaman tanı
            c = [x for x in ctx.cookies(t.IG + "/") if x["domain"].lstrip(".") in {"instagram.com", "www.instagram.com"}]
            d = {x["name"]: x["value"] for x in c}
            try:
                eski = oturum_oku(y)
            except Exception:
                eski = {}
            ayar = {k: eski[k] for k in ("uuids", "device_settings", "user_agent", "locale", "country",
                                          "country_code", "timezone_offset", "timezone_name", "usdid") if k in eski}
            ayar.update(cookies=d, authorization_data={"ds_user_id": d["ds_user_id"], "sessionid": d["sessionid"],
                        "should_use_header_over_cookies": True}, request_timeout=0, session_retry_total=0, tls_verify=True)
            ist = istemci_olustur(); ist.set_settings(ayar)
            try:
                h = ist.account_info()
                ok = h and str(h.pk) == d["ds_user_id"]
            except Exception as e:
                print("DOGRULAMA_HATASI", type(e).__name__, flush=True); ok = False
            if ok:
                json_yaz(y.web_cerezleri, c)
                json_yaz(y.oturum, ist.get_settings())
                print("BASARILI hesap=@" + h.username, flush=True)
                break
            time.sleep(10)
        time.sleep(3)
    else:
        print("SURE DOLDU", flush=True)
    ctx.close()
