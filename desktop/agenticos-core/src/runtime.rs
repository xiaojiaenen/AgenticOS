//! Local Agent runtime: ADK-Rust 3.0 assembled under the online control plane.
//!
//! One `AgenticosRuntime` serves one signed-in user on one machine. Completions
//! stream through the AgenticOS control plane's direct model endpoint, which
//! always uses the server's configured primary chat model and full quota/pool;
//! every tool call is authorized online before execution.

use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::{Arc, RwLock};
use std::time::Duration;

use adk_agent::LlmAgentBuilder;
use adk_core::{Content, Event, Part, RunConfig, SessionId, Tool, UserId};
use adk_core::identity::{AdkIdentity, AppName, SessionId as IdentitySessionId, UserId as IdentityUserId};
use adk_model::OpenAIClient;
use adk_runner::Runner;
use adk_session::{CreateRequest, GetRequest, InMemorySessionService};
use futures::StreamExt;
use serde::{Deserialize, Serialize};
use serde_json::Value;
use tokio::sync::{mpsc, watch};

use crate::approval::{ApprovalBridge, ApprovalDecision};
use crate::context::{
    DEFAULT_COMPACTION_THRESHOLD_CHARS, DEFAULT_KEEP_RECENT_EVENTS, compact_session,
    maybe_compact_after_turn,
};
use crate::control::{AuthResponse, CatalogResponse, ControlPlane};
use crate::events::{CoreEvent, ProjectionState, from_adk_event_stateful, user_content};
use crate::guard::RunGuard;
use crate::handoff::{HandoffStore, handoff_tools};
use crate::hooks::{HookPoint, HookRegistry, HookedToolPolicy};
use crate::mcp::McpRegistry;
use crate::plan::{PlanStore, plan_tools};
use crate::policy::OnlineToolPolicy;
use crate::sandbox::{LocalSandbox, SandboxMode};
use crate::subagent::{SubAgentContext, subagent_tools};
use crate::tools::{cloud_tools, local_tools, skill_tools};
use crate::verify::verify_tools;

/// One short retry for transient model/connection errors at run startup.
/// Retrying here (before any event is streamed) cannot duplicate tool calls.
const MAX_STARTUP_ATTEMPTS: usize = 2;
const STARTUP_RETRY_DELAY_MS: u64 = 300;

fn should_retry_startup(attempt: usize) -> bool {
    attempt < MAX_STARTUP_ATTEMPTS
}

#[derive(Debug, Clone)]
pub struct RuntimeConfig {
    pub control_url: String,
    pub model_base_url: String,
    pub model: String,
    pub api_key: String,
    pub workspace: PathBuf,
    pub instruction: String,
    /// Maximum tool calls per run (0 disables the step cap).
    pub max_steps: usize,
    /// Wall-clock timeout per run in seconds (0 disables the timeout).
    pub max_run_seconds: u64,
    /// Local desktop sandbox mode (never delegates to a cloud sandbox).
    pub sandbox_mode: SandboxMode,
}

/// One prior conversation turn restored from the local SQLite history.
#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HistoryTurn {
    /// ``"user"`` or ``"assistant"``.
    pub role: String,
    pub text: String,
}

impl RuntimeConfig {
    pub fn local(control_url: impl Into<String>, workspace: PathBuf) -> Self {
        let base = control_url.into();
        Self {
            // Direct model pass-through on the control plane: same primary model
            // and full quota/Cookie pool as the server, but the agent loop stays local.
            model_base_url: format!("{}/api/v1/desktop", base.trim_end_matches('/')),
            control_url: base,
            // Never hard-code a model: synced from /api/v1/desktop/model on login.
            model: String::new(),
            api_key: String::new(),
            workspace,
            instruction: "You are the AgenticOS desktop agent. Work in the user's local workspace. \
                Every tool call is authorized online by the AgenticOS server; if a call is denied, \
                explain the missing permission and do not try to bypass it."
                .into(),
            max_steps: crate::guard::DEFAULT_MAX_STEPS,
            max_run_seconds: crate::guard::DEFAULT_MAX_RUN_SECONDS,
            sandbox_mode: SandboxMode::Standard,
        }
    }
}

