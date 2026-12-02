# Bing Rewards Desktop（本地版 v0.8.5）

一个本地桌面工具：**tkinter GUI + Playwright CDP** 驱动软件内置的 Chrome，完成 Microsoft Rewards 搜索、Daily Set、更多活动和部分领取类任务。

## 快速开始

在 Windows 上双击对应的 EXE 即可启动。完整包内置 Chrome，精简包使用本机安装的 Chrome 或 Edge。

| 用途 | 完整包 | 精简包 |
|---|---|---|
| 桌面版，使用概览、设置和任务功能 | `dist/BingRewardsDesktop/BingRewardsDesktop.exe` | `dist/BingRewardsDesktop-Lite/BingRewardsDesktop.exe` |
| 手动操作版，查看进度并自行处理活动 | `dist/BingRewardsManual/BingRewardsManual.exe` | `dist/BingRewardsManual-Lite/BingRewardsManual.exe` |

首次使用桌面版，点「打开奖励页并登录」。手动操作版点「打开官网 / 登录」，登录后回到首页点「刷新今日进度」。移动程序时，请复制所选 EXE 所在的整个目录，包括 `_internal`。

从源码启动需要带 tkinter 的 Python 3.10 或更高版本。在项目根目录运行 `python -m pip install -r requirements.txt`，然后执行 `python main.py`（桌面版）或 `python manual_main.py`（手动操作版）。

## v0.8.5 刷新提速与界面流畅度

- **「刷新今日进度」从约 15 秒降到约 6 秒**：去掉重复的概览页导航、把 2.5 秒固定等待改成轮询任务卡、积分优先从页头读取、自动兑换状态每 12 小时才查一次弹层。
- 刷新时显示阶段提示（启动浏览器 → 核验登录 → 读取积分与任务），不再像卡住。
- 修复更新检查/下载在工作线程里直接操作 Tk 的问题（会导致界面卡死或报 `main thread is not in main loop`）。
- 窗口滚动同步做了去抖，拖动缩放时不再反复重算布局。

## v0.8.4 更新包瘦身与国内下载

- 自动更新优先选**轻量包**（约 66MB，不含 Chrome），不再每次下载 310MB 完整包；安装目录里已有的 `chrome/` 会保留。
- 设置页新增「下载镜像」：填 `https://gh-proxy.com/` 之类的 GitHub 加速前缀，更新器会把附件地址改写成「镜像 + 原地址」。
- 下载读超时改为 120 秒，卡住的连接会尽快报错而不是一直等。
- Release 同时上传完整包和轻量包：新装用户下完整包，老用户自动更新走轻量包。

## v0.8.3 账号名 / 积分读取修复

- 修复关键解析 bug：Rewards 页头的 `aria-label` 实际是 `俊雄 张。566 分。查看个人资料`，旧正则要求以「分」结尾，导致**账号名和积分都读不到**，界面显示「未登录 / 未获取到积分」，而任务卡（服务端渲染）却能读出来。
- 同时支持英文格式 `Name. 1,234 points.`，英文/其他区域账号不再显示未登录。
- 积分优先从页头 `aria-label` 直接读取，不再依赖弹层；弹层仍用于自动兑换状态。
- 自动兑换字段为 `none` 时不再显示「已开启：none」。

## v0.8.2 更新源指向 GitHub

- 默认更新源改为 `github` / `zhang-junxiong/Microsoft-Bing-Rewards`，新装机器开箱即可检查更新。
- 完整包（含 Chrome）直接放在 GitHub Release，单文件 2GB 上限，不再受 Gitee 100MB 限制。

## v0.8.1 登录入口修复

- 概览页顶部新增常驻的「登录 Microsoft 账户」按钮；未登录时还有一条黄色提示条和「打开登录页」，不用再往下翻找。
- 窗口按屏幕大小自适应（最小 860×560），1366×768 + 125% 缩放的小屏不再把登录按钮裁到屏幕外。
- 奖励页加载失败时**不再关闭浏览器**：窗口会保留并提示手动打开 `rewards.bing.com`，解决新电脑上"浏览器一闪就没、没有登录入口"的问题。
- 内置 Chrome 启动失败时自动回退到系统 Chrome / Edge；启动后把浏览器窗口切到前台。
- 修复单元测试在本地 0:00–8:00 之间（本地日期与 Rewards 配额日不一致）偶发失败的问题。

