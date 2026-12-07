from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import AgentToolConfigModel
from app.db.session import create_db_session
from app.services.session_storage import parse_approval_sub_tools

AGENT_MODES = {
    "general": {
        "label": "通用模式",
        "description": "日常问答、资料整理和轻量工具调用。",
    },
    "ppt": {
        "label": "PPT 模式",
        "description": "使用 SVG 原生图形生成演示文稿，支持导出原生 .pptx 文件，形状可编辑。",
    },
    "website": {
        "label": "网站模式",
        "description": "用于页面方案、前端代码和交互式应用生成。",
    },
    "email": {
        "label": "邮箱模式",
        "description": "邮件管理助手，支持读取、搜索、发送邮件，统计邮件数量。",
    },
    "office": {
        "label": "办公模式",
        "description": "统一的办公文档助手：生成可编辑的电子表格（公式/多工作表）"
                       "与文档（标题层级/正文），产物可在对话中直接编辑。",
    },
    "bigdata": {
        "label": "大数据模式",
        "description": "大数据平台运维与开发助手。支持 Dinky/Flink/Spark/Doris/ClickHouse 计算引擎、"
                       "DolphinScheduler/Airflow 工作流调度、HDFS/Kafka/MinIO 存储、YARN/K8s 资源管理、"
                       "SeaTunnel/NiFi 数据集成、OpenMetadata/DataHub 数据治理、Superset/Grafana 监控 BI。",
    },
}


# ---------------------------------------------------------------------------
# 工具自动发现：mode → registrar 函数列表
# 新增工具只需在这里注册，TOOL_CATALOG 和 DEFAULT_MODE_TOOLS 自动生成
# ---------------------------------------------------------------------------
#: **跨模式全局工具**的 registrar：由 factory 直接注册到每个智能体，
#: 不绑定任何 response_mode。
#:
#: 这里有条目而漏登记，是"后台工具列表总少几个工具"的根因 —— 这类工具
#: 不经过下面的 per-mode 自动发现，只能靠这张表。新增"所有模式都可用"的
#: 工具时**必须**同时加到 `_GLOBAL_TOOL_REGISTRARS` 和 factory 的注册处，
#: 并由 tests/test_tool_catalog_coverage.py 兜底（它会真的起 registry
#: 逐个注册，漏登记直接红）。
_GLOBAL_TOOL_REGISTRARS: list[tuple[str, str]] = [
    ("app.tools.chart_render_tools", "register_chart_render_tools"),
    ("app.tools.data_analysis_tools", "register_data_analysis_tools"),
    ("app.tools.data_file_tools", "register_data_file_tools"),
    ("app.tools.dataframe_tools", "register_dataframe_tools"),
    ("app.services.a2ui", "register_a2ui_tools"),
    ("app.tools.image_gen_tools", "register_image_gen_tools"),
    # 作用域文件工具：所有模式共用（factory 里会先卸载内置 file 插件）
    ("app.tools.website_file_tools", "register_website_file_tools"),
]

_MODE_TOOL_REGISTRARS: dict[str, list[tuple[str, str]]] = {
    "ppt": [
        ("app.tools.icon_tools", "register_icon_tools"),
        ("app.tools.ppt_tools", "register_ppt_tools"),
        ("app.tools.chart_tools", "register_chart_tools"),
        ("app.tools.quality_checker_tools", "register_quality_checker_tools"),
        ("app.tools.pptx_reverse_tools", "register_pptx_reverse_tools"),
        ("app.tools.template_tools", "register_template_tools"),
        ("app.tools.image_tools", "register_image_tools"),
        # 文生图：PPT 封面/内页配图常需要原创图，图库搜不到时用它。
        # 端点由 provider 的 image 角色解析，未配置时工具返回可执行提示。
        ("app.tools.image_gen_tools", "register_image_gen_tools"),
    ],
    "email": [
        ("app.tools.email_tools", "register_email_tools"),
    ],
    "website": [
        ("app.tools.website_tools", "register_website_tools"),
        ("app.tools.website_file_tools", "register_website_file_tools"),
        # 网站 hero 图/banner 常需原创图
        ("app.tools.image_gen_tools", "register_image_gen_tools"),
        # 应用后端（登录/数据）：自然语言描述 → manifest 审批 → SDK 接入
        ("app.tools.app_platform_tools", "register_app_platform_tools"),
    ],
    "office": [
        ("app.tools.sheet_tools", "register_sheet_tools"),
        ("app.tools.doc_tools", "register_doc_tools"),
    ],
}


def _register_names(registrars: list[tuple[str, str]]) -> set[str]:
    """真的执行一遍 registrar，返回它注册的工具名。失败返回空集（不阻断其它）。"""
    from app.services.agent.native.tool_registry import ToolRegistry

    names: set[str] = set()
    for module_path, func_name in registrars:
        try:
            import importlib

            mod = importlib.import_module(module_path)
            registrar = getattr(mod, func_name)
            reg = ToolRegistry()
            registrar(reg)
            names.update(t.name for t in reg.list_tools())
        except Exception:  # noqa: BLE001 —— 单个 registrar 失败不该让清单整体缺失
            continue
    return names


def discover_global_tools() -> set[str]:
    """所有模式都可用、由 factory 直接注册的工具名。

    这批工具不绑定 response_mode，所以不经过 per-mode 发现 —— 正是过去
    「后台工具列表少了 render_ui / generate_image」的原因。
    """
    return _register_names(_GLOBAL_TOOL_REGISTRARS)


