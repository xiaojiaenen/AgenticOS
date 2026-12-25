//! Online tool policy: the local runtime asks the server before every tool call.
//!
//! This is the security boundary of the desktop architecture. Because the
//! server is the sole authority, a role change or permission revocation takes
//! effect on the very next call. Any transport or auth failure denies the call
//! (fail-closed) — there is no offline bypass.

use std::sync::Arc;

use adk_core::{PolicyCall, PolicyDecision, ToolPolicy, ToolPolicyRequest, async_trait};

use crate::control::ControlPlane;

#[derive(Debug)]
pub struct OnlineToolPolicy {
    control: Arc<ControlPlane>,
}

impl OnlineToolPolicy {
    pub fn new(control: Arc<ControlPlane>) -> Self {
        Self { control }
    }
}

#[async_trait]
impl ToolPolicy for OnlineToolPolicy {
    async fn evaluate(&self, request: &ToolPolicyRequest) -> PolicyDecision {
        self.authorize_for_origin(request, "local").await
    }

    async fn evaluate_call(
        &self,
        request: &ToolPolicyRequest,
        call: &PolicyCall<'_>,
    ) -> PolicyDecision {
        let origin = call
            .origin
            .map(|o| o.source.as_str())
            .unwrap_or("local");
        self.authorize_for_origin(request, origin).await
    }
}

impl OnlineToolPolicy {
    pub(crate) async fn authorize_for_origin(
        &self,
        request: &ToolPolicyRequest,
        origin: &str,
    ) -> PolicyDecision {
        if !self.control.is_authenticated() {
            return PolicyDecision::deny("未登录 AgenticOS 账号，禁止执行任何工具");
        }
        match self.control.authorize(&request.tool_name, &request.args, origin).await {
            Ok(resp) => match resp.decision.as_str() {
                "allow" => PolicyDecision::Allow,
                "approval" => PolicyDecision::require_approval(
                    if resp.reason.is_empty() { "此操作需要人工确认" } else { &resp.reason },
                ),
                "deny" => PolicyDecision::deny(
                    if resp.reason.is_empty() {
                        format!("权限点 {} 未授权", resp.permission)
                    } else {
                        resp.reason.clone()
                    },
                ),
                other => PolicyDecision::deny(format!("控制面返回未知决策: {other}")),
            },
            Err(err) => {
                tracing::warn!(tool = %request.tool_name, %err, "online policy check failed, denying");
                PolicyDecision::deny(format!("在线权限校验失败（拒绝执行）: {err}"))
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::json;

    #[tokio::test]
    async fn denies_when_not_authenticated() {
        let control = Arc::new(ControlPlane::new("http://127.0.0.1:8001").unwrap());
        let policy = OnlineToolPolicy::new(control);
        let req = ToolPolicyRequest::new("read_file", json!({ "path": "a.txt" }));
        assert_eq!(
            policy.evaluate(&req).await,
            PolicyDecision::deny("未登录 AgenticOS 账号，禁止执行任何工具")
        );
    }

    async fn mock_control(body: &'static str, status: u16) -> String {
        use tokio::io::{AsyncReadExt, AsyncWriteExt};
        use tokio::net::TcpListener;

        let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
        let addr = listener.local_addr().unwrap();
        tokio::spawn(async move {
            let (mut socket, _) = listener.accept().await.unwrap();
            let mut buf = vec![0u8; 8192];
            let _ = socket.read(&mut buf).await;
            let reason = if status == 200 { "OK" } else { "Unauthorized" };
            let response = format!(
                "HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: close\r\n\r\n{body}",
                body.len()
            );
            let _ = socket.write_all(response.as_bytes()).await;
        });
        format!("http://{addr}")
    }

    #[tokio::test]
    async fn maps_allow_approval_deny_and_fail_closed() {
        let req = ToolPolicyRequest::new("read_file", json!({ "path": "a.txt" }));

        let base = mock_control(r#"{"decision":"allow","permission":"desktop:local_read","reason":""}"#, 200).await;
        let control = Arc::new(ControlPlane::new(base).unwrap().with_token("jwt"));
        assert_eq!(OnlineToolPolicy::new(control).evaluate(&req).await, PolicyDecision::Allow);

        let base = mock_control(r#"{"decision":"approval","permission":"desktop:local_write","reason":"需要确认"}"#, 200).await;
        let control = Arc::new(ControlPlane::new(base).unwrap().with_token("jwt"));
        assert_eq!(
            OnlineToolPolicy::new(control).evaluate(&req).await,
            PolicyDecision::require_approval("需要确认")
        );

        let base = mock_control(r#"{"decision":"deny","permission":"desktop:local_shell","reason":"角色无权限"}"#, 200).await;
        let control = Arc::new(ControlPlane::new(base).unwrap().with_token("jwt"));
        assert_eq!(
            OnlineToolPolicy::new(control).evaluate(&req).await,
            PolicyDecision::deny("角色无权限")
        );

        let base = mock_control(r#"{"detail":"token expired"}"#, 401).await;
        let control = Arc::new(ControlPlane::new(base).unwrap().with_token("expired"));
        let decision = OnlineToolPolicy::new(control).evaluate(&req).await;
        assert!(matches!(decision, PolicyDecision::Deny { .. }), "401 must fail closed");
    }
}
