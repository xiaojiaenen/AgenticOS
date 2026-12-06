"""Pytest 全局夹具。

关键约束：**本文件顶层的环境变量注入必须早于任何 ``app.*`` 的 import**。
``app.db.session`` 在模块导入期就会创建 engine 与会话工厂，``get_settings``
是 ``lru_cache``；一旦它们在真实 ``DATABASE_URL`` 下被初始化，测试就会直连
生产库 ``data/agenticos.db`` 并污染其中的数据。

pytest 会先导入 conftest.py、再收集测试模块，因此这里的顶层代码是唯一的
安全注入点 —— session 级 fixture 太晚，autouse fixture 也已来不及重建
��经 import 的 engine。
"""

from __future__ import annotations

import os
import shutil
import tempfile
from pathlib import Path

# ---------------------------------------------------------------------------
# 1. 在任何 app.* import 之前重定向到一次性测试环境
# ---------------------------------------------------------------------------

# resolve()：Windows 的 TEMP 可能是 8.3 短路径（ADMINI~1），而 app.core.data_path
# 会 resolve 成长路径，两边必须一致否则隔离守卫断言会误报。
_TMP_ROOT = Path(tempfile.gettempdir()).resolve() / "agenticos_pytest"
if _TMP_ROOT.exists():
    shutil.rmtree(_TMP_ROOT, ignore_errors=True)
_TMP_ROOT.mkdir(parents=True, exist_ok=True)

_TEST_DB = _TMP_ROOT / "test.db"
_TEST_DATA_DIR = _TMP_ROOT / "data"

# pydantic-settings 优先级为 os.environ > .env 文件，故此处可覆盖 backend/.env。
# 用 setdefault：CI 多库矩阵显式注入 DATABASE_URL（PG/MySQL）时必须尊重它，
# 否则所有 job 都跑 SQLite，方言兼容性根本没验证。本地/默认仍落一次性 SQLite 测试库。
os.environ.setdefault("DATABASE_URL", f"sqlite:///{_TEST_DB.as_posix()}")
os.environ["SKILL_STORAGE_DIR"] = str(_TEST_DATA_DIR / "skills")
os.environ["AGENT_DATA_DIR"] = str(_TEST_DATA_DIR)
os.environ["APP_ENV"] = "test"
os.environ["ENVIRONMENT"] = "test"
# Redis 同理必须隔离：.env 里的 REDIS_URL 指向开发机真实 Redis，而异步客户端
# 的连接绑定创建时的第一个事件循环 —— 测试进程里每个 anyio 用例都是新循环，
# 跨循环复用连接表现为 5s socket_timeout 随机背锅（PUBLISH 挂死）。统一走
# MemoryRedis（接口对齐），需要测跨进程 pub/sub 的用例自行 monkeypatch。
os.environ["REDIS_URL"] = ""
# 固定测试密钥：避免读写 data/.auth_secret，也不依赖开发机上的 .env
os.environ["AUTH_SECRET_KEY"] = "test-only-secret-key-not-valid-in-production"
# wuwei LLMGateway 在构建 Agent 时校验该变量；测试不发真实请求，注入 dummy 即可
os.environ.setdefault("OPENAI_API_KEY", "test-dummy-key-not-used-for-real-requests")
# 企业网关提供商不可用时是否回落环境变量。测试里关掉，避免「Cookie 缺失」
# 被兜底掩盖成「居然能构建成功」，那样相关断言就失去意义。
os.environ["LLM_PROVIDER_FALLBACK_TO_ENV"] = "false"
# 知识库向量召回默认关闭：否则每个检索/召回测试都会拿着 dummy key 去请求
# 真实 embedding 端点，既慢又必然失败。需要测向量路径的用例自行 monkeypatch。
os.environ["KNOWLEDGE_VECTOR_ENABLED"] = "false"

import pytest  # noqa: E402  —— 必须晚于上面的 os.environ 注入

