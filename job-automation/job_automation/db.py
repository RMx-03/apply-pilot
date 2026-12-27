"""SQLite Application CRM, Clarification Queue, and Pipeline State Machine."""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from job_automation import DB_PATH

FREEMAIL_DOMAINS = frozenset(
    {
        "gmail.com",
        "googlemail.com",
        "outlook.com",
        "hotmail.com",
        "live.com",
        "yahoo.com",
        "icloud.com",
        "me.com",
        "proton.me",
        "protonmail.com",
        "hey.com",
        "fastmail.com",
        "aol.com",
        "zoho.com",
    }
)

MULTI_PART_TLDS = frozenset(
    {
        "co.uk", "org.uk", "ac.uk", "gov.uk",
        "com.au", "net.au", "org.au",
        "co.in", "org.in", "net.in",
        "co.nz", "co.jp", "ne.jp", "or.jp",
        "com.br", "com.sg", "co.za", "com.mx", "co.il", "com.tr", "co.kr",
    }
)

PLACEHOLDER_COMPANIES = frozenset({"hiringteam", "unknown", "team", "yourteam", "company", "startup"})

GENERIC_ATS_ROOT_HOSTS = (
    "breezy.hr",
    "teamtailor.com",
    "homerun.co",
    "pyjamahr.com",
    "greenhouse.io",
    "ashbyhq.com",
    "lever.co",
    "workable.com",
    "recruitee.com",
    "smartrecruiters.com",
    "myworkdayjobs.com",
    "pinpointhq.com",
    "keka.com",
    "careers-page.com",
    "manatal.com",
    "paylocity.com",
    "growhire.com",
    "dover.com",
    "rippling.com",
    "bamboohr.com",
    "zohorecruit.com",
    "zohorecruit.in",
    "applytojob.com",
    "freshteam.com",
)

VALID_OUTREACH_STATUSES = {"queued", "sending", "sent", "skipped", "failed"}

