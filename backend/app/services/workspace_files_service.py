"""会话工作区文件注册表服务：上传/工具写盘/产物导出统一登记。

设计：
- 文件实体仍在 data/workspaces/u{uid}/s{sid}/ 下，本表只存索引与来源；
- 写盘点调用 register()（upsert，幂等），前端查询 list() 拿产物清单；
- 登记失败绝不影响主流程（try/except 吞掉），表是体验层不是安全边界；
- 会话删除时随 workspace 目录一起清理（CASCADE 由 FK 或显式删除保证）。
"""

from __future__ import annotations

import logging
import mimetypes
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import WorkspaceFileModel
from app.db.session import create_db_session

logger = logging.getLogger("agent.workspace_files")


def register_file(
    *,
    user_id: int,
    session_id: str,
    rel_path: str,
    name: str | None = None,
    kind: str = "output",
    source: str = "",
    mime: str | None = None,
    size: int | None = None,
    artifact_id: str | None = None,
) -> None:
    """登记（或更新）一个工作区文件。失败静默，不影响主流程。"""
    if not session_id or not rel_path:
        return
    try:
        with create_db_session() as db:
            existing = db.scalar(
                select(WorkspaceFileModel).where(
                    WorkspaceFileModel.session_id == session_id,
                    WorkspaceFileModel.rel_path == rel_path,
                )
            )
            if existing is None:
                existing = WorkspaceFileModel(
                    id=str(uuid4()),
                    user_id=user_id,
                    session_id=session_id,
                    rel_path=rel_path,
                    name=name or Path(rel_path).name,
                )
                db.add(existing)
            existing.name = name or existing.name or Path(rel_path).name
            existing.kind = kind
            existing.source = source or existing.source
            existing.mime = mime or mimetypes.guess_type(rel_path)[0] or "application/octet-stream"
            if size is not None:
                existing.size = size
            if artifact_id:
                existing.artifact_id = artifact_id
            db.commit()
    except Exception:  # noqa: BLE001
        logger.debug("register_file failed: session=%s path=%s", session_id, rel_path, exc_info=True)


def list_files(db: Session, *, user_id: int, session_id: str) -> list[dict[str, Any]]:
    """按会话查注册表（供前端产物库）。"""
    rows = db.scalars(
        select(WorkspaceFileModel)
        .where(
            WorkspaceFileModel.user_id == user_id,
            WorkspaceFileModel.session_id == session_id,
        )
        .order_by(WorkspaceFileModel.created_at.desc())
    ).all()
    return [
        {
            "id": row.id,
            "name": row.name,
            "path": row.rel_path,
            "kind": row.kind,
            "mime": row.mime,
            "size": row.size,
            "source": row.source,
            "artifact_id": row.artifact_id,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        }
        for row in rows
    ]
