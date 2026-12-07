"""邮件工具 - 提供邮件读取、搜索、发送功能"""

import asyncio
import contextvars
import datetime
import imaplib
import logging
import smtplib
import email
from email.mime.text import MIMEText
from email.header import decode_header

from app.tools import imap_utf7
from email.utils import parseaddr

from sqlalchemy import select

from app.core.config import get_settings
from app.core.security import decrypt_credential
from app.services.agent.native.tool_registry import ToolRegistry

from app.db.models import AgentSessionModel, UserEmailCredentialsModel
from app.db.session import create_db_session

logger = logging.getLogger(__name__)

_current_session_id: contextvars.ContextVar[str] = contextvars.ContextVar(
    "email_session_id", default=""
)


def set_current_session_id(session_id: str) -> None:
    _current_session_id.set(session_id)


def _get_credentials() -> dict[str, object] | None:
    """从数据库查询当前会话对应的邮箱凭据"""
    session_id = _current_session_id.get()
    if not session_id:
        return None
    db = create_db_session()
    try:
        row = db.scalar(
            select(AgentSessionModel.user_id).where(
                AgentSessionModel.session_id == session_id
            )
        )
        if row is None:
            return None
        user_id = row
        creds = db.scalar(
            select(UserEmailCredentialsModel).where(
                UserEmailCredentialsModel.user_id == user_id
            )
        )
        if creds is None:
            return None
        # 使用加密密码
        password = ""
        if creds.password_encrypted:
            password = decrypt_credential(creds.password_encrypted, secret=get_settings().auth_secret_key)
        return {
            "email": creds.email_address,
            "password": password,
            "imap_host": creds.imap_host,
            "imap_port": creds.imap_port,
            "imap_ssl": creds.imap_ssl,
            "smtp_host": creds.smtp_host,
            "smtp_port": creds.smtp_port,
            "smtp_ssl": creds.smtp_ssl,
        }
    finally:
        db.close()


def _imap_connect(host: str, port: int, ssl: bool) -> imaplib.IMAP4:
    """连接 IMAP 服务器，带 15 秒超时防止事件循环阻塞"""
    if ssl:
        return imaplib.IMAP4_SSL(host, port, timeout=15)
    else:
        return imaplib.IMAP4(host, port, timeout=15)


def _smtp_connect(host: str, port: int, ssl: bool) -> smtplib.SMTP:
    """连接 SMTP 服务器，带 15 秒超时防止事件循环阻塞"""
    if ssl:
        return smtplib.SMTP_SSL(host, port, timeout=15)
    else:
        return smtplib.SMTP(host, port, timeout=15)


async def send_notification_email(
    creds: dict[str, object],
    to: str,
    subject: str,
    body: str,
    is_html: bool = False,
    inline_image: tuple[str, bytes, str] | None = None,
) -> bool:
    """
    发送通知邮件（公共函数，供 notification_service 等外部模块调用）

    Args:
        creds: 邮箱凭据字典，包含 email, password, smtp_host, smtp_port, smtp_ssl
        to: 收件人邮箱地址
        subject: 邮件主题
        body: 邮件正文
        is_html: 正文是否为 HTML 格式
        inline_image: 可选内嵌图片 ``(cid, bytes, mime)``。用于把网站封面
            直接画在邮件里（比外链可靠：内网图片地址收件人未必能访问）。
            HTML 正文里用 ``<img src="cid:<cid>">`` 引用。

    Returns:
        True if sent successfully, False otherwise
    """
    return await asyncio.to_thread(_send_notification_email_impl, creds, to, subject, body, is_html, inline_image)


def _send_notification_email_impl(
    creds: dict[str, object],
    to: str,
    subject: str,
    body: str,
    is_html: bool = False,
    inline_image: tuple[str, bytes, str] | None = None,
) -> bool:
    email_addr = str(creds["email"])
    password = str(creds["password"])
    smtp_host = str(creds["smtp_host"])
    smtp_port = int(creds["smtp_port"])
    smtp_ssl = bool(creds["smtp_ssl"])

    try:
        subtype = "html" if is_html else "plain"
        if inline_image is not None and is_html:
            from email.mime.image import MIMEImage
            from email.mime.multipart import MIMEMultipart

            cid, data, mime = inline_image
            root = MIMEMultipart("related")
            root.attach(MIMEText(body, "html", "utf-8"))
            img = MIMEImage(data, _subtype=mime.split("/")[-1])
            img.add_header("Content-ID", f"<{cid}>")
            img.add_header("Content-Disposition", "inline", filename=f"{cid}.{mime.split('/')[-1]}")
            root.attach(img)
            msg = root
        else:
            msg = MIMEText(body, subtype, "utf-8")
        msg["From"] = email_addr
        msg["To"] = to
        msg["Subject"] = subject

        recipients = [addr.strip() for addr in to.split(",")]

        with _smtp_connect(smtp_host, smtp_port, smtp_ssl) as server:
            server.login(email_addr, password)
            server.send_message(msg, email_addr, recipients)

        return True
    except Exception as e:
        logger.error(f"Failed to send notification email: {e}")
        return False


