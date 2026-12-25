//! Local and cloud tools registered with the ADK-Rust runtime.
//!
//! Every tool here is gated by [`OnlineToolPolicy`](crate::policy::OnlineToolPolicy)
//! before execution — the tool handlers themselves never decide authorization.

use std::path::{Component, Path, PathBuf};
use std::sync::Arc;

use adk_core::{AdkError, Result, Tool, ToolContext};
use adk_tool::FunctionTool;
use serde_json::{Value, json};

use crate::control::ControlPlane;

/// Resolve a user-supplied relative path strictly inside `workspace`.
pub fn resolve_in_workspace(workspace: &Path, rel: &str) -> Result<PathBuf> {
    let rel = Path::new(rel);
    if rel.is_absolute() || rel.components().any(|c| matches!(c, Component::ParentDir)) {
        return Err(AdkError::tool("路径越界：只允许访问工作区内的相对路径"));
    }
    Ok(workspace.join(rel))
}

pub fn local_tools(workspace: PathBuf) -> Vec<Arc<dyn Tool>> {
    let ws_read = workspace.clone();
    let read = FunctionTool::new(
        "read_file",
        "Read a UTF-8 text file inside the current workspace.",
        move |_ctx: Arc<dyn ToolContext>, args: Value| {
            let ws = ws_read.clone();
            async move {
                let path = resolve_in_workspace(
                    &ws,
                    args.get("path").and_then(Value::as_str).unwrap_or(""),
                )?;
                let content = tokio::fs::read_to_string(&path).await.map_err(|e| {
                    AdkError::tool(format!("read_file failed: {e}"))
                })?;
                Ok(json!({ "path": path.to_string_lossy(), "content": content }))
            }
        },
    )
    .with_read_only(true)
    .with_parameters_schema::<ReadFileArgs>();

    let ws_list = workspace.clone();
    let list = FunctionTool::new(
        "list_dir",
        "List files and directories inside the current workspace.",
        move |_ctx: Arc<dyn ToolContext>, args: Value| {
            let ws = ws_list.clone();
            async move {
                let rel = args.get("path").and_then(Value::as_str).unwrap_or(".");
                let dir = resolve_in_workspace(&ws, rel)?;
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
                }
                Ok(json!({ "path": dir.to_string_lossy(), "entries": entries }))
            }
        },
    )
    .with_read_only(true)
    .with_parameters_schema::<ListDirArgs>();

    let ws_write = workspace.clone();
    let write = FunctionTool::new(
        "write_file",
        "Write UTF-8 text to a file inside the current workspace.",
        move |_ctx: Arc<dyn ToolContext>, args: Value| {
            let ws = ws_write.clone();
            async move {
                let rel = args.get("path").and_then(Value::as_str).unwrap_or("");
                let content = args.get("content").and_then(Value::as_str).unwrap_or("");
                let path = resolve_in_workspace(&ws, rel)?;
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

    let ws_cmd = workspace.clone();
    let shell = FunctionTool::new(
        "run_command",
        "Run a shell command in the current workspace (requires desktop:local_shell).",
        move |_ctx: Arc<dyn ToolContext>, args: Value| {
            let ws = ws_cmd.clone();
            async move {
                let command = args.get("command").and_then(Value::as_str).unwrap_or("");
                if command.trim().is_empty() {
                    return Err(AdkError::tool("command must not be empty"));
                }
                let output = tokio::time::timeout(
                    std::time::Duration::from_secs(30),
                    tokio::process::Command::new("cmd")
                        .arg("/C")
                        .arg(command)
                        .current_dir(&ws)
                        .output(),
                )
                .await
                .map_err(|_| AdkError::tool("command timed out after 30s"))?
                .map_err(|e| AdkError::tool(format!("run_command failed: {e}")))?;
                Ok(json!({
                    "exit_code": output.status.code(),
                    "stdout": String::from_utf8_lossy(&output.stdout).to_string(),
                    "stderr": String::from_utf8_lossy(&output.stderr).to_string(),
                }))
            }
        },
    )
    .with_parameters_schema::<RunCommandArgs>();

    vec![Arc::new(read), Arc::new(list), Arc::new(write), Arc::new(shell)]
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

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn rejects_absolute_and_parent_paths() {
        let ws = Path::new("E:/work/project");
        assert!(resolve_in_workspace(ws, "src/main.rs").is_ok());
        assert!(resolve_in_workspace(ws, "../secret.txt").is_err());
        assert!(resolve_in_workspace(ws, "C:/Windows/win.ini").is_err());
    }
}
