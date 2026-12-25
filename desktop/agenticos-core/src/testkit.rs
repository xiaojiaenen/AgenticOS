//! Local mock OpenAI-compatible model server for deterministic tests.
//! Supports both streaming (SSE) and non-streaming chat completions, and
//! records every request body so tests can assert what the model actually saw.

use std::sync::{Arc, Mutex};

use serde_json::{Value, json};
use tokio::io::{AsyncReadExt, AsyncWriteExt};
use tokio::net::{TcpListener, TcpStream};

#[derive(Debug, Clone)]
pub enum MockReply {
    Text(String),
    ToolCall { name: String, args: Value },
    Status(u16, String),
}

pub struct MockServer {
    pub base_url: String,
    pub requests: Arc<Mutex<Vec<Value>>>,
}

pub fn sse_text_chunks(text: &str) -> String {
    let c1 = json!({
        "id": "chatcmpl-mock", "object": "chat.completion.chunk", "created": 1, "model": "mock",
        "choices": [{ "index": 0, "delta": { "role": "assistant", "content": text }, "finish_reason": null }]
    });
    let c2 = json!({
        "id": "chatcmpl-mock", "object": "chat.completion.chunk", "created": 1, "model": "mock",
        "choices": [{ "index": 0, "delta": {}, "finish_reason": "stop" }]
    });
    format!("data: {c1}\n\ndata: {c2}\n\ndata: [DONE]\n\n")
}

pub fn sse_tool_call_chunks(name: &str, args: &Value) -> String {
    let args_str = serde_json::to_string(args).unwrap_or_else(|_| "{}".into());
    let c1 = json!({
        "id": "chatcmpl-mock", "object": "chat.completion.chunk", "created": 1, "model": "mock",
        "choices": [{ "index": 0, "delta": {
            "role": "assistant",
            "tool_calls": [{ "index": 0, "id": "call_1", "type": "function", "function": { "name": name, "arguments": args_str } }]
        }, "finish_reason": null }]
    });
    let c2 = json!({
        "id": "chatcmpl-mock", "object": "chat.completion.chunk", "created": 1, "model": "mock",
        "choices": [{ "index": 0, "delta": {}, "finish_reason": "tool_calls" }]
    });
    format!("data: {c1}\n\ndata: {c2}\n\ndata: [DONE]\n\n")
}

fn json_text(text: &str) -> String {
    json!({
        "id": "chatcmpl-mock", "object": "chat.completion", "created": 1, "model": "mock",
        "choices": [{ "index": 0, "message": { "role": "assistant", "content": text }, "finish_reason": "stop" }]
    })
    .to_string()
}

fn json_tool_call(name: &str, args: &Value) -> String {
    let args_str = serde_json::to_string(args).unwrap_or_else(|_| "{}".into());
    json!({
        "id": "chatcmpl-mock", "object": "chat.completion", "created": 1, "model": "mock",
        "choices": [{ "index": 0, "message": {
            "role": "assistant", "content": null,
            "tool_calls": [{ "id": "call_1", "type": "function", "function": { "name": name, "arguments": args_str } }]
        }, "finish_reason": "tool_calls" }]
    })
    .to_string()
}

async fn read_request(socket: &mut TcpStream) -> Option<Value> {
    let mut head = Vec::new();
    let mut buf = [0u8; 1024];
    loop {
        let n = socket.read(&mut buf).await.ok()?;
        if n == 0 {
            return None;
        }
        head.extend_from_slice(&buf[..n]);
        if head.windows(4).any(|w| w == b"\r\n\r\n") {
            break;
        }
        if head.len() > 64 * 1024 {
            return None;
        }
    }
    let header_end = head.windows(4).position(|w| w == b"\r\n\r\n")? + 4;
    let header_text = String::from_utf8_lossy(&head[..header_end]).to_string();
    let mut content_length = 0usize;
    for line in header_text.lines() {
        if line.to_ascii_lowercase().starts_with("content-length:") {
            content_length = line.split(':').nth(1).and_then(|v| v.trim().parse().ok()).unwrap_or(0);
        }
    }
    let mut body = head[header_end..].to_vec();
    while body.len() < content_length {
        let n = socket.read(&mut buf).await.ok()?;
        if n == 0 {
            break;
        }
        body.extend_from_slice(&buf[..n]);
    }
    serde_json::from_slice(&body[..body.len().min(content_length)]).ok()
}

