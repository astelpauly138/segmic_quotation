import json
import time
import base64
import re as _re
from . import supabase_client as db
from . import email_client as graph  # kept alias so downstream code unchanged
from . import ai
from . import pricing
from . import products as products_mod
from . import pdf as pdf_mod
from .prompts import (
    CLASSIFIER_PROMPT, ENQUIRY_EXTRACT_PROMPT,
    SUPPLIER_QUOTE_EXTRACT_PROMPT, GENERATION_PROMPT, QUERY_PROMPT, VERIFIER_PROMPT,
)
from .policy import PRICING_POLICY
from .schemas import (
    ClassifierOut, EnquiryOut, SupplierQuoteOut, SelectionOut, QueryOut, VerifierOut,
)
from .logger import get

log = get("segmic.pipeline")


def _strip_html(html: str) -> str:
    return _re.sub(r"<[^>]+>", " ", html or "").strip()


def _normalize_rfq(value) -> str | None:
    if not value:
        return None
    digits = _re.findall(r"\d{4,}", str(value))
    return digits[0] if digits else None


def _extract_text(message: dict) -> str:
    body = message.get("body", {}) or {}
    content = body.get("content", "") or message.get("bodyPreview", "")
    if body.get("contentType", "").lower() == "html":
        content = _strip_html(content)
    return content


def _from_email(message: dict) -> tuple[str, str]:
    f = (message.get("from") or {}).get("emailAddress", {}) or {}
    return f.get("address", ""), f.get("name", "")


def _upload_attachments(message_id: str, rfq_number: str | None, attachments: list) -> list:
    out = []
    folder = rfq_number or f"unassigned/{message_id}"
    for a in attachments:
        name = a.get("name") or "file"
        ctype = a.get("contentType") or "application/octet-stream"
        b64 = a.get("contentBytes")
        if not b64:
            continue
        safe = _re.sub(r"[^A-Za-z0-9._-]+", "_", name)
        path = f"{folder}/{int(time.time())}_{safe}"
        url = None
        try:
            url = db.upload_file("attachments", path, base64.b64decode(b64), ctype)
        except Exception as e:
            log.warning("Attachment upload failed for %s: %s", name, e)
        out.append({"name": name, "contentType": ctype, "url": url})
    return out


def _gen_rfq() -> str:
    return str(int(time.time()))[-8:]


def _zone_from_country(country: str | None) -> str:
    if not country:
        return "OTHER"
    c = country.upper()
    if "UAE" in c or "EMIRATE" in c or "DUBAI" in c or "SHARJAH" in c or "ABU DHABI" in c:
        return "UAE_FREEZONE"  # default; user can override
    if "CHINA" in c or "HONG KONG" in c or "HK" in c:
        return "CHINA"
    return "OTHER"


