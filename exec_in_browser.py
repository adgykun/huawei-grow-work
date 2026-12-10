#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
在浏览器内用 WebSocket 执行 ACP 命令（认证自动带 cookie，无需手动拼）
"""
import os, json, base64, time

def log(*a): print("[EXEC]", *a, flush=True)


EXEC_JS = r"""
async ({wsUrl, command, timeoutMs}) => {
    return await new Promise((resolve) => {
        const out = { logs: [], outputs: [], sessionId: null, ok: false, err: null };
        let ws;
        try {
            ws = new WebSocket(wsUrl);
        } catch (e) { out.err = "new_ws_fail: " + e.message; resolve(out); return; }

        let rid = 0;
        const send = (method, params) => {
            rid += 1;
            const id = rid;
            const msg = {jsonrpc: "2.0", id, method, params};
            ws.send(JSON.stringify(msg));
            out.logs.push({dir: "send", method, id, d: JSON.stringify(msg).slice(0, 1200)});
            return id;
        };

        const timer = setTimeout(() => {
            out.err = out.err || "timeout";
            try { ws.close(); } catch(e) {}
            resolve(out);
        }, timeoutMs || 120000);

        ws.onerror = (e) => {
            out.err = "ws_error";
            out.logs.push({dir:"error", d: String(e && e.type)});
        };

        ws.onopen = () => {
            out.logs.push({dir:"open"});
            // ① initialize
            const id0 = send("initialize", {
                protocolVersion: 1,
                capabilities: {session:{}, elicitation:{form:{}}},
                clientCapabilities: {session:{}, elicitation:{form:{}}},
                info: {name:"ai-devSpace", title:"AI DevSpace", version:"1.0.0"},
                clientInfo: {name:"ai-devSpace", title:"AI DevSpace", version:"1.0.0"}
            });
            out._initId = id0;
        };

        ws.onmessage = (ev) => {
            const s = String(ev.data || "");
            out.logs.push({dir:"recv", d: s.slice(0, 1500)});
            let j;
            try { j = JSON.parse(s); } catch(e) { return; }

            if (j.method === "ping") {
                ws.send(JSON.stringify({jsonrpc:"2.0", id:null, result:"pong"}));
                return;
            }

            // initialize 响应 → 请求 session/list
            if (j.id === out._initId && j.result && !out._listId) {
                out._listId = send("session/list", {});
                return;
            }

            // session/list 响应 → session/load 然后 prompt
            if (j.id === out._listId && j.result) {
                const ss = (j.result.sessions || []);
                out.logs.push({dir:"info", d: "sessions=" + ss.length});
                if (!ss.length) {
                    out.err = "no_session";
                    clearTimeout(timer); try{ws.close();}catch(e){}; resolve(out); return;
                }
                out.sessionId = ss[0].sessionId;
                // 先 load 会话（服务端会推 skills/mcp 等初始化事件）
                out._loadId = send("session/load", {
                    sessionId: out.sessionId, mcpServers: [], cwd: "/root/workspace"
                });
                return;
            }

            // session/load 完成 → 发 prompt
            if (j.id === out._loadId && (j.result || j.error)) {
                out.logs.push({dir:"info", d: "load done: " + JSON.stringify(j.result||j.error).slice(0,150)});
                out._promptId = send("session/prompt", {
                    sessionId: out.sessionId,
                    prompt: [{type: "text", text: command}]
                });
                return;
            }

            // session/update → 收结果
            if (j.method === "session/update") {
                const u = (j.params || {}).update || {};
                const su = u.sessionUpdate;
                if (su === "tool_call") {
                    out.logs.push({dir:"info", d:"tool_call: " + JSON.stringify(u.rawInput||{}).slice(0,200)});
                } else if (su === "tool_call_update") {
                    const ro = u.rawOutput || {};
                    if (ro.result !== undefined) {
                        out.outputs.push(ro.result);
                        out.logs.push({dir:"output", d: String(ro.result).slice(0,400)});
                    }
                }
                return;
            }

            // prompt 结束
            if (j.id === out._promptId && j.result) {
                out.ok = out.outputs.length > 0;
                clearTimeout(timer);
                try{ws.close();}catch(e){}
                resolve(out);
                return;
            }
        };

        ws.onclose = (e) => {
            out.logs.push({dir:"close", code: e.code, reason: e.reason});
            out.ok = out.outputs.length > 0;
            clearTimeout(timer);
            resolve(out);
        };
    });
}
"""


def main():
    try:
        from patchright.sync_api import sync_playwright
        log("Patchright")
    except ImportError:
        from playwright.sync_api import sync_playwright
        log("Playwright")

    raw = os.environ.get("HW_COOKIES_JSON", "")
    cookies_list = json.loads(raw) if raw.strip().startswith("[") else json.loads(base64.b64decode(raw).decode())
    log(f"cookie {len(cookies_list)} 项")

    out = {}
    with sync_playwright() as pw:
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
        out["url"] = page.url

        # 拿容器 ID，没有就建
        def query_instances():
            return page.evaluate("""async () => {
                const gc = (n) => { const m=document.cookie.match(new RegExp('(?:^|;\\\\s*)'+n+'=([^;]*)')); return m?m[1]:''; };
                const H = {'Accept':'application/json','X-Requested-With':'XMLHttpRequest','csrf':gc('hd-csrf')};
                const r = await fetch('https://devstation-svc.connect.huaweicloud.com/open-web-user/v1/sandbox/instances?scenario_label=AIShell2',{credentials:'include',headers:H});
                return await r.json();
            }""")

        api = query_instances()
        insts = (api.get("result") or {}).get("content") or []
        if not insts:
            log("无容器，点新建会话...")
            # 处理协议弹窗
            for _ in range(3):
                r = page.evaluate("""()=>{
                    const bs=[...document.querySelectorAll('button,a,div[role=button]')];
                    for(const e of bs){
                        const t=(e.innerText||'').replace(/\\s/g,'');
                        if(t==='同意'&&e.offsetParent!==null){
                            const b=e.getBoundingClientRect();
                            if(b.width>20&&b.height>10) return {x:Math.round(b.x+b.width/2),y:Math.round(b.y+b.height/2)};
                        }
                    }
                    return null;
                }""")
                if r:
                    try:
                        page.evaluate("()=>document.querySelectorAll('input[type=checkbox]').forEach(c=>{if(!c.checked&&c.offsetParent!==null)c.click();})")
                    except Exception: pass
                    page.mouse.click(r['x'], r['y'])
                    log("  点同意")
                    page.wait_for_timeout(4000)
                else:
                    break
            try:
                b = page.locator('button[aria-label="在此目录新建AI Shell会话"]')
                if b.count() > 0:
                    b.first.click(timeout=10000)
                    log("  已点新建")
                    page.wait_for_timeout(30000)
            except Exception as e:
                log("  建会话异常:", str(e)[:80])
            api = query_instances()
            insts = (api.get("result") or {}).get("content") or []

        if not insts:
            out["error"] = "no_instance"
            log("❌ 无容器")
            browser.close()
            with open("exec-result.json","w",encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False, indent=2)
            return

        cid = insts[0]["instance_id"]
        out["container_id"] = cid
        out["container_info"] = {k: insts[0].get(k) for k in ("cores","memory","arch","timeout")}
        log(f"✅ 容器 {cid} {insts[0].get('cores')}C{insts[0].get('memory')}G {insts[0].get('arch')}")

        # ★ 确保 workspace 子域 cookie 已生成：访问后立即返回主站
        ws_origin = f"https://5173-{cid}.workspace.developer.huaweicloud.com"
        log(f"访问 {ws_origin} 以生成子域 cookie...")
        try:
            page.goto(ws_origin + "/aishell", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(8000)
            log("  子域 cookie 已生成")
        except Exception as e:
            log("  访问失败:", str(e)[:80])

        # 回主站（在主站页面里建 WS，cookie jar 已含子域 cookie）
        log("回主站页面...")
        page.goto("https://devstation.developer.huaweicloud.com/aidevspace",
                  wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(8000)
        log("  当前 URL:", page.url[:100])

        # 打印当前 cookie 情况
        cur_cookies = ctx.cookies()
        ws_ck = [c for c in cur_cookies if f"5173-{cid}" in c["domain"]]
        log(f"  workspace 域 cookie: {len(ws_ck)} 项 {[c['name'] for c in ws_ck]}")
        out["ws_domain_cookies"] = [c["name"] for c in ws_ck]

        # 在浏览器内执行 ACP（认证自动带）
        ws_url = f"wss://5173-{cid}.workspace.developer.huaweicloud.com/acp/ws"
        log(f"\n=== 浏览器内连 {ws_url} 执行命令 ===")
        cmd = "echo ACP_BROWSER_OK && uname -m && head -1 /etc/os-release"

        result = None
        try:
            log("  用 CDP Runtime.evaluate（awaitPromise, 长超时）执行 ACP...")
            cdp = ctx.new_cdp_session(page)
            cdp.send("Runtime.enable")
            expr = f"({EXEC_JS})({json.dumps({'wsUrl': ws_url, 'command': cmd, 'timeoutMs': 150000})})"
            r = cdp.send("Runtime.evaluate", {
                "expression": expr,
                "awaitPromise": True,
                "returnByValue": True,
                "timeout": 180000,
            })
            log("  CDP evaluate 返回")
            if r.get("exceptionDetails"):
                log("  JS 异常:", json.dumps(r["exceptionDetails"], ensure_ascii=False)[:300])
            result = (r.get("result") or {}).get("value")
            log(f"  result type: {type(result).__name__}")
        except Exception as e:
            log("CDP evaluate 失败:", str(e)[:200])

        if result:
            out["exec"] = {
                "ok": result.get("ok"),
                "outputs": result.get("outputs"),
                "sessionId": result.get("sessionId"),
                "err": result.get("err"),
                "log_count": len(result.get("logs") or []),
                "logs": (result.get("logs") or [])[:40],
            }
            log(f"\n===== 执行结果 =====")
            log(f"ok={result.get('ok')}")
            log(f"sessionId={result.get('sessionId')}")
            log(f"err={result.get('err')}")
            log(f"outputs={json.dumps(result.get('outputs'), ensure_ascii=False)[:800]}")
            log(f"--- 日志 {len(result.get('logs') or [])} 条 ---")
            for lg in (result.get("logs") or []):
                d = lg.get("d") or ""
                log(f"  [{lg.get('dir')}] {d[:300]}")
        else:
            out["exec"] = {"err": "no_result"}
            log("❌ result 为 None")

        browser.close()

    with open("exec-result.json", "w", encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    log("=== DONE ===")
    print(json.dumps(out, ensure_ascii=False, indent=2)[:2000])


if __name__ == "__main__":
    main()
