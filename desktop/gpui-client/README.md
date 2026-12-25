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
- **插件与技能**：按角色从 `/api/v1/desktop/catalog` 展示云端 Skill/MCP 目录，按需安装/卸载并写审计；已安装 MCP 同步到本地 stdio 会话。技能遵循官方 Agent Skills 渐进式披露：系统提示只预加载**已安装技能的名称与描述**（约 100 tokens/个，支持 frontmatter `disable-model-invocation: true` 关闭自动调用），模型按描述自主匹配任务后调用 `load_skill` 按需读取 `SKILL.md`；`/slug` 是手动显式调用入口，菜单只列已装技能。
- **本地沙箱（纯本机 · 不调用云端沙箱）**：`agenticos-core::sandbox` 是桌面端唯一执行边界，后端 `SANDBOX_BACKEND` 只服务网页端。标准模式做工作区路径规范化与符号链接/junction 越界校验、危险 Windows 命令拦截（删除/格式化/关机/注册表/编码 PowerShell 等）、敏感环境变量清理、30 秒命令超时与 20k 字符输出截断、2 MiB 写入上限与 `.agenticos/` 保留目录保护；严格模式再叠加可执行文件白名单。设置中可切换，所有决策发 `SandboxDecision` 事件并可审计。**这是确定性路径/命令护栏，不是 OS 内核级隔离**。
- **本地工具**：`read_file` / `list_dir` / `glob_files` / `grep_files` / `write_file` / `edit_file` / `run_command`，全部经本地沙箱 + 在线鉴权 + 人工审批策略；工具输出按 UTF-8 字符边界截断，避免大文件/长命令撑爆上下文；Windows 下 `cmd /D /S /C` + `raw_arg` 原样传参，保留命令内双引号。
- **工具失败自恢复（官方 `on_tool_error`）**：ADK 默认不向模型发送工具错误正文；现在通过 `recovery.rs` 返回脱敏后的结构化 JSON（`error_kind` / `retryable` / `hint`），并做相同参数二次失败熔断（强制 `retryable=false` 并提示换方法）；只读工具配置 `RetryBudget` 最多原地重试 1 次，写/执行类非幂等工具不自动重跑。
- **规划与长任务交接**：`update_plan` / `get_plan` 维护当前会话工作步骤并实时渲染计划卡；`update_progress` 与 Stop 钩子把计划和进度写入 `.agenticos/handoff/`（`task-ledger.json`、`PROGRESS.md`），新会话恢复时注入交接摘要，避免跨上下文窗口重复或提前宣布完成。
- **本地生命周期 Hooks**：`<workspace>/.agenticos/hooks.json` 配置 `pre_tool_use` / `post_tool_use` / `stop` 钩子，命令同样在桌面本地沙箱内执行；前置钩子非零退出即拒绝工具调用（fail-closed），事后钩子仅观测并上报 `HookEvent`。
- **上下文压缩**：超长会话在提交前与运行中每轮模型文本结束后，通过 ADK 3.0 `rewrite_history` 确定性压缩——保留最近 16 条事件，旧工具结果替换为墓碑并保留 FunctionCall/FunctionResponse 配对，早期对话折叠成摘要，发 `ContextCompacted` 事件提示节省量。
- **本地运行轨迹与回放对比**：每次运行把全部事件以 JSONL 追加到工作区 `.agenticos/transcripts/<session>/<run>.jsonl`（单文件上限 8 MiB，含时间戳、序号、事件），不上传云端；头部「轨迹」按钮打开弹窗查看单次回放（工具链、参数与结果摘要、最终回复）或与上一次运行的 LCS 工具步骤 diff / 回复对比；设置页展示统计。
- **断点续跑（checkpoint）**：用户手动停止、超时、步数超限或模型失败中断时自动写入 `.agenticos/handoff/checkpoints/<session>.json`（含原目标、剩余计划步骤与续跑计数，跨进程保留）；正常完成自动清除。输入框上方显示「↻ 继续执行」横幅，或用 `/resume` 触发 `resume_checkpoint`；单次任务最多续跑 5 次防死循环。手动停止与流提前结束都会补发 `TurnCompleted` 闭环。
- **本地子代理与验证闭环**：`delegate_task` 派生独立上下文、受限工具集与 8 步/60 秒预算的本地子代理，继承在线鉴权与本地沙箱；`run_checks` 按项目清单自动检测并运行 `cargo test` / `npm run lint` / `npm test` / `pytest` / `make test`，失败输出带回修复提示供模型迭代。
- **运行护栏**：对齐后端 harness 的 `AGENT_MAX_STEPS`（默认 30 步）与 `WORKFLOW_RUN_TIMEOUT_SECONDS`（默认 300 秒）；超限时发错误事件并以 `interrupted` 结束 Turn。用户点停止或登出时通过 watch 取消信号立即中止本地运行，不再空等模型响应；停止/出错会清除排队消息，避免状态机滞留。
- **主模型同步与备选模型容错**：从 `/api/v1/desktop/model` 同步服务端当前生效主模型；备选模型在设置弹窗「模型容错 · 备选模型链」中配置（逗号分隔，持久化到 SQLite，也可通过环境变量 `AGENTICOS_FALLBACK_MODELS` 预设）。收窄单模型内部重试为 1 次；当主模型启动失败或**尚未向用户输出正文/工具调用**时请求失败，自动切换下一个备选模型（复用同一 session 历史与在线鉴权），并发 `ModelSwitched` 提示；已有可见输出后失败不切模型，避免重复输出或重复执行工具。
- **本地验证闭环（UI 入口）**：头部「验证」按钮打开本地验证弹窗，显示检测到的检查项、支持一键手动运行（沙箱内执行），以及「自动检查修复」开关（持久化到 SQLite）。开启后：Agent 调用过 `write_file` / `edit_file` 且本轮正常完成、无排队消息时自动运行检查；若失败且仍在同一会话空闲状态，自动把失败详情发回模型修复，**每个用户请求最多自动修复 2 次**。

