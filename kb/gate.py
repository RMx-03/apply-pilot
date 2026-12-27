"""Qualification gate enforcement (Section 13) before live job application submission."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from kb import KB_ROOT

DEFAULT_GATE_PATH = KB_ROOT / "profile" / "qualification-gate.yaml"


def load_gate(kb_root: Path = KB_ROOT) -> dict[str, Any]:
    path = kb_root / "profile" / "qualification-gate.yaml"
    if not path.exists():
        return {
            "live_submission_enabled": False,
            "checks": {},
            "blocking_items": ["qualification-gate.yaml missing"],
        }
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def evaluate_gate(kb_root: Path = KB_ROOT) -> dict[str, Any]:
    gate = load_gate(kb_root)
    checks = gate.get("checks", {})
    incomplete = [k for k, v in checks.items() if not v.get("passed", False)]
    all_passed = bool(checks) and len(incomplete) == 0
    user_approved = bool(gate.get("candidate_reviewed_and_approved", False))
    live_allowed = bool(gate.get("live_submission_enabled", False)) and all_passed and user_approved
    return {
        "live_submission_allowed": live_allowed,
        "all_automated_checks_passed": all_passed,
        "candidate_reviewed_and_approved": user_approved,
        "incomplete_checks": incomplete,
        "checks": checks,
        "blocking_items": gate.get("blocking_items", []),
    }
