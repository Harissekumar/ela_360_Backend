"""Tests for Scan a Bill extraction (POST /api/v1/bills/extract).

Gemini is replaced by a stub client: these tests check our own rules
(prompt and schema taken from ai_pipeline_docs, mapping, status, error
codes, no fake fallback), not the model.

The two fixtures are the REAL extractions of Bill_1.jpeg and Bill_2.jpeg
recorded in ai_pipeline_docs/real_bills_results.json (commit 253f50c).
"""
import asyncio
import copy
import json
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.main import app
from app.routers.bills import get_bill_extractor
from app.services import bill_service
from app.services.bill_service import (
    GEMINI_RESPONSE_SCHEMA,
    PIPELINE_SYSTEM_PROMPT,
    PIPELINE_TOOL,
    RESPONSE_SCHEMA,
    SYSTEM_PROMPT,
    GeminiBillExtractor,
    bill_id_for,
    build_response,
)

JPEG = b"\xff\xd8\xff\xe0" + b"\x00" * 64

# ai_pipeline_docs/real_bills_results.json -> Bill_1.jpeg "extraction"
BILL_1 = {
    "billType": "expense",
    "billDate": "03-Sep-2026",
    "shopName": "Palakandam Agrochemicals & Equipments",
    "entries": [
        {"category": "fertilizer", "productNote": "Ridomil Gold 1 KG (x3)", "amount": 4800.0,
         "amount_confidence": "high", "category_confidence": "high",
         "fertilizerMethod": "other", "inferred_fields": ["fertilizerMethod"]},
        {"category": "spraying", "productNote": "Bluecopper 500GM (x5)", "amount": 3100.0,
         "amount_confidence": "high", "category_confidence": "high",
         "spraySubType": "fungicide", "targetIssue": None, "inferred_fields": ["spraySubType"]},
        {"category": "spraying", "productNote": "Trigger Pro 1LTR (x2)", "amount": 780.0,
         "amount_confidence": "high", "category_confidence": "high",
         "spraySubType": "pesticide", "targetIssue": None, "inferred_fields": ["spraySubType"]},
    ],
}

# ai_pipeline_docs/real_bills_results.json -> Bill_2.jpeg "extraction"
BILL_2 = {
    "billType": "expense",
    "billDate": "25-Sep-2026",
    "shopName": "PALAKANDAM AGROCHEMICALS & EQUIPMENTS",
    "entries": [
        {"category": "fertilizer", "productNote": "NPK 25:25:25 ECO SPEED 20 KG", "amount": 6000.0,
         "amount_confidence": "high", "category_confidence": "high",
         "fertilizerMethod": "soilApplied", "inferred_fields": ["fertilizerMethod"]},
        {"category": "spraying", "productNote": "CALYXT 500 GM", "amount": 2600.0,
         "amount_confidence": "high", "category_confidence": "high",
         "spraySubType": "fungicide", "targetIssue": None, "inferred_fields": ["spraySubType"]},
        {"category": "other", "productNote": "VISHAL 1 LTR", "amount": 1050.0,
         "amount_confidence": "high", "category_confidence": "low",
         "note": "Product name unclear -- appears to be an agro-chemical but category undetermined without more information",
         "inferred_fields": ["category"]},
    ],
    "fields_needing_review": [
        "GST charges included in totals; bill total 9650.00 matches sum of item totals with GST added"
    ],
}


class _Reply:
    def __init__(self, text):
        self.text = text


class _Models:
    """Answers with `text`, or raises `error`; `script` (a list) overrides
    both, one item per call: an Exception is raised, a str is returned."""

    def __init__(self, text=None, error=None, script=None):
        self._text, self._error, self._script = text, error, list(script or [])
        self.calls = []

    def generate_content(self, **kwargs):
        self.calls.append(kwargs)
        if self._script:
            step = self._script.pop(0)
            if isinstance(step, Exception):
                raise step
            return _Reply(step)
        if self._error:
            raise self._error
        return _Reply(self._text)


class _ApiError(Exception):
    def __init__(self, code, message="busy"):
        super().__init__(f"{code} {message}")
        self.code = code


class _StubClient:
    def __init__(self, text=None, error=None, script=None):
        self.models = _Models(text, error, script)


def _client_with(extractor):
    app.dependency_overrides[get_bill_extractor] = lambda: extractor
    return TestClient(app)


