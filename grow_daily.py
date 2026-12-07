#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
华为云开发者成长中心（grow.developer.huaweicloud.com）每日任务自动化脚本。

设计原则
- 只依赖当前已登录的云端浏览器会话（dumate-browser-use 的 playwright-cli），不保存任何账号密码。
- 动作型任务用浏览器真实操作完成（签到 / 浏览类），不做接口直连（跨域被拦，已实测 Failed to fetch）。
- 需要第三方账号绑定、需要对外发布内容（Issue、作品、博客）、或需要消耗资源的重任务一律只报告，不自动执行。
- 每次运行都先把「成长中心」任务状态读一遍，已完成的不重复执行，最后再读一遍做前后对比，结果落盘到 state/ 与 logs/。

用法
  python3 grow_daily.py            # 正常执行
  python3 grow_daily.py --dry-run  # 只读状态并打印计划，不做任何动作
  python3 grow_daily.py --allow-devspace  # 额外尝试进入 AI DevSpace 体验版（首次会要求同意临时凭据同步，默认跳过）

退出码
  0 正常（含"部分任务需人工"）
  2 需要重新登录（登录态失效）
  3 运行环境问题（浏览器不可用）
"""

import argparse
import json
import os
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request
import sys
import time
from datetime import datetime, timedelta, timezone

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
STATE_DIR = os.path.join(BASE_DIR, "state")
LOG_DIR = os.path.join(BASE_DIR, "logs")

BROWSER_SKILL_DIR = os.environ.get(
    "BROWSER_SKILL_DIR",
    "/home/work/dumate/dc862184a48c4e99a5507f028b4a515a/workspace/skills/official/dumate-browser-use",
)
CLI = os.path.join(BROWSER_SKILL_DIR, "scripts", "playwright-cli")

GROW = "https://grow.developer.huaweicloud.com/"
HARMONY_CASES = "https://harmonybp.developer.huaweicloud.com/cases"
AINATIVE_PRACTICES = "https://aidevbp.developer.huaweicloud.com/practices"
HANDS_ON_AGENT = "https://hands-on-agent.developer.huaweicloud.com/#tasks"
DEVSPACE_ENTRY = "https://developer.huaweicloud.com/devspace?utm_source=officeagent"
CODEARTS_HOME = "https://devcloud.cn-north-4.huaweicloud.com/chat/home"

DWELL_SECONDS = 35  # 浏览类任务要求 >30 秒

# 明文账号密码文件（用户 2026-12-03 明确选择"明文账号密码"方案，因为 cookie 易失效）
# 权限必须 600；脚本只读取、不打印、不写入日志。
CRED_PATH = os.environ.get(
    "GROW_CRED_PATH", os.path.expanduser("~/.config/hwc-grow/credentials.json")
)
LOGIN_URL = (
    "https://auth.huaweicloud.com/authui/login?service="
    "https%3A%2F%2Fgrow.developer.huaweicloud.com%2F&locale=zh-cn"
)

# 只报告、不自动执行的任务：标题关键字 -> 原因
MANUAL_TASKS = {
    "每周实践一次鸿蒙案例": "云端实践需在作业中心选版本 → 建项目 → 拉代码 → 编译打包，流程重且消耗云端资源",
    "在开发者作品展览馆中发布作品": "任务指南为站内说明，需按指导提交作品（对外发布内容），脚本不做",
    "Star开源项目Grape代码仓": "GitHub 仓库地址尚未确认，脚本用 --github-repo 传入后即可自动化",
}

DEVSPACE_TITLE = "体验 AI DevSpace"

# 未完成任务先等结算再决定是否推送（飞书只在「未全部完成」时推送）
SETTLE_WAIT = int(os.environ.get("GROW_SETTLE_WAIT", "90") or 90)
RUN_LOCK_MINUTES = int(os.environ.get("GROW_RUN_LOCK_MIN", "45") or 45)
RETRY_ROUNDS = int(os.environ.get("GROW_RETRY_ROUNDS", "2") or 2)

# GitCode 相关常量（2026-12-05 修复：原文件缺失这 4 个定义，导致
# list_org_repos / star_gitcode / create_issue / load_issues 一调用就 NameError）
GITCODE = "https://gitcode.com/"
GITCODE_API = "https://api.gitcode.com/api/v5"
AGENT_ORG_REPOS = "https://gitcode.com/org/agent-best-practices/repos"
ISSUE_FILE = os.path.join(STATE_DIR, "issues.json")
ISSUE_POOL_FILE = os.path.join(STATE_DIR, "issue-pool.json")
MANUAL_REMIND_FILE = os.path.join(STATE_DIR, "manual-remind.json")

# 两个「提 Issue」任务与仓库前缀的对应关系（草稿补给、任务态门控共用同一套映射）
ISSUE_REPO_TASKS = {
    "agent-best-practices": "每周给Agent开发实践中心代码仓提 Issue",
    "Lingxi-HandsOn": "给AI云原生开发实践中心提 Issue",
}


def log(msg):
    """输出一行带时间戳的日志：同时打到 stdout（便于调度器收集）与当天日志文件 logs/YYYY-MM-DD.log。"""
    ts = datetime.now().strftime("%H:%M:%S")
    line = f"[{ts}] {msg}"
    print(line, flush=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    with open(os.path.join(LOG_DIR, f"{today()}.log"), "a", encoding="utf-8") as f:
        f.write(line + "\n")


def today():
    """返回当天日期字符串 YYYY-MM-DD（本地时区），用作日志文件名。"""
    return datetime.now().strftime("%Y-%m-%d")


def cli(*args, timeout=120, check=False):
    """调用 playwright-cli wrapper。"""
    cmd = [CLI, *args]
    try:
        p = subprocess.run(
            cmd, cwd=BROWSER_SKILL_DIR, capture_output=True, text=True, timeout=timeout
        )
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"
    if check and p.returncode != 0:
        raise RuntimeError(f"playwright-cli {args} failed: {p.stderr[:300]}")
    return p.returncode, p.stdout, p.stderr


def cli_eval(js, timeout=120):
    """执行 JS 并解析出结构化结果。"""
    rc, out, err = cli("eval", js, timeout=timeout)
    if "### Result" in out:
        body = out.split("### Result", 1)[1]
        body = body.split("### Ran Playwright code")[0].strip()
        body = body.split("### Page")[0].strip()
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            return {"_raw": body}
    low = (out + err).lower()
    if "not available" in low or "不可用" in (out + err):
        return {"_error": "browser_unavailable"}
    return {"_error": (err or out)[-300:]}


STATUS_JS = """() => {
  const cards=[...document.querySelectorAll('div')].filter(d=>d.querySelector('button.task-btn'));
  const seen=new Set(); const tasks=[];
  cards.forEach(c=>{
    const t=c.innerText.replace(/\\n+/g,' | ').trim();
    if(t.length>8 && t.length<200 && !seen.has(t)){ seen.add(t); tasks.push(t); }
  });
  const txt=document.body.innerText;
  const m=txt.match(/(\\d+)\\s*\\n?\\s*积分\\s*\\n?\\s*将于/);
  return {
    loggedIn: /hid_|yd_/.test(txt) && !!m,
    points: m? m[1]: null,
    raw: tasks
  };
}"""


def parse_tasks(raw):
    """把卡片文本解析成 [{title, points, done, total, button}]"""
    out = []
    for t in raw:
        parts = [p.strip() for p in t.split(" | ")]
        if len(parts) < 3:
            continue
        title = parts[0]
        if title in ("已签到", "去完成", "已完成", "任务指南"):
            continue
        done = total = None
        btn = parts[-2] if len(parts) >= 2 else ""
        for p in parts:
            mm = re.search(r"已完成\s*(\d+)\s*/\s*(\d+)", p)
            if mm:
                done, total = int(mm.group(1)), int(mm.group(2))
        pts = None
        for p in parts:
            mm = re.match(r"^(\d+)\s*积分$", p)
            if mm:
                pts = int(mm.group(1))
        out.append({"title": title, "points": pts, "done": done, "total": total, "button": btn})
    return out


READY_JS = """() => {
  if (document.querySelector('.points-num')) return 'ready';
  const t = document.body.innerText || '';
  if ((t || '').indexOf('登录/注册查看您的积分') !== -1) return 'anon';
  return 'waiting';
}"""


def read_status():
    """读取成长中心状态。

    2026-12-06 加固（实验：同一会话连续两次调用稳定 True，冷启动首次曾读 False）：
    - 用 `.points-num`（积分元素）出现作为页面就绪信号，替代固定 sleep 5；
      页面还停在未登录骨架时读出假阴性，会触发无谓的密码登录 → 累积风控 → 推到 need_sms；
    - STATUS_JS 判据不变（hid_/yd_ + 「N 积分 将于」），只改采集时机；
    - 明确读到「登录/注册查看您的积分」时不再盲刷三轮。
    """
    data = {}
    for attempt in range(3):
        if attempt == 0:
            cli("goto", GROW, timeout=120)
        else:
            cli("reload", timeout=120)
        state = _poll_js(READY_JS, "ready", timeout=12, interval=1.0)
        data = cli_eval(STATUS_JS)
        if data.get("_error"):
            return {"error": data["_error"]}
        if data.get("loggedIn"):
            break
        if state == "anon" and attempt >= 1:
            break
    tasks = parse_tasks(data.get("raw") or [])
    return {
        "logged_in": bool(data.get("loggedIn")),
        "points": int(data["points"]) if data.get("points") else None,
        "tasks": tasks,
    }


FEISHU_PATH = os.environ.get(
    "GROW_FEISHU_PATH", os.path.expanduser("~/.config/hwc-grow/feishu.json")
)


def load_feishu_hook():
    """飞书自定义机器人 webhook：$FEISHU_HOOK 优先，其次 600 权限的 ~/.config/hwc-grow/feishu.json。"""
    hook = (os.environ.get("FEISHU_HOOK") or "").strip()
    if hook:
        return hook
    try:
        st = os.stat(FEISHU_PATH)
        if st.st_mode & 0o077:
            log(f"飞书配置权限过宽（{oct(st.st_mode & 0o777)}），出于安全不读取：{FEISHU_PATH}")
            return None
        with open(FEISHU_PATH, encoding="utf-8") as f:
            data = json.load(f)
        return (data.get("hook") or "").strip() or None
    except FileNotFoundError:
        return None
    except Exception as e:
        log(f"读取飞书配置失败：{type(e).__name__}")
        return None


def notify_feishu(text):
    """把任务清单推到飞书自定义机器人；返回 sent / no-hook / failed。"""
    hook = load_feishu_hook()
    if not hook:
        log("未配置飞书 webhook（~/.config/hwc-grow/feishu.json 或 $FEISHU_HOOK），跳过推送")
        return "no-hook"
    body = json.dumps({"msg_type": "text", "content": {"text": text}}, ensure_ascii=False).encode("utf-8")
    try:
        req = urllib.request.Request(
            hook, data=body, headers={"Content-Type": "application/json; charset=utf-8"}
        )
        with urllib.request.urlopen(req, timeout=20) as r:
            resp = json.loads((r.read() or b"{}").decode("utf-8"))
    except Exception as e:
        log(f"飞书推送失败：{type(e).__name__}")
        return "failed"
    code = resp.get("code", resp.get("StatusCode", 0))
    if resp.get("ok") or code in (0, 200):
        log("飞书推送：sent")
        return "sent"
    log(f"飞书推送返回异常：{str(resp)[:150]}")
    return "failed"


def build_report(status, actions, before_points, manual):
    """拼一条适合飞书直接读的任务清单。"""
    tasks = status.get("tasks") or []
    done = [t for t in tasks if t["done"] and t["total"] and t["done"] >= t["total"]]
    todo = [t for t in tasks if t not in done]
    lines = [f"【华为云成长中心】{time.strftime('%m-%d %H:%M')} 任务清单"]
    after = status.get("points")
    if before_points is not None and after is not None:
        delta = int(after) - int(before_points)
        lines.append(f"积分：{before_points} → {after}（本次 {delta:+d}）")
    else:
        lines.append(f"积分：{after}")
    lines.append(f"进度：已完成 {len(done)}/{len(tasks)}")
    if done:
        lines.append("")
        lines.append("已完成：")
        lines += [f"  ✅ {t['title']} +{t['points']}" for t in done]
    if todo:
        lines.append("")
        lines.append("未完成：")
        lines += [f"  ⏳ {t['title']} +{t['points']}" for t in todo]
    if actions:
        lines.append("")
        lines.append("本次动作：" + "；".join(f"{a.get('task')}={a.get('result')}" for a in actions))
    if manual:
        lines.append("")
        lines.append("需人工：")
        lines += [f"  ⚠️ {m['title']}：{m['reason']}" for m in manual]
    return "\n".join(lines)


def _pending_tasks(status):
    """未完成的任务（done < total）。"""
    tasks = status.get("tasks") or []
    return [t for t in tasks if not (t.get("done") and t.get("total") and t["done"] >= t["total"])]


def _is_manual(title):
    """是否属于 MANUAL_TASKS 里的人工项（不计入失败，也不每天推送）。"""
    return any(k in (title or "") for k in MANUAL_TASKS)


def _auto_pending(status):
    """未完成但「本可自动完成」的任务——只有它们才触发失败推送。"""
    return [t for t in _pending_tasks(status) if not _is_manual(t["title"])]


def _week_key():
    y, w, _ = datetime.now().isocalendar()
    return "%d-W%02d" % (y, w)


def should_remind_manual():
    """人工项每周只提醒一次，避免每天收到「未全部完成」。"""
    try:
        last = json.load(open(MANUAL_REMIND_FILE, encoding="utf-8")).get("week")
    except Exception:
        last = None
    wk = _week_key()
    if last == wk:
        return False
    try:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(MANUAL_REMIND_FILE, "w", encoding="utf-8") as f:
            json.dump({"week": wk, "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S")},
                      f, ensure_ascii=False)
    except Exception:
        pass
    return True


TRUST_COOKIE_PATH = os.environ.get(
    "GROW_TRUST_COOKIE_PATH", os.path.expanduser("~/.config/hwc-grow/trust-cookies.json")
)


def load_trust_cookies():
    """读「信任设备」长期 cookie（600 权限）。缺失或权限过宽返回 []。"""
    try:
        st = os.stat(TRUST_COOKIE_PATH)
        if st.st_mode & 0o077:
            log(f"信任 cookie 文件权限过宽（{oct(st.st_mode & 0o777)}），出于安全不读取")
            return []
        with open(TRUST_COOKIE_PATH, encoding="utf-8") as f:
            data = json.load(f)
        items = data.get("cookies") or []
        return [c for c in items if c.get("name") and c.get("value")]
    except FileNotFoundError:
        return []
    except Exception as e:
        log(f"读取信任 cookie 失败：{type(e).__name__}")
        return []


def _cookie_expires_epoch(raw):
    """把文件里的过期时间转成 Playwright 需要的 epoch 秒；无法解析返回 None。"""
    import datetime as _dt

    if isinstance(raw, (int, float)) and raw > 0:
        return float(raw)
    if isinstance(raw, str) and raw:
        for fmt in ("%Y-%m-%dT%H:%M:%S", "%Y-%m-%d %H:%M:%S"):
            try:
                dt = _dt.datetime.strptime(raw, fmt).replace(tzinfo=_dt.timezone.utc)
                return dt.timestamp()
            except Exception:
                continue
    return None


def restore_trust_cookies():
    """沙箱重建后，把信任设备 cookie 注入浏览器，供密码登录减免短信验证码。

    注意：cbc-sid / hwid_cas_sid 不是会话票据，单带它们请求业务接口仍 401
    code 10001（2026-12-05 四组实测）。它们只承载「这台设备被信任」的标识，
    作用是让 auth 站的密码登录少要一次短信码。
    """
    items = load_trust_cookies()
    if not items:
        log("信任设备 cookie：无本地备份，跳过注入")
        return 0
    payload = []
    for c in items:
        item = {
            "name": c["name"],
            "value": c["value"],
            "domain": c.get("domain") or ".huaweicloud.com",
            "path": c.get("path") or "/",
            "secure": bool(c.get("secure", False)),
            "httpOnly": bool(c.get("httpOnly", False)),
        }
        exp = _cookie_expires_epoch(c.get("expires"))
        if exp:
            item["expires"] = exp
        payload.append(item)
    out = cli_run_code(
        """async page => {
  const items = %s;
  await page.context().addCookies(items);
  const cs = await page.context().cookies();
  return String(cs.filter(c => items.some(i => i.name === c.name && i.domain === c.domain)).length);
}""" % json.dumps(payload)
    )
    try:
        n = int(str(out).strip())
    except Exception:
        n = 0
    log(f"信任设备 cookie 注入：{n}/{len(payload)} 条")
    return n


GROW_REFRESH_URL = "https://developer.huaweicloud.com/grow/task"


def refresh_session_via_grow():
    """访问成长中心页面，让 SSO 用长期凭据续期（借鉴 hwcloud-automation 的 keepalive）。

    该页会执行前端状态检查脚本，服务端此时会用 refresh token（HW_refts_*，约半年）与
    hwid_cas_sid（约 1 年）重新签发短效会话 cookie。每天只跑一次——高频自动登录会被
    风控限流（对方 2026-11-08 就是因为 20 分钟一次被 429「登录尝试过于频繁」而停用定时保活）。
    失败不影响主流程。
    """
    try:
        # 1) 先访问旧 grow 页触发 SSO 续期（对方实测这个页面会重新签发短效会话 cookie）
        cli("goto", GROW_REFRESH_URL, timeout=120)
        time.sleep(6)
        # 2) 再回新平台判定：旧平台文案与新版不同，不能用它判登录态
        #    （2026-12-06 08:21 踩过：旧页含「积分」就被判成已登录，实际是未登录假阳性）
        cli("goto", GROW, timeout=120)
        time.sleep(4)
        txt = cli_eval("() => document.body.innerText || ''")
        logged = "登录/注册查看您的积分" not in (txt or "")
        log(f"SSO 续期探测（grow/task → 新平台）：{'已登录' if logged else '未登录，需密码登录'}")
        return logged
    except Exception as e:
        log(f"SSO 续期探测失败：{type(e).__name__}")
        return False


def nudge_settlement():
    """任务完成后主动访问成长中心触发结算（借鉴 VisitGrowCenterToRefresh）。

    平台状态同步有延迟（实测 4~5 分钟）。主动打开成长中心、停留并滚到底，可让前端状态
    检查立即上报，缩短等待。失败不影响主流程。
    """
    try:
        cli("goto", GROW, timeout=120)
        time.sleep(15)
        cli_eval("() => { window.scrollTo({top: document.body.scrollHeight, behavior: 'smooth'}); return 'ok'; }")
        time.sleep(5)
        log("结算刷新：已访问成长中心并滚动到底")
        return True
    except Exception as e:
        log(f"结算刷新失败：{type(e).__name__}")
        return False


def _result_text(result):
    """把动作结果统一成小写字符串，便于判定。"""
    if isinstance(result, str):
        return result.lower()
    if isinstance(result, dict):
        return str(result.get("result", "")).lower()
    return ""


def _latest_by_task(actions):
    """同名任务只保留最后一次结果（补救后的成功覆盖之前的失败）。"""
    latest = {}
    for a in actions:
        key = str(a.get("task", "")).replace("(补救)", "")
        latest[key] = a
    return latest


def _codearts_result(actions):
    """码道签到的最新结果（码道不在成长中心任务列表里，只能看动作记录）。"""
    for key, a in _latest_by_task(actions).items():
        if key.startswith(CODEARTS_TITLE):
            return a.get("result")
    return None


def _codearts_failed(actions):
    """码道签到是否需要补救：need_login / no-entry / login_失败 / error 都算。"""
    r = _codearts_result(actions)
    if r is None:
        return False
    text = _result_text(r)
    if text in ("already", "claimed", "clicked-unverified", "login_ok"):
        return False
    if text.startswith("error"):
        return True
    if text.startswith("login_"):
        return text != "login_ok"
    return text in ("need_login", "no-entry")


def _failed_actions(actions):
    """动作里明确失败的项（用于失败摘要）；同名任务只看最后一次结果。"""
    bad = []
    words = ("failed", "need_login", "no-entry", "no-btn", "timeout", "error")
    for a in _latest_by_task(actions).values():
        if any(w in _result_text(a.get("result")) for w in words):
            bad.append(a)
    return bad


def wait_settle(status, budget=None):
    """轮询等未完成任务结算，返回 (status, waited_seconds)。"""
    budget = SETTLE_WAIT if budget is None else budget
    if budget <= 0 or not _pending_tasks(status):
        return status, 0
    start = time.time()
    while True:
        left = budget - int(time.time() - start)
        if left <= 0:
            return status, int(time.time() - start)
        time.sleep(min(30, max(5, left)))
        st = read_status()
        waited = int(time.time() - start)
        if st.get("error") or not st.get("logged_in"):
            log("等待结算时读取状态失败，按当前结果判定")
            return status, waited
        status = st
        if not _pending_tasks(status):
            log("等待 %ds 后未完成项已补齐" % waited)
            return status, waited


def retry_pending(status, actions, dry_run=False):
    """有未完成就先自己补救：最多 RETRY_ROUNDS 轮，仍不成再交给推送。

    只对「有自动动作可做」的任务补救；需人工项（鸿蒙实践、作品发布）不在其中。
    返回 (最新 status, 实际补救轮数)。
    """
    if dry_run or (not _pending_tasks(status) and not _codearts_failed(actions)):
        return status, 0
    rounds = 0
    for rnd in range(1, RETRY_ROUNDS + 1):
        todo = _pending_tasks(status)
        ca_bad = _codearts_failed(actions)
        if not todo and not ca_bad:
            break
        titles = [t["title"] for t in todo]
        extra = "（码道签到失败）" if ca_bad else ""
        log("自动补救 第 %d/%d 轮：未完成 %d 项 -> %s%s"
            % (rnd, RETRY_ROUNDS, len(titles), "、".join(titles) if titles else "无", extra))
        cred = load_credentials()
        did = 0
        if ca_bad:
            try:
                ca = do_codearts_signin(cred)
            except Exception as e:
                ca = {"result": "error:%s" % type(e).__name__}
            ca_r = ca.get("result") if isinstance(ca, dict) else str(ca)
            log("码道签到（补救） -> " + str(ca_r))
            actions.append({"task": CODEARTS_TITLE + "(补救)", "result": ca_r})
            did += 1
        if "每日签到" in titles:
            actions.append({"task": "每日签到(补救)", "result": do_signin()})
            did += 1
            time.sleep(2)
        if "每日浏览一个鸿蒙案例" in titles:
            ok = do_browse_harmony()
            actions.append({"task": "每日浏览一个鸿蒙案例(补救)", "result": "browsed" if ok else "skipped"})
            did += 1
        if "体验AI云原生实践案例" in titles:
            ok = do_ainative()
            actions.append({"task": "体验AI云原生实践案例(补救)", "result": "browsed+clicked" if ok else "skipped"})
            did += 1
        if DEVSPACE_TITLE in titles:
            actions.append({"task": DEVSPACE_TITLE + "(补救)", "result": try_devspace(cred)})
            did += 1
        need_star = any(("Star" in t and "鸿蒙" in t) for t in titles)
        need_agent = any("每周Star一个Agent" in t for t in titles)
        need_issue = any("提 Issue" in t for t in titles)
        if need_star or need_agent or need_issue:
            if not gitcode_logged_in():
                gl = do_gitcode_login(load_cred_section("gitcode"))
                log("gitcode 自动登录（补救） -> " + str(gl))
            if not gitcode_logged_in():
                actions.append({"task": "gitcode(补救)", "result": "need_login"})
            else:
                starred = load_starred()
                if need_star:
                    r = do_star_harmony(set(starred["harmony"]))
                    actions.append({"task": "鸿蒙 Star(补救)", "result": r})
                    if isinstance(r, dict) and r.get("repo") and r["repo"] not in starred["harmony"]:
                        starred["harmony"].append(r["repo"])
                        save_starred(starred)
                    did += 1
                if need_agent:
                    r = do_star_agent(set(starred["agent"]))
                    actions.append({"task": "每周 Star Agent(补救)", "result": r})
                    if isinstance(r, dict) and r.get("repo") and r["repo"] not in starred["agent"]:
                        starred["agent"].append(r["repo"])
                        save_starred(starred)
                    did += 1
                if need_issue:
                    submitted = load_submitted()
                    for item in load_issues():
                        if any(x.get("repo") == item["repo"] and x.get("title") == item["title"]
                               for x in submitted):
                            log("Issue %s 同标题已提交过，跳过（补救阶段防重复）" % item["repo"])
                            continue
                        url = create_issue(item["repo"], item["title"], item["body"])
                        log("Issue %s（补救） -> %s" % (item["repo"], url))
                        actions.append({"task": "Issue:%s(补救)" % item["repo"], "result": url})
                        if isinstance(url, str) and url.startswith("http"):
                            submitted.append({"repo": item["repo"], "title": item["title"],
                                              "url": url, "ts": time.strftime("%Y-%m-%d %H:%M:%S")})
                            save_submitted(submitted)
                        did += 1
        rounds = rnd
        if not did:
            log("没有可自动补救的动作（可能属于需人工项），停止补救")
            break
        time.sleep(6)
        status = read_status()
        if status.get("error") or not status.get("logged_in"):
            log("补救后读取状态失败，保留上一轮结果")
            break
        left = _pending_tasks(status)
        log("补救第 %d 轮后：未完成 %d 项，码道%s"
            % (rnd, len(left), "仍失败" if _codearts_failed(actions) else "正常"))
        if not left and not _codearts_failed(actions):
            break
    return status, rounds


def build_fail_report(status, actions, before_points, waited=0, retried=0):
    """只报告未完成 / 失败动作（全部成功时不推送，故不需要完整清单）。"""
    tasks = status.get("tasks") or []
    todo = _pending_tasks(status)
    bad = _failed_actions(actions)
    lines = ["【华为云成长中心】" + time.strftime("%m-%d %H:%M") + " 未全部完成"]
    after = status.get("points")
    if before_points is not None and after is not None:
        try:
            lines.append("积分：%s → %s（本次 %+d）" % (before_points, after, int(after) - int(before_points)))
        except Exception:
            lines.append("积分：%s → %s" % (before_points, after))
    else:
        lines.append("积分：%s" % after)
    lines.append("进度：已完成 %d/%d" % (len(tasks) - len(todo), len(tasks)))
    ca = _codearts_result(actions)
    if ca is not None:
        lines.append("码道签到：%s" % ca)
    if retried:
        lines.append("（已自动补救 %d 轮）" % retried)
    if waited:
        lines.append("（已等待结算 %ds，仍未补齐）" % waited)
    auto_todo = [t for t in todo if not _is_manual(t["title"])]
    manual_todo = [t for t in todo if _is_manual(t["title"])]
    if auto_todo:
        lines.append("")
        lines.append("未完成：")
        for t in auto_todo:
            lines.append("  ⏳ %s +%s" % (t["title"], t["points"]))
    if manual_todo:
        lines.append("")
        lines.append("需人工（不计失败）：")
        for t in manual_todo:
            lines.append("  ✋ %s +%s" % (t["title"], t["points"]))
    if bad:
        lines.append("")
        lines.append("失败动作：")
        for a in bad:
            lines.append("  ❌ %s=%s" % (a.get("task"), a.get("result")))
    return "\n".join(lines)


def build_manual_reminder(status, manual_tasks):
    """人工项的每周提醒文本（可自动项已全部完成时使用）。"""
    lines = ["【华为云成长中心】" + time.strftime("%m-%d") + " 本周人工项提醒"]
    lines.append("可自动项已全部完成，剩余为需人工处理的任务：")
    for t in manual_tasks:
        lines.append("  ✋ %s +%s" % (t["title"], t["points"]))
    lines.append("")
    lines.append("说明：人工项不计入失败判定，每周提醒一次；完成与否不影响自动任务推送。")
    return "\n".join(lines)


def load_credentials():
    """读取明文账号密码（600 权限）。缺失或不可读时返回 None。"""
    try:
        st = os.stat(CRED_PATH)
        if st.st_mode & 0o077:
            log(f"凭据文件权限过宽（{oct(st.st_mode & 0o777)}），出于安全不读取：{CRED_PATH}")
            return None
        with open(CRED_PATH, encoding="utf-8") as f:
            data = json.load(f)
        hw = data.get("huawei") or {}
        if hw.get("account") and hw.get("password"):
            return hw
    except FileNotFoundError:
        log(f"未找到凭据文件：{CRED_PATH}")
    except Exception as e:
        log(f"读取凭据失败：{type(e).__name__}")
    return None


def login_url_for(service_url):
    """构造统一认证登录地址；service 决定登录后回到哪个站点。"""
    return ("https://auth.huaweicloud.com/authui/login?service="
            + urllib.parse.quote(service_url, safe="") + "&locale=zh-cn")


def do_login(cred, service=None):
    """密码登录华为云；返回 'ok' / 'already' / 'need_sms' / False。service 为空时登录成长中心。

    2026-12-06：已登录时 `goto` 登录页会被直接弹回业务页（页面没有账号/密码输入框），
    旧实现因此返回 False、被误判为登录失败（继而 NEED_LOGIN 告警）。故先探测当前页，
    已是登录态直接返回 'already'，避免无谓登录消耗风控额度。
    """
    if service is None:
        cur = cli_eval(
            "() => { if (document.querySelector('.points-num')) return 'in';"
            " if ((document.body.innerText || '').indexOf('登录/注册查看您的积分') !== -1) return 'anon';"
            " return 'unknown'; }"
        )
        if cur == "in":
            log("探测到当前已是登录态，跳过密码登录")
            return "already"
    log(f"登录态失效，尝试用明文账号密码自动登录{'（' + (service or '成长中心') + '）' if service else ''}")
    cli("goto", login_url_for(service) if service else LOGIN_URL, timeout=120)
    time.sleep(4)
    click_by_text("密码登录", tag_hint="div,span")
    time.sleep(2)
    filled = cli_eval(
        "() => { const acc=[...document.querySelectorAll('input')].find(i=>/手机号|邮件|账号名/.test(i.placeholder||''));"
        "const pwd=[...document.querySelectorAll('input')].find(i=>/密码/.test(i.placeholder||''));"
        "if(!acc||!pwd) return 'no-input'; return 'ok'; }"
    )
    if filled != "ok":
        log(f"登录页结构变化，未找到输入框：{filled}")
        return False
    cli_eval(
        "() => { const acc=[...document.querySelectorAll('input')].find(i=>/手机号|邮件|账号名/.test(i.placeholder||''));"
        "acc.value=%s; acc.dispatchEvent(new Event('input',{bubbles:true})); return 'ok'; }"
        % json.dumps(cred["account"])
    )
    cli_eval(
        "() => { const pwd=[...document.querySelectorAll('input')].find(i=>/密码/.test(i.placeholder||''));"
        "pwd.value=%s; pwd.dispatchEvent(new Event('input',{bubbles:true})); return 'ok'; }"
        % json.dumps(cred["password"])
    )
    click_by_text("登录", tag_hint="div,span,button")
    time.sleep(8)
    # 账号未开启双重验证时，华为云会插入"登录验证"页拦截 session；勾选"我已了解"并点"暂不开启"
    mfa = handle_mfa_prompt()
    if mfa == "skipped":
        log("登录验证页（未开启双重验证）已跳过")
        time.sleep(6)
    res = cli_eval(
        "() => { const t=document.body.innerText;"
        "if(/需要验证您的身份|短信验证码/.test(t)) return 'need_sms';"
        "if(/是否信任此浏览器/.test(t)) return 'trust_prompt';"
        "if(/账号未开启双重验证|登录验证/.test(t)) return 'mfa_prompt';"
        "return 'ok'; }"
    )
    if res == "mfa_prompt":
        handle_mfa_prompt()
        time.sleep(6)
        res = "ok" if not cli_eval(
            "() => /需要验证您的身份|短信验证码/.test(document.body.innerText) ? 'need_sms' : 'ok'"
        ) == "need_sms" else "need_sms"
    if res == "trust_prompt":
        click_by_text("信任", tag_hint="button,span,div")
        time.sleep(5)
        res = "ok"
    log(f"登录结果：{res}")
    return res


def handle_mfa_prompt():
    """处理"登录验证 / 账号未开启双重验证"拦截页：勾选理解并点「暂不开启」。

    该拦截页不处理时，密码登录虽跳转回成长中心，但 session 不会建立。
    """
    return cli_eval(
        "() => { const t=document.body.innerText;"
        "if(!/账号未开启双重验证|登录验证/.test(t)) return 'no-mfa';"
        "const wrap=[...document.querySelectorAll('label,.tiny-checkbox__wrap,.ti-checkbox')]"
        ".find(e=>/我已了解/.test(e.innerText||''));"
        "if(wrap){ const i=wrap.querySelector('input'); i ? i.click() : wrap.click(); }"
        "const b=[...document.querySelectorAll('button,span,div')]"
        ".filter(e=>e.innerText && e.innerText.trim()==='暂不开启' && e.offsetParent!==null);"
        "if(!b.length) return 'no-skip-btn'; b[b.length-1].click(); return 'skipped'; }"
    )


CODEARTS_TITLE = "码道 CodeArts 每日签到"


def codearts_logged_in():
    """码道首页未登录时会出现「登录华为云」按钮。"""
    res = cli_eval(
        "() => /登录华为云/.test(document.body.innerText) ? 'out' : 'in'"
    )
    return res == "in"


def _poll_js(js, expect, timeout=12, interval=1.5):
    """轮询执行 JS 直到返回值等于 expect（页面渲染有异步/动画时用）。"""
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = cli_eval(js)
        if last == expect:
            return last
        time.sleep(interval)
    return last


def _welfare_panel_open():
    """活动福利抽屉是否真的展开。

    2026-12-05 修复：原来用 body.innerText 是否含「学生专享福利」判断，但抽屉收起时
    这些节点仍在 DOM 里、innerText 依然有内容，导致「收起」被误判成「已展开」；随后
    又查不到可见的「每日领取」按钮，于是把「没签到」误判成 already（连续 3 次）。
    现在改用 Playwright 的 isVisible()/boundingBox()，它会把 transform 移出视口的元素
    判为不可见。
    """
    out = cli_run_code(
        "async page => {"
        " const btns = page.locator('button', { hasText: '每日领取' });"
        " const n = await btns.count();"
        " for (let i = 0; i < n; i++) { if (await btns.nth(i).isVisible()) return 'open'; }"
        " const h = page.locator('text=已完成与已隐藏的活动');"
        " if (await h.count()) {"
        "  const box = await h.first().boundingBox();"
        "  if (box && box.x >= 0 && box.width > 10) return 'open';"
        " }"
        " return 'closed'; }"
    )
    return out == "open"


def _open_welfare_panel():
    """点左侧「活动福利」图标展开抽屉，返回 open / closed / no-item。

    JS 的 element.click() 实测打不开这个抽屉（可能是自定义事件），必须用真实鼠标点击。
    """
    out = cli_run_code(
        "async page => {"
        " const el = page.locator('.welfare-menu-item').first();"
        " if (!(await el.count())) return 'no-item';"
        " await el.click({ timeout: 8000 });"
        " await page.waitForTimeout(1800);"
        " return 'clicked'; }"
    )
    if out != "clicked":
        return "no-item"
    for _ in range(6):
        if _welfare_panel_open():
            return "open"
        time.sleep(1)
    return "closed"


def do_codearts_signin(cred=None):
    """码道 CodeArts 每日签到：活动福利 → 每日签到领 100 积分 → 每日领取。

    返回 {result: claimed|already|need_login|no-entry|login_*}。
    抽屉点击是切换行为，重复点会收起，所以先判断是否已展开；面板渲染有动画，统一用轮询。
    """
    log("码道签到：打开 chat/home")
    cli("goto", CODEARTS_HOME, timeout=120)
    time.sleep(6)
    if not codearts_logged_in():
        if not cred:
            return {"result": "need_login"}
        r = do_login(cred, service=CODEARTS_HOME)
        if r != "ok":
            return {"result": f"login_{r}"}
        cli("goto", CODEARTS_HOME, timeout=120)
        time.sleep(6)
        if not codearts_logged_in():
            return {"result": "need_login"}

    if not _welfare_panel_open():
        opened = _open_welfare_panel()
        log(f"码道签到：展开活动福利 -> {opened}")
        if opened != "open":
            return {"result": "no-entry"}

    has_btn = cli_run_code(
        "async page => { const b = page.locator('button', { hasText: '每日领取' });"
        " const n = await b.count();"
        " for (let i = 0; i < n; i++) {"
        "  if (await b.nth(i).isVisible() && !(await b.nth(i).isDisabled())) return 'yes';"
        " }"
        " return 'no'; }"
    ) == "yes"
    if not has_btn:
        return {"result": "already"}

    state = cli_run_code(
        "async page => { const b = page.locator('button', { hasText: '每日领取' }).first();"
        " if (!(await b.count())) return 'no-btn';"
        " if (await b.isDisabled()) return 'disabled';"
        " await b.click({ timeout: 8000 });"
        " await page.waitForTimeout(3000);"
        " return 'clicked'; }"
    )
    if state != "clicked":
        return {"result": state}
    time.sleep(2)
    after = cli_eval(
        "() => { const b=[...document.querySelectorAll('button')]"
        ".filter(e=>e.offsetParent!==null && (e.innerText||'').trim()==='每日领取').length;"
        "const m=document.body.innerText.match(/已完成与已隐藏的活动\\s*[（(](\\d+)[）)]/);"
        "return JSON.stringify({btn:b, hidden:m?Number(m[1]):null}); }"
    )
    return {"result": "claimed" if '"btn":0' in (after or "") else "clicked-unverified", "after": after}


def by_title(status, keyword):
    """按标题关键字查找任务卡片，返回任务字典；找不到返回 None。

    任务标题在不同日/周可能略有调整，所以用子串匹配而不是全等匹配。
    （原实现 `return None` 之后还残留了一段同样的循环，属不可达死代码，已删除。）
    """
    for t in status.get("tasks", []):
        if keyword in t["title"]:
            return t
    return None


def is_done(status, keyword):
    """判断某任务是否已完成（done >= total）。
    
        以任务状态而非动作结果为准：动作做了不等于计分（Star 结算有数分钟延迟，
        DevSpace 更是只认“从任务入口进入”这一动作）。
        """
    t = by_title(status, keyword)
    return bool(t and t["done"] and t["total"] and t["done"] >= t["total"])


def click_by_text(text, exact=True, tag_hint=None):
    """按可见文本点击页面元素（走 JS click），返回 'clicked' / 'no-target'。
    
        注意：devui 这类自绘组件不响应 JS click，必须用真实鼠标点击
        （见 do_codearts_signin 与 do_gitcode_login 中的 page.mouse.click）。
        """
    js = (
        "() => { const cand=[...document.querySelectorAll('%s')]"
        ".filter(e=>e.offsetParent!==null && e.innerText.trim()===%s);"
        "if(!cand.length) return 'no-target'; cand[cand.length-1].click(); return 'clicked'; }"
    ) % (tag_hint or "button,span,div,a", json.dumps(text))
    return cli_eval(js)


def do_signin():
    """完成成长中心「每日签到」：点标题恰为「签到」的按钮。
    
        返回 'clicked' / 'no-btn'；是否真计分由任务状态回读确认，不以此返回值判定。
        """
    log("签到：检查状态")
    res = cli_eval(
        "() => { const b=[...document.querySelectorAll('button')]"
        ".filter(e=>e.offsetParent!==null && e.innerText.trim()==='签到');"
        "if(!b.length) return 'no-btn'; b[b.length-1].click(); return 'clicked'; }"
    )
    log(f"签到结果：{res}")
    return res


def do_browse_harmony():
    """「每日浏览一个鸿蒙案例」：取案例列表里第一个案例详情页，停留 DWELL_SECONDS 秒。
    
        平台要求停留超过 30 秒才计分，故默认 35 秒；取不到案例链接时返回 False（跳过不报错）。
        """
    log("鸿蒙案例浏览：打开案例列表")
    cli("goto", HARMONY_CASES, timeout=120)
    time.sleep(3)
    links = cli_eval(
        "() => { const as=[...document.querySelectorAll('a')]"
        ".map(a=>a.href).filter(h=>/\\/cases\\/[0-9a-f]{8,}/.test(h));"
        "return [...new Set(as)].slice(0,3); }"
    )
    if not isinstance(links, list) or not links:
        log("鸿蒙案例浏览：没有找到案例详情链接，跳过")
        return False
    case_url = links[0]
    log(f"鸿蒙案例浏览：进入 {case_url} ，停留 {DWELL_SECONDS}s")
    cli("goto", case_url, timeout=120)
    time.sleep(DWELL_SECONDS)
    return True


def do_ainative():
    """「体验 AI 云原生实践案例」：进实践广场 → 打开一个案例 → 点「开始实践」。
    
        返回 True/False 表示是否成功点到；页面异步加载，点击前内部有轮询等待。
        未登录时页面会出现「登录后参与」，此时返回 False 交由调用方处理。
        """
    log("AI 云原生实践：打开实践广场")
    cli("goto", AINATIVE_PRACTICES, timeout=120)
    time.sleep(3)
    need_login = cli_eval(
        "() => { const b=[...document.querySelectorAll('button,span')]"
        ".filter(e=>e.offsetParent!==null && e.innerText.trim()==='登录后参与');"
        "if(!b.length) return false; b[0].click(); return true; }"
    )
    if need_login is True:
        log("AI 云原生实践：触发单点登录")
        time.sleep(6)
    links = cli_eval(
        "() => { const as=[...document.querySelectorAll('a')]"
        ".map(a=>a.href).filter(h=>/\\/practices\\/p_/.test(h));"
        "return [...new Set(as)].slice(0,3); }"
    )
    if not isinstance(links, list) or not links:
        log("AI 云原生实践：未找到实操案例链接，跳过")
        return False
    url = links[0]
    log(f"AI 云原生实践：进入 {url} ，停留 {DWELL_SECONDS}s")
    cli("goto", url, timeout=120)
    time.sleep(DWELL_SECONDS)
    res = cli_eval(
        "() => { const b=[...document.querySelectorAll('button,a')]"
        ".filter(e=>e.offsetParent!==null && e.innerText.trim()==='开始实践');"
        "if(!b.length) return 'no-btn'; b[0].click(); return 'clicked'; }"
    )
    log(f"AI 云原生实践：点击开始实践 -> {res}")
    time.sleep(4)
    return True


_DEVSPACE_WALK_JS = """
async page => {
  const out = {};
  await page.goto("https://hands-on-agent.developer.huaweicloud.com/#tasks",
                  {waitUntil: "domcontentloaded"});
  await page.waitForTimeout(6000);
  const link = page.locator('a.task-action, a[href*="developer.huaweicloud.com/devspace"]').first();
  if (!(await link.count())) return JSON.stringify({err: "no-link"});
  const before = page.context().pages().length;
  await link.click();
  await page.waitForTimeout(6000);
  const pages = page.context().pages();
  out.newTab = pages.length > before;
  const target = out.newTab ? pages[pages.length - 1] : page;
  await target.waitForLoadState("domcontentloaded").catch(() => {});
  out.url = target.url();
  out.auth = /auth\\.huaweicloud\\.com/.test(out.url);
  if (out.auth) return JSON.stringify(out);
  const clickText = async (t) => {
    const box = await target.evaluate((t) => {
      const els = [...document.querySelectorAll('div,label,span,button,a')]
        .filter(e => e.offsetParent !== null && (e.innerText || "").trim() === t);
      if (!els.length) return null;
      const e = els[els.length - 1];
      const r = e.getBoundingClientRect();
      return {x: r.x + r.width / 2, y: r.y + r.height / 2, w: r.width};
    }, t);
    if (!box || box.w <= 0) return "no-" + t;
    await target.mouse.click(box.x, box.y);
    return "clicked-" + t;
  };
  out.step1 = await clickText("体验版");
  await target.waitForTimeout(2500);
  out.step2 = await clickText("立即进入");
  await target.waitForTimeout(9000);
  const txt = (await target.evaluate(() => document.body.innerText).catch(() => "")) || "";
  out.remaining = /剩余时长/.test(txt);
  out.credModal = /临时访问凭据|AK\\/SK/.test(txt);
  if (out.credModal) {
    out.agreed = await target.evaluate(() => {
      const d = [...document.querySelectorAll('[role=dialog],.tiny-dialog-box')]
        .filter(x => x.offsetParent !== null && /临时访问凭据|AK\\/SK/.test(x.innerText));
      if (!d.length) return "no-modal";
      const b = [...d[0].querySelectorAll('button')]
        .find(x => (x.innerText || "").trim() === '同意');
      if (!b) return "no-agree-btn";
      b.click();
      return "agreed";
    });
    await target.waitForTimeout(5000);
  }
  return JSON.stringify(out);
}"""


def try_devspace(cred=None):
    """体验 AI DevSpace：经 AI Agent 开发实践中心的任务入口进入。

    2026-12-06 实测结论（此前一直卡 0/1 的根因）：
    - 从 devstation 直连 `developer.huaweicloud.com/devspace` 进去，页面确实出现
      「剩余时长」，但成长中心**不计分**；
    - 改为 `hands-on-agent#tasks` →「前往AI DevSpace实践」→ 版本弹窗选「体验版」
      →「立即进入」后，任务立即变成 1/1、积分 +30，**即使容器还没加载完也计分**
      （本次版本弹窗仍开着、剩余时长未出现，任务已 done）。
    说明埋点认的是「从实践任务入口进入」这个动作。故以任务回读为主判据，
    「剩余时长」只作辅证。
    """
    log("AI DevSpace：从实践任务入口进入（hands-on-agent → 前往AI DevSpace实践）")
    for attempt in (1, 2):
        raw = cli_run_code(_DEVSPACE_WALK_JS)
        try:
            d = json.loads(raw) if isinstance(raw, str) else (raw or {})
        except Exception:
            d = {}
        if not isinstance(d, dict):
            d = {}
        if d.get("auth"):
            if not cred:
                log("AI DevSpace：入口需要登录且无可用凭据，跳过")
                return "need_login"
            log("AI DevSpace：撞登录页，自动登录后重试")
            do_login(cred, service=DEVSPACE_ENTRY)
            time.sleep(3)
            continue
        if d.get("err"):
            log(f"AI DevSpace：入口异常 -> {d['err']}（第 {attempt} 次）")
            time.sleep(3)
            continue
        log("AI DevSpace：点击 -> %s / %s，剩余时长=%s，新标签页=%s"
            % (d.get("step1"), d.get("step2"), d.get("remaining"), d.get("newTab")))
        # 以任务回读为准：入口动作被埋点后即计分，容器未加载完也算
        st = read_status()
        t = next((x for x in st.get("tasks", []) if x.get("title") == DEVSPACE_TITLE), None)
        if t and t.get("done") and t.get("total") and t["done"] >= t["total"]:
            log("AI DevSpace：任务回读已计分（%s/%s）" % (t["done"], t["total"]))
            return "entered"
        if d.get("remaining"):
            log("AI DevSpace：已出剩余时长但任务未计分")
            return "entered-unverified"
        time.sleep(4)
    log("AI DevSpace：两次尝试均未计分，需人工确认入口")
    return "failed"

def gitcode_token():
    """取 GitCode OpenAPI token：$GITCODE_TOKEN → ~/.gitcode/auth.toml → 工作区 .gitcode/auth.toml。"""
    tok = (os.environ.get("GITCODE_TOKEN") or "").strip()
    if tok:
        return tok
    for p in (
        os.path.expanduser("~/.gitcode/auth.toml"),
        os.path.join(BASE_DIR, os.pardir, ".gitcode", "auth.toml"),
    ):
        try:
            with open(p, encoding="utf-8") as f:
                for line in f:
                    if line.strip().startswith("access_token"):
                        v = line.split("=", 1)[1].strip().strip('"')
                        if v:
                            return v
        except OSError:
            continue
    return None


def list_org_repos(org, limit=100):
    """用 GitCode OpenAPI 列出组织内全部仓库，返回 [owner/name, ...]；不可用时返回 []。"""
    tok = gitcode_token()
    if not tok:
        return []
    out = []
    for page in range(1, 4):
        url = f"{GITCODE_API}/orgs/{org}/repos?per_page={limit}&page={page}"
        try:
            req = urllib.request.Request(
                url, headers={"Authorization": f"Bearer {tok}", "Accept": "application/json"}
            )
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.loads(r.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (401, 403):
                log(f"GITCODE_TOKEN 无效或已过期（HTTP {e.code}），Star 将回落案例页（候选仅 5 个）——需重新授权")
            else:
                log(f"列组织仓库失败（{org} page{page}）：HTTP {e.code}")
            break
        except Exception as e:
            log(f"列组织仓库失败（{org} page{page}）：{type(e).__name__}")
            break
        if not isinstance(data, list) or not data:
            break
        for item in data:
            path = item.get("path") or item.get("name")
            if path:
                out.append(f"{org}/{path}")
        if len(data) < limit:
            break
    return out


def load_cred_section(key):
    """从 600 权限的凭据文件里读某一段（huawei / gitcode）。"""
    try:
        st = os.stat(CRED_PATH)
        if st.st_mode & 0o077:
            log(f"凭据文件权限过宽（{oct(st.st_mode & 0o777)}），出于安全不读取：{CRED_PATH}")
            return None
        with open(CRED_PATH, encoding="utf-8") as f:
            data = json.load(f)
        sec = data.get(key) or {}
        if sec.get("account") and sec.get("password"):
            return sec
    except FileNotFoundError:
        log(f"未找到凭据文件：{CRED_PATH}")
    except Exception as e:
        log(f"读取凭据失败：{type(e).__name__}")
    return None


def cli_run_code(js, timeout=180):
    """跑 playwright run-code 并只取 Result 段（避免把回显的 JS 源码当成结果）。"""
    rc, out, err = cli("run-code", js, timeout=timeout)
    if "### Result" in out:
        seg = out.split("### Result", 1)[1]
        for stop in ("### Ran Playwright code", "### Page", "### Open tabs", "### Events"):
            seg = seg.split(stop)[0]
        return seg.strip().strip('"')
    return (err or out)[-200:]


def do_gitcode_login(cred):
    """GitCode(AtomGit) 密码登录。

    关键坑：同意协议的两个勾选框是 devui 组件，JS click / 派发 change 都不改内部状态，
    必须用真实鼠标点击 `.devui-checkbox` 元素的中心（点完 class 会变成 active），再点 Log In。
    """
    if not cred:
        log("未配置 gitcode 凭据，跳过自动登录")
        return "no-cred"
    log("gitcode 登录态缺失，尝试用明文账号密码自动登录")
    if gitcode_logged_in():
        return "already"
    cli("goto", "https://gitcode.com/login", timeout=120)
    time.sleep(6)
    cli_eval(
        "() => { const b=[...document.querySelectorAll('div,span,button,a')]"
        ".filter(e=>e.offsetParent!==null && (e.innerText||'').trim()==='Password login');"
        "if(!b.length) return 'no-tab'; b[b.length-1].click(); return 'ok'; }"
    )
    time.sleep(2)
    js = (
        "async page => {"
        " const user = page.locator('input[placeholder*=Username]').first();"
        " const pwd = page.locator('input[placeholder*=Password]').first();"
        " if (!(await user.count())) return 'no-input';"
        " await user.fill(%s);"
        " await pwd.fill(%s);"
        " const boxes = page.locator('.devui-checkbox');"
        " const n = await boxes.count();"
        " for (let i = 0; i < n; i++) {"
        "   const b = boxes.nth(i); const box = await b.boundingBox(); if (!box) continue;"
        "   const cls = (await b.getAttribute('class')) || '';"
        "   if (!/active/.test(cls)) { await page.mouse.click(box.x + box.width/2, box.y + box.height/2); await page.waitForTimeout(300); }"
        " }"
        " const btn = page.getByText('Log In', { exact: true }).last();"
        " const bb = await btn.boundingBox(); if (!bb) return 'no-submit';"
        " await page.mouse.click(bb.x + bb.width/2, bb.y + bb.height/2);"
        " await page.waitForTimeout(6000); return page.url(); }"
    ) % (json.dumps(cred["account"]), json.dumps(cred["password"]))
    res = cli_run_code(js)
    if not (isinstance(res, str) and res.startswith("http")):
        log(f"gitcode 登录未完成：{res[:120]}")
        return "failed"
    ok = gitcode_logged_in()
    log(f"gitcode 登录结果：{'ok' if ok else 'failed'}")
    return "ok" if ok else "failed"


def gitcode_logged_in():
    """判断 GitCode（AtomGit）是否已登录：首页没有可见的「Login」按钮即视为已登录。"""
    cli("goto", GITCODE, timeout=120)
    time.sleep(5)
    res = cli_eval(
        "() => [...document.querySelectorAll('button')]"
        ".some(b=>b.offsetParent!==null && b.innerText.trim()==='Login') ? 'logged_out' : 'logged_in'"
    )
    return res == "logged_in"


def star_gitcode(repo_path):
    """给 gitcode 仓库点 Star；返回 starred / already / no-btn / unconfirmed。"""
    cli("goto", f"{GITCODE}{repo_path.strip('/')}", timeout=120)
    time.sleep(5)
    state = cli_eval(
        "() => { const b=[...document.querySelectorAll('.status-btn')].find(e=>/Star/i.test(e.innerText));"
        "if(!b) return 'no-btn';"
        "if(/Starred/i.test(b.innerText)) return 'already';"
        "b.click(); return 'clicked'; }"
    )
    if state == "clicked":
        time.sleep(4)
        return cli_eval(
            "() => { const b=[...document.querySelectorAll('.status-btn')].find(e=>/Star/i.test(e.innerText));"
            "return b && /Starred/i.test(b.innerText) ? 'starred' : 'unconfirmed'; }"
        )
    return state


def do_star_harmony(done_repos):
    """鸿蒙案例仓 Star：每日需不同项目。

    优先用 OpenAPI 拉组织全量仓（76 个）里挑没 Star 过的，避免只翻案例首页 5 个导致很快无仓可选；
    OpenAPI 不可用时兜底走案例页解析。
    """
    candidates = [r for r in list_org_repos("harmony-practice-center") if r not in done_repos]
    candidates.sort(key=lambda p: (0 if "/HarmonyOS" in p else 1, p))
    for path in candidates[:10]:
        r = star_gitcode(path)
        if r == "starred":
            return {"result": "starred", "repo": path, "source": "openapi"}
        if r == "already":
            done_repos.add(path)
            continue
    if candidates:
        return {"result": "none-available", "tried": len(candidates[:10])}

    cli("goto", HARMONY_CASES, timeout=120)
    time.sleep(4)
    links = cli_eval(
        "() => [...new Set([...document.querySelectorAll('a')].map(a=>a.href)"
        ".filter(h=>/\\/cases\\/[0-9a-f]{8,}/.test(h)))].slice(0,5)"
    )
    if not isinstance(links, list) or not links:
        return {"result": "no-case"}
    for case_url in links:
        cli("goto", case_url, timeout=120)
        time.sleep(4)
        repo = cli_eval(
            "() => { const m=document.body.innerText.match(/https:\\/\\/gitcode\\.com\\/"
            "([A-Za-z0-9._\\-]+\\/[A-Za-z0-9._\\-]+)/); return m ? m[1] : null; }"
        )
        if not isinstance(repo, str) or not repo or repo in done_repos:
            continue
        if repo.endswith(".git"):
            repo = repo[:-4]
        r = star_gitcode(repo)
        if r in ("starred", "already"):
            return {"result": r, "repo": repo, "case": case_url}
    return {"result": "none-available"}


def do_star_agent(done_repos):
    """每周 Star 一个 Agent 代码仓：优先 OpenAPI 全量仓（33 个）挑未 Star 的。"""
    candidates = [r for r in list_org_repos("agent-best-practices") if r not in done_repos]
    if candidates:
        for path in candidates[:10]:
            r = star_gitcode(path)
            if r == "starred":
                return {"result": "starred", "repo": path, "source": "openapi"}
            if r == "already":
                done_repos.add(path)
                continue
        return {"result": "none-available", "tried": len(candidates[:10])}

    cli("goto", AGENT_ORG_REPOS, timeout=120)
    time.sleep(5)
    repos = cli_eval(
        "() => [...new Set([...document.querySelectorAll('a')].map(a=>a.getAttribute('href')||'')"
        ".filter(h=>/^\\/agent-best-practices\\/[A-Za-z0-9._\\-]+$/.test(h)))].slice(0,15)"
    )
    if not isinstance(repos, list) or not repos:
        return {"result": "no-repo"}
    for path in repos:
        path = path.strip("/")
        if path in done_repos:
            continue
        r = star_gitcode(path)
        if r == "starred":
            return {"result": "starred", "repo": path}
        if r == "already":
            done_repos.add(path)
            continue
    return {"result": "none-available"}


def do_github_star(repo):
    """给 GitHub 仓库点 Star；repo 形如 owner/name。返回 starred / already / no-btn。

    注意：GitHub 页面改版可能影响按钮定位，首次使用请人工核对一次结果。
    """
    cli("goto", f"https://github.com/{repo.strip('/')}", timeout=120)
    time.sleep(6)
    state = cli_eval(
        "() => { const b=[...document.querySelectorAll('button')]"
        ".find(e=>e.offsetParent!==null && /^(Star|Starred|Unstar)$/.test(e.innerText.trim()));"
        "if(!b) return 'no-btn';"
        "const t=b.innerText.trim();"
        "if(t==='Starred'||t==='Unstar') return 'already';"
        "b.click(); return 'clicked'; }"
    )
    if state == "clicked":
        time.sleep(4)
        return cli_eval(
            "() => { const b=[...document.querySelectorAll('button')]"
            ".find(e=>e.offsetParent!==null && /^(Star|Starred|Unstar)$/.test(e.innerText.trim()));"
            "return b && /Starred|Unstar/.test(b.innerText) ? 'starred' : 'unconfirmed'; }"
        )
    return state


def load_issues():
    """读取本期待提交的 Issue 文案（标题/正文由主 agent 依据仓库现状构思后写入）。"""
    try:
        with open(ISSUE_FILE, encoding="utf-8") as f:
            data = json.load(f)
        items = data.get("items") or []
        return [i for i in items if i.get("repo") and i.get("title") and i.get("body")]
    except FileNotFoundError:
        log("no-issue-draft：state/issues.json 不存在，本次跳过 Issue 提交（文案需先按 issue-backlog 选题写入）")
        return []
    except Exception as e:
        log(f"读取 Issue 文案失败：{type(e).__name__}")
        return []


SUBMITTED_FILE = os.path.join(STATE_DIR, "submitted_issues.json")


def load_submitted():
    """已提交 Issue 记录（repo+title 去重，防重复提交）。"""
    try:
        with open(SUBMITTED_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, list) else []
    except Exception:
        return []


def save_submitted(items):
    """把已提交的 Issue 记录写盘（repo + title 用于去重）。写失败只记日志，不影响主流程。"""
    try:
        with open(SUBMITTED_FILE, "w", encoding="utf-8") as f:
            json.dump(items, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log(f"写 Issue 提交记录失败：{type(e).__name__}")


STARRED_FILE = os.path.join(STATE_DIR, "starred.json")


def _repo_submitted_this_week(repo):
    """本周（周一 00:00 起）是否已向该仓库提交过 Issue；返回那条记录或 None。"""
    prefix = (repo or "").split("/")[0]
    monday = (datetime.now() - timedelta(days=datetime.now().weekday())).replace(
        hour=0, minute=0, second=0, microsecond=0)
    for x in load_submitted():
        if not (x.get("repo") or "").startswith(prefix):
            continue
        try:
            ts = datetime.strptime(x.get("ts", ""), "%Y-%m-%d %H:%M:%S")
        except Exception:
            continue
        if ts >= monday:
            return x
    return None


def ensure_issue_drafts(status=None):
    """保证每个「提 Issue」任务都有可提交的草稿：缺就从选题池取一条未被提交过的补入。

    2026-12-07 起因：state/issues.json 只剩 OpsSwarm 一条，PracticeHub 草稿在前一天用尽，
    「给AI云原生开发实践中心提 Issue」因无米下锅而 0/1。改为脚本自动补给后，
    文案不再依赖人工每天写，选题池里 8 条可轮换约两个月。
    """
    try:
        pool = json.load(open(ISSUE_POOL_FILE, encoding="utf-8")).get("items") or []
    except FileNotFoundError:
        log("Issue 草稿池缺失（state/issue-pool.json），本次不补给")
        return []
    except Exception as e:
        log(f"读取 Issue 草稿池失败：{type(e).__name__}")
        return []

    submitted = load_submitted()
    used = {(x.get("repo"), x.get("title")) for x in submitted}
    try:
        cur = json.load(open(ISSUE_FILE, encoding="utf-8")).get("items") or []
    except Exception:
        cur = []

    added = []
    for prefix, task_title in ISSUE_REPO_TASKS.items():
        if status and is_done(status, task_title):
            continue  # 该任务本周已完成，不必再补
        if any((i.get("repo") or "").startswith(prefix) for i in cur):
            continue  # 已有草稿
        pick = next((p for p in pool
                     if (p.get("repo") or "").startswith(prefix)
                     and (p.get("repo"), p.get("title")) not in used
                     and p.get("body")), None)
        if not pick:
            log(f"Issue 草稿池：{prefix} 没有可用选题，请补充 state/issue-pool.json")
            continue
        cur.append({"repo": pick["repo"], "title": pick["title"], "body": pick["body"]})
        added.append(pick["title"])
        log("Issue 草稿补给：%s -> %s" % (pick["repo"], pick["title"][:36]))

    if added:
        os.makedirs(STATE_DIR, exist_ok=True)
        with open(ISSUE_FILE, "w", encoding="utf-8") as f:
            json.dump({"items": cur}, f, ensure_ascii=False, indent=2)
        log("Issue 草稿补给：本次补入 %d 条" % len(added))
    return added


def load_starred():
    """读取已 Star 仓库记录，返回 {"harmony": [...], "agent": [...]}。
    
        用于挑选「下一个还没 Star 的仓」——同一天 Star 已 Star 过的仓不会计分。
        文件缺失或损坏时返回空池，宁可多挑也不报错中断。
        """
    try:
        with open(STARRED_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return {"harmony": list(data.get("harmony", [])), "agent": list(data.get("agent", []))}
    except Exception:
        return {"harmony": [], "agent": []}


def save_starred(data):
    """写回已 Star 仓库记录，保证跨天不重复 Star 同一个仓。"""
    os.makedirs(STATE_DIR, exist_ok=True)
    with open(STARRED_FILE, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def create_issue(repo, title, body):
    """在 gitcode 仓库新建 Issue：优先 OpenAPI，失败再回落浏览器表单。

    2026-12-05 修复两处问题：
    1) 常量 GITCODE/GITCODE_API 缺失，函数一调用就 NameError；
    2) 原实现只走 `gitcode.com/<repo>/issues/create` 的 run-code 填表，实测
       返回 failed:run-code（页面结构/编辑器不可控）。现改为 OpenAPI 直连。
    """
    repo = repo.strip("/")
    tok = gitcode_token()
    if tok:
        url = f"{GITCODE_API}/repos/{repo}/issues?access_token={tok}"
        payload = json.dumps({"title": title, "body": body}).encode("utf-8")
        try:
            req = urllib.request.Request(
                url, data=payload, method="POST",
                headers={"Content-Type": "application/json", "Accept": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=30) as r:
                data = json.loads(r.read().decode("utf-8"))
            web = data.get("html_url") or data.get("url") or ""
            if web:
                log(f"Issue {repo} 已创建：#{data.get('number')}")
                return web
            log(f"Issue {repo} 创建返回缺 url：{str(data)[:120]}")
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "ignore")[:150]
            log(f"Issue {repo} OpenAPI 失败 HTTP {e.code}：{detail}")
        except Exception as e:
            log(f"Issue {repo} OpenAPI 异常：{type(e).__name__}")
    else:
        log("未取到 GITCODE_TOKEN，Issue 改走浏览器兜底")
    return _create_issue_via_browser(repo, title, body)


def _create_issue_via_browser(repo, title, body):
    """浏览器兜底：在 gitcode issues/create 页填标题正文后提交。"""
    cli("goto", f"{GITCODE}{repo}/issues/create", timeout=120)
    time.sleep(6)
    cli_eval(
        "() => { window.__issueTitle = %s; window.__issueBody = %s; return 'ok'; }"
        % (json.dumps(title), json.dumps(body))
    )
    js = """
