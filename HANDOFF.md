# OwnBrowser 交接文档：UI 与外设模块设计

> 给接手 UI / 外围模块的 agent。
> 本文只描述**当前已经实现并验证过**的事实，以及**还缺什么、怎么接**。
> 代码位置：`D:\fandia\ownbrowser`。

---

## 1. 项目一句话

一个自建的指纹浏览器：本机 Chromium 内核（fingerprint-chromium 开源版）做原生指纹 + Python 标准库写应用层（profile 管理、Web 控制台、本地自动化 API、MCP、计划任务、代理/扩展/备份等）。

**跑法**

```powershell
cd D:\fandia\ownbrowser
python -m ob serve          # http://127.0.0.1:8765  Web 控制台 + HTTP API
python -m ob selftest       # 全量自检（含真实浏览器）
python -m ob list           # 命令行看 profile
python -m ob mcp            # stdio MCP（供 AI 客户端拉起）
```

**依赖**：Python 3.14，第三方包只有 `websocket-client`（CDP）、`requests`（geoip 查询，可选）。
Web 服务用标准库 `http.server`，无前端框架，无构建步骤。

---

## 2. 目录结构与模块职责

```
ownbrowser/
  ob/                     后端（Python）
    __init__.py           版本号
    models.py             Fingerprint / Profile / ScreenSpec / WindowSpec / WebGLSpec / ProxySpec / LocationSpec
    store.py              profile 持久化（data/profiles/<id>/），回收站
    paths.py              数据目录（data/ 与 data/tmp/）
    kernel.py             内核发现 / 原生性判定 / 【--fingerprint-* 参数生成】
    launcher.py           Chromium 进程启动、参数拼装、扩展参数、代理桥接、CDP 探测
    cdp.py                极简 CDP 同步客户端
    inject.py             CDP Emulation 应用 + JS 注入（仅回退模式用）+ 探测脚本
    session.py            SessionManager：launch / close / navigate / apply / probe / status
    randomize.py          随机自洽指纹
    geoip.py              代理出口 → 语言/时区/几何（network_identity_mode=proxy 时用）
    scheduler.py          计划任务（TaskStore / SchedulerManager / AuditLog）
    automation.py         本地自动化 API（127.0.0.1 + Bearer token + JSON-RPC）
    mcp.py                MCP stdio 服务（56 个白名单方法，32 个 MCP 工具）
    pages.py              PageController：页面读取/操作原语（snapshot/click/type/... + 新加键盘/滚动/drag/HAR）
    proxylib.py           代理库（proxy-library.json）
    proxybridge.py        带认证 http 代理的本地桥接
    backup.py             备份导出/导入（zip）
    storage.py            存储统计 / 清缓存
    extensions.py         扩展导入/列表/启用路径
    cookies.py            Cookie 导出/导入（CDP）
    server.py             HTTP API + 静态资源
    cli.py                命令行入口
    selftest.py           主自检
  static/                 Web 控制台（无框架，纯 JS）
    index.html            topnav 视图 + profile 编辑器（含 tab）+ 新视图的壳
    app.js                API 封装、表单绑定、视图切换
    style.css             深色主题
  tests/                  回归测试（见第 9 节）
  data/                   运行时数据（profile、缓存、备份、日志）
  kernels/                fingerprint-chromium 内核（fc144 / fc150，两个目录）
  tools/                  一次性探测/分析脚本（asiar 解包、dll 扫描等，非运行依赖）
```

**数据落盘**（`data/` 可用环境变量 `OB_PROFILES_DIR` 改根）：

```
data/
  profiles/<id>/profile.json          Profile（含 fingerprint）
  profiles/<id>/chrome-profile/       真实 Chrome user-data-dir
  trash/<id>/                         回收站（profile.json + .trashed.json）
  backups/backup-*.zip                备份
  exports/cookies-<id>.json           Cookie 导出
  extensions/<id>/                    导入的扩展目录
  proxy-library.json                  代理库
  scheduler/tasks.json                计划任务（带 .backup）
  logs/scheduler-audit.jsonl          计划任务审计
  logs/automation-audit.jsonl         自动化 API 审计
  mcp/permissions.json                MCP 权限
  tmp/                                测试临时目录
```

---

## 3. 数据模型（与 UI/API 直接相关）

### Profile（`/api/profiles` 返回）

