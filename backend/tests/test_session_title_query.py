"""回归：会话列表标题兜底必须按会话取首条 user 消息（§5.2）。

背景：旧实现
    select(session_id, message_json)
    .where(session_id.in_(pending))
    .order_by(created_at.asc(), id.asc())
    .limit(2000)

无 role 过滤、无会话分组。50 会话 × 100 条消息就超过 2000 行 →
排在后面的会话**永远拿不到标题**（回退成智能体名）。
且每行都把完整 message_json blob 搬进 Python 再 json.loads，
只为读第一句用户输入。

修法：`row_number() over (partition by session_id order by ...)` 取 rn==1，
只返回每会话一行；优先读结构化列 `content_text`。
"""
from __future__ import annotations

from pathlib import Path

SOURCE = (
    Path(__file__).resolve().parents[1] / "app" / "services" / "session_storage.py"
)


def _code_only() -> str:
    lines = [
        line
        for line in SOURCE.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    ]
    return "\n".join(lines)


def test_uses_row_number_partition():
    """必须用窗口函数按会话分区取首条。"""
    code = _code_only()
    assert "row_number()" in code, "缺少 row_number 窗口函数"
    assert "partition_by=AgentMessageModel.session_id" in code
    assert "rn == 1" in code or ".c.rn == 1" in code


def test_filters_role_user():
    """必须过滤 role == 'user'（否则首条可能是 system/assistant）。"""
    code = _code_only()
    idx = code.find("row_number()")
    assert idx != -1
    block = code[max(0, idx - 1500) : idx + 2000]
    assert 'AgentMessageModel.role == "user"' in block


def test_no_global_limit_2000():
    """不许再出现「全局排序 + limit(2000)」的写法。"""
    code = _code_only()
    # 允许其他位置有 limit(2000)，但标题兜底那段不能
    idx = code.find("first_messages = db.execute")
    assert idx != -1
    block = code[max(0, idx - 3000) : idx + 500]
    assert "limit(2000)" not in block, "标题兜底仍在用全局 limit(2000)"


def test_prefers_structured_column():
    """优先读结构化列 content_text，旧行才回退 blob。"""
    code = _code_only()
    assert "content_text or" in code or "(content_text or" in code
    assert "_first_user_text(payload)" in code
