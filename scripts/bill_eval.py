"""Scan a Bill accuracy test: runs real bills through the real bill service
with each Gemini model and scores the answers against typed-in correct
answers (expected.json). Use it after every prompt or model change.

    cd backend
    venv\\Scripts\\python.exe -X utf8 scripts\\bill_eval.py <folder> [model ...]

<folder> holds the bill photos and expected.json; results go to
<folder>/eval_results.json and a summary is printed.
Default models: GEMINI_BILL_MODEL, then gemini-3.5-flash, gemini-3.5-flash-lite.
Add `claude` (or `claude:<model>`) to score Claude alone.
Bill photos belong to real farmers: keep the folder out of git.
"""
import asyncio
import json
import mimetypes
import re
import sys
import time
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BACKEND))

from app.config import settings  # noqa: E402


def _norm(s):
    return re.sub(r"[^a-z0-9.]", "", (s or "").lower())


def _match(expected_name, items):
    """The item whose name best contains the expected name."""
    want = _norm(expected_name)
    for i in items:
        if want and want in _norm(i.get("productName")) + _norm(i.get("productNote")):
            return i
    return None


def score(expected: dict, got: dict) -> list:
    """List of (check, ok, detail)."""
    checks = []

    def add(name, ok, detail=""):
        checks.append((name, bool(ok), detail))

    if "billTotal" in expected:
        add("bill total", got.get("billTotal") is not None
            and abs(got["billTotal"] - expected["billTotal"]) < 1,
            f"{got.get('billTotal')} vs {expected['billTotal']}")
    if "billNumber" in expected:
        add("invoice no", _norm(got.get("billNumber")) == _norm(expected["billNumber"]),
            f"{got.get('billNumber')}")
    if "billDate" in expected:
        add("invoice date", got.get("billDate") == expected["billDate"], f"{got.get('billDate')}")
    lines = expected.get("lines")
    if lines:
        items = got.get("items") or []
        add("line count", len(items) == len(lines), f"{len(items)} vs {len(lines)}")
        for line in lines:
            it = _match(line["name"], items)
            tag = line["name"]
            if it is None:
                add(f"{tag}: found", False, "missing")
                continue
            add(f"{tag}: amount", it.get("lineAmount") is not None
                and abs(it["lineAmount"] - line["total"]) < 0.5, f"{it.get('lineAmount')}")
            add(f"{tag}: qty", it.get("quantity") == line["qty"], f"{it.get('quantity')}")
            if line.get("pack"):
                add(f"{tag}: pack size", _norm(it.get("packSize") or it.get("specifications"))
                    == _norm(line["pack"]), f"{it.get('packSize')}")
            if line.get("hsn"):
                add(f"{tag}: HSN", _norm(it.get("hsnCode")) == _norm(line["hsn"]), f"{it.get('hsnCode')}")
            if line.get("category"):
                add(f"{tag}: category", it.get("category") == line["category"], f"{it.get('category')}")
            add(f"{tag}: no invented unit", not it.get("unit") or it["unit"].lower() in
                ("nos", "no", "kg", "kgs", "ltr", "l", "ml", "gm", "g"), f"{it.get('unit')}")
        paid = [i.get("paidAmount") for i in items]
        if all(p is not None for p in paid) and items:
            add("saved total = bill amount", abs(sum(paid) - expected["billTotal"]) < 1,
                f"{round(sum(paid), 2)}")
    return checks


async def main():
    if len(sys.argv) < 2:
        raise SystemExit(__doc__)
    folder = Path(sys.argv[1])
    models = sys.argv[2:] or [m for m in dict.fromkeys(
        [settings.GEMINI_BILL_MODEL, "gemini-3.5-flash", "gemini-3.5-flash-lite"]) if m]
    expected = json.loads((folder / "expected.json").read_text(encoding="utf-8"))
    bills = [k for k in expected if not k.startswith("_") and (folder / "bills" / k).exists()]

    from google import genai
    from app.services.bill_service import GeminiBillExtractor

    client = genai.Client(api_key=settings.GEMINI_API_KEY)
    results, summary = [], {}
    for model in models:
        # No fallback here: each model is scored on its own answers.
        if model.startswith("claude"):
            # "claude" or "claude:<model>": Claude only, no Gemini.
            from app.services.bill_service import claude_read_bill
            name = model.split(":", 1)[1] if ":" in model else None
            ex = GeminiBillExtractor(client=client, model=model, retry_delay=3,
                                     claude=lambda b, m, n=name: claude_read_bill(b, m, model=n))
            ex._client = None
        else:
            ex = GeminiBillExtractor(client=client, model=model, fallback_model="",
                                     retry_delay=3, claude=False)
        ok_total = n_total = 0
        for bill in bills:
            path = folder / "bills" / bill
            started = time.time()
            try:
                r = await ex.extract(path.read_bytes(), mimetypes.guess_type(path.name)[0] or "image/jpeg")
                got = r.model_dump(by_alias=True, mode="json")
                checks = score(expected[bill], got)
                err = None
            except Exception as e:
                got, checks, err = None, [], f"{type(e).__name__}: {str(e)[:300]}"
            secs = round(time.time() - started, 1)
            ok = sum(c[1] for c in checks)
            ok_total += ok
            n_total += len(checks) or 1
            print(f"\n[{model}] {bill}: {ok}/{len(checks)} checks ({secs} s)" + (f"  ERROR {err}" if err else ""))
            for name, passed, detail in checks:
                if not passed:
                    print(f"   x {name}  (got {detail})")
            results.append({"model": model, "bill": bill, "seconds": secs, "error": err,
                            "score": [ok, len(checks)], "checks": checks, "answer": got})
        summary[model] = f"{ok_total}/{n_total}"
    (folder / "eval_results.json").write_text(json.dumps(results, indent=2, ensure_ascii=False),
                                              encoding="utf-8")
    print("\n=== Summary (checks passed) ===")
    for m, s in summary.items():
        print(f"  {m:28} {s}")


if __name__ == "__main__":
    asyncio.run(main())
