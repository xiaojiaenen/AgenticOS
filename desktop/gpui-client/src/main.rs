//! Codex-style native desktop workspace for AgenticOS.
//!
//! The server is the control plane (account, RBAC, Skill/MCP catalog, audit,
//! cloud tools). This client runs the ADK-Rust 3.0 agent loop locally via
//! `agenticos-core`, with an online policy gate on every tool call.

mod folder_picker;
mod overlays;
mod state;
mod store;
mod tray;
mod ui;
mod web_login;
mod workbench;

use agenticos_core::{
    ApprovalDecision as CoreApprovalDecision, CatalogResponse, CoreEvent, HistoryTurn, LocalSandbox,
    RuntimeConfig, SandboxMode, TranscriptDiff, TranscriptReplay, TranscriptSummary, VerifyReport,
    SkillScope, detect_checks, diff_transcripts, draft_from_history, list_transcripts,
    parse_fallback_models, replay_transcript, run_checks, runtime::AgenticosRuntime,
    validate_skill_description, validate_skill_name,
};
use gpui_kit::component::input::TextareaState;
use gpui_kit::{AppContext as _, Context, Entity, *};
use state::{AppState, ApprovalDecision, ApprovalPolicy, ItemKind, Verbosity};
use store::LocalStore;
use std::sync::{Arc, OnceLock};
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::Duration;
use tokio::sync::mpsc;

actions!(
    agenticos,
    [
        Quit, NewTask, StopTask, CloseDialog, ToggleSidebar, OpenSettings,
        OpenHelp, SubmitDraft, SubmitFollowup, TogglePolicy, ToggleModel,
        ToggleWorkspace, ToggleReview, ToggleLibrary,
    ]
);

static TOKIO: OnceLock<tokio::runtime::Runtime> = OnceLock::new();

fn tokio_rt() -> &'static tokio::runtime::Runtime {
    TOKIO.get_or_init(|| {
        tokio::runtime::Builder::new_multi_thread()
            .enable_all()
            .build()
            .expect("tokio runtime")
    })
}

pub const INK: u32 = 0x18181b;
pub const TEXT2: u32 = 0x52525b;
pub const MUTED: u32 = 0x8a8984;
pub const BORDER: u32 = 0xe8e7e2;
pub const BORDER_STRONG: u32 = 0xd6d3cc;
pub const SIDE: u32 = 0xf7f7f5;
pub const SOFT_BG: u32 = 0xfafaf9;
pub const HOVER: u32 = 0xeeeeeb;
pub const SELECTED: u32 = 0xe9e8e3;
pub const ACTION: u32 = 0x18181b;
pub const PANEL: u32 = 0xfafaf9;
pub const WARNING: u32 = 0xb45309;
pub const DANGER: u32 = 0xdc2626;
pub const SUCCESS: u32 = 0x16a34a;
pub const ACCENT: u32 = 0x2563eb;

#[derive(Clone, Debug)]
pub(crate) struct PrefixSuggestion {
    pub label: String,
    pub insert: String,
    pub hint: String,
}

#[derive(Clone, Debug)]
pub(crate) struct PrefixMenu {
    pub prefix: char,
    pub query: String,
    pub items: Vec<PrefixSuggestion>,
}

pub struct Workbench {
    pub(crate) state: AppState,
    draft: Entity<TextareaState>,
    followup: Entity<TextareaState>,
    search: Entity<TextareaState>,
    login_url: Entity<TextareaState>,
    login_web_url: Entity<TextareaState>,
    login_email: Entity<TextareaState>,
    login_password: Entity<TextareaState>,
    web_login_pending: bool,
    web_login_url: Option<String>,
    web_login_cancel: Option<Arc<AtomicBool>>,
    login_password_mode: bool,
    approval_args: Entity<TextareaState>,
    approval_response: Entity<TextareaState>,
    pub(crate) fallback_input: Entity<TextareaState>,
    rename_input: Entity<TextareaState>,
    pub(crate) prefix_menu: Option<PrefixMenu>,
    pub(crate) focus: FocusHandle,
    _subscriptions: Vec<Subscription>,
    pub(crate) sidebar: bool,
    pub(crate) plugins_page: bool,
    pub(crate) workbench_page: bool,
    pub(crate) workbench_items: Vec<workbench::WorkbenchEntry>,
    pub(crate) workbench_notice: Option<String>,
    local_workbench: Option<workbench::LocalWorkbench>,
    pub(crate) catalog: Option<CatalogResponse>,
    pub(crate) sandbox_mode: SandboxMode,
    pub(crate) fallback_models: Vec<String>,
    pub(crate) auto_verify: bool,
    pub(crate) verifying: bool,
    pub(crate) verify_report: Option<std::sync::Arc<VerifyReport>>,
    pub(crate) check_preview: Vec<String>,
    turn_wrote_files: bool,
    auto_fix_attempts: u32,
    pub(crate) transcript_runs: Vec<TranscriptSummary>,
    pub(crate) transcript_selected: usize,
    pub(crate) transcript_compare: bool,
    pub(crate) transcript_replay: Option<TranscriptReplay>,
    pub(crate) transcript_diff: Option<TranscriptDiff>,
    pub(crate) browser_help: Option<(String, String)>,
    browser_help_thread: Option<(usize, String)>,
    pub(crate) skill_name_input: Entity<TextareaState>,
    pub(crate) skill_desc_input: Entity<TextareaState>,
    pub(crate) skill_body_input: Entity<TextareaState>,
    pub(crate) skill_scope_user: bool,
    pub(crate) saving_skill: bool,
    pending_skill_prefill: Option<String>,
    pub(crate) dialog: Option<Dialog>,
    runtime: Option<Arc<tokio::sync::Mutex<AgenticosRuntime>>>,
    /// Cancellation signal for the currently running local agent loop.
    run_cancel: Option<tokio::sync::watch::Sender<bool>>,
    approval_tx: mpsc::UnboundedSender<CoreEvent>,
    user_id: Option<String>,
    pub(crate) user_name: String,
    pub(crate) user_email: String,
    workspace: std::path::PathBuf,
    store: Option<LocalStore>,
    tray: tray::TrayHandle,
    pub(crate) minimize_to_tray: bool,
    pub(crate) hotkey_enabled: bool,
    _hotkey: Option<global_hotkey::GlobalHotKeyManager>,
    tasks: Vec<Task<()>>,
}

#[derive(Clone)]
pub enum Dialog {
    Preview { file: usize, revision: u32 },
    Update { version: String, url: Option<String>, notes: String },
    Settings,
    Help,
    WorkspacePicker,
    NewWorkbench,
    EditApproval { remote_id: String, args: serde_json::Value },
    RespondApproval { remote_id: String },
    RejectApproval,
    RenameThread { index: usize },
    TranscriptViewer,
    LocalChecks,
    SkillForge,
}

/// Bounded verification auto-fix: only automatic runs with failures and at most
/// two repair turns per user request are allowed to re-engage the model.
pub(crate) fn should_auto_fix(automatic: bool, auto_verify: bool, has_failures: bool, attempts: u32) -> bool {
    automatic && auto_verify && has_failures && attempts < 2
}

/// `/` suggestions list only installed Skills (the install catalog lives in
/// 「插件与技能」, not in the composer). Auto-invocation is handled by the
/// agent via Level-1 metadata + `load_skill`; `/slug` is explicit manual use.
pub(crate) fn skill_suggestions(catalog: &CatalogResponse, query: &str) -> Vec<PrefixSuggestion> {
    catalog
        .skills
        .iter()
        .filter(|s| catalog.installed_skills.contains(&s.id) && s.instruction.is_some())
        .filter(|s| s.slug.to_lowercase().contains(query) || s.name.to_lowercase().contains(query))
        .map(|s| PrefixSuggestion {
            label: s.name.clone(),
            insert: format!("/{}", s.slug),
            hint: "已装技能".into(),
        })
        .collect()
}

impl Workbench {
    fn new(window: &mut Window, cx: &mut Context<Self>) -> Self {
        let draft = cx.new(|cx| {
            TextareaState::new(window, cx).placeholder("描述要让本机 Agent 完成的工作")
        });
        let followup = cx.new(|cx| {
            TextareaState::new(window, cx)
                .placeholder("继续补充要求，或输入 / 调用技能")
                .auto_grow(1, 4)
        });
        let search = cx.new(|cx| TextareaState::new(window, cx).placeholder("搜索"));
        let login_url = cx.new(|cx| {
            TextareaState::new(window, cx).placeholder("http://127.0.0.1:8001")
        });
        let default_api = std::env::var("AGENTICOS_SERVER_URL").unwrap_or_else(|_| "http://127.0.0.1:8001".into());
        login_url.update(cx, |s, cx| s.set_value(default_api, window, cx));
        let login_web_url = cx.new(|cx| {
            TextareaState::new(window, cx).placeholder("http://127.0.0.1:3001")
        });
        let default_web = std::env::var("AGENTICOS_WEB_URL").unwrap_or_else(|_| "http://127.0.0.1:3001".into());
        login_web_url.update(cx, |s, cx| s.set_value(default_web, window, cx));
        let login_email = cx.new(|cx| TextareaState::new(window, cx).placeholder("邮箱"));
        let login_password = cx.new(|cx| TextareaState::new(window, cx).placeholder("密码"));
        let approval_args = cx.new(|cx| TextareaState::new(window, cx).placeholder("工具参数 JSON"));
        let approval_response = cx.new(|cx| TextareaState::new(window, cx).placeholder("输入你的答复，工具将不会执行"));
        let fallback_input = cx.new(|cx| TextareaState::new(window, cx).placeholder("备选模型名，逗号分隔，如 deepseek-chat, qwen-plus"));
        let skill_name_input = cx.new(|cx| TextareaState::new(window, cx).placeholder("例如 weekly-report-export（小写字母/数字/连字符）"));
        let skill_desc_input = cx.new(|cx| TextareaState::new(window, cx).placeholder("描述做什么 + 什么时候触发（AI 靠这段描述自动匹配）"));
        let skill_body_input = cx.new(|cx| TextareaState::new(window, cx).placeholder("标准操作步骤 Markdown，可用 {{参数名}} 标记可变输入"));
        let rename_input = cx.new(|cx| TextareaState::new(window, cx).placeholder("会话名称"));

        let input_subscription = cx.subscribe(
            &search,
            |this: &mut Self, input: Entity<TextareaState>, event: &gpui_kit::component::input::InputEvent, cx| {
                if let gpui_kit::component::input::InputEvent::Change = event {
                    this.state.query = input.read(cx).value().to_string();
                    cx.notify();
                }
            },
        );
        let mut subscriptions = vec![input_subscription];
        for (entity, home) in [(&draft, true), (&followup, false)] {
            let entity = entity.clone();
            subscriptions.push(cx.subscribe(
                &entity,
                move |this: &mut Self, input: Entity<TextareaState>, event: &gpui_kit::component::input::InputEvent, cx| {
                    if let gpui_kit::component::input::InputEvent::Change = event {
                        this.update_prefix_menu(&input.read(cx).value(), home, cx);
                        cx.notify();
                    }
                },
            ));
        }
        let (approval_tx, mut approval_rx) = mpsc::unbounded_channel();
        let approval_pump = cx.spawn(async move |this, cx| {
            while let Some(event) = approval_rx.recv().await {
                let ok = this
                    .update(cx, |this, cx| {
                        this.apply_core_event_active(event, cx);
                        this.settle(cx);
                    })
                    .is_ok();
                if !ok {
                    break;
                }
            }
        });
        let tray_pump = cx.spawn(async move |this, cx| {
            loop {
                // Use GPUI's own background executor timer: `cx.spawn` runs on GPUI's
                // executor (not a Tokio context), so constructing `tokio::time::sleep`
                // here would panic with "there is no reactor running".
                cx.background_executor().timer(std::time::Duration::from_millis(180)).await;
                let alive = this.update(cx, |this, cx| {
                    this.drain_tray_commands(cx);
                    this.poll_hotkey_events();
                }).is_ok();
                if !alive {
                    break;
                }
            }
        });
        let store = match LocalStore::open_default() {
            Ok(store) => {
                tracing::info!(path = %store.path().display(), "local sqlite store ready");
                Some(store)
            }
            Err(err) => {
                tracing::warn!(%err, "local sqlite store unavailable; history stays in memory");
                None
            }
        };
        let mut this = Self {
            state: AppState::default(),
            draft,
            followup,
            search,
            login_url,
            login_web_url,
            login_email,
            login_password,
            web_login_pending: false,
            web_login_url: None,
            web_login_cancel: None,
            login_password_mode: false,
            approval_args,
            approval_response,
            fallback_input,
            rename_input,
            prefix_menu: None,
            focus: cx.focus_handle(),
            _subscriptions: subscriptions,
            sidebar: true,
            plugins_page: false,
            workbench_page: false,
            workbench_items: Vec::new(),
            workbench_notice: None,
            local_workbench: None,
            catalog: None,
            dialog: None,
            sandbox_mode: SandboxMode::Standard,
            fallback_models: parse_fallback_models(&std::env::var("AGENTICOS_FALLBACK_MODELS").unwrap_or_default()),
            auto_verify: false,
            verifying: false,
            verify_report: None,
            check_preview: Vec::new(),
            turn_wrote_files: false,
            auto_fix_attempts: 0,
            transcript_runs: Vec::new(),
            transcript_selected: 0,
            transcript_compare: false,
            transcript_replay: None,
            transcript_diff: None,
            browser_help: None,
            browser_help_thread: None,
            skill_name_input,
            skill_desc_input,
            skill_body_input,
            skill_scope_user: false,
            saving_skill: false,
            pending_skill_prefill: None,
            runtime: None,
            run_cancel: None,
            approval_tx,
            user_id: None,
            user_name: String::new(),
            user_email: String::new(),
            workspace: std::env::current_dir().unwrap_or_else(|_| std::path::PathBuf::from(".")),
            store,
            tray: tray::spawn_tray(),
            minimize_to_tray: true,
            hotkey_enabled: true,
            _hotkey: None,
            tasks: vec![approval_pump, tray_pump],
        };
        this.apply_tray_and_hotkey_settings();
        this
    }

