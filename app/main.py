import threading
import time
from contextlib import asynccontextmanager
from fastapi import FastAPI, Request
from fastapi.responses import PlainTextResponse, Response

from . import email_client as mail
from . import supabase_client as db
from . import listener
from .pipeline import handle_message
from .config import (
    EMAIL_BACKEND, EMAIL_CUTOFF_DATE,
    IMAP_HOST, IMAP_PORT, SMTP_HOST, SMTP_PORT, MAIL_USER,
    GRAPH_MAILBOX, GRAPH_TENANT_ID,
    SUPABASE_URL, LLM_MODEL, LLM_MODEL_WEBSEARCH, SAFETY_POLL_INTERVAL_SECONDS,
    USE_GRAPH_WEBHOOK, PUBLIC_BASE_URL, GRAPH_WEBHOOK_PATH, GRAPH_WEBHOOK_CLIENT_STATE,
    ALLOWED_SENDERS,
)
from .logger import setup_logging, get

setup_logging()
log = get("segmic")

_process_lock = threading.Lock()


def _process_unread(source: str):
    if not _process_lock.acquire(blocking=False):
        log.info("Skip trigger (%s) — another pass in progress", source)
        return
    try:
        msgs = mail.list_unread_messages(top=20)
        if not msgs:
            log.info("Trigger=%s | no unread messages", source)
            return
        log.info("Trigger=%s | %d unread message(s) to process", source, len(msgs))
        for m in msgs:
            subj = (m.get("subject") or "")[:80]
            frm = ((m.get("from") or {}).get("emailAddress") or {}).get("address", "?")
            if ALLOWED_SENDERS and frm.lower() not in ALLOWED_SENDERS:
                log.info("── skip id=%s from=%s (not in ALLOWED_SENDERS)",
                         str(m.get("id"))[:12], frm)
                continue
            log.info("── id=%s from=%s | %s", str(m.get("id"))[:12], frm, subj)
            try:
                result = handle_message(m)
                log.info("   ✅ intent=%s rfq=%s",
                         result.get("intent"), result.get("rfq_number"))
            except Exception as e:
                log.exception("   ❌ Failed to process message: %s", e)
    finally:
        _process_lock.release()


def _startup_checks():
    log.info("=" * 70)
    log.info("Segmic Quotation Generator — starting")
    log.info("=" * 70)
    log.info("Email backend: %s", EMAIL_BACKEND.upper())
    if EMAIL_BACKEND == "graph":
        log.info("Mailbox      : %s", GRAPH_MAILBOX)
        log.info("Tenant       : %s…", (GRAPH_TENANT_ID or "MISSING")[:8])
    else:
        log.info("Mailbox      : %s", MAIL_USER)
        log.info("IMAP         : %s:%s", IMAP_HOST, IMAP_PORT)
        log.info("SMTP         : %s:%s", SMTP_HOST, SMTP_PORT)
    log.info("LLM model    : %s (via OpenRouter)", LLM_MODEL)
    log.info("Web-search   : %s", LLM_MODEL_WEBSEARCH)
    log.info("Supabase URL : %s", SUPABASE_URL)
    log.info("Cutoff date  : on/after %s", EMAIL_CUTOFF_DATE)
    log.info("Safety poll  : every %ds", SAFETY_POLL_INTERVAL_SECONDS)

    hc = mail.health_check()
    for k, v in hc.items():
        marker = "✅" if not str(v).startswith("FAIL") else "❌"
        log.info("[%s] %s %s", mail.backend(), marker, f"{k}: {v}")

    try:
        db.select("enquiries", "limit=1")
        log.info("[Supabase] ✅ Reachable")
    except Exception as e:
        log.error("[Supabase] ❌ %s", e)
    log.info("=" * 70)


def _webhook_enabled() -> bool:
    """Real-time Graph push is only possible with a public HTTPS URL."""
    return (
        EMAIL_BACKEND == "graph"
        and USE_GRAPH_WEBHOOK
        and PUBLIC_BASE_URL.startswith("https://")
    )


# Holds the active subscription id so the renewal thread and shutdown can reach it.
_subscription = {"id": None}


