//! Loopback browser sign-in (RFC 8252 style).
//!
//! The client binds `127.0.0.1:0` *before* opening the browser, generates a
//! random CSRF `state`, launches `<web>/desktop/authorize?redirect_uri=...&state=...`,
//! and serves a single HTTP callback on the loopback socket. The browser receives
//! a plain HTML page telling the user to return to the desktop app.

use std::io::{Read, Write};
use std::net::TcpListener;
#[cfg(test)]
use std::net::TcpStream;
use std::process::Command;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

pub struct PendingLogin {
    pub listener: TcpListener,
    pub url: String,
    pub state: String,
    pub cancel: Arc<AtomicBool>,
}

pub fn prepare_session(web_base: &str) -> std::io::Result<PendingLogin> {
    let listener = TcpListener::bind(("127.0.0.1", 0))?;
    let port = listener.local_addr()?.port();
    let state = uuid::Uuid::new_v4().to_string();
    let redirect_uri = format!("http://127.0.0.1:{port}/callback");
    let url = format!(
        "{}/desktop/authorize?redirect_uri={}&state={}",
        web_base.trim_end_matches('/'),
        percent_encode(&redirect_uri),
        percent_encode(&state)
    );
    Ok(PendingLogin {
        listener,
        url,
        state,
        cancel: Arc::new(AtomicBool::new(false)),
    })
}

pub fn open_browser(url: &str) -> Result<(), String> {
    let result = if cfg!(target_os = "windows") {
        Command::new("rundll32")
            .args(["url.dll,FileProtocolHandler", url])
            .spawn()
    } else if cfg!(target_os = "macos") {
        Command::new("open").arg(url).spawn()
    } else {
        Command::new("xdg-open").arg(url).spawn()
    };
    result
        .map(|_| ())
        .map_err(|e| format!("无法打开系统浏览器：{e}"))
}

/// Blocking loop; run inside `spawn_blocking`. Returns the authorization code.
pub fn wait_for_code(
    listener: TcpListener,
    expected_state: &str,
    cancel: Arc<AtomicBool>,
) -> Result<String, String> {
    listener
        .set_nonblocking(true)
        .map_err(|e| format!("监听本地回调失败：{e}"))?;
    let deadline = Instant::now() + Duration::from_secs(300);
    loop {
        if cancel.load(Ordering::Relaxed) {
            return Err("cancelled".into());
        }
        if Instant::now() >= deadline {
            return Err("等待网页登录超时（5 分钟），请重试".into());
        }
        match listener.accept() {
            Ok((mut stream, _)) => {
                let _ = stream.set_read_timeout(Some(Duration::from_secs(5)));
                let mut buf = Vec::with_capacity(2048);
                let mut chunk = [0u8; 1024];
                loop {
                    if buf.len() > 16 * 1024 {
                        break;
                    }
                    match stream.read(&mut chunk) {
                        Ok(0) => break,
                        Ok(n) => {
                            buf.extend_from_slice(&chunk[..n]);
                            if buf.windows(4).any(|w| w == b"\r\n\r\n") {
                                break;
                            }
                        }
                        Err(_) => break,
                    }
                }
                let raw = String::from_utf8_lossy(&buf).into_owned();
                let (response, outcome) = evaluate_request(&raw, expected_state);
                let _ = stream.write_all(response.as_bytes());
                let _ = stream.flush();
                if let Some(result) = outcome {
                    return result;
                }
            }
            Err(ref e) if e.kind() == std::io::ErrorKind::WouldBlock => {
                std::thread::sleep(Duration::from_millis(30));
            }
            Err(e) => return Err(format!("本地回调异常：{e}")),
        }
    }
}

