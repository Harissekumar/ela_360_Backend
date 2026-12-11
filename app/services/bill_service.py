"""Reads a photographed shop bill with Gemini Flash.

The prompt and the output format are the TESTED ones from the
add-fb-reel-urls branch (ai_pipeline_docs, commit 253f50c), copied
verbatim into app/ai_pipeline/:

- bill_system_prompt.txt  = SYSTEM_PROMPT of ai_pipeline_docs/extract_bill.py
- extraction_schema.json  = ai_pipeline_docs/extraction_schema.json
                            (tool `extract_farm_bill`)

The Gemini call follows ai_pipeline_docs/extract_gemini.py (same prompt,
same schema converted to Gemini's responseSchema, temperature 0).

Ela 360 adds a few fields the Add Expense form needs (shop address, bill
total, brand, product type, specifications, quantity). They are added in
code below, on top of the unchanged files, so a later update of the
pipeline files flows straight through.

There is deliberately NO offline or fake fallback: without a GEMINI_API_KEY
the endpoint answers 503 so the app can say bill reading isn't set up,
instead of showing made-up figures.
"""
import asyncio
import copy
import hashlib
import json
import logging
import re
from datetime import date, datetime
from pathlib import Path
from typing import Optional

from app.config import settings
from app.models.bill_schemas import (
    BillExtractionResponse,
    BillItem,
    BillItemCategory,
    BillReadStatus,
)

logger = logging.getLogger(__name__)

PIPELINE_DIR = Path(__file__).resolve().parent.parent / "ai_pipeline"

# Exactly as tested in ai_pipeline_docs/extract_bill.py.
PIPELINE_SYSTEM_PROMPT = (PIPELINE_DIR / "bill_system_prompt.txt").read_text(encoding="utf-8")

# Exactly ai_pipeline_docs/extraction_schema.json.
PIPELINE_TOOL = json.loads((PIPELINE_DIR / "extraction_schema.json").read_text(encoding="utf-8"))

ELA360_ADDENDUM = """
Ela 360 Add Expense form -- extra rules and fields (v2, 2026-12-08, from
testing on real Palakandam Agrochemicals invoices). Same principles as
above: only what the bill shows, null instead of a guess, every guess named
in that entry's inferred_fields.

READ EVERY LINE OF THE PRODUCT TABLE
- Each entry (one per category) has a `products` array with ONE item per
  printed product line, in the printed order. Never skip, merge or invent
  a line. Every printed line must appear in exactly one entry.
- Copy the numbers exactly as printed in that line's columns:
  quantity = Qty column, rate = Rate column, grossAmount = Gross Amt.,
  gstPercent = CGST % + SGST % (or IGST %), lineTotal = Total column
  (the line amount including GST). Use null for a column that is missing.
- packSize = the size printed with the product name ("25 KG", "20 ML",
  "1 LTR", "100 GM"). productName = the name WITHOUT the pack size
  ("MICRO FAT"). Never put the pack size in unit.
- unit = only a unit actually printed next to the quantity (e.g. "Nos",
  "Kg"); otherwise null. Do NOT invent "bag", "pack" or "bottle".
- hsnCode = the HSN code as printed.
- entry.amount = the sum of its products' lineTotal values.

CATEGORY FROM PRODUCT NAME AND HSN CODE
- HSN codes starting with 31 are fertilizers (category "fertilizer").
- HSN 3808 means a plant-protection chemical (category "spraying").
  Shops often print the same 3808 code for every chemical, so decide
  spraySubType (pesticide = insects/mites; fungicide = diseases) from the
  product name / active ingredient. If unsure, keep your best choice,
  put "spraySubType" in inferred_fields and set category_confidence
  to "medium".
- Fertilizer grades such as "12.11.18", "19:19:19", "00.00.50 SOP" are
  fertilizers.

BILL LEVEL FIELDS
- billNumber = Invoice No. / Bill No. as printed. billDate as written.
- linesTotal = the printed sum of the Total column (the figure printed
  under the table), else null.
- billTotal = the final amount payable ("Bill Amount", "Grand Total",
  "Net Amount"), else null.
- discount = a printed discount / less amount, else null.
  roundOff = the printed round-off (e.g. -0.01), else null.
  gstTotal = total CGST + SGST + IGST printed, else null.
- If linesTotal and billTotal differ by more than the round-off, say so in
  fields_needing_review (e.g. "Bill amount 3300 is 65 less than the item
  total 3365: discount not itemised").
- brand = a company / brand name printed on the bill or clearly part of the
  product name (e.g. "YaraMila"); otherwise null. productType = the kind
  of product in English ("Water-soluble NPK fertilizer", "Insecticide"):
  name both in inferred_fields when they come from product knowledge.
- shopAddress = the shop's address as printed.
Return the extraction as JSON matching the extract_farm_bill schema.
"""

