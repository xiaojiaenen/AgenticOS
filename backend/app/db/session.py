import logging
from pathlib import Path

from sqlalchemy import create_engine, event, inspect
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session, sessionmaker, with_loader_criteria

from app.core.config import get_settings
from app.db.models import Base

logger = logging.getLogger(__name__)


def _sqlite_path_from_url(database_url: str) -> Path | None:
    if not database_url.startswith("sqlite:///"):
        return None
    raw_path = database_url.removeprefix("sqlite:///")
    if raw_path in {":memory:", ""}:
        return None
    return Path(raw_path)


def _create_engine() -> Engine:
    settings = get_settings()
    database_url = settings.database_url

    sqlite_path = _sqlite_path_from_url(database_url)
    if sqlite_path and sqlite_path.parent != Path("."):
        sqlite_path.parent.mkdir(parents=True, exist_ok=True)

    is_sqlite = database_url.startswith("sqlite")
    # SQLite: 增加超时到 30 秒，启用 WAL 模式提升并发性能
    connect_args = {"check_same_thread": False, "timeout": 30} if is_sqlite else {}

    engine_kwargs: dict = {
        "pool_pre_ping": True,
    }
    if not is_sqlite:
        # M6-A1 连接池分级：常驻 10 + 溢出 20 = 单实例最多 30 条连接；
        # pool_recycle 1800s 短于 MySQL wait_timeout 默认值，避免拿到已被
        # 服务端断开的陈旧连接（仍由 pool_pre_ping 兜底双保险）。
        engine_kwargs["pool_recycle"] = settings.db_pool_recycle
        engine_kwargs["pool_size"] = settings.db_pool_size
        engine_kwargs["max_overflow"] = settings.db_max_overflow

    engine = create_engine(database_url, connect_args=connect_args, **engine_kwargs)

    # SQLite 启用 WAL 模式，减少锁冲突
    if is_sqlite:
        from sqlalchemy import event

        @event.listens_for(engine, "connect")
        def _set_sqlite_pragma(dbapi_conn, connection_record):
            cursor = dbapi_conn.cursor()
            cursor.execute("PRAGMA journal_mode=WAL")
            cursor.execute("PRAGMA busy_timeout=5000")
            cursor.close()

    return engine


engine = _create_engine()
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


_SOFT_DELETE_MODELS: tuple[type, ...] | None = None


def _soft_delete_models() -> tuple[type, ...]:
    """所有声明了 ``deleted_at`` 的映射类（惰性构建并缓存）。

    惰性原因：`session.py` 在 `models.py` 之前被导入（`init_db` 链路），
    模块导入期访问 `Base.registry` 可能拿到不完整的注册表。
    第一次真正查询时所有模型都已注册。
    """
    global _SOFT_DELETE_MODELS
    if _SOFT_DELETE_MODELS is None:
        from app.db.models import Base

        _SOFT_DELETE_MODELS = tuple(
            m.class_
            for m in Base.registry.mappers
            if "deleted_at" in {c.key for c in m.columns}
        )
    return _SOFT_DELETE_MODELS


@event.listens_for(Session, "do_orm_execute")
def _filter_soft_deleted(execute_state):
    """全局软删除过滤：所有 ORM 查询自动加 ``deleted_at IS NULL``。

    阶段二/三的核心防线——杜绝「删了还显示」：任何 ``select(Model)`` /
    ``db.get(Model, id)`` 都看不到软删行，无需逐端点改查询。

    回收站/恢复需要看已删数据时，显式传：
    ``stmt.execution_options(include_deleted=True)``（或 session 级同名选项）。
    """
    if not execute_state.is_select:
        return
    if execute_state.execution_options.get("include_deleted"):
        return
    # **按实体逐个应用**：`AuditColumnsMixin` 从 `Base` 摘出后，`Base` 本身
    # 不再有 `deleted_at`，而 `with_loader_criteria(Base, ...)` 要求基准类上
    # 存在该属性 —— 直接传 `Base` 会抛 AttributeError。
    #
    # 改为遍历所有**真正声明了 `deleted_at`** 的映射类（11 个业务实体），
    # 各自应用一次。没有该列的模型自动跳过。
    for model in _soft_delete_models():
        execute_state.statement = execute_state.statement.options(
            with_loader_criteria(
                model,
                lambda cls: cls.deleted_at.is_(None),
                include_aliases=True,
            )
        )