    pub(crate) fn authenticated(&self) -> bool {
        self.runtime.is_some()
    }

    /// Mirror the signed-in account's threads and workspaces into local SQLite.
    /// This file is device-local; the server database is never touched.
    pub(crate) fn persist_store(&mut self) {
        let Some(uid) = self.user_id.clone() else { return };
        let Some(store) = self.store.as_mut() else { return };
        if let Err(err) = store.save_threads(&uid, &self.state.threads) {
            tracing::warn!(%err, "saving threads to local sqlite failed");
        }
        if let Err(err) = store.save_workspaces(&uid, &self.state.workspaces) {
            tracing::warn!(%err, "saving workspaces to local sqlite failed");
        }
    }

    pub(crate) fn persist_prefs(&mut self) {
        let Some(uid) = self.user_id.clone() else { return };
        let Some(store) = self.store.as_mut() else { return };
        let _ = store.save_setting(&uid, "policy", self.state.composer.policy.code());
        let selected = self
            .state
            .composer
            .workspace
            .map(|i| i.to_string())
            .unwrap_or_default();
        let _ = store.save_setting(&uid, "workspace", &selected);
        let _ = store.save_setting(&uid, "verbosity", self.state.verbosity.code());
        let _ = store.save_setting(&uid, "sandbox_mode", self.sandbox_mode.as_str());
        let _ = store.save_setting(&uid, "fallback_models", &self.fallback_models.join(", "));
        let _ = store.save_setting(&uid, "auto_verify", if self.auto_verify { "1" } else { "0" });
        let _ = store.save_setting(&uid, "minimize_to_tray", if self.minimize_to_tray { "1" } else { "0" });
        let _ = store.save_setting(&uid, "hotkey_enabled", if self.hotkey_enabled { "1" } else { "0" });
    }

    pub(crate) fn take_focus(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let handle = self.focus.clone();
        window.focus(&handle, cx);
    }

    pub(crate) fn settle(&mut self, cx: &mut Context<Self>) {
        let mut running = false;
        let mut pending = 0usize;
        for t in &self.state.threads {
            running |= t.running();
            if t.approval().is_some_and(|a| a.pending()) {
                pending += 1;
            }
        }
        self.tray.set_status(running, pending, self.sandbox_mode == SandboxMode::Strict);
        cx.notify();
    }

    fn apply_tray_and_hotkey_settings(&mut self) {
        self.tray.set_minimize_to_tray(self.minimize_to_tray);
        let flags = tray::shared_flags();
        flags.minimize_to_tray.store(self.minimize_to_tray, std::sync::atomic::Ordering::SeqCst);
        if self.hotkey_enabled {
            if self._hotkey.is_none() {
                use global_hotkey::GlobalHotKeyManager;
                use global_hotkey::hotkey::{Code, HotKey, Modifiers};
                match GlobalHotKeyManager::new() {
                    Ok(manager) => {
                        let hotkey = HotKey::new(Some(Modifiers::CONTROL | Modifiers::SHIFT), Code::Space);
                        match manager.register(hotkey) {
                            Ok(()) => self._hotkey = Some(manager),
                            Err(err) => {
                                self.hotkey_enabled = false;
                                self.schedule_notice_no_cx(&format!("全局热键 Ctrl+Shift+Space 被占用（{err}），已自动关闭"));
                            }
                        }
                    }
                    Err(_) => {
                        self.hotkey_enabled = false;
                        self.schedule_notice_no_cx("无法初始化全局热键管理器，已关闭热键");
                    }
                }
            }
        } else if let Some(manager) = self._hotkey.take() {
            use global_hotkey::hotkey::{Code, HotKey, Modifiers};
            let _ = manager.unregister(HotKey::new(Some(Modifiers::CONTROL | Modifiers::SHIFT), Code::Space));
        }
    }

    fn schedule_notice_no_cx(&mut self, text: &str) {
        self.state.notice = text.into();
    }

    fn poll_hotkey_events(&mut self) {
        if self._hotkey.is_none() {
            return;
        }
        use global_hotkey::{GlobalHotKeyEvent, HotKeyState};
        let mut pressed = false;
        while let Ok(event) = GlobalHotKeyEvent::receiver().try_recv() {
            if event.state() == HotKeyState::Pressed {
                pressed = true;
            }
        }
        if pressed {
            tray::show_main_window();
        }
    }

    pub(crate) fn set_minimize_to_tray(&mut self, enabled: bool, cx: &mut Context<Self>) {
        self.minimize_to_tray = enabled;
        self.apply_tray_and_hotkey_settings();
        self.persist_prefs();
        self.schedule_notice(if enabled { "已开启：关闭窗口将最小化到托盘，后台任务继续运行" } else { "已关闭最小化到托盘：关闭窗口将直接退出程序" }, cx);
    }

    pub(crate) fn set_hotkey_enabled(&mut self, enabled: bool, cx: &mut Context<Self>) {
        self.hotkey_enabled = enabled;
        if !enabled {
            use global_hotkey::hotkey::{Code, HotKey, Modifiers};
            if let Some(manager) = self._hotkey.take() {
                let _ = manager.unregister(HotKey::new(Some(Modifiers::CONTROL | Modifiers::SHIFT), Code::Space));
            }
            self.schedule_notice("已关闭全局热键", cx);
        } else {
            use global_hotkey::GlobalHotKeyManager;
            use global_hotkey::hotkey::{Code, HotKey, Modifiers};
            match GlobalHotKeyManager::new() {
                Ok(manager) => match manager.register(HotKey::new(Some(Modifiers::CONTROL | Modifiers::SHIFT), Code::Space)) {
                    Ok(()) => {
                        self._hotkey = Some(manager);
                        self.schedule_notice("已启用全局热键 Ctrl+Shift+Space（随时唤起 AgenticOS）", cx);
                    }
                    Err(err) => {
                        self.hotkey_enabled = false;
                        self.schedule_notice(&format!("全局热键注册失败（可能被占用）：{err}"), cx);
                    }
                },
                Err(err) => {
                    self.hotkey_enabled = false;
                    self.schedule_notice(&format!("无法初始化全局热键：{err}"), cx);
                }
            }
        }
        self.persist_prefs();
        self.settle(cx);
    }

    fn drain_tray_commands(&mut self, cx: &mut Context<Self>) {
        let mut commands = Vec::new();
        while let Ok(cmd) = self.tray.receiver.try_recv() {
            commands.push(cmd);
        }
        for cmd in commands {
            match cmd {
                tray::TrayCommand::ShowMain => tray::show_main_window(),
                tray::TrayCommand::NewThread => {
                    tray::show_main_window();
                    self.state.home();
                    self.plugins_page = false;
                    self.workbench_page = false;
                    self.local_workbench = None;
                    self.dialog = None;
                    self.settle(cx);
                }
                tray::TrayCommand::ToggleSandbox => {
                    let next = if self.sandbox_mode == SandboxMode::Standard { SandboxMode::Strict } else { SandboxMode::Standard };
                    self.sandbox_mode = next;
                    self.persist_prefs();
                    if let Some(runtime) = self.runtime.clone() {
                        tokio_rt().spawn(async move {
                            let mut guard = runtime.lock().await;
                            let _ = guard.set_sandbox_mode(next);
                        });
                    }
                    self.schedule_notice(if next == SandboxMode::Strict { "托盘切换：本地沙箱已切为严格模式" } else { "托盘切换：本地沙箱已切为标准模式" }, cx);
                }
                tray::TrayCommand::StopTask => {
                    self.cancel_active_run();
                    if let Some(index) = self.state.active {
                        let tid = self.state.threads[index].id.clone();
                        self.state.stop(index, &tid);
                        self.persist_store();
                        self.settle(cx);
                    }
                }
                tray::TrayCommand::OpenApprovals => {
                    tray::show_main_window();
                    if let Some(idx) = self.state.threads.iter().position(|t| t.approval().is_some_and(|a| a.pending())) {
                        self.state.active = Some(idx);
                        self.settle(cx);
                    }
                }
                tray::TrayCommand::ToggleMinimize => {
                    let next = !self.minimize_to_tray;
                    self.set_minimize_to_tray(next, cx);
                }
                tray::TrayCommand::Quit => {
                    tray::shared_flags().quit_requested.store(true, std::sync::atomic::Ordering::SeqCst);
                    self.cancel_active_run();
                    self.persist_store();
                    cx.quit();
                }
            }
        }
    }

