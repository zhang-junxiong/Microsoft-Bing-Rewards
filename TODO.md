# TODO / 后续改造

> 记录时间：2026-11-29  
> 背景：用户实测“除了搜索，其他任务都没有做”。调研同类项目后确认，核心原因不是选择器没调好，而是任务触发方式和完成校验方式不对。

## 实现状态（v0.8.1）

### v0.8.1 本轮完成（登录入口）

- [x] 新电脑上「浏览器一闪就没、找不到登录入口」：奖励页 `goto` 失败时原代码会 `shutdown()` 关掉浏览器，用户没有任何地方登录；现在保留窗口并提示手动打开 `rewards.bing.com`
- [x] 概览页顶部常驻「登录 Microsoft 账户」按钮 + 未登录黄色提示条（含「打开登录页」）
- [x] 窗口按屏幕自适应（最小 860×560），修复小屏 + 125% 缩放裁掉登录按钮
- [x] 内置 Chrome 启动失败时回退系统 Chrome/Edge；启动后 `bring_to_front`
- [x] 修复单元测试在本地 0:00–8:00 偶发失败（本地日期与 Rewards 配额日不一致）

## 实现状态（v0.8.0）

### v0.8.0 本轮完成（积分显示 / 自动兑换 / Gitee 更新）

- [x] 定位「登录了但积分余额一直是 —」：`#id_rc` / `#availablePoints` 只存在于旧页头，2026 版 `rewards.bing.com` 页面上没有，`getuserinfo` 又会 302 到登录页，于是所有来源同时失败
- [x] 新增 `app/balance.py`：四级读取（`getuserinfo` → DOM 含 `aria-label` → Bing 弹层 `window.flyoutViewModel` → dapi），记录命中的来源，失败时保留各来源原因
- [x] 完整读取（运行开始/结束、手动刷新）优先走弹层，因为只有它带 `userAutoRedeemItem`（自动兑换）和订单数；任务校验仍走快速读取，不额外开标签页
- [x] 新增 `app/balance_history.py`：按账号保存最近 200 次余额，一次减少超过阈值（默认 500）只提醒一次
- [x] 概览新增「积分与兑换」卡片：余额历史、增减、来源、自动兑换警告、兑换记录入口；读取失败时显示上次成功值而不是「—」
- [x] 1.9 万积分消失的原因确认：Microsoft Rewards 官方「自动兑换」触发（用户侧设置），本工具没有兑换代码；现在会在日志、界面和 Webhook 中明确提示
- [x] 新增 `app/updater.py` + 关于页「更新」：Gitee Release / JSON 清单、版本比较、SHA-256 校验、`_update` 暂存、`apply-update.bat` 退出后替换并重启
- [x] 新增 `tools/make_update.py`：把 `dist/BingRewardsDesktop/` 打成 zip 并生成带 sha256 的 `latest.json`
- [x] 配置新增 `update_repo` / `update_manifest_url` / `check_updates_on_start` / `balance_drop_alert`
- [x] 顺带修复 Windows 并发写 `account-bindings.json` 时的 `PermissionError`（文件锁打开失败会重试）
- [x] 验证：190 项单元测试通过；界面截图确认积分卡片、自动兑换警告、设置页更新分组；沙箱实测替换脚本能覆盖文件、清掉旧 `_internal` 文件、保留 `config.json`

### v0.6.0 本轮完成（后台挂机 / 账号显示 / 打卡任务）

- [x] 「浏览器档案」与真实微软账号分离显示；账号名从页头 `aria-label` 读取并写入 `profile-names.json`（仅显示，不影响账号归属）
- [x] 后台挂机模式：每轮 2–3 次搜索 + 1–2 个任务，轮间隔 ~30 分钟（±20%），搜索间隔 ~40 秒（0.5–1.5x）
- [x] 收敛条件：达到每日搜索目标且无待办任务 / 连续 3 轮无确认 / 满 24 轮
- [x] 打卡任务（quest）纳入执行：`/earn/quest/...` 页面 trusted click 当日步骤，按进度 `x/y` 确认
- [x] 打卡步骤当天只尝试一次，避免月卡「需等 24 小时」的步骤每轮空转
- [x] 验证：挂机两轮收敛（2 + 1 次搜索后结束）、quest 进度推进（Discord 0→2/4、桌面奖励 0→1/8）、界面截图

