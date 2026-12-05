"""
编译管线编排

协调文档解析、Wiki 编译、冲突检测、存储的完整流程。
"""

import json
import logging
from datetime import datetime
from typing import Optional

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app.db.models import (
    KBDocumentModel,
    KBWikiPageModel,
    KBWikiLinkModel,
    KBReviewItemModel,
    KnowledgeBaseModel,
)
from app.db.session import SessionLocal

from .document_parser import DocumentParser
from .retrieval import invalidate_knowledge_cache
from .wiki_compiler import WikiCompiler, WikiPageDraft

logger = logging.getLogger(__name__)


class IngestPipeline:
    """文档编译管线"""

    def __init__(self, llm_gateway=None):
        """
        Args:
            llm_gateway: wuwei LLMGateway 实例（用于 Wiki 编译）
        """
        self.parser = DocumentParser()
        self.llm_gateway = llm_gateway

    def process_document(
        self,
        document_id: int,
        knowledge_base_id: int,
    ) -> dict:
        """
        处理单个文档的完整编译流程

        Args:
            document_id: 文档 ID
            knowledge_base_id: 知识库 ID

        Returns:
            dict: 处理结果 {"success": bool, "pages_created": int, "errors": []}
        """
        result = {
            "success": False,
            "pages_created": 0,
            "pages_updated": 0,
            "pages_embedded": 0,
            "chunks_created": 0,
            "conflicts_found": 0,
            "errors": [],
        }

        db = SessionLocal()
        try:
            # 1. 加载文档和知识库
            document = self._load_document(db, document_id)
            if not document:
                result["errors"].append(f"Document not found: {document_id}")
                return result

            knowledge_base = self._load_knowledge_base(db, knowledge_base_id)
            if not knowledge_base:
                result["errors"].append(f"Knowledge base not found: {knowledge_base_id}")
                return result

            # 2. 更新文档状态为 compiling
            self._update_document_status(db, document_id, "compiling")

            # 3. 解析文档
            logger.info(f"Parsing document: {document.file_path}")
            parsed = self.parser.parse_sync(document.file_path, document.file_type)

            # 4. 增量检查
            if document.content_hash == parsed.content_hash:
                logger.info(f"Document unchanged, skipping: {document_id}")
                self._update_document_status(db, document_id, "compiled")
                result["success"] = True
                return result

            # 5. Wiki 编译（始终走编译器；analyze_sync 在无 LLM 时降级为启发式）
            compiler = WikiCompiler(self.llm_gateway, knowledge_base.purpose)

            # 5.1 分析
            logger.info("Analyzing document...")
            analysis = compiler.analyze_sync(parsed)

            # 5.2 生成页面
            logger.info("Generating wiki pages...")
            page_drafts = compiler.generate_pages_sync(analysis, parsed, document_id)

            # 5.3 冲突检测
            logger.info("Detecting conflicts...")
            existing_pages = self._load_existing_pages(db, knowledge_base_id)
            conflicts = compiler.detect_conflicts_sync(page_drafts, existing_pages)
            result["conflicts_found"] = len(conflicts)

            # 5.4 创建审核任务（如果有冲突）
            for conflict in conflicts:
                self._create_review_item(
                    db,
                    knowledge_base_id,
                    conflict,
                    document_id,
                )

            # 5.5 保存页面
            logger.info("Saving wiki pages...")
            saved_by_title: dict[str, KBWikiPageModel] = {}
            for draft in page_drafts:
                if draft.action == "skip":
                    continue
                page = self._save_wiki_page(db, knowledge_base_id, draft, document_id)
                if page is not None:
                    saved_by_title[page.title] = page
                    if draft.action == "merge":
                        result["pages_updated"] += 1
                    else:
                        result["pages_created"] += 1

            # 5.6 写入 wikilinks（KBWikiLinkModel）
            self._persist_wikilinks(db, saved_by_title, page_drafts, knowledge_base_id)

            # 6. 更新文档状态
            document.content_hash = parsed.content_hash
            document.status = "compiled"
            document.compiled_at = datetime.utcnow()
            db.commit()

            # M6-A6：语料已变更，写库成功后失效检索侧的进程内缓存，
            # 否则检索会命中旧语料快照（脏读）直到 TTL 到期。
            invalidate_knowledge_cache()

            # 7. 向量化 + 段级切片（必须放在主事务提交之后）
            #    embedding 是一次网络调用，塞进主事务会把行锁持有时间从毫秒级
            #    拉到秒级；而且向量化失败不该让已经编译成功的文档回滚。
            index_stats = self._embed_pages(db, list(saved_by_title.values()))
            result["pages_embedded"] = index_stats["pages"]
            result["chunks_created"] = index_stats["chunks"]

            result["success"] = True
            logger.info(f"Document processed successfully: {document_id}")

        except Exception as e:
            logger.error(f"Pipeline failed for document {document_id}: {e}")
            result["errors"].append(str(e))
            self._update_document_status(db, document_id, "failed")
            # 记录失败原因：前端要能显示"为什么失败"，否则用户只能看到
            # 一个光秃秃的「失败」状态，无法自助排查或决定重试策略。
            try:
                doc = db.get(KBDocumentModel, document_id)
                if doc is not None:
                    doc.error_message = str(e)[:2000]
                    db.add(doc)
            except Exception:  # noqa: BLE001 - 写错误信息失败不影响原异常
                pass
            db.commit()
        finally:
            db.close()

        return result

    def _load_document(self, db: Session, document_id: int) -> Optional[KBDocumentModel]:
        """加载文档"""
        return db.get(KBDocumentModel, document_id)

    def _load_knowledge_base(self, db: Session, kb_id: int) -> Optional[KnowledgeBaseModel]:
        """加载知识库"""
        return db.get(KnowledgeBaseModel, kb_id)

    def _update_document_status(self, db: Session, document_id: int, status: str):
        """更新文档状态"""
        stmt = update(KBDocumentModel).where(
            KBDocumentModel.id == document_id
        ).values(status=status)
        db.execute(stmt)
        db.commit()

    def _load_existing_pages(self, db: Session, kb_id: int) -> list[dict]:
        """加载已有页面"""
        stmt = select(KBWikiPageModel).where(
            KBWikiPageModel.knowledge_base_id == kb_id,
            KBWikiPageModel.is_active.is_(True),
        )
        result = db.execute(stmt)
        pages = result.scalars().all()
        return [
            {
                "id": p.id,
                "title": p.title,
                "content": p.content,
            }
            for p in pages
        ]

    def _save_wiki_page(
        self,
        db: Session,
        kb_id: int,
        draft: WikiPageDraft,
        document_id: int,
    ) -> Optional[KBWikiPageModel]:
        """保存 Wiki 页面"""
        slug = self._slugify(draft.title)

        # 检查是否已存在
        stmt = select(KBWikiPageModel).where(
            KBWikiPageModel.knowledge_base_id == kb_id,
            KBWikiPageModel.slug == slug,
        )
        result = db.execute(stmt)
        existing = result.scalar_one_or_none()

        if existing and draft.action == "merge":
            # 更新已有页面
            existing.content = draft.content
            existing.frontmatter_json = json.dumps(draft.frontmatter, ensure_ascii=False)
            # 追加来源（关联表，已存在的不重复加）
            from app.services.knowledge.sources import append_sources

            append_sources(db, existing.id, [f"kb_document:{document_id}"])
            db.flush()
            return existing
        else:
            # 创建新页面（slug 冲突时合并到已有）
            if existing:
                existing.content = draft.content
                existing.frontmatter_json = json.dumps(draft.frontmatter, ensure_ascii=False)
                from app.services.knowledge.sources import append_sources

                append_sources(db, existing.id, [f"kb_document:{document_id}"])
                db.flush()
                return existing

            page = KBWikiPageModel(
                knowledge_base_id=kb_id,
                title=draft.title,
                slug=slug,
                page_type=draft.page_type,
                content=draft.content,
                # 摘要取 frontmatter.summary（编译器已产出），参与检索命中
                summary=(draft.frontmatter.get("summary") or None),
                frontmatter_json=json.dumps(draft.frontmatter, ensure_ascii=False),
                authority_level="L1",  # 默认自动编译
            )
            db.add(page)
            db.flush()
            # 来源写关联表（需要 page.id）
            from app.services.knowledge.sources import replace_sources

            replace_sources(db, page.id, list(draft.sources or []))
            return page

    def _persist_wikilinks(
        self,
        db: Session,
        saved_by_title: dict[str, KBWikiPageModel],
        page_drafts: list[WikiPageDraft],
        kb_id: int,
    ) -> None:
        """将草稿 wikilinks 写入 KBWikiLinkModel（含同 KB 内已有页面）。"""
        # 标题 → 页面（本批 + 同 KB 已有活跃页）
        title_to_page: dict[str, KBWikiPageModel] = dict(saved_by_title)
        existing = db.execute(
            select(KBWikiPageModel).where(
                KBWikiPageModel.knowledge_base_id == kb_id,
                KBWikiPageModel.is_active.is_(True),
            )
        ).scalars().all()
        for p in existing:
            title_to_page.setdefault(p.title, p)

        created_pairs: set[tuple[int, int]] = set()

        for draft in page_drafts:
            if draft.action == "skip":
                continue
            source = title_to_page.get(draft.title)
            if source is None:
                continue

            targets = list(draft.wikilinks)
            # 也从正文中提取 [[Title]] 形式
            targets.extend(re_wikilinks(draft.content))

            for link_title in targets:
                if not link_title or link_title == draft.title:
                    continue
                target = title_to_page.get(link_title)
                if target is None:
                    continue
                pair = (source.id, target.id)
                if source.id == target.id or pair in created_pairs:
                    continue
                created_pairs.add(pair)
                # 避免重复边
                exists = db.execute(
                    select(KBWikiLinkModel).where(
                        KBWikiLinkModel.source_page_id == source.id,
                        KBWikiLinkModel.target_page_id == target.id,
                    )
                ).scalar_one_or_none()
                if exists:
                    continue
                db.add(KBWikiLinkModel(
                    source_page_id=source.id,
                    target_page_id=target.id,
                    link_type="reference",
                    context=draft.title,
                ))

        if created_pairs:
            db.flush()
            logger.info(f"Persisted {len(created_pairs)} wikilinks for kb={kb_id}")

    def _create_review_item(
        self,
        db: Session,
        kb_id: int,
        conflict,
        document_id: int,
    ):
        """创建审核任务"""
        review = KBReviewItemModel(
            knowledge_base_id=kb_id,
            review_type="conflict_resolution",
            title=f"内容冲突: {conflict.existing_page_title}",
            description=f"新内容与已有页面 '{conflict.existing_page_title}' 存在矛盾: {conflict.nature}",
            options_json=json.dumps([
                {"action": "adopt_new", "label": "采纳新内容"},
                {"action": "keep_existing", "label": "保留已有内容"},
                {"action": "merge", "label": "合并两者"},
                {"action": "skip", "label": "跳过"},
            ]),
        )
        db.add(review)
        db.flush()
        # 关联文档/页面写关联表（替代 related_*_ids_json）
        from app.db.models import KBReviewItemLinkModel

        db.add(
            KBReviewItemLinkModel(
                review_item_id=review.id, link_type="document", target_id=document_id
            )
        )
        if conflict.existing_page_id:
            db.add(
                KBReviewItemLinkModel(
                    review_item_id=review.id,
                    link_type="page",
                    target_id=conflict.existing_page_id,
                )
            )
        db.flush()

    def _slugify(self, text: str) -> str:
        """生成 URL 友好的 slug"""
        import re
        text = re.sub(r"[^\w\s一-鿿-]", "", text)
        text = re.sub(r"\s+", "-", text.strip())
        return text.lower()[:100]

    def _embed_pages(self, db: Session, pages: list[KBWikiPageModel]) -> dict[str, int]:
        """为刚编译的页面写页级向量，并重建段级切片。

        失败（未配置 API Key / 上游超时）不抛异常，不影响编译结果：
        - 页级向量缺失 → 检索退化为纯 BM25，之后可用「重建索引」补；
        - 段级切片缺失 → 向量通道退回页级向量，片段退回词面启发式。

        切片即使没有向量也照样落库：命中片段选择、未来的段级字面召回都需要
        段文本本身，所以这一步不依赖 embedding 是否可用。
        """
        from app.services.knowledge.chunk_index import rebuild_page_chunks
        from app.services.knowledge.embedder import (
            get_knowledge_embedder,
            page_embedding_text,
            pack_vector,
        )

        pages = [p for p in pages if p is not None]
        stats = {"pages": 0, "chunks": 0, "chunks_embedded": 0}
        if not pages:
            return stats

        embedder = get_knowledge_embedder()
        if embedder.is_enabled():
            try:
                texts = [
                    page_embedding_text(p.title, getattr(p, "summary", None), p.content)
                    for p in pages
                ]
                vectors = embedder.embed_batch(texts)
                for page, vector in zip(pages, vectors):
                    if vector is None:
                        continue
                    page.embedding = pack_vector(vector)
                    stats["pages"] += 1
                if stats["pages"]:
                    db.commit()
            except Exception as exc:  # noqa: BLE001 —— 向量化失败不得让编译失败
                logger.warning("页面向量化失败（检索将退化为 BM25）: %s", exc)
                db.rollback()

        try:
            for page in pages:
                chunk_stats = rebuild_page_chunks(db, page, embed=embedder.is_enabled())
                stats["chunks"] += chunk_stats["chunks"]
                stats["chunks_embedded"] += chunk_stats["embedded"]
            db.commit()
        except Exception as exc:  # noqa: BLE001 —— 切片失败不得让编译失败
            logger.warning("段级切片写入失败（向量通道退回页级）: %s", exc)
            db.rollback()

        return stats


