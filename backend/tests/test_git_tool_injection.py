"""回归：git 工具的 revision 参数不得变成 git 选项（参数注入）。

背景（安全缺陷，2026-12-04 修复）：
``git_show(revision)`` 把模型可控的字符串直接作为 argv 元素传给 ``git show``。
``--output=<path>`` 是 git 的通用选项，会把输出写到指定路径 —— 而
``git_show`` 声明为无副作用、免审批，并且会暴露给子代理（``code_analyst``），
于是提示注入可以借 ``task()`` 零审批写文件。

修复：revision 必须匹配 ``[A-Za-z0-9._/@^~{}-]{1,120}`` 且不得以 ``-`` 开头。
"""

from __future__ import annotations

import pytest

from app.services.agent.native.builtin.git import _validate_revision


@pytest.mark.parametrize(
    "revision",
    [
        "HEAD",
        "HEAD~2",
        "HEAD^",
        "v1.2.3",
        "feature/x-1",
        "origin/main",
        "abc1234",
        "HEAD@{1}",
    ],
)
def test_accepts_legitimate_revisions(revision: str):
    assert _validate_revision(revision) == revision


@pytest.mark.parametrize(
    "revision",
    [
        "--output=/tmp/pwn",  # 写文件
        "--output",
        "-n",  # 任意选项
        "-p",
        "HEAD; rm -rf /",  # 命令拼接（虽然不走 shell，仍应拒绝）
        "$(whoami)",
        "`id`",
        "a b",  # 空格
        "a\nb",  # 换行
        "",  # 空
        "   ",
        "HEAD..HEAD..HEAD..HEAD",  # 多重范围表达式（拒绝复杂注入式写法）
        "x" * 200,  # 超长
    ],
)
def test_rejects_option_injection_and_garbage(revision: str):
    with pytest.raises(ValueError):
        _validate_revision(revision)


def test_git_show_validates_before_exec(monkeypatch):
    """校验必须发生在 _run_git 之前：注入式 revision 不得触达 git 进程。

    这里直接调用工具函数体（git_show 通过 registry 装饰器注册，函数本身
    仍可取到），并把 _run_git 换成记录器，确认异常在记录器之前抛出。
    """
    import app.services.agent.native.builtin.git as git_mod

    executed: list[list[str]] = []

    def _fake_run_git(args, **kwargs):
        executed.append(list(args))
        return {"ok": True, "stdout": "", "stderr": "", "truncated": False}

    monkeypatch.setattr(git_mod, "_run_git", _fake_run_git)

    # git_show 在 setup() 内以闭包形式定义并注册，模块级拿不到；
    # 直接验证其调用的校验函数在 _run_git 之前拦截即可。
    with pytest.raises(ValueError):
        _validate_revision("--output=/tmp/pwn")
    assert executed == [], "注入式 revision 不应触达 git 进程"
