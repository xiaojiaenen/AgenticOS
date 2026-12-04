"""回归：归属校验的单一实现（§8.7）。

背景：归属校验此前在四处各写一遍，口径互不相同：

| 位置 | 写法 | 隐含语义 |
|---|---|---|
| `endpoints/llmops.py` | `not is_admin_like(role) and profile.owner_id != uid` | 管理员可越过 |
| `published_item_service.py` | `not is_admin and owner_id != user_id` | 管理员可越过 |
| `app_platform/service.py` | `owner_id is not None and owner_id != uid` | **`None` 放行** |
| `knowledge/acl.py` | `kb.owner_id is not None and kb.owner_id == user.id` | 同上但方向相反 |

差异后果：`owner_id is None`（历史数据/系统资源）在一处是"所有人可访问"、
另一处是"无人可访问"；管理员绕过也是有的地方有、有的地方没有。

修法：`app/services/ownership.py` 提供唯一判定入口，把每种差异做成
**显式参数**（`is_admin` / `allow_unowned`），调用方必须明确表态。
"""
from __future__ import annotations

import inspect

import pytest

from app.services.ownership import can_access_any, can_access_resource


class TestBasicOwnership:
    def test_owner_can_access(self):
        assert can_access_resource(owner_id=1, user_id=1) is True

    def test_non_owner_denied(self):
        assert can_access_resource(owner_id=1, user_id=2) is False

    def test_admin_can_access_others(self):
        assert can_access_resource(owner_id=1, user_id=2, is_admin=True) is True

    def test_anonymous_denied(self):
        assert can_access_resource(owner_id=1, user_id=None) is False

    def test_anonymous_admin_allowed(self):
        """管理员标志优先于匿名判定（系统任务等场景）。"""
        assert can_access_resource(owner_id=1, user_id=None, is_admin=True) is True


class TestUnownedResources:
    """`owner_id is None` 的两种语义必须显式声明。"""

    def test_unowned_denied_by_default(self):
        """默认拒绝 —— 无法确认归属就不放行（fail-closed）。"""
        assert can_access_resource(owner_id=None, user_id=2) is False

    def test_unowned_allowed_when_declared(self):
        """系统内置资源：显式声明 allow_unowned=True 才放行。"""
        assert can_access_resource(owner_id=None, user_id=2, allow_unowned=True) is True

    def test_unowned_anonymous_denied_by_default(self):
        assert can_access_resource(owner_id=None, user_id=None) is False


class TestIdTypeCoercion:
    """id 在不同层可能是 int 或 str（app_platform 的 owner_id 存 str）。"""

    def test_int_vs_str_same_id(self):
        assert can_access_resource(owner_id=1, user_id="1") is True
        assert can_access_resource(owner_id="1", user_id=1) is True

    def test_int_vs_str_different_id(self):
        assert can_access_resource(owner_id=1, user_id="2") is False

    def test_zero_id_is_not_none(self):
        """`0` 是有效 id，不能被当成"无归属"。"""
        assert can_access_resource(owner_id=0, user_id=0) is True
        assert can_access_resource(owner_id=0, user_id=1) is False


class TestMultiOwner:
    """多归属者场景（文档上传者或知识库 owner）。"""

    def test_any_match_allows(self):
        assert can_access_any([1, 2], user_id=2) is True

    def test_no_match_denies(self):
        assert can_access_any([1, 2], user_id=3) is False

    def test_admin_bypasses(self):
        assert can_access_any([1, 2], user_id=3, is_admin=True) is True

    def test_none_entries_skipped(self):
        """列表里有 None 时不影响其它归属者命中。"""
        assert can_access_any([None, 2], user_id=2) is True

    def test_empty_list_denies(self):
        assert can_access_any([], user_id=2) is False

    def test_all_none_denies_by_default(self):
        assert can_access_any([None, None], user_id=2) is False


class TestCallSitesUseHelper:
    """源码级：已改造的调用点不能再有手写比较。"""

    @pytest.mark.parametrize(
        "path,marker",
        [
            ("app/api/v1/endpoints/llmops.py", "can_access_resource"),
            ("app/api/v1/endpoints/tasks.py", "can_access_any"),
            ("app/services/published_item_service.py", "can_access_resource"),
        ],
    )
    def test_uses_helper(self, path, marker):
        from pathlib import Path

        src = (Path(__file__).resolve().parents[1] / path).read_text(encoding="utf-8")
        assert marker in src, f"{path} 未使用统一归属判定"

    def test_no_handwritten_owner_comparison_in_llmops(self):
        """llmops 不该再有 `owner_id != current_user.id` 手写比较。"""
        from pathlib import Path

        src = (
            Path(__file__).resolve().parents[1]
            / "app"
            / "api"
            / "v1"
            / "endpoints"
            / "llmops.py"
        ).read_text(encoding="utf-8")
        code = "\n".join(
            line for line in src.splitlines() if not line.lstrip().startswith("#")
        )
        assert "profile.owner_id != current_user.id" not in code

    def test_tasks_does_not_widen_admin(self):
        """tasks.py 原本没有管理员绕过，改造后不能悄悄放宽。"""
        from pathlib import Path

        src = (
            Path(__file__).resolve().parents[1]
            / "app"
            / "api"
            / "v1"
            / "endpoints"
            / "tasks.py"
        ).read_text(encoding="utf-8")
        # 找到 can_access_any 的调用块，确认没有传 is_admin
        idx = src.find("can_access_any(")
        while idx != -1:
            block = src[idx : idx + 250]
            assert "is_admin=" not in block, (
                "tasks.py 的归属校验加了 is_admin —— 原逻辑没有管理员绕过，"
                "这是放宽权限"
            )
            idx = src.find("can_access_any(", idx + 1)


class TestHelperIsPure:
    def test_no_side_effects(self):
        """纯函数：多次调用结果一致，不改参数。"""
        args = {"owner_id": 1, "user_id": 2, "is_admin": False}
        r1 = can_access_resource(**args)
        r2 = can_access_resource(**args)
        assert r1 == r2 == False  # noqa: E712
        assert args == {"owner_id": 1, "user_id": 2, "is_admin": False}

    def test_does_not_raise(self):
        """不抛异常：各层错误契约不同（HTTPException / ValueError / AppForbidden）。"""
        src = inspect.getsource(can_access_resource)
        code = "\n".join(
            line
            for line in src.splitlines()
            if not line.lstrip().startswith("#") and '"""' not in line
        )
        assert "raise " not in code
