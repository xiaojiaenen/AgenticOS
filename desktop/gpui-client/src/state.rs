//! Codex-style domain model: Thread / Turn / Item.
//!
//! The authoritative session, memory and skill state lives on the AgenticOS
//! server; this module is the local projection plus the client state machine.
//! Thread/Turn/Item projection for the UI. Runtime events arrive from `agenticos-core`.

use serde::{Deserialize, Serialize};
use std::path::PathBuf;

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub enum ApprovalPolicy {
    Ask,
    Auto,
    Full,
}

impl ApprovalPolicy {
    pub fn label(self) -> &'static str {
        match self {
            Self::Ask => "需要批准",
            Self::Auto => "自动审核",
            Self::Full => "完全访问权限",
        }
    }
    pub fn code(self) -> &'static str {
        match self {
            Self::Ask => "ask",
            Self::Auto => "auto",
            Self::Full => "full",
        }
    }
}

impl ApprovalPolicy {
    pub fn from_code(code: &str) -> Option<Self> {
        match code {
            "ask" => Some(Self::Ask),
            "auto" => Some(Self::Auto),
            "full" => Some(Self::Full),
            _ => None,
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum RunMode {
    Local,
    Worktree,
    Cloud,
}

impl RunMode {
    pub fn label(self) -> &'static str {
        match self {
            Self::Local => "本机工作区",
            Self::Worktree => "独立副本",
            Self::Cloud => "云端沙箱",
        }
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub enum ThreadStatus {
    Idle,
    Running,
    WaitingApproval,
    Done,
    Error,
}

impl ThreadStatus {
    pub fn is_active(self) -> bool {
        matches!(self, Self::Running | Self::WaitingApproval)
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub enum ApprovalState {
    Pending,
    Saving,
    Rejected,
    Saved,
}

impl Default for ApprovalState {
    fn default() -> Self {
        Self::Pending
    }
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub enum ApprovalDecision {
    Approve,
    Modify(String),
    Reject,
    Respond(String),
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct ApprovalRequest {
    pub id: u64,
    pub remote_id: Option<String>,
    pub tool: String,
    pub target: String,
    pub diff: String,
    pub args: serde_json::Value,
    pub state: ApprovalState,
    pub decision: Option<ApprovalDecision>,
}

impl ApprovalRequest {
    pub fn pending(&self) -> bool {
        self.state == ApprovalState::Pending
    }
}

#[derive(Clone, Copy, Debug, Eq, PartialEq, Serialize, Deserialize)]
pub enum Format {
    Ppt,
    Word,
    Sheet,
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Deliverable {
    pub format: Format,
    pub name: String,
    pub body: String,
    pub revision: u32,
    pub persisted: bool,
    /// Workspace-relative path of the exported file, when available.
    #[serde(default)]
    pub path: Option<String>,
}

impl Deliverable {
    #[cfg(test)]
    pub fn new(format: Format, name: impl Into<String>, body: impl Into<String>) -> Self {
        Self { format, name: name.into(), body: body.into(), revision: 1, persisted: false, path: None }
    }
    pub fn label(&self) -> &'static str {
        match self.format {
            Format::Ppt => "PPTX",
            Format::Word => "DOCX",
            Format::Sheet => "XLSX",
        }
    }
    #[cfg(test)]
    pub fn changed(&mut self, instruction: &str) {
        self.body.push_str("\n新要求：");
        self.body.push_str(instruction.trim());
        self.revision += 1;
        self.persisted = false;
    }
}

/// Ordered activity entries inside a Turn — the Codex "items" stream.
#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub enum ItemKind {
    UserMessage(String),
    Reasoning(String),
    Text(String),
    ToolCall { tool: String, detail: String },
    ToolResult { tool: String, detail: String, ok: bool },
    Approval(ApprovalRequest),
    Artifact(Deliverable),
    Error(String),
    Status(String),
}

#[derive(Clone, Debug, PartialEq, Serialize, Deserialize)]
pub struct Item {
    pub id: u64,
    pub kind: ItemKind,
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Turn {
    pub id: u64,
    pub prompt: String,
    pub items: Vec<Item>,
    pub status: ThreadStatus,
    pub policy: ApprovalPolicy,
    pub model: String,
}

impl Turn {
    pub fn push(&mut self, id: u64, kind: ItemKind) {
        self.items.push(Item { id, kind });
    }
    pub fn approval(&self) -> Option<&ApprovalRequest> {
        self.items.iter().rev().find_map(|item| match &item.kind {
            ItemKind::Approval(request) => Some(request),
            _ => None,
        })
    }
    pub fn approval_mut(&mut self) -> Option<&mut ApprovalRequest> {
        self.items.iter_mut().rev().find_map(|item| match &mut item.kind {
            ItemKind::Approval(request) => Some(request),
            _ => None,
        })
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Thread {
    pub id: String,
    pub title: String,
    pub workspace: Option<usize>,
    pub status: ThreadStatus,
    pub turns: Vec<Turn>,
    pub stopped: bool,
    pub draft_generation: u64,
}

impl Thread {
    pub fn running(&self) -> bool {
        self.status.is_active()
    }
    pub fn current_turn(&self) -> Option<&Turn> {
        self.turns.last()
    }
    pub fn current_turn_mut(&mut self) -> Option<&mut Turn> {
        self.turns.last_mut()
    }
    pub fn approval(&self) -> Option<&ApprovalRequest> {
        self.current_turn().and_then(Turn::approval)
    }
    pub fn deliverable(&self) -> Option<&Deliverable> {
        self.turns.iter().rev().find_map(|turn| {
            turn.items.iter().rev().find_map(|item| match &item.kind {
                ItemKind::Artifact(file) => Some(file),
                _ => None,
            })
        })
    }
}

#[derive(Clone, Debug, Serialize, Deserialize)]
pub struct Workspace {
    pub name: String,
    pub path: PathBuf,
    pub collapsed: bool,
}

#[derive(Clone, Debug)]
pub struct Composer {
    pub policy: ApprovalPolicy,
    pub model: String,
    pub mode: RunMode,
    pub workspace: Option<usize>,
}

impl Default for Composer {
    fn default() -> Self {
        Self {
            policy: ApprovalPolicy::Full,
            // Synced from the server's primary chat model after login.
            model: "服务端主模型".into(),
            mode: RunMode::Local,
            workspace: Some(0),
        }
    }
}

#[derive(Clone, Debug)]
pub struct AppState {
    pub workspaces: Vec<Workspace>,
    pub threads: Vec<Thread>,
    pub active: Option<usize>,
    /// True when the center pane shows the Codex empty state.
    pub home: bool,
    pub library_page: bool,
    pub composer: Composer,
    pub library: Vec<Deliverable>,
    pub draft_generation: u64,
    pub query: String,
    pub notice: String,
    pub review_open: bool,
    next_thread: u64,
    next_item: u64,
}

impl Default for AppState {
    fn default() -> Self {
        let workspace = Workspace {
            name: "AgenticOS".into(),
            path: PathBuf::from("E:/Code/AgenticOS"),
            collapsed: false,
        };
        let sample = Deliverable {
            format: Format::Word,
            name: "门店反馈分析.docx".into(),
            body: "先聚焦高频问题，减少不必要的重复说明。\n建议：明确答复和转接责任人，再安排一次跟进检查。".into(),
            revision: 1,
            persisted: true,
            path: None,
        };
        let mut thread = Thread {
            id: "thread-1".into(),
            title: "门店反馈整理".into(),
            workspace: Some(0),
            status: ThreadStatus::Done,
            turns: Vec::new(),
            stopped: false,
            draft_generation: 0,
        };
        let mut turn = Turn {
            id: 1,
            prompt: "把这份资料整理成重点摘要，并列出后续行动。".into(),
            items: Vec::new(),
            status: ThreadStatus::Done,
            policy: ApprovalPolicy::Full,
            model: "服务端主模型".into(),
        };
        turn.push(1, ItemKind::UserMessage(turn.prompt.clone()));
        turn.push(2, ItemKind::Text("已整理出主要结论与后续行动，成果文件可在审阅面板中查看。".into()));
        turn.push(3, ItemKind::Artifact(sample.clone()));
        thread.turns.push(turn);
        Self {
            workspaces: vec![workspace],
            threads: vec![thread],
            active: None,
            home: true,
            library_page: false,
            composer: Composer::default(),
            library: vec![sample],
            draft_generation: 0,
            query: String::new(),
            notice: String::new(),
            review_open: false,
            next_thread: 2,
            next_item: 4,
        }
    }
}

impl AppState {
    fn take_item_id(&mut self) -> u64 {
        let id = self.next_item;
        self.next_item += 1;
        id
    }
    pub fn threads_in(&self, workspace: usize) -> Vec<usize> {
        let query = self.query.trim().to_lowercase();
        self.threads
            .iter()
            .enumerate()
            .rev()
            .filter(|(_, t)| {
                t.workspace == Some(workspace)
                    && (query.is_empty() || t.title.to_lowercase().contains(&query))
            })
            .map(|(n, _)| n)
            .collect()
    }
    pub fn ungrouped_threads(&self) -> Vec<usize> {
        let query = self.query.trim().to_lowercase();
        self.threads
            .iter()
            .enumerate()
            .rev()
            .filter(|(_, t)| {
                t.workspace.is_none() && (query.is_empty() || t.title.to_lowercase().contains(&query))
            })
            .map(|(n, _)| n)
            .collect()
    }
    pub fn current_thread(&self) -> Option<&Thread> {
        self.active.and_then(|i| self.threads.get(i))
    }
    pub fn home(&mut self) {
        self.active = None;
        self.home = true;
        self.library_page = false;
        self.review_open = false;
        self.draft_generation = self.draft_generation.wrapping_add(1);
    }
    /// Replace the in-memory projection with the local SQLite rows that belong
    /// to the signed-in cloud account. Interrupted runs are closed out because
    /// no local runtime survives a process restart.
    pub fn hydrate(&mut self, mut threads: Vec<Thread>, workspaces: Vec<Workspace>) {
        let mut max_thread = 0u64;
        let mut max_item = 0u64;
        for thread in &mut threads {
            if let Some(n) = thread.id.strip_prefix("thread-").and_then(|s| s.parse::<u64>().ok()) {
                max_thread = max_thread.max(n);
            }
            thread.draft_generation = 0;
            if thread.running() {
                thread.stopped = true;
                thread.status = ThreadStatus::Done;
            }
            for turn in &mut thread.turns {
                if turn.status.is_active() {
                    turn.status = ThreadStatus::Done;
                }
                for item in &turn.items {
                    max_item = max_item.max(item.id);
                }
            }
        }
        self.threads = threads;
        if !workspaces.is_empty() {
            self.workspaces = workspaces;
        }
        self.library.clear();
        self.active = None;
        self.home = true;
        self.library_page = false;
        self.review_open = false;
        self.query.clear();
        self.next_thread = max_thread + 1;
        self.next_item = max_item + 1;
        self.composer.workspace = if self.workspaces.is_empty() { None } else { Some(0) };
        self.draft_generation = self.draft_generation.wrapping_add(1);
    }

    /// Drop everything that belongs to the signed-out account. Local history
    /// stays in SQLite under that account id for the next sign-in.
    pub fn clear_session(&mut self) {
        self.threads.clear();
        self.library.clear();
        self.active = None;
        self.home = true;
        self.library_page = false;
        self.review_open = false;
        self.query.clear();
        self.composer.policy = ApprovalPolicy::Full;
        self.composer.model = "服务端主模型".into();
        self.next_thread = 1;
        self.next_item = 1;
        self.draft_generation = self.draft_generation.wrapping_add(1);
    }

    pub fn library(&mut self) {
        self.active = None;
        self.home = false;
        self.library_page = true;
        self.review_open = false;
        self.draft_generation = self.draft_generation.wrapping_add(1);
    }
    pub fn switch(&mut self, index: usize) {
        if self.threads.get(index).is_some() && self.active != Some(index) {
            self.active = Some(index);
            self.home = false;
            self.library_page = false;
            self.review_open = false;
            self.draft_generation = self.draft_generation.wrapping_add(1);
        }
    }
    pub fn add_workspace(&mut self, name: impl Into<String>, path: PathBuf) -> usize {
        let index = self.workspaces.len();
        self.workspaces.push(Workspace { name: name.into(), path, collapsed: false });
        self.composer.workspace = Some(index);
        index
    }
    pub fn toggle_workspace(&mut self, index: usize) {
        if let Some(workspace) = self.workspaces.get_mut(index) {
            workspace.collapsed = !workspace.collapsed;
        }
    }
    pub fn new_thread(&mut self, prompt: String) -> Option<usize> {
        let text = prompt.trim();
        if text.is_empty() {
            return None;
        }
        if self.threads.iter().any(Thread::running) {
            return None;
        }
        let title: String = text.lines().next().unwrap_or_default().chars().take(32).collect();
        let index = self.threads.len();
        let thread_id = format!("thread-{}", self.next_thread);
        self.next_thread += 1;
        let item_id = self.take_item_id();
        let mut turn = Turn {
            id: thread_id.parse().unwrap_or(index as u64 + 1),
            prompt: text.to_owned(),
            items: Vec::new(),
            status: ThreadStatus::Running,
            policy: self.composer.policy,
            model: self.composer.model.clone(),
        };
        turn.push(item_id, ItemKind::UserMessage(text.to_owned()));
        self.threads.push(Thread {
            id: thread_id,
            title,
            workspace: self.composer.workspace,
            status: ThreadStatus::Running,
            turns: vec![turn],
            stopped: false,
            draft_generation: self.draft_generation,
        });
        self.active = Some(index);
        self.home = false;
        self.library_page = false;
        self.review_open = false;
        self.draft_generation = self.draft_generation.wrapping_add(1);
        Some(index)
    }
    pub fn push_item(&mut self, index: usize, thread_id: &str, kind: ItemKind) -> Option<u64> {
        let id = self.take_item_id();
        let thread = self.threads.get_mut(index)?;
        if thread.id != thread_id {
            return None;
        }
        thread.current_turn_mut()?.push(id, kind);
        Some(id)
    }
    #[cfg(test)]
    pub fn finish_thread(
        &mut self,
        index: usize,
        thread_id: &str,
        response: String,
        deliverable: Option<Deliverable>,
    ) -> Option<u64> {
        let text_id = self.take_item_id();
        let artifact_id = deliverable.as_ref().map(|_| self.take_item_id());
        let approval_id = deliverable.as_ref().map(|_| self.take_item_id());
        let thread = self.threads.get_mut(index)?;
        if thread.id != thread_id || !thread.running() {
            return None;
        }
        let turn = thread.current_turn_mut()?;
        turn.push(text_id, ItemKind::Text(response));
        if let Some(file) = deliverable {
            if let Some(id) = artifact_id {
                turn.push(id, ItemKind::Artifact(file.clone()));
            }
            if let Some(id) = approval_id {
                turn.push(id, ItemKind::Approval(ApprovalRequest {
                    id,
                    remote_id: None,
                    tool: "write_file".into(),
                    target: format!("outputs/{}", file.name),
                    diff: "+42 −0".into(),
                    args: serde_json::Value::Null,
                    state: ApprovalState::Pending,
                    decision: None,
                }));
            }
        }
        thread.status = if approval_id.is_some() {
            ThreadStatus::WaitingApproval
        } else {
            ThreadStatus::Done
        };
        let status = thread.status;
        if let Some(turn) = thread.current_turn_mut() {
            turn.status = status;
        }
        Some(text_id)
    }
    pub fn stop(&mut self, index: usize, thread_id: &str) -> bool {
        let status_id = self.take_item_id();
        let Some(thread) = self.threads.get_mut(index) else { return false };
        if thread.id != thread_id || !thread.running() {
            return false;
        }
        if thread.approval().is_some_and(|a| a.state == ApprovalState::Saving) {
            return false;
        }
        thread.stopped = true;
        thread.status = ThreadStatus::Done;
        if let Some(turn) = thread.current_turn_mut() {
            turn.status = ThreadStatus::Done;
            turn.push(status_id, ItemKind::Status("已停止。未完成的步骤没有写入文件。".into()));
        }
        true
    }
    /// Two-phase commit: decision alone never claims the file was persisted.
    pub fn decide(
        &mut self,
        index: usize,
        thread_id: &str,
        approval_id: u64,
        decision: ApprovalDecision,
    ) -> Option<Deliverable> {
        let thread = self.threads.get_mut(index)?;
        if thread.id != thread_id || !matches!(decision, ApprovalDecision::Approve | ApprovalDecision::Modify(_)) {
            return None;
        }
        let file = thread.deliverable()?.clone();
        let approval = thread.current_turn_mut()?.approval_mut()?;
        if approval.id != approval_id || approval.state != ApprovalState::Pending {
            return None;
        }
        approval.decision = Some(decision);
        approval.state = ApprovalState::Saving;
        Some(file)
    }
    pub fn reject(&mut self, index: usize, thread_id: &str, approval_id: u64) -> bool {
        let status_id = self.take_item_id();
        let Some(thread) = self.threads.get_mut(index) else { return false };
        if thread.id != thread_id {
            return false;
        }
        let Some(approval) = thread.current_turn_mut().and_then(Turn::approval_mut) else { return false };
        if approval.id != approval_id || approval.state != ApprovalState::Pending {
            return false;
        }
        approval.state = ApprovalState::Rejected;
        approval.decision = Some(ApprovalDecision::Reject);
        thread.status = ThreadStatus::Done;
        if let Some(turn) = thread.current_turn_mut() {
            turn.status = ThreadStatus::Done;
            turn.push(status_id, ItemKind::Status("已拒绝。没有写入文件。".into()));
        }
        true
    }
    pub fn commit_saved(&mut self, index: usize, thread_id: &str, saved: Deliverable) -> bool {
        if !saved.persisted {
            return false;
        }
        let Some(thread) = self.threads.get_mut(index) else { return false };
        if thread.id != thread_id {
            return false;
        }
        let Some(approval) = thread.current_turn_mut().and_then(Turn::approval_mut) else { return false };
        if approval.state != ApprovalState::Saving || approval.target != format!("outputs/{}", saved.name) {
            return false;
        }
        let Some(old) = self.library.first().cloned() else { return false };
        if old.name != saved.name || saved.revision != old.revision + 1 {
            return false;
        }
        self.library[0] = saved.clone();
        approval.state = ApprovalState::Saved;
        thread.status = ThreadStatus::Done;
        if let Some(turn) = thread.current_turn_mut() {
            turn.status = ThreadStatus::Done;
        }
        true
    }

    /// Append streamed text, merging into the preceding text item when possible.
    pub fn append_text(&mut self, index: usize, thread_id: &str, text: &str) -> bool {
        let id = self.take_item_id();
        let Some(thread) = self.threads.get_mut(index) else { return false };
        if thread.id != thread_id || text.is_empty() {
            return false;
        }
        let Some(turn) = thread.current_turn_mut() else { return false };
        if let Some(last) = turn.items.last_mut() {
            if let ItemKind::Text(ref mut prev) = last.kind {
                prev.push_str(text);
                return true;
            }
        }
        turn.push(id, ItemKind::Text(text.to_string()));
        true
    }

    /// Inline approval originating from the local ADK-Rust confirmation handler.
    pub fn open_remote_approval(
        &mut self,
        index: usize,
        thread_id: &str,
        remote_id: String,
        tool: String,
        detail: String,
        args: serde_json::Value,
    ) -> Option<u64> {
        let id = self.take_item_id();
        let thread = self.threads.get_mut(index)?;
        if thread.id != thread_id {
            return None;
        }
        {
            let turn = thread.current_turn_mut()?;
            turn.push(id, ItemKind::Approval(ApprovalRequest {
                id,
                remote_id: Some(remote_id),
                tool,
                target: detail,
                diff: String::new(),
                args,
                state: ApprovalState::Pending,
                decision: None,
            }));
            turn.status = ThreadStatus::WaitingApproval;
        }
        thread.status = ThreadStatus::WaitingApproval;
        Some(id)
    }

    /// Mark a remote approval resolved; the turn continues until `complete_turn`.
    pub fn resolve_remote_approval(
        &mut self,
        index: usize,
        thread_id: &str,
        remote_id: &str,
        approved: bool,
    ) -> bool {
        let status_id = self.take_item_id();
        let Some(thread) = self.threads.get_mut(index) else { return false };
        if thread.id != thread_id {
            return false;
        }
        {
            let Some(turn) = thread.current_turn_mut() else { return false };
            let Some(approval) = turn.items.iter_mut().rev().find_map(|item| match &mut item.kind {
                ItemKind::Approval(a) if a.remote_id.as_deref() == Some(remote_id) && a.state == ApprovalState::Pending => Some(a),
                _ => None,
            }) else { return false };
            approval.decision = Some(if approved { ApprovalDecision::Approve } else { ApprovalDecision::Reject });
            approval.state = if approved { ApprovalState::Saved } else { ApprovalState::Rejected };
            turn.status = ThreadStatus::Running;
            turn.push(status_id, ItemKind::Status(
                if approved { "已批准，继续执行。".into() } else { "已拒绝，工具未执行。".into() }
            ));
        }
        thread.status = ThreadStatus::Running;
        true
    }

    /// Close the current turn after a runtime error without adding a status item.
    pub fn fail_turn(&mut self, index: usize, thread_id: &str) -> bool {
        let Some(thread) = self.threads.get_mut(index) else { return false };
        if thread.id != thread_id {
            return false;
        }
        thread.status = ThreadStatus::Done;
        if let Some(turn) = thread.current_turn_mut() {
            turn.status = ThreadStatus::Done;
        }
        true
    }

    pub fn complete_turn(&mut self, index: usize, thread_id: &str) -> bool {
        let status_id = self.take_item_id();
        let Some(thread) = self.threads.get_mut(index) else { return false };
        if thread.id != thread_id {
            return false;
        }
        thread.status = ThreadStatus::Done;
        if let Some(turn) = thread.current_turn_mut() {
            turn.status = ThreadStatus::Done;
            turn.push(status_id, ItemKind::Status("本轮完成。".into()));
        }
        true
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn started() -> (AppState, usize, String, Deliverable) {
        let mut state = AppState::default();
        let index = state.new_thread("整理门店反馈".into()).unwrap();
        let id = state.threads[index].id.clone();
        let mut file = state.library[0].clone();
        file.changed("把标题改短");
        state.finish_thread(index, &id, "请确认".into(), Some(file.clone()));
        (state, index, id, file)
    }

    #[test]
    fn approving_alone_does_not_claim_the_file_was_saved() {
        let (mut state, index, id, mut file) = started();
        let approval_id = state.current_thread().unwrap().approval().unwrap().id;
        assert_eq!(state.decide(index, &id, approval_id, ApprovalDecision::Approve).unwrap(), file);
        assert_eq!(state.library[0].revision, 1);
        file.persisted = true;
        assert_eq!(state.library[0].revision, 1, "before");
        assert_eq!(state.threads[index].approval().unwrap().state, ApprovalState::Saving);
        assert!(state.commit_saved(index, &id, file.clone()));
        assert_eq!(state.library[0].revision, 2);
        assert_eq!(state.threads[index].status, ThreadStatus::Done);
    }

    #[test]
    fn stale_and_repeated_ack_do_not_overwrite() {
        let (mut state, index, id, mut file) = started();
        let approval_id = state.current_thread().unwrap().approval().unwrap().id;
        let mut too_new = file.clone();
        too_new.revision += 2;
        too_new.persisted = true;
        assert!(state.decide(index, &id, approval_id, ApprovalDecision::Approve).is_some());
        assert!(!state.commit_saved(index, &id, too_new));
        assert_eq!(state.threads[index].approval().unwrap().state, ApprovalState::Saving);
        file.persisted = true;
        assert!(state.commit_saved(index, &id, file.clone()));
        assert!(!state.commit_saved(index, &id, file));
        assert_eq!(state.library[0].revision, 2);
    }

    #[test]
    fn reject_and_stop_keep_library_unchanged() {
        let (mut state, index, id, file) = started();
        let approval_id = state.current_thread().unwrap().approval().unwrap().id;
        assert!(state.reject(index, &id, approval_id));
        assert!(!state.commit_saved(index, &id, Deliverable { persisted: true, ..file }));
        assert_eq!(state.threads[index].status, ThreadStatus::Done);
        let i = state.new_thread("新任务".into()).unwrap();
        let id = state.threads[i].id.clone();
        assert!(state.stop(i, &id));
        assert!(state.finish_thread(i, &id, "late".into(), Some(Deliverable::new(Format::Word, "late.docx", "late"))).is_none());
    }

    #[test]
    fn workspace_groups_and_draft_generation() {
        let mut state = AppState::default();
        let i = state.new_thread("第一项".into()).unwrap();
        let generation = state.draft_generation;
        assert_eq!(state.threads_in(0), vec![i, 0], "newest first, sample thread last");
        assert_eq!(state.new_thread("第二项".into()), None, "parallel runs blocked");
        assert_eq!(state.draft_generation, generation);
        let id = state.threads[i].id.clone();
        state.stop(i, &id);
        let j = state.new_thread("第二项".into()).unwrap();
        assert_ne!(state.draft_generation, generation);
        assert_eq!(state.threads_in(0), vec![j, i, 0]);
    }

    #[test]
    fn legacy_deliverable_without_path_still_deserializes() {
        let raw = r#"{"format":"Word","name":"a.docx","body":"hello","revision":1,"persisted":true}"#;
        let d: Deliverable = serde_json::from_str(raw).unwrap();
        assert_eq!(d.path, None);
    }
}
