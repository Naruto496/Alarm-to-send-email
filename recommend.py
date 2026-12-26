"""Compare Resume.pdf with scraped data in data/ using Gemini and write result.csv.

Usage:
    python recommend.py                 # uses all *.md files in data/
    python recommend.py data/jobs.md    # uses one scraped file

Set GEMINI_API_KEY in .env (or the environment). Optional: GEMINI_MODEL.
"""

import argparse
import base64
import csv
import json
import os
import re
import sys
import urllib.error
import urllib.request
import zlib
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
RESUME_PATH = BASE_DIR / "Resume.pdf"
RESULT_PATH = BASE_DIR / "result.csv"
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
CSV_COLUMNS = [
    "rank",
    "email",
    "job_title",
    "company",
    "location",
    "source_file",
    "match_score",
    "why_it_matches",
    "gaps_or_missing_skills",
]
JOB_EMAILS = {
    1: "narutohinataboruto496@gmail.com",
    2: "chandravanshiaakash548@gmail.com",
    3: "aakashchandravanshi909@gmail.com",
}


def load_gemini_key() -> str:
    """Read GEMINI_API_KEY from the environment or .env next to this script."""
    for name, value in os.environ.items():
        if name.lower() == "gemini_api_key" and value.strip():
            return value.strip()

    env_file = BASE_DIR / ".env"
    if env_file.is_file():
        for line in env_file.read_text(encoding="utf-8-sig").splitlines():
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            if line.startswith("export "):
                line = line[len("export "):].strip()
            name, sep, value = line.partition("=")
            if sep and name.strip().lower() == "gemini_api_key":
                return value.strip().strip('"').strip("'")

    raise RuntimeError(f"GEMINI_API_KEY is not set. Add it to {env_file}.")


def unescape_pdf_text(text: str) -> str:
    """Unescape PDF literal string escapes."""
    out = []
    i = 0
    while i < len(text):
        ch = text[i]
        if ch == "\\" and i + 1 < len(text):
            nxt = text[i + 1]
            if nxt.isdigit():
                oct_digits = ""
                j = i + 1
                while j < len(text) and len(oct_digits) < 3 and text[j] in "01234567":
                    oct_digits += text[j]
                    j += 1
                code = int(oct_digits, 8)
                out.append("-" if code == 0o177 else chr(code))
                i = j
                continue
            out.append({"n": "\n", "r": "\r", "t": "\t"}.get(nxt, nxt))
            i += 2
        else:
            out.append(ch)
            i += 1
    return "".join(out)


def decode_pdf_stream(raw: bytes) -> str | None:
    """Decode Flate/ASCII85 PDF content streams (ReportLab and similar)."""
    for decoder in (
        lambda b: zlib.decompress(base64.a85decode(b, adobe=True)),
        zlib.decompress,
        lambda b: b,
    ):
        try:
            return decoder(raw.strip(b"\r\n")).decode("latin-1")
        except Exception:
            continue
    return None


def extract_pdf_text(path: Path) -> str:
    """Extract text from a PDF using the stdlib, with optional pypdf fallback."""
    raw = path.read_bytes()
    text_parts = []
    for stream in re.findall(rb"stream\r?\n(.*?)endstream", raw, re.S):
        decoded = decode_pdf_stream(stream)
        if not decoded:
            continue
        for block in re.findall(r"BT(.*?)ET", decoded, re.S):
            strings = re.findall(r"\(((?:\\.|[^\\()])*)\)\s*Tj", block)
            if not strings:
                # TJ arrays contain multiple strings that form one line.
                for array in re.findall(r"\[(.*?)\]\s*TJ", block, re.S):
                    strings.extend(re.findall(r"\(((?:\\.|[^\\()])*)\)", array))
            line = " ".join(unescape_pdf_text(s) for s in strings).strip()
            if line:
                text_parts.append(line)
    text = "\n".join(text_parts)

    if len(text) < 50:
        try:
            from pypdf import PdfReader

            text = "\n".join(page.extract_text() or "" for page in PdfReader(str(path)).pages)
        except ImportError:
            pass
    return text.strip()


