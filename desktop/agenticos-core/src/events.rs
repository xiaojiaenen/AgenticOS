//! Codex-style Thread / Turn / Item events emitted by the local runtime.
//!
//! These are the wire-neutral projection of ADK-Rust `Event`s plus approval
//! requests. The GPUI client consumes this enum exhaustively (no wildcard),
//! giving the same compile-time exhaustiveness guarantee as the frontend's
//! `applyAgentEvent`.

use adk_core::{Content, Event, Part};
use serde::{Deserialize, Serialize};
use serde_json::Value;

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
    TurnCompleted { interrupted: bool },
}

/// Project one ADK-Rust event into zero or more UI items.
pub fn from_adk_event(event: &Event) -> Vec<CoreEvent> {
    let mut out = Vec::new();
    let Some(content) = event.llm_response.content.as_ref() else {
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
    for part in &content.parts {
        match part {
            Part::Text { text } if !text.is_empty() => {
                out.push(CoreEvent::TextDelta { text: text.clone() });
            }
            Part::Thinking { thinking, .. } if !thinking.is_empty() => {
                out.push(CoreEvent::Reasoning { text: thinking.clone() });
            }
            Part::FunctionCall { id, name, args, .. } => {
                out.push(CoreEvent::ToolCall {
                    id: id.clone().unwrap_or_default(),
                    tool: name.clone(),
                    args: args.clone(),
                });
            }
            Part::FunctionResponse { id, function_response, .. } => {
                let response = &function_response.response;
                let ok = !response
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
        out.push(CoreEvent::TurnCompleted {
            interrupted: event.llm_response.interrupted,
        });
    }
    out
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
}