def handle_message(message: dict) -> dict:
    msg_id = message["id"]
    internet_id = message.get("internetMessageId")
    subject = message.get("subject", "") or ""
    body_text = _extract_text(message)
    from_addr, from_name = _from_email(message)

    log.info("  ▶ Handling message %s | from=%s subj=%r", msg_id[:10], from_addr, subject[:60])

    # Idempotency
    if internet_id and db.already_processed(internet_id):
        log.info("    ⏭  Already processed (internetMessageId match). Skipping.")
        graph.mark_read(msg_id)
        return {"skipped": "already_processed", "internet_message_id": internet_id}

    attachments = graph.get_attachments(message) if message.get("hasAttachments") else []
    if attachments:
        log.info("    📎 %d attachment(s): %s", len(attachments),
                 ", ".join(a.get("name", "?") for a in attachments))

    user_text = (
        f"SUBJECT: {subject}\n"
        f"FROM: {from_name} <{from_addr}>\n"
        f"DATE: {message.get('receivedDateTime')}\n\n"
        f"BODY:\n{body_text}"
    )

    # Classify with schema validation
    log.info("    🤖 Classifying with Groq…")
    try:
        cls_obj: ClassifierOut = ai.call_model_validated(
            CLASSIFIER_PROMPT, user_text, ClassifierOut, attachments
        )
    except Exception as e:
        log.exception("Classifier failed: %s", e)
        graph.move_to_failed(msg_id)
        _log_failure(internet_id, from_addr, subject, body_text, str(e))
        return {"error": "classifier_failed", "details": str(e)}

    intent = cls_obj.intent
    rfq_number = _normalize_rfq(cls_obj.rfq_number) or _normalize_rfq(subject) or _normalize_rfq(body_text)
    log.info("    🏷  intent=%s rfq=%s has_quote=%s has_query=%s",
             intent, rfq_number, cls_obj.has_quotation, cls_obj.has_query)

    result = {"intent": intent, "rfq_number": rfq_number,
              "classification": cls_obj.model_dump()}

    if intent == "ignore":
        log.info("    ⏭  Ignoring (off-topic).")
        _log_success(internet_id, None, "ignore", from_addr, subject, body_text, [], result)
        graph.mark_read(msg_id)
        return result

    uploaded = _upload_attachments(msg_id, rfq_number, attachments)
    if uploaded:
        log.info("    ☁️  Uploaded %d file(s) to Supabase Storage", len(uploaded))

    # Resume pending clarification?
    if rfq_number:
        pending = db.get_pending_clarification(rfq_number)
        if pending:
            log.info("    🔁 Pending clarification found for RFQ %s — resuming generation", rfq_number)
            merged = (
                "ORIGINAL GENERATION REQUEST:\n" + pending["original_request"] +
                "\n\nCLARIFICATION QUESTIONS ASKED:\n" + json.dumps(pending["questions"]) +
                "\n\nUSER ANSWERS (this email):\n" + user_text
            )
            cls_obj.rfq_number = rfq_number
            try:
                result.update(_handle_generation(merged, attachments, cls_obj, message,
                                                 resuming_clar_id=pending["id"]))
                _log_success(internet_id, rfq_number, "clarification_answer",
                             from_addr, subject, body_text, uploaded, result)
                graph.mark_read(msg_id)
                return result
            except Exception as e:
                return _handle_failure(message, internet_id, from_addr, subject, body_text,
                                       uploaded, rfq_number, "clarification_answer", e, result)

    try:
        if intent == "enquiry":
            result.update(_handle_enquiry(user_text, attachments, cls_obj, from_addr, from_name,
                                          subject, body_text, message, uploaded))
        elif intent == "quotation_extraction":
            result.update(_handle_supplier_quote(user_text, attachments, cls_obj, message, uploaded))
        elif intent == "quotation_generation":
            result.update(_handle_generation(user_text, attachments, cls_obj, message))
        else:
            result.update(_handle_query(user_text, attachments, cls_obj, message))

        if intent != "quotation_extraction" and cls_obj.has_quotation:
            _handle_supplier_quote(user_text, attachments, cls_obj, message, uploaded, log_only=True)
        if intent != "query" and cls_obj.has_query:
            _handle_query(user_text, attachments, cls_obj, message, log_only=True)

    except Exception as e:
        return _handle_failure(message, internet_id, from_addr, subject, body_text,
                               uploaded, rfq_number, intent, e, result)

    _log_success(internet_id, rfq_number, intent, from_addr, subject, body_text, uploaded, result)
    graph.mark_read(msg_id)
    return result


# ---------- helpers for logging + failure handling ----------
def _log_success(internet_id, rfq, intent, from_addr, subject, body, uploaded, result):
    db.insert("email_logs", {
        "rfq_number": rfq, "intent": intent, "from_email": from_addr,
        "subject": subject, "body": (body or "")[:8000], "attachments": uploaded,
        "ai_response": json.dumps(result, default=str)[:8000],
        "internet_message_id": internet_id,
    })