def _decode_mime_header(header: str | None) -> str:
    """解码邮件头"""
    if not header:
        return ""
    decoded_parts = decode_header(header)
    result = []
    for part, charset in decoded_parts:
        if isinstance(part, bytes):
            result.append(part.decode(charset or "utf-8", errors="replace"))
        else:
            result.append(part)
    return "".join(result)


def _get_email_body(msg: email.message.Message) -> str:
    """提取邮件正文"""
    body = ""
    if msg.is_multipart():
        for part in msg.walk():
            content_type = part.get_content_type()
            if content_type == "text/plain":
                payload = part.get_payload(decode=True)
                if payload:
                    charset = part.get_content_charset() or "utf-8"
                    body = payload.decode(charset, errors="replace")
                    break
            elif content_type == "text/html" and not body:
                payload = part.get_payload(decode=True)
                if payload:
                    charset = part.get_content_charset() or "utf-8"
                    body = f"[HTML 内容]\n{payload.decode(charset, errors='replace')[:500]}..."
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            charset = msg.get_content_charset() or "utf-8"
            body = payload.decode(charset, errors="replace")
    return body


def _safe_fetch_message(imap: imaplib.IMAP4, msg_id: bytes | str) -> email.message.Message | None:
    """安全获取单封邮件，失败返回 None"""
    try:
        mid = msg_id if isinstance(msg_id, bytes) else msg_id.encode()
        status, msg_data = imap.fetch(mid, "(RFC822 FLAGS)")
        if status != "OK" or not msg_data:
            return None
        for item in msg_data:
            if isinstance(item, tuple) and len(item) >= 2:
                return email.message_from_bytes(item[1])
        # Fallback: msg_data[0] might be the raw response
        if msg_data[0] is not None and not isinstance(msg_data[0], bytes):
            return None
        return None
    except Exception:
        logger.warning("Failed to fetch email message", exc_info=True)
        return None


def _parse_imap_date(date_str: str, delta_days: int = 0) -> str:
    """将 YYYY-MM-DD 转为 IMAP DD-Mon-YYYY 格式，支持天数偏移"""
    import datetime
    try:
        dt = datetime.datetime.strptime(date_str, "%Y-%m-%d")
        adjusted = dt + datetime.timedelta(days=delta_days)
        return adjusted.strftime("%d-%b-%Y")
    except ValueError:
        return ""


# Cache: host:port → UTC offset in hours
_server_tz_cache: dict[str, float] = {}

# IMAP folder name → Chinese display name
_FOLDER_DISPLAY_NAMES: dict[str, str] = {
    "inbox": "收件箱",
    "sent": "已发送",
    "draft": "草稿箱",
    "trash": "已删除",
    "junk": "垃圾邮件",
    "spam": "垃圾邮件",
    "archive": "归档",
    "templates": "模板",
}

# User-facing folder name → IMAP SELECT target (try common providers)
_FOLDER_IMAP_TARGETS: dict[str, list[str]] = {
    "inbox": ["INBOX"],
    "sent": ["SENT", "Sent", "Sent Items", "[Gmail]/Sent Mail"],
    "draft": ["DRAFTS", "Draft", "Drafts", "[Gmail]/Drafts"],
    "trash": ["TRASH", "Trash", "Deleted Items", "[Gmail]/Trash"],
    "junk": ["Junk", "Junk E-mail", "[Gmail]/Spam"],
    "spam": ["Junk", "Junk E-mail", "[Gmail]/Spam"],
    "archive": ["Archive", "[Gmail]/All Mail"],
    "templates": ["Templates"],
}


def _list_mailboxes(imap: imaplib.IMAP4) -> list[tuple[bytes, str, bool]]:
    """LIST 全部邮箱，返回 (原始名, 解码显示名, 是否容器)。

    原始名是服务器期望的 modified UTF-7 形式（bytes，可直接传 select）；
    解码显示名给人/模型看（「项目邮件」而不是 &XfJT0ZAB-）。
    第三个元素是 \\Noselect 标记：Coremail 的「其他文件夹」这类目录只是
    分类容器，不能直接 SELECT，必须进入其子文件夹。
    """
    status, folder_list = imap.list()
    if status != "OK" or not folder_list:
        return []
    import re

    pattern = re.compile(rb'^(\([^)]*\))\s+(?:"([^"]*)"|NIL)\s+(?P<name>.+)$')
    out: list[tuple[bytes, str, bool]] = []
    for item in folder_list or []:
        if not isinstance(item, bytes):
            continue
        match = pattern.match(item)
        flags = match.group(1) if match else b""
        raw_name = (match.group("name") if match else item).strip()
        if raw_name.startswith(b'"') and raw_name.endswith(b'"') and len(raw_name) >= 2:
            raw_name = raw_name[1:-1]
        try:
            display = imap_utf7.decode(raw_name.decode("ascii"))
        except UnicodeDecodeError:
            display = raw_name.decode("utf-8", errors="replace")
        noselect = b"\\Noselect" in flags or b"\\NoSelect" in flags
        out.append((raw_name, display, noselect))
    return out