@pytest.fixture(autouse=True)
def _reset_overrides():
    yield
    app.dependency_overrides.clear()


def _post(client, data=JPEG, content_type="image/jpeg"):
    return client.post(
        "/api/v1/bills/extract",
        files={"image": ("bill.jpg", data, content_type)},
        headers={"Authorization": "Bearer test_token_farmer"},
    )


# ── The pipeline files are used as tested ──────────────────────────────

def test_prompt_is_the_tested_bill_prompt_plus_form_fields():
    assert SYSTEM_PROMPT.startswith(PIPELINE_SYSTEM_PROMPT.rstrip())
    for rule in ("ONE ENTRY PER CATEGORY", "PRODUCT'S PURPOSE", "inferred_fields",
                 "spraySubType", "fields_needing_review", "ENGLISH"):
        assert rule in PIPELINE_SYSTEM_PROMPT


def test_schema_keeps_every_pipeline_field():
    src = PIPELINE_TOOL["input_schema"]
    assert PIPELINE_TOOL["name"] == "extract_farm_bill"
    assert set(src["properties"]) <= set(RESPONSE_SCHEMA["properties"])
    src_item = src["properties"]["entries"]["items"]
    item = RESPONSE_SCHEMA["properties"]["entries"]["items"]
    assert set(src_item["properties"]) <= set(item["properties"])
    assert item["required"] == src_item["required"]
    product = item["properties"]["products"]["items"]["properties"]
    for extra in ("productName", "packSize", "brand", "productType", "hsnCode",
                  "quantity", "unit", "rate", "grossAmount", "gstPercent", "lineTotal"):
        assert extra in product
    for extra in ("shopAddress", "billNumber", "billTotal", "linesTotal",
                  "discount", "roundOff", "gstTotal"):
        assert extra in RESPONSE_SCHEMA["properties"]


def test_gemini_schema_is_accepted_by_the_sdk():
    from google.genai import types

    cfg = types.GenerateContentConfig(
        response_mime_type="application/json", response_schema=GEMINI_RESPONSE_SCHEMA)
    assert cfg.response_schema is not None
    entries = GEMINI_RESPONSE_SCHEMA["properties"]["entries"]
    assert entries["type"] == "ARRAY"
    cat = entries["items"]["properties"]["category"]
    assert cat["nullable"] is True and None not in cat["enum"]


def test_pipeline_files_match_the_branch_if_git_is_available():
    root = Path(__file__).resolve().parents[2]
    try:
        src = subprocess.run(
            ["git", "show", "253f50c:ai_pipeline_docs/extraction_schema.json"],
            cwd=root, capture_output=True, check=True).stdout
    except Exception:
        pytest.skip("git history not available here")
    assert json.loads(src) == PIPELINE_TOOL


# ── Mapping the real Bill_1 / Bill_2 extractions ───────────────────────

def test_bill_1_maps_spraying_subtypes_and_keeps_inferred_fields():
    r = build_response(copy.deepcopy(BILL_1), "bill:1", "m")
    assert [i.category.value for i in r.items] == ["fertilizer", "fungicide", "pesticide"]
    assert [i.line_amount for i in r.items] == [4800, 3100, 780]
    assert r.items[1].pipeline_category == "spraying"
    assert r.items[1].spray_sub_type == "fungicide"
    assert r.items[0].inferred_fields == ["fertilizerMethod"]
    assert r.items[0].product_name == "Ridomil Gold 1 KG (x3)"  # productNote fallback
    assert r.bill_date == "2026-09-03"
    assert r.bill_date_as_written == "03-Sep-2026"
    # The old Claude output had no billTotal: never invented, farmer checks.
    assert r.bill_total is None
    assert r.status.value == "incomplete"


def test_bill_2_low_confidence_category_needs_review():
    raw = copy.deepcopy(BILL_2)
    raw["billTotal"] = 9650
    r = build_response(raw, "bill:2", "m")
    assert [i.category.value for i in r.items] == ["fertilizer", "fungicide", "other"]
    assert r.items[2].category_confidence == "low"
    assert r.items[2].note.startswith("Product name unclear")
    assert r.fields_needing_review[0].startswith("GST charges")
    assert r.status.value == "incomplete"  # because of the low-confidence line


def test_amounts_not_adding_up_are_flagged_in_code():
    raw = copy.deepcopy(BILL_1)
    raw["billTotal"] = 9000  # entries add up to 8680
    r = build_response(raw, "bill:1", "m")
    assert any("8680" in n and "9000" in n for n in r.fields_needing_review)


