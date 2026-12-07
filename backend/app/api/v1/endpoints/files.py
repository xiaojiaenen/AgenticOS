import asyncio
import mimetypes
import uuid
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile

from app.api.deps import get_current_user, get_db
from app.core.data_path import uploads_dir
from app.db.models import UserModel

router = APIRouter(prefix="/files", tags=["文件"])

MAX_FILE_SIZE = 10 * 1024 * 1024  # 10MB

# 明文魔数 → 类型说明。用于判定客户端上传的内容是否被透明加密驱动替换成密文。
_PLAIN_MAGIC: dict[bytes, str] = {
    b"PK\x03\x04": "OOXML/zip 明文（xlsx/docx/pptx）",
    b"\xd0\xcf\x11\xe0": "OLE2 明文（xls/doc/ppt）",
    b"%PDF": "PDF 明文",
    b"PK\x05\x06": "zip 空归档",
}


def _classify_bytes(content: bytes) -> tuple[str, str]:
    """判定上传内容是否为明文。返回 (kind, detail)，kind ∈ {plain, cipher, empty}。

    透明加密环境下，若上传链路正常，浏览器读到的是明文，服务端收到的也应是明文；
    若收到未知魔数，说明客户端读到的是密文（浏览器不在白名单），或链路被二次加密。
    """
    if not content:
        return "empty", "空文件"
    head = content[:16]
    for magic, desc in _PLAIN_MAGIC.items():
        if head.startswith(magic):
            return "plain", desc
    return "cipher", "未知魔数：" + " ".join(f"{b:02X}" for b in head[:8])



def _get_upload_dir(user_id: int, session_id: str | None) -> Path:
    """上传落点：会话工作区的 uploads/。

    为什么不放全局 ``data/uploads/<uid>/``：那样同一用户的**所有会话**共享
    一个目录，A 会话能看到 B 会话上传的文件，而且路径是
    ``/app/data/uploads/1/abc123_报告.docx`` —— 把容器内的绝对路径暴露给
    AI 和前端。

    现在落在 ``data/workspaces/u<uid>/s<sid>/uploads/``，AI 看到的是相对路径
    ``uploads/报告.docx``，与「只提供相对路径」的提示词一致。

    没带 session_id 时退回 ``data/uploads/<uid>/``（兼容旧前端调用）。
    """
    if session_id:
        return uploads_dir(user_id, session_id, create=True)
    from app.core.data_path import DATA_DIR

    legacy = DATA_DIR / "uploads" / str(user_id)
    legacy.mkdir(parents=True, exist_ok=True)
    return legacy


@router.post("/upload", summary="上传文件，保存到会话工作区并返回相对路径")
async def upload_file(
    file: UploadFile = File(...),
    session_id: str | None = Form(default=None),
    current_user: UserModel = Depends(get_current_user),
) -> dict[str, Any]:
    if not file.filename:
        raise HTTPException(status_code=400, detail="文件名不能为空。")

    content = await file.read()
    if len(content) > MAX_FILE_SIZE:
        raise HTTPException(status_code=413, detail="文件大小不能超过 10MB。")

    upload_dir = _get_upload_dir(current_user.id, session_id)
    file_id = uuid.uuid4().hex[:12]
    safe_name = file.filename.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
    stored_name = f"{file_id}_{safe_name}"
    stored_path = upload_dir / stored_name
    await asyncio.to_thread(stored_path.write_bytes, content)

    # 同时给两种路径：
    #   file_path  —— 服务端绝对路径（兼容旧前端 / 旧提示词）
    #   rel_path   —— 相对工作区的路径，AI 直接可用
    rel_path = None
    if session_id:
        try:
            rel_path = str(stored_path.relative_to(upload_dir.parent))
        except ValueError:
            rel_path = None

    # 登记到文件注册表（产物库据此展示上传附件）
    if rel_path:
        from app.services.workspace_files_service import register_file

        register_file(
            user_id=current_user.id,
            session_id=session_id or "",
            rel_path=rel_path,
            name=file.filename,
            kind="upload",
            source="upload",
            mime=file.content_type or mimetypes.guess_type(file.filename)[0],
            size=len(content),
        )

    return {
        "filename": file.filename,
        "size": len(content),
        "mime_type": file.content_type or mimetypes.guess_type(file.filename)[0] or "application/octet-stream",
        "file_path": str(stored_path),
        "rel_path": rel_path,
    }


