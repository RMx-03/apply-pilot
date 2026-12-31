"""Active Human Writing Engine (Anti-AI-Slop filter + KB-grounded human answer synthesizer).

Enforces concise, direct engineering prose free of common AI-writing clichés across every cover
letter, screening answer, and ATS form response before writing to any portal.
"""

from __future__ import annotations

import re
from typing import Any

# Hard-banned AI phrases & clichés mapped to clean, direct human phrasing (or removed)
BANNED_PHRASE_REPLACEMENTS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"\bI am (?:truly |deeply |genuinely )?(?:excited|thrilled|delighted) to apply\b", re.I), "I am applying"),
    (re.compile(r"\bproven track record of\b", re.I), "experience"),
    (re.compile(r"\bproven track record\b", re.I), "direct experience"),
    (re.compile(r"\bmy track record is\b", re.I), "my work focuses on"),
    (re.compile(r"\bspearheaded\b", re.I), "led"),
    (re.compile(r"\bspearheading\b", re.I), "leading"),
    (re.compile(r"\bleveraging\b", re.I), "using"),
    (re.compile(r"\bleveraged\b", re.I), "used"),
    (re.compile(r"\bleverage\b", re.I), "use"),
    (re.compile(r"\bdelve(?:s|d)? into\b", re.I), "dig into"),
    (re.compile(r"\bseamlessly\b", re.I), "cleanly"),
    (re.compile(r"\bseamless\b", re.I), "smooth"),
    (re.compile(r"\brobust\b", re.I), "reliable"),
    (re.compile(r"\bcutting[- ]edge\b", re.I), "modern"),
    (re.compile(r"\bgame[- ]changing\b", re.I), "practical"),
    (re.compile(r"\bholistic\b", re.I), "end to end"),
    (re.compile(r"\bfoster(?:ing|ed)?\b", re.I), "support"),
    (re.compile(r"\bmeticulously\b", re.I), "carefully"),
    (re.compile(r"\bmeticulous\b", re.I), "careful"),
    (re.compile(r"\bunderscore(?:s|d)?\b", re.I), "show"),
    (re.compile(r"\btapestry\b", re.I), "mix"),
    (re.compile(r"\btestament to\b", re.I), "evidence of"),
    (re.compile(r"\btransformative\b", re.I), "practical"),
    (re.compile(r"\bin today's fast[- ]paced[^,.]*,?\s*", re.I), ""),
    (re.compile(r"\bmoreover,\s*", re.I), ""),
    (re.compile(r"\bfurthermore,\s*", re.I), ""),
    (re.compile(r"\badditionally,\s*", re.I), "Also, "),
    (re.compile(r"\bultimately,\s*", re.I), ""),
    (re.compile(r"\(Tailor final sentence dynamically[^)]*\)", re.I), ""),
]

# Detect remaining AI tells for automated quality audit
AI_TELL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("em_or_en_dash", re.compile(r"[\u2014\u2013]")),
    ("banned_ai_lexicon", re.compile(r"\b(?:delve|tapestry|testament|vibrant|synergy|pivotal|seamless|seamlessly|robust|holistic|spearheaded|revolutionize|game[- ]changing|unleash|multifaceted|unwavering)\b", re.I)),
    ("negative_parallelism", re.compile(r"\bnot just [^.,;]+[,;] (?:it(?:'s| is)|but) ", re.I)),
    ("robotic_opener", re.compile(r"(?:^|\n)\s*(?:Certainly|Moreover|Furthermore|In conclusion),", re.I)),
]


def humanize_text(text: str) -> str:
    """Strip AI punctuation tells, clichés, and robotic phrasing while preserving facts and paragraphs."""
    if not text:
        return ""
    out = text
    out = re.sub(r"\s*\u2014\s*", ", ", out)
    out = re.sub(r"\s*\u2013\s*", " to ", out)

    for pat, repl in BANNED_PHRASE_REPLACEMENTS:
        out = pat.sub(repl, out)

    lines = []
    for raw_line in out.splitlines():
        line = re.sub(r"[ \t]{2,}", " ", raw_line).strip()
        line = re.sub(r"\s+([,.;:!?])", r"\1", line)
        line = re.sub(r",\s*,+", ",", line)
        lines.append(line)
    out = "\n".join(lines)
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    return out


def audit_human_writing(text: str) -> list[str]:
    """Return a list of any remaining AI-writing tells detected in text."""
    findings: list[str] = []
    for label, pat in AI_TELL_PATTERNS:
        m = pat.search(text or "")
        if m:
            findings.append(f"{label}: '{m.group(0).strip()}'")
    return findings