VALID_STATUSES = {
    "discovered",
    "scored",
    "shortlisted",
    "packet_ready",
    "prefilled",
    "submitted",
    "interviewing",
    "offer",
    "rejected",
    "skipped",
    "blocked",
}

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS jobs (
    job_id TEXT PRIMARY KEY,
    dedupe_key TEXT UNIQUE NOT NULL,
    source TEXT NOT NULL,
    ats_type TEXT NOT NULL DEFAULT 'generic',
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    location TEXT NOT NULL DEFAULT '',
    remote_type TEXT NOT NULL DEFAULT 'unknown',
    url TEXT NOT NULL DEFAULT '',
    apply_url TEXT NOT NULL DEFAULT '',
    salary_raw TEXT NOT NULL DEFAULT '',
    jd_text TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'discovered',
    compatibility_score REAL DEFAULT 0.0,
    recommended_role_profile TEXT DEFAULT '',
    policy_eligible INTEGER NOT NULL DEFAULT 1,
    policy_reasons_json TEXT NOT NULL DEFAULT '[]',
    match_report_json TEXT NOT NULL DEFAULT '{}',
    comp_recommendation_json TEXT NOT NULL DEFAULT '{}',
    packet_dir TEXT DEFAULT '',
    notes TEXT DEFAULT '',
    discovered_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS clarification_queue (
    question_id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT,
    question TEXT NOT NULL,
    context TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'pending',
    answer TEXT DEFAULT '',
    persisted_to_kb INTEGER NOT NULL DEFAULT 0,
    kb_question_id TEXT DEFAULT '',
    created_at TEXT NOT NULL,
    answered_at TEXT DEFAULT ''
);

CREATE TABLE IF NOT EXISTS discovery_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    channel TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL,
    discovered_count INTEGER NOT NULL DEFAULT 0,
    new_count INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS activity_log (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_id TEXT,
    event_type TEXT NOT NULL,
    message TEXT NOT NULL,
    payload_json TEXT NOT NULL DEFAULT '{}',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS application_records (
    job_id TEXT PRIMARY KEY,
    company TEXT NOT NULL,
    title TEXT NOT NULL,
    apply_url TEXT NOT NULL DEFAULT '',
    jd_snapshot TEXT NOT NULL DEFAULT '',
    filled_details_json TEXT NOT NULL DEFAULT '{}',
    resume_filename TEXT NOT NULL DEFAULT '',
    submission_status TEXT NOT NULL DEFAULT 'prefilled',
    submitted_at TEXT DEFAULT '',
    email_ack_received INTEGER NOT NULL DEFAULT 0,
    email_stage TEXT NOT NULL DEFAULT 'awaiting_ack',
    email_ack_subject TEXT NOT NULL DEFAULT '',
    email_ack_date TEXT NOT NULL DEFAULT '',
    email_ack_snippet TEXT NOT NULL DEFAULT '',
    email_thread_url TEXT NOT NULL DEFAULT '',
    follow_up_actions_json TEXT NOT NULL DEFAULT '[]',
    last_email_checked_at TEXT DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS outreach_emails (
    outreach_id TEXT PRIMARY KEY,
    dedupe_key TEXT UNIQUE NOT NULL,
    source_platform TEXT NOT NULL,
    post_url TEXT NOT NULL DEFAULT '',
    post_author TEXT NOT NULL DEFAULT '',
    post_date TEXT NOT NULL DEFAULT '',
    post_text TEXT NOT NULL DEFAULT '',
    recipient_email TEXT NOT NULL,
    recipient_name TEXT NOT NULL DEFAULT '',
    company TEXT NOT NULL,
    company_norm TEXT NOT NULL,
    recipient_domain TEXT NOT NULL DEFAULT '',
    role_title TEXT NOT NULL,
    compatibility_score REAL DEFAULT 0.0,
    recommended_role_profile TEXT DEFAULT '',
    draft_subject TEXT NOT NULL DEFAULT '',
    draft_body TEXT NOT NULL DEFAULT '',
    resume_filename TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'queued',
    skip_reason TEXT NOT NULL DEFAULT '',
    gmail_message_id TEXT NOT NULL DEFAULT '',
    gmail_thread_id TEXT NOT NULL DEFAULT '',
    gmail_thread_url TEXT NOT NULL DEFAULT '',
    sent_at TEXT NOT NULL DEFAULT '',
    reply_stage TEXT NOT NULL DEFAULT 'awaiting_reply',
    reply_subject TEXT NOT NULL DEFAULT '',
    reply_date TEXT NOT NULL DEFAULT '',
    reply_snippet TEXT NOT NULL DEFAULT '',
    last_reply_checked_at TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS outreach_runs (
    run_id INTEGER PRIMARY KEY AUTOINCREMENT,
    started_at TEXT NOT NULL,
    finished_at TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'running',
    batch_limit INTEGER NOT NULL DEFAULT 20,
    discovered_count INTEGER NOT NULL DEFAULT 0,
    eligible_count INTEGER NOT NULL DEFAULT 0,
    sent_count INTEGER NOT NULL DEFAULT 0,
    failed_count INTEGER NOT NULL DEFAULT 0,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS outreach_probed_domains (
    domain TEXT PRIMARY KEY,
    status TEXT NOT NULL DEFAULT 'no_email',
    checked_at TEXT NOT NULL
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def normalize_company_name(name: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "", (name or "").lower())
    for suf in (
        "inc", "llc", "ltd", "limited", "pvtltd", "privatelimited", "gmbh",
        "corp", "corporation", "technologies", "solutions", "consulting", "services", "jobs",
    ):
        if len(s) > len(suf) + 3 and s.endswith(suf):
            s = s[: -len(suf)]
    return s


def extract_ats_org_slug(url: str) -> str:
    u = (url or "").lower()
    m = re.search(r"https?://(?:www\.)?careers-page\.com/([^/?#]+)", u)
    if m and m.group(1) not in ("jobs", "job"):
        return normalize_company_name(m.group(1))
    m = re.search(r"https?://jobs\.pyjamahr\.com/([^/?#]+)", u)
    if m:
        return normalize_company_name(m.group(1))
    m = re.search(r"https?://(?:jobs\.ashbyhq\.com|(?:job-boards|boards)(?:\.[a-z]+)?\.greenhouse\.io|jobs\.lever\.co)/([^/?#]+)", u)
    if m and m.group(1) not in ("jobs", "embed"):
        return normalize_company_name(m.group(1))
    m = re.search(
        r"https?://(?!www\.|jobs\.|careers\.|apply\.|job-boards\.)([^./]+)\."
        r"(?:careers-page\.com|breezy\.hr|teamtailor\.com|recruitee\.com|pinpointhq\.com|applytojob\.com|freshteam\.com|homerun\.co)",
        u,
    )
    if m:
        return normalize_company_name(m.group(1))
    return ""


def extract_root_domain(host: str) -> str:
    h = (host or "").lower().strip().rstrip(".")
    if not h or "." not in h:
        return h
    parts = [p for p in h.split(".") if p]
    if len(parts) >= 3 and ".".join(parts[-2:]) in MULTI_PART_TLDS:
        return ".".join(parts[-3:])
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return h


def make_dedupe_key(company: str, title: str, url: str) -> str:
    norm_url = url.strip().lower().split("?")[0].rstrip("/")
    if norm_url:
        raw = f"url:{norm_url}"
    else:
        raw = f"ct:{company.strip().lower()}::{title.strip().lower()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def make_outreach_dedupe_key(recipient_email: str, company: str = "") -> str:
    email_norm = (recipient_email or "").strip().lower()
    raw = f"email:{email_norm}" if email_norm else f"co:{normalize_company_name(company)}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def extract_custom_root_domain(url: str) -> str:
    if not url:
        return ""
    try:
        host = (urlparse(url).hostname or "").lower().strip()
    except Exception:
        return ""
    if not host or any(host == g or host.endswith("." + g) for g in GENERIC_ATS_ROOT_HOSTS):
        return ""
    return extract_root_domain(host)


def _email_root_domain(email: str) -> str:
    addr = (email or "").strip().lower()
    if "@" not in addr:
        return ""
    domain = addr.split("@", 1)[1].strip()
    return extract_root_domain(domain)


def detect_ats_type(url: str) -> str:
    low = (url or "").lower()
    if "greenhouse.io" in low or "boards.greenhouse" in low or "job-boards.greenhouse" in low:
        return "greenhouse"
    if "lever.co" in low:
        return "lever"
    if "ashbyhq.com" in low:
        return "ashby"
    if "workday" in low or "myworkdayjobs" in low:
        return "workday"
    if "linkedin.com" in low:
        return "linkedin"
    if "wellfound.com" in low or "angel.co" in low:
        return "wellfound"
    return "generic"


class ApplicationDB:
    """Local SQLite store for jobs, packets, clarification questions, and events."""

    def __init__(self, db_path: Path = DB_PATH) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(SCHEMA_SQL)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(application_records)").fetchall()}
            if "email_thread_url" not in cols:
                conn.execute("ALTER TABLE application_records ADD COLUMN email_thread_url TEXT NOT NULL DEFAULT ''")

    def _row_to_job(self, row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        d["policy_eligible"] = bool(d["policy_eligible"])
        d["policy_reasons"] = json.loads(d.pop("policy_reasons_json") or "[]")
        d["match_report"] = json.loads(d.pop("match_report_json") or "{}")
        d["comp_recommendation"] = json.loads(d.pop("comp_recommendation_json") or "{}")
        return d

    def upsert_job(
        self,
        *,
        source: str,
        company: str,
        title: str,
        location: str = "",
        remote_type: str = "unknown",
        url: str = "",
        apply_url: str = "",
        salary_raw: str = "",
        jd_text: str = "",
        ats_type: str | None = None,
    ) -> tuple[dict[str, Any], bool]:
        dedupe = make_dedupe_key(company, title, url or apply_url)
        job_id = f"job-{dedupe}"
        now = _now()
        detected_ats = ats_type or detect_ats_type(apply_url or url)

        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM jobs WHERE dedupe_key = ?", (dedupe,)).fetchone()
            if existing:
                # Update JD text/apply_url if newly enriched
                new_jd = jd_text if len(jd_text) > len(existing["jd_text"] or "") else existing["jd_text"]
                new_apply = apply_url or existing["apply_url"]
                new_salary = salary_raw or existing["salary_raw"]
                conn.execute(
                    """
                    UPDATE jobs SET jd_text = ?, apply_url = ?, salary_raw = ?, updated_at = ?
                    WHERE dedupe_key = ?
                    """,
                    (new_jd, new_apply, new_salary, now, dedupe),
                )
                row = conn.execute("SELECT * FROM jobs WHERE dedupe_key = ?", (dedupe,)).fetchone()
                return self._row_to_job(row), False  # type: ignore[return-value]

            conn.execute(
                """
                INSERT INTO jobs (
                    job_id, dedupe_key, source, ats_type, company, title, location,
                    remote_type, url, apply_url, salary_raw, jd_text, status,
                    discovered_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'discovered', ?, ?)
                """,
                (
                    job_id,
                    dedupe,
                    source,
                    detected_ats,
                    company.strip(),
                    title.strip(),
                    location.strip(),
                    remote_type.strip(),
                    url.strip(),
                    (apply_url or url).strip(),
                    salary_raw.strip(),
                    jd_text.strip(),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        self.log_event(job_id, "job_discovered", f"Discovered {company} — {title} via {source}")
        return self._row_to_job(row), True  # type: ignore[return-value]

    def active_job_for_company(
        self,
        company: str,
        exclude_job_id: str | None = None,
        apply_url: str = "",
    ) -> dict[str, Any] | None:
        """Return an existing active/submitted/prepared role for the same company or ATS org slug (1-role-per-org policy)."""
        sql = """
            SELECT * FROM jobs
            WHERE status IN ('packet_ready', 'prefilled', 'submitted', 'interviewing', 'offer')
        """
        params: list[Any] = []
        if exclude_job_id:
            sql += " AND job_id != ?"
            params.append(exclude_job_id)
        sql += " ORDER BY compatibility_score DESC"
        target_norm = normalize_company_name(company)
        target_slug = extract_ats_org_slug(apply_url)
        target_url = (apply_url or "").strip().lower().split("?")[0].rstrip("/")
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        for row in rows:
            if row["company"].strip().lower() == (company or "").strip().lower():
                return self._row_to_job(row)
            if target_norm and normalize_company_name(row["company"]) == target_norm:
                return self._row_to_job(row)
            row_url = (row["apply_url"] or row["url"] or "").strip().lower().split("?")[0].rstrip("/")
            if target_url and row_url and row_url == target_url:
                return self._row_to_job(row)
            if target_slug and extract_ats_org_slug(row_url) == target_slug:
                return self._row_to_job(row)
        return None

    def deduplicate_org_shortlist(self) -> list[dict[str, str]]:
        """Keep only the single best-fit eligible role per organization; mark extra roles at same org skipped."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT job_id, company, title, status, compatibility_score
                FROM jobs
                WHERE policy_eligible = 1
                  AND status NOT IN ('skipped', 'rejected', 'blocked')
                ORDER BY LOWER(TRIM(company)),
                         CASE status
                           WHEN 'offer' THEN 6
                           WHEN 'interviewing' THEN 5
                           WHEN 'submitted' THEN 4
                           WHEN 'prefilled' THEN 3
                           WHEN 'packet_ready' THEN 2
                           ELSE 1
                         END DESC,
                         compatibility_score DESC
                """
            ).fetchall()

        kept_by_org: dict[str, dict[str, Any]] = {}
        skipped: list[dict[str, str]] = []
        for r in rows:
            org_key = r["company"].strip().lower()
            if org_key not in kept_by_org:
                kept_by_org[org_key] = dict(r)
            else:
                winner = kept_by_org[org_key]
                note = f"Skipped: 1-role-per-organization policy (keeping best fit '{winner['title']}' [{winner['job_id']}] for {r['company']})."
                self.set_status(r["job_id"], "skipped", notes=note)
                skipped.append({"job_id": r["job_id"], "company": r["company"], "title": r["title"], "kept": winner["title"]})
        return skipped

    def get_job(self, job_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
        return self._row_to_job(row)

    def list_jobs(
        self,
        *,
        status: str | None = None,
        eligible_only: bool = False,
        min_score: float = 0.0,
        limit: int = 200,
    ) -> list[dict[str, Any]]:
        sql = "SELECT * FROM jobs WHERE compatibility_score >= ?"
        params: list[Any] = [min_score]
        if status:
            sql += " AND status = ?"
            params.append(status)
        if eligible_only:
            sql += " AND policy_eligible = 1"
        sql += " ORDER BY policy_eligible DESC, compatibility_score DESC, updated_at DESC LIMIT ?"
        params.append(limit)
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [self._row_to_job(r) for r in rows if r is not None]  # type: ignore[misc]

    def update_score(
        self,
        job_id: str,
        *,
        score: float,
        role_profile: str,
        policy_eligible: bool,
        policy_reasons: list[str],
        match_report: dict[str, Any],
        comp_recommendation: dict[str, Any],
        remote_type: str | None = None,
    ) -> dict[str, Any] | None:
        now = _now()
        next_status = "blocked" if not policy_eligible else ("shortlisted" if score >= 65.0 else "scored")
        with self._connect() as conn:
            existing = conn.execute("SELECT status, remote_type FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not existing:
                return None
            # Preserve advanced statuses (packet_ready, prefilled, submitted, interviewing, offer, rejected)
            cur = existing["status"]
            final_status = cur if cur in {"packet_ready", "prefilled", "submitted", "interviewing", "offer", "rejected"} else next_status
            conn.execute(
                """
                UPDATE jobs
                SET compatibility_score = ?, recommended_role_profile = ?, policy_eligible = ?,
                    policy_reasons_json = ?, match_report_json = ?, comp_recommendation_json = ?,
                    remote_type = ?, status = ?, updated_at = ?
                WHERE job_id = ?
                """,
                (
                    round(score, 2),
                    role_profile,
                    1 if policy_eligible else 0,
                    json.dumps(policy_reasons, ensure_ascii=False),
                    json.dumps(match_report, ensure_ascii=False),
                    json.dumps(comp_recommendation, ensure_ascii=False),
                    remote_type or existing["remote_type"],
                    final_status,
                    now,
                    job_id,
                ),
            )
        self.log_event(job_id, "job_scored", f"Score={score:.1f} role={role_profile} eligible={policy_eligible}")
        return self.get_job(job_id)

    def set_status(self, job_id: str, status: str, notes: str | None = None, packet_dir: str | None = None) -> dict[str, Any] | None:
        if status not in VALID_STATUSES:
            raise ValueError(f"Invalid status '{status}'. Must be one of {sorted(VALID_STATUSES)}")
        now = _now()
        with self._connect() as conn:
            cur = conn.execute("SELECT notes, packet_dir FROM jobs WHERE job_id = ?", (job_id,)).fetchone()
            if not cur:
                return None
            new_notes = notes if notes is not None else cur["notes"]
            new_packet = packet_dir if packet_dir is not None else cur["packet_dir"]
            conn.execute(
                "UPDATE jobs SET status = ?, notes = ?, packet_dir = ?, updated_at = ? WHERE job_id = ?",
                (status, new_notes, new_packet, now, job_id),
            )
        self.log_event(job_id, "status_changed", f"Status -> {status}")
        return self.get_job(job_id)

    def enqueue_question(self, job_id: str | None, question: str, context: str = "") -> dict[str, Any]:
        now = _now()
        q_clean = question.strip()
        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM clarification_queue WHERE LOWER(question) = LOWER(?) AND status = 'pending'",
                (q_clean,),
            ).fetchone()
            if existing:
                return dict(existing)
            cur = conn.execute(
                """
                INSERT INTO clarification_queue (job_id, question, context, status, created_at)
                VALUES (?, ?, ?, 'pending', ?)
                """,
                (job_id, q_clean, context.strip(), now),
            )
            qid = cur.lastrowid
            row = conn.execute("SELECT * FROM clarification_queue WHERE question_id = ?", (qid,)).fetchone()
        self.log_event(job_id, "question_queued", f"Queued clarification question: {q_clean[:90]}")
        return dict(row)

    def list_questions(self, status: str | None = None) -> list[dict[str, Any]]:
        sql = "SELECT * FROM clarification_queue"
        params: list[Any] = []
        if status:
            sql += " WHERE status = ?"
            params.append(status)
        sql += " ORDER BY question_id DESC"
        with self._connect() as conn:
            rows = conn.execute(sql, params).fetchall()
        return [dict(r) for r in rows]

    def answer_question(
        self,
        question_id: int,
        answer: str,
        *,
        persisted_to_kb: bool = False,
        kb_question_id: str = "",
    ) -> dict[str, Any] | None:
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE clarification_queue
                SET answer = ?, status = 'answered', persisted_to_kb = ?, kb_question_id = ?, answered_at = ?
                WHERE question_id = ?
                """,
                (answer.strip(), 1 if persisted_to_kb else 0, kb_question_id, now, question_id),
            )
            row = conn.execute("SELECT * FROM clarification_queue WHERE question_id = ?", (question_id,)).fetchone()
        return dict(row) if row else None

    def record_discovery_run(self, channel: str, discovered_count: int, new_count: int, notes: str = "") -> None:
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO discovery_runs (channel, started_at, finished_at, discovered_count, new_count, notes)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (channel, now, now, discovered_count, new_count, notes),
            )

    def log_event(self, job_id: str | None, event_type: str, message: str, payload: dict[str, Any] | None = None) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO activity_log (job_id, event_type, message, payload_json, created_at) VALUES (?, ?, ?, ?, ?)",
                (job_id, event_type, message, json.dumps(payload or {}, ensure_ascii=False), _now()),
            )

    def upsert_application_record(
        self,
        *,
        job_id: str,
        company: str,
        title: str,
        apply_url: str,
        jd_snapshot: str,
        filled_details: dict[str, Any],
        resume_filename: str = "",
        submission_status: str = "prefilled",
        submitted_at: str = "",
        follow_up_actions: list[str] | None = None,
    ) -> dict[str, Any]:
        now = _now()
        actions_json = json.dumps(follow_up_actions, ensure_ascii=False) if follow_up_actions is not None else None
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM application_records WHERE job_id = ?", (job_id,)).fetchone()
            if existing:
                conn.execute(
                    """
                    UPDATE application_records
                    SET company = ?, title = ?, apply_url = ?, jd_snapshot = ?,
                        filled_details_json = ?, resume_filename = ?, submission_status = ?,
                        submitted_at = COALESCE(NULLIF(?, ''), submitted_at),
                        follow_up_actions_json = COALESCE(?, follow_up_actions_json),
                        updated_at = ?
                    WHERE job_id = ?
                    """,
                    (
                        company,
                        title,
                        apply_url,
                        jd_snapshot,
                        json.dumps(filled_details, ensure_ascii=False),
                        resume_filename or existing["resume_filename"],
                        submission_status,
                        submitted_at,
                        actions_json,
                        now,
                        job_id,
                    ),
                )
            else:
                conn.execute(
                    """
                    INSERT INTO application_records (
                        job_id, company, title, apply_url, jd_snapshot, filled_details_json,
                        resume_filename, submission_status, submitted_at, follow_up_actions_json, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        job_id,
                        company,
                        title,
                        apply_url,
                        jd_snapshot,
                        json.dumps(filled_details, ensure_ascii=False),
                        resume_filename,
                        submission_status,
                        submitted_at or (now if submission_status == "submitted" else ""),
                        actions_json or "[]",
                        now,
                    ),
                )
            row = conn.execute("SELECT * FROM application_records WHERE job_id = ?", (job_id,)).fetchone()
        return self._row_to_app_record(row)  # type: ignore[return-value]

    def update_application_email_status(
        self,
        job_id: str,
        *,
        email_ack_received: bool,
        email_stage: str,
        email_ack_subject: str = "",
        email_ack_date: str = "",
        email_ack_snippet: str = "",
        email_thread_url: str = "",
        follow_up_actions: list[str] | None = None,
    ) -> dict[str, Any] | None:
        now = _now()
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE application_records
                SET email_ack_received = ?, email_stage = ?, email_ack_subject = ?,
                    email_ack_date = ?, email_ack_snippet = ?, email_thread_url = ?,
                    follow_up_actions_json = ?, last_email_checked_at = ?, updated_at = ?
                WHERE job_id = ?
                """,
                (
                    1 if email_ack_received else 0,
                    email_stage,
                    email_ack_subject,
                    email_ack_date,
                    email_ack_snippet,
                    email_thread_url,
                    json.dumps(follow_up_actions or [], ensure_ascii=False),
                    now,
                    now,
                    job_id,
                ),
            )
            row = conn.execute("SELECT * FROM application_records WHERE job_id = ?", (job_id,)).fetchone()
        return self._row_to_app_record(row)

    def touch_application_email_checked(self, job_id: str) -> dict[str, Any] | None:
        now = _now()
        with self._connect() as conn:
            conn.execute(
                "UPDATE application_records SET last_email_checked_at = ? WHERE job_id = ?",
                (now, job_id),
            )
            row = conn.execute("SELECT * FROM application_records WHERE job_id = ?", (job_id,)).fetchone()
        return self._row_to_app_record(row)

    def _row_to_app_record(self, row: sqlite3.Row | None) -> dict[str, Any] | None:
        if row is None:
            return None
        d = dict(row)
        d["email_ack_received"] = bool(d["email_ack_received"])
        d["filled_details"] = json.loads(d.pop("filled_details_json") or "{}")
        d["follow_up_actions"] = json.loads(d.pop("follow_up_actions_json") or "[]")
        return d

    def list_application_records(self) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM application_records ORDER BY updated_at DESC").fetchall()
        return [self._row_to_app_record(r) for r in rows if r is not None]  # type: ignore[misc]

    def get_application_record(self, job_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM application_records WHERE job_id = ?", (job_id,)).fetchone()
        return self._row_to_app_record(row)

    # ---------------- Direct Email Outreach ----------------

    def is_outreach_duplicate(self, recipient_email: str, company: str) -> tuple[bool, str]:
        email_norm = (recipient_email or "").strip().lower()
        comp_norm = normalize_company_name(company)
        domain = _email_root_domain(email_norm)
        is_corp_domain = bool(domain) and domain not in FREEMAIL_DOMAINS

        with self._connect() as conn:
            if email_norm:
                row = conn.execute(
                    "SELECT outreach_id, status FROM outreach_emails WHERE LOWER(recipient_email) = ? LIMIT 1",
                    (email_norm,),
                ).fetchone()
                if row:
                    return True, f"Already in outreach queue/history ({row['status']}): {email_norm}"

            if is_corp_domain:
                row = conn.execute(
                    "SELECT outreach_id, company FROM outreach_emails WHERE recipient_domain = ? LIMIT 1",
                    (domain,),
                ).fetchone()
                if row:
                    return True, f"Corporate domain already contacted in outreach: {domain} ({row['company']})"

            is_real_company = bool(comp_norm) and len(comp_norm) >= 3 and comp_norm not in PLACEHOLDER_COMPANIES
            if is_real_company:
                row = conn.execute(
                    "SELECT outreach_id, company FROM outreach_emails WHERE company_norm = ? LIMIT 1",
                    (comp_norm,),
                ).fetchone()
                if row:
                    return True, f"Company already contacted in outreach: {row['company']}"

            # Cross-pipeline dedup against submitted portal applications
            app_rows = conn.execute(
                "SELECT company, apply_url FROM application_records WHERE submission_status = 'submitted'"
            ).fetchall()
            for ar in app_rows:
                ar_comp = normalize_company_name(ar["company"])
                if is_real_company and ar_comp == comp_norm:
                    return True, f"Company already applied via portal: {ar['company']}"
                if is_corp_domain:
                    ar_domain = extract_custom_root_domain(ar["apply_url"])
                    if ar_domain and ar_domain == domain:
                        return True, f"Corporate domain already applied via portal: {domain} ({ar['company']})"
                    ar_slug = extract_ats_org_slug(ar["apply_url"])
                    dom_label = domain.split(".", 1)[0]
                    if ar_slug and len(dom_label) >= 4 and ar_slug == dom_label:
                        return True, f"Organization already applied via portal: {ar['company']} ({domain})"

        return False, ""

    def upsert_outreach_email(self, lead: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        email_norm = (lead.get("recipient_email") or "").strip().lower()
        company = (lead.get("company") or "Unknown").strip()
        comp_norm = normalize_company_name(company)
        domain = _email_root_domain(email_norm)
        dedupe_key = make_outreach_dedupe_key(email_norm, company)
        now = _now()

        with self._connect() as conn:
            existing = conn.execute(
                "SELECT * FROM outreach_emails WHERE dedupe_key = ?",
                (dedupe_key,),
            ).fetchone()
            if existing:
                return dict(existing), False

            outreach_id = f"out-{dedupe_key}"
            conn.execute(
                """
                INSERT INTO outreach_emails (
                    outreach_id, dedupe_key, source_platform, post_url, post_author, post_date, post_text,
                    recipient_email, recipient_name, company, company_norm, recipient_domain,
                    role_title, compatibility_score, recommended_role_profile,
                    draft_subject, draft_body, resume_filename, status, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    outreach_id,
                    dedupe_key,
                    (lead.get("source_platform") or "web").strip(),
                    (lead.get("post_url") or "").strip(),
                    (lead.get("post_author") or "").strip(),
                    (lead.get("post_date") or "").strip(),
                    (lead.get("post_text") or "").strip(),
                    email_norm,
                    (lead.get("recipient_name") or "").strip(),
                    company,
                    comp_norm,
                    domain,
                    (lead.get("role_title") or "Software Engineer").strip(),
                    float(lead.get("compatibility_score") or 0.0),
                    (lead.get("recommended_role_profile") or "").strip(),
                    (lead.get("draft_subject") or "").strip(),
                    (lead.get("draft_body") or "").strip(),
                    (lead.get("resume_filename") or "").strip(),
                    (lead.get("status") or "queued").strip(),
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM outreach_emails WHERE outreach_id = ?", (outreach_id,)).fetchone()
        return dict(row), True  # type: ignore[arg-type]

    def list_outreach_emails(self, status: str | None = None) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if status:
                rows = conn.execute(
                    "SELECT * FROM outreach_emails WHERE status = ? ORDER BY created_at ASC",
                    (status,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM outreach_emails ORDER BY CASE status WHEN 'sending' THEN 0 WHEN 'queued' THEN 1 WHEN 'sent' THEN 2 WHEN 'failed' THEN 3 ELSE 4 END, updated_at DESC"
                ).fetchall()
        return [dict(r) for r in rows]

    def get_outreach_email(self, outreach_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM outreach_emails WHERE outreach_id = ?", (outreach_id,)).fetchone()
        return dict(row) if row else None

    def update_outreach_status(
        self,
        outreach_id: str,
        *,
        status: str,
        skip_reason: str = "",
        gmail_message_id: str = "",
        gmail_thread_id: str = "",
        gmail_thread_url: str = "",
        sent_at: str = "",
    ) -> dict[str, Any] | None:
        if status not in VALID_OUTREACH_STATUSES:
            raise ValueError(f"Invalid outreach status: {status}")
        now = _now()
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM outreach_emails WHERE outreach_id = ?", (outreach_id,)).fetchone()
            if not existing:
                return None
            final_sent_at = sent_at or (now if status == "sent" and not existing["sent_at"] else existing["sent_at"])
            final_msg_id = gmail_message_id or existing["gmail_message_id"]
            final_thr_id = gmail_thread_id or existing["gmail_thread_id"]
            final_thr_url = gmail_thread_url or existing["gmail_thread_url"]
            final_skip = skip_reason if status in ("skipped", "failed") else ("" if status in ("queued", "sending", "sent") else existing["skip_reason"])
            conn.execute(
                """
                UPDATE outreach_emails
                SET status = ?, skip_reason = ?, gmail_message_id = ?, gmail_thread_id = ?,
                    gmail_thread_url = ?, sent_at = ?, updated_at = ?
                WHERE outreach_id = ?
                """,
                (status, final_skip, final_msg_id, final_thr_id, final_thr_url, final_sent_at, now, outreach_id),
            )
            row = conn.execute("SELECT * FROM outreach_emails WHERE outreach_id = ?", (outreach_id,)).fetchone()
        return dict(row) if row else None

    def update_outreach_reply(
        self,
        outreach_id: str,
        *,
        reply_stage: str,
        reply_subject: str = "",
        reply_date: str = "",
        reply_snippet: str = "",
        gmail_thread_url: str = "",
    ) -> dict[str, Any] | None:
        now = _now()
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM outreach_emails WHERE outreach_id = ?", (outreach_id,)).fetchone()
            if not existing:
                return None
            final_url = gmail_thread_url or existing["gmail_thread_url"]
            conn.execute(
                """
                UPDATE outreach_emails
                SET reply_stage = ?, reply_subject = ?, reply_date = ?, reply_snippet = ?,
                    gmail_thread_url = ?, last_reply_checked_at = ?, updated_at = ?
                WHERE outreach_id = ?
                """,
                (reply_stage, reply_subject, reply_date, reply_snippet, final_url, now, now, outreach_id),
            )
            row = conn.execute("SELECT * FROM outreach_emails WHERE outreach_id = ?", (outreach_id,)).fetchone()
        return dict(row) if row else None

    def touch_outreach_reply_checked(self, outreach_ids: list[str]) -> int:
        clean = [str(oid).strip() for oid in outreach_ids if str(oid or "").strip()]
        if not clean:
            return 0
        now = _now()
        with self._connect() as conn:
            conn.executemany(
                "UPDATE outreach_emails SET last_reply_checked_at = ? WHERE outreach_id = ?",
                [(now, oid) for oid in clean],
            )
        return len(clean)

    def update_outreach_draft(
        self,
        outreach_id: str,
        *,
        draft_subject: str,
        draft_body: str,
        company: str | None = None,
        recipient_name: str | None = None,
    ) -> dict[str, Any] | None:
        now = _now()
        with self._connect() as conn:
            existing = conn.execute("SELECT * FROM outreach_emails WHERE outreach_id = ?", (outreach_id,)).fetchone()
            if not existing:
                return None
            new_company = company if company is not None else existing["company"]
            new_comp_norm = normalize_company_name(new_company)
            new_rname = recipient_name if recipient_name is not None else existing["recipient_name"]
            conn.execute(
                """
                UPDATE outreach_emails
                SET draft_subject = ?, draft_body = ?, company = ?, company_norm = ?,
                    recipient_name = ?, updated_at = ?
                WHERE outreach_id = ?
                """,
                (draft_subject, draft_body, new_company, new_comp_norm, new_rname, now, outreach_id),
            )
            row = conn.execute("SELECT * FROM outreach_emails WHERE outreach_id = ?", (outreach_id,)).fetchone()
        return dict(row) if row else None

    def count_outreach_sent_last_24h(self) -> int:
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=24)).isoformat()
        with self._connect() as conn:
            cnt = conn.execute(
                "SELECT COUNT(*) FROM outreach_emails WHERE status = 'sent' AND sent_at >= ?",
                (cutoff,),
            ).fetchone()[0]
        return int(cnt)

    def create_outreach_run(self, batch_limit: int = 20) -> int:
        now = _now()
        with self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO outreach_runs (started_at, status, batch_limit) VALUES (?, 'running', ?)",
                (now, int(batch_limit)),
            )
            return int(cur.lastrowid)

    def update_outreach_run(self, run_id: int, **fields: Any) -> dict[str, Any] | None:
        allowed = {"finished_at", "status", "discovered_count", "eligible_count", "sent_count", "failed_count", "notes"}
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return None
        cols = ", ".join(f"{k} = ?" for k in updates)
        vals = list(updates.values()) + [run_id]
        with self._connect() as conn:
            conn.execute(f"UPDATE outreach_runs SET {cols} WHERE run_id = ?", vals)
            row = conn.execute("SELECT * FROM outreach_runs WHERE run_id = ?", (run_id,)).fetchone()
        return dict(row) if row else None

    def list_outreach_runs(self, limit: int = 10) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute("SELECT * FROM outreach_runs ORDER BY run_id DESC LIMIT ?", (int(limit),)).fetchall()
        return [dict(r) for r in rows]

    def get_recently_probed_domains(self, ttl_days: int = 7) -> set[str]:
        cutoff = (datetime.now(timezone.utc) - timedelta(days=int(ttl_days))).isoformat()
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT domain FROM outreach_probed_domains WHERE checked_at >= ?",
                (cutoff,),
            ).fetchall()
        return {str(r["domain"]).strip().lower() for r in rows if r["domain"]}

    def mark_probed_domains(self, domains: list[str] | set[str], *, status: str = "no_email") -> int:
        clean = [str(d).strip().lower() for d in domains if str(d or "").strip()]
        if not clean:
            return 0
        now = _now()
        with self._connect() as conn:
            conn.executemany(
                """
                INSERT INTO outreach_probed_domains (domain, status, checked_at)
                VALUES (?, ?, ?)
                ON CONFLICT(domain) DO UPDATE SET status = excluded.status, checked_at = excluded.checked_at
                """,
                [(d, status, now) for d in clean],
            )
        return len(clean)

    def dashboard_stats(self) -> dict[str, Any]:
        with self._connect() as conn:
            status_rows = conn.execute("SELECT status, COUNT(*) AS cnt FROM jobs GROUP BY status").fetchall()
            eligible = conn.execute("SELECT COUNT(*) FROM jobs WHERE policy_eligible = 1").fetchone()[0]
            total = conn.execute("SELECT COUNT(*) FROM jobs").fetchone()[0]
            pending_q = conn.execute("SELECT COUNT(*) FROM clarification_queue WHERE status = 'pending'").fetchone()[0]
            recent_runs = [
                dict(r)
                for r in conn.execute("SELECT * FROM discovery_runs ORDER BY run_id DESC LIMIT 10").fetchall()
            ]
            recent_events = [
                dict(r)
                for r in conn.execute("SELECT * FROM activity_log ORDER BY event_id DESC LIMIT 15").fetchall()
            ]
        return {
            "total_jobs": total,
            "eligible_jobs": eligible,
            "by_status": {r["status"]: r["cnt"] for r in status_rows},
            "pending_clarifications": pending_q,
            "recent_discovery_runs": recent_runs,
            "recent_events": recent_events,
        }