SYSTEM_PROMPT = PIPELINE_SYSTEM_PROMPT.rstrip() + "\n" + ELA360_ADDENDUM

# Same user message as extract_bill.py / extract_gemini.py.
USER_PROMPT = "Extract this bill."

_NULLABLE_STRING = {"type": ["string", "null"]}
_NULLABLE_NUMBER = {"type": ["number", "null"]}


PRODUCT_SCHEMA = {
    "type": "object",
    "required": ["productName", "lineTotal"],
    "properties": {
        "productName": dict(_NULLABLE_STRING, description="Name as printed, without the pack size."),
        "packSize": dict(_NULLABLE_STRING, description="Size printed with the name, e.g. '25 KG', '20 ML'."),
        "brand": dict(_NULLABLE_STRING, description="Brand / company if printed or clearly in the name."),
        "productType": dict(_NULLABLE_STRING, description="Kind of product in English."),
        "hsnCode": dict(_NULLABLE_STRING, description="HSN code as printed."),
        "quantity": dict(_NULLABLE_NUMBER, description="Qty column."),
        "unit": dict(_NULLABLE_STRING, description="Unit printed next to the quantity, else null."),
        "rate": dict(_NULLABLE_NUMBER, description="Rate column (price per unit)."),
        "grossAmount": dict(_NULLABLE_NUMBER, description="Gross Amt. column (before GST)."),
        "gstPercent": dict(_NULLABLE_NUMBER, description="Total GST % (CGST + SGST, or IGST)."),
        "lineTotal": dict(_NULLABLE_NUMBER, description="Total column (with GST)."),
    },
}


def build_schema() -> dict:
    """The pipeline's input_schema plus the Ela 360 fields (v2: one
    `products` item per printed line, invoice and GST totals)."""
    schema = copy.deepcopy(PIPELINE_TOOL["input_schema"])
    props = schema["properties"]
    props["shopAddress"] = dict(_NULLABLE_STRING, description="Shop address as printed, in English.")
    props["billNumber"] = dict(_NULLABLE_STRING, description="Invoice / bill number as printed.")
    props["billTotal"] = dict(_NULLABLE_NUMBER, description="Final amount payable (Bill Amount / Grand Total).")
    props["linesTotal"] = dict(_NULLABLE_NUMBER, description="Printed sum of the Total column.")
    props["discount"] = dict(_NULLABLE_NUMBER, description="Printed discount / less amount.")
    props["roundOff"] = dict(_NULLABLE_NUMBER, description="Printed round-off.")
    props["gstTotal"] = dict(_NULLABLE_NUMBER, description="Total CGST + SGST + IGST printed.")
    item = props["entries"]["items"]["properties"]
    item["products"] = {
        "type": "array",
        "description": "One item per printed product line of this category, in printed order.",
        "items": PRODUCT_SCHEMA,
    }
    return schema


def to_gemini_schema(node):
    """Ported from ai_pipeline_docs/extract_gemini.py: JSON Schema -> the
    OpenAPI-style subset Gemini's responseSchema accepts (uppercase types,
    `nullable: true` instead of ["string","null"], no null inside enums)."""
    if isinstance(node, list):
        return [to_gemini_schema(x) for x in node]
    if not isinstance(node, dict):
        return node
    out = {}
    nullable = False
    for k, v in node.items():
        if k == "type":
            if isinstance(v, list):
                non_null = [t for t in v if t != "null"]
                nullable = nullable or len(non_null) != len(v)
                v = non_null[0] if non_null else "string"
            out["type"] = str(v).upper()
        elif k == "enum":
            vals = [x for x in v if x is not None]
            nullable = nullable or len(vals) != len(v)
            out["enum"] = vals
        elif k == "properties":
            out["properties"] = {pk: to_gemini_schema(pv) for pk, pv in v.items()}
        elif k == "items":
            out["items"] = to_gemini_schema(v)
        elif k in ("minItems", "maxItems"):
            out["min_items" if k == "minItems" else "max_items"] = v
        elif k in ("description", "required", "format"):
            out[k] = v
        # other JSON Schema keywords are not part of Gemini's subset
    if nullable:
        out["nullable"] = True
    return out