#[derive(Debug, thiserror::Error)]
pub enum RuntimeError {
    #[error("control plane error: {0}")]
    Control(#[from] crate::control::ControlError),
    #[error("ADK runtime error: {0}")]
    Adk(#[from] adk_core::AdkError),
    #[error("runtime not initialized")]
    NotInitialized,
    #[error("invalid identity: {0}")]
    Identity(String),
    #[error("server primary chat model is not configured")]
    ModelNotConfigured,
    #[error("invalid workspace: {0}")]
    WorkspaceInvalid(String),
}

pub struct AgenticosRuntime {
    config: RuntimeConfig,
    base_instruction: String,
    control: Arc<ControlPlane>,
    approvals: Arc<ApprovalBridge>,
    mcp: Arc<McpRegistry>,
    /// Live catalog snapshot backing the on-demand `load_skill` tool.
    skills: Arc<RwLock<CatalogResponse>>,
    /// Local desktop sandbox (never delegates to a cloud sandbox).
    sandbox: LocalSandbox,
    /// Per-workspace lifecycle hooks.
    hooks: Arc<HookRegistry>,
    /// Working plan shared with `update_plan` and the handoff ledger.
    plans: Arc<PlanStore>,
    /// Long-running task progress artifacts under `.agenticos/handoff/`.
    handoff: Arc<HandoffStore>,
    /// Reusable model client for local sub-agents.
    model_client: Option<Arc<OpenAIClient>>,
    runner: Option<Arc<Runner>>,
    events: mpsc::UnboundedSender<CoreEvent>,
}

impl AgenticosRuntime {
    pub fn new(config: RuntimeConfig, events: mpsc::UnboundedSender<CoreEvent>) -> Self {
        let control = Arc::new(ControlPlane::new(&config.control_url).unwrap_or_else(|_| {
            ControlPlane::new("http://127.0.0.1:8001").expect("valid fallback URL")
        }));
        let approvals = ApprovalBridge::new(events.clone());
        let mcp = Arc::new(McpRegistry::new());
        let base_instruction = config.instruction.clone();
        let skills = Arc::new(RwLock::new(CatalogResponse::empty()));
        let sandbox = LocalSandbox::new(config.workspace.clone(), config.sandbox_mode)
            .with_events(events.clone());
        let hooks = Arc::new(HookRegistry::empty(sandbox.clone(), events.clone()));
        let plans = Arc::new(PlanStore::new(events.clone()));
        let handoff = Arc::new(HandoffStore::new(config.workspace.clone(), events.clone()));
        Self {
            config, base_instruction, control, approvals, mcp, skills,
            sandbox, hooks, plans, handoff, model_client: None, runner: None, events,
        }
    }

    pub fn control(&self) -> &Arc<ControlPlane> {
        &self.control
    }

    pub fn approvals(&self) -> &Arc<ApprovalBridge> {
        &self.approvals
    }

    pub fn mcp(&self) -> &Arc<McpRegistry> {
        &self.mcp
    }

    pub fn workspace(&self) -> &std::path::Path {
        &self.config.workspace
    }

    pub async fn login(&mut self, email: &str, password: &str) -> Result<AuthResponse, RuntimeError> {
        let auth = self.control.login(email, password).await?;
        let model = self.sync_server_model().await?;
        tracing::info!(%model, "synced server primary model");
        if let Ok(catalog) = self.control.catalog().await {
            self.apply_catalog(&catalog).await?;
        }
        Ok(auth)
    }

    /// Complete browser-based login with a one-time authorization code handed
    /// back by the web `/desktop/authorize` page on the local loopback callback.
    pub async fn login_with_code(&mut self, code: &str) -> Result<AuthResponse, RuntimeError> {
        let unauth = ControlPlane::new(&self.config.control_url)?;
        let auth = unauth.exchange_code(code).await?;
        self.control = Arc::new(
            ControlPlane::new(&self.config.control_url)?.with_token(&auth.access_token),
        );
        self.sync_server_model().await?;
        if let Ok(catalog) = self.control.catalog().await {
            self.apply_catalog(&catalog).await?;
        }
        Ok(auth)
    }

    /// Apply a freshly fetched catalog: reconcile local MCP servers, publish the
    /// installed Skill bodies to `load_skill`, and inject Level-1 Skill metadata
    /// into the agent instruction. Rebuilds the runner only if the effective
    /// instruction or MCP toolset actually changed.
    pub async fn apply_catalog(&mut self, catalog: &CatalogResponse) -> Result<bool, RuntimeError> {
        let mcp_changed = self.mcp.sync_from_catalog(catalog).await.unwrap_or_else(|err| {
            tracing::warn!(%err, "mcp catalog sync failed");
            false
        });
        if let Ok(mut guard) = self.skills.write() {
            *guard = catalog.clone();
        }
        let instruction = format!("{}{}", self.base_instruction, catalog.skill_instruction());
        let instruction_changed = self.config.instruction != instruction;
        if instruction_changed || mcp_changed {
            self.config.instruction = instruction;
            if !self.config.model.is_empty() {
                self.build_runner()?;
            }
            return Ok(true);
        }
        Ok(false)
    }

    pub fn instruction(&self) -> &str {
        &self.config.instruction
    }

    /// Primary model currently synced from the server.
    pub fn model(&self) -> &str {
        &self.config.model
    }

    /// Fetch the server-configured primary chat model and rebuild the runner.
    pub async fn sync_server_model(&mut self) -> Result<String, RuntimeError> {
        let model = match self.control.model().await {
            Ok(resp) => resp.model,
            Err(err) => {
                if let Ok(catalog) = self.control.catalog().await {
                    if let Some(model) = catalog.model.filter(|m| !m.trim().is_empty()) {
                        model
                    } else {
                        return Err(err.into());
                    }
                } else {
                    return Err(err.into());
                }
            }
        };
        let model = model.trim().to_string();
        if model.is_empty() {
            return Err(RuntimeError::ModelNotConfigured);
        }
        if self.config.model != model || self.runner.is_none() {
            self.config.model = model.clone();
            self.build_runner()?;
        }
        Ok(model)
    }

    pub async fn restore_token(&mut self, token: impl Into<String>) -> Result<String, RuntimeError> {
        self.control = Arc::new(ControlPlane::new(&self.config.control_url)?.with_token(token));
        let model = self.sync_server_model().await?;
        if let Ok(catalog) = self.control.catalog().await {
            self.apply_catalog(&catalog).await?;
        }
        Ok(model)
    }

    pub fn logout(&mut self) {
        self.control = Arc::new(
            ControlPlane::new(&self.config.control_url).expect("valid control URL"),
        );
        self.config.model.clear();
        self.config.instruction = self.base_instruction.clone();
        if let Ok(mut guard) = self.skills.write() {
            *guard = CatalogResponse::empty();
        }
        self.plans.reset();
        self.runner = None;
    }

    /// Switch the local desktop sandbox strictness without dropping the session.
    pub fn set_sandbox_mode(&mut self, mode: SandboxMode) -> Result<(), RuntimeError> {
        if self.config.sandbox_mode == mode {
            return Ok(());
        }
        self.config.sandbox_mode = mode;
        self.sandbox.set_mode(mode);
        if !self.config.model.is_empty() {
            self.build_runner()?;
        }
        Ok(())
    }

    pub fn sandbox_mode(&self) -> SandboxMode {
        self.config.sandbox_mode
    }

    pub fn hooks(&self) -> &Arc<HookRegistry> {
        &self.hooks
    }

    pub fn plans(&self) -> &Arc<PlanStore> {
        &self.plans
    }

    /// Switch the sandbox root used by local tools without dropping the session.
    pub fn set_workspace(&mut self, workspace: PathBuf) -> Result<(), RuntimeError> {
        if !workspace.is_dir() {
            return Err(RuntimeError::WorkspaceInvalid(format!(
                "目录不存在：{}",
                workspace.display()
            )));
        }
        if self.config.workspace == workspace {
            return Ok(());
        }
        self.config.workspace = workspace.clone();
        self.plans.reset();
        self.handoff = Arc::new(HandoffStore::new(workspace.clone(), self.events.clone()));
        self.sandbox = LocalSandbox::new(workspace, self.config.sandbox_mode)
            .with_events(self.events.clone());
        if !self.config.model.is_empty() {
            self.build_runner()?;
        }
        Ok(())
    }

    fn build_runner(&mut self) -> Result<(), RuntimeError> {
        if self.config.model.trim().is_empty() {
            return Err(RuntimeError::ModelNotConfigured);
        }
        std::fs::create_dir_all(&self.config.workspace).ok();

        let api_key = if self.config.api_key.is_empty() {
            self.control.token().unwrap_or_else(|| "desktop-client".into())
        } else {
            self.config.api_key.clone()
        };
        let model = Arc::new(OpenAIClient::compatible(
            api_key,
            &self.config.model_base_url,
            &self.config.model,
        )?);
        self.model_client = Some(model.clone());

        let sandbox = LocalSandbox::new(
            self.config.workspace.clone(),
            self.config.sandbox_mode,
        )
        .with_events(self.events.clone());
        self.sandbox = sandbox.clone();
        self.hooks = Arc::new(HookRegistry::load_sync(
            &self.config.workspace,
            sandbox.clone(),
            self.events.clone(),
        ));
        self.handoff = Arc::new(HandoffStore::new(
            self.config.workspace.clone(),
            self.events.clone(),
        ));

        let mut tools: Vec<Arc<dyn Tool>> = local_tools(sandbox.clone());
        tools.extend(cloud_tools(self.control.clone()));
        tools.extend(skill_tools(self.skills.clone()));
        tools.extend(plan_tools(self.plans.clone()));
        tools.extend(handoff_tools(self.handoff.clone()));
        tools.extend(verify_tools(sandbox.clone(), self.events.clone()));
        let sub_ctx = SubAgentContext {
            model: model.clone(),
            control: self.control.clone(),
            approvals: self.approvals.clone(),
            mcp: self.mcp.clone(),
            skills: self.skills.clone(),
            sandbox: sandbox.clone(),
            hooks: self.hooks.clone(),
            events: self.events.clone(),
        };
        tools.extend(subagent_tools(sub_ctx, self.events.clone()));

        let mut builder = LlmAgentBuilder::new("agenticos")
            .model(model)
            .instruction(self.config.instruction.clone())
            .toolset(self.mcp.manager());
        for tool in tools {
            builder = builder.tool(tool);
        }
        let agent = Arc::new(builder.build()?);

        let policy = Arc::new(HookedToolPolicy::new(
            OnlineToolPolicy::new(self.control.clone()),
            self.hooks.clone(),
        ));
        let run_config = RunConfig::builder()
            .tool_policy(policy)
            .tool_confirmation_handler(self.approvals.clone())
            .build();

        let sessions = Arc::new(InMemorySessionService::new());
        let runner = Runner::builder()
            .app_name("agenticos")
            .agent(agent)
            .session_service(sessions)
            .run_config(run_config)
            .build()?;
        self.runner = Some(Arc::new(runner));
        Ok(())
    }

    async fn ensure_session(
        &self,
        sessions: &std::sync::Arc<dyn adk_session::SessionService>,
        user_id: &str,
        session_id: &str,
    ) -> Result<(), RuntimeError> {
        if sessions
            .create(CreateRequest {
                app_name: "agenticos".into(),
                user_id: user_id.to_string(),
                session_id: Some(session_id.to_string()),
                state: HashMap::new(),
            })
            .await
            .is_err()
        {
            // Session already exists; continue it.
        }
        Ok(())
    }

    /// Prime the in-memory ADK session with recent turns from local SQLite.
    ///
    /// The desktop client stores full conversation history across restarts,
    /// while the ADK session service is in-memory. This replays the tail of
    /// that history once per session so the model remembers earlier turns.
    /// Idempotent: sessions that already carry events are left untouched.
    pub async fn restore_history(
        &self,
        user_id: String,
        session_id: String,
        history: Vec<HistoryTurn>,
    ) -> Result<(), RuntimeError> {
        if history.is_empty() {
            return Ok(());
        }
        let runner = self.runner.as_ref().ok_or(RuntimeError::NotInitialized)?.clone();
        let sessions = runner.session_service();
        self.ensure_session(&sessions, &user_id, &session_id).await?;

        let existing = sessions
            .get(GetRequest {
                app_name: "agenticos".into(),
                user_id: user_id.clone(),
                session_id: session_id.clone(),
                num_recent_events: None,
                after: None,
            })
            .await;
        if let Ok(session) = existing {
            if !session.events().is_empty() {
                return Ok(());
            }
        }

        let resume_brief = self.handoff.resume_context().await;
        if !resume_brief.trim().is_empty() {
            let mut event = Event::new("handoff");
            event.author = "user".into();
            event.llm_response.content = Some(Content::new("user").with_text(resume_brief));
            sessions.append_event(&session_id, event).await?;
        }

        const MAX_TURNS: usize = 24;
        const MAX_CHARS: usize = 24_000;
        let start = history.len().saturating_sub(MAX_TURNS);
        let mut budget = MAX_CHARS;
        for turn in &history[start..] {
            let text = turn.text.trim();
            if text.is_empty() || budget == 0 {
                continue;
            }
            let text: String = text.chars().take(budget).collect();
            budget -= text.chars().count();
            let is_user = turn.role == "user";
            let mut event = Event::new("restore");
            event.author = if is_user { "user".into() } else { "agenticos".into() };
            event.llm_response.content = Some(
                Content::new(if is_user { "user" } else { "model" }).with_text(text),
            );
            sessions.append_event(&session_id, event).await?;
        }
        Ok(())
    }

    /// Submit one user message and stream the resulting Codex-style items.
    pub async fn submit(
        &self,
        user_id: String,
        session_id: String,
        prompt: String,
        out: mpsc::UnboundedSender<CoreEvent>,
    ) -> Result<(), RuntimeError> {
        // Keep the unused sender alive for the whole run: a dropped watch sender
        // is interpreted as cancellation by the event loop.
        let (cancel_tx, cancel_rx) = watch::channel(false);
        self.submit_inner(user_id, session_id, prompt, out, cancel_rx, Some(cancel_tx))
            .await
    }

    /// Same as [`Self::submit`], but the caller retains a watch sender to
    /// abort the run immediately (user stop / logout) instead of waiting for
    /// the next event or the run timeout.
    pub async fn submit_with_cancel(
        &self,
        user_id: String,
        session_id: String,
        prompt: String,
        out: mpsc::UnboundedSender<CoreEvent>,
        cancel: watch::Receiver<bool>,
    ) -> Result<(), RuntimeError> {
        self.submit_inner(user_id, session_id, prompt, out, cancel, None).await
    }

    async fn submit_inner(
        &self,
        user_id: String,
        session_id: String,
        prompt: String,
        out: mpsc::UnboundedSender<CoreEvent>,
        mut cancel: watch::Receiver<bool>,
        keepalive: Option<watch::Sender<bool>>,
    ) -> Result<(), RuntimeError> {
        let runner = self.runner.as_ref().ok_or(RuntimeError::NotInitialized)?.clone();
        let transcript = Arc::new(crate::transcript::TranscriptRecorder::new(
            &self.config.workspace,
            &session_id,
        ));
        let user_message = CoreEvent::UserMessage { text: prompt.clone() };
        transcript.record(&user_message);
        let _ = out.send(user_message);

        let sessions = runner.session_service();
        self.ensure_session(&sessions, &user_id, &session_id).await?;

        let identity = AdkIdentity::new(
            AppName::try_from("agenticos").map_err(|e| RuntimeError::Identity(e.to_string()))?,
            IdentityUserId::try_from(user_id.as_str()).map_err(|e| RuntimeError::Identity(e.to_string()))?,
            IdentitySessionId::try_from(session_id.as_str()).map_err(|e| RuntimeError::Identity(e.to_string()))?,
        );
        let uid = match UserId::new(user_id) {
            Ok(v) => v,
            Err(e) => return Err(RuntimeError::Identity(e.to_string())),
        };
        let sid = match SessionId::new(session_id) {
            Ok(v) => v,
            Err(e) => return Err(RuntimeError::Identity(e.to_string())),
        };
        if let Ok(Some(stats)) = compact_session(
            &sessions,
            &identity,
            DEFAULT_COMPACTION_THRESHOLD_CHARS,
            DEFAULT_KEEP_RECENT_EVENTS,
        ).await {
            let _ = out.send(CoreEvent::ContextCompacted {
                saved_chars: stats.saved_chars,
                removed_events: stats.removed_events,
            });
        }

        let max_steps = self.config.max_steps;
        let max_run_seconds = self.config.max_run_seconds;
        let hooks = self.hooks.clone();
        let plans = self.plans.clone();
        let handoff = self.handoff.clone();
        let run_sessions = sessions.clone();
        let run_identity = identity.clone();
        tokio::spawn(async move {
            let _keepalive = keepalive;
            let mut attempt = 0usize;
            let mut stream = loop {
                match runner.run_with_config(
                    uid.clone(),
                    sid.clone(),
                    user_content(&prompt),
                    None,
                ).await {
                    Ok(stream) => break stream,
                    Err(err) => {
                        attempt += 1;
                        if !should_retry_startup(attempt) || *cancel.borrow() || cancel.changed().await.is_err() {
                            let _ = hooks
                                .run(HookPoint::Stop, "stop", serde_json::json!({ "interrupted": true }))
                                .await;
                            handoff.on_stop(&plans.snapshot()).await;
                            let error = CoreEvent::Error { message: err.to_string() };
                            let completed = CoreEvent::TurnCompleted { interrupted: true };
                            transcript.record(&error);
                            transcript.record(&completed);
                            let _ = out.send(error);
                            let _ = out.send(completed);
                            return;
                        }
                        tokio::select! {
                            _ = tokio::time::sleep(Duration::from_millis(STARTUP_RETRY_DELAY_MS)) => {}
                            changed = cancel.changed() => {
                                if changed.is_err() || *cancel.borrow() {
                                    return;
                                }
                            }
                        }
                    }
                }
            };
            let guard = RunGuard::new(max_steps, max_run_seconds);
            let deadline = guard.deadline();
            let timeout_message = guard.timeout_message();
            let run_out = out.clone();
            let run_hooks = hooks.clone();
            let run_transcript = transcript.clone();
            let run = async move {
                let mut guard = guard;
                let mut projection = ProjectionState::default();
                loop {
                    let item = tokio::select! {
                        biased;
                        changed = cancel.changed() => {
                            if changed.is_err() || *cancel.borrow() {
                                return Ok(());
                            }
                            continue;
                        }
                        _ = tokio::time::sleep_until(deadline.into()), if max_run_seconds > 0 => {
                            return Err(timeout_message);
                        }
                        item = stream.next() => match item {
                            Some(item) => item,
                            None => return Ok(()),
                        },
                    };
                    match item {
                        Ok(event) => {
                            let calls = event
                                .llm_response
                                .content
                                .as_ref()
                                .map(|c| {
                                    c.parts
                                        .iter()
                                        .filter(|p| matches!(p, Part::FunctionCall { .. }))
                                        .count()
                                })
                                .unwrap_or(0);
                            if calls > 0 {
                                if let Some(message) = guard.note_steps(calls) {
                                    return Err(message);
                                }
                            }
                            for core in from_adk_event_stateful(&event, &mut projection) {
                                if let CoreEvent::ToolResult { tool, ok, output, .. } = &core {
                                    let hook_ctx = serde_json::json!({
                                        "tool": tool, "ok": ok, "output": output,
                                    });
                                    let post_hooks = run_hooks.clone();
                                    let tool_name = tool.clone();
                                    tokio::spawn(async move {
                                        let _ = post_hooks
                                            .run(HookPoint::PostToolUse, &tool_name, hook_ctx)
                                            .await;
                                    });
                                }
                                run_transcript.record(&core);
                                if run_out.send(core).is_err() {
                                    return Ok(());
                                }
                            }
                            if let Some(stats) = maybe_compact_after_turn(
                                &run_sessions,
                                &run_identity,
                                &event,
                                DEFAULT_COMPACTION_THRESHOLD_CHARS,
                                DEFAULT_KEEP_RECENT_EVENTS,
                            ).await {
                                let compacted = CoreEvent::ContextCompacted {
                                    saved_chars: stats.saved_chars,
                                    removed_events: stats.removed_events,
                                };
                                run_transcript.record(&compacted);
                                let _ = run_out.send(compacted);
                            }
                        }
                        Err(err) => {
                            return Err(format!("运行失败：{err}"));
                        }
                    }
                }
            };
            let abort = match run.await {
                Ok(()) => None,
                Err(message) => Some(message),
            };
            let _ = hooks
                .run(HookPoint::Stop, "stop", serde_json::json!({ "interrupted": abort.is_some() }))
                .await;
            handoff.on_stop(&plans.snapshot()).await;
            if let Some(message) = abort {
                let error = CoreEvent::Error { message };
                let completed = CoreEvent::TurnCompleted { interrupted: true };
                transcript.record(&error);
                transcript.record(&completed);
                let _ = out.send(error);
                let _ = out.send(completed);
            }
        });
        Ok(())
    }

    pub fn decide(&self, approval_id: &str, decision: ApprovalDecision) -> bool {
        self.approvals.resolve(approval_id, decision)
    }

    pub fn emit(&self, event: CoreEvent) {
        let _ = self.events.send(event);
    }

    pub async fn snapshot_catalog(&mut self) -> Result<Value, RuntimeError> {
        let catalog = self.control.catalog().await?;
        self.apply_catalog(&catalog).await?;
        serde_json::to_value(catalog).map_err(|e| RuntimeError::Control(
            crate::control::ControlError::Config(e.to_string()),
        ))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn startup_retry_is_bounded() {
        assert!(should_retry_startup(1));
        assert!(!should_retry_startup(MAX_STARTUP_ATTEMPTS));
    }

    #[tokio::test]
    async fn restore_history_primes_session_once() {
        let (tx, _rx) = mpsc::unbounded_channel();
        let mut cfg = RuntimeConfig::local("http://127.0.0.1:8001", std::env::temp_dir());
        cfg.model = "test-model".into();
        let mut rt = AgenticosRuntime::new(cfg, tx);
        rt.build_runner().unwrap();
        let uid = "u1".to_string();
        let sid = "s1".to_string();
        let history = vec![
            HistoryTurn { role: "user".into(), text: "hello".into() },
            HistoryTurn { role: "assistant".into(), text: "hi there".into() },
        ];
        rt.restore_history(uid.clone(), sid.clone(), history.clone()).await.unwrap();
        rt.restore_history(uid.clone(), sid.clone(), history).await.unwrap();

        let runner = rt.runner.as_ref().unwrap();
        let session = runner.session_service().get(GetRequest {
            app_name: "agenticos".into(),
            user_id: uid,
            session_id: sid,
            num_recent_events: None,
            after: None,
        }).await.unwrap();
        let events = session.events().all();
        assert_eq!(events.len(), 2);
        assert_eq!(events[0].llm_response.content.as_ref().unwrap().role, "user");
        assert_eq!(events[1].llm_response.content.as_ref().unwrap().role, "model");
    }

    #[tokio::test]
    async fn cancel_aborts_run_without_waiting_for_model() {
        use tokio::io::AsyncReadExt;
        use tokio::net::TcpListener;

        // A hanging model endpoint: without cancellation the run would sit here.
        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            if let Ok((mut socket, _)) = listener.accept().await {
                let mut buf = [0u8; 4096];
                let _ = socket.read(&mut buf).await;
                tokio::time::sleep(std::time::Duration::from_secs(10)).await;
            }
        });

        let (tx, mut rx) = mpsc::unbounded_channel();
        let mut cfg = RuntimeConfig::local(format!("http://{addr}"), std::env::temp_dir());
        cfg.model = "hanging-model".into();
        cfg.max_run_seconds = 0; // disable wall-clock timeout; cancel must do the job
        let mut rt = AgenticosRuntime::new(cfg, tx.clone());
        rt.build_runner().unwrap();

        let (cancel_tx, cancel_rx) = tokio::sync::watch::channel(false);
        rt.submit_with_cancel("u1".into(), "s1".into(), "hello".into(), tx.clone(), cancel_rx)
            .await
            .unwrap();
        assert!(matches!(rx.recv().await, Some(CoreEvent::UserMessage { .. })));
        cancel_tx.send(true).unwrap();
        let next = tokio::time::timeout(std::time::Duration::from_secs(2), rx.recv()).await;
        assert!(matches!(next, Ok(None) | Err(_)), "cancelled run must not emit further events");
    }

    #[tokio::test]
    async fn run_timeout_emits_error_and_interrupted_completion() {
        use tokio::io::AsyncReadExt;
        use tokio::net::TcpListener;

        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            if let Ok((mut socket, _)) = listener.accept().await {
                let mut buf = [0u8; 4096];
                let _ = socket.read(&mut buf).await;
                tokio::time::sleep(std::time::Duration::from_secs(10)).await;
            }
        });

        let (tx, mut rx) = mpsc::unbounded_channel();
        let mut cfg = RuntimeConfig::local(format!("http://{addr}"), std::env::temp_dir());
        cfg.model = "hanging-model".into();
        cfg.max_run_seconds = 1;
        let mut rt = AgenticosRuntime::new(cfg, tx.clone());
        rt.build_runner().unwrap();

        rt.submit("u1".into(), "s1".into(), "hello".into(), tx.clone())
            .await
            .unwrap();
        let mut events = Vec::new();
        let collect = tokio::time::timeout(std::time::Duration::from_secs(4), async {
            while let Some(event) = rx.recv().await {
                let done = matches!(&event, CoreEvent::TurnCompleted { .. });
                events.push(event);
                if done {
                    break;
                }
            }
        })
        .await;
        assert!(collect.is_ok(), "run timeout must close the turn");
        assert!(events.iter().any(|e| matches!(e, CoreEvent::Error { message } if message.contains("超过 1 秒"))));
        assert!(matches!(events.last(), Some(CoreEvent::TurnCompleted { interrupted: true })));
    }
}