def _discover_all_mode_tools() -> dict[str, set[str]]:
    """从各 mode 的 registrar 函数中自动发现工具名。返回 {mode: {tool_name, ...}}。"""
    from app.services.agent.native.tool_registry import ToolRegistry
    result: dict[str, set[str]] = {}
    for mode, registrars in _MODE_TOOL_REGISTRARS.items():
        tools: set[str] = set()
        for module_path, func_name in registrars:
            try:
                import importlib
                mod = importlib.import_module(module_path)
                registrar = getattr(mod, func_name)
                reg = ToolRegistry()
                registrar(reg)
                tools.update(t.name for t in reg.list_tools())
            except Exception:
                pass
        result[mode] = tools
    return result


def _build_default_mode_tools() -> dict[str, dict[str, dict[str, bool]]]:
    """基于自动发现 + 手动覆盖，构建完整的 DEFAULT_MODE_TOOLS。"""
    # 基础模板：每个 mode 都有的通用工具
    _BASE: dict[str, dict[str, bool]] = {
        "calc": {"enabled": False, "requires_approval": False},
        "time": {"enabled": False, "requires_approval": False},
        "file": {"enabled": False, "requires_approval": True},
        "file_to_md": {"enabled": True, "requires_approval": False},
        "python": {"enabled": False, "requires_approval": True},
        "git": {"enabled": False, "requires_approval": True},
        "npm": {"enabled": False, "requires_approval": True},
        "skill": {"enabled": True, "requires_approval": False},
        "memory": {"enabled": False, "requires_approval": False},
        "knowledge": {"enabled": False, "requires_approval": False},
        "decision": {"enabled": True, "requires_approval": False},
        "email": {"enabled": False, "requires_approval": True},
        "render_chart": {"enabled": True, "requires_approval": False},
        "analyze_data": {"enabled": True, "requires_approval": False},
    }
    # 每个 mode 的手动覆盖（需要特殊 enabled/approval 配置的工具）
    _MODE_OVERRIDES: dict[str, dict[str, dict[str, bool]]] = {
        "general": {
            "calc": {"enabled": True, "requires_approval": False},
            "time": {"enabled": True, "requires_approval": False},
            "file": {"enabled": True, "requires_approval": True},
            "memory": {"enabled": True, "requires_approval": False},
            "knowledge": {"enabled": True, "requires_approval": False},
            "skill": {"enabled": False, "requires_approval": False},
        },
        "ppt": {
            "file_to_md": {"enabled": True, "requires_approval": False},
            "search_icons": {"enabled": True, "requires_approval": False},
            "list_icons": {"enabled": True, "requires_approval": False},
            "list_visual_styles": {"enabled": True, "requires_approval": False},
            "validate_formula": {"enabled": True, "requires_approval": False},
            "measure_text_fit": {"enabled": True, "requires_approval": False},
            "find_chart_template": {"enabled": True, "requires_approval": False},
            "convert_pptx_to_svg": {"enabled": True, "requires_approval": True},
            "import_pptx_template": {"enabled": True, "requires_approval": True},
            "search_images": {"enabled": True, "requires_approval": False},
            # 出网 HTTP（用户可控 URL）→ 纳入 HITL 审批，与运行时
            # registry.tool(requires_approval=True) 一致。
            "get_image_info": {"enabled": True, "requires_approval": True},
            "read_notes": {"enabled": True, "requires_approval": False},
            "batch_edit_slides": {"enabled": True, "requires_approval": False},
            "email": {"enabled": False, "requires_approval": True},
            "memory": {"enabled": False, "requires_approval": False},
            "knowledge": {"enabled": True, "requires_approval": False},
        },
        "website": {
            "calc": {"enabled": True, "requires_approval": False},
            "time": {"enabled": True, "requires_approval": False},
            "file": {"enabled": True, "requires_approval": True},
            "npm": {"enabled": True, "requires_approval": True},
            "skill": {"enabled": False, "requires_approval": False},
            "memory": {"enabled": True, "requires_approval": False},
            "knowledge": {"enabled": True, "requires_approval": False},
            "build_website": {"enabled": True, "requires_approval": False},
            # 应用后端：生成 manifest 并提交审批（真正的写入权限由管理员
            # 在「网站应用化平台」批准后生效，这里不需要再套一层工具审批）
            "request_app_backend": {"enabled": True, "requires_approval": False},
            # 页脚免责声明需要开发者邮箱：只读，自动放行
            "get_developer_contact": {"enabled": True, "requires_approval": False},
            # deploy_website **不走 HITL**：它执行时会自己创建一条部署审批单
            # （website_deploys.status=pending，管理员在部署队列里批）。
            # 再套一层工具审批就是同一个动作批两次 —— 用户点一次「部署」，
            # 后台冒出两个待审批项，管理员点完一个又来一个。
            "deploy_website": {"enabled": True, "requires_approval": False},
        },
        "email": {
            "calc": {"enabled": False, "requires_approval": False},
            "time": {"enabled": False, "requires_approval": False},
            "file": {"enabled": False, "requires_approval": True},
            "skill": {"enabled": True, "requires_approval": False},
            "email": {"enabled": True, "requires_approval": True},
            "decision": {"enabled": True, "requires_approval": False},
            "memory": {"enabled": True, "requires_approval": False},
            "knowledge": {"enabled": True, "requires_approval": False},
        },
        "office": {
            # 办公助手的核心就是产出文档和表格，这两组必须打开。
            # 早先 office 没有任何 override，全靠 _discover_all_mode_tools 自动发现
            # 把它们记进 DEFAULT_MODE_TOOLS，但 TOOL_CATALOG 里没有对应条目，
            # 种子和序列化都看 catalog，于是「有工具但一个都没启用」。
            "create_document": {"enabled": True, "requires_approval": False},
            "read_document": {"enabled": True, "requires_approval": False},
            "build_document": {"enabled": True, "requires_approval": False},
            "create_workbook": {"enabled": True, "requires_approval": False},
            "set_range": {"enabled": True, "requires_approval": False},
            "set_formula": {"enabled": True, "requires_approval": False},
            "read_range": {"enabled": True, "requires_approval": False},
            "add_sheet": {"enabled": True, "requires_approval": False},
            "set_layout": {"enabled": True, "requires_approval": False},
            "build_sheet": {"enabled": True, "requires_approval": False},
            "describe_workbook": {"enabled": True, "requires_approval": False},
            # decision 会弹出决策卡片并阻塞等用户，办公场景里模型很容易用它
            # 反复确认需求，结果整轮超时、真正的文档工具一次都没调用。
            "decision": {"enabled": False, "requires_approval": False},
            "skill": {"enabled": False, "requires_approval": False},
            "file_to_md": {"enabled": True, "requires_approval": False},
            "render_chart": {"enabled": True, "requires_approval": False},
            "analyze_data": {"enabled": True, "requires_approval": False},
            "calc": {"enabled": True, "requires_approval": False},
            "time": {"enabled": True, "requires_approval": False},
            "file": {"enabled": True, "requires_approval": True},
            # 办公助手不开放任意脚本执行：文档/表格走专用工具，
            # python（run_python_script）必须关闭，避免提示注入执行任意代码。
            "python": {"enabled": False, "requires_approval": True},
            "memory": {"enabled": True, "requires_approval": False},
            "knowledge": {"enabled": True, "requires_approval": False},
        },
        "bigdata": {
            "calc": {"enabled": True, "requires_approval": False},
            "time": {"enabled": True, "requires_approval": False},
            "file": {"enabled": False, "requires_approval": True},
            "file_to_md": {"enabled": True, "requires_approval": False},
            "memory": {"enabled": True, "requires_approval": False},
            "knowledge": {"enabled": True, "requires_approval": False},
            "skill": {"enabled": False, "requires_approval": False},
        },
    }
    # 从 registrar 自动发现的工具默认 enabled=True, requires_approval=False
    discovered = _discover_all_mode_tools()
    # 全局工具（factory 直接注册）：每个模式都有，同样默认 enabled。
    # 漏掉这一步，后台工具列表就看不到 render_ui / generate_image 这些。
    global_tools = discover_global_tools()
    result: dict[str, dict[str, dict[str, bool]]] = {}
    for mode in AGENT_MODES:
        tools = dict(_BASE)  # copy base
        # 全局工具先铺底，再由模式发现结果覆盖（模式内可能有更精确的配置）
        for tool_name in global_tools:
            tools.setdefault(tool_name, {"enabled": True, "requires_approval": False})
        # 自动发现的工具：默认 enabled
        for tool_name in discovered.get(mode, set()):
            if tool_name not in tools:
                tools[tool_name] = {"enabled": True, "requires_approval": False}
        # 手动覆盖
        for tool_name, cfg in _MODE_OVERRIDES.get(mode, {}).items():
            tools[tool_name] = cfg
        result[mode] = tools
    return result


