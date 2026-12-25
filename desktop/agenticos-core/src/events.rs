//! Codex-style Thread / Turn / Item events emitted by the local runtime.
//!
//! These are the wire-neutral projection of ADK-Rust `Event`s plus approval
//! requests. The GPUI client consumes this enum exhaustively (no wildcard),
//! giving the same compile-time exhaustiveness guarantee as the frontend's
//! `applyAgentEvent`.

use adk_core::{Content, Event, Part};
use serde::{Deserialize, Serialize};
use serde_json::Value;

/// One step of the agent's working plan (harness-level planning/todo).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct PlanStep {
    pub step: String,
    /// ``"pending"``, ``"in_progress"``, or ``"done"``.
    pub status: String,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(tag = "event", rename_all = "snake_case")]
pub enum CoreEvent {
    UserMessage { text: String },
    Reasoning { text: String },
    TextDelta { text: String },
    ToolCall { id: String, tool: String, args: Value },
    ToolResult { id: String, tool: String, output: String, ok: bool },
    ApprovalRequired { id: String, tool: String, args: Value, fingerprint: String },
    ApprovalResolved { id: String, decision: String },
    Error { message: String },
    ModelSwitched { from: String, to: String, reason: String },
    BrowserHelpRequested { reason: String, url: String },
    TurnCompleted { interrupted: bool },
    /// Working plan updated by `update_plan` (also mirrored to handoff ledger).
    PlanUpdated { steps: Vec<PlanStep> },
    /// Local sandbox allowed or denied an operation.
    SandboxDecision { decision: crate::sandbox::SandboxDecision },
    /// A harness hook fired (`pre_tool_use`, `post_tool_use`, `stop`).
    HookEvent { point: String, rule: String, ok: bool, message: String },
    /// Deterministic context compaction trimmed the ADK session history.
    ContextCompacted { saved_chars: usize, removed_events: usize },
    /// Harness-level progress notice (handoff, subagent, verification).
    Notice { text: String },
}

/// Tracks already-emitted text and reasoning within one LLM turn so both
/// incremental deltas and cumulative snapshots (including the terminal
/// `partial=false` frame) project to non-duplicated UI deltas.
#[derive(Debug, Default)]
pub struct ProjectionState {
    emitted_text: String,
    emitted_reasoning: String,
}

impl ProjectionState {
    pub fn reset(&mut self) {
        self.emitted_text.clear();
        self.emitted_reasoning.clear();
    }
}

fn delta_only(full: &str, seen: &mut String, is_partial: bool) -> Option<String> {
    if full.is_empty() {
        return None;
    }
    // Cumulative snapshot (both partial snapshots and terminal `partial=false`
    // frames): emit only the suffix not yet seen.
    if full.starts_with(seen.as_str()) {
        let delta = full[seen.len()..].to_string();
        seen.push_str(&delta);
        return if delta.is_empty() { None } else { Some(delta) };
    }
    // Otherwise a partial chunk is a true incremental delta; a terminal frame
    // with unrelated content starts a fresh turn projection.
    if !is_partial {
        seen.clear();
    }
    seen.push_str(full);
    Some(full.to_string())
}