RESPONSE_SCHEMA = build_schema()
GEMINI_RESPONSE_SCHEMA = to_gemini_schema(RESPONSE_SCHEMA)


class BillReadingNotConfigured(RuntimeError):
    """No GEMINI_API_KEY on the server."""


class BillReadingFailed(RuntimeError):
    """The model call failed or returned something unusable."""


def bill_id_for(image_bytes: bytes) -> str:
    """The same photo always gets the same id, so it can't be saved twice."""
    return "bill:" + hashlib.sha256(image_bytes).hexdigest()[:32]


def _strip_fences(text: str) -> str:
    text = text.strip()
    m = re.match(r"^```(?:json)?\s*(.*?)\s*```$", text, re.S)
    return m.group(1) if m else text


_DATE_FORMATS = ("%Y-%m-%d", "%d-%b-%Y", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y",
                 "%d-%m-%y", "%d/%m/%y", "%d.%m.%y", "%d %b %Y", "%d-%B-%Y")


def _iso_date(value) -> Optional[str]:
    """The schema keeps billDate 'as written'; the app wants ISO when it
    can be read without guessing."""
    if not value:
        return None
    s = str(value).strip()
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    try:
        return date.fromisoformat(s[:10]).isoformat()
    except ValueError:
        return None


def _number(value) -> Optional[float]:
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)
    return None


def _text(value) -> Optional[str]:
    if value is None:
        return None
    s = str(value).strip()
    return s or None


def _app_category(entry: dict) -> Optional[BillItemCategory]:
    """Pipeline category -> Add Expense category."""
    cat = entry.get("category")
    if cat == "fertilizer":
        return BillItemCategory.fertilizer
    if cat == "spraying":
        sub = entry.get("spraySubType")
        if sub == "pesticide":
            return BillItemCategory.pesticide
        if sub == "fungicide":
            return BillItemCategory.fungicide
        return None  # spraying but sub-type unknown: the farmer chooses
    if cat == "tools":
        return BillItemCategory.tools
    if cat is None:
        return None
    return BillItemCategory.other


def _items_for_entry(e: dict) -> list:
    """One BillItem per printed product line of an entry (v2), or one for the
    whole entry when the model gave no product lines (v1 answers)."""
    inferred = [str(x) for x in e.get("inferred_fields") or [] if x]
    common = dict(
        category=_app_category(e),
        pipelineCategory=_text(e.get("category")),
        spraySubType=_text(e.get("spraySubType")),
        amountConfidence=_text(e.get("amount_confidence")),
        categoryConfidence=_text(e.get("category_confidence")),
        fertilizerMethod=_text(e.get("fertilizerMethod")),
        note=_text(e.get("note")),
        originalText=_text(e.get("original_text")),
        inferredFields=inferred,
    )
    products = [p for p in e.get("products") or [] if isinstance(p, dict)]
    if products:
        out = []
        for p in products:
            name = _text(p.get("productName"))
            pack = _text(p.get("packSize"))
            out.append(BillItem(
                **common,
                productName=name,
                productNote=" ".join(x for x in (name, pack) if x) or None,
                brand=_text(p.get("brand")),
                productType=_text(p.get("productType")),
                specifications=pack,
                packSize=pack,
                hsnCode=_text(p.get("hsnCode")),
                quantity=_number(p.get("quantity")),
                unit=_text(p.get("unit")),
                unitPrice=_number(p.get("rate")),
                grossAmount=_number(p.get("grossAmount")),
                gstPercent=_number(p.get("gstPercent")),
                lineAmount=_number(p.get("lineTotal")),
            ))
        return out
    return [BillItem(
        **common,
        productName=_text(e.get("productName")) or _text(e.get("productNote")),
        productNote=_text(e.get("productNote")),
        brand=_text(e.get("brand")),
        productType=_text(e.get("productType")),
        specifications=_text(e.get("specifications")),
        quantity=_number(e.get("quantity")),
        unit=_text(e.get("unit")),
        unitPrice=_number(e.get("unitPrice")),
        lineAmount=_number(e.get("amount")),
    )]


