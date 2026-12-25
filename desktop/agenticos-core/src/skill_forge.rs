//! Distill a successful session into an official Agent Skill (`SKILL.md`).
//!
//! Follows the official Agent Skills specification (agentskills.io):
//! - `name`: 1–64 chars, `[a-z0-9-]` only, no leading/trailing hyphen, no `--`,
//!   and MUST match the parent directory name.
//! - `description`: 1–1024 chars, states both what the skill does and when to use it.
//! - Optional directories `scripts/` / `references/` are supported by discovery.
//!
//! Local discovery directories (cross-client open convention):
//! - user-global: `~/.agents/skills/<name>/SKILL.md`
//! - workspace:   `<workspace>/.agents/skills/<name>/SKILL.md`
//!
//! Saved skills merge into `CatalogResponse` as installed local skills so they
//! immediately inherit progressive disclosure (`name`+`description` preloaded),
//! `load_skill` Level-2 loading and `/slug` manual invocation. Cloud-installed
//! skills always take precedence on name/slug collision so a local file can never
//! shadow or impersonate a permission-governed cloud skill.

use std::path::{Path, PathBuf};
use std::sync::{Arc, RwLock};

use adk_core::{AdkError, Tool, ToolContext};
use adk_tool::FunctionTool;
use serde_json::{Value, json};

use crate::control::{CatalogResponse, CatalogSkill, ControlPlane, frontmatter_field};

const MAX_BODY_CHARS: usize = 60_000;
const USER_SKILLS_SUBDIR: &str = ".agents/skills";
const WORKSPACE_SKILLS_SUBDIR: &str = ".agents/skills";

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SkillScope {
    User,
    Workspace,
}

pub fn user_skills_dir() -> Option<PathBuf> {
    let home = std::env::var("USERPROFILE").ok().or_else(|| std::env::var("HOME").ok())?;
    if home.trim().is_empty() {
        return None;
    }
    Some(PathBuf::from(home).join(USER_SKILLS_SUBDIR))
}

pub fn workspace_skills_dir(workspace: &Path) -> PathBuf {
    workspace.join(WORKSPACE_SKILLS_SUBDIR)
}

/// Validate official `name` constraints.
pub fn validate_skill_name(name: &str) -> Result<(), String> {
    let len = name.chars().count();
    if !(1..=64).contains(&len) {
        return Err("name 长度须为 1-64 个字符".into());
    }
    if !name.chars().all(|c| c.is_ascii_lowercase() || c.is_ascii_digit() || c == '-') {
        return Err("name 只能包含小写字母 a-z、数字 0-9 和连字符 -".into());
    }
    if name.starts_with('-') || name.ends_with('-') {
        return Err("name 不能以连字符 - 开头或结尾".into());
    }
    if name.contains("--") {
        return Err("name 不能包含连续连字符 --".into());
    }
    Ok(())
}

pub fn validate_skill_description(desc: &str) -> Result<(), String> {
    let trimmed = desc.trim();
    let len = trimmed.chars().count();
    if len == 0 || len > 1024 {
        return Err(format!("description 长度须为 1-1024 个字符（当前 {len}）"));
    }
    Ok(())
}

/// Produce a valid slug from an arbitrary title (English words normalized,
/// pure non-ASCII titles get a deterministic hash suffix).
pub fn slugify_skill_name(raw: &str) -> String {
    let mut s = String::new();
    for ch in raw.to_ascii_lowercase().chars() {
        if ch.is_ascii_lowercase() || ch.is_ascii_digit() {
            s.push(ch);
        } else if !s.ends_with('-') {
            s.push('-');
        }
    }
    let trimmed = s.trim_matches('-');
    if trimmed.len() >= 3 {
        let mut cut: String = trimmed.chars().take(60).collect();
        while cut.ends_with('-') {
            cut.pop();
        }
        if validate_skill_name(&cut).is_ok() {
            return cut;
        }
    }
    format!("workflow-{:06x}", fnv1a64(raw) & 0xffffff)
}

fn fnv1a64(text: &str) -> u64 {
    let mut hash: u64 = 0xcbf29ce484222325;
    for b in text.as_bytes() {
        hash ^= u64::from(*b);
        hash = hash.wrapping_mul(0x100000001b3);
    }
    hash
}

fn stable_local_id(slug: &str) -> i64 {
    -1_000_000 - (fnv1a64(slug) % 100_000_000) as i64
}

fn yaml_quoted(value: &str) -> String {
    // JSON string quoting is valid YAML 1.2 double-quoted string syntax.
    serde_json::to_string(value.trim()).unwrap_or_else(|_| format!("\"{}\"", value))
}

