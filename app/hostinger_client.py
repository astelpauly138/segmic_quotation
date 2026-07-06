"""IMAP + SMTP client for Hostinger. Drop-in replacement for the old Graph client.

Public functions (mirror the old graph_client surface as closely as possible):
- list_unread_messages(top=20)
- get_attachments(message)          -> the pre-fetched list on the message dict
- mark_read(message)
- move_to_failed(message)           -> no-op (user disabled)
- reply_message(message, html_body, attachments=None)
- send_mail(to_email, subject, html_body)
"""
from __future__ import annotations

import base64
import re
import smtplib
import ssl
from contextlib import contextmanager
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr

from imap_tools import MailBox, MailMessageFlags, AND

from .config import (
    IMAP_HOST, IMAP_PORT, SMTP_HOST, SMTP_PORT,
    MAIL_USER, MAIL_PASSWORD, MAIL_FROM_NAME, EMAIL_CUTOFF_DATE,
)
from .logger import get

log = get("segmic.email")


# ------------------------------------------------------------------
# IMAP helpers
# ------------------------------------------------------------------
@contextmanager
def _mailbox(folder: str = "INBOX"):
    mb = MailBox(IMAP_HOST, port=IMAP_PORT)
    mb.login(MAIL_USER, MAIL_PASSWORD, initial_folder=folder)
    try:
        yield mb
    finally:
        try:
            mb.logout()
        except Exception:
            pass


def _cutoff_date():
    try:
        return datetime.strptime(EMAIL_CUTOFF_DATE, "%Y-%m-%d").date()
    except Exception:
        return None


def _header(msg, name: str) -> str | None:
    if not getattr(msg, "headers", None):
        return None
    val = msg.headers.get(name.lower()) or msg.headers.get(name)
    if isinstance(val, (list, tuple)) and val:
        return val[0]
    return val if isinstance(val, str) else None


def _msg_to_dict(msg) -> dict:
    """Normalize an imap_tools MailMessage into the shape our pipeline expects."""
    from_email, _ = parseaddr(msg.from_ or "")
    msg_id_hdr = _header(msg, "Message-Id") or _header(msg, "Message-ID")
    refs_hdr = _header(msg, "References")
    return {
        "id": str(msg.uid),
        "uid": str(msg.uid),
        "internetMessageId": msg_id_hdr,
        "subject": msg.subject or "",
        "from": {"emailAddress": {"address": from_email, "name": msg.from_values.name if msg.from_values else ""}},
        "toRecipients": [
            {"emailAddress": {"address": a.email, "name": a.name}}
            for a in (msg.to_values or [])
        ],
        "body": {
            "contentType": "html" if msg.html else "text",
            "content": msg.html or msg.text or "",
        },
        "bodyPreview": (msg.text or msg.html or "")[:250],
        "hasAttachments": bool(msg.attachments),
        "receivedDateTime": (msg.date or datetime.now(timezone.utc)).isoformat(),
        "conversationId": None,
        "attachments": [
            {
                "name": a.filename or "attachment",
                "contentType": a.content_type or "application/octet-stream",
                "contentBytes": base64.b64encode(a.payload or b"").decode(),
            }
            for a in msg.attachments
        ],
        # keep original for reply threading
        "_raw_message_id": msg_id_hdr,
        "_raw_references": refs_hdr,
    }


# ------------------------------------------------------------------
# Public API
# ------------------------------------------------------------------
def list_unread_messages(top: int = 20) -> list:
    cutoff = _cutoff_date()
    with _mailbox() as mb:
        criteria = "UNSEEN"
        if cutoff:
            criteria = AND(seen=False, date_gte=cutoff)
        msgs = list(mb.fetch(criteria=criteria, limit=top, mark_seen=False, reverse=False))
    return [_msg_to_dict(m) for m in msgs]


def get_attachments(message: dict) -> list:
    """Attachments were pre-fetched in list_unread_messages. Just return them."""
    return message.get("attachments", []) or []


