//! Codex-style native desktop workspace for AgenticOS.
//!
//! The server is the control plane (account, RBAC, Skill/MCP catalog, audit,
//! cloud tools). This client runs the ADK-Rust 3.0 agent loop locally via
//! `agenticos-core`, with an online policy gate on every tool call.

mod overlays;
mod state;
mod store;
mod tray;
mod ui;
mod web_login;

use agenticos_core::{
    ApprovalDecision as CoreApprovalDecision, CatalogResponse, CoreEvent, HistoryTurn, RuntimeConfig,
    runtime::AgenticosRuntime,
};
use gpui_kit::component::input::TextareaState;
use gpui_kit::{AppContext as _, Context, Entity, *};
use state::{AppState, ApprovalDecision, ApprovalPolicy, ItemKind};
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
    pub(crate) focus: FocusHandle,
    _subscriptions: Vec<Subscription>,
    pub(crate) sidebar: bool,
    pub(crate) plugins_page: bool,
    pub(crate) catalog: Option<CatalogResponse>,
    pub(crate) dialog: Option<Dialog>,
    runtime: Option<Arc<tokio::sync::Mutex<AgenticosRuntime>>>,
    approval_tx: mpsc::UnboundedSender<CoreEvent>,
    user_id: Option<String>,
    pub(crate) user_name: String,
    pub(crate) user_email: String,
    workspace: std::path::PathBuf,
    store: Option<LocalStore>,
    _tray: Option<tray::TrayGuard>,
    tasks: Vec<Task<()>>,
}

#[derive(Clone)]
pub enum Dialog {
    Preview { file: usize, revision: u32 },
    Update { version: String, url: Option<String>, notes: String },
    Settings,
    Help,
    EditApproval { remote_id: String, args: serde_json::Value },
    RespondApproval { remote_id: String },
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

