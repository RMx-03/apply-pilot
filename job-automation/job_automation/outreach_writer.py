"""Natural, varied, KB-grounded plain-text email drafter for Direct Email Outreach."""

from __future__ import annotations

import hashlib
import re
from typing import Any

from job_automation.human_writer import audit_human_writing, humanize_text
from job_automation.kb_bridge import CandidateKB
from job_automation.packets import ConfidentialityViolationError

PLATFORM_LABELS = {
    "hn": "Hacker News",
    "yc_hiring": "YC careers page",
    "remoteintech": "RemoteInTech",
    "remote_dirs": "Remote Directory",
    "github": "GitHub",
    "wwr": "WeWorkRemotely",
    "jobicy": "Jobicy",
    "remoteok": "RemoteOK",
    "remotive": "Remotive",
    "workingnomads": "WorkingNomads",
    "python_org": "Python.org",
    "linkedin_web": "LinkedIn",
    "x_web": "X",
    "bluesky": "Bluesky",
    "reddit": "Reddit",
}

TECH_MENTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("Python", re.compile(r"\bpython\b", re.I)),
    ("FastAPI", re.compile(r"\bfastapi\b", re.I)),
    ("LangGraph", re.compile(r"\blanggraph\b", re.I)),
    ("LangChain", re.compile(r"\blangchain\b", re.I)),
    ("LLM systems", re.compile(r"\b(?:llm|llms|large\s+language\s+model)\b", re.I)),
    ("AI agents", re.compile(r"\b(?:agentic|ai\s+agents?|multi[- ]?agent)\b", re.I)),
    ("RAG", re.compile(r"\brag\b", re.I)),
    ("PostgreSQL", re.compile(r"\b(?:postgres|postgresql|pgvector)\b", re.I)),
    ("Redis", re.compile(r"\bredis\b", re.I)),
    ("Java / Spring Boot", re.compile(r"\b(?:spring\s*boot|\bjava\b)\b", re.I)),
    ("TypeScript / React", re.compile(r"\b(?:typescript|next\.?js|react|node\.?js)\b", re.I)),
    ("Docker / AWS", re.compile(r"\b(?:docker|aws|kubernetes|ecs|cloud)\b", re.I)),
    ("Go", re.compile(r"\bgolang\b", re.I)),
)


