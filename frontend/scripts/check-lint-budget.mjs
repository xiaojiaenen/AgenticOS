#!/usr/bin/env node
/**
 * Lint 债务闸门（方案 §6.6 的务实版）。
 *
 * 为什么不直接用 `eslint --max-warnings 0`：
 * 当前有 56 个 warning（29 exhaustive-deps + 27 no-explicit-any），其中多数
 * 是**刻意省略依赖**（避免无限重渲染）或第三方数据边界的 `any`。一次性清零
 * 需要逐个评估运行时行为，风险远大于收益。
 *
 * 做法：记录基线数，只允许**下降**。新增代码引入 warning 会让 CI 红，
 * 债务不再恶化；有人顺手清理时可以下调基线（--update）。
 *
 * 用法：
 *   node scripts/check-lint-budget.mjs           # 校验（CI）
 *   node scripts/check-lint-budget.mjs --update  # 下调基线（清理后）
 */
import { execFileSync } from 'node:child_process';
import { existsSync, readFileSync, writeFileSync } from 'node:fs';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';

const __dirname = dirname(fileURLToPath(import.meta.url));
const root = resolve(__dirname, '..');
const budgetFile = resolve(root, 'lint-budget.json');
const update = process.argv.includes('--update');

let report;
try {
  report = JSON.parse(
    execFileSync(
      process.execPath,
      [resolve(root, 'node_modules', 'eslint', 'bin', 'eslint.js'), 'src', '--format', 'json'],
      { cwd: root, encoding: 'utf8', maxBuffer: 64 * 1024 * 1024 },
    ),
  );
} catch (err) {
  // eslint 自身以非零码退出时仍会输出 JSON 到 stdout
  if (err.stdout) report = JSON.parse(err.stdout);
  else {
    console.error('[lint-budget] eslint 执行失败:', err.message);
    process.exit(1);
  }
}

const byRule = {};
let errors = 0;
let warnings = 0;
for (const file of report) {
  for (const msg of file.messages) {
    if (msg.severity === 2) {
      errors++;
      continue;
    }
    warnings++;
    const key = msg.ruleId || '(none)';
    byRule[key] = (byRule[key] || 0) + 1;
  }
}

if (errors > 0) {
  console.error(`[lint-budget] FAIL: ${errors} 个 eslint error（必须为 0）`);
  process.exit(1);
}

const baseline = existsSync(budgetFile)
  ? JSON.parse(readFileSync(budgetFile, 'utf8'))
  : { total: warnings, byRule };

if (update) {
  writeFileSync(
    budgetFile,
    JSON.stringify({ total: warnings, byRule }, null, 2) + '\n',
    'utf8',
  );
  console.log(`[lint-budget] 基线已更新：total=${warnings}`);
  process.exit(0);
}

const overBudget = warnings > baseline.total;
const regressions = Object.entries(byRule)
  .filter(([rule, count]) => count > (baseline.byRule[rule] ?? 0))
  .map(([rule, count]) => `${rule}: ${count} > ${baseline.byRule[rule] ?? 0}`);

if (overBudget || regressions.length > 0) {
  console.error(
    `[lint-budget] FAIL: warning 数 ${warnings} 超过基线 ${baseline.total}` +
      (regressions.length ? `\n  新增: ${regressions.join('; ')}` : ''),
  );
  console.error('  修掉新增的 warning，或在确认无风险后 `node scripts/check-lint-budget.mjs --update`');
  process.exit(1);
}

if (warnings < baseline.total) {
  console.log(
    `[lint-budget] OK（${warnings} < 基线 ${baseline.total}，可执行 --update 收紧基线）`,
  );
} else {
  console.log(`[lint-budget] OK — ${warnings} 个 warning，未超基线`);
}
