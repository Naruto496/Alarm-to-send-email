"""Generate tailored, HR-ready job application emails with Gemini and save to result.csv.

Usage:
    python draft_mails.py              # adds mail_subject, draft_mail, attachment to result.csv
    python draft_mails.py result.csv   # specify a different CSV

Requires GEMINI_API_KEY in .env (shared with recommend.py) and result.csv from recommend.py.
"""

import argparse
import csv
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

import recommend
from pdf_writer import write_pdf

BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
RESULT_PATH = BASE_DIR / "result.csv"
RESUME_NAME = "Resume.pdf"
GEMINI_URL = recommend.GEMINI_URL
DEFAULT_MODEL = recommend.DEFAULT_MODEL
MAIL_COLUMNS = ["mail_subject", "draft_mail", "attachment", "mail_pdf"]


def job_context(source_file: str, job_title: str, company: str) -> str:
    """Pull the exact posting block for a row from its scraped markdown file."""
    path = DATA_DIR / source_file
    if not path.is_file():
        return f"Role: {job_title} at {company}"
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    for i, line in enumerate(lines):
        if line.strip().lower() == f"## {job_title.strip().lower()}":
            block = []
            for next_line in lines[i : i + 15]:
                if block and next_line.startswith("## "):
                    break
                if next_line.startswith("![") or not next_line.strip():
                    continue
                block.append(next_line.strip())
            return "\n".join(block)
    return f"Role: {job_title} at {company}"


def build_mail_prompt(resume_text: str, row: dict, strict: bool = False) -> str:
    rank = row.get("rank", "")
    job_title = row.get("job_title", "")
    company = row.get("company", "")
    extra = (
        "\nIMPORTANT: Use the EXACT job title and company given above, verbatim, "
        "and do not mention any other role or company.\n"
        if strict
        else ""
    )
    return f"""You are an executive career coach writing a job application email that impresses HR
recruiters and passes ATS screening. Write ONE tailored application email for the single
job below.

Candidate: Aakash Chandravanshi
Candidate's resume (verbatim):
---
{resume_text[:25000]}
---

Target job (rank {rank}):
To: {row.get('email', '')}
Exact job title: {job_title}
Exact company: {company}
Location: {row.get('location', '')}
Scraped posting details:
{job_context(row.get('source_file', ''), job_title, company)}
Resume match notes: {row.get('why_it_matches', '')}
---
{extra}
Writing rules (follow strictly):
- Formal, confident, polished, and human — not generic, not overly flowery, no buzzword stuffing.
- Subject line: 6-10 words, includes the exact job title and the candidate's name.
- Body: 150-180 words, structured as:
  1. "Dear {company} Hiring Team," and a confident opening stating the exact job title above.
  2. One tight, value-focused paragraph connecting the candidate's BCA degree, software
     development (designing, building, testing, maintaining applications), web development,
     and AI automation (automating repetitive tasks and workflows) to what this specific
     role requires. Lead with the automation/problem-solving differentiator. Where the
     posting has no detailed requirements, infer reasonable core expectations from the
     job title only; never invent company facts, projects, or job perks.
  3. One short paragraph expressing genuine interest in the team/role and a clear
     closing call to action (e.g., welcoming a conversation or interview).
  4. Mention explicitly: "Please find my resume attached for your review."
  5. Sign off with "Sincerely,\\nAakash Chandravanshi".
- NEVER claim years of experience, specific tools/languages, internships, metrics,
  "hands-on projects", or work experience. The resume has unfilled placeholders for
  tools/languages and projects — do not turn those into invented achievements.
  If a technical skill is not listed, frame it as eagerness to apply and grow in that area.
- Do not include placeholder contact details like [Phone] or [Email] in the signature.
- Return ONLY a JSON object with keys: rank, mail_subject, draft_mail
"""


