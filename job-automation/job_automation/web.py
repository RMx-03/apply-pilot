"""Local FastAPI server & API for the Assistive Job Application Dashboard."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from job_automation import APP_ROOT, DB_PATH, KB_ROOT, PACKETS_DIR
from job_automation.ats_filler import prefill_ats_form
from job_automation.db import ApplicationDB, VALID_STATUSES
from job_automation.discovery import load_discovery_config, run_discovery
from job_automation.discovery.interactive_boards import list_interactive_boards
from job_automation.discovery.manual import fetch_jd_from_url, import_manual_jd
from job_automation.discovery.social_posts import discover_email_outreach_leads
from job_automation.email_tracker import ACTIONABLE_STAGES, check_application_emails
from job_automation.kb_bridge import CandidateKB
from job_automation.outreach_sender import (
    DAILY_OUTREACH_CAP,
    DEFAULT_BATCH_SIZE,
    DEFAULT_MAX_DELAY_SEC,
    DEFAULT_MIN_DELAY_SEC,
    OutreachBatchController,
)
from job_automation.outreach_writer import draft_outreach_email
from job_automation.packets import ConfidentialityViolationError, prepare_application_packet
from job_automation.resume_fit import load_original_resume
from job_automation.scoring import evaluate_job


class DiscoverRequest(BaseModel):
    channels: list[str] = ["remote_apis", "ats_boards", "gmail"]


class ManualJobRequest(BaseModel):
    url: str = ""
    company: str = ""
    title: str = ""
    location: str = "Remote"
    salary_raw: str = ""
    jd_text: str = ""


class PreparePacketRequest(BaseModel):
    custom_questions: list[str] = []
    allow_blocked_override: bool = False


class StatusUpdateRequest(BaseModel):
    status: str
    notes: str | None = None


class AnswerQuestionRequest(BaseModel):
    answer: str
    persist_to_kb: bool = True


class OutreachDiscoverRequest(BaseModel):
    max_leads: int = 200
    sources: list[str] | None = None


class OutreachStartRequest(BaseModel):
    batch_limit: int = DEFAULT_BATCH_SIZE
    min_delay_sec: float | None = None
    max_delay_sec: float | None = None
    sources: list[str] | None = None


class ActionStateRequest(BaseModel):
    action_state: str  # "completed" | "dismissed" | "pending"
    note: str = ""


class OutreachRerouteRequest(BaseModel):
    new_email: str
    note: str = ""


def create_app(
    db_path: Path = DB_PATH,
    kb_root: Path = KB_ROOT,
    packets_root: Path = PACKETS_DIR,
    *,
    enable_auto_email_sync: bool | None = None,
    auto_sync_interval_minutes: int = 30,
) -> FastAPI:
    db = ApplicationDB(db_path=db_path)
    kb = CandidateKB(kb_root=kb_root)
    outreach_ctrl = OutreachBatchController(db, kb, daily_cap=None)
    outreach_discover_lock = asyncio.Lock()
    TARGET_MORNING_QUEUE = 200
    static_dir = APP_ROOT / "job_automation" / "static"

    if enable_auto_email_sync is None:
        enable_auto_email_sync = not bool(os.environ.get("PYTEST_CURRENT_TEST"))

    sync_state: dict[str, Any] = {
        "enabled": bool(enable_auto_email_sync),
        "interval_minutes": int(auto_sync_interval_minutes),
        "running": False,
        "last_sync_at": None,
        "next_sync_at": None,
        "last_checked_count": 0,
        "last_updated_count": 0,
        "last_new_acks": 0,
        "last_new_replies": 0,
        "last_matched_count": 0,
        "last_error": None,
    }
    sync_lock = asyncio.Lock()

    async def _run_email_sync_once() -> dict[str, Any]:
        async with sync_lock:
            sync_state["running"] = True
            try:
                res = await asyncio.to_thread(check_application_emails, db)
                now = datetime.now(timezone.utc)
                sync_state["last_sync_at"] = now.isoformat()
                sync_state["next_sync_at"] = (now + timedelta(minutes=auto_sync_interval_minutes)).isoformat()
                sync_state["last_checked_count"] = int(res.get("checked", 0))
                sync_state["last_updated_count"] = int(res.get("updated_count", 0))
                sync_state["last_new_acks"] = int(res.get("new_acks", 0))
                sync_state["last_new_replies"] = int(res.get("new_replies", 0))
                sync_state["last_matched_count"] = int(res.get("matched_total", 0))
                sync_state["last_error"] = (res.get("errors") or [None])[0]
                return res
            except Exception as exc:
                sync_state["last_error"] = str(exc)
                return {
                    "checked": 0,
                    "updated_count": 0,
                    "new_acks": 0,
                    "new_replies": 0,
                    "new_rejections": 0,
                    "matched_total": 0,
                    "updated_items": [],
                    "results": [],
                    "errors": [str(exc)],
                }
            finally:
                sync_state["running"] = False

    async def _auto_sync_loop() -> None:
        # Initial short delay so server starts instantly, then poll every N minutes
        try:
            await asyncio.sleep(5)
            while True:
                if outreach_ctrl.state().get("running"):
                    await asyncio.sleep(60)
                    continue
                await _run_email_sync_once()
                await asyncio.sleep(max(60, auto_sync_interval_minutes * 60))
        except asyncio.CancelledError:
            return

    async def _discover_and_queue_outreach(*, max_leads: int = 200, sources: list[str] | None = None) -> dict[str, Any]:
        async with outreach_discover_lock:
            disc = await asyncio.to_thread(
                discover_email_outreach_leads,
                db,
                kb,
                max_leads=max(5, min(int(max_leads), 300)),
                sources=sources,
            )
            queued_added = 0
            draft_errors: list[str] = []
            for idx, lead in enumerate(disc.get("leads") or []):
                try:
                    draft = draft_outreach_email(kb, lead, variant_index=idx)
                except (ConfidentialityViolationError, ValueError) as exc:
                    draft_errors.append(f"{lead.get('company', '')}: {exc}")
                    continue
                _rec, created = db.upsert_outreach_email(
                    {
                        **lead,
                        "draft_subject": draft["subject"],
                        "draft_body": draft["body"],
                        "resume_filename": kb.resume_filename(),
                        "status": "queued",
                    }
                )
                if created:
                    queued_added += 1
            return {
                "discovered_count": int(disc.get("discovered_count") or 0),
                "eligible_count": int(disc.get("eligible_count") or 0),
                "queued_added": queued_added,
                "source_counts": disc.get("source_counts") or {},
                "errors": (disc.get("errors") or []) + draft_errors,
            }

    async def _auto_outreach_discover_loop() -> None:
        # Discovery-only background top-up (never sends emails) every 6 hours so ~200 leads are ready each morning
        try:
            await asyncio.sleep(90)
            while True:
                try:
                    for _ in range(3):
                        queued_now = len(db.list_outreach_emails(status="queued"))
                        if queued_now >= TARGET_MORNING_QUEUE - 15:
                            break
                        needed = max(60, TARGET_MORNING_QUEUE - queued_now)
                        res = await _discover_and_queue_outreach(max_leads=needed)
                        if int(res.get("queued_added") or 0) < 5:
                            break
                        await asyncio.sleep(2)
                except Exception:
                    pass
                await asyncio.sleep(6 * 3600)
        except asyncio.CancelledError:
            return

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        task: asyncio.Task[None] | None = None
        disc_task: asyncio.Task[None] | None = None
        if enable_auto_email_sync:
            now = datetime.now(timezone.utc)
            sync_state["next_sync_at"] = (now + timedelta(seconds=5)).isoformat()
            task = asyncio.create_task(_auto_sync_loop())
            disc_task = asyncio.create_task(_auto_outreach_discover_loop())
        try:
            yield
        finally:
            if outreach_ctrl.state().get("running"):
                await outreach_ctrl.stop_batch()
            for bg in (task, disc_task):
                if bg:
                    bg.cancel()
                    try:
                        await bg
                    except asyncio.CancelledError:
                        pass

    app = FastAPI(title="Apply Pilot — Job Application Automation", version="0.1.0", lifespan=lifespan)

    if static_dir.exists():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        html_path = static_dir / "index.html"
        return HTMLResponse(html_path.read_text(encoding="utf-8"))

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        apps = db.list_application_records()
        actionable = sum(
            1
            for a in apps
            if a.get("submission_status") == "submitted"
            and a.get("email_stage") in ACTIONABLE_STAGES
            and (a.get("action_state") or "none") not in ("completed", "dismissed", "rerouted")
        )
        personal = kb.personal_details()
        full_name = str(personal.get("full_name") or "Candidate").strip()
        initials = "".join(p[0].upper() for p in full_name.split()[:2]) or "AP"
        handle = str((personal.get("links") or {}).get("github_handle") or "").strip()
        return {
            "status": "ok",
            "candidate": {
                "full_name": full_name,
                "initials": initials,
                "handle": handle,
                "resume_filename": kb.resume_filename(),
            },
            "qualification_gate": kb.gate_status(),
            "stats": db.dashboard_stats(),
            "overview": db.pooled_overview_stats(actionable_stages=ACTIONABLE_STAGES),
            "email_auto_sync": {**sync_state, "replies_needing_action": actionable},
        }

    @app.get("/api/overview")
    def get_overview() -> dict[str, Any]:
        return db.pooled_overview_stats(actionable_stages=ACTIONABLE_STAGES)

    @app.get("/api/boards")
    def interactive_boards() -> dict[str, Any]:
        return {"boards": list_interactive_boards(load_discovery_config())}

    @app.get("/api/applications")
    def list_applications() -> dict[str, Any]:
        apps = db.list_application_records()
        actionable = sum(
            1
            for a in apps
            if a.get("submission_status") == "submitted"
            and a.get("email_stage") in ACTIONABLE_STAGES
            and (a.get("action_state") or "none") not in ("completed", "dismissed", "rerouted")
        )
        return {
            "applications": apps,
            "email_auto_sync": {**sync_state, "replies_needing_action": actionable},
        }

    @app.post("/api/applications/{job_id}/action")
    def update_application_action(job_id: str, req: ActionStateRequest) -> dict[str, Any]:
        if req.action_state not in ("completed", "dismissed", "pending", "none"):
            raise HTTPException(status_code=400, detail=f"Invalid action_state: {req.action_state}")
        updated = db.set_application_action_state(
            job_id,
            action_state=req.action_state,
            note=req.note,
            completed_via="manual",
        )
        if not updated:
            raise HTTPException(status_code=404, detail="Application record not found")
        return {"application": updated}

    @app.post("/api/applications/check-emails")
    async def trigger_email_check() -> dict[str, Any]:
        return await _run_email_sync_once()

    @app.get("/api/jobs")
    def list_jobs(status: str | None = None, eligible_only: bool = False, min_score: float = 0.0) -> dict[str, Any]:
        jobs = db.list_jobs(status=status or None, eligible_only=eligible_only, min_score=min_score, limit=-1)
        resume_fit_error = add_resume_fit(jobs)
        jobs.sort(key=lambda j: (j["policy_eligible"], (j.get("resume_fit") or {}).get("score") or 0), reverse=True)
        return {"jobs": jobs[:200], "stats": db.dashboard_stats(), "resume_fit_error": resume_fit_error}

    def add_resume_fit(jobs: list[dict[str, Any]]) -> str | None:
        try:
            resume = load_original_resume(kb)
        except ValueError as exc:
            return str(exc)
        for job in jobs:
            job["resume_fit"] = resume.match(job.get("jd_text", ""))
        return None

    @app.get("/api/jobs/{job_id}")
    def get_job(job_id: str) -> dict[str, Any]:
        job = db.get_job(job_id)
        if not job:
            raise HTTPException(status_code=404, detail="Job not found")
        resume_fit_error = add_resume_fit([job])
        packet_files: dict[str, Any] = {}
        pdir = Path(job["packet_dir"]) if job.get("packet_dir") else None
        if pdir and pdir.exists():
            if (pdir / "application_packet.md").exists():
                packet_files["packet_md"] = (pdir / "application_packet.md").read_text(encoding="utf-8")
            if (pdir / "cover_letter.md").exists():
                packet_files["cover_letter_md"] = (pdir / "cover_letter.md").read_text(encoding="utf-8")
            if (pdir / "ats_fields.json").exists():
                packet_files["ats_fields"] = json.loads((pdir / "ats_fields.json").read_text(encoding="utf-8"))
            packet_files["pdfs"] = [name for name in (kb.resume_filename(), "Cover_Letter.pdf") if (pdir / name).is_file()]
        return {"job": job, "packet": packet_files, "resume_fit_error": resume_fit_error}

    @app.post("/api/discover")
    def trigger_discovery(req: DiscoverRequest) -> dict[str, Any]:
        return run_discovery(db, kb, channels=req.channels)

    @app.post("/api/jobs/manual")
    def add_manual_job(req: ManualJobRequest) -> dict[str, Any]:
        if req.url and not req.jd_text.strip():
            try:
                item = fetch_jd_from_url(req.url)
                if req.company.strip():
                    item["company"] = req.company.strip()
                if req.title.strip():
                    item["title"] = req.title.strip()
                if req.location.strip():
                    item["location"] = req.location.strip()
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Failed to fetch JD from URL: {exc}") from exc
        else:
            if not req.company.strip() or not req.title.strip():
                raise HTTPException(status_code=400, detail="Provide either a URL or company + title + JD text.")
            item = import_manual_jd(
                company=req.company,
                title=req.title,
                jd_text=req.jd_text,
                location=req.location,
                url=req.url,
                salary_raw=req.salary_raw,
            )

        job_rec, is_new = db.upsert_job(**item)
        ev = evaluate_job(kb, job_rec)
        scored = db.update_score(
            job_rec["job_id"],
            score=ev["compatibility_score"],
            role_profile=ev["recommended_role_profile"],
            policy_eligible=ev["policy_eligible"],
            policy_reasons=ev["policy_reasons"],
            match_report=ev["match_report"],
            comp_recommendation=ev["comp_recommendation"],
            remote_type=ev["remote_type"],
        )
        return {"job": scored, "is_new": is_new}

    @app.post("/api/jobs/{job_id}/prepare")
    def prepare_packet(job_id: str, req: PreparePacketRequest) -> dict[str, Any]:
        try:
            return prepare_application_packet(
                db,
                kb,
                job_id,
                custom_questions=req.custom_questions,
                packets_root=packets_root,
                allow_blocked_override=req.allow_blocked_override,
            )
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        except (ValueError, PermissionError, ConfidentialityViolationError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/api/jobs/{job_id}/download/{filename}")
    def download_packet_file(job_id: str, filename: str) -> FileResponse:
        job = db.get_job(job_id)
        if not job or not job.get("packet_dir"):
            raise HTTPException(status_code=404, detail="Packet not found")
        safe_name = Path(filename).name
        target = Path(job["packet_dir"]) / safe_name
        if not target.exists():
            raise HTTPException(status_code=404, detail="File not found")
        return FileResponse(str(target), filename=safe_name)

    @app.post("/api/jobs/{job_id}/prefill")
    def launch_prefill(job_id: str) -> dict[str, Any]:
        try:
            return prefill_ats_form(db, kb, job_id, headless=False)
        except (KeyError, FileNotFoundError, ValueError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.patch("/api/jobs/{job_id}/status")
    def update_status(job_id: str, req: StatusUpdateRequest) -> dict[str, Any]:
        if req.status not in VALID_STATUSES:
            raise HTTPException(status_code=400, detail=f"Invalid status: {req.status}")
        updated = db.set_status(job_id, req.status, notes=req.notes)
        if not updated:
            raise HTTPException(status_code=404, detail="Job not found")
        return {"job": updated}

    @app.get("/api/clarifications")
    def list_clarifications(status: str | None = None) -> dict[str, Any]:
        return {"questions": db.list_questions(status=status)}

    @app.post("/api/clarifications/{question_id}/answer")
    def answer_clarification(question_id: int, req: AnswerQuestionRequest) -> dict[str, Any]:
        questions = db.list_questions()
        target = next((q for q in questions if q["question_id"] == question_id), None)
        if not target:
            raise HTTPException(status_code=404, detail="Clarification question not found")

        kb_qid = ""
        persisted = False
        if req.persist_to_kb:
            try:
                rec = kb.persist_approved_screening_answer(target["question"], req.answer)
                kb_qid = rec["question_id"]
                persisted = True
            except ValueError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc

        updated = db.answer_question(question_id, req.answer, persisted_to_kb=persisted, kb_question_id=kb_qid)
        return {"question": updated, "persisted_to_kb": persisted, "kb_question_id": kb_qid}

    # ---------------- Direct Email Outreach API ----------------

    @app.get("/api/outreach")
    def get_outreach() -> dict[str, Any]:
        items = db.list_outreach_emails()
        sent_items = [x for x in items if x.get("status") == "sent"]
        replies_items = [
            x
            for x in sent_items
            if (x.get("reply_stage") or "awaiting_reply") not in ("", "awaiting_reply", "bounced", "delivery_delayed", "rejected", "auto_reply", "wrong_contact")
        ]
        auto_reply_items = [
            x
            for x in sent_items
            if (x.get("reply_stage") or "") == "auto_reply"
        ]
        wrong_contact_items = [
            x
            for x in sent_items
            if (x.get("reply_stage") or "") == "wrong_contact"
        ]
        wrong_contact_open = sum(
            1
            for x in wrong_contact_items
            if (x.get("action_state") or "none") not in ("completed", "dismissed", "rerouted")
        )
        rejected_items = [
            x
            for x in sent_items
            if (x.get("reply_stage") or "") == "rejected"
        ]
        bounced_items = [
            x
            for x in sent_items
            if (x.get("reply_stage") or "") in ("bounced", "delivery_delayed")
        ]
        queued_items = [x for x in items if x.get("status") in ("queued", "sending")]
        failed_items = [
            x
            for x in items
            if x.get("status") in ("failed", "skipped") or (x.get("reply_stage") or "") == "bounced"
        ]
        return {
            "items": items,
            "counts": {
                "all": len(items),
                "sent": len(sent_items),
                "replies": len(replies_items),
                "auto_replies": len(auto_reply_items),
                "wrong_contact": len(wrong_contact_items),
                "wrong_contact_open": wrong_contact_open,
                "rejected": len(rejected_items),
                "bounced": len(bounced_items),
                "queued": len(queued_items),
                "failed": len(failed_items),
            },
            "daily_sent_24h": db.count_outreach_sent_last_24h(),
            "daily_cap": outreach_ctrl.daily_cap,
            "batch_size": DEFAULT_BATCH_SIZE,
            "target_queue_size": TARGET_MORNING_QUEUE,
            "batch_state": outreach_ctrl.state(),
            "recent_runs": db.list_outreach_runs(limit=8),
        }

    @app.post("/api/outreach/discover")
    async def discover_outreach(req: OutreachDiscoverRequest | None = None) -> dict[str, Any]:
        body = req or OutreachDiscoverRequest()
        return await _discover_and_queue_outreach(max_leads=body.max_leads, sources=body.sources)

    @app.post("/api/outreach/start")
    async def start_outreach(req: OutreachStartRequest | None = None) -> dict[str, Any]:
        body = req or OutreachStartRequest()
        is_test = bool(os.environ.get("PYTEST_CURRENT_TEST"))
        min_floor = 0.0 if is_test else 60.0
        min_delay = max(min_floor, float(body.min_delay_sec if body.min_delay_sec is not None else DEFAULT_MIN_DELAY_SEC))
        max_delay = max(min_delay, float(body.max_delay_sec if body.max_delay_sec is not None else DEFAULT_MAX_DELAY_SEC))
        limit = max(1, min(int(body.batch_limit), DEFAULT_BATCH_SIZE))
        return await outreach_ctrl.start_batch(
            batch_limit=limit,
            min_delay_sec=min_delay,
            max_delay_sec=max_delay,
            sources=body.sources,
        )

    @app.post("/api/outreach/stop")
    async def stop_outreach() -> dict[str, Any]:
        return await outreach_ctrl.stop_batch()

    @app.post("/api/outreach/{outreach_id}/skip")
    def skip_outreach_item(outreach_id: str) -> dict[str, Any]:
        existing = db.get_outreach_email(outreach_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Outreach lead not found")
        if existing["status"] in ("sent", "sending"):
            raise HTTPException(status_code=400, detail=f"Cannot skip email with status '{existing['status']}'")
        updated = db.update_outreach_status(outreach_id, status="skipped", skip_reason="Skipped by user")
        return {"item": updated}

    @app.post("/api/outreach/{outreach_id}/retry")
    def retry_outreach_item(outreach_id: str) -> dict[str, Any]:
        existing = db.get_outreach_email(outreach_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Outreach lead not found")
        if existing["status"] in ("sent", "sending"):
            raise HTTPException(status_code=400, detail=f"Cannot retry email with status '{existing['status']}'")
        updated = db.update_outreach_status(outreach_id, status="queued")
        return {"item": updated}

    @app.post("/api/outreach/{outreach_id}/action")
    def update_outreach_action(outreach_id: str, req: ActionStateRequest) -> dict[str, Any]:
        if req.action_state not in ("completed", "dismissed", "pending", "rerouted", "none"):
            raise HTTPException(status_code=400, detail=f"Invalid action_state: {req.action_state}")
        updated = db.set_outreach_action_state(
            outreach_id,
            action_state=req.action_state,
            note=req.note,
            completed_via="manual",
        )
        if not updated:
            raise HTTPException(status_code=404, detail="Outreach lead not found")
        return {"item": updated}

    @app.post("/api/outreach/{outreach_id}/reroute")
    def reroute_outreach_item(outreach_id: str, req: OutreachRerouteRequest) -> dict[str, Any]:
        existing = db.get_outreach_email(outreach_id)
        if not existing:
            raise HTTPException(status_code=404, detail="Outreach lead not found")
        new_lead_ctx = {
            **existing,
            "recipient_email": req.new_email.strip().lower(),
            "recipient_name": "",
        }
        try:
            draft = draft_outreach_email(kb, new_lead_ctx, variant_index=0)
            old_updated, new_rec, created = db.reroute_outreach_email(
                outreach_id,
                new_email=req.new_email,
                draft_subject=draft["subject"],
                draft_body=draft["body"],
                note=req.note,
            )
        except (ValueError, ConfidentialityViolationError) as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"old_item": old_updated, "new_item": new_rec, "created": created}

    return app


app = create_app()