    pub(crate) fn schedule_notice(&mut self, text: &str, cx: &mut Context<Self>) {
        self.state.notice = text.into();
        cx.notify();
        let note = self.state.notice.clone();
        let timer = cx.background_executor().timer(Duration::from_secs(3));
        cx.spawn(async move |this, cx| {
            cx.background_spawn(timer).await;
            let _ = this.update(cx, |this, cx| {
                if this.state.notice == note {
                    this.state.notice.clear();
                    cx.notify();
                }
            });
        })
        .detach();
    }

    pub(crate) fn set_notice(&mut self, text: &str, window: &mut Window, cx: &mut Context<Self>) {
        self.schedule_notice(text, cx);
        self.take_focus(window, cx);
    }

    /// Unauthenticated users always sit on the blocking login gate, so there is
    /// no dismissible login dialog to open; this only clears any stale dialog.
    pub(crate) fn login(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let url = self.login_url.read(cx).value().trim().to_string();
        let email = self.login_email.read(cx).value().trim().to_string();
        let password = self.login_password.read(cx).value().to_string();
        if url.is_empty() || email.is_empty() || password.is_empty() {
            self.set_notice("请填写服务端地址、邮箱和密码", window, cx);
            return;
        }
        self.cancel_pending_web_login();
        self.web_login_pending = false;
        let mut config = RuntimeConfig::local(url, self.workspace.clone());
        config.sandbox_mode = self.sandbox_mode;
        config.fallback_models = self.fallback_models.clone();
        let runtime = Arc::new(tokio::sync::Mutex::new(AgenticosRuntime::new(
            config,
            self.approval_tx.clone(),
        )));
        self.login_password.update(cx, |s, cx| s.set_value("", window, cx));
        self.dialog = None;
        self.set_notice("正在连接 AgenticOS 控制面…", window, cx);

        cx.spawn(async move |this, cx| {
            let result = tokio_rt()
                .spawn(async move {
                    let mut guard = runtime.lock().await;
                    let auth = guard.login(&email, &password).await.map_err(|e| e.to_string())?;
                    let user = auth.user.clone();
                    let model = guard.model().to_string();
                    Ok::<_, String>((runtime.clone(), user, email, model))
                })
                .await;
            match result {
                Ok(Ok((runtime, user, email, model))) => {
                    let _ = this.update(cx, |this, cx| {
                        this.apply_login_success(runtime, user, model, &email, cx);
                    });
                }
                Ok(Err(err)) => {
                    let _ = this.update(cx, |this, cx| {
                        this.state.notice = format!("登录失败：{err}");
                        cx.notify();
                    });
                }
                Err(err) => {
                    let _ = this.update(cx, |this, cx| {
                        this.state.notice = format!("登录任务失败：{err}");
                        cx.notify();
                    });
                }
            }
        })
        .detach();
    }

    /// Browser-based login: bind loopback callback → open `/desktop/authorize`
    /// in the system browser → wait for `code` → exchange on the control plane.
    pub(crate) fn start_web_login(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let api_url = self.login_url.read(cx).value().trim().to_string();
        let web_url = self.login_web_url.read(cx).value().trim().to_string();
        if api_url.is_empty() || web_url.is_empty() {
            self.set_notice("请填写服务端地址和网页登录地址", window, cx);
            return;
        }
        if !(web_url.starts_with("http://") || web_url.starts_with("https://")) {
            self.set_notice("网页登录地址需以 http:// 或 https:// 开头", window, cx);
            return;
        }
        let session = match web_login::prepare_session(&web_url) {
            Ok(session) => session,
            Err(err) => {
                let msg = format!("启动本地登录回调失败：{err}");
                self.set_notice(&msg, window, cx);
                return;
            }
        };
        self.cancel_pending_web_login();
        self.web_login_pending = true;
        self.login_password_mode = false;
        eprintln!("AGENTICOS_WEB_LOGIN_URL={}", session.url);
        self.web_login_url = Some(session.url.clone());
        self.web_login_cancel = Some(session.cancel.clone());
        self.dialog = None;
        self.set_notice("已在浏览器打开登录页，完成登录后自动返回…", window, cx);

        let browser_url = session.url.clone();
        let expected_state = session.state.clone();
        let cancel_flag = session.cancel.clone();
        let listener = session.listener;
        let workspace = self.workspace.clone();
        let sandbox_mode = self.sandbox_mode;
        let fallback_models = self.fallback_models.clone();
        let events_tx = self.approval_tx.clone();
        let window_handle = window.window_handle();

        cx.spawn(async move |this, cx| {
            let result = tokio_rt()
                .spawn(async move {
                    let code = tokio::task::spawn_blocking(move || {
                        web_login::open_browser(&browser_url)?;
                        web_login::wait_for_code(listener, &expected_state, cancel_flag)
                    })
                    .await
                    .map_err(|e| format!("本地回调任务异常：{e}"))??;
                    let mut config = RuntimeConfig::local(api_url, workspace);
                    config.sandbox_mode = sandbox_mode;
                    config.fallback_models = fallback_models;
                    let runtime = Arc::new(tokio::sync::Mutex::new(AgenticosRuntime::new(
                        config,
                        events_tx,
                    )));
                    let (user, model) = {
                        let mut guard = runtime.lock().await;
                        let auth = guard.login_with_code(&code).await.map_err(|e| e.to_string())?;
                        (auth.user, guard.model().to_string())
                    };
                    Ok::<_, String>((runtime, user, model))
                })
                .await;
            match result {
                Ok(Ok((runtime, user, model))) => {
                    let email = user
                        .get("email")
                        .and_then(serde_json::Value::as_str)
                        .unwrap_or("")
                        .to_string();
                    let _ = this.update(cx, |this, cx| {
                        this.apply_login_success(runtime, user, model, &email, cx);
                    });
                    let _ = cx.update(|app| { let _ = window_handle.update(app, |_, window, _| window.activate_window()); });
                }
                Ok(Err(err)) => {
                    let _ = this.update(cx, |this, cx| {
                        this.web_login_pending = false;
                        this.web_login_cancel = None;
                        this.web_login_url = None;
                        if err != "cancelled" {
                            this.state.notice = format!("网页登录失败：{err}");
                        }
                        cx.notify();
                    });
                }
                Err(err) => {
                    let _ = this.update(cx, |this, cx| {
                        this.web_login_pending = false;
                        this.state.notice = format!("网页登录任务失败：{err}");
                        cx.notify();
                    });
                }
            }
        })
        .detach();
    }

    pub(crate) fn reopen_web_login(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        if let Some(url) = self.web_login_url.clone() {
            tokio_rt().spawn(async move {
                let _ = tokio::task::spawn_blocking(move || web_login::open_browser(&url)).await;
            });
            self.set_notice("已重新打开浏览器登录页", window, cx);
        } else {
            self.start_web_login(window, cx);
        }
    }

    pub(crate) fn cancel_web_login(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.cancel_pending_web_login();
        self.web_login_pending = false;
        self.set_notice("已取消网页登录", window, cx);
    }

    pub(crate) fn toggle_password_mode(&mut self, cx: &mut Context<Self>) {
        if !self.login_password_mode {
            self.cancel_pending_web_login();
            self.web_login_pending = false;
        }
        self.login_password_mode = !self.login_password_mode;
        cx.notify();
    }

    fn cancel_pending_web_login(&mut self) {
        if let Some(flag) = self.web_login_cancel.take() {
            flag.store(true, Ordering::Relaxed);
        }
        self.web_login_url = None;
        self.web_login_pending = false;
    }

    fn apply_login_success(
        &mut self,
        runtime: Arc<tokio::sync::Mutex<AgenticosRuntime>>,
        user: serde_json::Value,
        model: String,
        fallback_email: &str,
        cx: &mut Context<Self>,
    ) {
        self.cancel_pending_web_login();
        self.login_password_mode = false;
        let uid = user
            .get("id")
            .and_then(serde_json::Value::as_i64)
            .map(|n| n.to_string())
            .or_else(|| user.get("email").and_then(serde_json::Value::as_str).map(str::to_string))
            .unwrap_or_else(|| fallback_email.to_string());
        let threads = self
            .store
            .as_ref()
            .and_then(|store| store.load_threads(&uid).ok())
            .unwrap_or_default();
        let workspaces = self
            .store
            .as_ref()
            .and_then(|store| store.load_workspaces(&uid).ok())
            .unwrap_or_default();
        self.state.hydrate(threads, workspaces);
        if let Some(store) = self.store.as_ref() {
            if let Ok(Some(code)) = store.load_setting(&uid, "policy") {
                if let Some(policy) = ApprovalPolicy::from_code(&code) {
                    self.state.composer.policy = policy;
                }
            }
            if let Ok(Some(selected)) = store.load_setting(&uid, "workspace") {
                if let Ok(index) = selected.parse::<usize>() {
                    if index < self.state.workspaces.len() {
                        self.state.composer.workspace = Some(index);
                    }
                }
            }
            if let Ok(Some(code)) = store.load_setting(&uid, "verbosity") {
                if let Some(verbosity) = Verbosity::from_code(&code) {
                    self.state.verbosity = verbosity;
                }
            }
            if let Ok(Some(mode)) = store.load_setting(&uid, "sandbox_mode") {
                self.sandbox_mode = SandboxMode::parse(&mode);
            }
            if let Ok(Some(raw)) = store.load_setting(&uid, "fallback_models") {
                self.fallback_models = parse_fallback_models(&raw);
            }
            if let Ok(Some(raw)) = store.load_setting(&uid, "auto_verify") {
                self.auto_verify = raw == "1" || raw == "true";
            }
            if let Ok(Some(raw)) = store.load_setting(&uid, "minimize_to_tray") {
                self.minimize_to_tray = raw == "1" || raw == "true";
            }
            if let Ok(Some(raw)) = store.load_setting(&uid, "hotkey_enabled") {
                self.hotkey_enabled = raw == "1" || raw == "true";
            }
            self.apply_tray_and_hotkey_settings();
        }
        self.user_email = user
            .get("email")
            .and_then(serde_json::Value::as_str)
            .unwrap_or(fallback_email)
            .to_string();
        self.user_name = user
            .get("name")
            .and_then(serde_json::Value::as_str)
            .map(str::trim)
            .filter(|s| !s.is_empty())
            .unwrap_or(&self.user_email)
            .to_string();
        self.runtime = Some(runtime);
        self.user_id = Some(uid);
        self.state.composer.model = model;
        self.schedule_notice("已登录，在线权限校验已生效", cx);
        self.refresh_catalog(cx);
        self.check_update(cx);
    }

    /// Non-blocking version check; never downloads or installs unsigned binaries.
    fn check_update(&mut self, cx: &mut Context<Self>) {
        let Some(runtime) = self.runtime.clone() else { return };
        let Some(control) = runtime.try_lock().ok().map(|g| g.control().clone()) else { return };
        cx.spawn(async move |this, cx| {
            let res = tokio_rt().spawn(async move { control.update().await }).await;
            let _ = this.update(cx, |this, cx| {
                if let Ok(Ok(info)) = res {
                    if info.is_newer_than(env!("CARGO_PKG_VERSION")) {
                        this.dialog = Some(Dialog::Update {
                            version: info.version.unwrap_or_default(),
                            url: info.download_url,
                            notes: info.notes,
                        });
                        cx.notify();
                    }
                }
            });
        })
        .detach();
    }

