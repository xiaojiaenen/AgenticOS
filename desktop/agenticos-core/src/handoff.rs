//! Long-running task handoff artifacts for the desktop harness.
//!
//! Inspired by Anthropic's long-running agent harness: a fresh context window
//! cannot rely on compaction alone. The harness keeps two deterministic files
//! inside the reserved `.agenticos/handoff/` directory (which the agent cannot
//! write directly via `write_file`):
//!
//! - `task-ledger.json`: machine-readable mirror of the working plan.
//! - `PROGRESS.md`: human/model-readable goal, completed work, next steps.
//!
//! On session restore, [`HandoffStore::resume_context`] injects a concise
//! summary so a new context window resumes incrementally instead of one-shotting
//! or declaring the job done prematurely.

use std::path::{Path, PathBuf};
use std::sync::Arc;
use std::time::{SystemTime, UNIX_EPOCH};

use adk_core::{AdkError, Result, Tool, ToolContext};
use adk_tool::FunctionTool;
use serde::{Deserialize, Serialize};
use serde_json::{Value, json};
use tokio::sync::mpsc;

use crate::events::{CoreEvent, PlanStep};
use crate::tools::truncate_output_str;

const HANDOFF_DIR: &str = ".agenticos/handoff";
const LEDGER_FILE: &str = "task-ledger.json";
const PROGRESS_FILE: &str = "PROGRESS.md";
const MAX_PROGRESS_CHARS: usize = 8_000;
const MAX_RESUME_CHARS: usize = 2_400;

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TaskLedger {
    pub updated_at: u64,
    pub steps: Vec<PlanStep>,
}

#[derive(Debug, Clone)]
pub struct HandoffStore {
    root: PathBuf,
    events: Option<mpsc::UnboundedSender<CoreEvent>>,
}

impl HandoffStore {
    pub fn new(workspace: PathBuf, events: mpsc::UnboundedSender<CoreEvent>) -> Self {
        Self { root: workspace.join(HANDOFF_DIR), events: Some(events) }
    }

    pub fn empty(workspace: PathBuf) -> Self {
        Self { root: workspace.join(HANDOFF_DIR), events: None }
    }

    pub fn dir(&self) -> &Path {
        &self.root
    }

    fn notice(&self, text: impl Into<String>) {
        if let Some(tx) = &self.events {
            let _ = tx.send(CoreEvent::Notice { text: text.into() });
        }
    }

    fn now() -> u64 {
        SystemTime::now().duration_since(UNIX_EPOCH).map(|d| d.as_secs()).unwrap_or(0)
    }

    /// Mirror the current plan to `task-ledger.json`.
    pub async fn sync_plan(&self, steps: &[PlanStep]) -> Result<()> {
        if steps.is_empty() {
            return Ok(());
        }
        tokio::fs::create_dir_all(&self.root)
            .await
            .map_err(|e| AdkError::tool(format!("handoff mkdir failed: {e}")))?;
        let ledger = TaskLedger { updated_at: Self::now(), steps: steps.to_vec() };
        let body = serde_json::to_string_pretty(&ledger)
            .map_err(|e| AdkError::tool(format!("handoff serialize failed: {e}")))?;
        tokio::fs::write(self.root.join(LEDGER_FILE), body)
            .await
            .map_err(|e| AdkError::tool(format!("handoff write failed: {e}")))?;
        Ok(())
    }

    /// Write the structured progress note used by the next context window.
    pub async fn write_progress(
        &self,
        goal: &str,
        completed: &[String],
        next: &[String],
        notes: &str,
    ) -> Result<()> {
        tokio::fs::create_dir_all(&self.root)
            .await
            .map_err(|e| AdkError::tool(format!("handoff mkdir failed: {e}")))?;
        let mut body = String::new();
        body.push_str("# Task Progress\n\n");
        body.push_str(&format!("## Goal\n{}\n\n", goal.trim()));
        body.push_str("## Completed\n");
        if completed.is_empty() {
            body.push_str("- (none yet)\n");
        } else {
            for item in completed {
                body.push_str(&format!("- {}\n", item.trim()));
            }
        }
        body.push_str("\n## Next Steps\n");
        if next.is_empty() {
            body.push_str("- (none)\n");
        } else {
            for item in next {
                body.push_str(&format!("- {}\n", item.trim()));
            }
        }
        if !notes.trim().is_empty() {
            body.push_str(&format!("\n## Notes\n{}\n", notes.trim()));
        }
        let (body, _) = truncate_output_str(&body, MAX_PROGRESS_CHARS);
        tokio::fs::write(self.root.join(PROGRESS_FILE), body)
            .await
            .map_err(|e| AdkError::tool(format!("handoff write failed: {e}")))?;
        self.notice("已更新任务交接进度（.agenticos/handoff/PROGRESS.md）");
        Ok(())
    }

