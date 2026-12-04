"""审计字段契约（2026-12-04 拆分后的新契约）。

## 历史

迁移 0037 给**所有表**铺了 6 个审计列，`AuditColumnsMixin` 挂在 `Base` 上。
这里曾锁「63 张表全部有 6 列」。

## 为什么改

实测（**这次统计做对了**，覆盖三种形态）：
1. 属性访问 `.created_by`
2. 构造参数 `created_by=...`
3. **类体声明** `created_by: Mapped[...] = mapped_column(...)` —— 19 个模型

结论：只有 **11 个模型**真正需要软删/操作者列（回收站 8 个 + 软删业务实体），
其余 **52 张表**从不软删、从不记录操作者。

## 第一次尝试为什么失败（记录以免重犯）

只搜了「属性访问」，得出"57 个模型不用"，拆分后 50 个测试报
`no column named created_by` —— 因为 19 个模型**自己声明了**审计列，
`Base` 不再提供后 schema 与模型不一致。

## 现在的契约

- **时间戳全表必须有**（排序/统计/审计到处在用）
- **软删列只有 11 个业务实体有**，清单见 `REQUIRED_SOFT_DELETE_MODELS`
- 一旦有 `deleted_at` 就必须可空 + 带索引
- `Base` 不能再带软删列
"""
from __future__ import annotations

from app.db.models import AuditColumnsMixin, Base, TimestampMixin

#: 时间戳：全表必须有
TIMESTAMP_COLUMNS = {"created_at", "updated_at"}

#: 软删/操作者：只有业务实体需要
SOFT_DELETE_COLUMNS = {"created_by", "updated_by", "deleted_at", "deleted_by"}

#: **必须**带软删列的模型。
#:
#: 少一个 → 该表的"删除"变成硬删，或回收站里看不到它。
#: 与迁移 `0045_rebuild_audit_columns.py` 的 `KEEP_TABLES` 一一对应。
REQUIRED_SOFT_DELETE_MODELS = {
    # 回收站覆盖（app/api/v1/endpoints/recycle_bin.py）
    "UserModel",
    "ApiKeyModel",
    "AgentProfileModel",
    "ExternalSystemModel",
    "KnowledgeBaseModel",
    "MCPServerModel",
    "SkillModel",
    "AnnouncementModel",
    # 软删业务实体
    "MemoryModel",
    "UserRoleModel",
    "EvalDatasetModel",
}


def _mapper(name: str):
    for m in Base.registry.mappers:
        if m.class_.__name__ == name:
            return m
    return None


class TestTimestampsEverywhere:
    def test_every_table_has_timestamps(self):
        missing = []
        for table_name, table in Base.metadata.tables.items():
            cols = {c.name for c in table.columns}
            absent = TIMESTAMP_COLUMNS - cols
            if absent:
                missing.append(f"{table_name}: {sorted(absent)}")
        assert not missing, f"以下表缺时间戳列: {missing}"

    def test_base_is_timestamp_mixin(self):
        assert issubclass(Base, TimestampMixin)


class TestSoftDeleteModels:
    def test_required_models_have_columns(self):
        missing = []
        for name in sorted(REQUIRED_SOFT_DELETE_MODELS):
            m = _mapper(name)
            assert m is not None, f"{name} 不存在"
            present = {c.key for c in m.columns}
            absent = SOFT_DELETE_COLUMNS - present
            if absent:
                missing.append(f"{name}: {sorted(absent)}")
        assert not missing, f"以下模型缺软删列: {missing}"

    def test_required_models_inherit_mixin(self):
        for name in sorted(REQUIRED_SOFT_DELETE_MODELS):
            m = _mapper(name)
            assert issubclass(m.class_, AuditColumnsMixin), (
                f"{name} 未继承 AuditColumnsMixin"
            )

    def test_exact_count(self):
        """有 `deleted_at` 的模型必须恰好是这 11 个。

        **注意**：另有 3 个模型（`AgentProfileVersionModel` / `EvalRunModel` /
        `LlmProviderModel`）**自己声明了 `created_by`** 但不声明 `deleted_at`
        —— 它们不软删，只是记录操作者。那 3 个不在本断言范围内
        （本断言只看 `deleted_at`），但它们必须在迁移的 `KEEP_TABLES` 里，
        否则 `created_by` 会被误删。
        """
        actual = {
            m.class_.__name__
            for m in Base.registry.mappers
            if "deleted_at" in {c.key for c in m.columns}
        }
        assert actual == REQUIRED_SOFT_DELETE_MODELS, (
            f"多余: {sorted(actual - REQUIRED_SOFT_DELETE_MODELS)}；"
            f"缺失: {sorted(REQUIRED_SOFT_DELETE_MODELS - actual)}"
        )

    def test_self_declared_actor_columns_preserved(self):
        """自己声明 `created_by` 的模型必须在迁移保留清单里。

        这条防止「删列删到模型还在用的列」—— 那会让运行时报
        `table X has no column named created_by`（上次拆分就栽在这）。
        """
        import importlib.util

        spec = importlib.util.spec_from_file_location(
            "mig45", "alembic/versions/0045_rebuild_audit_columns.py"
        )
        mig = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mig)

        # 自己声明 created_by 但不继承 AuditColumnsMixin 的模型
        self_declaring = set()
        for m in Base.registry.mappers:
            cols = {c.key for c in m.columns}
            if "created_by" not in cols:
                continue
            if issubclass(m.class_, AuditColumnsMixin):
                continue  # 继承 mixin 的已在 REQUIRED 里
            self_declaring.add(m.class_.__tablename__)

        missing = self_declaring - mig.KEEP_TABLES
        assert not missing, (
            f"以下表自己声明了 created_by 但不在迁移保留清单里：{sorted(missing)}"
        )


class TestSoftDeleteShape:
    def test_deleted_at_nullable_and_indexed(self):
        for table_name, table in Base.metadata.tables.items():
            if "deleted_at" not in table.columns:
                continue
            col = table.columns["deleted_at"]
            assert col.nullable, f"{table_name}.deleted_at 必须可空"
            assert col.index, f"{table_name}.deleted_at 必须有索引"


class TestBaseClean:
    def test_base_has_no_soft_delete_columns(self):
        for col in SOFT_DELETE_COLUMNS:
            assert not hasattr(Base, col), f"Base 仍有 {col} —— mixin 被加回 Base"

    def test_majority_without_soft_delete(self):
        total = len(list(Base.registry.mappers))
        with_soft = len(REQUIRED_SOFT_DELETE_MODELS)
        assert with_soft < total / 2, "多数表不该有软删列"


class TestGlobalFilter:
    def test_filter_only_targets_models_with_column(self):
        from app.db.session import _soft_delete_models

        models = _soft_delete_models()
        assert len(models) == len(REQUIRED_SOFT_DELETE_MODELS)
        for m in models:
            assert "deleted_at" in {c.key for c in m.__mapper__.columns}

    def test_log_tables_excluded(self):
        from app.db.session import _soft_delete_models

        names = {m.__name__ for m in _soft_delete_models()}
        for name in ("OtelSpanModel", "AuditLogModel", "AgentUsageEventModel"):
            assert name not in names, f"{name} 不该有软删过滤"


def test_table_count_sane():
    assert len(Base.metadata.tables) >= 60
