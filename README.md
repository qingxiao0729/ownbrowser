# OwnBrowser · 你自己的指纹浏览器

自建方案：**fingerprint-chromium 内核（内核级指纹）+ 每个 Profile 独立 user-data-dir + CDP Emulation 补位**。
零第三方依赖（只用 Python 标准库 + `websocket-client`），不碰任何第三方软件的授权逻辑。

## 它是什么 / 不是什么

- **是**：一个你能完全掌控的指纹浏览器 —— 每个配置有独立的 cookie / localStorage / 缓存目录，独立的 UA、时区、语言、屏幕、WebGL、Canvas、Audio 指纹，一套 Web 控制台管理所有配置，可随机生成自洽指纹，可复制配置做多开。
- **内核级指纹**：优先使用 fingerprint-chromium 内核，指纹由内核 `--fingerprint-*` 参数原生实现（JS 层看到的是 `[native code]`，没有 monkey patch 痕迹）；没有指纹内核时自动回退到 CDP + JS 注入模式。
- **不是**：不是对某个商业软件的破解版。指纹能力全部由本项目自己的代码实现，配置和代码都在 `D:\fandia\ownbrowser` 下。

## 内核模式（重点）

本机已内置两颗 fingerprint-chromium 内核：

```
kernels/fc150/ungoogled-chromium_150.0.7871.186-1.1_windows_x64/chrome.exe   ← 默认使用
kernels/fc144/ungoogled-chromium_144.0.7559.132-1.1_windows_x64/chrome.exe
```

内核选择逻辑（`ob/kernel.py::find_kernel`）：`OB_CHROME` / 显式 `--chrome` → 内置 fc150 → 内置 fc144 → 系统 Chrome/Edge（此时自动降级为 CDP 注入模式）。
判定是否「原生内核」的方式：读同目录 `chrome.dll`，看是否带 `fingerprint-platform` / `fingerprint-hardware-concurrency` / `disable-spoofing` 三个开关串。

| 开关 | 实测行为 |
| --- | --- |
| `--fingerprint=<seed>` | 决定 canvas / webgl / audio / 硬件等随机化，同 seed 完全确定 |
| `--fingerprint-platform` | windows / macos / linux，改 UA 与 platform |
| `--fingerprint-platform-version` | UA-CH 的 platformVersion |
| `--fingerprint-brand` / `-brand-version` | 改 UA 品牌与版本（fc150 实测 brand-version 不生效，UA 固定跟随内核版本；fc144 生效） |
| `--fingerprint-hardware-concurrency` | 改 `navigator.hardwareConcurrency` |
| `--disable-spoofing` | font / audio / canvas / clientrects / gpu 选择性关闭 |
| `--lang` / `--accept-lang` / `--timezone` | 语言与时区 |
| `--disable-non-proxied-udp` / `--force-webrtc-ip-handling-policy` | WebRTC 不泄漏真实 IP |
| `--fingerprint-screen-width/height`、`--fingerprint-device-scale-factor` | **实测这两组在 144/150 上被忽略**，因此 screen 与 dpr 继续由 CDP `setDeviceMetricsOverride` 补位 |

内核级模式下**不再安装 JS 注入脚本**（`Page.addScriptToEvaluateOnNewDocument` 不注册），只有 `setDeviceMetricsOverride` + 时区/locale 的 `Emulation` 调用；
因此 `getImageData` / `toDataURL` / `getParameter` / `getChannelData` / `measureText` / `getBoundingClientRect` / `userAgent` getter 全部是原生实现，
而 CDP 注入模式下 `getImageData` 等会被替换（`Function.prototype.toString` 能看出非 native）。

配置里 `fingerprint.kernel` 可选 `auto`（默认，有原生内核就用）或 `cdp`（强制注入回退，用于对照）。
内核级参数的 UI 入口在配置页「内核指纹」标签。

## 能力清单

