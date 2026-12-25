//! Local and cloud tools registered with the ADK-Rust runtime.
//!
//! Every tool here is gated by [`OnlineToolPolicy`](crate::policy::OnlineToolPolicy)
//! before execution — the tool handlers themselves never decide authorization.

use std::path::{Path, PathBuf};
use std::sync::{Arc, RwLock};

use adk_core::{AdkError, Result, Tool, ToolContext};
use regex::RegexBuilder;
use adk_tool::FunctionTool;
use serde_json::{Value, json};

use crate::control::{CatalogResponse, ControlPlane};
use crate::sandbox::{DEFAULT_COMMAND_TIMEOUT_SECS, LocalSandbox, SandboxMode};

/// Resolve a user-supplied relative path strictly inside the local sandbox.
pub fn resolve_in_sandbox(sandbox: &LocalSandbox, rel: &str) -> Result<PathBuf> {
    sandbox.resolve(rel).map_err(AdkError::tool)
}

/// Backward-compatible helper for simple workspace path checks.
pub fn resolve_in_workspace(workspace: &Path, rel: &str) -> Result<PathBuf> {
    resolve_in_sandbox(&LocalSandbox::new(workspace.to_path_buf(), SandboxMode::Standard), rel)
}

const MAX_SCAN_FILES: usize = 4000;
const MAX_DEPTH: usize = 12;
/// Mirror the backend harness's `MAX_TOOL_OUTPUT_CHARS` so a single tool result
/// (large file, noisy shell command, massive grep hit) cannot blow the context.
pub const MAX_TOOL_OUTPUT_CHARS: usize = 20_000;
const MAX_LIST_ENTRIES: usize = 500;
const MAX_GREP_LINE_CHARS: usize = 2_000;
const MAX_SKILL_BODY_CHARS: usize = 32_000;

/// UTF-8-safe char-boundary truncation with an explicit marker.
pub fn truncate_output_str(text: &str, limit: usize) -> (String, bool) {
    let total = text.chars().count();
    if total <= limit {
        return (text.to_string(), false);
    }
    let mut out: String = text.chars().take(limit).collect();
    out.push_str(&format!("\n... [输出已截断，原始 {total} 字符]"));
    (out, true)
}

fn is_skipped_dir(name: &str) -> bool {
    matches!(
        name,
        ".git" | "target" | "node_modules" | ".venv" | "venv" | "__pycache__"
            | ".pytest_cache" | ".mypy_cache" | ".cache" | "dist" | "build" | ".next"
    )
}

fn rel_string(ws: &Path, path: &Path) -> String {
    path.strip_prefix(ws)
        .unwrap_or(path)
        .to_string_lossy()
        .replace('\\', "/")
}

/// Collect regular files under `start`, skipping heavyweight generated dirs.
fn collect_files(start: &Path, max_files: usize) -> (Vec<PathBuf>, bool) {
    let mut files = Vec::new();
    let mut stack: Vec<(PathBuf, usize)> = vec![(start.to_path_buf(), 0)];
    while let Some((dir, depth)) = stack.pop() {
        let entries = match std::fs::read_dir(&dir) {
            Ok(entries) => entries,
            Err(_) => continue,
        };
        let mut children: Vec<PathBuf> = entries.filter_map(|e| e.ok().map(|e| e.path())).collect();
        children.sort();
        children.reverse();
        for path in children {
            if files.len() >= max_files {
                return (files, true);
            }
            if path.is_dir() {
                let name = path.file_name().and_then(|n| n.to_str()).unwrap_or("");
                if !is_skipped_dir(name) && depth + 1 <= MAX_DEPTH {
                    stack.push((path, depth + 1));
                }
            } else if path.is_file() {
                files.push(path);
            }
        }
    }
    (files, false)
}

/// Translate a workspace-relative glob (`*`, `**`, `?`) into an anchored regex.
fn glob_regex(pattern: &str) -> Result<regex::Regex> {
    let mut out = String::from("^");
    let chars: Vec<char> = pattern.replace('\\', "/").chars().collect();
    let mut i = 0;
    while i < chars.len() {
        match chars[i] {
            '*' if i + 1 < chars.len() && chars[i + 1] == '*' => {
                i += 2;
                if i < chars.len() && chars[i] == '/' {
                    out.push_str("(?:.*/)?");
                    i += 1;
                } else {
                    out.push_str(".*");
                }
            }
            '*' => {
                out.push_str("[^/]*");
                i += 1;
            }
            '?' => {
                out.push_str("[^/]");
                i += 1;
            }
            c => {
                out.push_str(&regex::escape(&c.to_string()));
                i += 1;
            }
        }
    }
    out.push('$');
    regex::Regex::new(&out).map_err(|e| AdkError::tool(format!("invalid glob pattern: {e}")))
}

