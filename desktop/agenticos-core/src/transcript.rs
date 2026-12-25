//! Local, append-only run transcripts for the desktop harness.
//!
//! Each run writes one JSONL file under
//! `<workspace>/.agenticos/transcripts/<session>/<run>.jsonl`, containing every
//! projected [`CoreEvent`] with a timestamp and sequence number. This is the
//! local observability substrate for replay, auditing and an offline agent eval
//! harness. Everything stays on this machine; no cloud service is contacted.

use std::fs::{self, OpenOptions};
use std::io::Write;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;
use std::time::{SystemTime, UNIX_EPOCH};

use serde::{Deserialize, Serialize};

use crate::events::CoreEvent;

const TRANSCRIPT_DIR: &str = ".agenticos/transcripts";
const MAX_TRANSCRIPT_BYTES: u64 = 8 * 1024 * 1024;
static RUN_SEQ: AtomicU64 = AtomicU64::new(1);

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TranscriptEntry {
    pub ts_ms: u64,
    pub seq: u64,
    pub event: CoreEvent,
}

#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct TranscriptSummary {
    pub session: String,
    pub run: String,
    pub events: usize,
    pub bytes: u64,
    pub errors: usize,
    pub tool_calls: usize,
    pub interrupted: bool,
}

pub fn now_ms() -> u64 {
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .map(|d| d.as_millis() as u64)
        .unwrap_or(0)
}

/// Keep transcript directory names safe on Windows and portable across OSes.
pub fn sanitize_segment(raw: &str) -> String {
    let cleaned: String = raw
        .chars()
        .map(|c| {
            if c.is_ascii_alphanumeric() || c == '-' || c == '_' {
                c
            } else {
                '_'
            }
        })
        .take(64)
        .collect();
    let cleaned = cleaned.trim_matches('_');
    if cleaned.is_empty() {
        "session".into()
    } else {
        cleaned.into()
    }
}

#[derive(Debug)]
pub struct TranscriptRecorder {
    path: PathBuf,
    file: Mutex<Option<fs::File>>,
    seq: AtomicU64,
    bytes: AtomicU64,
}

impl TranscriptRecorder {
    /// Create a new run transcript. A broken or read-only workspace simply
    /// disables recording; observability must never break an agent run.
    pub fn new(workspace: &Path, session_id: &str) -> Self {
        let run_id = format!("{}-{:04}", now_ms(), RUN_SEQ.fetch_add(1, Ordering::Relaxed));
        let dir = workspace
            .join(TRANSCRIPT_DIR)
            .join(sanitize_segment(session_id));
        let path = dir.join(format!("{}.jsonl", run_id));
        let file = fs::create_dir_all(&dir)
            .ok()
            .and_then(|_| {
                OpenOptions::new()
                    .create(true)
                    .append(true)
                    .open(&path)
                    .ok()
            });
        Self { path, file: Mutex::new(file), seq: AtomicU64::new(0), bytes: AtomicU64::new(0) }
    }

    pub fn path(&self) -> &Path {
        &self.path
    }

    pub fn record(&self, event: &CoreEvent) -> bool {
        let Ok(line) = serde_json::to_string(&TranscriptEntry {
            ts_ms: now_ms(),
            seq: self.seq.fetch_add(1, Ordering::Relaxed) + 1,
            event: event.clone(),
        }) else {
            return false;
        };
        let Ok(mut guard) = self.file.lock() else {
            return false;
        };
        let Some(file) = guard.as_mut() else {
            return false;
        };
        let added = line.len() as u64 + 1;
        if self.bytes.load(Ordering::Relaxed).saturating_add(added) > MAX_TRANSCRIPT_BYTES {
            return false;
        }
        if writeln!(file, "{line}").is_err() {
            *guard = None;
            return false;
        }
        self.bytes.fetch_add(added, Ordering::Relaxed);
        true
    }
}

