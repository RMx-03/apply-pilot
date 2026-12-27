"""CLI & natural-language command router for Candidate Intelligence KB (Sections 9, 11, 12, 13)."""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

import yaml

from kb import KB_ROOT
from kb.gate import evaluate_gate
from kb.github_sync import sync_github_incremental
from kb.index import build_index, search_kb
from kb.ingest import sync_inputs
from kb.matcher import check_confidentiality, match_job_description, validate_claims_against_kb


def _print_json(data: Any) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


def _load_role_profile(role_slug: str, kb_root: Path = KB_ROOT) -> dict[str, Any]:
    path = kb_root / "applications" / "role-specific-profiles" / f"{role_slug}.yaml"
    if not path.exists():
        available = sorted(p.stem for p in (kb_root / "applications" / "role-specific-profiles").glob("*.yaml"))
        raise FileNotFoundError(f"Role profile '{role_slug}' not found. Available: {', '.join(available)}")
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def handle_natural_language(command_text: str, kb_root: Path = KB_ROOT) -> dict[str, Any]:
    """Route natural-language KB commands (Section 12)."""
    lower = command_text.lower().strip()

    if any(k in lower for k in ("attached", "new document", "project document", "sync doc")):
        doc_res = sync_inputs(kb_root=kb_root)
        idx_res = build_index(kb_root=kb_root)
        return {"action": "sync_documents_and_reindex", "sync": doc_res, "index": idx_res}

    if "github" in lower and any(k in lower for k in ("refresh", "sync", "update")):
        gh_res = sync_github_incremental(kb_root=kb_root)
        idx_res = build_index(kb_root=kb_root)
        return {"action": "sync_github_and_reindex", "github": gh_res, "index": idx_res}

    if "missing from" in lower and ("resume" in lower or "résumé" in lower):
        gap_md = (kb_root / "reports" / "experience-gap-analysis.md").read_text(encoding="utf-8")
        return {"action": "missing_from_resume", "report_path": "reports/experience-gap-analysis.md", "content": gap_md}

    if "evidence" in lower:
        results = search_kb(
            command_text,
            kb_root=kb_root,
            record_types=["claim", "achievement", "project"],
            max_confidentiality="internal_professional_context",
            limit=8,
        )
        return {"action": "show_evidence", "query": command_text, "matches": results}

    if "profile" in lower and any(
        r in lower
        for r in (
            "ai systems",
            "applied ai",
            "ai agent",
            "llm",
            "machine learning",
            "python backend",
            "ai infrastructure",
            "generative ai",
            "forward deployed",
        )
    ):
        role_map = {
            "ai systems": "ai-systems-engineer",
            "applied ai": "applied-ai-engineer",
            "ai agent": "ai-agent-engineer",
            "llm": "llm-engineer",
            "machine learning": "machine-learning-engineer",
            "python backend": "python-backend-engineer",
            "ai infrastructure": "ai-infrastructure-engineer",
            "generative ai": "generative-ai-engineer",
            "forward deployed": "forward-deployed-engineer",
        }
        for key, slug in role_map.items():
            if key in lower:
                return {"action": "role_profile", "role": slug, "profile": _load_role_profile(slug, kb_root)}

    if "match" in lower and "job" in lower:
        return {"action": "match_job", "result": match_job_description(command_text, kb_root=kb_root)}

    if "gate" in lower or "ready" in lower or "qualification" in lower:
        return {"action": "qualification_gate", "result": evaluate_gate(kb_root=kb_root)}

    # Default: FTS5 search across approved application knowledge
    results = search_kb(command_text, kb_root=kb_root, limit=8)
    return {"action": "search", "query": command_text, "matches": results}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="candidate-kb", description="Candidate Intelligence KB CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("build-index", help="Rebuild local SQLite FTS5 index from KB files")

    p_search = sub.add_parser("search", help="Search the KB via SQLite FTS5")
    p_search.add_argument("query")
    p_search.add_argument("--type", dest="types", action="append", help="Filter by record_type")
    p_search.add_argument("--confidentiality", default="approved_for_applications")
    p_search.add_argument("--verified-only", action="store_true")
    p_search.add_argument("--limit", type=int, default=8)

    p_sync_docs = sub.add_parser("sync-docs", help="Incrementally ingest new/modified documents in inputs/")
    p_sync_docs.add_argument("--force", action="store_true")

    sub.add_parser("sync-github", help="Incrementally refresh read-only GitHub repo metadata")

    p_match = sub.add_parser("match-job", help="Evaluate compatibility and retrieve evidence for a JD")
    p_match.add_argument("--jd-file", type=Path, help="Path to job description text/markdown file")
    p_match.add_argument("--jd-text", type=str, help="Inline job description text")

    p_role = sub.add_parser("role-profile", help="Output a specialized role profile")
    p_role.add_argument("slug", help="Role slug, e.g. ai-systems-engineer")

    p_conf = sub.add_parser("check-confidentiality", help="Scan draft text for confidential leakage")
    p_conf.add_argument("--file", type=Path)
    p_conf.add_argument("--text", type=str)

    p_claims = sub.add_parser("validate-claims", help="Validate claim IDs against evidence registry")
    p_claims.add_argument("claim_ids", nargs="+")

    sub.add_parser("gate-status", help="Inspect qualification gate before live applications")

    p_ask = sub.add_parser("ask", help="Run a natural-language KB command")
    p_ask.add_argument("prompt", nargs="+")

    args = parser.parse_args(argv)

    if args.cmd == "build-index":
        _print_json(build_index())
    elif args.cmd == "search":
        _print_json(
            search_kb(
                args.query,
                record_types=args.types,
                max_confidentiality=args.confidentiality,
                verified_only=args.verified_only,
                limit=args.limit,
            )
        )
    elif args.cmd == "sync-docs":
        res = sync_inputs(force=args.force)
        idx = build_index()
        _print_json({"sync": res, "index": idx})
    elif args.cmd == "sync-github":
        res = sync_github_incremental()
        idx = build_index()
        _print_json({"github_sync": res, "index": idx})
    elif args.cmd == "match-job":
        text = args.jd_file.read_text(encoding="utf-8") if args.jd_file else (args.jd_text or "")
        _print_json(match_job_description(text))
    elif args.cmd == "role-profile":
        _print_json(_load_role_profile(args.slug))
    elif args.cmd == "check-confidentiality":
        text = args.file.read_text(encoding="utf-8") if args.file else (args.text or "")
        _print_json({"findings": check_confidentiality(text)})
    elif args.cmd == "validate-claims":
        _print_json(validate_claims_against_kb(args.claim_ids))
    elif args.cmd == "gate-status":
        _print_json(evaluate_gate())
    elif args.cmd == "ask":
        _print_json(handle_natural_language(" ".join(args.prompt)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
