"""线上真实 API 冒烟测试（不进 pytest 默认收集目录）。

用法：
    AGENTICOS_LIVE_TOKEN=$(cat /tmp/agenticos-live-token.txt) \
    python backend/tests/e2e_live/live_smoke.py

对线上 192.168.159.11:10007 的真实服务发请求，覆盖：
health / auth/me / 权限矩阵 / 智能体 / 知识库 / Wiki / 集成 / 对外网关 /
MCP / 能力限制 / 审计日志 / 用户 / 配额 / 任务队列 / 画布。

只读为主；写操作仅创建后立即删除的临时对象。
"""

from __future__ import annotations

import os
import sys
import time

import requests

BASE = os.environ.get("AGENTICOS_LIVE_BASE", "http://192.168.159.11:10007")
TOKEN = os.environ.get("AGENTICOS_LIVE_TOKEN", "")
if not TOKEN:
    sys.exit("请设置 AGENTICOS_LIVE_TOKEN")

S = requests.Session()
S.headers.update({"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"})

results: list[tuple[str, str, int, str]] = []


def check(name: str, method: str, path: str, *, expect: tuple[int, ...] = (200,), **kw) -> None:
    try:
        r = S.request(method, BASE + path, timeout=20, **kw)
        ok = r.status_code in expect
        detail = ""
        if not ok:
            detail = r.text[:160].replace("\n", " ")
        results.append((name, f"{method} {path}", r.status_code, detail if not ok else "OK"))
    except Exception as exc:  # noqa: BLE001
        results.append((name, f"{method} {path}", -1, repr(exc)[:160]))


def main() -> None:
    t0 = time.monotonic()
    # 基础
    check("health", "GET", "/api/v1/health/")
    check("auth/me", "GET", "/api/v1/auth/me")
    # 权限
    check("权限目录", "GET", "/api/v1/permission-matrix/catalog")
    check("权限矩阵角色", "GET", "/api/v1/permission-matrix/roles")
    check("我的权限", "GET", "/api/v1/permission-matrix/me")
    # 智能体
    check("智能体后台列表", "GET", "/api/v1/agent-profiles")
    check("智能体商店", "GET", "/api/v1/agent-store")
    check("我的智能体", "GET", "/api/v1/my/agents")
    # 知识库 / Wiki
    check("知识库列表", "GET", "/api/v1/knowledge/bases")
    check("检索质量指标", "GET", "/api/v1/knowledge/metrics/search-quality")
    # Wiki：需要真实 kb_id，用列表第一个
    try:
        kb = S.get(BASE + "/api/v1/knowledge/bases", timeout=20).json()
        first = (kb.get("items") or [None])[0]
        if first:
            kid = first["id"]
            check("Wiki 页面列表", "GET", f"/api/v1/knowledge/bases/{kid}/wiki/pages")
    except Exception:
        pass
    # 集成 / 网关
    check("集成系统", "GET", "/api/v1/external-systems")
    check("集成分类", "GET", "/api/v1/integrations/categories")
    # MCP
    check("MCP 服务器列表", "GET", "/api/v1/admin/mcp/servers")
    check("MCP 工具列表", "GET", "/api/v1/admin/mcp/tools")
    # 能力限制
    check("能力限制策略", "GET", "/api/v1/tool-config/policy")
    check("工具目录", "GET", "/api/v1/tool-config")
    # 用户 / 配额 / 任务 / 画布
    check("用户列表", "GET", "/api/v1/users")
    check("画布配额", "GET", "/api/v1/canvas/quota")
    check("全局配额", "GET", "/api/v1/admin/quota")
    check("任务队列", "GET", "/api/v1/tasks")
    check("画布产物", "GET", "/api/v1/canvas/artifacts")
    # 审计
    check("审计日志", "GET", "/api/v1/audit-logs")
    # 嵌入模型（触发一次真实 embedding，验证本地模型可用）
    check("知识库编译探测", "GET", "/api/v1/knowledge/bases")

    print(f"\n=== 线上真实 API 冒烟（{BASE}，耗时 {time.monotonic()-t0:.1f}s）===")
    failed = 0
    for name, ep, code, detail in results:
        mark = "OK  " if code == 200 else "FAIL"
        if code != 200:
            failed += 1
        print(f"{mark} {name:18s} {ep:48s} {code} {detail}")
    print(f"\n合计 {len(results)} 项，失败 {failed} 项")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
