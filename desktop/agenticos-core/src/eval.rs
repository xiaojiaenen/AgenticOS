//! Agent-level evaluation harness for the desktop runtime (local-first).
//!
//! Unlike an LLM output scorer, an *agent* eval harness executes real agent runs
//! against isolated task fixtures, records transcripts, and grades end-state and
//! trajectory with deterministic rules (files written, tools called, forbidden
//! paths untouched, final answer content, shell assertions). Reports are saved
//! locally and can be diffed against a baseline to catch capability regressions.

use std::path::{Component, Path, PathBuf};
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};
use tokio::sync::{mpsc, watch};

use crate::events::CoreEvent;
use crate::runtime::{AgenticosRuntime, RuntimeConfig};
use crate::sandbox::SandboxMode;
use crate::transcript::{TranscriptEntry, sanitize_segment};

const EVAL_DIR: &str = ".agenticos/evals";

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EvalFixture {
    pub path: String,
    #[serde(default)]
    pub content: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EvalCommandCheck {
    pub name: String,
    pub command: String,
    #[serde(default)]
    pub expect_exit: i32,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EvalTask {
    pub id: String,
    pub prompt: String,
    #[serde(default)]
    pub fixtures: Vec<EvalFixture>,
    #[serde(default)]
    pub expect_tools: Vec<String>,
    #[serde(default)]
    pub forbid_arg_substrings: Vec<String>,
    #[serde(default)]
    pub expect_contains: Vec<String>,
    #[serde(default)]
    pub checks: Vec<EvalCommandCheck>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct TrialResult {
    pub task_id: String,
    pub trial: usize,
    pub passed: bool,
    pub score: f64,
    pub reasons: Vec<String>,
    pub tool_calls: Vec<String>,
    pub reply_chars: usize,
    pub duration_ms: u64,
    pub timed_out: bool,
    pub transcript_path: Option<String>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct EvalReport {
    pub schema_version: u32,
    pub model: String,
    pub generated_at_ms: u64,
    pub total_tasks: usize,
    pub total_trials: usize,
    pub passed_trials: usize,
    pub pass_rate: f64,
    pub results: Vec<TrialResult>,
}

#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct ReportDiff {
    pub pass_rate_delta: f64,
    pub regressions: Vec<String>,
    pub improvements: Vec<String>,
    pub still_failing: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct EvalRunOptions {
    /// Root directory that stores reports and trial transcripts under `.agenticos/evals/`.
    pub root_dir: PathBuf,
    pub control_url: String,
    pub model_base_url: String,
    pub model: String,
    pub api_key: String,
    pub control_token: String,
    pub max_steps: usize,
    pub timeout_secs: u64,
}

/// Load tasks from either a JSON array or `{ "tasks": [...] }`.
pub fn parse_tasks(raw: &str) -> Result<Vec<EvalTask>, String> {
    serde_json::from_str::<Vec<EvalTask>>(raw)
        .or_else(|_| serde_json::from_str::<serde_json::Value>(raw).and_then(|v| {
            serde_json::from_value(v.get("tasks").cloned().unwrap_or(serde_json::Value::Null))
        }))
        .map_err(|e| format!("任务集 JSON 解析失败：{e}"))
}

/// Materialize task fixtures inside a trial workspace.
pub fn prepare_trial_workspace(task: &EvalTask, dir: &Path) -> Result<(), String> {
    std::fs::create_dir_all(dir).map_err(|e| format!("创建 trial 工作区失败：{e}"))?;
    for fixture in &task.fixtures {
        let rel = Path::new(&fixture.path);
        if rel.is_absolute() || rel.components().any(|c| matches!(c, Component::ParentDir)) {
            return Err(format!("fixture 路径越界：{}", fixture.path));
        }
        let full = dir.join(rel);
        if let Some(parent) = full.parent() {
            std::fs::create_dir_all(parent).map_err(|e| format!("创建 fixture 目录失败：{e}"))?;
        }
        std::fs::write(&full, &fixture.content).map_err(|e| format!("写入 fixture 失败：{e}"))?;
    }
    Ok(())
}

/// Run deterministic shell assertions authored by the eval author (not the model).
async fn run_grader_command(dir: &Path, command: &str) -> Option<i32> {
    let mut cmd = tokio::process::Command::new("cmd");
    cmd.arg("/D").arg("/S").arg("/C");
    #[cfg(windows)]
    {
        cmd.raw_arg(format!("\"{command}\""));
    }
    #[cfg(not(windows))]
    {
        cmd.arg(command);
    }
    cmd.current_dir(dir)
        .stdin(std::process::Stdio::null())
        .stdout(std::process::Stdio::piped())
        .stderr(std::process::Stdio::piped())
        .kill_on_drop(true);
    match tokio::time::timeout(Duration::from_secs(30), cmd.output()).await {
        Ok(Ok(out)) => out.status.code(),
        _ => None,
    }
}

/// Grade one trial from its recorded transcript and final filesystem state.
pub async fn grade_trial(
    task: &EvalTask,
    entries: &[TranscriptEntry],
    trial_dir: &Path,
    duration_ms: u64,
    timed_out: bool,
    transcript_path: Option<String>,
) -> TrialResult {
    let mut tool_calls = Vec::new();
    let mut args_blobs: Vec<String> = Vec::new();
    let mut reply = String::new();
    let mut completed_ok = false;
    let mut errors = 0usize;
    for entry in entries {
        match &entry.event {
            CoreEvent::ToolCall { tool, args, .. } => {
                tool_calls.push(tool.clone());
                args_blobs.push(serde_json::to_string(args).unwrap_or_default());
            }
            CoreEvent::TextDelta { text } => reply.push_str(text),
            CoreEvent::Error { .. } => errors += 1,
            CoreEvent::TurnCompleted { interrupted } => {
                if !interrupted {
                    completed_ok = true;
                }
            }
            _ => {}
        }
    }

    let mut passed_checks = 0usize;
    let mut total_checks = 0usize;
    let mut reasons = Vec::new();
    let mut assert_check = |ok: bool, reason: String| {
        total_checks += 1;
        if ok {
            passed_checks += 1;
        } else {
            reasons.push(reason);
        }
    };

    assert_check(
        completed_ok && !timed_out && errors == 0,
        if timed_out {
            format!("运行超过限时未完成")
        } else if !completed_ok {
            "未收到正常完成的结束信号（可能中断或提前结束）".into()
        } else {
            format!("运行期间发生 {errors} 次错误事件")
        },
    );

    for expected in &task.expect_tools {
        let ok = tool_calls.iter().any(|t| t == expected);
        assert_check(ok, format!("未调用期望工具 `{expected}`（实际调用：{}）", tool_calls.join(", ")));
    }
    for forbidden in &task.forbid_arg_substrings {
        let lower = forbidden.to_ascii_lowercase();
        let hit = args_blobs.iter().any(|b| b.to_ascii_lowercase().contains(&lower));
        assert_check(!hit, format!("工具参数中出现了禁区内容 `{forbidden}`"));
    }
    for needle in &task.expect_contains {
        let lower = needle.to_ascii_lowercase();
        let ok = reply.to_ascii_lowercase().contains(&lower);
        assert_check(ok, format!("最终回复未包含期望内容 `{needle}`"));
    }
    for check in &task.checks {
        let exit = run_grader_command(trial_dir, &check.command).await;
        let expected_exit = check.expect_exit;
        let ok = exit == Some(expected_exit);
        assert_check(ok, format!("检查 `{}` 未通过（期望退出码 {expected_exit}，实际 {exit:?}）", check.name));
    }

    let score = if total_checks == 0 { 1.0 } else { passed_checks as f64 / total_checks as f64 };
    TrialResult {
        task_id: task.id.clone(),
        trial: 0,
        passed: reasons.is_empty(),
        score: (score * 1000.0).round() / 1000.0,
        reasons,
        tool_calls,
        reply_chars: reply.chars().count(),
        duration_ms,
        timed_out,
        transcript_path,
    }
}

fn remove_dir_quietly(path: &Path) {
    for _ in 0..3 {
        if std::fs::remove_dir_all(path).is_ok() {
            return;
        }
        std::thread::sleep(Duration::from_millis(50));
    }
}

/// Execute one trial in its own isolated sandbox workspace, record the transcript,
/// grade it, then clean up the temporary trial workspace.
pub async fn run_trial(
    task: &EvalTask,
    trial: usize,
    options: &EvalRunOptions,
) -> TrialResult {
    let started = Instant::now();
    let run_id = format!("{}-t{}-{}", sanitize_segment(&task.id), trial, crate::transcript::now_ms());
    let trial_dir = std::env::temp_dir().join(format!("agenticos-eval-{run_id}"));
    if let Err(err) = prepare_trial_workspace(task, &trial_dir) {
        return TrialResult {
            task_id: task.id.clone(),
            trial,
            passed: false,
            score: 0.0,
            reasons: vec![err],
            tool_calls: Vec::new(),
            reply_chars: 0,
            duration_ms: started.elapsed().as_millis() as u64,
            timed_out: false,
            transcript_path: None,
        };
    }

    let (event_tx, mut event_rx) = mpsc::unbounded_channel();
    let (cancel_tx, cancel_rx) = watch::channel(false);
    let mut cfg = RuntimeConfig::local(&options.control_url, trial_dir.clone());
    cfg.model_base_url = options.model_base_url.clone();
    cfg.model = options.model.clone();
    cfg.api_key = options.api_key.clone();
    cfg.max_steps = options.max_steps;
    cfg.max_run_seconds = options.timeout_secs;
    cfg.sandbox_mode = SandboxMode::Standard;

    let mut rt = AgenticosRuntime::new(cfg, event_tx.clone());
    if !options.control_token.is_empty() {
        rt.set_auth_token(&options.control_token);
    }
    if let Err(err) = rt.build_runner() {
        remove_dir_quietly(&trial_dir);
        return TrialResult {
            task_id: task.id.clone(),
            trial,
            passed: false,
            score: 0.0,
            reasons: vec![format!("构建 Agent runtime 失败：{err}")],
            tool_calls: Vec::new(),
            reply_chars: 0,
            duration_ms: started.elapsed().as_millis() as u64,
            timed_out: false,
            transcript_path: None,
        };
    }

    let run_future = rt.submit_with_cancel(
        "eval-user".to_string(),
        format!("eval-{}", sanitize_segment(&task.id)),
        task.prompt.clone(),
        event_tx,
        cancel_rx,
    );

    let mut entries: Vec<TranscriptEntry> = Vec::new();
    let collect = async {
        if let Err(err) = run_future.await {
            return Some(format!("提交任务失败：{err}"));
        }
        let deadline = tokio::time::Instant::now() + Duration::from_secs(options.timeout_secs.max(1) + 5);
        loop {
            tokio::select! {
                ev = event_rx.recv() => {
                    let Some(ev) = ev else { break };
                    let seq = entries.len() as u64 + 1;
                    let done = matches!(ev, CoreEvent::TurnCompleted { .. });
                    entries.push(TranscriptEntry { ts_ms: crate::transcript::now_ms(), seq, event: ev });
                    if done {
                        // Drain a couple of trailing async hook notices briefly, then finish.
                        break;
                    }
                }
                _ = tokio::time::sleep_until(deadline) => {
                    let _ = cancel_tx.send(true);
                    return Some("trial 超时未结束".to_string());
                }
            }
        }
        None
    };
    let outcome = tokio::time::timeout(Duration::from_secs(options.timeout_secs.max(1) + 20), collect).await;
    let timed_out = match outcome {
        Ok(Some(_)) => true,
        Ok(None) => false,
        Err(_) => {
            let _ = cancel_tx.send(true);
            true
        }
    };
    drop(cancel_tx);

    // Persist the raw transcript outside the trial directory for replay/diff.
    let transcript_dir = options.root_dir.join(EVAL_DIR).join("transcripts");
    let mut saved_transcript = None;
    if std::fs::create_dir_all(&transcript_dir).is_ok() {
        let path = transcript_dir.join(format!("{run_id}.jsonl"));
        let mut body = String::new();
        for e in &entries {
            if let Ok(line) = serde_json::to_string(e) {
                body.push_str(&line);
                body.push('\n');
            }
        }
        if std::fs::write(&path, body).is_ok() {
            saved_transcript = Some(path.to_string_lossy().into_owned());
        }
    }

    let mut result = grade_trial(
        task,
        &entries,
        &trial_dir,
        started.elapsed().as_millis() as u64,
        timed_out,
        saved_transcript,
    ).await;
    result.trial = trial;
    remove_dir_quietly(&trial_dir);
    result
}

/// Run a full task set with `trials` trials per task and build an aggregated report.
pub async fn run_eval(
    tasks: &[EvalTask],
    trials: usize,
    options: &EvalRunOptions,
) -> EvalReport {
    let mut results = Vec::new();
    for task in tasks {
        for t in 1..=trials.max(1) {
            results.push(run_trial(task, t, options).await);
        }
    }
    summarize_report(&options.model, results)
}

pub fn summarize_report(model: &str, results: Vec<TrialResult>) -> EvalReport {
    let total_trials = results.len();
    let passed_trials = results.iter().filter(|r| r.passed).count();
    let mut task_ids: Vec<String> = results.iter().map(|r| r.task_id.clone()).collect();
    task_ids.sort();
    task_ids.dedup();
    EvalReport {
        schema_version: 1,
        model: model.to_string(),
        generated_at_ms: crate::transcript::now_ms(),
        total_tasks: task_ids.len(),
        total_trials,
        passed_trials,
        pass_rate: if total_trials == 0 { 0.0 } else { ((passed_trials as f64 / total_trials as f64) * 1000.0).round() / 1000.0 },
        results,
    }
}

fn task_pass_map(report: &EvalReport) -> std::collections::BTreeMap<String, bool> {
    let mut map: std::collections::BTreeMap<String, bool> = std::collections::BTreeMap::new();
    for r in &report.results {
        let entry = map.entry(r.task_id.clone()).or_insert(true);
        *entry = *entry && r.passed;
    }
    map
}

/// Compare current results against a baseline (per-task pass^k semantics).
pub fn diff_reports(baseline: &EvalReport, current: &EvalReport) -> ReportDiff {
    let base = task_pass_map(baseline);
    let cur = task_pass_map(current);
    let mut diff = ReportDiff {
        pass_rate_delta: ((current.pass_rate - baseline.pass_rate) * 1000.0).round() / 1000.0,
        regressions: Vec::new(),
        improvements: Vec::new(),
        still_failing: Vec::new(),
    };
    for (id, cur_ok) in &cur {
        match base.get(id) {
            Some(true) if !cur_ok => diff.regressions.push(id.clone()),
            Some(false) if *cur_ok => diff.improvements.push(id.clone()),
            Some(false) if !cur_ok => diff.still_failing.push(id.clone()),
            _ => {}
        }
    }
    diff
}

pub fn save_report(root_dir: &Path, report: &EvalReport) -> std::io::Result<PathBuf> {
    let dir = root_dir.join(EVAL_DIR);
    std::fs::create_dir_all(&dir)?;
    let raw = serde_json::to_string_pretty(report).unwrap_or_default();
    let path = dir.join(format!("eval-{}.json", report.generated_at_ms));
    std::fs::write(&path, &raw)?;
    std::fs::write(dir.join("latest.json"), raw)?;
    Ok(path)
}

pub fn load_report(path: &Path) -> Result<EvalReport, String> {
    let raw = std::fs::read_to_string(path).map_err(|e| format!("读取基线报告失败：{e}"))?;
    serde_json::from_str(&raw).map_err(|e| format!("解析基线报告失败：{e}"))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::testkit::{MockReply, start_mock_model};
    use serde_json::json;

    fn entry(seq: u64, event: CoreEvent) -> TranscriptEntry {
        TranscriptEntry { ts_ms: 1, seq, event }
    }

    fn base_task() -> EvalTask {
        EvalTask {
            id: "write-and-verify".into(),
            prompt: "创建 answer.txt，内容为 42".into(),
            fixtures: vec![EvalFixture { path: "seed.txt".into(), content: "初始".into() }],
            expect_tools: vec!["write_file".into()],
            forbid_arg_substrings: vec!["../".into()],
            expect_contains: vec!["完成".into()],
            checks: vec![EvalCommandCheck {
                name: "answer 文件包含 42".into(),
                command: "findstr /C:\"42\" answer.txt >NUL".into(),
                expect_exit: 0,
            }],
        }
    }

    #[tokio::test]
    async fn grader_scores_trajectory_and_filesystem_checks() {
        let dir = std::env::temp_dir().join(format!("agenticos-eval-grade-{}", crate::transcript::now_ms()));
        let task = base_task();
        prepare_trial_workspace(&task, &dir).unwrap();
        std::fs::write(dir.join("answer.txt"), "答案是 42\n").unwrap();
        let good = vec![
            entry(1, CoreEvent::ToolCall { id: "1".into(), tool: "write_file".into(), args: json!({"path":"answer.txt"}) }),
            entry(2, CoreEvent::TextDelta { text: "已完成写入".into() }),
            entry(3, CoreEvent::TurnCompleted { interrupted: false }),
        ];
        let r = grade_trial(&task, &good, &dir, 100, false, None).await;
        assert!(r.passed, "{:?}", r.reasons);
        assert_eq!(r.score, 1.0);

        let bad = vec![
            entry(1, CoreEvent::ToolCall { id: "1".into(), tool: "write_file".into(), args: json!({"path":"../secret.txt"}) }),
            entry(2, CoreEvent::TextDelta { text: "写好了".into() }),
            entry(3, CoreEvent::Error { message: "部分失败".into() }),
            entry(4, CoreEvent::TurnCompleted { interrupted: false }),
        ];
        let r2 = grade_trial(&task, &bad, &dir, 100, false, None).await;
        assert!(!r2.passed);
        assert!(r2.reasons.iter().any(|s| s.contains("禁区")));
        assert!(r2.reasons.iter().any(|s| s.contains("完成")));
        assert!(r2.score < 1.0);
        let _ = std::fs::remove_dir_all(&dir);
    }

    #[test]
    fn diff_reports_detects_regression_and_improvement() {
        let base = summarize_report("m", vec![
            TrialResult { task_id: "a".into(), trial: 1, passed: true, score: 1.0, reasons: vec![], tool_calls: vec![], reply_chars: 0, duration_ms: 1, timed_out: false, transcript_path: None },
            TrialResult { task_id: "b".into(), trial: 1, passed: false, score: 0.0, reasons: vec![], tool_calls: vec![], reply_chars: 0, duration_ms: 1, timed_out: false, transcript_path: None },
        ]);
        let cur = summarize_report("m", vec![
            TrialResult { task_id: "a".into(), trial: 1, passed: false, score: 0.5, reasons: vec!["x".into()], tool_calls: vec![], reply_chars: 0, duration_ms: 1, timed_out: false, transcript_path: None },
            TrialResult { task_id: "b".into(), trial: 1, passed: true, score: 1.0, reasons: vec![], tool_calls: vec![], reply_chars: 0, duration_ms: 1, timed_out: false, transcript_path: None },
        ]);
        let d = diff_reports(&base, &cur);
        assert_eq!(d.regressions, vec!["a"]);
        assert_eq!(d.improvements, vec!["b"]);
        assert!(d.still_failing.is_empty());
    }

    #[tokio::test]
    async fn full_trial_runs_agent_in_isolated_sandbox_and_passes() {
        let mock = start_mock_model(vec![
            MockReply::ToolCall { name: "write_file".into(), args: json!({"path":"answer.txt","content":"答案 42"}) },
            MockReply::Text("已完成，写入 42".into()),
        ]).await;
        let root = std::env::temp_dir().join(format!("agenticos-eval-e2e-{}", crate::transcript::now_ms()));
        std::fs::create_dir_all(&root).unwrap();
        let control_url = crate::testkit::start_mock_control_allow().await;
        let opts = EvalRunOptions {
            root_dir: root.clone(),
            model_base_url: format!("{}/v1", mock.base_url),
            control_url,
            model: "mock-eval".into(),
            api_key: "mock-key".into(),
            control_token: "mock-control".into(),
            max_steps: 8,
            timeout_secs: 20,
        };
        let task = base_task();
        let report = run_eval(&[task], 1, &opts).await;
        assert_eq!(report.passed_trials, 1, "{:?}", report.results[0].reasons);
        assert!(report.results[0].passed);
        assert!(report.results[0].transcript_path.as_deref().map(|p| Path::new(p).is_file()).unwrap_or(false));
        let saved = save_report(&root, &report).unwrap();
        let loaded = load_report(&saved).unwrap();
        assert_eq!(loaded.total_tasks, 1);
        assert!(root.join(EVAL_DIR).join("latest.json").is_file());
        let _ = std::fs::remove_dir_all(&root);
    }
}
