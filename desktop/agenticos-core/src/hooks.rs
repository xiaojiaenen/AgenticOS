//! Local lifecycle hooks for the desktop harness.
//!
//! Hooks are configured per workspace in `.agenticos/hooks.json`:
//!
//! ```json
//! { "hooks": [
//!   { "point": "pre_tool_use", "matcher": "run_command", "command": "python scripts/check_cmd.py", "timeout_secs": 5 }
//! ] }
//! ```
//!
//! `pre_tool_use` failures fail closed (deny the tool call); `post_tool_use` and
//! `stop` are observational. Hook commands run inside the same
//! [`LocalSandbox`](crate::sandbox::LocalSandbox) as tools — never on the cloud.
//! Context is passed via `AGENTICOS_HOOK_*` environment variables.

use std::path::Path;
use std::sync::Arc;

use adk_core::{PolicyCall, PolicyDecision, ToolPolicy, ToolPolicyRequest, async_trait};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use tokio::sync::mpsc;

use crate::events::CoreEvent;
use crate::policy::OnlineToolPolicy;
use crate::sandbox::{DEFAULT_COMMAND_TIMEOUT_SECS, LocalSandbox, SandboxExecResult};
use crate::tools::truncate_output_str;

const HOOK_CONFIG: &str = ".agenticos/hooks.json";
const MAX_HOOK_CONTEXT_CHARS: usize = 3_000;
const MAX_HOOK_MESSAGE_CHARS: usize = 600;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum HookPoint {
    PreToolUse,
    PostToolUse,
    Stop,
}

impl HookPoint {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::PreToolUse => "pre_tool_use",
            Self::PostToolUse => "post_tool_use",
            Self::Stop => "stop",
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct HookRule {
    pub point: HookPoint,
    /// `"*"` or comma-separated tool names.
    #[serde(default = "default_matcher")]
    pub matcher: String,
    pub command: String,
    #[serde(default = "default_timeout")]
    pub timeout_secs: u64,
}

fn default_matcher() -> String {
    "*".into()
}

fn default_timeout() -> u64 {
    5
}

#[derive(Debug, Clone, Serialize, Deserialize)]
struct HookFile {
    #[serde(default)]
    hooks: Vec<HookRule>,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct HookOutcome {
    pub allowed: bool,
    pub message: String,
}

impl HookOutcome {
    fn allow() -> Self {
        Self { allowed: true, message: String::new() }
    }
}

#[derive(Debug, Clone)]
pub struct HookRegistry {
    rules: Vec<HookRule>,
    sandbox: LocalSandbox,
    events: Option<mpsc::UnboundedSender<CoreEvent>>,
}

impl HookRegistry {
    pub fn empty(sandbox: LocalSandbox, events: mpsc::UnboundedSender<CoreEvent>) -> Self {
        Self { rules: Vec::new(), sandbox, events: Some(events) }
    }

    /// Load hooks from `<workspace>/.agenticos/hooks.json`. A missing or broken
    /// config simply leaves no user hooks; the built-in sandbox guard remains.
    pub async fn load(workspace: &Path, sandbox: LocalSandbox, events: mpsc::UnboundedSender<CoreEvent>) -> Self {
        let mut registry = Self::empty(sandbox, events);
        let path = workspace.join(HOOK_CONFIG);
        let Ok(raw) = tokio::fs::read_to_string(&path).await else {
            return registry;
        };
        registry.parse_config(&raw);
        registry
    }

    /// Synchronous variant used when rebuilding the runner.
    pub fn load_sync(workspace: &Path, sandbox: LocalSandbox, events: mpsc::UnboundedSender<CoreEvent>) -> Self {
        let mut registry = Self::empty(sandbox, events);
        let Ok(raw) = std::fs::read_to_string(workspace.join(HOOK_CONFIG)) else {
            return registry;
        };
        registry.parse_config(&raw);
        registry
    }

    fn parse_config(&mut self, raw: &str) {
        let parsed: Result<HookFile, _> = serde_json::from_str(raw)
            .or_else(|_| serde_json::from_str::<Vec<HookRule>>(raw).map(|hooks| HookFile { hooks }));
        match parsed {
            Ok(file) => self.rules = file.hooks,
            Err(err) => self.notice(format!("hooks.json 解析失败，已忽略自定义钩子：{err}")),
        }
    }

    pub fn rules(&self) -> &[HookRule] {
        &self.rules
    }

    fn notice(&self, text: impl Into<String>) {
        if let Some(tx) = &self.events {
            let _ = tx.send(CoreEvent::Notice { text: text.into() });
        }
    }

    fn emit(&self, point: HookPoint, rule: &HookRule, result: &SandboxExecResult) {
        let mut message = if result.decision.allowed {
            result.stdout.trim().to_string()
        } else {
            result.decision.reason.clone()
        };
        if !result.stderr.trim().is_empty() && message.is_empty() {
            message = result.stderr.trim().to_string();
        }
        let (message, _) = truncate_output_str(&message, MAX_HOOK_MESSAGE_CHARS);
        if let Some(tx) = &self.events {
            let _ = tx.send(CoreEvent::HookEvent {
                point: point.as_str().into(),
                rule: rule.command.clone(),
                ok: result.decision.allowed && result.exit_code == Some(0),
                message,
            });
        }
    }

