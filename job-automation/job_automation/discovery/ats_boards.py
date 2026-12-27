"""Public unauthenticated ATS JSON board adapters (Greenhouse, Lever, Ashby)."""

from __future__ import annotations

import html
import re
from typing import Any

import httpx
from bs4 import BeautifulSoup

RELEVANT_TITLE = re.compile(
    r"\b(?:ai|llm|agent|ml|machine\s+learning|python|backend|platform|infrastructure|forward\s+deployed|software\s+engineer|applied|generative|systems)\b",
    re.IGNORECASE,
)
REMOTE_HINT = re.compile(r"\bremote\b|\banywhere\b|\bdistributed\b|\bglobal\b|\bworldwide\b|\bhome\s+based\b|\bindia\b", re.IGNORECASE)


def _strip_html(raw: str) -> str:
    if not raw:
        return ""
    unescaped = html.unescape(raw)
    if "<" not in unescaped:
        return unescaped.strip()
    return "\n".join(line.strip() for line in BeautifulSoup(unescaped, "html.parser").get_text("\n").splitlines() if line.strip())


def fetch_greenhouse(slug: str, company: str, timeout: float = 15.0) -> list[dict[str, Any]]:
    url = f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs?content=true"
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        r = client.get(url)
        r.raise_for_status()
        data = r.json()
    out: list[dict[str, Any]] = []
    for j in data.get("jobs", []):
        title = j.get("title") or ""
        loc = (j.get("location") or {}).get("name") or ""
        if not RELEVANT_TITLE.search(title):
            continue
        if not REMOTE_HINT.search(loc):
            continue
        out.append(
            {
                "source": f"greenhouse:{slug}",
                "ats_type": "greenhouse",
                "company": company,
                "title": title,
                "location": loc,
                "remote_type": "remote" if "remote" in loc.lower() else "unknown",
                "url": j.get("absolute_url") or "",
                "apply_url": j.get("absolute_url") or "",
                "salary_raw": "",
                "jd_text": _strip_html(j.get("content") or ""),
            }
        )
    return out


def fetch_lever(slug: str, company: str, timeout: float = 15.0) -> list[dict[str, Any]]:
    url = f"https://api.lever.co/v0/postings/{slug}?mode=json"
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        r = client.get(url)
        r.raise_for_status()
        data = r.json()
    out: list[dict[str, Any]] = []
    if not isinstance(data, list):
        return out
    for j in data:
        title = j.get("text") or ""
        cats = j.get("categories") or {}
        loc = cats.get("location") or ""
        workplace = j.get("workplaceType") or ""
        if not RELEVANT_TITLE.search(title):
            continue
        if not (workplace.lower() == "remote" or REMOTE_HINT.search(loc)):
            continue
        desc_parts = [j.get("descriptionPlain") or _strip_html(j.get("description") or "")]
        for lst in j.get("lists") or []:
            desc_parts.append(f"{lst.get('text', '')}\n{_strip_html(lst.get('content', ''))}")
        out.append(
            {
                "source": f"lever:{slug}",
                "ats_type": "lever",
                "company": company,
                "title": title,
                "location": f"{loc} ({workplace})" if workplace else loc,
                "remote_type": "remote" if "remote" in (workplace + loc).lower() else "unknown",
                "url": j.get("hostedUrl") or "",
                "apply_url": j.get("applyUrl") or j.get("hostedUrl") or "",
                "salary_raw": "",
                "jd_text": "\n\n".join(p for p in desc_parts if p),
            }
        )
    return out


def fetch_ashby(slug: str, company: str, timeout: float = 15.0) -> list[dict[str, Any]]:
    url = f"https://api.ashbyhq.com/posting-api/job-board/{slug}"
    with httpx.Client(timeout=timeout, follow_redirects=True) as client:
        r = client.get(url)
        r.raise_for_status()
        data = r.json()
    out: list[dict[str, Any]] = []
    for j in data.get("jobs", []):
        title = j.get("title") or ""
        loc = j.get("location") or ""
        is_remote = bool(j.get("isRemote"))
        if not RELEVANT_TITLE.search(title):
            continue
        if not (is_remote or REMOTE_HINT.search(loc)):
            continue
        out.append(
            {
                "source": f"ashby:{slug}",
                "ats_type": "ashby",
                "company": company,
                "title": title,
                "location": f"Remote — {loc}" if is_remote and "remote" not in loc.lower() else loc,
                "remote_type": "remote" if is_remote else "unknown",
                "url": j.get("jobUrl") or "",
                "apply_url": j.get("applyUrl") or j.get("jobUrl") or "",
                "salary_raw": "",
                "jd_text": _strip_html(j.get("descriptionPlain") or j.get("descriptionHtml") or ""),
            }
        )
    return out


def discover_ats_boards(cfg: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    boards = cfg.get("ats_boards", {})
    results: list[dict[str, Any]] = []
    errors: list[str] = []

    for entry in boards.get("greenhouse", []):
        try:
            results.extend(fetch_greenhouse(entry["slug"], entry["company"]))
        except Exception as exc:
            errors.append(f"greenhouse:{entry['slug']}: {exc}")

    for entry in boards.get("lever", []):
        try:
            results.extend(fetch_lever(entry["slug"], entry["company"]))
        except Exception as exc:
            errors.append(f"lever:{entry['slug']}: {exc}")

    for entry in boards.get("ashby", []):
        try:
            results.extend(fetch_ashby(entry["slug"], entry["company"]))
        except Exception as exc:
            errors.append(f"ashby:{entry['slug']}: {exc}")

    return results, errors
