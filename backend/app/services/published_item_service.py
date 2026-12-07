"""文件型作品发布服务（PPT / 文档 / 表格）。

与网站发布（``website_deploy_service``）分开：

- 网站是**静态站点**：源码 → build → dist/ → nginx alias，访问地址是目录。
- 文件型作品是**单个二进制文件**：预览用类型化渲染，访问地址是下载端点。

两者共享"作品库条目"的语义（公开/私密、审批、访问统计、短链），
但底层的存储与访问方式不同，硬塞进一张表会让两套都别扭。

导出策略：

- PPT   —— 复用既有 SVG→PPTX 管线（``AgentService.export_pptx``），产出原生 .pptx；
- 表格 —— Univer 快照 → openpyxl 写 .xlsx（公式与多工作表保留）；
- 文档 —— Univer 快照 → 结构化 HTML（.docx 需要额外依赖，先不做二进制）。
"""

from __future__ import annotations

import logging
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.db.models import PublishedItemModel
from app.db.session import create_db_session

_logger = logging.getLogger("published_items")

from app.core.data_path import DATA_DIR
from app.services.ownership import can_access_resource

# 发布的文件落在这里：data/published/<short_code>/
PUBLISHED_ITEMS_DIR: Path = DATA_DIR / "published"

_ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"

KIND_PPT = "ppt"
KIND_DOCUMENT = "document"
KIND_SHEET = "sheet"

KIND_LABELS = {
    KIND_PPT: "演示文稿",
    KIND_DOCUMENT: "文档",
    KIND_SHEET: "表格",
}

# 文件扩展名（下载端点据此给 Content-Type）
KIND_EXTENSIONS = {
    KIND_PPT: ".pptx",
    KIND_DOCUMENT: ".html",
    KIND_SHEET: ".xlsx",
}

# 预览 MIME
KIND_MIME = {
    KIND_PPT: "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    KIND_DOCUMENT: "text/html; charset=utf-8",
    KIND_SHEET: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
}


def _new_short_code() -> str:
    import secrets

    return "".join(secrets.choice(_ALPHABET) for _ in range(10))


def _safe_filename(title: str, fallback: str) -> str:
    """把标题变成安全文件名（保留中文，去掉路径分隔符与控制字符）。"""
    cleaned = re.sub(r'[\\/:*?"<>|\r\n\t]+', "", (title or "").strip())
    cleaned = cleaned.strip(". ")
    return (cleaned or fallback)[:80]