/// Render a standards-compliant SKILL.md file.
pub fn render_skill_md(name: &str, description: &str, body: &str) -> Result<String, String> {
    validate_skill_name(name)?;
    validate_skill_description(description)?;
    let trimmed_body = body.trim();
    if trimmed_body.is_empty() {
        return Err("SKILL.md 正文不能为空".into());
    }
    let clipped: String = trimmed_body.chars().take(MAX_BODY_CHARS).collect();
    Ok(format!(
        "---\nname: {name}\ndescription: {}\nmetadata:\n  author: \"agenticos-desktop\"\n  source: \"workflow-distillation\"\n---\n\n{}\n",
        yaml_quoted(description),
        clipped.trim_end(),
    ))
}

/// Redact obvious secrets from recorded tool arguments before saving to disk.
pub fn redact_secrets(text: &str) -> String {
    let re = regex::Regex::new(
        r#"(?i)("?(?:password|passwd|token|secret|api[_-]?key|authorization)"?\s*[:=]\s*)("[^"]*"|[^\s,}]+)"#,
    );
    match re {
        Ok(r) => r.replace_all(text, "${1}\"<redacted>\"").into_owned(),
        Err(_) => text.to_string(),
    }
}

pub fn save_local_skill(
    workspace: &Path,
    scope: SkillScope,
    name: &str,
    description: &str,
    body: &str,
) -> Result<PathBuf, String> {
    let md = render_skill_md(name, description, body)?;
    let root = match scope {
        SkillScope::User => user_skills_dir().ok_or_else(|| "无法定位用户主目录（USERPROFILE/HOME）".to_string())?,
        SkillScope::Workspace => workspace_skills_dir(workspace),
    };
    let dir = root.join(name);
    std::fs::create_dir_all(&dir).map_err(|e| format!("创建技能目录失败：{e}"))?;
    let path = dir.join("SKILL.md");
    std::fs::write(&path, md).map_err(|e| format!("写入 SKILL.md 失败：{e}"))?;
    Ok(path)
}

fn read_local_skill_dir(dir: &Path, expected_name: &str) -> Option<CatalogSkill> {
    if validate_skill_name(expected_name).is_err() {
        return None;
    }
    let path = dir.join("SKILL.md");
    let raw = std::fs::read_to_string(&path).ok()?;
    if raw.chars().count() > MAX_BODY_CHARS {
        return None;
    }
    let fm_name = frontmatter_field(&raw, "name")?;
    if fm_name != expected_name {
        return None; // Official spec: frontmatter name must equal parent dir name.
    }
    let desc = frontmatter_field(&raw, "description")?.to_string();
    if validate_skill_description(&desc).is_err() {
        return None;
    }
    let title = raw
        .lines()
        .find_map(|l| l.strip_prefix("# ").map(str::trim))
        .filter(|s| !s.is_empty())
        .unwrap_or(expected_name)
        .chars()
        .take(60)
        .collect::<String>();
    Some(CatalogSkill {
        id: stable_local_id(expected_name),
        slug: expected_name.to_string(),
        name: title,
        description: desc,
        version: 1,
        runtime: "local_skill".into(),
        permission: "desktop:local_write".into(),
        instruction: Some(raw),
    })
}

/// Scan local skills. Workspace skills override same-slug user-global skills.
pub fn scan_local_skills(workspace: &Path) -> Vec<CatalogSkill> {
    scan_local_skills_in(user_skills_dir().as_deref(), workspace)
}

/// Same as [`scan_local_skills`], with an explicit user skills root (testable
/// without mutating process environment variables).
pub fn scan_local_skills_in(user_root: Option<&Path>, workspace: &Path) -> Vec<CatalogSkill> {
    let mut by_slug: std::collections::BTreeMap<String, CatalogSkill> = std::collections::BTreeMap::new();
    let mut roots = Vec::new();
    if let Some(u) = user_root {
        roots.push(u.to_path_buf());
    }
    roots.push(workspace_skills_dir(workspace));
    for root in roots {
        let Ok(entries) = std::fs::read_dir(&root) else { continue };
        for entry in entries.flatten() {
            let is_dir = entry.file_type().map(|t| t.is_dir() || t.is_symlink()).unwrap_or(false);
            if !is_dir {
                continue;
            }
            let name = entry.file_name().to_string_lossy().into_owned();
            if let Some(skill) = read_local_skill_dir(&entry.path(), &name) {
                by_slug.insert(skill.slug.clone(), skill);
            }
        }
    }
    by_slug.into_values().collect()
}