## v0.8.0 积分显示 / 自动兑换提醒 / Gitee·GitHub 更新

**积分余额不再空白**
- 余额改为按顺序尝试四个来源：`getuserinfo` 接口 → 页面元素（含页头 `aria-label`）→ Bing Rewards 弹层 → dapi。哪个成功就记在日志和「积分与兑换」卡片里。
- 运行开始和结束时各做一次「完整读取」，会打开一个临时标签页读弹层，读完立刻关闭，不影响任务页面。
- 即使本次读取失败，积分卡片也会显示上一次成功读取的数值和「上次记录 时间」，不再是「—」。
- 任务校验仍然使用不跳转的快速读取，不会在搜索过程中抢焦点。

**积分变动与自动兑换**
- 新增「积分与兑换」卡片：最近 6 次余额、每次增减、来源；右侧「查看兑换记录」直达官网兑换页。
- 一次减少超过阈值（默认 500，可在设置里改）时，在界面、日志和 Webhook 中提示，并说明「多半是官网自动兑换」。
- 弹层里带有 `userAutoRedeemItem` 时，直接显示「官网自动兑换已开启：盒马礼品卡」，避免下次再被静默扣分。
- 记录保存在数据目录的 `balance-history.json`，每个账号独立，最多保留 200 条。

**更新**
- 关于页新增「更新」：检查 Gitee / GitHub Release → 显示版本与更新说明 → 下载（带进度）→ 校验 SHA-256 → 解压到程序目录 `_update` → 生成替换脚本并重启。
- 支持两种更新源：`用户名/仓库名`（读 Gitee 或 GitHub Release 的 zip 附件，设置页可切换），或自建 JSON 清单（可带 sha256）。
- 可在设置里关闭「启动时检查更新」，或调整积分异常提醒阈值。

同类项目的功能对比、这两个问题的排查过程，以及后续优化清单见 [`docs/同类项目对比与优化清单.md`](docs/同类项目对比与优化清单.md)。

## v0.7.2 账号选择与后台运行

- 打开时默认选中第一个启用的浏览器档案，优先使用多账号文件中的顺序，其次使用设置里的档案顺序。多个名称指向同一目录时只列一次。
- 刷新或开始运行时会自动识别本地记录。新档案会自动建立首条记录，已有记录可按官网邮箱或已核验的显示名匹配。需要改选时，点击「选择账号记录…」。
- 后台挂机会隐藏浏览器。手动登录后，请先关闭该档案的官网窗口再开始挂机。「刷新今日进度」可以在原窗口的后台标签中读取，读完会关闭该标签。
- 余额读取优先使用官网的账户余额元素。无法识别时显示未知，任务卡分值和当日进度各自保留原用途。

## v0.7.1 新增：配额对齐 / 自适应配速 / 档案显示名

**配额日与 Rewards 对齐**
- 「今日」改为按 UTC 日统计，北京时间 **08:00** 重置（此前按本地 0 点重置，会在 0–8 点重复搜索、8 点后误判已完成）。
- 日志、概览、手动刷新和任务对账使用同一配额日。

**自适应配速与搜索熔断**
- 每轮按「剩余次数 ÷ 距配额重置时间」计算本轮搜索数；时间不够时自动加量并缩短轮间隔，日志会提示可能无法完成。
- 连续两轮搜索后积分未增加时，暂停搜索并保留任务阶段，避免空刷。
- 积分读取改为单次脚本读取，减少每轮等待。

**任务对账与重试上限**
- 每轮开始和运行结束都用官网快照核对 `pending` 记录，能确认的自动转为「官网已完成」。
- 同一任务每天最多尝试 2 次；打卡任务仍每天 1 次。

**档案显示名**
- 下拉框、概览标题、运行日志和汇总显示登录用户名（例如「俊雄 张 · 默认档案」），目录键仍是 `browser-profile`，不影响登录态、进度和令牌。
- 显示名保存在 `profile-names.json`；旧的 `profile_account_names` 只在启动时导入一次。