fn parse_summary(session: &str, path: &Path) -> Option<TranscriptSummary> {
    let raw = fs::read_to_string(path).ok()?;
    let mut summary = TranscriptSummary {
        session: session.into(),
        run: path.file_stem()?.to_string_lossy().into_owned(),
        events: 0,
        bytes: raw.len() as u64,
        errors: 0,
        tool_calls: 0,
        interrupted: false,
    };
    for line in raw.lines() {
        let Ok(entry) = serde_json::from_str::<TranscriptEntry>(line) else {
            continue;
        };
        summary.events += 1;
        match entry.event {
            CoreEvent::Error { .. } => summary.errors += 1,
            CoreEvent::ToolCall { .. } => summary.tool_calls += 1,
            CoreEvent::TurnCompleted { interrupted } => summary.interrupted |= interrupted,
            _ => {}
        }
    }
    Some(summary)
}

/// List local transcripts, newest first.
pub fn list_transcripts(workspace: &Path) -> Vec<TranscriptSummary> {
    let root = workspace.join(TRANSCRIPT_DIR);
    let mut out = Vec::new();
    let Ok(sessions) = fs::read_dir(&root) else {
        return out;
    };
    for session in sessions.flatten() {
        if !session.file_type().map(|t| t.is_dir()).unwrap_or(false) {
            continue;
        }
        let name = session.file_name().to_string_lossy().into_owned();
        let Ok(runs) = fs::read_dir(session.path()) else {
            continue;
        };
        for run in runs.flatten() {
            if run.path().extension().and_then(|e| e.to_str()) != Some("jsonl") {
                continue;
            }
            if let Some(summary) = parse_summary(&name, &run.path()) {
                out.push(summary);
            }
        }
    }
    out.sort_by(|a, b| b.run.cmp(&a.run));
    out
}

