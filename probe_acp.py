#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探测 ACP WebSocket：拿容器 ID + 抓真实 WS + 直接连 ACP"""
import os, json, base64

def log(*a): print("[PROBE]", *a, flush=True)


def main():
    try:
        from patchright.sync_api import sync_playwright
        log("使用 Patchright")
    except ImportError:
        from playwright.sync_api import sync_playwright
        log("使用 Playwright")

    from acp_client import run_acp_command

    raw = os.environ.get("HW_COOKIES_JSON", "")
    cookies_list = json.loads(raw) if raw.strip().startswith("[") else json.loads(base64.b64decode(raw).decode())
    ck = "; ".join(f"{c['name']}={c['value']}" for c in cookies_list)
    log(f"cookie {len(cookies_list)} 项, 串长 {len(ck)}")

    out = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--no-sandbox","--disable-dev-shm-usage"])
        ctx = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            viewport={"width":1440,"height":900}, locale="zh-CN")
        ctx.add_cookies(cookies_list)
        page = ctx.new_page()

        # ★ 用 CDP 网络事件抓 WS（不受 iframe 限制）
        cdp = ctx.new_cdp_session(page)
        cdp.send("Network.enable")
        ws_events = []
        cdp.on("Network.webSocketCreated", lambda e: ws_events.append({"t":"created","url":e.get("url")}))
        cdp.on("Network.webSocketFrameSent", lambda e: ws_events.append({"t":"sent","d":e.get("response",{}).get("payloadData","")[:2000]}))
        cdp.on("Network.webSocketFrameReceived", lambda e: ws_events.append({"t":"recv","d":e.get("response",{}).get("payloadData","")[:2000]}))
        log("CDP WS 监听已注册")

        page.goto("https://devstation.developer.huaweicloud.com/aidevspace",
                  wait_until="domcontentloaded", timeout=90000)
        page.wait_for_timeout(15000)
        log("URL:", page.url[:110])
        out["url"] = page.url

        # 拿容器 ID
        api = page.evaluate("""async () => {
            const gc = (n) => { const m=document.cookie.match(new RegExp('(?:^|;\\\\s*)'+n+'=([^;]*)')); return m?m[1]:''; };
            const H = {'Accept':'application/json','X-Requested-With':'XMLHttpRequest','csrf':gc('hd-csrf')};
            const r = await fetch('https://devstation-svc.connect.huaweicloud.com/open-web-user/v1/sandbox/instances?scenario_label=AIShell2',{credentials:'include',headers:H});
            return await r.json();
        }""")
        insts = (api.get("result") or {}).get("content") or []
        if not insts:
            log("没有容器，尝试创建（通过 UI 点新建会话）")
            # 先处理协议弹窗
            for _ in range(3):
                r = page.evaluate("""()=>{
                    const btns=[...document.querySelectorAll('button,a,div[role=button]')];
                    let ag=null;
                    for(const e of btns){
                        const t=(e.innerText||'').replace(/\\s/g,'');
                        if(t==='同意'&&e.offsetParent!==null){
                            const b=e.getBoundingClientRect();
                            if(b.width>20&&b.height>10) ag={x:Math.round(b.x+b.width/2),y:Math.round(b.y+b.height/2)};
                        }
                    }
                    return ag;
                }""")
                if r:
                    try:
                        page.evaluate("""()=>{document.querySelectorAll('input[type=checkbox]').forEach(c=>{if(!c.checked&&c.offsetParent!==null)c.click();});}""")
                    except Exception:
                        pass
                    page.mouse.click(r['x'], r['y'])
                    log("  点了【同意】")
                    page.wait_for_timeout(5000)
                else:
                    break

            # 点新建会话
            try:
                b = page.locator('button[aria-label="在此目录新建AI Shell会话"]')
                if b.count() > 0:
                    b.first.click(timeout=10000)
                    log("  已点新建会话，等容器...")
                    page.wait_for_timeout(30000)
            except Exception as e:
                log("  建会话异常:", str(e)[:100])

            # 再查
            api = page.evaluate("""async () => {
                const gc = (n) => { const m=document.cookie.match(new RegExp('(?:^|;\\\\s*)'+n+'=([^;]*)')); return m?m[1]:''; };
                const H = {'Accept':'application/json','X-Requested-With':'XMLHttpRequest','csrf':gc('hd-csrf')};
                const r = await fetch('https://devstation-svc.connect.huaweicloud.com/open-web-user/v1/sandbox/instances?scenario_label=AIShell2',{credentials:'include',headers:H});
                return await r.json();
            }""")
            insts = (api.get("result") or {}).get("content") or []
            log(f"  第二次查询: {len(insts)} 个容器")

        if not insts:
            log("❌ 仍然没有容器")
            out["error"] = "no_instance"
            out["api"] = api
            browser.close()
            with open("acp-probe.json","w",encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False, indent=2)
            return
        cid = insts[0]["instance_id"]
        out["container_id"] = cid
        log(f"✅ 容器: {cid}")

        # 注入 WS hook
        page.evaluate("""() => {
            window.__acpLog = [];
            const OW = window.WebSocket;
            function H(u, p){
                const ws = arguments.length>1 ? new OW(u,p) : new OW(u);
                window.__acpLog.push({t:'new', url:String(u)});
                const os = ws.send;
                ws.send = function(d){ window.__acpLog.push({t:'send', d:String(d).slice(0,2500)}); return os.apply(ws,arguments); };
                ws.addEventListener('message', e=>{ window.__acpLog.push({t:'recv', d:String(e.data||'').slice(0,2500)}); });
                ws.addEventListener('open', ()=>window.__acpLog.push({t:'open'}));
                ws.addEventListener('close', e=>window.__acpLog.push({t:'close', code:e.code}));
                return ws;
            }
            H.prototype = OW.prototype;
            H.CONNECTING=0; H.OPEN=1; H.CLOSING=2; H.CLOSED=3;
            window.WebSocket = H;
        }""")
        log("WS hook 已注入")

        # 点新建会话
        try:
            b = page.locator('button[aria-label="在此目录新建AI Shell会话"]')
            if b.count() > 0:
                b.first.click(timeout=10000)
                log("已点新建会话")
            else:
                log("按钮不存在，直接开 aishell 页")
                page.goto(f"https://5173-{cid}.workspace.developer.huaweicloud.com/aishell",
                          wait_until="domcontentloaded", timeout=60000)
        except Exception as e:
            log("建会话异常:", str(e)[:100])

        page.wait_for_timeout(25000)

        # 遍历所有 frame 找 WS 日志（AI Shell 在 iframe 里）
        logs = []
        try:
            ft = page.context.new_cdp_session(page)
            frames = ft.send("Page.getFrameTree")
            fids = []
            def walk(n):
                if n.get("frame", {}).get("id"):
                    fids.append(n["frame"]["id"])
                for c in n.get("childFrames", []) or []:
                    walk(c)
            walk(frames["frameTree"])
            log(f"共 {len(fids)} 个 frame")
            for fid in fids:
                try:
                    r = ft.send("Runtime.evaluate", {
                        "expression": "JSON.stringify(window.__acpLog||[])",
                        "frameId": fid, "returnByValue": True})
                    v = r.get("result", {}).get("value")
                    if v and v != "[]":
                        arr = json.loads(v)
                        if arr:
                            logs.extend(arr)
                            log(f"  frame {fid[:10]} 有 {len(arr)} 条 WS 日志")
                except Exception:
                    pass
        except Exception as e:
            log("CDP 遍历失败:", str(e)[:100])

        if not logs:
            logs = page.evaluate("() => window.__acpLog || []")

        # 用 CDP 抓到的事件补充
        out["cdp_ws_events"] = len(ws_events)
        log(f"CDP WS 事件 {len(ws_events)} 条")
        for e in ws_events[:20]:
            if e["t"] == "created":
                log(f"  CDP NEW {e['url']}")
                out.setdefault("cdp_ws_urls", []).append(e["url"])
            else:
                log(f"  CDP {e['t'].upper()} {e['d'][:250]}")
        out.setdefault("cdp_ws_sample", ws_events[:15])

        out["ws_log_count"] = len(logs)
        log(f"\n=== WS 日志 {len(logs)} 条 ===")
        sends, recvs, urls = [], [], []
        for i, e in enumerate(logs[:60]):
            t = e.get('t')
            if t == 'new':
                urls.append(e.get('url'))
                log(f"[{i}] NEW {e.get('url')}")
            elif t == 'send':
                sends.append(e.get('d'))
                log(f"[{i}] SEND {e.get('d','')[:300]}")
            elif t == 'recv':
                recvs.append(e.get('d'))
                log(f"[{i}] RECV {e.get('d','')[:300]}")
            else:
                log(f"[{i}] {t} {e.get('code','')}")
        out["ws_urls"] = urls
        out["sends_sample"] = sends[:6]
        out["recvs_sample"] = recvs[:6]

        # 直接把页面里的 WS 日志也存下来（供后续参照）
        browser.close()

    # 单独尝试直接连 ACP
    ws_url = f"wss://5173-{cid}.workspace.developer.huaweicloud.com/acp/ws"
    log(f"\n=== 直接用 websocket-client 连 {ws_url} ===")
    ok, outs, rawlog = run_acp_command(ws_url, "echo ACP_DIRECT_TEST && uname -m", timeout=60, cookies=ck)
    out["direct_ok"] = ok
    out["direct_outputs"] = outs
    out["direct_raw_count"] = len(rawlog)
    if rawlog:
        out["direct_raw_sample"] = [r[:500] for r in rawlog[:10]]

    with open("acp-probe.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    log("=== DONE ===")
    summary = {k: v for k, v in out.items() if k not in ("sends_sample","recvs_sample","direct_raw_sample")}
    print(json.dumps(summary, ensure_ascii=False, indent=2)[:2500])


if __name__ == "__main__":
    main()