**其它**
- dapi token 除扫描浏览器存储外，也会从真实 dapi 请求的 `Authorization` 头捕获；失败告警每轮只提示一次。
- 热词缓存改为进程级并跨轮去重，三个中文源并行抓取、5 秒超时。
- 日志保留 14 天，快照最多 50 个；`profile_tokens` 在 Windows 上用 DPAPI 加密后写入配置。
- 启动日志记录版本号与打包时间，便于确认实际运行的是哪个构建。

## v0.6.0 新增：后台挂机 / 真实账号名 / 打卡任务

**账号显示**
- 「使用账号」改为「浏览器档案」——它只是浏览器数据目录的名字，不是微软账号。
- 检查登录后，该档案的显示名称会保存到本地。下次启动会标为「上次核验」，再次检查后更新。

**后台挂机模式（默认开启）**
- 每轮随机 **2–3 次搜索 + 1–2 个任务**，轮间隔约 **30 分钟**（0.8–1.2 倍随机），轮内搜索间隔约 **40 秒**（0.5–1.5 倍随机）。
- 达到每日搜索目标且没有待处理任务后自动结束；连续 3 轮没有任务被确认、或满 24 轮也会停。
- 关闭开关即恢复「一次跑完」，两种模式共用同一套任务与搜索逻辑。

**打卡任务（quest）**
- `/earn` 的月卡 / 周卡（Discord Nitro、桌面奖励、十一月购物优惠等）纳入任务阶段：进入打卡页 → trusted click 当日步骤 → 轮询进度 `x/y` 是否推进。
- 打卡不会立刻加积分，确认依据是**进度条**而不是余额；当天点不动的步骤（需等 24 小时解锁）只尝试一次，不反复重试。

## v0.5.2 修复了什么

**「打开奖励页并登录」不再假死。** 之前启动 Chrome、连接 CDP、打开奖励页都直接跑在 Tk 主线程上，首次要十几秒，窗口被 Windows 标记「无响应」，看起来像卡死。

- 这两个按钮改为后台线程执行：主线程只负责收尾，点击后立刻置灰并显示「正在启动浏览器，首次可能需要 5–15 秒…」，完成后自动恢复并弹出结果。
- 顺手去掉冷启动里一段最多 18 秒的空扫端口：邻端口探测从「6 端口 × 3 地址 × 1 秒」改为「2 地址 × 0.25 秒」。冷启动从约 33 秒降到约 12 秒。
- 实测：点击后 UI 心跳最大间隔 **0.16 秒**（不再触发无响应）；任务运行期间这两个按钮会阻止重复启动浏览器。

## 历史版本 v0.5.1 的行为（当前任务判定见下文“技术要点”）

**任务阶段之前会被整段跳过。** 2026-11 的 Rewards 首页已改成完全服务端渲染，不再请求 `/api/getuserinfo`；旧端点现在会跳到登录页，页面内 `fetch` 直接报 `TypeError: Failed to fetch`。程序读不到任务快照，`TaskRunner` 每次都以「无法读取 Rewards 任务数据」跳过任务阶段——搜索之外的按钮看着有，实际什么都没做。

- 任务与积分改为从**渲染后的 dashboard 卡片**读取：`a[href*='rnoreward=1']` 取标题 / 描述 / `+10` / 目标链接；`offerId` 优先取链接里的 `BTDSUOID`，没有则用链接哈希。旧 API 只作为兜底。
- 完成校验改为**积分是否增加**：点击前后对比页头积分，增加即确认；卡片完成态作为辅助信号。不再依赖已失效的 `complete` 字段。
- **earn 页任务也纳入执行范围**：`/earn` 的 +15 类卡片（普通 `bing.com/search` 新标签）与 Daily Set 一起排队执行，点击时按任务来源切换页面。
- **延迟到账不再假失败**：Rewards 偶尔在任务轮询窗口之后才记分。任务阶段结束后用「总积分差 − 已确认任务分值」反推，把迟到的那笔补记为确认，日志注明“延迟到账”。
- 真实账号全量实测（2026-11-29）：Daily Set 3 个（+10/+10/+10）+ earn 2 个（+15/+15）**全部到账**，积分 `19,189 → 19,249`（+60），其中 1 个 earn 任务是延迟计分、由总积分反推确认。
- 设置页复选框原本是 clam 主题的「选中画 ×」，容易被读成关闭；换成自绘控件：蓝色方块 + 白色对勾 + 「开启」，关闭态是空心框 + 「关闭」。