def re_wikilinks(content: str) -> list[str]:
    """从 Markdown 中提取 [[Title]] 链接标题。"""
    import re
    return re.findall(r"\[\[([^\]]+)\]\]", content or "")


def process_document_ingest(
    document_id: int,
    knowledge_base_id: int,
    llm_gateway=None,
) -> dict:
    """
    文档编译便捷函数
    """
    pipeline = IngestPipeline(llm_gateway)
    return pipeline.process_document(document_id, knowledge_base_id)


def _reindex_chunks_without_vectors(
    *, db_session_factory, knowledge_base_id: int, force: bool, limit, stats: dict
) -> None:
    """向量未启用时的兜底：只补段级切片，不写 embedding。"""
    from sqlalchemy import exists, select
    from app.db.models import KBChunkModel
    from app.services.knowledge.chunk_index import rebuild_page_chunks

    db = db_session_factory()
    try:
        stmt = select(KBWikiPageModel).where(
            KBWikiPageModel.knowledge_base_id == knowledge_base_id,
            KBWikiPageModel.is_active.is_(True),
        )
        if not force:
            has_chunks = exists().where(KBChunkModel.page_id == KBWikiPageModel.id)
            stmt = stmt.where(~has_chunks)
        if limit:
            stmt = stmt.limit(limit)
        pages = list(db.execute(stmt).scalars().all())
        stats["checked"] = len(pages)
        for page in pages:
            result = rebuild_page_chunks(db, page, embed=False)
            stats["chunks"] += result["chunks"]
        db.commit()
        # 切片变更后失效检索缓存
        invalidate_knowledge_cache()
    except Exception as exc:  # noqa: BLE001
        stats["failed"] += 1
        logger.warning("无向量切片重建失败 kb=%s: %s", knowledge_base_id, exc)
    finally:
        db.close()


