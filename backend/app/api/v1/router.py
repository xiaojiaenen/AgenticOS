from fastapi import APIRouter

from app.api.v1.endpoints.announcements import router as announcements_router
from app.api.v1.endpoints.agent import router as agent_router
from app.api.v1.endpoints.app_platform import router as app_platform_router
from app.api.v1.endpoints.admin_ops import router as admin_ops_router
from app.api.v1.endpoints.agent_profiles import router as agent_profiles_router
from app.api.v1.endpoints.api_keys import router as api_keys_router
from app.api.v1.endpoints.auth import router as auth_router
from app.api.v1.endpoints.credential_proxy import router as credential_proxy_router
from app.api.v1.endpoints.dashboard import router as dashboard_router
from app.api.v1.endpoints.desktop_auth import router as desktop_auth_router
from app.api.v1.endpoints.desktop_control import router as desktop_control_router
from app.api.v1.endpoints.desktop_model import router as desktop_model_router
from app.api.v1.endpoints.email import router as email_router
from app.api.v1.endpoints.external_systems import admin_router as external_systems_admin_router
from app.api.v1.endpoints.external_systems import router as integrations_router
from app.api.v1.endpoints.files import router as files_router
from app.api.v1.endpoints.feedback import router as feedback_router
from app.api.v1.endpoints.feedback import admin_router as feedback_admin_router
from app.api.v1.endpoints.presence import router as presence_router
from app.api.v1.endpoints.user_analytics import router as user_analytics_router
from app.api.v1.endpoints.health import router as health_router
from app.api.v1.endpoints.knowledge import router as knowledge_router
from app.api.v1.endpoints.llm_providers import router as llm_providers_router
from app.api.v1.endpoints.llmops import router as llmops_router
from app.api.v1.endpoints.mcp_admin import router as mcp_admin_router
from app.api.v1.endpoints.memory import router as memory_router
from app.api.v1.endpoints.permissions import router as permissions_router
from app.api.v1.endpoints.recycle_bin import router as recycle_bin_router
from app.api.v1.endpoints.settings import router as settings_router
from app.api.v1.endpoints.skills import router as skills_router
from app.api.v1.endpoints.suggest import router as suggest_router
from app.api.v1.endpoints.tool_config import router as tool_config_router
from app.api.v1.endpoints.tasks import router as tasks_router
from app.api.v1.endpoints.users import router as users_router
from app.api.v1.endpoints.website import router as website_router
from app.api.v1.endpoints.website_preview import router as website_preview_router
from app.api.v1.endpoints.website import admin_router as website_admin_router
from app.api.v1.endpoints.wrapped import router as wrapped_router
from app.api.v1.endpoints.wrapped import admin_router as wrapped_admin_router
from app.api.v1.endpoints.canvas import router as canvas_router

router = APIRouter()
router.include_router(announcements_router)
router.include_router(admin_ops_router)
router.include_router(app_platform_router)
router.include_router(agent_router)
router.include_router(agent_profiles_router)
router.include_router(api_keys_router)
router.include_router(auth_router)
router.include_router(credential_proxy_router)
router.include_router(canvas_router)
router.include_router(dashboard_router)
router.include_router(desktop_auth_router)
router.include_router(desktop_control_router)
router.include_router(desktop_model_router)
router.include_router(email_router)
router.include_router(mcp_admin_router)
router.include_router(external_systems_admin_router)
router.include_router(integrations_router)
router.include_router(files_router)
router.include_router(feedback_router)
router.include_router(feedback_admin_router)
router.include_router(presence_router)
router.include_router(user_analytics_router)
router.include_router(health_router)
router.include_router(knowledge_router)
router.include_router(llm_providers_router)
router.include_router(llmops_router)
router.include_router(memory_router)
router.include_router(permissions_router)
router.include_router(recycle_bin_router)
router.include_router(settings_router)
router.include_router(skills_router)
router.include_router(suggest_router)
router.include_router(tool_config_router)
router.include_router(tasks_router)
router.include_router(users_router)
router.include_router(website_router)
router.include_router(website_preview_router)
router.include_router(website_admin_router)
router.include_router(wrapped_router)
router.include_router(wrapped_admin_router)
