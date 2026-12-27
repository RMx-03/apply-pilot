"""Bridge to the Candidate Intelligence Knowledge Base (read-only queries + approved answer persistence)."""

from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from job_automation import KB_ROOT, WORKSPACE_ROOT

if str(WORKSPACE_ROOT) not in sys.path:
    sys.path.insert(0, str(WORKSPACE_ROOT))

from kb.gate import evaluate_gate  # type: ignore  # noqa: E402
from kb.index import build_index, search_kb  # type: ignore  # noqa: E402
from kb.matcher import (  # type: ignore  # noqa: E402
    check_confidentiality,
    match_job_description,
    validate_claims_against_kb,
)


def _read_yaml(path: Path) -> dict[str, Any]:
    return yaml.safe_load(path.read_text(encoding="utf-8")) or {}


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


class CandidateKB:
    """Typed accessor over ../candidate-intelligence/."""

    def __init__(self, kb_root: Path = KB_ROOT) -> None:
        self.kb_root = kb_root

    def gate_status(self) -> dict[str, Any]:
        return evaluate_gate(self.kb_root)

    def personal_details(self) -> dict[str, Any]:
        return _read_yaml(self.kb_root / "profile" / "personal-details.yaml")

    def mailing_address(self) -> dict[str, str]:
        path = self.kb_root / "profile" / "mailing-address.local.yaml"
        return _read_yaml(path) if path.exists() else {}

    def employment_history(self) -> dict[str, Any]:
        return _read_yaml(self.kb_root / "profile" / "employment-history.yaml")

    def education(self) -> dict[str, Any]:
        return _read_yaml(self.kb_root / "profile" / "education.yaml")

    def career_preferences(self) -> dict[str, Any]:
        return _read_yaml(self.kb_root / "profile" / "career-preferences.yaml")

    def technical_skills(self) -> dict[str, Any]:
        return _read_yaml(self.kb_root / "profile" / "technical-skills.yaml")

    def compensation_preferences(self) -> dict[str, Any]:
        p = self.kb_root / "applications" / "compensation-preferences.yaml"
        return _read_yaml(p) if p.exists() else {}

    def role_profile(self, role_slug: str) -> dict[str, Any]:
        p = self.kb_root / "applications" / "role-specific-profiles" / f"{role_slug}.yaml"
        if not p.exists():
            p = self.kb_root / "applications" / "role-specific-profiles" / "ai-systems-engineer.yaml"
        return _read_yaml(p)

    def project_profile(self, project_id: str) -> dict[str, Any] | None:
        p = self.kb_root / "projects" / "individual-project-profiles" / f"{project_id}.json"
        return _read_json(p) if p.exists() else None

    def all_projects(self) -> list[dict[str, Any]]:
        proj_dir = self.kb_root / "projects" / "individual-project-profiles"
        out: list[dict[str, Any]] = []
        if proj_dir.exists():
            for pf in sorted(proj_dir.glob("*.json")):
                out.append(_read_json(pf))
        return out

    def screening_answers(self) -> list[dict[str, Any]]:
        data = _read_json(self.kb_root / "applications" / "screening-answer-bank.json")
        return data.get("answers", [])

    def achievements(self) -> list[dict[str, Any]]:
        data = _read_json(self.kb_root / "accomplishments" / "achievement-bank.json")
        return data.get("achievements", [])

    def match_jd(self, jd_text: str) -> dict[str, Any]:
        return match_job_description(jd_text, kb_root=self.kb_root)

    def search(
        self,
        query: str,
        *,
        record_types: list[str] | None = None,
        verified_only: bool = True,
        limit: int = 8,
    ) -> list[dict[str, Any]]:
        return search_kb(
            query,
            kb_root=self.kb_root,
            record_types=record_types,
            max_confidentiality="approved_for_applications",
            verified_only=verified_only,
            limit=limit,
        )

    def resume_filename(self) -> str:
        personal = self.personal_details()
        configured = str(personal.get("resume_filename") or "").strip()
        if configured:
            return configured
        resumes_dir = self.kb_root / "inputs" / "resumes"
        if resumes_dir.exists():
            pdfs = sorted(p.name for p in resumes_dir.glob("*.pdf") if p.is_file())
            if pdfs:
                return pdfs[0]
        return "resume.pdf"

    def drafting_highlights(self) -> dict[str, Any]:
        return self.personal_details().get("drafting_highlights") or {}

    def check_confidential(self, text: str) -> list[dict[str, str]]:
        return check_confidentiality(text, kb_root=self.kb_root)

    def validate_claims(self, claim_ids: list[str]) -> dict[str, Any]:
        return validate_claims_against_kb(claim_ids, kb_root=self.kb_root)

    def persist_approved_screening_answer(
        self,
        question: str,
        answer: str,
        tags: list[str] | None = None,
    ) -> dict[str, Any]:
        """Persist a candidate-approved clarification answer into the KB for future reuse (Section 11)."""
        leaks = check_confidentiality(answer)
        if leaks:
            raise ValueError(f"Refusing to persist answer with confidential content: {leaks}")

        bank_path = self.kb_root / "applications" / "screening-answer-bank.json"
        data = _read_json(bank_path)
        answers = data.setdefault("answers", [])

        next_num = len(answers) + 1
        qid = f"SCR-{next_num:03d}"
        existing_ids = {a.get("question_id") for a in answers}
        while qid in existing_ids:
            next_num += 1
            qid = f"SCR-{next_num:03d}"

        record = {
            "question_id": qid,
            "question": question.strip(),
            "question_variants": [],
            "short_answer": answer.strip()[:280],
            "answer": answer.strip(),
            "tags": tags or ["candidate_approved", "custom_screening"],
            "supporting_claim_ids": [],
            "verification_status": "verified",
            "confidence": "high",
            "confidentiality": "approved_for_applications",
            "added_at": datetime.now(timezone.utc).isoformat(),
        }
        answers.append(record)
        bank_path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        build_index(kb_root=self.kb_root)
        return record
