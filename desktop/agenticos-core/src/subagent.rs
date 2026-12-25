//! Local sub-agent delegation for the desktop harness.
//!
//! A sub-agent is a separate ADK-Rust runner with its own in-memory session,
//! restricted toolset and a tighter step/time budget, executing entirely on
//! this machine. It shares the parent's model client, online authorization,
//! approval bridge and local sandbox — it cannot bypass any control-plane rule.
//! `delegate_task` is deliberately excluded from the child toolset to prevent
//! unbounded recursion.

use std::sync::{Arc, RwLock};

use adk_agent::LlmAgentBuilder;
use adk_model::OpenAIClient;
use adk_runner::Runner;
use adk_session::InMemorySessionService;
use futures::StreamExt;
use serde_json::{Value, json};
use tokio::sync::mpsc;

use crate::approval::ApprovalBridge;
use crate::control::CatalogResponse;
use crate::events::{CoreEvent, ProjectionState, from_adk_event_stateful, user_content};
use crate::guard::RunGuard;
use crate::hooks::HookedToolPolicy;
use crate::mcp::McpRegistry;
use crate::policy::OnlineToolPolicy;
use crate::sandbox::{LocalSandbox, SandboxMode};
use crate::tools::{local_tools, skill_tools};

pub const DEFAULT_SUBAGENT_MAX_STEPS: usize = 8;
pub const DEFAULT_SUBAGENT_MAX_SECONDS: u64 = 60;
const MAX_SUBAGENT_SUMMARY_CHARS: usize = 6_000;

#[derive(Clone)]
pub struct SubAgentContext {
    pub model: Arc<OpenAIClient>,
    pub control: Arc<crate::control::ControlPlane>,
    pub approvals: Arc<ApprovalBridge>,
    pub mcp: Arc<McpRegistry>,
    pub skills: Arc<RwLock<CatalogResponse>>,
    pub sandbox: LocalSandbox,
    pub hooks: Arc<crate::hooks::HookRegistry>,
    pub events: mpsc::UnboundedSender<CoreEvent>,
}

const SUBAGENT_INSTRUCTION: &str = "You are a focused sub-agent of the AgenticOS desktop agent. \
Complete only the delegated task using the local workspace tools. Be concise: return the \
concrete result, files changed, and any blockers. Do not delegate further or restate the plan.";