def _share_discount(items: list, total: Optional[float], review: list) -> None:
    """Sets every item's paidAmount. When the bill total is lower than the
    sum of the lines by more than a round-off (an un-itemised discount, e.g.
    Rs 3,365 of items on a Rs 3,300 bill), the difference is shared across
    the lines in proportion, so the saved expenses add up to what was paid
    and nothing is counted twice."""
    amounts = [i.line_amount for i in items]
    if not items or any(a is None for a in amounts):
        for i in items:
            i.paid_amount = i.line_amount
        return
    s = round(sum(amounts), 2)
    if total is None or s <= 0 or abs(s - total) <= 1 or total > s or (s - total) > 0.25 * s:
        for i in items:
            i.paid_amount = i.line_amount
        if total is not None and s - total > 0.25 * s:
            note = (f"Items add up to {s:g} but the bill amount is {total:g}: "
                    f"please check the amounts")
            if note not in review:
                review.append(note)
        return
    remaining = round(total, 2)
    for idx, i in enumerate(items):
        if idx == len(items) - 1:
            i.paid_amount = round(remaining, 2)
        else:
            share = round(i.line_amount * total / s, 2)
            i.paid_amount = share
            remaining -= share
    note = (f"Bill amount {total:g} is {round(s - total, 2):g} less than the items "
            f"({s:g}); the difference is shared across the items in proportion")
    # This note replaces the model's own "less than the item total" note and
    # the code's "add up to" note, so the farmer reads it once.
    review[:] = [n for n in review
                 if "less than the item" not in n and "add up to" not in n]
    review.append(note)


def build_response(raw: dict, bill_id: str, model: Optional[str]) -> BillExtractionResponse:
    """Validates the model's extract_farm_bill JSON and decides the status
    in plain code (the model's own confidence is kept, not trusted blindly)."""
    review = [str(x) for x in raw.get("fields_needing_review") or raw.get("fieldsNeedingReview") or []]
    items = []
    for e in raw.get("entries") or []:
        if not isinstance(e, dict):
            continue
        for item in _items_for_entry(e):
            if item.product_name or item.line_amount is not None:
                items.append(item)

    total = _number(raw.get("billTotal"))
    total = total if total is not None and total > 0 else None
    bill_type = _text(raw.get("billType"))

    # The "amounts sum to the bill total" rule, checked in code too.
    amounts = [i.line_amount for i in items]
    if total is not None and amounts and all(a is not None for a in amounts):
        s = round(sum(amounts), 2)
        if s < total - 1:
            note = f"Entry amounts add up to {s:g}, the bill total is {total:g}"
            if note not in review:
                review.append(note)
    _share_discount(items, total, review)
    if bill_type == "revenue":
        review.append("This looks like a sale bill, not an expense bill")

    if not items:
        status = BillReadStatus.failed
    elif (
        bill_type == "revenue"
        or total is None
        or any(
            i.line_amount is None
            or i.category is None
            or i.amount_confidence in ("low", "medium")
            or i.category_confidence == "low"
            for i in items
        )
    ):
        status = BillReadStatus.incomplete
    else:
        status = BillReadStatus.success

    written_date = _text(raw.get("billDate"))
    return BillExtractionResponse(
        status=status,
        billId=bill_id,
        billType=bill_type,
        sourceLanguage=_text(raw.get("sourceLanguage")),
        shopName=_text(raw.get("shopName")),
        shopAddress=_text(raw.get("shopAddress")),
        billNumber=_text(raw.get("billNumber")),
        billDate=_iso_date(written_date),
        billDateAsWritten=written_date,
        billTotal=total,
        linesTotal=_number(raw.get("linesTotal")),
        discount=_number(raw.get("discount")),
        roundOff=_number(raw.get("roundOff")),
        gstTotal=_number(raw.get("gstTotal")),
        items=items,
        fieldsNeedingReview=review,
        model=model,
    )


RETRYABLE_CODES = (429, 500, 503, 504)


def _error_code(exc: Exception) -> Optional[int]:
    """HTTP status of a google-genai error, if any."""
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if isinstance(code, int):
        return code
    m = re.match(r"\s*(\d{3})\b", str(exc))
    return int(m.group(1)) if m else None


def _thinking_config(model: str) -> Optional[dict]:
    """Thinking uses the same output allowance as the answer. Bill reading
    needs little of it, and too much cut Bill_1's JSON off in the first live
    test (2026-12-08). Gemini 3.x takes a level, Gemini 2.5 a token budget."""
    level = (settings.GEMINI_BILL_THINKING or "").strip().lower()
    if not level:
        return None
    if model.startswith("gemini-2.5"):
        return {"thinking_budget": 0 if level in ("minimal", "low", "off") else 1024}
    if level == "off":
        return None
    return {"thinking_level": level.upper()}