def reindex_knowledge_base(
    knowledge_base_id: int,
    *,
    force: bool = False,
    limit: int | None = None,
) -> dict:
    """为知识库内页面重建向量索引与段级切片。

    ``force=False`` 时只处理「还没就绪」的页面：
    - 没有页级向量的（M6 之前的存量库、编译时向量化失败的页面）；
    - 没有任何切片的（切片表是后加的，存量页全都没有）。
    ``force=True`` 时全部重算（换过 embedding 模型后必须这样）。

    分批提交：单批页面数由 ``KNOWLEDGE_REINDEX_BATCH_SIZE`` 控制，
    避免一个知识库几千页时长时间持有事务。
    """
    from sqlalchemy import exists, or_

    from app.core.config import get_settings
    from app.db.models import KBChunkModel
    from app.services.knowledge.chunk_index import rebuild_page_chunks
    from app.services.knowledge.embedder import (
        get_knowledge_embedder,
        page_embedding_text,
        pack_vector,
    )

    settings = get_settings()
    stats = {
        "checked": 0,
        "embedded": 0,
        "skipped": 0,
        "failed": 0,
        "chunks": 0,
        "chunks_embedded": 0,
        "enabled": False,
        "message": "",
    }

    embedder = get_knowledge_embedder()
    if not embedder.is_enabled():
        # 向量通道未启用时仍要重建段级切片：编译链路承诺「切片即使没有
        # 向量也照样落库」，reindex 曾直接返回导致存量页永远补不出切片。
        stats["message"] = "向量检索未启用，仅重建段级切片（不写向量）"
        _reindex_chunks_without_vectors(db_session_factory=SessionLocal, knowledge_base_id=knowledge_base_id, force=force, limit=limit, stats=stats)
        return stats
    stats["enabled"] = True

    batch_size = max(1, settings.knowledge_reindex_batch_size)
    db = SessionLocal()
    try:
        stmt = select(KBWikiPageModel).where(
            KBWikiPageModel.knowledge_base_id == knowledge_base_id,
            KBWikiPageModel.is_active.is_(True),
        )
        if not force:
            # 「缺页向量」或「缺切片」都算待处理 —— 否则升级到段级检索后，
            # 存量页永远补不出切片（它们的页向量是完整的）
            has_chunks = exists().where(KBChunkModel.page_id == KBWikiPageModel.id)
            stmt = stmt.where(or_(KBWikiPageModel.embedding.is_(None), ~has_chunks))
        if limit:
            stmt = stmt.limit(limit)

        pages = list(db.execute(stmt).scalars().all())
        stats["checked"] = len(pages)
        if not pages:
            stats["message"] = "没有需要向量化的页面"
            return stats

        for start in range(0, len(pages), batch_size):
            batch = pages[start:start + batch_size]
            texts = [
                page_embedding_text(p.title, getattr(p, "summary", None), p.content)
                for p in batch
            ]
            vectors = embedder.embed_batch(texts)
            embedded_in_batch = 0
            for page, vector in zip(batch, vectors):
                if vector is None:
                    stats["failed"] += 1
                    continue
                page.embedding = pack_vector(vector)
                embedded_in_batch += 1
            try:
                db.flush()
                for page in batch:
                    chunk_stats = rebuild_page_chunks(db, page, embed=True)
                    stats["chunks"] += chunk_stats["chunks"]
                    stats["chunks_embedded"] += chunk_stats["embedded"]
                db.commit()
                stats["embedded"] += embedded_in_batch
            except Exception as exc:  # noqa: BLE001 —— 单批失败不放弃整库
                logger.warning("reindex 提交失败 kb=%s: %s", knowledge_base_id, exc)
                db.rollback()
                stats["failed"] += len(batch)
        stats["skipped"] = stats["checked"] - stats["embedded"] - stats["failed"]
        return stats
    finally:
        db.close()
