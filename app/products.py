"""Products master table with weight cache + web-search-backed auto-lookup."""
import json
from openai import OpenAI
from . import supabase_client as db
from . import ai
from .config import OPENROUTER_KEY, OPENROUTER_BASE_URL, LLM_MODEL_WEBSEARCH
from .logger import get

log = get("segmic.products")

# OpenRouter appends ":online" to any model to enable Exa web-search plugin.
_search_client = OpenAI(
    api_key=OPENROUTER_KEY,
    base_url=OPENROUTER_BASE_URL,
    default_headers={
        "HTTP-Referer": "https://segmic.com",
        "X-Title": "Segmic Quotation Generator",
    },
)
SEARCH_MODELS = [LLM_MODEL_WEBSEARCH]

WEIGHT_SEARCH_PROMPT = (
    "Search the web for the weight of the given industrial part. "
    "Accept ANY weight you find: 'weight', 'net weight', 'gross weight', 'product weight', "
    "'shipping weight', 'package weight', 'unit weight', 'weight approx', 'mass'. "
    "Look in datasheets, product pages, distributor listings (Mouser, RS Components, Digikey, "
    "Element14, Newark, Grainger), manufacturer specs, and PDF datasheets. "
    "Convert grams (g) or ounces (oz) to kilograms. "
    "Return the smallest plausible per-unit value (avoid case/pack weights). "
    "If different sources give different values, pick the one from the most authoritative source. "
    "Reply with JSON only: "
    '{"weight_kg": number|null, "confidence": "high|medium|low|none", '
    '"rationale": "quote the exact phrase and value you found, and the source domain", '
    '"source_url": "string|null"}. '
    'Only return null if NO weight is found anywhere in the search results.'
)

WEIGHT_FALLBACK_PROMPT = """You are an industrial-parts catalogue assistant.
Estimate the shipping weight per unit (kg) from your training knowledge. Return STRICT JSON:
{ "weight_kg": number or null, "confidence": "high|medium|low|none", "rationale": "string" }
If you cannot estimate with at least medium confidence, return null.
"""


def _web_search_weight(brand: str | None, model: str | None) -> dict | None:
    """Try each compound model in order; return first successful JSON result."""
    user = f"Brand: {brand or 'unknown'}\nPart number / model: {model or 'unknown'}"
    for mdl in SEARCH_MODELS:
        try:
            resp = _search_client.chat.completions.create(
                model=mdl,
                messages=[
                    {"role": "system", "content": WEIGHT_SEARCH_PROMPT},
                    {"role": "user", "content": user},
                ],
                temperature=0.0,
                max_tokens=300,
            )
            text = (resp.choices[0].message.content or "{}").strip()
            log.info("Web-search weight raw (%s): %s", mdl, text[:300])
            if not text.startswith("{"):
                s = text.find("{"); e = text.rfind("}")
                if s >= 0 and e > s:
                    text = text[s:e + 1]
            return json.loads(text)
        except Exception as e:
            msg = str(e)
            if "413" in msg or "too_large" in msg.lower() or "rate" in msg.lower():
                log.info("%s rate/size limit hit — trying next model", mdl)
                continue
            log.warning("%s web search failed: %s", mdl, e)
            return None
    return None


def get_product(product_ref_norm: str) -> dict | None:
    rows = db.select("products", f"product_ref_norm=eq.{product_ref_norm}")
    return rows[0] if rows else None


def upsert_product(product_ref_norm: str, brand: str | None, model: str | None,
                   weight_kg: float | None, source: str) -> dict:
    row = {
        "product_ref_norm": product_ref_norm,
        "brand": brand,
        "model": model,
        "weight_kg": weight_kg,
        "weight_source": source,
    }
    return db.upsert("products", row, on_conflict="product_ref_norm")


def resolve_weight(product_ref_norm: str, brand: str | None, model: str | None,
                   supplier_weight: float | None) -> tuple[float | None, str]:
    """Return (weight_kg, source). Priority: supplier line > cached > LLM estimate."""
    if supplier_weight and supplier_weight > 0:
        upsert_product(product_ref_norm, brand, model, supplier_weight, "supplier")
        return supplier_weight, "supplier"

    cached = get_product(product_ref_norm)
    if cached and cached.get("weight_kg"):
        return float(cached["weight_kg"]), cached.get("weight_source") or "cache"

    # Step A: web search via Groq compound-beta
    web = _web_search_weight(brand, model or product_ref_norm)
    if web and web.get("weight_kg") and web.get("confidence") in ("high", "medium"):
        w = float(web["weight_kg"])
        src = f"web_search:{web.get('confidence')}"
        upsert_product(product_ref_norm, brand, model, w, src)
        log.info("Web weight for %s -> %s kg (%s) source=%s",
                 product_ref_norm, w, web.get("confidence"), web.get("source_url"))
        return w, src

    # Step B: plain LLM estimate from training knowledge
    try:
        user_text = f"Brand: {brand or 'unknown'}\nPart number / model: {model or product_ref_norm}"
        raw = ai.call_model(WEIGHT_FALLBACK_PROMPT, user_text, attachments=None, force_json=True)
        w = raw.get("weight_kg")
        conf = raw.get("confidence", "none")
        if w and conf in ("high", "medium"):
            upsert_product(product_ref_norm, brand, model, float(w), f"llm_estimate:{conf}")
            log.info("LLM estimate weight for %s -> %s kg (%s)", product_ref_norm, w, conf)
            return float(w), f"llm_estimate:{conf}"
        log.info("Weight lookup for %s low/no confidence (web+llm both unsure)", product_ref_norm)
    except Exception as e:
        log.warning("Weight LLM fallback failed for %s: %s", product_ref_norm, e)
    return None, "unknown"
