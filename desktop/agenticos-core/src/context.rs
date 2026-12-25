//! Deterministic context compaction for the desktop ADK session.
//!
//! Long conversations accumulate large tool results and stale prose. Instead of
//! guessing token counts or calling an extra LLM, the harness rewrites the ADK
//! session history through ADK 3.0's `rewrite_history`:
//!
//! - recent events stay intact,
//! - older `FunctionResponse` payloads are replaced with a short tombstone while
//!   keeping the `FunctionCall`/`FunctionResponse` pair and IDs (ADK refuses
//!   split tool calls),
//! - older prose is folded into a single compact summary event.
//!
//! This keeps the minimum high-signal context without breaking tool-call state.

use std::sync::Arc;

use adk_core::identity::AdkIdentity;
use adk_core::{Content, Event, Part};
use adk_session::{HistoryEdit, HistoryRewrite, RewriteHistoryRequest, SessionService};
use serde_json::json;

/// Start compacting once the session exceeds this many estimated characters.
pub const DEFAULT_COMPACTION_THRESHOLD_CHARS: usize = 48_000;
/// Number of most recent events kept completely untouched.
pub const DEFAULT_KEEP_RECENT_EVENTS: usize = 16;
const MAX_SUMMARY_CHARS: usize = 1_200;

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct CompactionStats {
    pub saved_chars: usize,
    pub removed_events: usize,
    pub replaced_events: usize,
}

pub fn estimated_chars(events: &[Event]) -> usize {
    events
        .iter()
        .map(|event| {
            event
                .llm_response
                .content
                .as_ref()
                .map(|c| serde_json::to_string(c).map(|s| s.len()).unwrap_or(0))
                .unwrap_or(0)
        })
        .sum()
}

fn has_tool_parts(event: &Event) -> (bool, bool) {
    let mut call = false;
    let mut response = false;
    if let Some(content) = event.llm_response.content.as_ref() {
        for part in &content.parts {
            match part {
                Part::FunctionCall { .. } => call = true,
                Part::FunctionResponse { .. } => response = true,
                _ => {}
            }
        }
    }
    (call, response)
}

fn compact_response_event(original: &Event) -> Event {
    let mut event = original.clone();
    if let Some(content) = event.llm_response.content.as_mut() {
        for part in &mut content.parts {
            if let Part::FunctionResponse { function_response, .. } = part {
                function_response.response = json!({
                    "compacted": true,
                    "note": "旧工具结果已屏蔽以节省上下文；如需请重新读取"
                });
            }
        }
    }
    event
}

fn prose_text(event: &Event) -> String {
    let Some(content) = event.llm_response.content.as_ref() else {
        return String::new();
    };
    let mut text = String::new();
    for part in &content.parts {
        if let Part::Text { text: t } = part {
            text.push_str(t);
            text.push('\n');
        }
    }
    text
}

/// True when an event completes a model turn with prose and no pending tool calls.
/// Compaction inside a call/response sequence would break ADK's pairing rules.
pub fn is_turn_boundary(event: &Event) -> bool {
    let Some(content) = event.llm_response.content.as_ref() else {
        return false;
    };
    if content.role != "model" {
        return false;
    }
    let mut has_text = false;
    for part in &content.parts {
        match part {
            Part::Text { .. } => has_text = true,
            Part::FunctionCall { .. } => return false,
            _ => {}
        }
    }
    has_text
}

/// Compact only after a completed turn whose history exceeds the threshold.
/// Called from the live run loop so long sessions shrink during a run, not just
/// when the next user message arrives.
pub async fn maybe_compact_after_turn<S: SessionService + ?Sized>(
    sessions: &Arc<S>,
    identity: &AdkIdentity,
    event: &Event,
    threshold_chars: usize,
    keep_recent_events: usize,
) -> Option<CompactionStats> {
    if !is_turn_boundary(event) {
        return None;
    }
    let history = sessions.history(identity).await.ok()?;
    if estimated_chars(&history.events) <= threshold_chars {
        return None;
    }
    compact_session(sessions, identity, threshold_chars, keep_recent_events)
        .await
        .ok()
        .flatten()
}

/// Compact a session in place. Returns `Ok(None)` when below threshold.
pub async fn compact_session<S: SessionService + ?Sized>(
    sessions: &Arc<S>,
    identity: &AdkIdentity,
    threshold_chars: usize,
    keep_recent_events: usize,
) -> Result<Option<CompactionStats>, String> {
    let history = sessions
        .history(identity)
        .await
        .map_err(|e| format!("读取会话历史失败：{e}"))?;
    let events = &history.events;
    let before = estimated_chars(events);
    if before <= threshold_chars || events.len() <= keep_recent_events {
        return Ok(None);
    }

    let cut = events.len() - keep_recent_events;
    let mut edits = Vec::new();
    let mut summary = String::new();
    let mut summary_anchor: Option<&Event> = None;
    let mut removed = 0usize;
    let mut replaced = 0usize;

    for event in &events[..cut] {
        let (has_call, has_response) = has_tool_parts(event);
        if has_response {
            // Always keep the pair and its IDs; only shrink the response payload.
            edits.push(HistoryEdit::Replace {
                event: Box::new(compact_response_event(event)),
            });
            replaced += 1;
            continue;
        }
        if has_call {
            continue;
        }
        let prose = prose_text(event);
        if !prose.trim().is_empty() {
            if summary.len() < MAX_SUMMARY_CHARS {
                let take = MAX_SUMMARY_CHARS.saturating_sub(summary.len());
                let part: String = prose.chars().take(take).collect();
                summary.push_str(&part);
                summary.push('\n');
            }
            if summary_anchor.is_none() {
                summary_anchor = Some(event);
            } else {
                edits.push(HistoryEdit::Remove { event_id: event.id.clone() });
                removed += 1;
            }
        }
    }

    if let Some(anchor) = summary_anchor {
        let mut folded = anchor.clone();
        let body = format!(
            "[早期对话已压缩]\n{}\n[后续工具调用结果已按对保留并屏蔽旧输出]",
            summary.trim()
        );
        folded.llm_response.content = Some(Content::new("user").with_text(body));
        edits.push(HistoryEdit::Replace { event: Box::new(folded) });
    }
    if edits.is_empty() {
        return Ok(None);
    }

    sessions
        .rewrite_history(
            RewriteHistoryRequest::new(identity.clone(), HistoryRewrite::Edit { edits })
                .expect_version(history.version()),
        )
        .await
        .map_err(|e| format!("压缩会话历史失败：{e}"))?;

    let after_events = sessions.history(identity).await.ok().map(|h| h.events);
    let saved_chars = after_events.as_deref().map(|e| before.saturating_sub(estimated_chars(e))).unwrap_or(0);
    Ok(Some(CompactionStats { saved_chars, removed_events: removed, replaced_events: replaced }))
}