def init_db() -> None:
    get_settings().get_skill_storage_dir().mkdir(parents=True, exist_ok=True)
    # checkfirst=True（默认）在 Index 已存在时仍可能报错（MySQL 方言 bug），
    # 用 try/ignore 兜底，让已有索引不阻塞启动。
    try:
        Base.metadata.create_all(bind=engine)
    except Exception as exc:  # noqa: BLE001
        if "Duplicate key name" in str(exc) or "already exists" in str(exc):
            logger.warning("create_all skipped existing index/table: %s", exc)
        else:
            raise
    # Schema 演进自 TECH-DEBT-2026-09 起由 alembic 负责（backend/alembic/）：
    # create_all 只建缺失的表，**不会给已存在的表加列**；因此启动时必须把
    # 待应用的迁移跑掉，否则「代码加了字段、库没加列」→ 查询直接 500
    # （内网 website gallery 的 visibility/access_token 缺失就是这么来的）。
    _apply_pending_migrations()
    _assert_schema_matches_models()

    from app.services.tool_config_service import seed_tool_configs
    from app.services.agent_profile_service import seed_agent_profiles
    from app.services.external_system_service import seed_preset_external_systems

    seed_tool_configs()
    seed_agent_profiles()
    seed_preset_external_systems()
    from app.services.local_skill_import_service import LocalSkillImportService
    LocalSkillImportService().import_from_storage()

    # 从环境变量种子化 ldap_enabled（仅首次启动时写入）
    _seed_ldap_enabled()


def _apply_pending_migrations() -> None:
    """启动时应用 alembic 迁移，消除「代码加了字段、库没跑迁移」的漂移。

    - 库里还没有 ``alembic_version``（全新库，create_all 已建全量表结构）
      → stamp 到 **head 的前一版**再 ``upgrade head``。原因：create_all
      只建表，**扩展/索引等非表 DDL 不会建**（如 0027 的 pg_trgm 扩展与
      GIN 索引）——原实现直接 ``stamp head`` 会让全新 PG 库悄悄缺索引。
      仓库纪律要求所有迁移以 inspect / IF EXISTS 守卫，对已存在的
      schema 幂等，所以尾部重放是安全的。
    - 已有版本表 → ``upgrade head``，把缺失的列/索引补上。

    失败处理（横切 P0，系统改造总方案 9.4）：**生产环境阻断启动** ——
    「代码加字段、库没加列」的漂移在多实例滚动发布下会直接产生运行时
    500，宁可起不来也要暴露；开发环境保持只记日志（迁移是运维动作，
    晚一步补也比开发机整个服务起不来强）。
    """
    try:
        from alembic import command
        from alembic.config import Config

        backend_root = Path(__file__).resolve().parents[2]
        cfg = Config()
        cfg.set_main_option("script_location", str(backend_root / "alembic"))
        # 不读 alembic.ini：env.py 在 sqlalchemy.url 为空时会复用应用 engine
        # （同一 DATABASE_URL），避免两套连接配置漂移。
        has_version = "alembic_version" in inspect(engine).get_table_names()
        if has_version:
            command.upgrade(cfg, "head")
            logger.info("alembic: upgrade head applied")
        else:
            # 全新库：create_all 已按当前模型建好全部表，但**扩展/索引等
            # 非表 DDL 不会建**（如 0027 的 pg_trgm）。仓库纪律要求迁移以
            # inspect/IF EXISTS 守卫、对既有 schema 幂等，所以从**空版本表**
            # 跑全链是安全的 —— 每个迁移都能真正执行（表类迁移会被守卫跳过）。
            #
            # 曾在此处对"重放失败"兜底 `command.stamp(head)`——它把 40 个
            # 迁移标记为"已应用"但从未执行，schema 从此永久残缺且**再也不会
            # 重试**（create_all 不会给已存在的表加列）。本地存量库实证：
            # agent_messages 只有 3 列、缺 0031 全部结构化列，3147 行消息。
            # 现在无论开发/生产都直接 raise，让问题暴露；存量库对齐改用
            # 显式运维命令 `python -m alembic stamp head`，不在启动路径做。
            command.upgrade(cfg, "head")
            logger.info("alembic: fresh database upgraded from scratch to head")
    except Exception:
        if _is_production_env():
            raise
        logger.error(
            "启动自动迁移失败，库结构可能与代码不一致；"
            "请手动执行 `python -m alembic upgrade head`",
            exc_info=True,
        )


