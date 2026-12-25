//! Local-first Agent runtime for the AgenticOS desktop client.
//!
//! Server = control plane (account, RBAC, Skill/MCP catalog, audit, cloud tools).
//! Client = execution plane (ADK-Rust 3.0 loop, local tools, online policy gate).
//!
//! Every tool call — local, MCP or cloud — passes through
//! [`OnlineToolPolicy`](policy::OnlineToolPolicy) before execution. Any online
//! check failure denies the call (fail-closed); there is no offline bypass.

pub mod approval;
pub mod control;
pub mod events;
pub mod guard;
pub mod mcp;
pub mod policy;
pub mod runtime;
pub mod tools;

pub use approval::{ApprovalBridge, ApprovalDecision};
pub use control::{AuthResponse, CatalogMcp, CatalogResponse, CatalogSkill, ControlPlane, ControlError, UpdateInfo};
pub use events::{CoreEvent, ProjectionState, from_adk_event, from_adk_event_stateful, user_content};
pub use mcp::McpRegistry;
pub use policy::OnlineToolPolicy;
pub use runtime::{AgenticosRuntime, HistoryTurn, RuntimeConfig, RuntimeError};
