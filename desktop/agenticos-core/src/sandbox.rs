//! Local-first desktop sandbox.
//!
//! This is the desktop execution boundary and it is **entirely local**: the
//! AgenticOS server never runs desktop commands or provides a sandbox for the
//! desktop client. Cloud sandbox settings (`SANDBOX_BACKEND`) only apply to
//! web sessions.
//!
//! Standard mode enforces:
//! - workspace-confined path resolution (no absolute paths, `..`, or symlink escapes),
//! - destructive command blocking on Windows,
//! - sanitized child environment, 30s command timeout, bounded output.
//!
//! Strict mode additionally restricts shell commands to an explicit allowlist
//! of common dev tools. This is a deterministic command/path guard, not an
//! OS-level kernel isolation boundary; the UI documents that distinction.

use std::path::{Component, Path, PathBuf};
use std::time::Duration;

use serde::{Deserialize, Serialize};
use tokio::sync::mpsc;

use crate::events::CoreEvent;
use crate::tools::{MAX_TOOL_OUTPUT_CHARS, truncate_output_str};

/// Maximum single file write permitted by the local sandbox (2 MiB).
pub const MAX_WRITE_BYTES: usize = 2 * 1024 * 1024;
/// Default shell timeout in seconds.
pub const DEFAULT_COMMAND_TIMEOUT_SECS: u64 = 30;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize, Default)]
#[serde(rename_all = "snake_case")]
pub enum SandboxMode {
    /// Workspace confinement + destructive command deny-list (default).
    #[default]
    Standard,
    /// Standard plus an explicit executable allowlist and tighter limits.
    Strict,
}

impl SandboxMode {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Standard => "standard",
            Self::Strict => "strict",
        }
    }

    pub fn parse(value: &str) -> Self {
        match value.trim().to_ascii_lowercase().as_str() {
            "strict" => Self::Strict,
            _ => Self::Standard,
        }
    }
}

/// Audit record emitted for every sandbox decision (allow or deny).
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct SandboxDecision {
    pub operation: String,
    pub target: String,
    pub allowed: bool,
    pub reason: String,
    pub mode: SandboxMode,
}

impl SandboxDecision {
    fn allow(operation: &str, target: &str, mode: SandboxMode) -> Self {
        Self {
            operation: operation.into(),
            target: target.into(),
            allowed: true,
            reason: String::new(),
            mode,
        }
    }

    fn deny(operation: &str, target: &str, reason: impl Into<String>, mode: SandboxMode) -> Self {
        Self {
            operation: operation.into(),
            target: target.into(),
            allowed: false,
            reason: reason.into(),
            mode,
        }
    }
}

#[derive(Debug, Clone)]
pub struct SandboxExecResult {
    pub exit_code: Option<i32>,
    pub stdout: String,
    pub stderr: String,
    pub truncated: bool,
    pub timed_out: bool,
    pub decision: SandboxDecision,
}

/// Destructive / policy-forbidden command patterns (case-insensitive substrings).
const DENIED_COMMAND_PATTERNS: &[&str] = &[
    "del /s", "del /q", "rmdir /s", "rd /s", "format ", "diskpart", "shutdown",
    "reg delete", "taskkill /f", "bcdedit", "vssadmin", "cipher /w",
    "powershell -enc", "powershell -encodedcommand", "pwsh -enc",
    "invoke-expression", "iex(", " | iex", "start-process",
    "remove-item -recurse", "remove-item -force", "rm -rf", "mkfs",
    ":(){ :|:& };:", "clip.exe", "net user ", "net localgroup ",
];

/// Executables allowed in strict mode (first token of the command).
const STRICT_ALLOWLIST: &[&str] = &[
    "dir", "type", "findstr", "echo", "where", "cd", "cls", "chcp",
    "python", "python3", "py", "node", "npm", "npx", "pnpm", "yarn",
    "cargo", "rustc", "rustfmt", "clippy-driver", "git", "pytest",
    "pip", "uv", "make", "cmake", "msbuild", "dotnet", "go", "java",
    "javac", "mvn", "gradle", "tsc", "eslint", "vite",
];

#[derive(Debug, Clone)]
pub struct LocalSandbox {
    root: PathBuf,
    mode: SandboxMode,
    events: Option<mpsc::UnboundedSender<CoreEvent>>,
}

impl LocalSandbox {
    pub fn new(root: PathBuf, mode: SandboxMode) -> Self {
        Self { root, mode, events: None }
    }

    pub fn with_events(mut self, events: mpsc::UnboundedSender<CoreEvent>) -> Self {
        self.events = Some(events);
        self
    }

    pub fn root(&self) -> &Path {
        &self.root
    }

