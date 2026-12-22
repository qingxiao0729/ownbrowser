# OwnBrowser 云端 Linux VM / Docker 部署指南

无需重写成 Rust/Go：控制端常驻内存仅约 25–40 MB，95% 以上资源消耗在 Chromium 本身。直接通过 Docker 或 `systemd` 部署纯服务端 `python3 -m ob serve` 即可。

## 1. 快速启动（Docker Compose）

```bash
git clone https://github.com/qingxiao0729/ownbrowser.git
cd ownbrowser
cp deploy/.env.example .env
# 编辑 .env，至少设置 OB_AUTH_TOKEN 或 OB_AUTH_PASSWORD
docker compose up -d --build
```

访问控制台：`http://<你的服务器IP>:8765`

> 安全默认策略：绑定 `0.0.0.0` 且未配置 `OB_AUTH_TOKEN` / `OB_AUTH_PASSWORD` 时，服务会自动生成一次性随机访问令牌并打印到日志（`docker compose logs ownbrowser`）。

## 2. 两种云端显示模式

| 模式 | 环境变量 | 适用场景 | 内存开销 |
| :--- | :--- | :--- | :--- |
| **无头模式（默认）** | `OB_DISPLAY_MODE=headless` | 自动化 API / MCP / 批量抓取 | 最低 |
| **远程桌面模式** | `OB_DISPLAY_MODE=xvfb` | 人工登录 / 手动操作浏览器窗口 | 增加 ~80–120 MB（Xvfb + fluxbox + x11vnc + noVNC） |

启用 `xvfb` + `noVNC` 远程桌面：

```bash
# 在 .env 中设置：
OB_DISPLAY_MODE=xvfb
OB_VNC_PASSWORD=改成强密码
OB_NOVNC_URL=http://<你的服务器IP>:6080/vnc.html
docker compose up -d
```

打开控制台右上角的「远程桌面」按钮即可在浏览器内操作云端 Chromium 窗口。

> 建议：生产环境不要直接将 `6080` 端口裸露公网，优先通过 SSH 端口转发（`ssh -L 6080:127.0.0.1:6080 user@server`）或反向代理加 TLS/鉴权访问。

## 3. 放入 Linux 版 fingerprint-chromium 内核

镜像默认安装 Debian `chromium`（会自动回退为 CDP 注入模式）。若需**内核级原生指纹**，下载 Linux x64 版 `fingerprint-chromium` 并解压到宿主机 `./kernels/fc150/`（或通过控制台「内核管理」直接安装 `.tar.gz` / `.zip`）：

```bash
mkdir -p kernels/fc150
tar -xf ungoogled-chromium_linux_x64.tar.gz -C kernels/fc150
chmod +x kernels/fc150/*/chrome 2>/dev/null || chmod +x kernels/fc150/chrome
docker compose restart ownbrowser
```

OwnBrowser 会自动扫描 `kernels/` 下的 `chrome` / `chromium` 可执行文件，并对单二进制 ELF 执行 `mmap` 原生开关检测。

## 4. 启用 HTTPS（可选 Caddy 反向代理）

在 `.env` 中设置：

```bash
OB_DOMAIN=browser.yourdomain.com
OB_TRUST_PROXY=1
```

然后启动含 Caddy 的 profile：

```bash
docker compose --profile https up -d
```

## 5. 裸机 Linux VM（systemd）部署

```bash
sudo apt-get update
sudo apt-get install -y python3 python3-pip chromium xvfb fonts-wqy-zenhei
sudo cp -r . /opt/ownbrowser
cd /opt/ownbrowser
sudo pip3 install --break-system-packages -r requirements.txt
sudo cp deploy/.env.example .env
sudo cp deploy/ownbrowser.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ownbrowser
```

## 6. 鉴权与 API 调用

开启鉴权后，所有 `/api/*`（除 `/api/auth/status`、`/api/auth/login`、`/api/auth/logout` 及精简版 `/api/health`）均需通过以下任一方式认证：

- `Authorization: Bearer <OB_AUTH_TOKEN>`
- `X-OB-Token: <OB_AUTH_TOKEN>`
- `Authorization: Basic <base64(user:password)>`
- Web 控制台登录获取的 `ob_session` HttpOnly Cookie（带 5 分钟 10 次失败限流）

```bash
curl -s http://<HOST>:8765/api/profiles \
  -H "Authorization: Bearer <OB_AUTH_TOKEN>"
```

## 7. 云主机配置建议

- **1–2 并发**：2 vCPU / 2 GB RAM（headless 模式）
- **5 并发**：2–4 vCPU / 4–8 GB RAM + 建议 `shm_size: "1gb"`（compose 已预设）
- **10+ 并发**：按每个运行中 Chromium 预留 ~400–600 MB RAM
