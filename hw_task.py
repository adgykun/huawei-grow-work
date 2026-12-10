#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
GitHub Actions 里在华为云 AI 开发者空间做一次真实任务：
Cookie 登录 → 新建 AI Shell 会话（建容器）→ ACP WebSocket 执行命令 → 存结果
"""
import os, json, time, sys, base64

def log(*a):
    print("[HW]", *a, flush=True)

def main():
    from playwright.sync_api import sync_playwright

    raw_b64 = os.environ.get("HW_COOKIES_JSON", "")
    if not raw_b64:
        log("ERROR: HW_COOKIES_JSON empty"); sys.exit(1)
    cookie_list = json.loads(base64.b64decode(raw_b64).decode())
    log(f"载入 cookie {len(cookie_list)} 项")

    results = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True,
            args=["--no-sandbox", "--disable-blink-features=AutomationControlled"])
        ctx = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            viewport={"width": 1440, "height": 900},
        )
        ctx.add_cookies(cookie_list)
        page = ctx.new_page()

        log("打开 aidevspace...")
        page.goto("https://devstation.developer.huaweicloud.com/aidevspace",
                  wait_until="domcontentloaded", timeout=90000)
        page.wait_for_timeout(18000)
        url = page.url
        log("URL:", url[:130])

        # 如果跳到登录页，用账号密码 + cbc-sid（信任设备免验证码）登录
        if "auth" in url and "login" in url:
            log("跳登录页，尝试账号密码登录（cbc-sid 免验证码）...")
            acct = os.environ.get("HW_ACCOUNT", "")
            pwd = os.environ.get("HW_PASSWORD", "")
            try:
                # 等登录表单
                page.locator('input[name="userAccount"]').wait_for(state="visible", timeout=20000)
                page.locator('input[name="userAccount"]').fill(acct)
                page.locator('input[placeholder="密码"]').fill(pwd)
                page.wait_for_timeout(1000)
                # 点登录
                login_btn = page.locator('text=登录').last
                login_btn.click(timeout=10000)
                page.wait_for_timeout(20000)
                log("登录后 URL:", page.url[:130])
                # 检查是否又要求验证码
                body = page.inner_text("body")
                if "验证码" in body and "登录" not in page.url:
                    log("WARNING: 可能需要验证码")
            except Exception as e:
                log("登录失败:", str(e)[:120])
                results["error"] = "login_failed:" + str(e)[:80]
                page.screenshot(path="/tmp/hw-login-debug.png")
                browser.close(); return results

            if "login" in page.url:
                results["error"] = "still_on_login"
                log("ERROR: 仍在登录页（可能需验证码）")
                page.screenshot(path="/tmp/hw-login-debug.png")
                browser.close(); return results

        log("标题:", page.title())

        # 抓 ACP WebSocket（注册监听）
        cdp = ctx.new_cdp_session(page)
        cdp.send("Network.enable")
        frames = []
        cdp.on("Network.webSocketFrameReceived",
               lambda ev: frames.append(ev.get("response", {}).get("payloadData", "")))

        # 等页面出现"在此目录新建AI Shell会话"
        try:
            btn = page.locator('button[aria-label="在此目录新建AI Shell会话"]')
            btn.wait_for(state="visible", timeout=30000)
            log("点新建 AI Shell 会话（建容器）...")
            btn.click()
            page.wait_for_timeout(25000)
        except Exception as e:
            log("新建会话异常:", str(e)[:100])

        # 找输入框
        inp = None
        for sel in ['textarea', '[contenteditable="true"]']:
            try:
                loc = page.locator(sel)
                cnt = loc.count()
                for i in range(cnt):
                    if loc.nth(i).is_visible():
                        inp = loc.nth(i); log("输入框:", sel, f"#{i}"); break
                if inp: break
            except Exception:
                pass
        if not inp:
            results["error"] = "no_input"
            log("ERROR: 找不到输入框")
            page.screenshot(path="/tmp/hw-debug.png")
            browser.close(); return results

        CMD = "echo HW_ACTIONS_TEST_OK && uname -m && head -2 /etc/os-release"
        try:
            inp.fill(CMD)
            page.wait_for_timeout(1000)
            inp.press("Enter")
            log("已发命令:", CMD)
        except Exception as e:
            results["error"] = "fill_failed:" + str(e)[:80]
            browser.close(); return results

        page.wait_for_timeout(35000)

        # 解析 ACP rawOutput
        outputs = []
        for f in frames:
            if 'tool_call_update' not in f or 'rawOutput' not in f:
                continue
            try:
                jj = json.loads(f)
                upd = jj.get("params", {}).get("update", {})
                raw = upd.get("rawOutput", {})
                if "result" in raw:
                    outputs.append(raw["result"])
            except Exception:
                pass
        results["command_outputs"] = outputs
        log("命令输出:", json.dumps(outputs, ensure_ascii=False)[:600])

        body = page.inner_text("body")
        results["body_has_output"] = "HW_ACTIONS_TEST_OK" in body
        log("页面含标记:", results["body_has_output"])

        # 提取容器 ID
        m = __import__("re").search(r'5173-([0-9a-f]{32})', url)
        if m:
            results["container_id"] = m.group(1)
            log("容器 ID:", m.group(1))

        page.screenshot(path="/tmp/hw-result.png")
        browser.close()

    return results

if __name__ == "__main__":
    r = main()
    with open("hw-result.json", "w", encoding="utf-8") as f:
        json.dump(r, f, ensure_ascii=False, indent=2)
    print(json.dumps(r, ensure_ascii=False, indent=2))