    pub fn mode(&self) -> SandboxMode {
        self.mode
    }

    pub fn set_mode(&mut self, mode: SandboxMode) {
        self.mode = mode;
    }

    fn audit(&self, decision: SandboxDecision) -> SandboxDecision {
        if let Some(tx) = &self.events {
            let _ = tx.send(CoreEvent::SandboxDecision { decision: decision.clone() });
        }
        decision
    }

    /// Resolve a workspace-relative path with canonicalization so symlinks and
    /// junctions cannot escape the sandbox root.
    pub fn resolve(&self, rel: &str) -> Result<PathBuf, String> {
        let path = Path::new(rel);
        if rel.trim().is_empty() || rel.contains('\0') {
            return Err("路径不能为空或包含非法字符".into());
        }
        if path.is_absolute() || path.components().any(|c| matches!(c, Component::ParentDir)) {
            return Err("路径越界：只允许访问工作区内的相对路径".into());
        }
        if path.components().any(|c| matches!(c, Component::Prefix(_) | Component::RootDir)) {
            return Err("路径越界：不允许盘符或根目录路径".into());
        }
        let root = self.root.canonicalize().map_err(|e| {
            format!("无法解析沙箱根目录：{e}")
        })?;
        let candidate = self.root.join(path);
        // Canonicalize the deepest existing ancestor, then append the missing
        // tail verbatim. This catches symlink/junction escapes even for new files.
        let mut ancestor = candidate.as_path();
        let mut missing = Vec::new();
        while !ancestor.exists() {
            let name = ancestor.file_name().ok_or_else(|| "路径越界".to_string())?;
            missing.push(name.to_os_string());
            ancestor = ancestor.parent().ok_or_else(|| "路径越界".to_string())?;
        }
        let canonical_ancestor = ancestor.canonicalize().map_err(|e| {
            format!("无法解析路径：{e}")
        })?;
        let mut resolved = canonical_ancestor;
        for part in missing.into_iter().rev() {
            resolved.push(part);
        }
        if !resolved.starts_with(&root) {
            return Err("路径越界：符号链接或目录联接指向工作区之外".into());
        }
        Ok(resolved)
    }

    /// Check a file write (path + size + reserved metadata directory).
    pub fn check_write(&self, rel: &str, bytes: usize) -> SandboxDecision {
        let target = rel.replace('\\', "/");
        if target.starts_with(".agenticos/") || target == ".agenticos" {
            return self.audit(SandboxDecision::deny(
                "write_file",
                &target,
                "本地沙箱保留目录 .agenticos/ 不允许 Agent 写入",
                self.mode,
            ));
        }
        if bytes > MAX_WRITE_BYTES {
            return self.audit(SandboxDecision::deny(
                "write_file",
                &target,
                format!("单次写入超过 {} 字节上限", MAX_WRITE_BYTES),
                self.mode,
            ));
        }
        let decision = match self.resolve(rel) {
            Ok(_) => SandboxDecision::allow("write_file", &target, self.mode),
            Err(reason) => SandboxDecision::deny("write_file", &target, reason, self.mode),
        };
        self.audit(decision)
    }

    /// Check a shell command before execution. Returns a denial reason or None.
    pub fn check_command(&self, command: &str) -> Option<String> {
        let decision = self.check_command_decision(command);
        if decision.allowed { None } else { Some(decision.reason) }
    }

    pub fn check_command_decision(&self, command: &str) -> SandboxDecision {
        let lower = command.to_ascii_lowercase();
        for pattern in DENIED_COMMAND_PATTERNS {
            if lower.contains(pattern) {
                return self.audit(SandboxDecision::deny(
                    "run_command",
                    command,
                    format!("本地沙箱已拦截危险命令片段：{pattern}"),
                    self.mode,
                ));
            }
        }
        if self.mode == SandboxMode::Strict {
            let first = first_executable(command).to_ascii_lowercase();
            if !first.is_empty() && !STRICT_ALLOWLIST.contains(&first.as_str()) {
                return self.audit(SandboxDecision::deny(
                    "run_command",
                    command,
                    format!("严格沙箱仅允许白名单命令，已拦截：{first}（可在设置中切换标准模式）"),
                    self.mode,
                ));
            }
        }
        self.audit(SandboxDecision::allow("run_command", command, self.mode))
    }

    /// Execute a shell command entirely on this machine inside the workspace.
    /// Never contacts the cloud sandbox.
    pub async fn exec(&self, command: &str, timeout_secs: u64) -> SandboxExecResult {
        self.exec_with_env(command, timeout_secs, &[]).await
    }