def _resolve_imap_folder(imap: imaplib.IMAP4, folder: str) -> bytes | str:
    """把用户/模型给的名字解析成服务器认可的实际 mailbox。

    匹配顺序（覆盖 Coremail 等中文自定义目录）：
    1. 常见英文名映射表（inbox/sent/...）；
    2. 与 LIST 解码后的中文名精确 / 忽略大小写匹配 —— 用户从文件夹
       列表里复制的中文名就能直接用；
    3. 传入名本身就是 modified UTF-7 形式（&XfJT0ZAB-）时与原始名匹配；
    4. 兜底：对传入名做 modified UTF-7 编码后 select，仍失败原样返回。
    """
    mailboxes: list[tuple[bytes, str, bool]] = []
    try:
        mailboxes = _list_mailboxes(imap)
    except Exception:  # noqa: BLE001 -- LIST 失败退回旧行为
        mailboxes = []

    for candidate in _FOLDER_IMAP_TARGETS.get(folder.lower(), [folder]):
        try:
            status, _ = imap.select(candidate)
            if status == "OK":
                return candidate
        except Exception:  # noqa: BLE001
            continue

    encoded = imap_utf7.encode(folder)
    lowered = folder.lower()
    for raw, display, _noselect in mailboxes:
        raw_ascii = raw.decode("ascii", "replace")
        # 前缀匹配：传 "sent" 能命中 "Sent Messages" 这类带后缀的实际目录
        if (
            display == folder
            or display.lower() == lowered
            or display.lower().startswith(lowered)
            or raw_ascii == folder
            or raw_ascii == encoded
        ):
            return raw

    try:
        status, _ = imap.select(encoded)
        if status == "OK":
            return encoded
    except Exception:  # noqa: BLE001
        pass
    # Last resort: try the folder name as-is
    return folder


def _folder_display_name(folder: str) -> str:
    """Get Chinese display name for a folder, falling back to raw name."""
    known = _FOLDER_DISPLAY_NAMES.get(folder.lower())
    if known:
        return known
    # 模型可能直接传回服务器返回的 modified UTF-7 名（&UXZO1mWHTvZZOQ-）：
    # 展示前先解码，用户看到的永远是「其他文件夹」而不是乱码。
    try:
        if "&" in folder:
            return imap_utf7.decode(folder)
    except Exception:  # noqa: BLE001
        pass
    return folder


def _detect_server_utc_offset(imap: imaplib.IMAP4, host: str, port: int) -> float:
    """探测 IMAP 服务器的时区偏移（小时），结果会被缓存。"""
    import re
    cache_key = f"{host}:{port}"
    if cache_key in _server_tz_cache:
        return _server_tz_cache[cache_key]
    try:
        status, ids = imap.search(None, "ALL")
        if status != "OK" or not ids or not ids[0]:
            return 0.0
        # 取最新一封邮件的 INTERNALDATE
        latest_id = ids[0].split()[-1]
        status, data = imap.fetch(latest_id, "(INTERNALDATE)")
        if status != "OK" or not data or not isinstance(data[0], bytes):
            return 0.0
        match = re.search(rb'"([^"]+)"', data[0])
        if not match:
            return 0.0
        from email.utils import parsedate_to_datetime
        internal_dt = parsedate_to_datetime(match.group(1).decode())
        if internal_dt is None or internal_dt.tzinfo is None or internal_dt.utcoffset() is None:
            return 0.0
        offset = internal_dt.utcoffset().total_seconds() / 3600
        _server_tz_cache[cache_key] = offset
        return offset
    except Exception:
        logger.warning("Failed to detect server UTC offset", exc_info=True)
        return 0.0


def _user_date_to_server_date(date_str: str, server_offset: float) -> str:
    """将用户日期（假定 UTC+8）转为服务器本地日期，用于 IMAP SINCE/BEFORE。

    用户在中国（UTC+8），服务器可能在任意时区。
    算出用户日期零点对应的服务器区日期，返回 DD-Mon-YYYY 格式。
    """
    import datetime
    try:
        user_dt = datetime.datetime.strptime(date_str, "%Y-%m-%d")
        # 用户日期零点 → UTC
        user_tz = datetime.timezone(datetime.timedelta(hours=8))
        user_midnight = user_dt.replace(tzinfo=user_tz)
        # UTC 对应时刻
        utc_moment = user_midnight.astimezone(datetime.timezone.utc)
        # 服务器时区对应日期
        server_tz = datetime.timezone(datetime.timedelta(hours=server_offset))
        server_moment = utc_moment.astimezone(server_tz)
        return server_moment.strftime("%d-%b-%Y")
    except ValueError:
        return ""


