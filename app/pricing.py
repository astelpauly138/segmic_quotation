"""Deterministic pricing computation. The LLM picks suppliers; this module does the math.

All amounts in AED unless explicitly noted.
"""
from dataclasses import dataclass, field, asdict
from typing import Literal, Optional

FX = {"USD": 4.0, "EUR": 4.5, "AED": 1.0}


@dataclass
class LineCompute:
    enquiry_part: str
    supplier_part_matched: str
    is_replacement: bool
    brand: str
    model: str
    qty: int
    supplier_chosen: str
    supplier_country_zone: str
    original_currency: str
    original_unit_price: float
    fx_rate_used: float
    unit_price_aed: float
    supplier_side_shipping_per_unit_aed: float
    supplier_side_shipping_explanation: str
    landed_unit_cost_aed: float
    markup_tier_or_margin_used: str
    markup_or_margin_pct: float
    unit_sell_aed: float
    line_total_aed: float


@dataclass
class QuoteCompute:
    rfq_number: str
    customer_type: str
    customer_country_zone: str
    items: list[LineCompute] = field(default_factory=list)
    subtotal_aed: float = 0.0
    discount_pct: float = 0.0
    discount_amount_aed: float = 0.0
    shipping_amount_aed: float = 0.0
    shipping_explanation: str = ""
    weight_kg_assumed: float = 0.0
    emergency_fee_aed: float = 0.0
    vat_rate_pct: float = 0.0
    vat_amount_aed: float = 0.0
    grand_total_aed: float = 0.0
    escalation_required: bool = False
    escalation_reasons: list[str] = field(default_factory=list)
    weight_assumptions: list[str] = field(default_factory=list)
    applied_overrides: list[str] = field(default_factory=list)


def _supplier_side_shipping(country_zone: str, supplier_line_total_aed: float,
                            qty: int, weight_kg_per_unit: float | None) -> tuple[float, str]:
    """Returns (per_unit_aed, explanation). Distributes the supplier shipment cost over qty."""
    if country_zone == "UAE_MAINLAND":
        return 0.0, "UAE mainland LLC supplier — no incoterm surcharge."
    if country_zone == "UAE_SILICON_OASIS":
        per = 250.0 / max(qty, 1)
        return per, f"Silicon Oasis freezone flat 250 AED / {qty} units = {per:.2f} AED/unit."
    if country_zone == "UAE_FREEZONE":
        surcharge = 800.0 + 0.05 * supplier_line_total_aed
        per = surcharge / max(qty, 1)
        return per, (f"UAE freezone (non-Silicon Oasis): 800 + 5% of supplier line "
                     f"{supplier_line_total_aed:.2f} = {surcharge:.2f} AED, /{qty} = {per:.2f} AED/unit.")
    if country_zone == "CHINA":
        w = (weight_kg_per_unit or 1.0) * qty
        ship_usd = 50.0 + 10.0 * max(0.0, w - 1.0)
        ship_aed = ship_usd * FX["USD"]
        per = ship_aed / max(qty, 1)
        return per, (f"China supplier: 50 USD up to 1 KG + 10 USD/KG over. Weight={w:.2f} KG => "
                     f"{ship_usd:.2f} USD * 4 = {ship_aed:.2f} AED, /{qty} = {per:.2f} AED/unit.")
    # OTHER
    surcharge_aed = 0.02 * supplier_line_total_aed + 300.0  # placeholder DHL flat
    per = surcharge_aed / max(qty, 1)
    return per, (f"Other country: DHL placeholder 300 AED + 2% of supplier line = "
                 f"{surcharge_aed:.2f} AED, /{qty} = {per:.2f} AED/unit.")


def _markup_tier(landed_line_total_aed: float) -> tuple[float, str]:
    if landed_line_total_aed < 2000:
        return 30.0, "tier <2K AED x1.30 (markup 30%)"
    if landed_line_total_aed < 15000:
        return 20.0, "tier 2K–15K AED x1.20 (markup 20%)"
    return 15.0, "tier >15K AED x1.15 (markup 15%)"


