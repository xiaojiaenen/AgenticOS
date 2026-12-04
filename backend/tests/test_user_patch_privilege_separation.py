"""回归：`PATCH /users/{id}` 改角色/重置密码必须分离权限（P1-2）。

背景：该端点此前只要求 `user:edit`，而它能同时：
- 改任意用户的 `role`（包括把自己之外的人提成 superadmin）
- 重置任意用户的密码（**等同于账号接管**，可重置 superadmin）

`user:role` 权限点本来就是为了分离「能改资料」与「能动权限」而存在的，
但没有任何端点消费它 —— 典型假开关。

修法：
- 改 `role` → 额外要求 `user:role`
- 重置**他人**密码 → 额外要求 `user:role`（账号接管风险等同）
- 重置密码时禁止操作权限高于自己的用户（防 admin 接管 superadmin）
"""
from __future__ import annotations

from pathlib import Path

SOURCE = (
    Path(__file__).resolve().parents[1] / "app" / "api" / "v1" / "endpoints" / "users.py"
)


def _code_only() -> str:
    return "\n".join(
        line
        for line in SOURCE.read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    )


def _update_user_block() -> str:
    code = _code_only()
    idx = code.find("def update_user(")
    assert idx != -1, "未找到 update_user"
    # 到下一个顶层 def 为止
    nxt = code.find("\n@router.", idx)
    return code[idx : nxt if nxt != -1 else idx + 6000]


def test_role_change_requires_user_role_point():
    """改角色必须校验 user:role。"""
    block = _update_user_block()
    role_idx = block.find("if payload.role is not None:")
    assert role_idx != -1, "未找到角色处理分支"
    segment = block[role_idx : role_idx + 900]
    assert 'has_permission(db, current_user, "user:role")' in segment, (
        "改角色没有校验 user:role —— user:edit 可以顺带提权"
    )


def test_password_reset_requires_user_role_point():
    """重置他人密码必须校验 user:role（账号接管风险）。"""
    block = _update_user_block()
    pwd_idx = block.find("if payload.password is not None:")
    assert pwd_idx != -1, "未找到密码处理分支"
    segment = block[pwd_idx : pwd_idx + 1200]
    assert 'has_permission' in segment and '"user:role"' in segment, (
        "重置他人密码没有校验 user:role —— 可接管任意账号"
    )


def test_cannot_reset_higher_privileged_password():
    """不能重置权限高于自己的用户的密码。"""
    block = _update_user_block()
    assert "_caps(user.role) <= _caps(current_user.role)" in block or (
        "capabilities_for" in block and "不能重置权限高于自己" in SOURCE.read_text(encoding="utf-8")
    )


def test_has_permission_imported():
    src = SOURCE.read_text(encoding="utf-8")
    assert "from app.services.permission_checker import has_permission" in src
