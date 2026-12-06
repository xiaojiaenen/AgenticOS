"""知识库工具

LLM 可搜索公司知识库：
- search_knowledge_base: 搜索知识库中的 Wiki 页面
- list_knowledge_bases: 列出可用的知识库

这让 LLM 可以在回答用户问题时，主动查询公司知识库获取相关信息。

权限：基于当前会话 owner（_current_session_id + get_owner_id），
retrieval / list / read 均做 visibility/scope 过滤（private=owner/admin）。
"""

from __future__ import annotations

import asyncio
from typing import Any

from app.services.agent.native.tool_registry import ToolRegistry


def _profile_kb_ids(db, profile_id: int) -> list[int]:
    """读取智能体绑定的知识库 ID（关联表）。

    知识库白名单从 `knowledge_base_ids_json` 改成了
    `agent_profile_knowledge_bases` 关联表 —— 有外键、知识库删除后
    不残留悬空 ID、也能反查「某个库被哪些智能体绑定」。
    """
    from sqlalchemy import select

    from app.db.models import AgentProfileKnowledgeBaseModel

    return list(
        db.scalars(
            select(AgentProfileKnowledgeBaseModel.knowledge_base_id)
            .where(AgentProfileKnowledgeBaseModel.profile_id == profile_id)
            .order_by(AgentProfileKnowledgeBaseModel.knowledge_base_id)
        ).all()
    )


async def _current_owner_id() -> int | None:
    """从当前会话 contextvar 解析 owner user_id。"""
    from app.services.agent_service import _current_session_id
    from app.services.session_storage import DatabaseAgentStorage

    session_id = _current_session_id.get()
    if not session_id:
        return None
    storage = DatabaseAgentStorage()
    owner_id = await storage.get_owner_id(session_id)
    if owner_id:
        return owner_id

    # 公开发布的智能体（/app/:slug）会话没有登录用户，owner_id 为空。
    # 此时以发布者（profile.owner_id）作为受限检索身份，避免知识库工具
    # 在公开聊天里直接报"无法获取当前会话"。
    def _publisher_id() -> int | None:
        import json as _json
        from sqlalchemy import select as _select
        from app.db.models import AgentProfileModel, AgentSessionModel
        from app.db.session import SessionLocal

        with SessionLocal() as db:
            row = db.scalar(
                _select(AgentSessionModel).where(AgentSessionModel.session_id == session_id)
            )
            if row is None:
                return None
            pid = (_json.loads(row.metadata_json or "{}") or {}).get("agent_profile_id")
            if not pid:
                return None
            profile = db.get(AgentProfileModel, pid)
            return getattr(profile, "owner_id", None) if profile else None

    return await asyncio.to_thread(_publisher_id)


def _load_owner_role(user_id: int) -> tuple[bool, str]:
    """返回 (is_admin, role)。"""
    from app.db.session import SessionLocal
    from app.db.models import UserModel

    db = SessionLocal()
    try:
        user = db.get(UserModel, user_id)
        if user is None:
            return False, "user"
        # 双轨统一（3H 档 A）：知识库管理员 = 平台管理角色 + knowledge:manage 能力
        from app.services.knowledge.acl import is_kb_admin

        return is_kb_admin(user.role), user.role
    finally:
        db.close()