def _email_date_utc(date_header: str | None) -> "datetime.datetime | None":
    """解析邮件 Date 头并转为 UTC datetime"""
    if not date_header:
        return None
    try:
        from email.utils import parsedate_to_datetime
        return parsedate_to_datetime(date_header)
    except Exception:
        logger.warning("Failed to parse email date header", exc_info=True)
        return None


def _is_date_in_range(date_header: str | None, since: str, before: str) -> bool:
    """检查邮件 Date 头是否在用户指定的时间范围内（归一化到 UTC 比较，不受服务器时区影响）"""
    import datetime
    if not since and not before:
        return True
    utc_dt = _email_date_utc(date_header)
    if utc_dt is None:
        return True  # 无法解析日期则保留
    # Normalize to UTC for apples-to-apples comparison
    if utc_dt.tzinfo is not None:
        utc_dt = utc_dt.astimezone(datetime.timezone.utc)
    utc_date = utc_dt.date()
    if since:
        try:
            since_date = datetime.datetime.strptime(since, "%Y-%m-%d").date()
            if utc_date < since_date:
                return False
        except ValueError:
            pass
    if before:
        try:
            before_date = datetime.datetime.strptime(before, "%Y-%m-%d").date()
            if utc_date > before_date:
                return False
        except ValueError:
            pass
    return True


def _auto_button_label(url: str | None) -> str:
    """按钮没给文字时按链接猜一个 —— 常见域名给固定文案，其余用「查看详情」。"""
    u = (url or "").strip().lower()
    if not u:
        return ""
    if "meeting" in u or "calendar" in u:
        return "查看日程"
    if "docs" in u or "document" in u:
        return "打开文档"
    if "chat" in u or "session" in u:
        return "回到对话"
    return "查看详情"


def _list_email_folders_impl() -> str:
    creds = _get_credentials()
    if not creds:
        return "❌ 尚未配置邮箱。请在侧边栏点击「邮箱设置」配置邮箱凭据。"

    try:
        imap = _imap_connect(
            str(creds["imap_host"]), int(creds["imap_port"]), bool(creds["imap_ssl"])
        )
        imap.login(str(creds["email"]), str(creds["password"]))

        # 列出所有文件夹
        status, folder_list = imap.list()

        if status != "OK":
            imap.logout()
            return "❌ 获取文件夹列表失败"

        # modified UTF-7 解码：中文自定义目录正常显示（Coremail 等）
        mailboxes = _list_mailboxes(imap)
        imap.logout()
        if not mailboxes:
            return "📭 未找到任何文件夹"

        # 显示文件夹列表（中文名已从 modified UTF-7 解码；容器目录单独标注）
        result = "📁 邮箱文件夹列表：\n\n"
        for _raw, display, noselect in mailboxes:
            result += f"• {display}" + ("（容器目录，含子文件夹，请读取其子文件夹）" if noselect else "") + "\n"

        result += f"\n共 {len(mailboxes)} 个文件夹"
        result += "\n\n💡 使用 read_emails(folder=\"文件夹名\") 读取指定文件夹的邮件"

        return result

    except Exception as e:
        return f"❌ 获取文件夹列表失败: {str(e)}"


