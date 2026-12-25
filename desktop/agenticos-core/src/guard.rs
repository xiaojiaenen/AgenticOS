//! Run-level guardrails for the local ADK loop.
//!
//! The backend harness caps both the number of agent steps (`AGENT_MAX_STEPS`)
//! and the wall-clock duration of a run (`WORKFLOW_RUN_TIMEOUT_SECONDS`). The
//! desktop execution plane mirrors those limits so a looping tool call or an
//! unreachable model endpoint cannot spin forever or burn the shared quota.

use std::time::{Duration, Instant};

pub const DEFAULT_MAX_STEPS: usize = 30;
pub const DEFAULT_MAX_RUN_SECONDS: u64 = 300;

#[derive(Debug, Clone)]
pub struct RunGuard {
    max_steps: usize,
    max_run: Duration,
    started: Instant,
    steps: usize,
}

impl RunGuard {
    pub fn new(max_steps: usize, max_run_seconds: u64) -> Self {
        Self {
            max_steps,
            max_run: Duration::from_secs(max_run_seconds),
            started: Instant::now(),
            steps: 0,
        }
    }

    pub fn with_start(max_steps: usize, max_run_seconds: u64, started: Instant) -> Self {
        Self {
            max_steps,
            max_run: Duration::from_secs(max_run_seconds),
            started,
            steps: 0,
        }
    }

    pub fn steps(&self) -> usize {
        self.steps
    }

    pub fn deadline(&self) -> Instant {
        self.started + self.max_run
    }

    pub fn timeout_message(&self) -> String {
        format!(
            "运行超过 {} 秒，已自动中止以防止额度耗尽。",
            self.max_run.as_secs()
        )
    }

    /// Record N tool calls in the current run; returns an error message once
    /// the configured step cap is exceeded.
    pub fn note_steps(&mut self, count: usize) -> Option<String> {
        self.steps = self.steps.saturating_add(count);
        if self.max_steps > 0 && self.steps > self.max_steps {
            Some(format!(
                "工具调用已达上限（{} 步），已自动中止。",
                self.max_steps
            ))
        } else {
            None
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn step_cap_allows_exact_limit_and_stops_after() {
        let mut guard = RunGuard::new(3, 60);
        assert!(guard.note_steps(2).is_none());
        assert!(guard.note_steps(1).is_none());
        assert_eq!(guard.steps(), 3);
        assert!(guard.note_steps(1).unwrap().contains("3 步"));
    }

    #[test]
    fn zero_max_steps_disables_step_limit() {
        let mut guard = RunGuard::new(0, 60);
        assert!(guard.note_steps(1000).is_none());
    }

    #[test]
    fn deadline_is_anchored_to_start() {
        let start = Instant::now();
        let guard = RunGuard::with_start(10, 30, start);
        assert_eq!(guard.deadline(), start + Duration::from_secs(30));
        assert!(guard.timeout_message().contains("30 秒"));
    }
}
