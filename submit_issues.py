#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
向 gitcode（AtomGit）仓库提交 Issue —— 小工具，供 grow_daily.py 调用或单独运行。

用法：
  python3 submit_issues.py                # 提交 state/issues.json 里全部条目
  python3 submit_issues.py --dry-run      # 只打印待提交内容
  python3 submit_issues.py --repo owner/name --title "..." --body "..."

依赖：已登录的云端浏览器（dumate-browser-use 的 playwright-cli wrapper）。
输出：每条结果一行 `repo -> 结果`，成功时结果为 issue URL。
"""

import argparse
import json
import os
import subprocess
import sys
import time

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
ISSUE_FILE = os.path.join(BASE_DIR, "state", "issues.json")
BROWSER_SKILL_DIR = os.environ.get(
    "BROWSER_SKILL_DIR",
    "/home/work/dumate/dc862184a48c4e99a5507f028b4a515a/workspace/skills/official/dumate-browser-use",
)
CLI = os.path.join(BROWSER_SKILL_DIR, "scripts", "playwright-cli")


def cli(*args, timeout=180):
    """调用 playwright-cli wrapper，返回 (returncode, stdout, stderr)；超时统一返回 124。"""
    try:
        p = subprocess.run([CLI, *args], cwd=BROWSER_SKILL_DIR,
                           capture_output=True, text=True, timeout=timeout)
        return p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        return 124, "", "timeout"


def parse_result(out):
    """从 wrapper 输出里取出 Result 段。"""
    if "### Result" not in out:
        return None
    seg = out.split("### Result", 1)[1]
    for stop in ("### Ran Playwright code", "### Page", "### Open tabs"):
        seg = seg.split(stop)[0]
    seg = seg.strip()
    try:
        return json.loads(seg)
    except Exception:
        return seg.strip('"')


def create_issue(repo, title, body):
    """在 GitCode 仓库的网页表单里新建 Issue，返回 Issue URL 或 'failed:<原因>'。
    
        失败原因来自页面内的判定（no-title-input / no-editor / no-submit-btn / submit-disabled），
        便于从日志直接看出卡在表单的哪一步。
        """
    url = f"https://gitcode.com/{repo.strip('/')}/issues/create"
    cli("goto", url, timeout=120)
    time.sleep(6)
    js = f"""async page => {{
  const ti = page.locator('input[placeholder*="title of the issue"]').first();
  if (!(await ti.count())) return 'no-title-input';
  await ti.fill({json.dumps(title)});
  const ed = page.locator('.cm-content').first();
  if (!(await ed.count())) return 'no-editor';
  await ed.click();
  await page.keyboard.type({json.dumps(body)});
  await page.waitForTimeout(1000);
  const btn = page.locator('button:has-text("New issue")').first();
  if (!(await btn.count())) return 'no-submit-btn';
  if (await btn.isDisabled()) return 'submit-disabled';
  await btn.click({{ force: true }});
  await page.waitForTimeout(8000);
  return page.url();
}}"""
    # run-code 回显里含 JS 源码，必须只取 Result 段，否则会把 no-title-input 之类字面量当结果
    rc, out, err = cli("run-code", js, timeout=240)
    res = parse_result(out)
    if isinstance(res, str) and res.startswith("http"):
        return res
    if isinstance(res, str):
        return f"failed:{res}"
    return f"failed:{(err or out)[-120:]}"


def main():
    """命令行入口：给了 --repo/--title/--body 就提交单条，否则提交 state/issues.json 全部条目。
    
        成功的条目会追加到 state/submitted_issues.json，供 grow_daily.py 去重使用。
        """
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--repo")
    ap.add_argument("--title")
    ap.add_argument("--body")
    args = ap.parse_args()

    items = []
    if args.repo and args.title and args.body:
        items = [{"repo": args.repo, "title": args.title, "body": args.body}]
    else:
        try:
            with open(ISSUE_FILE, encoding="utf-8") as f:
                items = [i for i in json.load(f).get("items", [])
                         if i.get("repo") and i.get("title") and i.get("body")]
        except FileNotFoundError:
            print(f"未找到 {ISSUE_FILE}")
            return 1

    if not items:
        print("没有待提交的 Issue")
        return 0

    for it in items:
        print(f"== {it['repo']}: {it['title']}")
        if args.dry_run:
            print(it["body"][:200].replace("\n", " "))
            continue
        r = create_issue(it["repo"], it["title"], it["body"])
        print(f"{it['repo']} -> {r}")
        if r.startswith("http"):
            rec = os.path.join(BASE_DIR, "state", "submitted_issues.json")
            hist = []
            if os.path.exists(rec):
                try:
                    hist = json.load(open(rec, encoding="utf-8"))
                except Exception:
                    hist = []
            hist.append({"repo": it["repo"], "title": it["title"], "url": r,
                         "ts": time.strftime("%Y-%m-%d %H:%M:%S")})
            json.dump(hist, open(rec, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())