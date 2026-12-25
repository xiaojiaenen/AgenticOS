//! Deterministic verification loop for the desktop harness.
//!
//! `run_checks` gives the model runnable ground truth (cargo test / npm lint /
//! pytest) instead of letting it declare success on a hunch. Failures return
//! the captured output with an explicit repair hint so the agent can iterate.

use std::path::Path;
use std::sync::Arc;

use adk_core::{AdkError, Tool, ToolContext};
use adk_tool::FunctionTool;
use serde::{Deserialize, Serialize};
use serde_json::{self, Value, json};
use tokio::sync::mpsc;

use crate::events::CoreEvent;
use crate::sandbox::{LocalSandbox, SandboxExecResult};
use crate::tools::truncate_output_str;

const MAX_CHECK_OUTPUT_CHARS: usize = 4_000;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CheckSpec {
    pub name: String,
    pub command: String,
    pub timeout_secs: u64,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CheckResult {
    pub name: String,
    pub command: String,
    pub passed: bool,
    pub exit_code: Option<i32>,
    pub denied: bool,
    pub output: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct VerifyReport {
    pub passed: usize,
    pub failed: usize,
    pub skipped: bool,
    pub results: Vec<CheckResult>,
}

/// Detect available check commands from conventional project manifests.
pub fn detect_checks(workspace: &Path) -> Vec<CheckSpec> {
    let mut checks = Vec::new();
    if workspace.join("Cargo.toml").is_file() {
        checks.push(CheckSpec {
            name: "cargo test".into(),
            command: "cargo test".into(),
            timeout_secs: 120,
        });
    }
    if workspace.join("package.json").is_file() {
        let scripts = std::fs::read_to_string(workspace.join("package.json")).unwrap_or_default();
        if scripts.contains("\"lint\"") {
            checks.push(CheckSpec {
                name: "npm run lint".into(),
                command: "npm run lint".into(),
                timeout_secs: 60,
            });
        }
        if scripts.contains("\"test\"") {
            checks.push(CheckSpec {
                name: "npm test".into(),
                command: "npm test -- --run".into(),
                timeout_secs: 90,
            });
        }
    }
    if workspace.join("pyproject.toml").is_file()
        || workspace.join("pytest.ini").is_file()
        || workspace.join("requirements.txt").is_file()
    {
        checks.push(CheckSpec {
            name: "pytest".into(),
            command: "pytest -q".into(),
            timeout_secs: 120,
        });
    }
    if workspace.join("Makefile").is_file() {
        checks.push(CheckSpec {
            name: "make test".into(),
            command: "make test".into(),
            timeout_secs: 90,
        });
    }
    checks
}

fn format_output(res: &SandboxExecResult) -> String {
    let mut out = String::new();
    if !res.decision.allowed {
        out.push_str(&res.decision.reason);
    } else {
        if !res.stdout.trim().is_empty() {
            out.push_str(res.stdout.trim());
        }
        if !res.stderr.trim().is_empty() {
            if !out.is_empty() {
                out.push('\n');
            }
            out.push_str(res.stderr.trim());
        }
    }
    let (out, _) = truncate_output_str(&out, MAX_CHECK_OUTPUT_CHARS);
    out
}

pub async fn run_checks(sandbox: &LocalSandbox, checks: &[CheckSpec]) -> VerifyReport {
    if checks.is_empty() {
        return VerifyReport { passed: 0, failed: 0, skipped: true, results: Vec::new() };
    }
    let mut results = Vec::new();
    for spec in checks {
        let res = sandbox.exec(&spec.command, spec.timeout_secs).await;
        let denied = !res.decision.allowed;
        let passed = !denied && res.exit_code == Some(0);
        results.push(CheckResult {
            name: spec.name.clone(),
            command: spec.command.clone(),
            passed,
            exit_code: res.exit_code,
            denied,
            output: format_output(&res),
        });
    }
    let passed = results.iter().filter(|r| r.passed).count();
    let failed = results.len() - passed;
    VerifyReport { passed, failed, skipped: false, results }
}

pub fn verify_tools(sandbox: LocalSandbox, events: mpsc::UnboundedSender<CoreEvent>) -> Vec<Arc<dyn Tool>> {
    let run_sandbox = sandbox.clone();
    let run_events = events;
    let run = FunctionTool::new(
        "run_checks",
        "Run deterministic checks (cargo test / npm lint / pytest / make test) detected \
         from the workspace inside the local sandbox. Call after code edits to verify \
         the result before reporting completion; fix reported failures and re-run.",
        move |_ctx: Arc<dyn ToolContext>, args: Value| {
            let sandbox = run_sandbox.clone();
            let events = run_events.clone();
            async move {
                let command = args.get("command").and_then(Value::as_str).map(str::to_string);
                let checks = match command {
                    Some(cmd) => vec![CheckSpec {
                        name: cmd.clone(),
                        command: cmd,
                        timeout_secs: 120,
                    }],
                    None => detect_checks(sandbox.root()),
                };
                let report = run_checks(&sandbox, &checks).await;
                let summary = if report.skipped {
                    "未检测到可自动运行的检查（可传 command 参数显式指定）".to_string()
                } else {
                    format!(
                        "本地验证：{} 通过 / {} 失败",
                        report.passed, report.failed
                    )
                };
                let _ = events.send(CoreEvent::Notice { text: summary.clone() });
                let mut value = serde_json::to_value(&report)
                    .map_err(|e| AdkError::tool(format!("verify serialize failed: {e}")))?;
                if report.failed > 0 {
                    value["hint"] = json!(
                        "验证未通过：阅读每个检查的 output，修复问题后重新调用 run_checks；不要仅凭推测宣布完成。"
                    );
                }
                Ok(value)
            }
        },
    )
    .with_parameters_schema::<RunChecksArgs>();

    vec![Arc::new(run)]
}

#[derive(schemars::JsonSchema, serde::Serialize)]
#[allow(dead_code)]
struct RunChecksArgs {
    /// Optional explicit command to run inside the local sandbox.
    #[serde(default)]
    command: Option<String>,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn detects_checks_by_manifest() {
        let root = std::env::temp_dir().join(format!("agenticos-verify-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        assert!(detect_checks(&root).is_empty());
        std::fs::write(root.join("Cargo.toml"), "[package]\n").unwrap();
        std::fs::write(root.join("package.json"), r#"{"scripts":{"lint":"eslint .","test":"vitest"}}"#).unwrap();
        let checks = detect_checks(&root);
        let names: Vec<&str> = checks.iter().map(|c| c.name.as_str()).collect();
        assert!(names.contains(&"cargo test"));
        assert!(names.contains(&"npm run lint"));
        assert!(names.contains(&"npm test"));
        let _ = std::fs::remove_dir_all(&root);
    }

    #[tokio::test]
    async fn run_checks_reports_denied_command() {
        let sandbox = LocalSandbox::new(std::env::temp_dir(), crate::sandbox::SandboxMode::Standard);
        let report = run_checks(
            &sandbox,
            &[CheckSpec { name: "danger".into(), command: "del /s /q *".into(), timeout_secs: 5 }],
        )
        .await;
        assert_eq!(report.failed, 1);
        assert!(report.results[0].denied);
        assert!(report.results[0].output.contains("危险命令"));
    }
}