def test_clean_bill_is_success():
    raw = copy.deepcopy(BILL_1)
    raw["billTotal"] = 8680
    r = build_response(raw, "bill:1", "m")
    assert r.status.value == "success"
    assert r.fields_needing_review == []


def test_spraying_without_subtype_is_left_for_the_farmer():
    raw = {"billType": "expense", "billTotal": 500, "entries": [
        {"category": "spraying", "productNote": "Marundhu", "amount": 500,
         "amount_confidence": "high", "category_confidence": "medium", "inferred_fields": []}]}
    r = build_response(raw, "bill:x", "m")
    assert r.items[0].category is None
    assert r.status.value == "incomplete"


def test_revenue_bill_is_not_taken_as_an_expense():
    raw = {"billType": "revenue", "billTotal": 30000, "entries": [
        {"category": None, "productNote": "Cardamom 10 kg", "amount": 30000,
         "amount_confidence": "high", "category_confidence": "n/a", "inferred_fields": []}]}
    r = build_response(raw, "bill:x", "m")
    assert r.status.value == "incomplete"
    assert any("sale bill" in n for n in r.fields_needing_review)


def test_no_entries_is_failed():
    assert build_response({"billType": "expense", "entries": []}, "bill:x", "m").status.value == "failed"


def test_text_numbers_are_not_trusted():
    raw = {"billType": "expense", "billTotal": "500", "entries": [
        {"category": "fertilizer", "productNote": "Urea", "amount": "500",
         "amount_confidence": "high", "category_confidence": "high", "inferred_fields": []}]}
    r = build_response(raw, "bill:x", "m")
    assert r.items[0].line_amount is None and r.bill_total is None
    assert r.status.value == "incomplete"


# ── HTTP endpoint ──────────────────────────────────────────────────────

def test_endpoint_sends_the_pipeline_prompt_and_schema():
    raw = copy.deepcopy(BILL_2)
    raw.update(billTotal=9650, shopAddress="Kumily, Idukki")
    raw["entries"][0].update(productName="NPK 25:25:25", brand="Eco Speed",
                             specifications="20 kg bag", quantity=1, unit="bag")
    stub = _StubClient(json.dumps(raw))
    client = _client_with(GeminiBillExtractor(claude=False, client=stub, model="test-model"))
    res = _post(client)
    assert res.status_code == 200
    body = res.json()
    assert body["billId"] == bill_id_for(JPEG)
    assert body["shopAddress"] == "Kumily, Idukki"
    assert body["items"][0]["brand"] == "Eco Speed"
    assert body["items"][0]["lineAmount"] == 6000
    assert body["items"][0]["inferredFields"] == ["fertilizerMethod"]
    assert body["items"][2]["categoryConfidence"] == "low"
    call = stub.models.calls[0]
    assert call["model"] == "test-model"
    assert call["contents"][1] == "Extract this bill."
    assert call["config"]["system_instruction"] == SYSTEM_PROMPT
    assert call["config"]["response_schema"] == GEMINI_RESPONSE_SCHEMA
    assert call["config"]["temperature"] == 0


def test_same_photo_gets_same_bill_id():
    assert bill_id_for(JPEG) == bill_id_for(JPEG)
    assert bill_id_for(JPEG) != bill_id_for(JPEG + b"x")


def test_fenced_json_reply_is_accepted():
    stub = _StubClient("```json\n" + json.dumps(BILL_1) + "\n```")
    client = _client_with(GeminiBillExtractor(claude=False, client=stub, model="m"))
    assert _post(client).status_code == 200


def test_no_api_key_answers_503_and_never_fakes_a_result(monkeypatch):
    monkeypatch.setattr(bill_service.settings, "GEMINI_API_KEY", None)
    client = _client_with(GeminiBillExtractor(claude=False))
    res = _post(client)
    assert res.status_code == 503
    assert res.json()["detail"]["code"] == "bill_reading_not_configured"


def test_model_error_answers_502():
    stub = _StubClient(error=RuntimeError("quota"))
    client = _client_with(GeminiBillExtractor(claude=False, client=stub, model="m"))
    res = _post(client)
    assert res.status_code == 502
    assert res.json()["detail"]["code"] == "bill_reading_failed"


