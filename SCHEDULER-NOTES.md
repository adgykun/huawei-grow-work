# 定时任务参考结论（给调度 agent 看，避免重复踩坑）

> 全部为 2026-12-03 ~ 12-05 实测结论。改动前请先看这里，不要重新验证这些已经证伪的思路。
> 本文件不含任何凭据值，凭据位置见最后一节。

## 1. 登录：三套站点、互不共享登录态

| 站点 | 入口 | 说明 |
|---|---|---|
| 成长中心 | `grow.developer.huaweicloud.com` | 11 项任务、积分账本 |
| 码道 CodeArts | `devcloud.cn-north-4.huaweicloud.com/chat/home` | 每日签到 100 **码道**积分，不进成长中心账 |
| 开发者空间 | `devstation.developer.huaweicloud.com/aidevspace` | 与成长中心不共享登录态 |

三套都要各自走 `auth.huaweicloud.com/authui/login?service=…`。脚本里已有 `login_url_for(service)` / `do_login(cred, service=)`。

## 2. 长期 cookie 不能免登录（重要，别再试）

- `cbc-sid`（域 `.huaweicloud.com`）实际过期 **2027-12-04**，约 364 天
- `hwid_cas_sid`（域 `.id1.cloud.huawei.com`）实际过期 **2028-01-08**，约 399 天
- 但用它们请求业务接口无效。四组对照（`hdgrowservice/user/info`）：
  - 仅 WAF cookie → 401 `{"code":10001,"message":"未登录或登录已过期"}`
  - + `cbc-sid` → 401
  - + `cbc-sid` + `hwid_cas_sid` → 401
  - 浏览器全量 cookie（含 `SessionID`、`csrf-eco`）→ 401
- 结论：服务端判的是会话票据，不看 cookie 存在性。长期 cookie 只是 CAS 侧身份/信任设备标识，能减少 auth 站的二次验证，**不能**让业务接口免登录。
- 相关旁证：社区文章 `bbs.huaweicloud.com/blogs/520910` 记录过同样实测（会话失效时 cookie 仍在、接口仍 403）。

## 3. 会话寿命与验证码

- 实测：09:52 登录（并选了「信任此浏览器」）→ 20:07 会话已失效，**不足 10 小时**。
- 所以每天一次的定时任务基本都会碰到会话过期，靠密码登录重建，这是正常路径。
- 「信任此设备」已设。若脚本输出 `need_sms` / `login_need_sms`，说明风控要求短信码：需要用户给码，**不要反复重试密码**（会加重风控）。

## 4. 码道签到：判定逻辑已修，别再被 already 骗

- 旧实现：用 `body.innerText` 是否含「学生专享福利」判抽屉展开 → 抽屉收起时节点仍在 DOM，innerText 照样有内容 → 误判「已展开」；再用 `offsetParent` 找「每日领取」按钮 → 元素被 transform 移出视口时失效 → 找不到按钮 → 误判 `already`。
- 后果：2026-12-05 连续三次 `already` 全是误判，实际当天未签到，靠人工补领。
- 现实现：`_welfare_panel_open()` 用 Playwright `isVisible()/boundingBox()`；`_open_welfare_panel()` 用真实鼠标点击展开（JS `element.click()` 打不开）；领取用 locator 真实点击。
- 若日志出现 `码道签到：展开活动福利 -> no-entry/closed`，说明抽屉入口结构变了，需人工确认，**不要当成已完成**。

## 5. 体验 AI DevSpace：必须从任务入口进

路径：成长中心 →「去完成」→ `hands-on-agent.developer.huaweicloud.com` →「前往AI DevSpace实践」→ 版本弹窗 → 体验版 → 立即进入 → `devstation …/aidevspace`。
成功判据：页面出现「剩余时长」。若被弹到 `auth.huaweicloud.com`，脚本会自动登录后重试一次。

额度口径：体验版「不消耗任何额度」，每次会话 3 小时到点释放、**数据不保留**；持久化版核时计费，初始赠送 **8000 核时**。

## 6. 积分结算有延迟

当日批量结算。动作做完回读可能仍显示「未完成」（例如 09:12 Star 成功、09:13 回读仍未完成、09:17 才变已完成）。脚本会最多等 300s（`GROW_SETTLE_WAIT`），仍有未完成才推失败摘要。

## 7. 推送与补救策略

- 顺序：执行动作 → 自动补救（≤ 2 轮，`GROW_RETRY_ROUNDS`）→ 等结算（≤ 300s）→ 判定
- 全部完成且无失败动作 → **不推送**（预期行为，不要当异常）
- 仍未完成 / 有失败动作 → 推一条失败摘要（未完成清单 + 失败动作 + 积分变化），顶部有「码道签到：xxx」行
- 需人工项不参与补救：每周鸿蒙实践（容器内要确认 CodeArts CLI 命令权限）、作品发布（需素材）

## 8. GitCode 链路（Star / Issue）

- 曾因 4 个模块级常量定义缺失（`GITCODE`、`GITCODE_API`、`AGENT_ORG_REPOS`、`ISSUE_FILE`）导致 `NameError`，已补齐。
- Issue 改走 OpenAPI：`POST {GITCODE_API}/repos/{owner}/{repo}/issues?access_token=…`，网页表单只作兜底。
- 提交按 `repo + title` 去重（`state/submitted_issues.json`），补救阶段也去重。
- 鸿蒙 Star 从 `harmony-practice-center` 组织仓池轮换（实测 76 个仓、68 个含 HarmonyOS），不再只靠案例页那 5 个。

## 9. 凭据位置（只记位置，不记值）

| 内容 | 路径 | 权限 |
|---|---|---|
| 华为云账号密码 | `~/.config/hwc-grow/credentials.json` | 600 |
| GitCode token | `~/.gitcode/auth.toml` | 600 |
| 飞书 webhook | `~/.config/hwc-grow/feishu.json` | 600 |

⚠️ 本仓库是公开仓（`gitcode.com/adgykun/huawei-grow-work`），**任何凭据值都不得写入本目录下的文件**，也不得打印到日志或汇报里。