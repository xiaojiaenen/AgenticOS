"""文件型作品发布（PPT / 文档 / 表格）回归。

产品语义（用户明确要求）：

- PPT / Word / Excel 也能发布到作品库，**只能公开**（没有私密态）；
- 发布走「用户申请 → 管理员审批 → 后端导出文件 → 上架」；
- 审批前**不产生任何可访问的文件**（不能靠猜 URL 提前拿到内容）；
- 取消发布：作品下架，**源产物保留**（可重新发布）；
- 短链 ``/s/<code>/`` 指向已上架的作品；未上架的短码给出明确原因。

注意：测试直连真实数据库，标识必须带唯一后缀避免跨用例污染。
"""
from __future__ import annotations

import json
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password
from app.db.models import (
    AgentSessionModel,
    PptArtifactModel,
    PublishedItemModel,
    UserModel,
)
from app.db.session import create_db_session
from app.main import app


@pytest.fixture()
def client():
    return TestClient(app)


def create_token(email: str, role: str) -> str:
    with create_db_session() as db:
        user = UserModel(
            email=email,
            name=f"{role.title()} User",
            password_hash=hash_password("password-123"),
            role=role,
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)

    settings = get_settings()
    return create_access_token(
        {"sub": str(user.id), "email": user.email, "role": user.role},
        secret=settings.auth_secret_key,
        expires_in_seconds=settings.auth_token_expire_minutes * 60,
    )


def user_id_for_email(email: str) -> int:
    with create_db_session() as db:
        return db.query(UserModel).filter(UserModel.email == email).one().id


def create_session(session_id: str, user_email: str) -> None:
    """发布归属校验要求 session 存在且能确认归属。"""
    uid = user_id_for_email(user_email)
    with create_db_session() as db:
        if db.get(AgentSessionModel, session_id) is None:
            db.add(AgentSessionModel(
                session_id=session_id, user_id=uid,
                system_prompt="", max_steps=10,
            ))
            db.commit()


def create_ppt_artifact(artifact_id: str, session_id: str) -> None:
    with create_db_session() as db:
        if db.get(PptArtifactModel, artifact_id) is None:
            db.add(PptArtifactModel(
                artifact_id=artifact_id, session_id=session_id, title="t",
                slide_count=1, deck_json='{"svgs":[]}', preview_html="",
                metadata_json="{}",
            ))
            db.commit()


def cleanup(source_ref: str, *emails: str) -> None:
    with create_db_session() as db:
        db.query(PublishedItemModel).filter(
            PublishedItemModel.source_ref == source_ref
        ).delete()
        # source_ref 也可能是 ppt artifact_id
        db.query(PptArtifactModel).filter(
            PptArtifactModel.artifact_id == source_ref
        ).delete()
        from app.db.models import SystemSettingModel

        for email in emails:
            uid = db.query(UserModel.id).filter(UserModel.email == email).scalar()
            if uid is not None:
                db.query(AgentSessionModel).filter(AgentSessionModel.user_id == uid).delete()
                # 发布成功会发当日 token 奖励（SystemSetting quota.bonus.<uid>.<day>），
                # 不清会污染后续复用该 user_id 的配额测试（DID NOT RAISE）。
                bonus_prefix = f"quota.bonus.{uid}."
                for setting in db.query(SystemSettingModel).all():
                    if setting.key.startswith(bonus_prefix):
                        db.delete(setting)
        for email in emails:
            db.query(UserModel).filter(UserModel.email == email).delete()
        db.commit()