    /// Same as [`Self::exec`], with extra environment variables for harness hooks.
    pub async fn exec_with_env(
        &self,
        command: &str,
        timeout_secs: u64,
        extra_env: &[(&str, String)],
    ) -> SandboxExecResult {
        let timeout_secs = if self.mode == SandboxMode::Strict {
            timeout_secs.min(20)
        } else {
            timeout_secs.min(DEFAULT_COMMAND_TIMEOUT_SECS)
        };
        let pre = self.check_command_decision(command);
        if !pre.allowed {
            return SandboxExecResult {
                exit_code: None,
                stdout: String::new(),
                stderr: String::new(),
                truncated: false,
                timed_out: false,
                decision: pre,
            };
        }
        let dir = match self.root.canonicalize() {
            Ok(d) => d,
            Err(e) => {
                return SandboxExecResult {
                    exit_code: None,
                    stdout: String::new(),
                    stderr: String::new(),
                    truncated: false,
                    timed_out: false,
                    decision: self.audit(SandboxDecision::deny(
                        "run_command",
                        command,
                        format!("无法解析工作区：{e}"),
                        self.mode,
                    )),
                };
            }
        };
        let mut cmd = tokio::process::Command::new("cmd");
        cmd.arg("/D").arg("/S").arg("/C");
        #[cfg(windows)]
        {
            // Pass the whole command verbatim inside one outer quote pair so cmd
            // strips only the outer quotes. `.arg()` would escape inner quotes as
            // `\"`, which cmd.exe passes literally and breaks quoted commands.
            cmd.raw_arg(format!("\"{command}\""));
        }
        #[cfg(not(windows))]
        {
            cmd.arg(command);
        }
        cmd.current_dir(&dir)
            .env_remove("AWS_SECRET_ACCESS_KEY")
            .env_remove("GITHUB_TOKEN")
            .env_remove("OPENAI_API_KEY")
            .env_remove("ANTHROPIC_API_KEY")
            .kill_on_drop(true);
        for (key, value) in extra_env {
            if key.starts_with("AGENTICOS_") {
                cmd.env(key, value);
            }
        }
        let output = tokio::time::timeout(Duration::from_secs(timeout_secs), cmd.output()).await;
        match output {
            Err(_) => SandboxExecResult {
                exit_code: None,
                stdout: String::new(),
                stderr: String::new(),
                truncated: false,
                timed_out: true,
                decision: self.audit(SandboxDecision::deny(
                    "run_command",
                    command,
                    format!("命令超时（{} 秒）已被本地沙箱终止", timeout_secs),
                    self.mode,
                )),
            },
            Ok(Err(e)) => SandboxExecResult {
                exit_code: None,
                stdout: String::new(),
                stderr: String::new(),
                truncated: false,
                timed_out: false,
                    decision: self.audit(SandboxDecision::deny(
                        "run_command",
                        command,
                        format!("本地命令启动失败：{e}"),
                        self.mode,
                    )),
            },
            Ok(Ok(out)) => {
                let (stdout, out_trunc) = truncate_output_str(
                    &String::from_utf8_lossy(&out.stdout),
                    MAX_TOOL_OUTPUT_CHARS,
                );
                let (stderr, err_trunc) = truncate_output_str(
                    &String::from_utf8_lossy(&out.stderr),
                    MAX_TOOL_OUTPUT_CHARS,
                );
                SandboxExecResult {
                    exit_code: out.status.code(),
                    stdout,
                    stderr,
                    truncated: out_trunc || err_trunc,
                    timed_out: false,
                    decision: self.audit(SandboxDecision::allow("run_command", command, self.mode)),
                }
            }
        }
    }
}

fn first_executable(command: &str) -> String {
    let trimmed = command.trim_start();
    // A quoted executable may contain spaces: "C:\Program Files\Python\python.exe".
    let token = if trimmed.starts_with('"') {
        match trimmed[1..].find('"') {
            Some(end) => trimmed[1..1 + end].to_string(),
            None => trimmed[1..].to_string(),
        }
    } else {
        trimmed
            .char_indices()
            .take_while(|(_, ch)| !ch.is_whitespace())
            .map(|(_, ch)| ch)
            .collect()
    };
    // Strip any leading path (C:\...\python.exe) and the .exe suffix.
    let token = token.rsplit(['\\', '/']).next().unwrap_or(&token);
    token.trim_end_matches(".exe").to_ascii_lowercase()
}

#[cfg(test)]
mod tests {
    use super::*;

    fn sandbox(mode: SandboxMode) -> LocalSandbox {
        LocalSandbox::new(std::env::temp_dir(), mode)
    }

    #[test]
    fn sandbox_modes_roundtrip() {
        assert_eq!(SandboxMode::parse("strict"), SandboxMode::Strict);
        assert_eq!(SandboxMode::parse("standard"), SandboxMode::Standard);
        assert_eq!(SandboxMode::Strict.as_str(), "strict");
    }