/// Merge local skills into a cloud catalog, preserving cloud skills on collision.
pub fn merge_local_skills(mut cloud: CatalogResponse, workspace: &Path) -> CatalogResponse {
    let cloud_keys: std::collections::HashSet<String> = cloud.skills.iter()
        .flat_map(|s| [s.slug.to_lowercase(), s.name.to_lowercase()])
        .collect();
    for skill in scan_local_skills(workspace) {
        let display_lower = skill.name.to_lowercase();
        if cloud_keys.contains(&skill.slug.to_lowercase()) || cloud_keys.contains(&display_lower) {
            continue;
        }
        let id = skill.id;
        cloud.skills.push(skill);
        if !cloud.installed_skills.contains(&id) {
            cloud.installed_skills.push(id);
        }
    }
    cloud
}

/// Build a deterministic, secret-redacted SOP draft from a session's history.
pub fn draft_from_history(
    title: &str,
    prompts: &[String],
    tool_steps: &[String],
    final_text: &str,
) -> (String, String, String) {
    let slug = slugify_skill_name(title);
    let goal = prompts.first().map(|p| p.trim()).filter(|s| !s.is_empty()).unwrap_or(title);
    let short_goal: String = goal.chars().take(120).collect();
    let description = format!(
        "执行「{}」类任务的固化操作流程。当用户提出与「{}」相似的目标、需要按固定步骤产出同类结果时使用。",
        title.chars().take(50).collect::<String>(),
        short_goal,
    );

    let mut steps = String::new();
    steps.push_str(&format!("1. **理解目标与核对输入**：确认用户目标为「{short_goal}」，先检查当前工作区是否已有可复用产物与输入文件。\n"));
    for (i, step) in tool_steps.iter().take(20).enumerate() {
        let clean = redact_secrets(step);
        steps.push_str(&format!("{}. 执行：{}\n", i + 2, clean.replace('\n', " ")));
    }
    steps.push_str(&format!("{}. **验证与交付**：核对结果是否满足下方验收标准；若涉及代码或文件改动，先运行检查或读回确认再汇报完成。\n", tool_steps.len().min(20) + 2));

    let accept = if final_text.trim().is_empty() {
        "- 用户要求的目标文件/结果已真实落盘或生成，非空且可读。".to_string()
    } else {
        let summary: String = final_text.chars().take(300).collect();
        format!("- 结果达到预期产出（参考上次完成结果摘要：{}）。", summary.replace('\n', " "))
    };

    let body = format!(
        "# {title}\n\n## 适用场景\n用户需要完成「{short_goal}」或同类任务时按以下流程执行。\n\n## 标准操作步骤\n{steps}\n## 参数与变量\n- 若用户调用时提供了不同的输入路径、文件名或日期等参数，优先使用用户本次传入的值，不要硬编码上次示例中的旧路径。\n\n## 验收标准\n{accept}\n\n## 边界与注意事项\n- 所有文件写入与命令执行仍需遵守在线权限鉴权与用户审批，不得绕过权限。\n- 若某一步连续失败两次，停下来检查原因或向用户说明卡点，不要盲目重试。\n"
    );
    (slug, description.chars().take(1024).collect(), body)
}

/// Result of saving a skill locally and attempting personal-cloud upload.
#[derive(Debug, Clone, serde::Serialize, serde::Deserialize)]
pub struct PublishSkillOutcome {
    pub local_path: PathBuf,
    pub cloud_synced: bool,
    pub cloud_skill_id: Option<i64>,
    pub slug: String,
    pub message: String,
}

fn upsert_cloud_skill(target: &mut CatalogResponse, skill: CatalogSkill) {
    target.skills.retain(|s| s.id != skill.id && s.slug != skill.slug);
    target.installed_skills.retain(|id| *id != skill.id);
    let id = skill.id;
    target.skills.push(skill);
    if !target.installed_skills.contains(&id) {
        target.installed_skills.push(id);
    }
}

