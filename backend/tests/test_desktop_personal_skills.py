"""个人 Skill 自动上传为云端个人技能 + 删除/卸载保留 SKILL.md 文件测试。

约束：
- 沉淀上传后写入 SkillModel(visibility="personal", created_by=当前用户)，并自动安装给本人；
- 同名重复保存原地更新 version 与 SKILL.md，不重复建行；
- 其他用户的目录接口看不到、也无法安装该个人技能；
- 卸载或删除个人技能只移除安装关系/软删行，绝不删除服务器磁盘上的 SKILL.md 文件；
- 软删后再次沉淀同名技能不会覆盖旧目录文件。
"""
from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.main import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "skill_storage_dir", str(tmp_path / "skills"))
    with TestClient(app) as c:
        yield c, tmp_path / "skills"


def _register(client: TestClient, label: str) -> tuple[dict, dict]:
    email = f"skill-{label}-{uuid.uuid4().hex[:8]}@example.local"
    resp = client.post("/api/v1/auth/register", json={"name": label, "email": email, "password": "secret123"})
    assert resp.status_code == 201, resp.text
    body = resp.json()
    return body["user"], {"Authorization": f"Bearer {body['access_token']}"}


def test_personal_skill_publish_install_isolation_and_delete_keeps_files(client):
    c, storage = client
    user_a, auth_a = _register(c, "pa")
    user_b, auth_b = _register(c, "pb")

    # 1. A publishes a personal skill -> auto-installed and SKILL.md written.
    r = c.post("/api/v1/desktop/personal-skills", headers=auth_a, json={
        "slug": "weekly-excel-report",
        "description": "导出周报并核对异常",
        "instruction": "1. 读取报表\n2. 导出 Excel\n3. 核对总额",
    })
    assert r.status_code == 200, r.text
    data = r.json()
    assert data["slug"] == "weekly-excel-report" and data["visibility"] == "personal"
    sid = data["id"]
    skill_md = Path(storage) / data["slug"] / "SKILL.md"
    assert skill_md.is_file(), "SKILL.md must exist on server disk"
    original_path = str(skill_md)
    assert "导出 Excel" in skill_md.read_text(encoding="utf-8")

    # Catalog for A contains it, installed, with instruction body.
    cat_a = c.get("/api/v1/desktop/catalog", headers=auth_a).json()
    mine = [s for s in cat_a["skills"] if s["id"] == sid]
    assert len(mine) == 1 and mine[0]["personal"] is True and "导出 Excel" in (mine[0]["instruction"] or "")
    assert sid in cat_a["installed_skills"]

    # 2. User B cannot see or install A's personal skill.
    cat_b = c.get("/api/v1/desktop/catalog", headers=auth_b).json()
    assert all(s["id"] != sid for s in cat_b["skills"])
    deny_install = c.post("/api/v1/desktop/install", headers=auth_b, json={
        "kind": "skill", "item_id": sid, "installed": True,
    })
    assert deny_install.status_code == 403

    # B cannot delete A's personal skill.
    deny_del = c.delete(f"/api/v1/desktop/personal-skills/{sid}", headers=auth_b)
    assert deny_del.status_code == 403 and skill_md.is_file()

    # 3. Re-publishing same slug updates in place (version bump, same file).
    r2 = c.post("/api/v1/desktop/personal-skills", headers=auth_a, json={
        "slug": "weekly-excel-report",
        "description": "更新后的周报流程",
        "instruction": "1. 新步骤",
    })
    assert r2.status_code == 200, r2.text
    assert r2.json()["id"] == sid and r2.json()["version"] == data["version"] + 1
    assert "新步骤" in skill_md.read_text(encoding="utf-8")

    # 4. Uninstall removes only association; SkillModel and SKILL.md remain.
    un = c.post("/api/v1/desktop/install", headers=auth_a, json={
        "kind": "skill", "item_id": sid, "installed": False,
    })
    assert un.status_code == 204
    cat_a2 = c.get("/api/v1/desktop/catalog", headers=auth_a).json()
    assert sid not in cat_a2["installed_skills"]
    assert skill_md.is_file(), "uninstall must never delete SKILL.md"

    # 5. Delete personal skill soft-deletes row, keeps directory and SKILL.md intact.
    d = c.delete(f"/api/v1/desktop/personal-skills/{sid}", headers=auth_a)
    assert d.status_code == 200 and d.json()["files_kept"] is True
    assert skill_md.is_file(), "deleting personal skill must NEVER delete SKILL.md"
    assert "新步骤" in skill_md.read_text(encoding="utf-8")
    cat_a3 = c.get("/api/v1/desktop/catalog", headers=auth_a).json()
    assert all(s["id"] != sid for s in cat_a3["skills"])

    # 6. Re-publishing the same slug later must NOT overwrite the preserved old folder.
    r3 = c.post("/api/v1/desktop/personal-skills", headers=auth_a, json={
        "slug": "weekly-excel-report",
        "description": "第三次沉淀",
        "instruction": "第三轮内容",
    })
    assert r3.status_code == 200
    new_slug = r3.json()["slug"]
    assert new_slug != "weekly-excel-report", "old folder still occupies slug, so a fresh slug is chosen"
    assert "新步骤" in skill_md.read_text(encoding="utf-8"), "preserved old SKILL.md content unchanged"
    assert (Path(storage) / new_slug / "SKILL.md").is_file()
