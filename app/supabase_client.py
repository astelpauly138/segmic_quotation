import requests
from .config import SUPABASE_URL, SUPABASE_KEY

HEADERS = {
    "apikey": SUPABASE_KEY,
    "Authorization": f"Bearer {SUPABASE_KEY}",
    "Content-Type": "application/json",
    "Prefer": "return=representation",
}

def _url(table: str) -> str:
    base = SUPABASE_URL if SUPABASE_URL.endswith("/rest/v1") else f"{SUPABASE_URL}/rest/v1"
    return f"{base}/{table}"

def insert(table: str, row: dict) -> dict:
    r = requests.post(_url(table), json=row, headers=HEADERS, timeout=30)
    r.raise_for_status()
    data = r.json()
    return data[0] if isinstance(data, list) and data else {}

def upsert(table: str, row: dict, on_conflict: str) -> dict:
    h = {**HEADERS, "Prefer": "return=representation,resolution=merge-duplicates"}
    r = requests.post(f"{_url(table)}?on_conflict={on_conflict}", json=row, headers=h, timeout=30)
    r.raise_for_status()
    data = r.json()
    return data[0] if isinstance(data, list) and data else {}

def select(table: str, query: str = "") -> list:
    url = _url(table) + (f"?{query}" if query else "")
    r = requests.get(url, headers=HEADERS, timeout=30)
    r.raise_for_status()
    return r.json()

def upload_file(bucket: str, path: str, data: bytes, content_type: str = "application/octet-stream") -> str:
    base = SUPABASE_URL.replace("/rest/v1", "")
    url = f"{base}/storage/v1/object/{bucket}/{path}"
    h = {
        "apikey": SUPABASE_KEY,
        "Authorization": f"Bearer {SUPABASE_KEY}",
        "Content-Type": content_type,
        "x-upsert": "true",
    }
    r = requests.post(url, data=data, headers=h, timeout=60)
    r.raise_for_status()
    return f"{base}/storage/v1/object/public/{bucket}/{path}"


def get_enquiry(rfq_number: str) -> dict | None:
    rows = select("enquiries", f"rfq_number=eq.{rfq_number}")
    return rows[0] if rows else None

def get_supplier_quotes(rfq_number: str) -> list:
    return select("supplier_quotations", f"rfq_number=eq.{rfq_number}")

def get_generated_quotes(rfq_number: str) -> list:
    return select("generated_quotations", f"rfq_number=eq.{rfq_number}")


def get_pending_clarification(rfq_number: str) -> dict | None:
    rows = select("pending_clarifications",
                  f"rfq_number=eq.{rfq_number}&resolved=eq.false&order=created_at.desc&limit=1")
    return rows[0] if rows else None


def already_processed(internet_message_id: str | None) -> bool:
    if not internet_message_id:
        return False
    safe = requests.utils.quote(internet_message_id, safe="")
    rows = select("email_logs", f"internet_message_id=eq.{safe}&limit=1")
    return bool(rows)


def next_quote_version(rfq_number: str) -> tuple[int, str | None]:
    rows = select("generated_quotations",
                  f"rfq_number=eq.{rfq_number}&order=version.desc&limit=1")
    if not rows:
        return 1, None
    return int(rows[0].get("version") or 1) + 1, rows[0].get("id")


def resolve_clarification(clar_id: str):
    url = _url("pending_clarifications") + f"?id=eq.{clar_id}"
    requests.patch(url, headers=HEADERS,
                   json={"resolved": True, "resolved_at": "now()"}, timeout=30)