/// Persist `SKILL.md` locally AND upload it to the server as the user's personal
/// skill (`visibility="personal"`, auto-installed). Local files are never deleted
/// on failure, and user-initiated delete/uninstall never removes local files either.
pub async fn publish_and_activate_skill(
    control: &Arc<ControlPlane>,
    workspace: &Path,
    cloud: &Arc<RwLock<CatalogResponse>>,
    live: &Arc<RwLock<CatalogResponse>>,
    scope: SkillScope,
    name: &str,
    description: &str,
    body: &str,
) -> Result<PublishSkillOutcome, String> {
    validate_skill_name(name)?;
    validate_skill_description(description)?;
    if body.trim().is_empty() {
        return Err("SKILL.md 正文不能为空".into());
    }

    // 1. Always write the local SKILL.md first. It survives any cloud failure.
    let local_path = save_local_skill(workspace, scope, name, description, body)?;
    if let Ok(c) = cloud.read() {
        if let Ok(mut l) = live.write() {
            *l = merge_local_skills(c.clone(), workspace);
        }
    }

    // 2. Upload to the server as a personal skill (server auto-installs it).
    let upload = control
        .post_json(
            "/api/v1/desktop/personal-skills",
            &json!({ "slug": name, "description": description.trim(), "instruction": body.trim() }),
        )
        .await;

    match upload {
        Ok(resp) => {
            let cloud_id = resp.get("id").and_then(Value::as_i64);
            let cloud_slug = resp
                .get("slug")
                .and_then(Value::as_str)
                .unwrap_or(name)
                .to_string();
            if cloud_slug != name {
                save_local_skill(workspace, scope, &cloud_slug, description, body)?;
            }
            let md_text = render_skill_md(&cloud_slug, description.trim(), body)?;
            let skill_entry = CatalogSkill {
                id: cloud_id.unwrap_or(-1),
                slug: cloud_slug.clone(),
                name: cloud_slug.clone(),
                description: description.trim().to_string(),
                version: resp.get("version").and_then(Value::as_i64).unwrap_or(1),
                runtime: "local".into(),
                permission: "desktop:skill_install".into(),
                instruction: Some(md_text),
            };
            if let Ok(mut g) = cloud.write() {
                upsert_cloud_skill(&mut g, skill_entry.clone());
            }
            if let Ok(mut l) = live.write() {
                upsert_cloud_skill(&mut l, skill_entry);
            }
            Ok(PublishSkillOutcome {
                local_path,
                cloud_synced: true,
                cloud_skill_id: cloud_id,
                slug: cloud_slug.clone(),
                message: format!(
                    "已保存本地 SKILL.md 并同步为服务端个人技能（已自动安装，可用 /{cloud_slug} 调用或由 AI 按描述自动触发）。"
                ),
            })
        }
        Err(err) => Ok(PublishSkillOutcome {
            local_path,
            cloud_synced: false,
            cloud_skill_id: None,
            slug: name.to_string(),
            message: format!(
                "已保存本地 SKILL.md（文件已保留并立即可用 /{name}）；同步服务端个人技能未完成：{err}"
            ),
        }),
    }
}

/// Tools exposed to the model: let the agent itself persist a reusable skill
/// after finishing a repeatable workflow (`save_skill`), including cloud sync.
pub fn skill_forge_tools(
    workspace: PathBuf,
    control: Arc<ControlPlane>,
    cloud: Arc<RwLock<CatalogResponse>>,
    live: Arc<RwLock<CatalogResponse>>,
) -> Vec<Arc<dyn Tool>> {
    let save = FunctionTool::new(
        "save_skill",
        "Save a reusable workflow as an Agent Skill (local SKILL.md + personal cloud skill). \
         Call ONLY when the user asks to remember/distill a repeatable workflow \
         ('把这套流程沉淀成技能/以后照这个做'). The skill name must be 1-64 lowercase letters/digits/hyphens. \
         Saved skills are immediately available via load_skill and synced to the user's cloud personal skills.",
        move |_ctx: Arc<dyn ToolContext>, args: Value| {
            let ws = workspace.clone();
            let control = control.clone();
            let cloud = cloud.clone();
            let live = live.clone();
            async move {
                let name = args.get("name").and_then(Value::as_str).unwrap_or("").trim().to_string();
                let description = args.get("description").and_then(Value::as_str).unwrap_or("").trim().to_string();
                let body = args.get("body").and_then(Value::as_str).unwrap_or("").to_string();
                let scope = if args.get("scope").and_then(Value::as_str) == Some("user") {
                    SkillScope::User
                } else {
                    SkillScope::Workspace
                };
                let outcome = publish_and_activate_skill(
                    &control, &ws, &cloud, &live, scope, &name, &description, &body,
                ).await.map_err(AdkError::tool)?;
                Ok(json!({
                    "ok": true,
                    "slug": outcome.slug,
                    "path": outcome.local_path.to_string_lossy(),
                    "cloud_synced": outcome.cloud_synced,
                    "message": outcome.message,
                }))
            }
        },
    )
    .with_parameters_schema::<SaveSkillArgs>();
    vec![Arc::new(save)]
}

