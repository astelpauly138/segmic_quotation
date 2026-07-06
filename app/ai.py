import json
import base64
from openai import OpenAI
from .config import OPENROUTER_KEY, OPENROUTER_BASE_URL, LLM_MODEL
from .logger import get

log = get("segmic.ai")
_client = OpenAI(
    api_key=OPENROUTER_KEY,
    base_url=OPENROUTER_BASE_URL,
    default_headers={
        "HTTP-Referer": "https://segmic.com",
        "X-Title": "Segmic Quotation Generator",
    },
)

IMAGE_MIME = {"image/png", "image/jpeg", "image/jpg", "image/webp", "image/gif"}

def _attachments_to_content_parts(attachments: list) -> list:
    """Turn email attachments into multimodal content parts.
    Images go as image_url (base64 data URL). PDFs are decoded text via PyMuPDF.
    """
    parts = []
    if not attachments:
        return parts
    import fitz  # PyMuPDF
    for a in attachments:
        name = a.get("name", "file")
        ctype = (a.get("contentType") or "").lower()
        b64 = a.get("contentBytes")
        if not b64:
            continue
        if ctype in IMAGE_MIME or any(name.lower().endswith(ext) for ext in (".png", ".jpg", ".jpeg", ".webp", ".gif")):
            parts.append({
                "type": "image_url",
                "image_url": {"url": f"data:{ctype or 'image/png'};base64,{b64}"},
            })
        elif ctype == "application/pdf" or name.lower().endswith(".pdf"):
            try:
                data = base64.b64decode(b64)
                doc = fitz.open(stream=data, filetype="pdf")
                text = []
                for page in doc:
                    text.append(page.get_text())
                    # also render each page as image for vision
                    pix = page.get_pixmap(dpi=150)
                    img_b64 = base64.b64encode(pix.tobytes("png")).decode()
                    parts.append({
                        "type": "image_url",
                        "image_url": {"url": f"data:image/png;base64,{img_b64}"},
                    })
                parts.append({"type": "text", "text": f"[PDF {name} extracted text]\n" + "\n".join(text)})
            except Exception as e:
                parts.append({"type": "text", "text": f"[Could not parse PDF {name}: {e}]"})
        else:
            parts.append({"type": "text", "text": f"[Skipped attachment {name} ({ctype})]"})
    return parts

def call_model_validated(system_prompt: str, user_text: str, schema_cls,
                         attachments: list | None = None, extra_context: str | None = None,
                         max_retries: int = 1, temperature: float = 0.0):
    """Call model and validate output against a Pydantic schema. Retries once with the
    validation error fed back so the model can self-correct."""
    last_err = None
    raw = None
    for attempt in range(max_retries + 1):
        sys = system_prompt
        ctx = extra_context
        if last_err is not None:
            sys += ("\n\nPrevious response failed validation with this error:\n"
                    f"{last_err}\n\nReturn corrected STRICT JSON matching the schema. "
                    "Fix only the offending fields.")
        raw = call_model(sys, user_text, attachments, extra_context=ctx, force_json=True, temperature=temperature)
        try:
            return schema_cls.model_validate(raw)
        except Exception as e:
            last_err = str(e)[:1500]
            log.warning("Schema validation failed (attempt %d): %s", attempt + 1, last_err)
    log.error("Schema validation gave up. Raw last response: %s", raw)
    raise ValueError(f"Model output failed schema {schema_cls.__name__}: {last_err}")


def call_model(system_prompt: str, user_text: str, attachments: list | None = None,
               extra_context: str | None = None, force_json: bool = True,
               temperature: float = 0.1) -> dict:
    content_parts = [{"type": "text", "text": user_text}]
    if extra_context:
        content_parts.append({"type": "text", "text": extra_context})
    content_parts.extend(_attachments_to_content_parts(attachments or []))

    messages = [
        {"role": "system", "content": system_prompt + "\n\nReturn STRICT JSON. No markdown, no prose."},
        {"role": "user", "content": content_parts},
    ]
    kwargs = {"model": LLM_MODEL, "messages": messages, "temperature": temperature}
    if force_json:
        kwargs["response_format"] = {"type": "json_object"}
    log.info("→ Groq call | system=%r user_text_len=%d attachments=%d",
             system_prompt[:60], len(user_text), len(attachments or []))
    try:
        resp = _client.chat.completions.create(**kwargs)
    except Exception as e:
        log.error("Groq API error: %s", e)
        raise
    text = resp.choices[0].message.content or "{}"
    log.info("← Groq raw response (%d chars):\n%s", len(text), text)
    try:
        return json.loads(text)
    except Exception as e1:
        log.warning("Direct json.loads failed: %s — trying salvage", e1)
        start = text.find("{")
        end = text.rfind("}")
        if start >= 0 and end > start:
            snippet = text[start:end + 1]
            try:
                return json.loads(snippet)
            except Exception as e2:
                log.error("Salvage parse failed too: %s\nSnippet was:\n%s", e2, snippet)
                raise
        log.error("No JSON braces found in model output. Full text:\n%s", text)
        raise
