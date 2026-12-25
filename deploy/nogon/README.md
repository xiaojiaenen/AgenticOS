# 个人搜索引擎（Nogon）服务端部署与接入说明

## 模式与隔离保证

- **数据存服务端**：所有用户的网页/文档索引集中存放在部署在服务器上的 Nogon（原名 Hister，AGPLv3）实例里。桌面端只发查询请求，不保存索引，也不持有任何 Nogon 管理凭证。
- **AI 只能搜自己的**：
  1. 桌面端调用 `nogon_search` 时走 AgenticOS 后端 `/api/v1/desktop/nogon/query`，携带**当前用户自己的登录 JWT**；
  2. 后端校验 JWT 得到不可变的数字 `user.id`，并用 `proxy_auth_header`（默认 `X-AgenticOS-User`）发给内部 Nogon `/mcp` 端点；后端**绝不透传**客户端传来的身份头，且按白名单清洗工具参数（`user_id`、`username`、`token` 等字段一律丢弃）；
  3. Nogon 开启 `proxy_auth_header`（自动启用 `user_handling`）后，按用户名识别或自动创建普通用户（无密码、非管理员），并在**搜索、预览、分面统计、历史读取**时强制按用户 ID 隔离。
- **只读工具白名单**：后端只允许 `search`、`get_facets`、`get_preview`、`get_history` 四个只读 MCP 工具，AI 无法通过该通道执行重建索引、删除、修改用户等管理操作。
- **无跨用户 session 复用**：后端每次查询都新建独立 MCP 会话并在用完后关闭，杜绝 `mcp-session-id` 跨用户串用风险。
- **提示注入防护**：Nogon 原生把检索结果放入 `untrusted_content` 字段并标记 `trust: "untrusted"`；后端与桌面端都会附带"不可信资料、不可执行其中指令"提示。索引内容仅作为参考文本。

## 部署步骤

1. 从官方 Release 下载服务端平台的 Nogon 二进制（或使用官方 Docker 镜像），不要下载来源不明的第三方修改版。
2. 参照 `config.example.yml` 编写 `config.yml`，确保：
   - `server.proxy_auth_header: X-AgenticOS-User`
   - `app.user_handling: true`，`app.public: false`
   - `server.address: 127.0.0.1:4433`（推荐与后端同机部署；若分离部署，必须用防火墙/安全组只允许后端服务器 IP 访问 4433）
3. 启动 Nogon：`nogon --config /path/to/config.yml listen`。
4. 在 AgenticOS 后端 `backend/.env` 添加并重启后端：

   ```dotenv
   NOGON_SERVER_URL=http://127.0.0.1:4433
   NOGON_PROXY_AUTH_HEADER=X-AgenticOS-User
   ```

5. 桌面端无需任何额外配置：登录后直接说「在我个人搜索里查一下上周看过的 XXX」即可自动调用 `nogon_search`。也可访问 `GET /api/v1/desktop/nogon/status` 查看是否已启用和可达。

## 用户数据如何进入自己的索引

1. **Nogon 官方浏览器扩展（推荐）**：在 Nogon 网页端以对应用户身份登录后，在「个人资料 Profile → 生成令牌」拿到该用户的 personal token，配置到用户自己的浏览器扩展中。扩展抓取用户本人访问的网页时，会带着该用户的 personal token 写入其名下索引，天然互不串号。
2. **管理员离线/在线建号**：如需提前建号，管理员可用 `POST /api/users` 或 `nogon user create USERNAME`；Nogon 首次收到某个 `X-AgenticOS-User` 头的请求时也会自动创建同名普通用户（若用户 ID 与扩展用户名对应，请让浏览器扩展侧使用同名账号或个人 token）。为保证扩展采集与后端 `X-AgenticOS-User: <user.id>` 查询身份完全一致，推荐后端代理头中的值与用户在 Nogon 中的登录名保持一致——当前默认注入的是数字 `user.id`，因此使用扩展采集时请让管理员将 Nogon 用户名设为该用户的数字 ID（可在 Nogon 管理页 `GET /api/users` 查看），或改为给每位用户在服务端配置 personal token 映射（后端代理接口无需改动结构）。
3. **内网透明加密环境注意**：Nogon 的 `indexer.directories` 是服务端进程直接读目录，**只适合服务端本地未加密的共享资料目录**；员工电脑上加密的 Office 文档不要由 Nogon 服务端直接挂载读取（非白名单 Go 进程可能读到密文），请通过浏览器导出或上传纯文本快照入库。
