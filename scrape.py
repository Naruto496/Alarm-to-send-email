"""Scrape a URL with Firecrawl and save its markdown into ./data/<link>.md.

Usage:
    python scrape.py https://example.com/page

Set FIRECRAWL_API_KEY in the environment or in a .env file next to this script.
"""

import argparse
import hashlib
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

DATA_DIR = Path(__file__).resolve().parent / "data"
FIRECRAWL_API_URL = "https://api.firecrawl.dev/v2/scrape"
API_KEY_NAMES = {"firecrawl_api_key", "firecrawl_api_token", "firecrawl_key"}


def env_file_candidates() -> list[Path]:
    """Look for .env next to this script, in the cwd, and in parent folders."""
    base = Path(__file__).resolve().parent
    candidates = [base / ".env", Path.cwd() / ".env"]
    for parent in list(base.parents)[:3]:
        candidates.append(parent / ".env")
    # Preserve order, drop duplicates.
    seen: set[Path] = set()
    result = []
    for path in candidates:
        if path not in seen:
            seen.add(path)
            result.append(path)
    return result


def parse_env_file(path: Path) -> dict[str, str]:
    """Minimal .env parser (handles comments, export, and quotes)."""
    values: dict[str, str] = {}
    for line in path.read_text(encoding="utf-8-sig").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export "):].strip()
        name, sep, value = line.partition("=")
        if not sep:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
            value = value[1:-1]
        values[name.strip().lower()] = value
    return values


def load_api_key() -> str:
    """Read the Firecrawl key from the environment or a .env file."""
    for name, value in os.environ.items():
        if name.lower() in API_KEY_NAMES and value.strip():
            return value.strip()

    env_files_checked: list[str] = []
    for env_file in env_file_candidates():
        if not env_file.is_file():
            continue
        env_files_checked.append(str(env_file))
        values = parse_env_file(env_file)
        for name in API_KEY_NAMES:
            if values.get(name, "").strip():
                return values[name].strip()

    checked = ", ".join(env_files_checked) or "none found"
    raise RuntimeError(
        "FIRECRAWL_API_KEY is not set. Add a line like "
        "FIRECRAWL_API_KEY=your_key to "
        f"{Path(__file__).resolve().parent / '.env'} "
        f"(checked .env files: {checked})."
    )


def slugify(url: str) -> str:
    """Turn a URL into a short, filesystem-safe base name."""
    parsed = urlparse(url)
    raw = f"{parsed.netloc}{parsed.path}".strip("/")
    slug = re.sub(r"[^a-zA-Z0-9]+", "_", raw).strip("_").lower()
    return slug[:100] or "page"


def existing_source_url(path: Path) -> str | None:
    """Return the source URL recorded in an existing file, if any."""
    for line in path.read_text(encoding="utf-8").splitlines()[:10]:
        if line.startswith("source:"):
            return line.partition(":")[2].strip().strip('"')
    return None


def output_path(url: str) -> Path:
    """Pick a unique data/<slug>.md file for this URL."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    path = DATA_DIR / f"{slugify(url)}.md"
    if path.exists():
        recorded = existing_source_url(path)
        if recorded != url:
            digest = hashlib.sha1(url.encode("utf-8")).hexdigest()[:8]
            path = DATA_DIR / f"{slugify(url)}_{digest}.md"
    return path


def scrape(url: str, api_key: str) -> dict:
    """Scrape a URL with the Firecrawl v2 API (no extra dependencies)."""
    payload = json.dumps({"url": url, "formats": ["markdown"]}).encode("utf-8")
    request = urllib.request.Request(
        FIRECRAWL_API_URL,
        data=payload,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            body = json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        try:
            message = json.loads(detail).get("error") or detail
        except json.JSONDecodeError:
            message = detail
        raise RuntimeError(f"Firecrawl API returned HTTP {exc.code}: {message}") from exc

    if body.get("success") is False:
        raise RuntimeError(body.get("error") or "Firecrawl scrape failed")
    return body.get("data") or body


def extract_markdown(result: dict) -> tuple[str, dict]:
    """Get markdown text and metadata from a Firecrawl scrape response."""
    metadata = result.get("metadata") or {}
    if isinstance(metadata, list):
        metadata = metadata[0] if metadata else {}

    markdown = result.get("markdown")
    if markdown is None:
        markdown = (result.get("data") or {}).get("markdown", "")
    if isinstance(markdown, dict):
        markdown = markdown.get("markdown", "")
    return str(markdown or "").strip(), metadata


def main() -> int:
    parser = argparse.ArgumentParser(description="Scrape a URL with Firecrawl to markdown.")
    parser.add_argument("link", help="URL to scrape")
    args = parser.parse_args()
    url = args.link.strip()

    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        parser.error("provide a full http:// or https:// URL")

    try:
        api_key = load_api_key()
    except RuntimeError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    try:
        result = scrape(url, api_key)
    except Exception as exc:
        print(f"Error scraping {url}: {exc}", file=sys.stderr)
        return 1

    markdown, metadata = extract_markdown(result)
    if not markdown:
        print(f"Error: no markdown content returned for {url}", file=sys.stderr)
        return 1

    title = str(metadata.get("title") or "").replace('"', "'")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    path = output_path(url)
    content = (
        "---\n"
        f'source: "{url}"\n'
        f'scraped_at: "{now}"\n'
        f'title: "{title}"\n'
        "---\n\n"
        f"{markdown}\n"
    )
    path.write_text(content, encoding="utf-8")
    print(f"Saved: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
