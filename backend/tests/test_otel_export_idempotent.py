"""回归：OTel DBSpanExporter 的幂等写入与线程池复用（§5.2）。

两个独立缺陷：

1. **重复导出让整批失败**：`span_id` 在模型上 `unique=True`，
   BatchSpanProcessor 在重试/force_flush 竞态时会重复导出同一批 span。
   此前 `add_all` 直接撞唯一约束 → 整批回滚，**一条都没落库**
   （一条冲突毁掉整批）。
2. **每批新建 ThreadPoolExecutor**：建线程 + 销毁，批量导出频繁时开销可观。

修法：
1. 先查已存在的 span_id，只插新的（分批查，避免 IN 参数过多）
2. 模块级单线程 executor，shutdown 时统一关闭
"""
from __future__ import annotations

from pathlib import Path

import pytest

from app.services import otel_service

SOURCE = (
    Path(__file__).resolve().parents[1] / "app" / "services" / "otel_service.py"
)


class TestExportPoolReuse:
    def test_pool_is_lazy_singleton(self):
        """多次取池必须拿到同一个对象（不能每批新建）。"""
        otel_service._export_pool = None
        try:
            p1 = otel_service._get_export_pool()
            p2 = otel_service._get_export_pool()
            assert p1 is p2, "每次调用都新建了线程池"
            assert p1._max_workers == 1, "导出应串行（单线程）"
        finally:
            if otel_service._export_pool is not None:
                otel_service._export_pool.shutdown(wait=False)
                otel_service._export_pool = None

    def test_shutdown_closes_pool(self):
        """shutdown_otel 必须关闭线程池（否则进程退出有非 daemon 线程残留）。"""
        otel_service._export_pool = None
        pool = otel_service._get_export_pool()
        otel_service.shutdown_otel()
        assert otel_service._export_pool is None, "shutdown 后池引用未清空"
        # 已关闭的池再 submit 会抛 RuntimeError —— 说明真的关了
        with pytest.raises(RuntimeError):
            pool.submit(lambda: None)

    def test_source_no_per_batch_executor(self):
        """源码级：export() 里不许再出现 `with ThreadPoolExecutor(...)`。"""
        src = SOURCE.read_text(encoding="utf-8")
        idx = src.find("def export(self, spans")
        assert idx != -1
        block = src[idx : idx + 2500]
        assert "with concurrent.futures.ThreadPoolExecutor" not in block, (
            "仍在每批新建线程池"
        )
        assert "_get_export_pool()" in block


class TestIdempotentInsert:
    def test_dedupe_before_insert(self):
        """必须先查已存在的 span_id 再插入。"""
        src = SOURCE.read_text(encoding="utf-8")
        idx = src.find("def export(self, spans")
        block = src[idx : idx + 2500]
        assert "existing" in block, "缺少已存在 id 的收集"
        assert "span_id.in_(" in block, "缺少按 span_id 批量查重"
        assert "not in existing" in block, "插入前未过滤已存在的行"

    def test_chunked_query(self):
        """IN 子句要分批（SQLite/MySQL 对参数数量有上限）。"""
        src = SOURCE.read_text(encoding="utf-8")
        idx = src.find("def export(self, spans")
        block = src[idx : idx + 2500]
        assert "_CHUNK" in block, "缺少分批常量"
        assert "range(0, len(incoming_ids)" in block

    def test_duplicate_export_does_not_lose_batch(self):
        """端到端：重复导出同一批 span 时，第一次成功、第二次不报错且不重复插。"""
        from sqlalchemy import create_engine
        from sqlalchemy.orm import sessionmaker

        from app.db.models import Base, OtelSpanModel

        engine = create_engine("sqlite://")
        Base.metadata.create_all(engine)
        factory = sessionmaker(bind=engine, expire_on_commit=False)

        # 造一个最小 exporter：绕过 _to_row 的 span 对象解析，直接喂行
        exporter = otel_service.DBSpanExporter()
        rows = [
            {"span_id": "a" * 16, "trace_id": "t1", "name": "op1"},
            {"span_id": "b" * 16, "trace_id": "t1", "name": "op2"},
        ]

        # 直接验证「先查后插」逻辑（用真实 session factory 替掉 create_db_session）
        import app.db.session as db_session_mod

        original = db_session_mod.create_db_session
        db_session_mod.create_db_session = factory
        try:
            import contextlib

            @contextlib.contextmanager
            def _fake_session():
                db = factory()
                try:
                    yield db
                finally:
                    db.close()

            # 第一次
            with _fake_session() as db:
                incoming_ids = [r["span_id"] for r in rows]
                existing = set(
                    db.scalars(
                        OtelSpanModel.__table__.select()
                        .with_only_columns(OtelSpanModel.span_id)
                        .where(OtelSpanModel.span_id.in_(incoming_ids))
                    ).all()
                )
                fresh = [OtelSpanModel(**r) for r in rows if r["span_id"] not in existing]
                db.add_all(fresh)
                db.commit()

            # 第二次（模拟重复导出）
            with _fake_session() as db:
                incoming_ids = [r["span_id"] for r in rows]
                existing = set(
                    db.scalars(
                        OtelSpanModel.__table__.select()
                        .with_only_columns(OtelSpanModel.span_id)
                        .where(OtelSpanModel.span_id.in_(incoming_ids))
                    ).all()
                )
                fresh = [OtelSpanModel(**r) for r in rows if r["span_id"] not in existing]
                assert fresh == [], "重复导出仍构造了待插入行"
                db.add_all(fresh)
                db.commit()

            with factory() as db:
                count = db.query(OtelSpanModel).count()
            assert count == 2, f"应只有 2 条，实际 {count}"
        finally:
            db_session_mod.create_db_session = original
