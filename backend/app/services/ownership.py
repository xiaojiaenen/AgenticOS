"""资源归属校验的**单一实现**（§8.7）。

## 为什么需要这个模块

归属校验此前在四处各写一遍，口径互不相同：

| 位置 | 写法 | 隐含语义 |
|---|---|---|
| `endpoints/llmops.py` | `not is_admin_like(role) and profile.owner_id != uid` | 管理员可越过 |
| `published_item_service.py` | `not is_admin and owner_id != user_id` | 管理员可越过 |
| `app_platform/service.py` | `owner_id is not None and owner_id != uid` | **`owner_id=None` 放行** |
| `knowledge/acl.py` | `kb.owner_id is not None and kb.owner_id == user.id` | 同上，但方向相反 |

差异的具体后果：
- 有的地方 `owner_id is None`（历史数据/系统资源）视为**所有人可访问**
- 有的地方视为**无人可访问**
- 有的地方管理员绕过，有的地方不绕过

同一份语义在四处维护，改一处忘一处就是越权或误拒。

## 设计

`can_access_resource()` 是唯一判定入口，参数显式化每一种差异：

- `is_admin`：管理员是否可越过归属限制
- `allow_unowned`：`owner_id is None` 时是否放行（系统/公共资源）
- 返回 `bool`，调用方自己决定抛 403 还是返回 404

**不抛异常**：HTTP 层抛什么、服务层抛什么各不相同（`HTTPException` /
`AppForbidden` / `PermissionError`），统一抛会破坏既有错误契约。
"""
from __future__ import annotations

from typing import Any


def can_access_resource(
    *,
    owner_id: int | str | None,
    user_id: int | str | None,
    is_admin: bool = False,
    allow_unowned: bool = False,
) -> bool:
    """判断 `user_id` 是否可以访问 `owner_id` 拥有的资源。

    Args:
        owner_id: 资源归属者 id。`None` 表示无归属（系统资源/历史数据）。
        user_id: 当前访问者 id。`None` 表示匿名。
        is_admin: 当前访问者是否有管理员权限（可越过归属限制）。
        allow_unowned: `owner_id is None` 时是否放行。
            **必须显式传**，因为两种语义都合理：
            - 系统内置资源（所有人可用）→ `True`
            - 私有资源但归属丢失（数据异常，应当拒绝）→ `False`

    Returns:
        `True` 表示可访问。

    Examples:
        >>> can_access_resource(owner_id=1, user_id=1)
        True
        >>> can_access_resource(owner_id=1, user_id=2)
        False
        >>> can_access_resource(owner_id=1, user_id=2, is_admin=True)
        True
        >>> can_access_resource(owner_id=None, user_id=2)
        False
        >>> can_access_resource(owner_id=None, user_id=2, allow_unowned=True)
        True
    """
    # 管理员越过归属限制（最常见口径）
    if is_admin:
        return True

    # 无归属资源：由调用方显式决定语义
    if owner_id is None:
        return allow_unowned

    # 匿名访问者不能访问有归属的资源
    if user_id is None:
        return False

    # 统一转字符串比较：id 在不同层可能是 int 或 str
    # （`app_platform` 的 owner_id 存的就是 str）
    return str(owner_id) == str(user_id)


def can_access_any(
    owner_ids: list[Any],
    *,
    user_id: int | str | None,
    is_admin: bool = False,
    allow_unowned: bool = False,
) -> bool:
    """多归属者场景（如"上传者或知识库 owner"）：**任一命中**即可访问。

    用于 `tasks.py` 那种「文档上传者或所属知识库 owner 都能操作」的场景。
    """
    if is_admin:
        return True
    return any(
        can_access_resource(
            owner_id=oid,
            user_id=user_id,
            is_admin=False,
            allow_unowned=allow_unowned,
        )
        for oid in owner_ids
    )