def test_non_json_reply_answers_502():
    stub = _StubClient("I could not read it")
    client = _client_with(GeminiBillExtractor(claude=False, client=stub, model="m"))
    assert _post(client).status_code == 502


def test_empty_upload_is_rejected():
    client = _client_with(GeminiBillExtractor(claude=False, client=_StubClient("{}"), model="m"))
    assert _post(client, data=b"").status_code == 400


def test_non_image_upload_is_rejected():
    client = _client_with(GeminiBillExtractor(claude=False, client=_StubClient("{}"), model="m"))
    assert _post(client, data=b"%PDF-1.4", content_type="application/pdf").status_code == 415


def test_octet_stream_jpeg_is_recognised():
    stub = _StubClient(json.dumps(BILL_1))
    client = _client_with(GeminiBillExtractor(claude=False, client=stub, model="m"))
    assert _post(client, content_type="application/octet-stream").status_code == 200


# ── Lessons from the first live run (2026-12-08) ───────────────────────

def _extractor(stub):
    return GeminiBillExtractor(claude=False, client=stub, model="gemini-3.8-flash",
                               fallback_model="gemini-2.5-flash", retry_delay=0)


def _run(coro):
    import asyncio
    return asyncio.run(coro)


def test_busy_model_is_retried():
    stub = _StubClient(script=[_ApiError(503), json.dumps(BILL_1)])
    r = _run(_extractor(stub).extract(JPEG, "image/jpeg"))
    assert len(stub.models.calls) == 2
    assert r.model == "gemini-3.8-flash"


def test_still_busy_falls_back_to_the_second_model():
    stub = _StubClient(script=[_ApiError(503)] * 2 + [json.dumps(BILL_1)])
    r = _run(_extractor(stub).extract(JPEG, "image/jpeg"))
    assert [c["model"] for c in stub.models.calls] == ["gemini-3.8-flash"] * 2 + ["gemini-2.5-flash"]
    assert r.model == "gemini-2.5-flash"


def test_everything_busy_is_a_clean_failure():
    stub = _StubClient(script=[_ApiError(503)] * 3)
    with pytest.raises(bill_service.BillReadingFailed):
        _run(_extractor(stub).extract(JPEG, "image/jpeg"))


def test_bad_request_is_not_retried():
    stub = _StubClient(script=[_ApiError(400, "bad")])
    with pytest.raises(bill_service.BillReadingFailed):
        _run(_extractor(stub).extract(JPEG, "image/jpeg"))
    assert len(stub.models.calls) == 1


def test_thinking_is_kept_small_and_output_room_is_large():
    from app.services.bill_service import _thinking_config
    assert _thinking_config("gemini-3.8-flash") == {"thinking_level": "LOW"}
    assert _thinking_config("gemini-2.5-flash") == {"thinking_budget": 0}
    stub = _StubClient(json.dumps(BILL_1))
    _run(_extractor(stub).extract(JPEG, "image/jpeg"))
    cfg = stub.models.calls[0]["config"]
    assert cfg["max_output_tokens"] >= 8192
    assert cfg["thinking_config"] == {"thinking_level": "LOW"}


def test_cut_off_answer_is_retried_then_fails_cleanly():
    class _Cand:
        finish_reason = "FinishReason.MAX_TOKENS"

    class _CutReply:
        text = '{"billType": "expense", "entries": [{"productNote": "Ridom'
        candidates = [_Cand()]

    class _Cut:
        def __init__(self):
            self.calls = []

        def generate_content(self, **kw):
            self.calls.append(kw)
            return _CutReply()

    stub = _StubClient()
    stub.models = _Cut()
    with pytest.raises(bill_service.BillReadingFailed):
        _run(_extractor(stub).extract(JPEG, "image/jpeg"))
    assert len(stub.models.calls) == 3  # 2 on the main model, 1 on the fallback


def test_slow_answer_moves_on(monkeypatch):
    import time
    monkeypatch.setattr(bill_service.settings, "GEMINI_BILL_TIMEOUT_SECONDS", 0.2)

    class _Slow:
        def __init__(self):
            self.calls = []

        def generate_content(self, **kw):
            self.calls.append(kw["model"])
            if kw["model"] == "gemini-3.8-flash":
                time.sleep(0.5)
            return _Reply(json.dumps(BILL_1))

    stub = _StubClient()
    stub.models = _Slow()
    r = _run(_extractor(stub).extract(JPEG, "image/jpeg"))
    assert r.model == "gemini-2.5-flash"
    assert stub.models.calls == ["gemini-3.8-flash", "gemini-2.5-flash"]


