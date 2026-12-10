#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
在 GitHub Actions 里做一次真实任务：
1. 用 Cookie 登录华为开发者空间（体验版）
2. 新建 AI Shell 会话（自动建容器，4核8G ARM）
3. 通过 ACP WebSocket 执行一条命令
4. 把结果写进 artifact
"""
import os, json, time, re, sys

def log(*a):
    print("[HW]", *a, flush=True)

def main():
    from playwright.sync_api import sync_playwright

    cookies_raw = os.environ.get("HW_COOKIES", "")
    if not cookies_raw:
        log("ERROR: HW_COOKIES empty")
        sys.exit(1)

    # 解析 cookie 串
    cookies = []
    for part in cookies_raw.split(';'):
        part = part.strip()
        if '=' not in part:
            continue
        n, v = part.split('=', 1)
        if not n.strip():
            continue
        cookies.append({"name": n.strip(), "value": v.strip(), "domain": ".huaweicloud.com", "path": "/"})

    results = {}

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-blink-features=AutomationControlled"])
        ctx = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            viewport={"width": 1440, "height": 900},
        )
        ctx.add_cookies(cookies)
        page = ctx.new_page()

        # 1. 打开开发者空间
        log("打开 aidevspace...")
        page.goto("https://devstation.developer.huaweicloud.com/aidevspace", wait_until="domcontentloaded", timeout=90000)
        page.wait_for_timeout(15000)

        url = page.url
        log("URL:", url[:120])
        if "auth" in url and "login" in url:
            log("ERROR: Cookie 失效，跳到登录页")
            results["error"] = "cookie_expired_redirect_login"
            browser.close()
            return results

        # 2. 抓 sandbox 实例（通过页面 fetch）
        inst = page.evaluate("""async () => {
            const gc = (n) => { const m=document.cookie.match(new RegExp('(?:^|;\\\\s*)'+n+'=([^;]*)')); return m?m[1]:''; };
            const H = {'Accept':'application/json','X-Requested-With':'XMLHttpRequest','csrf':gc('hd-csrf')};
            const r = await fetch('https://devstation-svc.connect.huaweicloud.com/open-web-user/v1/sandbox/instances?scenario_label=AIShell2',{credentials:'include',headers:H});
            return await r.json();
        }""")
        results["instances"] = inst
        log("实例查询:", json.dumps(inst, ensure_ascii=False)[:300])

        # 3. 新建 AI Shell 会话（如果按钮在）
        try:
            btn = page.locator('button[aria-label="在此目录新建AI Shell会话"]')
            if btn.count() > 0:
                log("新建 AI Shell 会话...")
                btn.first.click(timeout=10000)
                page.wait_for_timeout(20000)
        except Exception as e:
            log("新建会话跳过:", str(e)[:80])

        # 4. 找输入框，发命令
        inp = None
        for sel in ['textarea[placeholder*="自然语言"]', 'textarea', '[contenteditable="true"]', '.tld-input']:
            try:
                loc = page.locator(sel)
                if loc.count() > 0 and loc.first.is_visible():
                    inp = loc.first
                    log("找到输入框:", sel)
                    break
            except Exception:
                pass

        if not inp:
            log("ERROR: 找不到输入框")
            results["error"] = "no_input"
            browser.close()
            return results

        CMD = "echo HW_ACTIONS_TEST_OK && uname -m && cat /etc/os-release | head -3"
        inp.fill(CMD)
        page.wait_for_timeout(800)
        inp.press("Enter")
        log("已发命令:", CMD)

        # 5. 等 ACP WebSocket 出结果（用 CDP 抓帧）
        session = ctx.new_cdp_session(page)
        session.send("Network.enable")
        frames = []
        session.on("Network.webSocketFrameReceived", lambda ev: frames.append(ev.get("response", {}).get("payloadData", "")))
        page.wait_for_timeout(30000)

        # 解析 rawOutput.result
        results_list = []
        for f in frames:
            if 'tool_call_update' in f and 'rawOutput' in f:
                try:
                    jj = json.loads(f)
                    upd = jj.get("params", {}).get("update", {})
                    raw = upd.get("rawOutput", {})
                    if "result" in raw:
                        results_list.append(raw["result"])
                except Exception:
                    pass
        results["command_outputs"] = results_list
        log("命令输出:", json.dumps(results_list, ensure_ascii=False)[:500])

        # 6. 页面文本兜底
        body = page.inner_text("body")
        results["body_has_output"] = "HW_ACTIONS_TEST_OK" in body
        log("页面含输出:", results["body_has_output"])

        # 截图
        page.screenshot(path="/tmp/hw-result.png", full_page=False)
        browser.close()

    return results

if __name__ == "__main__":
    r = main()
    with open("hw-result.json", "w", encoding="utf-8") as f:
        json.dump(r, f, ensure_ascii=False, indent=2)
    print(json.dumps(r, ensure_ascii=False, indent=2))
