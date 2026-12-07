# huawei-grow-work

华为云**开发者成长中心**每日任务自动化脚本的代码归档。基于 Playwright 驱动浏览器完成每日/每周任务（签到、案例浏览、云原生体验、DevSpace 体验、鸿蒙 Star、Issue 提交等），码道 CodeArts 每日签到，并通过飞书机器人推送结果与异常告警。

> **当前状态：仅存放代码，未配置任何运行。** 本仓库没有 GitHub Actions 工作流，不会自动执行任何任务。

## 文件结构

| 文件 | 作用 |
|---|---|
| `grow_daily.py` | 主脚本：登录守卫、任务执行、自动补救、结算等待、告警推送、防重锁 |
| `submit_issues.py` | Issue 文案提交的独立入口 |
| `SCHEDULER-NOTES.md` | 调度与故障排查笔记（只记录路径与做法，不含任何凭据值） |
| `每日任务执行记录.md` | 每日执行结果的人工记录 |
| `state/` | 运行状态：任务快照、已 Star 仓库、已提交 Issue（用于去重）、Issue 文案池 |
| `state/issue-pool.json` | Issue 选题池：脚本在缺少某仓库草稿时自动取一条未提交过的补入，不再依赖人工每天写文案 |
| `docs/task-coverage.md` | 任务覆盖说明：每项任务的自动化程度、计分判定路径与已知限制 |

## 代码注释约定

- 每个函数都有 docstring，写清**做什么、为什么这样做、返回值含义**，不写“参数 a 是 a”这类无信息的话；
- 关键判定与容错分支加行内注释，尤其踩过坑的地方：DevSpace 只认“从任务入口进入”、Star 结算有数分钟延迟、devui 组件必须真实鼠标点击、`read_status` 需等积分元素就绪；
- 注释里保留实测日期（如“2026-12-06 实测”），便于以后判断该结论是否仍然成立；
- 只加注释不改逻辑——改动后可用「剥掉 docstring 后比较 AST」的方式证明逻辑零变更。

## 凭据策略

**任何凭据都不入库，也不写入日志。** 运行环境需自备以下文件（权限 600）：

- `~/.config/hwc-grow/credentials.json` — 华为云与 GitCode 账号
- `~/.config/hwc-grow/feishu.json` — 飞书机器人 webhook
- `~/.config/hwc-grow/trust-cookies.json` — 「信任设备」长期 cookie（仅用于减少短信验证码，不能免登录）

已通过 `.gitignore` 排除 `logs/`、`__pycache__/`、本地备份与上述凭据文件。

## 运行方式（仅供参考，本仓库不自动运行）

```bash
python3 grow_daily.py --allow-devspace --allow-star --submit-issues
```

可用环境变量：

| 变量 | 默认 | 说明 |
|---|---|---|
| `GROW_SETTLE_WAIT` | 90 | 未完成项等待结算的秒数 |
| `GROW_RUN_LOCK_MIN` | 45 | 当日「运行中」锁的有效期（分钟），防同一轮被重启后重复执行 |
| `GROW_RETRY_ROUNDS` | 2 | 失败项自动补救轮数 |

## 迁移注意

浏览器层当前通过 `playwright-cli`（DuMate 的 dumate-browser-use 技能）连接远程 CDP 沙箱，路径由 `BROWSER_SKILL_DIR` 指定。迁移到其他机器或 CI 时，需把这一层替换为标准 Playwright API，并注意：

1. **登录仍需密码**：长期 cookie 只降低验证码概率，换不到登录态（已实测四种 cookie 组合均 401）；
2. **避免高频登录**：短时间内多次密码登录会触发风控，把登录推成短信验证码；
3. **状态需持久化**：`state/` 目录决定 Star 轮换与 Issue 去重，丢状态会导致重复提交。