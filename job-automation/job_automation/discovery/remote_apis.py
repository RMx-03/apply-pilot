"""Public remote job API adapters (Remotive, RemoteOK, Arbeitnow) — read-only HTTPS."""

from __future__ import annotations

import re
from typing import Any

import httpx
from bs4 import BeautifulSoup

AI_BACKEND_FILTER = re.compile(
    r"\b(?:ai|llm|agent|ml|machine\s+learning|generative|python|fastapi|backend|platform|infrastructure|forward\s+deployed|langgraph|langchain|rag|nlp|applied\s+ai)\b",
    re.IGNORECASE,
)


def _strip_html(html_text: str) -> str:
    if not html_text:
        return ""
    if "<" not in html_text:
        return html_text.strip()
    soup = BeautifulSoup(html_text, "html.parser")
    return "\n".join(line.strip() for line in soup.get_text("\n").splitlines() if line.strip())


def _is_relevant_title(title: str) -> bool:
    return bool(AI_BACKEND_FILTER.search(title or ""))


def fetch_remotive(url: str, timeout: float = 20.0) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    with httpx.Client(timeout=timeout, follow_redirects=True, headers={"User-Agent": "JobAutomation-Assistive/1.0"}) as client:
        resp = client.get(url)
        resp.raise_for_status()
        payload = resp.json()
    for item in payload.get("jobs", []):
        title = item.get("title") or ""
        if not _is_relevant_title(title):
            continue
        jobs.append(
            {
                "source": "remotive",
                "company": item.get("company_name") or "Unknown",
                "title": title,
                "location": item.get("candidate_required_location") or "Remote",
                "remote_type": "remote",
                "url": item.get("url") or "",
                "apply_url": item.get("url") or "",
                "salary_raw": item.get("salary") or "",
                "jd_text": _strip_html(item.get("description") or ""),
            }
        )
    return jobs


def fetch_remoteok(url: str, timeout: float = 20.0) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    with httpx.Client(timeout=timeout, follow_redirects=True, headers={"User-Agent": "JobAutomation-Assistive/1.0"}) as client:
        resp = client.get(url)
        resp.raise_for_status()
        payload = resp.json()
    if not isinstance(payload, list):
        return jobs
    for item in payload:
        if not isinstance(item, dict) or not item.get("position"):
            continue
        title = item.get("position") or ""
        tags = " ".join(item.get("tags") or [])
        if not (_is_relevant_title(title) or _is_relevant_title(tags)):
            continue
        sal_min, sal_max = item.get("salary_min"), item.get("salary_max")
        salary_raw = f"${sal_min:,} - ${sal_max:,}" if sal_min and sal_max else ""
        jobs.append(
            {
                "source": "remoteok",
                "company": item.get("company") or "Unknown",
                "title": title,
                "location": item.get("location") or "Remote Worldwide",
                "remote_type": "remote",
                "url": item.get("url") or "",
                "apply_url": item.get("apply_url") or item.get("url") or "",
                "salary_raw": salary_raw,
                "jd_text": _strip_html(item.get("description") or ""),
            }
        )
    return jobs


def fetch_arbeitnow(url: str, timeout: float = 20.0) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    with httpx.Client(timeout=timeout, follow_redirects=True, headers={"User-Agent": "JobAutomation-Assistive/1.0"}) as client:
        resp = client.get(url)
        resp.raise_for_status()
        payload = resp.json()
    for item in payload.get("data", []):
        if not item.get("remote"):
            continue
        title = item.get("title") or ""
        if not _is_relevant_title(title):
            continue
        jobs.append(
            {
                "source": "arbeitnow",
                "company": item.get("company_name") or "Unknown",
                "title": title,
                "location": f"Remote ({item.get('location') or 'Global'})",
                "remote_type": "remote",
                "url": item.get("url") or "",
                "apply_url": item.get("url") or "",
                "salary_raw": "",
                "jd_text": _strip_html(item.get("description") or ""),
            }
        )
    return jobs


def discover_remote_apis(cfg: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    all_jobs: list[dict[str, Any]] = []
    errors: list[str] = []
    api_cfg = cfg.get("remote_apis", {})
    fetchers = [
        ("remotive", fetch_remotive),
        ("remoteok", fetch_remoteok),
        ("arbeitnow", fetch_arbeitnow),
    ]
    for name, fn in fetchers:
        entry = api_cfg.get(name, {})
        if not entry.get("enabled", False):
            continue
        try:
            all_jobs.extend(fn(entry["url"]))
        except Exception as exc:
            errors.append(f"{name}: {exc}")
    return all_jobs, errors