# ---------------------------------------------------------------------------
# 1.5 钉死 openai SDK 的 httpx2 客户端 finalizer（仅测试进程，不影响生产）
#
# 机制：openai SDK（本环境基于 httpx2）给 AsyncHttpxClientWrapper 定义了
# best-effort 的 ``__del__`` —— 客户端未被显式关闭就被 GC 时，它执行
# ``asyncio.get_running_loop().create_task(self.aclose())``，把清理任务
# 调度到「此刻恰好活着的任意事件循环」上。测试套件里大量网关对象在
# 用例结束后才被 GC（引用环拖到分代回收），于是：
#   1) aclose 任务跑在**别的用例**的循环上；
#   2) 传输绑定的是创建者的**死循环** → transport.close() 里 call_soon
#      直接 RuntimeError("Event loop is closed")；
#   3) 该任务异常由 anyio runner 的 _raise_async_exceptions 抛出 →
#      一个**毫无关系**的异步用例随机背锅（真实踩过：全量跑红在
#      test_intranet_tools，而泄漏点在别处；新增任何测试文件都会移动
#      分代回收触发点，让背锅人换人）。
# 测试进程里把这个 finalizer 钉成 no-op：泄漏的客户端随进程退出被
# 回收，不再把失败甩给无关用例。生产进程生命周期长、循环常驻，
# finalizer 正常工作，不受影响。
# ---------------------------------------------------------------------------
try:
    from openai._base_client import AsyncHttpxClientWrapper as _AsyncHttpxWrapper

    _AsyncHttpxWrapper.__del__ = lambda self: None  # type: ignore[method-assign]
except Exception:  # noqa: BLE001 —— openai 版本变动时静默跳过，不挡测试
    pass


# ---------------------------------------------------------------------------
# 2. 通用夹具
# ---------------------------------------------------------------------------


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture(scope="session", autouse=True)
def _init_test_db():
    """会话级建表：很多测试文件在模块级直接 TestClient(app)（不进 with），
    lifespan 不会执行，init_db 从未跑过，导致 "no such table" 失败。
    这里统一建表 + 跑种子，与 lifespan 行为对齐。"""
    from app.db.session import init_db

    init_db()


@pytest.fixture(scope="session", autouse=True)
def _isolated_test_env():
    """会话级守卫：确保 engine 建在临时库上，并禁止测试触碰真实数据目录。

    这里的断言是最后一道防线 —— 若后续重构导致上面的环境变量注入失效，
    会立刻得到一个可读的失败，而不是静默污染生产库。
    """
    from app.core.config import get_settings
    from app.core.data_path import DATA_DIR
    from app.db.session import engine

    settings = get_settings()
    url = settings.database_url

    # Windows 下 str(Path) 是反斜杠，而 DATABASE_URL 以 as_posix() 注入，需归一化后比较
    # 默认 SQLite 档必须命中一次性临时库；显式注入的 PG/MySQL（CI 多库矩阵）
    # 使用名字带 test 的独立库，放行但要求仍是可辨识的测试库，防止误连生产库。
    if url.startswith("sqlite"):
        assert _TEST_DB.as_posix() in url.replace("\\", "/"), (
            f"测试未隔离数据库：DATABASE_URL={url!r}，期望包含 {_TEST_DB!r}。"
            "请检查 tests/conftest.py 顶层的环境变量注入是否被绕过。"
        )
    else:
        assert "test" in url.lower(), (
            f"非 SQLite 测试库必须使用名字含 test 的库，实际为 {url!r}。"
        )
    assert str(_TEST_DATA_DIR) in str(DATA_DIR), (
        f"测试未隔离数据目录：DATA_DIR={DATA_DIR}，期望包含 {_TEST_DATA_DIR}。"
    )

    yield

    engine.dispose()
    shutil.rmtree(_TMP_ROOT, ignore_errors=True)


# ---------------------------------------------------------------------------
# 3. 测试数据清理工具
# ---------------------------------------------------------------------------

# 引用 users.id 的表/列由 _user_referencing_columns() 从 ORM 元数据现算
# （历史上这里是手写白名单，漏了 audit_logs / user_roles 等 30 余张表，
#   在 SQLite 上因为不校验外键而长期无感）。


def _user_referencing_columns() -> list[tuple[str, str]]:
    """从 ORM 元数据现算「哪些表/列引用 users.id」。

    为什么不维护手写表名列表：``models.py`` 里 **39 处** ``ForeignKey("users.id")``
    全都没写 ``ondelete``。SQLite 默认不启用外键（见 [[sqlite-foreign-keys-not-enabled]]），
    所以本地永远不报错；PG/MySQL 会 —— CI 的 PG 矩阵因此长期红在 teardown：
    ``audit_logs_actor_id_fkey`` / ``llm_providers_created_by_fkey`` 等一路挡住
    ``DELETE FROM users``。手写列表会随 schema 漂移腐坏，从 metadata 现算才不会漏。
    """
    from app.db.models import Base

    users = Base.metadata.tables["users"]
    columns: list[tuple[str, str]] = []
    for table in Base.metadata.sorted_tables:
        if table is users:
            continue
        for fk in table.foreign_keys:
            if fk.column.table is users:
                columns.append((table.name, fk.parent.name))
    return columns


