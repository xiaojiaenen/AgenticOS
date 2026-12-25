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
}