#[cfg(test)]
mod tests {
    use super::*;
    use adk_core::{FunctionResponseData, Part};
    use adk_session::{CreateRequest, InMemorySessionService};
    use serde_json::json;
    use std::collections::HashMap;

    fn identity(sid: &str) -> AdkIdentity {
        AdkIdentity::new(
            "agenticos".try_into().unwrap(),
            "u1".try_into().unwrap(),
            sid.try_into().unwrap(),
        )
    }

    fn text_event(id: &str, role: &str, text: &str) -> Event {
        let mut e = Event::new("inv");
        e.id = id.into();
        e.author = role.into();
        e.llm_response.content = Some(Content::new(role).with_text(text));
        e
    }

    #[tokio::test]
    async fn compaction_preserves_tool_call_pairs() {
        let sessions = Arc::new(InMemorySessionService::new());
        let id = identity("s-compact");
        sessions
            .create(CreateRequest {
                app_name: "agenticos".into(),
                user_id: "u1".into(),
                session_id: Some("s-compact".into()),
                state: HashMap::new(),
            })
            .await
            .unwrap();

        sessions.append_event("s-compact", text_event("e1", "user", &"旧问题 ".repeat(200))).await.unwrap();
        let mut call = Event::new("inv");
        call.id = "e2".into();
        call.llm_response.content = Some(Content {
            role: "model".into(),
            parts: vec![Part::FunctionCall {
                id: Some("c1".into()),
                name: "read_file".into(),
                args: json!({ "path": "a.txt" }),
                thought_signature: None,
            }],
        });
        sessions.append_event("s-compact", call).await.unwrap();
        let mut response = Event::new("inv");
        response.id = "e3".into();
        response.llm_response.content = Some(Content {
            role: "user".into(),
            parts: vec![Part::FunctionResponse {
                id: Some("c1".into()),
                annotations: None,
                function_response: FunctionResponseData::new(
                    "read_file",
                    json!({ "content": "大量内容".repeat(300) }),
                ),
            }],
        });
        sessions.append_event("s-compact", response).await.unwrap();
        for i in 0..20 {
            sessions.append_event("s-compact", text_event(&format!("e{}", 10 + i), "model", "近期回复")).await.unwrap();
        }

        let stats = compact_session(&sessions, &id, 2_000, 8).await.unwrap().unwrap();
        assert!(stats.saved_chars > 0);
        let history = sessions.history(&id).await.unwrap();
        let events = &history.events;
        let ids: Vec<&str> = events.iter().map(|e| e.id.as_str()).collect();
        assert!(ids.contains(&"e2") && ids.contains(&"e3"), "tool call/response pair must survive");
        let resp = events.iter().find(|e| e.id == "e3").unwrap();
        let Part::FunctionResponse { function_response, .. } =
            &resp.llm_response.content.as_ref().unwrap().parts[0]
        else {
            panic!("expected response part");
        };
        assert_eq!(function_response.response["compacted"], true);
    }

    #[test]
    fn turn_boundary_ignores_tool_calls_and_user_text() {
        assert!(!is_turn_boundary(&text_event("u1", "user", "hello")));
        let mut call = Event::new("inv");
        call.llm_response.content = Some(Content {
            role: "model".into(),
            parts: vec![
                Part::Text { text: "thinking".into() },
                Part::FunctionCall {
                    id: Some("c1".into()),
                    name: "read_file".into(),
                    args: json!({ "path": "a.txt" }),
                    thought_signature: None,
                },
            ],
        });
        assert!(!is_turn_boundary(&call));
        assert!(is_turn_boundary(&text_event("m1", "model", "done")));
    }

    #[tokio::test]
    async fn live_compaction_triggers_only_after_turn_boundary() {
        let sessions = Arc::new(InMemorySessionService::new());
        let id = identity("s-live");
        sessions
            .create(CreateRequest {
                app_name: "agenticos".into(),
                user_id: "u1".into(),
                session_id: Some("s-live".into()),
                state: HashMap::new(),
            })
            .await
            .unwrap();
        for i in 0..12 {
            sessions.append_event("s-live", text_event(&format!("e{i}"), "user", &"长文本 ".repeat(200))).await.unwrap();
        }
        assert!(maybe_compact_after_turn(&sessions, &id, &text_event("u", "user", "x"), 1_000, 4).await.is_none());
        let stats = maybe_compact_after_turn(&sessions, &id, &text_event("m", "model", "完成"), 1_000, 4)
            .await
            .expect("compaction must trigger on model turn boundary");
        assert!(stats.saved_chars > 0);
    }
}
