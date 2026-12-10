#!/usr/bin/env python3
"""Register PPT layout templates: rebuild ``layouts_index.json`` + README quick index.

Why this script exists
----------------------
``data/layouts/`` is a **directory-per-template** library: 17 template folders,
each with SVG pages plus a ``design_spec.md`` that already states the use cases,
design tone and primary colour. Two derived artifacts describe that library:

  1. ``data/layouts/layouts_index.json`` — slim machine lookup (summary/keywords)
  2. the ``<!-- quick-index:begin -->`` table in ``data/layouts/README.md``

Both were maintained by hand, so they drifted: the index kept 17 entries while
only 10 template directories shipped (the 7 Chinese enterprise templates —
中国电建 / 中汽研 / 招商银行 / 重庆大学 — were restored later), and a model that
picked a template path straight from the index landed on a missing directory.

``design_spec.md`` is the single source of truth. This script derives both
artifacts from it, so adding or deleting a template directory needs one command:

    uv run python scripts/register_layout_template.py            # all templates
    uv run python scripts/register_layout_template.py 招商银行    # one template

Idempotent: running it twice changes nothing when the specs are unchanged.

Exit code is non-zero only on a hard failure (missing spec field, bad hex) so it
can gate CI.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path

LAYOUTS_DIR = Path(__file__).resolve().parents[2] / "data" / "layouts"
INDEX_PATH = LAYOUTS_DIR / "layouts_index.json"
README_PATH = LAYOUTS_DIR / "README.md"

TABLE_HEADER = (
    "| Template Name | Category | Use Cases | Primary Color | Design Tone |\n"
    "|---------------|----------|-----------|---------------|-------------|\n"
)
TABLE_BEGIN = "<!-- quick-index:begin -->"
TABLE_END = "<!-- quick-index:end -->"

_HEX_RE = re.compile(r"`(#[0-9A-Fa-f]{6})`")
_FIELD_RE = r"\|\s*\*\*{name}\*\*\s*\|([^|]*)\|"


def _clean_cell(value: str) -> str:
    """Strip markdown emphasis and stray whitespace from a table cell."""
    return re.sub(r"\*\*", "", value).strip()


def _field(spec: str, name: str) -> str:
    match = re.search(_FIELD_RE.format(name=re.escape(name)), spec)
    if match is None:
        raise ValueError(f"design_spec.md is missing the `{name}` row")
    return _clean_cell(match.group(1))


def _keywords(tone: str) -> list[str]:
    """Split a design-tone cell into keyword tokens.

    Specs use three separators: commas for tone lists, a middle dot for
    marketing-style triads (``Academically grounded · Mountain City charm ·
    Modern minimalism``), and a slash for merged pairs
    (``telecom/enterprise style`` → ``telecom``, ``enterprise style``).
    """
    parts = re.split(r"[,·/]", tone)
    return [p.strip() for p in parts if p.strip()]


def parse_spec(template_dir: Path) -> dict:
    """Derive one index entry (+ README row data) from ``design_spec.md``."""
    spec_path = template_dir / "design_spec.md"
    if not spec_path.is_file():
        raise FileNotFoundError(f"{template_dir.name}: design_spec.md not found")
    spec = spec_path.read_text(encoding="utf-8")

    summary = _field(spec, "Use Cases")
    tone = _field(spec, "Design Tone")
    keywords = _keywords(tone)

    hexes = _HEX_RE.findall(spec)
    if not hexes:
        raise ValueError(f"{template_dir.name}: design_spec.md has no `#RRGGBB` colour")
    # The first hex in a spec is the brand/primary colour (colour scheme table
    # lists it first, before supporting neutrals).
    primary = hexes[0].upper()

    category = "General"
    match = re.search(r"\|\s*\*\*Category\*\*\s*\|([^|]*)\|", spec)
    if match:
        category = _clean_cell(match.group(1)) or category

    return {
        "id": template_dir.name,
        "summary": summary,
        "keywords": keywords,
        "tone_text": tone,
        "primary": primary,
        "category": category,
    }


def collect_template_dirs() -> list[Path]:
    if not LAYOUTS_DIR.is_dir():
        raise FileNotFoundError(f"layout library not found: {LAYOUTS_DIR}")
    return sorted(
        p
        for p in LAYOUTS_DIR.iterdir()
        if p.is_dir() and not p.name.startswith((".", "_"))
    )


def build_index(entries: list[dict]) -> dict:
    return {
        e["id"]: {"summary": e["summary"], "keywords": e["keywords"]}
        for e in sorted(entries, key=lambda e: e["id"])
    }


def build_table(entries: list[dict]) -> str:
    lines = [TABLE_BEGIN, TABLE_HEADER.rstrip("\n")]
    for e in sorted(entries, key=lambda e: e["id"]):
        lines.append(
            f"| `{e['id']}` | {e['category']} | {e['summary']} "
            f"| `{e['primary']}` | {e['tone_text']} |"
        )
    lines.append(TABLE_END)
    return "\n".join(lines)


def update_readme(table: str) -> bool:
    """Replace the quick-index block in README.md. Returns True when changed."""
    if not README_PATH.is_file():
        print(f"[WARN] {README_PATH} not found — skipping quick-index refresh")
        return False
    readme = README_PATH.read_text(encoding="utf-8")
    start = readme.find(TABLE_BEGIN)
    end = readme.find(TABLE_END)
    if start == -1 or end == -1 or end < start:
        print(f"[WARN] quick-index markers not found in {README_PATH.name} — skipping")
        return False
    end += len(TABLE_END)
    new_readme = readme[:start] + table + readme[end:]
    if new_readme == readme:
        return False
    README_PATH.write_text(new_readme, encoding="utf-8")
    return True


def main(argv: list[str]) -> int:
    only = argv[1] if len(argv) > 1 else None

    dirs = collect_template_dirs()
    if only:
        dirs = [d for d in dirs if d.name == only]
        if not dirs:
            print(f"[ERROR] template not found: {only}")
            return 1

    entries: list[dict] = []
    errors = 0
    for d in dirs:
        try:
            entries.append(parse_spec(d))
        except (ValueError, FileNotFoundError) as exc:
            print(f"[ERROR] {exc}")
            errors += 1

    if errors:
        print(f"\n{errors} template(s) failed to parse; nothing was written.")
        return 1

    # Partial registration merges into the existing index instead of pruning it.
    if only:
        existing = json.loads(INDEX_PATH.read_text(encoding="utf-8")) if INDEX_PATH.is_file() else {}
        index = dict(existing)
        for e in entries:
            index[e["id"]] = {"summary": e["summary"], "keywords": e["keywords"]}
        index = dict(sorted(index.items()))
        table_entries = None  # README refresh needs the full set
    else:
        index = build_index(entries)
        table_entries = entries

    changed = False
    if not INDEX_PATH.is_file() or json.loads(INDEX_PATH.read_text(encoding="utf-8")) != index:
        INDEX_PATH.write_text(
            json.dumps(index, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        changed = True
        print(f"[OK] wrote {INDEX_PATH.relative_to(LAYOUTS_DIR.parent.parent)} ({len(index)} entries)")

    if table_entries is not None:
        if update_readme(build_table(table_entries)):
            changed = True
            print(f"[OK] refreshed quick index in {README_PATH.relative_to(LAYOUTS_DIR.parent.parent)}")

    if not changed:
        print(f"[SKIP] already up to date ({len(index)} entries)")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
