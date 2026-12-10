#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
华为云 AI 开发者空间 - 统一执行器

用法：
    from hw_exec import HwDevSpace
    ds = HwDevSpace(cookies_json)
    ds.login()                       # 免验证码登录（cookie 复用）
    cid = ds.ensure_container()      # 拿或建容器
    out = ds.run("uname -a")         # 执行命令，返回输出字符串

命令行：
    python hw_exec.py "uname -a"
"""
import os, json, base64, sys, time, re

def log(*a):
    print("[HW]", *a, flush=True)


# ---------------------------------------------------------------- 浏览器内 ACP 执行 JS
ACP_JS = r"""
async ({wsUrl, command, timeoutMs}) => {
    return await new Promise((resolve) => {
        const r = { logs: [], outputs: [], sessionId: null, ok: false, err: null,
                    toolCall: null, agentText: "" };
        let ws;
        try { ws = new WebSocket(wsUrl); }
        catch (e) { r.err = "new_ws_fail: " + e.message; resolve(r); return; }

        let rid = 0;
        const send = (method, params) => {
            rid += 1;
            const id = rid;
            ws.send(JSON.stringify({jsonrpc:"2.0", id, method, params}));
            r.logs.push({dir:"send", method, id});
            return id;
        };

        const finish = (why) => {
            r.ok = r.outputs.length > 0;
            if (!r.err && why) r.err = null;
            clearTimeout(timer);
            try { ws.close(); } catch(e) {}
            resolve(r);
        };

        const timer = setTimeout(() => { r.err = r.err || "timeout"; finish("timeout"); },
                                 timeoutMs || 150000);

        ws.onerror = () => { r.err = "ws_error"; };
        ws.onopen = () => {
            r.logs.push({dir:"open"});
            r._initId = send("initialize", {
                protocolVersion: 1,
                capabilities: {session:{}, elicitation:{form:{}}},
                clientCapabilities: {session:{}, elicitation:{form:{}}},
                info: {name:"ai-devSpace", title:"AI DevSpace", version:"1.0.0"},
                clientInfo: {name:"ai-devSpace", title:"AI DevSpace", version:"1.0.0"}
            });
        };

        ws.onmessage = (ev) => {
            let j;
            try { j = JSON.parse(String(ev.data || "")); } catch(e) { return; }

            // 心跳
            if (j.method === "ping") {
                ws.send(JSON.stringify({jsonrpc:"2.0", id:null, result:"pong"}));
                return;
            }

            // initialize 完成 → session/new（新建干净会话，不复用旧的）
            if (j.id === r._initId && j.result && !r._newId) {
                r._newId = send("session/new", {
                    cwd: "/root/workspace", mcpServers: []
                });
                return;
            }

            // session/new 完成 → session/prompt
            if (j.id === r._newId && (j.result || j.error)) {
                if (j.error) {
                    r.err = "new_session_error: " + JSON.stringify(j.error).slice(0, 200);
                    // 退回复用已有会话
                    r._listId = send("session/list", {});
                    return;
                }
                r.sessionId = (j.result || {}).sessionId;
                r.logs.push({dir:"info", d:"new sessionId=" + r.sessionId});
                r._promptId = send("session/prompt", {
                    sessionId: r.sessionId,
                    prompt: [{type:"text", text: command}]
                });
                return;
            }

            // 流式更新
            if (j.method === "session/update") {
                const u = (j.params || {}).update || {};
                const su = u.sessionUpdate;
                if (su === "tool_call") {
                    if (u.rawInput && u.rawInput.command) r.toolCall = u.rawInput.command;
                } else if (su === "tool_call_update") {
                    const ro = u.rawOutput || {};
                    if (ro.result !== undefined) {
                        const v = String(ro.result);
                        // 去重：同样的输出只收一次
                        if (r.outputs.indexOf(v) === -1) r.outputs.push(v);
                    }
                } else if (su === "agent_message_chunk") {
                    const c = u.content || {};
                    if (c.text) r.agentText += c.text;
                }
                return;
            }

            // prompt 结束
            if (j.id === r._promptId && (j.result || j.error)) {
                if (j.error) {
                    r.finishReason = "error";
                    r.errDetail = JSON.stringify(j.error).slice(0, 400);
                } else {
                    r.finishReason = (j.result || {}).stopReason || "end";
                }
                finish();
                return;
            }
        };

        ws.onclose = (e) => {
            r.logs.push({dir:"close", code:e.code});
            finish("closed");
        };
    });
}
"""


# ---------------------------------------------------------------- 浏览器内滑块求解
SLIDER_JS = r"""
async ({bgSrc, pieceSrc}) => {
    // 下载两张图，返回 base64
    const toB64 = async (url) => {
        const resp = await fetch(url);
        const buf = await resp.arrayBuffer();
        const bytes = new Uint8Array(buf);
        let s = "";
        for (let i = 0; i < bytes.length; i++) s += String.fromCharCode(bytes[i]);
        return btoa(s);
    };
    return { bg: await toB64(bgSrc), piece: await toB64(pieceSrc) };
}
"""


class HwDevSpace:
    """华为云 AI 开发者空间客户端"""

    BASE = "https://devstation.developer.huaweicloud.com/aidevspace"
    API = "https://devstation-svc.connect.huaweicloud.com/open-web-user/v1"

    def __init__(self, cookies_json, headless=True):
        self.raw = cookies_json
        self.headless = headless
        self.pw = None
        self.browser = None
        self.ctx = None
        self.page = None
        self.cid = None

    # ---------------- 内部 ----------------
    def _cookies(self):
        s = self.raw.strip()
        if s.startswith("["):
            return json.loads(s)
        return json.loads(base64.b64decode(s).decode())

    def _eval(self, expr, timeout=180000):
        """用 CDP Runtime.evaluate，长超时 + awaitPromise"""
        cdp = self.ctx.new_cdp_session(self.page)
        cdp.send("Runtime.enable")
        params = {
            "expression": expr,
            "awaitPromise": True,
            "returnByValue": True,
            "timeout": timeout,
            "userGesture": True,
        }
        r = cdp.send("Runtime.evaluate", params)
        if r.get("exceptionDetails"):
            raise RuntimeError("JS 异常: " + json.dumps(r["exceptionDetails"], ensure_ascii=False)[:400])
        return (r.get("result") or {}).get("value")

    def _js_call(self, fn_src, arg, timeout=180000):
        # 把参数直接序列化进表达式，避免 evaluate 参数传递问题
        expr = f"({fn_src})({json.dumps(arg, ensure_ascii=False)})"
        return self._eval(expr, timeout=timeout)

    # ---------------- 对外 ----------------
    def start(self):
        try:
            from patchright.sync_api import sync_playwright
            log("引擎: Patchright (stealth)")
        except ImportError:
            from playwright.sync_api import sync_playwright
            log("引擎: Playwright")
        self.pw = sync_playwright().start()
        self.browser = self.pw.chromium.launch(
            headless=self.headless,
            args=["--no-sandbox", "--disable-dev-shm-usage"])
        self.ctx = self.browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                       "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            viewport={"width": 1440, "height": 900}, locale="zh-CN")
        self.ctx.add_cookies(self._cookies())
        self.page = self.ctx.new_page()
        return self

    def login(self, account=None, password=None, captcha=None):
        """用 cookie 进；失效则账号密码登录（含滑块 + 验证码 + 信任）"""
        self.page.goto(self.BASE, wait_until="domcontentloaded", timeout=90000)
        self.page.wait_for_timeout(14000)
        url = self.page.url
        log("URL:", url[:110])

        if "auth" in url and "login" in url:
            if not (account and password):
                log("cookie 失效，但没有账号密码")
                return False
            log("cookie 失效，走账号密码登录")
            return self._do_login(account, password, captcha)

        log("✅ cookie 有效，已直接进入")
        return True

    def _do_login(self, account, password, captcha):
        """账号密码 → 滑块 → 验证码 → 信任"""
        page = self.page
        try:
            page.locator('input[name="userAccount"]').wait_for(state="visible", timeout=20000)
            page.locator('input[name="userAccount"]').fill(account)
            page.locator('input[placeholder="密码"]').fill(password)
            page.wait_for_timeout(600)
            page.mouse.click(720, 496)
            page.wait_for_timeout(8000)
        except Exception as e:
            log("填表失败:", str(e)[:100])
            return False

        # 滑块
        try:
            page.locator('.yidun_bg-img').wait_for(state="visible", timeout=15000)
            log("遇到滑块，开始求解")
            gap = self._solve_slider()
            if gap:
                self._drag(gap)
                page.wait_for_timeout(6000)
        except Exception:
            log("无滑块，直接继续")

        # 若表单被重置，重填一次
        if "auth" in page.url and "login" in page.url:
            try:
                page.locator('input[name="userAccount"]').fill(account)
                page.locator('input[placeholder="密码"]').fill(password)
                page.wait_for_timeout(500)
                page.mouse.click(720, 496)
                page.wait_for_timeout(9000)
            except Exception:
                pass

        # 验证码
        sms = page.evaluate("""()=>{
            const b=document.body.innerText;
            return b.includes('身份验证') && b.includes('验证码');
        }""")
        if sms and captcha:
            log(f"填验证码 {captcha}")
            try:
                page.locator('input[placeholder*="验证码"]').first.fill(captcha)
                page.wait_for_timeout(500)
                btn = page.get_by_text(re.compile(r'^\s*验\s*证\s*$')).last
                btn.click(timeout=6000)
                page.wait_for_timeout(12000)
            except Exception as e:
                log("验证码失败:", str(e)[:80])

        # 信任
        trust = page.evaluate("()=>document.body.innerText.includes('是否信任此浏览器')")
        if trust:
            log("点【信任】")
            try:
                page.get_by_text(re.compile(r'^\s*信\s*任\s*$')).last.click(timeout=6000)
                page.wait_for_timeout(10000)
            except Exception as e:
                log("信任失败:", str(e)[:80])

        ok = ("auth" not in page.url) or ("login" not in page.url)
        log("登录结果:", ok, page.url[:90])
        return ok

    def _solve_slider(self):
        """下载背景图+滑块图，OpenCV 求缺口 x（原图像素）"""
        info = self.page.evaluate("""()=>{
            const bg=document.querySelector('.yidun_bg-img');
            const pc=document.querySelector('.yidun_jigsaw') ||
                     document.querySelector('[class*=jigsaw]') ||
                     document.querySelector('[class*=slice]');
            if(!bg||!pc) return null;
            const rb=bg.getBoundingClientRect();
            return {bgSrc:bg.src, pcSrc:pc.src, nw:bg.naturalWidth,
                    dispW:rb.width, slX:0, slY:0};
        }""")
        if not info:
            log("找不到滑块元素")
            return None
        log(f"背景 {info['nw']}px 显示 {info['dispW']}px")

        imgs = self._js_call(SLIDER_JS, {"bgSrc": info["bgSrc"], "pieceSrc": info["pcSrc"]})
        bg_bytes = base64.b64decode(imgs["bg"])
        pc_bytes = base64.b64decode(imgs["piece"])

        try:
            import cv2, numpy as np
        except ImportError:
            log("缺 cv2，无法求解滑块")
            return None

        bg = cv2.imdecode(np.frombuffer(bg_bytes, np.uint8), cv2.IMREAD_COLOR)
        pc0 = cv2.imdecode(np.frombuffer(pc_bytes, np.uint8), cv2.IMREAD_UNCHANGED)
        if bg is None or pc0 is None:
            return None

        mask = None
        if pc0.ndim == 3 and pc0.shape[2] == 4:
            a = pc0[:, :, 3]
            ys, xs = np.where(a > 20)
            if len(ys) == 0:
                return None
            pc = pc0[ys.min():ys.max()+1, xs.min():xs.max()+1]
            mask = pc[:, :, 3]
            pc = pc[:, :, :3]
        else:
            pc = pc0

        votes = []
        for name, method in (("ccorr", cv2.TM_CCORR_NORMED), ("sqdiff", cv2.TM_SQDIFF_NORMED)):
            try:
                m = method
                res = cv2.matchTemplate(bg, pc, m, mask=mask) if mask is not None \
                      else cv2.matchTemplate(bg, pc, m)
                if m == cv2.TM_SQDIFF_NORMED:
                    mn, _, ml, _ = cv2.minMaxLoc(res)
                    votes.append({"x": int(ml[0]), "score": 1.0 - mn, "m": name})
                else:
                    _, mx, _, ml = cv2.minMaxLoc(res)
                    votes.append({"x": int(ml[0]), "score": mx, "m": name})
            except Exception:
                pass

        if not votes:
            return None
        votes.sort(key=lambda v: -v["score"])
        best = votes[0]
        log(f"缺口 x={best['x']} score={best['score']:.4f} ({best['m']})")
        scale = info["dispW"] / float(info["nw"] or info["dispW"])
        return {"gapX": best["x"], "dist": best["x"] * scale, "scale": scale}

    def _drag(self, gap):
        """模拟人类轨迹拖动滑块"""
        sl = self.page.evaluate("""()=>{
            const s=document.querySelector('.yidun_slider');
            if(!s) return null;
            const r=s.getBoundingClientRect();
            return {x:r.x+r.width/2, y:r.y+r.height/2};
        }""")
        if not sl:
            return
        import random
        x, y, dist = sl["x"], sl["y"], gap["dist"]
        self.page.mouse.move(x, y)
        self.page.wait_for_timeout(random.randint(150, 320))
        self.page.mouse.down()
        self.page.wait_for_timeout(random.randint(90, 170))
        steps = random.randint(38, 52)
        moved = 0.0
        for i in range(1, steps + 1):
            t = i / steps
            target = dist * (1 - (1 - t) ** 2.2)
            if target > moved:
                jy = random.uniform(-1, 1) if i % 4 == 0 else 0
                self.page.mouse.move(x + target, y + jy)
                moved = target
            self.page.wait_for_timeout(random.randint(8, 16) if t < 0.7 else random.randint(16, 32))
        ov = random.uniform(1.0, 3.0)
        self.page.mouse.move(x + dist + ov, y)
        self.page.wait_for_timeout(random.randint(50, 110))
        self.page.mouse.move(x + dist, y)
        self.page.wait_for_timeout(random.randint(150, 300))
        self.page.mouse.up()
        log(f"拖动 {dist:.1f}px 完成")

    def ensure_container(self):
        """拿容器 ID，没有就点新建"""
        def query():
            return self.page.evaluate("""async () => {
                const gc=(n)=>{const m=document.cookie.match(new RegExp('(?:^|;\\\\s*)'+n+'=([^;]*)'));return m?m[1]:'';};
                const H={'Accept':'application/json','X-Requested-With':'XMLHttpRequest','csrf':gc('hd-csrf')};
                const r=await fetch('https://devstation-svc.connect.huaweicloud.com/open-web-user/v1/sandbox/instances?scenario_label=AIShell2',{credentials:'include',headers:H});
                return await r.json();
            }""")

        api = query()
        insts = (api.get("result") or {}).get("content") or []
        if not insts:
            log("无容器，尝试创建")
            # 协议弹窗
            for _ in range(3):
                pos = self.page.evaluate("""()=>{
                    for(const e of document.querySelectorAll('button,a,div[role=button]')){
                        if((e.innerText||'').replace(/\\s/g,'')==='同意' && e.offsetParent!==null){
                            const b=e.getBoundingClientRect();
                            if(b.width>20&&b.height>10) return {x:Math.round(b.x+b.width/2),y:Math.round(b.y+b.height/2)};
                        }
                    }
                    return null;
                }""")
                if not pos:
                    break
                try:
                    self.page.evaluate("()=>document.querySelectorAll('input[type=checkbox]').forEach(c=>{if(!c.checked&&c.offsetParent!==null)c.click();})")
                except Exception:
                    pass
                self.page.mouse.click(pos["x"], pos["y"])
                self.page.wait_for_timeout(5000)

            try:
                b = self.page.locator('button[aria-label="在此目录新建AI Shell会话"]')
                if b.count() > 0:
                    b.first.click(timeout=10000)
                    log("已点新建会话")
                    self.page.wait_for_timeout(30000)
            except Exception as e:
                log("新建失败:", str(e)[:80])

            api = query()
            insts = (api.get("result") or {}).get("content") or []

        if not insts:
            log("❌ 仍无容器")
            return None

        c = insts[0]
        self.cid = c["instance_id"]
        log(f"✅ 容器 {self.cid} {c.get('cores')}C{c.get('memory')}G {c.get('arch')} "
            f"timeout={c.get('timeout')}min")
        return self.cid

    def run(self, command, timeout_ms=150000, retry=2):
        """在容器里执行命令，返回输出字符串"""
        if not self.cid:
            raise RuntimeError("先调 ensure_container()")

        ws_url = f"wss://5173-{self.cid}.workspace.developer.huaweicloud.com/acp/ws"

        # 确保 workspace 子域 cookie 存在（访问一次再回主站）
        try:
            self.page.goto(f"https://5173-{self.cid}.workspace.developer.huaweicloud.com/aishell",
                           wait_until="domcontentloaded", timeout=60000)
            self.page.wait_for_timeout(7000)
            self.page.goto(self.BASE, wait_until="domcontentloaded", timeout=60000)
            self.page.wait_for_timeout(7000)
        except Exception as e:
            log("预热失败:", str(e)[:80])

        last = None
        for attempt in range(1, retry + 1):
            log(f"执行(第{attempt}次): {command[:70]}")
            try:
                r = self._js_call(ACP_JS, {"wsUrl": ws_url, "command": command,
                                           "timeoutMs": timeout_ms},
                                  timeout=timeout_ms + 30000)
            except Exception as e:
                log("执行异常:", str(e)[:150])
                last = {"err": str(e)[:200], "outputs": []}
                continue

            if not r:
                last = {"err": "no_result", "outputs": []}
                continue
            last = r
            # 打印 JS 内部日志帮助诊断
            logs = r.get("logs") or []
            log(f"  JS日志 {len(logs)} 条:")
            for lg in logs[:15]:
                log(f"    [{lg.get('dir')}] {str(lg.get('d') or lg.get('method') or '')[:150]}")
            if r.get("ok") and r.get("outputs"):
                outs = r["outputs"]
                log(f"✅ 成功，输出 {len(outs)} 条，toolCall={r.get('toolCall')}")
                return "\n".join(outs)
            log(f"失败: err={r.get('err')} detail={r.get('errDetail')} outputs={len(r.get('outputs') or [])} finish={r.get('finishReason')}")

        return (last or {}).get("outputs") and "\n".join(last["outputs"]) or ""

    def close(self):
        try:
            if self.browser:
                self.browser.close()
        except Exception:
            pass
        try:
            if self.pw:
                self.pw.stop()
        except Exception:
            pass


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "echo HW_OK && uname -a"
    raw = os.environ.get("HW_COOKIES_JSON", "")
    acct = os.environ.get("HW_ACCOUNT", "")
    pwd = os.environ.get("HW_PASSWORD", "")
    cap = os.environ.get("HW_CAPTCHA", "")

    if not raw:
        log("ERROR: HW_COOKIES_JSON 为空")
        sys.exit(1)

    ds = HwDevSpace(raw).start()
    try:
        if not ds.login(acct, pwd, cap):
            log("❌ 登录失败")
            sys.exit(2)
        cid = ds.ensure_container()
        if not cid:
            sys.exit(3)
        out = ds.run(cmd)
        print("\n===== 执行结果 =====")
        print(out)
        print("=====================")
        with open("hw-exec-out.json", "w", encoding="utf-8") as f:
            json.dump({"container_id": cid, "command": cmd, "output": out}, f,
                      ensure_ascii=False, indent=2)
    finally:
        ds.close()


if __name__ == "__main__":
    main()