async fn write_response(socket: &mut TcpStream, status: u16, content_type: &str, body: &str) {
    let reason = match status {
        200 => "OK",
        401 => "Unauthorized",
        429 => "Too Many Requests",
        500 => "Internal Server Error",
        _ => "Service Unavailable",
    };
    let resp = format!(
        "HTTP/1.1 {status} {reason}\r\nContent-Type: {content_type}\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
        body.len()
    );
    let _ = socket.write_all(resp.as_bytes()).await;
    let _ = socket.shutdown().await;
}

/// Minimal online-authorization endpoint that allows all tools (for tests only).
pub async fn start_mock_control_allow() -> String {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    tokio::spawn(async move {
        loop {
            let Ok((mut socket, _)) = listener.accept().await else {
                break;
            };
            tokio::spawn(async move {
                while read_request(&mut socket).await.is_some() {
                    let payload = json!({ "decision": "allow", "permission": "desktop:test", "reason": "" }).to_string();
                    write_response(&mut socket, 200, "application/json", &payload).await;
                }
            });
        }
    });
    format!("http://{addr}")
}

pub async fn start_mock_model(replies: Vec<MockReply>) -> MockServer {
    let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
    let addr = listener.local_addr().unwrap();
    let requests = Arc::new(Mutex::new(Vec::new()));
    let requests_clone = requests.clone();
    let cursor = Arc::new(Mutex::new(0usize));

    tokio::spawn(async move {
        loop {
            let Ok((mut socket, _)) = listener.accept().await else {
                break;
            };
            let requests = requests_clone.clone();
            let cursor = cursor.clone();
            let replies = replies.clone();
            tokio::spawn(async move {
                while let Some(body) = read_request(&mut socket).await {
                    requests.lock().unwrap().push(body.clone());
                    let idx = {
                        let mut c = cursor.lock().unwrap();
                        let i = (*c).min(replies.len().saturating_sub(1));
                        *c += 1;
                        i
                    };
                    let Some(reply) = replies.get(idx) else { break };
                    let is_stream = body.get("stream").and_then(Value::as_bool).unwrap_or(false);
                    match reply {
                        MockReply::Text(text) => {
                            if is_stream {
                                write_response(&mut socket, 200, "text/event-stream", &sse_text_chunks(text)).await;
                            } else {
                                write_response(&mut socket, 200, "application/json", &json_text(text)).await;
                            }
                        }
                        MockReply::ToolCall { name, args } => {
                            if is_stream {
                                write_response(&mut socket, 200, "text/event-stream", &sse_tool_call_chunks(name, args)).await;
                            } else {
                                write_response(&mut socket, 200, "application/json", &json_tool_call(name, args)).await;
                            }
                        }
                        MockReply::Status(code, msg) => {
                            let payload = json!({ "error": { "message": msg, "type": "mock_error" } }).to_string();
                            write_response(&mut socket, *code, "application/json", &payload).await;
                        }
                    }
                }
            });
        }
    });

    MockServer { base_url: format!("http://{addr}"), requests }
}

/// Build a runtime connected to a mock OpenAI-compatible server.
pub async fn runtime_for_mock(
    mock: &MockServer,
    model: &str,
    workspace: std::path::PathBuf,
) -> (crate::runtime::AgenticosRuntime, tokio::sync::mpsc::UnboundedReceiver<crate::events::CoreEvent>) {
    let control_url = start_mock_control_allow().await;
    let (tx, rx) = tokio::sync::mpsc::unbounded_channel();
    let mut cfg = crate::runtime::RuntimeConfig::local(&control_url, workspace);
    cfg.model_base_url = format!("{}/v1", mock.base_url);
    cfg.model = model.to_string();
    cfg.api_key = "mock-key".into();
    cfg.max_run_seconds = 20;
    let mut rt = crate::runtime::AgenticosRuntime::new(cfg, tx);
    rt.set_auth_token("mock-control-token");
    rt.build_runner().unwrap();
    (rt, rx)
}
