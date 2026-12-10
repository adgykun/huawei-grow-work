#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
华为云开发者空间 - GitHub Actions 带验证码登录版
workflow_dispatch 输入 captcha（一次性），登录后回写 cookie 到 secret
"""
import os, json, sys, base64, urllib.request, urllib.error

def log(*a):
    print("[HW]", *a, flush=True)

def get_secret_public_key(token, repo):
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/actions/secrets/public-key",
        headers={"Authorization": f"Bearer {token}", "Accept":"application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return json.loads(r.read().decode())

def write_secret(token, repo, name, value):
    import nacl.bindings as nb
    from nacl.public import PublicKey
    pk = get_secret_public_key(token, repo)
    pubkey = bytes(PublicKey(base64.b64decode(pk['key'])))
    sealed = nb.crypto_box_seal(value.encode(), pubkey)
    b64 = base64.b64encode(sealed).decode()
    body = json.dumps({"encrypted_value": b64, "key_id": pk['key_id']}).encode()
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/actions/secrets/{name}",
        data=body, method="PUT",
        headers={"Authorization": f"Bearer {token}", "Accept":"application/vnd.github+json", "Content-Type":"application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        log(f"回写 secret {name}: HTTP {r.status}")

def main():
    from playwright.sync_api import sync_playwright

    repo = "adgykun/huawei-grow-work"
    raw_b64 = os.environ.get("HW_COOKIES_JSON", "")
    pat = os.environ.get("GH_PAT", "")
    captcha = os.environ.get("HW_CAPTCHA", "").strip()
    acct = os.environ.get("HW_ACCOUNT", "")
    pwd = os.environ.get("HW_PASSWORD", "")

    cookie_list = json.loads(base64.b64decode(raw_b64).decode()) if raw_b64 else []
    log(f"初始 cookie {len(cookie_list)} 项, captcha={'有' if captcha else '无'}")

    results = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox","--disable-blink-features=AutomationControlled"])
        ctx = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            viewport={"width":1440,"height":900})
        if cookie_list:
            ctx.add_cookies(cookie_list)
        page = ctx.new_page()

        page.goto("https://devstation.developer.huaweicloud.com/aidevspace", wait_until="domcontentloaded", timeout=90000)
        page.wait_for_timeout(15000)
        log("URL1:", page.url[:130])

        # 若跳登录页
        if "auth" in page.url and "login" in page.url:
            log("在登录页，填账号密码...")
            try:
                page.locator('input[name="userAccount"]').wait_for(state="visible", timeout=20000)
                page.locator('input[name="userAccount"]').fill(acct)
                page.locator('input[placeholder="密码"]').fill(pwd)
                page.wait_for_timeout(800)
                # 点登录：精确定位红色登录按钮（class 含 login/submit 或 role=button 且文本恰为"登录"）
                clicked = False
                try:
                    # 精确文本匹配按钮
                    btns = page.locator('button')
                    for i in range(btns.count()):
                        b = btns.nth(i)
                        if b.is_visible() and b.inner_text().strip() == '登录':
                            b.click(timeout=5000)
                            clicked = True
                            log("点击了 button '登录'")
                            break
                except Exception as e:
                    log("button 点击失败:", str(e)[:80])
                if not clicked:
                    # 兜底：坐标点红色按钮
                    page.mouse.click(720, 496)
                    log("坐标点击登录 (720,496)")
                page.wait_for_timeout(10000)
                log("点登录按钮后 URL:", page.url[:130])
                log("URL2:", page.url[:130])

                body = page.inner_text("body")
                log("页面截图前文本尾部:", body[-400:].replace("\n"," "))

                # 如果需要验证码且有提供
                if captcha and ("验证码" in body or "验证" in body):
                    log("尝试填验证码:", captcha)
                    # 找验证码输入框（常见 placeholder）
                    filled = False
                    for sel in ['input[placeholder*="验证码"]', 'input[maxlength="6"]', 'input[type="text"]']:
                        try:
                            loc = page.locator(sel)
                            if loc.count() > 0:
                                # 取最后一个可见的
                                for i in range(loc.count()-1, -1, -1):
                                    if loc.nth(i).is_visible():
                                        loc.nth(i).fill(captcha)
                                        filled = True
                                        log("验证码填入:", sel)
                                        break
                        except Exception:
                            pass
                        if filled: break
                    if filled:
                        page.wait_for_timeout(800)
                        # 点验证/确定/下一步
                        for label in ['下一步', '验证', '确定', '登录']:
                            try:
                                b = page.locator(f'button:has-text("{label}")').last
                                if b.count() > 0 and b.is_visible():
                                    b.click(timeout=5000)
                                    log("点了:", label)
                                    break
                            except Exception:
                                pass
                        page.wait_for_timeout(12000)
                        log("URL3:", page.url[:130])
            except Exception as e:
                log("登录流程异常:", str(e)[:150])

        final_url = page.url
        results["final_url"] = final_url
        body = page.inner_text("body")
        results["logged_in"] = "auth" not in final_url and "login" not in final_url

        if results["logged_in"]:
            log("✅ 登录成功")
            # 回写 cookie
            if pat:
                new_cookies = ctx.cookies()
                sel = []
                for c in new_cookies:
                    if any(c['name'] in ('cbc-sid','hd-csrf','csrf-eco','SessionID','SID','vk','ua','koocdp_sid','_fr_ssid','hwid_cas_sid') for d in ('.huaweicloud.com','auth.huaweicloud.com','devstation')):
                        sel.append({"name":c['name'],"value":c['value'],"domain":c['domain'],"path":c.get('path','/'),"secure":c.get('secure',False),"httpOnly":c.get('httpOnly',False)})
                payload = json.dumps(sel, ensure_ascii=False)
                write_secret(pat, repo, "HW_COOKIES_JSON", payload)
                results["cookies_written"] = len(sel)
                log(f"回写 {len(sel)} 项 cookie")
        else:
            log("❌ 未登录，保存调试截图和文本")
            results["body_tail"] = body[-600:]
            page.screenshot(path="/tmp/hw-debug.png", full_page=True)

        browser.close()
    return results

if __name__ == "__main__":
    r = main()
    with open("hw-result.json","w",encoding="utf-8") as f:
        json.dump(r, f, ensure_ascii=False, indent=2)
    print(json.dumps(r, ensure_ascii=False, indent=2))