### Agent 级评测（`agenticos-eval`）

本地评测 harness 位于 `agenticos-core::eval` + CLI `agenticos-eval`：每条任务生成独立临时沙箱工作区与 fixtures，真实驱动 Agent 跑完后录制 JSONL transcript，由确定性 grader 校验轨迹（工具调用、禁区参数、回复关键字）与工作区终态（shell 断言），输出 `pass_rate` 并支持与基线报告做 per-task 回归对比（`--fail-on-regression` 时回归退出码为 2）。

```bash
cargo build --release --bin agenticos-eval
./target/release/agenticos-eval \
  --tasks desktop/agenticos-core/evals/smoke-tasks.json \
  --control-url http://127.0.0.1:8001 \
  --model <服务端模型名> \
  --token <登录 JWT，用于在线工具鉴权> \
  --trials 1 \
  --baseline <可选基线报告.json> \
  --fail-on-regression
```

报告与单任务轨迹保存在 `<工作区>/.agenticos/evals/`（`latest.json` 为最新报告，可直接作下次 `--baseline`）。
- **会话上下文恢复**：本地 SQLite 保存完整会话；重启或切换回旧会话时，最近 24 轮（上限 24k 字）会幂等回放给 ADK 会话，模型能记住之前的对话。
- **成果预览与导出**：结构化渲染 Markdown/标题/列表/代码块/表格与 PPT 分页；可导出到工作区 `artifacts/` 并用系统默认程序打开（PPTX/DOCX/XLSX 二进制文件仍需服务端生成）。
- **工作台（本机 HTML）**：侧栏「工作台」列出工作区 `workbenches/`、`outputs/` 中生成的 HTML；「本机打开」启动只绑定 `127.0.0.1:0` 的静态服务（随机访问令牌 + Host 校验 + 路径穿越防护），用 Chromium `--app=<url>` 独立窗口打开，**局域网内其他设备无法访问**；「发布共享」调用 `POST /api/v1/website/workbench/import`，接入网页端同一套管理员审批、作品库与私密签名链接流程，默认 `private`。
- **系统托盘与后台体验（C2）**：左键点击托盘直接恢复主窗口；右键弹出动态菜单（打开、新建会话、实时运行状态/点击停止或直达待审批、切换本地沙箱标准/严格、切换最小化到托盘、真正退出）。支持**原生 Windows 系统通知**（窗口不在前台时：本轮任务完成、等待审批、浏览器请求人工接管均弹通知中心消息，点击通知直接唤回窗口）。**关窗最小化到托盘**（默认开启，隐藏窗口但后台任务继续运行；设置与托盘菜单可关，退出走托盘「退出」或右键）。**全局热键 `Ctrl+Shift+Space`**（`global-hotkey` 实现）随时唤起窗口，可在设置中关闭；热键冲突时自动停用并明确提示。
- **外部浏览器与人工接管（C3，不引入 WebView2）**：通过 CDP（`tokio-tungstenite` WebSocket）驱动系统 Edge/Chromium 外部窗口。启动参数固定 `--remote-debugging-address=127.0.0.1` + 随机空闲端口 + 独立临时 `--user-data-dir`（关闭时清理进程与临时目录），绝不接管日常主 profile，局域网不可连。工具：`browser_navigate`（仅 http/https，禁 `file:`/`javascript:`/`data:`）、`browser_snapshot`（给可见可交互元素标 `data-agenticos-ref` 编号并提取正文摘要，**password 输入框绝不返回值**）、`browser_click`（按 ref 点击）、`browser_type`（原生 value setter + input 事件兼容受控框架，可选回车提交）、`browser_scroll`、`browser_screenshot`（PNG 存工作区 `outputs/`）、`browser_request_help`。**人工接管**：遇到登录/验证码/支付等，模型调用 `browser_request_help` 后主动结束本轮交还控制权，用户看到琥珀色接管卡并可直接在浏览器窗口操作；点击「已完成，交还 Agent」后自动开启新一轮让模型继续刚才的任务。User 接管模式下所有自动操作工具被直接拦截（返回 `user_controlled`）。网页内容一律附带不可信数据提示防提示注入；权限上导航/点击/输入/滚动映射服务端 `desktop:local_write`，快照/截图映射 `desktop:local_read`。
- **个人搜索引擎（C4，数据存服务端、每人只搜自己的）**：集成官方 Nogon（原 Hister，AGPLv3，独立服务端运行不 fork 不链接）。服务端开启 `app.user_handling: true` 与 `server.proxy_auth_header: X-AgenticOS-User`（见 `deploy/nogon/`）。AI 调用 `nogon_search` / `nogon_get_preview` 时，桌面端带当前用户 JWT 调后端 `/api/v1/desktop/nogon/query`；后端校验 JWT 后用固定不可变 `user.id` 注入身份头（**绝不透传客户端身份头，且白名单清洗 `user_id`/`token` 等参数**），每次查询独立新建并关闭 MCP session 转发 Nogon `/mcp`，只放行 `search`/`get_facets`/`get_preview`/`get_history` 四个只读工具。未配置 `NOGON_SERVER_URL` 时模型收到 `service_not_configured`（`retryable=false`），提示用户联系管理员而非反复重试。
- **工作流沉淀为官方 Agent Skill（C5）**：按 agentskills.io 规范（`name` 1-64 小写字母/数字/连字符且与父目录同名，`description` ≤1024 字符）沉淀。头部「沉淀」按钮或模型工具 `save_skill` 均可保存到 `<workspace>/.agents/skills/<name>/SKILL.md` 或用户全局 `~/.agents/skills/<name>/SKILL.md`（工具参数中的密码/token 自动脱敏，绝不覆盖同名云端技能）。保存后立即合并进已装技能集，继承官方三级渐进式披露（Level-1 name+description 自动触发 + `load_skill` 按需加载 + `/slug` 手动调用）。「沉淀」弹窗保存后自动把 `/slug ` 预填进输入框，回车即可试用。
- **版本自检**：登录后请求 `/api/v1/desktop/update` 做版本提示，不自动安装未签名程序。
- **本地持久化**：会话、工作区与偏好落在 `%LOCALAPPDATA%/AgenticOS/desktop.db`（非 Windows 回退 `~/.agenticos/desktop.db`）的 SQLite，按云端 user id 隔离；云端控制面使用独立 MySQL/SQLite，两库不共用。登录时 hydrate 历史并中断未结束的 run。