def _read_emails_impl(
    folder: str = "inbox",
    limit: int = 10,
    offset: int = 0,
    unread_only: bool = False,
    since: str = "",
    before: str = "",
) -> str:
    creds = _get_credentials()
    if not creds:
        return "❌ 尚未配置邮箱。请在侧边栏点击「邮箱设置」配置邮箱凭据。"

    try:
        imap = _imap_connect(
            str(creds["imap_host"]), int(creds["imap_port"]), bool(creds["imap_ssl"])
        )
        imap.login(str(creds["email"]), str(creds["password"]))

        _target = _resolve_imap_folder(imap, folder)
        try:
            _sel_status, _ = imap.select(_target)
        except imaplib.IMAP4.error as _sel_exc:
            imap.logout()
            return (
                f"❌ 无法直接读取「{_folder_display_name(folder)}」：该文件夹在服务器上是"
                f"只读或容器目录（{_sel_exc}）。请选择它下面的子文件夹，或在网页版邮箱查看。"
            )
        if _sel_status != "OK":
            imap.logout()
            return (
                f"❌ 无法直接读取「{_folder_display_name(folder)}」：它可能是仅用于分类的"
                "容器目录（\\Noselect），请选择它下面的子文件夹；也可以先在网页版邮箱确认。"
            )

        # Detect server timezone offset for precise date conversion
        server_offset = _detect_server_utc_offset(
            imap, str(creds["imap_host"]), int(creds["imap_port"])
        )

        # Build IMAP search criteria with timezone-aware date conversion
        criteria_parts = []
        if unread_only:
            criteria_parts.append("UNSEEN")
        if since:
            server_since = _user_date_to_server_date(since, server_offset)
            if server_since:
                criteria_parts.append(f'SINCE "{server_since}"')
        if before:
            # BEFORE is strict less-than, so query the day after user's target
            import datetime as _dt
            _next = _dt.datetime.strptime(before, "%Y-%m-%d") + _dt.timedelta(days=1)
            server_before = _user_date_to_server_date(_next.strftime("%Y-%m-%d"), server_offset)
            if server_before:
                criteria_parts.append(f'BEFORE "{server_before}"')

        if criteria_parts:
            criteria = "(" + " ".join(criteria_parts) + ")"
        else:
            criteria = "ALL"

        status, message_ids = imap.search(None, criteria)

        if status != "OK" or not message_ids or not message_ids[0]:
            imap.logout()
            return f"📭 {_folder_display_name(folder)} 没有找到匹配的邮件"

        all_ids = message_ids[0].split()
        total_count = len(all_ids)

        # Apply offset and limit
        paged_ids = all_ids[offset:offset + limit] if offset > 0 else all_ids[-limit:]

        if not paged_ids:
            imap.logout()
            return f"📭 offset={offset} 超出范围，共 {total_count} 封邮件"

        emails = []
        for msg_id in paged_ids:
            msg = _safe_fetch_message(imap, msg_id)
            if msg is None:
                continue

            subject = _decode_mime_header(msg["Subject"])
            from_addr = parseaddr(msg["From"])[1]
            date_str = msg["Date"]
            # Determine read status from flags (approximate)
            is_read = True  # default
            try:
                mid = msg_id if isinstance(msg_id, bytes) else msg_id.encode()
                s, d = imap.fetch(mid, "(FLAGS)")
                if s == "OK" and d and d[0]:
                    flags_str = d[0].decode() if isinstance(d[0], bytes) else str(d[0])
                    is_read = "\\Seen" in flags_str
            except Exception:
                logger.debug("Failed to determine read status for message", exc_info=True)

            emails.append({
                "id": msg_id.decode() if isinstance(msg_id, bytes) else msg_id,
                "subject": subject[:50] + ("..." if len(subject) > 50 else ""),
                "from": from_addr,
                "date": date_str,
                "is_read": is_read,
            })

        imap.logout()

        # Client-side date filtering (UTC-based, immune to server timezone)
        if since or before:
            emails = [m for m in emails if _is_date_in_range(m.get("date", ""), since, before)]

        range_info = f"第 {offset + 1}-{offset + len(emails)} 封" if offset > 0 else f"最新 {len(emails)} 封"
        result = f"📬 {_folder_display_name(folder)} 共 {total_count} 封邮件（{range_info}）\n\n"
        for i, mail in enumerate(emails, offset + 1 if offset > 0 else 1):
            status_icon = "●" if not mail["is_read"] else "○"
            result += f"{status_icon} {i}. {mail['subject']}\n"
            result += f"   发件人: {mail['from']}\n"
            result += f"   时间: {mail['date']}\n"
            result += f"   ID: {mail['id']}\n\n"

        return result

    except Exception as e:
        return f"❌ 读取邮件失败: {str(e)}"


def _count_emails_impl(
    folder: str = "inbox",
    unread_only: bool = False,
    since: str = "",
    before: str = "",
) -> str:
    creds = _get_credentials()
    if not creds:
        return "❌ 尚未配置邮箱。请在侧边栏点击「邮箱设置」配置邮箱凭据。"

    try:
        imap = _imap_connect(
            str(creds["imap_host"]), int(creds["imap_port"]), bool(creds["imap_ssl"])
        )
        imap.login(str(creds["email"]), str(creds["password"]))

        _target = _resolve_imap_folder(imap, folder)
        try:
            _sel_status, _ = imap.select(_target)
        except imaplib.IMAP4.error as _sel_exc:
            imap.logout()
            return (
                f"❌ 无法直接读取「{_folder_display_name(folder)}」：该文件夹在服务器上是"
                f"只读或容器目录（{_sel_exc}）。请选择它下面的子文件夹，或在网页版邮箱查看。"
            )
        if _sel_status != "OK":
            imap.logout()
            return (
                f"❌ 无法直接读取「{_folder_display_name(folder)}」：它可能是仅用于分类的"
                "容器目录（\\Noselect），请选择它下面的子文件夹；也可以先在网页版邮箱确认。"
            )

        # Detect server timezone offset for precise date conversion
        server_offset = _detect_server_utc_offset(
            imap, str(creds["imap_host"]), int(creds["imap_port"])
        )

        # Build criteria with timezone-aware date conversion
        criteria_parts = []
        if unread_only:
            criteria_parts.append("UNSEEN")
        if since:
            server_since = _user_date_to_server_date(since, server_offset)
            if server_since:
                criteria_parts.append(f'SINCE "{server_since}"')
        if before:
            # BEFORE is strict less-than, so query the day after user's target
            import datetime as _dt
            _next = _dt.datetime.strptime(before, "%Y-%m-%d") + _dt.timedelta(days=1)
            server_before = _user_date_to_server_date(_next.strftime("%Y-%m-%d"), server_offset)
            if server_before:
                criteria_parts.append(f'BEFORE "{server_before}"')

        if criteria_parts:
            criteria = "(" + " ".join(criteria_parts) + ")"
        else:
            criteria = "ALL"

        status, message_ids = imap.search(None, criteria)
        imap.logout()

        if status != "OK" or not message_ids or not message_ids[0]:
            total = 0
        else:
            total = len(message_ids[0].split())

        # Also get total and unread counts for inbox
        result = f"📊 {_folder_display_name(folder)} 统计\n"
        result += f"   当前筛选: {criteria}\n"
        result += f"   邮件数量: {total} 封\n"

        return result

    except Exception as e:
        return f"❌ 统计邮件失败: {str(e)}"