    pub async fn read_progress(&self) -> Option<String> {
        tokio::fs::read_to_string(self.root.join(PROGRESS_FILE)).await.ok()
    }

    pub async fn read_ledger(&self) -> Option<TaskLedger> {
        let raw = tokio::fs::read_to_string(self.root.join(LEDGER_FILE)).await.ok()?;
        serde_json::from_str(&raw).ok()
    }

    /// Produce a compact resume brief for a fresh ADK session.
    pub async fn resume_context(&self) -> String {
        let progress = self.read_progress().await.unwrap_or_default();
        let ledger = self.read_ledger().await;
        if progress.is_empty() && ledger.is_none() {
            return String::new();
        }
        let mut brief = String::from("[任务交接摘要 — 继续推进未完成步骤，不要重复已完成工作]\n");
        if !progress.is_empty() {
            let (part, _) = truncate_output_str(&progress, MAX_RESUME_CHARS);
            brief.push_str(&part);
        }
        if let Some(ledger) = ledger {
            let done: Vec<&str> = ledger
                .steps
                .iter()
                .filter(|s| s.status == "done")
                .map(|s| s.step.as_str())
                .collect();
            let pending: Vec<&str> = ledger
                .steps
                .iter()
                .filter(|s| s.status != "done")
                .map(|s| s.step.as_str())
                .collect();
            brief.push_str(&format!("\n计划完成：{}\n待办：{}\n", done.join("; "), pending.join("; ")));
        }
        let (brief, _) = truncate_output_str(&brief, MAX_RESUME_CHARS + 600);
        brief
    }

    /// Called on `Stop`: persist the plan ledger automatically.
    pub async fn on_stop(&self, steps: &[PlanStep]) {
        if let Err(err) = self.sync_plan(steps).await {
            tracing::warn!(%err, "handoff ledger sync failed on stop");
        }
    }
}

pub fn handoff_tools(store: Arc<HandoffStore>) -> Vec<Arc<dyn Tool>> {
    let update_store = store.clone();
    let update = FunctionTool::new(
        "update_progress",
        "Write a concise task handoff note (goal, completed work, next steps, notes) \
         to .agenticos/handoff/PROGRESS.md for long-running tasks spanning multiple \
         context windows. Call when a milestone is reached or before finishing a \
         long task.",
        move |_ctx: Arc<dyn ToolContext>, args: Value| {
            let store = update_store.clone();
            async move {
                let goal = args.get("goal").and_then(Value::as_str).unwrap_or("").to_string();
                if goal.trim().is_empty() {
                    return Err(AdkError::tool("goal must not be empty"));
                }
                let completed = string_array(&args, "completed");
                let next = string_array(&args, "next");
                let notes = args.get("notes").and_then(Value::as_str).unwrap_or("");
                store.write_progress(&goal, &completed, &next, notes).await?;
                Ok(json!({ "path": store.dir().join(PROGRESS_FILE).to_string_lossy() }))
            }
        },
    )
    .with_parameters_schema::<UpdateProgressArgs>();

    vec![Arc::new(update)]
}

fn string_array(args: &Value, key: &str) -> Vec<String> {
    args.get(key)
        .and_then(Value::as_array)
        .map(|arr| {
            arr.iter()
                .filter_map(Value::as_str)
                .map(str::to_string)
                .collect()
        })
        .unwrap_or_default()
}

#[derive(schemars::JsonSchema, serde::Serialize)]
#[allow(dead_code)]
struct UpdateProgressArgs {
    goal: String,
    #[serde(default)]
    completed: Vec<String>,
    #[serde(default)]
    next: Vec<String>,
    #[serde(default)]
    notes: String,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[tokio::test]
    async fn handoff_writes_ledger_and_resume_brief() {
        let root = std::env::temp_dir().join(format!("agenticos-handoff-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let store = HandoffStore::empty(root.clone());

        store
            .sync_plan(&[
                PlanStep { step: "Design".into(), status: "done".into() },
                PlanStep { step: "Implement".into(), status: "in_progress".into() },
            ])
            .await
            .unwrap();
        store
            .write_progress("Build feature X", &["Design".into()], &["Implement".into()], "watch budget")
            .await
            .unwrap();

        let ledger = store.read_ledger().await.unwrap();
        assert_eq!(ledger.steps.len(), 2);
        let brief = store.resume_context().await;
        assert!(brief.contains("Build feature X"));
        assert!(brief.contains("Implement"));
        let _ = std::fs::remove_dir_all(&root);
    }

    #[tokio::test]
    async fn resume_context_is_empty_without_artifacts() {
        let root = std::env::temp_dir().join(format!("agenticos-handoff-empty-{}", std::process::id()));
        let _ = std::fs::remove_dir_all(&root);
        std::fs::create_dir_all(&root).unwrap();
        let store = HandoffStore::empty(root.clone());
        assert!(store.resume_context().await.is_empty());
        let _ = std::fs::remove_dir_all(&root);
    }
}
