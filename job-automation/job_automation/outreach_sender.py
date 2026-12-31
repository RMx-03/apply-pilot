"""Spaced on-demand batch-of-20 Gmail sender with crash-safe Sent reconciliation and circuit breaker."""

from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import random
import re
import shutil
import subprocess
import tempfile
from typing import Any

from job_automation.db import (
    ApplicationDB,
    FREEMAIL_DOMAINS,
    PLACEHOLDER_COMPANIES,
    extract_ats_org_slug,
    extract_custom_root_domain,
    extract_root_domain,
    normalize_company_name,
)
from job_automation.discovery.social_posts import discover_email_outreach_leads
from job_automation.kb_bridge import CandidateKB
from job_automation.outreach_writer import draft_outreach_email, sanitize_windows_cli_subject
from job_automation.packets import ConfidentialityViolationError
from job_automation.resume_fit import ORIGINAL_RESUME_FILENAME

DEFAULT_BATCH_SIZE = 20
DAILY_OUTREACH_CAP: int | None = None
DEFAULT_MIN_DELAY_SEC = 180.0
DEFAULT_MAX_DELAY_SEC = 420.0

TRANSIENT_QUOTA_MARKERS = (
    "units per minute",
    "per minute per user",
    "total query cost",
    "ratelimitexceeded",
)

FATAL_GMAIL_MARKERS = (
    "violates the current security policy",
    "needs authentication",
    "no credentials found",
    "agy_unattended",
    "rate limit",
    "rate_limit",
    "429",
    "quota",
    "daily user sending quota",
    "daily sending quota",
    "insufficient permissions",
    "403",
)


class OutreachTransientQuotaError(RuntimeError):
    """Raised on per-minute Gmail API quota bursts that should back off and retry instead of halting."""


class OutreachFatalError(RuntimeError):
    """Raised on auth, policy, unattended-mode, or Gmail rate-limit errors that must halt the batch."""


def resolve_main_resume_path(kb: CandidateKB) -> Path:
    configured = os.environ.get("JOB_AUTOMATION_RESUME_PDF")
    path = Path(configured).expanduser() if configured else kb.kb_root / "inputs" / "resumes" / kb.resume_filename()
    if not path.exists():
        raise FileNotFoundError(f"Untouched main résumé PDF not found at {path}")
    return path


def _parse_gmail_send_output(stdout: str) -> dict[str, str]:
    raw = (stdout or "").strip()
    msg_id = ""
    thread_id = ""
    if raw:
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                msg_id = str(obj.get("id") or obj.get("messageId") or "").strip()
                thread_id = str(obj.get("threadId") or obj.get("thread_id") or "").strip()
        except Exception:
            m_id = re.search(r"\b(?:message\s*id|id)\s*[:=]\s*([A-Za-z0-9_\-]+)", raw, re.I)
            m_th = re.search(r"\b(?:thread\s*id|threadId)\s*[:=]\s*([A-Za-z0-9_\-]+)", raw, re.I)
            if m_id:
                msg_id = m_id.group(1).strip()
            if m_th:
                thread_id = m_th.group(1).strip()
    if msg_id and not thread_id:
        thread_id = msg_id
    thread_url = f"https://mail.google.com/mail/u/0/#all/{thread_id}" if thread_id else ""
    return {"message_id": msg_id, "thread_id": thread_id, "thread_url": thread_url}