/// Returns `(http_response, Some(Ok(code)))` on a valid callback,
/// `Some(Err(msg))` on an explicit error for the right state, or `None` to
/// keep waiting (wrong path / favicon / mismatched CSRF state).
fn evaluate_request(
    raw: &str,
    expected_state: &str,
) -> (String, Option<Result<String, String>>) {
    let first_line = raw.lines().next().unwrap_or("");
    let mut parts = first_line.split_whitespace();
    let method = parts.next().unwrap_or("");
    let target = parts.next().unwrap_or("");
    if method != "GET" {
        return (http_response(405, "Method Not Allowed", "仅支持 GET"), None);
    }
    let (path, query) = target.split_once('?').unwrap_or((target, ""));
    if path != "/callback" {
        return (http_response(404, "Not Found", "请返回桌面客户端"), None);
    }
    let params = parse_query(query);
    let state = param(&params, "state").unwrap_or_default();
    if state != expected_state {
        return (
            html_page(400, "登录状态不匹配", "本次浏览器回调与客户端会话不一致。请回到桌面客户端重新点击「打开网页登录」。"),
            None,
        );
    }
    if let Some(err) = param(&params, "error") {
        return (
            html_page(400, "登录未完成", &format!("网页端返回错误：{}。你可以关闭此页面并在客户端重试。", html_escape(&err))),
            Some(Err(format!("网页登录返回错误：{err}"))),
        );
    }
    let Some(code) = param(&params, "code").filter(|c| !c.trim().is_empty()) else {
        return (
            html_page(400, "缺少授权码", "回调中没有携带授权码，请回到客户端重试。"),
            None,
        );
    };
    (
        html_page(
            200,
            "登录成功",
            "桌面客户端已完成登录。现在可以关闭此浏览器标签页，回到 AgenticOS 桌面客户端继续使用。",
        ),
        Some(Ok(code)),
    )
}

fn param(params: &[(String, String)], key: &str) -> Option<String> {
    params.iter().find(|(k, _)| k == key).map(|(_, v)| v.clone())
}

fn parse_query(query: &str) -> Vec<(String, String)> {
    query
        .split('&')
        .filter(|s| !s.is_empty())
        .map(|pair| {
            let (k, v) = pair.split_once('=').unwrap_or((pair, ""));
            (percent_decode(k), percent_decode(v))
        })
        .collect()
}

pub fn percent_encode(input: &str) -> String {
    let mut out = String::with_capacity(input.len());
    for b in input.as_bytes() {
        match b {
            b'A'..=b'Z' | b'a'..=b'z' | b'0'..=b'9' | b'-' | b'_' | b'.' | b'~' => {
                out.push(*b as char)
            }
            other => out.push_str(&format!("%{other:02X}")),
        }
    }
    out
}

fn percent_decode(input: &str) -> String {
    let bytes = input.as_bytes();
    let mut out = Vec::with_capacity(bytes.len());
    let mut i = 0;
    while i < bytes.len() {
        match bytes[i] {
            b'%' if i + 2 < bytes.len() => {
                let hex = std::str::from_utf8(&bytes[i + 1..i + 3]).ok();
                if let Some(val) = hex.and_then(|h| u8::from_str_radix(h, 16).ok()) {
                    out.push(val);
                    i += 3;
                    continue;
                }
                out.push(b'%');
                i += 1;
            }
            b'+' => {
                out.push(b' ');
                i += 1;
            }
            other => {
                out.push(other);
                i += 1;
            }
        }
    }
    String::from_utf8_lossy(&out).into_owned()
}

fn html_escape(input: &str) -> String {
    input
        .replace('&', "&amp;")
        .replace('<', "&lt;")
        .replace('>', "&gt;")
        .replace('"', "&quot;")
}

fn http_response(status: u16, reason: &str, body: &str) -> String {
    format!(
        "HTTP/1.1 {status} {reason}\r\nContent-Type: text/plain; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\nCache-Control: no-store\r\n\r\n{body}",
        body.len()
    )
}