| 字段 | 类型 | 说明 |
|---|---|---|
| `id` | str | 12 位 hex |
| `name` | str | 显示名 |
| `notes` | str | 备注 |
| `tags` | list[str] | 标签 |
| `extension_ids` | list[str] | 启用的扩展 id（**新**） |
| `created_at` / `updated_at` / `last_launched_at` | int(ms) | 时间戳 |
| `fingerprint` | Fingerprint | 见下 |

接口返回还会附带 `running`（bool）和 `status`（`/api/profiles/<id>` 时）。

### Fingerprint 字段（全部可在 UI 编辑）

**内核级（本轮新增 UI「内核指纹」标签已有部分）**
`kernel`(auto/cdp)、`fingerprint_seed`、`fingerprint_platform`、`fingerprint_platform_version`、`fingerprint_brand`、`fingerprint_brand_version`、`disable_spoofing`(list: font/audio/canvas/clientrects/gpu)

**身份与语言**：`user_agent`、`ua_platform`、`ua_platform_version`、`platform`、`language`、`languages[]`、`timezone`、`locale`

**硬件/屏幕**：`hardware_concurrency`、`device_memory`、`screen{width,height,avail_height_offset,color_depth}`、`window{width,height}`、`device_pixel_ratio`、`spoof_screen`、`spoof_hardware`

**图形/音频**：`webgl{vendor,renderer}`、`webgl_seed`、`canvas_mode`(off/export/full)、`canvas_seed`、`canvas_strength`、`audio_mode`(on/off)、`audio_seed`

**网络**：`spoof_webdriver`、`webrtc_policy`、`proxy{server,username,password}`、`network_identity_mode`(manual/proxy)、`location{enabled,latitude,longitude,accuracy_meters}`

**启动**：`start_url`、`extra_args[]`

---

## 4. HTTP API 清单（后端已实现，UI 可直接用）

统一响应：成功 `{"ok": true, ...}`，失败 `{"ok": false, "error": "..."}`，状态码 400/404/409/500。

### 4.1 Profile

```
GET    /api/health
GET    /api/running
GET    /api/profiles                      → {profiles:[...]}
POST   /api/profiles                      {name, notes?, tags?, fingerprint?} → 201 {profile}
GET    /api/profiles/<id>                 → {profile, status}
PUT    /api/profiles/<id>                 {name?, notes?, tags?, extension_ids?, fingerprint?}
DELETE /api/profiles/<id>                 直接删除（连 chrome-profile）
POST   /api/profiles/<id>/duplicate       {name?}
POST   /api/profiles/<id>/launch          {url?}
POST   /api/profiles/<id>/close
POST   /api/profiles/<id>/navigate        {url}
POST   /api/profiles/<id>/apply           把当前指纹重新应用到运行中实例
GET    /api/profiles/<id>/probe           指纹探测
GET    /api/profiles/<id>/status
POST   /api/profiles/<id>/trash           移入回收站（会先 close）
POST   /api/profiles/<id>/extensions      {extensionIds:[...]} 覆盖绑定
GET    /api/profiles/<id>/cookies         → {cookies:[...]}（需运行中）
POST   /api/profiles/<id>/cookies         {cookies:[...]} 或 {path}
POST   /api/fingerprint/generate          {fingerprint?} → {fingerprint}
```

### 4.2 计划任务（已实现，UI 已有视图）

```
GET    /api/scheduler/status
GET    /api/scheduler/tasks
POST   /api/scheduler/tasks               draft
PUT    /api/scheduler/tasks/<id>          draft
DELETE /api/scheduler/tasks/<id>
POST   /api/scheduler/tasks/<id>/run | enable | disable
```

draft 字段：`name, profileId, action(launch|close), schedule{kind: once|daily|weekly, runAt?, time?, weekdays?}, enabled, missedPolicy(run_once|skip), maxRetries(0-3), retryDelayMinutes(1-60)`

### 4.3 本地自动化 API（已实现）

```
GET    /api/automation/status
POST   /api/automation/start              → {status, accessToken}
POST   /api/automation/stop               {emergency?}
POST   /api/automation/call               {method, params}  需 Authorization: Bearer <token>
```

`/v1/call` 方法白名单：`profiles.list/status/create/createBatch/launch/close`

### 4.4 MCP 权限（已实现）

```
GET    /api/mcp/permissions               → {policy:{enabled, allowProfileCreation, profiles:{<id>:bool}}}
POST   /api/mcp/permissions               {enabled?, allowProfileCreation?}
POST   /api/mcp/profiles/<id>             {enabled}
```

