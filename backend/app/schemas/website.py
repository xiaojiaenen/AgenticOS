"""Pydantic schemas for website deploy requests and responses."""

from pydantic import BaseModel, Field


class DeployRequest(BaseModel):
    session_id: str
    project_slug: str
    stack: str = "vanilla"
    target_domain: str | None = None
    # 作品库可见性：public = 审批后发布到 /sites/ 对外可见；
    # private（默认）= 仅部署者与管理员在作品库可见，走带签名私有端点
    visibility: str = Field(default="private", pattern="^(public|private)$")
    # 展示名：部署时由用户填写，留空则回退会话标题 / project_slug
    title: str | None = Field(default=None, max_length=200)
    # 网站说明：部署时填写，审批页展示给管理员判断用途
    description: str | None = Field(default=None, max_length=2000)


class DeployDecisionRequest(BaseModel):
    status: str = Field(..., pattern="^(approved|rejected)$")
    reason: str | None = None


class WorkbenchImportRequest(BaseModel):
    """桌面端本地工作台 HTML 导入，走网页端同一套发布/审批流程。"""

    session_id: str = Field(..., min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    html: str = Field(..., min_length=1, max_length=2_000_000)
    visibility: str = Field(default="private", pattern="^(public|private)$")
    title: str | None = Field(default=None, max_length=200)
    description: str | None = Field(default=None, max_length=2000)
    stack: str = Field(default="workbench", max_length=40)