def build_prompt(resume_text: str, scraped_docs: dict[str, str]) -> str:
    sections = []
    for name, content in scraped_docs.items():
        sections.append(f"=== SCRAPED FILE: {name} ===\n{content[:40000]}")
    scraped = "\n\n".join(sections)

    return f"""You are a career advisor. Compare the candidate's resume below with the scraped web data
and recommend the TOP 3 job postings that best align with the resume.

Rules:
- Only use job postings that actually appear in the scraped data. Ignore non-job pages
  (homepages, documentation, login pages, news, etc.).
- Rank by fit with the resume's skills, role target, education, and interests.
- Be honest about missing skills or placeholders in the resume; do not invent jobs or
  claim experience that is not in the resume.
- If fewer than 3 job postings exist in the scraped data, return only the ones that do
  exist, with a short note in "gaps_or_missing_skills" explaining the shortage.
- "match_score" must be an integer from 0 to 100.
- "source_file" must be the exact filename from the scraped file header above.
- Respond with ONLY a JSON array of up to 3 objects, each with exactly these keys:
  rank, job_title, company, location, source_file, match_score, why_it_matches, gaps_or_missing_skills

=== CANDIDATE RESUME ===
{resume_text[:25000]}

=== SCRAPED DATA ===
{scraped[:120000]}
"""


def gemini_json(prompt: str, api_key: str, model: str) -> list[dict]:
    """Ask Gemini for a JSON array of recommendations."""
    url = GEMINI_URL.format(model=model)
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.2,
            "responseMimeType": "application/json",
        },
    }
    request = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "x-goog-api-key": api_key,
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        try:
            message = json.loads(detail).get("error", {}).get("message") or detail
        except json.JSONDecodeError:
            message = detail
        raise RuntimeError(f"Gemini API returned HTTP {exc.code}: {message}") from exc

    parts = body.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    raw_text = "".join(part.get("text", "") for part in parts).strip()
    raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text)
    parsed = json.loads(raw_text)
    if isinstance(parsed, dict):
        for value in parsed.values():
            if isinstance(value, list):
                parsed = value
                break
    if not isinstance(parsed, list):
        raise RuntimeError("Gemini did not return a JSON list of recommendations")
    return parsed[:3]


def main() -> int:
    parser = argparse.ArgumentParser(description="Match Resume.pdf against scraped data with Gemini.")
    parser.add_argument("files", nargs="*", help="Specific scraped .md file(s); defaults to all in data/")
    args = parser.parse_args()

    if not RESUME_PATH.is_file():
        print(f"Error: resume not found at {RESUME_PATH}", file=sys.stderr)
        return 1

    files = [Path(f).resolve() for f in args.files] if args.files else sorted(DATA_DIR.glob("*.md"))
    files = [f for f in files if f.is_file()]
    if not files:
        print(f"Error: no scraped .md files found in {DATA_DIR}", file=sys.stderr)
        return 1

    resume_text = extract_pdf_text(RESUME_PATH)
    if not resume_text:
        print(f"Error: could not extract text from {RESUME_PATH}", file=sys.stderr)
        return 1

    scraped_docs = {f.name: f.read_text(encoding="utf-8", errors="replace") for f in files}

    try:
        api_key = load_gemini_key()
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    model = os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_MODEL
    print(f"Comparing {RESUME_PATH.name} with {len(files)} scraped file(s) using {model}...")

    try:
        recommendations = gemini_json(build_prompt(resume_text, scraped_docs), api_key, model)
    except (RuntimeError, json.JSONDecodeError, urllib.error.URLError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    with RESULT_PATH.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS, extrasaction="ignore")
        writer.writeheader()
        for index, item in enumerate(recommendations, start=1):
            rank = item.get("rank", index)
            row = {key: item.get(key, "") for key in CSV_COLUMNS}
            row["rank"] = rank
            row["email"] = JOB_EMAILS.get(rank, JOB_EMAILS.get(index, ""))
            writer.writerow(row)

    print(f"Saved {len(recommendations)} recommendation(s) to {RESULT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