def mark_read(message):
    uid = message["uid"] if isinstance(message, dict) else str(message)
    try:
        with _mailbox() as mb:
            mb.flag(uid, MailMessageFlags.SEEN, True)
    except Exception as e:
        log.warning("mark_read failed for uid=%s: %s", uid, e)


def move_to_failed(message):
    """No-op per user preference — failed emails stay unread in INBOX."""
    return


def _build_reply_email(orig: dict, html_body: str, attachments: list | None = None) -> EmailMessage:
    orig_from = (orig.get("from") or {}).get("emailAddress", {}) or {}
    to_addr = orig_from.get("address")
    to_name = orig_from.get("name") or ""

    orig_subject = orig.get("subject") or ""
    reply_subject = orig_subject if orig_subject.lower().startswith("re:") else f"Re: {orig_subject}"

    em = EmailMessage()
    em["From"] = formataddr((MAIL_FROM_NAME, MAIL_USER))
    em["To"] = formataddr((to_name, to_addr)) if to_addr else MAIL_USER
    em["Subject"] = reply_subject
    em["Message-ID"] = make_msgid(domain=(MAIL_USER.split("@")[-1] if "@" in MAIL_USER else "segmic.com"))

    orig_msg_id = orig.get("_raw_message_id") or orig.get("internetMessageId")
    if orig_msg_id:
        em["In-Reply-To"] = orig_msg_id
        refs = orig.get("_raw_references")
        em["References"] = (refs + " " + orig_msg_id) if refs else orig_msg_id

    em.set_content("This message contains HTML. Please view in an HTML-capable client.")
    em.add_alternative(html_body or "<p></p>", subtype="html")

    for a in (attachments or []):
        try:
            data = base64.b64decode(a["contentBytes"])
        except Exception:
            continue
        maintype, _, subtype = (a.get("contentType") or "application/octet-stream").partition("/")
        em.add_attachment(data, maintype=maintype or "application",
                          subtype=subtype or "octet-stream",
                          filename=a.get("name") or "attachment")
    return em


def _smtp_send(em: EmailMessage):
    ctx = ssl.create_default_context()
    with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT, context=ctx, timeout=60) as s:
        s.login(MAIL_USER, MAIL_PASSWORD)
        s.send_message(em)


def _append_to_sent(em: EmailMessage):
    try:
        with _mailbox() as mb:
            mb.append(em.as_bytes(), "INBOX.Sent", dt=datetime.now(timezone.utc),
                      flag_set=[MailMessageFlags.SEEN])
    except Exception as e:
        log.debug("Could not append to Sent (non-fatal): %s", e)


def reply_message(message: dict, html_body: str, attachments: list | None = None):
    em = _build_reply_email(message, html_body, attachments)
    _smtp_send(em)
    _append_to_sent(em)


def health_check() -> dict:
    info = {}
    try:
        msgs = list_unread_messages(top=1)
        info["imap"] = f"OK, {len(msgs)} unread sampled"
    except Exception as e:
        info["imap"] = f"FAIL: {e}"
    return info


def send_mail(to_email: str, subject: str, html_body: str, attachments: list | None = None):
    em = EmailMessage()
    em["From"] = formataddr((MAIL_FROM_NAME, MAIL_USER))
    em["To"] = to_email
    em["Subject"] = subject
    em["Message-ID"] = make_msgid(domain=(MAIL_USER.split("@")[-1] if "@" in MAIL_USER else "segmic.com"))
    em.set_content("This message contains HTML. Please view in an HTML-capable client.")
    em.add_alternative(html_body or "<p></p>", subtype="html")
    for a in (attachments or []):
        try:
            data = base64.b64decode(a["contentBytes"])
        except Exception:
            continue
        maintype, _, subtype = (a.get("contentType") or "application/octet-stream").partition("/")
        em.add_attachment(data, maintype=maintype or "application",
                          subtype=subtype or "octet-stream",
                          filename=a.get("name") or "attachment")
    _smtp_send(em)
    _append_to_sent(em)
