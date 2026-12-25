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
use adk_core::{Content, Event, Part, RetryBudget, RunConfig, SessionId, Tool, UserId};
use adk_core::identity::{AdkIdentity, AppName, SessionId as IdentitySessionId, UserId as IdentityUserId};
use adk_model::{OpenAIClient, RetryConfig};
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
use crate::handoff::{
    HandoffStore, MAX_CHECKPOINT_RESUMES, RunCheckpoint, handoff_tools, resume_prompt_for,
};
use crate::hooks::{HookPoint, HookRegistry, HookedToolPolicy};
use crate::mcp::McpRegistry;
use crate::plan::{PlanStore, plan_tools};
use crate::policy::OnlineToolPolicy;
use crate::recovery::{FailureTracker, tool_error_callback};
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

/// Single-request retry policy: at most one in-place retry per model so a broken
/// primary is handed over to a fallback model quickly instead of stalling on
/// long provider Retry-After backoffs (429/503).
fn model_retry_config() -> RetryConfig {
    RetryConfig {
        enabled: true,
        max_retries: 1,
        initial_delay: Duration::from_millis(200),
        max_delay: Duration::from_secs(1),
        max_server_delay: Duration::from_secs(2),
        backoff_multiplier: 2.0,
    }
}

/// Parse comma/space separated backup model names, deduplicated and trimmed.
pub fn parse_fallback_models(raw: &str) -> Vec<String> {
    let mut out: Vec<String> = Vec::new();
    for part in raw.split([',', ';', '\n']) {
        let name = part.trim();
        if !name.is_empty() && !out.iter().any(|m| m == name) {
            out.push(name.to_string());
        }
    }
    out
}

/// Full failover chain: primary model first, then distinct backup models.
pub fn build_model_chain(primary: &str, fallbacks: &[String]) -> Vec<String> {
    let mut chain = Vec::new();
    let primary = primary.trim();
    if !primary.is_empty() {
        chain.push(primary.to_string());
    }
    for f in fallbacks {
        let f = f.trim();
        if !f.is_empty() && !chain.iter().any(|m| m == f) {
            chain.push(f.to_string());
        }
    }
    chain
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
    /// Backup model names on the same server model endpoint, tried in order
    /// when the primary model is unreachable before any output/tool side effect.
    pub fallback_models: Vec<String>,
}

/// Build an agent runner for any model in the failover chain while reusing the
/// exact same session service, tool policy and tools.
#[derive(Clone)]
pub(crate) struct RunnerFactory {
    pub model_base_url: String,
    pub api_key: String,
    pub instruction: String,
    pub tools: Vec<Arc<dyn Tool>>,
    pub mcp: Arc<McpRegistry>,
    pub run_config: RunConfig,
    pub sessions: Arc<dyn adk_session::SessionService>,
}

impl RunnerFactory {
    pub fn build_for_model(&self, model_name: &str) -> Result<Arc<Runner>, String> {
        let model = Arc::new(
            OpenAIClient::compatible(&self.api_key, &self.model_base_url, model_name)
                .map_err(|e| e.to_string())?
                .with_retry_config(model_retry_config()),
        );
        let mut builder = LlmAgentBuilder::new("agenticos")
            .model(model)
            .instruction(self.instruction.clone())
            .on_tool_error(tool_error_callback(Arc::new(FailureTracker::new())))
            .default_retry_budget(RetryBudget::new(1, Duration::from_millis(300)))
            .toolset(self.mcp.manager());
        for tool in &self.tools {
            builder = builder.tool(tool.clone());
        }
        let agent = Arc::new(builder.build().map_err(|e| e.to_string())?);
        let runner = Runner::builder()
            .app_name("agenticos")
            .agent(agent)
            .session_service(self.sessions.clone())
            .run_config(self.run_config.clone())
            .build()
            .map_err(|e| e.to_string())?;
        Ok(Arc::new(runner))
    }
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
            instruction: format!(
                "You are the AgenticOS desktop agent. Work in the user's local workspace. \
                 Every tool call is authorized online by the AgenticOS server; if a call is denied, \
                 explain the missing permission and do not try to bypass it.{}\
                 Personal search: when the user asks about their own previously visited, saved or indexed pages \
                 ('我之前看过/收藏过的...'), call nogon_search (and nogon_get_preview for full text). It queries ONLY \
                 this user's own server-side personal index. When the user asks to remember/save a page or note, \
                 call nogon_add to write it into that same personal index (private to this user, never public).\n",
                crate::browser::BROWSER_INSTRUCTION
            ),
            max_steps: crate::guard::DEFAULT_MAX_STEPS,
            max_run_seconds: crate::guard::DEFAULT_MAX_RUN_SECONDS,
            sandbox_mode: SandboxMode::Standard,
            fallback_models: parse_fallback_models(
                &std::env::var("AGENTICOS_FALLBACK_MODELS").unwrap_or_default(),
            ),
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
    #[error("checkpoint error: {0}")]
    Checkpoint(String),
}