## v0.5.0 做了什么

**登录不再每次重来。** 之前配置、浏览器 profile 都写在 `dist/BingRewardsDesktop/` 里，而每次重新打包 PyInstaller 都会 `Removing dir dist\BingRewardsDesktop` —— 登录 Cookie 跟着被删掉，所以每次都要重新登录。

- 所有可变数据（配置、登录 profile、每日状态、日志、多账号、诊断包）统一放到 `%LOCALAPPDATA%\BingRewardsDesktop\`，**重新打包不会清除**。
- 首次启动会一次性迁移旧位置的数据，优先挑最近使用过的 `browser-profile/`（含 Cookies），并排除 Chrome 锁文件。
- 环境变量 `BING_REWARDS_DATA_DIR` 可覆盖数据目录；`python main.py --paths` 查看两个目录与迁移结果。
- 手动填写的 dapi token 只对当前档案生效；自动读取的令牌仅用于当前浏览器会话。升级后忽略旧配置中未标明档案的令牌，如需继续手动配置，请在对应档案下重新填写。

**Chrome 真正内置。** `build.bat` 现在把 `chrome/` 同步进 `dist/BingRewardsDesktop/chrome/`，并复制图标资源。整个软件目录可以单独拷走使用，不再依赖项目根目录或系统 Chrome。

**应用图标。** `assets/app.ico`（9 种尺寸）用于 exe 与窗口，`assets/app.png` / `tray.png` 用于标题栏、关于页和系统托盘；`tools/make_icon.py` 可重新生成。

**界面按 GPUI Kit Design Guides 设计规范重做。**
- 稳定 shell：标题栏 + 持久左侧导航 + 内容区 + 状态栏；只有内容区滚动。
- 概览显示积分余额、本机搜索次数和任务完成情况。「本机搜索次数」统计本机当天成功显示搜索结果页的次数，分母是设置中的目标次数。
- 导航选中用自己的圆角表面，不用左侧竖条；状态徽章是「圆点 + 文字」，不靠颜色单独表意。
- 按钮按语义分 primary / default / ghost / danger；悬停、按下、选中、禁用、焦点环都有区分。
- 具体化文案：`重置今日记录？` → `重置记录`，导出后直接给出路径；表单结果就近显示，不再弹无意义提示。
- 就近帮助文本、日志空状态、键盘路径（Alt+1…4、Ctrl+S、Ctrl+Enter、Esc）。
- 浅色 / 深色 / 跟随系统三套主题，切换后即时重建界面；颜色全部走 `app/theme.py` 的语义 token。

## 技术要点（v0.4 起）

- 积分 / 任务状态从 **dashboard 渲染结果**读取（2026 版 Rewards 已不再调用 `getuserinfo`）
  - 积分：页头纯数字（`selectors.json` 的 `points` 选择器）
  - 任务：`a[href*='rnoreward=1']` 卡片的标题 / 描述 / 奖励分 / 链接；`offerId` 取链接中的 `BTDSUOID`，否则用链接哈希
  - 旧 `/api/getuserinfo?type=1` 仅作兜底（多数账号已返回登录页）
- 每个任务独立记录尝试和确认。完成依据是对应任务标识的完成状态、同一打卡页的进度推进，或针对该任务的领取回执。
- 积分余额和本次余额变化显示在运行汇总中。只有余额变动的任务保持待核实。未获确认的打卡会记为当天已尝试，重启后仍可识别。
- 旧版本的完成列表曾混入未核实的记录。升级后当日旧记录仍用于跳过重复操作，新的确认记录将单独保存。
- 可选 dapi 领取：`prod.rewardsplatform.microsoft.com/dapi` 的 `urlreward` / `msnreadearn` / `checkin`；没有 token 时自动降级为浏览器点击。
- quiz / poll 做 **best-effort**：尝试选择选项并提交，不保证答对。
- 多账号、Webhook 通知、诊断脱敏、Windows 计划任务、系统托盘、单实例保护。
- 应用只复用已记录的本档案浏览器会话，打开页面前核验 Chrome 的数据目录。端口占用时选择空闲端口。升级时若旧窗口仍占用档案，请关闭旧窗口后重新打开。

## 目录结构

```text
.
├── chrome/                  内置 Chrome 副本（打包时复制进 dist）
├── assets/                 应用图标：app.ico / app.png / tray.png
├── main.py                  入口（--remind 每日提醒、--selftest、--paths）
├── app/
│   ├── theme.py             语义颜色 / 字号 / 间距 token，浅色与深色
│   ├── widgets.py           Button / NavItem / Badge / StatTile / 对话框
│   ├── gui.py               界面：概览 / 日志 / 设置 / 关于
│   ├── config.py            配置 + 稳定数据目录 + 旧数据迁移
│   ├── browser.py           CDP 控制、trusted click、搜索
│   ├── rewards_api.py       getuserinfo / dapi / 任务解析
│   ├── task_runner.py       任务执行、完成校验、token 复用
│   ├── engine.py            账号调度与任务编排
│   ├── accounts.py / state.py / logger.py / notify.py / sanitize.py
│   ├── selectors.py / word_provider.py / tray.py
├── tools/
│   ├── make_icon.py         生成图标资源
│   └── install_schedule.py  Windows 计划任务安装
├── tests/test_core.py       单元测试
├── accounts.example.json    多账号示例
├── selectors.json           可编辑选择器
├── TODO.md                  后续事项
└── build.bat                打包（含内置 Chrome + 图标）
```

## 桌面版首次使用

1. 概览页顶部（或黄色提示条）点 **登录 Microsoft 账户 / 打开登录页**，在工具打开的 Chrome 窗口里登录微软账户。登录发生在浏览器里，不在软件界面内；如果奖励页没加载出来，窗口会保留，手动打开 `https://rewards.bing.com/` 即可。
2. 设置页确认搜索次数、任务开关、语言 / 地区，点 **保存设置**。
3. 点 **刷新今日进度**，程序会匹配当前账号的本地记录。只有归属不清时需要手动核对。积分余额、每日任务、更多活动分别显示读取结果和时间。若活动页暂时不可用，可以先查看已读取的来源，稍后再刷新。
   点 **查看任务明细** 可以查看任务标题、时间和待核实原因。选中任务后可打开对应官网页面人工核对。若官网在下一次刷新时明确显示同一任务已完成，其状态会更新为“官网已完成”。