pub fn local_tools(sandbox: LocalSandbox) -> Vec<Arc<dyn Tool>> {
    let ws_read = sandbox.clone();
    let read = FunctionTool::new(
        "read_file",
        "Read a UTF-8 text file inside the current workspace.",
        move |_ctx: Arc<dyn ToolContext>, args: Value| {
            let ws = ws_read.clone();
            async move {
                let path = resolve_in_sandbox(
                    &ws,
                    args.get("path").and_then(Value::as_str).unwrap_or(""),
                )?;
                let content = tokio::fs::read_to_string(&path).await.map_err(|e| {
                    AdkError::tool(format!("read_file failed: {e}"))
                })?;
                let (content, truncated) = truncate_output_str(&content, MAX_TOOL_OUTPUT_CHARS);
                Ok(json!({ "path": path.to_string_lossy(), "content": content, "truncated": truncated }))
            }
        },
    )
    .with_read_only(true)
    .with_parameters_schema::<ReadFileArgs>();

    let ws_list = sandbox.clone();
    let list = FunctionTool::new(
        "list_dir",
        "List files and directories inside the current workspace.",
        move |_ctx: Arc<dyn ToolContext>, args: Value| {
            let ws = ws_list.clone();
            async move {
                let rel = args.get("path").and_then(Value::as_str).unwrap_or(".");
                let dir = resolve_in_sandbox(&ws, rel)?;
                let mut entries = Vec::new();
                let mut rd = tokio::fs::read_dir(&dir)
                    .await
                    .map_err(|e| AdkError::tool(format!("list_dir failed: {e}")))?;
                while let Some(entry) = rd.next_entry().await.map_err(|e| AdkError::tool(e.to_string()))? {
                    let name = entry.file_name().to_string_lossy().to_string();
                    let kind = if entry.file_type().await.map(|t| t.is_dir()).unwrap_or(false) {
                        "dir"
                    } else {
                        "file"
                    };
                    entries.push(json!({ "name": name, "kind": kind }));
                    if entries.len() >= MAX_LIST_ENTRIES {
                        break;
                    }
                }
                let truncated = entries.len() >= MAX_LIST_ENTRIES;
                Ok(json!({ "path": dir.to_string_lossy(), "entries": entries, "truncated": truncated }))
            }
        },
    )
    .with_read_only(true)
    .with_parameters_schema::<ListDirArgs>();

    let ws_write = sandbox.clone();
    let write = FunctionTool::new(
        "write_file",
        "Write UTF-8 text to a file inside the current workspace.",
        move |_ctx: Arc<dyn ToolContext>, args: Value| {
            let ws = ws_write.clone();
            async move {
                let rel = args.get("path").and_then(Value::as_str).unwrap_or("");
                let content = args.get("content").and_then(Value::as_str).unwrap_or("");
                let decision = ws.check_write(rel, content.len());
                if !decision.allowed {
                    return Err(AdkError::tool(format!("本地沙箱拒绝写入：{}", decision.reason)));
                }
                let path = resolve_in_sandbox(&ws, rel)?;
                if let Some(parent) = path.parent() {
                    tokio::fs::create_dir_all(parent)
                        .await
                        .map_err(|e| AdkError::tool(format!("create_dir failed: {e}")))?;
                }
                tokio::fs::write(&path, content)
                    .await
                    .map_err(|e| AdkError::tool(format!("write_file failed: {e}")))?;
                Ok(json!({ "path": path.to_string_lossy(), "bytes": content.len() }))
            }
        },
    )
    .with_parameters_schema::<WriteFileArgs>();

    let ws_cmd = sandbox.clone();
    let shell = FunctionTool::new(
        "run_command",
        "Run a shell command inside the local desktop sandbox in the current workspace \
         (requires desktop:local_shell). This executes only on this machine; destructive \
         commands and strict-mode non-allowlisted commands are blocked.",
        move |_ctx: Arc<dyn ToolContext>, args: Value| {
            let ws = ws_cmd.clone();
            async move {
                let command = args.get("command").and_then(Value::as_str).unwrap_or("");
                if command.trim().is_empty() {
                    return Err(AdkError::tool("command must not be empty"));
                }
                let result = ws.exec(command, DEFAULT_COMMAND_TIMEOUT_SECS).await;
                if !result.decision.allowed {
                    return Err(AdkError::tool(result.decision.reason));
                }
                let failed = result.timed_out || result.exit_code != Some(0);
                let hint = if result.timed_out {
                    "命令超时已被沙箱终止：请拆分任务或缩小范围，不要原样重跑。".to_string()
                } else if failed {
                    "命令退出码非 0：先阅读 stderr 定位原因，修正命令后再试；相同命令不要连续重跑超过两次。".to_string()
                } else {
                    String::new()
                };
                Ok(json!({
                    "ok": !failed,
                    "exit_code": result.exit_code,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                    "truncated": result.truncated,
                    "sandbox": result.decision.mode.as_str(),
                    "hint": hint,
                }))
            }
        },
    )
    .with_parameters_schema::<RunCommandArgs>();

    let ws_glob = sandbox.clone();
    let glob_files = FunctionTool::new(
        "glob_files",
        "Find files in the workspace by glob pattern (e.g. src/**/*.rs).",
        move |_ctx: Arc<dyn ToolContext>, args: Value| {
            let ws = ws_glob.clone();
            async move {
                let pattern = args.get("pattern").and_then(Value::as_str).unwrap_or("");
                if pattern.is_empty() {
                    return Err(AdkError::tool("pattern must not be empty"));
                }
                let limit = args.get("limit").and_then(Value::as_u64).unwrap_or(100).min(500) as usize;
                let re = glob_regex(pattern)?;
                tokio::task::spawn_blocking(move || {
                    let (files, scan_truncated) = collect_files(ws.root(), MAX_SCAN_FILES);
                    let mut matches: Vec<String> = files
                        .iter()
                        .map(|p| rel_string(ws.root(), p))
                        .filter(|p| re.is_match(p))
                        .collect();
                    matches.sort();
                    let truncated = scan_truncated || matches.len() > limit;
                    matches.truncate(limit);
                    Ok(json!({ "matches": matches, "truncated": truncated }))
                })
                .await
                .map_err(|e| AdkError::tool(format!("glob_files task failed: {e}")))?
            }
        },
    )
    .with_read_only(true)
    .with_parameters_schema::<GlobFilesArgs>();

    let ws_grep = sandbox.clone();
    let grep_files = FunctionTool::new(
        "grep_files",
        "Search file contents in the workspace with a regex pattern.",
        move |_ctx: Arc<dyn ToolContext>, args: Value| {
            let ws = ws_grep.clone();
            async move {
                let pattern = args.get("pattern").and_then(Value::as_str).unwrap_or("");
                if pattern.is_empty() {
                    return Err(AdkError::tool("pattern must not be empty"));
                }
                let rel = args.get("path").and_then(Value::as_str).unwrap_or(".");
                let file_glob = args.get("glob").and_then(Value::as_str);
                let case_insensitive = args.get("case_insensitive").and_then(Value::as_bool).unwrap_or(false);
                let limit = args.get("limit").and_then(Value::as_u64).unwrap_or(50).min(200) as usize;
                let re = RegexBuilder::new(pattern)
                    .case_insensitive(case_insensitive)
                    .build()
                    .map_err(|e| AdkError::tool(format!("invalid regex: {e}")))?;
                let glob_re = match file_glob {
                    Some(g) => Some(glob_regex(g)?),
                    None => None,
                };
                let glob_is_path = file_glob.map(|g| g.contains('/')).unwrap_or(false);
                let start = resolve_in_sandbox(&ws, rel)?;
                tokio::task::spawn_blocking(move || {
                    let files: Vec<PathBuf> = if start.is_file() {
                        vec![start]
                    } else {
                        collect_files(&start, MAX_SCAN_FILES).0
                    };
                    let mut matches = Vec::new();
                    let mut truncated = false;
                    let mut total_chars = 0usize;
                    for path in files {
                        let rel_path = rel_string(ws.root(), &path);
                        if let Some(g) = &glob_re {
                            // A glob without "/" filters by file name; with "/"
                            // it filters by workspace-relative path.
                            let target = if glob_is_path {
                                rel_path.as_str()
                            } else {
                                path.file_name().and_then(|n| n.to_str()).unwrap_or("")
                            };
                            if !g.is_match(target) {
                                continue;
                            }
                        }
                        let bytes = match std::fs::read(&path) {
                            Ok(b) => b,
                            Err(_) => continue,
                        };
                        if bytes.len() >= 8192 && bytes[..8192].contains(&0) {
                            continue;
                        }
                        let text = String::from_utf8_lossy(&bytes);
                        for (idx, line) in text.lines().enumerate() {
                            if re.is_match(line) {
                                let (line, line_truncated) =
                                    truncate_output_str(line, MAX_GREP_LINE_CHARS);
                                total_chars += line.chars().count();
                                matches.push(json!({
                                    "path": rel_path,
                                    "line": idx + 1,
                                    "text": line,
                                    "line_truncated": line_truncated,
                                }));
                                if matches.len() >= limit
                                    || total_chars >= MAX_TOOL_OUTPUT_CHARS
                                {
                                    truncated = true;
                                    break;
                                }
                            }
                        }
                        if truncated {
                            break;
                        }
                    }
                    Ok(json!({ "matches": matches, "truncated": truncated }))
                })
                .await
                .map_err(|e| AdkError::tool(format!("grep_files task failed: {e}")))?
            }
        },
    )
    .with_read_only(true)
    .with_parameters_schema::<GrepFilesArgs>();

    let ws_edit = sandbox.clone();
    let edit = FunctionTool::new(
        "edit_file",
        "Replace an exact text snippet in a file inside the current workspace.",
        move |_ctx: Arc<dyn ToolContext>, args: Value| {
            let ws = ws_edit.clone();
            async move {
                let rel = args.get("path").and_then(Value::as_str).unwrap_or("");
                let old = args.get("old_text").and_then(Value::as_str).unwrap_or("");
                let new = args.get("new_text").and_then(Value::as_str).unwrap_or("");
                let replace_all = args.get("replace_all").and_then(Value::as_bool).unwrap_or(false);
                if old.is_empty() {
                    return Err(AdkError::tool("old_text must not be empty"));
                }
                let path = resolve_in_sandbox(&ws, rel)?;
                let content = tokio::fs::read_to_string(&path)
                    .await
                    .map_err(|e| AdkError::tool(format!("read_file failed: {e}")))?;
                let count = content.matches(old).count();
                if count == 0 {
                    return Err(AdkError::tool("old_text not found in file"));
                }
                if count > 1 && !replace_all {
                    return Err(AdkError::tool(format!(
                        "old_text matched {count} times; set replace_all=true or provide more context"
                    )));
                }
                let updated = if replace_all {
                    content.replace(old, new)
                } else {
                    content.replacen(old, new, 1)
                };
                tokio::fs::write(&path, updated)
                    .await
                    .map_err(|e| AdkError::tool(format!("write_file failed: {e}")))?;
                Ok(json!({ "path": path.to_string_lossy(), "replacements": count }))
            }
        },
    )
    .with_parameters_schema::<EditFileArgs>();

    vec![Arc::new(read), Arc::new(list), Arc::new(write), Arc::new(shell), Arc::new(glob_files), Arc::new(grep_files), Arc::new(edit)]
}

