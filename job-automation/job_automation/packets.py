"""Application packet builder with the original résumé, tailored cover letter, and ATS field map."""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from job_automation import PACKETS_DIR
from job_automation.db import ApplicationDB
from job_automation.human_writer import humanize_text
from job_automation.kb_bridge import CandidateKB
from job_automation.pdf_resume import generate_cover_letter_pdf
from job_automation.resume_fit import MIN_RESUME_FIT, load_original_resume, require_resume_fit
from job_automation.scoring import evaluate_job


class ConfidentialityViolationError(RuntimeError):
    """Raised if any generated employer-facing text contains restricted/confidential terms."""


def _slugify(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (value or "").lower()).strip("-")[:48] or "job"


def _sanitize_human_prose(text: str) -> str:
    return humanize_text(text or "")


def _build_cover_letter_paragraphs(
    *,
    personal: dict[str, Any],
    company: str,
    title: str,
    match_report: dict[str, Any],
    jd_text: str = "",
) -> list[str]:
    matched_list = ", ".join(match_report.get("matched_verified_skills", [])[:6]) or "Python, FastAPI, PostgreSQL, and AI systems"
    low = f"{title}\n{jd_text}".lower()
    h = (personal.get("drafting_highlights") or {})
    years = str(h.get("years_phrase") or "several years")
    country = str((personal.get("location") or {}).get("country") or "remote")

    p1 = (
        f"Hello {company} team,\n\n"
        f"I am applying for the {title} role. I have spent {years} building production backend "
        f"and AI systems closely aligned to {matched_list}."
    )

    if any(k in low for k in ("java", "spring", "oracle", "enterprise", "multi-tenant", "gateway")):
        p2 = str(h.get("cover_letter_p2_java") or h.get("proof_java_spring") or h.get("general_summary") or "")
    elif any(k in low for k in ("rag", "ocr", "document", "celery", "voice", "tts", "analytics")):
        p2 = str(h.get("cover_letter_p2_rag") or h.get("proof_rag_voice") or h.get("general_summary") or "")
    else:
        p2 = str(h.get("cover_letter_p2_default") or h.get("proof_default_even") or h.get("general_summary") or "")

    if any(k in low for k in ("rag", "voice", "tts", "node", "express", "cloud run", "gcp", "edtech")):
        p3 = str(h.get("cover_letter_p3_rag") or h.get("proof_rag_voice") or "")
    elif any(k in low for k in ("full stack", "fullstack", "react", "typescript", "next.js", "websocket")):
        p3 = str(h.get("cover_letter_p3_fullstack") or h.get("proof_fullstack") or "")
    else:
        p3 = str(h.get("cover_letter_p3_default") or h.get("proof_payments_workflows") or "")

    links = personal.get("links") or {}
    footer = " | ".join(x for x in (links.get("github", ""), links.get("linkedin", "")) if x)
    p4 = (
        f"I work remotely from {country}, have a 30 day notice period, and would be glad to talk about how I can help "
        f"the team at {company}.\n\n"
        f"Thanks,\n{personal.get('full_name', 'Candidate')}" + (f"\n{footer}" if footer else "")
    )
    return [_sanitize_human_prose(p) for p in [p1, p2, p3, p4] if p.strip()]


STOPWORDS = {
    "what", "is", "are", "was", "were", "your", "you", "the", "and", "for", "with", "that",
    "this", "from", "have", "has", "about", "tell", "describe", "please", "share", "give",
    "how", "why", "when", "where", "which", "would", "could", "should", "can", "any", "our",
    "non", "team", "work", "working", "role", "job", "position", "company", "experience",
}


def _meaningful_tokens(text: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]{3,}", (text or "").lower()) if t not in STOPWORDS}


