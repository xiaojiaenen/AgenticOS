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
    imap_host: str = Field(default="imap.exmail.qq.com", max_length=255)
    imap_port: int = Field(default=993, ge=1, le=65535)
    imap_ssl: bool = True
    smtp_host: str = Field(default="smtp.exmail.qq.com", max_length=255)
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


@router.post("/credentials")
def save_email_credentials(
    body: EmailCredentialsRequest,
    current_user: UserModel = Depends(get_current_user),
):
    """Save email credentials. Validates connection before saving."""
    from app.services.intranet_policy import IntranetAccessDenied, guard_url

    for host_label, host_val in (("IMAP", body.imap_host), ("SMTP", body.smtp_host)):
        try:
            guard_url(f"https://{host_val}")
        except (ValueError, IntranetAccessDenied) as exc:
            return {"error": f"{host_label} 服务器地址不被允许: {exc}"}

    # Test IMAP connection
    try:
        if body.imap_ssl:
            imap = imaplib.IMAP4_SSL(body.imap_host, body.imap_port, timeout=15)
        else:
            imap = imaplib.IMAP4(body.imap_host, body.imap_port, timeout=15)
        imap.login(body.email_address, body.password)
        imap.logout()
    except imaplib.IMAP4.error:
        return {"error": "IMAP 登录失败，请检查邮箱地址和密码"}
    except socket.timeout:
        return {"error": "IMAP 连接超时（15秒），请检查服务器地址和端口"}
    except Exception:
        return {"error": "IMAP 连接失败，请检查服务器地址、端口和网络设置"}

    # Test SMTP connection
    try:
        if body.smtp_ssl:
            smtp = smtplib.SMTP_SSL(body.smtp_host, body.smtp_port, timeout=15)
        else:
            smtp = smtplib.SMTP(body.smtp_host, body.smtp_port, timeout=15)
        smtp.login(body.email_address, body.password)
        smtp.quit()
    except smtplib.SMTPAuthenticationError:
        return {"error": "SMTP 登录失败，请检查邮箱地址和密码"}
    except socket.timeout:
        return {"error": "SMTP 连接超时（15秒），请检查服务器地址和端口"}
    except Exception:
        return {"error": "SMTP 连接失败，请检查服务器地址、端口和网络设置"}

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