@router.post("/probe", summary="诊断：判定上传内容是否已被客户端透明加密")
async def probe_upload(
    file: UploadFile = File(...),
    current_user: UserModel = Depends(get_current_user),
) -> dict[str, Any]:
    """不落盘，只回显文件头判定结果。

    用途：确认「浏览器读明文 → HTTP 传明文 → Linux 服务端收明文」这条链路是否成立。
    在前端上传前调用一次即可，不需要每个文件都调。

    返回：
      kind   —— plain / cipher / empty
      detail —— 类型说明或未知魔数
      head   —— 前 16 字节的 hex，便于人工核对
    """
    content = await file.read()
    kind, detail = _classify_bytes(content)
    return {
        "filename": file.filename,
        "size": len(content),
        "kind": kind,
        "detail": detail,
        "head": " ".join(f"{b:02X}" for b in content[:16]),
        "advice": (
            "链路正常，服务端已拿到明文原始字节，可直接用 openpyxl/python-docx 等处理。"
            if kind == "plain"
            else "收到密文：浏览器不在白名单，或上传链路被 DLP 二次加密。"
            if kind == "cipher"
            else "文件为空。"
        ),
    }


@router.get("/workspace/files", summary="会话文件清单（注册表优先 + 目录扫描兜底）")
async def list_workspace_files(
    session_id: str,
    current_user: UserModel = Depends(get_current_user),
    db: Session = Depends(get_db),
) -> dict[str, Any]:
    """产物库/侧栏文件统一数据源。

    优先读 workspace_files 注册表（上传/工具写盘/产物导出都登记了来源）；
    存量文件（迁移前写入的）用目录扫描兜底，保证升级后老会话的文件仍可见。
    """
    from app.core.data_path import workspace_dir
    from app.services.workspace_files_service import list_files

    registered = list_files(db, user_id=current_user.id, session_id=session_id)
    seen = {item["path"] for item in registered}

    # 目录扫描兜底：outputs/ 与 uploads/ 两层的可展示文件
    root = workspace_dir(current_user.id, session_id, create=False).resolve()
    if root.is_dir():
        for sub in ("outputs", "uploads"):
            folder = root / sub
            if not folder.is_dir():
                continue
            try:
                candidates = [p for p in folder.iterdir() if p.is_file() and not p.name.startswith(".")]
            except OSError:
                continue
            for p in candidates:
                rel = f"{sub}/{p.name}"
                if rel in seen:
                    continue
                seen.add(rel)
                registered.append({
                    "id": "", "name": p.name, "path": rel,
                    "kind": "upload" if sub == "uploads" else "output",
                    "mime": mimetypes.guess_type(p.name)[0],
                    "size": p.stat().st_size,
                    "source": "legacy-scan", "artifact_id": None,
                    "created_at": None,
                })
    return {"files": registered, "total": len(registered)}