    pub async fn run(&self, point: HookPoint, tool: &str, context: Value) -> HookOutcome {
        let context_str = context.to_string();
        let (context_str, _) = truncate_output_str(&context_str, MAX_HOOK_CONTEXT_CHARS);
        let env = [
            ("AGENTICOS_HOOK_POINT", point.as_str().to_string()),
            ("AGENTICOS_HOOK_TOOL", tool.to_string()),
            ("AGENTICOS_HOOK_CONTEXT", context_str),
        ];
        for rule in &self.rules {
            if rule.point != point || !matches_tool(&rule.matcher, tool) {
                continue;
            }
            let timeout = rule.timeout_secs.max(1).min(DEFAULT_COMMAND_TIMEOUT_SECS);
            let result = self.sandbox.exec_with_env(&rule.command, timeout, &env).await;
            self.emit(point, rule, &result);
            let ok = result.decision.allowed && result.exit_code == Some(0);
            if !ok && point == HookPoint::PreToolUse {
                let reason = if result.decision.allowed {
                    format!(
                        "PreToolUse 钩子拒绝执行 {tool}：{}",
                        first_line(&result.stderr, &result.stdout)
                    )
                } else {
                    format!("PreToolUse 钩子被本地沙箱拦截：{}", result.decision.reason)
                };
                return HookOutcome { allowed: false, message: reason };
            }
        }
        HookOutcome::allow()
    }
}

fn matches_tool(matcher: &str, tool: &str) -> bool {
    matcher
        .split(',')
        .map(str::trim)
        .any(|m| m == "*" || m == tool)
}

fn first_line(stderr: &str, stdout: &str) -> String {
    let text = if !stderr.trim().is_empty() { stderr } else { stdout };
    let (line, _) = truncate_output_str(text.lines().next().unwrap_or("exit != 0"), 200);
    line
}

/// Wraps online authorization with `PreToolUse` hooks so a local hook can
/// deny a tool call before it reaches the server or the tool handler.
#[derive(Debug)]
pub struct HookedToolPolicy {
    inner: OnlineToolPolicy,
    hooks: Arc<HookRegistry>,
}

impl HookedToolPolicy {
    pub fn new(inner: OnlineToolPolicy, hooks: Arc<HookRegistry>) -> Self {
        Self { inner, hooks }
    }

    async fn evaluate_inner(&self, request: &ToolPolicyRequest, origin: &str) -> PolicyDecision {
        let outcome = self
            .hooks
            .run(HookPoint::PreToolUse, &request.tool_name, request.args.clone())
            .await;
        if !outcome.allowed {
            return PolicyDecision::deny(outcome.message);
        }
        self.inner.authorize_for_origin(request, origin).await
    }
}

#[async_trait]
impl ToolPolicy for HookedToolPolicy {
    async fn evaluate(&self, request: &ToolPolicyRequest) -> PolicyDecision {
        self.evaluate_inner(request, "local").await
    }

    async fn evaluate_call(
        &self,
        request: &ToolPolicyRequest,
        call: &PolicyCall<'_>,
    ) -> PolicyDecision {
        let origin = call.origin.map(|o| o.source.as_str()).unwrap_or("local");
        self.evaluate_inner(request, origin).await
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[test]
    fn matcher_supports_wildcard_and_lists() {
        assert!(matches_tool("*", "write_file"));
        assert!(matches_tool("run_command, write_file", "write_file"));
        assert!(!matches_tool("run_command", "write_file"));
    }

    #[test]
    fn hook_file_parses_both_shapes() {
        let (tx, mut rx) = mpsc::unbounded_channel();
        let mut a = HookRegistry::empty(
            LocalSandbox::new(std::env::temp_dir(), crate::sandbox::SandboxMode::Standard),
            tx.clone(),
        );
        a.parse_config(
            r#"{"hooks":[{"point":"pre_tool_use","matcher":"run_command","command":"echo ok"}]}"#,
        );
        assert_eq!(a.rules().len(), 1);
        assert_eq!(a.rules()[0].point, HookPoint::PreToolUse);
        assert_eq!(a.rules()[0].matcher, "run_command");
        assert!(rx.try_recv().is_err());

        let mut b = HookRegistry::empty(
            LocalSandbox::new(std::env::temp_dir(), crate::sandbox::SandboxMode::Standard),
            tx,
        );
        b.parse_config(r#"[{"point":"stop","command":"echo done"}]"#);
        assert_eq!(b.rules()[0].point, HookPoint::Stop);
        assert_eq!(b.rules()[0].matcher, "*");
    }

    #[tokio::test]
    async fn pre_tool_use_hook_denies_on_nonzero_exit() {
        let root = std::env::temp_dir();
        let (tx, mut rx) = mpsc::unbounded_channel();
        let hooks = HookRegistry {
            rules: vec![HookRule {
                point: HookPoint::PreToolUse,
                matcher: "run_command".into(),
                command: "exit /b 7".into(),
                timeout_secs: 5,
            }],
            sandbox: LocalSandbox::new(root, crate::sandbox::SandboxMode::Standard),
            events: Some(tx),
        };
        let outcome = hooks.run(HookPoint::PreToolUse, "run_command", json!({})).await;
        assert!(!outcome.allowed);
        assert!(outcome.message.contains("PreToolUse"));
        assert!(matches!(rx.recv().await, Some(CoreEvent::HookEvent { ok: false, .. })));
    }

    #[tokio::test]
    async fn post_tool_use_hook_is_observational() {
        let root = std::env::temp_dir();
        let (tx, mut rx) = mpsc::unbounded_channel();
        let hooks = HookRegistry {
            rules: vec![HookRule {
                point: HookPoint::PostToolUse,
                matcher: "*".into(),
                command: "exit /b 3".into(),
                timeout_secs: 5,
            }],
            sandbox: LocalSandbox::new(root, crate::sandbox::SandboxMode::Standard),
            events: Some(tx),
        };
        let outcome = hooks.run(HookPoint::PostToolUse, "write_file", json!({"path":"a.txt"})).await;
        assert!(outcome.allowed);
        assert!(matches!(rx.recv().await, Some(CoreEvent::HookEvent { ok: false, point, .. }) if point == "post_tool_use"));
    }
}