## 交互与工作台设计

- **渐进式披露**：思考合并为正文上方一条可折叠摘要（默认收起，流式期间显示字数增长），连续工具调用折叠成一行摘要、失败强制展开；设置中可切「精简 / 标准 / 详细」三档显示密度。正文始终是单一连续 Markdown 块，思考不会穿插打断列表或表格。
- **会话管理**：侧栏搜索覆盖标题、正文与产物名；支持置顶、归档/恢复、进行中/待审批筛选、就地重命名；审批内联在消息流中，可批准、改参、代答、拒绝并附理由。
- **输入区四件套**：工作区（原生文件夹选择，支持「不选择工作区（纯对话）」）、运行方式、模型（只读同步服务端）、权限档位常驻输入区底边；`@` 引用工作区文件、`/` 手动调用已装技能、`!` 快捷指令、`/btw` 本地旁聊（不写入主历史），任务运行中可排队下一条指令。
- **右侧会话面板**：审阅 / 上下文 / 产物三个 Tab，宽度可切换；上下文页显示本地估算 token 与压缩提示，产物页按当前会话分桶列出成果与本机工作台 HTML。
- **会话分叉**：每条回复下方可「从此分叉」，复制该回复之前的历史到新会话，原会话不变。
- **工作台模板**：CSV 分析台、任务看板、空白画布均内置可执行按钮（示例数据/导出 CSV/插入受约束组件），HTML 仅在 `127.0.0.1` 打开，Excel 等文件由浏览器进程直接读写以适配透明加密环境。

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
- `src/workbench.rs`：仅 `127.0.0.1` 的本地 HTML 工作台服务、模板与独立窗口打开。
- `src/folder_picker.rs`：Windows 原生文件夹/文件选择对话框（`SHBrowseForFolderW`、`GetOpenFileNameW`）。
- `packaging/`：Windows 打包、安装与卸载脚本。
