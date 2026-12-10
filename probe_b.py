#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探测「命令行」标签的真 shell 通道"""
import os, json, base64

def log(*a): print("[B]", *a, flush=True)


def main():
    try:
        from patchright.sync_api import sync_playwright
        log("Patchright")
    except ImportError:
        from playwright.sync_api import sync_playwright
        log("Playwright")

    raw = os.environ.get("HW_COOKIES_JSON", "")
    cookies_list = json.loads(raw) if raw.strip().startswith("[") else json.loads(base64.b64decode(raw).decode())

    out = {}
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True, args=["--no-sandbox","--disable-dev-shm-usage"])
        ctx = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            viewport={"width":1440,"height":900}, locale="zh-CN")
        ctx.add_cookies(cookies_list)
        page = ctx.new_page()

        # CDP 抓所有 WS
        cdp = ctx.new_cdp_session(page)
        cdp.send("Network.enable")
        ws_all = []
        cdp.on("Network.webSocketCreated", lambda e: ws_all.append({"t":"created","url":e.get("url"),"rid":e.get("requestId")}))
        cdp.on("Network.webSocketFrameSent", lambda e: ws_all.append({"t":"sent","d":e.get("response",{}).get("payloadData","")[:1200],"rid":e.get("requestId")}))
        cdp.on("Network.webSocketFrameReceived", lambda e: ws_all.append({"t":"recv","d":e.get("response",{}).get("payloadData","")[:1200],"rid":e.get("requestId")}))
        cdp.on("Network.webSocketClosed", lambda e: ws_all.append({"t":"closed","rid":e.get("requestId")}))
        log("CDP WS 监听已开")

        page.goto("https://devstation.developer.huaweicloud.com/aidevspace",
                  wait_until="domcontentloaded", timeout=90000)
        page.wait_for_timeout(15000)
        log("URL:", page.url[:100])

        # 容器
        api = page.evaluate("""async () => {
            const gc = (n) => { const m=document.cookie.match(new RegExp('(?:^|;\\\\s*)'+n+'=([^;]*)')); return m?m[1]:''; };
            const H = {'Accept':'application/json','X-Requested-With':'XMLHttpRequest','csrf':gc('hd-csrf')};
            const r = await fetch('https://devstation-svc.connect.huaweicloud.com/open-web-user/v1/sandbox/instances?scenario_label=AIShell2',{credentials:'include',headers:H});
            return await r.json();
        }""")
        insts = (api.get("result") or {}).get("content") or []
        if not insts:
            log("无容器")
            out["error"] = "no_instance"
            browser.close()
            with open("b-probe.json","w",encoding="utf-8") as f:
                json.dump(out,f,ensure_ascii=False,indent=2)
            return
        cid = insts[0]["instance_id"]
        out["container_id"] = cid
        log(f"容器 {cid}")

        # 先打开 AI Shell（让会话建立）
        try:
            b = page.locator('button[aria-label="在此目录新建AI Shell会话"]')
            if b.count() > 0:
                b.first.click(timeout=10000)
                log("已建 AI Shell 会话")
                page.wait_for_timeout(20000)
        except Exception as e:
            log("建会话:", str(e)[:80])

        # 清空已有记录（只看「命令行」触发的）
        ws_all.clear()
        log(f"清空 WS 记录，准备点「命令行」")

        # 找「命令行」标签
        tab = page.evaluate("""()=>{
            const els=[...document.querySelectorAll('button,div,span,a')];
            for(const e of els){
                const t=(e.innerText||'').replace(/\\s/g,'');
                if(t==='命令行' && e.offsetParent!==null){
                    const b=e.getBoundingClientRect();
                    if(b.width>10&&b.height>8) return {x:Math.round(b.x+b.width/2),y:Math.round(b.y+b.height/2)};
                }
            }
            return null;
        }""")
        log(f"命令行标签: {json.dumps(tab)}")

        if tab:
            page.mouse.click(tab['x'], tab['y'])
            log("已点【命令行】")
            page.wait_for_timeout(15000)

            # 检查 xterm
            xterm = page.evaluate("""()=>{
                const x=document.querySelector('.xterm');
                const ta=document.querySelector('.xterm-helper-textarea');
                return {hasXterm:!!x, hasTextarea:!!ta,
                        bodyHas: document.body.innerText.includes('连接中断')};
            }""")
            log(f"xterm: {json.dumps(xterm)}")
            out["xterm"] = xterm

            if xterm.get("hasTextarea"):
                # 在终端敲命令
                log("终端就绪，敲 ls")
                try:
                    page.evaluate("()=>{const ta=document.querySelector('.xterm-helper-textarea'); if(ta) ta.focus();}")
                    page.keyboard.type("pwd && uname -m")
                    page.wait_for_timeout(500)
                    page.keyboard.press("Enter")
                    log("已回车")
                    page.wait_for_timeout(6000)
                    # 读终端
                    txt = page.evaluate("""()=>{
                        const rows=document.querySelectorAll('.xterm-rows > div');
                        return [...rows].map(r=>r.innerText).join('\\n');
                    }""")
                    out["term_text"] = txt[:1500]
                    log(f"终端输出:\n{txt[:800]}")
                except Exception as e:
                    log("敲命令失败:", str(e)[:100])

        # 看 WS 记录
        out["ws_count"] = len(ws_all)
        log(f"\n=== 「命令行」触发的 WS {len(ws_all)} 条 ===")
        for i, e in enumerate(ws_all[:40]):
            if e["t"] == "created":
                log(f"[{i}] NEW {e.get('url')}")
                out.setdefault("ws_urls", []).append(e.get("url"))
            elif e["t"] == "sent":
                log(f"[{i}] SENT {e.get('d','')[:200]}")
                out.setdefault("ws_sent", []).append(e.get("d","")[:400])
            elif e["t"] == "recv":
                d = e.get("d","")
                log(f"[{i}] RECV {d[:200]}")
                out.setdefault("ws_recv", []).append(d[:400])
            else:
                log(f"[{i}] {e['t']}")

        browser.close()

    with open("b-probe.json","w",encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    log("=== DONE ===")
    print(json.dumps({k:v for k,v in out.items() if k not in ("ws_sent","ws_recv")}, ensure_ascii=False, indent=2)[:2000])


if __name__ == "__main__":
    main()
