//! Local desktop storage.
//!
//! Conversations, workspaces and composer preferences live only on this
//! machine in a per-user SQLite file (`%LOCALAPPDATA%/AgenticOS/desktop.db`).
//! The AgenticOS server keeps its own database (MySQL in production) for the
//! account, RBAC, catalog, installs, audit and usage — the two stores never
//! share a file and only talk over the control-plane HTTP API.

use rusqlite::{params, Connection};
use std::fmt;
use std::path::{Path, PathBuf};
use std::time::{SystemTime, UNIX_EPOCH};

use crate::state::{Thread, Workspace};

#[derive(Debug)]
pub enum StoreError {
    Sqlite(rusqlite::Error),
    Io(std::io::Error),
    Json(String),
    Corrupt(String),
}

impl fmt::Display for StoreError {
    fn fmt(&self, f: &mut fmt::Formatter<'_>) -> fmt::Result {
        match self {
            Self::Sqlite(e) => write!(f, "sqlite: {e}"),
            Self::Io(e) => write!(f, "io: {e}"),
            Self::Json(e) => write!(f, "json: {e}"),
            Self::Corrupt(e) => write!(f, "corrupt local row: {e}"),
        }
    }
}

impl std::error::Error for StoreError {}

impl From<rusqlite::Error> for StoreError {
    fn from(value: rusqlite::Error) -> Self {
        Self::Sqlite(value)
    }
}
impl From<std::io::Error> for StoreError {
    fn from(value: std::io::Error) -> Self {
        Self::Io(value)
    }
}
impl From<serde_json::Error> for StoreError {
    fn from(value: serde_json::Error) -> Self {
        Self::Json(value.to_string())
    }
}

fn now_ms() -> i64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as i64)
        .unwrap_or(0)
}

fn default_data_dir() -> PathBuf {
    if let Ok(local) = std::env::var("LOCALAPPDATA") {
        if !local.trim().is_empty() {
            return PathBuf::from(local).join("AgenticOS");
        }
    }
    if let Ok(home) = std::env::var("HOME").or_else(|_| std::env::var("USERPROFILE")) {
        if !home.trim().is_empty() {
            return PathBuf::from(home).join(".agenticos");
        }
    }
    PathBuf::from(".").join(".agenticos")
}

pub struct LocalStore {
    conn: Connection,
    path: PathBuf,
}

impl LocalStore {
    /// Open (and create when needed) the per-machine desktop database.
    pub fn open_default() -> Result<Self, StoreError> {
        let dir = default_data_dir();
        std::fs::create_dir_all(&dir)?;
        Self::open(dir.join("desktop.db"))
    }