def send_outreach_email_via_gmail(
    *,
    recipient_email: str,
    subject: str,
    body: str,
    resume_path: Path,
    gmail_bin: str | None = None,
) -> dict[str, str]:
    """Send one plain-text outreach email with main résumé attached via Gmail CLI."""
    if os.environ.get("AGY_UNATTENDED"):
        raise OutreachFatalError("AGY_UNATTENDED is set; outbound Gmail sends are blocked.")

    cli = gmail_bin or shutil.which("gmail.cmd") or shutil.which("gmail")
    if not cli:
        raise OutreachFatalError("gmail CLI not found on PATH.")
    if not resume_path.exists():
        raise OutreachFatalError(f"Main résumé PDF missing: {resume_path}")

    safe_subject = sanitize_windows_cli_subject(subject)
    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".txt", delete=False, encoding="utf-8", newline="\n") as tf:
            tf.write(body)
            tmp_path = tf.name

        cmd = [
            cli,
            "mutate",
            "send-with-attachment",
            "--to",
            recipient_email.strip(),
            "--subject",
            safe_subject,
            "--body-file",
            tmp_path,
            "--file",
            str(resume_path),
            "--default-style",
            "",
            "--json",
        ]
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=120, check=False)
        except subprocess.TimeoutExpired as exc:
            # Check Sent folder first so a slow CLI response after delivery never triggers a duplicate send
            try:
                p_sent = subprocess.run(
                    [cli, "readonly", "search", "--max", "1", "--json", "--", f"in:sent to:{recipient_email.strip()} newer_than:1d"],
                    capture_output=True,
                    text=True,
                    timeout=25,
                    check=False,
                )
                if p_sent.returncode == 0 and (p_sent.stdout or "").strip() not in ("", "null"):
                    arr = json.loads(p_sent.stdout)
                    if isinstance(arr, list) and arr and isinstance(arr[0], dict):
                        mid = str(arr[0].get("id") or "")
                        tid = str(arr[0].get("threadId") or mid)
                        if mid:
                            return {
                                "message_id": mid,
                                "thread_id": tid,
                                "thread_url": f"https://mail.google.com/mail/u/0/#all/{tid}",
                            }
            except Exception:
                pass
            raise OutreachTransientQuotaError(f"Gmail send timed out after 120s for {recipient_email.strip()}") from exc
        combined = f"{proc.stdout or ''}\n{proc.stderr or ''}".strip()
        if proc.returncode != 0:
            low = combined.lower()
            if any(marker in low for marker in TRANSIENT_QUOTA_MARKERS):
                raise OutreachTransientQuotaError(combined[:300] or f"Gmail per-minute quota hit (rc={proc.returncode})")
            if any(marker in low for marker in FATAL_GMAIL_MARKERS):
                raise OutreachFatalError(combined[:300] or f"Gmail send blocked (rc={proc.returncode})")
            raise RuntimeError(combined[:300] or f"Gmail send failed (rc={proc.returncode})")
        parsed = _parse_gmail_send_output(proc.stdout or "")
        # Best-effort Sent-folder lookup if CLI printed plain confirmation without JSON IDs
        if not parsed.get("message_id") or not parsed.get("thread_id"):
            try:
                p_sent = subprocess.run(
                    [cli, "readonly", "search", "--max", "1", "--json", "--", f"in:sent to:{recipient_email.strip()} newer_than:1d"],
                    capture_output=True,
                    text=True,
                    timeout=20,
                    check=False,
                )
                if p_sent.returncode == 0 and (p_sent.stdout or "").strip() not in ("", "null"):
                    arr = json.loads(p_sent.stdout)
                    if isinstance(arr, list) and arr and isinstance(arr[0], dict):
                        mid = str(arr[0].get("id") or "")
                        tid = str(arr[0].get("threadId") or mid)
                        if mid:
                            parsed["message_id"] = mid
                        if tid:
                            parsed["thread_id"] = tid
                            parsed["thread_url"] = f"https://mail.google.com/mail/u/0/#all/{tid}"
            except Exception:
                pass
        return parsed
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def reconcile_stale_sending_rows(
    db: ApplicationDB,
    *,
    gmail_bin: str | None = None,
) -> dict[str, int]:
    """Crash-safe recovery for rows stuck in 'sending': check Gmail Sent folder first, fail closed otherwise."""
    stale = db.list_outreach_emails(status="sending")
    if not stale:
        return {"reconciled_sent": 0, "marked_failed": 0}

    cli = gmail_bin or shutil.which("gmail.cmd") or shutil.which("gmail")
    reconciled_sent = 0
    marked_failed = 0

    for row in stale:
        oid = row["outreach_id"]
        email = (row.get("recipient_email") or "").strip()
        row_ref_dt: datetime | None = None
        for ts_key in ("updated_at", "created_at"):
            raw_ts = (row.get(ts_key) or "").strip()
            if raw_ts:
                try:
                    row_ref_dt = datetime.fromisoformat(raw_ts.replace("Z", "+00:00"))
                    if row_ref_dt.tzinfo is None:
                        row_ref_dt = row_ref_dt.replace(tzinfo=timezone.utc)
                    break
                except Exception:
                    pass
        expected_subj = sanitize_windows_cli_subject(row.get("draft_subject") or "").lower()

        found_msg: dict[str, Any] | None = None
        if cli and email:
            try:
                proc = subprocess.run(
                    [cli, "readonly", "search", "--max", "5", "--json", "--", f"in:sent to:{email} newer_than:2d"],
                    capture_output=True,
                    text=True,
                    timeout=25,
                    check=False,
                )
                if proc.returncode == 0 and (proc.stdout or "").strip() not in ("", "null"):
                    parsed = json.loads(proc.stdout)
                    if isinstance(parsed, list):
                        for cand in parsed:
                            if not isinstance(cand, dict) or not cand.get("id"):
                                continue
                            # Guard against reconciling an unrelated older Sent email
                            idate = cand.get("internalDate")
                            if idate is not None and row_ref_dt is not None:
                                try:
                                    num = float(idate)
                                    if num > 1e12:
                                        num /= 1000.0
                                    if num < row_ref_dt.timestamp() - 300:
                                        continue
                                except Exception:
                                    pass
                            hdrs = {
                                (h.get("name") or "").lower(): (h.get("value") or "")
                                for h in ((cand.get("payload") or {}).get("headers") or [])
                                if isinstance(h, dict)
                            }
                            cand_subj = hdrs.get("subject", "").strip().lower()
                            if cand_subj and expected_subj and expected_subj not in cand_subj and cand_subj not in expected_subj:
                                continue
                            found_msg = cand
                            break
            except Exception:
                found_msg = None

        if found_msg and found_msg.get("id"):
            mid = str(found_msg.get("id") or "")
            tid = str(found_msg.get("threadId") or mid)
            turl = f"https://mail.google.com/mail/u/0/#all/{tid}" if tid else ""
            db.update_outreach_status(
                oid,
                status="sent",
                gmail_message_id=mid,
                gmail_thread_id=tid,
                gmail_thread_url=turl,
            )
            reconciled_sent += 1
        else:
            db.update_outreach_status(
                oid,
                status="failed",
                skip_reason="Interrupted during previous send; verify Sent folder or click Retry.",
            )
            marked_failed += 1

    return {"reconciled_sent": reconciled_sent, "marked_failed": marked_failed}