def _search_emails_impl(
    query: str,
    since: str = "",
    before: str = "",
    from_address: str = "",
) -> str:
    creds = _get_credentials()
    if not creds:
        return "❌ 尚未配置邮箱。请在侧边栏点击「邮箱设置」配置邮箱凭据。"

    try:
        imap = _imap_connect(
            str(creds["imap_host"]), int(creds["imap_port"]), bool(creds["imap_ssl"])
        )
        imap.login(str(creds["email"]), str(creds["password"]))
        imap.select("INBOX")

        # Detect server timezone offset for precise date conversion
        server_offset = _detect_server_utc_offset(
            imap, str(creds["imap_host"]), int(creds["imap_port"])
        )

        # Build IMAP search criteria with timezone-aware date conversion
        criteria_parts = []
        if since:
            server_since = _user_date_to_server_date(since, server_offset)
            if server_since:
                criteria_parts.append(f'SINCE "{server_since}"')
        if before:
            # BEFORE is strict less-than, so query the day after user's target
            import datetime as _dt
            _next = _dt.datetime.strptime(before, "%Y-%m-%d") + _dt.timedelta(days=1)
            server_before = _user_date_to_server_date(_next.strftime("%Y-%m-%d"), server_offset)
            if server_before:
                criteria_parts.append(f'BEFORE "{server_before}"')
        if from_address:
            criteria_parts.append(f'FROM "{from_address}"')

        if criteria_parts:
            criteria = "(" + " ".join(criteria_parts) + ")"
        else:
            criteria = "ALL"

        status, message_ids = imap.search(None, criteria)

        if status != "OK" or not message_ids or not message_ids[0]:
            imap.logout()
            return f"📭 没有找到包含 '{query}' 的邮件"

        results = []
        query_lower = query.lower()

        for msg_id in reversed(message_ids[0].split()[-100:]):
            msg = _safe_fetch_message(imap, msg_id)
            if msg is None:
                continue

            subject = _decode_mime_header(msg["Subject"])
            from_addr = parseaddr(msg["From"])[1]
            date_str = msg["Date"]
            body = _get_email_body(msg)[:1000]

            # Apply UTC-based date filter (immune to server timezone)
            if not _is_date_in_range(date_str, since, before):
                continue

            if query_lower in subject.lower() or query_lower in body.lower():
                results.append({
                    "id": msg_id.decode() if isinstance(msg_id, bytes) else msg_id,
                    "subject": subject[:50],
                    "from": from_addr,
                    "date": date_str,
                    "snippet": body[:100].replace("\n", " "),
                })

            if len(results) >= 10:
                break

        imap.logout()

        if not results:
            return f"📭 没有找到包含 '{query}' 的邮件"

        result = f"🔍 搜索 '{query}' 找到 {len(results)} 封邮件\n\n"
        for i, mail in enumerate(results, 1):
            result += f"{i}. {mail['subject']}\n"
            result += f"   发件人: {mail['from']}\n"
            result += f"   时间: {mail['date']}\n"
            result += f"   摘要: {mail['snippet']}...\n"
            result += f"   ID: {mail['id']}\n\n"

        return result

    except Exception as e:
        return f"❌ 搜索邮件失败: {str(e)}"


def _get_email_impl(message_id: str) -> str:
    creds = _get_credentials()
    if not creds:
        return "❌ 尚未配置邮箱。请在侧边栏点击「邮箱设置」配置邮箱凭据。"

    try:
        imap = _imap_connect(
            str(creds["imap_host"]), int(creds["imap_port"]), bool(creds["imap_ssl"])
        )
        imap.login(str(creds["email"]), str(creds["password"]))
        imap.select("INBOX")

        msg = _safe_fetch_message(imap, message_id)
        if msg is None:
            imap.logout()
            return f"❌ 找不到邮件 {message_id}，可能已被删除或 ID 不正确"

        subject = _decode_mime_header(msg["Subject"])
        from_addr = parseaddr(msg["From"])[1]
        to_addr = parseaddr(msg["To"])[1]
        date_str = msg["Date"]
        body = _get_email_body(msg)

        attachments = []
        if msg.is_multipart():
            for part in msg.walk():
                if part.get_content_disposition() == "attachment":
                    filename = part.get_filename()
                    if filename:
                        attachments.append(_decode_mime_header(filename))

        imap.logout()

        result = "📧 邮件详情\n\n"
        result += f"主题: {subject}\n"
        result += f"发件人: {from_addr}\n"
        result += f"收件人: {to_addr}\n"
        result += f"时间: {date_str}\n"

        if attachments:
            result += f"附件: {', '.join(attachments)}\n"

        result += f"\n{'='*50}\n\n"
        result += body

        return result

    except Exception as e:
        return f"❌ 读取邮件失败: {str(e)}"


