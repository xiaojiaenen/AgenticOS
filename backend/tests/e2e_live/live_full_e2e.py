"""线上真实端到端：网关（models/chat/embeddings）+ 知识库 + 权限。

用法（token 从登录态取，不入库）：
    AGENTICOS_LIVE_TOKEN=<jwt> python backend/tests/e2e_live/live_full_e2e.py

临时 API Key 用完即删；不写入任何持久业务数据。
"""

from __future__ import annotations

import os
import sys

import requests

BASE = os.environ.get("AGENTICOS_LIVE_BASE", "http://192.168.159.11:10007")
JWT = os.environ.get("AGENTICOS_LIVE_TOKEN", "")
if not JWT:
    sys.exit("请设置 AGENTICOS_LIVE_TOKEN")

H = {"Authorization": f"Bearer {JWT}", "Content-Type": "application/json"}
results = []


def record(name, ok, detail=""):
    results.append((name, ok, detail))
    print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))


def main():
    # 1. 创建临时 API Key
    r = requests.post(BASE + "/api/v1/api-keys", headers=H,
                      json={"name": "live-e2e-temp"}, timeout=30)
    if r.status_code != 200:
        sys.exit(f"创建 API Key 失败: {r.text[:200]}")
    key, kid = r.json()["key"], r.json()["id"]
    KH = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    try:
        # 2. /v1/models
        r = requests.get(BASE + "/v1/models", headers=KH, timeout=30)
        ids = [m["id"] for m in r.json().get("data", [])]
        record("网关 /v1/models", r.status_code == 200 and bool(ids), str(ids[:8]))

        # 3. 真实 LLM 对话
        r = requests.post(BASE + "/v1/chat/completions", headers=KH,
                          json={"model": "llm:workbuddy/hy4flash",
                                "messages": [{"role": "user", "content": "只回复 OK"}],
                                "max_tokens": 200, "stream": False}, timeout=180)
        content = r.json()["choices"][0]["message"].get("content") if r.status_code == 200 else ""
        usage = r.json().get("usage") if r.status_code == 200 else None
        record("网关真实对话", r.status_code == 200 and bool(content),
               f"content={content!r} usage={usage}")

        # 4. 真实嵌入模型
        emb_model = next((m for m in ids if "bge" in m.lower()), None)
        if emb_model:
            r = requests.post(BASE + "/v1/embeddings", headers=KH,
                              json={"model": emb_model, "input": ["你好", "hello"]}, timeout=180)
            dims = [len(x["embedding"]) for x in r.json().get("data", [])] if r.status_code == 200 else []
            record("真实嵌入模型", r.status_code == 200 and len(dims) == 2 and dims[0] > 0,
                   f"model={emb_model} dims={dims}")
        else:
            record("真实嵌入模型", False, "模型中未发现 bge embedding")

        # 5. 知识库/Wiki/检索指标（JWT 权限路径）
        for name, path in [
            ("知识库列表", "/api/v1/knowledge/bases"),
            ("检索指标", "/api/v1/knowledge/metrics/search-quality"),
            ("权限目录", "/api/v1/permission-matrix/catalog"),
        ]:
            rr = requests.get(BASE + path, headers=H, timeout=30)
            record(name, rr.status_code == 200, str(rr.status_code))
    finally:
        d = requests.delete(BASE + f"/api/v1/api-keys/{kid}", headers=H, timeout=30)
        record("清理临时 Key", d.status_code == 200, str(d.status_code))

    failed = [n for n, ok, _ in results if not ok]
    print(f"\n合计 {len(results)} 项，失败 {len(failed)} 项")
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