    pub(crate) fn logout(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.cancel_pending_web_login();
        self.cancel_active_run();
        if let Some(runtime) = self.runtime.take() {
            tokio_rt().spawn(async move {
                runtime.lock().await.logout();
            });
        }
        self.user_id = None;
        self.user_name.clear();
        self.user_email.clear();
        self.catalog = None;
        self.plugins_page = false;
        self.workbench_page = false;
        self.local_workbench = None;
        self.dialog = None;
        self.login_password_mode = false;
        self.login_password.update(cx, |s, cx| s.set_value("", window, cx));
        self.state.clear_session();
        self.set_notice("已退出 AgenticOS 账号，请重新登录", window, cx);
    }

    pub(crate) fn open_plugins(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.state.library_page = false;
        self.workbench_page = false;
        self.local_workbench = None;
        self.plugins_page = !self.plugins_page;
        self.dialog = None;
        if self.plugins_page {
            self.refresh_catalog(cx);
        }
        self.settle(cx);
        self.take_focus(window, cx);
    }

    pub(crate) fn refresh_catalog(&mut self, cx: &mut Context<Self>) {
        let Some(runtime) = self.runtime.clone() else { return };
        let control = runtime
            .try_lock()
            .ok()
            .map(|guard| guard.control().clone());
        let Some(control) = control else { return };
        cx.spawn(async move |this, cx| {
            let res = tokio_rt()
                .spawn(async move { control.catalog().await })
                .await;
            let _ = this.update(cx, |this, cx| {
                match res {
                    Ok(Ok(catalog)) => {
                        let runtime_catalog = catalog.clone();
                        let rt = runtime.clone();
                        tokio_rt().spawn(async move {
                            let mut guard = rt.lock().await;
                            if let Err(err) = guard.apply_catalog(&runtime_catalog).await {
                                tracing::warn!(%err, "catalog apply failed");
                            }
                        });
                        if let Some(server_model) = catalog.model.clone().filter(|m| !m.trim().is_empty()) {
                            if this.state.composer.model != server_model {
                                this.state.composer.model = server_model;
                                let rt = runtime.clone();
                                tokio_rt().spawn(async move {
                                    let _ = rt.lock().await.sync_server_model().await;
                                });
                            }
                        }
                        this.catalog = Some(catalog);
                    }
                    Ok(Err(err)) => this.state.notice = format!("目录加载失败：{err}"),
                    Err(err) => this.state.notice = format!("目录任务失败：{err}"),
                }
                cx.notify();
            });
        })
        .detach();
    }

    pub(crate) fn toggle_install(
        &mut self,
        cx: &mut Context<Self>,
        kind: &'static str,
        item_id: i64,
        installed: bool,
    ) {
        let Some(runtime) = self.runtime.clone() else {
            return;
        };
        let control = runtime
            .try_lock()
            .ok()
            .map(|guard| guard.control().clone());
        let Some(control) = control else { return };
        cx.spawn(async move |this, cx| {
            let res = tokio_rt()
                .spawn(async move { control.install(kind, item_id, installed).await })
                .await;
            let _ = this.update(cx, |this, cx| {
                match res {
                    Ok(Ok(())) => {
                        this.refresh_catalog(cx);
                    }
                    Ok(Err(err)) => this.state.notice = format!("安装失败：{err}"),
                    Err(err) => this.state.notice = format!("安装任务失败：{err}"),
                }
                cx.notify();
            });
        })
        .detach();
    }

    fn home(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.state.home();
        self.plugins_page = false;
        self.workbench_page = false;
        self.local_workbench = None;
        self.dialog = None;
        self.draft.update(cx, |s, cx| s.set_value("", window, cx));
        self.settle(cx);
        self.take_focus(window, cx);
    }

    pub(crate) fn open_library(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.state.library();
        self.plugins_page = false;
        self.workbench_page = false;
        self.local_workbench = None;
        self.dialog = None;
        self.settle(cx);
        self.take_focus(window, cx);
    }

    fn select(&mut self, index: usize, window: &mut Window, cx: &mut Context<Self>) {
        self.state.switch(index);
        self.plugins_page = false;
        self.workbench_page = false;
        self.local_workbench = None;
        self.dialog = None;
        self.settle(cx);
        self.take_focus(window, cx);
    }

    pub(crate) fn open_workbench(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.state.library_page = false;
        self.plugins_page = false;
        self.workbench_page = !self.workbench_page;
        self.local_workbench = None;
        self.dialog = None;
        if self.workbench_page {
            self.workbench_items = workbench::scan_workbenches(&self.workspace);
            self.workbench_notice = None;
        }
        self.settle(cx);
        self.take_focus(window, cx);
    }

    pub(crate) fn refresh_workbenches(&mut self, _window: &mut Window, cx: &mut Context<Self>) {
        self.workbench_items = workbench::scan_workbenches(&self.workspace);
        self.workbench_notice = Some("已刷新本机工作台列表".into());
        cx.notify();
    }

    pub(crate) fn open_workspace_picker(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.dialog = Some(Dialog::WorkspacePicker);
        cx.notify();
        self.take_focus(window, cx);
    }

    pub(crate) fn open_rename_thread(&mut self, index: usize, window: &mut Window, cx: &mut Context<Self>) {
        let title = self.state.threads.get(index).map(|t| t.title.clone()).unwrap_or_default();
        self.rename_input.update(cx, |s, cx| s.set_value(title, window, cx));
        self.dialog = Some(Dialog::RenameThread { index });
        cx.notify();
        self.take_focus(window, cx);
    }

    pub(crate) fn commit_rename_thread(&mut self, index: usize, window: &mut Window, cx: &mut Context<Self>) {
        let title = self.rename_input.read(cx).value().to_string();
        if self.state.rename_thread(index, &title) {
            self.dialog = None;
            self.persist_store();
            self.set_notice("会话已重命名", window, cx);
        } else {
            self.set_notice("名称不能为空，且不超过 80 字", window, cx);
        }
    }

    pub(crate) fn set_verbosity(&mut self, verbosity: Verbosity, cx: &mut Context<Self>) {
        self.state.verbosity = verbosity;
        self.persist_prefs();
        cx.notify();
    }

    pub(crate) fn set_sandbox_mode(&mut self, mode: SandboxMode, cx: &mut Context<Self>) {
        if self.sandbox_mode == mode {
            return;
        }
        self.sandbox_mode = mode;
        self.persist_prefs();
        if let Some(runtime) = self.runtime.clone() {
            tokio_rt().spawn(async move {
                let mut guard = runtime.lock().await;
                if let Err(err) = guard.set_sandbox_mode(mode) {
                    tracing::warn!(%err, "set local sandbox mode failed");
                }
            });
        }
        let label = if mode == SandboxMode::Strict { "严格（命令白名单）" } else { "标准（工作区 + 危险命令拦截）" };
        self.schedule_notice(&format!("本地沙箱已切换为：{label}"), cx);
        cx.notify();
    }

    pub(crate) fn open_skill_forge(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let (title, prompts, steps, final_text) = self.state.active
            .and_then(|i| self.state.threads.get(i))
            .map(|t| {
                let mut prompts = Vec::new();
                let mut steps = Vec::new();
                let mut last_text = String::new();
                for turn in &t.turns {
                    if !turn.prompt.trim().is_empty() {
                        prompts.push(turn.prompt.clone());
                    }
                    for item in &turn.items {
                        match &item.kind {
                            ItemKind::ToolCall { tool, detail } => {
                                steps.push(format!("工具 {tool}（参数参考：{detail}）"));
                            }
                            ItemKind::Text(text) => last_text = text.clone(),
                            _ => {}
                        }
                    }
                }
                (t.title.clone(), prompts, steps, last_text)
            })
            .unwrap_or_else(|| ("我的自定义工作流".into(), Vec::new(), Vec::new(), String::new()));
        let (slug, desc, body) = draft_from_history(&title, &prompts, &steps, &final_text);
        self.skill_name_input.update(cx, |s, cx| s.set_value(slug, window, cx));
        self.skill_desc_input.update(cx, |s, cx| s.set_value(desc, window, cx));
        self.skill_body_input.update(cx, |s, cx| s.set_value(body, window, cx));
        self.skill_scope_user = false;
        self.dialog = Some(Dialog::SkillForge);
        self.settle(cx);
    }

    pub(crate) fn set_skill_scope_user(&mut self, user: bool, cx: &mut Context<Self>) {
        self.skill_scope_user = user;
        self.settle(cx);
    }

    pub(crate) fn save_skill_from_form(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let name = self.skill_name_input.read(cx).value().trim().to_string();
        let description = self.skill_desc_input.read(cx).value().trim().to_string();
        let body = self.skill_body_input.read(cx).value().to_string();
        if let Err(e) = validate_skill_name(&name) {
            self.set_notice(&format!("名称不合法：{e}"), window, cx);
            return;
        }
        if let Err(e) = validate_skill_description(&description) {
            self.set_notice(&format!("描述不合法：{e}"), window, cx);
            return;
        }
        if body.trim().is_empty() {
            self.set_notice("技能正文不能为空", window, cx);
            return;
        }
        let Some(runtime) = self.runtime.clone() else {
            self.set_notice("请先登录后再保存技能", window, cx);
            return;
        };
        let scope = if self.skill_scope_user { SkillScope::User } else { SkillScope::Workspace };
        self.saving_skill = true;
        self.dialog = None;
        self.settle(cx);
        let name_keep = name.clone();

        cx.spawn(async move |this, cx| {
            let handle = tokio_rt().spawn(async move {
                let mut guard = runtime.lock().await;
                guard.save_and_activate_skill(scope, &name, &description, &body).await
            });
            let outcome = cx.background_spawn(handle).await;
            let _ = this.update(cx, |this, cx| {
                this.saving_skill = false;
                match outcome {
                    Ok(Ok(outcome)) => {
                        let slug = outcome.slug.clone();
                        this.pending_skill_prefill = Some(format!("/{slug} "));
                        this.schedule_notice(&format!("{}（本地文件：{}）", outcome.message, outcome.local_path.display()), cx);
                    }
                    Ok(Err(err)) => {
                        this.schedule_notice(&format!("保存技能失败：{err}"), cx);
                    }
                    Err(err) => {
                        this.schedule_notice(&format!("保存任务异常：{err}"), cx);
                    }
                }
                this.settle(cx);
            });
        }).detach();
    }

    pub(crate) fn take_pending_skill_prefill(&mut self) -> Option<String> {
        self.pending_skill_prefill.take()
    }

    pub(crate) fn focus_browser_window(&mut self, cx: &mut Context<Self>) {
        if let Some(runtime) = self.runtime.clone() {
            tokio_rt().spawn(async move {
                let guard = runtime.lock().await;
                let _ = guard.browser_manager().bring_to_front().await;
            });
        }
        self.settle(cx);
    }