pub fn cloud_tools(control: Arc<ControlPlane>) -> Vec<Arc<dyn Tool>> {
    let catalog_control = control.clone();
    let catalog = FunctionTool::new(
        "cloud_catalog",
        "Fetch the role-filtered Skill and MCP catalog from the AgenticOS server.",
        move |_ctx: Arc<dyn ToolContext>, _args: Value| {
            let control = catalog_control.clone();
            async move {
                let value = control
                    .catalog()
                    .await
                    .map_err(|e| AdkError::tool(e.to_string()))?;
                serde_json::to_value(value).map_err(|e| AdkError::tool(e.to_string()))
            }
        },
    )
    .with_read_only(true);

    let perms_control = control.clone();
    let permissions = FunctionTool::new(
        "cloud_permissions",
        "Read the effective permission points of the signed-in user.",
        move |_ctx: Arc<dyn ToolContext>, _args: Value| {
            let control = perms_control.clone();
            async move {
                control
                    .permissions()
                    .await
                    .map_err(|e| AdkError::tool(e.to_string()))
            }
        },
    )
    .with_read_only(true);

    vec![Arc::new(catalog), Arc::new(permissions)]
}

/// Level-2 Agent Skills tool: the model discovers installed skills by their
/// name + description in the system prompt, then calls `load_skill` on demand
/// to read the full SKILL.md. Uninstalled skills are never exposed.
pub fn skill_tools(catalog: Arc<RwLock<CatalogResponse>>) -> Vec<Arc<dyn Tool>> {
    let load_catalog = catalog.clone();
    let load = FunctionTool::new(
        "load_skill",
        "Load the full SKILL.md instructions of an installed Agent Skill when the \
         user's task matches its description. Call only for relevant skills; do not \
         load every skill. Use the skill name/slug listed in the system prompt.",
        move |_ctx: Arc<dyn ToolContext>, args: Value| {
            let catalog = load_catalog.clone();
            async move {
                let name = args
                    .get("skill")
                    .or_else(|| args.get("name"))
                    .and_then(Value::as_str)
                    .unwrap_or("")
                    .to_string();
                let guard = catalog.read().unwrap_or_else(|e| e.into_inner());
                match guard.installed_skill_body(&name) {
                    Some((skill_name, body)) => {
                        let (body, truncated) =
                            truncate_output_str(&body, MAX_SKILL_BODY_CHARS);
                        Ok(json!({ "skill": skill_name, "instruction": body, "truncated": truncated }))
                    }
                    None => {
                        let available = guard.auto_skill_names();
                        Err(AdkError::tool(if available.is_empty() {
                            format!("未找到已安装技能「{name}」，当前没有可用的自动调用技能。")
                        } else {
                            format!(
                                "未找到已安装技能「{name}」。可用技能：{}",
                                available.join(", ")
                            )
                        }))
                    }
                }
            }
        },
    )
    .with_parameters_schema::<LoadSkillArgs>()
    .with_read_only(true);

    vec![Arc::new(load)]
}

