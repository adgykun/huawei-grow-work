#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
华为云登录 - 易盾滑块破解（模板匹配，免费）
1. 填账号密码 → 触发滑块
2. 抓背景图 + 滑块小图
3. cv2.matchTemplate 精确算缺口
4. 真实轨迹拖动
5. 成功则回写 cookie，顺带建容器跑命令
"""
import os, json, base64, random, re, urllib.request

def log(*a): print("[HW]", *a, flush=True)


def write_secret(token, repo, name, value):
    import nacl.bindings as nb
    from nacl.public import PublicKey
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/actions/secrets/public-key",
        headers={"Authorization": f"Bearer {token}", "Accept":"application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        pk = json.loads(r.read().decode())
    pubkey = bytes(PublicKey(base64.b64decode(pk['key'])))
    sealed = nb.crypto_box_seal(value.encode(), pubkey)
    body = json.dumps({"encrypted_value": base64.b64encode(sealed).decode(), "key_id": pk['key_id']}).encode()
    req = urllib.request.Request(f"https://api.github.com/repos/{repo}/actions/secrets/{name}",
        data=body, method="PUT",
        headers={"Authorization": f"Bearer {token}", "Accept":"application/vnd.github+json","Content-Type":"application/json"})
    with urllib.request.urlopen(req, timeout=30) as r:
        log(f"回写 {name}: HTTP {r.status}")


def solve_gap(bg_bytes, piece_bytes):
    """模板匹配求缺口。返回 (dict) 或 None。带多方法投票 + 置信度门槛。"""
    import cv2, numpy as np
    bg = cv2.imdecode(np.frombuffer(bg_bytes, np.uint8), cv2.IMREAD_COLOR)
    pc0 = cv2.imdecode(np.frombuffer(piece_bytes, np.uint8), cv2.IMREAD_UNCHANGED)
    if bg is None or pc0 is None:
        return None

    mask = None
    if pc0.ndim == 3 and pc0.shape[2] == 4:
        alpha = pc0[:, :, 3]
        ys, xs = np.where(alpha > 20)
        if len(ys) == 0:
            return None
        pc = pc0[ys.min():ys.max()+1, xs.min():xs.max()+1]
        mask = pc[:, :, 3]
        pc = pc[:, :, :3]
    else:
        pc = pc0

    if pc.shape[0] > bg.shape[0] or pc.shape[1] > bg.shape[1]:
        return None

    votes = {}
    # 方法1: 彩色 CCORR + mask
    try:
        r = cv2.matchTemplate(bg, pc, cv2.TM_CCORR_NORMED, mask=mask) if mask is not None \
            else cv2.matchTemplate(bg, pc, cv2.TM_CCORR_NORMED)
        _, mx, _, ml = cv2.minMaxLoc(r)
        votes["ccorr"] = {"x": int(ml[0]), "y": int(ml[1]), "score": float(mx)}
    except Exception as e:
        log("  ccorr 失败:", str(e)[:60])

    # 方法2: 灰度 CCORR + mask
    try:
        bg_g = cv2.cvtColor(bg, cv2.COLOR_BGR2GRAY)
        pc_g = cv2.cvtColor(pc, cv2.COLOR_BGR2GRAY)
        r = cv2.matchTemplate(bg_g, pc_g, cv2.TM_CCORR_NORMED, mask=mask) if mask is not None \
            else cv2.matchTemplate(bg_g, pc_g, cv2.TM_CCORR_NORMED)
        _, mx, _, ml = cv2.minMaxLoc(r)
        votes["gray"] = {"x": int(ml[0]), "y": int(ml[1]), "score": float(mx)}
    except Exception as e:
        log("  gray 失败:", str(e)[:60])

    # 方法3: 灰度 SQDIFF（越小越好，转成 1-val 便于比较）
    try:
        r = cv2.matchTemplate(bg_g, pc_g, cv2.TM_SQDIFF_NORMED, mask=mask) if mask is not None \
            else cv2.matchTemplate(bg_g, pc_g, cv2.TM_SQDIFF_NORMED)
        mn, _, ml, _ = cv2.minMaxLoc(r)
        votes["sqdiff"] = {"x": int(ml[0]), "y": int(ml[1]), "score": 1.0 - float(mn)}
    except Exception as e:
        log("  sqdiff 失败:", str(e)[:60])

    if not votes:
        return None

    # 投票：x 相近（±12）的方法归为一组，取组内最高分
    groups = []
    for name, v in votes.items():
        placed = False
        for g in groups:
            if abs(g["x"] - v["x"]) <= 12:
                g["members"].append(name)
                if v["score"] > g["score"]:
                    g["x"], g["y"], g["score"] = v["x"], v["y"], v["score"]
                placed = True
                break
        if not placed:
            groups.append({"x": v["x"], "y": v["y"], "score": v["score"], "members": [name]})

    groups.sort(key=lambda g: (-len(g["members"]), -g["score"]))
    best = groups[0]
    log(f"  投票结果: {json.dumps(groups, ensure_ascii=False)}")

    # 置信度门槛：至少 2 个方法同意，或单方法分数 > 0.90
    agree = len(best["members"])
    if agree < 2 and best["score"] < 0.90:
        log(f"  置信度不足（同意 {agree}，分数 {best['score']:.3f}）")
        return None

    return {"x": best["x"], "y": best["y"], "score": round(best["score"], 4),
            "agree": agree, "members": best["members"],
            "pw": pc.shape[1], "ph": pc.shape[0]}


def human_drag(page, sx, sy, dist):
    page.mouse.move(sx, sy)
    page.wait_for_timeout(random.randint(150, 320))
    page.mouse.down()
    page.wait_for_timeout(random.randint(90, 170))
    steps = random.randint(38, 52)
    moved = 0.0
    for i in range(1, steps + 1):
        t = i / steps
        ease = 1 - (1 - t) ** 2.2
        target = dist * ease
        d = target - moved
        if d > 0:
            jy = random.uniform(-1.0, 1.0) if i % 4 == 0 else 0
            page.mouse.move(sx + target, sy + jy)
            moved = target
        page.wait_for_timeout(random.randint(8, 16) if t < 0.7 else random.randint(16, 32))
    ov = random.uniform(1.0, 3.0)
    page.mouse.move(sx + dist + ov, sy)
    page.wait_for_timeout(random.randint(50, 110))
    page.mouse.move(sx + dist, sy)
    page.wait_for_timeout(random.randint(150, 300))
    page.mouse.up()


def main():
    # Patchright = Playwright 的 stealth 补丁版，drop-in 替换
    try:
        from patchright.sync_api import sync_playwright
        log("使用 Patchright（stealth 版）")
        USE_PATCHRIGHT = True
    except ImportError:
        from playwright.sync_api import sync_playwright
        log("WARNING: patchright 未安装，退回普通 playwright")
        USE_PATCHRIGHT = False

    repo = "adgykun/huawei-grow-work"
    raw_b64 = os.environ.get("HW_COOKIES_JSON", "")
    pat = os.environ.get("GH_PAT", "")
    acct = os.environ.get("HW_ACCOUNT", "")
    pwd = os.environ.get("HW_PASSWORD", "")
    cookie_list = []
    if raw_b64:
        # 兼容两种格式：base64 编码的 JSON，或直接是 JSON 明文
        s = raw_b64.strip()
        if s.startswith('[') or s.startswith('{'):
            try:
                cookie_list = json.loads(s)
                log(f"cookie 直接 JSON 解析成功")
            except Exception as e:
                log("JSON 解析失败:", str(e)[:80])
        else:
            try:
                cookie_list = json.loads(base64.b64decode(s).decode())
                log(f"cookie base64 解码成功")
            except Exception as e:
                log("base64 解码失败:", str(e)[:80])

    results = {"attempts": [], "stealth": USE_PATCHRIGHT}
    with sync_playwright() as p:
        if USE_PATCHRIGHT:
            # Patchright 用自带的 stealth chromium，不加 --disable-blink-features 等可疑参数
            browser = p.chromium.launch(headless=True, args=["--no-sandbox", "--disable-dev-shm-usage"])
        else:
            browser = p.chromium.launch(headless=True, args=[
                "--no-sandbox", "--disable-blink-features=AutomationControlled", "--disable-dev-shm-usage"])
        ctx = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            viewport={"width": 1440, "height": 900}, locale="zh-CN")
        if not USE_PATCHRIGHT:
            # 仅普通 playwright 才手动注入（patchright 已在源码层修补，别画蛇添足）
            ctx.add_init_script("""
                Object.defineProperty(navigator,'webdriver',{get:()=>undefined});
                window.chrome={runtime:{}};
                Object.defineProperty(navigator,'plugins',{get:()=>[1,2,3,4,5]});
                Object.defineProperty(navigator,'languages',{get:()=>['zh-CN','zh','en']});
            """)
        if cookie_list:
            ctx.add_cookies(cookie_list)
        page = ctx.new_page()
        page.goto("https://devstation.developer.huaweicloud.com/aidevspace", wait_until="domcontentloaded", timeout=90000)
        page.wait_for_timeout(10000)
        log("URL1:", page.url[:110])

        for attempt in range(1, 9):
            log(f"===== 尝试 {attempt} =====")
            if "auth" in page.url and "login" in page.url:
                try:
                    page.locator('input[name="userAccount"]').wait_for(state="visible", timeout=20000)
                    page.locator('input[name="userAccount"]').fill(acct)
                    page.locator('input[placeholder="密码"]').fill(pwd)
                    page.wait_for_timeout(500)
                    page.mouse.click(720, 496)
                    page.wait_for_timeout(7000)
                except Exception as e:
                    log("填表:", str(e)[:90])

            try:
                page.locator('.yidun_bg-img').wait_for(state="visible", timeout=12000)
            except Exception:
                if "auth" not in page.url or "login" not in page.url:
                    log("✅ 已登录")
                    results["attempts"].append({"try": attempt, "r": "logged_in"})
                    break
                # 无滑块但在登录页：可能是表单重置了，重新填表提交
                log("无滑块，尝试重新填表提交")
                try:
                    page.locator('input[name="userAccount"]').wait_for(state="visible", timeout=8000)
                    page.locator('input[name="userAccount"]').fill(acct)
                    page.locator('input[placeholder="密码"]').fill(pwd)
                    page.wait_for_timeout(500)
                    page.mouse.click(720, 496)
                    page.wait_for_timeout(9000)
                    log("提交后 URL:", page.url[:110])
                    if "auth" not in page.url or "login" not in page.url:
                        log("✅ 登录成功")
                        break
                except Exception as e:
                    log("重填:", str(e)[:80])
                continue

            # 抓图元素
            imgs = page.evaluate("""() => {
                const out=[];
                document.querySelectorAll('img').forEach(i=>{
                    const r=i.getBoundingClientRect();
                    out.push({src:i.src, cls:(typeof i.className==='string'?i.className:''),
                              nw:i.naturalWidth, nh:i.naturalHeight,
                              x:Math.round(r.x),y:Math.round(r.y),w:Math.round(r.width),h:Math.round(r.height)});
                });
                return out;
            }""")
            bg_el = next((i for i in imgs if 'bg-img' in (i['cls'] or '').lower()), None)
            pc_el = next((i for i in imgs if any(k in (i['cls'] or '').lower() for k in ('jigsaw','slice','block','piece'))) , None)
            if not pc_el:
                pc_el = next((i for i in imgs if i is not bg_el and 30 <= i['nw'] <= 120 and 30 <= i['nh'] <= 200 and i['src'] != (bg_el or {}).get('src')), None)

            if not bg_el or not pc_el:
                log("找不到背景图/滑块图")
                results["attempts"].append({"try": attempt, "r": "img_not_found",
                                            "imgs": [(i['cls'], i['nw'], i['nh']) for i in imgs]})
                page.reload(wait_until="domcontentloaded"); page.wait_for_timeout(6000); continue

            log(f"bg: {bg_el['nw']}x{bg_el['nh']} disp={bg_el['w']}x{bg_el['h']}")
            log(f"piece: {pc_el['nw']}x{pc_el['nh']} cls={pc_el['cls']}")

            def fetch(u):
                return bytes(page.evaluate("""async(u)=>{const r=await fetch(u);const b=await r.arrayBuffer();return Array.from(new Uint8Array(b));}""", u))

            bg_bytes = fetch(bg_el['src'])
            pc_bytes = fetch(pc_el['src'])
            t0 = time.time() if False else None

            sol = solve_gap(bg_bytes, pc_bytes)
            log("匹配结果:", json.dumps(sol) if sol else "None")
            if not sol:
                results["attempts"].append({"try": attempt, "r": "match_fail"})
                page.reload(wait_until="domcontentloaded"); page.wait_for_timeout(6000); continue

            # 坐标换算
            scale = bg_el['w'] / float(bg_el['nw'] or bg_el['w'])
            # 易盾：拖动距离 = 缺口 x（显示坐标系）
            bg_offset = bg_el['x'] - (pc_el['x'] + pc_el['w'] / 2)  # 小图相对背景的起始偏移
            drag_x = sol['x'] * scale
            # 滑块起始中心
            sl = page.evaluate("""()=>{const s=document.querySelector('.yidun_slider');if(!s)return null;const r=s.getBoundingClientRect();return {x:r.x+w/2,y:r.y+r.height/2,w:r.width,h:r.height,x0:r.x,y0:r.y};}""".replace("r.x+w/2", "r.x+r.width/2"))
            if not sl:
                results["attempts"].append({"try": attempt, "r": "no_slider_el"})
                continue
            sx = sl['x']; sy = sl['y']
            log(f"缩放={scale:.3f} 缺口x={sol['x']} → 拖 {drag_x:.1f}px, 滑块中心({sx:.0f},{sy:.0f})")

            human_drag(page, sx, sy, drag_x)
            page.wait_for_timeout(5000)

            # 判断滑块是否消失（消失=通过，不管表单是否重置）
            slider_gone = page.evaluate("""()=>{
                const bg = document.querySelector('.yidun_bg-img');
                const box = document.querySelector('.yidun_popup, .yidun_modal, [class*=captcha]');
                const body = document.body.innerText;
                return {
                    hasBg: !!bg,
                    hasPopup: !!box && box.offsetParent !== null,
                    hasText: body.includes('向右拖动滑块')
                };
            }""")
            log(f"滑块状态: {json.dumps(slider_gone, ensure_ascii=False)}")

            url_ok = ("auth" not in page.url) or ("login" not in page.url)
            passed = url_ok or (not slider_gone["hasText"])

            results["attempts"].append({"try": attempt, "sol": sol, "drag": round(drag_x, 1),
                                        "url_ok": url_ok, "slider_state": slider_gone,
                                        "passed": passed})
            log(f"结果 passed={passed} (url_ok={url_ok}, 滑块text={slider_gone['hasText']})")

            if passed:
                # 滑块过了，但表单可能被重置 → 重新填表提交
                page.wait_for_timeout(2000)
                if "auth" in page.url and "login" in page.url:
                    log("滑块已过，表单被重置 → 重新填账号密码")
                    try:
                        page.locator('input[name="userAccount"]').wait_for(state="visible", timeout=15000)
                        page.locator('input[name="userAccount"]').fill(acct)
                        page.locator('input[placeholder="密码"]').fill(pwd)
                        page.wait_for_timeout(600)
                        page.mouse.click(720, 496)
                        page.wait_for_timeout(12000)
                        log("二次提交后 URL:", page.url[:110])
                    except Exception as e:
                        log("二次填表:", str(e)[:90])
                # 再判一次
                if "auth" not in page.url or "login" not in page.url:
                    log("✅ 登录成功")
                    break
                # 可能又弹滑块，继续循环
                body2 = page.inner_text("body")
                if "向右拖动滑块" in body2:
                    log("又弹滑块，继续破")
                    continue

                # 检查是否到了短信验证码
                need_sms = page.evaluate("""()=>{
                    const body = document.body.innerText;
                    return {
                        sms: body.includes('验证码') && (body.includes('身份验证') || body.includes('获取验证码')),
                        hasInput: !!document.querySelector('input[placeholder*="验证码"], input[placeholder*="短信"]'),
                        text: body.slice(-300)
                    };
                }""")
                log(f"验证码检测: {json.dumps({k:v for k,v in need_sms.items() if k!='text'}, ensure_ascii=False)}")

                if need_sms["sms"] and need_sms["hasInput"]:
                    captcha = os.environ.get("HW_CAPTCHA", "").strip()
                    if not captcha:
                        log("⚠️ 到了短信验证码环节，但没提供 HW_CAPTCHA")
                        # 点"获取验证码"让它发出去
                        try:
                            btn = page.locator('text=获取验证码').first
                            if btn.count() > 0:
                                btn.click(timeout=5000)
                                log("已点【获取验证码】，请查收短信，然后带 captcha 重新触发")
                        except Exception as e:
                            log("点获取验证码失败:", str(e)[:80])
                        results["need_sms_captcha"] = True
                        break
                    else:
                        log(f"填入验证码 {captcha}")
                        try:
                            inp = page.locator('input[placeholder*="验证码"], input[placeholder*="短信"]').first
                            inp.fill(captcha)
                            page.wait_for_timeout(600)
                            # 点验证按钮：文字是"验 证"（带空格），用多种方式找
                            clicked = False
                            # 方式1: 按文本正则（容忍空格）
                            try:
                                btn = page.get_by_text(re.compile(r'^\s*验\s*证\s*$')).last
                                if btn.count() > 0:
                                    btn.click(timeout=6000)
                                    clicked = True
                                    log("点击了 验证（正则匹配）")
                            except Exception as e:
                                log("正则点击失败:", str(e)[:60])
                            # 方式2: 遍历所有可见按钮/div
                            if not clicked:
                                try:
                                    r = page.evaluate("""()=>{
                                        const els=[...document.querySelectorAll('button,div[role=button],a,span')];
                                        for(const e of els){
                                            const t=(e.innerText||'').replace(/\\s/g,'');
                                            if(t==='验证' && e.offsetParent!==null){
                                                const b=e.getBoundingClientRect();
                                                if(b.width>20&&b.height>10) return {x:Math.round(b.x+b.width/2),y:Math.round(b.y+b.height/2)};
                                            }
                                        }
                                        return null;
                                    }""")
                                    if r:
                                        page.mouse.click(r['x'], r['y'])
                                        clicked = True
                                        log(f"坐标点击验证 ({r['x']},{r['y']})")
                                except Exception as e:
                                    log("坐标点击失败:", str(e)[:60])
                            # 方式3: 回车提交
                            if not clicked:
                                inp.press("Enter")
                                log("回车提交")
                            log("已提交验证码")
                            page.wait_for_timeout(12000)
                            log("验证后 URL:", page.url[:110])

                            # ★ 关键：可能弹出"是否信任此浏览器？" → 点【信任】
                            trust = page.evaluate("""()=>{
                                const body = document.body.innerText;
                                return {
                                    hasTrust: body.includes('是否信任此浏览器') || body.includes('信任此浏览器'),
                                    bodyTail: body.slice(-400)
                                };
                            }""")
                            log(f"信任弹窗检测: hasTrust={trust['hasTrust']}")
                            if trust["hasTrust"]:
                                clicked = False
                                # 正则匹配"信 任"（容忍空格）
                                try:
                                    btn = page.get_by_text(re.compile(r'^\s*信\s*任\s*$')).last
                                    if btn.count() > 0:
                                        btn.click(timeout=6000)
                                        clicked = True
                                        log("✅ 点击了【信任】（正则）")
                                except Exception as e:
                                    log("正则信任失败:", str(e)[:60])
                                if not clicked:
                                    try:
                                        r = page.evaluate("""()=>{
                                            const els=[...document.querySelectorAll('button,div[role=button],a,span')];
                                            for(const e of els){
                                                const t=(e.innerText||'').replace(/\\s/g,'');
                                                if(t==='信任' && e.offsetParent!==null){
                                                    const b=e.getBoundingClientRect();
                                                    if(b.width>20&&b.height>10) return {x:Math.round(b.x+b.width/2),y:Math.round(b.y+b.height/2)};
                                                }
                                            }
                                            return null;
                                        }""")
                                        if r:
                                            page.mouse.click(r['x'], r['y'])
                                            clicked = True
                                            log(f"坐标点击信任 ({r['x']},{r['y']})")
                                    except Exception as e:
                                        log("坐标信任失败:", str(e)[:60])
                                page.wait_for_timeout(12000)
                                log("信任后 URL:", page.url[:110])
                        except Exception as e:
                            log("填验证码失败:", str(e)[:100])

                # 最终判断
                if "auth" not in page.url or "login" not in page.url:
                    log("✅ 登录成功")
                    break
                log("仍在登录页")
                results["need_captcha"] = True
                break
            else:
                # 真失败，刷新换图
                try:
                    page.reload(wait_until="domcontentloaded")
                    page.wait_for_timeout(6000)
                except Exception:
                    pass

        final = page.url
        results["final_url"] = final
        results["logged_in"] = ("auth" not in final) or ("login" not in final)

        if results["logged_in"]:
            log("✅ 登录成功，回写 cookie")
            nc = ctx.cookies()
            # ★ 保存所有华为相关 cookie（不再用名字白名单，避免漏掉 session）
            sel = []
            seen = set()
            for c in nc:
                dom = c['domain']
                if 'huawei' not in dom:
                    continue
                k = (c['name'], dom, c.get('path', '/'))
                if k in seen:
                    continue
                seen.add(k)
                sel.append({"name": c['name'], "value": c['value'], "domain": dom,
                            "path": c.get('path', '/'), "secure": c.get('secure', False),
                            "httpOnly": c.get('httpOnly', False),
                            "expires": c.get('expires', -1)})
            log(f"待回写 cookie {len(sel)} 项（全量）")
            # 打印关键项确认
            for c in sel:
                if c['name'] in ('SessionID', 'SID', 'cbc-sid', 'koocdp_sid'):
                    log(f"  {c['name']} @ {c['domain']} len={len(c['value'])}")
            if pat and sel:
                write_secret(pat, repo, "HW_COOKIES_JSON", json.dumps(sel, ensure_ascii=False))
                results["cookies_written"] = len(sel)

            # 建容器跑命令
            try:
                log("=== 开始建 AI Shell 会话（容器）===")
                if "aidevspace" not in page.url:
                    page.goto("https://devstation.developer.huaweicloud.com/aidevspace",
                              wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(15000)
                log("当前 URL:", page.url[:110])
                page.wait_for_timeout(3000)

                # ① 处理"立即开通 / 同意协议"弹窗
                for round_i in range(3):
                    try:
                        r = page.evaluate("""()=>{
                            const body = document.body.innerText;
                            const btns = [...document.querySelectorAll('button,a,div[role=button]')];
                            const out = {needOpen:false, needAgree:false, openPos:null, agreePos:null};
                            for(const e of btns){
                                const t=(e.innerText||'').replace(/\\s/g,'');
                                if(e.offsetParent===null) continue;
                                const b=e.getBoundingClientRect();
                                if(b.width<20||b.height<10) continue;
                                if(t==='立即开通' && !out.openPos) out.openPos={x:Math.round(b.x+b.width/2),y:Math.round(b.y+b.height/2)};
                                if(t==='同意' && !out.agreePos) out.agreePos={x:Math.round(b.x+b.width/2),y:Math.round(b.y+b.height/2)};
                            }
                            out.needOpen = !!out.openPos;
                            out.needAgree = !!out.agreePos;
                            out.bodyHas = body.slice(-200);
                            return out;
                        }""")
                        log(f"  弹窗检测 第{round_i+1}轮: needOpen={r['needOpen']} needAgree={r['needAgree']}")

                        # 先勾协议复选框
                        try:
                            page.evaluate("""()=>{
                                document.querySelectorAll('input[type=checkbox]').forEach(c=>{
                                    if(!c.checked && c.offsetParent!==null) c.click();
                                });
                            }""")
                        except Exception:
                            pass

                        if r["needAgree"]:
                            page.mouse.click(r["agreePos"]["x"], r["agreePos"]["y"])
                            log("  已点【同意】")
                            page.wait_for_timeout(5000)
                            continue
                        if r["needOpen"]:
                            page.mouse.click(r["openPos"]["x"], r["openPos"]["y"])
                            log("  已点【立即开通】")
                            page.wait_for_timeout(8000)
                            continue
                        if not r["needOpen"] and not r["needAgree"]:
                            break
                    except Exception as e:
                        log("  弹窗处理异常:", str(e)[:80])
                        break

                page.wait_for_timeout(5000)

                # ② 找新建会话按钮（多策略）
                b = page.locator('button[aria-label="在此目录新建AI Shell会话"]')
                if b.count() == 0:
                    log("  未找到，尝试展开资源管理器/滚动")
                    try:
                        # 关闭公告弹窗
                        for sel in ['button[aria-label="Close"]', 'button:has-text("Close")']:
                            cl = page.locator(sel)
                            if cl.count() > 0:
                                cl.first.click(timeout=3000)
                                break
                    except Exception:
                        pass
                    # 页面滚动找按钮
                    page.mouse.wheel(0, 400)
                    page.wait_for_timeout(1500)
                    b = page.locator('button[aria-label="在此目录新建AI Shell会话"]')

                # 还是找不到 → 用 API 直接查/建实例
                if b.count() == 0:
                    log("  按钮不存在，改用 API 检查沙箱实例")
                    api_r = page.evaluate("""async () => {
                        const gc = (n) => { const m=document.cookie.match(new RegExp('(?:^|;\\\\s*)'+n+'=([^;]*)')); return m?m[1]:''; };
                        const H = {'Accept':'application/json','X-Requested-With':'XMLHttpRequest','csrf':gc('hd-csrf')};
                        try {
                            const r = await fetch('https://devstation-svc.connect.huaweicloud.com/open-web-user/v1/sandbox/instances?scenario_label=AIShell2',{credentials:'include',headers:H});
                            return await r.json();
                        } catch(e) { return {err: String(e)}; }
                    }""")
                    log(f"  实例查询: {json.dumps(api_r, ensure_ascii=False)[:400]}")
                    results["instances"] = api_r
                    insts = (api_r.get("result") or {}).get("content") or []
                    if insts:
                        results["container_id"] = insts[0].get("instance_id")
                        results["container_info"] = {k: insts[0].get(k) for k in
                            ("instance_id","name","cores","memory","arch","timeout")}
                        log(f"  ✅ 容器存在: {insts[0].get('instance_id')} "
                            f"{insts[0].get('cores')}C{insts[0].get('memory')}G {insts[0].get('arch')}")
                        results["session_created"] = True
                if b.count() == 0:
                    # 可能右侧面板没展开，先点"新建"
                    try:
                        nb = page.locator('button[aria-label="新建"]')
                        if nb.count() > 0:
                            nb.first.click(timeout=5000)
                            page.wait_for_timeout(3000)
                    except Exception:
                        pass
                    b = page.locator('button[aria-label="在此目录新建AI Shell会话"]')

                if b.count() > 0:
                    log("点击新建会话...")
                    b.first.click(timeout=15000)
                    page.wait_for_timeout(25000)
                    results["session_created"] = True
                    log("会话已建，URL:", page.url[:110])

                    # 发命令
                    cmd = "echo HW_ACTIONS_OK && uname -m && head -2 /etc/os-release"
                    sent = False
                    for sel in ['textarea', '[contenteditable="true"]']:
                        loc = page.locator(sel)
                        n = loc.count()
                        log(f"  {sel} 找到 {n} 个")
                        for i in range(n):
                            try:
                                if loc.nth(i).is_visible():
                                    loc.nth(i).fill(cmd)
                                    page.wait_for_timeout(800)
                                    loc.nth(i).press("Enter")
                                    log(f"✅ 已发命令到 {sel}#{i}")
                                    sent = True
                                    break
                            except Exception as e:
                                log(f"  填写 {sel}#{i} 失败:", str(e)[:60])
                        if sent:
                            break
                    results["cmd_sent"] = sent

                    if sent:
                        page.wait_for_timeout(28000)
                        body = page.inner_text("body")
                        results["has_output"] = "HW_ACTIONS_OK" in body
                        log(f"页面含命令输出: {results['has_output']}")
                        results["body_tail"] = body[-600:]
                else:
                    log("找不到新建会话按钮")
                    # dump 现有按钮
                    btns = page.evaluate("""()=>[...document.querySelectorAll('button')].map(b=>(b.getAttribute('aria-label')||b.innerText||'').slice(0,30)).filter(Boolean).slice(0,30)""")
                    results["buttons"] = btns
            except Exception as e:
                log("建容器异常:", str(e)[:150])
                results["task_err"] = str(e)[:200]
        else:
            page.screenshot(path="/tmp/slider-fail.png", full_page=True)

        page.screenshot(path="/tmp/final.png", full_page=True)
        browser.close()

    with open("hw-result.json", "w", encoding="utf-8") as f:
        json.dump(results, f, ensure_ascii=False, indent=2)
    print(json.dumps(results, ensure_ascii=False, indent=2)[:2500])


if __name__ == "__main__":
    main()