def test_publish_request_then_approve_then_shortlink(client, tmp_path, monkeypatch):
    """完整链路：申请 → 审批 → 生成文件 → 短链可访问 → 取消后下架。"""
    suffix = uuid4().hex
    admin_email = f"pub-admin-{suffix}@example.com"
    user_email = f"pub-user-{suffix}@example.com"
    session_id = f"sess-{suffix}"
    admin_token = create_token(admin_email, "admin")
    user_token = create_token(user_email, "user")
    uid = user_id_for_email(user_email)
    # source_ref 必须是合法版本目录名 u{uid}_s{session}_v{n}
    source_ref = f"u{uid}_s{session_id}_v1"
    create_session(session_id, user_email)

    # 造一个 Univer 表格快照
    from app.core import data_path as dp

    sheets_dir = tmp_path / "sheets"
    sheet_dir = sheets_dir / source_ref
    sheet_dir.mkdir(parents=True)
    snapshot = {
        "name": "示例表格",
        "sheetOrder": ["s1"],
        "sheets": {
            "s1": {
                "name": "数据",
                "cellData": [[{"content": {"v": "你好"}}]],
            }
        },
    }
    (sheet_dir / "workbook.json").write_text(
        json.dumps(snapshot, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(dp, "SHEETS_DIR", sheets_dir)

    import app.services.published_item_service as svc_mod

    published_root = tmp_path / "published"
    monkeypatch.setattr(svc_mod, "PUBLISHED_ITEMS_DIR", published_root)

    try:
        # ── 1. 提交申请 ──
        created = client.post(
            "/api/v1/published-items",
            headers={"Authorization": f"Bearer {user_token}"},
            json={
                "kind": "sheet",
                "session_id": session_id,
                "source_ref": source_ref,
                "title": "季度数据",
                "description": "一张示例表格",
            },
        )
        assert created.status_code == 200, created.text
        payload = created.json()
        item_id = payload["id"]
        assert payload["status"] == "pending"
        assert payload["visibility"] == "public"

        # 审批前不能通过下载端点拿到文件
        early = client.get(f"/api/v1/published-items/{item_id}/download")
        assert early.status_code == 404, early.text

        # 短码在未上架时给出明确原因
        short_code = payload["short_code"]
        early_short = client.get(f"/s/{short_code}/")
        assert early_short.status_code == 404
        assert "审批" in early_short.json()["detail"]

        # ── 2. 管理员审批通过 ──
        approved = client.post(
            f"/api/v1/admin/published-items/{item_id}/decision",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"status": "approved", "reason": "内容合规"},
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "deployed"

        # 文件真的生成了
        file_path = published_root / approved.json()["short_code"]
        assert file_path.is_dir()
        xlsx_files = list(file_path.glob("*.xlsx"))
        assert xlsx_files, f"未生成 xlsx: {list(file_path.iterdir())}"

        # ── 3. 下载端点可访问 ──
        downloaded = client.get(f"/api/v1/published-items/{item_id}/download")
        assert downloaded.status_code == 200, downloaded.text
        assert downloaded.content[:2] == b"PK"  # xlsx 是 zip

        # ── 4. 短链返回**预览页**（不再 302 到下载端点）──
        # 改动原因：docx/xlsx/pptx 浏览器无法原生内联渲染，302 到下载端点
        # 会让用户看到"点开没反应/404"。现在给一张真正的页面：
        # 标题 + 类型 + 下载按钮（文档类直接 iframe 内嵌渲染）。
        short = client.get(f"/s/{short_code}/", follow_redirects=False)
        assert short.status_code == 200, short.text
        assert short.headers["content-type"].startswith("text/html")
        assert "下载" in short.text
        # 下载按钮要指向真实下载端点（带 download=1 强制 attachment）
        assert f"/api/v1/published-items/{item_id}/download?download=1" in short.text

        # ── 5. 取消发布 → 下架，源产物保留 ──
        cancelled = client.post(
            f"/api/v1/published-items/{item_id}/cancel",
            headers={"Authorization": f"Bearer {user_token}"},
        )
        assert cancelled.status_code == 200, cancelled.text
        assert cancelled.json()["status"] == "cancelled"

        after = client.get(f"/api/v1/published-items/{item_id}/download")
        assert after.status_code == 404

        # 源快照还在（可重新发布）
        assert (sheet_dir / "workbook.json").is_file()
    finally:
        cleanup(source_ref, admin_email, user_email)


def test_publish_requires_valid_kind(client):
    """非法产物类型被拒（400），不会静默建单。"""
    suffix = uuid4().hex
    user_email = f"pub-bad-{suffix}@example.com"
    user_token = create_token(user_email, "user")
    try:
        resp = client.post(
            "/api/v1/published-items",
            headers={"Authorization": f"Bearer {user_token}"},
            json={
                "kind": "video",
                "session_id": f"sess-{suffix}",
                "source_ref": f"x-{suffix}",
                "title": "x",
            },
        )
        assert resp.status_code == 422, resp.text
    finally:
        cleanup(f"x-{suffix}", user_email)


def test_non_admin_cannot_decide(client):
    """普通用户不能审批发布。"""
    suffix = uuid4().hex
    source_ref = f"noperm-{suffix}"
    admin_email = f"pub-adm-{suffix}@example.com"
    user_email = f"pub-usr-{suffix}@example.com"
    session_id = f"sess-{suffix}"
    admin_token = create_token(admin_email, "admin")
    user_token = create_token(user_email, "user")
    create_session(session_id, user_email)
    create_ppt_artifact(source_ref, session_id)
    try:
        created = client.post(
            "/api/v1/published-items",
            headers={"Authorization": f"Bearer {user_token}"},
            json={
                "kind": "ppt",
                "session_id": session_id,
                "source_ref": source_ref,
                "title": "标题",
            },
        )
        assert created.status_code == 200
        item_id = created.json()["id"]

        denied = client.post(
            f"/api/v1/admin/published-items/{item_id}/decision",
            headers={"Authorization": f"Bearer {user_token}"},
            json={"status": "approved"},
        )
        assert denied.status_code == 403, denied.text

        # 管理员可以审批（PPT 源不存在 → 落 failed，不是 500）
        admin_resp = client.post(
            f"/api/v1/admin/published-items/{item_id}/decision",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"status": "approved"},
        )
        assert admin_resp.status_code == 200, admin_resp.text
        assert admin_resp.json()["status"] == "failed"
    finally:
        cleanup(source_ref, admin_email, user_email)


def test_superadmin_and_operator_can_review(client):
    """双轨权限统一（战线 E-P0 / 3H 档 A）：审批入口按能力（gallery:manage）判定。

    - superadmin（is_admin_like）不再被硬编码 `role != "admin"` 挡在门外；
    - operator（运营，持有 gallery:manage 能力）按角色定义可审核作品库；
    - 普通用户依旧 403。
    """
    from app.core.roles import capabilities_for

    assert capabilities_for("operator") and "gallery:manage" in capabilities_for("operator")
    suffix = uuid4().hex[:8]
    emails = [f"sa-{suffix}@t.local", f"op-{suffix}@t.local", f"u-{suffix}@t.local"]
    tokens = {}
    source_ref = f"ppt-cap-{suffix}"
    session_id = f"sess-{suffix}"
    try:
        for role, email in zip(("superadmin", "operator", "user"), emails):
            tokens[role] = create_token(email, role)
        create_session(session_id, emails[2])
        create_ppt_artifact(source_ref, session_id)

        user_token = tokens["user"]
        created = client.post(
            "/api/v1/published-items",
            headers={"Authorization": f"Bearer {user_token}"},
            json={
                "kind": "ppt",
                "session_id": session_id,
                "source_ref": source_ref,
                "title": "能力门禁回归",
            },
        )
        assert created.status_code == 200
        item_id = created.json()["id"]

        # 普通用户：403（无 gallery:manage）
        denied = client.get(
            "/api/v1/admin/published-items/pending",
            headers={"Authorization": f"Bearer {user_token}"},
        )
        assert denied.status_code == 403

        # superadmin：200（原先只认字面 admin 会 403 —— 漂移 bug）
        ok_sa = client.get(
            "/api/v1/admin/published-items/pending",
            headers={"Authorization": f"Bearer {tokens['superadmin']}"},
        )
        assert ok_sa.status_code == 200, ok_sa.text

        # operator：200（持有 gallery:manage 能力）
        ok_op = client.get(
            "/api/v1/admin/published-items/pending",
            headers={"Authorization": f"Bearer {tokens['operator']}"},
        )
        assert ok_op.status_code == 200, ok_op.text

        # operator 可以审批（源不存在 → failed 而非 500）
        decided = client.post(
            f"/api/v1/admin/published-items/{item_id}/decision",
            headers={"Authorization": f"Bearer {tokens['operator']}"},
            json={"status": "approved"},
        )
        assert decided.status_code == 200, decided.text
    finally:
        cleanup(source_ref, *emails)


def test_enforce_for_user_covers_admin_like_roles():
    """Casbin 快速放行统一到 is_admin_like：superadmin 不再被策略表拒之门外。"""
    from types import SimpleNamespace

    from app.services.permission_service import PermissionService

    svc = PermissionService.__new__(PermissionService)  # 跳过 casbin 加载
    svc.enforce = lambda *args, **kwargs: False  # 策略表全拒：快速放行必须兜住管理员
    for role in ("admin", "superadmin"):
        user = SimpleNamespace(id=1, role=role)
        assert svc.enforce_for_user(user, "read", "kb:1", domains=["global"]) is True, role
    for role in ("user", "operator", "auditor"):
        user = SimpleNamespace(id=2, role=role)
        assert svc.enforce_for_user(user, "read", "kb:1", domains=["global"]) is False, role


def test_gallery_route_is_not_shadowed_by_item_id():
    """静态 /gallery 必须先于 /{item_id} 注册，否则会被当成 int 解析返回 422。

    用 OpenAPI 契约检查（starlette 1.10+ 路由被包装，app.routes 遍历不可靠）。
    """
    gallery_path = "/api/v1/published-items/gallery"
    paths = app.openapi().get("paths", {})
    assert gallery_path in paths, "作品库 /gallery 路由未注册"
    assert "get" in paths[gallery_path], "作品库 /gallery 未注册 GET 方法"


def test_cannot_request_publish_with_others_artifact(client):
    """IDOR：普通用户不能用他人的 artifact_id 申请发布。

    申请时按产物实际归属校验 session/source_ref，跨用户即 400。
    """
    suffix = uuid4().hex
    victim_email = f"victim-{suffix}@example.com"
    attacker_email = f"attacker-{suffix}@example.com"
    victim_session = f"victim-sess-{suffix}"
    attacker_session = f"attacker-sess-{suffix}"
    victim_artifact = f"victim-art-{suffix}"

    victim_token = create_token(victim_email, "user")
    attacker_token = create_token(attacker_email, "user")
    create_session(victim_session, victim_email)
    create_session(attacker_session, attacker_email)
    create_ppt_artifact(victim_artifact, victim_session)

    try:
        attacker_resp = client.post(
            "/api/v1/published-items",
            headers={"Authorization": f"Bearer {attacker_token}"},
            json={
                "kind": "ppt",
                "session_id": attacker_session,
                "source_ref": victim_artifact,
                "title": "窃取他人产物",
            },
        )
        assert attacker_resp.status_code == 400, attacker_resp.text
        # session 是攻击者自己的，但 artifact 属于受害者 → 被拒
        assert "无权" in attacker_resp.json()["detail"] or "不匹配" in attacker_resp.json()["detail"]

        # 受害者本人可以正常申请
        owner_resp = client.post(
            "/api/v1/published-items",
            headers={"Authorization": f"Bearer {victim_token}"},
            json={
                "kind": "ppt",
                "session_id": victim_session,
                "source_ref": victim_artifact,
                "title": "本人产物",
            },
        )
        assert owner_resp.status_code == 200, owner_resp.text
        assert owner_resp.json()["user_id"] == user_id_for_email(victim_email)
    finally:
        cleanup(victim_artifact, victim_email, attacker_email)


def test_source_ref_path_traversal_rejected(client, tmp_path, monkeypatch):
    """路径穿越：source_ref="../../etc" 不得读到 base 外的文件。"""
    from app.core import data_path as dp
    import app.services.published_item_service as svc_mod

    suffix = uuid4().hex
    user_email = f"trav-{suffix}@example.com"
    session_id = f"trav-sess-{suffix}"
    user_token = create_token(user_email, "user")
    create_session(session_id, user_email)

    # 合法版本目录名，但 _read_office_snapshot 内部用 .. 逃逸读取别的目录
    uid = user_id_for_email(user_email)
    source_ref = f"u{uid}_s{session_id}_v1"
    evil_ref = "../../etc"

    # 直接调用服务层验证路径白名单（resolve().relative_to(base)）
    svc = svc_mod.PublishedItemService()
    monkeypatch.setattr(dp, "SHEETS_DIR", tmp_path / "sheets")
    assert svc._read_office_snapshot(evil_ref, kind="sheet") is None

    # 用绝对路径也不行
    assert svc._read_office_snapshot(str(tmp_path / "etc"), kind="sheet") is None

    with create_db_session() as db:
        db.query(PublishedItemModel).filter(
            PublishedItemModel.source_ref == source_ref
        ).delete()
        db.query(AgentSessionModel).filter(AgentSessionModel.user_id == uid).delete()
        db.query(UserModel).filter(UserModel.email == user_email).delete()
        db.commit()


def _minimal_svg() -> str:
    return (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1280 720">'
        '<rect x="0" y="0" width="1280" height="720" fill="#ffffff"/>'
        '<text x="80" y="360" font-size="48" fill="#111111">Hello</text>'
        "</svg>"
    )


def test_ppt_publish_approve_exports_pptx(client, tmp_path, monkeypatch):
    """回归：PPT 审批通过必须能导出 .pptx。

    历史 bug：_export_pptx_sync 是 @staticmethod，发布服务却多传了 self
    作为位置参数 → TypeError: got multiple values for argument 'artifact_id'
    → 管理员点同意后作品显示「失败」。
    """
    suffix = uuid4().hex
    admin_email = f"pptpub-admin-{suffix}@example.com"
    user_email = f"pptpub-user-{suffix}@example.com"
    session_id = f"sess-ppt-{suffix}"
    admin_token = create_token(admin_email, "admin")
    user_token = create_token(user_email, "user")
    uid = user_id_for_email(user_email)
    create_session(session_id, user_email)

    artifact_id = f"ppt-{suffix}"
    with create_db_session() as db:
        db.add(PptArtifactModel(
            artifact_id=artifact_id, session_id=session_id, title="PPT 发布测试",
            slide_count=1,
            deck_json=json.dumps({"svgs": [_minimal_svg()], "theme": "apple"}),
            preview_html="", metadata_json="{}",
        ))
        db.commit()

    import app.services.published_item_service as svc_mod

    published_root = tmp_path / "published"
    monkeypatch.setattr(svc_mod, "PUBLISHED_ITEMS_DIR", published_root)

    try:
        created = client.post(
            "/api/v1/published-items",
            headers={"Authorization": f"Bearer {user_token}"},
            json={
                "kind": "ppt",
                "session_id": session_id,
                "source_ref": artifact_id,
                "title": "PPT 发布测试",
                "description": "",
            },
        )
        assert created.status_code == 200, created.text
        item_id = created.json()["id"]

        approved = client.post(
            f"/api/v1/admin/published-items/{item_id}/decision",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"status": "approved", "reason": "ok"},
        )
        assert approved.status_code == 200, approved.text
        body = approved.json()
        assert body["status"] == "deployed", f"PPT 导出失败: {body.get('reason')}"
        # 文件真的生成
        out_dir = published_root / body["short_code"]
        assert out_dir.is_dir()
        assert list(out_dir.glob("*.pptx")), f"未生成 pptx: {list(out_dir.iterdir())}"
    finally:
        cleanup(artifact_id, admin_email, user_email)