### 4.5 代理库（已实现，含 UI）

```
GET    /api/proxies                       → {proxies:[{id,name,protocol,host,port,username,password,tags,enabled,createdAt,lastTest}]}
POST   /api/proxies                       {name?, protocol?(http|https|socks4|socks5), host, port, username?, password?, tags?} → 201 {proxy}
PUT    /api/proxies/<id>                  patch
DELETE /api/proxies/<id>
POST   /api/proxies/import                {text:"host:port\nhost:port:user:pass\nhttp://u:p@h:p"} → {created[], count}
POST   /api/proxies/<id>/test             → {result:{ok, latencyMs, ip, country, timezone}}（经代理查 ip-api.com）
```

**注意**：`lastTest` 是嵌套对象；测试需要外网，离线环境会返回 ok=false。

### 4.6 回收站（已实现，含 UI）

```
GET    /api/trash                         → {items:[{id,name,trashedAt}]}
POST   /api/trash/<id>/restore
DELETE /api/trash/<id>                    彻底删除
POST   /api/trash/purge                   {retentionDays}  清理超过 N 天的
```

### 4.7 备份（已实现，含 UI）

```
GET    /api/backups                       → {backups:[{name,path,sizeBytes,createdAt,profiles,valid}], dir}
POST   /api/backups                       {profileIds?:[]} → {path}
POST   /api/backups/import                {path} → {created:[new ids]}
DELETE /api/backups/<name>                删除备份文件（防路径穿越）
```

### 4.8 存储（已实现，含 UI）

```
GET    /api/storage                       → {vault, totalBytes, profiles:[{id,name,sizeBytes,chromeProfileBytes}], trashCount, backupsCount}
POST   /api/storage/clear-cache           {profileId?} → {removedBytes, removedDirs}
```

### 4.9 扩展（已实现，含 UI）

```
GET    /api/extensions                    → {extensions:[{id,name,version,path,enabled,createdAt}]}
POST   /api/extensions/import             {path:"绝对路径，目录需含 manifest.json"} → 201 {extension}
DELETE /api/extensions/<id>               → {ok, unbound}（自动从所有 profile 解绑）
```

profile 绑定走 `POST /api/profiles/<id>/extensions {extensionIds:[...]}` 或 `PUT /api/profiles/<id> {extension_ids:[...]}`。

### 4.10 窗口同步（已实现，含 UI）

```
GET    /api/window-sync/status
POST   /api/window-sync/tile              {profileIds?, cols?, gap?}
POST   /api/window-sync/uniform-size      {width?, height?, profileIds?, cascade?, offset?}
POST   /api/window-sync/visit             {url, profileIds?}
POST   /api/window-sync/same-tabs         {masterId, slaveIds?}
POST   /api/window-sync/close-tabs        {profileIds?, keepFirst?}（始终保留 CDP 附着页）
POST   /api/window-sync/bring-to-front    {profileIds?}
POST   /api/window-sync/start             {masterId, slaveIds?}
POST   /api/window-sync/stop
```

### 4.11 内核管理（已实现，含 UI）

```
GET    /api/kernels?refresh=1             → {activePath, previousPath, kernelsDir, kernels:[...]}
POST   /api/kernels/select                {id|path}（热切换并写入 kernel-config.json）
POST   /api/kernels/rollback
POST   /api/kernels/verify                {id|path, expectedSha256?}
POST   /api/kernels/install               {path(.zip 或目录), name?, expectedSha256?}
DELETE /api/kernels/<id>                  （仅允许删除非激活的本地内核）
```

### 4.12 诊断中心（已实现，含 UI）

```
GET    /api/diagnostics                   → {overallStatus, checkedAt, crashes, storage, sessions}
GET    /api/diagnostics/crashes
GET    /api/diagnostics/storage-health
GET    /api/diagnostics/session-health
POST   /api/diagnostics/cleanup-sessions
```

---

## 5. MCP 方法（56 个，工具 32 个）

`mcp.profiles.*`：list / status / launch / close / create / createBatch
`mcp.pages.*`：open / read / text / attribute / markdown / table / list / find / schema / navigate / reload / hover / click / type / setChecked / selectOption / select / screenshot / fullScreenshot / waitElement / waitText / waitUrl / waitStable / wait / back / forward / scrollIntoView / scroll / rect / clickPoint / clickAndHold / drag / keys / key / dialog / setInputFiles / targets / waitDownload / clickAndWait
`mcp.network.*`：list / offline / get / harStart / harStop
`mcp.scheduler.*`：list / create / remove（另有 `mcp.tasks.*` 别名）