### v0.5.2 本轮完成（登录按钮假死 / 冷启动耗时）

- [x] 「打开奖励页并登录」「检查登录状态」改为后台线程 + 队列回主线程，按钮置灰并显示进行中提示
- [x] 修复 Tk 主线程被 Playwright 阻塞导致的 Windows「无响应」
- [x] 邻端口探测从 6 端口 × 3 地址 × 1s 改为 2 地址 × 0.25s，冷启动 33s → 约 12s
- [x] 实测：UI 心跳最大间隔 0.16s；任务运行期间禁止重复打开浏览器

### v0.5.1 本轮完成（任务数据源修复 / 复选框语义）

- [x] 定位「其他任务都没做」的真因：2026 版 dashboard 不再调用 `/api/getuserinfo`，旧端点 302 到登录页，`fetch` 报 `TypeError: Failed to fetch`，快照为空导致任务阶段整段跳过
- [x] 任务与积分改从渲染后的卡片读取（`a[href*='rnoreward=1']`，`BTDSUOID` 或链接哈希作 offerId），旧 API 留作兜底
- [x] 完成校验改为积分是否增加（点击前后对比页头积分），不再依赖失效的 `complete` 字段
- [x] 真实账号实测：第 1 个 Daily Set 任务积分 19,189 → 19,199（+10），剩余任务 3 → 2
- [x] earn 页 +15 卡片纳入任务阶段（按 `source` 切换 dashboard / earn），点击后同样按积分确认
- [x] 延迟到账修复：任务阶段结束后用总积分差反推，避免「已计分但被报失败」
- [x] 当天全量实测：Daily Set ×3 + earn ×2 全部到账，19,189 → 19,249（+60）
- [x] 购物优惠月卡第 1 格手动验证：0/5 → 1/5（需 5 天，暂未自动化）
- [x] 设置页复选框换成自绘 `CheckToggle`（蓝色对勾 + 「开启」/ 空心框 + 「关闭」），修复 clam 主题「选中画 ×」的误导

### v0.5.0 本轮完成（登录持久化 / 内置 Chrome / 图标 / 界面）

