//! Structured tool-failure recovery feedback for the desktop agent loop.
//!
//! By default ADK answers a failed tool call with only component/category/code
//! (hiding the message from the model), so the model cannot tell *why* a call
//! failed or how to fix it. ADK's official `on_tool_error` callback lets us supply
//! the fallback `FunctionResponse` instead. We return a bounded, redacted JSON
//! object with an error category, whether a retry makes sense, and a concrete
//! next-step hint — plus a per-run failure tracker that suppresses repeated
//! identical failures before they become a loop.

use std::collections::HashMap;
use std::sync::Mutex;

use regex::RegexBuilder;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};

const MAX_ERROR_CHARS: usize = 600;

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct ToolRecovery {
    pub error_kind: String,
    pub retryable: bool,
    pub hint: String,
}

/// Strip likely credentials from a tool error before sending it to the model
/// provider. Error messages can quote headers, tokens or upstream URLs.
pub fn redact_error(raw: &str) -> String {
    let text = raw.trim();
    let patterns = [
        r"(?i)(api[_-]?key|password|passwd|secret|token|authorization)(\s*[:=]\s*)(\S+)",
        r"(?i)(Bearer\s+)[A-Za-z0-9._-]{8,}",
    ];
    let mut out = text.to_string();
    for pat in patterns {
        if let Ok(re) = RegexBuilder::new(pat).build() {
            out = if pat.contains("Bearer") {
                re.replace_all(&out, "$1<redacted>").into_owned()
            } else {
                re.replace_all(&out, "$1$2<redacted>").into_owned()
            };
        }
    }
    let chars: Vec<char> = out.chars().collect();
    if chars.len() > MAX_ERROR_CHARS {
        format!("{}…", chars[..MAX_ERROR_CHARS].iter().collect::<String>())
    } else {
        out
    }
}

/// Classify a tool failure into a recovery strategy the model can act on.
pub fn classify_tool_failure(tool: &str, raw: &str) -> ToolRecovery {
    let lower = raw.to_ascii_lowercase();
    let has = |pat: &str| lower.contains(pat) || raw.contains(pat);

    if has("not configured") || has("未配置") || has("尚未启用") || has("NOGON_SERVER_URL") {
        return ToolRecovery {
            error_kind: "service_not_configured".into(),
            retryable: false,
            hint: "该服务尚未在服务端启用。请直接告知用户需要管理员配置启用（例如个人搜索需部署 Nogon 并设置 NOGON_SERVER_URL），不要换参数重试。".into(),
        };
    }
    if has("sandbox") || has("沙箱") || has("路径越界") || has("outside") || has("保留目录") || has("白名单") {
        return ToolRecovery {
            error_kind: "sandbox_denied".into(),
            retryable: false,
            hint: "被本地沙箱拦截（路径越界、保留目录或危险命令）。改用工作区内的相对路径，或换用非破坏性命令；不要尝试绕过沙箱。".into(),
        };
    }
    if has("denied") && !has("access is denied") || has("forbidden") || has("permission") || has("unauthorized")
        || has("权限") || has("未授权") || has("审批") || has("rejected") || has("policy")
    {
        return ToolRecovery {
            error_kind: "permission_denied".into(),
            retryable: false,
            hint: "权限/审批未通过。不要换参数或换工具绕过审批；向用户说明需要的权限或调整后的方案。".into(),
        };
    }
    if has("utf-8") || has("utf8") || has("non-utf") || has("binary") {
        return ToolRecovery {
            error_kind: "encoding_unsupported".into(),
            retryable: false,
            hint: "目标不是 UTF-8 文本（可能是二进制或 GBK）。请用 run_command 做编码转换或只输出摘要，不要反复 read_file。".into(),
        };
    }
    if has("not found") || has("no such file") || has("cannot find") || has("找不到") || has("不存在") {
        return ToolRecovery {
            error_kind: "not_found".into(),
            retryable: true,
            hint: "目标不存在。先用 list_dir（path 传 \".\" 或空字符串）或 glob_files 确认真实相对路径，再重试。".into(),
        };
    }
    if has("timed out") || has("timeout") || has("超时") {
        return ToolRecovery {
            error_kind: "timeout".into(),
            retryable: true,
            hint: "执行超时。请缩小范围（更小的子目录/文件、更少的行数、更简单的命令）后再试。".into(),
        };
    }
    if has("empty") || has("invalid") || has("missing") || has("json") || has("parse") || has("invalid_arguments") || has("参数") {
        return ToolRecovery {
            error_kind: "invalid_arguments".into(),
            retryable: true,
            hint: "参数不合法。按工具 Schema 修正参数（例如 path 为非空工作区相对路径、edit_file 的 old_text 必须真实出现在文件中）再调用。".into(),
        };
    }
    if tool == "edit_file" && (has("old_text") || has("匹配") || has("occurrence")) {
        return ToolRecovery {
            error_kind: "edit_target_mismatch".into(),
            retryable: true,
            hint: "edit_file 未找到匹配文本。先用 read_file 读取最新内容，再基于原文精确重试 edit_file。".into(),
        };
    }
    if has("access is denied") || has("拒绝访问") || has("being used by another process") || has("正由另一进程使用") {
        return ToolRecovery {
            error_kind: "io_locked".into(),
            retryable: false,
            hint: "文件被占用或系统级只读。换一个目标文件名写入，或告知用户关闭占用程序。".into(),
        };
    }
    ToolRecovery {
        error_kind: "tool_failed".into(),
        retryable: true,
        hint: "阅读错误信息后调整参数重试一次；若再次失败，换工具或向用户说明卡点，不要反复重试。".into(),
    }
}