/// Read the last `limit` entries of a transcript (newest first).
pub fn read_transcript(path: &Path, limit: usize) -> Vec<TranscriptEntry> {
    let Ok(raw) = fs::read_to_string(path) else {
        return Vec::new();
    };
    raw.lines()
        .filter_map(|line| serde_json::from_str::<TranscriptEntry>(line).ok())
        .rev()
        .take(limit)
        .collect()
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct ReplayToolStep {
    pub tool: String,
    pub args_summary: String,
    pub ok: Option<bool>,
    pub output_summary: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TranscriptReplay {
    pub run: String,
    pub prompt: String,
    pub answer: String,
    pub steps: Vec<ReplayToolStep>,
    pub errors: Vec<String>,
    pub notices: Vec<String>,
    pub events: usize,
    pub duration_ms: u64,
    pub interrupted: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct TranscriptDiff {
    pub summary: String,
    pub removed_steps: Vec<String>,
    pub added_steps: Vec<String>,
    pub answer_changed: bool,
    pub answer_left: String,
    pub answer_right: String,
}

fn clip(s: &str, max: usize) -> String {
    let trimmed = s.trim().replace('\n', " ");
    if trimmed.chars().count() > max {
        format!("{}…", trimmed.chars().take(max).collect::<String>())
    } else {
        trimmed
    }
}

fn read_entries_ordered(path: &Path) -> Vec<TranscriptEntry> {
    let Ok(raw) = fs::read_to_string(path) else {
        return Vec::new();
    };
    let mut entries: Vec<TranscriptEntry> = raw
        .lines()
        .filter_map(|l| serde_json::from_str::<TranscriptEntry>(l).ok())
        .collect();
    entries.sort_by_key(|e| e.seq);
    entries
}

/// Reconstruct a human-readable run summary from a JSONL transcript file.
pub fn replay_transcript(path: &Path) -> Option<TranscriptReplay> {
    let entries = read_entries_ordered(path);
    if entries.is_empty() {
        return None;
    }
    let run = path.file_stem().map(|s| s.to_string_lossy().into_owned()).unwrap_or_default();
    let mut prompt = String::new();
    let mut answer = String::new();
    let mut steps: Vec<ReplayToolStep> = Vec::new();
    let mut errors = Vec::new();
    let mut notices = Vec::new();
    let mut interrupted = false;
    for e in &entries {
        match &e.event {
            CoreEvent::UserMessage { text } => {
                if prompt.is_empty() {
                    prompt = clip(text, 300);
                }
            }
            CoreEvent::TextDelta { text } => answer.push_str(text),
            CoreEvent::ToolCall { tool, args, .. } => {
                if steps.len() < 500 {
                    steps.push(ReplayToolStep {
                        tool: tool.clone(),
                        args_summary: clip(&args.to_string(), 140),
                        ok: None,
                        output_summary: String::new(),
                    });
                }
            }
            CoreEvent::ToolResult { tool, output, ok, .. } => {
                if let Some(slot) = steps.iter_mut().rev().find(|s| s.tool == *tool && s.ok.is_none()) {
                    slot.ok = Some(*ok);
                    slot.output_summary = clip(output, 160);
                }
            }
            CoreEvent::Error { message } => errors.push(clip(message, 200)),
            CoreEvent::Notice { text } => notices.push(clip(text, 160)),
            CoreEvent::ModelSwitched { reason, .. } => notices.push(clip(reason, 160)),
            CoreEvent::TurnCompleted { interrupted: i } => interrupted = *i,
            _ => {}
        }
    }
    let duration_ms = entries.last().map(|l| l.ts_ms).unwrap_or(0).saturating_sub(entries.first().map(|f| f.ts_ms).unwrap_or(0));
    Some(TranscriptReplay {
        run,
        prompt,
        answer: clip(&answer, 1200),
        steps,
        errors,
        notices,
        events: entries.len(),
        duration_ms,
        interrupted,
    })
}

fn step_signature(step: &ReplayToolStep) -> String {
    format!("{}|{}|{:?}", step.tool, step.args_summary, step.ok)
}

/// LCS over tool steps to compute added/removed steps between two runs.
fn diff_steps(left: &[ReplayToolStep], right: &[ReplayToolStep]) -> (Vec<String>, Vec<String>) {
    let n = left.len();
    let m = right.len();
    let width = m + 1;
    let mut dp = vec![0u32; (n + 1) * width];
    for i in (0..n).rev() {
        for j in (0..m).rev() {
            let idx = i * width + j;
            dp[idx] = if step_signature(&left[i]) == step_signature(&right[j]) {
                dp[(i + 1) * width + (j + 1)] + 1
            } else {
                dp[(i + 1) * width + j].max(dp[i * width + (j + 1)])
            };
        }
    }
    let mut removed = Vec::new();
    let mut added = Vec::new();
    let (mut i, mut j) = (0usize, 0usize);
    while i < n && j < m {
        if step_signature(&left[i]) == step_signature(&right[j]) {
            i += 1;
            j += 1;
        } else if dp[(i + 1) * width + j] >= dp[i * width + (j + 1)] {
            removed.push(format!("{} {}", left[i].tool, left[i].args_summary));
            i += 1;
        } else {
            added.push(format!("{} {}", right[j].tool, right[j].args_summary));
            j += 1;
        }
    }
    while i < n {
        removed.push(format!("{} {}", left[i].tool, left[i].args_summary));
        i += 1;
    }
    while j < m {
        added.push(format!("{} {}", right[j].tool, right[j].args_summary));
        j += 1;
    }
    (removed, added)
}

/// Diff two runs: tool-step trajectory changes plus final answer comparison.
pub fn diff_transcripts(left: &TranscriptReplay, right: &TranscriptReplay) -> TranscriptDiff {
    let (removed_steps, added_steps) = diff_steps(&left.steps, &right.steps);
    TranscriptDiff {
        summary: format!(
            "工具步骤 {} → {}；移除 {} 步 / 新增 {} 步；耗时 {}ms → {}ms；错误 {} → {}",
            left.steps.len(),
            right.steps.len(),
            removed_steps.len(),
            added_steps.len(),
            left.duration_ms,
            right.duration_ms,
            left.errors.len(),
            right.errors.len(),
        ),
        removed_steps,
        added_steps,
        answer_changed: left.answer != right.answer,
        answer_left: left.answer.clone(),
        answer_right: right.answer.clone(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use serde_json::Value;

    #[test]
    fn sanitize_segment_strips_unsafe_characters() {
        assert_eq!(sanitize_segment("../../etc/passwd"), "etc_passwd");
        assert_eq!(sanitize_segment("session_123"), "session_123");
        assert_eq!(sanitize_segment("..."), "session");
    }

    #[test]
    fn recorder_writes_parseable_entries() {
        let base = std::env::temp_dir().join(format!("agenticos-transcript-{}", now_ms()));
        let rec = TranscriptRecorder::new(&base, "s-1");
        assert!(rec.record(&CoreEvent::UserMessage { text: "你好".into() }));
        assert!(rec.record(&CoreEvent::ToolCall {
            id: "t1".into(),
            tool: "read_file".into(),
            args: Value::Null,
        }));
        assert!(rec.record(&CoreEvent::TurnCompleted { interrupted: false }));

        let entries = read_transcript(rec.path(), 10);
        assert_eq!(entries.len(), 3);
        assert_eq!(entries[0].seq, 3);
        assert!(matches!(entries[2].event, CoreEvent::UserMessage { .. }));
        let summaries = list_transcripts(&base);
        assert_eq!(summaries.len(), 1);
        assert_eq!(summaries[0].events, 3);
        assert_eq!(summaries[0].tool_calls, 1);
        assert!(!summaries[0].interrupted);
        let _ = fs::remove_dir_all(&base);
    }

    #[test]
    fn replay_and_diff_capture_trajectory_changes() {
        let base = std::env::temp_dir().join(format!("agenticos-replay-{}", now_ms()));
        fs::create_dir_all(&base).unwrap();
        let p1 = base.join("run-a.jsonl");
        let p2 = base.join("run-b.jsonl");
        let make = |path: &Path, tool_seq: &[&str], answer: &str| {
            let mut lines = String::new();
            let mut seq = 1;
            let mut push = |ev: CoreEvent| {
                let line = serde_json::to_string(&TranscriptEntry { ts_ms: 100 + seq, seq, event: ev }).unwrap();
                lines.push_str(&line);
                lines.push('\n');
                seq += 1;
            };
            push(CoreEvent::UserMessage { text: "做任务".into() });
            for t in tool_seq {
                push(CoreEvent::ToolCall { id: (*t).into(), tool: (*t).into(), args: serde_json::json!({"x": 1}) });
                push(CoreEvent::ToolResult { id: (*t).into(), tool: (*t).into(), output: "ok".into(), ok: true });
            }
            push(CoreEvent::TextDelta { text: answer.into() });
            push(CoreEvent::TurnCompleted { interrupted: false });
            fs::write(path, lines).unwrap();
        };
        make(&p1, &["read_file"], "结果 A");
        make(&p2, &["grep_files", "read_file"], "结果 B");
        let r1 = replay_transcript(&p1).unwrap();
        let r2 = replay_transcript(&p2).unwrap();
        assert_eq!(r1.steps.len(), 1);
        assert_eq!(r1.steps[0].ok, Some(true));
        assert_eq!(r1.answer, "结果 A");
        let d = diff_transcripts(&r1, &r2);
        assert_eq!(d.added_steps.len(), 1);
        assert!(d.added_steps[0].starts_with("grep_files"));
        assert!(d.removed_steps.is_empty());
        assert!(d.answer_changed);
        let _ = fs::remove_dir_all(&base);
    }
}