def _assert_schema_matches_models() -> None:
    """启动自检：对比 models.py 声明的列与库里实际列，缺失则告警/阻断。

    为什么需要：create_all 只建表不给已存在的表加列，而 alembic 若被
    `stamp head` 误标已完成（历史 bug），库会永久残缺。自检是最后一道闸，
    让"代码加字段、库没加列"在启动时就暴露，而不是等到某个查询 500。
    """
    try:
        inspector = inspect(engine)
        existing_tables = set(inspector.get_table_names())
        missing: list[str] = []
        for table in Base.metadata.sorted_tables:
            if table.name not in existing_tables:
                # create_all 刚跑过，正常不会出现；若出现说明建表失败
                missing.append(f"表 {table.name} 缺失")
                continue
            actual_cols = {c["name"] for c in inspector.get_columns(table.name)}
            for col in table.columns:
                if col.name not in actual_cols:
                    missing.append(f"{table.name}.{col.name} 缺失")

        if not missing:
            return
        message = "数据库 schema 与 models.py 不一致：" + "; ".join(missing[:20])
        if _is_production_env():
            raise RuntimeError(message + "（生产环境阻断启动；请检查 alembic 迁移链）")
        logger.warning("%s（开发环境仅告警；请手动执行 alembic upgrade head）", message)
    except RuntimeError:
        raise
    except Exception as exc:  # noqa: BLE001 —— 自检本身失败不应阻断启动
        logger.warning("schema 自检失败（跳过）: %s", exc)


def _is_production_env() -> bool:
    """当前是否生产环境（决定迁移失败是否阻断启动）。"""
    try:
        return (get_settings().environment or "").lower() in {"production", "prod"}
    except Exception:  # noqa: BLE001
        return False


def _seed_ldap_enabled() -> None:
    """LDAP 开关的引导种子化。

    新配置以 ``ldap.enabled`` 键为准（管理后台维护完整配置）；
    历史库里的旧键 ``ldap_enabled`` 会被迁移到新键，避免升级后开关丢失。
    """
    from sqlalchemy import select
    from app.db.models import SystemSettingModel
    inspector = inspect(engine)
    if "system_settings" not in inspector.get_table_names():
        return
    with SessionLocal() as session:
        new_row = session.scalar(
            select(SystemSettingModel).where(SystemSettingModel.key == "ldap.enabled")
        )
        if new_row is not None:
            return
        old_row = session.scalar(
            select(SystemSettingModel).where(SystemSettingModel.key == "ldap_enabled")
        )
        if old_row is not None:
            # 迁移旧键 → 新键（保留旧键无害，读取侧只认新键）
            session.add(SystemSettingModel(key="ldap.enabled", value=old_row.value))
            session.commit()
            return
        settings = get_settings()
        value = "true" if settings.ldap_enabled else "false"
        session.add(SystemSettingModel(key="ldap.enabled", value=value))
        session.commit()


def create_db_session() -> Session:
    return SessionLocal()