def call_gemini(prompt: str, api_key: str, model: str) -> dict:
    payload = {
        "contents": [{"role": "user", "parts": [{"text": prompt}]}],
        "generationConfig": {
            "temperature": 0.4,
            "responseMimeType": "application/json",
        },
    }
    request = urllib.request.Request(
        GEMINI_URL.format(model=model),
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "x-goog-api-key": api_key},
        method="POST",
    )
    last_error = ""
    for attempt in range(4):
        try:
            with urllib.request.urlopen(request, timeout=120) as response:
                body = json.loads(response.read().decode("utf-8"))
            break
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            try:
                message = json.loads(detail).get("error", {}).get("message") or detail
            except json.JSONDecodeError:
                message = detail
            last_error = f"Gemini API returned HTTP {exc.code}: {message}"
            if exc.code not in (429, 500, 503) or attempt == 3:
                raise RuntimeError(last_error) from exc
            time.sleep(2 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError) as exc:
            last_error = f"Gemini request failed: {exc}"
            if attempt == 3:
                raise RuntimeError(last_error) from exc
            time.sleep(2 * (attempt + 1))
    else:
        raise RuntimeError(last_error)

    parts = body.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    raw_text = "".join(part.get("text", "") for part in parts).strip()
    raw_text = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw_text)
    parsed = json.loads(raw_text)
    if isinstance(parsed, list):
        parsed = parsed[0] if parsed else {}
    if not isinstance(parsed, dict):
        raise RuntimeError("Gemini did not return a JSON object for the draft email")
    return parsed


def generate_drafts(resume_text: str, rows: list[dict], api_key: str, model: str) -> list[dict]:
    drafts = []
    for index, row in enumerate(rows, start=1):
        rank = row.get("rank", index)
        job_title = row.get("job_title", "").strip()
        company = row.get("company", "").strip()
        draft = {}
        for attempt in range(2):
            candidate = call_gemini(
                build_mail_prompt(resume_text, row, strict=attempt > 0), api_key, model
            )
            text = f"{candidate.get('mail_subject', '')}\n{candidate.get('draft_mail', '')}".lower()
            if job_title.lower() in text and company.lower() in text:
                draft = candidate
                break
            draft = candidate
        draft["rank"] = rank
        drafts.append(draft)
    return drafts


def main() -> int:
    parser = argparse.ArgumentParser(description="Add AI-written application emails to result.csv.")
    parser.add_argument("csv_file", nargs="?", default=str(RESULT_PATH))
    args = parser.parse_args()
    result_path = Path(args.csv_file).resolve()

    if not result_path.is_file():
        print(f"Error: {result_path} not found. Run python recommend.py first.", file=sys.stderr)
        return 1

    with result_path.open(newline="", encoding="utf-8-sig") as handle:
        rows = list(csv.DictReader(handle))
    if not rows:
        print(f"Error: no rows in {result_path}", file=sys.stderr)
        return 1

    resume_text = recommend.extract_pdf_text(recommend.RESUME_PATH)
    if not resume_text:
        print(f"Error: could not read {recommend.RESUME_PATH}", file=sys.stderr)
        return 1

    try:
        api_key = recommend.load_gemini_key()
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    model = recommend.os.environ.get("GEMINI_MODEL", "").strip() or DEFAULT_MODEL
    print(f"Drafting {len(rows)} application email(s) with {model}...")

    try:
        drafts = generate_drafts(resume_text, rows, api_key, model)
    except (RuntimeError, json.JSONDecodeError, urllib.error.URLError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    by_rank = {}
    for index, item in enumerate(drafts, start=1):
        rank = str(item.get("rank", index))
        by_rank[rank] = item

    fieldnames = list(rows[0].keys())
    for col in MAIL_COLUMNS:
        if col not in fieldnames:
            fieldnames.append(col)

    for index, row in enumerate(rows, start=1):
        rank = str(row.get("rank", index))
        draft = by_rank.get(rank) or (drafts[index - 1] if index - 1 < len(drafts) else {})
        subject = draft.get("mail_subject", "")
        body = draft.get("draft_mail", "")
        row["mail_subject"] = subject
        row["draft_mail"] = body
        row["attachment"] = RESUME_NAME

        pdf_name = f"job {rank}.pdf"
        write_pdf(
            BASE_DIR / pdf_name,
            title=f"Job Application Draft - Job {rank}",
            header_lines=[
                ("To", row.get("email", "")),
                ("Subject", subject),
                ("Role", row.get("job_title", "")),
                ("Company", row.get("company", "")),
                ("Attachment", RESUME_NAME),
            ],
            body=body,
            footer=f"Attach {RESUME_NAME} before sending | Source: result.csv",
        )
        row["mail_pdf"] = pdf_name

    with result_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)

    print(f"Saved application drafts and attachment info to {result_path}")
    print(f"Saved PDF drafts: {', '.join(row['mail_pdf'] for row in rows)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