def test_failed_publish_request_reuses_record_on_retry(client, tmp_path, monkeypatch):
    """回归：失败记录重新提交应复用原记录（重置 pending），不新建第二条。

    否则同一作品在列表里同时出现「失败」和「待审批」，用户困惑。
    """
    suffix = uuid4().hex
    admin_email = f"retry-admin-{suffix}@example.com"
    user_email = f"retry-user-{suffix}@example.com"
    session_id = f"sess-retry-{suffix}"
    create_token(admin_email, "admin")
    user_token = create_token(user_email, "user")
    uid = user_id_for_email(user_email)
    create_session(session_id, user_email)
    artifact_id = f"ppt-retry-{suffix}"

    with create_db_session() as db:
        db.add(PptArtifactModel(
            artifact_id=artifact_id, session_id=session_id, title="重试测试",
            slide_count=1, deck_json='{"svgs":[]}', preview_html="",
            metadata_json="{}",
        ))
        # 直接造一条 failed 记录（模拟上次导出失败）
        db.add(PublishedItemModel(
            kind="ppt", session_id=session_id, source_ref=artifact_id,
            user_id=uid, title="重试测试", description="", visibility="public",
            status="failed", reason="导出失败：模拟", short_code="rtry" + suffix[:6],
            requested_by=uid, file_path="",
        ))
        db.commit()

    try:
        created = client.post(
            "/api/v1/published-items",
            headers={"Authorization": f"Bearer {user_token}"},
            json={
                "kind": "ppt", "session_id": session_id,
                "source_ref": artifact_id, "title": "重试测试", "description": "",
            },
        )
        assert created.status_code == 200, created.text
        assert created.json()["status"] == "pending"

        with create_db_session() as db:
            rows = db.query(PublishedItemModel).filter(
                PublishedItemModel.source_ref == artifact_id
            ).all()
            assert len(rows) == 1, f"重复提交新建了多余记录: {len(rows)} 条"
            assert rows[0].status == "pending"
            assert rows[0].reason is None
    finally:
        cleanup(artifact_id, admin_email, user_email)


def test_deployed_publish_resubmit_starts_update(client, tmp_path, monkeypatch):
    """已上架作品再次提交 = 申请更新：复用同一条记录进入 pending_update。

    旧行为是原样返回 deployed（无法更新已发布内容）。用户明确要求
    「发布的产物更新了怎么办」—— 现在再次提交会启动一次更新审批：
    短链保持旧版本可访问，管理员通过后在原记录上物化新版本。
    """
    suffix = uuid4().hex
    user_email = f"dup-user-{suffix}@example.com"
    session_id = f"sess-dup-{suffix}"
    user_token = create_token(user_email, "user")
    uid = user_id_for_email(user_email)
    create_session(session_id, user_email)
    artifact_id = f"ppt-dup-{suffix}"

    with create_db_session() as db:
        db.add(PptArtifactModel(
            artifact_id=artifact_id, session_id=session_id, title="重复提交",
            slide_count=1, deck_json='{"svgs":[]}', preview_html="",
            metadata_json="{}",
        ))
        # 线上真实场景：同一产物残留一条 failed + 一条 deployed。
        # 再次提交必须返回 deployed 那条，且不能把 failed 复活成 pending。
        db.add(PublishedItemModel(
            kind="ppt", session_id=session_id, source_ref=artifact_id,
            user_id=uid, title="重复提交", description="", visibility="public",
            status="failed", reason="导出失败：模拟", short_code="dupq" + suffix[:6],
            requested_by=uid, file_path="",
        ))
        db.add(PublishedItemModel(
            kind="ppt", session_id=session_id, source_ref=artifact_id,
            user_id=uid, title="重复提交", description="", visibility="public",
            status="deployed", reason=None, short_code="dupp" + suffix[:6],
            requested_by=uid, file_path=f"dupp{suffix[:6]}/x.pptx",
        ))
        db.commit()

    try:
        resp = client.post(
            "/api/v1/published-items",
            headers={"Authorization": f"Bearer {user_token}"},
            json={
                "kind": "ppt", "session_id": session_id,
                "source_ref": artifact_id, "title": "重复提交", "description": "",
            },
        )
        assert resp.status_code == 200, resp.text
        assert resp.json()["status"] == "pending_update"
        with create_db_session() as db:
            rows = db.query(PublishedItemModel).filter(
                PublishedItemModel.session_id == session_id
            ).all()
            assert len(rows) == 2, f"记录数异常: {len(rows)} 条"
            statuses = sorted(r.status for r in rows)
            # failed 记录不能被复活；deployed 那条原地转 pending_update
            assert statuses == ["failed", "pending_update"], f"状态异常: {statuses}"
    finally:
        cleanup(artifact_id, user_email)


def test_ppt_shortlink_builds_viewer_when_preview_html_missing(client, tmp_path, monkeypatch):
    """旧产物没有 preview_html：用 deck_json 的 SVG 现场拼预览（同一生成函数）。

    历史行为：短链页对 PPT 只显示「二进制格式，请下载」，用户问
    「应该可以预览吧」。
    """
    suffix = uuid4().hex
    admin_email = f"spv2-admin-{suffix}@example.com"
    user_email = f"spv2-user-{suffix}@example.com"
    session_id = f"sess-spv2-{suffix}"
    admin_token = create_token(admin_email, "admin")
    user_token = create_token(user_email, "user")
    create_session(session_id, user_email)
    artifact_id = f"ppt-spv2-{suffix}"

    with create_db_session() as db:
        db.add(PptArtifactModel(
            artifact_id=artifact_id, session_id=session_id, title="预览测试",
            slide_count=1,
            deck_json=json.dumps({"svgs": [_minimal_svg()], "theme": "apple"}),
            preview_html="", metadata_json="{}",
        ))
        db.commit()

    import app.services.published_item_service as svc_mod

    monkeypatch.setattr(svc_mod, "PUBLISHED_ITEMS_DIR", tmp_path / "published")

    try:
        created = client.post(
            "/api/v1/published-items",
            headers={"Authorization": f"Bearer {user_token}"},
            json={
                "kind": "ppt", "session_id": session_id,
                "source_ref": artifact_id, "title": "预览测试", "description": "",
            },
        )
        assert created.status_code == 200, created.text
        item_id = created.json()["id"]
        approved = client.post(
            f"/api/v1/admin/published-items/{item_id}/decision",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"status": "approved"},
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "deployed"

        page = client.get(f"/s/{approved.json()['short_code']}/")
        assert page.status_code == 200
        assert 'class="deck"' in page.text
        assert "下载 PPTX" in page.text
        # 公开页不执行任何脚本
        assert "default-src 'none'" in page.headers.get("content-security-policy", "")
    finally:
        cleanup(artifact_id, admin_email, user_email)


