//! Real control-plane smoke test (opt-in via env vars).
//!
//! Run with:
//!   AGENTICOS_SMOKE_URL=http://127.0.0.1:8001 \
//!   AGENTICOS_SMOKE_EMAIL=... AGENTICOS_SMOKE_PASSWORD=... \
//!   cargo test --test control_smoke -- --nocapture

use agenticos_core::ControlPlane;
use serde_json::json;

#[tokio::test]
async fn login_authorize_catalog_install_and_audit() {
    let Ok(base) = std::env::var("AGENTICOS_SMOKE_URL") else {
        eprintln!("skipping smoke test: AGENTICOS_SMOKE_URL not set");
        return;
    };
    let email = std::env::var("AGENTICOS_SMOKE_EMAIL").expect("AGENTICOS_SMOKE_EMAIL");
    let password = std::env::var("AGENTICOS_SMOKE_PASSWORD").expect("AGENTICOS_SMOKE_PASSWORD");

    let control = ControlPlane::new(&base).unwrap();
    let auth = control.login(&email, &password).await.expect("login");
    assert!(control.is_authenticated());
    assert!(!auth.access_token.is_empty());

    let me = control.me().await.expect("me");
    assert_eq!(me.get("email").and_then(|v| v.as_str()), Some(email.as_str()));

    let _perms = control.permissions().await.expect("permissions");

    let read = control.authorize("read_file", &json!({"path": "a.txt"}), "local")
        .await.expect("authorize read");
    assert_eq!(read.decision, "allow");
    assert_eq!(read.permission, "desktop:local_read");

    let write = control.authorize("write_file", &json!({"path": "a.txt"}), "local")
        .await.expect("authorize write");
    assert_eq!(write.decision, "approval");
    assert_eq!(write.permission, "desktop:local_write");

    let catalog = control.catalog().await.expect("catalog");
    assert!(catalog.can_install_skill);
    assert!(catalog.can_install_mcp);

    let model = control.model().await.expect("model");
    assert!(!model.model.is_empty());
    assert_eq!(catalog.model.as_deref(), Some(model.model.as_str()));

    if let Some(skill) = catalog.skills.first() {
        let id = skill.id;
        control.install("skill", id, true).await.expect("install skill");
        let updated = control.catalog().await.expect("catalog after install");
        assert!(updated.installed_skills.contains(&id));
        control.install("skill", id, false).await.expect("uninstall skill");
    }

    control.audit("tool.execute", "read_file", "allow", json!({"smoke": true}))
        .await.expect("audit");
}
