"""Send drafted job application emails from result.csv via Gmail SMTP.

Reads credentials from .env:
  GMAIL_USER=your@gmail.com
  GMAIL_APP_PASSWORD=your-app-password

Usage:
  python send_mails.py                 # send all rows in result.csv
  python send_mails.py --dry-run       # show what would be sent, don't send
  python send_mails.py --row 1         # send only a specific row rank
  python send_mails.py --limit 2       # send first N rows
"""

import argparse
import csv
import mimetypes
import os
import smtplib
import ssl
import sys
from email.message import EmailMessage
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent
RESULT_PATH = BASE_DIR / "result.csv"
ENV_PATH = BASE_DIR / ".env"


def load_env(path: Path) -> dict:
    env = {}
    if not path.is_file():
        return env
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        env[key.strip()] = value.strip().strip('"').strip("'")
    return env


def get_credential(env: dict, *names: str) -> str:
    for name in names:
        # check process env first, then .env file
        val = os.environ.get(name) or env.get(name)
        if val:
            return val
    return ""


def attach_file(msg: EmailMessage, path: Path) -> None:
    ctype, _ = mimetypes.guess_type(str(path))
    if ctype is None:
        ctype = "application/octet-stream"
    maintype, subtype = ctype.split("/", 1)
    data = path.read_bytes()
    msg.add_attachment(data, maintype=maintype, subtype=subtype, filename=path.name)


def main() -> int:
    parser = argparse.ArgumentParser(description="Send job application emails from result.csv")
    parser.add_argument("--dry-run", action="store_true", help="Preview without sending")
    parser.add_argument("--row", type=int, default=None, help="Send only this rank number")
    parser.add_argument("--limit", type=int, default=None, help="Send at most N rows")
    parser.add_argument("--csv", default=str(RESULT_PATH), help="Path to result CSV")
    args = parser.parse_args()

    env = load_env(ENV_PATH)
    user = get_credential(
        env,
        "GMAIL_USER",
        "GMAIL_ADDRESS",
        "SENDER_GMAIL",
        "SMTP_USER",
        "EMAIL_USER",
        "SMTP_USERNAME",
    )
    password = get_credential(
        env,
        "GMAIL_APP_PASSWORD",
        "GMAIL_PASS",
        "GMAIL_PASSWORD",
        "SENDER_GMAIL_PASSWORD",
        "SENDER_GMAIL_APP_PASSWORD",
        "SMTP_PASS",
        "SMTP_PASSWORD",
        "EMAIL_PASS",
        "EMAIL_PASSWORD",
        "APP_PASSWORD",
    )

    if not user or not password:
        print("Error: missing Gmail credentials.", file=sys.stderr)
        print("Add these to .env (values not shown):", file=sys.stderr)
        print("  GMAIL_USER=your@gmail.com", file=sys.stderr)
        print("  GMAIL_APP_PASSWORD=your-16-char-app-password", file=sys.stderr)
        print("\nNote: use a Gmail App Password (not your normal password).", file=sys.stderr)
        return 1

    csv_path = Path(args.csv).resolve()
    if not csv_path.is_file():
        print(f"Error: {csv_path} not found.", file=sys.stderr)
        return 1

    with csv_path.open(newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        print("Error: result.csv has no rows.", file=sys.stderr)
        return 1

    if args.row is not None:
        rows = [r for r in rows if str(r.get("rank", "")).strip() == str(args.row)]
        if not rows:
            print(f"Error: no row with rank {args.row}.", file=sys.stderr)
            return 1
    if args.limit is not None:
        rows = rows[: args.limit]

    # Validate rows
    to_send = []
    for i, row in enumerate(rows, start=1):
        to_addr = (row.get("email") or "").strip()
        subject = (row.get("mail_subject") or "").strip()
        body = (row.get("draft_mail") or "").strip()
        attachment_name = (row.get("attachment") or "Resume.pdf").strip()
        attachment_path = (BASE_DIR / attachment_name).resolve()
        rank = row.get("rank", i)

        missing = []
        if not to_addr:
            missing.append("email")
        if not subject:
            missing.append("mail_subject")
        if not body:
            missing.append("draft_mail")
        if not attachment_path.is_file():
            missing.append(f"attachment ({attachment_name} not found)")
        if missing:
            print(f"[rank {rank}] SKIP - missing: {', '.join(missing)}")
            continue
        to_send.append(
            {
                "rank": rank,
                "to": to_addr,
                "subject": subject,
                "body": body,
                "attachment": attachment_path,
                "job_title": row.get("job_title", ""),
                "company": row.get("company", ""),
            }
        )

    if not to_send:
        print("Nothing to send.")
        return 1

    sender_name = get_credential(env, "SENDER_NAME", "FROM_NAME", "NAME") or "Aakash Chandravanshi"
    from_header = f"{sender_name} <{user}>"
    print(f"From: {from_header}")
    print(f"Messages to send: {len(to_send)}")
    for item in to_send:
        print(f"  - [rank {item['rank']}] {item['to']} | {item['subject']} | attach: {item['attachment'].name}")

    if args.dry_run:
        print("\nDry run: no emails sent.")
        return 0

    # Gmail app passwords are often displayed with spaces; normalize that case.
    password_candidates = [password]
    compact = password.replace(" ", "")
    if compact and compact != password:
        password_candidates.append(compact)

    context = ssl.create_default_context()
    sent = 0
    last_exc = None

    def _send_with_server(server: smtplib.SMTP) -> None:
        nonlocal sent
        for item in to_send:
            msg = EmailMessage()
            msg["From"] = from_header
            msg["To"] = item["to"]
            msg["Subject"] = item["subject"]
            msg.set_content(item["body"])
            attach_file(msg, item["attachment"])
            try:
                server.send_message(msg)
                sent += 1
                print(f"[rank {item['rank']}] SENT -> {item['to']} ({item['job_title']} @ {item['company']})")
            except Exception as exc:
                print(f"[rank {item['rank']}] FAILED -> {item['to']}: {exc}", file=sys.stderr)

    auth_error = None
    connected = False
    for pwd in password_candidates:
        for mode in ("ssl", "starttls"):
            try:
                if mode == "ssl":
                    server = smtplib.SMTP_SSL("smtp.gmail.com", 465, context=context, timeout=60)
                else:
                    server = smtplib.SMTP("smtp.gmail.com", 587, timeout=60)
                    server.ehlo()
                    server.starttls(context=context)
                    server.ehlo()
                with server:
                    server.login(user, pwd)
                    connected = True
                    _send_with_server(server)
                break
            except smtplib.SMTPAuthenticationError as exc:
                auth_error = exc
                last_exc = exc
                continue
            except Exception as exc:
                last_exc = exc
                continue
        if connected:
            break

    if not connected:
        if auth_error is not None:
            print(f"\nAuthentication failed: {auth_error}", file=sys.stderr)
            print("Check SENDER_GMAIL/GMAIL_USER and SENDER_GMAIL_PASSWORD/GMAIL_APP_PASSWORD. For Gmail, use an App Password (Google Account > Security > 2-Step Verification > App passwords).", file=sys.stderr)
        else:
            print(f"\nSMTP error: {last_exc}", file=sys.stderr)
            print("Could not connect/login to Gmail SMTP (tried SSL:465 and STARTTLS:587). Check network/firewall/VPN and credentials.", file=sys.stderr)
        return 1

    print(f"\nDone. Sent {sent}/{len(to_send)} email(s).")
    return 0 if sent == len(to_send) else 2


if __name__ == "__main__":
    raise SystemExit(main())