def _customer_side_shipping(zone: str, weight_kg: float) -> tuple[float, str]:
    w = max(1.0, weight_kg)
    extra = max(0.0, w - 1.0)
    if zone == "UAE":
        amt = 50.0 + 10.0 * extra
        return amt, f"DDP UAE: 50 AED first KG + 10 AED * {extra:.2f} extra KG = {amt:.2f} AED."
    amt = 50.0 + 10.0 * extra
    label = "DDU GCC" if zone == "GCC" else "DDU International"
    return amt, f"{label}: 50 AED first KG + 10 AED * {extra:.2f} extra KG = {amt:.2f} AED."


def _vat_rate(zone: str) -> float:
    return {"UAE": 5.0, "GCC": 0.0, "INTERNATIONAL": 0.0}.get(zone, 0.0)


def compute_quotation(
    rfq_number: str,
    customer_type: str,
    customer_zone: str,
    assignments: list,           # list of dicts with enquiry product + chosen supplier line
    user_profit_pct: float | None,
    user_discount_pct: float | None,
    emergency: bool,
    total_weight_kg: float | None,
    weight_assumptions: list[str] | None = None,
    overrides: dict | None = None,
    override_log: list[str] | None = None,
) -> QuoteCompute:
    q = QuoteCompute(rfq_number=rfq_number, customer_type=customer_type, customer_country_zone=customer_zone)
    q.weight_assumptions = list(weight_assumptions or [])
    ov = overrides or {}
    applied = list(override_log or [])

    # Build override lookups
    fx_table = dict(FX)
    for fxo in (ov.get("fx_overrides") or []):
        c = (fxo.get("currency") or "").upper()
        if c and fxo.get("rate_to_aed"):
            fx_table[c] = float(fxo["rate_to_aed"])
            applied.append(f"FX override: {c} → {fx_table[c]} (was {FX.get(c, 'n/a')})")

    suppress_supp_ship = bool(ov.get("suppress_supplier_side_shipping"))
    if suppress_supp_ship:
        applied.append("Supplier-side shipping suppressed for all lines.")
    line_ov_by_ref = {lo.get("product_ref_norm"): lo for lo in (ov.get("line_overrides") or [])}
    min_margin = ov.get("minimum_margin_pct")
    max_discount = ov.get("maximum_discount_pct")
    floor_pct = max(10.0, float(min_margin)) if min_margin is not None else 10.0

    for a in assignments:
        currency = (a.get("currency") or "USD").upper()
        fx = fx_table.get(currency, 1.0)
        unit_orig = float(a["original_unit_price"])
        qty = int(a["qty"])
        unit_aed = unit_orig * fx
        supplier_line_aed = unit_aed * qty
        if suppress_supp_ship:
            per_unit_ship, ship_expl = 0.0, "Supplier-side shipping suppressed per user instruction."
        else:
            per_unit_ship, ship_expl = _supplier_side_shipping(
                a["supplier_country_zone"], supplier_line_aed, qty, a.get("weight_kg_per_unit")
            )
        landed_unit = unit_aed + per_unit_ship
        landed_line = landed_unit * qty

        # Per-line override resolution
        lo = line_ov_by_ref.get(a["enquiry_part"])
        used_margin_override = False
        used_fixed_sell = False
        if lo and lo.get("fixed_unit_sell_aed"):
            unit_sell = float(lo["fixed_unit_sell_aed"])
            pct = ((unit_sell - landed_unit) / unit_sell * 100.0) if unit_sell else 0.0
            tier_label = f"fixed sell price {unit_sell:.2f} AED (user override)"
            used_fixed_sell = True
            applied.append(f"Line {a['enquiry_part']}: fixed unit sell {unit_sell:.2f} AED.")
        elif lo and lo.get("margin_pct") is not None:
            pct_req = float(lo["margin_pct"])
            pct = max(pct_req, floor_pct)
            tier_label = f"line override margin {pct_req:.1f}% (floored at {floor_pct:.1f}%)"
            unit_sell = landed_unit / (1.0 - pct / 100.0)
            used_margin_override = True
            applied.append(f"Line {a['enquiry_part']}: margin {pct_req}% (override).")
        elif user_profit_pct is not None and user_profit_pct > 0:
            pct_req = float(user_profit_pct)
            pct = max(pct_req, floor_pct)
            tier_label = f"user-specified margin {pct_req:.1f}% (floored at {floor_pct:.1f}%)"
            unit_sell = landed_unit / (1.0 - pct / 100.0)
        else:
            pct, tier_label = _markup_tier(landed_line)
            unit_sell = landed_unit * (1.0 + pct / 100.0)
        line_total = unit_sell * qty

        # Margin sanity check
        if not used_fixed_sell:
            actual_margin = ((unit_sell - landed_unit) / unit_sell * 100.0) if unit_sell else 0.0
            if actual_margin + 0.01 < floor_pct:
                q.escalation_required = True
                q.escalation_reasons.append(
                    f"Line {a['enquiry_part']} margin {actual_margin:.2f}% < floor {floor_pct:.1f}%.")

        q.items.append(LineCompute(
            enquiry_part=a["enquiry_part"],
            supplier_part_matched=a["supplier_part_matched"],
            is_replacement=bool(a.get("is_replacement")),
            brand=a.get("brand") or "",
            model=a.get("model") or a["supplier_part_matched"],
            qty=qty,
            supplier_chosen=a["supplier_chosen"],
            supplier_country_zone=a["supplier_country_zone"],
            original_currency=currency,
            original_unit_price=unit_orig,
            fx_rate_used=fx,
            unit_price_aed=round(unit_aed, 2),
            supplier_side_shipping_per_unit_aed=round(per_unit_ship, 2),
            supplier_side_shipping_explanation=ship_expl,
            landed_unit_cost_aed=round(landed_unit, 2),
            markup_tier_or_margin_used=tier_label,
            markup_or_margin_pct=round(pct, 2),
            unit_sell_aed=round(unit_sell, 2),
            line_total_aed=round(line_total, 2),
        ))

    q.subtotal_aed = round(sum(i.line_total_aed for i in q.items), 2)

    if user_discount_pct and user_discount_pct > 0:
        eff_disc = float(user_discount_pct)
        if max_discount is not None and eff_disc > float(max_discount):
            applied.append(
                f"Discount {eff_disc}% clamped to user max {max_discount}%.")
            eff_disc = float(max_discount)
        q.discount_pct = eff_disc
        q.discount_amount_aed = round(q.subtotal_aed * eff_disc / 100.0, 2)
        if eff_disc > 5.0:
            q.escalation_required = True
            q.escalation_reasons.append(f"Discount {eff_disc}% exceeds 5% policy cap.")
        # margin floor check
        net = q.subtotal_aed - q.discount_amount_aed
        cost = sum(i.landed_unit_cost_aed * i.qty for i in q.items)
        if cost > 0 and (net - cost) / net < 0.10:
            q.escalation_required = True
            q.escalation_reasons.append("Effective margin after discount < 10%.")

    weight_for_ship = total_weight_kg or sum((a.get("weight_kg_per_unit") or 1.0) * int(a["qty"]) for a in assignments)
    q.weight_kg_assumed = round(weight_for_ship, 2)
    if ov.get("suppress_customer_side_shipping"):
        q.shipping_amount_aed = 0.0
        q.shipping_explanation = "Customer-side shipping suppressed per user instruction."
        applied.append("Customer-side shipping suppressed.")
    elif ov.get("force_shipping_amount_aed") is not None:
        q.shipping_amount_aed = round(float(ov["force_shipping_amount_aed"]), 2)
        q.shipping_explanation = f"Customer-side shipping fixed at {q.shipping_amount_aed:.2f} AED per user instruction."
        applied.append(f"Customer-side shipping fixed at {q.shipping_amount_aed} AED.")
    else:
        ship_amt, ship_expl = _customer_side_shipping(customer_zone, weight_for_ship)
        q.shipping_amount_aed = round(ship_amt, 2)
        q.shipping_explanation = ship_expl

    if emergency:
        q.emergency_fee_aed = 2000.0

    q.vat_rate_pct = _vat_rate(customer_zone)
    pre_vat = q.subtotal_aed - q.discount_amount_aed + q.shipping_amount_aed + q.emergency_fee_aed
    q.vat_amount_aed = round(pre_vat * q.vat_rate_pct / 100.0, 2)
    q.grand_total_aed = round(pre_vat + q.vat_amount_aed, 2)

    if q.grand_total_aed >= 40000:
        q.escalation_required = True
        q.escalation_reasons.append(f"Grand total {q.grand_total_aed:.2f} AED ≥ 40,000 — management approval required.")
    if customer_zone == "INTERNATIONAL":
        q.escalation_required = True
        q.escalation_reasons.append("Destination outside UAE/GCC — needs management approval.")

    q.applied_overrides = applied
    return q