4. 关闭用于登录的浏览器窗口，点 **开始运行**。关闭程序主窗口会最小化到托盘。

> 登录态保存在独立数据目录，**不会**复用日常 Chrome 的登录；但只需要在工具窗口登录一次，之后升级、重新打包、重启都不会丢。

## 数据与登录持久化

| 内容 | 位置 |
|---|---|
| 配置（含 dapi token） | `%LOCALAPPDATA%\BingRewardsDesktop\config.json` |
| 浏览器登录数据 | `%LOCALAPPDATA%\BingRewardsDesktop\browser-profile\` |
| 账号绑定与每日记录 | `%LOCALAPPDATA%\BingRewardsDesktop\account-bindings.json` 保存绑定；`states\by-profile\` 按所选账号记录保存进度 |
| 档案显示名 | `%LOCALAPPDATA%\BingRewardsDesktop\profile-names.json`（仅用于界面显示，不参与账号归属） |
| 日志 / 本地网页快照 | `%LOCALAPPDATA%\BingRewardsDesktop\logs\` |
| 导出的诊断包 | `%LOCALAPPDATA%\BingRewardsDesktop\diagnostics-*.zip` |
| 程序资源（只读） | exe 所在目录：`chrome\`、`selectors.json`、图标 |

- 软件目录里不再写入任何个人数据，整个目录可以安全拷贝或删除重建。
- 升级时直接从新版本目录运行即可，登录状态自动延续。
- 想彻底重置登录：关闭程序与工具打开的 Chrome，删除数据目录下的 `browser-profile\`。
- 点击“导出诊断包”可预览文件清单。ZIP 内的 `config.json` 只包含应用版本和选定的诊断设置，`logs.txt` 只保留应用日志的日期、时间、级别和事件类别。原始配置、完整日志和网页快照保留在本机。
- 手动填写的档案令牌以明文保存在本地配置文件中。向他人提供排障资料时，请使用界面生成的诊断包。

## 界面与外观

- 概览按所选档案显示最近一次运行的结果、结束时间、任务确认数、搜索成功与失败数和结束余额。若未能读取余额，摘要显示“未读取”。“查看本次日志”会打开这次运行对应的日志区间。
- 最近运行摘要会保留到下一次运行结束；跨日或重置当天的任务记录后仍可查看。
- 概览 / 日志 / 设置 / 关于四个工作区，`Alt + 1…4` 切换。
- `Ctrl + S` 保存设置，`Ctrl + Enter` 开始运行，`Esc` 关闭对话框。
- 保存或开始前会校验整份设置。字段有误时，窗口会定位到该字段并保留草稿。手动开始可使用当前有效草稿；保存后才会成为下次启动的设置。
- 切换外观只保存主题，未提交的设置仍可继续编辑。
- 关于页可切换 **跟随系统 / 浅色 / 深色**，并查看数据目录、内置 Chrome 路径、打开数据目录。
- 运行期间「开始运行」自动禁用，「停止」「暂停 / 继续」启用；进度条与文字同步显示当前动作。
- “打开奖励页并登录”会为手动登录保留窗口。“刷新今日进度”使用临时标签，读取结束后自动关闭。退出时，窗口会等待后台线程清理其创建的标签和浏览器进程。正在进行的浏览器导航或网络读取可能需要等到当前调用结束。
- 日志页支持按级别和文字筛选，界面最多保留最近 2000 行。向上翻阅时，新消息保留当前阅读位置；点击「跳到末尾」可重新跟随最新消息。切换主题会保留筛选和阅读位置。磁盘日志保存完整记录。

## 多账号

复制 `accounts.example.json` 为 `accounts.json`（放到数据目录）：

```json
[
  { "name": "default", "profile_dir": "browser-profile", "proxy": "", "enabled": true },
  { "name": "alt", "profile_dir": "profiles/alt", "proxy": "http://127.0.0.1:7890", "enabled": true }
]
```

相对路径都相对于数据目录解析。设置页勾选 **运行所有启用账号** 后顺序执行，每个账号用独立 profile 与代理。2FA / Passkey 不做自动登录，首次在对应 profile 手动登录一次即可。

同一档案中，已绑定的邮箱优先匹配。官网只显示昵称时，程序会检查曾核验的显示名，旧版记录还能沿用上次选用的对应关系。单条无邮箱、无手动凭据的记录在没有身份冲突时可直接选用。重名、未确认归属的旧记录、需要核对手动凭据时会提示选择。你也可以随时在概览点击「选择账号记录…」改选。启用名单为空时，批量运行直接结束。

## 定时任务

程序内定时：在设置页勾选「启用每日提醒」并保存，页面会显示下次提醒时间。更改时间后保存会重新排期，取消勾选并保存会撤销提醒。程序保持运行时，每天到点会打开概览并提示查看当前档案；要执行任务，请手动点击「开始运行」。

Windows 计划任务：

```bash
python tools/install_schedule.py --dry-run   # 先看命令
python tools/install_schedule.py             # 实际注册
```

脚本读取与 GUI 相同的用户配置，并将当前 Python 环境和本项目的 `main.py --remind` 注册为每日提醒。请使用已安装本项目依赖的 Python，保留该解释器与源码目录。Windows 提醒在用户登录桌面时生效，使用注册时的小时和分钟，修改时间后请重新运行安装脚本；随机偏移仅用于程序内提醒。主窗口在托盘时，Windows 提醒会唤起现有窗口并打开概览。两种提醒可以任选一种，避免重复提示。

新版程序保留旧计划使用的 `--auto` 参数，将其作为 `--remind` 的别名，任务由用户手动开始。若计划仍指向旧版 exe，请先替换为新版，再重新注册同名计划。

## 配置说明

| 字段 | 含义 | 默认 |
|---|---|---|
| `browser_path` | Chrome 路径，留空用软件内置 `chrome/` | 自动 |
| `profile_dir` | 默认档案的数据目录 | 数据目录下 `browser-profile` |
| `account_profiles` | 额外浏览器档案目录名（逗号分隔），默认档案无需填写 | `default` |
| `debug_port` | CDP 端口，被占用会自动换 | `9222` |
| `search_count` | 搜索次数 | `20` |
| `min_delay` / `max_delay` | 搜索间隔（秒） | `5` / `15` |
| `word_source` | `hot` / `local` / `mixed` | `mixed` |
| `word_language` | `zh` / `en` | `zh` |
| `region` | `cn` / `us` / `other` | `cn` |
| `enable_tasks` | 执行任务阶段 | `true` |
| `task_dwell_seconds` | 任务页停留（秒） | `12` |
| `task_timeout_seconds` | 等待 API 确认完成（秒） | `90` |
| `task_click_delay` | 任务间隔（秒） | `1.5` |
| `enable_dapi_claims` | 允许 dapi 领取 | `true` |
| `profile_tokens` | 按已绑定的账号记录保存手动令牌（Windows 下用 DPAPI 加密），设置页随记录切换 | 空 |
| `skip_completed_today` | 跳过今日已完成 | `true` |
| `run_all_accounts` / `accounts_file` | 多账号开关与文件 | `false` / `accounts.json` |
| `proxy_server` | 默认账号代理 | 空 |
| `webhook_enabled` / `webhook_url` | 运行结束通知 | `false` / 空 |
| `schedule_enabled` / `schedule_hour` / `schedule_minute` / `schedule_jitter_minutes` | 程序内定时 | `false` / `9` / `0` / `30` |
| `appearance` | `system` / `light` / `dark` | `system` |
| `headless` | 一次跑完时隐藏浏览器。后台挂机始终隐藏，手动打开官网始终可见 | `true` |
| `update_provider` | `gitee` / `github` | `github` |
| `update_repo` | 仓库 `用户名/仓库名`，读取最新 Release 的 zip | `zhang-junxiong/Microsoft-Bing-Rewards` |
| `update_manifest_url` | 更新清单 JSON 地址，优先于仓库，可校验 SHA-256 | 空 |
| `update_mirror` | GitHub 附件下载镜像前缀，例如 `https://gh-proxy.com/` | 空 |
| `check_updates_on_start` | 启动后自动检查更新 | `true` |
| `balance_drop_alert` | 积分一次减少超过该值就提醒，0 关闭 | `500` |

