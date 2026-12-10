#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探测 ACP WebSocket 握手需要什么"""
import os, json, base64

def log(*a): print("[PROBE]", *a, flush=True)


def main():
    from playwright.sync_api import sync_playwright
    from acp_client import run_acp_command

    raw = os.environ.get("HW_COOKIES_JSON", "")
    cookies_list = json.loads(raw) if raw.strip().startswith("[") else json.loads(base64.b64decode(raw).decode())
    # 构造 cookie 串
    ck = "; ".join(f"{c['name']}={c['value']}" for c in cookies_list)
    log(f"cookie {len(cookies_list)} 项, 串长 {len(ck)}")

    out = {}
    with sync_playwright() as p:
        try:
            from patchright.sync_api import sync_playwright as sp
            ctx_mgr = sp()
        except ImportError:
            ctx_mgr = p
        with ctx_mgr as pw:
            browser = pw.chromium.launch(headless=True, args=["--no-sandbox","--disable-dev-shm-usage"])
            ctx = browser.new_context(
                user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
                viewport={"width":1440,"height":900}, locale="zh-CN")
            ctx.add_cookies(cookies_list)
            page = ctx.new_page()
            page.goto("https://devstation.developer.huaweicloud.com/aidevspace",
                      wait_until="domcontentloaded", timeout=90000)
            page.wait_for_timeout(15000)
            log("URL:", page.url[:110])

            # 拿容器 ID
            api = page.evaluate("""async () => {
                const gc = (n) => { const m=document.cookie.match(new RegExp('(?:^|;\\\\s*)'+n+'=([^;]*)')); return m?m[1]:''; };
                const H = {'Accept':'application/json','X-Requested-With':'XMLHttpRequest','csrf':gc('hd-csrf')};
                const r = await fetch('https://devstation-svc.connect.huaweicloud.com/open-web-user/v1/sandbox/instances?scenario_label=AIShell2',{credentials:'include',headers:H});
                return await r.json();
            }""")
            insts = (api.get("result") or {}).get("content") or []
            if not insts:
                log("❌ 没有容器")
                out["error"] = "no_instance"
                browser.close()
                return
            cid = insts[0]["instance_id"]
            out["container_id"] = cid
            log(f"✅ 容器: {cid}")

            # 在页面里点开 AI Shell 会话，抓真实 WS URL 和首帧
            page.evaluate("""() => {
                window.__acpLog = [];
                const OW = window.WebSocket;
                window.WebSocket = function(u, p){
                    const ws = arguments.length>1 ? new OW(u,p) : new OW(u);
                    window.__acpLog.push({t:'new', url:String(u)});
                    const os = ws.send;
                    ws.send = function(d){ window.__acpLog.push({t:'send', d:String(d).slice(0,2500)}); return os.apply(ws,arguments); };
                    ws.addEventListener('message', e=>{ window.__acpLog.push({t:'recv', d:String(e.data||'').slice(0,2500)}); });
                    ws.addEventListener('open', ()=>window.__acpLog.push({t:'open'}));
                    ws.addEventListener('close', e=>window.__acpLog.push({t:'close', code:e.code}));
                    return ws;
                };
                window.WebSocket.prototype = OW.prototype;
                Object.assign(window.WebSocket, {CONNECTING:0,OPEN:1,CLOSING:2,CLOSED:3});
            }""")
            log("WS hook 已注入")

            # 触发建会话
            try:
                b = page.locator('button[aria-label="在此目录新建AI Shell会话"]')
                if b.count() > 0:
                    b.first.click(timeout=10000)
                    log("已点新建会话")
                else:
                    log("按钮不存在，直接去 aishell 页")
                    page.goto(f"https://5173-{cid}.workspace.developer.huaweicloud.com/aishell",
                              wait_until="domcontentloaded", timeout=60000)
            except Exception as e:
                log("建会话异常:", str(e)[:100])

            page.wait_for_timeout(25000)

            # 读 WS 日志
            logs = page.evaluate("() => window.__acpLog || []")
            out["ws_log_count"] = len(logs)
            log(f"\n=== WS 日志 {len(logs)} 条 ===")
            for i, e in enumerate(logs[:30]):
                t = e.get('t')
                if t == 'new':
                    out["ws_url"] = e.get('url')
                    log(f"[{i}] NEW {e.get('url')}")
                elif t in ('send','recv'):
                    log(f"[{i}] {t.upper()} {e.get('d','')[:300]}")
                else:
                    log(f"[{i}] {t} {e.get('code','')}")
            out["ws_log_sample"] = logs[:20]

            # 尝试直接连 ACP WS
            ws_url = f"wss://5173-{cid}.workspace.developer.huaweicloud.com/acp/ws"
            log(f"\n=== 直接用 websocket-client 连 {ws_url} ===")
            ok, outs, rawlog = run_acp_command(ws_url, "echo ACP_DIRECT_TEST && uname -m", timeout=60, cookies=ck)
            out["direct_ok"] = ok
            out["direct_outputs"] = outs
            out["direct_raw_count"] = len(rawlog)
            if rawlog:
                out["direct_raw_sample"] = [r[:400] for r in rawlog[:8]]

            browser.close()

    with open("acp-probe.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    log("=== DONE ===")
    print(json.dumps({k:v for k,v in out.items() if k not in ("ws_log_sample","direct_raw_sample")},
                     ensure_ascii=False, indent=2)[:2500])


if __name__ == "__main__":
    main()