def _already_applied_in_portal(db: ApplicationDB, recipient_email: str, company: str) -> tuple[bool, str]:
    comp_norm = normalize_company_name(company)
    is_real_company = bool(comp_norm) and len(comp_norm) >= 3 and comp_norm not in PLACEHOLDER_COMPANIES
    addr = (recipient_email or "").strip().lower()
    dom = addr.split("@", 1)[1] if "@" in addr else ""
    root_dom = extract_root_domain(dom)
    is_corp = bool(root_dom) and root_dom not in FREEMAIL_DOMAINS
    for ar in db.list_application_records():
        if ar.get("submission_status") != "submitted":
            continue
        if is_real_company and normalize_company_name(ar["company"]) == comp_norm:
            return True, f"Already applied via portal: {ar['company']}"
        if is_corp:
            ar_dom = extract_custom_root_domain(ar.get("apply_url") or "")
            if ar_dom and ar_dom == root_dom:
                return True, f"Domain already applied via portal: {root_dom}"
            ar_slug = extract_ats_org_slug(ar.get("apply_url") or "")
            if ar_slug and len(root_dom.split(".", 1)[0]) >= 4 and ar_slug == root_dom.split(".", 1)[0]:
                return True, f"Organization already applied via portal: {ar['company']}"
    return False, ""