def sanitize_windows_cli_subject(subject: str) -> str:
    """Sanitize subject lines so Windows CLI mail commands never mangle %, quotes, pipes, or dashes."""
    s = (subject or "").strip()
    s = s.replace("\u2014", "-").replace("\u2013", "-")
    s = s.replace("&", " and ")
    s = s.replace("%", "pct")
    s = re.sub(r'["|<>]', "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s[:140] or "Application"


def _extract_matched_stack(post_text: str, role_title: str) -> list[str]:
    blob = f"{role_title}\n{post_text}"
    found: list[str] = []
    for label, pat in TECH_MENTION_PATTERNS:
        if pat.search(blob) and label not in found:
            found.append(label)
    return found[:3]


def _pick_proof_paragraph(
    post_text: str,
    role_title: str,
    variant_index: int = 0,
    highlights: dict[str, Any] | None = None,
) -> str:
    h = highlights or {}
    low = f"{role_title}\n{post_text}".lower()
    if any(k in low for k in ("spring", "java", "enterprise", "gateway", "multi-tenant", "oracle")):
        return str(h.get("proof_java_spring") or h.get("general_summary") or "")
    if any(k in low for k in ("rag", "voice", "tts", "audio", "document", "ocr", "celery")):
        return str(h.get("proof_rag_voice") or h.get("general_summary") or "")
    if any(k in low for k in ("full stack", "fullstack", "react", "typescript", "next.js", "node")):
        return str(h.get("proof_fullstack") or h.get("general_summary") or "")
    if any(k in low for k in ("payment", "webhook", "middleware", "cashfree", "stripe", "razorpay", "workflow", "mcp")):
        return str(h.get("proof_payments_workflows") or h.get("general_summary") or "")
    if variant_index % 2 == 0:
        return str(h.get("proof_default_even") or h.get("general_summary") or "")
    return str(h.get("proof_default_odd") or h.get("general_summary") or "")


def draft_outreach_email(
    kb: CandidateKB,
    lead: dict[str, Any],
    *,
    variant_index: int | None = None,
) -> dict[str, str]:
    """Draft a concise, natural, human-voiced plain-text outreach email grounded in CandidateKB."""
    personal = kb.personal_details()
    prefs = kb.career_preferences()
    highlights = kb.drafting_highlights()
    full_name = str(personal.get("full_name") or "Candidate").strip()
    links = personal.get("links") or {}
    github_url = str(links.get("github") or "").strip()
    linkedin_url = str(links.get("linkedin") or "").strip()
    country = str((personal.get("location") or {}).get("country") or "remote").strip()
    notice_days = (prefs.get("notice_period") or {}).get("days", 30)
    years_phrase = str(highlights.get("years_phrase") or "several years").strip()

    company = str(lead.get("company") or "Hiring Team").strip()
    role = re.sub(r"\s*[\u2013\u2014]\s*", " - ", str(lead.get("role_title") or "AI / Backend Engineer").strip())
    role = re.sub(r"\s+", " ", role).strip()
    if (
        not company
        or company.lower() in ("unknown", "your team")
        or company.lower() == role.lower()
        or ("+" in company and re.search(r"\b(?:engineer|developer|technologist)\b", company, re.I))
    ):
        company = "Hiring Team"
    recipient_name = str(lead.get("recipient_name") or "").strip()
    source_platform = str(lead.get("source_platform") or "")
    platform = PLATFORM_LABELS.get(source_platform, "your post")
    post_text = str(lead.get("post_text") or "")
    is_careers_page = source_platform in ("yc_hiring", "remoteintech", "remote_dirs")

    if variant_index is None:
        seed = f"{lead.get('recipient_email', '')}|{company}|{role}".encode("utf-8")
        v = int(hashlib.sha1(seed).hexdigest()[:8], 16) % 4
    else:
        v = int(variant_index) % 4

    greeting = f"Hi {recipient_name}," if recipient_name else (f"Hi {company} team," if company != "Hiring Team" else "Hi there,")
    stack = _extract_matched_stack(post_text, role)
    stack_phrase = ", ".join(stack) if stack else "Python, FastAPI, PostgreSQL, and production AI systems"
    proof = _pick_proof_paragraph(post_text, role, v, highlights)
    company_ref = f"at {company}" if company and company != "Hiring Team" else "on your team"

    def _indef_article(phrase: str) -> str:
        first = (phrase or "").strip().split()[0] if (phrase or "").strip() else ""
        if re.match(r"^(?:AI|ML|LLM|NLP|SRE|API|AWS|OCR)\b", first, re.I):
            return "an"
        return "an" if first[:1].lower() in ("a", "e", "i", "o", "u") else "a"

    role_with_art = f"{_indef_article(role)} {role}"
    link_parts = []
    if github_url:
        link_parts.append(f"GitHub: {github_url}")
    if linkedin_url:
        link_parts.append(f"LinkedIn: {linkedin_url}")
    footer_links = " | ".join(link_parts)

    if v == 0:
        raw_subject = f"{role} - {full_name}"
        opener = (
            f"I saw on your careers page that {company} is hiring and wanted to reach out directly about {role_with_art} role. "
            if is_careers_page and company != "Hiring Team"
            else f"I saw your {platform} post looking for {role_with_art} {company_ref} and wanted to reach out directly. "
        )
        raw_body = (
            f"{greeting}\n\n"
            f"{opener}"
            f"My day to day work maps closely to {stack_phrase}.\n\n"
            f"{proof}\n\n"
            f"I work remotely from {country} ({notice_days} day notice, open to full time or contract) and attached my resume for a quick look. "
            f"Happy to share code samples or jump on a short call if this looks like a fit.\n\n"
            f"Best,\n{full_name}" + (f"\n{footer_links}" if footer_links else "")
        )
    elif v == 1:
        raw_subject = f"Application for {role} ({full_name})"
        opener = (
            f"Reaching out after seeing {company} is actively hiring for engineering roles. "
            if is_careers_page and company != "Hiring Team"
            else f"Reaching out about the {role} role you posted on {platform}. "
        )
        raw_body = (
            f"{greeting}\n\n"
            f"{opener}"
            f"I have been building backend services and AI systems around {stack_phrase} for the past {years_phrase}.\n\n"
            f"{proof}\n\n"
            f"My resume is attached. I am based in {country}, work remotely with global teams, and have a {notice_days} day notice period. "
            f"Would be glad to chat if you are still interviewing for the role.\n\n"
            f"Thanks,\n{full_name}" + (f"\n{footer_links}" if footer_links else "")
        )
    elif v == 2:
        raw_subject = f"{full_name} - {role} ({company})" if company != "Hiring Team" else f"{full_name} - {role}"
        opener = (
            f"Came across {company} while looking at remote-friendly AI and engineering teams currently hiring. "
            if is_careers_page and company != "Hiring Team"
            else f"Came across your {platform} note for {role_with_art} {company_ref}. "
        )
        raw_body = (
            f"{greeting}\n\n"
            f"{opener}"
            f"The stack caught my eye since most of my recent production work sits right in {stack_phrase}.\n\n"
            f"{proof}\n\n"
            f"I attached my resume below. I work fully remote from {country} with a {notice_days} day notice period and can also share "
            f"more detail on my architecture work if helpful.\n\n"
            f"Regards,\n{full_name}" + (f"\n{footer_links}" if footer_links else "")
        )
    else:
        raw_subject = f"{role} interest - {full_name}"
        opener = (
            f"Saw that {company} is hiring on your careers page and wanted to send over my resume directly for {role_with_art} role. "
            if is_careers_page and company != "Hiring Team"
            else f"Saw your {platform} post about hiring {role_with_art} and wanted to send over my resume directly. "
        )
        raw_body = (
            f"{greeting}\n\n"
            f"{opener}"
            f"I focus on practical engineering across {stack_phrase}.\n\n"
            f"{proof}\n\n"
            f"I work remotely from {country} (full time or contract, {notice_days} day notice). "
            f"Let me know if it makes sense to connect for a quick intro call.\n\n"
            f"Best,\n{full_name}" + (f"\n{footer_links}" if footer_links else "")
        )

    subject = humanize_text(sanitize_windows_cli_subject(raw_subject))
    subject = sanitize_windows_cli_subject(subject)
    body = humanize_text(raw_body)

    audit_subj = re.sub(re.escape(company), "Company", subject, flags=re.I) if company else subject
    audit_body = re.sub(re.escape(company), "Company", body, flags=re.I) if company else body
    tells = audit_human_writing(audit_subj) + audit_human_writing(audit_body)
    if tells:
        raise ValueError(f"Drafted outreach email failed human-writing audit: {tells}")

    leaks = kb.check_confidential(f"{subject}\n{body}")
    if leaks:
        raise ConfidentialityViolationError(f"Confidential term blocked in outreach email: {leaks}")

    return {"subject": subject, "body": body}
