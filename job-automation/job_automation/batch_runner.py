"""Fully Automated Batch Runner — enforces 20-app / 60-minute circuit breakers, 1-role-per-org, and single-tab hygiene."""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from job_automation import PACKETS_DIR, SCREENSHOTS_DIR
from job_automation.ats_filler import prefill_ats_form
from job_automation.db import ApplicationDB
from job_automation.kb_bridge import CandidateKB
from job_automation.packets import prepare_application_packet
from job_automation.resume_fit import MIN_RESUME_FIT, load_original_resume
from job_automation.scoring import MIN_COMPATIBILITY_SCORE

DEFAULT_MAX_BATCH = 20
DEFAULT_MAX_MINUTES = 60


@dataclass
class BatchConfig:
    max_applications: int = DEFAULT_MAX_BATCH
    max_duration_minutes: int = DEFAULT_MAX_MINUTES
    auto_submit: bool = True
    skip_captcha_or_email_code_portals: bool = True
    close_tab_after_submit: bool = True
    min_score: float = MIN_COMPATIBILITY_SCORE
    min_resume_fit: float = MIN_RESUME_FIT
    job_ids: frozenset[str] | None = None
    headless: bool = False


def run_automated_batch(
    db: ApplicationDB,
    kb: CandidateKB,
    *,
    config: BatchConfig | None = None,
    packets_root: Path = PACKETS_DIR,
    screenshots_dir: Path = SCREENSHOTS_DIR,
) -> dict[str, Any]:
    """Process eligible shortlisted roles up to max_applications or max_duration_minutes, 1 role per org."""
    cfg = config or BatchConfig()
    gate = kb.gate_status()
    if not gate["live_submission_allowed"]:
        raise PermissionError("Qualification gate is locked.")

    original_resume = load_original_resume(kb)
    start_ts = time.monotonic()
    deadline_secs = cfg.max_duration_minutes * 60

    submitted: list[dict[str, Any]] = []
    paused_or_blocked: list[dict[str, Any]] = []
    skipped_same_org: list[str] = []
    stop_reason = "queue_exhausted"

    candidates = []
    filtered_for_resume_fit = 0
    for job in db.list_jobs(eligible_only=True, min_score=cfg.min_score, limit=-1):
        if cfg.job_ids is not None and job["job_id"] not in cfg.job_ids:
            continue
        if job["status"] in ("submitted", "interviewing", "offer", "rejected", "blocked"):
            continue
        if job["status"] == "skipped" and not (job.get("notes") or "").startswith("Skipped: 1-role-per-organization"):
            continue
        if not (job.get("apply_url") or job.get("url")):
            continue
        fit = original_resume.match(job.get("jd_text", ""), threshold=cfg.min_resume_fit)
        if not fit["passes"]:
            filtered_for_resume_fit += 1
            continue
        candidates.append((fit["score"], job))

    # Keep the existing compatibility order as the tie breaker.
    candidates.sort(key=lambda candidate: candidate[0], reverse=True)
    for _, job in candidates:
        if len(submitted) >= cfg.max_applications:
            stop_reason = f"reached_batch_limit_{cfg.max_applications}"
            break
        if (time.monotonic() - start_ts) >= deadline_secs:
            stop_reason = f"reached_time_limit_{cfg.max_duration_minutes}m"
            break

        # Enforce 1-role-per-org strictly
        existing = db.active_job_for_company(
            job["company"], exclude_job_id=job["job_id"], apply_url=job.get("apply_url") or job["url"]
        )
        if existing:
            skipped_same_org.append(f"{job['company']} — {job['title']} (already active: {existing['title']})")
            continue

        try:
            if not job.get("packet_dir") or not (Path(job["packet_dir"]) / "ats_fields.json").exists():
                prepare_application_packet(db, kb, job["job_id"], packets_root=packets_root, min_resume_fit=cfg.min_resume_fit)

            res = prefill_ats_form(
                db,
                kb,
                job["job_id"],
                headless=cfg.headless,
                auto_submit=cfg.auto_submit,
                skip_captcha_or_email_code=cfg.skip_captcha_or_email_code_portals,
                close_tab_after_submit=cfg.close_tab_after_submit,
                screenshots_dir=screenshots_dir,
                min_resume_fit=cfg.min_resume_fit,
            )
            if res.get("submitted"):
                submitted.append({"job_id": job["job_id"], "company": job["company"], "title": job["title"], "status": res["status"]})
            else:
                paused_or_blocked.append({"job_id": job["job_id"], "company": job["company"], "title": job["title"], "status": res["status"], "reason": res.get("reason") or res.get("instructions")})
        except Exception as exc:
            paused_or_blocked.append({"job_id": job["job_id"], "company": job["company"], "title": job["title"], "status": "error", "reason": str(exc)})

    elapsed_min = round((time.monotonic() - start_ts) / 60.0, 2)
    return {
        "stop_reason": stop_reason,
        "elapsed_minutes": elapsed_min,
        "submitted_count": len(submitted),
        "max_applications": cfg.max_applications,
        "max_duration_minutes": cfg.max_duration_minutes,
        "minimum_resume_fit": cfg.min_resume_fit,
        "filtered_for_resume_fit": filtered_for_resume_fit,
        "submitted": submitted,
        "paused_or_blocked": paused_or_blocked,
        "skipped_same_org": skipped_same_org,
    }