| 维度 | 实现方式 | 可调 |
| --- | --- | --- |
| 进程 / 数据隔离 | 每个 profile 一个 `chrome-profile` 目录 | 自动 |
| UA / UA-CH | `Emulation.setUserAgentOverride` + `userAgentMetadata` | UA、platform、platformVersion |
| 时区 / locale | `Emulation.setTimezoneOverride` / `setLocaleOverride` | timezone、locale |
| 语言 | `navigator.language(s)` 注入 | language、languages |
| 屏幕 / 窗口 | `Emulation.setDeviceMetricsOverride` + `screen.*`、`outer*`、`devicePixelRatio` 注入 | width/height/availHeight/colorDepth/dpr |
| 硬件 | `hardwareConcurrency`、`deviceMemory` | 4/8/12/16/24、4/8/16 |
| WebGL | `getParameter` 包装，覆盖 UNMASKED_VENDOR/RENDERER | vendor、renderer、seed |
| Canvas | `toDataURL` / `toBlob` / `getImageData` 按 seed 加确定性噪声 | off / export / full、seed、strength |
| Audio | `AudioBuffer.getChannelData` / `AnalyserNode` 加确定性微扰 | on / off、seed |
| 自动化痕迹 | `navigator.webdriver` 置空 + `--disable-blink-features=AutomationControlled` | 开关 |
| WebRTC | `--force-webrtc-ip-handling-policy` | disable_non_proxied_udp 等 |
| 代理 | `--proxy-server` / `--proxy-username` / `--proxy-password` | 每 profile 独立 |
| 多开 | 同 profile 重复启动会复用；不同 profile 各自独立进程与端口 | — |
| **计划任务** | 定时启动/关闭环境，once/daily/weekly + 错过策略 + 重试 + 并发上限 + 审计 | UI / API / CLI |
| **本地自动化 API** | 127.0.0.1 + Bearer token 的 JSON-RPC 服务，profiles.* 6 个方法 | UI / API |
| **MCP** | stdio JSON-RPC，56 个白名单方法（32 个工具） | AI 客户端 |
| **代理库** | 保存/导入/测试代理（proxy-library.json），带认证的 HTTP/HTTPS 与 SOCKS5 代理自动本地桥接（防 DNS 泄漏） | UI / API |
| **备份/回收站** | 导出/导入 zip 备份、软删除回收站、还原、按保留期清理 | UI / API |
| **存储管理** | 体积统计、清理 Chrome 缓存目录（含 `Default/Cache` 与顶层 `GrShaderCache` 等） | UI / API |
| **扩展管理** | 导入扩展目录、按 profile 启用（--load-extension），删除自动解绑 | UI / API |
| **Cookie 导入导出** | 走 CDP Network.getAllCookies / setCookies | UI / API |
| **窗口同步** | 多开自动平铺、统一尺寸（可选级联）、全部置前、批量打开 URL、同步标签页、关闭多余标签页、主从实时 URL + **键鼠群控同步** | UI / API |
| **硬件画像模板 / 字体校验** | 8 套 Win/macOS/Linux 硬件画像模板（含 GPU bucket）+ Canvas `measureText` 跨平台字体一致性审计 | UI / API |
| **MCP 会话级管理** | 会话创建/结束/列表与任务审计记录（`mcp/sessions.json`） | UI / API |
| **多语言 i18n** | 简体中文 / English 实时切换并持久化（`static/locales/*.json`） | UI / API |
| **内核管理** | 动态扫描 `kernels/` 与系统浏览器、`mmap` 检测原生开关、热切换与回滚、SHA-256 校验、zip/目录安装与删除 | UI / API |
| **诊断中心** | Crashpad 崩溃转储 + 日志错误扫描、盘符/空间/可写性/缓存/完整性健康检查、运行会话 DevTools 存活检测与清理 | UI / API |
| **WebView2 桌面版** | `pywebview`（Edge WebView2）独立窗口 + **系统托盘常驻** + 自动空闲端口 + 原生文件/目录选择框 + 打开数据目录 + 退出自动回收子进程 | `python -m ob desktop` / `D:\OwnBrowser\OwnBrowser.exe` |
| **地理位置指纹** | `--fingerprint-location=lat,lng,acc` | UI / API |
| **网络身份跟代理走** | 启动前经代理查出口国家推导 language/timezone/geo | UI / API |