def _log_failure(internet_id, from_addr, subject, body, err):
    try:
        db.insert("email_logs", {
            "rfq_number": None, "intent": "error", "from_email": from_addr,
            "subject": subject, "body": (body or "")[:4000], "attachments": [],
            "ai_response": err[:4000], "internet_message_id": internet_id,
        })
    except Exception:
        pass


def _handle_failure(message, internet_id, from_addr, subject, body, uploaded, rfq, intent, e, result):
    msg_id = message.get("id", "?") if isinstance(message, dict) else str(message)
    log.exception("Pipeline failed for message %s: %s", str(msg_id)[:10], e)
    result["error"] = str(e)
    try:
        graph.reply_message(
            message,
            f"<p>Automated processing failed.</p>"
            f"<pre>{type(e).__name__}: {e}</pre>"
            f"<p>The email has been left as unread for manual review.</p>"
        )
    except Exception:
        pass
    _log_failure(internet_id, from_addr, subject, body, str(e))
    # Do NOT mark read on failure — user wants it visible in inbox
    return result


# ---------- per-intent handlers ----------
def _handle_enquiry(user_text, attachments, cls, from_addr, from_name, subject, body_text, message, uploaded):
    data: EnquiryOut = ai.call_model_validated(ENQUIRY_EXTRACT_PROMPT, user_text, EnquiryOut, attachments)
    rfq = _normalize_rfq(data.rfq_number) or cls.rfq_number
    if not rfq:
        graph.reply_message(message,
            "<p>Thank you for your enquiry. Before we can register it, please include an "
            "<b>RFQ number</b> in the subject or body of your email (e.g. <i>RFQ# 12345</i>) "
            "and resend. Every request must carry its own RFQ number.</p>"
            "<p>Best regards,<br>Segmic Engineering Trading FZE</p>"
        )
        return {"error": "missing_rfq_number", "action": "asked_sender_for_rfq"}
    products_list = [p.model_dump() for p in data.products]

    # cache products in master
    for p in data.products:
        if p.product_ref_norm:
            products_mod.upsert_product(p.product_ref_norm, p.brand, p.model, None, "enquiry")

    row = {
        "rfq_number": rfq,
        "customer_email": data.customer_email or from_addr,
        "customer_name": data.customer_name or from_name,
        "subject": subject,
        "body": body_text[:8000],
        "attachments": uploaded,
        "products": products_list,
    }
    db.upsert("enquiries", row, on_conflict="rfq_number")

    graph.reply_message(message,
        f"<p>Dear {row['customer_name'] or 'Customer'},</p>"
        f"<p>Thank you for your enquiry. It has been registered under <b>RFQ# {rfq}</b>. "
        f"Our team will revert with a quotation shortly.</p>"
        f"<p>Best regards,<br>Segmic Engineering Trading FZE</p>"
    )
    return {"rfq_number": rfq, "saved": row}


def _handle_supplier_quote(user_text, attachments, cls, message, uploaded=None, log_only=False):
    uploaded = uploaded or []
    data: SupplierQuoteOut = ai.call_model_validated(
        SUPPLIER_QUOTE_EXTRACT_PROMPT, user_text, SupplierQuoteOut, attachments
    )
    rfq = _normalize_rfq(data.rfq_number) or cls.rfq_number
    if not rfq:
        return {"error": "no rfq_number in supplier quote"}

    saved = []
    for it in data.items:
        if it.weight_kg_per_unit and it.weight_kg_per_unit > 0:
            products_mod.upsert_product(it.product_ref_norm, it.brand, it.model,
                                        it.weight_kg_per_unit, "supplier")
        currency = (it.currency or "USD").upper()
        fx = pricing.FX.get(currency, 1.0)
        price_aed = round((it.price or 0) * fx, 2)
        total_aed = round((it.total_price or 0) * fx, 2)
        row = {
            "rfq_number": rfq, "supplier": data.supplier,
            "supplier_address": data.supplier_address, "supplier_country": data.supplier_country,
            "brand": it.brand, "model": it.model, "product_ref_norm": it.product_ref_norm,
            "quantity": it.quantity, "price": it.price, "total_price": it.total_price,
            "currency": currency,
            "price_aed": price_aed, "total_price_aed": total_aed, "fx_rate_used": fx,
            "delivery_time": it.delivery_time,
            "condition": it.condition, "warranty": it.warranty, "origin": it.origin,
            "weight_kg_per_unit": it.weight_kg_per_unit, "valid_until": it.valid_until,
            "confidence": it.confidence,
            "source_file": (uploaded[0]["name"] if uploaded else None),
            "source_url": (uploaded[0]["url"] if uploaded else None),
            "raw_email": {"subject": message.get("subject"), "from": message.get("from")},
        }
        saved.append(db.insert("supplier_quotations", row))

    if not log_only:
        graph.reply_message(message,
            f"<p>Supplier quotation recorded for <b>RFQ# {rfq}</b>: {len(saved)} line(s) saved.</p>"
        )
    return {"rfq_number": rfq, "items_saved": len(saved)}