/// Tracks failures across a run so identical or runaway failures stop looping.
#[derive(Debug, Default)]
pub struct FailureTracker {
    inner: Mutex<TrackerState>,
}

#[derive(Debug, Default)]
struct TrackerState {
    /// key = tool + argument fingerprint -> failure count
    identical: HashMap<String, u32>,
    /// key = tool name -> total failures in this run
    per_tool: HashMap<String, u32>,
}

fn arg_fingerprint(args: &Value) -> String {
    let s = serde_json::to_string(args).unwrap_or_default();
    s.chars().take(300).collect()
}

impl FailureTracker {
    pub fn new() -> Self {
        Self::default()
    }

    /// Build the JSON FunctionResponse sent back to the model.
    pub fn recovery_response(&self, tool: &str, args: &Value, raw_error: &str) -> Value {
        let mut recovery = classify_tool_failure(tool, raw_error);
        let mut guard = self.inner.lock().unwrap_or_else(|e| e.into_inner());
        let key = format!("{}:{}", tool, arg_fingerprint(args));
        let identical = {
            let entry = guard.identical.entry(key).or_insert(0);
            *entry += 1;
            *entry
        };
        let tool_total = {
            let entry = guard.per_tool.entry(tool.to_string()).or_insert(0);
            *entry += 1;
            *entry
        };
        drop(guard);

        let mut extra = String::new();
        if identical >= 2 {
            recovery.retryable = false;
            extra.push_str(&format!(
                "【熔断】相同参数已连续失败 {} 次，禁止再用同样参数调用本工具，必须改变方法。", identical
            ));
        } else if tool_total >= 3 {
            extra.push_str(&format!(
                "【警告】工具 {} 本轮已累计失败 {} 次，建议换工具或先向用户汇报卡点。", tool, tool_total
            ));
        }

        json!({
            "ok": false,
            "tool": tool,
            "error_kind": recovery.error_kind,
            "retryable": recovery.retryable,
            "error": redact_error(raw_error),
            "hint": format!("{extra}{}", recovery.hint),
        })
    }
}

/// Build the official ADK `OnToolErrorCallback` for an agent run.
pub fn tool_error_callback(
    tracker: std::sync::Arc<FailureTracker>,
) -> adk_core::OnToolErrorCallback {
    Box::new(move |_ctx, tool, args, error| {
        let tracker = tracker.clone();
        Box::pin(async move {
            let response = tracker.recovery_response(tool.name(), &args, &error);
            Ok(Some(response))
        })
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn redact_strips_tokens_and_truncates() {
        let s = redact_error("failed: api_key=sk-1234567890 secret: abcxyz");
        assert!(!s.contains("sk-1234567890") && !s.contains("abcxyz"), "{s}");
        assert!(s.contains("<redacted>"));
        let long = "中文".repeat(500);
        assert!(redact_error(&long).chars().count() <= 601);
    }

    #[test]
    fn classifies_common_failures_with_retry_policy() {
        assert_eq!(classify_tool_failure("read_file", "路径越界").error_kind, "sandbox_denied");
        assert!(!classify_tool_failure("read_file", "permission denied").retryable);
        assert!(classify_tool_failure("read_file", "file not found").retryable);
        assert_eq!(classify_tool_failure("read_file", "invalid UTF-8").error_kind, "encoding_unsupported");
        assert!(classify_tool_failure("run_command", "command timed out after 30s").retryable);
        assert_eq!(classify_tool_failure("read_file", "path must not be empty").error_kind, "invalid_arguments");
        let unconfigured = classify_tool_failure("nogon_search", "NOGON_SERVER_URL 未配置");
        assert_eq!(unconfigured.error_kind, "service_not_configured");
        assert!(!unconfigured.retryable);
    }

    #[test]
    fn identical_failures_trip_circuit_breaker() {
        let tracker = FailureTracker::new();
        let args = json!({ "path": "missing.txt" });
        let first = tracker.recovery_response("read_file", &args, "file not found");
        assert_eq!(first["retryable"], true);
        let second = tracker.recovery_response("read_file", &args, "file not found");
        assert_eq!(second["retryable"], false);
        assert!(second["hint"].as_str().unwrap().contains("熔断"));
        let different = tracker.recovery_response("read_file", &json!({ "path": "other.txt" }), "file not found");
        assert_eq!(different["retryable"], true, "different args are not tripped yet");
    }
}
