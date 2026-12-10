#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
易盾滑块 - 模板匹配方案（免费）
关键：页面上除了 yidun_bg-img（背景），还有 yidun_jigsaw / yidun_slice（滑块小图）
用 cv2.matchTemplate(背景, 小图) 精确找缺口位置
"""
import os, json, base64, io, urllib.request

def log(*a): print("[HW]", *a, flush=True)

def main():
    from playwright.sync_api import sync_playwright

    raw_b64 = os.environ.get("HW_COOKIES_JSON", "")
    cookie_list = json.loads(base64.b64decode(raw_b64).decode()) if raw_b64 else []
    acct = os.environ.get("HW_ACCOUNT", "")
    pwd = os.environ.get("HW_PASSWORD", "")

    out = {}
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox","--disable-blink-features=AutomationControlled","--disable-dev-shm-usage"])
        ctx = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            viewport={"width":1440,"height":900}, locale="zh-CN")
        ctx.add_init_script("""
            Object.defineProperty(navigator,'webdriver',{get:()=>undefined});
            window.chrome={runtime:{}};
            Object.defineProperty(navigator,'plugins',{get:()=>[1,2,3,4,5]});
            Object.defineProperty(navigator,'languages',{get:()=>['zh-CN','zh','en']});
        """)
        if cookie_list: ctx.add_cookies(cookie_list)
        page = ctx.new_page()

        page.goto("https://devstation.developer.huaweicloud.com/aidevspace", wait_until="domcontentloaded", timeout=90000)
        page.wait_for_timeout(10000)
        log("URL1:", page.url[:110])

        # 登录触发滑块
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

        # 等滑块
        try:
            page.locator('.yidun_bg-img').wait_for(state="visible", timeout=15000)
            log("滑块已出现")
        except Exception:
            log("没等到滑块，URL:", page.url[:110])
            out["error"] = "no_slider"
            browser.close()
            with open("slider-result.json","w",encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False, indent=2)
            return

        # ★ 抓所有 img（不限尺寸）+ 所有带 background-image 的元素
        all_imgs = page.evaluate("""() => {
            const out = [];
            document.querySelectorAll('img').forEach(i => {
                const r = i.getBoundingClientRect();
                out.push({
                    tag: 'img', src: i.src, cls: (typeof i.className==='string'?i.className:''),
                    id: i.id, nw: i.naturalWidth, nh: i.naturalHeight,
                    x: Math.round(r.x), y: Math.round(r.y),
                    w: Math.round(r.width), h: Math.round(r.height),
                    visible: r.width>0 && r.height>0
                });
            });
            document.querySelectorAll('div,span,canvas').forEach(e => {
                const bg = getComputedStyle(e).backgroundImage;
                if (bg && bg !== 'none' && bg.includes('url(')) {
                    const r = e.getBoundingClientRect();
                    out.push({
                        tag: e.tagName, src: bg.replace(/^url\\(["']?/,'').replace(/["']?\\)$/,''),
                        cls: (typeof e.className==='string'?e.className:''),
                        id: e.id, nw: 0, nh: 0,
                        x: Math.round(r.x), y: Math.round(r.y),
                        w: Math.round(r.width), h: Math.round(r.height),
                        visible: r.width>0 && r.height>0, viaBg: true
                    });
                }
            });
            return out;
        }""")
        log(f"共 {len(all_imgs)} 个图像元素")
        for im in all_imgs:
            log(f"  [{im['tag']}] cls={im['cls'][:35]:35s} {im['nw']}x{im['nh']} disp={im['w']}x{im['h']} @({im['x']},{im['y']}) {im['src'][:70]}")
        out["all_imgs"] = all_imgs

        # 识别背景图和滑块图
        bg_url = None; piece_url = None
        for im in all_imgs:
            c = (im.get("cls") or "").lower()
            if "bg-img" in c or "bg_img" in c:
                bg_url = im["src"]
            elif any(k in c for k in ("jigsaw","slice","block","piece","slider-img","yidun_slider__img")):
                piece_url = im["src"]
        # 兜底：按尺寸猜（背景 260x130 左右，滑块 40-70 宽）
        if not bg_url:
            for im in all_imgs:
                if im["nw"] >= 280 and im["nh"] >= 140:
                    bg_url = im["src"]; break
        if not piece_url:
            for im in all_imgs:
                if 30 <= im["nw"] <= 120 and 30 <= im["nh"] <= 120 and im["src"] != bg_url:
                    piece_url = im["src"]; break

        log(f"\n背景图: {bg_url}")
        log(f"滑块图: {piece_url}")
        out["bg_url"] = bg_url
        out["piece_url"] = piece_url

        # 下载两张图
        def fetch(url):
            if not url: return None
            try:
                return bytes(page.evaluate("""async(u)=>{const r=await fetch(u);const b=await r.arrayBuffer();return Array.from(new Uint8Array(b));}""", url))
            except Exception as e:
                log("fetch失败:", str(e)[:60]); return None

        bg_bytes = fetch(bg_url)
        piece_bytes = fetch(piece_url)
        out["bg_len"] = len(bg_bytes) if bg_bytes else 0
        out["piece_len"] = len(piece_bytes) if piece_bytes else 0

        if bg_bytes:
            open("/tmp/bg.jpg","wb").write(bg_bytes)
        if piece_bytes:
            open("/tmp/piece.png","wb").write(piece_bytes)

        # ★ 模板匹配
        if bg_bytes and piece_bytes:
            try:
                import cv2, numpy as np
                bg = cv2.imdecode(np.frombuffer(bg_bytes, np.uint8), cv2.IMREAD_COLOR)
                pc = cv2.imdecode(np.frombuffer(piece_bytes, np.uint8), cv2.IMREAD_UNCHANGED)
                log(f"背景 {bg.shape}, 滑块 {pc.shape}")

                # 如果滑块是 RGBA，用 alpha 做掩码
                mask = None
                if pc.shape[2] == 4:
                    mask = pc[:,:,3]
                    pc = pc[:,:,:3]
                    log("滑块有 alpha 通道，用掩码匹配")

                # 方法1: 带掩码的 TM_CCORR_NORMED（最常用）
                results = {}
                try:
                    if mask is not None:
                        r1 = cv2.matchTemplate(bg, pc, cv2.TM_CCORR_NORMED, mask=mask)
                    else:
                        r1 = cv2.matchTemplate(bg, pc, cv2.TM_CCORR_NORMED)
                    _, mx, _, ml = cv2.minMaxLoc(r1)
                    results["ccorr_masked"] = {"x": ml[0], "y": ml[1], "score": round(float(mx),4)}
                except Exception as e:
                    results["ccorr_masked"] = {"err": str(e)[:80]}

                # 方法2: 不带掩码的 CCOEFF_NORMED
                try:
                    r2 = cv2.matchTemplate(bg, pc, cv2.TM_CCOEFF_NORMED)
                    _, mx2, _, ml2 = cv2.minMaxLoc(r2)
                    results["ccoeff"] = {"x": ml2[0], "y": ml2[1], "score": round(float(mx2),4)}
                except Exception as e:
                    results["ccoeff"] = {"err": str(e)[:80]}

                # 方法3: 边缘匹配（对半透明干扰更鲁棒）
                try:
                    bg_g = cv2.cvtColor(bg, cv2.COLOR_BGR2GRAY)
                    pc_g = cv2.cvtColor(pc, cv2.COLOR_BGR2GRAY)
                    bg_e = cv2.Canny(bg_g, 100, 200)
                    pc_e = cv2.Canny(pc_g, 100, 200)
                    r3 = cv2.matchTemplate(bg_e, pc_e, cv2.TM_CCOEFF_NORMED)
                    _, mx3, _, ml3 = cv2.minMaxLoc(r3)
                    results["edge"] = {"x": ml3[0], "y": ml3[1], "score": round(float(mx3),4)}
                except Exception as e:
                    results["edge"] = {"err": str(e)[:80]}

                log("\n=== 模板匹配结果 ===")
                for k, v in results.items():
                    log(f"  {k}: {json.dumps(v)}")
                out["match"] = results

                # 可视化
                try:
                    vis = bg.copy()
                    for k, v in results.items():
                        if "x" in v:
                            cv2.rectangle(vis, (v["x"],v["y"]), (v["x"]+pc.shape[1], v["y"]+pc.shape[0]), (0,0,255), 1)
                            cv2.putText(vis, k[:6], (v["x"], max(10,v["y"]-2)), cv2.FONT_HERSHEY_SIMPLEX, 0.3, (0,0,255), 1)
                    cv2.imwrite("/tmp/match-vis.png", vis)
                    log("可视化 /tmp/match-vis.png")
                except Exception as e:
                    log("可视化失败:", str(e)[:60])

            except Exception as e:
                log("匹配异常:", str(e)[:150])
                out["match_err"] = str(e)[:200]

        page.screenshot(path="/tmp/probe2.png", full_page=False)
        browser.close()

    with open("slider-result.json","w",encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    log("=== RESULT ===")
    print(json.dumps({k:v for k,v in out.items() if k!="all_imgs"}, ensure_ascii=False, indent=2)[:3000])

if __name__ == "__main__":
    main()