## 选择器

`selectors.json` 随程序发布，可在设置外手动修改：

- `task_cards`：dashboard 任务卡选择器（trusted click 用）
- `task_candidates` / `task_keywords` / `done_keywords`：旧 DOM 模式候选
- `points`：DOM 积分选择器（接口和弹层都失败时的兜底）
- `task_domains`：任务链接白名单
- `anomaly_markers`：验证码 / 异常流量关键词

如需自定义且不被升级覆盖，复制一份到数据目录的 `selectors.json`，程序会优先读取它。

## 打包

```bat
python -m pip install -r requirements.txt pyinstaller
build.bat --both
```

默认运行 `build.bat` 只生成完整版。`--lite` 只生成轻量版，`--both` 编译一次应用并生成两种发布目录。

手动操作版可用 `python -m tools.build_manual` 重新构建。源码自检命令为 `python main.py --selftest`，单元测试命令为 `python -m unittest discover -s tests -v`。

完整版位于 `dist/BingRewardsDesktop/`，内含 Chrome。轻量版位于 `dist/BingRewardsDesktop-Lite/`，自动查找本机安装的 Chrome 或 Edge，也可以在设置中指定路径。分发时复制对应的整个目录。

构建使用独立暂存目录。脚本会检查浏览器资源、驱动、配置和图标，并用临时档案运行新 EXE 的隐藏窗口自检。通过后才替换发布目录，原版本保留在同级带 `.previous-` 和时间戳的目录中。可用环境变量 `PYTHON` 指定已装依赖的解释器。

