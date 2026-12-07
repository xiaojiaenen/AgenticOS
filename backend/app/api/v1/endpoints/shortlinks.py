"""短链入口：``/s/<code>`` → 作品真实地址。

独立于 ``/api/v1/website`` 前缀 —— nginx 把 ``/s/`` 直接反代到后端根路径，
所以这里的路由必须是 ``/s/{code}``。放独立文件也避免与业务端点混在一起。

两类作品共用同一套短码空间：

- **网站**：302 到 nginx 静态目录（公开）或带签名的后端端点（私密）。
- **文件型作品**（PPT / 文档 / 表格）：302 到下载端点；未上架的短码
  给出明确原因，而不是静默 404。
"""

import json

from fastapi import APIRouter, BackgroundTasks, HTTPException, Query, Request, status
from fastapi.responses import HTMLResponse
from sqlalchemy import select

from app.db.models import WebsiteDeployModel
from app.services.website_deploy_service import WebsiteDeployService

router = APIRouter(tags=["短链"])
_deploy_service = WebsiteDeployService()


def _resolve_published_item(code: str):
    """文件型作品短码 → **预览页**（HTML），未找到返回 None。

    为什么不是 302 到下载端点：docx / xlsx / pptx 浏览器无法原生内联渲染，
    直接跳过去要么触发下载、要么白屏，用户看到的就是"点开没反应/404"。
    这里返回一个真正的预览页：标题、类型、作者、下载按钮，以及能渲染的就
    内嵌渲染（PPT 走 deck_json 里的 SVG 幻灯片预览，文档/表格给出下载入口）。

    与网站的区别：网站 302 到静态目录（浏览器能直接渲染 HTML）；文件型
    必须由我们出一张页面来承接。
    """
    from app.db.models import PublishedItemModel

    with _deploy_service.session_factory() as db:
        row = db.scalars(
            select(PublishedItemModel)
            .where(PublishedItemModel.short_code == code)
            .limit(1)
        ).first()

        if row is None:
            return None
        # pending_update = 已发布作品提交了更新、等待重新审批：
        # 旧版本文件仍然有效，短链继续展示旧内容，避免更新期间 404。
        if row.status not in ("deployed", "pending_update"):
            detail_map = {
                "cancelled": "该作品已由作者取消发布",
                "pending": "该作品等待管理员审批",
                "rejected": "该作品未通过审批",
                "failed": "该作品导出失败",
            }
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=detail_map.get(row.status, "该作品当前不可访问"),
            )

        # PPT：取出应用内同一份预览文档（preview_html）与幻灯片 SVG。
        # 二进制 pptx 浏览器没法渲染，但 preview_html 本身就是「暗底 +
        # 幻灯片堆叠 + 主题变量」的自包含 HTML —— 公开页直接复用，
        # 只是铺满视口、加大。
        preview_html = ""
        svgs: list[str] = []
        theme = ""
        if row.kind == "ppt":
            from app.db.models import PptArtifactModel

            artifact = db.get(PptArtifactModel, row.source_ref)
            if artifact is not None:
                preview_html = artifact.preview_html or ""
                if artifact.deck_json:
                    try:
                        payload = json.loads(artifact.deck_json)
                        svgs = [
                            s for s in (payload.get("svgs") or [])
                            if isinstance(s, str) and s.strip()
                        ]
                        theme = str(payload.get("theme") or "")
                    except (ValueError, TypeError):
                        svgs = []

    # 公开访问计数：预览页每打开一次算一次（下载/缩略图不计，避免重复）。
    try:
        from app.services.published_item_service import PublishedItemService

        PublishedItemService().record_view(row.id)
    except Exception:  # noqa: BLE001 —— 统计失败不影响预览
        pass

    return _render_preview_page(row, preview_html=preview_html, svgs=svgs, theme=theme)