/// Project one ADK-Rust event into zero or more UI items, deduplicating
/// cumulative snapshots against what was already emitted in this turn.
pub fn from_adk_event_stateful(event: &Event, state: &mut ProjectionState) -> Vec<CoreEvent> {
    let mut out = Vec::new();
    let Some(content) = event.llm_response.content.as_ref() else {
        if event.llm_response.turn_complete {
            state.reset();
            out.push(CoreEvent::TurnCompleted {
                interrupted: event.llm_response.interrupted,
            });
        }
        return out;
    };
    if event.llm_response.error_code.is_some() || event.llm_response.error_message.is_some() {
        out.push(CoreEvent::Error {
            message: event
                .llm_response
                .error_message
                .clone()
                .unwrap_or_else(|| "模型调用失败".into()),
        });
    }
    let is_partial = event.llm_response.partial;
    for part in &content.parts {
        match part {
            Part::Text { text } => {
                if let Some(delta) = delta_only(text, &mut state.emitted_text, is_partial) {
                    out.push(CoreEvent::TextDelta { text: delta });
                }
            }
            Part::Thinking { thinking, .. } => {
                if let Some(delta) = delta_only(thinking, &mut state.emitted_reasoning, is_partial) {
                    out.push(CoreEvent::Reasoning { text: delta });
                }
            }
            Part::FunctionCall { id, name, args, .. } => {
                state.reset();
                out.push(CoreEvent::ToolCall {
                    id: id.clone().unwrap_or_default(),
                    tool: name.clone(),
                    args: args.clone(),
                });
            }
            Part::FunctionResponse { id, function_response, .. } => {
                let response = &function_response.response;
                let ok = response.get("ok").and_then(Value::as_bool).unwrap_or(true)
                    && !response
                        .get("error")
                        .and_then(Value::as_str)
                        .is_some_and(|e| !e.is_empty());
                out.push(CoreEvent::ToolResult {
                    id: id.clone().unwrap_or_default(),
                    tool: function_response.name.clone(),
                    output: serde_json::to_string(response).unwrap_or_default(),
                    ok,
                });
            }
            _ => {}
        }
    }
    if event.llm_response.turn_complete {
        state.reset();
        out.push(CoreEvent::TurnCompleted {
            interrupted: event.llm_response.interrupted,
        });
    }
    out
}

/// Project one isolated ADK-Rust event into zero or more UI items.
pub fn from_adk_event(event: &Event) -> Vec<CoreEvent> {
    from_adk_event_stateful(event, &mut ProjectionState::default())
}

pub fn user_content(text: &str) -> Content {
    Content::new("user").with_text(text)
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn event_projection_exhaustive() {
        let event = Event::new("inv-test");
        assert!(from_adk_event(&event).is_empty());
        assert_eq!(user_content("hi").role, "user");
    }

    #[test]
    fn projects_thinking_tool_call_and_response() {
        let mut event = Event::new("inv-1");
        event.llm_response.content = Some(Content {
            role: "model".into(),
            parts: vec![
            Part::Thinking { thinking: "先读文件".into(), signature: None },
            Part::Text { text: "开始处理".into() },
            Part::FunctionCall {
                name: "read_file".into(),
                args: serde_json::json!({ "path": "a.txt" }),
                id: Some("call-1".into()),
                thought_signature: None,
            },
            Part::FunctionResponse {
                id: Some("call-1".into()),
                function_response: adk_core::FunctionResponseData::new(
                    "read_file",
                    serde_json::json!({ "content": "hello" }),
                ),
                annotations: None,
            },
            ],
        });
        event.llm_response.turn_complete = true;
        let projected = from_adk_event(&event);
        assert_eq!(projected.len(), 5);
        assert!(matches!(projected[0], CoreEvent::Reasoning { .. }));
        assert!(matches!(projected[1], CoreEvent::TextDelta { .. }));
        assert!(matches!(projected[2], CoreEvent::ToolCall { ref id, .. } if id == "call-1"));
        assert!(matches!(projected[3], CoreEvent::ToolResult { ok: true, .. }));
        assert!(matches!(projected[4], CoreEvent::TurnCompleted { interrupted: false }));
    }

    #[test]
    fn deduplicates_cumulative_snapshot_and_partial_chunks() {
        let mut state = ProjectionState::default();
        let mut partial1 = Event::new("inv-2");
        partial1.llm_response.partial = true;
        partial1.llm_response.content = Some(Content::new("model").with_text("你好"));
        let mut partial2 = Event::new("inv-2");
        partial2.llm_response.partial = true;
        partial2.llm_response.content = Some(Content::new("model").with_text("，世界"));
        let mut final_snap = Event::new("inv-2");
        final_snap.llm_response.content = Some(Content::new("model").with_text("你好，世界"));
        final_snap.llm_response.turn_complete = true;

        let mut projected = Vec::new();
        for event in [&partial1, &partial2, &final_snap] {
            projected.extend(from_adk_event_stateful(event, &mut state));
        }
        assert_eq!(projected.len(), 3);
        assert_eq!(projected[0], CoreEvent::TextDelta { text: "你好".into() });
        assert_eq!(projected[1], CoreEvent::TextDelta { text: "，世界".into() });
        assert_eq!(projected[2], CoreEvent::TurnCompleted { interrupted: false });
    }
}