class OutreachBatchController:
    """Manages one active spaced outreach batch (20 emails/batch, unlimited batches/day) inside FastAPI."""

    def __init__(self, db: ApplicationDB, kb: CandidateKB, *, daily_cap: int | None = DAILY_OUTREACH_CAP) -> None:
        self.db = db
        self.kb = kb
        self.daily_cap: int | None = int(daily_cap) if daily_cap is not None else None
        self._lock = asyncio.Lock()
        self._stop_event = asyncio.Event()
        self._task: asyncio.Task[None] | None = None
        self._state: dict[str, Any] = {
            "running": False,
            "run_id": None,
            "status": "idle",
            "batch_limit": 20,
            "target_count": 0,
            "sent_in_batch": 0,
            "failed_in_batch": 0,
            "skipped_in_batch": 0,
            "next_send_at": None,
            "current_recipient": "",
            "last_error": None,
            "started_at": None,
            "finished_at": None,
        }

    def state(self) -> dict[str, Any]:
        return dict(self._state)

    async def start_batch(
        self,
        *,
        batch_limit: int = 20,
        min_delay_sec: float = DEFAULT_MIN_DELAY_SEC,
        max_delay_sec: float = DEFAULT_MAX_DELAY_SEC,
        sources: list[str] | None = None,
    ) -> dict[str, Any]:
        async with self._lock:
            if self._task and not self._task.done():
                return {"started": False, "reason": "Batch already running", "batch_state": self.state()}

            clamped_limit = max(1, min(int(batch_limit), DEFAULT_BATCH_SIZE))
            lo_delay = max(0.0, float(min_delay_sec))
            hi_delay = max(lo_delay, float(max_delay_sec))

            target = clamped_limit
            if self.daily_cap is not None:
                sent_24h = self.db.count_outreach_sent_last_24h()
                remaining_daily = max(0, self.daily_cap - sent_24h)
                if remaining_daily <= 0:
                    now_iso = datetime.now(timezone.utc).isoformat()
                    self._state.update(
                        {
                            "running": False,
                            "status": "cap_reached",
                            "batch_limit": clamped_limit,
                            "target_count": 0,
                            "sent_in_batch": 0,
                            "failed_in_batch": 0,
                            "skipped_in_batch": 0,
                            "next_send_at": None,
                            "current_recipient": "",
                            "last_error": f"Daily outreach cap reached ({sent_24h}/{self.daily_cap} sent in last 24h).",
                            "finished_at": now_iso,
                        }
                    )
                    return {"started": False, "reason": self._state["last_error"], "batch_state": self.state()}
                target = min(clamped_limit, remaining_daily)

            self._stop_event = asyncio.Event()
            run_id = self.db.create_outreach_run(batch_limit=clamped_limit)
            now_iso = datetime.now(timezone.utc).isoformat()
            self._state.update(
                {
                    "running": True,
                    "run_id": run_id,
                    "status": "running",
                    "batch_limit": clamped_limit,
                    "target_count": target,
                    "sent_in_batch": 0,
                    "failed_in_batch": 0,
                    "skipped_in_batch": 0,
                    "next_send_at": None,
                    "current_recipient": "",
                    "last_error": None,
                    "started_at": now_iso,
                    "finished_at": None,
                }
            )
            self._task = asyncio.create_task(
                self._run_loop(
                    run_id=run_id,
                    target=target,
                    min_delay_sec=lo_delay,
                    max_delay_sec=hi_delay,
                    sources=sources,
                )
            )
            return {"started": True, "batch_state": self.state()}

    async def stop_batch(self) -> dict[str, Any]:
        self._stop_event.set()
        self._state["next_send_at"] = None
        if self._task and not self._task.done():
            self._state["status"] = "stopping"
            try:
                # Wait cleanly for any in-flight send to finish writing SQLite (never orphan a 'sending' row)
                await asyncio.wait_for(asyncio.shield(self._task), timeout=15.0)
            except asyncio.TimeoutError:
                pass
        return {"stopped": True, "batch_state": self.state()}

    async def wait_done(self) -> None:
        if self._task:
            await self._task

    async def _run_loop(
        self,
        *,
        run_id: int,
        target: int,
        min_delay_sec: float,
        max_delay_sec: float,
        sources: list[str] | None,
    ) -> None:
        final_status = "completed"
        notes: list[str] = []
        discovered_count = 0
        eligible_count = 0
        consecutive_failures = 0

        try:
            resume_path = resolve_main_resume_path(self.kb)

            # Step 1: Crash-safe reconciliation of any interrupted 'sending' rows
            rec_stats = await asyncio.to_thread(reconcile_stale_sending_rows, self.db)
            if rec_stats["reconciled_sent"] or rec_stats["marked_failed"]:
                notes.append(
                    f"Recovered stale sends: {rec_stats['reconciled_sent']} reconciled sent, {rec_stats['marked_failed']} marked failed."
                )

            # Optional daily cap check (disabled by default: unlimited batches per day)
            if self.daily_cap is not None:
                sent_24h = self.db.count_outreach_sent_last_24h()
                remaining_daily = max(0, self.daily_cap - sent_24h)
                target = min(target, remaining_daily)
                self._state["target_count"] = target
                if target <= 0:
                    final_status = "cap_reached"
                    self._state["last_error"] = f"Daily outreach cap reached ({sent_24h}/{self.daily_cap})."
                    return

            # Step 2: Top up queue from public sources if fewer than target leads are queued
            queued = self.db.list_outreach_emails(status="queued")
            if len(queued) < target and not self._stop_event.is_set():
                disc = await asyncio.to_thread(
                    discover_email_outreach_leads,
                    self.db,
                    self.kb,
                    max_leads=max(200, target * 2),
                    sources=sources,
                )
                discovered_count = int(disc.get("discovered_count") or 0)
                eligible_count = int(disc.get("eligible_count") or 0)
                if disc.get("errors"):
                    notes.append("Source warnings: " + "; ".join(disc["errors"][:3]))

                for idx, lead in enumerate(disc.get("leads") or []):
                    try:
                        draft = draft_outreach_email(self.kb, lead, variant_index=idx)
                    except (ConfidentialityViolationError, ValueError):
                        continue
                    self.db.upsert_outreach_email(
                        {
                            **lead,
                            "draft_subject": draft["subject"],
                            "draft_body": draft["body"],
                            "resume_filename": resume_path.name,
                            "status": "queued",
                        }
                    )
                queued = self.db.list_outreach_emails(status="queued")

            # Step 3: Spaced send loop
            to_process = list(queued)
            for idx_item, item in enumerate(to_process):
                if self._stop_event.is_set():
                    final_status = "stopped"
                    break
                if self._state["sent_in_batch"] >= target:
                    break
                if self.daily_cap is not None and self.db.count_outreach_sent_last_24h() >= self.daily_cap:
                    final_status = "cap_reached"
                    self._state["last_error"] = f"Daily outreach cap reached ({self.daily_cap}/24h)."
                    break

                oid = item["outreach_id"]
                # Re-read live DB row so mid-batch Skip actions are always honored
                fresh = self.db.get_outreach_email(oid)
                if not fresh or fresh.get("status") != "queued":
                    continue
                recipient = fresh["recipient_email"]
                company = fresh["company"]

                # Re-verify portal dedup and confidentiality immediately before sending
                portal_dup, dup_reason = _already_applied_in_portal(self.db, recipient, company)
                if portal_dup:
                    self.db.update_outreach_status(oid, status="skipped", skip_reason=dup_reason)
                    self._state["skipped_in_batch"] += 1
                    continue

                subj = fresh.get("draft_subject") or ""
                body = fresh.get("draft_body") or ""
                if not subj or not body:
                    try:
                        draft = draft_outreach_email(self.kb, fresh)
                        subj, body = draft["subject"], draft["body"]
                    except (ConfidentialityViolationError, ValueError) as exc:
                        self.db.update_outreach_status(oid, status="skipped", skip_reason=str(exc)[:240])
                        self._state["skipped_in_batch"] += 1
                        continue
                if self.kb.check_confidential(f"{subj}\n{body}"):
                    self.db.update_outreach_status(oid, status="skipped", skip_reason="Blocked by confidentiality check")
                    self._state["skipped_in_batch"] += 1
                    continue

                self._state["current_recipient"] = f"{company} <{recipient}>"
                self._state["next_send_at"] = None
                self.db.update_outreach_status(oid, status="sending")

                try:
                    sent_meta = None
                    retry_wait = 0.0 if os.environ.get("PYTEST_CURRENT_TEST") else 75.0
                    for attempt in range(3):
                        try:
                            sent_meta = await asyncio.to_thread(
                                send_outreach_email_via_gmail,
                                recipient_email=recipient,
                                subject=subj,
                                body=body,
                                resume_path=resume_path,
                            )
                            break
                        except OutreachTransientQuotaError as qexc:
                            self._state["last_error"] = str(qexc)
                            if attempt < 2 and not self._stop_event.is_set():
                                self._state["next_send_at"] = (datetime.now(timezone.utc) + timedelta(seconds=retry_wait)).isoformat()
                                if retry_wait > 0:
                                    try:
                                        await asyncio.wait_for(self._stop_event.wait(), timeout=retry_wait)
                                        final_status = "stopped"
                                        break
                                    except asyncio.TimeoutError:
                                        pass
                                continue
                            raise
                    if self._stop_event.is_set() and sent_meta is None:
                        self.db.update_outreach_status(oid, status="queued", skip_reason="Paused during quota backoff")
                        final_status = "stopped"
                        break
                    assert sent_meta is not None
                    self.db.update_outreach_status(
                        oid,
                        status="sent",
                        gmail_message_id=sent_meta.get("message_id", ""),
                        gmail_thread_id=sent_meta.get("thread_id", ""),
                        gmail_thread_url=sent_meta.get("thread_url", ""),
                    )
                    self._state["sent_in_batch"] += 1
                    consecutive_failures = 0
                except OutreachTransientQuotaError as exc:
                    self.db.update_outreach_status(oid, status="queued", skip_reason=f"Transient quota backoff: {str(exc)[:200]}")
                    self._state["failed_in_batch"] += 1
                    self._state["last_error"] = str(exc)
                    consecutive_failures += 1
                    if consecutive_failures >= 3:
                        final_status = "failed"
                        notes.append("Circuit breaker tripped after 3 consecutive transient quota failures.")
                        break
                except OutreachFatalError as exc:
                    self.db.update_outreach_status(oid, status="failed", skip_reason=str(exc)[:240])
                    self._state["failed_in_batch"] += 1
                    self._state["last_error"] = str(exc)
                    final_status = "failed"
                    notes.append(f"Halted on fatal error: {exc}")
                    break
                except Exception as exc:
                    self.db.update_outreach_status(oid, status="failed", skip_reason=str(exc)[:240])
                    self._state["failed_in_batch"] += 1
                    self._state["last_error"] = str(exc)
                    consecutive_failures += 1
                    if consecutive_failures >= 3:
                        final_status = "failed"
                        notes.append("Circuit breaker tripped after 3 consecutive send failures.")
                        break

                # Randomized natural delay before next queued item in this batch
                has_more_in_batch = any(
                    (self.db.get_outreach_email(rem["outreach_id"]) or {}).get("status") == "queued"
                    for rem in to_process[idx_item + 1 :]
                )
                more_remaining = (
                    has_more_in_batch
                    and self._state["sent_in_batch"] < target
                    and (self.daily_cap is None or self.db.count_outreach_sent_last_24h() < self.daily_cap)
                )
                if more_remaining and not self._stop_event.is_set():
                    delay = random.uniform(min_delay_sec, max_delay_sec)
                    if delay > 0:
                        self._state["next_send_at"] = (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()
                        try:
                            await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
                            final_status = "stopped"
                            break
                        except asyncio.TimeoutError:
                            pass
        except asyncio.CancelledError:
            final_status = "stopped"
        except Exception as exc:
            final_status = "failed"
            self._state["last_error"] = str(exc)
            notes.append(str(exc))
        finally:
            now_iso = datetime.now(timezone.utc).isoformat()
            self._state.update(
                {
                    "running": False,
                    "status": final_status,
                    "next_send_at": None,
                    "current_recipient": "",
                    "finished_at": now_iso,
                }
            )
            self.db.update_outreach_run(
                run_id,
                finished_at=now_iso,
                status=final_status,
                discovered_count=discovered_count,
                eligible_count=eligible_count,
                sent_count=self._state["sent_in_batch"],
                failed_count=self._state["failed_in_batch"],
                notes=" | ".join(notes)[:500],
            )