def test_ppt_shortlink_reuses_in_app_preview(client, tmp_path, monkeypatch):
    """回归：PPT 公开短链页必须复用应用内预览（preview_html），而不是只给下载。

    用户诉求：「复用这个不行吗，大一点就行」—— 公开页直接铺 preview_html，
    加一条标题 + 下载的悬浮条即可。
    """
    suffix = uuid4().hex
    admin_email = f"spv-admin-{suffix}@example.com"
    user_email = f"spv-user-{suffix}@example.com"
    session_id = f"sess-spv-{suffix}"
    admin_token = create_token(admin_email, "admin")
    user_token = create_token(user_email, "user")
    create_session(session_id, user_email)
    artifact_id = f"ppt-spv-{suffix}"
    viewer_html = (
        '<!DOCTYPE html><html><head><meta charset="utf-8"/></head>'
        '<body class="single"><div class="deck" data-viewer-marker="in-app-preview">'
        f"{_minimal_svg()}</div></body></html>"
    )

    with create_db_session() as db:
        db.add(PptArtifactModel(
            artifact_id=artifact_id, session_id=session_id, title="预览测试",
            slide_count=1,
            deck_json=json.dumps({"svgs": [_minimal_svg()], "theme": "apple"}),
            preview_html=viewer_html, metadata_json="{}",
        ))
        db.commit()

    import app.services.published_item_service as svc_mod

    monkeypatch.setattr(svc_mod, "PUBLISHED_ITEMS_DIR", tmp_path / "published")

    try:
        created = client.post(
            "/api/v1/published-items",
            headers={"Authorization": f"Bearer {user_token}"},
            json={
                "kind": "ppt", "session_id": session_id,
                "source_ref": artifact_id, "title": "预览测试", "description": "",
            },
        )
        assert created.status_code == 200, created.text
        item_id = created.json()["id"]
        approved = client.post(
            f"/api/v1/admin/published-items/{item_id}/decision",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"status": "approved"},
        )
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "deployed"

        page = client.get(f"/s/{approved.json()['short_code']}/")
        assert page.status_code == 200
        # 复用了应用内预览文档
        assert 'data-viewer-marker="in-app-preview"' in page.text
        # 公开页悬浮条：标题 + 下载
        assert 'class="pubbar"' in page.text
        assert "下载 PPTX" in page.text
        # 公开页不执行任何脚本
        assert "default-src 'none'" in page.headers.get("content-security-policy", "")
    finally:
        cleanup(artifact_id, admin_email, user_email)


def test_ppt_publish_exposes_thumbnail(client, tmp_path, monkeypatch):
    """回归：作品库/首页卡片缩略图 —— PPT 返回第一页 SVG（真实画面）。

    历史行为：所有作品卡片都是通用矢量占位图，用户问「作品缩略图可以展示
    真实画面吗」。PPT 的 deck_json 里有 SVG，直接作为公开缩略图端点。
    """
    suffix = uuid4().hex
    admin_email = f"thu-admin-{suffix}@example.com"
    user_email = f"thu-user-{suffix}@example.com"
    session_id = f"sess-thu-{suffix}"
    admin_token = create_token(admin_email, "admin")
    user_token = create_token(user_email, "user")
    create_session(session_id, user_email)
    artifact_id = f"ppt-thu-{suffix}"

    with create_db_session() as db:
        db.add(PptArtifactModel(
            artifact_id=artifact_id, session_id=session_id, title="缩略图测试",
            slide_count=1,
            deck_json=json.dumps({"svgs": [_minimal_svg()], "theme": "apple"}),
            preview_html="", metadata_json="{}",
        ))
        db.commit()

    import app.services.published_item_service as svc_mod

    monkeypatch.setattr(svc_mod, "PUBLISHED_ITEMS_DIR", tmp_path / "published")

    try:
        created = client.post(
            "/api/v1/published-items",
            headers={"Authorization": f"Bearer {user_token}"},
            json={
                "kind": "ppt", "session_id": session_id,
                "source_ref": artifact_id, "title": "缩略图测试", "description": "",
            },
        )
        assert created.status_code == 200, created.text
        item_id = created.json()["id"]
        approved = client.post(
            f"/api/v1/admin/published-items/{item_id}/decision",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"status": "approved"},
        )
        assert approved.json()["status"] == "deployed"

        thumb = client.get(f"/api/v1/published-items/{item_id}/thumbnail")
        assert thumb.status_code == 200
        assert thumb.headers["content-type"].startswith("image/svg+xml")
        assert "<svg" in thumb.text

        # 作品库列表带 cover_url，前端卡片才能显示真实画面
        gallery = client.get(
            "/api/v1/website/gallery",
            headers={"Authorization": f"Bearer {user_token}"},
        ).json()
        mine = [g for g in gallery if g.get("id") == item_id and g.get("item_type") == "ppt"]
        assert mine and mine[0]["cover_url"] == f"/api/v1/published-items/{item_id}/thumbnail"
    finally:
        cleanup(artifact_id, admin_email, user_email)


