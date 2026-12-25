//! HTTP client for the AgenticOS control plane.
//!
//! The server owns identity, RBAC, the Skill/MCP catalog and audit. Every
//! request carries the user's JWT; an expired or revoked credential fails
//! closed on the next tool call.

use std::sync::{Arc, RwLock};

use serde::{Deserialize, Serialize};
use serde_json::Value;

#[derive(Debug, thiserror::Error)]
pub enum ControlError {
    #[error("HTTP request failed: {0}")]
    Http(#[from] reqwest::Error),
    #[error("control plane rejected the request ({status}): {body}")]
    Rejected { status: u16, body: String },
    #[error("invalid control plane configuration: {0}")]
    Config(String),
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct AuthResponse {
    pub access_token: String,
    #[serde(default = "default_bearer")]
    pub token_type: String,
    pub user: Value,
}

fn default_bearer() -> String {
    "bearer".into()
}

#[derive(Debug, Clone, Deserialize)]
pub struct AuthorizeResponse {
    pub decision: String,
    pub permission: String,
    #[serde(default)]
    pub reason: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CatalogResponse {
    #[serde(default)]
    pub skills: Vec<CatalogSkill>,
    #[serde(default)]
    pub mcp_servers: Vec<CatalogMcp>,
    #[serde(default)]
    pub can_install_skill: bool,
    #[serde(default)]
    pub can_install_mcp: bool,
    #[serde(default)]
    pub installed_skills: Vec<i64>,
    #[serde(default)]
    pub installed_mcp: Vec<i64>,
    /// Primary chat model configured on the server; the client must sync this.
    #[serde(default)]
    pub model: Option<String>,
    #[serde(default)]
    pub provider: Option<String>,
}

#[derive(Debug, Clone, Deserialize)]
pub struct ModelResponse {
    pub model: String,
    #[serde(default)]
    pub provider: String,
    #[serde(default)]
    pub provider_slug: String,
    #[serde(default)]
    pub source: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct UpdateInfo {
    pub version: Option<String>,
    #[serde(default)]
    pub download_url: Option<String>,
    #[serde(default)]
    pub notes: String,
}

impl UpdateInfo {
    /// Compare two dotted versions numerically; non-numeric segments compare as text.
    pub fn is_newer_than(&self, current: &str) -> bool {
        let Some(latest) = self.version.as_deref().map(str::trim).filter(|v| !v.is_empty()) else {
            return false;
        };
        let parse = |v: &str| -> Vec<u64> {
            v.split('.')
                .map(|part| part.chars().take_while(|c| c.is_ascii_digit()).collect::<String>())
                .map(|s| s.parse::<u64>().unwrap_or(0))
                .collect()
        };
        let a = parse(latest);
        let b = parse(current);
        for i in 0..a.len().max(b.len()) {
            match (a.get(i).copied().unwrap_or(0), b.get(i).copied().unwrap_or(0)) {
                (x, y) if x > y => return true,
                (x, y) if x < y => return false,
                _ => {}
            }
        }
        false
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CatalogSkill {
    pub id: i64,
    pub slug: String,
    pub name: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub version: i64,
    pub runtime: String,
    pub permission: String,
    /// SKILL.md body, sent by the server only for installed skills.
    #[serde(default)]
    pub instruction: Option<String>,
}

impl CatalogResponse {
    /// Compose the system instruction from installed Skills only.
    ///
    /// The server sends ``SKILL.md`` bodies exclusively for skills the user has
    /// installed, so uninstalling a skill removes its instruction on the next
    /// catalog sync. Caps keep the prompt within a sane size.
    pub fn skill_instruction(&self) -> String {
        const MAX_SKILL_CHARS: usize = 32_000;
        const MAX_TOTAL_CHARS: usize = 64_000;
        let mut total = 0;
        let mut sections = Vec::new();
        for skill in &self.skills {
            if !self.installed_skills.contains(&skill.id) {
                continue;
            }
            let Some(body) = skill.instruction.as_deref().map(str::trim).filter(|s| !s.is_empty()) else {
                continue;
            };
            let remaining = MAX_TOTAL_CHARS.saturating_sub(total);
            if remaining == 0 {
                break;
            }
            let body = if body.chars().count() > MAX_SKILL_CHARS {
                body.chars().take(MAX_SKILL_CHARS).collect::<String>()
            } else {
                body.to_string()
            };
            let body = if body.chars().count() > remaining {
                body.chars().take(remaining).collect::<String>()
            } else {
                body
            };
            total += body.chars().count();
            sections.push(format!("## Skill: {}\n{}", skill.name, body));
        }
        if sections.is_empty() {
            String::new()
        } else {
            format!("\n\nInstalled skills (follow them when relevant):\n\n{}", sections.join("\n\n"))
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct CatalogMcp {
    pub id: i64,
    pub name: String,
    #[serde(default)]
    pub description: String,
    pub transport: String,
    pub runtime: String,
    #[serde(default)]
    pub command: Option<String>,
    #[serde(default)]
    pub args: Vec<String>,
    #[serde(default)]
    pub url: Option<String>,
    pub permission: String,
}

#[derive(Debug, Clone)]
pub struct ControlPlane {
    client: reqwest::Client,
    base_url: String,
    token: Arc<RwLock<Option<String>>>,
}

impl ControlPlane {
    pub fn new(base_url: impl Into<String>) -> Result<Self, ControlError> {
        let base_url = base_url.into().trim_end_matches('/').to_string();
        if !base_url.starts_with("http://") && !base_url.starts_with("https://") {
            return Err(ControlError::Config("base_url must be http(s)".into()));
        }
        let client = reqwest::Client::builder()
            .timeout(std::time::Duration::from_secs(10))
            .build()?;
        Ok(Self { client, base_url, token: Arc::new(RwLock::new(None)) })
    }

    pub fn with_token(self, token: impl Into<String>) -> Self {
        if let Ok(mut guard) = self.token.write() {
            *guard = Some(token.into());
        }
        self
    }

    pub fn is_authenticated(&self) -> bool {
        self.token.read().ok().and_then(|g| g.clone()).is_some()
    }

    pub fn token(&self) -> Option<String> {
        self.token.read().ok().and_then(|g| g.clone())
    }

    pub async fn login(&self, email: &str, password: &str) -> Result<AuthResponse, ControlError> {
        let url = format!("{}/api/v1/auth/login", self.base_url);
        let resp = self
            .client
            .post(url)
            .json(&serde_json::json!({ "email": email, "password": password }))
            .send()
            .await?;
        let status = resp.status().as_u16();
        let body = resp.text().await?;
        if !(200..300).contains(&status) {
            return Err(ControlError::Rejected { status, body });
        }
        let auth: AuthResponse = serde_json::from_str(&body)
            .map_err(|e| ControlError::Config(format!("malformed login response: {e}")))?;
        if let Ok(mut guard) = self.token.write() {
            *guard = Some(auth.access_token.clone());
        }
        Ok(auth)
    }

    /// Redeem a single-use browser handoff code for a session token.
    pub async fn exchange_code(&self, code: &str) -> Result<AuthResponse, ControlError> {
        let url = format!("{}/api/v1/desktop/auth/exchange", self.base_url);
        let resp = self
            .client
            .post(url)
            .json(&serde_json::json!({ "code": code }))
            .send()
            .await?;
        let status = resp.status().as_u16();
        let body = resp.text().await?;
        if !(200..300).contains(&status) {
            return Err(ControlError::Rejected { status, body });
        }
        let auth: AuthResponse = serde_json::from_str(&body)
            .map_err(|e| ControlError::Config(format!("malformed exchange response: {e}")))?;
        if let Ok(mut guard) = self.token.write() {
            *guard = Some(auth.access_token.clone());
        }
        Ok(auth)
    }

    pub async fn me(&self) -> Result<Value, ControlError> {
        self.get("/api/v1/auth/me").await
    }

    pub async fn permissions(&self) -> Result<Value, ControlError> {
        self.get("/api/v1/permission-matrix/me").await
    }

    pub async fn authorize(
        &self,
        tool: &str,
        args: &Value,
        origin: &str,
    ) -> Result<AuthorizeResponse, ControlError> {
        let value = self.post(
            "/api/v1/desktop/authorize",
            &serde_json::json!({ "tool": tool, "args": args, "origin": origin }),
        )
        .await?;
        serde_json::from_value(value)
            .map_err(|e| ControlError::Config(format!("malformed authorize response: {e}")))
    }

    pub async fn catalog(&self) -> Result<CatalogResponse, ControlError> {
        let value = self.get("/api/v1/desktop/catalog").await?;
        serde_json::from_value(value)
            .map_err(|e| ControlError::Config(format!("malformed catalog response: {e}")))
    }

    /// Primary chat model configured by the server administrator.
    pub async fn model(&self) -> Result<ModelResponse, ControlError> {
        let value = self.get("/api/v1/desktop/model").await?;
        serde_json::from_value(value)
            .map_err(|e| ControlError::Config(format!("malformed model response: {e}")))
    }

    /// Optional desktop release advertised by the server.
    pub async fn update(&self) -> Result<UpdateInfo, ControlError> {
        let value = self.get("/api/v1/desktop/update").await?;
        serde_json::from_value(value)
            .map_err(|e| ControlError::Config(format!("malformed update response: {e}")))
    }

    pub async fn install(&self, kind: &str, item_id: i64, installed: bool) -> Result<(), ControlError> {
        let value = self
            .post(
                "/api/v1/desktop/install",
                &serde_json::json!({ "kind": kind, "item_id": item_id, "installed": installed }),
            )
            .await?;
        let _ = value;
        Ok(())
    }

    pub async fn audit(
        &self,
        action: &str,
        tool: &str,
        result: &str,
        detail: Value,
    ) -> Result<(), ControlError> {
        let url = format!("{}/api/v1/desktop/audit", self.base_url);
        let mut req = self.client.post(url).json(&serde_json::json!({
            "action": action,
            "tool": tool,
            "result": result,
            "detail": detail,
        }));
        let token = self.token();
        if let Some(token) = token.as_deref() {
            req = req.bearer_auth(token);
        }
        let resp = req.send().await?;
        let status = resp.status().as_u16();
        if !(200..300).contains(&status) {
            return Err(ControlError::Rejected { status, body: resp.text().await? });
        }
        Ok(())
    }

    async fn get(&self, path: &str) -> Result<Value, ControlError> {
        let url = format!("{}{}", self.base_url, path);
        let mut req = self.client.get(url);
        let token = self.token();
        if let Some(token) = token.as_deref() {
            req = req.bearer_auth(token);
        }
        let resp = req.send().await?;
        let status = resp.status().as_u16();
        let body = resp.text().await?;
        if !(200..300).contains(&status) {
            return Err(ControlError::Rejected { status, body });
        }
        serde_json::from_str(&body)
            .map_err(|e| ControlError::Config(format!("malformed JSON from {path}: {e}")))
    }

    /// Authenticated JSON POST to any control-plane endpoint (reuses the session token).
    pub async fn post_json(&self, path: &str, body: &Value) -> Result<Value, ControlError> {
        self.post(path, body).await
    }

    async fn post(&self, path: &str, body: &Value) -> Result<Value, ControlError> {
        let url = format!("{}{}", self.base_url, path);
        let mut req = self.client.post(url).json(body);
        let token = self.token();
        if let Some(token) = token.as_deref() {
            req = req.bearer_auth(token);
        }
        let resp = req.send().await?;
        let status = resp.status().as_u16();
        let text = resp.text().await?;
        if !(200..300).contains(&status) {
            return Err(ControlError::Rejected { status, body: text });
        }
        if text.trim().is_empty() {
            return Ok(Value::Null);
        }
        serde_json::from_str(&text)
            .map_err(|e| ControlError::Config(format!("malformed JSON from {path}: {e}")))
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn skill(id: i64, name: &str, instruction: Option<&str>) -> CatalogSkill {
        CatalogSkill {
            id,
            slug: name.to_lowercase(),
            name: name.into(),
            description: String::new(),
            version: 1,
            runtime: "local".into(),
            permission: "desktop:skill_install".into(),
            instruction: instruction.map(Into::into),
        }
    }

    fn catalog(skills: Vec<CatalogSkill>, installed: Vec<i64>) -> CatalogResponse {
        CatalogResponse {
            skills,
            mcp_servers: vec![],
            can_install_skill: true,
            can_install_mcp: true,
            installed_skills: installed,
            installed_mcp: vec![],
            model: None,
            provider: None,
        }
    }

    #[test]
    fn skill_instruction_only_includes_installed_skills() {
        let cat = catalog(
            vec![
                skill(1, "Alpha", Some("Use alpha rules.")),
                skill(2, "Beta", Some("Use beta rules.")),
            ],
            vec![1],
        );
        let text = cat.skill_instruction();
        assert!(text.contains("Alpha") && text.contains("Use alpha rules."));
        assert!(!text.contains("Beta") && !text.contains("beta rules"));
    }

    #[test]
    fn skill_instruction_caps_total_size() {
        let cat = catalog(
            vec![skill(1, "Big", Some(&"x".repeat(100_000)))],
            vec![1],
        );
        assert!(cat.skill_instruction().chars().count() <= 64_500);
    }

    #[test]
    fn update_version_compares_numerically() {
        let newer = UpdateInfo { version: Some("0.2.0".into()), download_url: None, notes: String::new() };
        assert!(newer.is_newer_than("0.1.9"));
        assert!(!newer.is_newer_than("0.2.0"));
        assert!(!newer.is_newer_than("0.10.0"));
        let none = UpdateInfo { version: None, download_url: None, notes: String::new() };
        assert!(!none.is_newer_than("0.0.1"));
    }
}
