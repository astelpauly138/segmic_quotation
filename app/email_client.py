"""Email backend dispatcher.

Set EMAIL_BACKEND env var (default 'hostinger') to select the transport.

  EMAIL_BACKEND=hostinger  -> IMAP + SMTP (ai-estimation@segmic.com)
  EMAIL_BACKEND=graph      -> Microsoft Graph (a.pauly@analytica-data.com)

All downstream code imports `email_client` — it forwards every call to the
selected backend, and both backends expose the exact same function signatures.
"""
from .config import EMAIL_BACKEND

if EMAIL_BACKEND == "graph":
    from .graph_client import (
        list_unread_messages,
        get_attachments,
        mark_read,
        move_to_failed,
        reply_message,
        send_mail,
        health_check,
    )
    BACKEND_NAME = "graph"
else:
    from .hostinger_client import (
        list_unread_messages,
        get_attachments,
        mark_read,
        move_to_failed,
        reply_message,
        send_mail,
        health_check,
    )
    BACKEND_NAME = "hostinger"


def backend() -> str:
    return BACKEND_NAME