#[derive(schemars::JsonSchema, serde::Serialize)]
#[allow(dead_code)]
struct ReadFileArgs {
    path: String,
}

#[derive(schemars::JsonSchema, serde::Serialize)]
#[allow(dead_code)]
struct ListDirArgs {
    #[serde(default = "default_dot")]
    path: String,
}

fn default_dot() -> String {
    ".".into()
}

#[derive(schemars::JsonSchema, serde::Serialize)]
#[allow(dead_code)]
struct WriteFileArgs {
    path: String,
    content: String,
}

#[derive(schemars::JsonSchema, serde::Serialize)]
#[allow(dead_code)]
struct RunCommandArgs {
    command: String,
}

#[derive(schemars::JsonSchema, serde::Serialize)]
#[allow(dead_code)]
struct GlobFilesArgs {
    pattern: String,
    #[serde(default = "default_glob_limit")]
    limit: usize,
}

#[derive(schemars::JsonSchema, serde::Serialize)]
#[allow(dead_code)]
struct GrepFilesArgs {
    pattern: String,
    #[serde(default = "default_dot")]
    path: String,
    #[serde(default)]
    glob: Option<String>,
    #[serde(default)]
    case_insensitive: bool,
    #[serde(default = "default_grep_limit")]
    limit: usize,
}