pub async fn delegate_task(
    ctx: SubAgentContext,
    prompt: String,
    read_only: bool,
) -> Result<Value, String> {
    if prompt.trim().is_empty() {
        return Err("delegated prompt must not be empty".into());
    }
    let mut sandbox = ctx.sandbox.clone();
    if read_only {
        sandbox.set_mode(SandboxMode::Strict);
    }

    let mut tools: Vec<Arc<dyn adk_core::Tool>> = local_tools(sandbox.clone())
        .into_iter()
        .filter(|t| {
            !read_only || !matches!(t.name(), "write_file" | "edit_file" | "run_command")
        })
        .collect();
    tools.extend(skill_tools(ctx.skills.clone()));

    let mut builder = LlmAgentBuilder::new("agenticos-subagent")
        .model(ctx.model)
        .instruction(SUBAGENT_INSTRUCTION)
        .toolset(ctx.mcp.manager());
    for tool in tools {
        builder = builder.tool(tool);
    }
    let agent = Arc::new(
        builder
            .build()
            .map_err(|e| format!("构建子代理失败：{e}"))?,
    );

    let policy = Arc::new(HookedToolPolicy::new(
        OnlineToolPolicy::new(ctx.control.clone()),
        ctx.hooks.clone(),
    ));
    let run_config = adk_core::RunConfig::builder()
        .tool_policy(policy)
        .tool_confirmation_handler(ctx.approvals.clone())
        .build();
    let runner = Runner::builder()
        .app_name("agenticos-subagent")
        .agent(agent)
        .session_service(Arc::new(InMemorySessionService::new()))
        .run_config(run_config)
        .build()
        .map_err(|e| format!("构建子代理运行器失败：{e}"))?;

    let sub_id = format!("sub-{}", std::process::id());
    let sid = format!("subagent-{}", std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos());
    let stream = runner
        .run_with_config(
            adk_core::UserId::new(sub_id).map_err(|e| format!("invalid sub-agent user: {e}"))?,
            adk_core::SessionId::new(sid).map_err(|e| format!("invalid sub-agent session: {e}"))?,
            user_content(&prompt),
            None,
        )
        .await
        .map_err(|e| format!("子代理启动失败：{e}"))?;

    let guard = RunGuard::new(DEFAULT_SUBAGENT_MAX_STEPS, DEFAULT_SUBAGENT_MAX_SECONDS);
    let deadline = guard.deadline();
    let timeout_message = guard.timeout_message();
    let (sub_tx, mut sub_rx) = mpsc::unbounded_channel();
    let collect = async move {
        let mut guard = guard;
        let mut projection = ProjectionState::default();
        let mut stream = stream;
        let mut summary = String::new();
        let mut tool_calls = 0usize;
        while let Some(item) = stream.next().await {
            let event = item.map_err(|e| format!("子代理运行失败：{e}"))?;
            let calls = event
                .llm_response
                .content
                .as_ref()
                .map(|c| c.parts.iter().filter(|p| matches!(p, adk_core::Part::FunctionCall { .. })).count())
                .unwrap_or(0);
            if calls > 0 {
                if let Some(message) = guard.note_steps(calls) {
                    return Err(message);
                }
                tool_calls += calls;
            }
            for core in from_adk_event_stateful(&event, &mut projection) {
                if let CoreEvent::TextDelta { text } = &core {
                    summary.push_str(text);
                }
                let _ = sub_tx.send(core);
            }
        }
        Ok((summary, tool_calls))
    };
    let outcome = tokio::time::timeout_at(deadline.into(), collect).await;
    // Drain the child channel so no internal sender lingers.
    while sub_rx.try_recv().is_ok() {}
    let (summary, tool_calls, truncated) = match outcome {
        Ok(Ok((summary, tool_calls))) => (summary, tool_calls, false),
        Ok(Err(message)) => (format!("[子代理中断] {message}"), 0, true),
        Err(_) => (format!("[子代理中断] {timeout_message}"), 0, true),
    };
    let (summary, summary_truncated) =
        crate::tools::truncate_output_str(&summary, MAX_SUBAGENT_SUMMARY_CHARS);
    let _ = ctx.events.send(CoreEvent::Notice {
        text: format!("子代理完成：{tool_calls} 次工具调用{}", if truncated { "（已超时/截断）" } else { "" }),
    });
    Ok(json!({
        "summary": summary,
        "tool_calls": tool_calls,
        "truncated": truncated || summary_truncated,
        "read_only": read_only,
    }))
}

pub fn subagent_tools(ctx: SubAgentContext, events: mpsc::UnboundedSender<CoreEvent>) -> Vec<Arc<dyn adk_core::Tool>> {
    let main_ctx = ctx.clone();
    let tool = adk_tool::FunctionTool::new(
        "delegate_task",
        "Delegate a focused sub-task to a local sub-agent with its own context window \
         and a smaller step budget. Use it for parallelizable research, code search or \
         drafting. The sub-agent inherits the same online permissions and local sandbox; \
         set read_only=true when it only needs to inspect files.",
        move |_tool_ctx: Arc<dyn adk_core::ToolContext>, args: Value| {
            let ctx = main_ctx.clone();
            let events = events.clone();
            async move {
                let prompt = args.get("prompt").and_then(Value::as_str).unwrap_or("");
                let read_only = args.get("read_only").and_then(Value::as_bool).unwrap_or(false);
                let _ = events.send(CoreEvent::Notice {
                    text: "已启动本地子代理…".into(),
                });
                delegate_task(ctx, prompt.to_string(), read_only)
                    .await
                    .map_err(adk_core::AdkError::tool)
            }
        },
    )
    .with_parameters_schema::<DelegateTaskArgs>();
    vec![Arc::new(tool)]
}

#[derive(schemars::JsonSchema, serde::Serialize)]
#[allow(dead_code)]
struct DelegateTaskArgs {
    prompt: String,
    #[serde(default)]
    read_only: bool,
}