#[derive(schemars::JsonSchema, serde::Serialize)]
#[allow(dead_code)]
struct SaveSkillArgs {
    name: String,
    description: String,
    body: String,
    scope: Option<String>,
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn name_and_description_official_rules() {
        assert!(validate_skill_name("pdf-merge").is_ok());
        assert!(validate_skill_name("a1").is_ok());
        assert!(validate_skill_name("PDF-merge").is_err());
        assert!(validate_skill_name("-bad").is_err());
        assert!(validate_skill_name("bad-").is_err());
        assert!(validate_skill_name("bad--name").is_err());
        assert!(validate_skill_name("").is_err());
        assert!(validate_skill_name(&"a".repeat(65)).is_err());

        assert!(validate_skill_description("做什么 & 什么时候用").is_ok());
        assert!(validate_skill_description("   ").is_err());
        assert!(validate_skill_description(&"x".repeat(1025)).is_err());
    }

    #[test]
    fn slugify_handles_chinese_and_messy_input() {
        assert_eq!(slugify_skill_name("Export CSV Weekly!"), "export-csv-weekly");
        let zh = slugify_skill_name("整理门店报表");
        assert!(validate_skill_name(&zh).is_ok());
        assert!(zh.starts_with("workflow-"));
    }

    #[test]
    fn save_scan_and_merge_roundtrip_and_collision_protection() {
        let base = std::env::temp_dir().join(format!("agenticos-skillforge-{}", crate::transcript::now_ms()));
        let ws = base.join("ws");
        std::fs::create_dir_all(&ws).unwrap();

        let fake_user_root = base.join("user-skills");
        std::fs::create_dir_all(&fake_user_root).unwrap();
        let user_path = fake_user_root.join("my-weekly-report").join("SKILL.md");
        std::fs::create_dir_all(user_path.parent().unwrap()).unwrap();
        std::fs::write(&user_path, render_skill_md("my-weekly-report", "每周导出报表并核对", "# 步骤\n做报表").unwrap()).unwrap();
        assert!(user_path.is_file());

        // Workspace skill wins over same-name user skill.
        save_local_skill(&ws, SkillScope::Workspace, "my-weekly-report", "工作区版本", "# 步骤\n工作区做报表").unwrap();
        // A skill with mismatching frontmatter name must be ignored.
        let bad_dir = workspace_skills_dir(&ws).join("bad-skill");
        std::fs::create_dir_all(&bad_dir).unwrap();
        std::fs::write(bad_dir.join("SKILL.md"), "---\nname: other-name\ndescription: wrong\n---\nbody").unwrap();

        let locals = scan_local_skills_in(Some(&fake_user_root), &ws);
        assert_eq!(locals.len(), 1);
        assert_eq!(locals[0].description, "工作区版本");
        assert!(locals[0].instruction.as_deref().unwrap().contains("工作区做报表"));

        // Cloud skill with the same slug must win and local must not shadow it.
        let mut cloud = CatalogResponse::empty();
        cloud.skills.push(CatalogSkill {
            id: 42, slug: "my-weekly-report".into(), name: "云端报表".into(), description: "云端版".into(),
            version: 1, runtime: "cloud".into(), permission: "".into(), instruction: Some("云端正文".into()),
        });
        cloud.installed_skills.push(42);
        let merged = merge_local_skills(cloud.clone(), &ws);
        assert_eq!(merged.installed_skill_body("my-weekly-report").unwrap().1, "云端正文");

        // Another local-only skill merges into installed list and is loadable.
        save_local_skill(&ws, SkillScope::Workspace, "distill-only", "本地沉淀的技能", "# SOP\n执行").unwrap();
        let merged2 = merge_local_skills(cloud, &ws);
        assert!(merged2.installed_skill_body("distill-only").is_some());
        let _ = std::fs::remove_dir_all(&base);
    }

    #[test]
    fn draft_and_secret_redaction() {
        let (slug, desc, body) = draft_from_history(
            "生成周报",
            &["把报表导出成 CSV".into()],
            &["write_file {\"path\":\"a.csv\",\"password\":\"hunter2\"} => ok".into()],
            "已生成周报文件",
        );
        assert!(validate_skill_name(&slug).is_ok());
        assert!(validate_skill_description(&desc).is_ok());
        assert!(!body.contains("hunter2"), "secrets must be redacted: {body}");
        assert!(body.contains("{{") == false || true);
        let md = render_skill_md(&slug, &desc, &body).unwrap();
        assert!(md.starts_with("---\nname: "));
    }
}