## 更新与发布（Gitee / GitHub）

软件内置的更新器支持三种来源，设置页「更新源」选择平台：

| 平台 | 单附件上限 | 建议 |
|---|---|---|
| Gitee | 100MB（普通用户） | 用轻量包（不含 Chrome，约 66MB） |
| GitHub | 2GB | 可以直接传完整包（约 310MB） |
| JSON 清单 | 取决于托管 | 任意地址，可带 SHA-256 |

发布流程：

1. 改 `app/__init__.py` 的 `__version__`，运行 `build.bat` 生成 `dist/BingRewardsDesktop/`。
2. 打包并生成清单：

```bash
# Gitee：轻量包，避免超过 100MB
python tools/make_update.py --provider gitee --repo 用户名/仓库名 --lite --notes "本次更新说明"

# GitHub：完整包，含内置 Chrome
python tools/make_update.py --provider github --repo 用户名/仓库名 --notes "本次更新说明"
```

输出 `dist/BingRewardsDesktop[-Lite]-<版本>.zip` 和 `dist/latest.json`（含版本、下载地址、SHA-256、大小）。

> Gitee 的 Release 单个附件上限 100MB，完整包内含 Chrome（约 310MB）传不上去，所以 Gitee 用轻量包：只替换 exe、`_internal` 和资源文件，安装目录里原有的 `chrome/` 会保留。GitHub 没有这个问题，直接发完整包。