fn html_page(status: u16, title: &str, message: &str) -> String {
    let ok = status == 200;
    let badge_color = if ok { "#15803d" } else { "#c2410c" };
    let badge = if ok { "✓" } else { "!" };
    let body = format!(
        r#"<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>{title} - AgenticOS</title><link rel="icon" href="data:,"></head>
<body style="margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#f7f7f5;font-family:'Segoe UI','Microsoft YaHei',system-ui,sans-serif;color:#1f1f1f">
<div style="background:#fff;border:1px solid #e8e8e5;border-radius:16px;padding:40px 44px;max-width:420px;text-align:center;box-shadow:0 12px 32px rgba(0,0,0,.06)">
<div style="width:56px;height:56px;border-radius:50%;margin:0 auto 20px;background:{badge_color}1a;color:{badge_color};font-size:28px;font-weight:700;line-height:56px">{badge}</div>
<h1 style="margin:0 0 12px;font-size:22px">{title}</h1>
<p style="margin:0;color:#6b6b68;font-size:14px;line-height:1.7">{message}</p>
</div></body></html>"#
    );
    format!(
        "HTTP/1.1 {status} OK\r\nContent-Type: text/html; charset=utf-8\r\nContent-Length: {}\r\nConnection: close\r\nCache-Control: no-store\r\n\r\n{body}",
        body.as_bytes().len()
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn percent_roundtrip_handles_url_and_unicode() {
        let raw = "http://127.0.0.1:54321/callback?a=你好&b=1+2";
        assert_eq!(percent_decode(&percent_encode(raw)), raw);
        assert_eq!(percent_decode("a+b%2Bc"), "a b+c");
    }

    #[test]
    fn valid_callback_returns_code_and_closes_with_html() {
        let target = "/callback?code=abc123&state=st-1";
        let raw = format!("GET {target} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n");
        let (resp, outcome) = evaluate_request(&raw, "st-1");
        assert!(resp.starts_with("HTTP/1.1 200"));
        assert_eq!(outcome, Some(Ok("abc123".into())));
    }

    #[test]
    fn wrong_state_or_favicon_keeps_listening() {
        let bad_state = "GET /callback?code=x&state=evil HTTP/1.1\r\n\r\n";
        assert!(evaluate_request(bad_state, "st-1").1.is_none());
        let favicon = "GET /favicon.ico HTTP/1.1\r\n\r\n";
        assert!(evaluate_request(favicon, "st-1").1.is_none());
    }

    #[test]
    fn error_param_with_valid_state_finishes_with_error() {
        let raw = "GET /callback?error=access_denied&state=st-1 HTTP/1.1\r\n\r\n";
        let (resp, outcome) = evaluate_request(raw, "st-1");
        assert!(resp.starts_with("HTTP/1.1 400"));
        assert!(matches!(outcome, Some(Err(_))));
    }

    #[test]
    fn loopback_wait_for_code_end_to_end_over_tcp() {
        let session = prepare_session("http://127.0.0.1:3001").expect("prepare");
        assert!(session.url.contains("redirect_uri=http%3A%2F%2F127.0.0.1%3A"));
        let port = session.listener.local_addr().unwrap().port();
        let state = session.state.clone();
        let cancel = session.cancel.clone();
        let handle = std::thread::spawn(move || wait_for_code(session.listener, &state, cancel));
        std::thread::sleep(Duration::from_millis(60));

        // Wrong state first: server must respond 400 and keep listening.
        let mut s1 = TcpStream::connect(("127.0.0.1", port)).expect("connect 1");
        s1.write_all(b"GET /callback?code=bad&state=wrong HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n")
            .unwrap();
        let mut r1 = String::new();
        s1.read_to_string(&mut r1).unwrap();
        assert!(r1.starts_with("HTTP/1.1 400"));
        drop(s1);

        // Correct state next: returns the code.
        let mut s2 = TcpStream::connect(("127.0.0.1", port)).expect("connect 2");
        let req = format!(
            "GET /callback?code=code-xyz&state={} HTTP/1.1\r\nHost: 127.0.0.1\r\n\r\n",
            session.state
        );
        s2.write_all(req.as_bytes()).unwrap();
        let mut r2 = String::new();
        s2.read_to_string(&mut r2).unwrap();
        assert!(r2.starts_with("HTTP/1.1 200"));
        assert_eq!(handle.join().unwrap(), Ok("code-xyz".to_string()));
    }
}
