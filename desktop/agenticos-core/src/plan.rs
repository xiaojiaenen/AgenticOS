//! Harness-level planning / todo list for the desktop agent.
//!
//! The model owns task decomposition; the harness only stores the plan, emits
//! `PlanUpdated` for the UI, and mirrors it into the handoff ledger so a fresh
//! context window can resume where the previous one stopped.

use std::sync::{Arc, RwLock};

use adk_core::{AdkError, Tool, ToolContext};
use adk_tool::FunctionTool;
use serde_json::{Value, json};
use tokio::sync::mpsc;

use crate::events::{CoreEvent, PlanStep};

#[derive(Debug, Clone)]
pub struct PlanStore {
    steps: Arc<RwLock<Vec<PlanStep>>>,
    events: Option<mpsc::UnboundedSender<CoreEvent>>,
}

impl PlanStore {
    pub fn new(events: mpsc::UnboundedSender<CoreEvent>) -> Self {
        Self { steps: Arc::new(RwLock::new(Vec::new())), events: Some(events) }
    }

    pub fn empty() -> Self {
        Self { steps: Arc::new(RwLock::new(Vec::new())), events: None }
    }

    pub fn snapshot(&self) -> Vec<PlanStep> {
        self.steps.read().unwrap_or_else(|e| e.into_inner()).clone()
    }

    pub fn reset(&self) {
        if let Ok(mut guard) = self.steps.write() {
            guard.clear();
        }
    }

    /// Replace or extend the plan and emit an exact snapshot to the UI.
    pub fn update(&self, incoming: Vec<PlanStep>, append: bool) -> Vec<PlanStep> {
        let steps = {
            let mut guard = self.steps.write().unwrap_or_else(|e| e.into_inner());
            if append {
                guard.extend(incoming);
            } else {
                *guard = incoming;
            }
            guard.clone()
        };
        if let Some(tx) = &self.events {
            let _ = tx.send(CoreEvent::PlanUpdated { steps: steps.clone() });
        }
        steps
    }
}

fn parse_step(item: &Value) -> Option<PlanStep> {
    let (step, status) = match item {
        Value::String(s) => (s.clone(), "pending".to_string()),
        Value::Object(obj) => {
            let step = obj.get("step").or_else(|| obj.get("task"))?.as_str()?.to_string();
            let status = obj.get("status").and_then(Value::as_str).unwrap_or("pending");
            let status = match status.to_ascii_lowercase().as_str() {
                "done" | "completed" | "complete" => "done",
                "in_progress" | "doing" | "active" => "in_progress",
                _ => "pending",
            }
            .to_string();
            (step, status)
        }
        _ => return None,
    };
    if step.trim().is_empty() {
        return None;
    }
    Some(PlanStep { step: step.trim().to_string(), status })
}

pub fn plan_tools(store: Arc<PlanStore>) -> Vec<Arc<dyn Tool>> {
    let update_store = store.clone();
    let update = FunctionTool::new(
        "update_plan",
        "Maintain a short step-by-step plan for multi-step tasks. Call this before \
         starting complex work, mark the active step in_progress, and mark steps done \
         as you finish. The harness persists the plan for session handoff.",
        move |_ctx: Arc<dyn ToolContext>, args: Value| {
            let store = update_store.clone();
            async move {
                let steps = args.get("steps").and_then(Value::as_array).ok_or_else(|| {
                    AdkError::tool("update_plan requires a 'steps' array")
                })?;
                if steps.len() > 20 {
                    return Err(AdkError::tool("plan is limited to 20 steps"));
                }
                let parsed: Vec<PlanStep> = steps.iter().filter_map(parse_step).collect();
                if parsed.is_empty() {
                    return Err(AdkError::tool("no valid steps provided"));
                }
                let append = args.get("append").and_then(Value::as_bool).unwrap_or(false);
                let current = store.update(parsed, append);
                Ok(json!({ "steps": current, "total": current.len() }))
            }
        },
    )
    .with_parameters_schema::<UpdatePlanArgs>();

    let read_store = store.clone();
    let get = FunctionTool::new(
        "get_plan",
        "Read the current working plan and its step statuses.",
        move |_ctx: Arc<dyn ToolContext>, _args: Value| {
            let store = read_store.clone();
            async move {
                let steps = store.snapshot();
                Ok(json!({ "steps": steps }))
            }
        },
    )
    .with_read_only(true);

    vec![Arc::new(update), Arc::new(get)]
}

#[derive(schemars::JsonSchema, serde::Serialize)]
#[allow(dead_code)]
struct UpdatePlanArgs {
    /// Steps as strings or objects with `step` and `status` (pending/in_progress/done).
    steps: Vec<Value>,
    /// Append to the existing plan instead of replacing it.
    #[serde(default)]
    append: bool,
}

#[cfg(test)]
mod tests {
    use super::*;
    use adk_tool::SimpleToolContext;

    #[tokio::test]
    async fn update_plan_normalizes_statuses_and_emits_event() {
        let (tx, mut rx) = mpsc::unbounded_channel();
        let store = Arc::new(PlanStore::new(tx));
        let tools = plan_tools(store.clone());
        let tool = tools.iter().find(|t| t.name() == "update_plan").unwrap().clone();
        let ctx: Arc<dyn ToolContext> = Arc::new(SimpleToolContext::new("test"));

        let out = tool
            .execute(
                ctx,
                json!({ "steps": [
                    { "step": "Inspect code", "status": "completed" },
                    { "step": "Write tests", "status": "doing" },
                    "Verify"
                ] }),
            )
            .await
            .unwrap();
        assert_eq!(out["steps"][0]["status"], "done");
        assert_eq!(out["steps"][1]["status"], "in_progress");
        assert_eq!(out["steps"][2]["status"], "pending");
        assert!(matches!(rx.recv().await, Some(CoreEvent::PlanUpdated { steps }) if steps.len() == 3));
    }

    #[test]
    fn append_keeps_existing_steps() {
        let store = PlanStore::empty();
        store.update(vec![PlanStep { step: "a".into(), status: "done".into() }], false);
        let all = store.update(vec![PlanStep { step: "b".into(), status: "pending".into() }], true);
        assert_eq!(all.len(), 2);
        assert_eq!(all[0].step, "a");
        assert_eq!(all[1].step, "b");
    }
}