def _send_email_impl(
    to: str,
    subject: str,
    body: str,
    cc: str | None = None,
    is_html: bool = False,
    template: str | None = None,
    button_label: str | None = None,
    button_url: str | None = None,
) -> str:
    creds = _get_credentials()
    if not creds:
        return "❌ 尚未配置邮箱。请在侧边栏点击「邮箱设置」配置邮箱凭据。"

    # 用系统模板渲染：body 按空行分段，套进统一的深底印刷视觉
    if template:
        fname = (template or "").strip().lower()
        if fname not in ("notice", "通知"):
            return (
                f"❌ 未知模板：{template}。可用模板：notice（通用通知）。"
                "不需要模板时请不要传 template。"
            )
        from app.services import email_templates

        paragraphs = [p for p in (body or "").split("\n\n") if p.strip()]
        if not paragraphs:
            return "❌ 正文为空，无法套用模板。"
        html_body = email_templates.build_general_message(
            subject,
            paragraphs,
            eyebrow="通知",
            button_label=(button_label or "").strip() or _auto_button_label(button_url),
            button_url=(button_url or "").strip(),
            signer="此邮件由 AgenticOS 邮箱助手发送",
        )
        body = html_body
        is_html = True

    email_addr = str(creds["email"])
    password = str(creds["password"])
    smtp_host = str(creds["smtp_host"])
    smtp_port = int(creds["smtp_port"])
    smtp_ssl = bool(creds["smtp_ssl"])

    try:
        subtype = "html" if is_html else "plain"
        msg = MIMEText(body, subtype, "utf-8")
        msg["From"] = email_addr
        msg["To"] = to
        msg["Subject"] = subject
        if cc:
            msg["Cc"] = cc

        recipients = [addr.strip() for addr in to.split(",")]
        if cc:
            recipients.extend([addr.strip() for addr in cc.split(",")])

        with _smtp_connect(smtp_host, smtp_port, smtp_ssl) as server:
            server.login(email_addr, password)
            server.send_message(msg, email_addr, recipients)

        format_label = "HTML" if is_html else "纯文本"
        result = f"✅ 邮件发送成功！（{format_label}）\n收件人: {to}\n主题: {subject}"
        if cc:
            result += f"\n抄送: {cc}"
        return result

    except Exception as e:
        return f"❌ 发送邮件失败: {str(e)}"