class PublishedItemService:
    """文件型作品的发布（申请 → 审批 → 上架 / 下架）。"""

    def __init__(self, session_factory=create_db_session) -> None:
        self.session_factory = session_factory

    # ── 申请 ────────────────────────────────────────────────────────────

    def request_publish(
        self,
        *,
        kind: str,
        session_id: str,
        source_ref: str,
        user_id: int,
        title: str,
        description: str = "",
        is_admin: bool = False,
    ) -> dict[str, Any]:
        """提交发布申请。

        文件型作品**只能公开**（用户明确要求）：PPT/文档/表格没有服务端
        运行时，泄露即等于公开，所以不存在"私密发布"这种选项。

        同一份产物重复申请时复用已有的 pending 记录（幂等）。幂等键包含
        ``user_id``，避免攻击者复用他人的 pending 记录或篡改其标题/说明。

        归属校验：``session_id`` / ``source_ref`` 必须属于当前用户（管理员
        除外）—— 否则可以用他人 artifact_id 申请发布，审批通过后即拿到
        他人产物的公开文件（IDOR）。
        """
        if kind not in KIND_LABELS:
            raise ValueError(f"不支持的产物类型: {kind}")
        if not source_ref:
            raise ValueError("缺少产物标识")
        if not session_id:
            raise ValueError("缺少会话标识")

        with self.session_factory() as db:
            owner_id = self._resolve_source_owner(
                db, kind=kind, session_id=session_id, source_ref=source_ref,
            )
            # 统一归属判定（§8.7）：管理员可越过；归属解析失败（None）
            # 视为拒绝（allow_unowned=False）—— 无法确认归属就不该放行。
            if not can_access_resource(
                owner_id=owner_id,
                user_id=user_id,
                is_admin=is_admin,
                allow_unowned=False,
            ):
                raise ValueError("无权发布该会话/产物")
            # 记录归属写**实际产物所有者**，管理员代办时 requested_by 才是管理员；
            # 这样后续 _load_ppt_artifact 的归属校验与幂等键都以真实 owner 为准。
            record_user_id = owner_id

            # PPT 每次重新生成都会换 artifact_id（uuid），文档/表格每次改版也换
            # 版本目录名 —— 所以「同一个作品」的幂等/更新键不能只靠 source_ref，
            # 还要按 (kind, session, user) 兜底找该会话下已发布的同类型作品。
            # 先按 source_ref 精确命中，未命中再按会话兜底。
            def _find_by_status(statuses: tuple[str, ...]):
                row = db.scalar(
                    select(PublishedItemModel).where(
                        PublishedItemModel.kind == kind,
                        PublishedItemModel.source_ref == source_ref,
                        PublishedItemModel.user_id == record_user_id,  # 幂等键含 user_id
                        PublishedItemModel.status.in_(statuses),
                    ).order_by(PublishedItemModel.id.desc())
                )
                if row is None:
                    row = db.scalar(
                        select(PublishedItemModel).where(
                            PublishedItemModel.kind == kind,
                            PublishedItemModel.session_id == session_id,
                            PublishedItemModel.user_id == record_user_id,
                            PublishedItemModel.status.in_(statuses),
                        ).order_by(PublishedItemModel.id.desc())
                    )
                return row

            existing = _find_by_status(("pending",))
            if existing is not None:
                # 幂等：更新标题/说明与 source_ref（换版后 artifact_id 可能变了，
                # 不更新会让审批物化读到旧产物），其余保持
                existing.source_ref = source_ref
                existing.title = (title or "").strip()[:200] or existing.title
                existing.description = (description or "").strip()[:2000]
                existing.updated_at = datetime.now(timezone.utc)
                db.commit()
                db.refresh(existing)
                return self._serialize(existing)

            # 已上架 / 更新待审批 / 正在物化：复用同一条记录，绝不新建 ——
            # 否则同一产物会在作品库出现两条（此前 deployed 重复提交的实测问题）。
            # 必须放在「失败记录复用」之前：否则遗留的 failed 会被复活成
            # pending，与已上架记录并存。
            published = _find_by_status(("deployed", "approved", "pending_update"))
            if published is not None:
                if published.status == "approved":
                    # 正在物化，重复提交没有意义，原样返回
                    return self._serialize(published)
                if published.status == "pending_update":
                    # 更新申请已提交：幂等更新标题/说明与 source_ref，保持待审批
                    published.source_ref = source_ref
                    published.title = (title or "").strip()[:200] or published.title
                    published.description = (description or "").strip()[:2000]
                    published.updated_at = datetime.now(timezone.utc)
                    db.commit()
                    db.refresh(published)
                    return self._serialize(published)
                # deployed → 更新发布：保留短链与已发布文件，回到待审批。
                # 旧版本在审批期间继续可访问（pending_update 在短链/下载/
                # 作品库查询里都按已发布处理），审批通过后原地覆盖。
                # source_ref 必须同步到新产物，否则物化/预览读的还是旧版本。
                published.source_ref = source_ref
                published.status = "pending_update"
                published.title = (title or "").strip()[:200] or published.title
                published.description = (description or "").strip()[:2000]
                published.reason = None
                published.approved_by = None
                published.requested_by = user_id
                published.updated_at = datetime.now(timezone.utc)
                db.commit()
                db.refresh(published)
                _logger.info(
                    "publish update requested: id=%s kind=%s ref=%s",
                    published.id, kind, source_ref,
                )
                return self._serialize(published)

            # 失败/被拒/已取消的记录：再次提交时**复用原记录重置为 pending**，
            # 而不是新建一条。否则同一作品会在列表里同时出现「失败」和
            # 「待审批」两条（实测用户困惑：明明失败了怎么又显示等审批）。
            retryable = db.scalar(
                select(PublishedItemModel).where(
                    PublishedItemModel.kind == kind,
                    PublishedItemModel.source_ref == source_ref,
                    PublishedItemModel.user_id == record_user_id,
                    PublishedItemModel.status.in_(("failed", "rejected", "cancelled")),
                ).order_by(PublishedItemModel.id.desc())
            )
            if retryable is not None:
                retryable.title = (title or "").strip()[:200] or retryable.title
                retryable.description = (description or "").strip()[:2000]
                retryable.status = "pending"
                retryable.reason = None
                retryable.approved_by = None
                retryable.requested_by = user_id
                retryable.updated_at = datetime.now(timezone.utc)
                db.commit()
                db.refresh(retryable)
                _logger.info(
                    "publish re-requested (reused): id=%s kind=%s ref=%s",
                    retryable.id, kind, source_ref,
                )
                return self._serialize(retryable)

            item = PublishedItemModel(
                kind=kind,
                session_id=session_id,
                source_ref=source_ref,
                user_id=record_user_id,
                title=(title or "").strip()[:200] or "未命名作品",
                description=(description or "").strip()[:2000],
                visibility="public",
                status="pending",
                short_code=_new_short_code(),
                requested_by=user_id,
                file_path="",
            )
            db.add(item)
            db.commit()
            db.refresh(item)
            _logger.info("publish requested: kind=%s ref=%s user=%s", kind, source_ref, user_id)
            return self._serialize(item)

    @staticmethod
    def _resolve_source_owner(
        db, *, kind: str, session_id: str, source_ref: str,
    ) -> int:
        """从产物本身解析出真实所有者 user_id；无法证明归属则拒绝（fail-closed）。"""
        from app.db.models import AgentSessionModel, PptArtifactModel

        # 会话必须存在；产物归属最终以会话的 user_id 为准
        session = db.get(AgentSessionModel, session_id)
        if session is None or session.user_id is None:
            raise ValueError("会话不存在或无法确认归属")

        if kind == KIND_PPT:
            # PPT：source_ref = artifact_id，须存在且 session_id 与所填一致
            artifact = db.get(PptArtifactModel, source_ref)
            if artifact is None:
                raise ValueError("PPT 产物不存在")
            if artifact.session_id != session_id:
                raise ValueError("产物与会话不匹配")
            return int(session.user_id)

        # 文档/表格：source_ref = u{uid}_s{session}_v{n}，解析出的 uid 必须与
        # 会话所有者一致（防止用他人版本目录名 + 自己的 session 拼装）
        from app.core.data_path import parse_dir_name

        parsed = parse_dir_name(source_ref)
        if parsed is None:
            raise ValueError("非法的产物标识")
        ref_uid, ref_session, _ = parsed
        if ref_session != session_id or ref_uid != session.user_id:
            raise ValueError("产物与会话不匹配")
        return int(ref_uid)

    # ── 审批 ────────────────────────────────────────────────────────────

    def decide(self, item_id: int, status: str, approved_by: int, reason: str | None = None) -> dict[str, Any]:
        """管理员审批。通过则导出文件并上架；拒绝则落 rejected。"""
        if status not in ("approved", "rejected"):
            raise ValueError("status must be 'approved' or 'rejected'")

        with self.session_factory() as db:
            item = db.get(PublishedItemModel, item_id)
            if item is None:
                raise LookupError(f"Published item {item_id} not found")
            if item.status not in ("pending", "pending_update"):
                raise ValueError(f"发布申请 {item_id} 当前状态为 {item.status}，无法重复处理")
            previous_status = item.status

            # 更新申请被拒绝：不动旧版本文件，状态回到 deployed，继续在线。
            # 若直接落 rejected，短链/作品库会 404 —— 用户只是更新没批，
            # 不该让已经上线的作品跟着下架。
            if status == "rejected" and previous_status == "pending_update":
                item.status = "deployed"
                item.reason = f"更新申请被拒绝，已保留旧版本：{reason or '管理员未批准'}"
                item.approved_by = approved_by
                item.updated_at = datetime.now(timezone.utc)
                db.commit()
                db.refresh(item)
                return self._serialize(item)

            item.status = status
            item.approved_by = approved_by
            item.reason = reason
            item.updated_at = datetime.now(timezone.utc)
            db.commit()
            db.refresh(item)

            if status == "approved":
                try:
                    self._materialize(item)
                    db.commit()
                    db.refresh(item)
                    # 发布成功送额度：按产物类型奖励作者当日 token 额度。
                    # 更新发布是修改已上架作品，不重复发放奖励。
                    if previous_status != "pending_update":
                        try:
                            from app.services.quota_service import grant_publish_reward

                            reward = grant_publish_reward(item.user_id, item.kind)
                            if reward:
                                _logger.info("发布奖励额度: user=%s kind=%s reward=%d", item.user_id, item.kind, reward)
                        except Exception:  # noqa: BLE001 —— 奖励失败不影响发布
                            _logger.warning("发布奖励发放失败: id=%s", item_id, exc_info=True)
                except Exception as exc:  # noqa: BLE001
                    _logger.exception("发布物化失败: id=%s", item_id)
                    # 更新发布失败不能把作品打成 failed —— 旧版本文件还在，
                    # 回退到 deployed 继续在线；只有首次发布失败才落 failed。
                    item.status = "deployed" if previous_status == "pending_update" else "failed"
                    # 把技术异常翻译成管理员能照着做的说明。
                    if isinstance(exc, FileNotFoundError):
                        reason = (
                            f"源产物快照已丢失，无法导出：{exc}。"
                            "请在会话里重新生成该产物（或从历史版本重新保存）后再发布。"
                        )
                    else:
                        reason = f"导出失败：{exc}"
                    if previous_status == "pending_update":
                        reason = f"更新失败，已保留旧版本：{reason}"
                    item.reason = reason[:500]
                    item.updated_at = datetime.now(timezone.utc)
                    db.commit()
                    db.refresh(item)
            return self._serialize(item)

    def cancel(self, item_id: int, *, by_user_id: int, is_admin: bool = False) -> dict[str, Any]:
        """取消发布：下架，**源产物保留**（用户可重新发布）。"""
        with self.session_factory() as db:
            item = db.get(PublishedItemModel, item_id)
            if item is None:
                raise LookupError(f"Published item {item_id} not found")
            if not is_admin and item.user_id != by_user_id and item.requested_by != by_user_id:
                raise PermissionError("只能取消自己的发布")
            if item.status in ("cancelled", "superseded"):
                return self._serialize(item)
            if item.status == "pending_update":
                # 更新待审批时点取消 = 放弃本次更新，旧版本继续在线。
                # 想彻底下架，再点一次取消（此时 status=deployed）。
                item.status = "deployed"
                item.reason = "已取消本次更新（旧版本继续在线）"
                item.updated_at = datetime.now(timezone.utc)
                db.commit()
                db.refresh(item)
                return self._serialize(item)
            self._remove_files(item)
            item.status = "cancelled"
            item.reason = "用户取消发布（源产物保留）"
            item.updated_at = datetime.now(timezone.utc)
            db.commit()
            db.refresh(item)
            return self._serialize(item)

    # ── 物化：把源产物导出成发布文件 ────────────────────────────────────

    def _materialize(self, item: PublishedItemModel) -> None:
        """导出发布文件并落盘到 ``data/published/<short_code>/``。"""
        target_dir = PUBLISHED_ITEMS_DIR / item.short_code
        target_dir.mkdir(parents=True, exist_ok=True)
        # 更新发布时标题可能变了 → 文件名也变；审批通过后清掉旧文件，
        # 避免同一短链目录里同时留两份（下载端点按 file_path 取，旧文件
        # 只是垃圾，但会白占空间且让管理员困惑）。
        old_path = PUBLISHED_ITEMS_DIR / item.file_path if item.file_path else None

        if item.kind == KIND_PPT:
            filename = _safe_filename(item.title, "deck") + ".pptx"
            out_path = target_dir / filename
            self._export_pptx(item, out_path)
        elif item.kind == KIND_SHEET:
            filename = _safe_filename(item.title, "sheet") + ".xlsx"
            out_path = target_dir / filename
            self._export_sheet(item, out_path)
        elif item.kind == KIND_DOCUMENT:
            filename = _safe_filename(item.title, "document") + ".html"
            out_path = target_dir / filename
            self._export_document(item, out_path)
        else:  # pragma: no cover —— request_publish 已挡
            raise ValueError(f"不支持的产物类型: {item.kind}")

        item.file_path = str(Path(item.short_code) / filename)
        item.status = "deployed"
        item.updated_at = datetime.now(timezone.utc)
        if old_path is not None and old_path != out_path and old_path.is_file():
            try:
                old_path.unlink()
            except OSError:
                _logger.warning("清理旧发布文件失败: %s", old_path, exc_info=True)

        # 缩略图：表格直接画 SVG（毫秒级）；文档后台截图（自包含 HTML，file:// 可截）
        self._prepare_thumbnail(item, out_path)

    def _prepare_thumbnail(self, item: PublishedItemModel, out_path: Path) -> None:
        """物化成功后生成作品缩略图（失败不影响发布）。"""
        try:
            # 测试环境不拉起 Chromium（审批测试大量跑，截图无意义且拖慢）
            from app.core.config import get_settings

            if (get_settings().environment or "").strip().lower() == "test":
                return

            from app.services.published_thumbnail_service import (
                capture_document_thumbnail,
                generate_sheet_thumbnail,
            )

            if item.kind == KIND_SHEET:
                snapshot = self._read_office_snapshot(item.source_ref, kind="sheet")
                if snapshot:
                    generate_sheet_thumbnail(item.id, snapshot, item.title)
            elif item.kind == KIND_DOCUMENT:
                import asyncio

                loop = asyncio.get_running_loop()
                loop.create_task(capture_document_thumbnail(item.id, out_path))
        except RuntimeError:
            # 同步上下文（脚本/测试）没有事件循环：留给作品库自愈
            pass
        except Exception:  # noqa: BLE001 —— 缩略图失败不影响发布
            _logger.warning("缩略图生成调度失败: id=%s", getattr(item, "id", None), exc_info=True)

    def _ensure_thumbnail(self, item: PublishedItemModel) -> None:
        """作品库自愈：缺缩略图时补生成（历史数据 / 重启丢任务）。

        测试环境不拉起 Chromium（作品库端点被大量测试调用）。
        """
        try:
            from app.core.config import get_settings

            if (get_settings().environment or "").strip().lower() == "test":
                return

            from app.services import published_thumbnail_service as thumbs

            if item.id in thumbs._attempted:
                return
            if item.kind == KIND_SHEET:
                if thumbs.sheet_thumb_path(item.id).is_file():
                    return
                thumbs._attempted.add(item.id)
                snapshot = self._read_office_snapshot(item.source_ref, kind="sheet")
                if snapshot:
                    thumbs.generate_sheet_thumbnail(item.id, snapshot, item.title)
            elif item.kind == KIND_DOCUMENT:
                if thumbs.doc_cover_file(item.id) is not None:
                    return
                thumbs._attempted.add(item.id)
                path = self.file_path(item)
                if path is None:
                    return
                import asyncio

                loop = asyncio.get_running_loop()
                loop.create_task(thumbs.capture_document_thumbnail(item.id, path))
        except RuntimeError:
            pass
        except Exception:  # noqa: BLE001 —— 自愈失败不影响作品库
            _logger.warning("缩略图自愈失败: id=%s", getattr(item, "id", None), exc_info=True)

    def _export_pptx(self, item: PublishedItemModel, out_path: Path) -> None:
        """PPT：复用 SVG→PPTX 管线。"""
        import json

        from app.services.agent.artifacts import ArtifactFactory

        db_artifact = self._load_ppt_artifact(item.source_ref, item)
        if not db_artifact:
            raise FileNotFoundError(f"PPT 产物不存在或归属不匹配: {item.source_ref}")

        deck = json.loads(db_artifact.get("deck_json") or "{}")
        theme = deck.get("theme") or "apple"
        svgs = deck.get("svgs") or []
        if not svgs:
            raise FileNotFoundError("PPT 产物没有幻灯片")

        # _export_pptx_sync 是 @staticmethod，首个参数就是 artifact_id。
        # 旧代码多传了 self 作为位置参数、又传 artifact_id= 关键字 →
        # TypeError: got multiple values for argument 'artifact_id'，
        # 线上表现为「管理员同意后 PPT 作品显示失败」。
        data = ArtifactFactory._export_pptx_sync(
            artifact_id=item.source_ref,
            svgs=svgs,
            canvas_format=None,
            use_native_shapes=True,
            use_compat_mode=False,
            transition=None,
            animation=None,
            enable_notes=False,
        )
        out_path.write_bytes(data)

    def _load_ppt_artifact(self, artifact_id: str, item: PublishedItemModel) -> dict[str, Any] | None:
        """读 PPT 产物（同步版），并按发布记录校验归属。

        ``PptArtifactService.get`` 是 async（为的是不阻塞事件循环），
        但发布审批走的是同步线程池路径 —— 直接查库更稳，也避免在同步
        上下文里"忘记 await"（那会静默拿到 coroutine 对象而不是数据）。

        归属校验：artifact 的 session_id 必须与发布记录的 session_id 一致，
        且该 session 属于发布记录的 user_id（管理员代为申请时也按记录里的
        user_id 校验）。否则即便有人篡改了 pending 记录的 source_ref，也
        拿不到他人产物内容。
        """
        from app.db.models import AgentSessionModel, PptArtifactModel

        with self.session_factory() as db:
            row = db.get(PptArtifactModel, artifact_id)
            if row is None or row.session_id != item.session_id:
                return None
            session = db.get(AgentSessionModel, item.session_id)
            if session is None or session.user_id != item.user_id:
                return None
            return {
                "artifact_id": row.artifact_id,
                "session_id": row.session_id,
                "title": row.title,
                "slide_count": row.slide_count,
                "deck_json": row.deck_json,
                "preview_html": row.preview_html,
                "metadata_json": row.metadata_json,
            }

    def _export_sheet(self, item: PublishedItemModel, out_path: Path) -> None:
        """表格：Univer 快照 → openpyxl。"""
        snapshot = self._read_office_snapshot(item.source_ref, kind="sheet")
        if not snapshot:
            raise FileNotFoundError(f"表格快照不存在: {item.source_ref}")

        from openpyxl import Workbook

        wb = Workbook()
        wb.remove(wb.active)
        sheets = snapshot.get("sheets") or {}
        order = snapshot.get("sheetOrder") or list(sheets.keys())

        for sheet_id in order:
            sheet = sheets.get(sheet_id)
            if not sheet:
                continue
            ws = wb.create_sheet(title=(sheet.get("name") or sheet_id)[:31])
            # Univer 的 cellData 是**稀疏二维字典**：{"行号": {"列号": {"v": 值, "f": 公式, "t": 类型}}}，
            # 不是二维数组。按数组遍历会直接产出空表（作品库表格「只有 Sheet1 没数据」）。
            cell_data = sheet.get("cellData") or {}
            if isinstance(cell_data, list):
                # 兼容早期的数组形态
                cell_data = {
                    str(r): {str(c): cell for c, cell in enumerate(row) if isinstance(cell, dict)}
                    for r, row in enumerate(cell_data) if isinstance(row, list)
                }
            for row_key, row_cells in (cell_data.items() if isinstance(cell_data, dict) else []):
                if not isinstance(row_cells, dict):
                    continue
                try:
                    row_idx = int(row_key) + 1
                except (TypeError, ValueError):
                    continue
                for col_key, cell in row_cells.items():
                    if not isinstance(cell, dict):
                        continue
                    try:
                        col_idx = int(col_key) + 1
                    except (TypeError, ValueError):
                        continue
                    # 单元格本身可能就是内容（{"v":..}），也可能包在 content 里
                    content = cell.get("content") if isinstance(cell.get("content"), dict) else cell
                    value = content.get("v")
                    formula = str(content.get("f") or "").strip()
                    if formula:
                        ws.cell(row=row_idx, column=col_idx, value=f"={formula}")
                    elif value is not None:
                        ws.cell(row=row_idx, column=col_idx, value=value)
        if not wb.sheetnames:
            wb.create_sheet(title="Sheet1")
        wb.save(out_path)

    def _export_document(self, item: PublishedItemModel, out_path: Path) -> None:
        """文档：Univer 快照 → 自包含 HTML（标题层级保留）。"""
        snapshot = self._read_office_snapshot(item.source_ref, kind="document")
        if not snapshot:
            raise FileNotFoundError(f"文档快照不存在: {item.source_ref}")

        title = snapshot.get("title") or item.title
        body = snapshot.get("body") or {}
        stream = body.get("dataStream") or ""
        paragraphs = body.get("paragraphs") or []

        # 段落结构：Univer 的 paragraphs[].startIndex 是**段落结束位置**（含
        # 结尾的 \r），段落的实际起点 = 上一段 startIndex（首段从 0 开始）。
        # 标题层级在 paragraphStyle.namedStyleType（4=h1 5=h2 6=h3 7=h4），
        # 不在 style 里 —— 读错字段会让整篇退化成 <p>，导出页面「没有样式」。
        ranges: list[tuple[int, int, str]] = []
        prev_end = 0
        for para in paragraphs:
            end = para.get("startIndex")
            if not isinstance(end, int):
                continue
            style = ((para.get("paragraphStyle") or {}) or {}).get("namedStyleType")
            tag = f"h{style - 3}" if style in (4, 5, 6, 7) else "p"
            ranges.append((prev_end, end, tag))
            prev_end = end
        if ranges and prev_end < len(stream):
            ranges.append((prev_end, len(stream), "p"))

        html_parts: list[str] = []
        for start, end, tag in ranges:
            text = stream[start:end].replace("\r", "").replace("\n", "").strip()
            if not text:
                continue
            # 表格/列表等结构化块在 textRuns 里有独立渲染，这里只出段落文本；
            # 编号列表的行首保留原始符号即可（导出件是阅读态，不还原编辑器交互）。
            html_parts.append(f"<{tag}>{_escape(text)}</{tag}>")

        html = f"""<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{_escape(title)}</title>
<style>
  :root {{ color-scheme: light; }}
  * {{ box-sizing: border-box; }}
  body {{ margin:0; padding:56px 24px 96px; background:#fff; color:#18181b;
         font:16px/1.8 -apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC",
         "Hiragino Sans GB","Microsoft YaHei",sans-serif;
         -webkit-font-smoothing:antialiased; text-rendering:optimizeLegibility; }}
  .doc {{ max-width:760px; margin:0 auto; }}
  .doc > :first-child {{ margin-top:0; }}
  h1 {{ font-size:30px; font-weight:700; line-height:1.35; letter-spacing:-0.01em;
        margin:40px 0 16px; padding-bottom:10px; border-bottom:1px solid #e4e4e7; }}
  h2 {{ font-size:23px; font-weight:650; line-height:1.4; margin:36px 0 14px; }}
  h3 {{ font-size:18.5px; font-weight:600; line-height:1.45; margin:28px 0 10px; }}
  h4 {{ font-size:16.5px; font-weight:600; line-height:1.5; margin:22px 0 8px; }}
  p  {{ margin:0 0 15px; text-align:justify; }}
  ul, ol {{ margin:0 0 15px; padding-left:1.6em; }}
  li {{ margin:0 0 7px; }}
  table {{ border-collapse:collapse; width:100%; margin:18px 0; font-size:14.5px; }}
  th, td {{ border:1px solid #e4e4e7; padding:8px 12px; text-align:left; }}
  th {{ background:#fafafa; font-weight:600; }}
  code {{ background:#f4f4f5; border-radius:4px; padding:2px 5px;
          font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,monospace; font-size:0.9em; }}
  blockquote {{ margin:16px 0; padding:2px 0 2px 16px; border-left:3px solid #e4e4e7; color:#52525b; }}
  hr {{ border:0; border-top:1px solid #e4e4e7; margin:32px 0; }}
  img {{ max-width:100%; height:auto; border-radius:8px; }}
  @media (max-width:640px) {{
    body {{ padding:28px 16px 64px; font-size:15.5px; }}
    h1 {{ font-size:25px; }} h2 {{ font-size:20px; }}
  }}
  @media print {{
    body {{ padding:0; }}
    h1, h2, h3 {{ break-after:avoid; }}
    p, li {{ orphans:3; widows:3; }}
  }}
</style></head>
<body><div class="doc">
{''.join(html_parts)}
</div></body></html>
"""
        out_path.write_text(html, encoding="utf-8")

    def _read_office_snapshot(self, source_ref: str, *, kind: str) -> dict[str, Any] | None:
        """按 source_ref（版本目录名）读取 office 快照 JSON。"""
        from app.core.data_path import DOCUMENTS_DIR, SHEETS_DIR

        base = SHEETS_DIR if kind == "sheet" else DOCUMENTS_DIR
        filename = "workbook.json" if kind == "sheet" else "document.json"
        # 白名单化 source_ref：resolve 后必须仍落在 base 下，拒绝 .. 逃逸 /
        # 绝对路径注入（审批时导出他人文件 / 系统文件）。
        try:
            base_resolved = base.resolve()
            version_dir = (base / source_ref).resolve()
            version_dir.relative_to(base_resolved)  # ValueError = 越界
        except (ValueError, OSError, RuntimeError):
            _logger.warning("发布审批：非法 source_ref（路径越界）: %s", source_ref)
            return None
        path = version_dir / filename
        if not path.is_file():
            # 目录存在但缺快照文件 = 历史遗留的空版本目录（早期 build 直接
            # write_text，中途失败会留下它）。日志要把诊断说清楚，管理员才
            # 知道「不是审批坏了，是这份产物的快照没落盘」。
            try:
                exists = version_dir.is_dir()
                contents = [p.name for p in version_dir.iterdir()][:5] if exists else None
            except OSError:
                exists, contents = False, None
            _logger.warning(
                "发布审批：缺快照文件 %s（目录存在=%s, 内容=%s, source_ref=%s）",
                filename, exists, contents, source_ref,
            )
            return None
        import json

        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            _logger.warning("发布审批：快照 JSON 解析失败（%s）", path, exc_info=True)
            return None

    # ── 文件访问 ────────────────────────────────────────────────────────

    def file_path(self, item: PublishedItemModel) -> Path | None:
        if not item.file_path:
            return None
        path = PUBLISHED_ITEMS_DIR / item.file_path
        # 纵深防御：不允许逃出发布根目录
        try:
            path.relative_to(PUBLISHED_ITEMS_DIR)
        except ValueError:
            return None
        return path if path.is_file() else None

    def _remove_files(self, item: PublishedItemModel) -> None:
        try:
            target = PUBLISHED_ITEMS_DIR / item.short_code
            if target.is_dir():
                shutil.rmtree(target, ignore_errors=True)
        except Exception:  # noqa: BLE001
            _logger.warning("清理发布目录失败: %s", item.short_code, exc_info=True)

    # ── 查询 ────────────────────────────────────────────────────────────

    def get(self, item_id: int) -> dict[str, Any] | None:
        with self.session_factory() as db:
            row = db.get(PublishedItemModel, item_id)
            return self._serialize(row) if row else None

    def get_by_code(self, code: str) -> dict[str, Any] | None:
        with self.session_factory() as db:
            row = db.scalar(
                select(PublishedItemModel).where(PublishedItemModel.short_code == code)
            )
            return self._serialize(row) if row else None

    def list_pending(self) -> list[dict[str, Any]]:
        with self.session_factory() as db:
            rows = db.scalars(
                select(PublishedItemModel)
                .where(PublishedItemModel.status.in_(("pending", "pending_update")))
                .order_by(PublishedItemModel.created_at.desc())
            ).all()
            return [self._serialize(r) for r in rows]

    def list_all(self, limit: int = 100) -> list[dict[str, Any]]:
        with self.session_factory() as db:
            rows = db.scalars(
                select(PublishedItemModel)
                .order_by(PublishedItemModel.created_at.desc())
                .limit(limit)
            ).all()
            return [self._serialize(r) for r in rows]

    def list_by_user(self, user_id: int, limit: int = 200) -> list[dict[str, Any]]:
        """按用户下推查询发布记录，避免先取全量前 200 条再内存过滤导致新记录不可见。"""
        with self.session_factory() as db:
            rows = db.scalars(
                select(PublishedItemModel)
                .where(PublishedItemModel.user_id == user_id)
                .order_by(PublishedItemModel.created_at.desc())
                .limit(limit)
            ).all()
            return [self._serialize(r) for r in rows]

    def record_view(self, item_id: int) -> None:
        """预览页被打开时计数（公开作品展示访问量用）。

        与网站访问统计同口径：只统计入口页，失败只记日志不影响响应。
        """
        try:
            with self.session_factory() as db:
                row = db.get(PublishedItemModel, item_id)
                if row is None:
                    return
                row.view_count = (row.view_count or 0) + 1
                row.last_viewed_at = datetime.now(timezone.utc)
                db.commit()
        except Exception:  # noqa: BLE001 —— 统计失败不影响预览
            _logger.debug("作品访问计数失败: id=%s", item_id, exc_info=True)

    def list_gallery(self, viewer_id: int, is_admin: bool = False) -> list[dict[str, Any]]:
        """作品库里的文件型作品（已上架的）。"""
        with self.session_factory() as db:
            rows = db.scalars(
                select(PublishedItemModel)
                # pending_update = 更新待审批：旧版本文件仍然有效，继续展示
                .where(PublishedItemModel.status.in_(("deployed", "pending_update")))
                .order_by(PublishedItemModel.updated_at.desc())
                .limit(200)
            ).all()
            items = []
            for r in rows:
                items.append(self._serialize(r))
                # 缺缩略图的历史作品：顺手补生成（自愈）
                self._ensure_thumbnail(r)
        for item in items:
            item["author_name"] = self._author_name(item.get("user_id"))
        return items

    def _author_name(self, user_id: int | None) -> str | None:
        if not user_id:
            return None
        try:
            from app.db.models import UserModel

            with self.session_factory() as db:
                row = db.get(UserModel, user_id)
                if row is None:
                    return None
                return (row.name or "").strip() or (row.email or "").split("@")[0] or None
        except Exception:  # noqa: BLE001
            return None

    @staticmethod
    def _serialize(item: PublishedItemModel) -> dict[str, Any]:
        return {
            "id": item.id,
            "kind": item.kind,
            "kind_label": KIND_LABELS.get(item.kind, item.kind),
            "session_id": item.session_id,
            "source_ref": item.source_ref,
            "user_id": item.user_id,
            "title": item.title,
            "description": item.description or "",
            "visibility": item.visibility or "public",
            "status": item.status,
            "short_code": item.short_code,
            "short_url": f"/s/{item.short_code}/",
            "cover_url": None,
            "file_name": Path(item.file_path).name if item.file_path else None,
            "file_size": (
                (PUBLISHED_ITEMS_DIR / item.file_path).stat().st_size
                if item.file_path and (PUBLISHED_ITEMS_DIR / item.file_path).is_file()
                else None
            ),
            "view_count": item.view_count or 0,
            "last_viewed_at": item.last_viewed_at.isoformat() if item.last_viewed_at else None,
            "requested_by": item.requested_by,
            "approved_by": item.approved_by,
            "reason": item.reason,
            "created_at": item.created_at.isoformat() if item.created_at else None,
            "updated_at": item.updated_at.isoformat() if item.updated_at else None,
        }


def _escape(text: str) -> str:
    return (
        text.replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
    )