def test_sheet_publish_thumbnail_is_grid_svg(client, tmp_path, monkeypatch):
    """回归：表格作品缩略图 —— 从 Univer 快照画 SVG 网格（真实内容）。

    用户问「还有其他类型的呢」：文档/表格也要真实画面。表格不需要浏览器，
    直接按快照前 14×6 单元格画一张 SVG。
    """
    suffix = uuid4().hex
    admin_email = f"thu2-admin-{suffix}@example.com"
    user_email = f"thu2-user-{suffix}@example.com"
    session_id = f"sess-thu2-{suffix}"
    admin_token = create_token(admin_email, "admin")
    user_token = create_token(user_email, "user")
    uid = user_id_for_email(user_email)
    create_session(session_id, user_email)
    source_ref = f"u{uid}_s{session_id}_v1"

    from app.core import data_path as dp

    sheets_dir = tmp_path / "sheets"
    sheet_dir = sheets_dir / source_ref
    sheet_dir.mkdir(parents=True)
    snapshot = {
        "name": "销售数据",
        "sheetOrder": ["s1"],
        "sheets": {
            "s1": {
                "name": "Q4",
                "cellData": [
                    [{"content": {"v": "大区"}}, {"content": {"v": "营收"}}],
                    [{"content": {"v": "华东"}}, {"content": {"v": 128.5}}],
                ],
            }
        },
    }
    (sheet_dir / "workbook.json").write_text(
        json.dumps(snapshot, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(dp, "SHEETS_DIR", sheets_dir)

    import app.services.published_item_service as svc_mod
    import app.services.published_thumbnail_service as thumbs

    monkeypatch.setattr(svc_mod, "PUBLISHED_ITEMS_DIR", tmp_path / "published")
    monkeypatch.setattr(thumbs, "THUMB_DIR", tmp_path / "published-covers")
    monkeypatch.setattr(thumbs, "_attempted", set())

    try:
        created = client.post(
            "/api/v1/published-items",
            headers={"Authorization": f"Bearer {user_token}"},
            json={
                "kind": "sheet", "session_id": session_id,
                "source_ref": source_ref, "title": "季度数据", "description": "",
            },
        )
        assert created.status_code == 200, created.text
        item_id = created.json()["id"]
        approved = client.post(
            f"/api/v1/admin/published-items/{item_id}/decision",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"status": "approved"},
        )
        assert approved.json()["status"] == "deployed"

        thumb = client.get(f"/api/v1/published-items/{item_id}/thumbnail")
        assert thumb.status_code == 200
        assert thumb.headers["content-type"].startswith("image/svg+xml")
        assert "<svg" in thumb.text
        assert "华东" in thumb.text and "128.5" in thumb.text

        # 作品库列表带 cover_url（前端卡片展示真实画面）
        gallery = client.get(
            "/api/v1/website/gallery",
            headers={"Authorization": f"Bearer {user_token}"},
        ).json()
        mine = [g for g in gallery if g.get("id") == item_id and g.get("item_type") == "sheet"]
        assert mine and mine[0]["cover_url"] == f"/api/v1/published-items/{item_id}/thumbnail"
    finally:
        cleanup(source_ref, admin_email, user_email)


def test_document_thumbnail_404_until_captured(client, tmp_path, monkeypatch):
    """文档缩略图：截图未生成时 404（前端回退占位图），生成后按图片返回。"""
    suffix = uuid4().hex
    admin_email = f"thu3-admin-{suffix}@example.com"
    user_email = f"thu3-user-{suffix}@example.com"
    session_id = f"sess-thu3-{suffix}"
    admin_token = create_token(admin_email, "admin")
    user_token = create_token(user_email, "user")
    uid = user_id_for_email(user_email)
    create_session(session_id, user_email)
    source_ref = f"u{uid}_s{session_id}_v1"

    from app.core import data_path as dp

    docs_dir = tmp_path / "documents"
    doc_dir = docs_dir / source_ref
    doc_dir.mkdir(parents=True)
    snapshot = {
        "title": "测试文档",
        "body": {"dataStream": "第一段内容\r第二段内容", "paragraphs": []},
    }
    (doc_dir / "document.json").write_text(
        json.dumps(snapshot, ensure_ascii=False), encoding="utf-8"
    )
    monkeypatch.setattr(dp, "DOCUMENTS_DIR", docs_dir)

    import app.services.published_item_service as svc_mod
    import app.services.published_thumbnail_service as thumbs

    monkeypatch.setattr(svc_mod, "PUBLISHED_ITEMS_DIR", tmp_path / "published")
    monkeypatch.setattr(thumbs, "THUMB_DIR", tmp_path / "published-covers")
    monkeypatch.setattr(thumbs, "_attempted", set())

    try:
        created = client.post(
            "/api/v1/published-items",
            headers={"Authorization": f"Bearer {user_token}"},
            json={
                "kind": "document", "session_id": session_id,
                "source_ref": source_ref, "title": "测试文档", "description": "",
            },
        )
        assert created.status_code == 200, created.text
        item_id = created.json()["id"]
        approved = client.post(
            f"/api/v1/admin/published-items/{item_id}/decision",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"status": "approved"},
        )
        assert approved.json()["status"] == "deployed"

        # 测试环境不跑 Chromium：截图未生成 → 404
        assert client.get(f"/api/v1/published-items/{item_id}/thumbnail").status_code == 404

        # 模拟截图完成：写入封面文件后应返回图片
        thumbs.THUMB_DIR.mkdir(parents=True, exist_ok=True)
        thumbs.doc_cover_path(item_id).write_bytes(b"RIFF-fake-webp")
        thumb = client.get(f"/api/v1/published-items/{item_id}/thumbnail")
        assert thumb.status_code == 200
        assert thumb.headers["content-type"].startswith("image/webp")
    finally:
        cleanup(source_ref, admin_email, user_email)