def _build_supplier_catalog(suppliers: list) -> dict:
    """Group supplier rows by product_ref_norm for the LLM."""
    cat = {}
    for s in suppliers:
        ref = s.get("product_ref_norm") or ""
        cat.setdefault(ref, []).append({
            "id": s.get("id"),
            "supplier": s.get("supplier"),
            "supplier_country": s.get("supplier_country"),
            "brand": s.get("brand"),
            "model": s.get("model"),
            "qty": s.get("quantity"),
            "price": s.get("price"),
            "currency": s.get("currency"),
            "delivery_time": s.get("delivery_time"),
            "condition": s.get("condition"),
            "weight_kg_per_unit": s.get("weight_kg_per_unit"),
        })
    return cat


def _infer_enquiry_from_suppliers(rfq: str, suppliers: list, message: dict) -> dict:
    """Build a synthetic enquiry from supplier_quotations when none exists.
    Each unique product_ref_norm becomes a line; qty = max qty offered across suppliers
    (capped at any qty the customer originally specified, but we don't have that — so use max)."""
    by_ref: dict[str, dict] = {}
    for s in suppliers:
        ref = s.get("product_ref_norm")
        if not ref:
            continue
        cond = (s.get("condition") or "").lower()
        if "not available" in cond:
            continue
        qty = int(s.get("quantity") or 0)
        if ref not in by_ref or qty > (by_ref[ref].get("quantity") or 0):
            by_ref[ref] = {
                "brand": s.get("brand"),
                "model": s.get("model"),
                "product_ref_norm": ref,
                "quantity": qty,
                "notes": "inferred from supplier quotations",
            }

    from_addr, from_name = _from_email(message)
    row = {
        "rfq_number": rfq,
        "customer_email": from_addr,
        "customer_name": from_name or "Unknown (inferred)",
        "subject": f"RFQ# {rfq} (inferred enquiry)",
        "body": "No customer enquiry email received; this enquiry was inferred from supplier quotations.",
        "attachments": [],
        "products": list(by_ref.values()),
        "source": "inferred",
    }
    db.upsert("enquiries", row, on_conflict="rfq_number")
    return row


def _emit_clarification(message, rfq, sel, user_text):
    questions = [q.model_dump() for q in sel.clarification_questions]
    db.insert("pending_clarifications", {
        "rfq_number": rfq, "questions": questions, "original_request": user_text,
    })
    q_html = "".join(
        f"<li><b>{q['question']}</b><br><i>Why I'm asking:</i> {q['reason']}"
        + (("<br><i>Options:</i> " + ", ".join(q.get('options') or [])) if q.get('options') else "")
        + "</li>"
        for q in questions
    )
    graph.reply_message(message,
        f"<p>Before generating the quotation for <b>RFQ# {rfq}</b>, I need clarification. "
        f"Each item below explains exactly what I found in the data and why I cannot proceed:</p>"
        f"<ol>{q_html}</ol><p>Reply to this email with the answers and I'll finalise.</p>"
    )
    return {"rfq_number": rfq, "status": "needs_clarification", "questions": questions}