def _child_tables_of(table_name: str) -> list[tuple[str, str, bool]]:
    """列出直接引用 ``table_name`` 的表，按依赖深度排序（最深的先删）。

    返回 ``(子表名, 外键列名, 该列是否可空)``。用 metadata 现算而不是手写：
    ``models.py`` 里几乎所有外键都没写 ``ondelete``，SQLite 不校验外键所以
    本地无感，PG/MySQL 会以 ForeignKeyViolation 挡住父表删除。
    """
    from app.db.models import Base

    parent = Base.metadata.tables[table_name]
    children: list[tuple[str, str, bool]] = []
    # sorted_tables 已按依赖顺序排列（父在前），反向遍历即"子先于父"
    for table in reversed(Base.metadata.sorted_tables):
        if table is parent:
            continue
        for fk in table.foreign_keys:
            if fk.column.table is parent:
                children.append(
                    (table.name, fk.parent.name, fk.parent.nullable)
                )
    return children


def safe_delete(table_name: str, *, where_column: str, values: list) -> None:
    """删除 ``table_name`` 中 ``where_column IN values`` 的行，并先清掉所有子表引用。

    为什么需要它：测试清理里到处是裸 ``delete(KBParentModel).where(...)``，
    在 SQLite 上永远成功（不校验外键），到 PG/MySQL 就炸。逐个手写子表清理
    既啰嗦又会随 schema 漂移腐坏，所以统一走这个函数。
    """
    from sqlalchemy import bindparam, text

    from app.db.models import Base
    from app.db.session import create_db_session

    if not values:
        return

    table = Base.metadata.tables[table_name]
    with create_db_session() as db:
        ids = [row[0] for row in db.execute(
            text(f"SELECT {where_column} FROM {table_name} WHERE {where_column} IN :v").bindparams(
                bindparam("v", expanding=True)
            ),
            {"v": values},
        ).all()]
        if not ids:
            return
        _purge_children(db, table_name, ids)
        db.execute(
            text(f"DELETE FROM {table_name} WHERE {where_column} IN :v").bindparams(
                bindparam("v", expanding=True)
            ),
            {"v": ids},
        )
        db.commit()


def _purge_children(db, parent_name: str, parent_ids: list, _depth: int = 0) -> None:
    """递归清理引用 ``parent_ids`` 的子表行（先清孙表再清子表）。

    可空外键列置 NULL（保留记录，如 ``audit_logs.actor_id``），非空外键列删行。
    """
    from sqlalchemy import bindparam, text, update

    from app.db.models import Base

    if _depth > 10:  # 防御环状外键
        return

    for child_name, fk_col, nullable in _child_tables_of(parent_name):
        child = Base.metadata.tables[child_name]
        if nullable:
            db.execute(
                update(child)
                .where(child.columns[fk_col].in_(parent_ids))
                .values({fk_col: None})
            )
            continue
        # 非空：删行前先递归清它的子表
        child_pks = [c.name for c in child.primary_key.columns]
        if len(child_pks) == 1:
            child_ids = [r[0] for r in db.execute(
                text(
                    f"SELECT {child_pks[0]} FROM {child_name} WHERE {fk_col} IN :v"
                ).bindparams(bindparam("v", expanding=True)),
                {"v": parent_ids},
            ).all()]
            if child_ids:
                _purge_children(db, child_name, child_ids, _depth + 1)
        db.execute(
            text(f"DELETE FROM {child_name} WHERE {fk_col} IN :v").bindparams(
                bindparam("v", expanding=True)
            ),
            {"v": parent_ids},
        )


# 这些表是**审计/历史**性质：删用户时行必须保留（记录不能因删人而消失），
# 只把指向用户的列置 NULL 断开外键。其余表都是「用户自己的数据」，一律删行 ——
# 留着孤儿行会污染后续用例的统计断言（实测：agent_usage_events 残留会让
# dashboard 的活跃用户数多算，4 个用例在批量跑时失败、单跑却通过）。
_USER_AUDIT_PRESERVE_TABLES = frozenset({
    "audit_logs",
    "website_deploys",       # approved_by / requested_by 是审批留痕
    "published_items",       # approved_by / requested_by 同上
    "kb_review_items",       # resolved_by 是审核留痕
    "feedback_issues",       # resolved_by
})