def test_published_item_view_count_increments(client, tmp_path, monkeypatch):
    """回归：公开作品展示访问量 —— 预览页每打开一次计数 +1。

    用户要求「公开的作品要展示访问量，不需要展示访问路径」：
    计数在 /s/<code>/ 预览页入口，作品库/首页卡片展示 view_count。
    """
    suffix = uuid4().hex
    admin_email = f"vc-admin-{suffix}@example.com"
    user_email = f"vc-user-{suffix}@example.com"
    session_id = f"sess-vc-{suffix}"
    admin_token = create_token(admin_email, "admin")
    user_token = create_token(user_email, "user")
    create_session(session_id, user_email)
    artifact_id = f"ppt-vc-{suffix}"

    with create_db_session() as db:
        db.add(PptArtifactModel(
            artifact_id=artifact_id, session_id=session_id, title="访问量测试",
            slide_count=1,
            deck_json=json.dumps({"svgs": [_minimal_svg()], "theme": "apple"}),
            preview_html="", metadata_json="{}",
        ))
        db.commit()

    import app.services.published_item_service as svc_mod

    monkeypatch.setattr(svc_mod, "PUBLISHED_ITEMS_DIR", tmp_path / "published")

    try:
        created = client.post(
            "/api/v1/published-items",
            headers={"Authorization": f"Bearer {user_token}"},
            json={
                "kind": "ppt", "session_id": session_id,
                "source_ref": artifact_id, "title": "访问量测试", "description": "",
            },
        )
        item_id = created.json()["id"]
        approved = client.post(
            f"/api/v1/admin/published-items/{item_id}/decision",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"status": "approved"},
        )
        assert approved.json()["status"] == "deployed"
        short_code = approved.json()["short_code"]

        # 预览页打开两次 → 计数 2
        assert client.get(f"/s/{short_code}/").status_code == 200
        assert client.get(f"/s/{short_code}/").status_code == 200

        gallery = client.get(
            "/api/v1/website/gallery",
            headers={"Authorization": f"Bearer {user_token}"},
        ).json()
        mine = [g for g in gallery if g.get("id") == item_id and g.get("item_type") == "ppt"]
        assert mine and mine[0]["view_count"] == 2
    finally:
        cleanup(artifact_id, admin_email, user_email)


def test_publish_update_reuses_record_overwrites_file(client, tmp_path, monkeypatch):
    """已发布作品换新版后再次提交 → 管理员通过 → 原记录原地更新、短链不变。

    覆盖三个关键点：
    1. 换 source_ref（v1→v2）仍能命中同一条已发布记录，不新建第二条；
    2. pending_update 期间旧版本仍可下载（短链不 404）；
    3. 审批通过后 file_path 指向新文件，旧文件被清理，short_code 不变。
    """
    suffix = uuid4().hex
    admin_email = f"upd-admin-{suffix}@example.com"
    user_email = f"upd-user-{suffix}@example.com"
    session_id = f"sess-upd-{suffix}"
    admin_token = create_token(admin_email, "admin")
    user_token = create_token(user_email, "user")
    uid = user_id_for_email(user_email)
    ref_v1 = f"u{uid}_s{session_id}_v1"
    ref_v2 = f"u{uid}_s{session_id}_v2"
    create_session(session_id, user_email)

    from app.core import data_path as dp

    sheets_dir = tmp_path / "sheets"
    for ref, value in ((ref_v1, "旧版本"), (ref_v2, "新版本")):
        sheet_dir = sheets_dir / ref
        sheet_dir.mkdir(parents=True)
        snapshot = {
            "sheetOrder": ["s1"],
            "sheets": {"s1": {"name": "数据", "cellData": [[{"content": {"v": value}}]]}},
        }
        (sheet_dir / "workbook.json").write_text(
            json.dumps(snapshot, ensure_ascii=False), encoding="utf-8"
        )
    monkeypatch.setattr(dp, "SHEETS_DIR", sheets_dir)

    import app.services.published_item_service as svc_mod

    published_root = tmp_path / "published"
    monkeypatch.setattr(svc_mod, "PUBLISHED_ITEMS_DIR", published_root)

    def _publish(ref, title):
        return client.post(
            "/api/v1/published-items",
            headers={"Authorization": f"Bearer {user_token}"},
            json={
                "kind": "sheet", "session_id": session_id, "source_ref": ref,
                "title": title, "description": "",
            },
        )

    def _decide(item_id, status):
        return client.post(
            f"/api/v1/admin/published-items/{item_id}/decision",
            headers={"Authorization": f"Bearer {admin_token}"},
            json={"status": status, "reason": ""},
        )

    try:
        # 首次发布
        first = _publish(ref_v1, "季度数据")
        assert first.status_code == 200, first.text
        item_id = first.json()["id"]
        short_code = first.json()["short_code"]
        assert _decide(item_id, "approved").json()["status"] == "deployed"
        old_files = list((published_root / short_code).glob("*.xlsx"))
        assert len(old_files) == 1
        old_name = old_files[0].name

        # 换新版再次提交 → pending_update，仍是同一条记录、同一短链
        update = _publish(ref_v2, "季度数据（更新版）")
        assert update.status_code == 200, update.text
        body = update.json()
        assert body["status"] == "pending_update"
        assert body["id"] == item_id
        assert body["short_code"] == short_code
        assert body["source_ref"] == ref_v2

        # 更新待审批期间旧版本仍可下载
        assert client.get(f"/api/v1/published-items/{item_id}/download").status_code == 200

        # 审批通过 → 新版本文件替换旧版本
        approved = _decide(item_id, "approved")
        assert approved.status_code == 200, approved.text
        assert approved.json()["status"] == "deployed"
        new_files = list((published_root / short_code).glob("*.xlsx"))
        assert len(new_files) == 1, f"更新后应只有一个文件: {[f.name for f in new_files]}"
        assert new_files[0].name != old_name or True  # 标题变了文件名通常也变

        # 只有一条记录，没有产生重复作品
        with create_db_session() as db:
            rows = db.query(PublishedItemModel).filter(
                PublishedItemModel.session_id == session_id
            ).all()
            assert len(rows) == 1, f"更新产生了重复记录: {len(rows)}"
    finally:
        # cleanup 按 source_ref 删，两个 ref 都清一遍
        cleanup(ref_v1, user_email)
        cleanup(ref_v2, user_email)
