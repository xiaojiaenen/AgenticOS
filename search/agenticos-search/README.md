# AgenticOS Search

基于 [Nogon](https://github.com/asciimoo/nogon) 二开的**独立公开搜索引擎**：保留 Nogon 的全文/语义检索、预览、历史、设置、MCP 与多用户私有隔离，前端二开自 Nogon 自带的 SvelteKit 项目（`webui/app`），替换品牌与配色，新增管理员公开索引管理页与 AgenticOS 单点登录。

## 核心机制

- **公开索引 = `user_id = 0` 的全局基线**：Nogon 的 `userDocumentsQuery` 让匿名访客（`userID=0`）只搜全局文档，登录用户搜「自己的 + 全局」；普通用户无法删除或修改公开语料。
- **管理员公开写入**：`POST /api/add` 携带 `X-Nogon-Public: true` 头，由 `submittedDocumentUserID` 将文档归属到 `user_id=0`；服务端会强制校验登录与 CSRF。
- **公开模式**：`app.public: true` 开放匿名搜索，`app.user_handling: true` 启用多用户隔离，`canConfigure` 仅对管理员为真。
- **前端二开**：`webui/app`（SvelteKit 5 + Tailwind 4 + `@nogon/components`）新增 `/admin`（公开索引管理）与 `/sso`（AgenticOS 单点登录回调）路由，`SiteHeader` 中文化并接入登录按钮；`webui/components/src/colors.css` 改为 AgenticOS 配色（橙 `#E85D2A` + 中性灰 + 圆角）。构建产物输出到 `server/static/app/`，由 Go `embed` 嵌入。

## 构建

```bash
cd search
npm install --workspaces --include=optional     # 首次安装前端依赖
npm run build -w @nogon/app                     # 构建 SvelteKit 前端 → webui/app/build
rm -rf server/static/app && mkdir -p server/static/app
cp -r webui/app/build/* server/static/app/
cp agenticos-search/brand/logo.svg server/static/app/
cp agenticos-search/brand/logo-animated.svg server/static/app/
cp agenticos-search/brand/logo-mark*.svg server/static/app/
go build -o agenticos-search.exe .              # 重新编译（Linux/WSL 用 -o agenticos-search）
```

或直接使用 `webui/build.sh`（等价于安装依赖 + 构建 + 覆盖 `server/static/app`），再补回 `logo*.svg`。

## 启动

```powershell
cd E:\Code\AgenticOS\search
# 首次：创建本地管理员（离线创建，可指定密码）
.\agenticos-search.exe user create admin --offline --admin --password agenticos123 --config agenticos-search\config.yml
# 启动
.\agenticos-search.exe listen --config agenticos-search\config.yml
```

WSL / Linux 下用 `go build -o agenticos-search .` 编出 Linux 二进制后运行同一命令即可；`config.yml` 中 `server.address` 监听 `127.0.0.1:4433` 时 Windows 浏览器可经 WSL2 localhost 转发访问，转发异常时改为 `0.0.0.0:4433`。

- 门户：<http://127.0.0.1:4433>
- 公开索引管理：<http://127.0.0.1:4433/admin>
- 登录：<http://127.0.0.1:4433/auth>

## AgenticOS 单点登录（SSO）

在 `agenticos-search/config.yml` 的 `app` 段配置：

```yaml
agenticos_jwt_secret: "<与 AgenticOS 后端 AUTH_SECRET_KEY 相同的密钥>"
agenticos_login_url: "http://127.0.0.1:3001/login"   # AgenticOS 前端登录页
agenticos_admin_ids: "1"                              # 可选：平台用户 ID 白名单 → 自动授予 Search 管理员
agenticos_admin_emails: "admin@agenticos.local"       # 可选：平台邮箱白名单
```

流程：门户「使用 AgenticOS 账号登录」→ 跳转 AgenticOS 登录页（`?redirect=` 指向 Search 的 `/sso`）→ 登录后回到 `/sso` → 取平台 JWT（URL `?token=` 或同源 `localStorage.auth_token`）→ `POST /api/sso/agenticos` 用共享密钥验签（HS256 / `aud=agenticos` / `typ=platform`）→ 自动建本地用户 `aos_<sub>` 并签发搜索会话。平台 `role` 为 `admin`/`super_admin` 或在白名单内的用户自动成为管理员。

同源部署（Search 挂在 AgenticOS 同域子路径）时可直接读取平台 `localStorage.auth_token`；独立端口部署时需让 AgenticOS 登录页回跳带 `?token=`（见 AgenticOS `frontend/src/pages/Login.tsx` 的白名单回跳逻辑）。

## 后台功能

| 模块 | 能力 | 后端 API |
|---|---|---|
| 概览 | 可见文档数、文件数、规则数、别名数 | `GET /api/stats` |
| 公开语料 | 单条添加/更新（URL、标题、正文、标签、语言）、批量导入、筛选、dry-run 后确认删除 | `POST /api/add` + `X-Nogon-Public: true`、`GET /search?format=json`、`POST /api/delete` |
| 用户与权限 | 查看用户、创建用户/管理员 | `GET/POST /api/users` |

## 品牌资源

| 文件 | 用途 |
|---|---|
| `brand/logo.svg`、`brand/logo.png`、`brand/favicon.ico` | **带圆角矩形底板**的方形图标：favicon、桌面端 / App 图标、PWA 图标 |
| `brand/logo-animated.svg` | 带底板的动画版（桌面端启动页等） |
| `brand/logo-mark.svg` | **透明底 mark（亮色）**：网页顶栏、门户 Hero |
| `brand/logo-mark-dark.svg` | 透明底 mark（暗色） |
| `brand/logo-mark-animated.svg` / `-dark.svg` | 透明底动画 mark（门户首页 Hero） |
| `brand/gen_icons.py` | 纯标准库按同一几何生成 PNG/ICO，可复现 |

## 浏览器扩展（二开品牌化）

`webui/ext` 是 Nogon 官方浏览器扩展（Svelte + Vite，Manifest V3），已改为 **AgenticOS Search** 品牌：manifest 名称/描述/图标（`brand/logo-128.png`）、popup 头部与提示文案、设置页标题与说明、后台 tab 标题；协议头（`X-Nogon-Public`）与存储键（`hister*`）保持兼容不变。

```bash
cd search
npm run build -w @nogon/ext      # 产物在 webui/ext/dist（Chrome 用 manifest.json，Firefox 用 manifest_ff.json）
```

安装：Chrome/Edge 打开 `chrome://extensions` → 开发者模式 → 加载已解压的扩展程序 → 选 `webui/ext/dist`。扩展设置里 Server URL 填搜索服务地址（如 `http://127.0.0.1:4433`）；身份用「Authenticate with Browser Session」（复用网页 SSO 登录态）或 Access Token（Nogon 个人令牌）。

测试：`node --test src/content/content.test.js src/background/background.test.js`（53 通过）；`src/popup/popup.test.js` 需要 Playwright Chromium 二进制，本机未安装时跳过。

## 端到端验证

```bash
python agenticos-search/test_e2e.py            # 门户 + SSO + 公开语料
python agenticos-search/test_desktop_personal.py  # 统一身份 + 桌面端个人索引（scope=own）
```

覆盖：前端路由与品牌资源、`/api/config`、SSO 换会话（自动建号 + 管理员授权）、本地管理员登录、公开语料写入与匿名检索、dry-run 后删除；统一身份（proxy 写入 `aos_<id>` 与网页 SSO 同一账号）、桌面端 `scope=own` 严格只搜自己的、跨用户隔离。

## 同源挂载 /psearch（开发联调）

搜索服务可挂在 AgenticOS 前端同源子路径下（Vite 开发代理 / 生产 nginx）：

1. `agenticos-search/config.yml` 的 `server.base_url` 设为 `http://127.0.0.1:3001/psearch`（Nogon 会按前缀提供页面、`/mcp`、`/api`）；
2. `frontend/vite.config.ts` 增加 `/psearch` 代理到 `http://127.0.0.1:4433`（`ws: true`）；
3. AgenticOS 后端 `.env` 的 `NOGON_SERVER_URL` 也要带前缀：`http://127.0.0.1:4433/psearch`；
4. `frontend/src/pages/Login.tsx` 的整页回跳正则包含 `psearch`（SSO 登录后回 `/psearch/sso`）。

访问 `http://127.0.0.1:3001/psearch/` 即可；SSO 登录走平台登录页，登录后同源回到 `/psearch/sso` 并自动读取 `localStorage.auth_token`。

联调脚本：`python3 agenticos-search/test_fullstack.py`（WSL 内运行，覆盖门户/安装页/扩展包/后端网关/桌面写入与查询/SSO/扩展写入同一索引）。

## 浏览器扩展安装引导

- 门户新增 `/install` 页面（顶栏「安装扩展」与首页页脚入口）：下载 Chrome/Edge 与 Firefox 扩展 zip、安装步骤、Server URL 提示；
- 扩展 content script 会在页面根节点写入 `data-aos-ext="1"`，门户据此提示「已检测到扩展」；
- zip 包由 `webui/ext/dist` 打包到 `webui/app/static/ext/`，随前端构建嵌入 `server/static/app/ext/`，由搜索服务直接提供下载。