fn default_glob_limit() -> usize {
    100
}

fn default_grep_limit() -> usize {
    50
}

#[derive(schemars::JsonSchema, serde::Serialize)]
#[allow(dead_code)]
struct EditFileArgs {
    path: String,
    old_text: String,
    new_text: String,
    #[serde(default)]
    replace_all: bool,
}

#[derive(schemars::JsonSchema, serde::Serialize)]
#[allow(dead_code)]
struct LoadSkillArgs {
    /// Skill name or slug from the available skills list.
    skill: String,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_absolute_and_parent_paths() {
        let ws = std::env::temp_dir();
        assert!(resolve_in_workspace(&ws, "src/main.rs").is_ok());
        assert!(resolve_in_workspace(&ws, "../secret.txt").is_err());
        assert!(resolve_in_workspace(&ws, "C:/Windows/win.ini").is_err());
    }

    #[test]
    fn truncate_output_str_is_utf8_safe_and_marks_truncation() {
        let text = "中文".repeat(20);
        let (out, truncated) = truncate_output_str(&text, 7);
        assert!(truncated);
        assert_eq!(out.chars().take(7).collect::<String>(), "中文中文中文中");
        assert!(out.contains("输出已截断"));
        assert!(out.is_char_boundary(out.len()));
        let (same, unchanged) = truncate_output_str("中文", 10);
        assert!(!unchanged);
        assert_eq!(same, "中文");
    }

    #[test]
    fn glob_regex_supports_star_star_and_question() {
        let re = glob_regex("src/**/*.rs").unwrap();
        assert!(re.is_match("src/main.rs"));
        assert!(re.is_match("src/ui/panel.rs"));
        assert!(!re.is_match("src/main.py"));
        assert!(!re.is_match("docs/main.rs"));
        assert!(glob_regex("a?.txt").unwrap().is_match("ab.txt"));
    }

