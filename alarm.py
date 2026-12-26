"""Run the job-alert pipeline on a schedule.

Each run:
  1. Reads links.txt (one URL per line)
  2. Scrapes every link with Firecrawl (scrape.py)
  3. Picks the top 3 jobs that best match Resume.pdf (recommend.py)
  4. Drafts tailored application emails (draft_mails.py)
  5. Emails the drafts to the configured recipients (send_mails.py)
  6. Prints the time

Usage:
  python alarm.py          # run once now, then repeat every 2 minutes
  python alarm.py --once   # run a single pass and exit
"""

import argparse
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

import schedule

BASE_DIR = Path(__file__).resolve().parent
LINKS_FILE = BASE_DIR / "links.txt"
PYTHON = sys.executable


def log(message: str) -> None:
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    print(f"[{stamp}] {message}", flush=True)


def read_links() -> list[str]:
    if not LINKS_FILE.is_file():
        log(f"links.txt not found at {LINKS_FILE}")
        return []
    links = []
    for line in LINKS_FILE.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        links.append(line)
    return links


def run_step(name: str, args: list[str]) -> bool:
    """Run a pipeline step. Returns True on success."""
    log(f"Starting: {name}")
    result = subprocess.run(
        [PYTHON, *args],
        cwd=str(BASE_DIR),
        text=True,
    )
    if result.returncode != 0:
        log(f"FAILED: {name} (exit code {result.returncode})")
        return False
    log(f"Done: {name}")
    return True


def run_pipeline() -> None:
    start = datetime.now()
    log("=== Job alert run started ===")

    links = read_links()
    if not links:
        log("No links found in links.txt (one URL per line). Skipping this run.")
        log(f"Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        print("-" * 60, flush=True)
        return

    # 1) Scrape every link
    scraped_any = False
    for link in links:
        ok = run_step(f"scrape {link}", ["scrape.py", link])
        scraped_any = scraped_any or ok
    if not scraped_any:
        log("No links were scraped successfully. Skipping recommend/draft/send.")
        log(f"Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        print("-" * 60, flush=True)
        return

    # 2) Pick top 3 jobs compared to resume
    if not run_step("recommend (pick top 3 jobs vs resume)", ["recommend.py"]):
        log("Pipeline stopped after recommend failure.")
        log(f"Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        print("-" * 60, flush=True)
        return

    # 3) Draft tailored emails
    if not run_step("draft mails", ["draft_mails.py"]):
        log("Pipeline stopped after draft failure.")
        log(f"Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
        print("-" * 60, flush=True)
        return

    # 4) Send emails
    if not run_step("send mails", ["send_mails.py"]):
        log("Pipeline finished with send errors (see output above).")

    elapsed = (datetime.now() - start).total_seconds()
    log(f"=== Run finished in {elapsed:.1f}s ===")
    log(f"Time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("-" * 60, flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Scheduled job-alert pipeline.")
    parser.add_argument("--once", action="store_true", help="Run one pass and exit")
    args = parser.parse_args()

    # Run immediately, then on schedule.
    run_pipeline()

    if args.once:
        return 0

    schedule.every(2).minutes.do(run_pipeline)
    log("Scheduler active: running every 2 minutes. Press Ctrl+C to stop.")

    try:
        while True:
            schedule.run_pending()
            time.sleep(1)
    except KeyboardInterrupt:
        log("Scheduler stopped by user.")
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
