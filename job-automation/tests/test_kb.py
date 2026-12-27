"""Smoke tests for the generalized Apply Pilot knowledge base package."""

from __future__ import annotations

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from kb import KB_ROOT
from kb.gate import evaluate_gate
from kb.index import build_index, search_kb
from kb.matcher import check_confidentiality, validate_claims_against_kb


def test_example_kb_gate_and_confidentiality(tmp_path: Path):
    gate = evaluate_gate(KB_ROOT)
    assert gate["live_submission_allowed"] is True

    assert check_confidentiality("This mentions Acme Confidential Client.", kb_root=KB_ROOT)
    assert check_confidentiality("Clean engineering summary using FastAPI and PostgreSQL.", kb_root=KB_ROOT) == []

    db_path = tmp_path / "kb.db"
    build_index(kb_root=KB_ROOT, db_path=db_path)
    hits = search_kb("FastAPI PostgreSQL", kb_root=KB_ROOT, db_path=db_path, limit=3)
    assert len(hits) >= 1

    res = validate_claims_against_kb(["CLM-GW-001"], kb_root=KB_ROOT)
    assert res["all_valid"] is True
