//! Local agent-level eval runner.
//!
//! Usage:
//!   agenticos-eval --tasks desktop/agenticos-core/evals/smoke-tasks.json \
//!     --token <JWT> --model <model-name> [--trials 1] [--baseline report.json] [--fail-on-regression]
//!
//! Tokens and model names can also come from `AGENTICOS_TOKEN` / `AGENTICOS_MODEL`.

use std::path::PathBuf;
use std::process::ExitCode;

use agenticos_core::eval::{
    EvalRunOptions, diff_reports, load_report, parse_tasks, run_eval, save_report,
};

fn main() -> ExitCode {
    let args: Vec<String> = std::env::args().skip(1).collect();
    if args.iter().any(|a| a == "--help" || a == "-h") {
        println!(
            "agenticos-eval — AgenticOS 本地 Agent 评测\n\
             用法: agenticos-eval --tasks <tasks.json> [--token <JWT>] [--model <name>] [--workspace <dir>]\n\
             选项:\n\
             --tasks <path>            任务集 JSON（数组或 {{\"tasks\":[...]}}）\n\
             --workspace <dir>         报告存放根目录（默认当前目录）\n\
             --control-url <url>       控制面地址（默认 http://127.0.0.1:8001）\n\
             --model-base-url <url>    模型网关地址（默认 <control-url>/api/v1/desktop）\n\
             --model <name>            被测模型（或环境变量 AGENTICOS_MODEL）\n\
             --token <jwt>             登录 JWT，用于在线工具鉴权（或 AGENTICOS_TOKEN）\n\
             --api-key <key>           模型网关凭证（默认同 token）\n\
             --trials <n>              每任务重复次数（默认 1）\n\
             --max-steps <n>           单任务工具步数上限（默认 20）\n\
             --timeout <secs>          单任务超时秒数（默认 120）\n\
             --baseline <path>         基线报告 JSON，用于回归对比\n\
             --fail-on-regression      发现回归时以退出码 2 结束"
        );
        return ExitCode::SUCCESS;
    }

    let opt = |name: &str| -> Option<String> {
        args.iter().position(|a| a == name).and_then(|i| args.get(i + 1).cloned())
    };
    let flag = |name: &str| args.iter().any(|a| a == name);

    let Some(tasks_path) = opt("--tasks") else {
        eprintln!("缺少 --tasks 参数（--help 查看用法）");
        return ExitCode::from(64);
    };
    let raw_tasks = match std::fs::read_to_string(&tasks_path) {
        Ok(v) => v,
        Err(e) => {
            eprintln!("读取任务集失败：{e}");
            return ExitCode::from(66);
        }
    };
    let tasks = match parse_tasks(&raw_tasks) {
        Ok(t) if !t.is_empty() => t,
        Ok(_) => {
            eprintln!("任务集为空");
            return ExitCode::from(65);
        }
        Err(e) => {
            eprintln!("{e}");
            return ExitCode::from(65);
        }
    };

    let root_dir = opt("--workspace").map(PathBuf::from).unwrap_or_else(|| std::env::current_dir().unwrap());
    let control_url = opt("--control-url").unwrap_or_else(|| "http://127.0.0.1:8001".into());
    let model_base_url = opt("--model-base-url").unwrap_or_else(|| format!("{}/api/v1/desktop", control_url.trim_end_matches('/')));
    let token = opt("--token").or_else(|| std::env::var("AGENTICOS_TOKEN").ok()).unwrap_or_default();
    let api_key = opt("--api-key").unwrap_or_else(|| token.clone());
    let model = opt("--model").or_else(|| std::env::var("AGENTICOS_MODEL").ok()).unwrap_or_default();
    if model.is_empty() {
        eprintln!("缺少 --model（或环境变量 AGENTICOS_MODEL）");
        return ExitCode::from(64);
    }
    if token.is_empty() {
        eprintln!("提示：未提供 --token / AGENTICOS_TOKEN，在线工具鉴权将 fail-closed 拒绝所有工具调用。");
    }
    let trials = opt("--trials").and_then(|s| s.parse().ok()).unwrap_or(1);
    let max_steps = opt("--max-steps").and_then(|s| s.parse().ok()).unwrap_or(20);
    let timeout_secs = opt("--timeout").and_then(|s| s.parse().ok()).unwrap_or(120);

    let run = async {
        let options = EvalRunOptions {
            root_dir: root_dir.clone(),
            control_url,
            model_base_url,
            model,
            api_key,
            control_token: token,
            max_steps,
            timeout_secs,
        };
        run_eval(&tasks, trials, &options).await
    };

    let report = tokio::runtime::Builder::new_current_thread()
        .enable_all()
        .build()
        .expect("tokio runtime")
        .block_on(run);

    println!("\n=== AgenticOS Eval 结果（模型 {}）===", report.model);
    for r in &report.results {
        let status = if r.passed { "PASS" } else { "FAIL" };
        println!(
            "[{status}] {} #{} score={:.2} tools={} {}ms",
            r.task_id, r.trial, r.score, r.tool_calls.len(), r.duration_ms
        );
        for reason in &r.reasons {
            println!("    - {reason}");
        }
    }
    println!(
        "汇总：{}/{} trials 通过（pass_rate = {:.1}%）",
        report.passed_trials, report.total_trials, report.pass_rate * 100.0
    );

    match save_report(&root_dir, &report) {
        Ok(path) => println!("报告已保存：{}（latest.json 已同步更新）", path.display()),
        Err(e) => eprintln!("保存报告失败：{e}"),
    }

    if let Some(baseline_path) = opt("--baseline") {
        match load_report(&PathBuf::from(baseline_path)) {
            Ok(base) => {
                let diff = diff_reports(&base, &report);
                println!(
                    "对比基线：pass_rate 变化 {:+.1}%；回归 {} 项，改善 {} 项，仍失败 {} 项",
                    diff.pass_rate_delta * 100.0,
                    diff.regressions.len(),
                    diff.improvements.len(),
                    diff.still_failing.len()
                );
                for id in &diff.regressions {
                    println!("  [回归] {id}");
                }
                if flag("--fail-on-regression") && !diff.regressions.is_empty() {
                    return ExitCode::from(2);
                }
            }
            Err(e) => {
                eprintln!("{e}");
                return ExitCode::from(65);
            }
        }
    }

    if report.passed_trials == report.total_trials {
        ExitCode::SUCCESS
    } else {
        ExitCode::FAILURE
    }
}