enum RunFinish {
    Completed,
    Cancelled { notify: bool },
    Failed(String),
}

pub struct AgenticosRuntime {
    config: RuntimeConfig,
    base_instruction: String,
    control: Arc<ControlPlane>,
    approvals: Arc<ApprovalBridge>,
    mcp: Arc<McpRegistry>,
    /// Live catalog snapshot backing the on-demand `load_skill` tool.
    skills: Arc<RwLock<CatalogResponse>>,
    cloud_catalog: Arc<RwLock<CatalogResponse>>,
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
    browser: crate::browser::BrowserManager,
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
        let cloud_catalog = Arc::new(RwLock::new(CatalogResponse::empty()));
        let sandbox = LocalSandbox::new(config.workspace.clone(), config.sandbox_mode)
            .with_events(events.clone());
        let hooks = Arc::new(HookRegistry::empty(sandbox.clone(), events.clone()));
        let plans = Arc::new(PlanStore::new(events.clone()));
        let handoff = Arc::new(HandoffStore::new(config.workspace.clone(), events.clone()));
        let browser = crate::browser::BrowserManager::new(false);
        browser.set_event_sender(events.clone());
        Self {
            config, base_instruction, control, approvals, mcp, skills, cloud_catalog,
            sandbox, hooks, plans, handoff, model_client: None, browser, runner: None, events,
        }
    }

    /// Ordered model candidates: primary first, then configured backups.
    pub fn model_chain(&self) -> Vec<String> {
        build_model_chain(&self.config.model, &self.config.fallback_models)
    }

    /// Re-scan local `~/.agents/skills` and `<workspace>/.agents/skills` and refresh
    /// both `load_skill` and Level-1 system instructions. Rebuilds runner only when
    /// the effective skill instruction changed.
    pub fn sync_local_skills(&mut self) -> Result<bool, RuntimeError> {
        let cloud = self.cloud_catalog.read().map(|c| c.clone()).unwrap_or_else(|_| CatalogResponse::empty());
        let merged = crate::skill_forge::merge_local_skills(cloud, &self.config.workspace);
        if let Ok(mut guard) = self.skills.write() {
            *guard = merged.clone();
        }
        let target_instruction = format!("{}{}", self.base_instruction, merged.skill_instruction());
        if self.config.instruction == target_instruction {
            return Ok(false);
        }
        self.config.instruction = target_instruction;
        if !self.config.model.is_empty() && self.runner.is_some() {
            self.build_runner()?;
        }
        Ok(true)
    }

    pub async fn save_and_activate_skill(
        &mut self,
        scope: crate::skill_forge::SkillScope,
        name: &str,
        description: &str,
        body: &str,
    ) -> Result<crate::skill_forge::PublishSkillOutcome, String> {
        let outcome = crate::skill_forge::publish_and_activate_skill(
            &self.control,
            &self.config.workspace.clone(),
            &self.cloud_catalog,
            &self.skills,
            scope,
            name,
            description,
            body,
        )
        .await?;
        // Update Level-1 metadata in the system instruction for subsequent turns.
        let _ = self.sync_local_skills();
        Ok(outcome)
    }

    pub fn browser_manager(&self) -> crate::browser::BrowserManager {
        self.browser.clone()
    }

    pub fn fallback_models(&self) -> &[String] {
        &self.config.fallback_models
    }

    pub fn set_fallback_models(&mut self, models: Vec<String>) {
        self.config.fallback_models = build_model_chain("", &models);
    }

    pub fn control(&self) -> &Arc<ControlPlane> {
        &self.control
    }

    /// Set an already-obtained access token locally without a network round-trip.
    pub fn set_auth_token(&mut self, token: &str) {
        if let Ok(plane) = ControlPlane::new(&self.config.control_url) {
            self.control = Arc::new(plane.with_token(token));
        }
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
        if let Ok(mut guard) = self.cloud_catalog.write() {
            *guard = catalog.clone();
        }
        let merged = crate::skill_forge::merge_local_skills(catalog.clone(), &self.config.workspace);
        if let Ok(mut guard) = self.skills.write() {
            *guard = merged.clone();
        }
        let instruction = format!("{}{}", self.base_instruction, merged.skill_instruction());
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

    pub(crate) fn build_runner(&mut self) -> Result<(), RuntimeError> {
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
        )?.with_retry_config(model_retry_config()));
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
        tools.extend(crate::nogon::nogon_tools(self.control.clone()));
        tools.extend(skill_tools(self.skills.clone()));
        tools.extend(crate::skill_forge::skill_forge_tools(
            self.config.workspace.clone(), self.control.clone(), self.cloud_catalog.clone(), self.skills.clone(),
        ));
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
        tools.extend(crate::browser::browser_tools(self.browser.clone(), self.config.workspace.clone()));

        let mut builder = LlmAgentBuilder::new("agenticos")
            .model(model)
            .instruction(self.config.instruction.clone())
            .on_tool_error(tool_error_callback(Arc::new(FailureTracker::new())))
            .default_retry_budget(RetryBudget::new(1, Duration::from_millis(300)))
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

    /// Snapshot a factory from the current runtime so a run can switch to a
    /// backup model mid-flight without losing session history or policy.
    pub(crate) fn runner_factory(&self, sessions: Arc<dyn adk_session::SessionService>) -> Result<RunnerFactory, RuntimeError> {
        let runner = self.runner.as_ref().ok_or(RuntimeError::NotInitialized)?;
        let _ = runner;
        let api_key = if self.config.api_key.is_empty() {
            self.control.token().unwrap_or_else(|| "desktop-client".into())
        } else {
            self.config.api_key.clone()
        };
        let policy = Arc::new(HookedToolPolicy::new(
            OnlineToolPolicy::new(self.control.clone()),
            self.hooks.clone(),
        ));
        let run_config = RunConfig::builder()
            .tool_policy(policy)
            .tool_confirmation_handler(self.approvals.clone())
            .build();
        let sandbox = self.sandbox.clone();
        let mut tools: Vec<Arc<dyn Tool>> = local_tools(sandbox.clone());
        tools.extend(cloud_tools(self.control.clone()));
        tools.extend(crate::nogon::nogon_tools(self.control.clone()));
        tools.extend(skill_tools(self.skills.clone()));
        tools.extend(crate::skill_forge::skill_forge_tools(
            self.config.workspace.clone(), self.control.clone(), self.cloud_catalog.clone(), self.skills.clone(),
        ));
        tools.extend(plan_tools(self.plans.clone()));
        tools.extend(handoff_tools(self.handoff.clone()));
        tools.extend(verify_tools(sandbox.clone(), self.events.clone()));
        if let Some(model_client) = &self.model_client {
            tools.extend(subagent_tools(SubAgentContext {
                model: model_client.clone(),
                control: self.control.clone(),
                approvals: self.approvals.clone(),
                mcp: self.mcp.clone(),
                skills: self.skills.clone(),
                sandbox: sandbox.clone(),
                hooks: self.hooks.clone(),
                events: self.events.clone(),
            }, self.events.clone()));
        }
        tools.extend(crate::browser::browser_tools(self.browser.clone(), self.config.workspace.clone()));
        Ok(RunnerFactory {
            model_base_url: self.config.model_base_url.clone(),
            api_key,
            instruction: self.config.instruction.clone(),
            tools,
            mcp: self.mcp.clone(),
            run_config,
            sessions,
        })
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
        self.submit_inner(user_id, session_id, prompt, None, out, cancel_rx, Some(cancel_tx))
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
        self.submit_inner(user_id, session_id, prompt, None, out, cancel, None).await
    }

    /// Resume an interrupted task from its persisted checkpoint on disk.
    /// Safe across process restarts; bounded by `MAX_CHECKPOINT_RESUMES`.
    pub async fn resume_checkpoint(
        &self,
        user_id: String,
        session_id: String,
        out: mpsc::UnboundedSender<CoreEvent>,
        cancel: watch::Receiver<bool>,
    ) -> Result<(), RuntimeError> {
        let Some(mut cp) = self.handoff.read_checkpoint(&session_id) else {
            return Err(RuntimeError::Checkpoint("当前会话没有可续跑的中断检查点".into()));
        };
        if cp.resume_count >= MAX_CHECKPOINT_RESUMES {
            return Err(RuntimeError::Checkpoint(format!(
                "该任务已续跑 {} 次仍未完成，请先查看进度文件或调整要求",
                cp.resume_count
            )));
        }
        cp.resume_count += 1;
        cp.updated_at_ms = crate::transcript::now_ms();
        let _ = self.handoff.write_checkpoint(&cp);
        let prompt = resume_prompt_for(&cp);
        let origin = cp.prompt.clone();
        self.submit_inner(user_id, session_id, prompt, Some(origin), out, cancel, None)
            .await
    }

    pub fn has_checkpoint(&self, session_id: &str) -> bool {
        self.handoff.read_checkpoint(session_id).is_some()
    }

    #[allow(clippy::too_many_arguments)]
    async fn submit_inner(
        &self,
        user_id: String,
        session_id: String,
        prompt: String,
        origin_prompt: Option<String>,
        out: mpsc::UnboundedSender<CoreEvent>,
        mut cancel: watch::Receiver<bool>,
        keepalive: Option<watch::Sender<bool>>,
    ) -> Result<(), RuntimeError> {
        let default_runner = self.runner.as_ref().ok_or(RuntimeError::NotInitialized)?.clone();
        let sessions = default_runner.session_service().clone();
        self.ensure_session(&sessions, &user_id, &session_id).await?;
        let factory = self.runner_factory(sessions.clone())?;
        let model_chain = self.model_chain();
        if model_chain.is_empty() {
            return Err(RuntimeError::ModelNotConfigured);
        }

        let transcript = Arc::new(crate::transcript::TranscriptRecorder::new(
            &self.config.workspace,
            &session_id,
        ));
        let user_message = CoreEvent::UserMessage { text: prompt.clone() };
        transcript.record(&user_message);
        let _ = out.send(user_message);

        let identity = AdkIdentity::new(
            AppName::try_from("agenticos").map_err(|e| RuntimeError::Identity(e.to_string()))?,
            IdentityUserId::try_from(user_id.as_str()).map_err(|e| RuntimeError::Identity(e.to_string()))?,
            IdentitySessionId::try_from(session_id.as_str()).map_err(|e| RuntimeError::Identity(e.to_string()))?,
        );
        let uid = match UserId::new(user_id) {
            Ok(v) => v,
            Err(e) => return Err(RuntimeError::Identity(e.to_string())),
        };
        let sid = match SessionId::new(session_id.clone()) {
            Ok(v) => v,
            Err(e) => return Err(RuntimeError::Identity(e.to_string())),
        };
        if let Ok(Some(stats)) = compact_session(
            &sessions,
            &identity,
            DEFAULT_COMPACTION_THRESHOLD_CHARS,
            DEFAULT_KEEP_RECENT_EVENTS,
        ).await {
            let compacted = CoreEvent::ContextCompacted {
                saved_chars: stats.saved_chars,
                removed_events: stats.removed_events,
            };
            transcript.record(&compacted);
            let _ = out.send(compacted);
        }

        let max_steps = self.config.max_steps;
        let max_run_seconds = self.config.max_run_seconds;
        let hooks = self.hooks.clone();
        let plans = self.plans.clone();
        let handoff = self.handoff.clone();
        let origin_goal = origin_prompt.unwrap_or_else(|| prompt.clone());
        tokio::spawn(async move {
            let _keepalive = keepalive;
            let run_out = out.clone();
            let run_transcript = transcript.clone();
            let emit = |ev: CoreEvent| {
                run_transcript.record(&ev);
                run_out.send(ev)
            };
            let save_checkpoint = |reason: &str| {
                let previous = handoff.read_checkpoint(&session_id);
                let remaining = plans.snapshot().into_iter()
                    .filter(|s| s.status != "done")
                    .map(|s| s.step)
                    .collect();
                handoff.write_checkpoint(&RunCheckpoint {
                    session_id: session_id.clone(),
                    prompt: origin_goal.clone(),
                    remaining_steps: remaining,
                    reason: reason.to_string(),
                    updated_at_ms: crate::transcript::now_ms(),
                    resume_count: previous.map(|p| p.resume_count).unwrap_or(0),
                });
            };

            let mut guard = RunGuard::new(max_steps, max_run_seconds);
            let deadline = guard.deadline();
            let timeout_message = guard.timeout_message();
            let mut model_idx = 0usize;
            let mut current_runner = match factory.build_for_model(&model_chain[0]) {
                Ok(r) => r,
                Err(e) => {
                    let _ = hooks.run(HookPoint::Stop, "stop", serde_json::json!({ "interrupted": true })).await;
                    let _ = emit(CoreEvent::Error { message: format!("构建模型客户端失败：{e}") });
                    let _ = emit(CoreEvent::TurnCompleted { interrupted: true });
                    return;
                }
            };
            let mut input = prompt.clone();
            let mut projection = ProjectionState::default();
            let mut emitted_user_visible = false;

            let finish: RunFinish = 'model_loop: loop {
                let mut stream = None;
                let mut attempt = 0usize;
                while stream.is_none() {
                    if *cancel.borrow() {
                        break 'model_loop RunFinish::Cancelled { notify: true };
                    }
                    match current_runner.run_with_config(
                        uid.clone(),
                        sid.clone(),
                        user_content(&input),
                        None,
                    ).await {
                        Ok(s) => stream = Some(s),
                        Err(err) => {
                            attempt += 1;
                            if should_retry_startup(attempt) && !*cancel.borrow() {
                                tokio::select! {
                                    _ = tokio::time::sleep(Duration::from_millis(STARTUP_RETRY_DELAY_MS)) => {}
                                    changed = cancel.changed() => {
                                        if changed.is_err() || *cancel.borrow() {
                                            break 'model_loop RunFinish::Cancelled { notify: true };
                                        }
                                    }
                                }
                                continue;
                            }
                            // Startup failed repeatedly: move to the next backup model.
                            if model_idx + 1 < model_chain.len() {
                                let prev = model_chain[model_idx].clone();
                                model_idx += 1;
                                let next = model_chain[model_idx].clone();
                                let reason = format!("模型 {prev} 启动失败（{err}），已切换至 {next}");
                                match factory.build_for_model(&next) {
                                    Ok(r) => current_runner = r,
                                    Err(_) => continue,
                                }
                                input = format!(
                                    "[自动切换至备用模型] 上一模型暂时不可用。请完成以下任务：{origin_goal}"
                                );
                                attempt = 0;
                                let _ = emit(CoreEvent::ModelSwitched { from: prev, to: next, reason });
                                continue;
                            }
                            break 'model_loop RunFinish::Failed(format!(
                                "模型 {} 暂时不可用：{err}",
                                model_chain[model_idx]
                            ));
                        }
                    }
                }
                let mut stream = stream.unwrap();
                loop {
                    let item = tokio::select! {
                        biased;
                        changed = cancel.changed() => {
                            if changed.is_err() || *cancel.borrow() {
                                break 'model_loop RunFinish::Cancelled { notify: true };
                            }
                            continue;
                        }
                        _ = tokio::time::sleep_until(deadline.into()), if max_run_seconds > 0 => {
                            break 'model_loop RunFinish::Failed(timeout_message.clone());
                        }
                        item = stream.next() => match item {
                            Some(item) => item,
                            None => break 'model_loop RunFinish::Completed,
                        },
                    };
                    match item {
                        Ok(event) => {
                            let calls = event
                                .llm_response
                                .content
                                .as_ref()
                                .map(|c| c.parts.iter().filter(|p| matches!(p, Part::FunctionCall { .. })).count())
                                .unwrap_or(0);
                            if calls > 0 {
                                if let Some(message) = guard.note_steps(calls) {
                                    break 'model_loop RunFinish::Failed(message);
                                }
                            }
                            let cores = from_adk_event_stateful(&event, &mut projection);
                            let turn_done_ok = cores.iter().any(|c| matches!(c, CoreEvent::TurnCompleted { interrupted: false }));
                            for core in cores {
                                if let CoreEvent::ToolResult { tool, ok, output, .. } = &core {
                                    let hook_ctx = serde_json::json!({
                                        "tool": tool, "ok": ok, "output": output,
                                    });
                                    let post_hooks = hooks.clone();
                                    let tool_name = tool.clone();
                                    tokio::spawn(async move {
                                        let _ = post_hooks
                                            .run(HookPoint::PostToolUse, &tool_name, hook_ctx)
                                            .await;
                                    });
                                }
                                let visible = matches!(core, CoreEvent::TextDelta { .. } | CoreEvent::ToolCall { .. });
                                if emit(core).is_err() {
                                    break 'model_loop RunFinish::Cancelled { notify: false };
                                }
                                if visible {
                                    emitted_user_visible = true;
                                }
                            }
                            if turn_done_ok {
                                break 'model_loop RunFinish::Completed;
                            }
                            if let Some(stats) = maybe_compact_after_turn(
                                &sessions,
                                &identity,
                                &event,
                                DEFAULT_COMPACTION_THRESHOLD_CHARS,
                                DEFAULT_KEEP_RECENT_EVENTS,
                            ).await {
                                let _ = emit(CoreEvent::ContextCompacted {
                                    saved_chars: stats.saved_chars,
                                    removed_events: stats.removed_events,
                                });
                            }
                        }
                        Err(err) => {
                            // Only fail over when nothing has been sent to the user yet,
                            // so a mid-stream switch never duplicates text or tool effects.
                            if !emitted_user_visible && model_idx + 1 < model_chain.len() && !*cancel.borrow() {
                                let prev = model_chain[model_idx].clone();
                                model_idx += 1;
                                let next = model_chain[model_idx].clone();
                                let reason = format!("模型 {prev} 请求失败（{err}），已自动切换至 {next}");
                                match factory.build_for_model(&next) {
                                    Ok(r) => {
                                        current_runner = r;
                                        projection = ProjectionState::default();
                                        input = format!(
                                            "[自动切换至备用模型] 主模型请求失败。请继续完成以下原始任务：{origin_goal}"
                                        );
                                        let _ = emit(CoreEvent::ModelSwitched { from: prev, to: next, reason });
                                        continue 'model_loop;
                                    }
                                    Err(_) => {}
                                }
                            }
                            break 'model_loop RunFinish::Failed(format!("运行失败：{err}"));
                        }
                    }
                }
            };

            let interrupted = !matches!(finish, RunFinish::Completed);
            let _ = hooks.run(HookPoint::Stop, "stop", serde_json::json!({ "interrupted": interrupted })).await;
            handoff.on_stop(&plans.snapshot()).await;
            match finish {
                RunFinish::Completed => {
                    handoff.clear_checkpoint(&session_id);
                }
                RunFinish::Cancelled { notify } => {
                    save_checkpoint("用户主动停止");
                    if notify {
                        let _ = emit(CoreEvent::TurnCompleted { interrupted: true });
                    }
                }
                RunFinish::Failed(message) => {
                    save_checkpoint(&message);
                    let _ = emit(CoreEvent::Error { message });
                    let _ = emit(CoreEvent::TurnCompleted { interrupted: true });
                }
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
        assert!(
            matches!(next, Ok(Some(CoreEvent::TurnCompleted { interrupted: true })) | Ok(None) | Err(_)),
            "cancelled run must close the turn without hanging or emitting content"
        );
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

    #[tokio::test]
    async fn tool_failure_self_recovery_feeds_hint_back_to_model() {
        use crate::testkit::{MockReply, runtime_for_mock, start_mock_model};

        let mock = start_mock_model(vec![
            MockReply::ToolCall { name: "read_file".into(), args: serde_json::json!({ "path": "missing.txt" }) },
            MockReply::ToolCall { name: "read_file".into(), args: serde_json::json!({ "path": "hello.txt" }) },
            MockReply::Text("已找到 hello.txt 的内容。".into()),
        ]).await;
        let ws = std::env::temp_dir().join(format!("agenticos-recovery-{}", crate::transcript::now_ms()));
        std::fs::create_dir_all(&ws).unwrap();
        std::fs::write(ws.join("hello.txt"), "存在的内容-4242").unwrap();
        let (rt, _rx) = runtime_for_mock(&mock, "mock-primary", ws.clone()).await;
        let (collect_tx, mut collect_rx) = mpsc::unbounded_channel();
        let rt_submit = rt.submit("u1".into(), "s-recover-e2e".into(), "读一下 missing.txt".into(), collect_tx).await;
        assert!(rt_submit.is_ok());
        let mut events = Vec::new();
        let collect = tokio::time::timeout(std::time::Duration::from_secs(15), async {
            while let Some(event) = collect_rx.recv().await {
                let done = matches!(&event, CoreEvent::TurnCompleted { .. });
                events.push(event);
                if done { break; }
            }
        }).await;
        assert!(collect.is_ok(), "self-recovery run must finish");

        let reqs = mock.requests.lock().unwrap();
        assert!(reqs.len() >= 3, "model must be called again after each tool result");
        let second = serde_json::to_string(&reqs[1]).unwrap();
        assert!(second.contains("not_found"), "model must see error_kind: {second}");
        assert!(second.contains("hint"), "model must see recovery hint");

        let failed_tool_result = events.iter().any(|e| matches!(e, CoreEvent::ToolResult { ok: false, .. }));
        assert!(failed_tool_result, "UI must see ToolResult ok=false");
        let recovered_tool_result = events.iter().any(|e| matches!(e, CoreEvent::ToolResult { ok: true, output, .. } if output.contains("存在的内容-4242")));
        assert!(recovered_tool_result, "model must succeed on the corrected call");
        let _ = std::fs::remove_dir_all(&ws);
    }

    #[tokio::test]
    async fn interrupted_run_writes_checkpoint_and_resume_completes() {
        use crate::testkit::{MockReply, runtime_for_mock, start_mock_model};

        let mock = start_mock_model(vec![
            MockReply::Status(503, "upstream overloaded".into()),
            MockReply::Status(503, "upstream overloaded".into()),
            MockReply::Text("续跑后已完成任务-7788".into()),
        ]).await;
        let ws = std::env::temp_dir().join(format!("agenticos-cp-e2e-{}", crate::transcript::now_ms()));
        std::fs::create_dir_all(&ws).unwrap();
        let (rt, _rx) = runtime_for_mock(&mock, "mock-primary", ws.clone()).await;

        let (tx1, mut rx1) = mpsc::unbounded_channel();
        rt.submit("u1".into(), "s-cp".into(), "写一份报告".into(), tx1).await.unwrap();
        let first = tokio::time::timeout(std::time::Duration::from_secs(10), async {
            let mut all = Vec::new();
            while let Some(ev) = rx1.recv().await {
                let done = matches!(ev, CoreEvent::TurnCompleted { .. });
                all.push(ev);
                if done { break; }
            }
            all
        }).await.expect("first run must finish with interruption");
        assert!(matches!(first.last(), Some(CoreEvent::TurnCompleted { interrupted: true })), "{first:?}");
        assert!(rt.has_checkpoint("s-cp"), "interrupted run must persist a checkpoint");

        // Resume from the checkpoint in a brand-new turn.
        let (cancel_tx, cancel_rx) = watch::channel(false);
        let (tx2, mut rx2) = mpsc::unbounded_channel();
        rt.resume_checkpoint("u1".into(), "s-cp".into(), tx2, cancel_rx).await.unwrap();
        let second = tokio::time::timeout(std::time::Duration::from_secs(10), async {
            let mut all = Vec::new();
            while let Some(ev) = rx2.recv().await {
                let done = matches!(ev, CoreEvent::TurnCompleted { .. });
                all.push(ev);
                if done { break; }
            }
            all
        }).await.expect("resume run must finish");
        drop(cancel_tx);
        assert!(matches!(second.last(), Some(CoreEvent::TurnCompleted { interrupted: false })), "{second:?}");
        assert!(!rt.has_checkpoint("s-cp"), "completed resume must clear checkpoint");
        assert!(second.iter().any(|e| matches!(e, CoreEvent::TextDelta { text } if text.contains("续跑后已完成任务-7788"))));
        let _ = std::fs::remove_dir_all(&ws);
    }

    #[tokio::test]
    async fn primary_503_fails_over_to_backup_model_without_losing_session() {
        use crate::testkit::{MockReply, runtime_for_mock, start_mock_model};

        let mock = start_mock_model(vec![
            MockReply::Status(503, "primary down".into()),
            MockReply::Status(503, "primary down".into()),
            MockReply::Text("备用模型已接手-9900".into()),
        ]).await;
        let ws = std::env::temp_dir().join(format!("agenticos-fb-{}", crate::transcript::now_ms()));
        std::fs::create_dir_all(&ws).unwrap();
        let (mut rt, _rx) = runtime_for_mock(&mock, "mock-primary", ws.clone()).await;
        rt.set_fallback_models(vec!["mock-backup".into(), "mock-primary".into()]);

        let (tx, mut rx) = mpsc::unbounded_channel();
        rt.submit("u1".into(), "s-fb".into(), "你好".into(), tx).await.unwrap();
        let events = tokio::time::timeout(std::time::Duration::from_secs(10), async {
            let mut all = Vec::new();
            while let Some(ev) = rx.recv().await {
                let done = matches!(ev, CoreEvent::TurnCompleted { .. });
                all.push(ev);
                if done { break; }
            }
            all
        }).await.expect("failover run must finish");

        assert!(events.iter().any(|e| matches!(e, CoreEvent::ModelSwitched { from, to, .. } if from == "mock-primary" && to == "mock-backup")), "{events:?}");
        assert!(events.iter().any(|e| matches!(e, CoreEvent::TextDelta { text } if text.contains("备用模型已接手-9900"))));
        assert!(matches!(events.last(), Some(CoreEvent::TurnCompleted { interrupted: false })));
        {
            let reqs = mock.requests.lock().unwrap();
            assert_eq!(reqs[0]["model"], "mock-primary");
            assert_eq!(reqs[2]["model"], "mock-backup");
            // Session history must survive the model switch: the new model sees the original user prompt.
            let body2 = serde_json::to_string(&reqs[2]).unwrap();
            assert!(body2.contains("你好"), "session history lost across fallback: {body2}");
        }
        assert!(!rt.has_checkpoint("s-fb"));
        let _ = std::fs::remove_dir_all(&ws);
    }

    #[test]
    fn model_chain_dedupes_and_orders_primary_first() {
        assert_eq!(
            build_model_chain("m1", &["m2".into(), "m1".into(), " m3 ".into(), "".into()]),
            vec!["m1", "m2", "m3"]
        );
        assert_eq!(parse_fallback_models("a, b, a\n c"), vec!["a", "b", "c"]);
    }
}
