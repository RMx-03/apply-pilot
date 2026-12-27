"""Lightweight local SQLite FTS5 indexing and retrieval engine for the Knowledge Base."""

from __future__ import annotations

import json
import re
import sqlite3
from pathlib import Path
from typing import Any

import yaml

from kb import DB_PATH, KB_ROOT

CONFIDENTIALITY_LEVELS = {
    "publicly_shareable": 0,
    "approved_for_applications": 1,
    "internal_professional_context": 2,
    "confidential_restricted": 3,
}

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS kb_records (
    record_id TEXT PRIMARY KEY,
    record_type TEXT NOT NULL,
    title TEXT NOT NULL,
    body TEXT NOT NULL,
    tags TEXT NOT NULL,
    project_id TEXT,
    verification_status TEXT,
    confidence TEXT,
    confidentiality TEXT NOT NULL,
    source_path TEXT NOT NULL,
    metadata_json TEXT NOT NULL
);

CREATE VIRTUAL TABLE IF NOT EXISTS kb_fts USING fts5(
    record_id UNINDEXED,
    record_type,
    title,
    body,
    tags,
    project_id,
    tokenize='porter unicode61'
);
"""


def _sanitize_fts_query(raw_query: str) -> str:
    tokens = re.findall(r"[A-Za-z0-9_+#.-]+", raw_query)
    cleaned = []
    for tok in tokens:
        t = tok.strip(".-")
        if len(t) >= 2:
            cleaned.append(f'"{t}"')
    if not cleaned:
        return '""'
    return " OR ".join(cleaned[:18])


def _load_yaml(path: Path) -> Any:
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _collect_records(kb_root: Path) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []

    def add(
        record_id: str,
        record_type: str,
        title: str,
        body: str,
        tags: list[str] | str,
        source_path: Path,
        confidentiality: str = "approved_for_applications",
        project_id: str | None = None,
        verification_status: str | None = None,
        confidence: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> None:
        tag_str = ", ".join(tags) if isinstance(tags, list) else str(tags)
        records.append(
            {
                "record_id": record_id,
                "record_type": record_type,
                "title": title,
                "body": body,
                "tags": tag_str,
                "project_id": project_id or "",
                "verification_status": verification_status or "",
                "confidence": confidence or "",
                "confidentiality": confidentiality,
                "source_path": source_path.relative_to(kb_root).as_posix(),
                "metadata_json": json.dumps(metadata or {}, ensure_ascii=False),
            }
        )

    # 1. Profile files
    profile_dir = kb_root / "profile"
    if (profile_dir / "professional-summary.md").exists():
        p = profile_dir / "professional-summary.md"
        add(
            "profile:summary",
            "profile_summary",
            "Professional Summary",
            p.read_text(encoding="utf-8"),
            ["summary", "identity", "bio"],
            p,
            confidentiality="publicly_shareable",
        )

    if (profile_dir / "employment-history.yaml").exists():
        p = profile_dir / "employment-history.yaml"
        data = _load_yaml(p) or {}
        for role in data.get("roles", []):
            rid = role["id"]
            external_role = {k: v for k, v in role.items() if k != "internal_context"}
            body = json.dumps(external_role, ensure_ascii=False, indent=2)
            add(
                f"employment:{rid}",
                "employment",
                f"{role.get('company')} — {role.get('title')}",
                body,
                [role.get("company", ""), role.get("title", ""), role.get("employment_type", "")],
                p,
                confidentiality=role.get("confidentiality", "approved_for_applications"),
                verification_status=role.get("verification_status", "verified"),
                confidence=role.get("confidence", "high"),
                metadata=external_role,
            )

    if (profile_dir / "technical-skills.yaml").exists():
        p = profile_dir / "technical-skills.yaml"
        data = _load_yaml(p) or {}
        for domain in data.get("domains", []):
            dom_name = domain.get("domain", "")
            for skill in domain.get("skills", []):
                sname = skill.get("name", "")
                sid = re.sub(r"[^a-z0-9]+", "-", f"{dom_name}-{sname}".lower()).strip("-")
                body = (
                    f"Domain: {dom_name}\nSkill: {sname}\nDepth: {skill.get('depth')}\n"
                    f"Context: {skill.get('experience_context')}\nRecent: {skill.get('most_recent_use')}\n"
                    f"Implementation Evidence: {skill.get('implementation_evidence')}\n"
                    f"Accomplishments: {'; '.join(skill.get('accomplishments', []))}\n"
                    f"Interview Example: {skill.get('interview_example', '')}"
                )
                add(
                    f"skill:{sid}",
                    "skill",
                    f"{sname} ({dom_name})",
                    body,
                    [dom_name, sname, *skill.get("projects", [])],
                    p,
                    confidentiality="approved_for_applications",
                    verification_status=skill.get("verification_status", "verified"),
                    confidence=skill.get("confidence", "high"),
                    metadata={"domain": dom_name, **skill},
                )

    # 2. Individual project profiles
    proj_dir = kb_root / "projects" / "individual-project-profiles"
    if proj_dir.exists():
        for pf in sorted(proj_dir.glob("*.json")):
            proj = _load_json(pf)
            pid = proj["project_id"]
            variants = proj.get("descriptions", {})
            body_parts = [
                f"Project: {proj.get('name')} ({proj.get('industry')})",
                f"Business Problem: {proj.get('business_problem')}",
                f"Architecture: {proj.get('system_architecture')}",
                f"Role: {proj.get('role_and_responsibilities')}",
                f"Contributions: {'; '.join(proj.get('specific_contributions', []))}",
                f"Challenges: {'; '.join(proj.get('engineering_challenges', []))}",
                f"Decisions: {'; '.join(proj.get('technical_decisions_and_tradeoffs', []))}",
                f"Production: {proj.get('production_considerations')}",
                f"Security & Reliability: {proj.get('security_and_reliability')}",
                f"Testing: {proj.get('testing_methodology')}",
                f"Outcomes: {'; '.join(proj.get('measurable_outcomes', []))}",
                f"Recruiter Summary: {variants.get('recruiter_friendly', '')}",
                f"Technical Summary: {variants.get('technical_deep_dive', '')}",
            ]
            stack = proj.get("technology_stack", {})
            flat_stack = []
            if isinstance(stack, dict):
                for vals in stack.values():
                    if isinstance(vals, list):
                        flat_stack.extend(vals)
            elif isinstance(stack, list):
                flat_stack = stack

            add(
                f"project:{pid}",
                "project",
                proj.get("name", pid),
                "\n".join(body_parts),
                [proj.get("industry", ""), *flat_stack, *proj.get("role_fit", [])],
                pf,
                confidentiality=proj.get("confidentiality", "approved_for_applications"),
                project_id=pid,
                verification_status=proj.get("verification_status", "verified"),
                confidence=proj.get("confidence", "high"),
                metadata=proj,
            )

    # 3. Claims validation
    claims_path = kb_root / "evidence" / "claims-validation.json"
    if claims_path.exists():
        claims_data = _load_json(claims_path)
        for c in claims_data.get("claims", []):
            cid = c["claim_id"]
            conf = c.get("confidentiality", "approved_for_applications")
            if conf in ("publicly_shareable", "approved_for_applications"):
                body = (
                    f"Claim: {c.get('external_safe_phrasing') or c.get('claim')}\n"
                    f"Project: {c.get('project_id')}\n"
                    f"Period: {c.get('period')}\n"
                    f"Contribution Type: {c.get('contribution_type')}"
                )
            else:
                body = (
                    f"Claim: {c.get('claim')}\nProject: {c.get('project_id')}\n"
                    f"Source: {c.get('source')}\nReference: {c.get('supporting_reference')}\n"
                    f"Period: {c.get('period')}\nContribution Type: {c.get('contribution_type')}\n"
                    f"External Safe Summary: {c.get('external_safe_phrasing', '')}"
                )
            add(
                f"claim:{cid}",
                "claim",
                f"[{c.get('verification_status', '').upper()}] {(c.get('external_safe_phrasing') or c.get('claim', ''))[:110]}",
                body,
                [c.get("project_id", ""), c.get("contribution_type", ""), c.get("verification_status", "")],
                claims_path,
                confidentiality=conf,
                project_id=c.get("project_id"),
                verification_status=c.get("verification_status"),
                confidence=c.get("confidence"),
                metadata=c,
            )

    # 4. Achievements & STAR stories
    ach_path = kb_root / "accomplishments" / "achievement-bank.json"
    if ach_path.exists():
        ach_data = _load_json(ach_path)
        for a in ach_data.get("achievements", []):
            aid = a["achievement_id"]
            body = (
                f"{a.get('title')}\nCategory: {a.get('category')}\n"
                f"Summary: {a.get('summary')}\nImpact: {a.get('impact')}\n"
                f"External Bullet: {a.get('resume_bullet')}\n"
                f"Technologies: {', '.join(a.get('technologies', []))}"
            )
            add(
                f"achievement:{aid}",
                "achievement",
                a.get("title", aid),
                body,
                [a.get("category", ""), *a.get("technologies", []), *a.get("role_relevance", [])],
                ach_path,
                confidentiality=a.get("confidentiality", "approved_for_applications"),
                project_id=a.get("project_id"),
                verification_status=a.get("verification_status", "verified"),
                confidence=a.get("confidence", "high"),
                metadata=a,
            )

    stories_path = kb_root / "accomplishments" / "interview-stories.json"
    if stories_path.exists():
        st_data = _load_json(stories_path)
        for s in st_data.get("stories", []):
            sid = s["story_id"]
            star = s.get("star", {})
            body = (
                f"{s.get('title')}\n"
                f"Situation: {star.get('situation', '')}\n"
                f"Task: {star.get('task', '')}\n"
                f"Action: {star.get('action', '')}\n"
                f"Result: {star.get('result', '')}\n"
                f"Key Lessons: {s.get('takeaway', '')}"
            )
            add(
                f"story:{sid}",
                "interview_story",
                s.get("title", sid),
                body,
                [*s.get("themes", []), *s.get("technologies", [])],
                stories_path,
                confidentiality=s.get("confidentiality", "approved_for_applications"),
                project_id=s.get("project_id"),
                verification_status=s.get("verification_status", "verified"),
                confidence=s.get("confidence", "high"),
                metadata=s,
            )

    # 5. Screening answers
    screen_path = kb_root / "applications" / "screening-answer-bank.json"
    if screen_path.exists():
        sc_data = _load_json(screen_path)
        for q in sc_data.get("answers", []):
            qid = q["question_id"]
            body = (
                f"Question: {q.get('question')}\n"
                f"Variants: {'; '.join(q.get('question_variants', []))}\n"
                f"Answer: {q.get('answer')}\n"
                f"Short Answer: {q.get('short_answer', '')}"
            )
            add(
                f"screening:{qid}",
                "screening_answer",
                q.get("question", qid),
                body,
                [*q.get("tags", []), *q.get("supporting_claim_ids", [])],
                screen_path,
                confidentiality=q.get("confidentiality", "approved_for_applications"),
                verification_status=q.get("verification_status", "verified"),
                confidence=q.get("confidence", "high"),
                metadata=q,
            )

    # 6. Role-specific profiles
    roles_dir = kb_root / "applications" / "role-specific-profiles"
    if roles_dir.exists():
        for rf in sorted(roles_dir.glob("*.yaml")):
            rdata = _load_yaml(rf) or {}
            slug = rdata.get("role_slug", rf.stem)
            body = json.dumps(rdata, ensure_ascii=False, indent=2)
            add(
                f"role_profile:{slug}",
                "role_profile",
                rdata.get("role_title", slug),
                body,
                [slug, rdata.get("role_title", ""), *rdata.get("emphasized_skills", [])],
                rf,
                confidentiality="approved_for_applications",
                verification_status="verified",
                confidence="high",
                metadata=rdata,
            )

    # 7. Extracted input documents
    extracted_dir = kb_root / "index" / "extracted_docs"
    if extracted_dir.exists():
        for ef in sorted(extracted_dir.glob("*.json")):
            doc = _load_json(ef)
            add(
                f"input_doc:{doc['doc_id']}",
                "input_document",
                doc["relative_path"],
                doc.get("text", ""),
                [doc.get("category", ""), doc.get("file_type", "")],
                ef,
                confidentiality="internal_professional_context",
                metadata={k: v for k, v in doc.items() if k != "text"},
            )

    return records


def build_index(kb_root: Path = KB_ROOT, db_path: Path | None = None) -> dict[str, Any]:
    target_db = db_path or (kb_root / "index" / "knowledge_base.db")
    target_db.parent.mkdir(parents=True, exist_ok=True)
    records = _collect_records(kb_root)

    conn = sqlite3.connect(str(target_db))
    try:
        conn.executescript(SCHEMA_SQL)
        conn.execute("DELETE FROM kb_records")
        conn.execute("DELETE FROM kb_fts")

        for rec in records:
            conn.execute(
                """
                INSERT INTO kb_records (
                    record_id, record_type, title, body, tags, project_id,
                    verification_status, confidence, confidentiality, source_path, metadata_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["record_id"],
                    rec["record_type"],
                    rec["title"],
                    rec["body"],
                    rec["tags"],
                    rec["project_id"],
                    rec["verification_status"],
                    rec["confidence"],
                    rec["confidentiality"],
                    rec["source_path"],
                    rec["metadata_json"],
                ),
            )
            conn.execute(
                """
                INSERT INTO kb_fts (record_id, record_type, title, body, tags, project_id)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    rec["record_id"],
                    rec["record_type"],
                    rec["title"],
                    rec["body"],
                    rec["tags"],
                    rec["project_id"],
                ),
            )
        conn.commit()
    finally:
        conn.close()

    by_type: dict[str, int] = {}
    for r in records:
        by_type[r["record_type"]] = by_type.get(r["record_type"], 0) + 1
    return {"db_path": str(target_db), "total_records": len(records), "by_type": by_type}


def search_kb(
    query: str,
    *,
    kb_root: Path = KB_ROOT,
    db_path: Path | None = None,
    record_types: list[str] | None = None,
    max_confidentiality: str = "approved_for_applications",
    verified_only: bool = False,
    limit: int = 10,
) -> list[dict[str, Any]]:
    """Query the local SQLite FTS5 index with confidentiality and verification filters."""
    target_db = db_path or (kb_root / "index" / "knowledge_base.db")
    if not target_db.exists():
        build_index(kb_root=kb_root, db_path=target_db)

    fts_q = _sanitize_fts_query(query)
    if fts_q == '""':
        return []

    max_level = CONFIDENTIALITY_LEVELS.get(max_confidentiality, 1)
    allowed_conf = [k for k, v in CONFIDENTIALITY_LEVELS.items() if v <= max_level]

    sql = """
        SELECT r.record_id, r.record_type, r.title, r.body, r.tags, r.project_id,
               r.verification_status, r.confidence, r.confidentiality, r.source_path,
               r.metadata_json, bm25(kb_fts, 1.0, 4.0, 2.0, 3.0, 2.0) AS rank
        FROM kb_fts
        JOIN kb_records r ON kb_fts.record_id = r.record_id
        WHERE kb_fts MATCH ?
    """
    params: list[Any] = [fts_q]

    placeholders = ",".join("?" for _ in allowed_conf)
    sql += f" AND r.confidentiality IN ({placeholders})"
    params.extend(allowed_conf)

    if record_types:
        rt_ph = ",".join("?" for _ in record_types)
        sql += f" AND r.record_type IN ({rt_ph})"
        params.extend(record_types)

    if verified_only:
        sql += " AND r.verification_status IN ('verified', 'corroborated')"

    sql += " ORDER BY rank ASC LIMIT ?"
    params.append(limit)

    conn = sqlite3.connect(str(target_db))
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(sql, params).fetchall()
    finally:
        conn.close()

    results = []
    for row in rows:
        item = dict(row)
        item["metadata"] = json.loads(item.pop("metadata_json"))
        results.append(item)
    return results
