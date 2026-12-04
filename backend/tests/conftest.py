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

# 这些表均以 user_id 关联，统一在删除 User 之前清理
_USER_SCOPED_TABLES = (
    "user_installed_agents",
    "agent_usage_events",
    "memories",
    "memory_conversations",
    "auth_sessions",
    "agent_sessions",
    "user_email_credentials",
    "api_keys",
)


def safe_delete_users(*emails: str) -> None:
    """按外键安全顺序删除测试用户及其从属行。

    与历史实现的差异：不再吞掉异常。原先的 ``except Exception: pass`` 会把
    "表结构不匹配" 这类真实问题一并隐藏，排查时只能看到"清理似乎没生效"。
    """
    from sqlalchemy import bindparam, delete, select, text, update

    from app.db.models import AgentProfileModel, AuthSessionModel, SkillModel, UserModel
    from app.db.session import create_db_session

    if not emails:
        return

    with create_db_session() as db:
        # 软删用户的 email 被 scramble 成 "email-deleted-<id>"，清理时一并匹配；
        # 且必须 include_deleted 才能查到软删行（全局过滤默认隐藏）。
        from sqlalchemy import or_

        conditions = [UserModel.email.in_(emails)]
        conditions.extend(UserModel.email.like(f"{e}-deleted-%") for e in emails)
        ids = list(db.scalars(
            select(UserModel.id).where(or_(*conditions)).execution_options(include_deleted=True)
        ).all())
        if not ids:
            return

        db.execute(
            update(AgentProfileModel)
            .where(AgentProfileModel.created_by.in_(ids))
            .values(created_by=None)
        )
        db.execute(
            update(SkillModel).where(SkillModel.created_by.in_(ids)).values(created_by=None)
        )

        for table in _USER_SCOPED_TABLES:
            db.execute(
                text(f"DELETE FROM {table} WHERE user_id IN :uids").bindparams(
                    bindparam("uids", expanding=True)
                ),
                {"uids": ids},
            )

        db.execute(delete(AuthSessionModel).where(AuthSessionModel.user_id.in_(ids)))
        db.execute(delete(UserModel).where(UserModel.id.in_(ids)))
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
