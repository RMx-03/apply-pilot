"""Job compatibility evaluation, claim verification, and confidentiality screening."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import yaml

from kb import KB_ROOT
from kb.gate import evaluate_gate
from kb.index import search_kb

# Generic secret/token patterns that are always blocked regardless of user config.
BUILTIN_CONFIDENTIAL_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"ghp_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}"), "Potential GitHub credential/token"),
    (re.compile(r"\bsk-[A-Za-z0-9]{20,}\b"), "Potential API secret key"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b"), "Potential cloud API key"),
    (re.compile(r"-----BEGIN (?:RSA |EC |OPENSSH )?PRIVATE KEY-----"), "Private key block"),
]

ROLE_KEYWORDS: dict[str, list[str]] = {
    "ai-systems-engineer": ["multi-tenant", "ai platform", "llm gateway", "litellm", "bedrock", "vpd", "observability", "opentelemetry", "agent"],
    "applied-ai-engineer": ["applied ai", "rag", "document intelligence", "ocr", "vlm", "langgraph", "extraction", "workflow", "evaluation", "product"],
    "ai-agent-engineer": ["agent", "langgraph", "mcp", "a2a", "multi-agent", "tool calling", "react agent", "human-in-the-loop", "checkpoint"],
    "llm-engineer": ["llm", "prompt", "structured output", "deepeval", "langsmith", "langfuse", "guardrail", "rag", "gemini", "claude", "bedrock"],
    "machine-learning-engineer": ["machine learning", "pytorch", "inference", "kv-cache", "continuous batching", "scikit-learn", "transformer", "classification", "evaluation"],
    "python-backend-engineer": ["python", "fastapi", "pydantic", "postgresql", "oracle", "redis", "celery", "rest api", "websocket", "sse", "idempotency"],
    "ai-infrastructure-engineer": ["infrastructure", "ecs", "fargate", "aws", "ci/cd", "github actions", "litellm", "gateway", "kv-cache", "inference", "docker", "opentelemetry"],
    "generative-ai-engineer": ["generative ai", "genai", "llm", "gemini", "claude", "openai", "vlm", "rag", "langgraph", "langchain", "guardrails"],
    "forward-deployed-engineer": ["forward deployed", "client", "enterprise", "customer", "uat", "deployment", "integration", "legacy", "write-back", "automation"],
}


def load_confidential_patterns(kb_root: Path = KB_ROOT) -> list[tuple[re.Pattern[str], str]]:
    """Load user-configured confidentiality regex rules from profile/confidentiality.yaml."""
    patterns = list(BUILTIN_CONFIDENTIAL_PATTERNS)
    cfg_path = kb_root / "profile" / "confidentiality.yaml"
    if not cfg_path.exists():
        return patterns
    try:
        data = yaml.safe_load(cfg_path.read_text(encoding="utf-8")) or {}
    except Exception:
        return patterns
    for rule in data.get("blocked_patterns", []) or []:
        raw_pat = str(rule.get("pattern") or "").strip()
        reason = str(rule.get("reason") or f"Restricted term matched ('{raw_pat}')").strip()
        if not raw_pat:
            continue
        flags = re.IGNORECASE if rule.get("ignore_case", True) else 0
        try:
            patterns.append((re.compile(raw_pat, flags), reason))
        except re.error:
            continue
    return patterns


def check_confidentiality(text: str, *, kb_root: Path = KB_ROOT) -> list[dict[str, str]]:
    """Scan employer-facing draft text for secrets and user-defined confidential/restricted leaks."""
    findings: list[dict[str, str]] = []
    for regex, reason in load_confidential_patterns(kb_root):
        for match in regex.finditer(text or ""):
            findings.append({"match": match.group(0), "reason": reason})
    return findings


def validate_claims_against_kb(claim_ids: list[str], kb_root: Path = KB_ROOT) -> dict[str, Any]:
    """Ensure referenced claims exist and are verified/corroborated (never unverified/inferred) for applications."""
    claims_file = kb_root / "evidence" / "claims-validation.json"
    if not claims_file.exists():
        return {"approved": [], "blocked": [], "missing": list(claim_ids), "all_valid": not claim_ids}
    data = json.loads(claims_file.read_text(encoding="utf-8"))
    by_id = {c["claim_id"]: c for c in data.get("claims", [])}

    approved, blocked, missing = [], [], []
    for cid in claim_ids:
        c = by_id.get(cid)
        if not c:
            missing.append(cid)
            continue
        status = c.get("verification_status", "")
        conf = c.get("confidentiality", "")
        if status in ("verified", "corroborated", "self_reported") and conf in (
            "publicly_shareable",
            "approved_for_applications",
        ):
            approved.append({"claim_id": cid, "status": status, "confidentiality": conf})
        else:
            blocked.append({
                "claim_id": cid,
                "status": status,
                "confidentiality": conf,
                "reason": "Not approved for external application claims",
            })
    return {"approved": approved, "blocked": blocked, "missing": missing, "all_valid": not blocked and not missing}


def _extract_jd_terms(jd_text: str, kb_root: Path) -> list[str]:
    skills_path = kb_root / "profile" / "technical-skills.yaml"
    known_terms: set[str] = set()
    if skills_path.exists():
        sdata = yaml.safe_load(skills_path.read_text(encoding="utf-8")) or {}
        for dom in sdata.get("domains", []):
            for sk in dom.get("skills", []):
                name = sk.get("name", "")
                if name:
                    known_terms.add(name)
                for alias in sk.get("aliases", []):
                    known_terms.add(alias)

    jd_lower = jd_text.lower()
    matched = []
    for term in sorted(known_terms, key=len, reverse=True):
        pattern = r"(?<![a-z0-9])" + re.escape(term.lower()) + r"(?![a-z0-9])"
        if re.search(pattern, jd_lower):
            matched.append(term)
    return matched


def select_best_role_profile(jd_text: str) -> tuple[str, dict[str, int]]:
    jd_lower = jd_text.lower()
    scores: dict[str, int] = {}
    for slug, kws in ROLE_KEYWORDS.items():
        title_phrase = slug.replace("-", " ")
        title_bonus = 4 if title_phrase in jd_lower else 0
        scores[slug] = title_bonus + sum(1 for kw in kws if kw in jd_lower)
    best = max(scores.items(), key=lambda kv: kv[1])[0]
    return best, scores


def match_job_description(jd_text: str, kb_root: Path = KB_ROOT) -> dict[str, Any]:
    """Run the pre-application intelligence matching workflow."""
    matched_skills = _extract_jd_terms(jd_text, kb_root)
    best_role, role_scores = select_best_role_profile(jd_text)

    query_str = " ".join(matched_skills[:12]) if matched_skills else jd_text[:200]
    projects = search_kb(
        query_str,
        kb_root=kb_root,
        record_types=["project"],
        max_confidentiality="approved_for_applications",
        limit=5,
    )
    achievements = search_kb(
        query_str,
        kb_root=kb_root,
        record_types=["achievement"],
        max_confidentiality="approved_for_applications",
        verified_only=True,
        limit=8,
    )
    claims = search_kb(
        query_str,
        kb_root=kb_root,
        record_types=["claim"],
        max_confidentiality="approved_for_applications",
        verified_only=True,
        limit=10,
    )
    stories = search_kb(
        query_str,
        kb_root=kb_root,
        record_types=["interview_story"],
        max_confidentiality="approved_for_applications",
        limit=4,
    )
    gate = evaluate_gate(kb_root)

    gap_probes = [
        ("Kubernetes / Helm", r"\bkubernetes\b|\bk8s\b|\bhelm\b"),
        ("Fine-tuning / LoRA / RLHF", r"\bfine[- ]?tun|\blora\b|\brlhf\b|\bdpo\b"),
        ("Kafka / Kinesis / Spark", r"\bkafka\b|\bkinesis\b|\bspark\b|\bflink\b|\bairflow\b"),
        ("CUDA / Triton C++ kernels", r"\bcuda\b|\btriton\b|\btensorrt\b"),
        ("5+ years seniority requirement", r"\b[5-9]\+?\s+years\b|\b10\+?\s+years\b|\bstaff\b|\bprincipal\b"),
    ]
    potential_gaps = [label for label, pat in gap_probes if re.search(pat, jd_text, re.IGNORECASE)]

    return {
        "recommended_role_profile": best_role,
        "role_profile_scores": role_scores,
        "matched_verified_skills": matched_skills,
        "potential_gaps_or_stretch_areas": potential_gaps,
        "top_projects": [{"id": p["project_id"], "title": p["title"], "source": p["source_path"]} for p in projects],
        "top_verified_achievements": [
            {"id": a["record_id"], "title": a["title"], "project": a["project_id"], "status": a["verification_status"]}
            for a in achievements
        ],
        "supporting_claims": [
            {"id": c["record_id"], "title": c["title"], "status": c["verification_status"], "project": c["project_id"]}
            for c in claims
        ],
        "recommended_interview_stories": [{"id": s["record_id"], "title": s["title"]} for s in stories],
        "qualification_gate": {
            "live_submission_allowed": gate["live_submission_allowed"],
            "blocking_items": gate["blocking_items"],
        },
    }