def _build_assignments_for_pricing(sel, suppliers):
    sup_by_id = {str(s.get("id")): s for s in suppliers}
    out = []
    for a in sel.assignments:
        sup = None
        if a.chosen_supplier_quote_id and str(a.chosen_supplier_quote_id) in sup_by_id:
            sup = sup_by_id[str(a.chosen_supplier_quote_id)]
        else:
            for s in suppliers:
                if (s.get("supplier") == a.chosen_supplier
                        and s.get("product_ref_norm") == a.chosen_product_ref_norm):
                    sup = s
                    break
        if not sup:
            log.warning("Could not match assignment to supplier row: %s", a.model_dump())
            continue
        weight, _ = products_mod.resolve_weight(
            sup.get("product_ref_norm"), sup.get("brand"), sup.get("model"),
            sup.get("weight_kg_per_unit"),
        )
        out.append({
            "enquiry_part": a.enquiry_product_ref_norm,
            "supplier_part_matched": a.chosen_product_ref_norm,
            "is_replacement": a.is_replacement,
            "brand": sup.get("brand"),
            "model": sup.get("model"),
            "qty": a.enquiry_qty,
            "supplier_chosen": sup.get("supplier"),
            "supplier_country_zone": _zone_from_country(sup.get("supplier_country")),
            "original_currency": sup.get("currency") or "USD",
            "original_unit_price": float(sup.get("price") or 0),
            "weight_kg_per_unit": weight,
        })
    return out


def _compute(sel, assignments_out, rfq):
    weight_assumptions = [f"{a['enquiry_part']}: weight={a.get('weight_kg_per_unit')} kg/unit"
                          for a in assignments_out]
    ov_dict = sel.overrides.model_dump() if sel.overrides else {}
    q = pricing.compute_quotation(
        rfq_number=rfq,
        customer_type=sel.customer_type,
        customer_zone=sel.customer_country_zone,
        assignments=assignments_out,
        user_profit_pct=sel.user_specified_profit_pct,
        user_discount_pct=sel.user_specified_discount_pct,
        emergency=sel.emergency,
        total_weight_kg=sel.weight_kg_total,
        weight_assumptions=weight_assumptions,
        overrides=ov_dict,
        override_log=list(sel.applied_override_log or []),
    )
    return q, pricing.to_dict(q)


