#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""易盾滑块破解：候选值多轮尝试"""
import os, json, base64, random, urllib.request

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

def solve_gap(bg_bytes):
    """返回候选 x 列表（原图像素），按可信度排序"""
    import cv2, numpy as np
    img = cv2.imdecode(np.frombuffer(bg_bytes, np.uint8), cv2.IMREAD_COLOR)
    if img is None: return []
    h, w = img.shape[:2]
    gray = cv2.cvtColor(img, cv2.COLOR_BGR2GRAY).astype(np.float32)
    b,g,r = cv2.split(img)

    # 白色像素（缺口虚线边框）
    white = ((b>200)&(g>200)&(r>200)).astype(np.uint8)
    col_white = white[int(h*0.15):int(h*0.85), :].sum(axis=0)

    # Laplacian 低（被蒙版平滑）
    lap = np.abs(cv2.Laplacian(cv2.GaussianBlur(gray,(5,5),0), cv2.CV_32F))
    col_lap = lap[int(h*0.2):int(h*0.8), :].mean(axis=0)

    # 局部方差低
    win=21
    mean = cv2.blur(gray,(win,win)); sq = cv2.blur(gray*gray,(win,win))
    std = np.sqrt(np.maximum(sq-mean*mean,0))
    col_std = std[int(h*0.2):int(h*0.8), :].mean(axis=0)

    # 候选：白色峰值附近
    cands = {}
    for x in range(int(w*0.15), int(w*0.80)):
        s = 0
        if col_white[x] >= max(col_white[int(w*0.15):int(w*0.80)]) * 0.6: s += 30
        if col_lap[x] < np.percentile(col_lap[int(w*0.15):int(w*0.80)], 25): s += 20
        if col_std[x] < np.percentile(col_std[int(w*0.15):int(w*0.80)], 30): s += 15
        if s > 0: cands[x] = s

    # 取分数最高的几个，做聚类（相邻的合并）
    items = sorted(cands.items(), key=lambda kv: -kv[1])[:40]
    groups = []
    for x, s in items:
        placed = False
        for gp in groups:
            if abs(gp["x0"] - x) <= 12:
                gp["xs"].append(x); gp["score"] = max(gp["score"], s)
                gp["x0"] = sum(gp["xs"])/len(gp["xs"])
                placed = True; break
        if not placed:
            groups.append({"x0": x, "xs":[x], "score": s})
    groups.sort(key=lambda g: -g["score"])
    return [int(round(g["x0"])) for g in groups[:5]]


def human_drag(page, sx, sy, dist):
    page.mouse.move(sx, sy)
    page.wait_for_timeout(random.randint(150, 350))
    page.mouse.down()
    page.wait_for_timeout(random.randint(90, 180))
    steps = random.randint(35, 50)
    moved = 0.0
    for i in range(1, steps+1):
        t = i/steps
        ease = 1 - (1-t)**2.2
        target = dist * ease
        d = target - moved
        if d > 0:
            jy = random.uniform(-1.0, 1.0) if i % 4 == 0 else 0
            page.mouse.move(sx+target, sy+jy)
            moved = target
        page.wait_for_timeout(random.randint(8,16) if t<0.7 else random.randint(16,32))
    # 过冲回正
    ov = random.uniform(1.0, 3.0)
    page.mouse.move(sx+dist+ov, sy)
    page.wait_for_timeout(random.randint(50,110))
    page.mouse.move(sx+dist, sy)
    page.wait_for_timeout(random.randint(150,300))
    page.mouse.up()


