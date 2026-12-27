"""Manual JD intake: fetch & parse a job posting URL or import raw JD text/file."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup


def fetch_jd_from_url(url: str, timeout: float = 20.0) -> dict[str, Any]:
    """Fetch a public job posting URL and extract clean title, company guess, and JD text."""
    headers = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) JobAutomation-Assistive/1.0"}
    with httpx.Client(timeout=timeout, follow_redirects=True, headers=headers) as client:
        resp = client.get(url)
        resp.raise_for_status()
        html = resp.text

    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style", "noscript", "svg", "footer", "nav"]):
        tag.decompose()

    raw_title = (soup.title.string.strip() if soup.title and soup.title.string else "")
    h1 = soup.find("h1")
    h1_text = h1.get_text(" ", strip=True) if h1 else ""
    title = h1_text or raw_title or "Imported Role"

    host = urlparse(url).netloc.replace("www.", "")
    company_guess = host.split(".")[0].replace("-", " ").title() if host else "Unknown Company"
    if " - " in raw_title:
        parts = [p.strip() for p in raw_title.split(" - ") if p.strip()]
        if len(parts) >= 2:
            company_guess = parts[-1]
    elif " at " in raw_title.lower():
        m = re.search(r"\bat\s+([^|–-]+)", raw_title, re.IGNORECASE)
        if m:
            company_guess = m.group(1).strip()

    main = soup.find("main") or soup.find("article") or soup.body or soup
    text = "\n".join(line.strip() for line in main.get_text("\n").splitlines() if line.strip())
    is_remote = bool(re.search(r"\bremote\b", text[:2500], re.IGNORECASE))

    return {
        "source": "manual_url",
        "company": company_guess[:100],
        "title": title[:160],
        "location": "Remote (detected)" if is_remote else "Unspecified (verify)",
        "remote_type": "remote" if is_remote else "unknown",
        "url": url,
        "apply_url": url,
        "salary_raw": "",
        "jd_text": text[:20000],
    }


def import_manual_jd(
    *,
    company: str,
    title: str,
    jd_text: str,
    location: str = "Remote",
    url: str = "",
    apply_url: str = "",
    salary_raw: str = "",
) -> dict[str, Any]:
    return {
        "source": "manual_text",
        "company": company.strip(),
        "title": title.strip(),
        "location": location.strip() or "Remote",
        "remote_type": "remote" if "remote" in (location + " " + jd_text[:1000]).lower() else "unknown",
        "url": url.strip(),
        "apply_url": (apply_url or url).strip(),
        "salary_raw": salary_raw.strip(),
        "jd_text": jd_text.strip(),
    }


def import_jd_file(path: Path, *, company: str, title: str, location: str = "Remote", url: str = "") -> dict[str, Any]:
    text = path.read_text(encoding="utf-8", errors="replace")
    return import_manual_jd(company=company, title=title, jd_text=text, location=location, url=url)
