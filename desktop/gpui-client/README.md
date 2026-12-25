# AgenticOS 桌面端（GPUI）

独立的 Rust 原生桌面客户端，界面采用 Codex 桌面风格的浅色单列可折叠侧栏与一体化 composer。它**已连通 AgenticOS 云端控制面**，本地执行由 `../agenticos-core`（ADK-Rust 3.0）驱动：账号登录、按角色在线权限校验、云端 Skill/MCP 目录按需安装、主模型同步、本地工作区文件操作与内联审批全部生效。

## 技术版本

- 官方 [Zed GPUI](https://github.com/zed-industries/gpui) **0.3.0**，由 *crates.io* 查得的当前非 yank 发布版本；组件层为 [GPUI Kit](https://github.com/longbridge/gpui-kit) 1.1.0 的 GPUI 0.3 适配层。
- 本地执行核心 `agenticos-core` 使用 ADK-Rust 3.0（`adk-core/adk-agent/adk-model/adk-runner/adk-session/adk-tool` 均 `=3.0.0`），LLM 走 OpenAI 兼容协议对接后端 `/api/v1/desktop/chat/completions`。
- 目标是 Windows 10/11 x64。Win7 不作为支持目标。

## 运行

需要 Stable Rust（Edition 2024）与可编译 GPUI 0.3 D3D11 渲染器的 Windows 工具链。若本机没有 Windows SDK `fxc.exe`，需预先准备 D3D11 预编译 `.cso` 并设置 `GPUI_SHADERS_DIR`。

```powershell
cd E:\Code\AgenticOS\desktop\gpui-client
cargo run
```

### 应用图标

与网页端共用 `frontend/public/favicon.svg` 的官方吉祥物（副本见 `assets/app_icon.svg`）：`assets/app_icon.ico` 含 16/24/32/48/64/128/256 七种尺寸，`build.rs` 将其作为 Windows 资源 ID 1 嵌入 exe，同时驱动资源管理器、任务栏与窗口标题栏图标；登录页与侧栏的品牌标记则内嵌 `assets/brand_mark.png`。

默认连接地址（可在登录页修改，或用环境变量覆盖）：

| 环境变量 | 默认值 | 用途 |
| --- | --- | --- |
| `AGENTICOS_SERVER_URL` | `http://127.0.0.1:8001` | 后端控制面 API |
| `AGENTICOS_WEB_URL` | `http://127.0.0.1:3001` | 网页登录前端 |

### 本机 Windows GNU 构建链

中文用户名路径会让 MinGW 的 `gcc`/`dlltool` 解析 sysroot/TEMP 失败，且系统缺 `windres` 与 `fxc`。可复现的构建命令：

```bash
export GPUI_SHADERS_DIR="C:/Users/小贾嗯嗯/AppData/Local/agenticos-gpui-toolchain/d3d11"
export TMP="C:/Users/Public/agenticos-tmp"
export TEMP="C:/Users/Public/agenticos-tmp"
export TMPDIR="C:/Users/Public/agenticos-tmp"
export PATH="/c/Users/Public/agenticos-mingw64/bin:$PATH"
cargo test --offline && cargo build --offline
```

`C:/Users/Public/agenticos-mingw64` 为复制到无中文路径的完整 MinGW（不要用 junction，gcc 会解析回中文路径）。

## 已接入的能力

- **强制登录门禁**：未登录只渲染全窗口登录页，无侧栏与主界面；启动即需登录。
- **网页登录（RFC 8252 loopback）**：先绑定 `127.0.0.1:0` 再打开浏览器，跳转 `/desktop/authorize`，携带一次性授权码与 `state` 回到 `127.0.0.1:<port>/callback` 换取标准平台会话 JWT；JWT 不进 URL/浏览器历史。保留可折叠的账号密码登录兜底。
- **在线权限与审批**：每次工具调用携带 JWT 调用 `/api/v1/desktop/authorize` 做在线鉴权，fail-closed；需审批时内联展示批准/改参/拒绝/代答四动作。
- **插件与技能**：按角色从 `/api/v1/desktop/catalog` 展示云端 Skill/MCP 目录，按需安装/卸载并写审计；已安装 MCP 同步到本地 stdio 会话，**已安装 Skill 的 `SKILL.md` 会注入本地 Agent 指令**（卸载即移除，重启 runner 生效）。
- **本地工具**：`read_file` / `list_dir` / `glob_files` / `grep_files` / `write_file` / `edit_file` / `run_command`，全部限制在工作区内，且每个调用都过在线鉴权与人工审批策略。
- **主模型同步**：从 `/api/v1/desktop/model` 同步服务端当前生效主模型，客户端不硬编码模型名，点击模型 chip 提示由服务端统一配置。
- **会话上下文恢复**：本地 SQLite 保存完整会话；重启或切换回旧会话时，最近 24 轮（上限 24k 字）会幂等回放给 ADK 会话，模型能记住之前的对话。
- **成果预览与导出**：结构化渲染 Markdown/标题/列表/代码块/表格与 PPT 分页；可导出到工作区 `artifacts/` 并用系统默认程序打开（PPTX/DOCX/XLSX 二进制文件仍需服务端生成）。
- **系统托盘与版本自检**：通知区域常驻与 exe 一致的吉祥物图标（点击恢复主窗口，右键可打开/退出）；登录后请求 `/api/v1/desktop/update` 做版本提示，不自动安装未签名程序。
- **本地持久化**：会话、工作区与偏好落在 `%LOCALAPPDATA%/AgenticOS/desktop.db`（非 Windows 回退 `~/.agenticos/desktop.db`）的 SQLite，按云端 user id 隔离；云端控制面使用独立 MySQL/SQLite，两库不共用。登录时 hydrate 历史并中断未结束的 run。

## 打包分发

```powershell
powershell -ExecutionPolicy Bypass -File .\packaging\build_package.ps1
```

生成 `dist/AgenticOS-Desktop-win64.zip`，解压后运行 `Install.ps1` 完成按用户安装（开始菜单/桌面快捷方式 + 卸载入口）。详见 `packaging/README.md`。

`cargo test` 包含登录回调、SQLite 隔离与恢复、任务状态等单元测试；`../agenticos-core/tests/control_smoke.rs` 对真实后端做端到端联调。

## 模块

- `src/main.rs`：生命周期、登录状态、异步网页登录与动作边界。
- `src/state.rs`：Thread / Turn / Item / 审批与成果领域模型，含单元测试。
- `src/store.rs`：本地 SQLite 持久化与按账号隔离。
- `src/web_login.rs`：RFC 8252 loopback 回调监听与 CSRF `state` 校验。
- `src/ui.rs`：Codex 风格工作台、单列可折叠侧栏与任务视图。
- `src/overlays.rs`：登录门禁、插件页、审批卡、成果预览/导出/打开、更新提示、设置/帮助弹窗。
- `src/tray.rs`：Win32 `Shell_NotifyIconW` 系统托盘与右键菜单。
- `packaging/`：Windows 打包、安装与卸载脚本。
