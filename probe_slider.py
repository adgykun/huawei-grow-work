#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探测滑块验证码结构：dump iframe / img / canvas / 坐标"""
import os, json, base64

def log(*a):
    print("[HW]", *a, flush=True)

def main():
    from playwright.sync_api import sync_playwright

    raw_b64 = os.environ.get("HW_COOKIES_JSON", "")
    cookie_list = json.loads(base64.b64decode(raw_b64).decode()) if raw_b64 else []
    log(f"cookie {len(cookie_list)} 项")

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True, args=["--no-sandbox","--disable-blink-features=AutomationControlled"])
        ctx = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            viewport={"width":1440,"height":900})
        page = ctx.new_page()

        page.goto("https://devstation.developer.huaweicloud.com/aidevspace", wait_until="domcontentloaded", timeout=90000)
        page.wait_for_timeout(12000)

        if "auth" in page.url and "login" in page.url:
            log("登录页...")
            page.locator('input[name="userAccount"]').wait_for(state="visible", timeout=20000)
            page.locator('input[name="userAccount"]').fill(os.environ.get("HW_ACCOUNT",""))
            page.locator('input[placeholder="密码"]').fill(os.environ.get("HW_PASSWORD",""))
            page.wait_for_timeout(800)
            page.mouse.click(720, 496)
            page.wait_for_timeout(10000)
            log("点登录后:", page.url[:120])

        out = {"url": page.url, "body_text": page.inner_text("body")[-500:]}

        # dump 所有 iframe
        frames = []
        for f in page.frames:
            try:
                frames.append({"url": f.url, "name": f.name})
            except Exception:
                pass
        out["frames"] = frames
        log("frames:", json.dumps(frames, ensure_ascii=False)[:500])

        # dump 主页面 + 所有 iframe 里的 img/canvas/div[class*=slide]
        detail = []
        for fi, f in enumerate(page.frames):
            try:
                d = f.evaluate("""() => {
                    const o = {imgs:[], canvas:[], sliders:[], bgDivs:[]};
                    document.querySelectorAll('img').forEach(i=>{
                        const r=i.getBoundingClientRect();
                        if(r.width>50) o.imgs.push({src:(i.src||'').slice(0,200), cls:(i.className||'').slice(0,60), x:Math.round(r.x),y:Math.round(r.y),w:Math.round(r.width),h:Math.round(r.height)});
                    });
                    document.querySelectorAll('canvas').forEach(c=>{
                        const r=c.getBoundingClientRect();
                        o.canvas.push({cls:(c.className||'').slice(0,60),id:c.id,w:c.width,h:c.height,x:Math.round(r.x),y:Math.round(r.y)});
                    });
                    document.querySelectorAll('[class*=slide],[class*=captcha],[class*=puzzle],[class*=verify],[class*=drag],[class*=block]').forEach(e=>{
                        const r=e.getBoundingClientRect();
                        if(r.width>0) o.sliders.push({tag:e.tagName,cls:(typeof e.className==='string'?e.className:'').slice(0,80),x:Math.round(r.x),y:Math.round(r.y),w:Math.round(r.width),h:Math.round(r.height),txt:(e.innerText||'').slice(0,40)});
                    });
                    return o;
                }""")
                detail.append({"frame": fi, "url": f.url[:120], **d})
            except Exception as e:
                detail.append({"frame": fi, "err": str(e)[:80]})
        out["detail"] = detail

        # 截图
        page.screenshot(path="/tmp/slider.png", full_page=True)
        # 也存每个 img 的 base64（前几张大的）
        try:
            imgs = page.evaluate("""async () => {
                const out=[];
                const els=[...document.querySelectorAll('img')].filter(i=>i.getBoundingClientRect().width>50);
                for(const im of els.slice(0,8)){
                    try{
                        const r=await fetch(im.src).then(r=>r.blob());
                        const b64=await new Promise(res=>{const fr=new FileReader();fr.onload=()=>res(fr.result);fr.readAsDataURL(r);});
                        out.push({src:im.src.slice(0,150), data:b64.slice(0,300000)});
                    }catch(e){}
                }
                return out;
            }""")
            out["imgs_data"] = imgs
        except Exception as e:
            out["imgs_err"] = str(e)[:100]

        browser.close()

    with open("slider-probe.json","w",encoding="utf-8") as f:
        json.dump(out, f, ensure_ascii=False, indent=2)
    log("=== PROBE ===")
    print(json.dumps({k:v for k,v in out.items() if k!='imgs_data'}, ensure_ascii=False, indent=2)[:4000])

if __name__ == "__main__":
    main()