@router.get("/workspace/read", summary="读取会话工作区内的文件（带鉴权，支持 outputs/uploads）")
async def read_workspace_file(
    session_id: str,
    path: str,
    current_user: UserModel = Depends(get_current_user),
    preview: bool = False,
):
    """读工作区内任意文件，供侧栏文件预览/下载统一使用。

    此前前端把 uploads/ 下的上传附件当 outputs/ 去读 → 「文件不存在」；
    xlsx 预览用 iframe src 直连端点 → 不带鉴权头 → 「缺少登录凭证」。
    这里提供**单一入口**：按会话归属鉴权 + 路径穿越校验，返回文件内容；
    preview=true 时对受支持格式返回服务端渲染的 HTML（srcDoc 内联，带鉴权）。

    ``path`` 是相对会话工作区的路径（如 ``uploads/foo.xlsx`` / ``outputs/a.csv``）。
    """
    from fastapi.responses import HTMLResponse, Response

    from app.core.data_path import workspace_dir
    from app.services.preview_render import PREVIEW_CSS, render_file_preview_html

    root = workspace_dir(current_user.id, session_id, create=False).resolve()
    if not root.is_dir():
        raise HTTPException(status_code=404, detail="文件不存在")

    normalized = path.replace("\\", "/") if path else path
    target = (root / normalized).resolve()
    if target != root and root not in target.parents:
        raise HTTPException(status_code=400, detail="非法的路径")
    if not target.is_file():
        raise HTTPException(status_code=404, detail="文件不存在")

    ext = target.suffix.lower()
    if preview and ext in (".xlsx", ".xls", ".docx", ".csv", ".md", ".txt", ".json", ".log", ".py", ".js", ".css", ".xml", ".yaml", ".yml"):
        body = render_file_preview_html(target, title=target.name)
        if body:
            page = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{target.name}</title>
<style>body{{margin:0;background:#fafafa;padding:24px;font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",sans-serif;}}
.wrap{{max-width:1200px;margin:0 auto;}}{PREVIEW_CSS}</style></head>
<body><main class="wrap">{body}</main></body></html>"""
            return HTMLResponse(page, headers={"Cache-Control": "private, max-age=300"})

    import mimetypes

    media, _ = mimetypes.guess_type(str(target))
    media = media or "application/octet-stream"
    raw = target.read_bytes()
    return Response(
        content=raw,
        media_type=media,
        headers={
            "Cache-Control": "private, max-age=300",
            "X-Content-Type-Options": "nosniff",
        },
    )


@router.get("/workspace", summary="列出会话工作区的文件树")
async def list_workspace(
    session_id: str,
    current_user: UserModel = Depends(get_current_user),
    path: str = "",
) -> dict[str, Any]:
    """列出会话工作区的目录树（供右侧「文件」面板浏览）。

    **安全边界**：只允许在 ``data/workspaces/u<uid>/s<sid>/`` 之内浏览 ——
    ``path`` 经过 resolve 后必须仍在该根目录下，任何 ``..`` 逃逸直接拒绝。
    这也保证了 A 用户看不到 B 用户的会话文件。
    """
    from app.core.data_path import workspace_dir

    root = workspace_dir(current_user.id, session_id, create=False).resolve()
    if not root.is_dir():
        return {"path": "", "entries": [], "root_exists": False}

    # 反斜杠在 POSIX 上是合法文件名字符，但部署到 Windows（或经 SMB 挂载）
    # 时就是分隔符 —— 统一按分隔符归一后再做穿越校验（纵深防御）。
    normalized = path.replace("\\", "/") if path else path
    target = (root / normalized).resolve() if normalized else root
    # 防目录穿越：target 必须是 root 本身或它的子孙
    if target != root and root not in target.parents:
        raise HTTPException(status_code=400, detail="非法的路径")

    if not target.is_dir():
        raise HTTPException(status_code=404, detail="目录不存在")

    entries: list[dict[str, Any]] = []
    try:
        children = sorted(
            target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())
        )
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"读取目录失败：{exc}") from exc

    for child in children:
        if child.name.startswith("."):
            continue
        try:
            is_dir = child.is_dir()
            stat = child.stat()
        except OSError:
            continue
        entries.append(
            {
                "name": child.name,
                "path": str(child.relative_to(root)).replace("\\", "/"),
                "type": "dir" if is_dir else "file",
                "size": None if is_dir else stat.st_size,
            }
        )

    return {
        "path": str(target.relative_to(root)).replace("\\", "/") if target != root else "",
        "entries": entries,
        "root_exists": True,
    }
