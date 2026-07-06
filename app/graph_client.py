"""Microsoft Graph email backend (for a.pauly@analytica-data.com etc.)."""
import base64
from datetime import datetime, timedelta, timezone
import requests
from msal import ConfidentialClientApplication
from .config import (
    GRAPH_TENANT_ID, GRAPH_CLIENT_ID, GRAPH_CLIENT_SECRET,
    GRAPH_MAILBOX, GRAPH_AUTHORITY, GRAPH_SCOPE, GRAPH_BASE,
    EMAIL_CUTOFF_DATE, GRAPH_WEBHOOK_CLIENT_STATE,
)
from .logger import get

log = get("segmic.graph")
_app = None


def _get_app():
    global _app
    if _app is None:
        _app = ConfidentialClientApplication(
            client_id=GRAPH_CLIENT_ID,
            client_credential=GRAPH_CLIENT_SECRET,
            authority=GRAPH_AUTHORITY,
        )
    return _app


def get_token() -> str:
    res = _get_app().acquire_token_for_client(scopes=GRAPH_SCOPE)
    if "access_token" not in res:
        raise RuntimeError(f"Graph auth failed: {res}")
    return res["access_token"]


def _headers():
    return {"Authorization": f"Bearer {get_token()}", "Content-Type": "application/json"}


def list_unread_messages(top: int = 20) -> list:
    cutoff = f"{EMAIL_CUTOFF_DATE}T00:00:00Z"
    flt = f"isRead eq false and receivedDateTime ge {cutoff}"
    url = (f"{GRAPH_BASE}/users/{GRAPH_MAILBOX}/mailFolders/Inbox/messages"
           f"?$filter={requests.utils.quote(flt)}"
           f"&$top={top}&$orderby=receivedDateTime asc"
           f"&$select=id,subject,from,toRecipients,body,bodyPreview,hasAttachments,"
           f"receivedDateTime,conversationId,internetMessageId")
    r = requests.get(url, headers=_headers(), timeout=30)
    r.raise_for_status()
    msgs = r.json().get("value", [])
    # Pre-fetch attachments so downstream code doesn't need a special path
    for m in msgs:
        if m.get("hasAttachments"):
            m["attachments"] = _fetch_attachments(m["id"])
        else:
            m["attachments"] = []
    return msgs


def _fetch_attachments(message_id: str) -> list:
    url = f"{GRAPH_BASE}/users/{GRAPH_MAILBOX}/messages/{message_id}/attachments"
    r = requests.get(url, headers=_headers(), timeout=30)
    r.raise_for_status()
    out = []
    for a in r.json().get("value", []):
        if a.get("@odata.type", "").endswith("fileAttachment"):
            out.append({
                "name": a.get("name"),
                "contentType": a.get("contentType"),
                "contentBytes": a.get("contentBytes"),
            })
    return out


def get_attachments(message) -> list:
    if isinstance(message, dict):
        return message.get("attachments", []) or []
    return _fetch_attachments(str(message))


def mark_read(message):
    msg_id = message["id"] if isinstance(message, dict) else str(message)
    url = f"{GRAPH_BASE}/users/{GRAPH_MAILBOX}/messages/{msg_id}"
    requests.patch(url, headers=_headers(), json={"isRead": True}, timeout=30)


def move_to_failed(message):
    """No-op — leave failed emails unread in inbox for review."""
    return


def reply_message(message, html_body: str, attachments: list | None = None):
    msg_id = message["id"] if isinstance(message, dict) else str(message)
    url = f"{GRAPH_BASE}/users/{GRAPH_MAILBOX}/messages/{msg_id}/reply"
    payload = {"message": {"body": {"contentType": "HTML", "content": html_body}}}
    if attachments:
        payload["message"]["attachments"] = [
            {
                "@odata.type": "#microsoft.graph.fileAttachment",
                "name": a["name"],
                "contentType": a.get("contentType", "application/octet-stream"),
                "contentBytes": a["contentBytes"],
            } for a in attachments
        ]
    r = requests.post(url, headers=_headers(), json=payload, timeout=30)
    r.raise_for_status()


def send_mail(to_email: str, subject: str, html_body: str, attachments: list | None = None):
    url = f"{GRAPH_BASE}/users/{GRAPH_MAILBOX}/sendMail"
    payload = {
        "message": {
            "subject": subject,
            "body": {"contentType": "HTML", "content": html_body},
            "toRecipients": [{"emailAddress": {"address": to_email}}],
        },
        "saveToSentItems": True,
    }
    if attachments:
        payload["message"]["attachments"] = [
            {
                "@odata.type": "#microsoft.graph.fileAttachment",
                "name": a["name"],
                "contentType": a.get("contentType", "application/octet-stream"),
                "contentBytes": a["contentBytes"],
            } for a in attachments
        ]
    r = requests.post(url, headers=_headers(), json=payload, timeout=30)
    r.raise_for_status()


# --- Change-notification subscriptions (real-time push) ---
# Mail resources allow a max expiry of 4230 minutes (~2.94 days); renew before then.
_SUBSCRIPTION_MINUTES = 4200
_SUB_RESOURCE = f"users/{GRAPH_MAILBOX}/mailFolders('Inbox')/messages"


def _expiry() -> str:
    dt = datetime.now(timezone.utc) + timedelta(minutes=_SUBSCRIPTION_MINUTES)
    return dt.strftime("%Y-%m-%dT%H:%M:%S.0000000Z")


def create_subscription(notification_url: str) -> dict:
    """Ask Graph to POST to notification_url whenever an Inbox message is created."""
    payload = {
        "changeType": "created",
        "notificationUrl": notification_url,
        "resource": _SUB_RESOURCE,
        "expirationDateTime": _expiry(),
        "clientState": GRAPH_WEBHOOK_CLIENT_STATE,
    }
    r = requests.post(f"{GRAPH_BASE}/subscriptions", headers=_headers(),
                      json=payload, timeout=30)
    if not r.ok:
        log.error("Graph rejected subscription (%s): %s", r.status_code, r.text)
    r.raise_for_status()
    sub = r.json()
    log.info("Graph subscription created: id=%s expires=%s",
             sub.get("id"), sub.get("expirationDateTime"))
    return sub


def renew_subscription(subscription_id: str) -> dict:
    payload = {"expirationDateTime": _expiry()}
    r = requests.patch(f"{GRAPH_BASE}/subscriptions/{subscription_id}",
                       headers=_headers(), json=payload, timeout=30)
    r.raise_for_status()
    sub = r.json()
    log.info("Graph subscription renewed: id=%s expires=%s",
             sub.get("id"), sub.get("expirationDateTime"))
    return sub


def delete_subscription(subscription_id: str):
    try:
        requests.delete(f"{GRAPH_BASE}/subscriptions/{subscription_id}",
                        headers=_headers(), timeout=30)
        log.info("Graph subscription deleted: id=%s", subscription_id)
    except Exception as e:
        log.warning("Failed to delete subscription %s: %s", subscription_id, e)


def list_subscriptions() -> list:
    r = requests.get(f"{GRAPH_BASE}/subscriptions", headers=_headers(), timeout=30)
    r.raise_for_status()
    return r.json().get("value", [])


def health_check() -> dict:
    info = {}
    try:
        tok = get_token()
        info["token"] = f"OK (len={len(tok)})"
    except Exception as e:
        info["token"] = f"FAIL: {e}"
        return info
    try:
        msgs = list_unread_messages(top=1)
        info["inbox"] = f"OK, {len(msgs)} unread sampled"
    except Exception as e:
        info["inbox"] = f"FAIL: {e}"
    return info