- [x] 配置、profile、每日状态、日志、诊断包迁到 `%LOCALAPPDATA%\BingRewardsDesktop\`，重新打包不再丢登录
- [x] 旧数据一次性自动迁移（挑选最近使用的 browser-profile、排除 Chrome 锁文件）
- [x] dapi token 自动发现后写回本地配置并复用；401/403 时重新获取
- [x] `build.bat` 把 `chrome/` 同步进输出目录，软件目录自包含
- [x] 应用图标 `assets/app.ico`（9 尺寸）、`app.png`、`tray.png`，接入 exe / 窗口 / 托盘
- [x] GUI 按设计指南重做：稳定 shell、摘要优先、语义 token、浅色/深色主题、键盘路径、具体化对话框文案
- [x] 验证：pyflakes 0 告警、自检、12 项单元测试、5 张界面截图、打包版 exe 启动与资源解析

### v0.4.0 已完成

- [x] P0-1 积分 / 任务状态改读 `getuserinfo?type=1`
- [x] P0-2 CDP trusted click 任务卡 + 新标签页停留 + API 轮询完成
- [x] P0-2 quiz / poll best-effort（选第一个选项并提交，不保证正确）
- [x] P1 dapi 领取 urlreward / read / checkin（需要 token，失败自动降级）
- [x] P1 Webhook 通知、诊断脱敏
- [x] P1 多账号、每账号代理、持久化会话（2FA 首次手动）
- [x] P0/P1 Windows 计划任务安装脚本 + `--auto`

### 仍未解决

- [x] 真实登录账号上的 Daily Set 计分验证 —— 2026-11-29 已实测通过
- [x] 其余 2 个 Daily Set 与 earn 页 2 个任务 —— 同日实测全部到账（+60）
- [ ] 购物优惠月卡（5 天 / +50）暂未自动化；每天只能推进 1 格，第 1 格已手动验证
- [ ] Edge 浏览连续打卡需 Edge 浏览器、必应应用连续打卡需手机 App —— 本工具（Chrome 桌面端）无法完成
- [ ] Rewards 改版时需更新 `rewards_api.DOM_CARDS_JS` 的卡片解析
- [ ] 自动识别 quiz 正确答案（目前只 best-effort）
- [ ] 自动填 2FA / Passkey（当前靠手动登录一次 + 会话复用）
- [ ] dapi token 自动发现失败时的手动获取引导
- [x] 配置 / 每日状态非原子写（断电可能损坏）—— 已改为临时文件 + 原子替换
- [x] 日志与快照轮转（长期运行会堆积）—— 日志保留 14 天，快照最多 50 个
- [x] 配额时区（UTC 日切，北京时间 08:00 重置）—— v0.7.1 已对齐
- [x] 任务待核实重试无上限、运行结束不对账 —— v0.7.1 每个任务每天最多 2 次，并在轮首/轮末对账

## P0-1 积分读取改为 Rewards API

### 现状
`app/browser.py` 的 `read_points()` 从 DOM 文本猜积分：
- 可能先读到任务奖励数字（10、210），而不是账户总积分
- 新版 Rewards 是 Next.js SPA，DOM 结构不稳定

### 目标
在 `rewards.bing.com` 域内带登录 Cookie 请求：

```text
GET https://rewards.bing.com/api/getuserinfo?type=1
```

读取：
- `dashboard.userStatus.availablePoints` → 当前可用积分
- `dashboard.dailySetPromotions[日期][]` → 每日任务及 `complete` 状态

可选：新版后端 API：

```text
https://prod.rewardsplatform.microsoft.com/dapi
```

### 验收标准
- 任务前后积分增量来自 API，不再依赖 DOM
- API 不可达时返回 `None`，**不能当作“已完成”**
- 日志明确区分“API 不可达 / 无任务 / 已完成”

### 参考
- `866666/bing-rewards-auto` → `tools/complete_dailyset.py` 的 `read_state` / `read_tasks`
- `SkyBlue997/MicrosoftRewardsPilot` → dapi 后端对接说明

---

## P0-2 任务真实点击 + 完成校验 + 互动题

### 现状
`BrowserController.open_task()`：
- 有 href 时直接 `popup.goto(href)`，绕过了 dashboard 的 referer 和 JS tracking
- 没有 href 时普通 `locator.click()`，不是 trusted 事件
- 只停留 6 秒，不判断任务是否真的完成
- quiz / poll 只打开页面，不答题

### 关键结论（来自同类项目实测）
1. Daily Set **必须从 rewards dashboard 真实点击任务卡**；直接打开任务链接不计分。
2. 点击必须是 **trusted 鼠标事件**：
   - 用 CDP `Input.dispatchMouseEvent` 依次发 `mouseMoved` → `mousePressed` → `mouseReleased`
   - 坐标来自 `getBoundingClientRect()` 中心点
   - 点击前先 `scrollIntoView`，**先量坐标再改 href**
3. 页面必须可见/聚焦，否则卡片 rect 为 0×0：
   - `Emulation.setFocusEmulationEnabled: true`
   - `Page.bringToFront`
4. 点击后等待新标签页出现，优先 `/search`，停留约 18 秒让 tracking 完成
5. 完成后回到 dashboard，轮询 `getuserinfo?type=1` 的 `dailySetPromotions[date][].complete`，最长约 90 秒
6. quiz / poll 需要识别题目和选项并作答；做不了就明确标记 `unsupported`，不能假装成功

### 目标实现
- 新增 `trusted_click_task()`：CDP 坐标点击，不再直接 `goto`
- 新增 `wait_for_task_tab()`：捕获新标签页并停留
- 新增 `poll_task_complete()`：API 轮询完成状态
- 新增 `solve_quiz_or_poll()`：按题型处理；无法处理时记录 `unsupported`
- 任务日志增加 `confirmed / unconfirmed / skipped / failed` 状态

### 验收标准
- Daily Set 3 个任务能显示 `complete=true`
- 日志能区分“点击成功但未计分”和“真的完成”
- 不做虚假成功记录；失败时保留页面快照和 API 响应摘要

### 参考
- `866666/bing-rewards-auto` → `tools/complete_dailyset.py`（CDP trusted click + getuserinfo 校验，最贴近本项目架构）
- `TheNetsky/Microsoft-Rewards-Script` v5 → `BrowserTaskRunner` / `PromotionRunner` / `ApiPunchCards`
- `Prem-ium/BingRewards`（已归档）→ quiz/poll 功能参考，但技术栈较旧

---

## P1 其它已确认的改进项

- **dapi 领取类任务**：urlreward / read-to-earn / check-in 可走 `prod.rewardsplatform.microsoft.com/dapi`，比 DOM 点击稳定
- **配额时区**：Rewards 每日配额按 UTC 日切分，北京时间早上 08:00 重置；定时任务建议设在 08:30 之后
- **真实账号验证**：所有选择器/API 必须在已登录账号上跑通，不能只用 mock 页面
- **互动 Quiz 的现实边界**：`SkyBlue997/MicrosoftRewardsPilot` 明确说明“需作答的互动 Quiz 不会被自动完成”；不要对用户承诺 100% 任务覆盖
- **多账号 2FA / 代理 / 通知**：参考 TheNetsky、chiihero、MicrosoftRewardsPilot
- **诊断包脱敏**：目前只替换邮箱，分享前需人工检查

---

## 调研项目清单

| 项目 | Star | 技术 | 值得借鉴 |
|---|---:|---|---|
| [TheNetsky/Microsoft-Rewards-Script](https://github.com/TheNetsky/Microsoft-Rewards-Script) | 1.2k | TypeScript + Playwright | 多账号、Daily Set、More Promotions、Punch Cards、Read-to-Earn、Check-in、代理、Docker |
| [safarsin/AutoRewarder](https://github.com/safarsin/AutoRewarder) | 472 | Python + Selenium + pywebview | Windows exe/GUI、Daily Set、More Activities、Visual Search、统计面板 |
| [866666/bing-rewards-auto](https://github.com/866666/bing-rewards-auto) | 小 | Python + CDP | **trusted click + getuserinfo API + Windows 计划任务，最贴近本项目** |
| [chiihero/Microsoft-Rewards-Script V4-china](https://github.com/chiihero/Microsoft-Rewards-Script) | 666 | TypeScript + Patchright | 中文本地化、Daily Set、Punch Cards、App 活动、Read-to-Earn、通知 |
| [SkyBlue997/MicrosoftRewardsPilot](https://github.com/SkyBlue997/MicrosoftRewardsPilot) | 57 | TypeScript + Playwright | dapi 后端、多账号、2FA、反检测；明确不自动答互动 Quiz |
| [Prem-ium/BingRewards](https://github.com/Prem-ium/BingRewards) | 266 | Python + Selenium | Quiz/Poll/Punchcard 功能参考（已归档） |
| [idbb98/microsoft-bing-rewards-daily-task-script](https://gitee.com/idbb98/microsoft-bing-rewards-daily-task-script) | 74 | JS 油猴 + Python | 油猴脚本的 Daily Set / APP 任务 / 搜索节奏参考 |

Gitee 上目前基本只有 idbb98 这个项目及其镜像；同生态更成熟的项目主要在 GitHub。
