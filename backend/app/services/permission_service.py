"""Casbin 权限服务（M6-C）。

设计要点见 ``app/resources/casbin_model.conf`` 与 ``docs/design/m6-design.md`` 第四节：

- **主体**统一为 ``user:<users.id>``，避免邮箱改名导致策略失联；
- **域**由 ``g`` 关系的域承载（``g, user:7, dept_admin, dept:2`` 只在本部门生效），
  因此 ``p`` 里的域可以统一写 ``*``，部门隔离靠角色归属实现；
- **策略存储**在 ``casbin_rule`` 表（v0..v5 / ptype）。这里自写一个
  ~40 行的 SQLAlchemy adapter（``SQLAlchemyAdapter``），不引入 casbin-sqlalchemy
  之类的额外适配器依赖 —— 我们只需要 5 个方法，且要复用项目自己的
  ``SessionLocal`` 与 ``AppDateTime`` 处理。

**单例与多进程一致性**：Casbin enforcer 是进程内策略缓存。多实例部署时
另一个进程改了策略，本进程最多滞后 ``POLICY_RELOAD_INTERVAL_SECONDS``
（默认 5s）才重新从库里加载；写操作由调用方显式调用
``get_permission_service().invalidate()`` 立即刷新本进程。
策略判定的量级很小（个人授权 + 部门角色），5s 延迟可接受。
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import casbin
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.core.roles import ROLE_META, is_admin_like
from app.db.models import CasbinRuleModel, RoleModel, UserModel

logger = logging.getLogger(__name__)

MODEL_PATH = Path(__file__).resolve().parents[1] / "resources" / "casbin_model.conf"

# 唯一授权域。部门下线后不再按组织隔离：所有策略与角色绑定都落在 global 域，
# 保留这个概念是因为 casbin model 的域参数还在（p/g 的第一/第三段）。
GLOBAL_DOMAIN = "global"
# 策略缓存的重新加载间隔（秒）—— 多实例部署下其他实例改策略的可见延迟上界。
# 写操作会通过 Redis pub/sub 广播失效消息（invalidate → start_policy_listener），
# 其他进程毫秒级 reload；本间隔只是消息丢失/无 Redis 时的兜底（3H 档 A）。
POLICY_RELOAD_INTERVAL_SECONDS = 5.0
#: 策略失效广播频道（跨实例即时 reload）
POLICY_INVALIDATION_CHANNEL = "agenticos:casbin:invalidate"

ROLE_ADMIN = "admin"
ROLE_USER = "user"

# 内置角色清单以 app.core.roles.ROLE_META 为唯一真相（5 个角色）。
# 历史坑：这里曾是硬编码的 2 项（admin/user），导致「角色」tab 和策略页只看到
# 2 个角色，而权限矩阵/编辑用户下拉读 ROLE_META 显示 5 个 —— 同一套权限系统
# 出现两个世界。改为派生后，新增角色只需改 ROLE_META 一处，seed 每次启动
# 幂等 upsert，存量库下次启动自动补齐；admin 的显示名也统一为「管理员」。
BUILTIN_ROLES: tuple[tuple[str, str, str], ...] = tuple(
    (meta["value"], meta["label"], meta["hint"]) for meta in ROLE_META
)

# 内置策略。幂等写入（add_policy 内部按存在性去重）。
# 说明：
# - admin 的 obj/act 全是 ``*``（全权）；
# - 普通用户的「自身资源」由 PermissionService.enforce_for_user 里的 self-access
#   快捷判定承担（resource_type=user 且 resource_id 为本人时放行），不用一条
#   `p, user, *, user:*, read` 表达 —— 那会让 A 读到 B 的 user 资源。
# 元组含义为 (sub, dom, obj, act)，ptype 固定为 "p"。
DEFAULT_POLICIES: tuple[tuple[str, str, str, str], ...] = (
    (ROLE_ADMIN, "*", "*", "*"),
)

# 默认**收紧**的功能项：启动时写入「该功能已被配置」的锚点策略，让
# ``feature_unconfigured`` 返回 False，从而端点按严格 Casbin 判定
# （非管理员无授权 → 403）。锚点授给 ``admin`` 而非 ``user`` 角色，
# 所以普通用户默认跑不了；管理员在「权限」页给某个角色/用户显式授权后才可用。
#
# 为什么需要锚点：Casbin 模型是 allow-override（没有 deny 规则），
# 「未配置」和「配置了但谁都没授」在策略表里无法区分。要表达
# 「默认拒绝、显式授权后才放行」，就必须先让该功能处于「已配置」状态 ——
# 即写入一条只对管理员生效的锚点策略，同时顺带让 admin 在不依赖
# `*` 通配的情况下也能使用该功能。
#: 受限功能锚点（feature 门禁）。workflow 工作流已整体下线，
#: 列表暂空 —— 保留机制本身，未来新的受限功能直接追加到这里。
DEFAULT_RESTRICTED_FEATURES: tuple[str, ...] = ()

ACTION_DELETE = "delete"
ACTION_READ = "read"
ACTION_WRITE = "write"


def subject_for_user(user: UserModel | None) -> str:
    if user is None or user.id is None:
        return "anonymous"
    return f"user:{user.id}"


def domain_for_user(user: UserModel | None) -> str:
    """用户授权域：部门下线后恒为 global。"""
    return GLOBAL_DOMAIN


def domains_for_user(user: UserModel | None) -> list[str]:
    """用户判定的候选域（保留列表形态，兼容既有调用方）。"""
    return [GLOBAL_DOMAIN]


def build_object(resource_type: str, resource_id: Any = None) -> str:
    """把 (资源类型, 资源 id) 规范成 casbin 的 obj 串。"""
    if resource_id is None or resource_id == "":
        return resource_type
    return f"{resource_type}:{resource_id}"


def knowledge_base_domains(kb) -> list[str]:
    """知识库的授权域。

    部门下线后恒为 global：知识库的可读可写由「admin / 库 owner /
    ``p, user:<id>, *, kb:<id>, <act>`` 直接授权」三者决定，不再按组织归属隔离。
    知识库的 team 作用域与 team_id 字段已整体删除（组织模型下线）；存量
    历史值按 org 公开处理。
    """
    return [GLOBAL_DOMAIN]


class SQLAlchemyAdapter(casbin.persist.Adapter):
    """casbin 持久化 adapter（只实现用到的 5 个方法）。

    必须继承 ``casbin.persist.Adapter``：pycasbin 的
    ``init_with_model_and_adapter`` 用 ``isinstance`` 校验 adapter 类型。
    """

    def __init__(self, session_factory) -> None:
        self._session_factory = session_factory

    # -- 读 ---------------------------------------------------------------
    def load_policy(self, model) -> None:
        with self._session_factory() as session:
            rows = session.execute(
                select(
                    CasbinRuleModel.ptype,
                    CasbinRuleModel.v0,
                    CasbinRuleModel.v1,
                    CasbinRuleModel.v2,
                    CasbinRuleModel.v3,
                    CasbinRuleModel.v4,
                    CasbinRuleModel.v5,
                )
            ).all()
        for ptype, v0, v1, v2, v3, v4, v5 in rows:
            rule = [value for value in (v0, v1, v2, v3, v4, v5) if value is not None]
            if not rule:
                continue
            model.add_policy("p" if ptype.startswith("p") else "g", ptype, rule)

    def load_filtered_policy(self, model, filter) -> None:  # pragma: no cover - 未使用过滤加载
        self.load_policy(model)

    # -- 写 ---------------------------------------------------------------
    def save_policy(self, model) -> None:
        with self._session_factory() as session:
            session.execute(delete(CasbinRuleModel))
            for ptype, rule in _iter_model_rules(model):
                session.add(_to_row(ptype, rule))
            session.commit()

    def add_policy(self, sec: str, ptype: str, rule: Sequence[str]) -> None:
        with self._session_factory() as session:
            session.add(_to_row(ptype, rule))
            session.commit()

    def remove_policy(self, sec: str, ptype: str, rule: Sequence[str]) -> None:
        with self._session_factory() as session:
            session.execute(delete(CasbinRuleModel).where(*_row_filters(ptype, rule)))
            session.commit()

    def remove_filtered_policy(self, sec: str, ptype: str, field_index: int, *field_values) -> None:
        columns = ["v0", "v1", "v2", "v3", "v4", "v5"]
        conditions = [CasbinRuleModel.ptype == ptype]
        for offset, value in enumerate(field_values):
            if value is None or value == "":
                continue
            idx = field_index + offset
            if idx >= len(columns):
                break
            conditions.append(getattr(CasbinRuleModel, columns[idx]) == value)
        with self._session_factory() as session:
            session.execute(delete(CasbinRuleModel).where(*conditions))
            session.commit()


def _to_row(ptype: str, rule: Sequence[str]) -> CasbinRuleModel:
    values = list(rule) + [None] * (6 - len(rule))
    return CasbinRuleModel(
        ptype=ptype,
        v0=str(values[0]) if values[0] is not None else None,
        v1=str(values[1]) if values[1] is not None else None,
        v2=str(values[2]) if values[2] is not None else None,
        v3=str(values[3]) if values[3] is not None else None,
        v4=str(values[4]) if values[4] is not None else None,
        v5=str(values[5]) if values[5] is not None else None,
    )


def _row_filters(ptype: str, rule: Sequence[str]):
    columns = ["v0", "v1", "v2", "v3", "v4", "v5"]
    conditions = [CasbinRuleModel.ptype == ptype]
    for idx, value in enumerate(rule[: len(columns)]):
        conditions.append(getattr(CasbinRuleModel, columns[idx]) == value)
    return tuple(conditions)


def _iter_model_rules(model) -> list[tuple[str, list[str]]]:
    rules: list[tuple[str, list[str]]] = []
    for sec in ("p", "g"):
        if sec not in model.model.keys():
            continue
        for ptype, ast in model.model[sec].items():
            for rule in ast.policy:
                rules.append((ptype, list(rule)))
    return rules


class PermissionService:
    """Casbin enforcer 的薄封装：单例加载 + 用户维度的判定入口。"""

    def __init__(self) -> None:
        from app.db.session import SessionLocal

        self._adapter = SQLAlchemyAdapter(SessionLocal)
        self._enforcer = casbin.Enforcer(str(MODEL_PATH), self._adapter)
        self._enforcer.enable_auto_save(True)
        self._loaded_at = time.monotonic()
        self._lock = threading.Lock()

    # -- 生命周期 ---------------------------------------------------------
    @property
    def enforcer(self) -> casbin.Enforcer:
        return self._enforcer

    def invalidate(self) -> None:
        """标记缓存过期；下一次判定前重新从数据库加载。

        若在异步上下文（事件循环运行中）且 Redis 可用，同时向
        ``POLICY_INVALIDATION_CHANNEL`` 广播 —— 其他 worker 实例的
        listener 收到后立即 reload，把多实例策略可见延迟从最长 5s
        压到毫秒级（3H 档 A 缓存一致性）。广播失败不影响本进程失效。
        """
        self._loaded_at = 0.0
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return  # 同步上下文（CLI / 线程池）：兜底 reload 间隔覆盖
        try:
            from app.core.redis import get_redis, is_redis_memory

            if is_redis_memory():
                return  # 单进程内存模式：没有"其他实例"需要通知
            redis = get_redis()
            loop.create_task(redis.publish(POLICY_INVALIDATION_CHANNEL, "invalidate"))
        except Exception:  # noqa: BLE001 —— 广播失败不影响本进程失效
            logger.debug("policy invalidation broadcast failed", exc_info=True)

    def reload(self) -> None:
        with self._lock:
            self._enforcer.load_policy()
            self._loaded_at = time.monotonic()

    def _maybe_reload(self) -> None:
        if time.monotonic() - self._loaded_at > POLICY_RELOAD_INTERVAL_SECONDS:
            self.reload()

    # -- 判定 -------------------------------------------------------------
    def enforce(self, subject: str, domains: Sequence[str], obj: str, action: str) -> bool:
        self._maybe_reload()
        for domain in domains:
            try:
                if self._enforcer.enforce(subject, domain, obj, action):
                    return True
            except Exception:  # noqa: BLE001 -- 策略异常一律按拒绝处理，不放大故障
                logger.exception("casbin enforce failed: sub=%s dom=%s obj=%s act=%s", subject, domain, obj, action)
                return False
        return False

    def enforce_for_user(
        self,
        user: UserModel | None,
        action: str,
        resource_type: str,
        resource_id: Any = None,
        domains: Sequence[str] | None = None,
    ) -> bool:
        """用户维度的权限判定（deps.require_permission / require_kb_access 的唯一入口）。

        - 管理类角色（admin/superadmin，is_admin_like）快速放行 —— 与
          require_admin 的既有行为一致，即使策略表为空也不会把管理员锁在
          门外。原先只认字面 "admin"，superadmin 会被 Casbin 拒之门外
          （双轨权限漂移 3H 档 A）。
        - 「自身资源」：resource_type=user 且 resource_id 为本人时放行，
          对应设计稿里的 "user 自身资源"；
        - ``domains`` 缺省时用请求者自己的域（本部门域 + global）；
          **行级资源**（知识库）必须传入资源自己的域，见 ``knowledge_base_domains``；
        - 其余走 Casbin。
        """
        if user is None:
            return False
        if is_admin_like(user.role):
            return True
        if resource_type == "user" and str(resource_id) == str(user.id):
            return True
        return self.enforce(
            subject_for_user(user),
            list(domains) if domains is not None else domains_for_user(user),
            build_object(resource_type, resource_id),
            action,
        )

    def feature_unconfigured(self, feature: str) -> bool:
        """该功能项是否**从未被配置**（没有任何一条涉及它的策略）。

        用于新功能上线的向后兼容：新加的 feature 门禁在管理员尚未配置前
        默认放行（保持升级前行为），一旦有人显式授权/收权，就严格按策略走。
        否则「升级即断供」—— 存量普通用户在升级瞬间失去刚上线的能力。

        判定只看 ``p`` 策略里 obj 为 ``feature:<name>``（或通配 ���``*``/``feature:*``）
        的规则；g（角色归属）不参与。
        """
        target = f"feature:{feature}"
        for rule in self.get_policy():
            # p, sub, dom, obj, act
            # 注意：`p, admin, *, *, *` 这种**管理员通配**不算「配置过」——
            # 它存在于所有部署里（用于 admin 全权），若把它算进去，
            # feature_unconfigured 永远返回 False，兼容保护形同虚设。
            # 只认显式写到该 feature 名上的规则（或 feature:* 前缀通配）。
            if len(rule) >= 3 and rule[2] in (target, "feature:*"):
                return False
        return True

    # -- 策略维护 ---------------------------------------------------------
    def add_named_policy(self, ptype: str, *params: str) -> bool:
        """写一条规则（ptype 显式传入，"p" 为权限、"g" 为角色归属）。

        pycasbin 的 ``add_named_policy`` 内部写死了 sec="p"（KeyError: 'g'），
        所以 g 规则必须走 ``add_named_grouping_policy``。
        """
        if ptype.startswith("g"):
            added = self._enforcer.add_named_grouping_policy(ptype, *params)
        else:
            added = self._enforcer.add_named_policy(ptype, *params)
        if added:
            # 必须走 invalidate()：它既清本地缓存（_loaded_at=0）也广播给
            # 其它 worker。原实现写 self._loaded_at=now 反而标记「刚加载过」，
            # 导致跨实例变更最长 5s 才被轮询发现、Redis 监听器永远收不到消息。
            self.invalidate()
        return added

    def remove_named_policy(self, ptype: str, *params: str) -> bool:
        if ptype.startswith("g"):
            removed = self._enforcer.remove_named_grouping_policy(ptype, *params)
        else:
            removed = self._enforcer.remove_named_policy(ptype, *params)
        if removed:
            self.invalidate()
        return removed

    def add_policy(self, *params: str) -> bool:
        return self.add_named_policy("p", *params)

    def remove_policy(self, *params: str) -> bool:
        return self.remove_named_policy("p", *params)

    def add_policies(self, rules: Sequence[Sequence[str]]) -> None:
        added = self._enforcer.add_policies(list(rules))
        if added:
            self.invalidate()

    def remove_filtered_policy(self, field_index: int, *field_values) -> bool:
        removed = self._enforcer.remove_filtered_policy(field_index, *field_values)
        if removed:
            self.invalidate()
        return removed

    def remove_filtered_grouping_policy(self, field_index: int, *field_values) -> bool:
        removed = self._enforcer.remove_filtered_grouping_policy(field_index, *field_values)
        if removed:
            self.invalidate()
        return removed

    def get_policy(self) -> list[list[str]]:
        return [list(rule) for rule in self._enforcer.get_policy()]

    def get_named_policy(self, ptype: str) -> list[list[str]]:
        return [list(rule) for rule in self._enforcer.get_named_policy(ptype)]

    def get_grouping_policy(self) -> list[list[str]]:
        return [list(rule) for rule in self._enforcer.get_grouping_policy()]

    def get_roles_for_user(self, subject: str, domain: str = "*") -> list[str]:
        """主体的**直接**角色（不展开继承）。

        直接读 grouping policy 而不用 ``Enforcer.get_roles_for_user``：
        后者在省略 domain 参数时按空域查询，取不到 ``g, user:1, admin, *``
        这类全局域绑定，容易读出「明明授权了却查不到角色」的假象。
        """
        return [
            rule[1]
            for rule in self.get_grouping_policy()
            if len(rule) >= 2
            and rule[0] == subject
            and (domain == "*" or (len(rule) > 2 and rule[2] == domain))
        ]

    def add_role_for_user(self, user: str, role: str, domain: str = "*") -> bool:
        """授予角色（域感知）。

        pycasbin 的 ``Enforcer.add_role_for_user`` 只接受两段参数，域版本要走
        底层的 ``add_grouping_policy(user, role, domain)`` —— 后者同样会触发
        adapter 落库与 role link 重建。
        """
        added = self._enforcer.add_grouping_policy(user, role, domain)
        if added:
            self.invalidate()
        return added

    def delete_role_for_user(self, user: str, role: str, domain: str = "*") -> bool:
        removed = self._enforcer.remove_grouping_policy(user, role, domain)
        if removed:
            self.invalidate()
        return removed

    # -- 引导 -------------------------------------------------------------
    def ensure_default_policies(self) -> None:
        """幂等写入内置策略与内置角色（可重复执行）。"""
        for sub, dom, obj, act in DEFAULT_POLICIES:
            self.add_policy(sub, dom, obj, act)
        seed_builtin_roles()


def seed_builtin_roles(session: Session | None = None) -> None:
    """把内置角色写进 ``roles`` 表（幂等 upsert）。"""
    from app.db.session import SessionLocal

    owns_session = session is None
    db = session or SessionLocal()
    try:
        for slug, name, description in BUILTIN_ROLES:
            existing = db.scalar(select(RoleModel).where(RoleModel.slug == slug))
            if existing is None:
                db.add(
                    RoleModel(
                        name=name,
                        slug=slug,
                        description=description,
                        is_builtin=True,
                        is_active=True,
                    )
                )
            else:
                existing.name = name
                existing.description = description
                existing.is_builtin = True
                existing.is_active = True
        db.commit()
    finally:
        if owns_session:
            db.close()


_service: PermissionService | None = None
_service_lock = threading.Lock()


def get_permission_service() -> PermissionService:
    """懒加载单例。首次调用会从 casbin_rule 加载全部策略。"""
    global _service
    if _service is None:
        with _service_lock:
            if _service is None:
                _service = PermissionService()
    return _service


def reset_permission_service() -> None:
    """丢弃单例（测试用；下次访问重新从数据库加载）。"""
    global _service
    with _service_lock:
        _service = None


_policy_listener_task: asyncio.Task | None = None


async def start_policy_listener() -> None:
    """订阅策略失效广播（应用 lifespan 启动）。

    其他实例改策略 → invalidate() 发布消息 → 本进程立即 reload。
    内存 Redis（单进程）模式下没有跨实例需求，直接跳过。
    """
    global _policy_listener_task
    from app.core.redis import get_redis, is_redis_memory

    if is_redis_memory():
        return
    redis = get_redis()

    async def _listen() -> None:
        pubsub = None
        try:
            pubsub = redis.pubsub()
            await pubsub.subscribe(POLICY_INVALIDATION_CHANNEL)
            async for message in pubsub.listen():
                if isinstance(message, dict) and message.get("type") == "message":
                    service = get_permission_service()
                    service.reload()
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 —— listener 挂掉只退化到兜底间隔
            logger.exception("policy invalidation listener stopped")

    _policy_listener_task = asyncio.get_running_loop().create_task(_listen())


async def stop_policy_listener() -> None:
    """关闭失效广播 listener（应用 lifespan 关停）。"""
    global _policy_listener_task
    if _policy_listener_task is not None and not _policy_listener_task.done():
        _policy_listener_task.cancel()
        try:
            await _policy_listener_task
        except asyncio.CancelledError:
            pass
    _policy_listener_task = None


def ensure_default_policies() -> None:
    """应用启动时调用：幂等写入内置策略 + 内置角色 + 受限功能锚点。"""
    service = get_permission_service()
    for sub, dom, obj, act in DEFAULT_POLICIES:
        service.add_policy(sub, dom, obj, act)
    for feature in DEFAULT_RESTRICTED_FEATURES:
        # 幂等：add_named_policy 按存在性去重
        service.add_policy(ROLE_ADMIN, "*", f"feature:{feature}", ACTION_READ)
    seed_builtin_roles()


def assign_default_role_for_user(user: UserModel) -> None:
    """新用户的默认角色绑定（幂等）。

    admin → ``g, user:N, admin, *``（全局域，不受部门影响）
    其他  → ``g, user:N, user, global``（普通用户基线角色）
    """
    service = get_permission_service()
    subject = subject_for_user(user)
    if is_admin_like(user.role):
        service.add_role_for_user(subject, ROLE_ADMIN, "*")
    else:
        service.add_role_for_user(subject, ROLE_USER, GLOBAL_DOMAIN)