    pub(crate) fn complete_browser_takeover(&mut self, cx: &mut Context<Self>) {
        let Some(runtime) = self.runtime.clone() else {
            self.schedule_notice("登录状态已失效，无法继续浏览器任务", cx);
            return;
        };
        let bm_rt = runtime.clone();
        tokio_rt().spawn(async move {
            let guard = bm_rt.lock().await;
            guard.browser_manager().set_agent_control();
        });
        let help_thread = self.browser_help_thread.take();
        self.browser_help = None;
        let target = help_thread
            .and_then(|(idx, tid)| {
                self.state.threads.get(idx).filter(|t| t.id == tid).map(|_| (idx, tid))
            })
            .or_else(|| self.state.active.map(|idx| (idx, self.state.threads[idx].id.clone())));
        let Some((index, tid)) = target else {
            self.schedule_notice("已交还浏览器控制权", cx);
            return;
        };
        if self.state.threads[index].running() {
            self.schedule_notice("已交还浏览器控制权，请等待当前轮次结束", cx);
            return;
        }
        let prompt = "[人工接管已完成] 用户已在浏览器中完成操作并点击「交还 Agent」。请先调用 browser_snapshot 查看当前页面的最新状态与元素编号，再继续完成刚才暂停的任务。".to_string();
        if self.state.begin_followup_turn(index, &tid, &prompt).is_some() {
            self.persist_store();
            self.submit_to_runtime(runtime, index, tid, prompt, cx);
        }
    }

    pub(crate) fn close_controlled_browser(&mut self, cx: &mut Context<Self>) {
        self.browser_help = None;
        self.browser_help_thread = None;
        if let Some(runtime) = self.runtime.clone() {
            tokio_rt().spawn(async move {
                let guard = runtime.lock().await;
                let _ = guard.browser_manager().close().await;
            });
        }
        self.schedule_notice("已关闭受控浏览器窗口并清理临时配置目录", cx);
    }

    pub(crate) fn open_settings(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let saved = self.fallback_models.join(", ");
        self.fallback_input.update(cx, |s, cx| s.set_value(saved, window, cx));
        self.dialog = Some(Dialog::Settings);
        self.settle(cx);
    }

    pub(crate) fn save_fallback_models(&mut self, cx: &mut Context<Self>) {
        let raw = self.fallback_input.read(cx).value().to_string();
        let models = parse_fallback_models(&raw);
        self.fallback_models = models.clone();
        self.persist_prefs();
        if let Some(runtime) = self.runtime.clone() {
            tokio_rt().spawn(async move {
                let mut guard = runtime.lock().await;
                guard.set_fallback_models(models);
            });
        }
        let label = if self.fallback_models.is_empty() {
            "已清空备选模型".to_string()
        } else {
            format!("已保存 {} 个备选模型：{}", self.fallback_models.len(), self.fallback_models.join(" → "))
        };
        self.schedule_notice(&label, cx);
    }

    pub(crate) fn open_transcripts(&mut self, cx: &mut Context<Self>) {
        self.transcript_selected = 0;
        self.transcript_compare = false;
        self.refresh_transcript_view();
        self.dialog = Some(Dialog::TranscriptViewer);
        self.settle(cx);
    }

    fn refresh_transcript_view(&mut self) {
        let ws = self.workspace_root();
        self.transcript_runs = list_transcripts(&ws);
        self.transcript_replay = None;
        self.transcript_diff = None;
        if self.transcript_runs.is_empty() {
            return;
        }
        self.transcript_selected = self.transcript_selected.min(self.transcript_runs.len() - 1);
        let summary = &self.transcript_runs[self.transcript_selected];
        let path = ws.join(".agenticos/transcripts").join(&summary.session).join(format!("{}.jsonl", summary.run));
        self.transcript_replay = replay_transcript(&path);
        if self.transcript_compare {
            if let Some(other) = self.transcript_runs.get(self.transcript_selected + 1) {
                let other_path = ws.join(".agenticos/transcripts").join(&other.session).join(format!("{}.jsonl", other.run));
                if let (Some(cur), Some(prev)) = (&self.transcript_replay, replay_transcript(&other_path)) {
                    self.transcript_diff = Some(diff_transcripts(&prev, cur));
                }
            }
        }
    }

    pub(crate) fn select_transcript(&mut self, index: usize, cx: &mut Context<Self>) {
        self.transcript_selected = index;
        self.refresh_transcript_view();
        self.settle(cx);
    }

    pub(crate) fn toggle_transcript_compare(&mut self, cx: &mut Context<Self>) {
        self.transcript_compare = !self.transcript_compare;
        self.refresh_transcript_view();
        self.settle(cx);
    }

    pub(crate) fn open_local_checks(&mut self, cx: &mut Context<Self>) {
        let ws = self.workspace_root();
        self.check_preview = detect_checks(&ws).into_iter().map(|s| format!("{} — {}", s.name, s.command)).collect();
        self.dialog = Some(Dialog::LocalChecks);
        self.settle(cx);
    }

    pub(crate) fn set_auto_verify(&mut self, enabled: bool, cx: &mut Context<Self>) {
        self.auto_verify = enabled;
        self.persist_prefs();
        self.settle(cx);
    }

    /// Run deterministic local checks in the desktop sandbox and, when invoked
    /// automatically after a completed turn that wrote files, hand failures back
    /// to the model for bounded auto-fix (at most 2 attempts per user prompt).
    pub(crate) fn run_local_checks(&mut self, automatic: bool, cx: &mut Context<Self>) {
        if self.verifying {
            return;
        }
        let ws = self.workspace_root();
        if !ws.is_dir() {
            self.schedule_notice("当前工作区目录不可用，无法运行检查", cx);
            return;
        }
        let specs = detect_checks(&ws);
        if specs.is_empty() {
            self.schedule_notice("未检测到检查项（支持 Cargo.toml / package.json / pytest / Makefile）", cx);
            return;
        }
        self.verifying = true;
        self.verify_report = None;
        self.settle(cx);
        let mode = self.sandbox_mode;
        let active_tid = self.state.active.and_then(|i| self.state.threads.get(i)).map(|t| t.id.clone());
        let runtime = self.runtime.clone();
        let auto_verify = self.auto_verify;
        let auto_attempts = self.auto_fix_attempts;

        cx.spawn(async move |this, cx| {
            let handle = tokio_rt().spawn(async move {
                let sandbox = LocalSandbox::new(ws, mode);
                run_checks(&sandbox, &specs).await
            });
            let report = cx.background_spawn(handle).await.ok().map(std::sync::Arc::new);
            let failed_details = report.as_ref().map(|r| {
                r.results.iter().filter(|c| !c.passed).map(|c| {
                    let tail: String = c.output.chars().rev().take(1200).collect::<String>().chars().rev().collect();
                    format!("- {}（命令 `{}`，退出码 {:?}）：\n{}", c.name, c.command, c.exit_code, tail)
                }).collect::<Vec<_>>().join("\n")
            }).unwrap_or_default();
            let has_failures = report.as_ref().map(|r| r.failed > 0).unwrap_or(false);

            let _ = this.update(cx, |this, cx| {
                this.verifying = false;
                this.verify_report = report.clone();
                if should_auto_fix(automatic, auto_verify, has_failures, auto_attempts) {
                    if let (Some(i), Some(tid)) = (this.state.active, active_tid.clone()) {
                        let still_same = this.state.threads.get(i).map(|t| {
                            t.id == tid && !t.running() && !t.approval().is_some_and(|a| a.pending())
                        }).unwrap_or(false);
                        if still_same {
                            this.auto_fix_attempts += 1;
                            let attempt_no = this.auto_fix_attempts;
                            let prompt = format!(
                                "【自动验证闭环 · 第 {attempt_no}/2 次自动修复】刚完成代码修改后自动运行本地检查未通过，请修复以下失败，并确保不破坏其他功能。修复完成后可调用 run_checks 复核：\n{failed_details}"
                            );
                            if this.state.begin_followup_turn(i, &tid, &prompt).is_some() {
                                this.state.push_item(i, &tid, ItemKind::Status(format!("自动检查发现 {} 项失败，已交给 Agent 自动修复（{attempt_no}/2）", report.as_ref().map(|r| r.failed).unwrap_or(0))));
                                this.persist_store();
                                if let Some(runtime) = runtime.clone() {
                                    this.submit_to_runtime(runtime, i, tid, prompt, cx);
                                }
                            }
                        }
                    }
                }
                this.settle(cx);
            });
        }).detach();
    }

    pub(crate) fn dismiss_checkpoint(&mut self, cx: &mut Context<Self>) {
        if let Some(index) = self.state.active {
            if let Some(thread) = self.state.threads.get_mut(index) {
                thread.checkpoint_available = false;
            }
        }
        self.settle(cx);
    }

    pub(crate) fn resume_interrupted(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let Some(runtime) = self.runtime.clone() else {
            self.set_notice("请先登录后再续跑任务", window, cx);
            return;
        };
        let Some(index) = self.state.active else { return };
        let thread_id = self.state.threads[index].id.clone();
        if self.state.threads[index].running() {
            return;
        }
        if self.state.threads[index].approval().is_some_and(|a| a.pending()) {
            self.set_notice("先处理当前的审批，再继续修改", window, cx);
            return;
        }
        if self.state.begin_followup_turn(index, &thread_id, "↻ 继续上次未完成的任务").is_none() {
            return;
        }
        self.persist_store();
        self.settle(cx);

        if let Some(cancel) = self.run_cancel.take() {
            let _ = cancel.send(true);
        }
        let (cancel_tx, cancel_rx) = tokio::sync::watch::channel(false);
        self.run_cancel = Some(cancel_tx);
        let (tx, rx) = mpsc::unbounded_channel();
        let tid = thread_id.clone();
        let uid = self.user_id.clone().unwrap_or_else(|| "desktop-user".into());
        let history = self.history_for_thread(index);
        tokio_rt().spawn(async move {
            let guard = runtime.lock().await;
            // A user-initiated stop writes the checkpoint asynchronously; allow a
            // brief flush window so clicking "resume" immediately never races it.
            for _ in 0..8 {
                if guard.has_checkpoint(&tid) {
                    break;
                }
                tokio::time::sleep(std::time::Duration::from_millis(60)).await;
            }
            if let Err(err) = guard.restore_history(uid.clone(), tid.clone(), history).await {
                tracing::warn!(%err, "restore history failed");
            }
            if let Err(err) = guard.resume_checkpoint(uid, tid, tx.clone(), cancel_rx).await {
                let _ = tx.send(CoreEvent::Error { message: format!("无法续跑：{err}") });
                let _ = tx.send(CoreEvent::TurnCompleted { interrupted: true });
            }
        });
        self.pump(index, thread_id, rx, cx);
    }

    pub(crate) fn set_review_tab(&mut self, tab: state::ReviewTab, cx: &mut Context<Self>) {
        self.state.review_tab = tab;
        cx.notify();
    }

    pub(crate) fn cycle_review_width(&mut self, cx: &mut Context<Self>) {
        self.state.review_width = match self.state.review_width as u32 {
            0..=330 => 420.,
            331..=430 => 520.,
            _ => 320.,
        };
        cx.notify();
    }

    fn active_workspace_path(&self) -> std::path::PathBuf {
        self.state
            .composer
            .workspace
            .and_then(|i| self.state.workspaces.get(i))
            .map(|w| w.path.clone())
            .unwrap_or_else(|| self.workspace.clone())
    }

    fn is_home_composer(&self) -> bool {
        self.state.active.is_none() || self.state.home
    }

    pub(crate) fn attach_file(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let Some(path) = folder_picker::pick_file() else { return };
        let root = self.active_workspace_path();
        let rel = path
            .strip_prefix(&root)
            .unwrap_or(path.as_path())
            .to_string_lossy()
            .replace('\\', "/");
        let text = if self.is_home_composer() { &self.draft } else { &self.followup };
        let cur = text.read(cx).value().to_string();
        let sep = if cur.is_empty() { "" } else { " " };
        text.update(cx, |s, cx| s.set_value(format!("{cur}{sep}@{rel} "), window, cx));
        self.set_notice("已插入文件引用", window, cx);
    }

