PRICING_POLICY = """
SEGMIC ENGINEERING - INDUSTRIAL PARTS TRADING PRICING POLICY (authoritative)

CURRENCY CONVERSION (to AED):
- USD x 4
- EUR x 4.5
- All other currencies must be converted via provided rate or flagged.

COST → BASE SELL PRICE (markup on supplier cost in AED):
- Below 2,000 AED       : cost x 1.30
- 2,000 to 15,000 AED   : cost x 1.20
- Above 15,000 AED      : cost x 1.15

PROFIT MARGIN RULES (override markup if profit % is specified by user):
- Trading customer (Reseller/Distributor)        : 10-15%, never below 10%
- Non-Trading customer (End-user/Contractor/OEM) : 15-30%
- Hard floor: profit margin must never drop below 10%

DISCOUNT:
- Sales engineer may auto-apply up to 5% discount.
- If discount > 5% OR margin would drop below 10% => flag escalation = true.

VAT:
- UAE supply      : 5%
- GCC supply      : 0%
- Other countries : exempt / out of scope

SHIPPING & INCOTERMS (Segmic -> Customer, must appear as separate line item):
- UAE customer           : DDP UAE. 50 AED up to 1 KG, +10 AED per extra KG.
- GCC customer           : DDU GCC. Shipping included; duties customer responsibility.
- International customer : DDU International. Shipping included; duties customer responsibility.
- If weight unknown, assume 1 KG and note assumption.
- "Ex-Works Dubai" upgrade for UAE: add 400 AED + 5% of products value as a separate line.

SUPPLIER-SIDE COSTS (already absorbed into landed cost when computing margin):
- UAE mainland supplier (LLC, Ex-Works/DDP Dubai): no extra.
- UAE freezone supplier (not Silicon Oasis)      : 800 AED + 5% of supplier cost.
- UAE Silicon Oasis freezone supplier            : 250 AED flat.
- China supplier                                  : 50 USD up to 1 KG + 10 USD/KG.
- Other country supplier                          : DHL rate + 2% of supplier cost (use DHL placeholder if unknown).

ESCALATION RULES (set "escalation_required": true and explain):
- Quotation grand total >= 40,000 AED.
- Profit margin < 10% on any line.
- Discount requested > 5%.
- Supply country outside UAE/GCC (needs management approval).
- Emergency handling requested (add +2,000 AED fee).

SUPPLIER SELECTION (when multiple supplier_quotations exist for same product):
1. Skip suppliers where condition is "Not Available" or quantity insufficient.
2. Prefer "New & Original" condition.
3. Among eligible, pick lowest landed cost (price + supplier-side shipping/incoterms).
4. Break ties by shortest delivery_time, then highest confidence.
5. Record reason in chosen_suppliers.

OUTPUT REQUIREMENTS:
- Every line item must show: brand, model, qty, unit_cost_aed, markup_or_margin_pct,
  unit_sell_aed, line_total_aed, supplier_chosen.
- Always include separate Shipping line and VAT line.
- Always include grand_total_aed.
- If any rule prevents finalising (missing data, escalation, conflict), set
  "status": "needs_review" and explain in pricing_logic.
"""
