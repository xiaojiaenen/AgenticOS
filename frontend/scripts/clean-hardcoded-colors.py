"""按方案 §9 的映射表清理硬编码浅色类（用户决策 8）。

只替换**未配 dark:** 的行（配了 dark: 的是合法双轨写法）。
"""
import re
import sys
import pathlib

# §9 映射表：硬编码 → token
MAP = [
    # 文字
    (r"\btext-zinc-700\b", "text-[var(--foreground)]"),
    (r"\btext-slate-700\b", "text-[var(--foreground)]"),
    (r"\btext-zinc-600\b", "text-[var(--foreground)]"),
    (r"\btext-slate-600\b", "text-[var(--foreground)]"),
    (r"\btext-zinc-500\b", "text-[var(--muted-foreground)]"),
    (r"\btext-slate-500\b", "text-[var(--muted-foreground)]"),
    (r"\btext-zinc-400\b", "text-[var(--muted-foreground)]"),
    (r"\btext-slate-400\b", "text-[var(--muted-foreground)]"),
    (r"\btext-zinc-800\b", "text-[var(--foreground)]"),
    (r"\btext-zinc-900\b", "text-[var(--foreground)]"),
    (r"\btext-slate-800\b", "text-[var(--foreground)]"),
    (r"\btext-slate-900\b", "text-[var(--foreground)]"),
    # gray 系列（同上语义）
    (r"\btext-gray-900\b", "text-[var(--foreground)]"),
    (r"\btext-gray-800\b", "text-[var(--foreground)]"),
    (r"\btext-gray-700\b", "text-[var(--foreground)]"),
    (r"\btext-gray-600\b", "text-[var(--foreground)]"),
    (r"\btext-gray-500\b", "text-[var(--muted-foreground)]"),
    (r"\btext-gray-400\b", "text-[var(--muted-foreground)]"),
    # 底色
    (r"\bbg-white\b", "bg-[var(--surface-1)]"),
    (r"\bbg-zinc-50\b", "bg-[var(--surface-2)]"),
    (r"\bbg-slate-50\b", "bg-[var(--surface-2)]"),
    (r"\bbg-zinc-100\b", "bg-[var(--surface-2)]"),
    (r"\bbg-slate-100\b", "bg-[var(--surface-2)]"),
    # 边框
    (r"\bborder-zinc-200\b", "border-[var(--border-subtle)]"),
    (r"\bborder-slate-200\b", "border-[var(--border-subtle)]"),
    (r"\bborder-zinc-300\b", "border-[var(--border-medium)]"),
    (r"\bborder-slate-300\b", "border-[var(--border-medium)]"),
    (r"\bborder-zinc-900\b", "border-[var(--border-strong)]"),
    (r"\bborder-zinc-800\b", "border-[var(--border-strong)]"),
    (r"\bborder-gray-200\b", "border-[var(--border-subtle)]"),
    (r"\bborder-gray-300\b", "border-[var(--border-medium)]"),
    # hover 变体
    (r"\bhover:bg-zinc-50\b", "hover:bg-[var(--surface-2)]"),
    (r"\bhover:bg-zinc-100\b", "hover:bg-[var(--surface-2)]"),
    (r"\bhover:bg-slate-50\b", "hover:bg-[var(--surface-2)]"),
    (r"\bhover:text-zinc-700\b", "hover:text-[var(--foreground)]"),
    (r"\bhover:text-zinc-900\b", "hover:text-[var(--foreground)]"),
    (r"\bhover:border-zinc-300\b", "hover:border-[var(--border-medium)]"),
]

COMPILED = [(re.compile(p), r) for p, r in MAP]


def has_dark(line: str, lines: list[str], idx: int) -> bool:
    """同一行或前后一行出现 dark: 视为已配对。"""
    ctx = "\n".join(lines[max(0, idx - 1) : idx + 2])
    return "dark:" in ctx


def should_skip(line: str) -> bool:
    s = line.strip()
    return s.startswith("//") or s.startswith("*") or s.startswith("/*")


def main(dry_run: bool = True) -> int:
    changed_files = 0
    changed_lines = 0
    for path in pathlib.Path("src").rglob("*.tsx"):
        # 跳过测试文件：测试里的颜色类名是**断言数据**，替换会破坏断言
        # （实测误改后 adminTabPermissions 等 7 个测试失败）。
        if "__tests__" in path.parts or path.name.endswith(".test.tsx"):
            continue
        original = path.read_text(encoding="utf-8")
        lines = original.splitlines(keepends=True)
        out = []
        file_changed = False
        for i, line in enumerate(lines):
            if should_skip(line) or has_dark(line, lines, i):
                out.append(line)
                continue
            new = line
            for pat, repl in COMPILED:
                new = pat.sub(repl, new)
            if new != line:
                file_changed = True
                changed_lines += 1
            out.append(new)
        if file_changed:
            changed_files += 1
            if not dry_run:
                path.write_text("".join(out), encoding="utf-8")
    print(f"{'[dry-run] ' if dry_run else ''}files={changed_files} lines={changed_lines}")
    return 0


if __name__ == "__main__":
    main(dry_run="--apply" not in sys.argv)