    pub(crate) fn update_prefix_menu(&mut self, text: &str, home: bool, cx: &mut Context<Self>) {
        let Some(line) = text.lines().last() else {
            self.prefix_menu = None;
            return;
        };
        let Some(first) = line.chars().next() else {
            self.prefix_menu = None;
            return;
        };
        if !matches!(first, '@' | '/' | '!') || line.chars().count() > 80 {
            self.prefix_menu = None;
            return;
        }
        let query = line[1..].to_lowercase();
        let mut items = Vec::new();
        match first {
            '@' => {
                let root = self.active_workspace_path();
                if let Ok(entries) = std::fs::read_dir(&root) {
                    let mut names: Vec<String> = entries
                        .filter_map(|e| e.ok())
                        .filter_map(|e| {
                            let name = e.file_name().to_string_lossy().to_string();
                            if name.starts_with('.')
                                || matches!(name.as_str(), "target" | "node_modules" | "__pycache__" | "data")
                            {
                                return None;
                            }
                            let rel = if e.path().is_dir() { format!("{name}/") } else { name };
                            Some(rel)
                        })
                        .collect();
                    names.sort();
                    for name in names.into_iter().take(60) {
                        if name.to_lowercase().contains(&query) {
                            items.push(PrefixSuggestion {
                                label: name.clone(),
                                insert: format!("@{name}"),
                                hint: "工作区文件".into(),
                            });
                        }
                    }
                }
            }
            '/' => {
                if let Some(catalog) = self.catalog.as_ref() {
                    items.extend(skill_suggestions(catalog, &query));
                }
            }
            '!' => {
                for (cmd, desc) in [
                    ("!列出工作区文件", "查看当前目录"),
                    ("!生成工作台", "在工作区生成 HTML"),
                    ("!运行测试", "执行项目测试"),
                    ("!总结本轮改动", "汇总本轮变更"),
                ] {
                    if query.is_empty() || cmd.contains(&query) || desc.contains(&query) {
                        items.push(PrefixSuggestion {
                            label: desc.into(),
                            insert: cmd.into(),
                            hint: "快捷指令".into(),
                        });
                    }
                }
            }
            _ => {}
        }
        items.truncate(8);
        self.prefix_menu = if items.is_empty() && !query.is_empty() {
            None
        } else {
            Some(PrefixMenu { prefix: first, query, items })
        };
        let _ = home;
        let _ = cx;
    }

    pub(crate) fn apply_prefix_suggestion(
        &mut self,
        index: usize,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) {
        let Some(insert) = self
            .prefix_menu
            .as_ref()
            .and_then(|m| m.items.get(index))
            .map(|s| s.insert.clone())
        else {
            return;
        };
        let target = if self.is_home_composer() { &self.draft } else { &self.followup };
        let cur = target.read(cx).value().to_string();
        let next = match cur.rfind(['@', '/', '!']) {
            Some(pos) => format!("{}{} ", &cur[..pos], insert),
            None => format!("{insert} "),
        };
        target.update(cx, |s, cx| s.set_value(next, window, cx));
        self.prefix_menu = None;
        cx.notify();
    }

    fn apply_runtime_workspace(&self, path: std::path::PathBuf, cx: &mut Context<Self>) {
        let Some(runtime) = self.runtime.clone() else { return };
        cx.spawn(async move |this, cx| {
            let result = tokio_rt()
                .spawn(async move {
                    let mut guard = runtime.lock().await;
                    guard.set_workspace(path).map_err(|e| e.to_string())
                })
                .await;
            if let Ok(Err(err)) = result {
                let _ = this.update(cx, |this, cx| {
                    this.state.notice = format!("切换工作区失败：{err}");
                    cx.notify();
                });
            }
        })
        .detach();
    }

    pub(crate) fn select_workspace(
        &mut self,
        index: usize,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) {
        let Some(ws) = self.state.workspaces.get(index).cloned() else { return };
        if !ws.path.is_dir() {
            self.set_notice(
                &format!("工作区目录不存在：{}", ws.path.display()),
                window,
                cx,
            );
            return;
        }
        self.state.composer.workspace = Some(index);
        self.workspace = ws.path.clone();
        self.workbench_items = workbench::scan_workbenches(&self.workspace);
        self.local_workbench = None;
        self.workbench_notice = None;
        self.dialog = None;
        self.persist_prefs();
        self.persist_store();
        self.set_notice(&format!("已切换工作区：{}", ws.path.display()), window, cx);
        self.apply_runtime_workspace(ws.path, cx);
        cx.notify();
        self.take_focus(window, cx);
    }

    pub(crate) fn pick_workspace_folder(&mut self, _window: &mut Window, cx: &mut Context<Self>) {
        self.dialog = None;
        cx.notify();
        cx.spawn(async move |this, cx| {
            let picked = tokio_rt()
                .spawn_blocking(folder_picker::pick_folder)
                .await
                .ok()
                .flatten();
            let _ = this.update(cx, |this, cx| {
                if let Some(path) = picked {
                    this.add_or_select_workspace(path, cx);
                }
            });
        })
        .detach();
    }

    fn add_or_select_workspace(
        &mut self,
        path: std::path::PathBuf,
        cx: &mut Context<Self>,
    ) {
        let Ok(canonical) = path.canonicalize() else {
            self.schedule_notice("无法读取所选目录，请重试", cx);
            return;
        };
        if let Some(index) = self
            .state
            .workspaces
            .iter()
            .position(|ws| ws.path == canonical)
        {
            let name = self.state.workspaces[index].name.clone();
            self.state.composer.workspace = Some(index);
            self.workspace = canonical.clone();
            self.workbench_items = workbench::scan_workbenches(&canonical);
            self.local_workbench = None;
            self.dialog = None;
            self.persist_prefs();
            self.persist_store();
            self.schedule_notice(&format!("已切换工作区：{name}"), cx);
            self.apply_runtime_workspace(canonical, cx);
            cx.notify();
            return;
        }
        let name = canonical
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("自定义工作区")
            .to_string();
        let _index = self.state.add_workspace(name.clone(), canonical.clone());
        self.workspace = canonical.clone();
        self.workbench_items = workbench::scan_workbenches(&canonical);
        self.local_workbench = None;
        self.dialog = None;
        self.persist_prefs();
        self.persist_store();
        self.schedule_notice(&format!("已添加并切换工作区：{name}"), cx);
        self.apply_runtime_workspace(canonical, cx);
        cx.notify();
    }

    pub(crate) fn clear_workspace(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        // Dedicated empty scratch root: local tools stay confined and cannot
        // accidentally touch the app's own source tree or personal folders.
        let scratch = std::env::temp_dir().join("agenticos-no-workspace");
        let _ = std::fs::create_dir_all(&scratch);
        self.workspace = scratch.clone();
        self.state.composer.workspace = None;
        self.workbench_items = workbench::scan_workbenches(&scratch);
        self.local_workbench = None;
        self.dialog = None;
        self.persist_prefs();
        self.apply_runtime_workspace(scratch, cx);
        self.set_notice(
            "已切换为纯对话模式（不选择工作区），本地文件工具已隔离；选择工作区后恢复文件操作",
            window,
            cx,
        );
        cx.notify();
    }

    pub(crate) fn open_new_workbench(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.dialog = Some(Dialog::NewWorkbench);
        self.settle(cx);
        self.take_focus(window, cx);
    }

    pub(crate) fn create_new_workbench(
        &mut self,
        template: workbench::WorkbenchTemplate,
        window: &mut Window,
        cx: &mut Context<Self>,
    ) {
        match workbench::create_workbench(&self.workspace, template) {
            Ok(path) => {
                self.workbench_items = workbench::scan_workbenches(&self.workspace);
                self.workbench_notice = Some(format!(
                    "已创建工作台：{}（仅本机 127.0.0.1 打开，可直接编辑或让 Agent 继续补全）",
                    path.display()
                ));
                self.dialog = None;
                self.settle(cx);
                self.take_focus(window, cx);
            }
            Err(err) => self.set_notice(&err, window, cx),
        }
    }

    pub(crate) fn launch_workbench(&mut self, index: usize, _window: &mut Window, cx: &mut Context<Self>) {
        let Some(item) = self.workbench_items.get(index).cloned() else { return };
        let root = item
            .path
            .parent()
            .map(|p| p.to_path_buf())
            .unwrap_or_else(|| self.workspace.clone());
        let rel = item
            .path
            .file_name()
            .and_then(|n| n.to_str())
            .unwrap_or("index.html")
            .to_string();
        match workbench::LocalWorkbench::start(root) {
            Ok(server) => {
                let url = server.url_for(&rel);
                let opened = workbench::open_workbench_app(&url);
                self.workbench_notice = Some(match opened {
                    Ok(()) => format!(
                        "已在本机 {} 打开：{url}（仅 127.0.0.1 可访问，局域网设备无法连接）",
                        workbench::LOOPBACK_HOST
                    ),
                    Err(err) => format!("本地服务已启动，但打开浏览器失败：{err}；请手动访问 {url}"),
                });
                self.local_workbench = Some(server);
            }
            Err(err) => self.workbench_notice = Some(err),
        }
        cx.notify();
    }

    pub(crate) fn share_workbench(&mut self, index: usize, _window: &mut Window, cx: &mut Context<Self>) {
        let Some(item) = self.workbench_items.get(index).cloned() else { return };
        let Some(runtime) = self.runtime.clone() else {
            self.workbench_notice = Some("请先登录 AgenticOS 账号，再发布共享".into());
            cx.notify();
            return;
        };
        let Some(control) = runtime.try_lock().ok().map(|guard| guard.control().clone()) else {
            self.workbench_notice = Some("运行时忙，请稍后重试".into());
            cx.notify();
            return;
        };
        let html = match std::fs::read_to_string(&item.path) {
            Ok(html) => html,
            Err(err) => {
                self.workbench_notice = Some(format!("读取工作台 HTML 失败：{err}"));
                cx.notify();
                return;
            }
        };
        let session_id = self
            .state
            .active
            .and_then(|i| self.state.threads.get(i))
            .and_then(|t| safe_session_id(&t.id))
            .unwrap_or_else(|| format!("wb{}", uuid::Uuid::new_v4().simple()));
        let title = item
            .name
            .rsplit('/')
            .next()
            .unwrap_or(&item.name)
            .trim_end_matches(".html")
            .to_string();
        let payload = serde_json::json!({
            "session_id": session_id,
            "html": html,
            "title": title,
            "description": "桌面端本地工作台",
            "visibility": "private",
            "stack": "workbench",
        });
        self.workbench_notice = Some("正在提交共享申请（与网页端作品库同一审批流程）…".into());
        cx.spawn(async move |this, cx| {
            let res = tokio_rt()
                .spawn(async move {
                    control
                        .post_json("/api/v1/website/workbench/import", &payload)
                        .await
                })
                .await;
            let _ = this.update(cx, |this, cx| {
                this.workbench_notice = Some(match res {
                    Ok(Ok(value)) => {
                        let status = value.get("status").and_then(|v| v.as_str()).unwrap_or("pending");
                        let slug = value.get("project_slug").and_then(|v| v.as_str()).unwrap_or("");
                        format!("已提交共享申请（{status}），审批与访问链接在网页端「作品库」查看：{slug}")
                    }
                    Ok(Err(err)) => format!("共享发布失败：{err}"),
                    Err(err) => format!("共享发布任务失败：{err}"),
                });
                cx.notify();
            });
        })
        .detach();
    }