MCP 工具（`tools/list`，32 个）：`ob_profiles_list` / `ob_profile_status` / `ob_profile_launch` / `ob_profile_close` / `ob_pages_snapshot` / `ob_pages_navigate` / `ob_pages_read_text` / `ob_pages_markdown` / `ob_pages_find` / `ob_pages_wait` / `ob_pages_click` / `ob_pages_type` / `ob_pages_hover` / `ob_pages_select` / `ob_pages_screenshot` / `ob_pages_back` / `ob_pages_forward` / `ob_pages_scroll` / `ob_pages_scroll_into_view` / `ob_pages_rect` / `ob_pages_click_point` / `ob_pages_drag` / `ob_pages_keys` / `ob_pages_key` / `ob_pages_dialog` / `ob_pages_targets` / `ob_network_list` / `ob_network_get` / `ob_network_har_start` / `ob_network_har_stop` / `ob_scheduler_list` / `ob_scheduler_create`

---

## 6. 现有 Web 控制台结构（UI 改造的入口）

`static/index.html` 顶部导航（`.topnav-btn` + `data-view`）：

| 视图 id | 名字 | 内容 |
|---|---|---|
| `profiles` | 环境管理 | 左侧 profile 列表 + 右侧编辑器（8 个 tab：basic / hardware / graphics / network / kernel / extras / raw / probe） |
| `scheduler` | 计划任务 | 任务表 + 新建任务模态框 |
| `automation` | 自动化 API | 启停按钮 + token 展示 |
| `mcp` | MCP | 全局开关 + 按环境授权开关 |
| `proxies` | 代理库 | 代理列表、增删改、批量导入、测试、「使用」填入当前环境 |
| `extensions` | 扩展 | 目录导入、列表、已绑定环境数、删除（自动解绑） |
| `backups` | 备份 | 全部/按环境导出、已有备份列表、导入、删除 |
| `storage` | 存储 | 总占用 + 每环境大小 + 单/全部清缓存 |
| `trash` | 回收站 | 列表、还原、按保留期清理、彻底删除 |
| `window-sync` | 窗口同步 | 运行窗口列表、主从实时 URL 同步、平铺/统一尺寸/置前/标签页/批量打开 URL |
| `kernels` | 内核管理 | 扫描本地与系统内核、热切换/回滚、SHA-256 校验、zip/目录安装与删除 |
| `diagnostics` | 诊断 | 存储与盘符健康检查、运行会话健康、崩溃转储与日志错误、清理失效会话 |

`app.js` 的约定：
- `const VIEWS = ['profiles','scheduler','automation','mcp','proxies','extensions','backups','storage','trash','window-sync','kernels','diagnostics']` —— 加新视图要在数组里加上，并在 `showView()` 里挂载该视图的数据加载函数；
- `FIELDS` 数组是「表单 id → fingerprint 路径」映射（`['f-xxx', ['a','b'], 'str'|'int'|'float'|'bool'|'csv']`），加字段就追加一行 + 在 `index.html` 对应 pane 里加一个 `<label>`；
- `api(path, {method, body})` 统一走 `/api` 前缀，出错抛 `Error(message)`；
- `toast(msg, bad)`、`escapeHtml(s)`；
- 现有绑定入口：`bind()`（profile 编辑器）与 `bindPaidFeatures()`（三个新视图）；
- 刷新列表用 `refreshList()`；状态条用 `renderStatus()`。

**现有 UI 里已经有**：内核指纹 tab 的 seed / platform / platform_version / brand / brand_version / disable_spoofing / network_identity_mode / location(enabled, lat, lng, accuracy)；`kernel-info` 显示当前内核是否 native；P0 全部视图（代理库、回收站、备份、存储、扩展）以及编辑器里的代理库选择器、扩展勾选绑定、Cookie 导入导出、「移入回收站」按钮；P1 中的窗口同步、内核管理、诊断三个视图及 `pywebview` 原生文件/目录选择框对接。

**还没有的**：仅剩 Prism 私有内核专属补丁（`--fingerprint-render-identity`、`--fingerprint-language`）与云端/团队协作/自动更新服务（单机离线自用默认不需要）。

### 给 UI agent 的接入步骤（通用）

