//! Local-first Agent runtime for the AgenticOS desktop client.
//!
//! Server = control plane (account, RBAC, Skill/MCP catalog, audit, cloud tools).
//! Client = execution plane (ADK-Rust 3.0 loop, local tools, online policy gate).
//!
//! Every tool call — local, MCP or cloud — passes through
//! [`OnlineToolPolicy`](policy::OnlineToolPolicy) before execution. Any online
//! check failure denies the call (fail-closed); there is no offline bypass.

pub mod approval;
pub mod browser;
pub mod context;
pub mod control;
pub mod eval;
pub mod events;
pub mod guard;
pub mod handoff;
pub mod hooks;
pub mod mcp;
pub mod nogon;
pub mod plan;
pub mod policy;
pub mod recovery;
pub mod runtime;
pub mod sandbox;
pub mod skill_forge;
pub mod subagent;
#[cfg(test)]
pub(crate) mod testkit;
pub mod tools;
pub mod transcript;
pub mod verify;

pub use approval::{ApprovalBridge, ApprovalDecision};
pub use browser::{BrowserManager, ControlMode};
pub use control::{AuthResponse, CatalogMcp, CatalogResponse, CatalogSkill, ControlPlane, ControlError, UpdateInfo};
pub use events::{CoreEvent, PlanStep, ProjectionState, from_adk_event, from_adk_event_stateful, user_content};
pub use handoff::{HandoffStore, RunCheckpoint, MAX_CHECKPOINT_RESUMES, resume_prompt_for};
pub use hooks::{HookOutcome, HookPoint, HookRegistry, HookRule, HookedToolPolicy};
pub use mcp::McpRegistry;
pub use plan::{PlanStore, plan_tools};
pub use policy::OnlineToolPolicy;
pub use recovery::{FailureTracker, ToolRecovery, classify_tool_failure, redact_error, tool_error_callback};
pub use runtime::{AgenticosRuntime, HistoryTurn, RuntimeConfig, RuntimeError, build_model_chain, parse_fallback_models};
pub use sandbox::{LocalSandbox, SandboxDecision, SandboxExecResult, SandboxMode};
pub use skill_forge::{
    SkillScope, draft_from_history, merge_local_skills, render_skill_md, save_local_skill,
    scan_local_skills, slugify_skill_name, validate_skill_description, validate_skill_name,
};
pub use subagent::{SubAgentContext, delegate_task, subagent_tools};
pub use transcript::{
    TranscriptDiff, TranscriptEntry, TranscriptRecorder, TranscriptReplay, TranscriptSummary,
    diff_transcripts, list_transcripts, read_transcript, replay_transcript,
};
pub use verify::{CheckResult, CheckSpec, VerifyReport, detect_checks, run_checks, verify_tools};