def main():
    from playwright.sync_api import sync_playwright
    repo="adgykun/huawei-grow-work"
    raw_b64=os.environ.get("HW_COOKIES_JSON","")
    pat=os.environ.get("GH_PAT","")
    acct=os.environ.get("HW_ACCOUNT","")
    pwd=os.environ.get("HW_PASSWORD","")
    cookie_list=json.loads(base64.b64decode(raw_b64).decode()) if raw_b64 else []

    results={"attempts":[]}
    with sync_playwright() as p:
        browser=p.chromium.launch(headless=True,args=["--no-sandbox","--disable-blink-features=AutomationControlled","--disable-dev-shm-usage"])
        ctx=browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            viewport={"width":1440,"height":900}, locale="zh-CN")
        ctx.add_init_script("""
            Object.defineProperty(navigator,'webdriver',{get:()=>undefined});
            window.chrome={runtime:{}};
            Object.defineProperty(navigator,'plugins',{get:()=>[1,2,3,4,5]});
            Object.defineProperty(navigator,'languages',{get:()=>['zh-CN','zh','en']});
        """)
        if cookie_list: ctx.add_cookies(cookie_list)
        page=ctx.new_page()
        page.goto("https://devstation.developer.huaweicloud.com/aidevspace",wait_until="domcontentloaded",timeout=90000)
        page.wait_for_timeout(10000)
        log("URL1:",page.url[:110])

        for attempt in range(1,7):
            log(f"===== 尝试 {attempt} =====")
            if "auth" in page.url and "login" in page.url:
                try:
                    page.locator('input[name="userAccount"]').wait_for(state="visible",timeout=20000)
                    page.locator('input[name="userAccount"]').fill(acct)
                    page.locator('input[placeholder="密码"]').fill(pwd)
                    page.wait_for_timeout(500)
                    page.mouse.click(720,496)
                    page.wait_for_timeout(7000)
                except Exception as e:
                    log("填表:",str(e)[:90])

            # 滑块？
            try:
                page.locator('.yidun_bg-img').wait_for(state="visible",timeout=12000)
            except Exception:
                if "auth" not in page.url or "login" not in page.url:
                    log("✅ 已登录"); results["attempts"].append({"try":attempt,"r":"logged_in"}); break
                log("无滑块仍登录页，重载"); page.reload(wait_until="domcontentloaded"); page.wait_for_timeout(6000); continue

            info=page.evaluate("""()=>{
                const bg=document.querySelector('.yidun_bg-img'), sl=document.querySelector('.yidun_slider');
                if(!bg||!sl) return null;
                const rb=bg.getBoundingClientRect(), rs=sl.getBoundingClientRect();
                return {src:bg.src, nw:bg.naturalWidth, nh:bg.naturalHeight,
                        bgx:rb.x,bgy:rb.y,bgw:rb.width,bgh:rb.height,
                        slx:rs.x,sly:rs.y,slw:rs.width,slh:rs.height};
            }""")
            if not info: log("无滑块元素"); continue
            log("滑块:",json.dumps({k:(round(v,1) if isinstance(v,float) else v) for k,v in info.items() if k!='src'}))

            bg_bytes=bytes(page.evaluate("""async(u)=>{const r=await fetch(u);const b=await r.arrayBuffer();return Array.from(new Uint8Array(b));}""",info["src"]))
            cands=solve_gap(bg_bytes)
            log(f"候选缺口 x: {cands}")
            if not cands: 
                page.reload(wait_until="domcontentloaded"); page.wait_for_timeout(6000); continue

            scale = info["bgw"]/float(info["nw"] or info["bgw"])
            sx = info["slx"]+info["slw"]/2
            sy = info["sly"]+info["slh"]/2
            # 本轮用一个候选（轮换）
            gx = cands[(attempt-1) % len(cands)]
            dist = gx*scale
            log(f"用 x={gx} 缩放={scale:.3f} → 拖 {dist:.1f}px")

            human_drag(page,sx,sy,dist)
            page.wait_for_timeout(5000)

            ok = ("auth" not in page.url) or ("login" not in page.url)
            body=page.inner_text("body")
            if "验证成功" in body or "验证通过" in body: ok=True
            results["attempts"].append({"try":attempt,"gap":gx,"dist":round(dist,1),"ok":ok,"url":page.url[:90],"tail":body[-150:] if not ok else ""})
            log(f"结果 ok={ok} url={page.url[:90]}")
            if ok: break
            try:
                page.reload(wait_until="domcontentloaded"); page.wait_for_timeout(6000)
            except Exception: pass

        final=page.url
        results["final_url"]=final
        results["logged_in"]=("auth" not in final) or ("login" not in final)
        if results["logged_in"]:
            log("✅ 登录成功")
            nc=ctx.cookies(); keep={'cbc-sid','hd-csrf','csrf-eco','SessionID','SID','vk','ua','koocdp_sid','_fr_ssid','hwid_cas_sid','HuaweiID_CAS_ISCASLOGIN'}
            sel=[]; seen=set()
            for c in nc:
                if c['name'] not in keep: continue
                if 'huawei' not in c['domain']: continue
                k=(c['name'],c['domain'])
                if k in seen: continue
                seen.add(k)
                sel.append({"name":c['name'],"value":c['value'],"domain":c['domain'],"path":c.get('path','/'),"secure":c.get('secure',False),"httpOnly":c.get('httpOnly',False)})
            log(f"cookie {len(sel)} 项")
            if pat and sel:
                write_secret(pat,repo,"HW_COOKIES_JSON",json.dumps(sel,ensure_ascii=False))
                results["cookies_written"]=len(sel)
            try:
                page.goto("https://devstation.developer.huaweicloud.com/aidevspace",wait_until="domcontentloaded",timeout=60000)
                page.wait_for_timeout(12000)
                b=page.locator('button[aria-label="在此目录新建AI Shell会话"]')
                if b.count()>0:
                    log("建会话..."); b.first.click(timeout=10000); page.wait_for_timeout(20000)
                    results["session_created"]=True
                    # 发命令
                    for sel2 in ['textarea','[contenteditable="true"]']:
                        loc=page.locator(sel2)
                        for i in range(loc.count()):
                            if loc.nth(i).is_visible():
                                loc.nth(i).fill("echo HW_SLIDER_OK && uname -m")
                                page.wait_for_timeout(600)
                                loc.nth(i).press("Enter")
                                page.wait_for_timeout(20000)
                                results["cmd_sent"]=True
                                break
                        if results.get("cmd_sent"): break
            except Exception as e:
                results["task_err"]=str(e)[:100]
        else:
            page.screenshot(path="/tmp/final-fail.png",full_page=True)
        page.screenshot(path="/tmp/final.png",full_page=True)
        browser.close()

    with open("hw-result.json","w",encoding="utf-8") as f:
        json.dump(results,f,ensure_ascii=False,indent=2)
    print(json.dumps(results,ensure_ascii=False,indent=2)[:2500])

if __name__=="__main__":
    main()