## 快速开始

```powershell
cd D:\fandia\ownbrowser

# 1) 初始化默认配置（3 套：Windows 办公 / Windows 游戏本 / macOS 日常）
python -m ob init

# 2) 启动 Web 控制台（默认 http://127.0.0.1:8765）
python -m ob serve

# 3) 或纯命令行
python -m ob list
python -m ob new "我的小号"            # 随机生成一套自洽指纹
python -m ob launch <profile-id> --keep   # 启动并保持，Ctrl+C 关闭
python -m ob probe <profile-id>          # 启动→探测指纹→关闭，打印每项 PASS/FAIL
```

`ownbrowser.cmd` 是等价入口：`.\ownbrowser.cmd serve`。

## Web 控制台

`http://127.0.0.1:8765`

- 左侧：profile 列表（绿点=运行中）、新建、刷新
- 右侧：启动 / 关闭 / 检测指纹 / 保存 / 复制 / 移入回收站 / 彻底删除
- 八个配置页：身份与语言、屏幕与硬件、图形与音频、代理与网络（含代理库选择器）、内核指纹、扩展与 Cookie、JSON、探测结果
- 「随机生成一套指纹」会生成 OS/UA/platform/屏幕/语言/时区/GPU 自洽的一套配置
- 启动前会自动保存当前表单，保证跑的是最新指纹
- 顶部十二个视图：**环境管理 / 计划任务 / 自动化 API / MCP / 代理库 / 扩展 / 备份 / 存储 / 回收站 / 窗口同步 / 内核管理 / 诊断**

## WebView2 桌面版与打包

```powershell
cd D:\fandia\ownbrowser

# 源码直接启动桌面版（自动分配空闲端口，不撞 8765）
python -m ob desktop

# 打包成独立目录版 exe（建议输出到正常 Medium 完整性目录，如 D:\OwnBrowser）
python -X utf8 build_desktop.py --out D:\
D:\OwnBrowser\OwnBrowser.exe
```

> 说明：`build_desktop.py` 会自动生成图标、排除无用的 PyQt/tkinter 依赖（成品约 39 MB），并为 `kernels/` 创建 NTFS 目录联接（零拷贝）。
> 若某目录本身带有 `Low Mandatory Level`（如 `D:\fandia`），.NET CLR 会拒绝加载该目录下的 `Python.Runtime.dll`，因此建议将打包产物输出到 `D:\OwnBrowser` 等正常权限目录（桌面壳内也自带 `--app=` 独立窗口回退以防闪退）。

## 计划任务（定时启动/关闭环境）

UI：顶部「计划任务」→ 新建任务。CLI：

```powershell
python -m ob schedule list
python -m ob schedule add --name "每天启动" --profile <id> --task launch --kind daily --time 09:00
python -m ob schedule add --name "每周一关" --profile <id> --task close --kind weekly --time 18:00 --weekdays 1
python -m ob schedule run <task-id>      # 立即执行一次
python -m ob schedule remove <task-id>
```

规则（与 Prism 计划任务一致）：
- 调度：`once`（ISO 时间）/ `daily`（HH:MM）/ `weekly`（HH:MM + weekdays，0=周日）
- 错过策略：`skip`（超过 5 分钟空窗就跳过）/ `run_once`（补跑一次）；超过 24h 一律跳过
- 重试：`maxRetries` 0–3、`retryDelayMinutes` 1–60
- 并发：同时最多 2 个（可调 1–5），轮询 15s
- 落盘 `scheduler/tasks.json`（写前备份 `.backup`），审计 `logs/scheduler-audit.jsonl`

## 本地自动化 API

UI：顶部「自动化 API」→ 启动（会生成并显示一次性 accessToken）。只监听 `127.0.0.1`，所有调用要带 `Authorization: Bearer <token>`。

