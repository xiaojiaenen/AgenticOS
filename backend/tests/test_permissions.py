"""M6-C 企业权限体系测试。

覆盖设计稿第四节的权限矩阵：

- admin / user × kb read/write/delete
- 策略 CRUD 与角色绑定（管理端点 + service）
- 知识库行级过滤（``require_kb_access`` / ``filter_readable_kb_ids``）
- OIDC claims → 本地用户 upsert（纯函数）

> 部门（departments）与 dept_admin 角色已下线，相关用例随功能一并删除。
- 一次性迁移脚本 ``scripts/migrate_roles_to_policies.py`` 的幂等性

隔离约定
--------
``permission_service`` 是进程内单例（缓存 casbin_rule），每个用例前后都
:func:`_reset_permission_state` 重置，否则策略会跨用例渗透。
"""

from __future__ import annotations

import sys
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi import Depends
from fastapi.testclient import TestClient
from sqlalchemy import delete, select

from app.core.config import get_settings
from app.core.security import create_access_token, hash_password
from app.db.models import (
    AuditLogModel,
    CasbinRuleModel,
    KnowledgeBaseModel,
    RoleModel,
    UserModel,
)
from app.db.session import create_db_session
from app.main import app
from app.services.permission_service import (
    GLOBAL_DOMAIN,
    ensure_default_policies,
    get_permission_service,
    reset_permission_service,
    subject_for_user,
)
from app.services.permission_service import assign_default_role_for_user as assign_default_role

client = TestClient(app)


# ---------------------------------------------------------------------------
# fixtures / helpers
# ---------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _clean_permission_state():
    """每个用例前后清空策略表与审计表，并重置 enforcer 单例。

    清空后立刻重新种下内置策略 —— 否则新 enforcer 加载到的是空策略集，
    **靠角色 + 内置 p 规则**放行的判定会假阴性。
    """
    reset_permission_service()
    with create_db_session() as db:
        db.execute(delete(CasbinRuleModel))
        db.execute(delete(AuditLogModel))
        db.commit()
    ensure_default_policies()
    yield
    reset_permission_service()
    with create_db_session() as db:
        db.execute(delete(CasbinRuleModel))
        db.execute(delete(AuditLogModel))
        db.execute(delete(RoleModel).where(RoleModel.is_builtin.is_(False)))
        db.commit()
    ensure_default_policies()


