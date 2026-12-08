"""Email credentials API — direct form submission, never through LLM."""

from __future__ import annotations

import imaplib
import smtplib
import socket
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from app.api.deps import get_current_user
from app.core.config import get_settings
from app.core.security import encrypt_credential
from app.db.models import UserEmailCredentialsModel, UserModel
from app.db.session import create_db_session

router = APIRouter(prefix="/email", tags=["email"])


class EmailCredentialsRequest(BaseModel):
    email_address: str = Field(..., min_length=3, max_length=255)
    password: str = Field(..., min_length=1, max_length=255)
    # 默认留空：个人邮箱与企业邮箱域名不同（imap.qq.com vs imap.exmail.qq.com），
    # 写死任何一个都会让另一类用户"登录失败"。前端按邮箱后缀自动填。
    imap_host: str = Field(default="", max_length=255)
    imap_port: int = Field(default=993, ge=1, le=65535)
    imap_ssl: bool = True
    smtp_host: str = Field(default="", max_length=255)
    smtp_port: int = Field(default=465, ge=1, le=65535)
    smtp_ssl: bool = True


class EmailStatusResponse(BaseModel):
    configured: bool
    email_address: str | None = None
    imap_host: str | None = None
    smtp_host: str | None = None


@router.get("/credentials/status", response_model=EmailStatusResponse)
def get_email_status(current_user: UserModel = Depends(get_current_user)):
    """Check if current user has configured email credentials."""
    db = create_db_session()
    try:
        cred = db.scalar(
            select(UserEmailCredentialsModel).where(
                UserEmailCredentialsModel.user_id == current_user.id
            )
        )
        if not cred:
            return EmailStatusResponse(configured=False)
        return EmailStatusResponse(
            configured=True,
            email_address=cred.email_address,
            imap_host=cred.imap_host,
            smtp_host=cred.smtp_host,
        )
    finally:
        db.close()


def _imap_auth_hint(detail: str) -> str:
    """把服务端英文/中文报错翻译成可操作的排查步骤。"""
    low = detail.lower()
    if "not open" in low or "not enabled" in low or "服务未开启" in detail:
        return "邮箱未开启 IMAP 服务：请到邮箱网页版「设置 → 客户端/协议」里开启 IMAP。"
    if "frequency" in low or "频繁" in detail:
        return "登录过于频繁被临时限制：等 10–15 分钟再试，不要连续重试。"
    if "abnormal" in low or "异常" in detail:
        return "账号状态异常：请先在网页版登录确认账号正常，或联系邮箱管理员。"
    if "password" in low or "密码" in detail:
        return "密码错误：企业邮箱通常需要用「客户端专用密码/授权码」，不是网页登录密码。"
    return "请核对：① 是否开启了 IMAP 服务；② 是否使用客户端专用密码；③ 账号是否被限制。"


def _smtp_auth_hint(detail: str) -> str:
    low = (detail or "").lower()
    if "password" in low or "认证" in (detail or ""):
        return "SMTP 认证失败：确认使用客户端专用密码，且 SMTP 服务已开启。"
    return "请确认 SMTP 服务已开启，并使用客户端专用密码。"


