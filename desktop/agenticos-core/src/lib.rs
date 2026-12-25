//! Local-first Agent runtime for the AgenticOS desktop client.
//!
//! Server = control plane (account, RBAC, Skill/MCP catalog, audit, cloud tools).
//! Client = execution plane (ADK-Rust 3.0 loop, local tools, online policy gate).
//!
//! Every tool call — local, MCP or cloud — passes through
//! [`OnlineToolPolicy`](policy::OnlineToolPolicy) before execution. Any online
//! check failure denies the call (fail-closed); there is no offline bypass.

pub mod approval;
pub mod context;
pub mod control;
pub mod events;
pub mod guard;
pub mod handoff;
pub mod hooks;
pub mod mcp;
pub mod plan;
pub mod policy;
pub mod runtime;
pub mod sandbox;
pub mod subagent;
pub mod tools;
pub mod transcript;
pub mod verify;

pub use approval::{ApprovalBridge, ApprovalDecision};
pub use control::{AuthResponse, CatalogMcp, CatalogResponse, CatalogSkill, ControlPlane, ControlError, UpdateInfo};
pub use events::{CoreEvent, PlanStep, ProjectionState, from_adk_event, from_adk_event_stateful, user_content};
pub use handoff::HandoffStore;
pub use hooks::{HookOutcome, HookPoint, HookRegistry, HookRule, HookedToolPolicy};
pub use mcp::McpRegistry;
pub use plan::{PlanStore, plan_tools};
pub use policy::OnlineToolPolicy;
pub use runtime::{AgenticosRuntime, HistoryTurn, RuntimeConfig, RuntimeError};
pub use sandbox::{LocalSandbox, SandboxDecision, SandboxExecResult, SandboxMode};
pub use subagent::{SubAgentContext, delegate_task, subagent_tools};
pub use transcript::{TranscriptEntry, TranscriptRecorder, TranscriptSummary, list_transcripts, read_transcript};
pub use verify::{CheckResult, CheckSpec, VerifyReport, detect_checks, run_checks, verify_tools};
