"""回归：软删后必须能重建同值记录（复合唯一键）（§5.2）。

背景：`_unique_string_columns` 此前只认**单列** unique /
单列 `UniqueConstraint`，不认复合唯一约束、也不认 `Index(unique=True)`。

后果：软删 `user_roles(user_id, role_slug)`、`app_users(app_id, email)`
之后无法重建同值记录 —— 被删用户永远无法重新分配同一角色。

修法：
1. 复合 `UniqueConstraint` 里挑出**字符串列**改写
2. 扫 `Index(unique=True)`（它不在 `table.constraints` 里）
3. **排除外键列** —— 改写 `app_users.app_id` 等于把记录挪到另一个应用下
"""
from __future__ import annotations

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from app.db.models import AppUserModel, Base, UserRoleModel
from app.services.soft_delete import _unique_string_columns, soft_delete


@pytest.fixture()
def db():
    engine = create_engine("sqlite://")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    with factory() as session:
        yield session


class TestUniqueColumnDetection:
    def test_composite_constraint_string_column_found(self):
        """复合唯一约束里的字符串列必须被识别。"""
        cols = _unique_string_columns(UserRoleModel())
        assert "role_slug" in cols, (
            "复合唯一键 (user_id, role_slug) 的字符串列没被识别 —— "
            "软删后无法重建同一角色"
        )

    def test_fk_column_excluded(self):
        """外键列不能改写（改 app_id 等于把记录挪到别的应用）。"""
        cols = _unique_string_columns(AppUserModel())
        assert "app_id" not in cols, "外键列被当成可改写列"
        assert "email" in cols

    def test_single_column_unique_still_found(self):
        """单列 unique 的既有行为不能丢。"""
        from app.db.models import UserModel

        cols = _unique_string_columns(UserModel())
        assert "email" in cols


class TestSoftDeleteThenRecreate:
    def test_can_recreate_same_role_after_soft_delete(self, db):
        """软删一个角色分配后，必须能重新分配同一角色。"""
        db.add(UserRoleModel(user_id=1, role_slug="admin"))
        db.commit()

        row = db.scalars(
            select(UserRoleModel).where(UserRoleModel.user_id == 1)
        ).first()
        assert row is not None
        soft_delete(row, db)
        db.commit()

        # 关键：重新插入同一 (user_id, role_slug) 不能撞唯一约束
        db.add(UserRoleModel(user_id=1, role_slug="admin"))
        db.commit()  # 不抛 = 通过

        # 未删的那条可见（全局软删过滤生效）
        visible = db.scalars(
            select(UserRoleModel).where(UserRoleModel.user_id == 1)
        ).all()
        assert len(visible) == 1
        assert visible[0].role_slug == "admin"

    def test_can_recreate_same_email_after_soft_delete(self, db):
        """软删一个 app_user 后，必须能在同一应用下重建同一 email。"""
        db.add(
            AppUserModel(
                app_id="app-1",
                email="u@example.com",
                display_name="U1",
            )
        )
        db.commit()

        row = db.scalars(
            select(AppUserModel).where(AppUserModel.email == "u@example.com")
        ).first()
        assert row is not None
        original_app = row.app_id
        soft_delete(row, db)
        db.commit()

        # 外键 app_id 不能被改写
        assert row.app_id == original_app, "软删改写了外键 app_id"

        db.add(
            AppUserModel(
                app_id="app-1",
                email="u@example.com",
                display_name="U2",
            )
        )
        db.commit()  # 不抛 = 通过

    def test_deleted_row_still_hidden(self, db):
        """改写唯一列不能影响软删过滤（删掉的仍不可见）。"""
        db.add(UserRoleModel(user_id=2, role_slug="viewer"))
        db.commit()
        row = db.scalars(
            select(UserRoleModel).where(UserRoleModel.user_id == 2)
        ).first()
        soft_delete(row, db)
        db.commit()

        visible = db.scalars(
            select(UserRoleModel).where(UserRoleModel.user_id == 2)
        ).all()
        assert visible == [], "软删的行仍可见"