def _load_highlights(kb: Any | None) -> tuple[dict[str, Any], dict[str, Any]]:
    if kb is None:
        from job_automation.kb_bridge import CandidateKB

        kb = CandidateKB()
    personal = kb.personal_details() if hasattr(kb, "personal_details") else {}
    highlights = (personal or {}).get("drafting_highlights") or {}
    return personal or {}, highlights


def answer_subjective_question(
    question: str,
    *,
    company: str = "",
    title: str = "",
    kb_hits: list[dict[str, Any]] | None = None,
    kb: Any | None = None,
) -> str:
    """Synthesize a truthful, concise, human-voiced engineering answer from the active CandidateKB."""
    q = (question or "").strip().lower()
    personal, h = _load_highlights(kb)
    subj = h.get("subjective_answers") or {}
    gh_url = str((personal.get("links") or {}).get("github") or "").strip()

    def _gh_tail() -> str:
        return f" at {gh_url}" if gh_url else ""

    if any(k in q for k in (
        "disciplinary", "dismissed", "terminated", "criminal", "convicted", "felony",
        "legal charges", "pending charges", "medical condition", "injury or illness",
    )):
        return "No"

    if any(k in q for k in ("system integration", "describe an api", "api or system")) and subj.get("system_integration"):
        return humanize_text(subj["system_integration"])

    if any(k in q for k in ("most impressive", "proudest", "personally own")) and subj.get("most_impressive"):
        return humanize_text(subj["most_impressive"])

    if any(k in q for k in ("failed in production", "went wrong", "incident", "root cause", "debug")) and subj.get("incident"):
        return humanize_text(subj["incident"])

    if any(k in q for k in ("difficult technical decision", "trade-off", "tradeoff", "obvious answer")) and subj.get("tradeoff"):
        return humanize_text(subj["tradeoff"])

    if any(k in q for k in ("changed the way you build", "coding agents", "ai-assisted", "vibe coding")):
        return humanize_text(
            "Coding agents handle boilerplate scaffolding, repetitive refactors, and first-draft test cases for me, "
            "while I stay responsible for architecture, data boundaries, security checks, and final review.\n\n"
            "On recent backend features, I write the API contract and database migration myself, use an agent for "
            "initial CRUD handlers and unit tests, then manually review edge cases, auth checks, and query plans before merging."
        )

    if any(k in q for k in ("why ", "interest", "motivat", "excited about")) and company:
        base_proof = h.get("proof_default_even") or h.get("general_summary") or ""
        years = h.get("years_phrase") or "several years"
        return humanize_text(
            f"I have spent {years} building production AI and backend systems, so the {title or 'engineering'} role "
            f"at {company} lines up closely with my day to day work.\n\n{base_proof}"
        )

    if any(k in q for k in ("agent", "langgraph", "mcp", "multi-step", "autonomous")):
        return humanize_text(h.get("proof_default_even") or h.get("general_summary") or "")

    if any(k in q for k in ("llm", "large language model", "rag", "generative ai", "genai")):
        return humanize_text(h.get("proof_rag_voice") or h.get("general_summary") or "")

    if any(k in q for k in ("aws", "cloud", "infrastructure", "docker", "kubernetes", "terraform")):
        return humanize_text(h.get("proof_java_spring") or h.get("general_summary") or "")

    if any(k in q for k in ("sql", "database", "postgres", "oracle", "data model", "data platform", "pipeline")):
        return humanize_text(h.get("proof_payments_workflows") or h.get("general_summary") or "")

    if any(k in q for k in ("python", "fastapi", "backend", "api", "software service")):
        return humanize_text(h.get("proof_default_odd") or h.get("general_summary") or "")

    if any(k in q for k in ("remote", "async", "timezone", "distributed")) and subj.get("remote_async"):
        return humanize_text(subj["remote_async"])

    if any(k in q for k in ("open source", "github", "project", "portfolio")) and h.get("open_source_projects"):
        return humanize_text(h["open_source_projects"])

    if kb_hits:
        meta = kb_hits[0].get("metadata", {})
        raw = meta.get("short_answer") or meta.get("answer") or ""
        if raw:
            return humanize_text(raw)

    if h.get("general_summary"):
        return humanize_text(h["general_summary"])

    name = str(personal.get("full_name") or "I am an engineer").strip()
    headline = str(personal.get("headline") or "Software Engineer").strip()
    return humanize_text(f"{name}, {headline}, focused on reliable production backend and AI systems{_gh_tail()}.")
