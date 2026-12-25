//! Inline approval bridge between ADK-Rust's held tool calls and the GPUI UI.
//!
//! The approval request carries the exact final arguments and a fingerprint
//! bound to the acting agent, tool origin and declaration digest. Approving
//! with edited arguments re-runs [`OnlineToolPolicy`](crate::policy::OnlineToolPolicy)
//! before the call executes.

use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, Mutex};

use adk_core::{
    ToolApproval, ToolConfirmationDecision, ToolConfirmationHandler, ToolConfirmationRequest,
    async_trait,
};
use serde::{Deserialize, Serialize};
use serde_json::Value;
use tokio::sync::{mpsc, oneshot};

use crate::events::CoreEvent;

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub enum ApprovalDecision {
    Approve,
    ApproveWithArgs(Value),
    Deny { message: Option<String> },
}

#[derive(Debug)]
pub struct ApprovalBridge {
    next_id: AtomicU64,
    pending: Mutex<HashMap<String, oneshot::Sender<ToolApproval>>>,
    events: mpsc::UnboundedSender<CoreEvent>,
}

impl ApprovalBridge {
    pub fn new(events: mpsc::UnboundedSender<CoreEvent>) -> Arc<Self> {
        Arc::new(Self {
            next_id: AtomicU64::new(1),
            pending: Mutex::new(HashMap::new()),
            events,
        })
    }

    /// Answer one pending approval from the UI. Returns false if the id is
    /// unknown or already decided (protects against double submission).
    pub fn resolve(&self, id: &str, decision: ApprovalDecision) -> bool {
        let sender = self.pending.lock().ok().and_then(|mut map| map.remove(id));
        let Some(sender) = sender else { return false };
        let approval = match decision {
            ApprovalDecision::Approve => ToolApproval::approve(),
            ApprovalDecision::ApproveWithArgs(args) => {
                ToolApproval::approve().with_edited_args(args)
            }
            ApprovalDecision::Deny { message } => {
                let denied = ToolApproval::deny();
                match message {
                    Some(msg) => denied.with_message(msg),
                    None => denied,
                }
            }
        };
        let decision = match approval.edited_args.is_some() {
            true => "modified",
            false if approval.decision == ToolConfirmationDecision::Approve => "approved",
            false => "denied",
        };
        let _ = sender.send(approval);
        let _ = self.events.send(CoreEvent::ApprovalResolved {
            id: id.to_string(),
            decision: decision.into(),
        });
        true
    }

    pub fn pending_count(&self) -> usize {
        self.pending.lock().map(|m| m.len()).unwrap_or(0)
    }
}

#[async_trait]
impl ToolConfirmationHandler for ApprovalBridge {
    async fn decide(&self, request: &ToolConfirmationRequest) -> adk_core::Result<ToolConfirmationDecision> {
        let approval = self.decide_approval(request).await?;
        Ok(approval.decision)
    }

    async fn decide_approval(&self, request: &ToolConfirmationRequest) -> adk_core::Result<ToolApproval> {
        let id = format!("appr-{}", self.next_id.fetch_add(1, Ordering::Relaxed));
        let (tx, rx) = oneshot::channel();
        if let Ok(mut pending) = self.pending.lock() {
            pending.insert(id.clone(), tx);
        }
        let _ = self.events.send(CoreEvent::ApprovalRequired {
            id: id.clone(),
            tool: request.tool_name.clone(),
            args: request.args.clone(),
            fingerprint: request.fingerprint(),
        });
        match rx.await {
            Ok(approval) => Ok(approval),
            Err(_) => Ok(ToolApproval::deny()),
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[tokio::test]
    async fn emits_approval_and_resolves_with_edited_args() {
        let (tx, mut rx) = mpsc::unbounded_channel();
        let bridge = ApprovalBridge::new(tx);
        let req = ToolConfirmationRequest::new("write_file", json!({ "path": "a.txt" }));
        let handle = {
            let bridge = bridge.clone();
            tokio::spawn(async move { bridge.decide_approval(&req).await.unwrap() })
        };
        let CoreEvent::ApprovalRequired { id, tool, args, fingerprint } = rx.recv().await.unwrap()
        else {
            panic!("expected ApprovalRequired");
        };
        assert_eq!(tool, "write_file");
        assert_eq!(args, json!({ "path": "a.txt" }));
        assert!(!fingerprint.is_empty());
        assert!(bridge.resolve(&id, ApprovalDecision::ApproveWithArgs(json!({ "path": "b.txt" }))));
        assert!(!bridge.resolve(&id, ApprovalDecision::Approve), "double submit rejected");
        let approval = handle.await.unwrap();
        assert_eq!(approval.decision, ToolConfirmationDecision::Approve);
        assert_eq!(approval.edited_args, Some(json!({ "path": "b.txt" })));
        assert!(matches!(
            rx.recv().await.unwrap(),
            CoreEvent::ApprovalResolved { decision, .. } if decision == "modified"
        ));
        assert_eq!(bridge.pending_count(), 0);
    }

    #[tokio::test]
    async fn deny_with_message_stands_in_for_tool_result() {
        let (tx, mut rx) = mpsc::unbounded_channel();
        let bridge = ApprovalBridge::new(tx);
        let req = ToolConfirmationRequest::new("run_command", json!({ "command": "del" }));
        let handle = {
            let bridge = bridge.clone();
            tokio::spawn(async move { bridge.decide_approval(&req).await.unwrap() })
        };
        let CoreEvent::ApprovalRequired { id, .. } = rx.recv().await.unwrap() else {
            panic!("expected ApprovalRequired");
        };
        assert!(bridge.resolve(
            &id,
            ApprovalDecision::Deny { message: Some("不要删除文件".into()) }
        ));
        let approval = handle.await.unwrap();
        assert_eq!(approval.decision, ToolConfirmationDecision::Deny);
        assert_eq!(approval.message.as_deref(), Some("不要删除文件"));
    }
}
