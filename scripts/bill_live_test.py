"""Live test of Scan a Bill against the real Gemini API.

Runs the same code the endpoint uses (GeminiBillExtractor) on real bill
photos and writes what came back, so it can be compared with the bills.

    cd backend
    venv\\Scripts\\python.exe scripts\\bill_live_test.py <photo folder> <output folder>

- Reads GEMINI_API_KEY from backend/.env (never printed).
- If GEMINI_BILL_MODEL is empty, lists the Flash models this key can use,
  picks the newest stable one and saves it to backend/.env.
- Writes <output>/models.txt, <output>/results.json and prints a summary.
- Bill photos belong to real farmers: keep them out of git.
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


def _version(name: str):
    m = re.search(r"gemini-(\d+(?:\.\d+)?)-flash", name)
    return float(m.group(1)) if m else -1.0


def pick_model(client, out: Path) -> str:
    names = []
    for m in client.models.list():
        actions = getattr(m, "supported_actions", None) or []
        if "generateContent" in actions:
            names.append(m.name.replace("models/", ""))
    out.joinpath("models.txt").write_text("\n".join(sorted(names)), encoding="utf-8")
    stable = [n for n in names if re.fullmatch(r"gemini-\d+(\.\d+)?-flash", n)]
    pool = stable or [n for n in names if "flash" in n and "lite" not in n and "image" not in n
                      and "tts" not in n and "audio" not in n and "live" not in n]
    if not pool:
        raise SystemExit("No Gemini Flash model available for this key (see models.txt)")
    return max(pool, key=_version)


def save_model_choice(model: str):
    env = BACKEND / ".env"
    text = env.read_text(encoding="utf-8") if env.exists() else ""
    if re.search(r"^GEMINI_BILL_MODEL=.*$", text, re.M):
        text = re.sub(r"^GEMINI_BILL_MODEL=.*$", f"GEMINI_BILL_MODEL={model}", text, flags=re.M)
    else:
        text = text.rstrip("\n") + f"\nGEMINI_BILL_MODEL={model}\n"
    env.write_text(text, encoding="utf-8")


async def main():
    if len(sys.argv) != 3:
        raise SystemExit(__doc__)
    photos, out = Path(sys.argv[1]), Path(sys.argv[2])
    out.mkdir(parents=True, exist_ok=True)
    if not settings.GEMINI_API_KEY:
        raise SystemExit("GEMINI_API_KEY is empty in backend/.env")

    from google import genai
    from app.services.bill_service import GeminiBillExtractor

    client = genai.Client(api_key=settings.GEMINI_API_KEY)
    model = settings.GEMINI_BILL_MODEL
    if not model:
        model = pick_model(client, out)
        save_model_choice(model)
        print(f"Picked model {model} (saved to backend/.env)")
    else:
        print(f"Using GEMINI_BILL_MODEL={model}")

    extractor = GeminiBillExtractor(client=client, model=model)
    results = []
    for p in sorted(photos.iterdir()):
        mime = mimetypes.guess_type(p.name)[0]
        if not mime or not mime.startswith("image/"):
            continue
        started = time.time()
        try:
            r = await extractor.extract(p.read_bytes(), mime)
            row = {"file": p.name, "seconds": round(time.time() - started, 1),
                   **r.model_dump(by_alias=True, mode="json")}
        except Exception as e:
            row = {"file": p.name, "error": f"{type(e).__name__}: {str(e)[:500]}"}
        results.append(row)
        if "error" in row:
            print(f"{p.name}: FAILED {row['error']}")
            continue
        print(f"\n{p.name}: status={row['status']} total={row['billTotal']} "
              f"shop={row['shopName']} ({row['seconds']} s)")
        for i in row["items"]:
            print(f"  - {i['category']!s:10} {i['lineAmount']!s:>8}  {i['productName']}  "
                  f"[amount {i['amountConfidence']}, category {i['categoryConfidence']}, "
                  f"inferred {i['inferredFields']}]")
        for n in row["fieldsNeedingReview"]:
            print(f"  ! {n}")
    out.joinpath("results.json").write_text(
        json.dumps(results, indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"\nSaved {out / 'results.json'}")


if __name__ == "__main__":
    asyncio.run(main())
