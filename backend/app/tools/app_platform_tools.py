"""网站应用化工具：让「网站工程师」用自然语言给站点接上登录与数据后端。

背景：应用化平台（manifest / plan 审批 / 数据托管 / SDK）此前只有管理端
面板，需要管理员手写 JSON、用户手动贴 SDK。这里把入口下放给网站智能体：

- 用户在对话里用业务语言描述需求（"用户可以注册登录，发布旅行计划，别人
  能看到和评论"）；
- 智能体调用 ``request_app_backend`` —— 平台用同一个 manifest AI 把描述
  翻译成声明（models / 权限 / 是否需要登录），创建应用并提交**待审批**
  版本（治理不放松：管理员在「网站应用化平台」批准后才生效）；
- 工具返回接入说明（SDK 脚本、按模型生成的 JS 示例），智能体据此把页面
  写成真正调用 ``AgenticOS.auth/data`` 的版本。

绑定关系：应用 slug 由会话 id 确定性派生（``site-<session>``），同一会话
反复调用只会更新同一个应用的候选 manifest，不会堆一堆应用。
"""

from __future__ import annotations

import json
import re
from uuid import uuid4

from app.services.agent.native.tool_registry import ToolRegistry


def _slug_for_session(session_id: str) -> str:
    """会话 → 稳定 app slug（小写字母数字加连字符，≤80）。"""
    raw = re.sub(r"[^a-z0-9]+", "-", (session_id or "").lower()).strip("-")
    slug = f"site-{raw}"[:80].strip("-")
    return slug or "site-app"


def _build_integration_guide(
    *, app_slug: str, manifest: dict, app_name: str, status: str,
    developer_email: str = "",
) -> str:
    """给智能体的接入说明：脚本、鉴权、按模型生成的调用示例。"""
    models = [m for m in (manifest.get("models") or []) if isinstance(m, dict)]
    auth = manifest.get("auth") or {}
    auth_mode = auth.get("mode") or "none"
    roles = auth.get("roles") or []

    lines = [
        f"应用后端已提交审批：{app_name}（app_id={app_slug}，状态={status}）。",
        "管理员在「企业后台 → 网站应用化平台」批准后数据接口才会生效；现在可以先把前端写好。",
        "",
        "## 页面接入（必须放在 </body> 前）",
        '<script src="/sdk/agenticos.js"></script>',
        "",
        "## 鉴权",
    ]
    if auth_mode == "platform":
        lines.append(
            "登录使用 **AgenticOS 平台账号**（网站与平台同源，共享登录态）。"
            "应用自有账号已停用，不要自建注册/密码表单。"
        )
        lines.append(
            "页面加载时：AgenticOS.auth.platform('%s').catch(function () { "
            "location.href = '/login?redirect=' + encodeURIComponent(location.href); });" % app_slug
        )
        lines.append("已登录平台会自动换取应用令牌；未登录就跳平台登录/注册页。")
        lines.append("AgenticOS.auth.me(); AgenticOS.auth.logout()")
    else:
        lines.append("无需登录（auth.mode = none）：只读公开数据。")

    if roles:
        lines.append(f"成员角色：{', '.join(roles)}（管理员在应用面板分配；权限规则里的 role:xxx 用它）。")

    lines += ["", "## 数据模型与调用示例"]
    for m in models:
        name = m.get("name")
        perms = m.get("permissions") or {}
        fields = ", ".join(
            f"{f.get('name')}:{f.get('type')}" for f in (m.get("fields") or []) if isinstance(f, dict)
        )
        lines.append(f"- `{name}`（字段：{fields}）")
        lines.append(
            "  权限：read=%s create=%s update=%s delete=%s"
            % (
                ",".join(perms.get("read") or []) or "无",
                ",".join(perms.get("create") or []) or "无",
                ",".join(perms.get("update") or []) or "无",
                ",".join(perms.get("delete") or []) or "无",
            )
        )
        lines.append(f"  AgenticOS.data.{name}.list({{ where: {{}}, limit: 20 }})")
        lines.append(f"  AgenticOS.data.{name}.create({{ /* 字段 */ }})")
        lines.append(f"  AgenticOS.data.{name}.update(id, {{ /* patch */ }})")
        lines.append(f"  AgenticOS.data.{name}.remove(id)")

    if developer_email:
        lines += [
            "",
            "## 页脚免责声明（必须保留）",
            "全站页脚（或每页底部）加一行，联系邮箱用下面这个：",
            f"「本网站由 AgenticOS 生成；内容与数据由开发者负责，"
            f"如有问题请联系开发者（{developer_email}），而非 AgenticOS。」",
        ]

    lines += [
        "",
        "## 约束",
        "- 令牌只存在 SDK 内存里，**不要**自己写 localStorage / cookie。",
        "- 数据请求同源（站点与平台同域），不要硬编码域名。",
        "- 权限以 manifest 为准：owner=仅本人的数据；role:xxx=对应角色；*=所有人。",
        "- 未批准前数据接口会报错，这属正常；页面按上述接口写好即可。",
    ]
    return "\n".join(lines)