@router.post("/credentials")
def save_email_credentials(
    body: EmailCredentialsRequest,
    current_user: UserModel = Depends(get_current_user),
):
    """Save email credentials. Validates connection before saving."""
    from app.services.intranet_policy import check_user_supplied_host

    # 邮箱主机是**用户自己配置的服务端点**，不能用「内网爬虫出网白名单」
    # （INTRANET_ALLOWED_CIDRS）去卡 —— 那套策略默认拒绝一切，连公网邮箱
    # 都会报「未配置允许网段」。这里只挡元数据地址与内网/保留 IP（防 SSRF）。
    for host_label, host_val in (("IMAP", body.imap_host), ("SMTP", body.smtp_host)):
        decision = check_user_supplied_host(host_val)
        if not decision.allowed:
            return {"error": f"{host_label} 服务器地址不被允许：{decision.reason}"}

    # Test IMAP connection
    try:
        if body.imap_ssl:
            imap = imaplib.IMAP4_SSL(body.imap_host, body.imap_port, timeout=15)
        else:
            imap = imaplib.IMAP4(body.imap_host, body.imap_port, timeout=15)
        imap.login(body.email_address, body.password)
        imap.logout()
    except imaplib.IMAP4.error as exc:
        # 服务端的原始原因必须透出：腾讯/网易等企业邮箱的报错会明确区分
        # 「密码错误 / 未开启 IMAP 服务 / 账号异常 / 登录过于频繁」，
        # 统一显示「请检查邮箱地址和密码」会让用户反复试密码却找不到真因。
        detail = str(exc).strip() or "认证被拒绝"
        hint = _imap_auth_hint(detail)
        return {"error": f"IMAP 登录失败：{detail}", "hint": hint}
    except socket.timeout:
        return {"error": "IMAP 连接超时（15秒），请检查服务器地址和端口"}
    except Exception as exc:
        return {"error": f"IMAP 连接失败：{type(exc).__name__}: {exc}"}

    # Test SMTP connection
    try:
        if body.smtp_ssl:
            smtp = smtplib.SMTP_SSL(body.smtp_host, body.smtp_port, timeout=15)
        else:
            smtp = smtplib.SMTP(body.smtp_host, body.smtp_port, timeout=15)
        smtp.login(body.email_address, body.password)
        smtp.quit()
    except smtplib.SMTPAuthenticationError as exc:
        raw = exc.smtp_error
        detail = raw.decode("utf-8", "replace") if isinstance(raw, bytes) else str(raw or exc)
        return {"error": f"SMTP 登录失败：{detail.strip()}", "hint": _smtp_auth_hint(detail)}
    except socket.timeout:
        return {"error": "SMTP 连接超时（15秒），请检查服务器地址和端口"}
    except Exception as exc:
        return {"error": f"SMTP 连接失败：{type(exc).__name__}: {exc}"}

    # Save to DB
    db = create_db_session()
    try:
        existing = db.scalar(
            select(UserEmailCredentialsModel).where(
                UserEmailCredentialsModel.user_id == current_user.id
            )
        )
        secret = get_settings().auth_secret_key
        encrypted_pw = encrypt_credential(body.password, secret=secret)
        if existing:
            existing.email_address = body.email_address
            existing.password = ""  # 清除明文
            existing.password_encrypted = encrypted_pw
            existing.imap_host = body.imap_host
            existing.imap_port = body.imap_port
            existing.imap_ssl = body.imap_ssl
            existing.smtp_host = body.smtp_host
            existing.smtp_port = body.smtp_port
            existing.smtp_ssl = body.smtp_ssl
        else:
            db.add(UserEmailCredentialsModel(
                user_id=current_user.id,
                email_address=body.email_address,
                password="",
                password_encrypted=encrypted_pw,
                imap_host=body.imap_host,
                imap_port=body.imap_port,
                imap_ssl=body.imap_ssl,
                smtp_host=body.smtp_host,
                smtp_port=body.smtp_port,
                smtp_ssl=body.smtp_ssl,
            ))
        db.commit()
        return {"success": True, "message": "邮箱配置已保存"}
    finally:
        db.close()


@router.delete("/credentials")
def delete_email_credentials(current_user: UserModel = Depends(get_current_user)):
    """Remove email credentials."""
    db = create_db_session()
    try:
        cred = db.scalar(
            select(UserEmailCredentialsModel).where(
                UserEmailCredentialsModel.user_id == current_user.id
            )
        )
        if cred:
            db.delete(cred)
            db.commit()
        return {"success": True, "message": "邮箱配置已删除"}
    finally:
        db.close()


# ── 邮件模板预览（不发送，纯函数渲染） ──────────────────────────────

class TemplatePreviewRequest(BaseModel):
    """前端预览面板切换模板时提交的内容。

    ``body`` 是用户可编辑的纯文本（空行分段）。前端不需要把 AI 叫回来重写：
    换模板只是把同一份内容重新套一层视觉，后端毫秒级返回。
    """
    template: str = Field(default="plain", max_length=32)
    subject: str = Field(default="", max_length=512)
    body: str = Field(default="", max_length=20000)
    button_label: str = Field(default="", max_length=64)
    button_url: str = Field(default="", max_length=2048)
    signer: str = Field(default="", max_length=128)


class TemplateChoice(BaseModel):
    id: str
    label: str


@router.get("/templates", response_model=list[TemplateChoice])
def list_email_templates(current_user: UserModel = Depends(get_current_user)):
    """列出预览面板可切换的模板。前端据此渲染下拉。"""
    from app.services import email_templates

    return [
        TemplateChoice(id=tid, label=label)
        for tid, label in email_templates.USER_TEMPLATE_CHOICES
    ]


@router.post("/templates/preview")
def preview_email_template(
    payload: TemplatePreviewRequest,
    current_user: UserModel = Depends(get_current_user),
) -> dict[str, Any]:
    """把内容按模板渲染成 HTML，不发送、不经过 LLM。

    切换模板 / 用户改完正文后，前端调它即时刷新预览。返回：
    ``{html, is_html, template}``。``custom`` 模板不在这里渲染（交给 AI
    按 email-design skill 手写），回退为纯文本并标注 ``needs_ai=True``。
    """
    from app.services import email_templates

    try:
        html, is_html = email_templates.render_user_email(
            payload.template,
            payload.subject,
            payload.body,
            button_label=payload.button_label,
            button_url=payload.button_url,
            signer=payload.signer,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "html": html,
        "is_html": is_html,
        "template": payload.template,
        "needs_ai": payload.template == "custom",
    }