def _delete_users_by_ids(db, ids: list[int]) -> None:
    """删除给定 id 的用户行，按外键关系先清掉所有引用它们的行/列。

    引用 ``users.id`` 的列**全部**要先处理，否则 PG/MySQL 会以
    ForeignKeyViolation 打断 teardown（SQLite 不校验外键，本地看不出问题）：
    - 审计/历史表（见 ``_USER_AUDIT_PRESERVE_TABLES``）→ 置 NULL 保留行。
    - 其余表 → 删行；删行前递归清掉它们自己的子表（``knowledge_bases``
      被 ``kb_wiki_pages`` 引用，后者又被 ``kb_chunks`` 引用）。
    """
    from sqlalchemy import bindparam, delete, text, update

    from app.db.models import AuthSessionModel, UserModel

    for table_name, column_name in _user_referencing_columns():
        if table_name == "auth_sessions":
            continue  # 下面用 ORM delete 统一处理
        table = UserModel.metadata.tables[table_name]
        if table_name in _USER_AUDIT_PRESERVE_TABLES:
            db.execute(
                update(table).where(table.columns[column_name].in_(ids)).values(
                    {column_name: None}
                )
            )
            continue
        # 先拿到要删的行 id，递归清它们的子表，再删行
        pk = [c.name for c in table.primary_key.columns]
        if len(pk) == 1:
            row_ids = [r[0] for r in db.execute(
                text(f"SELECT {pk[0]} FROM {table_name} WHERE {column_name} IN :u").bindparams(
                    bindparam("u", expanding=True)
                ),
                {"u": ids},
            ).all()]
            if row_ids:
                _purge_children(db, table_name, row_ids)
        db.execute(
            text(f"DELETE FROM {table_name} WHERE {column_name} IN :u").bindparams(
                bindparam("u", expanding=True)
            ),
            {"u": ids},
        )

    db.execute(delete(AuthSessionModel).where(AuthSessionModel.user_id.in_(ids)))
    db.execute(delete(UserModel).where(UserModel.id.in_(ids)))


def safe_delete_users(*emails: str) -> None:
    """按外键安全顺序删除测试用户及其从属行。

    与历史实现的差异：不再吞掉异常。原先的 ``except Exception: pass`` 会把
    "表结构不匹配" 这类真实问题一并隐藏，排查时只能看到"清理似乎没生效"。
    """
    from sqlalchemy import or_, select

    from app.db.models import UserModel
    from app.db.session import create_db_session

    if not emails:
        return

    with create_db_session() as db:
        # 软删用户的 email 被 scramble 成 "email-deleted-<id>"，清理时一并匹配；
        # 且必须 include_deleted 才能查到软删行（全局过滤默认隐藏）。
        conditions = [UserModel.email.in_(emails)]
        conditions.extend(UserModel.email.like(f"{e}-deleted-%") for e in emails)
        ids = list(db.scalars(
            select(UserModel.id).where(or_(*conditions)).execution_options(include_deleted=True)
        ).all())
        if not ids:
            return
        _delete_users_by_ids(db, ids)
        db.commit()


def safe_delete_user_ids(*user_ids: int) -> None:
    """按 id 删除测试用户（``safe_delete_users`` 的 id 版，共用同一内核）。"""
    from app.db.session import create_db_session

    ids = [int(i) for i in user_ids if i]
    if not ids:
        return
    with create_db_session() as db:
        _delete_users_by_ids(db, ids)
        db.commit()