def test_retired_model_goes_to_the_fallback():
    stub = _StubClient(script=[_ApiError(404, "no longer available"), json.dumps(BILL_1)])
    r = _run(_extractor(stub).extract(JPEG, "image/jpeg"))
    assert [c["model"] for c in stub.models.calls] == ["gemini-3.8-flash", "gemini-2.5-flash"]
    assert r.model == "gemini-2.5-flash"


def test_default_fallback_is_a_current_model():
    from app.config import Settings
    assert Settings.model_fields["GEMINI_BILL_FALLBACK_MODEL"].default == "gemini-3.5-flash-lite"


# ── v2 (Dec 8): one item per printed line, invoice fields, discounts ───
# Ground truth typed from the two Palakandam invoices tested on Dec 8.

def _p(name, pack, hsn, qty, rate, gross, gst, total, **kw):
    return dict(productName=name, packSize=pack, hsnCode=hsn, quantity=qty, rate=rate,
                grossAmount=gross, gstPercent=gst, lineTotal=total, **kw)


def _entry(category, products, sub=None, inferred=()):
    e = {"category": category, "amount": round(sum(p["lineTotal"] for p in products), 2),
         "amount_confidence": "high", "category_confidence": "high",
         "inferred_fields": list(inferred), "products": products}
    if sub:
        e["spraySubType"] = sub
    return e


PAC_2543 = {  # 17-Oct-2026, Bill Amount 23300.00, round off -0.01
    "billType": "expense", "billNumber": "PAC/2543", "billDate": "17-Oct-2026",
    "shopName": "PALAKANDAM AGROCHEMICALS & EQUIPMENTS",
    "linesTotal": 23300.01, "billTotal": 23300.00, "roundOff": -0.01, "gstTotal": 1109.52,
    "entries": [_entry("fertilizer", [
        _p("MICRO FAT", "25 KG", "280300", 3, 1523.81, 4571.4285, 5, 4800.00),
        _p("TEKON", "2 KG", "31010099", 20, 619.05, 12380.952, 5, 13000.00),
        _p("MAGAR SAKTHI", "5 KG", "310100", 10, 523.81, 5238.095, 5, 5500.01),
    ])],
}

PAC_2430 = {  # 08-Oct-2026, items 3365.00, Bill Amount 3300.00
    "billType": "expense", "billNumber": "PAC/2430", "billDate": "08-Oct-2026",
    "shopName": "PALAKANDAM AGROCHEMICALS & EQUIPMENTS",
    "linesTotal": 3365.00, "billTotal": 3300.00, "roundOff": 0.0, "gstTotal": 311.32,
    "entries": [
        _entry("spraying", [_p("MINECTO XTRA", "20 ML", "38089199", 2, 440.68, 881.356, 18, 1040.00)],
               sub="pesticide", inferred=["spraySubType"]),
        _entry("spraying", [_p("PRIMA", "100 GM", "38089199", 2, 169.49, 338.983, 18, 400.00)],
               sub="fungicide", inferred=["spraySubType"]),
        _entry("fertilizer", [
            _p("12.11.18 YARAMILA COMPLEX", None, "31052000", 8, 114.29, 914.2856, 5, 960.00,
               brand="YaraMila"),
            _p("PG VITA", "1 LTR", "3105", 1, 609.52, 609.5238, 5, 640.00),
            _p("00.00.50 SOP ICL", None, "31043000", 2.5, 123.81, 309.5238, 5, 325.00),
        ]),
    ],
}


def test_every_printed_line_keeps_its_own_details():
    r = build_response(copy.deepcopy(PAC_2543), "bill:3", "m")
    assert [i.product_name for i in r.items] == ["MICRO FAT", "TEKON", "MAGAR SAKTHI"]
    assert [i.pack_size for i in r.items] == ["25 KG", "2 KG", "5 KG"]
    assert [i.quantity for i in r.items] == [3, 20, 10]
    assert [i.unit for i in r.items] == [None, None, None]  # nothing invented
    assert r.items[1].hsn_code == "31010099" and r.items[1].gst_percent == 5
    assert r.bill_number == "PAC/2543" and r.bill_date == "2026-10-17"
    assert r.bill_total == 23300 and r.round_off == -0.01