def register_email_tools(registry: ToolRegistry):
    """注册邮件工具到 ToolRegistry"""

    @registry.tool(display_name="列出邮箱文件夹")
    async def list_email_folders() -> str:
        """
        列出邮箱中所有可用的文件夹/目录。
        适用于 Coremail 等支持自建目录的内网邮箱系统。
        """
        return await asyncio.to_thread(_list_email_folders_impl)

    @registry.tool(display_name="读取邮件")
    async def read_emails(
        folder: str = "inbox",
        limit: int = 10,
        offset: int = 0,
        unread_only: bool = False,
        since: str = "",
        before: str = "",
    ) -> str:
        """
        读取邮件列表，支持分页、时间范围和未读筛选

        Args:
            folder: 邮箱文件夹，常见值: inbox, sent, draft, trash, junk, archive
            limit: 返回邮件数量，默认10
            offset: 跳过前N封邮件，默认0（用于分页）
            unread_only: 是否只显示未读邮件，默认false
            since: 起始日期，格式 YYYY-MM-DD，只返回该日期之后的邮件
            before: 结束日期，格式 YYYY-MM-DD，只返回该日期之前的邮件
        """
        return await asyncio.to_thread(_read_emails_impl, folder, limit, offset, unread_only, since, before)

    @registry.tool(display_name="统计邮件数")
    async def count_emails(
        folder: str = "inbox",
        unread_only: bool = False,
        since: str = "",
        before: str = "",
    ) -> str:
        """
        统计邮件数量

        Args:
            folder: 邮箱文件夹，常见值: inbox, sent, draft, trash, junk, archive
            unread_only: 是否只统计未读邮件，默认false
            since: 起始日期，格式 YYYY-MM-DD
            before: 结束日期，格式 YYYY-MM-DD
        """
        return await asyncio.to_thread(_count_emails_impl, folder, unread_only, since, before)

    @registry.tool(display_name="搜索邮件")
    async def search_emails(
        query: str,
        since: str = "",
        before: str = "",
        from_address: str = "",
    ) -> str:
        """
        搜索邮件（按关键词搜索主题和正文）

        Args:
            query: 搜索关键词（搜索主题和正文）
            since: 起始日期，格式 YYYY-MM-DD
            before: 结束日期，格式 YYYY-MM-DD
            from_address: 发件人地址筛选
        """
        return await asyncio.to_thread(_search_emails_impl, query, since, before, from_address)

    @registry.tool(display_name="查看邮件")
    async def get_email(message_id: str) -> str:
        """
        读取邮件完整内容

        Args:
            message_id: 邮件ID（从 read_emails 或 search_emails 返回）
        """
        return await asyncio.to_thread(_get_email_impl, message_id)

    @registry.tool(display_name="发送邮件", requires_approval=True)
    async def send_email(
        to: str,
        subject: str,
        body: str,
        cc: str | None = None,
        is_html: bool = False,
        template: str | None = None,
        button_label: str | None = None,
        button_url: str | None = None,
    ) -> str:
        """
        发送邮件（需要用户确认后才能发送）

        Args:
            to: 收件人邮箱地址，多个用逗号分隔
            subject: 邮件主题
            body: 邮件正文。template 为空时按 is_html 决定纯文本/HTML 直发；
                  指定 template 时，body 作为「正文内容」填进模板。
            cc: 抄送邮箱地址，多个用逗号分隔（可选）
            is_html: 正文是否为 HTML 格式（仅 template 为空时生效，默认 false 纯文本）
            template: 可选，用系统设计好的邮件模板渲染正文，取值：
                      ``notice``（通用通知，深底印刷风格）。
                      用模板时正文段落用空行分隔，会做成带品牌视觉的 HTML。
            button_label: 模板里的行动按钮文字（可选，需同时给 button_url）
            button_url: 模板里的行动按钮链接（可选，需同时给 button_label）
        """
        return await asyncio.to_thread(_send_email_impl, to, subject, body, cc, is_html, template, button_label, button_url)

    # ------------------------------------------------------------------
    # 通讯录查询（LDAP）：把"发给张三"换成真实邮箱
    # ------------------------------------------------------------------
    # 为什么由邮箱助手带这个能力：用户最自然的说法是"发给张伟"，而不是背
    # 邮箱地址。没有这条工具，模型只能让用户自己去找邮箱，或者猜一个不存在的
    # 地址发出去（静默失败）。这里直接查企业目录。
    @registry.tool(display_name="按姓名查邮箱")
    async def lookup_contact(keyword: str, limit: int = 8) -> str:
        """
        在企业通讯录（LDAP）里按姓名、邮箱或账号查人，用于"发给张三"这类请求。
        只读查询，不会暴露任何密码。

        Args:
            keyword: 姓名、邮箱或账号（支持部分匹配，如"张"、"zhangwei"）
            limit: 最多返回几条，默认 8
        """
        from app.services.ldap_auth_service import LdapAuthError, LdapAuthService
        from app.core.config import get_settings

        kw = (keyword or "").strip()
        if not kw:
            return "❌ 请提供要查询的姓名、邮箱或账号。"

        try:
            with create_db_session() as db:
                service = LdapAuthService(get_settings(), db)
                if not service.enabled:
                    return (
                        "❌ 企业通讯录（LDAP）未启用，无法按姓名查邮箱。"
                        "请到「管理后台 → 系统设置 → LDAP」开启，或直接提供收件人邮箱地址。"
                    )
                people = await service.lookup_people(kw, limit=max(1, min(int(limit or 8), 20)))
        except LdapAuthError as exc:
            return f"❌ 查询通讯录失败：{exc}"
        except Exception as exc:  # noqa: BLE001 -- 网络/配置异常不该让整轮对话失败
            logger.warning("lookup_contact failed: %s", exc)
            return f"❌ 查询通讯录时出错：{exc}"

        if not people:
            return (
                f"未在通讯录中找到与「{kw}」匹配的人。"
                "可以换用更完整的姓名、邮箱前缀，或直接向用户确认邮箱地址。"
            )

        lines = [f"找到 {len(people)} 位匹配「{kw}」的联系人："]
        for i, person in enumerate(people, 1):
            name = person.get("name") or "(无姓名)"
            addr = person.get("email") or "(无邮箱)"
            account = person.get("username") or ""
            suffix = f"（账号 {account}）" if account and account != addr else ""
            lines.append(f"{i}. {name} — {addr}{suffix}")
        if len(people) == 1:
            lines.append("")
            lines.append("只有一位匹配，可以直接用这个邮箱发信。")
        else:
            lines.append("")
            lines.append("有多个匹配，请向用户确认是哪一位再发信。")
        return "\n".join(lines)