def _renew_loop():
    """Renew the Graph subscription well before its ~3-day expiry."""
    from . import graph_client as gc
    # Renew every ~2 days (subscription lives ~2.9 days).
    interval = 2 * 24 * 60 * 60
    while True:
        time.sleep(interval)
        sub_id = _subscription.get("id")
        if not sub_id:
            continue
        try:
            gc.renew_subscription(sub_id)
        except Exception as e:
            log.exception("Subscription renewal failed: %s — recreating", e)
            try:
                _subscription["id"] = gc.create_subscription(_notification_url()).get("id")
            except Exception as e2:
                log.exception("Subscription recreate failed: %s", e2)


def _notification_url() -> str:
    return f"{PUBLIC_BASE_URL}{GRAPH_WEBHOOK_PATH}"


def _delayed_webhook_start():
    # Microsoft validates the notification URL by calling it synchronously during
    # subscription creation. That call must reach a LIVE server — but this code
    # runs inside lifespan startup, before uvicorn is accepting requests. So we
    # wait briefly for the server to come up, then create the subscription.
    time.sleep(4)
    try:
        _start_graph_webhook()
    except Exception as e:
        log.exception("Webhook setup failed — falling back to polling: %s", e)
        listener.start(_process_unread)


def _start_graph_webhook():
    from . import graph_client as gc
    # Clean up any stale subscriptions pointing at our URL, then create a fresh one.
    try:
        for s in gc.list_subscriptions():
            if s.get("notificationUrl") == _notification_url():
                gc.delete_subscription(s["id"])
    except Exception as e:
        log.warning("Could not list/clean old subscriptions: %s", e)
    _subscription["id"] = gc.create_subscription(_notification_url()).get("id")
    threading.Thread(target=_renew_loop, daemon=True, name="graph-sub-renew").start()
    log.info("Graph webhook active → %s", _notification_url())


@asynccontextmanager
async def lifespan(app: FastAPI):
    _startup_checks()
    if _webhook_enabled():
        # Push mode: real-time webhook only, no polling. Created after the server
        # is live (see _delayed_webhook_start) so Graph's validation call succeeds.
        threading.Thread(target=_delayed_webhook_start, daemon=True,
                         name="webhook-init").start()
    else:
        if EMAIL_BACKEND == "graph" and USE_GRAPH_WEBHOOK:
            log.warning("USE_GRAPH_WEBHOOK is on but PUBLIC_BASE_URL is not a public "
                        "https:// URL — staying on polling.")
        listener.start(_process_unread)
    yield
    sub_id = _subscription.get("id")
    if sub_id:
        from . import graph_client as gc
        gc.delete_subscription(sub_id)


app = FastAPI(title="Segmic Quotation Generator", lifespan=lifespan)


@app.api_route(GRAPH_WEBHOOK_PATH, methods=["POST"])
async def graph_webhook(request: Request):
    # 1) Validation handshake: Graph calls with ?validationToken=... on subscription
    #    creation/renewal and expects the raw token echoed back as text/plain, fast.
    token = request.query_params.get("validationToken")
    if token:
        return PlainTextResponse(content=token, status_code=200)

    # 2) Real notification. Ack immediately (must respond within seconds), then
    #    process in the background so we never block Graph's delivery.
    body = await request.json()
    for note in body.get("value", []):
        if note.get("clientState") != GRAPH_WEBHOOK_CLIENT_STATE:
            log.warning("Webhook notification with bad clientState — ignoring")
            return Response(status_code=202)
    threading.Thread(target=_process_unread, args=("webhook",),
                     daemon=True, name="webhook-process").start()
    return Response(status_code=202)


@app.get("/health")
def health():
    return {"ok": True, "backend": mail.backend()}


@app.post("/poll")
def poll_now():
    _process_unread("manual")
    return {"triggered": True, "backend": mail.backend()}


@app.get("/rfq/{rfq_number}")
def get_rfq(rfq_number: str):
    return {
        "enquiry": db.get_enquiry(rfq_number),
        "supplier_quotations": db.get_supplier_quotes(rfq_number),
        "generated_quotations": db.get_generated_quotes(rfq_number),
    }