def _handle_generation(user_text, attachments, cls, message, resuming_clar_id: str | None = None):
    rfq = cls.rfq_number if hasattr(cls, "rfq_number") else cls.get("rfq_number") if isinstance(cls, dict) else None
    if not rfq:
        graph.reply_message(message, "<p>Could not detect an RFQ number. Please include it.</p>")
        return {"error": "missing rfq_number"}

    enquiry = db.get_enquiry(rfq)
    suppliers = db.get_supplier_quotes(rfq)
    if not suppliers:
        graph.reply_message(message, f"<p>No supplier quotations stored yet for RFQ# {rfq}. Forward at least one supplier quote first.</p>")
        return {"error": "no supplier quotes"}

    if not enquiry:
        log.info("    ℹ️  No enquiry row for RFQ %s — inferring from supplier_quotations", rfq)
        enquiry = _infer_enquiry_from_suppliers(rfq, suppliers, message)
        graph.reply_message(message,
            f"<p>No customer enquiry was found for <b>RFQ# {rfq}</b>. "
            f"I have inferred one from the {len(enquiry['products'])} unique product(s) in the supplier quotations and "
            f"proceeded with quotation generation. Please confirm the inferred details in the generated quote.</p>"
        )

    # Step 1: enrich the catalog (overrides are unknown until selector runs — first pass uses defaults;
    # if overrides include FX/suppress-supplier-shipping we re-enrich for accurate landed costs)
    enriched = pricing.enrich_supplier_catalog(suppliers, products_mod.resolve_weight)
    log.info("    📊 Enriched catalog: %d products, %d supplier lines total",
             len(enriched), sum(len(v) for v in enriched.values()))

    base_ctx = (
        "ENQUIRY:\n" + json.dumps(enquiry, default=str) +
        "\n\nENRICHED_SUPPLIER_CATALOG (landed costs pre-computed — use as-is):\n"
        + json.dumps(enriched, default=str) +
        "\n\nReturn ONLY the supplier-selection JSON. Python will compute margin/VAT/customer shipping/totals."
    )
    prompt = GENERATION_PROMPT.replace("{policy}", PRICING_POLICY)

    MAX_RETRIES = 1
    sel: SelectionOut = None
    q = None
    quote_dict = None
    assignments_out = None
    verifier_log = []
    regenerate_hint = None

    for attempt in range(MAX_RETRIES + 1):
        ctx = base_ctx
        if regenerate_hint:
            ctx += ("\n\nPREVIOUS ATTEMPT WAS REJECTED BY THE AUDITOR. "
                    "Apply these corrections and try again:\n" + regenerate_hint)
            log.info("    🔁 Retrying selection with auditor hint…")

        sel = ai.call_model_validated(prompt, user_text, SelectionOut, attachments, extra_context=ctx)
        log.info("    🧠 Selection (attempt %d) status=%s assignments=%d",
                 attempt + 1, sel.status, len(sel.assignments))

        if sel.status == "needs_clarification" and sel.clarification_questions:
            return _emit_clarification(message, rfq, sel, user_text)

        assignments_out = _build_assignments_for_pricing(sel, suppliers)
        if not assignments_out:
            log.warning("Selector returned no usable assignments — escalating to needs_review")
            break

        # Re-enrich with user overrides so any future audit uses the same numbers Python will compute
        if sel.overrides and (sel.overrides.fx_overrides or sel.overrides.suppress_supplier_side_shipping):
            ov_dict = sel.overrides.model_dump()
            enriched = pricing.enrich_supplier_catalog(suppliers, products_mod.resolve_weight, ov_dict)
            log.info("    🔧 Re-enriched catalog with user overrides")

        q, quote_dict = _compute(sel, assignments_out, rfq)

        # Auditor / verifier
        ver_ctx = (
            base_ctx +
            "\n\nSELECTION_PRODUCED:\n" + json.dumps(sel.model_dump(), default=str) +
            "\n\nCOMPUTED_QUOTATION (deterministic, trust the numbers):\n" + json.dumps(quote_dict, default=str)
        )
        try:
            ver: VerifierOut = ai.call_model_validated(
                VERIFIER_PROMPT, user_text, VerifierOut, attachments, extra_context=ver_ctx
            )
        except Exception as e:
            log.warning("Verifier call failed: %s — accepting quotation as-is", e)
            verifier_log.append({"attempt": attempt + 1, "error": str(e)})
            break

        verifier_log.append({"attempt": attempt + 1, "verdict": ver.verdict,
                             "issues": [i.model_dump() for i in ver.issues]})
        log.info("    🔍 Verifier verdict=%s issues=%d", ver.verdict, len(ver.issues))

        if ver.verdict == "approved":
            break
        if ver.verdict == "needs_clarification" and ver.clarification_questions:
            sel.clarification_questions = ver.clarification_questions
            return _emit_clarification(message, rfq, sel, user_text)
        if ver.verdict == "regenerate" and attempt < MAX_RETRIES:
            regenerate_hint = ver.regenerate_hint or "; ".join(i.detail for i in ver.issues)
            continue
        # last attempt or no hint -> accept with warnings
        break

    if not q or not quote_dict:
        graph.reply_message(message,
            f"<p>Could not produce a quotation for RFQ# {rfq}. The selector returned no usable supplier assignments. "
            f"Please verify supplier quotations are loaded.</p>")
        return {"rfq_number": rfq, "status": "needs_review", "verifier_log": verifier_log}

    # resolve pending clarification if resuming
    if resuming_clar_id:
        try:
            db.resolve_clarification(resuming_clar_id)
        except Exception:
            pass

    # version + save
    version, parent_id = db.next_quote_version(rfq)
    quote_number = f"Q-{rfq}-v{version}"

    # PDF
    pdf_url = None
    try:
        pdf_bytes = pdf_mod.render_quotation_pdf(
            quote_number, rfq,
            (enquiry or {}).get("customer_name"),
            (enquiry or {}).get("customer_email"),
            quote_dict,
        )
        path = f"{rfq}/{quote_number}.pdf"
        pdf_url = db.upload_file("attachments", path, pdf_bytes, "application/pdf")
    except Exception as e:
        log.warning("PDF generation failed: %s", e)

    row = {
        "rfq_number": rfq,
        "quote_number": quote_number,
        "version": version,
        "parent_quote_id": parent_id,
        "items": quote_dict["items"],
        "totals": {
            "subtotal_aed": q.subtotal_aed,
            "shipping": {"description": q.shipping_explanation, "amount_aed": q.shipping_amount_aed},
            "vat": {"rate_pct": q.vat_rate_pct, "amount_aed": q.vat_amount_aed},
            "discount": {"pct": q.discount_pct, "amount_aed": q.discount_amount_aed},
            "emergency_fee_aed": q.emergency_fee_aed,
            "grand_total_aed": q.grand_total_aed,
        },
        "chosen_suppliers": [
            {"product_ref_norm": i.enquiry_part, "supplier": i.supplier_chosen,
             "reason": i.supplier_side_shipping_explanation}
            for i in q.items
        ],
        "pricing_logic": sel.narrative or "Deterministic computation by Segmic pricing engine.",
        "customer_type": q.customer_type,
        "notes": "; ".join(q.escalation_reasons),
        "pdf_url": pdf_url,
    }
    saved = db.insert("generated_quotations", row)

    # Build the reply HTML
    items_html = "".join(
        f"<tr><td>{i+1}</td><td>{ln.model}</td><td>{ln.brand}</td><td>{ln.qty}</td>"
        f"<td style='text-align:right'>{ln.unit_sell_aed:,.2f}</td>"
        f"<td style='text-align:right'>{ln.line_total_aed:,.2f}</td></tr>"
        for i, ln in enumerate(q.items)
    )
    breakdown_html = "".join(
        f"<li><b>{ln.model}</b> ×{ln.qty} from <b>{ln.supplier_chosen}</b> ({ln.supplier_country_zone})"
        + (f" [REPLACEMENT for {ln.enquiry_part}]" if ln.is_replacement else "")
        + f"<br>{ln.original_unit_price} {ln.original_currency} × FX {ln.fx_rate_used} = {ln.unit_price_aed:.2f} AED/unit"
        + f"<br>Supplier-side shipping: {ln.supplier_side_shipping_explanation}"
        + f"<br>Landed cost {ln.landed_unit_cost_aed:.2f} AED → markup {ln.markup_tier_or_margin_used}"
        + f" → sell {ln.unit_sell_aed:.2f} AED/unit → line total <b>{ln.line_total_aed:.2f} AED</b></li>"
        for ln in q.items
    )
    customer_html = (
        f"<p>Dear {(enquiry or {}).get('customer_name') or 'Customer'},</p>"
        f"<p>Please find our quotation against RFQ# <b>{rfq}</b> (Ref: {quote_number}).</p>"
        f"<table border='1' cellpadding='5' cellspacing='0' style='border-collapse:collapse;width:100%'>"
        f"<tr style='background:#2E7D32;color:#fff'><th>#</th><th>Part No.</th><th>Brand</th><th>Qty</th>"
        f"<th>Unit (AED)</th><th>Total (AED)</th></tr>{items_html}</table>"
        f"<p><b>Subtotal:</b> {q.subtotal_aed:,.2f} AED<br>"
        + (f"<b>Discount ({q.discount_pct}%):</b> -{q.discount_amount_aed:,.2f} AED<br>" if q.discount_amount_aed else "")
        + f"<b>Shipping:</b> {q.shipping_amount_aed:,.2f} AED ({q.shipping_explanation})<br>"
        + (f"<b>Emergency:</b> {q.emergency_fee_aed:,.2f} AED<br>" if q.emergency_fee_aed else "")
        + f"<b>VAT {q.vat_rate_pct}%:</b> {q.vat_amount_aed:,.2f} AED<br>"
        f"<b>Grand Total:</b> {q.grand_total_aed:,.2f} AED</p>"
        f"<p>Validity: 15 days. Warranty: 12 months. Delivery as per supplier lead time.</p>"
        f"<p>Best regards,<br>Segmic Engineering Trading FZE</p>"
    )
    overrides_html = ""
    if q.applied_overrides:
        items_o = "".join(f"<li>{o}</li>" for o in q.applied_overrides)
        overrides_html = f"<h4>Applied user overrides</h4><ul>{items_o}</ul>"

    auditor_html = ""
    if verifier_log:
        rows = "".join(
            f"<li>Attempt {v.get('attempt')} — <b>{v.get('verdict','?')}</b>"
            + ("".join(f"<br>&nbsp;&nbsp;[{i['severity']}/{i['category']}] {i['detail']}"
                       for i in v.get('issues', [])) if v.get('issues') else "")
            + "</li>"
            for v in verifier_log
        )
        auditor_html = f"<h4>Auditor (self-check) findings</h4><ol>{rows}</ol>"

    internal_html = (
        f"<h3>Quotation {quote_number} for RFQ# {rfq}</h3>"
        f"<p><b>Status:</b> {sel.status} | <b>Escalation:</b> {q.escalation_required}"
        + (f" — {'; '.join(q.escalation_reasons)}" if q.escalation_reasons else "")
        + f"</p>"
        + overrides_html
        + auditor_html
        + f"<h4>Per-line audit trail</h4><ol>{breakdown_html}</ol>"
        f"<p><b>Customer-side shipping:</b> {q.shipping_explanation}</p>"
        f"<p><b>Weight basis:</b> {q.weight_kg_assumed} KG total. Assumptions: {q.weight_assumptions}</p>"
        f"<hr><h4>Customer-facing email preview</h4>{customer_html}"
    )

    # Attach the PDF to the reply
    pdf_attachment = None
    if pdf_url:
        try:
            import requests as _rq
            r = _rq.get(pdf_url, timeout=30)
            if r.ok:
                pdf_attachment = [{
                    "name": f"{quote_number}.pdf",
                    "contentType": "application/pdf",
                    "contentBytes": base64.b64encode(r.content).decode(),
                }]
        except Exception:
            pass

    graph.reply_message(message, internal_html, attachments=pdf_attachment)

    return {"rfq_number": rfq, "quote_number": quote_number, "version": version,
            "grand_total_aed": q.grand_total_aed, "pdf_url": pdf_url,
            "escalation_required": q.escalation_required}


def _handle_query(user_text, attachments, cls, message, log_only=False):
    rfq = cls.rfq_number if hasattr(cls, "rfq_number") else cls.get("rfq_number")
    enquiry = db.get_enquiry(rfq) if rfq else None
    suppliers = db.get_supplier_quotes(rfq) if rfq else []
    quotes = db.get_generated_quotes(rfq) if rfq else []

    ctx = (
        "ENQUIRY:\n" + json.dumps(enquiry, default=str) +
        "\n\nSUPPLIER_QUOTATIONS:\n" + json.dumps(suppliers, default=str) +
        "\n\nGENERATED_QUOTATIONS:\n" + json.dumps(quotes, default=str)
    )
    data: QueryOut = ai.call_model_validated(QUERY_PROMPT, user_text, QueryOut,
                                             attachments, extra_context=ctx)
    if not log_only:
        graph.reply_message(message, data.answer_html or "<p>(no answer)</p>")
    return {"rfq_number": rfq, "answer": data.model_dump()}