def register_knowledge_tools(registry: ToolRegistry) -> None:
    """注册知识库工具"""

    @registry.tool(
        name="search_knowledge_base",
        display_name="搜索知识库",
        description="搜索公司知识库中的 Wiki 页面。当用户的问题可能涉及公司制度、产品知识、技术方案等组织知识时，主动调用此工具检索。检索结果的 source_titles 是来源文档名；引用知识库内容回答时必须在相关结论后标注「（来源：《文档名》）」，只引用检索到的内容，不要编造。",
    )
    async def search_knowledge_base(
        query: str,
        knowledge_base_id: int | None = None,
        max_results: int = 5,
    ) -> dict[str, Any]:
        """搜索知识库。

        参数:
            query: 搜索查询（描述你想查找的知识）
            knowledge_base_id: 指定知识库 ID（可选，不指定则搜索所有知识库）
            max_results: 返回结果数量（默认 5）

        返回:
            匹配的 Wiki 页面列表，包含标题、内容摘要、来源等信息
        """
        from app.db.session import SessionLocal
        from app.services.knowledge.retrieval import KnowledgeRetrieval

        owner_id = await _current_owner_id()
        if not owner_id:
            return {"error": "无法获取当前会话", "results": []}

        # 角色查询是同步 DB IO，放线程里做
        is_admin, _role = await asyncio.to_thread(_load_owner_role, owner_id)
        knowledge_base_ids = [knowledge_base_id] if knowledge_base_id else None

        # C1: 智能体绑定的知识库白名单 —— 从当前会话的 profile 读取，
        # 与调用方指定的 kb_id 取交集；空白名单 = 不限制。
        def _profile_kb_allowlist() -> list[int] | None:
            from app.core.data_path import get_current_session_id
            from app.db.models import AgentProfileModel, AgentSessionModel
            from app.db.session import SessionLocal
            from sqlalchemy import select as sa_select
            import json as _json

            sid = get_current_session_id()
            if not sid:
                return None
            with SessionLocal() as db:
                row = db.scalar(
                    sa_select(AgentSessionModel).where(AgentSessionModel.session_id == sid)
                )
                if row is None:
                    return None
                pid = (_json.loads(row.metadata_json or "{}") or {}).get("agent_profile_id")
                if not pid:
                    return None
                profile = db.get(AgentProfileModel, pid)
                if profile is None:
                    return None
                return _profile_kb_ids(db, profile.id) or None

        allowlist = await asyncio.to_thread(_profile_kb_allowlist)
        if allowlist is not None:
            knowledge_base_ids = (
                [kb for kb in allowlist if kb in knowledge_base_ids]
                if knowledge_base_ids else allowlist
            )
            if not knowledge_base_ids:
                return {"results": [], "count": 0, "message": "当前智能体未绑定这些知识库"}

        def _run_search():
            """同步检索（BM25 + 可能的向量查询），整体放进线程避免阻塞事件循环。

            向量召回会发起一次 embedding HTTP 请求（百毫秒级），直接在
            async def 里跑会把整个 agent 事件循环卡住。
            """
            db = SessionLocal()
            try:
                return KnowledgeRetrieval(db).search(
                    query=query,
                    knowledge_base_ids=knowledge_base_ids,
                    user_id=owner_id,
                    max_results=max_results,
                    is_admin=is_admin,
                )
            finally:
                db.close()

        results = await asyncio.to_thread(_run_search)

        # 把内部来源引用 "kb_document:3" 解析为可读文档标题，供模型在回答中引用
        _doc_ids: set[int] = set()
        for _r in results:
            for _s in (_r.sources or []):
                if isinstance(_s, str) and _s.startswith("kb_document:"):
                    try:
                        _doc_ids.add(int(_s.split(":", 1)[1]))
                    except (ValueError, TypeError):
                        pass
        _title_map: dict[int, str] = {}
        if _doc_ids:
            def _load_titles() -> None:
                from app.db.models import KBDocumentModel
                from app.db.session import SessionLocal
                from sqlalchemy import select as _sel
                with SessionLocal() as _db:
                    for _d in _db.scalars(_sel(KBDocumentModel).where(KBDocumentModel.id.in_(_doc_ids))):
                        _title_map[_d.id] = _d.title
            await asyncio.to_thread(_load_titles)

        def _titles_for(_srcs: list[str]) -> list[str]:
            out: list[str] = []
            for _s in (_srcs or []):
                if isinstance(_s, str) and _s.startswith("kb_document:"):
                    try:
                        _t = _title_map.get(int(_s.split(":", 1)[1]))
                        if _t:
                            out.append(_t)
                    except (ValueError, TypeError):
                        pass
            return out

        return {
            "results": [
                {
                    "page_id": r.page_id,
                    "title": r.title,
                    # 命中片段优先：长文档返回开头往往不是提问的那一段
                    "content": (r.snippet or r.content)[:1000] + "..."
                    if len(r.snippet or r.content) > 1000
                    else (r.snippet or r.content),
                    "page_type": r.page_type,
                    "score": round(r.score, 3),
                    "sources": r.sources,
                    "source_titles": _titles_for(r.sources),
                    "authority_level": r.authority_level,
                    "matched_by": r.matched_by,
                }
                for r in results
            ],
            "count": len(results),
        }

    @registry.tool(
        name="list_knowledge_bases",
        display_name="列出知识库",
        description="列出当前用户可访问的所有知识库。",
    )
    async def list_knowledge_bases() -> dict[str, Any]:
        """列出可用的知识库。

        返回:
            知识库列表，包含 ID、名称、描述、页面数量等信息
        """
        from app.core.data_path import get_current_session_id
        from app.db.session import SessionLocal
        from sqlalchemy import select, func
        from app.db.models import (
            AgentProfileModel,
            AgentSessionModel,
            KnowledgeBaseModel,
            KBWikiPageModel,
        )
        from app.services.knowledge.retrieval import can_view_knowledge_base
        import json as _json

        owner_id = await _current_owner_id()
        if not owner_id:
            return {"error": "无法获取当前会话", "knowledge_bases": [], "count": 0}

        def _query_bases() -> list[dict[str, Any]]:
            is_admin, _role = _load_owner_role(owner_id)
            with SessionLocal() as db:
                allowlist: set[int] | None = None
                sid = get_current_session_id()
                if sid:
                    sess = db.scalar(select(AgentSessionModel).where(AgentSessionModel.session_id == sid))
                    if sess is not None:
                        pid = (_json.loads(sess.metadata_json or "{}") or {}).get("agent_profile_id")
                        if pid:
                            profile = db.get(AgentProfileModel, pid)
                            if profile is not None:
                                ids = _profile_kb_ids(db, profile.id)
                                if ids:
                                    allowlist = set(ids)

                stmt = select(KnowledgeBaseModel).where(KnowledgeBaseModel.is_active.is_(True))
                result = db.execute(stmt)
                knowledge_bases = [
                    kb for kb in result.scalars().all()
                    if (allowlist is None or kb.id in allowlist)
                    and can_view_knowledge_base(kb, user_id=owner_id, is_admin=is_admin)
                ]

                bases = []
                for kb in knowledge_bases:
                    page_count = db.execute(
                        select(func.count()).select_from(KBWikiPageModel).where(
                            KBWikiPageModel.knowledge_base_id == kb.id,
                            KBWikiPageModel.is_active.is_(True),
                        )
                    )
                    bases.append({
                        "id": kb.id,
                        "name": kb.name,
                        "description": kb.description,
                        "purpose": kb.purpose,
                        "scope": kb.scope,
                        "page_count": page_count.scalar() or 0,
                    })
                return bases

        bases = await asyncio.to_thread(_query_bases)
        return {
            "knowledge_bases": bases,
            "count": len(bases),
        }

    @registry.tool(
        name="read_wiki_page",
        display_name="读取 Wiki 页面",
        description="读取指定 Wiki 页面的完整内容。当 search_knowledge_base 返回的结果需要更详细的信息时，调用此工具。",
    )
    async def read_wiki_page(page_id: int) -> dict[str, Any]:
        """读取 Wiki 页面详情。

        参数:
            page_id: 页面 ID

        返回:
            页面的完整内容
        """
        from app.core.data_path import get_current_session_id
        from app.db.session import SessionLocal
        from app.db.models import (
            AgentProfileModel,
            AgentSessionModel,
            KBWikiPageModel,
            KnowledgeBaseModel,
        )
        from app.services.knowledge.retrieval import can_view_knowledge_base
        from sqlalchemy import select
        import json

        owner_id = await _current_owner_id()
        if not owner_id:
            return {"error": "无法获取当前会话"}

        def _query_page() -> dict[str, Any]:
            is_admin, _role = _load_owner_role(owner_id)
            with SessionLocal() as db:
                page = db.get(KBWikiPageModel, page_id)
                if not page or not getattr(page, "is_active", True):
                    return {"error": f"页面不存在: {page_id}"}

                sid = get_current_session_id()
                if sid:
                    sess = db.scalar(select(AgentSessionModel).where(AgentSessionModel.session_id == sid))
                    if sess is not None:
                        pid = (json.loads(sess.metadata_json or "{}") or {}).get("agent_profile_id")
                        if pid:
                            profile = db.get(AgentProfileModel, pid)
                            if profile is not None:
                                ids = _profile_kb_ids(db, profile.id)
                                if ids and page.knowledge_base_id not in ids:
                                    return {"error": "当前智能体无权访问该页面"}

                kb = db.get(KnowledgeBaseModel, page.knowledge_base_id)
                if kb is None or not getattr(kb, "is_active", True) or not can_view_knowledge_base(
                    kb, user_id=owner_id, is_admin=is_admin
                ):
                    return {"error": "无权访问该页面"}

                from app.services.knowledge.sources import load_sources

                sources = load_sources(db, page.id)

                try:
                    conflicts = json.loads(page.conflicts_json) if page.conflicts_json else []
                except json.JSONDecodeError:
                    conflicts = []

                return {
                    "page_id": page.id,
                    "title": page.title,
                    "content": page.content,
                    "page_type": page.page_type,
                    "sources": sources,
                    "authority_level": page.authority_level,
                    "conflicts": conflicts,
                }

        return await asyncio.to_thread(_query_page)