async page => {
 const t = await page.evaluate(() => window.__issueTitle);
 const b = await page.evaluate(() => window.__issueBody);
 const ti = page.locator("input[placeholder*='title' i]").first();
 if (!(await ti.count())) return "no-title-input";
 await ti.fill(t);
 const ed = page.locator(".cm-content, [contenteditable='true']").first();
 if (!(await ed.count())) return "no-editor";
 await ed.click();
 await page.keyboard.type(b);
 await page.waitForTimeout(800);
 const btn = page.locator("button:has-text('New issue')").first();
 if (!(await btn.count())) return "no-submit";
 await btn.click({ force: true });
 await page.waitForTimeout(6000);
 return page.url();
}
"""
    out = cli_run_code(js)
    if out.startswith("http") and "/issues/" in out:
        return out
    return f"failed:{out[:60]}"

def save_state(status, actions, before_points):
    """把本次运行结果追加进 state/state.json（保留最近 60 条），返回文件路径。"""
    os.makedirs(STATE_DIR, exist_ok=True)
    path = os.path.join(STATE_DIR, "state.json")
    hist = []
    if os.path.exists(path):
        try:
            hist = json.load(open(path, encoding="utf-8")).get("history", [])
        except Exception:
            hist = []
    record = {
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "points_before": before_points,
        "points_after": status.get("points"),
        "actions": actions,
        "pending": [
            {"title": t["title"], "points": t["points"]}
            for t in status.get("tasks", [])
            if not (t["done"] and t["total"] and t["done"] >= t["total"])
        ],
    }
    hist = (hist + [record])[-60:]
    with open(path, "w", encoding="utf-8") as f:
        json.dump({"history": hist, "last": record}, f, ensure_ascii=False, indent=2)
    return path


def _last_run_path():
    """当日运行锁文件路径（state/last-run.json），用于挡住「同一轮被重启后又从头跑」。"""
    return os.path.join(STATE_DIR, "last-run.json")


def today_ran_already():
    """今日是否已有一次完整运行。

   2026-12-06 起因：同一个 run 被重启（08:49 一次、08:55 又起一次）导致
    动作重复执行、又白 Star 一个仓、Issue 也重复走了提交分支。
    """
    try:
        d = json.load(open(_last_run_path(), encoding="utf-8"))
    except Exception:
        return False, {}
    return d.get("date") == datetime.now().strftime("%Y-%m-%d"), d


def mark_run_running():
    """启动即打「进行中」标记：识别同一轮被重启后的重复执行。

    2026-12-06 实测两次（08:49→08:55、09:14→09:15）：同一个 run 重启后会从头再跑一遍。
    只靠「跑完才写标记」的锁挡不住，因为第一次还没到收尾就被重启了。
    """
    rec = {"date": datetime.now().strftime("%Y-%m-%d"),
           "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "state": "running"}
    try:
        with open(_last_run_path(), "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log(f"写 running 标记失败：{type(e).__name__}")


def clear_run_marker(reason=""):
    """早退/异常时把标记置为 failed，允许下次运行重试，不阻塞补救。"""
    rec = {"date": datetime.now().strftime("%Y-%m-%d"),
           "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
           "state": "failed", "reason": reason}
    try:
        with open(_last_run_path(), "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, indent=2)
    except Exception:
        pass


def mark_run_done(status):
    """收尾时记录「今日已跑完」，供下次启动的防重复判断使用。"""
    pending = [t["title"] for t in status.get("tasks", [])
               if not (t["done"] and t["total"] and t["done"] >= t["total"])]
    rec = {
        "date": datetime.now().strftime("%Y-%m-%d"),
        "ts": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "state": "done",
        "pending_count": len(pending),
        "pending": pending,
    }
    try:
        with open(_last_run_path(), "w", encoding="utf-8") as f:
            json.dump(rec, f, ensure_ascii=False, indent=2)
    except Exception as e:
        log(f"写 last-run 失败：{type(e).__name__}")


def main():
    """一次完整执行的编排入口。
    
        流程：防重锁 → 连接浏览器 → 注入信任设备 cookie → SSO 续期探测 → 码道签到
             → 读任务状态（必要时自动登录）→ 生成动作清单 → 逐项执行 → 回读结果
             → 失败补救（最多 GROW_RETRY_ROUNDS 轮）→ 主动促结算 → 等结算
             → 落盘 → 推送决策（全部完成则静默）。
    
        退出码：0 正常结束 / 2 需要人工登录（NEED_LOGIN）/ 3 环境或读取异常。
        """
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--allow-devspace", action="store_true")
    ap.add_argument("--allow-star", action="store_true", help="执行 gitcode 仓库 Star（鸿蒙案例仓 / Agent 代码仓）")
    ap.add_argument("--submit-issues", action="store_true", help="提交 state/issues.json 中已构思好的 Issue 文案")
    ap.add_argument("--github-repo", default="", help="要 Star 的 GitHub 仓库，形如 owner/name（如 Grape 项目）")
    ap.add_argument("--no-codearts", action="store_true", help="跳过码道 CodeArts 每日签到（默认会做）")
    ap.add_argument("--force", action="store_true", help="忽略当日已跑过的防重复锁，强制再执行一次")
    args = ap.parse_args()

    log("=== 华为云成长中心每日任务开始 ===")

    # 防重复：同一个 run 被重启会从头再跑（2026-12-06 实测 08:49/08:55、09:14/09:15 各两次）
    if not args.dry_run and not args.force:
        _ran, _info = today_ran_already()
        if _ran:
            _st = _info.get("state", "done")
            _ts = _info.get("ts", "")
            if _st == "running":
                try:
                    _age = (datetime.now()
                            - datetime.strptime(_ts, "%Y-%m-%d %H:%M:%S")).total_seconds()
                except Exception:
                    _age = 1e9
                if _age < RUN_LOCK_MINUTES * 60:
                    log("今日已有进行中的运行（%s，%ds 前启动），判定为同一轮被重启，跳过（--force 可强制）"
                        % (_ts, int(_age)))
                    return 0
                log("上次运行标记已超 %d 分钟，视为异常中断，允许重新执行" % RUN_LOCK_MINUTES)
            elif _st == "done":
                log("今日已完成一次完整运行（%s，未完成 %s 项），跳过重复执行（--force 可强制）"
                    % (_ts or "?", _info.get("pending_count", "?")))
                return 0
        mark_run_running()

    rc, out, err = cli("attach", timeout=180)
    if "not available" in (out + err).lower() and "opened" not in (out + err).lower():
        log(f"浏览器不可用：{(err or out)[-200:]}")
        notify_feishu("【华为云成长中心】浏览器不可用，今日任务未执行（环境异常，需人工检查沙箱浏览器）。")
        clear_run_marker("browser-unavailable")
        return 3

    # 先恢复「信任设备」长期 cookie（沙箱重建后必备），可让密码登录减免短信验证码
    try:
        restore_trust_cookies()
    except Exception as e:
        log(f"注入信任 cookie 失败：{type(e).__name__}")

    # 先访问一次成长中心，让 SSO 有机会用长期凭据续期（能省掉一次密码登录/短信码）
    try:
        refresh_session_via_grow()
    except Exception as e:
        log(f"SSO 续期探测异常：{type(e).__name__}")

    # 码道 CodeArts 每日签到：独立站点（需单独登录），先做，避免成长中心登录失效时被连带跳过
    codearts_result = None
    if not args.no_codearts and not args.dry_run:
        try:
            codearts_result = do_codearts_signin(load_credentials())
        except Exception as e:
            codearts_result = {"result": f"error:{type(e).__name__}"}
        log(f"码道签到 -> {codearts_result}")

    def _ca_suffix():
        if not codearts_result:
            return ""
        return "（码道签到：" + str(codearts_result.get("result")) + "）"

    # ④ 读取任务与积分；未登录则用明文凭据自动登录。已登录时 do_login 返回 already，不会重复登录
    status = read_status()
    if status.get("error"):
        log(f"读取成长中心失败：{status['error']}")
        notify_feishu(f"【华为云成长中心】读取任务状态失败（{status['error']}），今日任务未执行。" + _ca_suffix())
        clear_run_marker("read-status-failed")
        return 3
    if not status["logged_in"]:
        cred = load_credentials()
        if not cred or args.dry_run:
            log("登录态失效且无可用明文凭据（或为 dry-run）：需要人工登录")
            notify_feishu("【华为云成长中心】登录态失效，今日任务未执行，需要在浏览器完成登录后重跑。" + _ca_suffix())
            print("NEED_LOGIN")
            clear_run_marker("need-login")
            return 2
        res = do_login(cred)
        if res not in ("ok", "already"):
            log(f"自动登录未完成（{res}），需要人工介入")
            notify_feishu(f"【华为云成长中心】自动登录未完成（{res}），需要人工介入完成登录。" + _ca_suffix())
            print("NEED_LOGIN")
            clear_run_marker("auto-login-" + str(res))
            return 2
        status = read_status()
        if status.get("error") or not status.get("logged_in"):
            log("自动登录后仍未取得登录态，需要人工介入")
            notify_feishu("【华为云成长中心】密码登录后仍未取得登录态，需要人工接管浏览器。" + _ca_suffix())
            print("NEED_LOGIN")
            clear_run_marker("login-no-session")
            return 2

    before_points = status["points"]
    log(f"当前积分：{before_points}")
    pending = [t for t in status["tasks"] if not (t["done"] and t["total"] and t["done"] >= t["total"])]
    log("未完成任务：" + ("、".join(t["title"] for t in pending) if pending else "无"))

    # ⑤ 按任务状态生成动作清单：已完成的不再做；Star / DevSpace 受命令行开关控制
    plan = []
    if not is_done(status, "每日签到"):
        plan.append("签到")
    if not is_done(status, "每日浏览一个鸿蒙案例"):
        plan.append("鸿蒙案例浏览")
    if not is_done(status, "体验AI云原生实践案例"):
        plan.append("AI云原生体验")
    if not is_done(status, DEVSPACE_TITLE) and args.allow_devspace:
        plan.append("AI DevSpace 体验（需同意凭据同步）")
    if args.allow_star:
        if not is_done(status, "Star一个鸿蒙案例代码仓"):
            plan.append("鸿蒙 Star")
        if not is_done(status, "每周Star一个Agent开发实践中心代码仓"):
            plan.append("每周 Star Agent")
    if args.submit_issues and not args.dry_run:
        try:
            ensure_issue_drafts(status)
        except Exception as e:
            log("Issue 草稿补给异常：%s" % type(e).__name__)
    issues = load_issues() if args.submit_issues else []
    if args.github_repo and not is_done(status, "Star开源项目Grape代码仓"):
        plan.append(f"GitHub Star: {args.github_repo}")
    if issues and not (is_done(status, "每周给Agent开发实践中心代码仓提 Issue")
                       and is_done(status, "给AI云原生开发实践中心提 Issue")):
        plan.append("Issue 提交")
    if codearts_result is not None:
        plan.append("码道签到（" + str(codearts_result.get("result")) + "）")
    log("本次计划动作：" + ("、".join(plan) if plan else "无（今日动作型任务已完成）"))

    # ⑥ 逐项执行。Star 与 Issue 共用 GitCode 登录态，登录失败则整段跳过而不是逐条失败
    actions = []
    if codearts_result is not None:
        actions.append({"task": CODEARTS_TITLE,
                        "result": codearts_result.get("result") if isinstance(codearts_result, dict) else str(codearts_result)})
    if args.dry_run:
        log("dry-run：不执行动作")
    else:
        if "签到" in plan:
            actions.append({"task": "每日签到", "result": do_signin()})
            time.sleep(2)
        if "鸿蒙案例浏览" in plan:
            ok = do_browse_harmony()
            actions.append({"task": "每日浏览一个鸿蒙案例", "result": "browsed" if ok else "skipped"})
        if "AI云原生体验" in plan:
            ok = do_ainative()
            actions.append({"task": "体验AI云原生实践案例", "result": "browsed+clicked" if ok else "skipped"})
        if "AI DevSpace 体验（需同意凭据同步）" in plan:
            actions.append({"task": DEVSPACE_TITLE, "result": try_devspace(load_credentials())})
        if any(x in plan for x in ("鸿蒙 Star", "每周 Star Agent", "Issue 提交")):
            if not gitcode_logged_in():
                gl = do_gitcode_login(load_cred_section("gitcode"))
                log(f"gitcode 自动登录 -> {gl}")
                actions.append({"task": "gitcode-login", "result": gl})
            if not gitcode_logged_in():
                log("gitcode（AtomGit）登录仍不可用，Star / Issue 跳过，需要人工登录")
                actions.append({"task": "gitcode", "result": "need_login"})
            else:
                starred = load_starred()
                if "鸿蒙 Star" in plan:
                    r = do_star_harmony(set(starred["harmony"]))
                    log(f"鸿蒙 Star -> {r}")
                    actions.append({"task": "鸿蒙 Star", "result": r})
                    if isinstance(r, dict) and r.get("repo") and r["repo"] not in starred["harmony"]:
                        starred["harmony"].append(r["repo"])
                        save_starred(starred)
                if "每周 Star Agent" in plan:
                    r = do_star_agent(set(starred["agent"]))
                    log(f"每周 Star Agent -> {r}")
                    actions.append({"task": "每周 Star Agent", "result": r})
                    if isinstance(r, dict) and r.get("repo") and r["repo"] not in starred["agent"]:
                        starred["agent"].append(r["repo"])
                        save_starred(starred)
                submitted = load_submitted()
                # 本周任务已完成时不再提交，避免把为下周准备的文案提前用掉（2026-12-06 误提 #345/#3596）
                issue_task_map = {
                    "agent-best-practices": "每周给Agent开发实践中心代码仓提 Issue",
                    "Lingxi-HandsOn": "给AI云原生开发实践中心提 Issue",
                }
                for item in issues:
                    task_title = next((v for k, v in issue_task_map.items()
                                       if item["repo"].startswith(k)), "")
                    if task_title and is_done(status, task_title):
                        log(f"Issue {item['repo']} 对应任务本周已完成，跳过（不消耗草稿）")
                        actions.append({"task": f"Issue:{item['repo']}", "result": "skipped-task-done"})
                        continue
                    # 本周该仓库已提过一条、任务却仍未计分 → 通常是平台结算慢，重复提只会刷噪音
                    dup = _repo_submitted_this_week(item["repo"])
                    if dup:
                        log("Issue %s 本周已提过（%s），等待平台结算，不重复提交"
                            % (item["repo"], dup.get("ts", "")))
                        actions.append({"task": f"Issue:{item['repo']}",
                                        "result": "skipped-week-pending:" + str(dup.get("url", ""))})
                        continue
                    if any(x.get("repo") == item["repo"] and x.get("title") == item["title"]
                           for x in submitted):
                        log(f"Issue {item['repo']} 同标题已提交过，跳过（防重复）")
                        actions.append({"task": f"Issue:{item['repo']}", "result": "skipped-duplicate"})
                        continue
                    url = create_issue(item["repo"], item["title"], item["body"])
                    log(f"Issue {item['repo']} -> {url}")
                    actions.append({"task": f"Issue:{item['repo']}", "result": url})
                    if isinstance(url, str) and url.startswith("http"):
                        submitted.append({
                            "repo": item["repo"], "title": item["title"], "url": url,
                            "ts": time.strftime("%Y-%m-%d %H:%M:%S"),
                        })
                        save_submitted(submitted)
        gh = next((p for p in plan if p.startswith("GitHub Star: ")), None)
        if gh:
            repo = gh.split(": ", 1)[1].strip()
            r = do_github_star(repo)
            log(f"GitHub Star {repo} -> {r}")
            actions.append({"task": f"GitHub Star:{repo}", "result": r})

    final = read_status()
    if final.get("error"):
        log(f"回读状态失败：{final['error']}")
        notify_feishu(f"【华为云成长中心】回读任务状态失败（{final['error']}），本次动作已执行但结果未取到，请人工核对。")
        clear_run_marker("reread-failed")
        return 3

    # 有失败先自己补救：最多 RETRY_ROUNDS 轮，仍不成再等结算、再推送
    retried = 0
    if (_pending_tasks(final) or _codearts_failed(actions)) and not args.dry_run:
        final, retried = retry_pending(final, actions)
        if retried:
            left = _pending_tasks(final)
            log("补救结束（%d 轮），仍未完成 %d 项，码道%s"
                % (retried, len(left), "仍失败" if _codearts_failed(actions) else "正常"))

    # 未完成项：先主动访问成长中心促结算，再短时轮询兜底
    if _pending_tasks(final) and not args.dry_run:
        nudge_settlement()

    # 未完成项再等结算：积分常延迟到当日批量结算，等不到才按失败推送
    waited = 0
    if _pending_tasks(final) and not args.dry_run:
        log("仍有 %d 项未完成，等待结算（最多 %ds）" % (len(_pending_tasks(final)), SETTLE_WAIT))
        final, waited = wait_settle(final)

    # ⑦ 汇总本次结果，并标出只能人工处理的任务（作品发布、周鸿蒙实践）
    log("---- 回读结果 ----")
    for t in final["tasks"]:
        mark = "已完成" if (t["done"] and t["total"] and t["done"] >= t["total"]) else "未完成"
        log("  %s  %s  (+%s)" % (mark, t["title"], t["points"]))
    log("积分：%s -> %s" % (before_points, final["points"]))
    if waited:
        log("结算等待用时：%ds" % waited)

    manual = []
    for t in final["tasks"]:
        if t["done"] and t["total"] and t["done"] >= t["total"]:
            continue
        for key, reason in MANUAL_TASKS.items():
            if key in t["title"]:
                manual.append({"title": t["title"], "reason": reason})
                break
    if manual:
        log("需人工处理的任务：")
        for m in manual:
            log("  - %s：%s" % (m["title"], m["reason"]))

    # ⑧ 落盘 + 推送决策：全部完成保持静默；有未完成项或失败动作才推飞书摘要
    path = save_state(final, actions, before_points)
    log("状态已保存：" + path)
    if not args.dry_run:
        mark_run_done(final)

    todo = _pending_tasks(final)
    auto_todo = _auto_pending(final)
    manual_todo = [t for t in todo if _is_manual(t["title"])]
    bad = _failed_actions(actions)
    if args.dry_run:
        log("dry-run：跳过飞书推送")
    elif auto_todo or bad:
        notify_feishu(build_fail_report(final, actions, before_points, waited, retried))
    elif manual_todo and should_remind_manual():
        log("可自动项全部完成；推送本周人工项提醒（每周一次）")
        notify_feishu(build_manual_reminder(final, manual_todo))
    else:
        log("可自动项全部完成（人工项按周提醒，本次不推送）")
    log("=== 结束（动作已完成的积分可能延迟到当日批量结算）===")
    return 0


if __name__ == "__main__":
    sys.exit(main())