def to_dict(q: QuoteCompute) -> dict:
    return asdict(q)


def enrich_supplier_catalog(suppliers: list, weight_resolver, overrides: dict | None = None) -> dict:
    """Build an enriched catalog grouped by product_ref_norm.

    For every supplier line we attach:
      - weight_kg_per_unit (from supplier or resolved)
      - fx_rate_used
      - unit_price_aed
      - supplier_side_shipping_per_unit_aed
      - landed_unit_cost_aed
      - landed_line_total_aed
      - country_zone

    weight_resolver: callable(ref, brand, model, supplier_weight) -> (weight, source)
    """
    ov = overrides or {}
    fx_table = dict(FX)
    for fxo in (ov.get("fx_overrides") or []):
        c = (fxo.get("currency") or "").upper()
        if c and fxo.get("rate_to_aed"):
            fx_table[c] = float(fxo["rate_to_aed"])
    suppress_supp_ship = bool(ov.get("suppress_supplier_side_shipping"))

    cat: dict[str, list] = {}
    for s in suppliers:
        ref = s.get("product_ref_norm") or ""
        currency = (s.get("currency") or "USD").upper()
        fx = fx_table.get(currency, 1.0)
        qty = int(s.get("quantity") or 0)
        unit_orig = float(s.get("price") or 0)
        unit_aed = round(unit_orig * fx, 2)
        line_aed_no_ship = unit_aed * max(qty, 1)

        # Resolve country zone from supplier_country
        country = (s.get("supplier_country") or "").upper()
        if any(k in country for k in ["UAE", "DUBAI", "SHARJAH", "ABU DHABI", "EMIRATE"]):
            zone = "UAE_FREEZONE"
        elif any(k in country for k in ["CHINA", "HONG KONG", "HK"]):
            zone = "CHINA"
        elif not country:
            zone = "OTHER"
        else:
            zone = "OTHER"

        # Resolve weight
        weight, weight_src = weight_resolver(
            s.get("product_ref_norm"), s.get("brand"), s.get("model"),
            s.get("weight_kg_per_unit"),
        )
        weight = weight or 1.0  # fallback assumption for shipping calc

        if suppress_supp_ship:
            per_ship, ship_expl = 0.0, "Supplier-side shipping suppressed per user instruction."
        else:
            per_ship, ship_expl = _supplier_side_shipping(zone, line_aed_no_ship, max(qty, 1), weight)
        landed_unit = round(unit_aed + per_ship, 2)
        landed_line = round(landed_unit * max(qty, 1), 2)

        cat.setdefault(ref, []).append({
            "id": s.get("id"),
            "supplier": s.get("supplier"),
            "supplier_country": s.get("supplier_country"),
            "country_zone": zone,
            "brand": s.get("brand"),
            "model": s.get("model"),
            "qty_available": qty,
            "condition": s.get("condition"),
            "delivery_time": s.get("delivery_time"),
            "original_currency": currency,
            "original_unit_price": unit_orig,
            "fx_rate_used": fx,
            "unit_price_aed": unit_aed,
            "weight_kg_per_unit": round(weight, 4),
            "weight_source": weight_src,
            "supplier_side_shipping_per_unit_aed": round(per_ship, 2),
            "supplier_side_shipping_explanation": ship_expl,
            "landed_unit_cost_aed": landed_unit,
            "landed_line_total_aed": landed_line,
        })
    return cat