```bash
curl -s -X POST http://127.0.0.1:<port>/v1/call \
  -H "Authorization: Bearer <accessToken>" \
  -H "Content-Type: application/json" \
  -d '{"jsonrpc":"2.0","id":1,"method":"profiles.list"}'
```

方法白名单：`profiles.list` / `profiles.status` / `profiles.create` / `profiles.createBatch` / `profiles.launch` / `profiles.close`。
审计落盘 `logs/automation-audit.jsonl`。

## MCP（本地 AI 控制）

```powershell
python -m ob mcp        # stdio JSON-RPC 2.0，供 AI 客户端拉起
```

AI 客户端配置：命令 `python`，参数 `-m ob mcp`，工作目录 `D:\fandia\ownbrowser`。

- 全局开关 + 「允许 AI 创建环境」：`/api/mcp/permissions`
- 每个环境单独授权：`/api/mcp/profiles/<id>` → `{enabled:true}`
- 工具（18 个）：`ob_profiles_list` / `ob_profile_status` / `ob_profile_launch` / `ob_profile_close`、
  `ob_pages_snapshot` / `ob_pages_navigate` / `ob_pages_read_text` / `ob_pages_markdown` / `ob_pages_find` /
  `ob_pages_wait` / `ob_pages_click` / `ob_pages_type` / `ob_pages_hover` / `ob_pages_select` /
  `ob_pages_screenshot` / `ob_pages_click` 等、`ob_network_list`、`ob_scheduler_list` / `ob_scheduler_create`
- 底层的完整方法白名单 32 个：`mcp.profiles.*` / `mcp.pages.*` / `mcp.network.*` / `mcp.scheduler.*`

## HTTP API

```
GET    /api/health
GET    /api/profiles
POST   /api/profiles                       {name, notes?, tags?, fingerprint?}
GET    /api/profiles/<id>
PUT    /api/profiles/<id>                  {name?, notes?, tags?, fingerprint?}
DELETE /api/profiles/<id>
POST   /api/profiles/<id>/duplicate        {name?}
POST   /api/profiles/<id>/launch           {url?}
POST   /api/profiles/<id>/close
POST   /api/profiles/<id>/navigate         {url}
POST   /api/profiles/<id>/apply            （把当前指纹重新应用到运行中的实例）
GET    /api/profiles/<id>/probe
GET    /api/profiles/<id>/status
POST   /api/profiles/<id>/trash            （移入回收站，会先关闭实例）
POST   /api/profiles/<id>/extensions       {extensionIds:[...]}
GET    /api/profiles/<id>/cookies          （需运行中）
POST   /api/profiles/<id>/cookies          {cookies:[...]} 或 {path}
GET    /api/running
POST   /api/fingerprint/generate           {fingerprint?}

# 计划任务
GET    /api/scheduler/status
GET    /api/scheduler/tasks
POST   /api/scheduler/tasks                （创建任务）
PUT    /api/scheduler/tasks/<id>           （更新任务）
DELETE /api/scheduler/tasks/<id>
POST   /api/scheduler/tasks/<id>/run | enable | disable

# 本地自动化 API
GET    /api/automation/status
POST   /api/automation/start               （返回 accessToken）
POST   /api/automation/stop
POST   /api/automation/call                （需 Authorization: Bearer）

# MCP 权限
GET    /api/mcp/permissions
POST   /api/mcp/permissions                {enabled?, allowProfileCreation?}
POST   /api/mcp/profiles/<id>              {enabled}

# 代理库
GET    /api/proxies
POST   /api/proxies                        {name?, protocol?, host, port, username?, password?, tags?}
PUT    /api/proxies/<id>                   patch
DELETE /api/proxies/<id>
POST   /api/proxies/import                 {text}
POST   /api/proxies/<id>/test

# 回收站
GET    /api/trash
POST   /api/trash/<id>/restore
DELETE /api/trash/<id>
POST   /api/trash/purge                    {retentionDays}

# 备份
GET    /api/backups                        （列出已有备份及 manifest 信息）
POST   /api/backups                        {profileIds?:[]}
POST   /api/backups/import                 {path}
DELETE /api/backups/<name>

# 存储
GET    /api/storage
POST   /api/storage/clear-cache            {profileId?}

# 扩展
GET    /api/extensions
POST   /api/extensions/import              {path}
DELETE /api/extensions/<id>                （删除时自动从所有 profile 解绑）

# 窗口同步
GET    /api/window-sync/status
POST   /api/window-sync/tile | uniform-size | visit | same-tabs | close-tabs | bring-to-front | start | stop | dispatch-input

# 硬件画像模板 / 字体审计 / MCP 会话 / 语言
GET    /api/hardware-profiles
POST   /api/profiles/<id>/apply-hardware-profile   {hardwareProfileId}
GET    /api/profiles/<id>/font-audit
GET    /api/mcp/sessions
POST   /api/mcp/sessions/start
POST   /api/mcp/sessions/<id>/stop
GET    /api/ui-language
POST   /api/ui-language                    {language: "zh-CN"|"en-US"}

# 内核管理
GET    /api/kernels                        （?refresh=1 强制重扫）
POST   /api/kernels/select | rollback | verify | install
DELETE /api/kernels/<id>

# 诊断中心
GET    /api/diagnostics                    （总览）
GET    /api/diagnostics/crashes | storage-health | session-health
POST   /api/diagnostics/cleanup-sessions
```

