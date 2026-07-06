# Segmic Quotation Generator

FastAPI + Groq multimodal + Supabase + Outlook (Microsoft Graph).

## Run

```bash
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

Trigger processing of unread mail:
```bash
curl -X POST http://localhost:8000/poll
```

View an RFQ:
```bash
curl http://localhost:8000/rfq/2601173
```

## Configure Outlook (Microsoft Graph) — step by step

1. Go to **Azure Portal → Azure Active Directory → App registrations → New registration**.
   - Name: `Segmic Quotation Bot`
   - Supported account types: *Accounts in this organizational directory only*
   - Redirect URI: leave blank.
2. After creation, copy:
   - **Application (client) ID** → `GRAPH_CLIENT_ID`
   - **Directory (tenant) ID** → `GRAPH_TENANT_ID`
3. Go to **Certificates & secrets → New client secret**. Copy the **Value** → `GRAPH_CLIENT_SECRET`.
4. Go to **API permissions → Add a permission → Microsoft Graph → Application permissions** and add:
   - `Mail.ReadWrite`
   - `Mail.Send`
   - (Optional) `User.Read.All`
5. Click **Grant admin consent**.
6. Set `GRAPH_MAILBOX` to the mailbox to monitor, e.g. `devops@analytica-data.com`.
7. (Optional) Limit access to only that mailbox using an **ApplicationAccessPolicy** in Exchange Online so the app token can only touch that mailbox.

The `/poll` endpoint pulls unread inbox messages and processes each one.
Run it on a cron (every 1–2 minutes) or wire it to a Graph webhook subscription later.

## Supabase tables

Already created. App expects: `enquiries`, `supplier_quotations`, `generated_quotations`, `email_logs` (schema given earlier).

## Flow

```
unread email → classifier (Groq vision) → intent:
  enquiry              → save to enquiries, acknowledge with RFQ#
  quotation_extraction → save lines to supplier_quotations
  quotation_generation → fetch enquiry + all supplier quotes → generate per policy → save + email back
  query                → fetch all RFQ context → answer
```

Edge cases handled: combined quote+query in one email, missing RFQ, no supplier quotes yet, currency/weight unknown, policy escalation (>40K AED, <10% margin, >5% discount, non-UAE/GCC supply).