def _render_preview_page(
    row,
    *,
    preview_html: str = "",
    svgs: list[str] | None = None,
    theme: str = "",
) -> HTMLResponse:
    """文件型作品的预览页。

    三种产物能力不同，处理方式也不同：
    - **文档**导出的是 .html —— 可以直接内嵌 iframe 完整渲染，和网站一样。
    - **PPT** 复用应用内预览文档（preview_html），公开页铺满视口即可；
      旧产物没有 preview_html 时用 deck_json 的 SVG 现场拼一份。
    - **表格**是二进制格式，浏览器不能原生显示，给出下载入口。

    样式用系统字体与中性灰阶，不引外部资源 —— 这个页面在 nginx 里是公开的，
    任何外链都可能被内网环境阻断。
    """
    from html import escape

    from app.services.published_item_service import KIND_DOCUMENT, KIND_LABELS, KIND_PPT, KIND_SHEET

    kind = row.kind
    label = KIND_LABELS.get(kind, kind)
    title = escape(row.title or label)
    download_url = f"/api/v1/published-items/{row.id}/download?download=1"
    inline_url = f"/api/v1/published-items/{row.id}/download"
    svgs = svgs or []
    sheet_css = ""

    # 文档是 HTML：直接铺满视口渲染，体验最接近"打开就是内容"
    if kind == KIND_DOCUMENT:
        body = f"""
    <iframe src="{inline_url}" title="{title}" style="position:fixed;inset:0;width:100%;height:100%;border:0;background:#fff"></iframe>
    <a class="fab" href="{download_url}" download>下载原文件</a>"""
    elif kind == KIND_SHEET:
        from app.services.published_item_service import PUBLISHED_ITEMS_DIR
        from app.services.preview_render import PREVIEW_CSS, render_file_preview_html

        sheet_body = ""
        if row.file_path:
            try:
                sheet_body = render_file_preview_html(
                    PUBLISHED_ITEMS_DIR / row.file_path, title=row.title
                )
            except Exception:  # noqa: BLE001 —— 预览失败回退下载卡片
                sheet_body = ""
        if sheet_body:
            body = f"""
    <main class="sheet-page">{sheet_body}
      <a class="fab" href="{download_url}" download>下载 {escape(label)}</a>
    </main>"""
            sheet_css = PREVIEW_CSS
        else:
            hint = "表格暂无可用预览（快照缺失或格式不支持），请下载后用本地应用打开。"
            body = f"""
    <main class="card">
      <div class="badge">{escape(label)}</div>
      <h1>{title}</h1>
      <p class="hint">{hint}</p>
      <a class="btn" href="{download_url}" download>下载 {escape(label)}</a>
    </main>"""
            sheet_css = ""
    elif kind == KIND_PPT and (preview_html or svgs):
        viewer = preview_html
        if not viewer:
            # 旧产物没有 preview_html：用同一套生成函数现场拼（与应用内一致）
            try:
                from app.services.ppt_artifact_service import prepare_svg_preview

                viewer = prepare_svg_preview(svgs, theme or "")
            except Exception:  # noqa: BLE001 —— 预览拼装失败退回到下载卡片
                viewer = ""
        if viewer:
            return HTMLResponse(
                _ppt_public_page(viewer, title=title, label=escape(label), download_url=download_url),
                headers=_PUBLIC_PAGE_CSP,
            )
        hint = "PPT 预览暂不可用。请下载后用本地应用打开。"
        body = f"""
    <main class="card">
      <div class="badge">{escape(label)}</div>
      <h1>{title}</h1>
      <p class="hint">{hint}</p>
      <a class="btn" href="{download_url}" download>下载 {escape(label)}</a>
    </main>"""
    else:
        hint = (
            "PPT 是二进制格式，浏览器无法直接显示。"
            if kind == KIND_PPT
            else "表格是二进制格式，浏览器无法直接显示。"
        )
        body = f"""
    <main class="card">
      <div class="badge">{escape(label)}</div>
      <h1>{title}</h1>
      <p class="hint">{hint}请下载后用本地应用打开；如需在线查看，请回到 AgenticOS 的对话里打开该产物。</p>
      <a class="btn" href="{download_url}" download>下载 {escape(label)}</a>
    </main>"""

    html = f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{title}</title>