def register_app_platform_tools(registry: ToolRegistry) -> None:
    @registry.tool(
        name="get_developer_contact",
        description=(
            "获取当前网站的开发者联系方式（姓名 + 邮箱），用于页脚免责声明。"
            "纯静态网站也要调用一次；不要编造邮箱，拿不到就向用户索要。"
        ),
        display_name="开发者联系方式",
    )
    def get_developer_contact() -> str:
        from app.core.data_path import get_current_user_id
        from app.db.models import UserModel
        from app.db.session import create_db_session

        uid = get_current_user_id()
        if not uid:
            return "错误：缺少用户上下文（服务端调用顺序问题，不是用户操作问题）"
        with create_db_session() as db:
            user = db.get(UserModel, uid)
            if user is None:
                return "错误：用户不存在"
            email = (user.email or "").strip()
            name = (user.name or "").strip()
        if not email:
            return "错误：当前账号没有邮箱，请向用户索要联系邮箱后再写页脚"
        return f"开发者：{name or email} <{email}>"

    @registry.tool(
        name="request_app_backend",
        description=(
            "为当前网站接入应用后端（登录 + 数据存储）。当用户的需求包含账号/登录/注册、"
            "发布内容、评论、收藏、订单、需要持久化的列表等，调用本工具一次：把用户的"
            "业务需求用自己的话完整描述（谁产生数据、谁查看、谁能修改、是否需要登录），"
            "平台会生成数据模型与权限声明并提交管理员审批，同时返回 SDK 接入说明。"
            "纯静态展示页不要调用。"
        ),
        display_name="接入应用后端",
        side_effect=True,
    )
    async def request_app_backend(description: str, app_name: str = "") -> str:
        description = (description or "").strip()
        if len(description) < 10:
            return (
                "错误：需求描述太短。请用业务语言说明：谁产生数据、谁查看、"
                "谁可以修改、是否需要登录（例如：用户可以注册登录，发布旅行计划，"
                "所有人能查看，只有作者能改自己的）。"
            )

        from app.core.data_path import get_current_session_id, get_current_user_id

        session_id = get_current_session_id()
        user_id = get_current_user_id()
        if not session_id or not user_id:
            return "错误：缺少会话上下文（这是服务端调用顺序问题，不是用户操作问题）。"

        from sqlalchemy import select

        from app.db.models import AppModel
        from app.db.session import create_db_session
        from app.services.app_platform.manifest import validate_manifest
        from app.services.app_platform.manifest_ai import ManifestAIService

        app_slug = _slug_for_session(session_id)
        developer_email = ""
        try:
            from app.db.models import UserModel as _UserModel

            with create_db_session() as _db:
                _user = _db.get(_UserModel, user_id)
                developer_email = (getattr(_user, "email", "") or "") if _user else ""
        except Exception:  # noqa: BLE001 —— 拿不到邮箱不影响建应用
            developer_email = ""

        with create_db_session() as db:
            app = db.scalar(select(AppModel).where(AppModel.slug == app_slug))
            if app is not None and app.owner_user_id not in (None, user_id):
                return "错误：该站点已绑定到其他用户的应用，无法变更。"

            # 生成 manifest（与管理端「AI 生成草稿」同一套翻译规则与校验）
            try:
                draft = await ManifestAIService().generate_draft(description)
            except ValueError as exc:
                return f"错误：{exc}"
            manifest = draft.get("manifest") or {}
            errors = validate_manifest(manifest)
            if errors:
                return "错误：生成的声明未通过校验：" + "; ".join(errors) + "。请补充更明确的业务描述后重试。"

            if app is None:
                app = AppModel(
                    id=str(uuid4()),
                    name=(app_name or manifest.get("name") or "站点应用")[:120],
                    slug=app_slug,
                    status="draft",
                    owner_user_id=user_id,
                    api_key_hash="",
                )
                db.add(app)
            else:
                app.name = (app_name or manifest.get("name") or app.name)[:120]

            app.pending_manifest_json = json.dumps(manifest, ensure_ascii=False)
            app.status = "pending"
            db.commit()
            db.refresh(app)
            status_value = app.status
            app_name_value = app.name

        return _build_integration_guide(
            app_slug=app_slug,
            manifest=manifest,
            app_name=app_name_value,
            status=status_value,
            developer_email=developer_email,
        )
