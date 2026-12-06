#!/usr/bin/env node
/**
 * OpenAPI → TypeScript 类型生成（docs/design/项目逐功能优化方案.md 2.2 / 战线 D）。
 *
 * 后端 FastAPI 原生导出 openapi.json；本脚本把它生成为
 * `src/types/api-schema.ts`（openapi-typescript 纯类型，无运行时依赖）。
 * 手写的 27 个 service 逐步迁移：新模块直接用本文件里的 path 类型
 * （配合 `openapi-fetch`），旧模块保持不动，接口变更会在 tsc 阶段暴露。
 *
 * 数据源优先级：
 * 1. `--url <openapi-url>` —— 从运行中的后端拉取（CI / 本地 dev server）
 * 2. `../backend/openapi.json` —— `python -c "from app.main import app; ..."`
 *    预先导出的快照（无后端运行时）
 */
import { execFileSync } from "node:child_process";
import { existsSync, mkdirSync, readFileSync, unlinkSync } from "node:fs";
import { dirname, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = dirname(fileURLToPath(import.meta.url));
const frontendRoot = resolve(__dirname, "..");
const outFile = resolve(frontendRoot, "src/types/api-schema.ts");
const snapshot = resolve(frontendRoot, "../backend/openapi.json");

const args = process.argv.slice(2);
const urlIndex = args.indexOf("--url");
const source = urlIndex >= 0 ? args[urlIndex + 1] : snapshot;
const checkMode = args.includes("--check");

if (!source || !existsSync(source)) {
  if (urlIndex < 0) {
    console.error(
      "[gen-api-types] 未找到 backend/openapi.json 快照，也没有 --url 参数。\n" +
        "先导出快照：cd backend && uv run python -c \"import json; from app.main import app; json.dump(app.openapi(), open('../backend/openapi.json','w'), ensure_ascii=False)\"\n" +
        "或从运行中的后端生成：npm run gen:api -- --url http://127.0.0.1:8001/openapi.json",
    );
    process.exit(1);
  }
}

mkdirSync(dirname(outFile), { recursive: true });
// --check：生成到临时文件，与现有文件比对；漂移则退出 1（CI 门禁）。
// 不 --check：正常写出到 outFile。
const target = checkMode ? `${outFile}.check.tmp` : outFile;
// 跨平台：Windows 上 npx/.cmd 需要 shell，而 execFileSync + shell 在 Windows
// 又有引号坑。最稳的是直接用当前 node 进程跑 openapi-typescript 的 cli.js
// （按包实际路径拼，不走 exports 解析）。
const otsBin = resolve(frontendRoot, "node_modules", "openapi-typescript", "bin", "cli.js");
if (!existsSync(otsBin)) {
  console.error("[gen-api-types] openapi-typescript 未安装，请先 npm install");
  process.exit(1);
}
execFileSync(process.execPath, [otsBin, source, "-o", target], {
  stdio: "inherit",
  cwd: frontendRoot,
});
if (checkMode) {
  const existing = existsSync(outFile) ? readFileSync(outFile, "utf8") : "";
  const generated = readFileSync(target, "utf8");
  unlinkSync(target);
  // 只比内容、不比行尾。Windows 的 `core.autocrlf=true` 会把工作区的
  // api-schema.ts 检出成 CRLF，而 openapi-typescript 永远输出 LF ——
  // 逐字符比在 Windows 上恒 FAIL，且 diff 长达整个文件（19083 行），
  // 日志上完全分不清是真漂移还是行尾噪音。CI 跑 Linux（LF）不触发，
  // 所以这个假阳性只坑本地开发者。
  const normalize = (text) => text.replace(/\r\n/g, "\n");
  if (normalize(existing) !== normalize(generated)) {
    console.error(
      "[gen-api-types] FAIL: src/types/api-schema.ts 与 OpenAPI 源不一致。\n" +
        `  数据源: ${source}\n` +
        "  请运行 `npm run gen:api` 并提交更新后的类型文件。",
    );
    process.exit(1);
  }
  console.log("[gen-api-types] OK — api-schema.ts 与 OpenAPI 源一致");
} else {
  console.log(`[gen-api-types] generated ${outFile}`);
}
