//! Local Agent runtime: ADK-Rust 3.0 assembled under the online control plane.
//!
//! One `AgenticosRuntime` serves one signed-in user on one machine. Completions
//! stream through the AgenticOS control plane's direct model endpoint, which
//! always uses the server's configured primary chat model and full quota/pool;
//! every tool call is authorized online before execution.

use std::collections::HashMap;
use std::path::PathBuf;
use std::sync::Arc;

use adk_agent::LlmAgentBuilder;
use adk_core::{RunConfig, SessionId, Tool, UserId};
use adk_model::OpenAIClient;
use adk_runner::Runner;
use adk_session::{CreateRequest, InMemorySessionService};
use futures::StreamExt;
use serde_json::Value;
use tokio::sync::mpsc;

use crate::approval::{ApprovalBridge, ApprovalDecision};
use crate::control::{AuthResponse, ControlPlane};
use crate::events::{CoreEvent, from_adk_event, user_content};
use crate::mcp::McpRegistry;
use crate::policy::OnlineToolPolicy;
use crate::tools::{cloud_tools, local_tools};

#[derive(Debug, Clone)]
pub struct RuntimeConfig {
    pub control_url: String,
    pub model_base_url: String,
    pub model: String,
    pub api_key: String,
    pub workspace: PathBuf,
    pub instruction: String,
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
}

pub struct AgenticosRuntime {
    config: RuntimeConfig,
    control: Arc<ControlPlane>,
    approvals: Arc<ApprovalBridge>,
    mcp: Arc<McpRegistry>,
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
        Self { config, control, approvals, mcp, runner: None, events }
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
            if let Err(err) = self.mcp.sync_from_catalog(&catalog).await {
                tracing::warn!(%err, "mcp catalog sync failed");
            }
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
            if let Err(err) = self.mcp.sync_from_catalog(&catalog).await {
                tracing::warn!(%err, "mcp catalog sync failed");
            }
        }
        Ok(auth)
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
        self.sync_server_model().await
    }

    pub fn logout(&mut self) {
        self.control = Arc::new(
            ControlPlane::new(&self.config.control_url).expect("valid control URL"),
        );
        self.config.model.clear();
        self.runner = None;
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

        let mut tools: Vec<Arc<dyn Tool>> = local_tools(self.config.workspace.clone());
        tools.extend(cloud_tools(self.control.clone()));

        let mut builder = LlmAgentBuilder::new("agenticos")
            .model(model)
            .instruction(self.config.instruction.clone())
            .toolset(self.mcp.manager());
        for tool in tools {
            builder = builder.tool(tool);
        }
        let agent = Arc::new(builder.build()?);

        let policy = Arc::new(OnlineToolPolicy::new(self.control.clone()));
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

    /// Submit one user message and stream the resulting Codex-style items.
    pub async fn submit(
        &self,
        user_id: String,
        session_id: String,
        prompt: String,
        out: mpsc::UnboundedSender<CoreEvent>,
    ) -> Result<(), RuntimeError> {
        let runner = self.runner.as_ref().ok_or(RuntimeError::NotInitialized)?.clone();
        let _ = out.send(CoreEvent::UserMessage { text: prompt.clone() });

        let sessions = runner.session_service();
        if sessions
            .create(CreateRequest {
                app_name: "agenticos".into(),
                user_id: user_id.clone(),
                session_id: Some(session_id.clone()),
                state: HashMap::new(),
            })
            .await
            .is_err()
        {
            // Session already exists; continue it.
        }

        let uid = match UserId::new(user_id) {
            Ok(v) => v,
            Err(e) => return Err(RuntimeError::Identity(e.to_string())),
        };
        let sid = match SessionId::new(session_id) {
            Ok(v) => v,
            Err(e) => return Err(RuntimeError::Identity(e.to_string())),
        };

        tokio::spawn(async move {
            match runner.run_with_config(
                uid,
                sid,
                user_content(&prompt),
                None,
            ).await {
                Ok(mut stream) => {
                    while let Some(item) = stream.next().await {
                        match item {
                            Ok(event) => {
                                for core in from_adk_event(&event) {
                                    if out.send(core).is_err() {
                                        return;
                                    }
                                }
                            }
                            Err(err) => {
                                let _ = out.send(CoreEvent::Error { message: err.to_string() });
                                break;
                            }
                        }
                    }
                }
                Err(err) => {
                    let _ = out.send(CoreEvent::Error { message: err.to_string() });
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

    pub async fn snapshot_catalog(&self) -> Result<Value, RuntimeError> {
        let catalog = self.control.catalog().await?;
        self.mcp.sync_from_catalog(&catalog).await.ok();
        serde_json::to_value(catalog).map_err(|e| RuntimeError::Control(
            crate::control::ControlError::Config(e.to_string()),
        ))
    }
}