1. `index.html`：在 `<nav class="topnav">` 加一个 `<button class="topnav-btn" data-view="xxx">`，并在 `<main id="view-xxx" class="view hidden">` 放页面骨架；
2. `app.js`：`VIEWS` 加 `'xxx'`；`showView()` 里加 `if (name==='xxx') refreshXxx();`；写 `async function refreshXxx()` 调 API、渲染表格；
3. 需要弹窗就仿照 `#task-modal` + `.modal-card`；
4. 回归：`tests/test_webui.py`（老视图）与 `tests/test_webui_features.py`（视图切换）要过。

---

## 7. 待做清单（按优先级）

### 7.1 给 UI agent

**P0：给已有 API 补 UI（已完成 ✅）**
- [x] 代理库视图：列表（protocol/host/port/username/tags/lastTest 状态）、新增/编辑/删除、批量导入（多行文本）、测试按钮（显示延迟/出口国家）、点「使用」把代理填进当前 profile 的 `proxy` 字段并保存；
- [x] 回收站视图：列表、还原、彻底删除、按保留期清理；编辑器新增「移入回收站」；
- [x] 备份视图：导出（可全选或按 profile）、列出已有备份、导入（填路径或行内点导入）、删除、导入后刷新 profile 列表；
- [x] 存储视图：总占用 + 每 profile 大小明细 + 清缓存按钮（单 profile / 全部）；已修复真实 `Default/Cache` 与顶层 `GrShaderCache` 等路径清理；
- [x] 扩展视图：导入（输入目录绝对路径）、列表（含已绑定数）、删除（后端自动从 profile 解绑）；在 profile 编辑器「扩展与 Cookie」tab 加扩展多选（读 `/api/extensions`，写 `POST /api/profiles/<id>/extensions`）；
- [x] profile 编辑器：Cookie 导出（调 `GET /api/profiles/<id>/cookies` 下载 json）与导入（`POST`）；
- [x] profile 编辑器：代理库选择器（从 `/api/proxies` 选一条填到 `f-proxy_server` / `f-proxy_username` / `f-proxy_password`）。

**P1：外围功能**
- [x] 窗口同步：`ob/windowsync.py` + `/api/window-sync/*` + UI 视图（tile / uniform-size / visit / same-tabs / close-tabs / bring-to-front / start / stop / status）；已修 `close_tabs` 保留 CDP 附着页并为 `Cdp.send()` 加线程锁；
- [x] 内核管理：`ob/kernels_manager.py` + `/api/kernels/*` + UI 视图（动态扫描 `paths.kernels_root()`、`mmap` 检测开关、切换/回滚/SHA-256 校验/zip 或目录安装/删除）；
- [x] 诊断：`ob/diagnostics.py` + `/api/diagnostics/*` + UI 视图（crash-history / storage-health / session-health / cleanup-sessions）；
- [x] 桌面版外壳：`ob/desktop.py` + `desktop_app.py` + `build_desktop.py`（`pywebview` Edge WebView2 + 原生文件/目录选择框 + `--app=` 回退；建议打包输出到正常 Medium 完整性目录如 `D:\OwnBrowser`）；
- [x] i18n：`static/locales/zh-CN.json` + `en-US.json` + `app.js` `t()` + `/api/ui-language`；
- [x] MCP 会话模型：`McpSessionStore` + `mcp.session.start/stop/list` + `/api/mcp/sessions/*` + UI 视图；
- [x] 系统托盘：`ob/desktop.py` 集成 `pystray`（显示/隐藏/打开数据目录/关闭所有浏览器/关闭最小化到托盘/退出）；
- [x] SOCKS5 认证本地桥接：`ob/proxybridge.py` 完整支持 RFC 1928/1929 并接入 `ob/launcher.py`；
- 更新/公告/广告：不需要接第三方服务；做成 config 驱动的可选模块（`ob/updates.py`，读 `data/config.json` 里的 feed URL，没配就返回 disabled）；

**P2：指纹自洽（已完成 ✅）**
- [x] 字体清单校验：`ob/hardware_profiles.py::audit_fonts` + `ob/inject.py::build_font_audit_js` + `/api/profiles/<id>/font-audit` + `font_audit_enabled`；
- [x] 硬件画像模板：`ob/hardware_profiles.py`（8 套 Win/macOS/Linux 模板 + `gpu_bucket` + `pick_by_seed`）+ `/api/hardware-profiles` + `/api/profiles/<id>/apply-hardware-profile`。

