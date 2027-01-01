#!/usr/bin/env python3
"""FreeMcHosting daily streak claimer (SeleniumBase edition).

Env:
  FMCH_EMAIL, FMCH_PASSWORD   (required)
  PROXY_SERVER                optional, e.g. socks5://127.0.0.1:1080
  TG_BOT_TOKEN, TG_CHAT_ID    optional Telegram notify
Exit: 0 ok / 1 login failed / 2 claim failed / 3 pass expired (needs human check)
"""
import os
import re
import sys
import urllib.parse
import urllib.request

from seleniumbase import SB

BASE = "https://dash.freemchosting.com"
EMAIL = os.environ.get("FMCH_EMAIL", "")
PASSWORD = os.environ.get("FMCH_PASSWORD", "")
PROXY = os.environ.get("PROXY_SERVER", "").strip()
TG_TOKEN = os.environ.get("TG_BOT_TOKEN", "").strip()
TG_CHAT = os.environ.get("TG_CHAT_ID", "").strip()
SHOT = "/tmp/fmch_shot.png"


def tg(text, photo=None):
    if not TG_TOKEN or not TG_CHAT:
        return
    try:
        if photo and os.path.exists(photo):
            boundary = "----fmch"
            body = b""
            for k, v in (("chat_id", TG_CHAT), ("caption", text[:900])):
                body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{k}\"\r\n\r\n{v}\r\n").encode()
            with open(photo, "rb") as f:
                body += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"photo\"; filename=\"s.png\"\r\n"
                         f"Content-Type: image/png\r\n\r\n").encode() + f.read() + b"\r\n"
            body += f"--{boundary}--\r\n".encode()
            url = f"https://api.telegram.org/bot{TG_TOKEN}/sendPhoto"
            req = urllib.request.Request(url, data=body, headers={
                "Content-Type": f"multipart/form-data; boundary={boundary}"})
        else:
            data = urllib.parse.urlencode({"chat_id": TG_CHAT, "text": text[:3900]}).encode()
            url = f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage"
            req = urllib.request.Request(url, data=data)
        urllib.request.urlopen(req, timeout=30).read()
    except Exception as e:
        print("tg notify failed:", e)


def save_shot(sb, path=SHOT):
    sb.save_screenshot(os.path.basename(path), folder=os.path.dirname(path) or ".")


def solve_turnstile(sb, sel=".cf-turnstile,[data-sitekey]"):
    for rnd in range(1, 5):
        info = sb.execute_script(
            """const e = document.querySelector(arguments[0]);
               if (!e) return null;
               e.scrollIntoView({block: 'center', behavior: 'instant'});
               const b = e.getBoundingClientRect();
               return {x: b.x, y: b.y, w: b.width, h: b.height};""",
            sel,
        )
        if not info or info["w"] < 5:
            sb.sleep(2)
            continue

        # 使用 SeleniumBase UC 模式的内置 GUI 点击 Turnstile
        sb.uc_gui_click_captcha()

        for _ in range(6):
            tok = sb.execute_script(
                """const e = document.querySelector('input[name="cf-turnstile-response"]');
                   return e ? (e.value || '') : '';"""
            )
            if tok:
                return tok
            sb.sleep(1.5)

        sb.execute_script("try { window.turnstile.reset(); } catch (e) {}")
        sb.sleep(3)
    return ""


def main():
    if not EMAIL or not PASSWORD:
        print("missing FMCH_EMAIL / FMCH_PASSWORD")
        return 1

    kw = dict(
        uc=True,
        headless=False,
        chromium_arg="--no-sandbox,--disable-dev-shm-usage,--disable-quic",
    )
    chrome = os.environ.get("FMCH_CHROME", "").strip()
    if chrome and os.path.exists(chrome):
        kw["binary_location"] = chrome
    if PROXY:
        kw["proxy"] = PROXY

    with SB(**kw) as sb:
        sb.set_window_size(1400, 1000)

        # UC 模式专用打开方法，在加载初期断开重连以规避检测
        sb.uc_open_with_reconnect(BASE + "/login", reconnect_time=6)
        sb.type('input[name="username"]', EMAIL)
        sb.type('input[name="password"]', PASSWORD)
        sb.sleep(6)

        tok = solve_turnstile(sb)
        if not tok:
            save_shot(sb)
            print("login turnstile: no token")
            tg("❌ FreeMcHosting: 登录被 Turnstile 卡住", SHOT)
            return 1

        sb.uc_click('form button[type="submit"]')
        sb.sleep(8)
        try:
            sb.wait_for_ready_state_complete(timeout=20)
        except Exception:
            pass

        current_url = sb.get_current_url()
        print("after login:", current_url)
        if "/login" in current_url:
            save_shot(sb)
            print("login failed")
            tg("❌ FreeMcHosting: 登录失败（账号/密码或盾）", SHOT)
            return 1
        if "verify-email" in current_url:
            print("email not verified")
            tg("⚠️ FreeMcHosting: 邮箱未验证")
            return 1

        # streak page
        sb.open(BASE + "/rewards/streaks")
        sb.wait_for_ready_state_complete(timeout=60)
        sb.sleep(5)

        text = sb.get_text("body")
        if "Human verification required" in text or "challenge" in sb.get_current_url():
            print("30-day human pass expired")
            tg("⚠️ FreeMcHosting: 30 天人机校验到期，需要重解（Rewards 被锁）")
            return 3

        # claim via in-page POST (Selenium 需要用 execute_async_script 等待 fetch Promise)
        res = sb.execute_async_script(
            """const done = arguments[arguments.length - 1];
               (async () => {
                   try {
                       const csrf = document.querySelector('input[name="_csrf"]');
                       if (!csrf) return done({error: 'no csrf'});
                       const body = new URLSearchParams({'_csrf': csrf.value}).toString();
                       const r = await fetch('/rewards/streaks/claim', {
                           method: 'POST',
                           credentials: 'same-origin',
                           headers: {'Content-Type': 'application/x-www-form-urlencoded'},
                           body
                       });
                       done({status: r.status, url: r.url});
                   } catch (e) {
                       done({error: String(e)});
                   }
               })();""",
            timeout=30,
        )
        print("claim result:", res)
        sb.sleep(5)

        # read balance + streak state
        sb.open(BASE + "/dashboard")
        sb.wait_for_ready_state_complete(timeout=60)
        sb.sleep(4)
        txt = sb.get_text("body")
        m = re.search(r"Free credits\s*\n*\s*([\d.]+)", txt)
        bal = m.group(1) if m else "?"

        sb.open(BASE + "/rewards/streaks")
        sb.wait_for_ready_state_complete(timeout=60)
        sb.sleep(4)
        st = sb.get_text("body")
        mm = re.search(r"Current streak:?\s*Day\s*(\d+)", st) or re.search(r"Day\s*(\d+)", st)
        day = mm.group(1) if mm else "?"
        claimed = "Claimed" in st

        msg = f"✅ FreeMcHosting 签到: 余额 {bal} credits · streak Day {day} · 今日{'已领' if claimed else '未领'}"
        print(msg)
        save_shot(sb)
        tg(msg, SHOT)

    return 0


if __name__ == "__main__":
    sys.exit(main())
