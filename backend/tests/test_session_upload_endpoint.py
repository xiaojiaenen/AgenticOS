"""回归：会话附件读取端点（`/sessions/{sid}/uploads/{filename}`）。

背景（2026-12-04）：前端附件预览此前用 `blob:` URL，刷新/重挂载后失效
→ 图片裂开。改为服务端 URL 后，必须有一个**按会话归属鉴权**的读盘端点。

安全边界（与产物端点同口径）：
- 别人的会话读不到（403）
- 文件名白名单（无路径分隔符 / 无 ..）
- resolve + relative_to 双重确认没逃出 uploads/
"""
from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException


def _make_upload(workspace_root: Path, filename: str, data: bytes = b"\x89PNG\r\n\x1a\n") -> Path:
    upload_dir = workspace_root / "uploads"
    upload_dir.mkdir(parents=True, exist_ok=True)
    target = upload_dir / filename
    target.write_bytes(data)
    return target


def test_filename_whitelist_rejects_traversal():
    """文件名白名单必须挡住路径分隔符与 ..（不能靠 URL 编码绕过）。"""
    from app.api.v1.endpoints.agent import _IMAGE_OUTPUT_RE

    for bad in (
        "../secret.png",
        "..%2Fsecret.png",
        "sub/dir.png",
        "sub\\dir.png",
        "",
        "no-extension",
        "evil.exe",
    ):
        assert not _IMAGE_OUTPUT_RE.match(bad), f"不该放行: {bad!r}"

    for good in ("abc123_photo.png", "report.csv", "page.html", "style.css"):
        assert _IMAGE_OUTPUT_RE.match(good), f"应当放行: {good!r}"


def test_upload_endpoint_registered_before_session_list():
    """路由顺序：/sessions/{sid}/uploads/{filename} 必须在 /sessions 之前，
    否则 `uploads` 会被当成 `{session_id}` 的兄弟路径吞掉。"""
    from app.main import app

    spec = app.openapi()
    upload_path = "/api/v1/agent/sessions/{session_id}/uploads/{filename}"
    assert upload_path in spec["paths"]
    params = spec["paths"][upload_path]["get"]["parameters"]
    names = {p["name"] for p in params}
    assert {"session_id", "filename"} <= names


@pytest.mark.asyncio
async def test_upload_endpoint_denies_foreign_session():
    """别人的会话必须 403（不能只靠前端隐藏）。"""
    from app.api.v1.endpoints.agent import get_session_upload
    from app.schemas.agent import AgentStreamRequest

    class _DenyingService:
        async def ensure_session_access(self, request: AgentStreamRequest, user):
            raise PermissionError("当前用户无权访问该会话。")

    class _User:
        id = 1

    with pytest.raises(HTTPException) as exc:
        await get_session_upload(
            session_id="someone-elses",
            filename="photo.png",
            current_user=_User(),
            agent_service=_DenyingService(),
        )
    assert exc.value.status_code == 403


@pytest.mark.asyncio
async def test_upload_endpoint_returns_file_for_owner(tmp_path, monkeypatch):
    """归属校验通过后按 uploads/ 读盘，图片内联返回。"""
    import app.core.data_path as data_path

    session_id = "s-owner"
    ws = tmp_path / "ws"
    _make_upload(ws, "abc_photo.png", b"\x89PNG-fake")

    monkeypatch.setattr(data_path, "workspace_dir", lambda uid, sid: ws)

    from app.api.v1.endpoints import agent as agent_mod

    monkeypatch.setattr(agent_mod, "workspace_dir", lambda uid, sid: ws, raising=False)

    class _AllowService:
        async def ensure_session_access(self, request, user):
            return None

    class _User:
        id = 1

    response = await agent_mod.get_session_upload(
        session_id=session_id,
        filename="abc_photo.png",
        current_user=_User(),
        agent_service=_AllowService(),
    )
    assert Path(response.path) == (ws / "uploads" / "abc_photo.png")
    assert response.headers["content-disposition"] == "inline"
    assert response.headers["x-content-type-options"] == "nosniff"


@pytest.mark.asyncio
async def test_upload_endpoint_404_for_missing_file(tmp_path, monkeypatch):
    import app.core.data_path as data_path

    ws = tmp_path / "ws"
    (ws / "uploads").mkdir(parents=True)
    monkeypatch.setattr(data_path, "workspace_dir", lambda uid, sid: ws)

    from app.api.v1.endpoints import agent as agent_mod

    monkeypatch.setattr(agent_mod, "workspace_dir", lambda uid, sid: ws, raising=False)

    class _AllowService:
        async def ensure_session_access(self, request, user):
            return None

    class _User:
        id = 1

    with pytest.raises(HTTPException) as exc:
        await agent_mod.get_session_upload(
            session_id="s",
            filename="nope.png",
            current_user=_User(),
            agent_service=_AllowService(),
        )
    assert exc.value.status_code == 404