### 7.2 已知限制（写死，别浪费时间）

- `--fingerprint-screen-width/height`、`--fingerprint-device-scale-factor` 在 fc144/fc150 上**被内核忽略**；screen 和 dpr 由 CDP `Emulation.setDeviceMetricsOverride` 负责（`inject.apply_emulation` 的 `metrics`）。不要去掉这个 CDP 调用。
- `--fingerprint-render-identity`、`--fingerprint-language` 在 fc144/fc150 里**不存在**（Prism 私有内核才有）。
- 内核在 `C:\Users\...` / `%TEMP%` 下创建 ProcessSingleton 会 `ERROR_ACCESS_DENIED`（exit 21 / 0x15）→ 数据目录必须在 D 盘（已是 `data/`）。
- 代理带认证时必须走 `proxybridge`（Chrome 的 `--proxy-server` 不支持 user:pass）；桥接只支持 http 上游，socks 由 Chrome 直连。
- 代码没有用任何前端框架/打包器，UI 改动直接改 `static/` 即可，无需构建。

---

## 8. 回归测试（改完必须跑）

```powershell
cd D:\fandia\ownbrowser
python -X utf8 -m ob selftest                 # 模型/存储/HTTP/真实浏览器指纹/稳定性
python -X utf8 tests\test_kernel.py           # 内核级指纹、原生性、参数
python -X utf8 tests\test_geo_location.py     # 定位 / 代理出口身份
python -X utf8 tests\test_features.py         # 计划任务 / 自动化 API / MCP
python -X utf8 tests\test_e2e_paid.py         # MCP stdio + 自动化 API 真启停
python -X utf8 tests\test_product_features.py # 代理库/桥接/备份/回收站/存储/扩展/cookie
python -X utf8 tests\test_api_features.py     # 新 HTTP 端点
python -X utf8 tests\test_pages_extra.py      # 新页面操作（键盘/滚动/坐标点击/HAR）
python -X utf8 tests\test_webui.py            # 控制台 UI（真实 Chrome）
python -X utf8 tests\test_webui_features.py   # 计划任务 / 自动化 API / MCP 视图 UI
python -X utf8 tests\test_webui_product.py    # 代理库 / 扩展 / 备份 / 存储 / 回收站 + 编辑器扩展/Cookie/代理选择器 UI
python -X utf8 tests\test_p1_features.py      # 窗口同步 / 内核管理 / 诊断中心（模块 + HTTP + 真实浏览器 UI）
python -X utf8 tests\test_parity_features.py  # SOCKS5 认证桥接 / 键鼠群控 / 硬件模板 / 字体审计 / MCP 会话 / i18n
```

全部当前通过（2026-12 状态）。测试用 `data/tmp/` 做临时目录，跑完可删。真实浏览器测试依赖内核在 `kernels/`（fc150 默认）。

---

## 9. 约定与风格

- 一律中文注释/文案；代码保持纯 Python 文件，每个功能一个模块，函数短小；
- 新增 API 直接写在 `server.py` 的 `_api_get / _api_post / do_PUT / do_DELETE` 里（模式：正则匹配路径 → 调模块函数 → `self._json(...)` / `self._error(...)`）；
- 新增状态落盘放 `store.vault` 下（`data/`），不要往 `C:` 写；
- 不要引入第三方依赖除非必要（现在只有 websocket-client、requests）；
- 不要把密钥/凭据写进代码或提交到仓库（`data/` 不应提交）；
- 测试用 `ob.paths.TempDir`（会自动落在 `data/tmp/`，结束后删）。
- 指纹修改后要能通过 `probe` 验证：`GET /api/profiles/<id>/probe` 会返回 UA/platform/language/languages/timezone/locale/webdriver/hardwareConcurrency/deviceMemory/screen/availHeight/devicePixelRatio/window/webgl/canvasHash 等字段。

---

## 10. 快速验收标准（给 UI/外围 agent）

1. 每个新页面在 `python -m ob serve` 后能打开、能读真实数据、增删改查都通；
2. 相关回归测试全部通过，新增功能带测试；
3. 不破坏现有 4 个视图与 profile 编辑器（`test_webui.py` / `test_webui_features.py` 必须过）；
4. 改完 `README.md` 的能力表与 API 列表同步更新；
5. 提交前确认 `data/` 里没有未清理的临时 profile、没有残留 chrome 进程（`Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" | Where-Object { $_.CommandLine -match 'fandia' }`）。