ANTHROPIC_URL = "https://api.anthropic.com/v1/messages"
CLAUDE_MEDIA_TYPES = ("image/jpeg", "image/png", "image/gif", "image/webp")


def claude_read_bill(image_bytes: bytes, mime_type: str,
                     api_key: Optional[str] = None, model: Optional[str] = None) -> dict:
    """Reads the bill with Claude through the Messages API (plain httpx, no
    extra package): same system prompt, the pipeline's extract_farm_bill
    tool forced, so the answer has exactly the Gemini answer's shape.
    Returns the tool input (the extraction dict)."""
    import base64

    import httpx

    if mime_type not in CLAUDE_MEDIA_TYPES:
        raise BillReadingFailed(f"Claude cannot read {mime_type} photos")
    body = {
        "model": model or settings.CLAUDE_BILL_MODEL,
        "max_tokens": settings.GEMINI_BILL_MAX_OUTPUT_TOKENS,
        "temperature": 0,
        "system": SYSTEM_PROMPT,
        "tools": [{
            "name": PIPELINE_TOOL["name"],
            "description": PIPELINE_TOOL["description"],
            "input_schema": RESPONSE_SCHEMA,
        }],
        "tool_choice": {"type": "tool", "name": PIPELINE_TOOL["name"]},
        "messages": [{
            "role": "user",
            "content": [
                {"type": "image", "source": {
                    "type": "base64", "media_type": mime_type,
                    "data": base64.b64encode(image_bytes).decode("ascii")}},
                {"type": "text", "text": USER_PROMPT},
            ],
        }],
    }
    r = httpx.post(
        ANTHROPIC_URL,
        headers={"x-api-key": api_key or settings.CLAUDE_API_KEY or "",
                 "anthropic-version": "2023-06-01",
                 "content-type": "application/json"},
        json=body,
        timeout=settings.CLAUDE_BILL_TIMEOUT_SECONDS,
    )
    if r.status_code != 200:
        err = BillReadingFailed(f"Claude HTTP {r.status_code}: {r.text[:300]}")
        err.code = r.status_code
        raise err
    data = r.json()
    if data.get("stop_reason") == "max_tokens":
        raise BillReadingFailed("Claude answer cut off (max_tokens)")
    for block in data.get("content") or []:
        if block.get("type") == "tool_use" and isinstance(block.get("input"), dict):
            return block["input"]
    raise BillReadingFailed("Claude gave no extract_farm_bill answer")


