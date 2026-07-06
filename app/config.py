import os
from dotenv import load_dotenv

load_dotenv()

OPENROUTER_KEY = os.getenv("OPENROUTER_KEY")
OPENROUTER_BASE_URL = os.getenv("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1")
LLM_MODEL = os.getenv("LLM_MODEL", "google/gemini-2.5-flash")
LLM_MODEL_WEBSEARCH = os.getenv("LLM_MODEL_WEBSEARCH", "google/gemini-2.5-flash:online")

# legacy aliases kept for anything still importing them (harmless)
GROQ_API_KEY = OPENROUTER_KEY
GROQ_MODEL = LLM_MODEL

SUPABASE_URL = os.getenv("SUPABASE_URL", "").rstrip("/")
SUPABASE_KEY = os.getenv("SUPABASE_SERVICE_ROLE_KEY")

# Which email backend to use: "hostinger" or "graph"
EMAIL_BACKEND = os.getenv("EMAIL_BACKEND", "hostinger").lower()

# Microsoft Graph settings
GRAPH_TENANT_ID = os.getenv("GRAPH_TENANT_ID")
GRAPH_CLIENT_ID = os.getenv("GRAPH_CLIENT_ID")
GRAPH_CLIENT_SECRET = os.getenv("GRAPH_CLIENT_SECRET")
GRAPH_MAILBOX = os.getenv("GRAPH_MAILBOX", "a.pauly@analytica-data.com")
GRAPH_SCOPE = ["https://graph.microsoft.com/.default"]
GRAPH_AUTHORITY = f"https://login.microsoftonline.com/{GRAPH_TENANT_ID}"
GRAPH_BASE = "https://graph.microsoft.com/v1.0"

# Hostinger IMAP / SMTP
IMAP_HOST = os.getenv("IMAP_HOST", "imap.hostinger.com")
IMAP_PORT = int(os.getenv("IMAP_PORT", "993"))
SMTP_HOST = os.getenv("SMTP_HOST", "smtp.hostinger.com")
SMTP_PORT = int(os.getenv("SMTP_PORT", "465"))
MAIL_USER = os.getenv("MAIL_USER", "ai-estimation@segmic.com")
MAIL_PASSWORD = os.getenv("MAIL_PASSWORD")
MAIL_FROM_NAME = os.getenv("MAIL_FROM_NAME", "Segmic Engineering")
SAFETY_POLL_INTERVAL_SECONDS = int(os.getenv("SAFETY_POLL_INTERVAL_SECONDS", "300"))

POLL_INTERVAL_SECONDS = int(os.getenv("POLL_INTERVAL_SECONDS", "60"))
AUTO_POLL = os.getenv("AUTO_POLL", "1") not in ("0", "false", "False", "")

# Only process emails received on/after this UTC date (inclusive). Format YYYY-MM-DD.
EMAIL_CUTOFF_DATE = os.getenv("EMAIL_CUTOFF_DATE", "2026-06-28")

# Only process mail from these senders (comma-separated). Empty = accept anyone.
ALLOWED_SENDERS = [
    s.strip().lower()
    for s in os.getenv("ALLOWED_SENDERS", "").split(",")
    if s.strip()
]

# --- Microsoft Graph webhook (real-time push) ---
# Public HTTPS base URL where Graph can reach this app, e.g. https://quotes.mydomain.com
# (localhost won't work — Graph must be able to call in from the internet.)
PUBLIC_BASE_URL = os.getenv("PUBLIC_BASE_URL", "").rstrip("/")
# Path this app exposes to receive Graph notifications.
GRAPH_WEBHOOK_PATH = os.getenv("GRAPH_WEBHOOK_PATH", "/webhook/graph")
# Secret echoed back in every notification so we can verify it really came from our subscription.
GRAPH_WEBHOOK_CLIENT_STATE = os.getenv("GRAPH_WEBHOOK_CLIENT_STATE", "segmic-change-this-secret")
# Turn real-time push on (Graph backend only). Falls back to polling if off or misconfigured.
USE_GRAPH_WEBHOOK = os.getenv("USE_GRAPH_WEBHOOK", "0") not in ("0", "false", "False", "")
