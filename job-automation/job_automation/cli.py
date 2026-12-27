"""CLI entry point for the Assistive Job Application Automation workflow."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import uvicorn

from job_automation.ats_filler import prefill_ats_form
from job_automation.batch_runner import BatchConfig, run_automated_batch
from job_automation.db import ApplicationDB
from job_automation.discovery import run_discovery
from job_automation.discovery.manual import fetch_jd_from_url, import_jd_file, import_manual_jd
from job_automation.email_tracker import check_application_emails
from job_automation.kb_bridge import CandidateKB
from job_automation.packets import prepare_application_packet
from job_automation.resume_fit import MIN_RESUME_FIT
from job_automation.scoring import MIN_COMPATIBILITY_SCORE, evaluate_job


def _out(obj: Any) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="job-auto", description="Assistive Job Application Automation CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_disc = sub.add_parser("discover", help="Discover and score jobs across configured channels")
    p_disc.add_argument(
        "--channels",
        nargs="+",
        default=["remote_apis", "ats_boards", "gmail"],
        choices=["remote_apis", "ats_boards", "gmail", "interactive"],
    )

    p_add = sub.add_parser("add-job", help="Manually add a job by URL, file, or inline JD text")
    p_add.add_argument("--url", default="")
    p_add.add_argument("--company", default="")
    p_add.add_argument("--title", default="")
    p_add.add_argument("--location", default="Remote")
    p_add.add_argument("--salary", default="")
    p_add.add_argument("--jd-file", type=Path)
    p_add.add_argument("--jd-text", default="")

    p_list = sub.add_parser("list", help="List tracked jobs sorted by fit")
    p_list.add_argument("--status", default=None)
    p_list.add_argument("--eligible-only", action="store_true")
    p_list.add_argument("--min-score", type=float, default=0.0)
    p_list.add_argument("--limit", type=int, default=30)

    p_prep = sub.add_parser("prepare", help="Prepare original résumé, cover letter, and Q&A packet")
    p_prep.add_argument("job_id")
    p_prep.add_argument("--question", dest="questions", action="append", default=[])
    p_prep.add_argument("--allow-blocked", action="store_true")

    p_fill = sub.add_parser("prefill", help="Launch ATS pre-filler (optionally auto-submit + close tab)")
    p_fill.add_argument("job_id")
    p_fill.add_argument("--headless", action="store_true")
    p_fill.add_argument("--auto-submit", action="store_true")
    p_fill.add_argument("--wait-seconds", type=int, default=0)

    p_batch = sub.add_parser("batch", help="Run fully automated batch (default stops at 20 apps or 60 minutes, 1 role/org)")
    p_batch.add_argument("--max-apps", type=int, default=20)
    p_batch.add_argument("--max-minutes", type=int, default=60)
    p_batch.add_argument("--min-score", type=float, default=MIN_COMPATIBILITY_SCORE, help="Minimum profile compatibility score")
    p_batch.add_argument("--min-resume-fit", type=float, default=MIN_RESUME_FIT, help="Résumé fit cutoff for this batch (default 80%%)")
    p_batch.add_argument("--job-id", action="append", help="Only apply to this job ID. Repeat to include multiple jobs.")
    p_batch.add_argument("--dry-run", action="store_true", help="Pre-fill without clicking Submit")
    p_batch.add_argument("--headless", action="store_true")

    p_ans = sub.add_parser("answer-question", help="Answer a queued clarification question and persist to KB")
    p_ans.add_argument("question_id", type=int)
    p_ans.add_argument("answer")
    p_ans.add_argument("--no-persist-kb", action="store_true")

    p_stat = sub.add_parser("status", help="Update a job's pipeline status")
    p_stat.add_argument("job_id")
    p_stat.add_argument("new_status")
    p_stat.add_argument("--notes", default=None)

    sub.add_parser("stats", help="Show pipeline statistics & qualification gate")
    sub.add_parser("applications", help="List tracked filled/submitted applications with JD & email ack status")
    sub.add_parser("check-emails", help="Actively scan Gmail (read-only) for application acks & follow-up actions")

    p_srv = sub.add_parser("serve", help="Run the local Web Dashboard UI")
    p_srv.add_argument("--host", default="127.0.0.1")
    p_srv.add_argument("--port", type=int, default=8765)

    args = parser.parse_args(argv)
    db = ApplicationDB()
    kb = CandidateKB()

    if args.cmd == "discover":
        _out(run_discovery(db, kb, channels=args.channels))
    elif args.cmd == "add-job":
        if args.jd_file:
            item = import_jd_file(args.jd_file, company=args.company, title=args.title, location=args.location, url=args.url)
        elif args.url and not args.jd_text:
            item = fetch_jd_from_url(args.url)
            if args.company:
                item["company"] = args.company
            if args.title:
                item["title"] = args.title
        else:
            item = import_manual_jd(
                company=args.company,
                title=args.title,
                jd_text=args.jd_text,
                location=args.location,
                url=args.url,
                salary_raw=args.salary,
            )
        rec, is_new = db.upsert_job(**item)
        ev = evaluate_job(kb, rec)
        scored = db.update_score(
            rec["job_id"],
            score=ev["compatibility_score"],
            role_profile=ev["recommended_role_profile"],
            policy_eligible=ev["policy_eligible"],
            policy_reasons=ev["policy_reasons"],
            match_report=ev["match_report"],
            comp_recommendation=ev["comp_recommendation"],
            remote_type=ev["remote_type"],
        )
        _out({"is_new": is_new, "job": scored})
    elif args.cmd == "list":
        jobs = db.list_jobs(status=args.status, eligible_only=args.eligible_only, min_score=args.min_score, limit=args.limit)
        _out(
            [
                {
                    "job_id": j["job_id"],
                    "score": j["compatibility_score"],
                    "eligible": j["policy_eligible"],
                    "status": j["status"],
                    "role": j["recommended_role_profile"],
                    "company": j["company"],
                    "title": j["title"],
                    "location": j["location"],
                    "comp": j["comp_recommendation"].get("target_label"),
                    "source": j["source"],
                }
                for j in jobs
            ]
        )
    elif args.cmd == "prepare":
        _out(
            prepare_application_packet(
                db,
                kb,
                args.job_id,
                custom_questions=args.questions,
                allow_blocked_override=args.allow_blocked,
            )
        )
    elif args.cmd == "prefill":
        _out(
            prefill_ats_form(
                db,
                kb,
                args.job_id,
                headless=args.headless,
                auto_submit=args.auto_submit,
                close_tab_after_submit=True,
                wait_for_human_review_seconds=args.wait_seconds,
            )
        )
    elif args.cmd == "batch":
        _out(
            run_automated_batch(
                db,
                kb,
                config=BatchConfig(
                    max_applications=args.max_apps,
                    max_duration_minutes=args.max_minutes,
                    auto_submit=not args.dry_run,
                    close_tab_after_submit=True,
                    min_score=args.min_score,
                    min_resume_fit=args.min_resume_fit,
                    job_ids=frozenset(args.job_id) if args.job_id else None,
                    headless=args.headless,
                ),
            )
        )
    elif args.cmd == "answer-question":
        qs = db.list_questions()
        target = next((q for q in qs if q["question_id"] == args.question_id), None)
        if not target:
            raise SystemExit(f"Question #{args.question_id} not found.")
        kb_qid = ""
        persisted = False
        if not args.no_persist_kb:
            rec = kb.persist_approved_screening_answer(target["question"], args.answer)
            kb_qid = rec["question_id"]
            persisted = True
        _out(db.answer_question(args.question_id, args.answer, persisted_to_kb=persisted, kb_question_id=kb_qid))
    elif args.cmd == "status":
        _out(db.set_status(args.job_id, args.new_status, notes=args.notes))
    elif args.cmd == "stats":
        _out({"gate": kb.gate_status(), "stats": db.dashboard_stats()})
    elif args.cmd == "applications":
        _out(db.list_application_records())
    elif args.cmd == "check-emails":
        _out(check_application_emails(db))
    elif args.cmd == "serve":
        uvicorn.run("job_automation.web:app", host=args.host, port=args.port, reload=False)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