def test_round_off_is_not_a_discount():
    r = build_response(copy.deepcopy(PAC_2543), "bill:3", "m")
    assert [i.paid_amount for i in r.items] == [4800.00, 13000.00, 5500.01]
    assert not any("less than the items" in n for n in r.fields_needing_review)


def test_unitemised_discount_is_shared_so_saved_expenses_match_the_bill():
    r = build_response(copy.deepcopy(PAC_2430), "bill:4", "m")
    assert [i.category.value for i in r.items] == [
        "pesticide", "fungicide", "fertilizer", "fertilizer", "fertilizer"]
    assert [i.line_amount for i in r.items] == [1040, 400, 960, 640, 325]
    paid = [i.paid_amount for i in r.items]
    assert round(sum(paid), 2) == 3300.00          # what the farmer paid
    assert paid[0] == round(1040 * 3300 / 3365, 2)  # 1019.91
    assert any("65" in n and "shared" in n for n in r.fields_needing_review)


def test_discount_note_is_shown_once():
    raw = copy.deepcopy(PAC_2430)
    raw["fields_needing_review"] = [
        "Bill amount 3300.00 is 65.00 less than the item total 3365.00: discount not itemised"]
    r = build_response(raw, "bill:4", "m")
    assert len([n for n in r.fields_needing_review if "65" in n]) == 1


def test_v1_answers_without_product_lines_still_work():
    r = build_response(copy.deepcopy(BILL_2), "bill:2", "m")
    assert len(r.items) == 3 and r.items[0].paid_amount == 6000


# ── Claude fallback (Dec 8): Gemini busy → Claude reads the bill ─────────

class _BusyGemini:
    """A Gemini client whose every call fails with 503."""
    class models:
        @staticmethod
        def generate_content(**_):
            e = RuntimeError("503 UNAVAILABLE high demand")
            e.code = 503
            raise e


def test_claude_reads_the_bill_when_gemini_is_busy():
    calls = []

    def fake_claude(image_bytes, mime_type):
        calls.append(mime_type)
        return copy.deepcopy(PAC_2430)

    ex = GeminiBillExtractor(client=_BusyGemini(), model="g-main", fallback_model="",
                             retry_delay=0, claude=fake_claude)
    r = asyncio.run(ex.extract(b"photo", "image/jpeg"))
    assert calls == ["image/jpeg"]
    assert r.model.startswith("claude:")
    assert r.bill_total == 3300 and len(r.items) == 5
    assert round(sum(i.paid_amount for i in r.items), 2) == 3300


def test_claude_alone_is_enough_to_be_configured():
    ex = GeminiBillExtractor(client=None, claude=lambda b, m: copy.deepcopy(PAC_2543))
    ex._client = None
    assert ex.configured
    r = asyncio.run(ex.extract(b"photo", "image/jpeg"))
    assert r.bill_number == "PAC/2543"


def test_when_claude_also_fails_the_app_gets_a_clear_error():
    def broken(b, m):
        raise bill_service.BillReadingFailed("Claude HTTP 401: invalid x-api-key")

    ex = GeminiBillExtractor(client=_BusyGemini(), model="g", fallback_model="",
                             retry_delay=0, claude=broken)
    with pytest.raises(bill_service.BillReadingFailed):
        asyncio.run(ex.extract(b"photo", "image/jpeg"))


def test_claude_request_uses_the_pipeline_tool(monkeypatch):
    import httpx
    from app.services import bill_service as bs
    seen = {}

    class Resp:
        status_code = 200
        text = ""

        def json(self):
            return {"stop_reason": "tool_use", "content": [
                {"type": "tool_use", "name": "extract_farm_bill", "input": {"entries": []}}]}

    def fake_post(url, headers, json, timeout):
        seen.update(url=url, headers=headers, body=json)
        return Resp()

    monkeypatch.setattr(httpx, "post", fake_post)
    out = bs.claude_read_bill(b"\xff\xd8", "image/jpeg", api_key="k", model="claude-test")
    assert out == {"entries": []}
    body = seen["body"]
    assert seen["headers"]["x-api-key"] == "k"
    assert body["tool_choice"] == {"type": "tool", "name": "extract_farm_bill"}
    assert body["tools"][0]["input_schema"] is bs.RESPONSE_SCHEMA
    assert body["messages"][0]["content"][0]["source"]["media_type"] == "image/jpeg"