TOOL_CATALOG = {
    "calc": {
        "label": "计算工具",
        "description": "执行受限的数学表达式计算，适合公式、估算和数值推导。",
        "builtin_name": "calc",
        # approval_scope 的语义是「**需要审批**的子工具」（与 file 一致：
        # 只列写类）。calc 只有 calculate 一个子工具且是纯计算、无副作用，
        # 列进来会让每次算数都弹审批。此前误列，导致 catalog 推导把 calc
        # 判成"需要审批"（`test_readonly_catalog_consistency` 抓出来的）。
        "approval_scope": [],
        "sub_tools": {
            "calculate": {"label": "计算", "description": "执行数学表达式计算"},
        },
    },
    "time": {
        "label": "时间工具",
        "description": "获取当前时间、时区和日期相关信息。",
        "builtin_name": "time",
        # 同上：get_now 是纯读取，不该逐次审批。
        "approval_scope": [],
        "sub_tools": {
            "get_now": {"label": "获取当前时间", "description": "获取当前时间和时区信息"},
        },
    },
    "file": {
        "label": "文件工具",
        "description": "读取、转换、写入、追加、替换、列出或删除 workspace 内文件。",
        "builtin_name": "file",
        # 只把**写类**子工具纳入默认审批。读取/列目录是非破坏性操作，
        # 逐次确认只会制造噪声（实测用户读 js/main.js、列目录都要点批准，
        # 审批弹窗刷屏）；管理员仍可在子工具开关里显式把读类加回审批。
        "approval_scope": [
            "write_text_file",
            "append_text_file",
            "replace_text_in_file",
            "delete_file",
        ],
        "sub_tools": {
            "read_text_file": {"label": "读取文件", "description": "读取文本文件内容"},
            "write_text_file": {"label": "写入文件", "description": "创建或覆盖文件"},
            "append_text_file": {"label": "追加文件", "description": "向文件追加内容"},
            "replace_text_in_file": {"label": "替换内容", "description": "在文件中查找并替换文本"},
            "delete_file": {"label": "删除文件", "description": "删除 workspace 内文件"},
            "list_files": {"label": "列出文件", "description": "列出 workspace 内文件和目录"},
        },
    },
    "file_to_md": {
        "label": "文件转Markdown",
        "description": "将文档转换为 Markdown 文本，支持 .docx/.pdf/.txt/.md/.csv/.xlsx/.html 等格式。独立于文件工具组，可单独启用。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    # ── 办公：文档（Word）─────────────────────────────────────────────
    # 这三个工具由 app/tools/doc_tools.py 提供。必须登记在这里，
    # 否则 _merge_tools_with_catalog 会把已启用的行过滤掉，管理界面看不到、
    # 运行时也拿不到——办公助手曾因此完全写不出 Word。
    "create_document": {
        "label": "新建文档",
        "description": "新建一份 Word 文档并一次性写入全部内容（标题/正文/列表/表格），覆盖式交付。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "read_document": {
        "label": "读取文档",
        "description": "读回当前文档的结构与内容，用于核对层级和文字。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "build_document": {
        "label": "完成文档",
        "description": "完成文档并产出预览；不调用用户看不到成果。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    # ── 办公：表格（Excel）────────────────────────────────────────────
    "create_workbook": {
        "label": "新建工作簿",
        "description": "新建一个 Excel 工作簿，后续用 set_range / set_formula 写入。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "set_range": {
        "label": "写入区域",
        "description": "向指定区域批量写入二维数据，行列数必须与区域一致。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "set_formula": {
        "label": "写入公式",
        "description": "向单元格写入公式并返回计算结果，用于合计、占比等。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "read_range": {
        "label": "读取区域",
        "description": "读取指定区域的值与显示文本，用于核对写入结果。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "add_sheet": {
        "label": "新增工作表",
        "description": "在工作簿中新增一张工作表，明细与汇总分开存放。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "set_layout": {
        "label": "设置版式",
        "description": "设置列宽、冻结表头等版式，让表格可直接交付。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "build_sheet": {
        "label": "完成表格",
        "description": "完成工作簿并产出预览；不调用用户看不到成果。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "describe_workbook": {
        "label": "查看工作簿",
        "description": "列出工作簿里的工作表结构，确认当前状态。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "python": {
        "label": "Python 脚本",
        "description": "运行 workspace 内 Python 脚本，适合数据处理和自动化任务。",
        "builtin_name": "python",
        "approval_scope": ["run_python_script"],
        "sub_tools": {
            "run_python_script": {"label": "运行脚本", "description": "运行 workspace 内 Python 脚本"},
        },
    },
    "git": {
        "label": "Git 工具",
        "description": "查看状态、diff、日志，也可暂存和提交代码。",
        "builtin_name": "git",
        "approval_scope": ["git_add", "git_commit", "git_diff", "git_log", "git_show", "git_status"],
        "sub_tools": {
            "git_status": {"label": "查看状态", "description": "查看工作区状态"},
            "git_diff": {"label": "查看差异", "description": "查看未暂存的差异"},
            "git_log": {"label": "查看日志", "description": "查看提交历史"},
            "git_add": {"label": "暂存文件", "description": "将文件添加到暂存区"},
            "git_commit": {"label": "提交", "description": "提交暂存的更改"},
            "git_show": {"label": "查看详情", "description": "查看某次提交的详细信息"},
        },
    },
    "npm": {
        "label": "NPM 工具",
        "description": "列出脚本、运行 npm script 或安装依赖包。",
        "builtin_name": "npm",
        "approval_scope": ["npm_list_scripts", "npm_run_script", "npm_install_package"],
        "sub_tools": {
            "npm_list_scripts": {"label": "列出脚本", "description": "获取 package.json 中的 scripts 列表"},
            "npm_run_script": {"label": "运行脚本", "description": "运行 package.json 中定义的 npm script"},
            "npm_install_package": {"label": "安装包", "description": "安装 NPM 依赖包"},
        },
    },
    "skill": {
        "label": "技能调用",
        "description": "调用平台内置技能包，由技能提供专门的工作流与操作手册。",
        "builtin_name": "skill",
        "approval_scope": ["run_skill_python_script"],
        "sub_tools": {
            # DeepAgents 迁移后：技能加载走 SkillsMiddleware 系统提示词 +
            # 内置 read_file(file_path="/skills/<name>/SKILL.md")。
            # 自研 load_skill/list_skills 工具已不再注册（历史插件删除）。
            # 这里保留 sub_tools 声明只为兼容存量 profile 的白名单配置，
            # 不代表运行时可用；新提示词一律用 read_file 加载技能。
            "load_skill": {"label": "加载技能", "description": "加载技能的完整指令正文"},
            "list_skills": {"label": "列出技能", "description": "列出当前可用的技能摘要"},
            "run_skill_python_script": {"label": "运行技能脚本", "description": "执行 Skill 中的 Python 脚本"},
        },
    },
    "search_icons": {
        "label": "图标搜索",
        "description": "按关键词批量搜索 PPT 图标库，返回可用的图标名列表。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "list_icons": {
        "label": "列出图标库",
        "description": "列出所有可用的图标库及图标数量，用于确认图标库是否可用。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "list_visual_styles": {
        "label": "列出视觉风格",
        "description": (
            "查询 PPT 视觉风格（与配色主题正交）：形状语言、装饰密度、留白节奏、纹理层次。"
            "不传参列出 18 种目录，传 style_id 返回该风格完整规则。"
        ),
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "validate_formula": {
        "label": "校验公式",
        "description": "用本地 KaTeX 校验 LaTeX 语法，避免把解析不了的公式渲染到页面上。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "measure_text_fit": {
        "label": "测量文字",
        "description": "测量文字在给定宽高内是否放得下，并给出建议换行（SVG text 不会自动换行）。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "find_chart_template": {
        "label": "查图表模板",
        "description": "按意图查 71 个可视化模板（含选型规则），或按模板名取 SVG 源码照结构改数据。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "save_slide": {
        "label": "保存幻灯片",
        "description": "将一页 SVG 幻灯片写入会话工作目录，新建或覆盖已有页。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "save_slides_batch": {
        "label": "批量保存幻灯片",
        "description": "批量保存多页幻灯片，减少 LLM 调用次数（推荐每 3 页一批）。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "read_slide": {
        "label": "读取幻灯片",
        "description": "读取已有幻灯片的 SVG 内容，用于修改前查看。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "submit_slide_plan": {
        "label": "提交幻灯片计划",
        "description": "在规划阶段提交结构化的页面计划（JSON 数组），自动弹出决策面板等待用户确认。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "submit_spec_lock": {
        "label": "提交设计参数",
        "description": "提交 spec_lock 的核心设计参数（颜色、字体、图标库），确保后续页面生成不偏离。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "calc_chart_positions": {
        "label": "图表坐标计算",
        "description": "为柱状图、饼图、折线图、雷达图和网格布局计算精确的SVG坐标。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "check_svg_quality": {
        "label": "SVG质量检查",
        "description": "检查已生成幻灯片的SVG质量，包括XML格式校验、字体安全、禁止元素检测等。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "convert_pptx_to_svg": {
        "label": "PPTX转SVG",
        "description": "将上传的PPTX文件转换为SVG，提取幻灯片中的矢量图形用于设计参考。",
        "builtin_name": None,
        "approval_scope": ["convert_pptx_to_svg"],
        "sub_tools": {
            "convert_pptx_to_svg": {"label": "转换PPTX为SVG", "description": "将上传的PPTX文件转换为SVG矢量图形"},
        },
    },
    "import_pptx_template": {
        "label": "导入PPTX模板",
        "description": "将PPTX文件作为设计模板导入，提取主题颜色、布局结构和媒体资源。",
        "builtin_name": None,
        "approval_scope": ["import_pptx_template"],
        "sub_tools": {
            "import_pptx_template": {"label": "导入PPTX模板", "description": "将PPTX文件导入为设计模板，提取主题和布局"},
        },
    },
    "copy_template": {
        "label": "复制网站模板",
        "description": "将预置的 vanilla/vue/react 基础模板复制到 data/websites/ 下，目录名自动生成（u用户ID_s会话ID_v版本号）。",
        "builtin_name": None,
        "approval_scope": ["copy_template"],
        "sub_tools": {
            "copy_template": {"label": "复制模板", "description": "复制基础项目模板到目标目录"},
        },
    },
    "check_website_project": {
        "label": "列出网站项目",
        "description": "列出 data/websites/ 下所有已创建的网站项目（含版本化目录名）。",
        "builtin_name": None,
        "approval_scope": ["check_website_project"],
        "sub_tools": {
            "check_website_project": {"label": "列出项目", "description": "列出所有已创建的网站项目"},
        },
    },
    "build_website": {
        "label": "构建网站",
        "description": "对指定项目目录执行 npm install && npm run build。",
        "builtin_name": None,
        "approval_scope": ["build_website"],
        "sub_tools": {
            "build_website": {"label": "构建项目", "description": "执行 npm install && npm run build"},
        },
    },
    "deploy_website": {
        "label": "部署网站",
        "description": "请求部署网站到 nginx 服务器，需要管理员审批。",
        "builtin_name": None,
        "approval_scope": ["deploy_website"],
        "sub_tools": {
            "deploy_website": {"label": "部署网站", "description": "提交部署请求，等待管理员审批"},
        },
    },
    "get_developer_contact": {
        "label": "开发者联系方式",
        "description": "读取当前网站开发者的姓名与邮箱，用于页脚免责声明（本网站由 AgenticOS 生成，问题联系开发者）。",
        "builtin_name": None,
        "approval_scope": ["get_developer_contact"],
        "sub_tools": {
            "get_developer_contact": {
                "label": "读取开发者邮箱",
                "description": "返回当前账号的姓名与邮箱",
            },
        },
    },
    "request_app_backend": {
        "label": "接入应用后端",
        "description": "网站应用化：按自然语言业务需求生成数据模型与权限声明，提交管理员审批，并返回登录/数据 SDK 接入说明。",
        "builtin_name": None,
        # 与 build_website 同一形态：把自己声明成 sub_tool，白名单才会
        # 真正受这个条目开关控制（纯模式级工具会被发现逻辑无条件放行）。
        "approval_scope": ["request_app_backend"],
        "sub_tools": {
            "request_app_backend": {
                "label": "生成应用后端声明",
                "description": "业务描述 → manifest → 提交审批，返回 SDK 用法",
            },
        },
    },
    "email": {
        "label": "邮件工具",
        "description": "通过 IMAP/SMTP 管理邮件，支持读取、搜索和发送。",
        "builtin_name": "email",
        "approval_scope": [
            "list_email_folders",
            "count_emails",
            "read_emails",
            "search_emails",
            "get_email",
            "send_email",
        ],
        "sub_tools": {
            "list_email_folders": {"label": "列出文件夹", "description": "列出邮箱中所有可用的文件夹/目录"},
            "count_emails": {"label": "邮件统计", "description": "按条件统计邮件数量"},
            "read_emails": {"label": "读取邮件", "description": "分页获取邮件列表"},
            "search_emails": {"label": "搜索邮件", "description": "在主题和正文中搜索关键词"},
            "get_email": {"label": "查看邮件", "description": "获取单封邮件的完整内容"},
            "send_email": {"label": "发送邮件", "description": "通过 SMTP 发送邮件，可选 CC"},
            # 只读查询：把"发给张三"换成真实邮箱。不进 approval_scope ——
            # 查通讯录没有副作用，没必要让用户点一次审批。
            "lookup_contact": {"label": "按姓名查邮箱", "description": "在企业通讯录（LDAP）里按姓名/邮箱/账号查人"},
        },
    },
    "decision": {
        "label": "决策工具",
        "description": "向用户提出决策问题，提供选项让用户选择或自定义输入。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {
            "ask_user_decision": {"label": "请求决策", "description": "向用户提出决策问题，提供选项"},
        },
    },
    "memory": {
        "label": "记忆工具",
        "description": "搜索、保存、修改和删除用户记忆（多层记忆 L0-L3），用于个性化服务。",
        "builtin_name": None,
        # 删除记忆不可逆：一旦该工具组开启"需要审批"，删除默认走 HITL
        # 写类子操作都要审批：save / update / delete 都会改用户的长期记忆。
        # 此前只有 delete_memory 在名单里 —— save_memory / update_memory
        # 被判成只读，模型可以不经确认往用户记忆里写内容（越权写入）。
        "approval_scope": ["delete_memory", "save_memory", "update_memory"],
        "sub_tools": {
            "search_memory": {"label": "搜索记忆", "description": "搜索用户历史记忆（L1+L2 混合检索）"},
            "save_memory": {"label": "保存记忆", "description": "保存用户记忆（L1 atom）"},
            "update_memory": {"label": "更新记忆", "description": "修改已有记忆（纠正记错 / 消解前后矛盾）"},
            "delete_memory": {"label": "删除记忆", "description": "删除已有记忆（用户要求遗忘时）"},
            "get_user_persona": {"label": "获取用户画像", "description": "获取用户长期画像（L3 Persona）"},
            "list_memory_scenarios": {"label": "列出记忆场景", "description": "列出用户场景块（L2 Scenario）"},
        },
    },
    "knowledge": {
        "label": "知识库",
        "description": "搜索和浏览组织知识库，获取公司制度、产品知识、技术方案等。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {
            "search_knowledge_base": {"label": "搜索知识库", "description": "搜索公司知识库中的 Wiki 页面"},
            "list_knowledge_bases": {"label": "列出知识库", "description": "列出所有可访问的知识库"},
            "read_wiki_page": {"label": "读取 Wiki 页面", "description": "读取指定 Wiki 页面的完整内容"},
        },
    },
    "render_chart": {
        "label": "数据图表",
        "description": "渲染数据可视化图表。支持柱状图、折线图、面积图、饼图、散点图、漏斗图、仪表盘、雷达图、表格。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "analyze_data": {
        "label": "数据分析",
        "description": "对数据进行统计分析：概览、统计、排序、分组、空值检查、相关性、趋势分析。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "load_data_file": {
        "label": "读取数据文件",
        "description": "把工作区里的 Excel/CSV/JSON 直接读成可分析的 JSON/CSV 文本（保留数值精度与多工作表），输出可直接传给 analyze_data / analyze_with_pandas。上传表格**优先用它**，不要用 read_text_file 或 file_to_md 转 Markdown。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "analyze_with_pandas": {
        "label": "代码数据分析",
        "description": "写代码做灵活数据分析（内置 pandas/numpy/scipy，禁止安装其他库）：分组聚合、透视、清洗、统计检验；可导出 CSV/Excel/JSON 到会话工作区。安全沙箱执行。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "search_images": {
        "label": "搜索图片",
        "description": "搜索免费商用图片，支持 Openverse、Wikimedia、Pexels、Pixabay 等多个来源。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "get_image_info": {
        "label": "图片信息",
        "description": "获取图片的元数据信息（尺寸、格式、是否可用）。会向用户提供的 URL 发起 HTTP 请求，纳入审批。",
        "builtin_name": None,
        # **保留在审批名单**（SSRF 防线）：该工具从用户提供的外部 URL 读取
        # 图片元数据，是外发请求的入口（见 test_ssrf_egress.py 的
        # test_get_image_info_approval_in_catalog）。虽然本身不落盘，
        # 但逐次审批是这条 SSRF 路径的显式确认点，不能因为"只读"就免审。
        "approval_scope": ["get_image_info"],
        "sub_tools": {
            "get_image_info": {"label": "获取图片信息", "description": "访问外部 URL 读取图片元数据"},
        },
    },
    "read_notes": {
        "label": "读取演讲者备注",
        "description": "读取指定幻灯片的演讲者备注。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "batch_edit_slides": {
        "label": "批量编辑幻灯片",
        "description": "批量编辑已保存的幻灯片：文本替换、页码更新、删除、重排等，无需重新生成。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "resume_ppt": {
        "label": "继续生成PPT",
        "description": "从上次中断的地方继续生成 PPT，恢复 spec_lock 和页面计划。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "check_ppt_progress": {
        "label": "查看PPT进度",
        "description": "查看当前 PPT 生成进度，包括已完成页数和剩余页面。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "analyze_template": {
        "label": "分析PPT模板",
        "description": "分析 PPTX 模板，提取颜色、字体、布局等设计参数。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    # ── 全局工具（factory 直接注册，所有模式可用）──
    # 这些工具过去只有英文名，因为目录里没条目、全靠 _get_catalog_entry 兜底
    # 返回工具名本身。后台列表因此显示 "render_ui" 而不是「生成界面」。
    "render_ui": {
        "label": "生成界面",
        "description": "把结果渲染成一屏可视化界面（标题 + 正文），适合汇总、对比类展示。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "render_form": {
        "label": "生成表单",
        "description": "生成一个表单界面收集用户输入。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "render_components": {
        "label": "自由组合界面",
        "description": "用 A2UI 基础组件自由组合界面，比生成界面/表单更灵活。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "update_interface": {
        "label": "更新已有界面",
        "description": "增量更新已生成的界面（改数据或组件），无需重画整块。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "generate_image": {
        "label": "生成图片",
        "description": "文生图：端点由 AI 提供商的 image 角色解析，未绑定生图模型时返回提示。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    # 作用域文件工具：所有模式共用，路径限制在会话工作区/网站项目内
    "read_text_file": {
        "label": "读取文件",
        "description": "读取工作区内的文本文件。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "write_text_file": {
        "label": "写入文件",
        "description": "把内容写入工作区文件（覆盖）。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "append_text_file": {
        "label": "追加写入",
        "description": "在文件末尾追加内容。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "replace_text_in_file": {
        "label": "替换文件内容",
        "description": "按原文片段替换文件中的内容。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    # 注意：delete_file 既是「file 条目下的子工具」，又有独立条目（为了让它
    # 能在后台单独配置审批）。**独立条目不能再把 delete_file 写进自己的
    # sub_tools / approval_scope** —— 那会导致它自己放行自己：即使管理员
    # 关掉 `file` 条目，`delete_file` 条目仍启用，于是白名单里照样有它。
    # 审批要求由 `file` 条目管辖，这里只承载展示信息。
    "delete_file": {
        "label": "删除文件",
        "description": "删除工作区内的文件（审批由「文件工具」条目统一控制）。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
    "list_files": {
        "label": "列出文件",
        "description": "列出工作区目录下的文件与子目录。",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    },
}

# 自动生成 DEFAULT_MODE_TOOLS：base 通用工具 + registrar 自动发现 + mode 覆盖
DEFAULT_MODE_TOOLS: dict[str, dict[str, dict[str, bool]]] = _build_default_mode_tools()


def _get_catalog_entry(tool_name: str) -> dict:
    """获取工具的 catalog 条目。TOOL_CATALOG 中有的用其配置，没有的自动生成默认条目。"""
    if tool_name in TOOL_CATALOG:
        return TOOL_CATALOG[tool_name]
    return {
        "label": tool_name,
        "description": "",
        "builtin_name": None,
        "approval_scope": [],
        "sub_tools": {},
    }


# 收集所有 DEFAULT_MODE_TOOLS 中出现的工具名，用于兜底
_ALL_KNOWN_TOOLS: set[str] = set()
for _mode_tools in DEFAULT_MODE_TOOLS.values():
    _ALL_KNOWN_TOOLS.update(_mode_tools.keys())


@dataclass(frozen=True)
class RuntimeToolProfile:
    mode: str
    builtin_tools: tuple[str, ...]
    approval_tools: frozenset[str]
    signature: tuple[tuple[str, bool, bool], ...]


class ToolConfigService:
    def __init__(self, session_factory=create_db_session) -> None:
        self.session_factory = session_factory

    @staticmethod
    def build_display_name_map() -> dict[str, str]:
        """Build a flat {function_name: chinese_label} map from TOOL_CATALOG."""
        name_map: dict[str, str] = {}
        for tool_name, catalog_item in TOOL_CATALOG.items():
            # 从 TOOL_CATALOG 的 label 字段提取工具名
            if "label" in catalog_item:
                name_map[tool_name] = catalog_item["label"]
            # 从 sub_tools 中提取子工具名
            for name, info in catalog_item.get("sub_tools", {}).items():
                name_map[name] = info["label"]
        return name_map

    def ensure_defaults(self, db: Session) -> None:
        changed = False
        existing = {
            (row.mode, row.tool_name): row
            for row in db.scalars(select(AgentToolConfigModel)).all()
        }
        for mode, tools in DEFAULT_MODE_TOOLS.items():
            for tool_name, defaults in tools.items():
                if (mode, tool_name) in existing:
                    continue
                db.add(
                    AgentToolConfigModel(
                        mode=mode,
                        tool_name=tool_name,
                        enabled=defaults["enabled"],
                        requires_approval=defaults["requires_approval"],
                    )
                )
                changed = True
        # 一次性默认值升级（历史能力补装）：必须用 system_settings 标记
        # 保证只跑一次。此前每次启动都跑，管理员手动关掉的 website/npm、
        # ppt/skill 会在下次重启被静默重新打开、审批要求被静默降级。
        changed = self._run_one_time_upgrades(db) or changed
        if changed:
            db.commit()

    # 一次性升级的标记键；值写 "1" 表示已执行
    _UPGRADE_FLAG_PREFIX = "tool_config.upgraded."

    @classmethod
    def _run_one_time_upgrades(cls, db: Session) -> bool:
        """执行一次性历史升级，每个只跑一次（用 system_settings 标记）。"""
        from app.db.models import SystemSettingModel

        changed = False
        for key, fn in (
            ("website_npm", cls._upgrade_website_npm_default),
            ("ppt_skill", cls._upgrade_ppt_skill_default),
        ):
            flag_key = cls._UPGRADE_FLAG_PREFIX + key
            if db.get(SystemSettingModel, flag_key) is not None:
                continue
            try:
                did = fn(db)
                if did:
                    changed = True
            finally:
                # 无论是否命中（工具本就不存在也算"已处理"），写标记防重跑
                db.add(SystemSettingModel(key=flag_key, value="1"))
        return changed

    @staticmethod
    def _upgrade_website_npm_default(db: Session) -> bool:
        row = db.scalar(
            select(AgentToolConfigModel).where(
                AgentToolConfigModel.mode == "website",
                AgentToolConfigModel.tool_name == "npm",
            )
        )
        if row is None:
            return False
        if row.enabled is False and row.requires_approval is True:
            row.enabled = True
            db.add(row)
            return True
        return False

    @staticmethod
    def _upgrade_ppt_skill_default(db: Session) -> bool:
        row = db.scalar(
            select(AgentToolConfigModel).where(
                AgentToolConfigModel.mode == "ppt",
                AgentToolConfigModel.tool_name == "skill",
            )
        )
        if row is None:
            return False
        if row.enabled is False:
            row.enabled = True
            row.requires_approval = False
            db.add(row)
            return True
        return False

    @staticmethod
    def _parse_approval_sub_tools(row: AgentToolConfigModel) -> list[str]:
        import json
        try:
            parsed = json.loads(row.approval_sub_tools_json)
            if isinstance(parsed, list):
                return [str(item) for item in parsed]
        except (json.JSONDecodeError, TypeError):
            pass
        return []

    @staticmethod
    def _build_sub_tools_list(catalog_item: dict) -> list[dict[str, str]]:
        return [
            {"name": name, "label": info["label"], "description": info["description"]}
            for name, info in catalog_item.get("sub_tools", {}).items()
        ]

    def list_configs(self) -> dict[str, object]:
        with self.session_factory() as db:
            self.ensure_defaults(db)
            rows = db.scalars(select(AgentToolConfigModel).order_by(AgentToolConfigModel.mode.asc())).all()

        configs_by_mode: dict[str, list[dict[str, object]]] = {mode: [] for mode in AGENT_MODES}
        for row in rows:
            if row.mode not in AGENT_MODES:
                continue
            configs_by_mode[row.mode].append(
                {
                    "mode": row.mode,
                    "tool_name": row.tool_name,
                    "enabled": row.enabled,
                    "requires_approval": row.requires_approval,
                    "approval_sub_tools": parse_approval_sub_tools(row.approval_sub_tools_json),
                }
            )

        # catalog: TOOL_CATALOG 手动条目 + DEFAULT_MODE_TOOLS 中自动发现的条目
        all_tool_names = set(TOOL_CATALOG.keys()) | _ALL_KNOWN_TOOLS
        return {
            "catalog": [
                {
                    "name": name,
                    "label": _get_catalog_entry(name)["label"],
                    "description": _get_catalog_entry(name)["description"],
                    "approval_scope": _get_catalog_entry(name)["approval_scope"],
                    "sub_tools": self._build_sub_tools_list(_get_catalog_entry(name)),
                }
                for name in sorted(all_tool_names)
            ],
            "modes": [
                {
                    "mode": mode,
                    "label": meta["label"],
                    "description": meta["description"],
                    "tools": configs_by_mode[mode],
                }
                for mode, meta in AGENT_MODES.items()
            ],
        }

    def update_mode(self, mode: str, tools: list[dict[str, object]]) -> dict[str, object]:
        if mode not in AGENT_MODES:
            raise KeyError("Unknown agent mode")

        import json

        with self.session_factory() as db:
            self.ensure_defaults(db)
            existing = {
                row.tool_name: row
                for row in db.scalars(select(AgentToolConfigModel).where(AgentToolConfigModel.mode == mode)).all()
            }
            for item in tools:
                tool_name = str(item["tool_name"])
                if tool_name not in _ALL_KNOWN_TOOLS:
                    raise KeyError(f"Unknown tool: {tool_name}")
                row = existing.get(tool_name)
                if row is None:
                    row = AgentToolConfigModel(mode=mode, tool_name=tool_name)
                    db.add(row)
                row.enabled = bool(item["enabled"])
                row.requires_approval = bool(item["requires_approval"])
                sub_tools = item.get("approval_sub_tools", [])
                if isinstance(sub_tools, list):
                    row.approval_sub_tools_json = json.dumps(sub_tools, ensure_ascii=False)
            db.commit()

        return self.list_configs()

    def get_runtime_profile(self, mode: str) -> RuntimeToolProfile:
        mode = mode if mode in AGENT_MODES else "general"
        with self.session_factory() as db:
            self.ensure_defaults(db)
            rows = db.scalars(
                select(AgentToolConfigModel)
                .where(AgentToolConfigModel.mode == mode)
                .order_by(AgentToolConfigModel.tool_name.asc())
            ).all()

        builtin_tools: list[str] = []
        approval_tools: set[str] = set()
        signature: list[tuple[str, bool, bool]] = []
        for row in rows:
            catalog_item = _get_catalog_entry(row.tool_name)
            signature.append((row.tool_name, row.enabled, row.requires_approval))
            if not row.enabled:
                continue
            if catalog_item.get("builtin_name"):
                builtin_tools.append(catalog_item["builtin_name"])
            if row.requires_approval:
                configured_sub_tools = parse_approval_sub_tools(row.approval_sub_tools_json)
                all_sub_tools = list(catalog_item["sub_tools"].keys())
                if configured_sub_tools:
                    # Only the explicitly listed sub-tools require approval
                    approval_tools.update(
                        item for item in configured_sub_tools
                        if item in all_sub_tools
                    )
                else:
                    # Empty list = ALL sub-tools require approval (backward compatible)
                    approval_tools.update(str(item) for item in catalog_item["approval_scope"])

        return RuntimeToolProfile(
            mode=mode,
            builtin_tools=tuple(dict.fromkeys(builtin_tools)),
            approval_tools=frozenset(approval_tools),
            signature=tuple(signature),
        )


def seed_tool_configs() -> None:
    ToolConfigService().list_configs()