## 数据落盘

- 运行时数据根目录：`D:\fandia\ownbrowser\data`（可用 `OB_PROFILES_DIR` 覆盖）
- Profile 配置：`data\profiles\<id>\profile.json`、`fingerprint.json`
- 浏览器数据：`data\profiles\<id>\chrome-profile\`
- 计划任务：`data\scheduler\tasks.json`、审计 `data\logs\scheduler-audit.jsonl`
- 自动化 API / MCP 审计与权限：`data\logs\automation-audit.jsonl`、`data\mcp\permissions.json`

> 数据目录故意放在 D 盘（项目内），不放 `%USERPROFILE%` / `%TEMP%`：
> 实测 fingerprint-chromium 内核在 C 盘用户目录下创建 ProcessSingleton 锁文件会
> `ERROR_ACCESS_DENIED` 并直接退出（exit 21 / 0x15），放到 D 盘即正常。

## 云端 Linux VM / Docker 部署

无需重写为 Rust/Go，可直接以纯服务端模式部署到 Linux 云主机或 Docker：

```bash
cp deploy/.env.example .env   # 设置 OB_AUTH_TOKEN 或 OB_AUTH_PASSWORD
docker compose up -d --build
```

- **Linux 内核兼容**：自动扫描 `kernels/` 下的 `chrome` / `chromium`，支持 `.tar.gz` / `.tar.xz` / `.zip` 内核包安全安装，以及单二进制 ELF 原生开关 `mmap` 检测。
- **双显示模式**：`OB_DISPLAY_MODE=headless`（最低内存，适合 API/MCP）或 `OB_DISPLAY_MODE=xvfb`（内置 `Xvfb + fluxbox + x11vnc + noVNC` 远程桌面）；Profile 内也支持单独设置 `headless: auto | off | new`。
- **访问鉴权**：支持 Bearer / `X-OB-Token` / Basic Auth / HttpOnly HMAC Cookie 登录模态框与失败限流；绑定 `0.0.0.0` 未配口令时自动生成一次性随机令牌。

详见 [docs/CLOUD_DEPLOY.md](docs/CLOUD_DEPLOY.md)。

## 自检

```powershell
python -m ob selftest                 # 模型/存储/HTTP + 真实浏览器指纹 + 稳定性 + API
python -m ob selftest --skip-browser  # 只跑纯逻辑与 HTTP
python tests\test_persistence.py      # cookie 跨重启、指纹跨重启稳定
python tests\test_webui.py            # 真实浏览器打开控制台做 UI 端到端
python tests\test_features.py         # 计划任务 / 自动化 API / MCP 三大能力（纯逻辑 + HTTP）
python tests\test_e2e_paid.py         # MCP stdio 子进程 + 自动化 API 控制真实浏览器
python tests\test_webui_features.py   # 三大能力的 Web 视图端到端
python tests\test_kernel.py           # 内核级指纹：原生性 + 参数生效 + 与 CDP 模式对照
python tests\test_geo_location.py     # 定位 / 代理出口身份
python tests\test_product_features.py # 代理库/桥接/备份/回收站/存储/扩展/cookie
python tests\test_api_features.py     # 产品功能 HTTP 端点（含备份列表/删除、扩展自动解绑）
python tests\test_pages_extra.py      # 页面扩展操作（键盘/滚动/坐标点击/HAR）
python tests\test_webui_product.py    # 代理库/扩展/备份/存储/回收站 + 编辑器扩展/Cookie/代理选择器 UI 端到端
python tests\test_p1_features.py      # 窗口同步 / 内核管理 / 诊断中心（模块 + HTTP + 真实浏览器 UI）
python tests\test_parity_features.py  # SOCKS5 认证桥接 / 键鼠群控 / 硬件模板 / 字体审计 / MCP 会话 / i18n
```

最近一次结果（fingerprint-chromium 150.0.7871.186 内核）：全部 PASS，含
UA / platform / language / languages / timezone / locale / webdriver / hardwareConcurrency /
deviceMemory / screen / availHeight / devicePixelRatio / window.outer / webgl vendor+renderer /
canvas hash 稳定性 / 跨导航保持 / cookie 跨重启保持 / UI 端到端，
计划任务（调度计算、missed 策略、重试、审计）、自动化 API（token 鉴权、方法白名单、真启动/关闭）、
MCP（stdio 握手、18 工具、权限开关、页面快照→点击→标题变化），
以及内核级：`--fingerprint-*` 原生生效、`getImageData/measureText/getParameter/userAgent` 等
getter 全为 `[native code]`、同 seed 完全确定、`disable-spoofing` 选择性关闭。

## 目录结构

```
ownbrowser/
  kernels/         fingerprint-chromium 内核（fc144 / fc150，各约 400MB）
  ob/
    models.py      Fingerprint / ScreenSpec / WebGLSpec / ProxySpec / Profile
    store.py       profile 持久化（原子写、复制、删除）
    kernel.py      内核发现 / 原生性判定 / --fingerprint-* 参数生成
    paths.py       数据目录与测试临时目录（都在项目盘符下）
    launcher.py    Chromium 进程启动 + 参数拼装 + DevTools 探测
    cdp.py         极简 CDP 同步客户端
    inject.py      Emulation 应用 + 注入脚本生成 + 探测脚本
    session.py     启动/关闭/导航/应用指纹/探测 的会话管理
    randomize.py   自洽指纹随机生成器
    scheduler.py   计划任务（TaskStore / SchedulerManager / AuditLog）
    pages.py       页面控制原语（快照/点击/输入/截图/Markdown/网络）
    automation.py  本地自动化 API（127.0.0.1 + Bearer token）
    mcp.py         MCP stdio 服务（JSON-RPC 2.0，18 个工具）
    server.py      HTTP API + 静态资源服务
    cli.py         命令行
    selftest.py    自检
  static/          Web 控制台（index.html / app.js / style.css）
  tests/           persistence / webui 端到端测试
  run.py           python run.py ...
  ownbrowser.cmd   Windows 入口
```

## 已知边界

- 指纹注入是「页面 JS 层 + CDP Emulation 层」，不是 Chromium 源码级改动；对会对比 `toString()`/`hasOwnProperty` 等深度探测的站点，注入层能被识别。要更底层需要自编译 Chromium 改 `third_party/blink`，那是一条独立工程。
- Canvas/Audio 噪声是确定性种子，同一 profile 重启后一致；换 seed 即换指纹。
- `--proxy-server` 是 Chromium 全局代理参数，profile 级别生效；需要「每 profile 不同出口」时给每个 profile 配不同代理即可。
- 本机 Chrome 版本升级后 UA 里的版本号不会自动跟随，改 `fingerprint.user_agent` 即可。