def _create_user(email: str, *, role: str = "user") -> tuple[int, str]:
    with create_db_session() as db:
        user = UserModel(
            email=email,
            name=email.split("@", 1)[0],
            password_hash=hash_password("password-123"),
            role=role,
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user.id, user.email


def _token_for(user_id: int, email: str, role: str = "user") -> str:
    settings = get_settings()
    return create_access_token(
        {"sub": str(user_id), "email": email, "role": role},
        secret=settings.auth_secret_key,
        expires_in_seconds=settings.auth_token_expire_minutes * 60,
    )


def _auth(user_id: int, email: str, role: str = "user") -> dict[str, str]:
    return {"Authorization": f"Bearer {_token_for(user_id, email, role)}"}


def _create_kb(owner_id: int, *, slug: str, visibility: str = "public", team_id: int | None = None) -> int:
    # team_id 参数保留是为了兼容旧测试的调用签名；team 共享已下线，不再写入模型。
    with create_db_session() as db:
        kb = KnowledgeBaseModel(
            name=slug,
            slug=slug,
            description="",
            purpose="",
            scope="org",
            owner_id=owner_id,
            visibility=visibility,
        )
        db.add(kb)
        db.commit()
        db.refresh(kb)
        return kb.id


# ---------------------------------------------------------------------------
# 权限矩阵
# ---------------------------------------------------------------------------


def test_admin_has_full_access_to_every_resource() -> None:
    admin_id, _ = _create_user(f"perm-admin-{uuid4().hex}@example.com", role="admin")
    with create_db_session() as db:
        user = db.get(UserModel, admin_id)
        service = get_permission_service()
        for act in ("read", "write", "delete"):
            assert service.enforce_for_user(user, act, "kb", 999) is True
            assert service.enforce_for_user(user, act, "user", 12345) is True


def test_plain_user_has_no_kb_access_until_granted() -> None:
    carol_id, _ = _create_user(f"perm-carol-{uuid4().hex}@example.com")
    with create_db_session() as db:
        carol = db.get(UserModel, carol_id)
        service = get_permission_service()
        assert service.enforce_for_user(carol, "read", "kb", 3) is False
        service.add_policy(subject_for_user(carol), "*", "kb:3", "write")
        assert service.enforce_for_user(carol, "write", "kb", 3) is True
        # 直接授权只覆盖被授权的那个资源
        assert service.enforce_for_user(carol, "write", "kb", 4) is False
        assert service.enforce_for_user(carol, "read", "kb", 3) is False


def test_self_resource_access_without_any_policy() -> None:
    """设计稿「user 自身资源」：不需要任何策略就能访问自己的 user 资源。"""
    dave_id, _ = _create_user(f"perm-dave-{uuid4().hex}@example.com")
    with create_db_session() as db:
        dave = db.get(UserModel, dave_id)
        service = get_permission_service()
        assert service.enforce_for_user(dave, "read", "user", dave_id) is True
        assert service.enforce_for_user(dave, "read", "user", dave_id + 1) is False


def test_default_policies_are_idempotent() -> None:
    ensure_default_policies()
    first = get_permission_service().get_policy()
    ensure_default_policies()
    assert get_permission_service().get_policy() == first

    # admin 全权 + 每个「默认收紧」功能的 admin 锚点（锚点让该功能处于
    # 「已配置」状态，从而对普通用户默认拒绝；普通用户其余资源靠
    # self-access 快捷判定，不需要逐条策略）
    from app.services.permission_service import DEFAULT_RESTRICTED_FEATURES

    assert len(first) == 1 + len(DEFAULT_RESTRICTED_FEATURES)
    assert ["admin", "*", "*", "*"] in first


def test_policy_changes_persist_across_reload() -> None:
    erin_id, _ = _create_user(f"perm-erin-{uuid4().hex}@example.com")
    get_permission_service().add_policy(f"user:{erin_id}", "*", "kb:42", "read")
    get_permission_service().reload()
    with create_db_session() as db:
        assert get_permission_service().enforce_for_user(db.get(UserModel, erin_id), "read", "kb", 42) is True


def test_migrate_roles_to_policies_is_idempotent() -> None:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    try:
        from migrate_roles_to_policies import migrate
    finally:
        sys.path.pop(0)

    admin_id, _ = _create_user(f"perm-mig-admin-{uuid4().hex}@example.com", role="admin")
    plain_id, _ = _create_user(f"perm-mig-user-{uuid4().hex}@example.com", role="user")

    first = migrate(prune=False)
    grouping_after_first = get_permission_service().get_grouping_policy()
    second = migrate(prune=False)
    assert get_permission_service().get_grouping_policy() == grouping_after_first
    assert first["linked"] == second["linked"] >= 2
    assert first["admins"] >= 1

    with create_db_session() as db:
        service = get_permission_service()
        assert "admin" in service.get_roles_for_user(f"user:{admin_id}", "*")
        assert "user" in service.get_roles_for_user(f"user:{plain_id}", GLOBAL_DOMAIN)


# ---------------------------------------------------------------------------
# 知识库行级过滤
# ---------------------------------------------------------------------------


def test_require_kb_access_enforces_row_level_rules() -> None:
    from app.api.deps import require_kb_access
    from fastapi import HTTPException

    owner_id, _ = _create_user(f"perm-kb-owner-{uuid4().hex}@example.com")
    stranger_id, _ = _create_user(f"perm-kb-stranger-{uuid4().hex}@example.com")
    public_kb = _create_kb(owner_id, slug=f"public-{uuid4().hex}")
    private_kb = _create_kb(owner_id, slug=f"private-{uuid4().hex}", visibility="private")

    with create_db_session() as db:
        owner = db.get(UserModel, owner_id)
        stranger = db.get(UserModel, stranger_id)

        # private 库：只有 owner/admin（Casbin 无授权时靠 owner 身份放行）
        assert require_kb_access(db, owner, private_kb, "write").id == private_kb
        with pytest.raises(HTTPException) as exc:
            require_kb_access(db, stranger, private_kb, "read")
        assert exc.value.status_code == 403

        # 写权限：public 库可见但不可写
        assert require_kb_access(db, stranger, public_kb, "read").id == public_kb
        with pytest.raises(HTTPException):
            require_kb_access(db, stranger, public_kb, "write")

        # 直接授权后 stranger 可写
        get_permission_service().add_policy(subject_for_user(stranger), "*", f"kb:{public_kb}", "write")
        assert require_kb_access(db, stranger, public_kb, "write").id == public_kb


def test_filter_readable_kb_ids_row_level() -> None:
    from app.api.deps import filter_readable_kb_ids

    owner_id, _ = _create_user(f"perm-filter-owner-{uuid4().hex}@example.com")
    stranger_id, _ = _create_user(f"perm-filter-other-{uuid4().hex}@example.com")
    public_kb = _create_kb(owner_id, slug=f"f-pub-{uuid4().hex}")
    private_kb = _create_kb(owner_id, slug=f"f-priv-{uuid4().hex}", visibility="private")

    with create_db_session() as db:
        stranger = db.get(UserModel, stranger_id)
        readable = filter_readable_kb_ids(db, stranger, [public_kb, private_kb])
        assert readable == {public_kb}


def test_knowledge_base_endpoints_enforce_permissions() -> None:
    owner_id, owner_email = _create_user(f"perm-ep-owner-{uuid4().hex}@example.com", role="admin")
    stranger_id, stranger_email = _create_user(f"perm-ep-other-{uuid4().hex}@example.com")
    private_kb = _create_kb(owner_id, slug=f"ep-priv-{uuid4().hex}", visibility="private")

    admin_headers = _auth(owner_id, owner_email, "admin")
    user_headers = _auth(stranger_id, stranger_email)

    # 列表只回可见的库
    listing = client.get("/api/v1/knowledge/bases", headers=user_headers)
    assert listing.status_code == 200
    assert private_kb not in [item["id"] for item in listing.json()]

    # 直接访问 private 库 -> 403
    assert client.get(f"/api/v1/knowledge/bases/{private_kb}", headers=user_headers).status_code == 403

    # 写操作 -> 403
    assert (
        client.patch(
            f"/api/v1/knowledge/bases/{private_kb}", headers=user_headers, json={"name": "hacked"}
        ).status_code
        == 403
    )

    # admin 全权
    assert client.get(f"/api/v1/knowledge/bases/{private_kb}", headers=admin_headers).status_code == 200

    # 授权后放行
    with create_db_session() as db:
        get_permission_service().add_policy(f"user:{stranger_id}", "*", f"kb:{private_kb}", "write")
    assert (
        client.patch(
            f"/api/v1/knowledge/bases/{private_kb}", headers=user_headers, json={"name": "renamed"}
        ).status_code
        == 200
    )


# ---------------------------------------------------------------------------
# 管理端点：策略 / 角色
# ---------------------------------------------------------------------------


def test_policy_crud_endpoints() -> None:
    admin_id, admin_email = _create_user(f"perm-pol-admin-{uuid4().hex}@example.com", role="admin")
    target_id, target_email = _create_user(f"perm-pol-target-{uuid4().hex}@example.com")
    admin_headers = _auth(admin_id, admin_email, "admin")
    user_headers = _auth(target_id, target_email)

    # 非 admin 读不了策略
    assert client.get("/api/v1/permissions/policies", headers=user_headers).status_code == 403

    created = client.post(
        "/api/v1/permissions/policies",
        headers=admin_headers,
        json={"ptype": "p", "sub": f"user:{target_id}", "dom": "*", "obj": "kb:88", "act": "read"},
    )
    assert created.status_code == 201, created.text
    assert created.json()["obj"] == "kb:88"

    # 重复添加 -> 400
    assert (
        client.post(
            "/api/v1/permissions/policies",
            headers=admin_headers,
            json={"ptype": "p", "sub": f"user:{target_id}", "dom": "*", "obj": "kb:88", "act": "read"},
        ).status_code
        == 400
    )

    listing = client.get("/api/v1/permissions/policies", headers=admin_headers)
    assert listing.status_code == 200
    assert any(rule["obj"] == "kb:88" for rule in listing.json())

    removed = client.request(
        "DELETE",
        "/api/v1/permissions/policies",
        headers=admin_headers,
        json={"ptype": "p", "sub": f"user:{target_id}", "dom": "*", "obj": "kb:88", "act": "read"},
    )
    assert removed.status_code == 200
    assert (
        client.request(
            "DELETE",
            "/api/v1/permissions/policies",
            headers=admin_headers,
            json={"ptype": "p", "sub": f"user:{target_id}", "dom": "*", "obj": "kb:88", "act": "read"},
        ).status_code
        == 404
    )


def test_role_crud_and_builtin_protection() -> None:
    admin_id, admin_email = _create_user(f"perm-role-admin-{uuid4().hex}@example.com", role="admin")
    headers = _auth(admin_id, admin_email, "admin")

    # 用一个不会和内置角色冲突的 slug：auditor 现在是 5 个内置角色之一
    # （seed_builtin_roles 改从 ROLE_META 派生），不能再拿来当自定义角色创建。
    created = client.post(
        "/api/v1/roles", headers=headers, json={"name": "临时审阅", "slug": "temp_reviewer"}
    )
    assert created.status_code == 201, created.text
    role_id = created.json()["id"]

    listing = client.get("/api/v1/roles", headers=headers)
    slugs = {row["slug"] for row in listing.json()}
    # 5 个内置角色（含 auditor/operator/superadmin）现在都在 DB 里
    assert {"admin", "user", "auditor", "operator", "superadmin", "temp_reviewer"} <= slugs

    assert client.delete(f"/api/v1/roles/{role_id}", headers=headers).status_code == 200

    # 内置角色不允许删除
    builtin = next(row for row in client.get("/api/v1/roles", headers=headers).json() if row["slug"] == "admin")
    assert client.delete(f"/api/v1/roles/{builtin['id']}", headers=headers).status_code == 400


def test_grouping_policy_listing_round_trips_through_delete() -> None:
    """``g`` 列表的 obj 必须是角色名，否则读出来再删会 404。

    旧实现把这个字段写成 "-"，列表与写接口的字段语义不一致。
    """
    admin_id, admin_email = _create_user(f"perm-g-admin-{uuid4().hex}@example.com", role="admin")
    target_id, _ = _create_user(f"perm-g-target-{uuid4().hex}@example.com")
    headers = _auth(admin_id, admin_email, "admin")

    created = client.post(
        "/api/v1/permissions/policies",
        headers=headers,
        json={"ptype": "g", "sub": f"user:{target_id}", "dom": "global", "obj": "user", "act": "-"},
    )
    assert created.status_code == 201, created.text

    listed = client.get("/api/v1/permissions/policies?ptype=g", headers=headers)
    assert listed.status_code == 200
    rule = next(r for r in listed.json() if r["sub"] == f"user:{target_id}")
    assert rule["obj"] == "user"
    assert rule["dom"] == "global"

    # 用列表里拿到的字段原样回传即可删除
    removed = client.request("DELETE", "/api/v1/permissions/policies", headers=headers, json=rule)
    assert removed.status_code == 200, removed.text


def test_department_endpoints_are_gone() -> None:
    """部门整体下线后的回归守护：端点必须 404，不能悄悄复活。

    部门码被重新加回来时，最容易出现的是「界面没了、接口还在」——
    那样等于留了一个没人维护的越权面。
    """
    admin_id, admin_email = _create_user(f"perm-gone-{uuid4().hex}@example.com", role="admin")
    headers = _auth(admin_id, admin_email, "admin")

    for method, path in (
        ("GET", "/api/v1/departments"),
        ("GET", "/api/v1/departments/tree"),
        ("POST", "/api/v1/departments"),
        ("POST", "/api/v1/departments/ldap-sync"),
    ):
        response = client.request(method, path, headers=headers, json={} if method == "POST" else None)
        assert response.status_code == 404, f"{method} {path} -> {response.status_code}"


def test_new_user_gets_default_role_assignment() -> None:
    admin_id, admin_email = _create_user(f"perm-def-admin-{uuid4().hex}@example.com", role="admin")
    email = f"perm-def-new-{uuid4().hex}@example.com"
    response = client.post(
        "/api/v1/users",
        headers=_auth(admin_id, admin_email, "admin"),
        json={"email": email, "name": "New", "password": "password-123", "role": "user"},
    )
    assert response.status_code == 201, response.text
    new_id = response.json()["id"]

    with create_db_session() as db:
        service = get_permission_service()
        assert "user" in service.get_roles_for_user(f"user:{new_id}", GLOBAL_DOMAIN)
    with create_db_session() as db:
        assign_default_role(db.get(UserModel, new_id))


# ---------------------------------------------------------------------------
# OIDC：claims -> upsert（纯函数）
# ---------------------------------------------------------------------------


def test_oidc_claims_variants_normalize_identically(monkeypatch) -> None:
    from app.services.oidc_service import OidcError, claims_to_profile

    settings = get_settings()
    domain = "example.com"
    # 裸工号补域依赖显式配置；测试里固定下来，不依赖环境变量
    monkeypatch.setattr(settings, "oidc_email_domain", domain)
    expected = {"name": "Zhang San", "role": "user"}
    cases = (
        ({"email": "12345@example.com", "name": "Zhang San"}, "12345@example.com"),
        ({"mail": "12345@example.com", "display_name": "Zhang San"}, "12345@example.com"),
        # 裸工号补域
        ({"preferred_username": "12345", "cn": "Zhang San"}, f"12345@{domain}"),
    )
    for claims, email in cases:
        profile = claims_to_profile(claims, settings)
        assert profile["email"] == email
        assert {k: profile[k] for k in expected} == expected

    with pytest.raises(OidcError):
        claims_to_profile({"sub": "no-email"}, settings)


def test_oidc_role_allowlist_blocks_privilege_escalation() -> None:
    from app.services.oidc_service import claims_to_profile

    settings = get_settings()
    assert claims_to_profile({"email": "a@b.com", "roles": ["root", "superuser"]}, settings)["role"] == "user"
    assert claims_to_profile({"email": "a@b.com", "role": "ADMIN"}, settings)["role"] == "admin"


def test_oidc_upsert_creates_then_updates_without_touching_password() -> None:
    from app.services.oidc_service import claims_to_profile, upsert_oidc_user

    settings = get_settings()
    email = f"oidc-{uuid4().hex}@example.com"
    profile = claims_to_profile({"email": email, "name": "First"}, settings)

    with create_db_session() as db:
        user, created = upsert_oidc_user(db, profile)
        assert created is True
        assert user.auth_source == "oidc"
        first_hash = user.password_hash
        user_id = user.id

        profile["name"] = "Second"
        user2, created2 = upsert_oidc_user(db, profile)
        assert created2 is False
        assert user2.id == user_id
        assert user2.name == "Second"
        assert user2.password_hash == first_hash


# ---------------------------------------------------------------------------
# 授权目录：策略编辑器的可选项来源
# ---------------------------------------------------------------------------


def test_permission_catalog_lists_subjects_and_resources() -> None:
    """目录接口把 Casbin 内部标识翻成人类可读的选项。

    这是「新建策略要手写 kb:12 / user:3」这个可用性问题的后端一半：
    没有它，前端只能让管理员去数据库里查主键。
    """
    admin_id, admin_email = _create_user(f"perm-cat-admin-{uuid4().hex}@example.com", role="admin")
    plain_id, plain_email = _create_user(f"perm-cat-user-{uuid4().hex}@example.com")
    admin_headers = _auth(admin_id, admin_email, "admin")

    kb_name = f"目录测试库-{uuid4().hex[:6]}"
    with create_db_session() as db:
        kb = KnowledgeBaseModel(
            name=kb_name,
            slug=f"catalog-{uuid4().hex[:8]}",
            description="用于目录接口",
            owner_id=admin_id,
            scope="org",
            visibility="public",
            settings_json="{}",
            is_active=True,
        )
        db.add(kb)
        db.commit()
        kb_id = kb.id

    # 非管理员拿不到目录（内部标识本身也是信息泄露）
    assert client.get(
        "/api/v1/permissions/catalog", headers=_auth(plain_id, plain_email)
    ).status_code == 403

    resp = client.get("/api/v1/permissions/catalog", headers=admin_headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()

    # 主体里同时有角色与用户，且都带人类可读 label
    subject_subs = {item["sub"] for item in body["subjects"]}
    assert "admin" in subject_subs
    # 目录接口只返回前 500 个用户（避免大库拖垮页面）。测试库里历史
    # 用例可能堆积大量用户，刚建的这个未必在窗口内 —— 断言「用户主体
    # 存在且带 label」即可，不绑定具体 id。
    user_subs = [item for item in body["subjects"] if item["kind"] == "user"]
    assert user_subs, "目录里应至少有一个用户主体"
    assert all(item["label"] for item in user_subs), "用户主体必须带人类可读 label"
    assert any(item["kind"] == "role" for item in body["subjects"])
    assert any(item["kind"] == "user" for item in body["subjects"])

    # 资源里包含刚建的知识库，obj 就是策略里该填的值
    resource_objs = {item["obj"] for item in body["resources"]}
    assert "*" in resource_objs
    assert f"kb:{kb_id}" in resource_objs
    kb_entry = next(item for item in body["resources"] if item["obj"] == f"kb:{kb_id}")
    # label 带「知识库：」前缀，用于在混合列表里区分实例级与功能级授权项
    assert kb_name in kb_entry["label"]
    assert kb_entry["resource_type"] == "kb"
    assert kb_entry["kind"] == "resource"

    # 功能级授权项（推荐的授权粒度）也要在目录里，且 kind 与实例级分开
    feature_objs = {item["obj"] for item in body["resources"] if item["kind"] == "feature"}
    assert "feature:build_website" in feature_objs
    assert "feature:deploy_website" in feature_objs
    assert "feature:manage_skills" in feature_objs

    # 动作与域也随目录返回，前端不用自己硬编码
    assert {"read", "write", "delete", "admin"} <= {item["value"] for item in body["actions"]}
    assert body["domain"] == GLOBAL_DOMAIN


# ---------------------------------------------------------------------------
# 功能级授权（feature:<name>）
# ---------------------------------------------------------------------------


def test_require_feature_denies_until_granted() -> None:
    """功能级授权要真的能拦人、也能放行 —— 不能只是目录里的一串选项。

    这是「权限跟功能绑定」的核心：策略写 ``p, <角色>, *, feature:build_website, write``
    表示「这个角色能用构建网站功能」。用依赖工厂跑一遍完整链路：
    未授权 → 403；授权后 → 通过。
    """
    from app.api.deps import require_feature
    from app.main import app

    @app.get("/api/v1/_test/feature-build-website")
    def _probe(user: UserModel = Depends(require_feature("write", "build_website"))):
        return {"ok": True, "user": user.id}

    plain_id, plain_email = _create_user(f"perm-feat-{uuid4().hex}@example.com")
    admin_id, admin_email = _create_user(f"perm-feat-admin-{uuid4().hex}@example.com", role="admin")
    headers = _auth(plain_id, plain_email)
    admin_headers = _auth(admin_id, admin_email, "admin")

    try:
        # 未授权：普通用户被拒
        assert client.get("/api/v1/_test/feature-build-website", headers=headers).status_code == 403
        # 管理员不看策略表，直接放行
        assert client.get("/api/v1/_test/feature-build-website", headers=admin_headers).status_code == 200

        # 给普通用户建一个角色并授予功能，再挂到用户上
        with create_db_session() as db:
            role = RoleModel(name="建站员", slug=f"site_builder_{uuid4().hex[:6]}", is_active=True)
            db.add(role)
            db.commit()
            role_slug = role.slug

        service = get_permission_service()
        assert service.add_named_policy("p", role_slug, "*", "feature:build_website", "write")
        assert service.add_named_policy("g", f"user:{plain_id}", role_slug, GLOBAL_DOMAIN)
        reset_permission_service()

        assert client.get("/api/v1/_test/feature-build-website", headers=headers).status_code == 200
    finally:
        # 移除临时路由，避免污染其它用例
        app.router.routes = [
            r for r in app.router.routes
            if getattr(r, "path", "") != "/api/v1/_test/feature-build-website"
        ]


def test_can_enter_admin_excludes_own_knowledge_basic_right() -> None:
    """普通用户拥有 kb:create_own/kb:upload_own 不该被判定为可进后台。"""
    from app.services.permission_checker import can_enter_admin_by_permissions

    from app.core.permission_catalog import points_for_capability
    from app.core.roles import CAP_AGENT_USE, CAP_CONVERSATION_OWN, CAP_KNOWLEDGE_OWN

    # 纯函数级验证基础权利集合的语义：这些点全属于"用户自己的基础功能"，
    # 不应把用户判定为可进管理后台。
    basic = (
        points_for_capability(CAP_AGENT_USE)
        | points_for_capability(CAP_CONVERSATION_OWN)
        | points_for_capability(CAP_KNOWLEDGE_OWN)
    )
    assert "kb:create_own" in basic and "kb:upload_own" in basic

    with create_db_session() as db:
        # 构造一个仅持有基础权限点的角色行来验证判定（不污染全局）
        from app.db.models import RoleModel
        import uuid
        slug = "tmp-basic-" + uuid.uuid4().hex[:8]
        role = RoleModel(name="临时基础角色", slug=slug, permissions_json=__import__("json").dumps(sorted(basic)), is_builtin=False, is_active=True)
        db.add(role); db.commit()
        try:
            user = UserModel(email=f"{slug}@example.test", name="tmp", password_hash="x", role=slug, is_active=True)
            db.add(user); db.commit()
            assert can_enter_admin_by_permissions(db, user) is False
        finally:
            db.delete(user); db.delete(role); db.commit()


def test_read_endpoints_require_permission_not_just_login():
    """回归：查询类端点必须有权限点门槛，不能只凭登录态。

    用户反馈「查询用户的都没有管控」——实测确认后端有 require_perm
    （普通用户 403），这个测试把关键读端点锁住，防止未来回退成
    get_current_user 导致越权读取用户邮箱/审计日志。
    """
    uid, email = _create_user(f"perm-read-{uuid4().hex}@example.com")
    headers = {"Authorization": f"Bearer {_token_for(uid, email)}"}
    try:
        assert client.get("/api/v1/users", headers=headers).status_code == 403
        assert client.get("/api/v1/users/1", headers=headers).status_code == 403
        assert client.get("/api/v1/audit-logs", headers=headers).status_code == 403
        assert client.get("/api/v1/admin/apps", headers=headers).status_code == 403
    finally:
        with create_db_session() as db:
            db.execute(delete(UserModel).where(UserModel.id == uid))
            db.commit()


def test_restore_defaults_requires_agent_edit_permission():
    """还原智能体出厂设置需 agent:edit/create，不能只凭登录态。"""
    uid, email = _create_user(f"perm-restore-{uuid4().hex}@example.com")
    headers = {"Authorization": f"Bearer {_token_for(uid, email)}"}
    try:
        # 普通用户没有 agent:edit/create → 403（service 层 owner 校验之前就被挡）
        resp = client.post("/api/v1/agent-profiles/1/restore-defaults", headers=headers)
        assert resp.status_code == 403
    finally:
        with create_db_session() as db:
            db.execute(delete(UserModel).where(UserModel.id == uid))
            db.commit()


def test_user_view_is_implied_by_write_permissions():
    """user:view 只读点：写权限隐含它，但反过来不成立（最小权限）。"""
    from app.core.permission_catalog import (
        expand_implied_permissions, normalize_permissions,
    )

    # 写权限隐含只读
    assert "user:view" in expand_implied_permissions({"user:edit"})
    assert "user:view" in expand_implied_permissions({"user:create"})
    assert "user:view" in expand_implied_permissions({"user:delete"})
    assert "user:view" in expand_implied_permissions({"user:role"})
    # 只读不隐含任何写权限
    implied = expand_implied_permissions({"user:view"})
    assert implied == {"user:view"}
    # 权限点已注册（fail-closed 判定认得它）
    assert "user:view" in normalize_permissions(["user:view"])


def test_custom_matrix_without_user_view_still_reads_users():
    """存量矩阵兼容：只勾了 user:edit 的自定义角色自动获得 user:view。

    没有这个展开，升级后所有存量管理员会突然看不到用户列表
    （后端查询端点已改用 user:view）。
    """
    from app.services.permission_checker import has_permission

    uid, email = _create_user(f"perm-legacy-{uuid4().hex}@example.com", role="auditor")
    try:
        with create_db_session() as db:
            user = db.get(UserModel, uid)
            # 模拟存量自定义矩阵：auditor 被手工授予 user:edit（没有 user:view）
            role = db.scalar(select(RoleModel).where(RoleModel.slug == "auditor"))
            old_json = role.permissions_json
            role.permissions_json = __import__("json").dumps(["user:edit"])
            db.commit()
            from app.services.permission_checker import clear_role_permission_cache
            clear_role_permission_cache()

            assert has_permission(db, user, "user:edit")
            assert has_permission(db, user, "user:view"), "存量 user:edit 必须隐含 user:view"

            # 还原
            role.permissions_json = old_json
            db.commit()
            clear_role_permission_cache()
    finally:
        with create_db_session() as db:
            db.execute(delete(UserModel).where(UserModel.id == uid))
            db.commit()


def test_cross_user_memory_ops_require_permission_points():
    """跨用户记忆操作不能只靠 is_admin_like 角色，必须叠加权限点。

    - 读他人记忆需 conversation:read_any（superadmin 默认有，admin 没有）
    - 跨用户删除/去重需 system:dangerous
    """
    from app.api.v1.endpoints.memory import _admin_cross_user_allowed

    admin_id, admin_email = _create_user(f"perm-mem-admin-{uuid4().hex}@example.com", role="admin")
    su_id, su_email = _create_user(f"perm-mem-su-{uuid4().hex}@example.com", role="superadmin")
    try:
        with create_db_session() as db:
            admin = db.get(UserModel, admin_id)
            su = db.get(UserModel, su_id)
            # admin 默认没有这两个高危点 → 不能跨用户
            assert not _admin_cross_user_allowed(admin, "conversation:read_any")
            assert not _admin_cross_user_allowed(admin, "system:dangerous")
            # superadmin 默认有 → 可以
            assert _admin_cross_user_allowed(su, "conversation:read_any")
            assert _admin_cross_user_allowed(su, "system:dangerous")
    finally:
        with create_db_session() as db:
            db.execute(delete(UserModel).where(UserModel.id.in_([admin_id, su_id])))
            db.commit()


def test_developer_role_capabilities():
    """开发者角色：普通用户 + API Key 管理 + 只读审计；不碰用户/提供商/高危。"""
    from app.core.permission_catalog import default_permissions_for_role
    from app.core.roles import capabilities_for, normalize_role

    assert normalize_role("developer") == "developer"
    caps = capabilities_for("developer")
    perms = default_permissions_for_role("developer")
    # 自建智能体是 agent:create 权限点（由 agent:use capability 组展开）
    assert "agent:create" in perms, "普通用户就能自建智能体，开发者也要有"
    assert "apikey:manage" in caps and "apikey:manage" in perms, "开发者能新建/管理 API Key"
    assert "audit:view" in caps, "开发者能看用量审计日志"
    assert "user:manage" not in caps, "开发者不能管用户"
    assert "provider:manage" not in caps, "开发者不能碰提供商密钥"
    assert "system:dangerous" not in caps, "开发者不能做高危操作"


def test_website_profile_admin_only():
    """网站工程师只给管理员：audience_mode=none + 非管理员不可用。"""
    from app.core.roles import is_admin_like

    admin_id, admin_email = _create_user(f"perm-web-admin-{uuid4().hex}@example.com", role="admin")
    dev_id, dev_email = _create_user(f"perm-web-dev-{uuid4().hex}@example.com", role="developer")
    try:
        with create_db_session() as db:
            from app.db.models import AgentProfileModel
            from app.services.agent_profile_service import AgentProfileService

            svc = AgentProfileService()
            svc.ensure_defaults(db)
            website = db.scalar(select(AgentProfileModel).where(AgentProfileModel.slug == "website"))
            assert website is not None
            assert (website.audience_mode or "") == "none", "网站工程师应仅管理员可用"

            admin = db.get(UserModel, admin_id)
            dev = db.get(UserModel, dev_id)
            assert is_admin_like(admin.role)
            assert svc._is_profile_available_to_user(db, website, admin) is True
            assert svc._is_profile_available_to_user(db, website, dev) is False
    finally:
        with create_db_session() as db:
            db.execute(delete(UserModel).where(UserModel.id.in_([admin_id, dev_id])))
            db.commit()


def test_developer_only_sees_own_data():
    """开发者最小权限：无用户行为分析/回归评测/全量追踪/审计日志。"""
    from app.core.permission_catalog import default_permissions_for_role

    perms = default_permissions_for_role("developer")
    assert "apikey:manage" in perms
    assert "audit:stats" not in perms, "开发者不能看用户行为分析"
    assert "audit:metrics" not in perms, "开发者不能看回归测评"
    assert "audit:logs" not in perms, "开发者不能看全站审计日志"
    assert "conversation:view_own" in perms, "开发者能看自己的运行追踪"