    #[tokio::test]
    async fn glob_grep_and_edit_tools_work_in_workspace() {
        use adk_tool::SimpleToolContext;

        let ws = std::env::temp_dir().join(format!("agenticos-tools-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&ws);
        std::fs::create_dir_all(ws.join("src")).unwrap();
        std::fs::write(ws.join("src/main.rs"), "fn main() {}\n// hello world\n").unwrap();
        std::fs::write(ws.join("src/lib.rs"), "pub fn hello() {}\n").unwrap();
        std::fs::write(ws.join("notes.txt"), "hello again\n").unwrap();

        let tools = local_tools(LocalSandbox::new(ws.clone(), SandboxMode::Standard));
        let ctx: Arc<dyn ToolContext> = Arc::new(SimpleToolContext::new("test"));
        let by_name = |name: &str| tools.iter().find(|t| t.name() == name).unwrap().clone();

        let globbed = by_name("glob_files")
            .execute(ctx.clone(), json!({ "pattern": "src/*.rs" }))
            .await
            .unwrap();
        assert_eq!(globbed["matches"].as_array().unwrap().len(), 2);

        let grepped = by_name("grep_files")
            .execute(ctx.clone(), json!({ "pattern": "hello", "glob": "*.rs" }))
            .await
            .unwrap();
        assert_eq!(grepped["matches"].as_array().unwrap().len(), 2);

        // read_file caps oversized output with an explicit truncation marker.
        std::fs::write(ws.join("big.txt"), "中文".repeat(MAX_TOOL_OUTPUT_CHARS)).unwrap();
        let read = by_name("read_file")
            .execute(ctx.clone(), json!({ "path": "big.txt" }))
            .await
            .unwrap();
        assert_eq!(read["truncated"], true);
        assert!(read["content"].as_str().unwrap().contains("输出已截断"));

        let edited = by_name("edit_file")
            .execute(
                ctx.clone(),
                json!({ "path": "src/lib.rs", "old_text": "hello", "new_text": "goodbye" }),
            )
            .await
            .unwrap();
        assert_eq!(edited["replacements"], 1);
        assert!(std::fs::read_to_string(ws.join("src/lib.rs")).unwrap().contains("goodbye"));

        // Ambiguous non-replace_all edit must fail closed.
        assert!(by_name("edit_file")
            .execute(
                ctx,
                json!({ "path": "src/main.rs", "old_text": "n", "new_text": "X" }),
            )
            .await
            .is_err());
        let _ = std::fs::remove_dir_all(&ws);
    }

    #[tokio::test]
    async fn load_skill_returns_installed_body_only() {
        use adk_tool::SimpleToolContext;

        let mut catalog = CatalogResponse::empty();
        catalog.skills.push(crate::control::CatalogSkill {
            id: 1,
            slug: "pdf-processing".into(),
            name: "PDF Processing".into(),
            description: "Use when handling PDF files.".into(),
            version: 1,
            runtime: "local".into(),
            permission: "desktop:skill_install".into(),
            instruction: Some("---\nname: pdf-processing\ndescription: Use when handling PDF files.\n---\n# Extract PDFs".into()),
        });
        catalog.skills.push(crate::control::CatalogSkill {
            id: 2,
            slug: "secret".into(),
            name: "Secret".into(),
            description: "Uninstalled.".into(),
            version: 1,
            runtime: "cloud".into(),
            permission: "desktop:skill_install".into(),
            instruction: Some("Should never be returned".into()),
        });
        catalog.installed_skills = vec![1];

        let tools = skill_tools(Arc::new(RwLock::new(catalog)));
        let tool = tools.iter().find(|t| t.name() == "load_skill").unwrap().clone();
        let ctx: Arc<dyn ToolContext> = Arc::new(SimpleToolContext::new("test"));

        let loaded = tool.execute(ctx.clone(), json!({ "skill": "pdf-processing" })).await.unwrap();
        assert_eq!(loaded["skill"], "PDF Processing");
        assert!(loaded["instruction"].as_str().unwrap().contains("Extract PDFs"));
        assert!(tool.execute(ctx.clone(), json!({ "skill": "secret" })).await.is_err());
        assert!(tool.execute(ctx, json!({ "skill": "nonexistent" })).await.is_err());
    }
}