        let input_subscription = cx.subscribe(
            &search,
            |this: &mut Self, input: Entity<TextareaState>, event: &gpui_kit::component::input::InputEvent, cx| {
                if let gpui_kit::component::input::InputEvent::Change = event {
                    this.state.query = input.read(cx).value().to_string();
                    cx.notify();
                }
            },
        );
        let (approval_tx, mut approval_rx) = mpsc::unbounded_channel();
        let approval_pump = cx.spawn(async move |this, cx| {
            while let Some(event) = approval_rx.recv().await {
                let ok = this
                    .update(cx, |this, cx| {
                        this.apply_core_event_active(event);
                        this.settle(cx);
                    })
                    .is_ok();
                if !ok {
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
        Self {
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
            focus: cx.focus_handle(),
            _subscriptions: vec![input_subscription],
            sidebar: true,
            plugins_page: false,
            catalog: None,
            dialog: None,
            runtime: None,
            approval_tx,
            user_id: None,
            user_name: String::new(),
            user_email: String::new(),
            workspace: std::env::current_dir().unwrap_or_else(|_| std::path::PathBuf::from(".")),
            store,
            _tray: tray::spawn_tray(),
            tasks: vec![approval_pump],
        }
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
    }

    pub(crate) fn take_focus(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        let handle = self.focus.clone();
        window.focus(&handle, cx);
    }

    pub(crate) fn settle(&mut self, cx: &mut Context<Self>) {
        cx.notify();
    }

    pub(crate) fn set_notice(&mut self, text: &str, window: &mut Window, cx: &mut Context<Self>) {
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
        let config = RuntimeConfig::local(url, self.workspace.clone());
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
                    let config = RuntimeConfig::local(api_url, workspace);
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
        self.state.notice = "已登录，在线权限校验已生效".into();
        cx.notify();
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
        self.dialog = None;
        self.login_password_mode = false;
        self.login_password.update(cx, |s, cx| s.set_value("", window, cx));
        self.state.clear_session();
        self.set_notice("已退出 AgenticOS 账号，请重新登录", window, cx);
    }

    pub(crate) fn open_plugins(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.state.library_page = false;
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
        self.dialog = None;
        self.draft.update(cx, |s, cx| s.set_value("", window, cx));
        self.settle(cx);
        self.take_focus(window, cx);
    }

    pub(crate) fn open_library(&mut self, window: &mut Window, cx: &mut Context<Self>) {
        self.state.library();
        self.plugins_page = false;
        self.dialog = None;
        self.settle(cx);
        self.take_focus(window, cx);
    }

    fn select(&mut self, index: usize, window: &mut Window, cx: &mut Context<Self>) {
        self.state.switch(index);
        self.plugins_page = false;
        self.dialog = None;
        self.settle(cx);
        self.take_focus(window, cx);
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
        self.persist_store();
        self.draft.update(cx, |s, cx| s.set_value("", window, cx));
        self.settle(cx);
        self.submit_to_runtime(runtime, index, thread_id, prompt, cx);
    }

    pub(crate) fn followup(&mut self, prompt: String, window: &mut Window, cx: &mut Context<Self>) {
        if prompt.trim().is_empty() {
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
        self.state.push_item(index, &thread_id, ItemKind::UserMessage(prompt.clone()));
        self.persist_store();
        self.followup.update(cx, |s, cx| s.set_value("", window, cx));
        self.settle(cx);
        self.submit_to_runtime(runtime, index, thread_id, prompt, cx);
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
        let (tx, rx) = mpsc::unbounded_channel();
        let tid = thread_id.clone();
        let uid = self.user_id.clone().unwrap_or_else(|| "desktop-user".into());
        let history = self.history_for_thread(index);
        tokio_rt().spawn(async move {
            let guard = runtime.lock().await;
            if let Err(err) = guard.restore_history(uid.clone(), tid.clone(), history).await {
                tracing::warn!(%err, "restore history failed");
            }
            if let Err(err) = guard.submit(uid, tid, prompt, tx).await {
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
                        this.apply_core_event(index, &thread_id, event);
                        this.settle(cx);
                    })
                    .is_ok();
                if !ok {
                    break;
                }
            }
        }));
    }

    fn apply_core_event_active(&mut self, event: CoreEvent) {
        if let Some(index) = self.state.active {
            let thread_id = self.state.threads[index].id.clone();
            self.apply_core_event(index, &thread_id, event);
        }
    }

    fn apply_core_event(&mut self, index: usize, thread_id: &str, event: CoreEvent) {
        let streaming = matches!(event, CoreEvent::TextDelta { .. });
        match event {
            CoreEvent::UserMessage { .. } => {}
            CoreEvent::Reasoning { text } => {
                self.state.push_item(index, thread_id, ItemKind::Reasoning(text));
            }
            CoreEvent::TextDelta { text } => {
                self.state.append_text(index, thread_id, &text);
            }
            CoreEvent::ToolCall { tool, args, .. } => {
                let detail = compact_json(&args, 180);
                self.state.push_item(index, thread_id, ItemKind::ToolCall { tool, detail });
            }
            CoreEvent::ToolResult { id: _, tool, output, ok } => {
                let detail = compact_json(&serde_json::from_str(&output).unwrap_or(serde_json::Value::String(output)), 220);
                self.state.push_item(index, thread_id, ItemKind::ToolResult { tool, detail, ok });
            }
            CoreEvent::ApprovalRequired { id, tool, args, .. } => {
                self.state.open_remote_approval(
                    index, thread_id, id, tool, compact_json(&args, 220), args,
                );
            }
            CoreEvent::ApprovalResolved { id, decision } => {
                self.state.resolve_remote_approval(index, thread_id, &id, decision != "denied");
            }
            CoreEvent::Error { message } => {
                self.state.push_item(index, thread_id, ItemKind::Error(message));
                self.state.fail_turn(index, thread_id);
            }
            CoreEvent::TurnCompleted { .. } => {
                self.state.complete_turn(index, thread_id);
            }
        }
        // Streaming deltas are flushed with the next durable event or on completion.
        if !streaming {
            self.persist_store();
        }
    }

    pub(crate) fn stop(&mut self, window: &mut Window, cx: &mut Context<Self>) {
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

fn compact_json(value: &serde_json::Value, max: usize) -> String {
    let s = value.to_string();
    if s.len() <= max {
        s
    } else {
        format!("{}…", &s[..max])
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
            |window, cx| cx.new(|cx| Workbench::new(window, cx)),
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