    pub(crate) fn begin_task(&mut self, prompt: String, window: &mut Window, cx: &mut Context<Self>) {
        let Some(runtime) = self.runtime.clone() else {
            self.set_notice("请先登录 AgenticOS 账号", window, cx);
            return;
        };
        let Some(index) = self.state.new_thread(prompt.clone()) else {
            self.set_notice(
                if prompt.trim().is_empty() {
                    "先写下要完成的工作"
                } else {
                    "当前有任务正在进行。可以先停止，再新建对话。"
                },
                window,
                cx,
            );
            return;
        };
        let thread_id = self.state.threads[index].id.clone();
        self.auto_fix_attempts = 0;
        self.persist_store();
        self.draft.update(cx, |s, cx| s.set_value("", window, cx));
        self.settle(cx);
        self.submit_to_runtime(runtime, index, thread_id, prompt, cx);
    }

    pub(crate) fn followup(&mut self, prompt: String, window: &mut Window, cx: &mut Context<Self>) {
        let prompt = prompt.trim().to_string();
        if prompt.is_empty() {
            return;
        }
        let Some(runtime) = self.runtime.clone() else {
            return;
        };
        let Some(index) = self.state.active else { return };
        let thread_id = self.state.threads[index].id.clone();
        if self.state.threads[index].approval().is_some_and(|a| a.pending()) {
            self.set_notice("先处理当前的审批，再继续修改", window, cx);
            return;
        }
        if !prompt.starts_with("/btw") {
            self.auto_fix_attempts = 0;
        }
        if prompt == "/resume" {
            self.followup.update(cx, |s, cx| s.set_value("", window, cx));
            self.resume_interrupted(window, cx);
            return;
        }
        if let Some(body) = prompt.strip_prefix("/btw") {
            let body = body.trim();
            if !body.is_empty() {
                self.state.side_note(index, &thread_id, body);
                self.persist_store();
                self.followup.update(cx, |s, cx| s.set_value("", window, cx));
                self.set_notice("已记录旁聊，不会进入 Agent 上下文", window, cx);
            }
            return;
        }
        if self.state.threads[index].running() {
            self.state.queue_prompt(index, &thread_id, &prompt);
            self.persist_store();
            self.followup.update(cx, |s, cx| s.set_value("", window, cx));
            let count = self.state.threads[index].queued.len();
            self.set_notice(&format!("已排队，当前任务完成后自动发送（队列 {count} 条）"), window, cx);
            return;
        }
        if self.state.begin_followup_turn(index, &thread_id, &prompt).is_none() {
            return;
        }
        self.persist_store();
        self.followup.update(cx, |s, cx| s.set_value("", window, cx));
        self.settle(cx);
        self.submit_to_runtime(runtime, index, thread_id, prompt, cx);
    }

    pub(crate) fn fork_from_item(&mut self, item_id: u64, window: &mut Window, cx: &mut Context<Self>) {
        let Some(index) = self.state.active else { return };
        if self.state.fork_thread(index, item_id).is_some() {
            self.persist_store();
            self.set_notice("已从该回复分叉出新会话，原会话保持不变", window, cx);
        }
    }

    fn history_for_thread(&self, index: usize) -> Vec<HistoryTurn> {
        let mut out = Vec::new();
        let Some(thread) = self.state.threads.get(index) else { return out };
        for turn in &thread.turns {
            for item in &turn.items {
                match &item.kind {
                    ItemKind::UserMessage(text) => out.push(HistoryTurn {
                        role: "user".into(),
                        text: text.clone(),
                    }),
                    ItemKind::Text(text) => out.push(HistoryTurn {
                        role: "assistant".into(),
                        text: text.clone(),
                    }),
                    _ => {}
                }
            }
        }
        // The newest user message is appended by submit() itself.
        if out.last().is_some_and(|t| t.role == "user") {
            out.pop();
        }
        out
    }

    fn submit_to_runtime(
        &mut self,
        runtime: Arc<tokio::sync::Mutex<AgenticosRuntime>>,
        index: usize,
        thread_id: String,
        prompt: String,
        cx: &mut Context<Self>,
    ) {
        // Cancel any stale run before starting a new one (e.g. queued follow-up
        // after a previous stop) and wire a fresh cancellation channel.
        self.turn_wrote_files = false;
        if let Some(cancel) = self.run_cancel.take() {
            let _ = cancel.send(true);
        }
        let (cancel_tx, cancel_rx) = tokio::sync::watch::channel(false);
        self.run_cancel = Some(cancel_tx);
        let (tx, rx) = mpsc::unbounded_channel();
        let tid = thread_id.clone();
        let uid = self.user_id.clone().unwrap_or_else(|| "desktop-user".into());
        let history = self.history_for_thread(index);
        tokio_rt().spawn(async move {
            let mut guard = runtime.lock().await;
            if let Err(err) = guard.sync_local_skills() {
                tracing::warn!(%err, "local skill sync failed");
            }
            if let Err(err) = guard.restore_history(uid.clone(), tid.clone(), history).await {
                tracing::warn!(%err, "restore history failed");
            }
            if let Err(err) = guard.submit_with_cancel(uid, tid, prompt, tx, cancel_rx).await {
                tracing::warn!(%err, "submit failed");
            }
        });
        self.pump(index, thread_id, rx, cx);
    }

    fn pump(
        &mut self,
        index: usize,
        thread_id: String,
        mut rx: mpsc::UnboundedReceiver<CoreEvent>,
        cx: &mut Context<Self>,
    ) {
        self.tasks.push(cx.spawn(async move |this, cx| {
            while let Some(event) = rx.recv().await {
                let ok = this
                    .update(cx, |this, cx| {
                        this.apply_core_event(index, &thread_id, event, cx);
                        this.settle(cx);
                    })
                    .is_ok();
                if !ok {
                    break;
                }
            }
        }));
    }

    fn apply_core_event_active(&mut self, event: CoreEvent, cx: &mut Context<Self>) {
        if let Some(index) = self.state.active {
            let thread_id = self.state.threads[index].id.clone();
            self.apply_core_event(index, &thread_id, event, cx);
        }
    }

    fn apply_core_event(&mut self, index: usize, thread_id: &str, event: CoreEvent, cx: &mut Context<Self>) {
        let streaming = matches!(event, CoreEvent::TextDelta { .. });
        match event {
            CoreEvent::UserMessage { .. } => {}
            CoreEvent::Reasoning { text } => {
                self.state.append_reasoning(index, thread_id, &text);
            }
            CoreEvent::TextDelta { text } => {
                self.state.append_text(index, thread_id, &text);
            }
            CoreEvent::ToolCall { tool, args, .. } => {
                if tool == "write_file" || tool == "edit_file" {
                    self.turn_wrote_files = true;
                }
                let detail = compact_json(&args, 180);
                self.state.push_item(index, thread_id, ItemKind::ToolCall { tool, detail });
            }
            CoreEvent::ToolResult { id: _, tool, output, ok } => {
                let detail = compact_json(&serde_json::from_str(&output).unwrap_or(serde_json::Value::String(output)), 220);
                self.state.push_item(index, thread_id, ItemKind::ToolResult { tool, detail, ok });
            }
            CoreEvent::ApprovalRequired { id, tool, args, .. } => {
                self.state.open_remote_approval(
                    index, thread_id, id, tool.clone(), compact_json(&args, 220), args,
                );
                if !tray::is_main_window_foreground() {
                    self.tray.notify("AgenticOS · 等待你的审批", &format!("工具 {tool} 请求执行权限，点击回到桌面端处理。"));
                }
            }
            CoreEvent::ApprovalResolved { id, decision } => {
                self.state.resolve_remote_approval(index, thread_id, &id, decision != "denied");
            }
            CoreEvent::Error { message } => {
                self.state.push_item(index, thread_id, ItemKind::Error(message));
                let dropped = self.state.fail_turn(index, thread_id);
                if dropped > 0 {
                    self.schedule_notice(
                        &format!("运行出错，已取消排队 {dropped} 条消息"), cx,
                    );
                }
            }
            CoreEvent::TurnCompleted { interrupted } => {
                self.run_cancel.take();
                if interrupted {
                    // Guardrail abort or user stop: never claim "本轮完成", and
                    // discard any queued prompts that can no longer be drained.
                    let dropped = self.state.fail_turn(index, thread_id);
                    if dropped > 0 {
                        self.schedule_notice(
                            &format!("运行已中断，已取消排队 {dropped} 条消息"), cx,
                        );
                    }
                } else {
                    self.state.complete_turn(index, thread_id);
                    if let Some(next) = self.state.take_queued_prompt(index, thread_id) {
                        if let Some(runtime) = self.runtime.clone() {
                            if self.state.resume_queued_turn(index, thread_id, &next) {
                                self.persist_store();
                                let tid = thread_id.to_string();
                                self.submit_to_runtime(runtime, index, tid, next, cx);
                            }
                        }
                    } else if self.auto_verify && self.turn_wrote_files {
                        self.turn_wrote_files = false;
                        self.run_local_checks(true, cx);
                    } else if !tray::is_main_window_foreground() {
                        let title = self.state.threads.get(index).map(|t| t.title.clone()).unwrap_or_else(|| "当前会话".into());
                        self.tray.notify("AgenticOS · 本轮任务已完成", &format!("{title} — 点击查看结果。"));
                    }
                }
            }
            CoreEvent::ModelSwitched { from: _, to: _, reason } => {
                self.state.push_item(index, thread_id, ItemKind::Status(format!("↻ {reason}")));
                self.schedule_notice(&reason, cx);
            }
            CoreEvent::BrowserHelpRequested { reason, url } => {
                self.browser_help = Some((reason.clone(), url.clone()));
                self.browser_help_thread = Some((index, thread_id.to_string()));
                self.state.push_item(index, thread_id, ItemKind::Status(format!("浏览器请求人工接管：{reason}")));
                if !tray::is_main_window_foreground() {
                    self.tray.notify("AgenticOS · 浏览器需要人工接管", &reason);
                }
            }
            CoreEvent::PlanUpdated { steps } => {
                self.state.set_plan(index, thread_id, steps);
            }
            CoreEvent::SandboxDecision { decision } => {
                if !decision.allowed {
                    self.state.push_item(
                        index, thread_id,
                        ItemKind::Status(format!("本地沙箱拦截 {}：{}", decision.operation, decision.reason)),
                    );
                }
            }
            CoreEvent::HookEvent { point, ok, message, .. } => {
                if !ok {
                    let text = if message.is_empty() { "执行失败".to_string() } else { message };
                    self.state.push_item(
                        index, thread_id,
                        ItemKind::Status(format!("钩子 {point} 未通过：{text}")),
                    );
                }
            }
            CoreEvent::ContextCompacted { saved_chars, removed_events } => {
                self.state.push_item(
                    index, thread_id,
                    ItemKind::Status(format!(
                        "上下文已压缩：节省约 {saved_chars} 字符，合并 {removed_events} 条旧事件"
                    )),
                );
            }
            CoreEvent::Notice { text } => {
                self.state.push_item(index, thread_id, ItemKind::Status(text));
            }
        }
        // Streaming deltas are flushed with the next durable event or on completion.
        if !streaming {
            self.persist_store();
        }
    }