<style>
  :root {{ color-scheme: light dark; }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0; min-height: 100vh;
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC",
                 "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
    background: #fafafa; color: #18181b;
    display: flex; align-items: center; justify-content: center; padding: 24px;
  }}
  .card {{
    max-width: 520px; width: 100%; background: #fff;
    border: 1px solid #e4e4e7; border-radius: 16px; padding: 32px;
    box-shadow: 0 1px 2px rgb(0 0 0 / 0.04);
  }}
  .badge {{
    display: inline-block; font-size: 12px; font-weight: 600;
    padding: 3px 10px; border-radius: 999px;
    background: #f4f4f5; color: #52525b; margin-bottom: 14px;
  }}
  h1 {{ font-size: 20px; line-height: 1.4; margin: 0 0 10px; font-weight: 600; }}
  .hint {{ font-size: 14px; line-height: 1.7; color: #71717a; margin: 0 0 22px; }}
  .btn {{
    display: inline-flex; align-items: center; gap: 8px;
    background: #18181b; color: #fafafa; text-decoration: none;
    font-size: 14px; font-weight: 500; padding: 10px 18px; border-radius: 8px;
  }}
  .btn:hover {{ opacity: .9; }}
  .fab {{
    position: fixed; right: 20px; bottom: 20px; z-index: 10;
    display: inline-flex; align-items: center;
    background: #18181be6; color: #fafafa; text-decoration: none;
    font-size: 13px; font-weight: 500; padding: 9px 16px; border-radius: 999px;
    backdrop-filter: blur(8px); box-shadow: 0 4px 16px rgb(0 0 0 / .16);
  }}
  .sheet-page {{ max-width: 1200px; width: 100%; margin: 0 auto; }}
  {sheet_css}
  /* 深色模式规则放在基础规则**之后**：同优先级下后者覆盖前者；
     反过来写会出现「深色背景 + 白卡片 + 浅色标题」的不可读组合。 */
  @media (prefers-color-scheme: dark) {{
    body {{ background: #09090b; color: #fafafa; }}
    .card {{ background: #18181b; border-color: #27272a; }}
    .badge {{ background: #27272a; color: #a1a1aa; }}
    .hint {{ color: #a1a1aa; }}
    .btn {{ background: #fafafa; color: #18181b; }}
    .fab {{ background: #ffffffe6; color: #18181b; }}
  }}
</style>
</head>
<body>{body}</body>
</html>"""
    return HTMLResponse(html, headers=_PUBLIC_PAGE_CSP)


# 公开页 CSP：页面本身不需要任何脚本；图片只允许 data:（内联幻灯片/图标）。
# 文档分支用同源 iframe，所以 frame-src 放行 'self'。
_PUBLIC_PAGE_CSP = {
    "Content-Security-Policy": (
        "default-src 'none'; img-src data:; style-src 'unsafe-inline'; "
        "frame-src 'self'; base-uri 'none'; form-action 'none'"
    )
}


def _ppt_public_page(viewer: str, *, title: str, label: str, download_url: str) -> str:
    """把应用内预览文档（preview_html）包装成公开页：铺满视口 + 顶部悬浮条。

    preview_html 本身就是自包含的（主题 token + 内联 SVG + 暗底布局），
    这里只做两件事：
    1. 给 deck 加顶部内边距，避免第一页被悬浮条遮住；
    2. 注入标题 + 下载按钮的悬浮条（与文档分支的 fab 同一形态）。
    """
    bar = f"""
<style>
  .deck {{ padding-top: 68px !important; }}
  .pubbar {{
    position: fixed; top: 14px; left: 50%; transform: translateX(-50%);
    z-index: 9999; display: flex; align-items: center; gap: 10px;
    padding: 7px 8px 7px 16px; border-radius: 999px;
    background: #18181be6; color: #fafafa;
    box-shadow: 0 4px 16px rgb(0 0 0 / .35); backdrop-filter: blur(8px);
    font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC",
                 "Hiragino Sans GB", "Microsoft YaHei", sans-serif;
  }}
  .pubbar-kind {{ font-size: 11px; color: #a1a1aa; }}
  .pubbar-title {{
    max-width: 46vw; overflow: hidden; text-overflow: ellipsis;
    white-space: nowrap; font-size: 13px; font-weight: 600;
  }}
  .pubbar-btn {{
    background: #fafafa; color: #18181b; text-decoration: none;
    font-size: 12px; font-weight: 600; padding: 6px 14px; border-radius: 999px;
  }}
  .pubbar-btn:hover {{ opacity: .9; }}
</style>
<div class="pubbar">
  <span class="pubbar-kind">{label}</span>
  <span class="pubbar-title">{title}</span>
  <a class="pubbar-btn" href="{download_url}" download>下载 PPTX</a>
</div>
"""
    if "</body>" in viewer:
        return viewer.replace("</body>", f"{bar}</body>", 1)
    return viewer + bar


@router.get("/s/{code}")
@router.get("/s/{code}/{rel_path:path}")
def resolve_short_link(
    code: str,
    rel_path: str = "",
    t: str | None = Query(None, description="私密站点访问令牌"),
    request: Request = None,  # type: ignore[assignment]
    background_tasks: BackgroundTasks = None,  # type: ignore[assignment]
):
    """短链入口：``/s/<code>`` → 对应作品的真实访问地址。

    对外只暴露短码，不泄漏 uid/session/版本。公开站点 302 到
    nginx 静态目录；私密站点 302 到带签名校验的后端端点（令牌原样透传）。
    短码失效（已取消/被新版本顶替）时返回 404 并说明原因。
    """
    from fastapi.responses import RedirectResponse

    published = _resolve_published_item(code)
    if published is not None:
        return published

    with _deploy_service.session_factory() as db:
        row = db.scalars(
            select(WebsiteDeployModel)
            .where(WebsiteDeployModel.short_code == code)
            .order_by(WebsiteDeployModel.updated_at.desc())
            .limit(1)
        ).first()

    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="链接不存在或已失效")
    if row.status != "deployed":
        # 已取消 / 待重新审批（旧版下架）/ 失败：明确告知而不是静默 404
        detail_map = {
            "cancelled": "该网站已由作者取消部署",
            "superseded": "该网站已提交新版本，等待重新审批",
            "pending": "该网站等待管理员审批",
            "rejected": "该网站未通过审批",
            "failed": "该网站部署失败",
        }
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=detail_map.get(row.status, "该网站当前不可访问"),
        )

    suffix = (rel_path or "").lstrip("/")
    if row.visibility == "public":
        # 访问量统计：公开站点由 nginx 直接托管，只有经过短链入口时才有
        # 机会计数（作品库/外部分享的都是 /s/<code>/）。资源请求不计，
        # 否则一个页面会放大 10-50 倍。私密站点在 serve_private_site 里计数。
        if background_tasks is not None and suffix in ("", "index.html"):
            from app.services.website_cover_service import record_view

            background_tasks.add_task(record_view, row.project_slug, source="shortlink")
        # 空 suffix（访问 /s/<code>/）要显式补 index.html：
        # nginx 的 `alias` + `try_files $uri/` 组合在不同版本上对"目录 → index"
        # 的行为不一致（有的直接 404），显式指向文件最稳。非空 suffix
        # （/s/<code>/assets/x.js）原样透传。
        target = f"/sites/{row.project_slug}/{suffix or 'index.html'}"
    else:
        token_q = f"?t={t}" if t else ""
        target = f"/api/v1/website/site/{row.project_slug}/{suffix}{token_q}"
    return RedirectResponse(url=target, status_code=status.HTTP_302_FOUND)