@pytest.fixture(autouse=True)
def _reset_global_singletons():
    """每个用例前后重置跨用例污染的模块级状态。

    ``get_settings`` 与 ``AgentService``（内含 Agent + ToolRegistry 的 TTLCache）
    都是进程级单例；不清理会导致用例间的配置与 Agent 缓存互相渗透。
    """
    # contextvar 也在每个用例前归零：pytest 的用例跑在同一个主线程上下文里，
    # 任何用例里的 set() 泄漏（用例中途断言失败、没走到自己的 reset）都会
    # 让后续所有用例"带着别人的 session_id"跑 —— chart/a2ui/approval 全部
    # 走错通道（真实踩过：test_chart_push 在 test_chart_cross_context 之后全红）。
    try:
        from app.services.agent_service import _current_session_id
        from app.core.data_path import (
            _current_session_id as _dp_sid,
            _current_user_id as _dp_uid,
            _current_website_dir as _dp_wdir,
        )

        _current_session_id.set(None)
        _dp_sid.set("")
        _dp_uid.set(0)
        _dp_wdir.set("")
    except Exception:  # noqa: BLE001,S110 —— 清理属尽力而为，不应让用例失败
        pass

    yield

    try:
        from app.services.agent_service import _current_session_id
        from app.core.data_path import (
            _current_session_id as _dp_sid,
            _current_user_id as _dp_uid,
            _current_website_dir as _dp_wdir,
        )

        _current_session_id.set(None)
        _dp_sid.set("")
        _dp_uid.set(0)
        _dp_wdir.set("")
    except Exception:  # noqa: BLE001,S110 —— 清理属尽力而为，不应让用例失败
        pass

    try:
        from app.services.agent_service import clear_agent_service_cache

        clear_agent_service_cache()
    except Exception:  # noqa: BLE001,S110 —— 清理属尽力而为，不应让用例失败

        pass

    try:
        from app.core.config import get_settings

        get_settings.cache_clear()
    except Exception:  # noqa: BLE001,S110

        pass

    try:
        # 提供商解析有 5 秒进程内缓存：不清掉会让「上一个用例建了默认提供商」
        # 渗透到下一个用例，表现为随机的 provider_id 断言失败。
        from app.services.llm_providers.spec import invalidate_cache

        invalidate_cache()
    except Exception:  # noqa: BLE001,S110

        pass

    try:
        # 统一交互协调器：上一个用例遗留的挂起交互（表单/审批/决策）会渗透
        # 到下一个用例的归属校验里。
        from app.services.interactions import reset_interaction_broker

        reset_interaction_broker()
    except Exception:  # noqa: BLE001,S110

        pass

    try:
        _purge_orphan_user_references()
    except Exception:  # noqa: BLE001,S110 —— 兜底清理失败不应让用例失败

        pass


def _purge_orphan_user_references() -> None:
    """兜底：清掉所有指向**已不存在用户**的残留引用。

    为什么需要：测试清理散落在 20+ 个文件里各写一份（``cleanup_test_users`` /
    ``_cleanup`` / 内联 ``finally:``），改不完也拦不住新增。SQLite 不校验外键，
    这些残留平时无害；一旦跑 PG/MySQL 矩阵，下一条用例删同一批用户时就撞
    ``ForeignKeyViolation`` —— 表现为「单跑绿、CI 红」，而且报错位置与真正
    漏清理的用例相隔很远，极难定位。

    这里在每个用例结束后统一扫一遍：审计/历史表的引用置 NULL（保留记录），
    其余表的孤儿行直接删掉。
    """
    from sqlalchemy import bindparam, text, update

    from app.db.models import Base
    from app.db.session import create_db_session

    with create_db_session() as db:
        live_ids = {
            int(r[0]) for r in db.execute(text("SELECT id FROM users")).all()
        }
        columns = _user_referencing_columns()

        # 快速短路：一条聚合查询统计「引用了不存在的用户」的行数。
        # 绝大多数用例结果是 0（正常清理过的用例），直接返回，不做逐表扫描 ——
        # 2152 条用例的全量跑对这点开销很敏感。
        # 不能用 MAX(id) 判断：id 非连续（删了 id=5、留着 id=9 时判不出来）。
        live_clause = f"NOT IN ({','.join(str(i) for i in live_ids)})" if live_ids else "IS NOT NULL"
        orphan_count = db.execute(text(
            "SELECT " + " + ".join(
                f"(SELECT COUNT(*) FROM {tbl} WHERE {col} {live_clause})"
                for tbl, col in columns
            )
        )).scalar()
        if not orphan_count:
            return

        for table_name, column_name in columns:
            table = Base.metadata.tables[table_name]
            referenced = {
                int(r[0]) for r in db.execute(
                    text(
                        f"SELECT DISTINCT {column_name} FROM {table_name} "
                        f"WHERE {column_name} IS NOT NULL"
                    )
                ).all()
            }
            orphans = referenced - live_ids
            if not orphans:
                continue
            if table_name in _USER_AUDIT_PRESERVE_TABLES:
                db.execute(
                    update(table).where(table.columns[column_name].in_(orphans)).values(
                        {column_name: None}
                    )
                )
            else:
                db.execute(
                    text(
                        f"DELETE FROM {table_name} WHERE {column_name} IN :v"
                    ).bindparams(bindparam("v", expanding=True)),
                    {"v": list(orphans)},
                )
        db.commit()