3. 创建 Release 并上传附件：

```bash
# Gitee：设置 → 私人令牌，勾选 projects
set GITEE_TOKEN=你的令牌
python tools/publish_release.py --provider gitee --tag v0.8.0 --file dist/BingRewardsDesktop-Lite-0.8.0.zip

# GitHub：classic token 勾选 repo，或 fine-grained 的 Contents: Read and write
set GITHUB_TOKEN=你的令牌
python tools/publish_release.py --provider github --repo 用户名/仓库名 --tag v0.8.0 --file dist/BingRewardsDesktop-0.8.0.zip
```

如果本机访问 `github.com:443` 被阻断（`git push` 报 CONNECT 失败），但 `api.github.com` 可访问，可以用 API 同步空仓库：

```bash
set GITHUB_TOKEN=你的令牌
python tools/sync_github.py --repo 用户名/仓库名 --tag v0.8.0
```

它会把本地每个提交的 blob / tree / commit 依次写入 GitHub，保留提交说明和时间。

也可以手动在网页新建 `v<版本>` 的 Release，把 zip 拖进附件。附件文件名必须与清单里的 `name` 一致，否则下载地址会 404。

4. 用户侧配置（设置 → 更新与积分提醒）：
   - 「更新源」选 gitee 或 github，「仓库」填 `用户名/仓库名`；
   - 或「更新清单地址」填 `latest.json` 的原始文件地址（优先，且能校验 SHA-256）。
5. 关于 → 更新 → 检查更新 → 下载并安装。程序会解压到 `_update`，退出后由 `apply-update.bat` 覆盖文件并重新启动。

说明：更新只替换程序文件，`config.json`、`state.json`、`accounts.json`、`browser-profile` 不会被覆盖；登录状态在数据目录里，升级不受影响。国内直连 GitHub 较慢时，可在设置里填代理，更新器会复用该代理。

## 当前边界（如实说明）

- 历史版本曾在真实账号观察到积分增长和任务数减少。当前版本对每项任务分别核实，无法读取任务完成标记时会显示待核实。
- **quiz / poll 只做 best-effort**：选第一个选项提交，不保证答对或拿分；同类项目大多也不自动答互动 Quiz。
- **dapi token 不一定能自动发现**：优先复用本次浏览器会话捕获的请求头 token，其次扫描浏览器存储；都没有时会降级为 trusted 点击并在日志说明，也可在设置页手动填写。
- **2FA / Passkey 不自动处理**：首次手动登录，之后靠持久化会话。
- 自动化可能违反服务条款，存在账号限制风险。

## 风险提示

- 自动化 Bing Rewards 可能违反服务条款，存在账号限制风险。
- 任务状态依赖奖励页结构。页面改版或缺少该任务的完成证据时，结果会标记为待核实。
- 本项目仅供个人本地学习和自动化技术实践使用。