class GeminiBillExtractor:
    """Gemini first (main model, then the Gemini fallback if set), then
    Claude when every Gemini attempt failed and CLAUDE_API_KEY is set."""

    def __init__(self, client=None, model: Optional[str] = None,
                 fallback_model: Optional[str] = None, retry_delay: float = 2.0,
                 claude=None):
        self._client = client
        # claude: callable(image_bytes, mime_type) -> dict; None = use the
        # real API when CLAUDE_API_KEY is set; False = never use Claude.
        if claude is None and settings.CLAUDE_API_KEY:
            claude = claude_read_bill
        self._claude = claude or None
        self._model = model or settings.GEMINI_BILL_MODEL or settings.GEMINI_MODEL
        fb = settings.GEMINI_BILL_FALLBACK_MODEL if fallback_model is None else fallback_model
        self._fallback = fb if fb and fb != self._model else None
        self._retry_delay = retry_delay
        if self._client is None and settings.GEMINI_API_KEY:
            try:
                from google import genai

                self._client = genai.Client(api_key=settings.GEMINI_API_KEY)
            except Exception as e:  # pragma: no cover - depends on install
                logger.warning("Could not initialise Gemini for bill reading: %s", e)

    @property
    def configured(self) -> bool:
        return self._client is not None or self._claude is not None

    async def _read_with_claude(self, image_bytes: bytes, mime_type: str) -> dict:
        """One Claude attempt, plus one retry when it is busy (429/529/5xx)."""
        last: Optional[Exception] = None
        for attempt in range(2):
            try:
                raw = await asyncio.wait_for(
                    asyncio.to_thread(self._claude, image_bytes, mime_type),
                    timeout=settings.CLAUDE_BILL_TIMEOUT_SECONDS + 5,
                )
                if not isinstance(raw, dict):
                    raise BillReadingFailed("Claude answer is not a JSON object")
                return raw
            except Exception as e:
                if isinstance(e, asyncio.TimeoutError):
                    e = BillReadingFailed("Claude gave no answer in time")
                last = e
                code = _error_code(e)
                logger.warning("Bill reading via Claude failed (attempt %d): %s",
                               attempt + 1, str(e)[:300])
                if code not in (429, 500, 502, 503, 504, 529):
                    break
                if self._retry_delay:
                    await asyncio.sleep(self._retry_delay)
        raise last if isinstance(last, BillReadingFailed) else BillReadingFailed(str(last))

    def _call(self, model: str, image_bytes: bytes, mime_type: str) -> str:
        from google.genai import types

        config = {
            "system_instruction": SYSTEM_PROMPT,
            "response_mime_type": "application/json",
            "response_schema": GEMINI_RESPONSE_SCHEMA,
            "temperature": 0,
            "max_output_tokens": settings.GEMINI_BILL_MAX_OUTPUT_TOKENS,
        }
        thinking = _thinking_config(model)
        if thinking:
            config["thinking_config"] = thinking
        response = self._client.models.generate_content(
            model=model,
            contents=[
                types.Part.from_bytes(data=image_bytes, mime_type=mime_type),
                USER_PROMPT,
            ],
            config=config,
        )
        candidates = getattr(response, "candidates", None) or []
        finish = str(getattr(candidates[0], "finish_reason", "") or "") if candidates else ""
        if "MAX_TOKENS" in finish:
            raise BillReadingFailed("answer cut off (MAX_TOKENS)")
        return response.text or ""

    async def _read_with_retries(self, image_bytes: bytes, mime_type: str):
        """Tries the main model (2 attempts when it answers "busy"; a hang
        or a retired model goes straight on), then the fallback model once.
        Returns (text, model used)."""
        models = [self._model] + ([self._fallback] if self._fallback else [])
        last: Optional[Exception] = None
        for model in models:
            attempts = 2 if model == self._model else 1
            for attempt in range(attempts):
                try:
                    # A busy model can hang for minutes (Bill_1 took 479 s in
                    # the first live run): give up on this attempt and move on.
                    text = await asyncio.wait_for(
                        asyncio.to_thread(self._call, model, image_bytes, mime_type),
                        timeout=settings.GEMINI_BILL_TIMEOUT_SECONDS,
                    )
                    return text, model
                except Exception as e:
                    timed_out = isinstance(e, asyncio.TimeoutError)
                    if timed_out:
                        e = BillReadingFailed(
                            f"504 no answer within {settings.GEMINI_BILL_TIMEOUT_SECONDS} s")
                    last = e
                    code = _error_code(e)
                    logger.warning("Bill reading via %s failed (attempt %d): %s",
                                   model, attempt + 1, str(e)[:300])
                    if timed_out:
                        # A model that hangs once usually hangs again (live
                        # test, 2026-12-08): go straight to the fallback.
                        break
                    if code in (404,) and model != models[-1]:
                        # Model retired for this key: try the fallback.
                        break
                    if code not in RETRYABLE_CODES and "MAX_TOKENS" not in str(e):
                        raise
                    if attempt < attempts - 1 and self._retry_delay:
                        await asyncio.sleep(self._retry_delay * (attempt + 1))
        raise last if last else BillReadingFailed("no model answered")

    async def extract(self, image_bytes: bytes, mime_type: str) -> BillExtractionResponse:
        if not self.configured:
            raise BillReadingNotConfigured()
        bill_id = bill_id_for(image_bytes)
        if self._client is not None:
            try:
                text, used = await self._read_with_retries(image_bytes, mime_type)
                raw = json.loads(_strip_fences(text))
                if not isinstance(raw, dict):
                    raise ValueError("model reply is not a JSON object")
                return build_response(raw, bill_id, used)
            except Exception as e:
                if self._claude is None:
                    if isinstance(e, BillReadingFailed):
                        raise
                    logger.warning("Bill reading failed: %s", e)
                    raise BillReadingFailed(str(e)) from e
                logger.warning("Gemini could not read the bill (%s); trying Claude",
                               str(e)[:200])
        raw = await self._read_with_claude(image_bytes, mime_type)
        return build_response(raw, bill_id, f"claude:{settings.CLAUDE_BILL_MODEL}")
