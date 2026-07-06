"""Trigger backend for new-mail events.

- Hostinger backend: IMAP IDLE for push + a safety poll.
- Graph backend    : polling every SAFETY_POLL_INTERVAL_SECONDS.
"""
import threading
import time

from .config import (
    IMAP_HOST, IMAP_PORT, MAIL_USER, MAIL_PASSWORD,
    SAFETY_POLL_INTERVAL_SECONDS, EMAIL_BACKEND,
)
from .logger import get

log = get("segmic.listener")
IDLE_TIMEOUT_SECONDS = 25 * 60  # renew IDLE before Hostinger 30-min timeout


def _run_idle(callback):
    from imap_tools import MailBox
    backoff = 5
    while True:
        try:
            log.info("IDLE: connecting to %s:%s ...", IMAP_HOST, IMAP_PORT)
            with MailBox(IMAP_HOST, port=IMAP_PORT).login(
                MAIL_USER, MAIL_PASSWORD, initial_folder="INBOX"
            ) as mb:
                log.info("IDLE: connected — waiting for new mail push")
                try:
                    callback("idle-connect-catchup")
                except Exception as e:
                    log.exception("Callback during catch-up failed: %s", e)
                backoff = 5
                while True:
                    responses = mb.idle.wait(timeout=IDLE_TIMEOUT_SECONDS)
                    if responses:
                        log.info("IDLE: server pushed %d update(s)", len(responses))
                        try:
                            callback("idle-push")
                        except Exception as e:
                            log.exception("Callback failed on IDLE push: %s", e)
        except Exception as e:
            log.warning("IDLE loop error: %s — reconnecting in %ds", e, backoff)
            time.sleep(backoff)
            backoff = min(backoff * 2, 300)


def _run_poll_only(callback, interval: int):
    log.info("Polling loop started — every %ds", interval)
    while True:
        try:
            callback("poll")
        except Exception as e:
            log.exception("Poll callback failed: %s", e)
        time.sleep(interval)


def _run_safety_poll(callback):
    while True:
        time.sleep(SAFETY_POLL_INTERVAL_SECONDS)
        try:
            callback("safety-poll")
        except Exception as e:
            log.exception("Safety poll callback failed: %s", e)


def start(callback):
    if EMAIL_BACKEND == "graph":
        # Graph has no server-push in our setup — polling only.
        t = threading.Thread(target=_run_poll_only, args=(callback, SAFETY_POLL_INTERVAL_SECONDS),
                             daemon=True, name="graph-poll")
        t.start()
        log.info("Listener started: Graph polling (every %ds)", SAFETY_POLL_INTERVAL_SECONDS)
        return

    # Hostinger: IDLE + safety poll
    threading.Thread(target=_run_idle, args=(callback,), daemon=True, name="imap-idle").start()
    threading.Thread(target=_run_safety_poll, args=(callback,), daemon=True, name="safety-poll").start()
    log.info("Listener started: IMAP IDLE + safety poll (every %ds)", SAFETY_POLL_INTERVAL_SECONDS)