    pub(crate) fn cancel_active_run(&mut self) {
        if let Some(cancel) = self.run_cancel.take() {
            let _ = cancel.send(true);
        }
    }

    pub(crate) fn stop(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.cancel_active_run();
        if let Some(index) = self.state.active {
            let id = self.state.threads[index].id.clone();
            self.state.stop(index, &id);
            self.persist_store();
        }
        self.settle(cx);
        self.set_notice("已停止当前任务。未完成的步骤不会写入文件。", window, cx);
    }

    pub(crate) fn approve_action(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.decide_remote(true, window, cx);
        self.take_focus(window, cx);
    }

    pub(crate) fn reject(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.decide_remote(false, window, cx);
    }

    pub(crate) fn open_reject_approval(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.approval_response.update(cx, |s, cx| s.set_value("", window, cx));
        self.dialog = Some(Dialog::RejectApproval);
        self.settle(cx);
        self.take_focus(window, cx);
    }

    pub(crate) fn commit_reject_approval(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let reason = self.approval_response.read(cx).value().trim().to_string();
        let Some(index) = self.state.active else { return };
        let id = self.state.threads[index].id.clone();
        let Some(approval) = self.state.threads[index].approval().cloned() else { return };
        if !approval.pending() {
            return;
        }
        let opt_reason = if reason.is_empty() { None } else { Some(reason.clone()) };
        if let Some(remote_id) = approval.remote_id.clone() {
            self.send_core_decision(&remote_id, CoreApprovalDecision::Deny { message: opt_reason.clone() });
            self.state.resolve_remote_approval(index, &id, &remote_id, false);
            if let Some(current) = self.state.threads.get_mut(index) {
                if let Some(req) = current.current_turn_mut().and_then(|t| t.approval_mut()) {
                    req.reason = opt_reason;
                }
            }
        } else {
            self.state.reject_with_reason(index, &id, approval.id, opt_reason);
        }
        self.dialog = None;
        self.persist_store();
        self.settle(cx);
        self.set_notice("已拒绝，工具未执行。", window, cx);
    }

    fn decide_remote(&mut self, approved: bool, window: &mut Window, cx: &mut Context<Self>) {
        let Some(index) = self.state.active else { return };
        let id = self.state.threads[index].id.clone();
        let Some(approval) = self.state.threads[index].approval() else { return };
        if !approval.pending() {
            return;
        }
        let Some(remote_id) = approval.remote_id.clone() else {
            let approval_id = approval.id;
            if approved {
                if let Some(mut pending) = self.state.decide(index, &id, approval_id, ApprovalDecision::Approve) {
                    pending.persisted = true;
                    let tid = id.clone();
                    self.tasks.push(cx.spawn(async move |this, cx| {
                        cx.background_executor().timer(Duration::from_millis(170)).await;
                        let _ = this.update(cx, |this, cx| {
                            this.state.commit_saved(index, &tid, pending);
                            this.persist_store();
                            this.settle(cx);
                        });
                    }));
                }
            } else {
                self.state.reject(index, &id, approval_id);
                self.persist_store();
            }
            self.settle(cx);
            return;
        };
        let decision = if approved {
            CoreApprovalDecision::Approve
        } else {
            CoreApprovalDecision::Deny { message: None }
        };
        self.send_core_decision(&remote_id, decision);
        self.state.resolve_remote_approval(index, &id, &remote_id, approved);
        self.persist_store();
        self.settle(cx);
        if !approved {
            self.set_notice("已拒绝，工具未执行。", window, cx);
        }
    }

    fn send_core_decision(&self, remote_id: &str, decision: CoreApprovalDecision) {
        let Some(runtime) = self.runtime.clone() else { return };
        let aid = remote_id.to_string();
        tokio_rt().spawn(async move {
            runtime.lock().await.decide(&aid, decision);
        });
    }

    pub(crate) fn open_approval_args(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let Some(index) = self.state.active else { return };
        let Some(approval) = self.state.threads[index].approval() else { return };
        if !approval.pending() {
            return;
        }
        let Some(remote_id) = approval.remote_id.clone() else { return };
        let args = approval.args.clone();
        let text = serde_json::to_string_pretty(&args).unwrap_or_else(|_| "{}".into());
        self.approval_args.update(cx, |s, cx| s.set_value(text, window, cx));
        self.dialog = Some(Dialog::EditApproval { remote_id, args });
        self.settle(cx);
    }

    pub(crate) fn submit_approval_args(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let Some(Dialog::EditApproval { remote_id, .. }) = self.dialog.clone() else { return };
        let text = self.approval_args.read(cx).value().trim().to_string();
        let Ok(value) = serde_json::from_str::<serde_json::Value>(&text) else {
            self.set_notice("参数不是合法 JSON，请修正后再提交", window, cx);
            return;
        };
        if !value.is_object() {
            self.set_notice("工具参数必须是 JSON 对象", window, cx);
            return;
        }
        self.send_core_decision(&remote_id, CoreApprovalDecision::ApproveWithArgs(value));
        if let Some(index) = self.state.active {
            let id = self.state.threads[index].id.clone();
            self.state.resolve_remote_approval(index, &id, &remote_id, true);
            self.persist_store();
        }
        self.dialog = None;
        self.set_notice("已按修改后的参数批准，正在重新校验权限", window, cx);
    }

    pub(crate) fn open_approval_response(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let Some(index) = self.state.active else { return };
        let Some(approval) = self.state.threads[index].approval() else { return };
        if !approval.pending() {
            return;
        }
        let Some(remote_id) = approval.remote_id.clone() else { return };
        self.approval_response.update(cx, |s, cx| s.set_value("", window, cx));
        self.dialog = Some(Dialog::RespondApproval { remote_id });
        self.settle(cx);
    }

    pub(crate) fn submit_approval_response(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let Some(Dialog::RespondApproval { remote_id }) = self.dialog.clone() else { return };
        let text = self.approval_response.read(cx).value().trim().to_string();
        if text.is_empty() {
            self.set_notice("请先输入代答内容", window, cx);
            return;
        }
        self.send_core_decision(&remote_id, CoreApprovalDecision::Deny { message: Some(text) });
        if let Some(index) = self.state.active {
            let id = self.state.threads[index].id.clone();
            self.state.resolve_remote_approval(index, &id, &remote_id, false);
            self.persist_store();
        }
        self.dialog = None;
        self.set_notice("已把你的答复交给模型，工具未执行", window, cx);
    }
}

fn safe_session_id(raw: &str) -> Option<String> {
    let cleaned: String = raw
        .chars()
        .filter(|c| c.is_ascii_alphanumeric() || *c == '_' || *c == '-')
        .take(64)
        .collect();
    (cleaned.len() >= 4).then_some(cleaned)
}

fn compact_json(value: &serde_json::Value, max: usize) -> String {
    let s = value.to_string();
    if s.len() <= max {
        return s;
    }
    // Never slice at a raw byte offset: JSON strings may contain multi-byte UTF-8.
    let cut = s
        .char_indices()
        .map(|(i, c)| i + c.len_utf8())
        .take_while(|end| *end <= max)
        .last()
        .unwrap_or(0);
    format!("{}…", &s[..cut])
}

#[cfg(test)]
mod compact_json_tests {
    use super::compact_json;

    #[test]
    fn truncates_chinese_json_on_char_boundary() {
        let value = serde_json::json!({"entries": [{"name": "当前工作区里可以读写文件，并查看目录内容"}]});
        for max in 1..=120 {
            let out = compact_json(&value, max);
            assert!(out.ends_with('…') || out == value.to_string());
        }
    }
}

fn main() {
    tokio_rt();
    // AllAssets embeds the full Lucide catalog (superset of the default component icons).
    gpui_kit::application().with_assets(gpui_kit::assets::AllAssets).run(|cx| {
        gpui_kit::init(cx);
        cx.set_app_identity("local.agenticos.gpui", "AgenticOS");
        cx.bind_keys([
            KeyBinding::new("ctrl-n", NewTask, None),
            KeyBinding::new("ctrl-b", ToggleSidebar, None),
            KeyBinding::new("ctrl-,", OpenSettings, None),
            KeyBinding::new("escape", CloseDialog, None),
        ]);
        let bounds = Bounds::centered(None, size(px(1240.), px(800.)), cx);
        gpui_kit::open_window(
            WindowOptions {
                window_bounds: Some(WindowBounds::Windowed(bounds)),
                titlebar: Some(TitlebarOptions {
                    title: Some("AgenticOS".into()),
                    appears_transparent: true,
                    traffic_light_position: None,
                }),
                ..Default::default()
            },
            cx,
            |window, cx| {
                let flags = tray::shared_flags();
                window.on_window_should_close(cx, move |_, _| {
                    let should_minimize = flags.minimize_to_tray.load(std::sync::atomic::Ordering::SeqCst)
                        && !flags.quit_requested.load(std::sync::atomic::Ordering::SeqCst);
                    if should_minimize {
                        tray::hide_main_window();
                        false
                    } else {
                        true
                    }
                });
                cx.new(|cx| Workbench::new(window, cx))
            },
        )
        .detach_and_log_err(cx);
        cx.activate(true);
    });
}

impl Drop for Workbench {
    fn drop(&mut self) {
        if let Some(flag) = &self.web_login_cancel {
            flag.store(true, Ordering::Relaxed);
        }
    }
}

#[cfg(test)]
mod skill_suggestions_tests {
    use super::skill_suggestions;
    use agenticos_core::{CatalogResponse, CatalogSkill};

    fn catalog() -> CatalogResponse {
        let make = |id: i64, slug: &str, name: &str, instruction: Option<&str>| CatalogSkill {
            id,
            slug: slug.into(),
            name: name.into(),
            description: "desc".into(),
            version: 1,
            runtime: "local".into(),
            permission: "desktop:skill_install".into(),
            instruction: instruction.map(Into::into),
        };
        CatalogResponse {
            skills: vec![
                make(1, "pdf-processing", "PDF 处理", Some("# SKILL.md")),
                make(2, "not-installed", "未安装技能", Some("# SKILL.md")),
                make(3, "no-body", "缺少正文", None),
            ],
            installed_skills: vec![1, 3],
            ..CatalogResponse::empty()
        }
    }

    #[test]
    fn slash_menu_excludes_uninstalled_skills() {
        let items = skill_suggestions(&catalog(), "");
        assert_eq!(items.len(), 1);
        assert_eq!(items[0].insert, "/pdf-processing");
        assert_eq!(items[0].hint, "已装技能");
        assert!(skill_suggestions(&catalog(), "not-installed").is_empty());
    }

    #[test]
    fn auto_fix_is_bounded_and_opt_in() {
        use super::should_auto_fix;
        assert!(should_auto_fix(true, true, true, 0));
        assert!(should_auto_fix(true, true, true, 1));
        assert!(!should_auto_fix(true, true, true, 2), "must stop after 2 auto-fix turns");
        assert!(!should_auto_fix(false, true, true, 0), "manual runs must never auto-fix");
        assert!(!should_auto_fix(true, false, true, 0), "switch must be opt-in");
        assert!(!should_auto_fix(true, true, false, 0), "passing checks never trigger a fix");
    }
}