def _answer_custom_questions(
    kb: CandidateKB,
    db: ApplicationDB,
    job: dict[str, Any],
    comp_rec: dict[str, Any],
    custom_questions: list[str],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    personal = kb.personal_details()
    prefs = kb.career_preferences()
    edu = kb.education()
    bank = kb.screening_answers()
    loc = personal.get("location") or {}
    loc_display = loc.get("display") or f"{loc.get('city', '')}, {loc.get('country', '')}".strip(" ,") or "remote"
    notice_days = prefs.get("notice_period", {}).get("days", 30)

    answered: list[dict[str, Any]] = []
    queued: list[dict[str, Any]] = []

    base_qa = [
        (
            f"Why are you a strong fit for {job['title']} at {job['company']}?",
            next((a["answer"] for a in bank if a["question_id"] == "SCR-008"), ""),
            "SCR-008",
        ),
        (
            "What is your notice period / earliest start date?",
            f"{notice_days} days (not currently serving notice).",
            "profile:career-preferences",
        ),
        (
            "What are your compensation expectations?",
            f"{comp_rec.get('target_label', 'Role-calibrated')} - {comp_rec.get('rationale', '')}",
            "compensation:dynamic_engine",
        ),
        (
            "Are you comfortable working remotely?",
            f"Yes. I am based in {loc_display} and targeting remote roles (full-time or contract).",
            "profile:career-preferences",
        ),
    ]
    for q, ans, src in base_qa:
        answered.append({"question": q, "answer": _sanitize_human_prose(ans), "source": src, "verified": True})

    for cq in custom_questions:
        q_low = cq.lower()
        if any(k in q_low for k in ("salary", "compensation", "ctc", "pay", "rate")):
            answered.append(
                {
                    "question": cq,
                    "answer": comp_rec.get("target_label", "Open to market-calibrated package"),
                    "source": "compensation:dynamic_engine",
                    "verified": True,
                }
            )
            continue
        if any(k in q_low for k in ("notice", "start date", "when can you start", "availability")):
            answered.append(
                {
                    "question": cq,
                    "answer": f"{notice_days} days notice period (not currently serving).",
                    "source": "profile:personal-details",
                    "verified": True,
                }
            )
            continue
        if any(k in q_low for k in ("degree", "university", "graduation", "education", "gpa", "cgpa")):
            inst = (edu.get("institutions") or [{}])[0]
            answered.append(
                {
                    "question": cq,
                    "answer": (
                        f"{inst.get('degree', '')}, {inst.get('institution', '')} "
                        f"({inst.get('start_year', '')}-{inst.get('graduation_year', '')}), "
                        f"GPA {inst.get('gpa', '')}/{inst.get('gpa_scale', '10.0')} "
                        f"[Note: submit education only when compulsory]."
                    ),
                    "source": "profile:education",
                    "verified": True,
                }
            )
            continue
        if any(k in q_low for k in ("github", "portfolio", "linkedin")):
            links = personal.get("links", {})
            answered.append(
                {
                    "question": cq,
                    "answer": f"GitHub: {links.get('github', '')} | LinkedIn: {links.get('linkedin', '')} | Portfolio: {links.get('portfolio', '')}",
                    "source": "profile:personal-details",
                    "verified": True,
                }
            )
            continue

        q_tokens = _meaningful_tokens(cq)
        hits = kb.search(cq, record_types=["screening_answer", "achievement", "project"], verified_only=True, limit=3)
        matched_hit = None
        for h in hits:
            h_tokens = _meaningful_tokens(f"{h.get('title', '')} {h.get('tags', '')} {h.get('body', '')[:400]}")
            overlap = q_tokens & h_tokens
            if overlap and (len(overlap) >= 2 or (len(q_tokens) <= 3 and len(overlap) >= 1)):
                matched_hit = h
                break

        if matched_hit:
            meta = matched_hit.get("metadata", {})
            ans_text = (
                meta.get("answer")
                or meta.get("descriptions", {}).get("screening_answer")
                or meta.get("summary")
                or matched_hit["body"][:500]
            )
            answered.append({"question": cq, "answer": ans_text, "source": matched_hit["record_id"], "verified": True})
        else:
            q_rec = db.enqueue_question(job["job_id"], cq, context=f"{job['company']} - {job['title']}")
            queued.append(q_rec)

    return answered, queued


def prepare_application_packet(
    db: ApplicationDB,
    kb: CandidateKB,
    job_id: str,
    *,
    custom_questions: list[str] | None = None,
    packets_root: Path = PACKETS_DIR,
    allow_blocked_override: bool = False,
    min_resume_fit: float = MIN_RESUME_FIT,
) -> dict[str, Any]:
    """Execute the verified application packet pipeline."""
    gate = kb.gate_status()
    if not gate["live_submission_allowed"]:
        raise PermissionError("Qualification gate is locked. Approve candidate profile before generating packets.")

    job = db.get_job(job_id)
    if not job:
        raise KeyError(f"Job '{job_id}' not found.")

    existing_org_job = db.active_job_for_company(
        job["company"],
        exclude_job_id=job_id,
        apply_url=job.get("apply_url") or job.get("url") or "",
    )
    if existing_org_job and not allow_blocked_override:
        raise ValueError(
            f"Blocked by 1-role-per-organization policy: '{existing_org_job['title']}' ({existing_org_job['job_id']}, "
            f"status={existing_org_job['status']}) is already active for {job['company']}."
        )

    ev = evaluate_job(kb, job)
    job = db.update_score(
        job_id,
        score=ev["compatibility_score"],
        role_profile=ev["recommended_role_profile"],
        policy_eligible=ev["policy_eligible"],
        policy_reasons=ev["policy_reasons"],
        match_report=ev["match_report"],
        comp_recommendation=ev["comp_recommendation"],
        remote_type=ev["remote_type"],
    ) or job

    if not ev["policy_eligible"] and not allow_blocked_override:
        raise ValueError(f"Job blocked by candidate policy gates: {ev['policy_reasons']}")

    original_resume = load_original_resume(kb)
    resume_match = require_resume_fit(original_resume, job.get("jd_text", ""), threshold=min_resume_fit)
    personal = kb.personal_details()
    prefs = kb.career_preferences()
    edu = kb.education()
    loc = personal.get("location") or {}
    wauth = personal.get("work_authorization") or {}
    demo = personal.get("demographics") or {}
    emp_exp = prefs.get("expected_compensation") or {}
    cur_comp = prefs.get("current_compensation") or {}
    role_slug = ev["recommended_role_profile"]

    slug = f"{_slugify(job['company'])}-{_slugify(job['title'])}-{job_id[-6:]}"
    packet_dir = packets_root / slug
    packet_dir.mkdir(parents=True, exist_ok=True)

    cover_paras = _build_cover_letter_paragraphs(
        personal=personal,
        company=job["company"],
        title=job["title"],
        match_report=ev["match_report"],
        jd_text=job.get("jd_text", ""),
    )
    cover_md = "\n\n".join(cover_paras)

    answered_qa, queued_qa = _answer_custom_questions(
        kb, db, job, ev["comp_recommendation"], custom_questions or []
    )

    claim_ids = [
        c["id"].replace("claim:", "")
        for c in ev["match_report"].get("supporting_claims", [])
        if c.get("id", "").startswith("claim:")
    ]
    claim_check = kb.validate_claims(claim_ids)

    all_generated_text = "\n".join([cover_md, *[a["answer"] for a in answered_qa]])
    leaks = kb.check_confidential(all_generated_text)
    if leaks:
        raise ConfidentialityViolationError(f"Confidential leakage blocked in generated packet: {leaks}")

    resume_filename = kb.resume_filename()
    resume_pdf = packet_dir / resume_filename
    resume_pdf.write_bytes(original_resume.pdf)

    cover_pdf = packet_dir / "Cover_Letter.pdf"
    generate_cover_letter_pdf(
        cover_pdf,
        personal=personal,
        company=job["company"],
        title=job["title"],
        body_paragraphs=cover_paras,
    )
    (packet_dir / "cover_letter.md").write_text(cover_md, encoding="utf-8")

    full_name = str(personal.get("full_name") or "Candidate").strip()
    name_parts = full_name.split()
    first_name = str(personal.get("first_name") or (name_parts[0] if name_parts else "")).strip()
    last_name = str(personal.get("last_name") or (" ".join(name_parts[1:]) if len(name_parts) > 1 else "")).strip()
    inst = (edu.get("institutions") or [{}])[0]
    highlights = kb.drafting_highlights()
    contact = personal.get("contact") or {}

    ats_fields = {
        "full_name": full_name,
        "first_name": first_name,
        "last_name": last_name,
        "email": contact.get("email", ""),
        "phone": contact.get("phone", ""),
        "phone_national": contact.get("phone_national", re.sub(r"\D+", "", str(contact.get("phone", "")))[-10:]),
        "city": loc.get("city", ""),
        "state": loc.get("state", ""),
        "country": loc.get("country", ""),
        "timezone": loc.get("timezone", "UTC"),
        "location": loc.get("display") or f"{loc.get('city', '')}, {loc.get('country', '')}".strip(" ,"),
        "timezone_label": loc.get("timezone_label") or loc.get("display", ""),
        "country_of_residence": loc.get("country", ""),
        "passport_country": wauth.get("passport_country", loc.get("country", "")),
        "nationality": wauth.get("nationality", ""),
        "right_to_work_source": wauth.get("right_to_work_source", "Citizen"),
        "over_18": "Yes" if wauth.get("over_18", True) else "No",
        "legally_authorized_in_residence": "Yes" if wauth.get("legally_authorized_in_residence", True) else "No",
        "requires_visa_sponsorship": "No" if not wauth.get("requires_visa_sponsorship", False) else "Yes",
        "pronouns": demo.get("pronouns", "Prefer not to say"),
        "gender": demo.get("gender", "Prefer not to say"),
        "veteran_status": demo.get("veteran_status", "Not a veteran"),
        "race_ethnicity": demo.get("race_ethnicity", "Prefer not to say"),
        "linkedin_url": personal.get("links", {}).get("linkedin", ""),
        "github_url": personal.get("links", {}).get("github", ""),
        "portfolio_url": personal.get("links", {}).get("portfolio", ""),
        "current_company": personal.get("current_company", ""),
        "current_title": personal.get("current_title", ""),
        "english_level": personal.get("english_level", "C1"),
        "english_proficiency": personal.get("english_proficiency", "Fluent (C2)"),
        "seniority_level": personal.get("seniority_level", "Mid-Level"),
        "years_of_experience_primary": str(personal.get("years_of_experience_primary", "2")),
        "years_of_experience_secondary": str(personal.get("years_of_experience_secondary", "1")),
        "years_of_experience_foundational": str(personal.get("years_of_experience_foundational", "1")),
        "years_of_experience_whole": str(personal.get("years_of_experience_whole", "2")),
        "months_of_experience_part": str(personal.get("months_of_experience_part", "0")),
        "notice_period": (prefs.get("notice_period") or {}).get("display", "30 days"),
        "notice_period_days": str((prefs.get("notice_period") or {}).get("days", 30)),
        "work_mode": "Remote only",
        "current_compensation": cur_comp.get("label", ""),
        "current_ctc_inr_numeric": str(cur_comp.get("amount_inr_annual", "")),
        "current_ctc_lakhs": str(round(float(cur_comp.get("amount_inr_annual", 0)) / 100000)) if cur_comp.get("amount_inr_annual") else "",
        "expected_compensation": ev["comp_recommendation"].get("target_label", ""),
        "expected_ctc_inr_numeric": str(emp_exp.get("default_inr_numeric", "")),
        "expected_ctc_lakhs": str(emp_exp.get("default_inr_lakhs", "")),
        "expected_usd_annual": str(emp_exp.get("default_usd_annual", "")),
        "current_usd_annual": str(emp_exp.get("default_usd_current_annual", "")),
        "expected_usd_monthly": str(emp_exp.get("default_usd_monthly", "")),
        "current_usd_monthly": str(emp_exp.get("default_usd_current_monthly", "")),
        "expected_eur_annual_label": str(emp_exp.get("default_eur_annual_label", "")),
        "expected_hourly_usd": str(emp_exp.get("default_hourly_usd", "")),
        "work_samples": highlights.get("work_samples", ""),
        "open_source_projects": highlights.get("open_source_projects", ""),
        "general_summary": highlights.get("general_summary", ""),
        "async_remote_experience": (highlights.get("subjective_answers") or {}).get("remote_async", ""),
        "resume_filename": resume_filename,
        "resume_pdf_path": str(resume_pdf),
        "cover_letter_pdf_path": str(cover_pdf),
        "cover_letter_text": cover_md,
        "education_compulsory_only": {
            "policy": "compulsory_fields_only",
            "institution": inst.get("institution", ""),
            "degree": inst.get("degree", ""),
            "start_year": inst.get("start_year", ""),
            "graduation_year": inst.get("graduation_year", ""),
            "gpa": f"{inst.get('gpa', '')}/{inst.get('gpa_scale', '10.0')}" if inst.get("gpa") else "",
        },
        "screening_answers": answered_qa,
    }
    (packet_dir / "ats_fields.json").write_text(json.dumps(ats_fields, indent=2, ensure_ascii=False), encoding="utf-8")
    (packet_dir / "screening_answers.json").write_text(json.dumps(answered_qa, indent=2, ensure_ascii=False), encoding="utf-8")

    review_md = [
        f"# Application Packet - {job['company']} | {job['title']}",
        f"- **Job ID:** `{job['job_id']}`",
        f"- **Apply URL:** {job.get('apply_url') or job.get('url') or 'N/A'}",
        f"- **ATS Type:** `{job.get('ats_type')}`",
        f"- **Compatibility Score:** `{ev['compatibility_score']}/100` | **Role Profile:** `{role_slug}`",
        f"- **Remote Classification:** `{ev['remote_type']}`",
        f"- **Dynamic Compensation Target:** {ev['comp_recommendation'].get('target_label')}",
        f"- **Compensation Rationale:** {ev['comp_recommendation'].get('rationale')}",
        f"- **Confidentiality Check:** PASSED (0 leaks)",
        f"- **Claims Validated:** {len(claim_check['approved'])} approved, {len(claim_check['blocked'])} blocked",
        f"- **Original Résumé PDF:** `{resume_pdf.name}`",
        f"- **Résumé fit:** {resume_match['score']:g}% (minimum {resume_match['threshold']}%)",
        f"- **Cover Letter PDF:** `{cover_pdf.name}`",
        "",
        "## Matched Verified Skills",
        ", ".join(ev["match_report"].get("matched_verified_skills", [])) or "General alignment",
        "",
        "## Honest Gaps / Stretch Areas",
        *([f"- {g}" for g in ev["match_report"].get("potential_gaps", [])] or ["- None flagged"]),
        "",
        "## Ready-to-Use Screening Answers",
    ]
    for item in answered_qa:
        review_md.append(f"### {item['question']}\n{item['answer']}\n*(Source: `{item['source']}`)*\n")
    if queued_qa:
        review_md.append("## Queued Clarification Questions (Answer in Dashboard before Submit)")
        for q in queued_qa:
            review_md.append(f"- [#{q['question_id']}] {q['question']}")

    (packet_dir / "application_packet.md").write_text("\n".join(review_md), encoding="utf-8")

    db.set_status(job_id, "packet_ready", packet_dir=str(packet_dir))
    db.log_event(job_id, "packet_generated", f"Generated verified packet & PDFs in {packet_dir.name}")

    return {
        "job_id": job_id,
        "packet_dir": str(packet_dir),
        "resume_pdf": str(resume_pdf),
        "resume_fit": resume_match,
        "cover_letter_pdf": str(cover_pdf),
        "role_profile": role_slug,
        "compatibility_score": ev["compatibility_score"],
        "comp_recommendation": ev["comp_recommendation"],
        "confidentiality_passed": True,
        "claims_validated": claim_check,
        "answered_questions": len(answered_qa),
        "queued_clarifications": queued_qa,
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }
