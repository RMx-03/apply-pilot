"""Read-only Gmail CLI intake for recruiter emails, job alerts, and interview updates."""

from __future__ import annotations

import re
import shutil
import subprocess
from typing import Any

URL_RE = re.compile(r"https?://[^\s<>\"')\]]+")
JOB_URL_HINT = re.compile(
    r"greenhouse\.io|lever\.co|ashbyhq\.com|wellfound\.com|linkedin\.com/jobs|workatastartup\.com|naukri\.com|remotive\.com|remoteok\.com|careers|jobs",
    re.IGNORECASE,
)


def _parse_gmail_read_output(raw_text: str) -> list[dict[str, Any]]:
    """Parse plain-text `gmail readonly read` output into structured message blocks."""
    messages: list[dict[str, Any]] = []
    blocks = re.split(r"\n(?=(?:Message ID:|ID:|From:)\s)", raw_text.strip())
    for blk in blocks:
        if len(blk.strip()) < 30:
            continue
        subj_m = re.search(r"^Subject:\s*(.+)$", blk, re.MULTILINE | re.IGNORECASE)
        from_m = re.search(r"^From:\s*(.+)$", blk, re.MULTILINE | re.IGNORECASE)
        date_m = re.search(r"^Date:\s*(.+)$", blk, re.MULTILINE | re.IGNORECASE)
        urls = [u.rstrip(".,;)") for u in URL_RE.findall(blk)]
        job_urls = [u for u in urls if JOB_URL_HINT.search(u)]
        if not subj_m and not from_m:
            continue
        messages.append(
            {
                "subject": subj_m.group(1).strip() if subj_m else "(no subject)",
                "from": from_m.group(1).strip() if from_m else "Unknown",
                "date": date_m.group(1).strip() if date_m else "",
                "job_urls": list(dict.fromkeys(job_urls))[:5],
                "body": blk[:5000],
            }
        )
    return messages


def discover_gmail_intake(cfg: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    """Run strictly read-only `gmail readonly read` queries to capture recruiter/job-alert leads."""
    gcfg = cfg.get("gmail_intake", {})
    if not gcfg.get("enabled", True):
        return [], []
    gmail_bin = shutil.which("gmail.cmd") or shutil.which("gmail")
    if gmail_bin is None:
        return [], ["gmail CLI not found on PATH; skipping Gmail intake."]

    max_msgs = int(gcfg.get("max_messages_per_query", 8))
    discovered: list[dict[str, Any]] = []
    errors: list[str] = []

    for query in gcfg.get("queries", []):
        try:
            proc = subprocess.run(
                [gmail_bin, "readonly", "read", query, "--max", str(max_msgs)],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            if proc.returncode != 0:
                err_msg = (proc.stderr or proc.stdout or "").strip()[:240]
                errors.append(f"gmail query failed ({err_msg})")
                continue
            for msg in _parse_gmail_read_output(proc.stdout or ""):
                sender = msg["from"]
                company_guess = sender.split("<")[0].strip().strip('"') or "Email Lead"
                job_url = msg["job_urls"][0] if msg["job_urls"] else ""
                discovered.append(
                    {
                        "source": "gmail_intake",
                        "company": company_guess[:80],
                        "title": msg["subject"][:140],
                        "location": "Remote (verify from email)",
                        "remote_type": "remote" if "remote" in msg["body"].lower() else "unknown",
                        "url": job_url,
                        "apply_url": job_url,
                        "salary_raw": "",
                        "jd_text": f"From: {sender}\nDate: {msg['date']}\nSubject: {msg['subject']}\n\n{msg['body']}",
                    }
                )
        except Exception as exc:
            errors.append(f"gmail intake error: {exc}")

    return discovered, errors