    #[test]
    fn resolve_blocks_absolute_parent_and_nul() {
        let sb = sandbox(SandboxMode::Standard);
        assert!(sb.resolve("a/b.txt").is_ok());
        assert!(sb.resolve("../escape.txt").is_err());
        assert!(sb.resolve("C:/Windows/win.ini").is_err());
        assert!(sb.resolve("/etc/passwd").is_err());
        assert!(sb.resolve("a\0b").is_err());
    }

    #[test]
    fn check_write_blocks_reserved_dir_and_oversize() {
        let sb = sandbox(SandboxMode::Standard);
        assert!(!sb.check_write(".agenticos/hooks.json", 10).allowed);
        assert!(!sb.check_write("big.bin", MAX_WRITE_BYTES + 1).allowed);
        assert!(sb.check_write("notes.txt", 10).allowed);
        assert!(!sb.check_write("../outside.txt", 10).allowed);
    }

    #[test]
    fn check_command_blocks_destructive_and_strict_allowlist() {
        let std_sb = sandbox(SandboxMode::Standard);
        assert!(std_sb.check_command("echo hello").is_none());
        assert!(std_sb.check_command("del /s /q *").is_some());
        assert!(std_sb.check_command("powershell -enc ZQBjAGgAbwA=").is_some());
        assert!(std_sb.check_command("Remove-Item -Recurse -Force .").is_some());

        let strict_sb = sandbox(SandboxMode::Strict);
        assert!(strict_sb.check_command("cargo test").is_none());
        assert!(strict_sb.check_command("\"C:/Program Files/Python/python.exe\" -V").is_none());
        assert!(strict_sb.check_command("format C:").is_some());
        assert!(strict_sb.check_command("certutil -decode a b").is_some());
    }

    #[tokio::test]
    async fn exec_reports_denial_without_spawning() {
        let sb = sandbox(SandboxMode::Standard);
        let res = sb.exec("del /s /q *", 5).await;
        assert!(!res.decision.allowed);
        assert!(res.decision.reason.contains("危险命令"));
    }

    #[tokio::test]
    async fn exec_runs_locally_in_workspace() {
        let root = std::env::temp_dir().join(format!("agenticos-sandbox-{}", uuid_like()));
        std::fs::create_dir_all(&root).unwrap();
        let sb = LocalSandbox::new(root.clone(), SandboxMode::Standard);
        let res = sb.exec("echo sandbox-ok", 5).await;
        assert!(res.decision.allowed);
        assert_eq!(res.exit_code, Some(0));
        assert!(res.stdout.contains("sandbox-ok"));
        let _ = std::fs::remove_dir_all(&root);
    }

    #[test]
    fn symlink_escape_is_rejected() {
        #[cfg(windows)]
        {
            let base = std::env::temp_dir().join(format!("agenticos-link-{}", uuid_like()));
            let sandbox_root = base.join("ws");
            std::fs::create_dir_all(&sandbox_root).unwrap();
            let link = sandbox_root.join("escape");
            // Creating symlinks requires developer mode / elevation on Windows;
            // when unavailable the canonicalization guard is still unit-tested
            // indirectly by absolute/parent path checks above.
            if std::os::windows::fs::symlink_dir(std::env::temp_dir(), &link).is_ok() {
                let sb = LocalSandbox::new(sandbox_root.clone(), SandboxMode::Standard);
                let decision = sb.check_write("escape/pwn.txt", 4);
                assert!(!decision.allowed, "symlink escape must be denied: {:?}", decision.reason);
            }
            let _ = std::fs::remove_dir_all(&base);
        }
    }

    #[tokio::test]
    async fn exec_preserves_inner_double_quotes_for_cmd() {
        let root = std::env::temp_dir().join(format!("agenticos-quote-test-{}", uuid_like()));
        std::fs::create_dir_all(&root).unwrap();
        std::fs::write(root.join("answer.txt"), "value 42\n").unwrap();
        let sb = LocalSandbox::new(root.clone(), SandboxMode::Standard);
        let res = sb.exec("findstr /C:\"42\" answer.txt", 15).await;
        assert!(res.decision.allowed);
        assert_eq!(res.exit_code, Some(0), "stdout={} stderr={}", res.stdout, res.stderr);
        assert!(res.stdout.contains("42"));
        let _ = std::fs::remove_dir_all(&root);
    }

    fn uuid_like() -> u128 {
        use std::time::{SystemTime, UNIX_EPOCH};
        SystemTime::now().duration_since(UNIX_EPOCH).unwrap().as_nanos()
    }
}