    pub fn open(path: impl AsRef<Path>) -> Result<Self, StoreError> {
        let path = path.as_ref().to_path_buf();
        if let Some(parent) = path.parent() {
            if !parent.as_os_str().is_empty() {
                std::fs::create_dir_all(parent)?;
            }
        }
        let conn = Connection::open(&path)?;
        conn.execute_batch(
            "PRAGMA journal_mode=WAL;
             PRAGMA busy_timeout=5000;
             CREATE TABLE IF NOT EXISTS threads (
                 user_id TEXT NOT NULL,
                 id TEXT NOT NULL,
                 title TEXT NOT NULL,
                 workspace INTEGER,
                 status TEXT NOT NULL,
                 updated_at INTEGER NOT NULL,
                 data_json TEXT NOT NULL,
                 PRIMARY KEY (user_id, id)
             );
             CREATE INDEX IF NOT EXISTS ix_threads_user_updated
                 ON threads (user_id, updated_at);
             CREATE TABLE IF NOT EXISTS workspaces (
                 user_id TEXT NOT NULL,
                 path TEXT NOT NULL,
                 name TEXT NOT NULL,
                 collapsed INTEGER NOT NULL DEFAULT 0,
                 position INTEGER NOT NULL DEFAULT 0,
                 PRIMARY KEY (user_id, path)
             );
             CREATE TABLE IF NOT EXISTS settings (
                 user_id TEXT NOT NULL,
                 key TEXT NOT NULL,
                 value TEXT NOT NULL,
                 PRIMARY KEY (user_id, key)
             );",
        )?;
        Ok(Self { conn, path })
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn load_threads(&self, user_id: &str) -> Result<Vec<Thread>, StoreError> {
        let mut stmt = self.conn.prepare(
            "SELECT data_json FROM threads WHERE user_id = ?1 ORDER BY updated_at ASC, id ASC",
        )?;
        let rows = stmt.query_map([user_id], |row| row.get::<_, String>(0))?;
        let mut out = Vec::new();
        for row in rows {
            let raw = row?;
            let thread: Thread = serde_json::from_str(&raw).map_err(|e| StoreError::Corrupt(e.to_string()))?;
            out.push(thread);
        }
        Ok(out)
    }

    /// Replace the signed-in account's thread rows. Other accounts on the same
    /// machine are untouched.
    pub fn save_threads(&mut self, user_id: &str, threads: &[Thread]) -> Result<(), StoreError> {
        let tx = self.conn.transaction()?;
        tx.execute("DELETE FROM threads WHERE user_id = ?1", [user_id])?;
        {
            let mut stmt = tx.prepare(
                "INSERT INTO threads (user_id, id, title, workspace, status, updated_at, data_json)
                 VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
            )?;
            let base = now_ms();
            for (i, thread) in threads.iter().enumerate() {
                let json = serde_json::to_string(thread)?;
                stmt.execute(params![
                    user_id,
                    thread.id,
                    thread.title,
                    thread.workspace.map(|w| w as i64),
                    format!("{:?}", thread.status),
                    base.saturating_add(i as i64),
                    json,
                ])?;
            }
        }
        tx.commit()?;
        Ok(())
    }

    pub fn load_workspaces(&self, user_id: &str) -> Result<Vec<Workspace>, StoreError> {
        let mut stmt = self.conn.prepare(
            "SELECT name, path, collapsed FROM workspaces WHERE user_id = ?1 ORDER BY position ASC",
        )?;
        let rows = stmt.query_map([user_id], |row| {
            Ok(Workspace {
                name: row.get::<_, String>(0)?,
                path: PathBuf::from(row.get::<_, String>(1)?),
                collapsed: row.get::<_, i64>(2)? != 0,
            })
        })?;
        let mut out = Vec::new();
        for row in rows {
            out.push(row?);
        }
        Ok(out)
    }

    pub fn save_workspaces(&mut self, user_id: &str, workspaces: &[Workspace]) -> Result<(), StoreError> {
        let tx = self.conn.transaction()?;
        tx.execute("DELETE FROM workspaces WHERE user_id = ?1", [user_id])?;
        {
            let mut stmt = tx.prepare(
                "INSERT INTO workspaces (user_id, path, name, collapsed, position)
                 VALUES (?1, ?2, ?3, ?4, ?5)",
            )?;
            for (i, workspace) in workspaces.iter().enumerate() {
                stmt.execute(params![
                    user_id,
                    workspace.path.to_string_lossy(),
                    workspace.name,
                    i64::from(workspace.collapsed),
                    i as i64,
                ])?;
            }
        }
        tx.commit()?;
        Ok(())
    }

    pub fn load_setting(&self, user_id: &str, key: &str) -> Result<Option<String>, StoreError> {
        let mut stmt = self
            .conn
            .prepare("SELECT value FROM settings WHERE user_id = ?1 AND key = ?2")?;
        let mut rows = stmt.query(params![user_id, key])?;
        match rows.next()? {
            Some(row) => Ok(Some(row.get::<_, String>(0)?)),
            None => Ok(None),
        }
    }

    pub fn save_setting(&mut self, user_id: &str, key: &str, value: &str) -> Result<(), StoreError> {
        self.conn.execute(
            "INSERT INTO settings (user_id, key, value) VALUES (?1, ?2, ?3)
             ON CONFLICT(user_id, key) DO UPDATE SET value = excluded.value",
            params![user_id, key, value],
        )?;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::state::{ApprovalDecision, AppState, ItemKind};

    fn temp_db(name: &str) -> PathBuf {
        let dir = std::env::temp_dir().join(format!("agenticos-store-test-{}", std::process::id()));
        std::fs::create_dir_all(&dir).unwrap();
        let path = dir.join(format!("{name}.db"));
        let _ = std::fs::remove_file(&path);
        path
    }

    #[test]
    fn threads_roundtrip_and_stay_isolated_per_account() {
        let path = temp_db("threads");
        let mut store = LocalStore::open(&path).unwrap();
        let mut state = AppState::default();
        let index = state.new_thread("整理本地记录".into()).unwrap();
        let id = state.threads[index].id.clone();
        state.push_item(index, &id, ItemKind::Text("第一段".into()));
        state.open_remote_approval(
            index,
            &id,
            "call-1".into(),
            "run_command".into(),
            "{\"command\":\"dir\"}".into(),
            serde_json::json!({"command": "dir"}),
        );
        state.resolve_remote_approval(index, &id, "call-1", true);
        let saved = state.threads.clone();
        store.save_threads("alice", &saved).unwrap();

        let loaded = store.load_threads("alice").unwrap();
        assert_eq!(loaded.len(), saved.len());
        assert_eq!(loaded.last().unwrap().id, id);
        assert!(matches!(
            loaded.last().unwrap().turns[0].items[1].kind,
            ItemKind::Text(ref text) if text == "第一段"
        ));
        // Another account on the same machine must not see Alice's rows.
        assert!(store.load_threads("bob").unwrap().is_empty());

        // Saving Bob does not wipe Alice's history.
        store.save_threads("bob", &saved[..1]).unwrap();
        assert_eq!(store.load_threads("alice").unwrap().len(), saved.len());
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn hydrate_restores_history_and_closes_interrupted_runs() {
        let path = temp_db("hydrate");
        let mut store = LocalStore::open(&path).unwrap();
        let mut state = AppState::default();
        let index = state.new_thread("运行中的任务".into()).unwrap();
        state.threads[index].turns[0].push(9, ItemKind::Approval(crate::state::ApprovalRequest {
            id: 9,
            remote_id: Some("r-1".into()),
            tool: "write_file".into(),
            target: "a.txt".into(),
            diff: String::new(),
            args: serde_json::json!({"path": "a.txt"}),
            state: crate::state::ApprovalState::Pending,
            decision: None,
            reason: None,
        }));
        state.threads[index].status = crate::state::ThreadStatus::Running;
        store.save_threads("carol", &state.threads[index..].to_vec()).unwrap();
        store
            .save_workspaces("carol", &[Workspace {
                name: "work".into(),
                path: PathBuf::from("C:/work"),
                collapsed: true,
            }])
            .unwrap();

        let threads = store.load_threads("carol").unwrap();
        let workspaces = store.load_workspaces("carol").unwrap();
        let mut fresh = AppState::default();
        fresh.hydrate(threads, workspaces);
        assert_eq!(fresh.threads.len(), 1);
        assert!(!fresh.threads[0].running(), "interrupted run must not look active");
        assert!(fresh.threads[0].stopped);
        assert_eq!(fresh.threads[0].turns[0].status, crate::state::ThreadStatus::Done);
        assert_eq!(fresh.workspaces[0].path, PathBuf::from("C:/work"));
        assert!(fresh.workspaces[0].collapsed);
        let next = fresh.new_thread("下一个任务".into()).unwrap();
        assert_eq!(fresh.threads[next].id, "thread-3", "thread ids continue without collision");
        // Approval data survives JSON round-trip for the approval card.
        match &fresh.threads[0].turns[0].items[1].kind {
            ItemKind::Approval(a) => {
                assert_eq!(a.remote_id.as_deref(), Some("r-1"));
                assert_eq!(a.args["path"], "a.txt");
                assert_eq!(a.decision, None);
                let _ = ApprovalDecision::Approve;
            }
            other => panic!("unexpected item: {other:?}"),
        }
        let _ = std::fs::remove_file(&path);
    }

    #[test]
    fn settings_and_workspaces_roundtrip() {
        let path = temp_db("settings");
        let mut store = LocalStore::open(&path).unwrap();
        store.save_setting("dave", "policy", "auto").unwrap();
        store.save_setting("dave", "policy", "ask").unwrap();
        assert_eq!(store.load_setting("dave", "policy").unwrap().as_deref(), Some("ask"));
        assert_eq!(store.load_setting("erin", "policy").unwrap(), None);
        store
            .save_workspaces(
                "dave",
                &[Workspace {
                    name: "AgenticOS".into(),
                    path: PathBuf::from("C:/repo"),
                    collapsed: false,
                }],
            )
            .unwrap();
        let loaded = store.load_workspaces("dave").unwrap();
        assert_eq!(loaded.len(), 1);
        assert_eq!(loaded[0].name, "AgenticOS");
        let _ = std::fs::remove_file(&path);
    }
}
