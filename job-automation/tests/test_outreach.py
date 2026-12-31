"""Automated tests for Direct Email Outreach discovery, drafting, spaced sending, reply tracking, and API."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

from job_automation.db import ApplicationDB


def test_outreach_schema_dedup_and_rolling_24h_cap(tmp_path: Path):
    db = ApplicationDB(tmp_path / "outreach.db")

    # Seed one portal application to AcmeAI (corporate domain acme.ai)
    job, _ = db.upsert_job(
        source="test",
        company="AcmeAI",
        title="AI Engineer",
        location="Remote",
        remote_type="remote",
        url="https://careers.acme.ai/jobs/1",
        apply_url="https://careers.acme.ai/jobs/1",
        jd_text="Remote Python FastAPI",
    )
    db.upsert_application_record(
        job_id=job["job_id"],
        company="AcmeAI",
        title="AI Engineer",
        apply_url="https://careers.acme.ai/jobs/1",
        jd_snapshot="Remote Python",
        filled_details={},
        resume_filename="resume.pdf",
        submission_status="submitted",
    )

    # Same corporate domain or same company name blocked against portal submissions
    is_dup, reason = db.is_outreach_duplicate("founder@acme.ai", "Acme Labs")
    assert is_dup is True and "domain" in reason.lower()
    is_dup2, reason2 = db.is_outreach_duplicate("cto@other.io", "AcmeAI Inc")
    assert is_dup2 is True and "company" in reason2.lower()

    # Freemail address for Startup Alpha does NOT block different freemail for Startup Beta
    rec_a, created_a = db.upsert_outreach_email(
        {
            "source_platform": "hn",
            "post_url": "https://news.ycombinator.com/item?id=1",
            "post_author": "alice",
            "post_date": "2026-12-17T00:00:00+00:00",
            "post_text": "Hiring remote AI engineer",
            "recipient_email": "alice@gmail.com",
            "recipient_name": "Alice",
            "company": "Startup Alpha",
            "role_title": "AI Engineer",
            "draft_subject": "AI Engineer - Alex Rivera",
            "draft_body": "Hi Alice...",
            "resume_filename": "resume.pdf",
        }
    )
    assert created_a is True and rec_a["status"] == "queued"

    dup_beta, _ = db.is_outreach_duplicate("bob@gmail.com", "Startup Beta")
    assert dup_beta is False
    dup_same_email, _ = db.is_outreach_duplicate("alice@gmail.com", "Startup Beta")
    assert dup_same_email is True

    # Corporate domain in outreach_emails blocks another person at the same startup
    rec_c, _ = db.upsert_outreach_email(
        {
            "source_platform": "bluesky",
            "post_url": "https://bsky.app/post/1",
            "post_author": "cto",
            "post_date": "2026-12-17T00:00:00+00:00",
            "post_text": "Hiring backend eng",
            "recipient_email": "cto@novaops.io",
            "recipient_name": "Sam",
            "company": "NovaOps",
            "role_title": "Backend Engineer",
            "draft_subject": "Backend Engineer - Alex Rivera",
            "draft_body": "Hi Sam...",
            "resume_filename": "resume.pdf",
        }
    )
    dup_nova, _ = db.is_outreach_duplicate("jobs@novaops.io", "NovaOps Labs")
    assert dup_nova is True

    # Rolling 24h cap counts only 'sent' rows within the last 24 hours
    old_ts = (datetime.now(timezone.utc) - timedelta(hours=25)).isoformat()
    recent_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    db.update_outreach_status(rec_a["outreach_id"], status="sent", sent_at=old_ts, gmail_message_id="m1")
    db.update_outreach_status(rec_c["outreach_id"], status="sent", sent_at=recent_ts, gmail_message_id="m2")
    assert db.count_outreach_sent_last_24h() == 1


def test_extract_emails_handles_obfuscated_and_blocks_junk():
    from job_automation.discovery.social_posts import extract_emails_from_text

    text = (
        "Hiring remote AI Engineer! Email alex [at] buildfast [dot] ai. "
        "Or mailto:jobs@nova-labs.io, or sam (at) vectordb dot dev. "
        "Ignore noreply@linkedin.com, test@example.com, alerts@sentry.io, bot@x.com."
    )
    emails = extract_emails_from_text(text)
    assert emails == ["alex@buildfast.ai", "jobs@nova-labs.io", "sam@vectordb.dev"]


def test_discover_outreach_leads_filters_geo_role_freshness_and_dedup(tmp_path: Path):
    import httpx
    from job_automation.kb_bridge import CandidateKB
    from job_automation.discovery.social_posts import discover_email_outreach_leads

    db = ApplicationDB(tmp_path / "disc.db")
    kb = CandidateKB()
    now_iso = datetime.now(timezone.utc).isoformat()
    old_iso = (datetime.now(timezone.utc) - timedelta(days=25)).isoformat()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "hn.algolia.com" in url and "tags=story" in url:
            return httpx.Response(200, json={"hits": [{"objectID": "99999", "title": "Ask HN: Who is hiring? (December 2026)"}]})
        if "hn.algolia.com" in url and "story_99999" in url:
            return httpx.Response(
                200,
                json={
                    "hits": [
                        {
                            "objectID": "c1",
                            "author": "cto_ai",
                            "created_at": now_iso,
                            "comment_text": "VectorStack | AI Systems Engineer | Remote | Python, FastAPI, LangGraph, PostgreSQL. Email jobs [at] vectorstack [dot] ai.",
                        },
                        {
                            "objectID": "c2",
                            "author": "us_only",
                            "created_at": now_iso,
                            "comment_text": "USCorp | Backend Engineer | Remote (US Only) | Python. Email hr@uscorp.io",
                        },
                        {
                            "objectID": "c3",
                            "author": "shopify",
                            "created_at": now_iso,
                            "comment_text": "StoreCo | Shopify Developer | Remote Worldwide | Liquid. Email hi@storeco.io",
                        },
                    ]
                },
            )
        if "public.api.bsky.app" in url:
            return httpx.Response(
                200,
                json={
                    "posts": [
                        {
                            "uri": "at://did:plc:1/app.bsky.feed.post/abc",
                            "author": {"handle": "founder.bsky.social", "displayName": "Maya"},
                            "record": {
                                "text": "We're hiring a remote Backend / AI Engineer (Python, FastAPI, LLMs). Send CV to maya@kestrelai.dev",
                                "createdAt": now_iso,
                            },
                        },
                        {
                            "uri": "at://did:plc:2/app.bsky.feed.post/old",
                            "author": {"handle": "old.bsky.social", "displayName": "Old"},
                            "record": {
                                "text": "Hiring remote Python Engineer email old@stale.dev",
                                "createdAt": old_iso,
                            },
                        },
                    ]
                },
            )
        return httpx.Response(200, json={"hits": [], "posts": [], "data": {"children": []}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = discover_email_outreach_leads(db, kb, sources=["hn", "bluesky"], client=client)
    emails = [lead["recipient_email"] for lead in res["leads"]]
    assert "jobs@vectorstack.ai" in emails
    assert "maya@kestrelai.dev" in emails
    assert "hr@uscorp.io" not in emails
    assert "hi@storeco.io" not in emails
    assert "old@stale.dev" not in emails


def test_outreach_writer_generates_varied_human_confidential_safe_emails():
    from job_automation.kb_bridge import CandidateKB
    from job_automation.human_writer import audit_human_writing
    from job_automation.outreach_writer import draft_outreach_email, sanitize_windows_cli_subject

    kb = CandidateKB()
    lead = {
        "source_platform": "hn",
        "company": "VectorStack",
        "role_title": "AI Systems Engineer",
        "recipient_name": "Alex",
        "recipient_email": "alex@vectorstack.ai",
        "post_text": "Hiring remote AI Systems Engineer working on FastAPI, LangGraph, PostgreSQL, and production LLM gateways.",
    }
    drafts = [draft_outreach_email(kb, lead, variant_index=i) for i in range(4)]
    bodies = [d["body"] for d in drafts]
    subjects = [d["subject"] for d in drafts]

    # All 4 variants are distinct, concise (70-165 words), natural, and confidentiality-clean
    assert len(set(bodies)) == 4
    assert len(set(subjects)) >= 3
    for d in drafts:
        wc = len(d["body"].split())
        assert 70 <= wc <= 165, f"Unexpected word count {wc}: {d['body']}"
        assert audit_human_writing(d["body"]) == []
        assert audit_human_writing(d["subject"]) == []
        assert kb.check_confidential(d["subject"] + "\n" + d["body"]) == []
        assert "Northstar Cloud" in d["body"] or "FinSight" in d["body"]
        assert not any(ch in d["subject"] for ch in ('"', "%", "&", "|", "<", ">", "\u2014", "\u2013"))

    assert sanitize_windows_cli_subject('AI & ML "Lead" \u2014 100% Remote <Fast>') == "AI and ML Lead - 100pct Remote Fast"


def test_send_via_gmail_uses_utf8_body_file_and_cleans_up(tmp_path: Path, monkeypatch):
    import subprocess
    from job_automation.outreach_sender import send_outreach_email_via_gmail

    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4 dummy")
    captured = {}

    def fake_run(cmd, **kwargs):
        captured["cmd"] = cmd
        idx = cmd.index("--body-file")
        body_path = Path(cmd[idx + 1])
        captured["body_path"] = body_path
        captured["body_text"] = body_path.read_text(encoding="utf-8")
        return subprocess.CompletedProcess(
            cmd, 0, stdout='{"id": "msg123", "threadId": "thr456"}', stderr=""
        )

    monkeypatch.setattr("shutil.which", lambda n: "gmail.cmd" if "gmail" in n else None)
    monkeypatch.setattr("subprocess.run", fake_run)
    monkeypatch.delenv("AGY_UNATTENDED", raising=False)

    res = send_outreach_email_via_gmail(
        recipient_email="founder@vectorstack.ai",
        subject='AI & Backend \u2014 "100%"',
        body="Hi Alex,\n\nI built 50% faster pipelines.\n\nThanks,\nAlex",
        resume_path=resume,
    )
    assert res["message_id"] == "msg123"
    assert res["thread_url"] == "https://mail.google.com/mail/u/0/#all/thr456"
    assert "50% faster" in captured["body_text"]
    assert not captured["body_path"].exists()
    subj_val = captured["cmd"][captured["cmd"].index("--subject") + 1]
    assert '"' not in subj_val and "%" not in subj_val and "\u2014" not in subj_val


def test_crash_recovery_reconciles_sent_and_fails_closed_otherwise(tmp_path: Path, monkeypatch):
    import subprocess
    from job_automation.outreach_sender import reconcile_stale_sending_rows

    db = ApplicationDB(tmp_path / "rec.db")
    r1, _ = db.upsert_outreach_email(
        {
            "source_platform": "hn",
            "post_url": "u1",
            "post_author": "a",
            "post_date": "",
            "post_text": "p1",
            "recipient_email": "delivered@co1.ai",
            "recipient_name": "A",
            "company": "Co1",
            "role_title": "AI Eng",
            "draft_subject": "S1",
            "draft_body": "B1",
            "resume_filename": "r.pdf",
        }
    )
    r2, _ = db.upsert_outreach_email(
        {
            "source_platform": "hn",
            "post_url": "u2",
            "post_author": "b",
            "post_date": "",
            "post_text": "p2",
            "recipient_email": "unsent@co2.ai",
            "recipient_name": "B",
            "company": "Co2",
            "role_title": "AI Eng",
            "draft_subject": "S2",
            "draft_body": "B2",
            "resume_filename": "r.pdf",
        }
    )
    db.update_outreach_status(r1["outreach_id"], status="sending")
    db.update_outreach_status(r2["outreach_id"], status="sending")

    def fake_run(cmd, **kwargs):
        q = cmd[-1]
        if "delivered@co1.ai" in q:
            return subprocess.CompletedProcess(
                cmd, 0, stdout='[{"id": "m_sent_1", "threadId": "t_sent_1"}]', stderr=""
            )
        return subprocess.CompletedProcess(cmd, 0, stdout="[]", stderr="")

    monkeypatch.setattr("shutil.which", lambda n: "gmail.cmd" if "gmail" in n else None)
    monkeypatch.setattr("subprocess.run", fake_run)

    stats = reconcile_stale_sending_rows(db)
    assert stats == {"reconciled_sent": 1, "marked_failed": 1}
    assert db.get_outreach_email(r1["outreach_id"])["status"] == "sent"
    assert db.get_outreach_email(r2["outreach_id"])["status"] == "failed"


def test_batch_controller_enforces_daily_cap_and_clean_stop(tmp_path: Path, monkeypatch):
    import asyncio
    from job_automation.kb_bridge import CandidateKB
    from job_automation.outreach_sender import OutreachBatchController

    db = ApplicationDB(tmp_path / "batch.db")
    kb = CandidateKB()
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4 dummy")
    monkeypatch.setenv("JOB_AUTOMATION_RESUME_PDF", str(resume))
    monkeypatch.delenv("AGY_UNATTENDED", raising=False)

    for i in range(3):
        db.upsert_outreach_email(
            {
                "source_platform": "hn",
                "post_url": f"u{i}",
                "post_author": f"a{i}",
                "post_date": "",
                "post_text": "Remote AI Engineer Python FastAPI",
                "recipient_email": f"cto{i}@startup{i}.ai",
                "recipient_name": "Alex",
                "company": f"Startup{i}",
                "role_title": "AI Engineer",
                "draft_subject": "AI Engineer - Alex Rivera",
                "draft_body": "Hi Alex, applying for AI Engineer with Northstar Cloud backend background.",
                "resume_filename": resume.name,
            }
        )

    sent_calls = []

    def fake_send(**kwargs):
        sent_calls.append(kwargs["recipient_email"])
        return {
            "message_id": f"m{len(sent_calls)}",
            "thread_id": f"t{len(sent_calls)}",
            "thread_url": f"https://mail.google.com/mail/u/0/#all/t{len(sent_calls)}",
        }

    monkeypatch.setattr("job_automation.outreach_sender.send_outreach_email_via_gmail", fake_send)
    monkeypatch.setattr(
        "job_automation.outreach_sender.reconcile_stale_sending_rows",
        lambda _db, **kw: {"reconciled_sent": 0, "marked_failed": 0},
    )
    monkeypatch.setattr(
        "job_automation.outreach_sender.discover_email_outreach_leads",
        lambda *a, **kw: {"leads": [], "discovered_count": 0, "eligible_count": 0, "source_counts": {}, "errors": []},
    )

    async def _run():
        ctrl = OutreachBatchController(db, kb, daily_cap=2)
        await ctrl.start_batch(batch_limit=20, min_delay_sec=0.01, max_delay_sec=0.02)
        await ctrl.wait_done()
        return ctrl.state()

    st = asyncio.run(_run())
    assert len(sent_calls) == 2
    assert st["sent_in_batch"] == 2
    assert db.count_outreach_sent_last_24h() == 2


def test_check_outreach_replies_catches_casual_founder_reply(tmp_path: Path, monkeypatch):
    import json as _json
    import subprocess
    from job_automation.email_tracker import check_outreach_replies

    db = ApplicationDB(tmp_path / "reply.db")
    rec, _ = db.upsert_outreach_email(
        {
            "source_platform": "hn",
            "post_url": "u1",
            "post_author": "alex",
            "post_date": "",
            "post_text": "Hiring AI Engineer",
            "recipient_email": "alex@vectorstack.ai",
            "recipient_name": "Alex",
            "company": "VectorStack",
            "role_title": "AI Engineer",
            "draft_subject": "AI Engineer - Alex Rivera",
            "draft_body": "Hi Alex...",
            "resume_filename": "r.pdf",
        }
    )
    sent_iso = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    db.update_outreach_status(
        rec["outreach_id"],
        status="sent",
        sent_at=sent_iso,
        gmail_message_id="m1",
        gmail_thread_id="thr_founder_1",
        gmail_thread_url="https://mail.google.com/mail/u/0/#all/thr_founder_1",
    )

    reply_ts_ms = str(int((datetime.now(timezone.utc) - timedelta(minutes=15)).timestamp() * 1000))
    fake_reply = [
        {
            "id": "m_reply_1",
            "threadId": "thr_founder_1",
            "internalDate": reply_ts_ms,
            "snippet": "Hey Alex, thanks for reaching out! Free to chat Thursday at 4pm IST?",
            "payload": {
                "headers": [
                    {"name": "From", "value": "Alex Chen <alex@vectorstack.ai>"},
                    {"name": "Subject", "value": "Re: AI Engineer - Alex Rivera"},
                    {"name": "Date", "value": "Fri, 18 Dec 2026 02:30:00 +0000"},
                ],
                "mimeType": "text/plain",
                "body": {},
            },
        }
    ]

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(cmd, 0, stdout=_json.dumps(fake_reply), stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    res = check_outreach_replies(db, "gmail.cmd")
    assert res["checked"] == 1
    assert res["replies_found"] == 1
    updated = db.get_outreach_email(rec["outreach_id"])
    assert updated["reply_stage"] in ("replied", "interview_invite", "action_required")
    assert updated["gmail_thread_url"] == "https://mail.google.com/mail/u/0/#all/thr_founder_1"
    assert "Thursday" in updated["reply_snippet"]


def test_outreach_api_endpoints_and_dashboard_html(tmp_path: Path, monkeypatch):
    from fastapi.testclient import TestClient
    from job_automation.web import create_app

    app = create_app(db_path=tmp_path / "web_out.db", packets_root=tmp_path / "packets", enable_auto_email_sync=False)
    client = TestClient(app)

    # HTML exposes separate Direct Outreach view and controls
    html = client.get("/").text
    for marker in (
        'data-nav="outreach"',
        'id="view-outreach"',
        'id="btn-outreach-start"',
        'id="btn-outreach-stop"',
        'id="btn-outreach-discover"',
    ):
        assert marker in html

    # Empty state returns clean counts with no daily cap (20/batch unlimited per day)
    r0 = client.get("/api/outreach")
    assert r0.status_code == 200
    body0 = r0.json()
    assert body0["daily_cap"] is None
    assert body0["batch_size"] == 20
    assert body0["target_queue_size"] == 200
    assert body0["daily_sent_24h"] == 0
    assert body0["batch_state"]["running"] is False

    # Discover populates queued leads without sending
    monkeypatch.setattr(
        "job_automation.web.discover_email_outreach_leads",
        lambda db, kb, **kw: {
            "leads": [
                {
                    "source_platform": "hn",
                    "post_url": "https://news.ycombinator.com/item?id=12",
                    "post_author": "maya",
                    "post_date": "2026-12-17T00:00:00+00:00",
                    "post_text": "Hiring remote AI Systems Engineer (Python, FastAPI, LangGraph). Email maya@vectorai.dev",
                    "recipient_email": "maya@vectorai.dev",
                    "recipient_name": "Maya",
                    "company": "VectorAI",
                    "role_title": "AI Systems Engineer",
                    "compatibility_score": 88.0,
                    "recommended_role_profile": "ai-systems-engineer",
                }
            ],
            "discovered_count": 5,
            "eligible_count": 1,
            "source_counts": {"hn": 5},
            "errors": [],
        },
    )
    r_disc = client.post("/api/outreach/discover")
    assert r_disc.status_code == 200
    assert r_disc.json()["queued_added"] == 1

    items = client.get("/api/outreach").json()["items"]
    assert len(items) == 1
    oid = items[0]["outreach_id"]
    assert items[0]["status"] == "queued"

    # Skip and retry controls work cleanly
    r_skip = client.post(f"/api/outreach/{oid}/skip")
    assert r_skip.status_code == 200 and r_skip.json()["item"]["status"] == "skipped"
    r_retry = client.post(f"/api/outreach/{oid}/retry")
    assert r_retry.status_code == 200 and r_retry.json()["item"]["status"] == "queued"


def test_review_fix_1_obfuscated_emails_no_prose_fabrication():
    from job_automation.discovery.social_posts import extract_emails_from_text

    # Ordinary prose with "at domain.tld" must NOT fabricate emails
    assert extract_emails_from_text("Hiring an engineer at acme.ai! Join us at startup.io.") == []
    # Literal @ with obfuscated [dot] and 1-char domain labels must extract cleanly
    assert extract_emails_from_text("Reach out to alex@buildfast [dot] ai or jobs@x.ai or hi [at] y [dot] dev.") == [
        "alex@buildfast.ai",
        "jobs@x.ai",
        "hi@y.dev",
    ]


def test_review_fix_2_send_passes_json_and_falls_back_to_sent_lookup(tmp_path: Path, monkeypatch):
    import subprocess
    from job_automation.outreach_sender import send_outreach_email_via_gmail

    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4 dummy")
    calls = []

    def fake_run(cmd, **kwargs):
        calls.append(cmd)
        if "send-with-attachment" in cmd:
            return subprocess.CompletedProcess(cmd, 0, stdout="Email with attachment sent.\n", stderr="")
        return subprocess.CompletedProcess(
            cmd, 0, stdout='[{"id": "sent_m9", "threadId": "sent_t9"}]', stderr=""
        )

    monkeypatch.setattr("shutil.which", lambda n: "gmail.cmd" if "gmail" in n else None)
    monkeypatch.setattr("subprocess.run", fake_run)
    monkeypatch.delenv("AGY_UNATTENDED", raising=False)

    res = send_outreach_email_via_gmail(
        recipient_email="founder@x.ai",
        subject="AI Engineer - Alex Rivera",
        body="Hi there,\n\nApplying for the role.\n\nBest,\nAlex",
        resume_path=resume,
    )
    assert "--json" in calls[0]
    assert "--default-style" in calls[0]
    assert res["message_id"] == "sent_m9"
    assert res["thread_id"] == "sent_t9"
    assert res["thread_url"] == "https://mail.google.com/mail/u/0/#all/sent_t9"


def test_review_fix_3_batch_respects_mid_batch_skip_and_clean_stop(tmp_path: Path, monkeypatch):
    import asyncio
    from job_automation.kb_bridge import CandidateKB
    from job_automation.outreach_sender import OutreachBatchController

    db = ApplicationDB(tmp_path / "skip_race.db")
    kb = CandidateKB()
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4 dummy")
    monkeypatch.setenv("JOB_AUTOMATION_RESUME_PDF", str(resume))
    monkeypatch.delenv("AGY_UNATTENDED", raising=False)

    r1, _ = db.upsert_outreach_email(
        {
            "source_platform": "hn", "post_url": "https://news.ycombinator.com/item?id=1",
            "post_author": "a", "post_date": "", "post_text": "Remote AI Engineer Python",
            "recipient_email": "cto1@co1.ai", "recipient_name": "Alex", "company": "Co1",
            "role_title": "AI Engineer", "draft_subject": "AI Engineer - Alex Rivera",
            "draft_body": "Hi Alex, Northstar Cloud background.", "resume_filename": resume.name,
        }
    )
    r2, _ = db.upsert_outreach_email(
        {
            "source_platform": "hn", "post_url": "https://news.ycombinator.com/item?id=2",
            "post_author": "b", "post_date": "", "post_text": "Remote AI Engineer Python",
            "recipient_email": "cto2@co2.ai", "recipient_name": "Sam", "company": "Co2",
            "role_title": "AI Engineer", "draft_subject": "AI Engineer - Alex Rivera",
            "draft_body": "Hi Sam, Northstar Cloud background.", "resume_filename": resume.name,
        }
    )

    sent_recipients = []

    def fake_send(**kwargs):
        sent_recipients.append(kwargs["recipient_email"])
        # Simulate user clicking Skip on r2 while r1 is being sent / during delay
        db.update_outreach_status(r2["outreach_id"], status="skipped", skip_reason="Skipped by user")
        return {"message_id": "m1", "thread_id": "t1", "thread_url": "https://mail.google.com/mail/u/0/#all/t1"}

    monkeypatch.setattr("job_automation.outreach_sender.send_outreach_email_via_gmail", fake_send)
    monkeypatch.setattr("job_automation.outreach_sender.reconcile_stale_sending_rows", lambda _db, **kw: {"reconciled_sent": 0, "marked_failed": 0})
    monkeypatch.setattr("job_automation.outreach_sender.discover_email_outreach_leads", lambda *a, **kw: {"leads": [], "discovered_count": 0, "eligible_count": 0, "source_counts": {}, "errors": []})

    async def _run():
        ctrl = OutreachBatchController(db, kb, daily_cap=20)
        await ctrl.start_batch(batch_limit=20, min_delay_sec=0.01, max_delay_sec=0.02)
        await ctrl.wait_done()
        return ctrl.state()

    asyncio.run(_run())
    assert sent_recipients == ["cto1@co1.ai"]
    assert db.get_outreach_email(r2["outreach_id"])["status"] == "skipped"


def test_review_fix_4_blocks_off_target_senior_and_uk_posts_and_allows_wfh(tmp_path: Path):
    import httpx
    from job_automation.kb_bridge import CandidateKB
    from job_automation.discovery.social_posts import discover_email_outreach_leads

    db = ApplicationDB(tmp_path / "geo.db")
    kb = CandidateKB()
    now_iso = datetime.now(timezone.utc).isoformat()

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "tags=story" in url:
            return httpx.Response(200, json={"hits": [{"objectID": "777", "title": "Ask HN: Who is hiring?"}]})
        return httpx.Response(
            200,
            json={
                "hits": [
                    {"objectID": "1", "author": "a", "created_at": now_iso, "comment_text": "DataCorp | Data Analyst | Remote Worldwide | Python, SQL, AWS, PostgreSQL. Email hi@datacorp.io"},
                    {"objectID": "2", "author": "b", "created_at": now_iso, "comment_text": "SecCo | Staff Security Engineer | Remote | Python, AWS, Docker. Email sec@secco.io"},
                    {"objectID": "3", "author": "c", "created_at": now_iso, "comment_text": "UKCo | AI Engineer | Remote (London, UK) | Python, FastAPI, LLMs. Email uk@ukco.io"},
                    {"objectID": "4", "author": "d", "created_at": now_iso, "comment_text": "WFHCo | AI Engineer | WFH Anywhere | Python, FastAPI, LangGraph, LLMs. Email hi@wfhco.ai"},
                ]
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = discover_email_outreach_leads(db, kb, sources=["hn"], client=client)
    emails = [l["recipient_email"] for l in res["leads"]]
    assert emails == ["hi@wfhco.ai"]


def test_review_fix_5_hiring_team_placeholder_multipart_tlds_and_ats_slugs(tmp_path: Path):
    db = ApplicationDB(tmp_path / "dedup2.db")

    # 1. Placeholder company "Hiring Team" with freemail must NOT block another freemail startup
    db.upsert_outreach_email(
        {
            "source_platform": "reddit", "post_url": "https://reddit.com/r/forhire/1",
            "post_author": "u1", "post_date": "", "post_text": "Hiring AI dev",
            "recipient_email": "dev1@gmail.com", "recipient_name": "", "company": "Hiring Team",
            "role_title": "AI Engineer", "draft_subject": "S", "draft_body": "B", "resume_filename": "r.pdf",
        }
    )
    dup_free, _ = db.is_outreach_duplicate("dev2@gmail.com", "Hiring Team")
    assert dup_free is False

    # 2. Multi-part TLD .co.uk must NOT collapse unrelated startups to "co.uk"
    db.upsert_outreach_email(
        {
            "source_platform": "hn", "post_url": "https://news.ycombinator.com/item?id=5",
            "post_author": "u2", "post_date": "", "post_text": "Hiring AI eng",
            "recipient_email": "cto@acme.co.uk", "recipient_name": "", "company": "Acme UK",
            "role_title": "AI Engineer", "draft_subject": "S", "draft_body": "B", "resume_filename": "r.pdf",
        }
    )
    dup_uk_other, _ = db.is_outreach_duplicate("jobs@beta.co.uk", "Beta UK")
    assert dup_uk_other is False
    dup_uk_same, _ = db.is_outreach_duplicate("jobs@acme.co.uk", "Acme Labs")
    assert dup_uk_same is True

    # 3. Ashby/Greenhouse/Homerun ATS slugs cross-dedup against outreach corporate domain
    job, _ = db.upsert_job(
        source="test", company="Supabase Inc", title="AI Platform Engineer", location="Remote",
        remote_type="remote", url="https://jobs.ashbyhq.com/supabase/abc",
        apply_url="https://jobs.ashbyhq.com/supabase/abc", jd_text="Remote AI",
    )
    db.upsert_application_record(
        job_id=job["job_id"], company="Supabase Inc", title="AI Platform Engineer",
        apply_url="https://jobs.ashbyhq.com/supabase/abc", jd_snapshot="Remote",
        filled_details={}, resume_filename="r.pdf", submission_status="submitted",
    )
    dup_ashby, _ = db.is_outreach_duplicate("founder@supabase.io", "Supa Labs")
    assert dup_ashby is True


def test_review_fix_6_reply_tracking_catches_domain_alias_and_googlemail(tmp_path: Path, monkeypatch):
    import json as _json
    import subprocess
    from job_automation.email_tracker import check_outreach_replies

    db = ApplicationDB(tmp_path / "alias.db")
    r_corp, _ = db.upsert_outreach_email(
        {
            "source_platform": "hn", "post_url": "u1", "post_author": "t", "post_date": "",
            "post_text": "Hiring", "recipient_email": "jobs@vectorstack.ai", "recipient_name": "",
            "company": "VectorStack", "role_title": "AI Engineer", "draft_subject": "S", "draft_body": "B",
            "resume_filename": "r.pdf",
        }
    )
    r_gm, _ = db.upsert_outreach_email(
        {
            "source_platform": "reddit", "post_url": "u2", "post_author": "t", "post_date": "",
            "post_text": "Hiring", "recipient_email": "founder@googlemail.com", "recipient_name": "",
            "company": "EuroStartup", "role_title": "Backend Engineer", "draft_subject": "S", "draft_body": "B",
            "resume_filename": "r.pdf",
        }
    )
    sent_iso = (datetime.now(timezone.utc) - timedelta(hours=2)).isoformat()
    db.update_outreach_status(r_corp["outreach_id"], status="sent", sent_at=sent_iso, gmail_message_id="m1")
    db.update_outreach_status(r_gm["outreach_id"], status="sent", sent_at=sent_iso, gmail_message_id="m2")

    reply_ts_ms = str(int((datetime.now(timezone.utc) - timedelta(minutes=10)).timestamp() * 1000))
    queries = []

    def fake_run(cmd, **kwargs):
        queries.append(cmd[-1])
        msgs = [
            {
                "id": "rep1", "threadId": "thr1", "internalDate": reply_ts_ms,
                "snippet": "Hey Alex, I'm the CTO. Free tomorrow?",
                "payload": {"headers": [{"name": "From", "value": "Alex <alex@vectorstack.ai>"}, {"name": "Subject", "value": "Re: AI Engineer"}, {"name": "Date", "value": "Fri, 18 Dec 2026 03:00:00 +0000"}], "mimeType": "text/plain", "body": {}},
            },
            {
                "id": "rep2", "threadId": "thr2", "internalDate": reply_ts_ms,
                "snippet": "Thanks Alex, let's talk next week.",
                "payload": {"headers": [{"name": "From", "value": "Founder <founder@googlemail.com>"}, {"name": "Subject", "value": "Re: Backend Engineer"}, {"name": "Date", "value": "Fri, 18 Dec 2026 03:05:00 +0000"}], "mimeType": "text/plain", "body": {}},
            },
        ]
        return subprocess.CompletedProcess(cmd, 0, stdout=_json.dumps(msgs), stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    res = check_outreach_replies(db, "gmail.cmd")
    assert any("from:vectorstack.ai" in q for q in queries)
    assert res["replies_found"] == 2
    assert db.get_outreach_email(r_corp["outreach_id"])["reply_stage"] != "awaiting_reply"
    assert db.get_outreach_email(r_gm["outreach_id"])["reply_stage"] != "awaiting_reply"


def test_review_fix_7_spacey_science_accurate_and_proper_noun_company_safe():
    from job_automation.kb_bridge import CandidateKB
    from job_automation.outreach_writer import draft_outreach_email

    kb = CandidateKB()
    # CivicSpark Labs stack must reflect verified KB/résumé (Node.js/Express + LangChain/Gemini + Redis/TTS, NOT ChromaDB)
    lead_rag = {
        "source_platform": "hn", "company": "Synergy Labs", "role_title": "AI Systems Engineer",
        "recipient_name": "Sam", "recipient_email": "sam@synergylabs.ai",
        "post_text": "Hiring remote engineer for RAG and voice TTS pipelines.",
    }
    draft = draft_outreach_email(kb, lead_rag, variant_index=0)
    assert "ChromaDB" not in draft["body"]
    assert "Node.js" in draft["body"] or "Express" in draft["body"] or "Gemini" in draft["body"]
    # Grammar check: "an AI Systems Engineer" rather than "a AI Systems Engineer"
    assert " a AI " not in draft["body"]


def test_review_fix_8_xss_url_sanitization_and_sending_status_guards(tmp_path: Path):
    from fastapi.testclient import TestClient
    from job_automation.discovery.social_posts import _safe_http_url
    from job_automation.web import create_app

    assert _safe_http_url("javascript:alert(1)") == ""
    assert _safe_http_url("https://news.ycombinator.com/item?id=1") == "https://news.ycombinator.com/item?id=1"

    app = create_app(db_path=tmp_path / "guard.db", packets_root=tmp_path / "packets", enable_auto_email_sync=False)
    db = ApplicationDB(tmp_path / "guard.db")
    rec, _ = db.upsert_outreach_email(
        {
            "source_platform": "hn", "post_url": "https://news.ycombinator.com/item?id=9",
            "post_author": "a", "post_date": "", "post_text": "Hiring",
            "recipient_email": "cto@sendguard.ai", "recipient_name": "", "company": "SendGuard",
            "role_title": "AI Eng", "draft_subject": "S", "draft_body": "B", "resume_filename": "r.pdf",
        }
    )
    db.update_outreach_status(rec["outreach_id"], status="sending")

    client = TestClient(app)
    assert client.post(f"/api/outreach/{rec['outreach_id']}/skip").status_code == 400
    assert client.post(f"/api/outreach/{rec['outreach_id']}/retry").status_code == 400


def test_review_fix_9_reconcile_ignores_older_unrelated_sent_email(tmp_path: Path, monkeypatch):
    import json as _json
    import subprocess
    from job_automation.outreach_sender import reconcile_stale_sending_rows

    db = ApplicationDB(tmp_path / "rec_old.db")
    rec, _ = db.upsert_outreach_email(
        {
            "source_platform": "hn", "post_url": "u1", "post_author": "a", "post_date": "",
            "post_text": "p1", "recipient_email": "person@co.ai", "recipient_name": "A",
            "company": "Co", "role_title": "AI Eng", "draft_subject": "AI Eng - Alex Rivera",
            "draft_body": "B", "resume_filename": "r.pdf",
        }
    )
    db.update_outreach_status(rec["outreach_id"], status="sending")

    # Unrelated email sent 20 hours BEFORE the outreach row was even created
    old_ms = str(int((datetime.now(timezone.utc) - timedelta(hours=20)).timestamp() * 1000))

    def fake_run(cmd, **kwargs):
        return subprocess.CompletedProcess(
            cmd,
            0,
            stdout=_json.dumps([{"id": "old_m", "threadId": "old_t", "internalDate": old_ms, "payload": {"headers": [{"name": "Subject", "value": "Unrelated coffee chat"}]}}]),
            stderr="",
        )

    monkeypatch.setattr("shutil.which", lambda n: "gmail.cmd" if "gmail" in n else None)
    monkeypatch.setattr("subprocess.run", fake_run)

    stats = reconcile_stale_sending_rows(db)
    assert stats == {"reconciled_sent": 0, "marked_failed": 1}
    assert db.get_outreach_email(rec["outreach_id"])["status"] == "failed"


def test_review_fix_10_reddit_for_hire_without_brackets_and_handle_names():
    import httpx
    from job_automation.discovery.social_posts import _infer_recipient_name, fetch_reddit_hiring_posts

    # Pseudonymous handle must not become "Hi Ok," when email local-part is generic
    assert _infer_recipient_name("Ok_Appointment_4921", "jobs@co.ai", source_platform="reddit") == ""
    assert _infer_recipient_name("Maya Chen", "jobs@co.ai", source_platform="bluesky") == "Maya"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": {
                    "children": [
                        {"data": {"id": "1", "title": "For Hire: Remote Python Developer", "selftext": "Email me at seeker@gmail.com", "author": "dev1", "created_utc": datetime.now(timezone.utc).timestamp(), "permalink": "/r/forhire/1"}},
                        {"data": {"id": "2", "title": "[Hiring] Remote AI Engineer", "selftext": "Email founder@realstartup.ai", "author": "boss1", "created_utc": datetime.now(timezone.utc).timestamp(), "permalink": "/r/forhire/2"}},
                    ]
                }
            },
        )

    client = httpx.Client(transport=httpx.MockTransport(handler))
    posts, _errs = fetch_reddit_hiring_posts(client=client)
    emails = [p["emails"][0] for p in posts]
    assert "seeker@gmail.com" not in emails
    assert "founder@realstartup.ai" in emails


def test_unlimited_daily_batches_of_20_per_click(tmp_path: Path, monkeypatch):
    """No 24h daily cap: running consecutive batches of 20 in the same day succeeds without cap_reached,
    while each single click is clamped to 20 emails."""
    import asyncio
    from job_automation.kb_bridge import CandidateKB
    from job_automation.outreach_sender import OutreachBatchController

    db = ApplicationDB(tmp_path / "unlimited.db")
    kb = CandidateKB()
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4 dummy")
    monkeypatch.setenv("JOB_AUTOMATION_RESUME_PDF", str(resume))
    monkeypatch.delenv("AGY_UNATTENDED", raising=False)

    for i in range(45):
        db.upsert_outreach_email(
            {
                "source_platform": "yc_hiring",
                "post_url": f"https://startup{i}.ai/careers",
                "post_author": f"Startup{i}",
                "post_date": "",
                "post_text": "Remote AI Systems Engineer Python FastAPI",
                "recipient_email": f"founders@startup{i}.ai",
                "recipient_name": "",
                "company": f"Startup{i}",
                "role_title": "AI Systems Engineer",
                "draft_subject": f"AI Systems Engineer - Alex Rivera",
                "draft_body": "Hi team, applying with Northstar Cloud backend and AI systems experience.",
                "resume_filename": resume.name,
            }
        )

    sent_calls = []

    def fake_send(**kwargs):
        sent_calls.append(kwargs["recipient_email"])
        return {
            "message_id": f"m{len(sent_calls)}",
            "thread_id": f"t{len(sent_calls)}",
            "thread_url": f"https://mail.google.com/mail/u/0/#all/t{len(sent_calls)}",
        }

    monkeypatch.setattr("job_automation.outreach_sender.send_outreach_email_via_gmail", fake_send)
    monkeypatch.setattr(
        "job_automation.outreach_sender.reconcile_stale_sending_rows",
        lambda _db, **kw: {"reconciled_sent": 0, "marked_failed": 0},
    )
    monkeypatch.setattr(
        "job_automation.outreach_sender.discover_email_outreach_leads",
        lambda *a, **kw: {"leads": [], "discovered_count": 0, "eligible_count": 0, "source_counts": {}, "errors": []},
    )

    async def _run():
        ctrl = OutreachBatchController(db, kb)  # default daily_cap=None
        assert ctrl.daily_cap is None

        # Batch 1: even if caller requests 50, single batch clamps cleanly to 20
        r1 = await ctrl.start_batch(batch_limit=50, min_delay_sec=0.0, max_delay_sec=0.0)
        assert r1["started"] is True
        await ctrl.wait_done()
        s1 = ctrl.state()

        # Batch 2 immediately after in the same 24h window -> sends 20 more (40 total)
        r2 = await ctrl.start_batch(batch_limit=20, min_delay_sec=0.0, max_delay_sec=0.0)
        assert r2["started"] is True
        await ctrl.wait_done()
        s2 = ctrl.state()

        # Batch 3 immediately after -> sends remaining 5 (45 total)
        r3 = await ctrl.start_batch(batch_limit=20, min_delay_sec=0.0, max_delay_sec=0.0)
        assert r3["started"] is True
        await ctrl.wait_done()
        s3 = ctrl.state()
        return s1, s2, s3

    s1, s2, s3 = asyncio.run(_run())
    assert s1["status"] == "completed" and s1["sent_in_batch"] == 20
    assert s2["status"] == "completed" and s2["sent_in_batch"] == 20
    assert s3["status"] == "completed" and s3["sent_in_batch"] == 5
    assert len(sent_calls) == 45
    assert db.count_outreach_sent_last_24h() == 45


def test_hiring_email_filter_blocks_accommodations_security_and_non_hiring():
    from job_automation.discovery.social_posts import extract_emails_from_text, is_hiring_email

    for bad in (
        "reasonableaccommodations@airbnb.com",
        "securityreporting@get-carrot.com",
        "partnerships@colony.tech",
        "info@voltairlabs.com",
        "sales@acme.ai",
        "press@acme.ai",
        "privacy@acme.ai",
    ):
        assert is_hiring_email(bad) is False, f"Should block {bad}"

    for good in (
        "founders@humwork.ai",
        "careers@revion.inc",
        "tech@usesalus.ai",
        "jobs@vectorstack.ai",
        "alex@buildfast.dev",
    ):
        assert is_hiring_email(good) is True, f"Should allow {good}"

    text = "Apply to founders@humwork.ai. Accommodations: reasonableaccommodations@humwork.ai. Press: press@humwork.ai."
    assert extract_emails_from_text(text) == ["founders@humwork.ai"]


def test_yc_hiring_discovery_filters_remote_ai_and_drafts_natural_email(tmp_path: Path):
    import httpx
    from job_automation.discovery.social_posts import discover_email_outreach_leads
    from job_automation.human_writer import audit_human_writing
    from job_automation.kb_bridge import CandidateKB
    from job_automation.outreach_writer import draft_outreach_email

    db = ApplicationDB(tmp_path / "yc.db")
    kb = CandidateKB()

    yc_payload = [
        {
            "name": "Humwork",
            "batch": "Spring 2026",
            "status": "Active",
            "team_size": 12,
            "website": "https://humwork.ai",
            "regions": ["Remote", "United States of America"],
            "all_locations": "San Francisco, CA / Remote",
            "tags": ["Artificial Intelligence", "Developer Tools", "API"],
            "one_liner": "Human experts as API for AI Agents",
            "long_description": "Building Python and FastAPI APIs for production AI agents.",
        },
        {
            "name": "OnsiteOnlyCorp",
            "batch": "Winter 2026",
            "status": "Active",
            "team_size": 10,
            "website": "https://onsiteonly.ai",
            "regions": ["United States of America"],
            "all_locations": "San Francisco, CA",
            "tags": ["Artificial Intelligence"],
            "one_liner": "In-person AI lab",
            "long_description": "Onsite only in SF.",
        },
        {
            "name": "DroneChipCorp",
            "batch": "Winter 2026",
            "status": "Active",
            "team_size": 20,
            "website": "https://dronechip.io",
            "regions": ["Remote"],
            "all_locations": "Remote",
            "tags": ["Hardware", "Drones", "Semiconductors"],
            "one_liner": "Autonomous drone silicon",
            "long_description": "Custom drone hardware manufacturing.",
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if "yc-oss.github.io" in url:
            return httpx.Response(200, json=yc_payload)
        if "humwork.ai/careers" in url:
            return httpx.Response(
                200,
                text="<html><body><h1>Join Humwork</h1><p>We are hiring an AI Systems Engineer (Python, FastAPI, LLMs). Email founders@humwork.ai to apply.</p></body></html>",
            )
        return httpx.Response(404, text="not found")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = discover_email_outreach_leads(db, kb, max_leads=50, sources=["yc_hiring"], client=client)
    assert len(res["leads"]) == 1
    lead = res["leads"][0]
    assert lead["company"] == "Humwork"
    assert lead["recipient_email"] == "founders@humwork.ai"
    assert lead["source_platform"] == "yc_hiring"

    draft = draft_outreach_email(kb, lead, variant_index=0)
    assert "careers page" in draft["body"].lower()
    assert "YC careers page post" not in draft["body"]
    assert audit_human_writing(draft["body"]) == []
    assert kb.check_confidential(draft["subject"] + "\n" + draft["body"]) == []


def test_remoteintech_worldwide_filter_and_probed_domain_persistence(tmp_path: Path):
    import io
    import zipfile
    import httpx
    from job_automation.db import ApplicationDB
    from job_automation.discovery.social_posts import discover_email_outreach_leads, is_hiring_email
    from job_automation.kb_bridge import CandidateKB
    from job_automation.outreach_writer import draft_outreach_email

    # Operational/support locals must be rejected
    for bad in ("loansupport@clickpe.ai", "office@koyal.ai", "lockdesk@northwind.ai", "billing@acme.io"):
        assert is_hiring_email(bad) is False

    db = ApplicationDB(tmp_path / "rit.db")
    kb = CandidateKB()

    # Persisted probed domain cache round-trip
    assert db.mark_probed_domains({"deadsite.io", "noemail.ai"}) == 2
    cached = db.get_recently_probed_domains(ttl_days=7)
    assert "deadsite.io" in cached and "noemail.ai" in cached

    # Build a synthetic RemoteInTech zipball with one worldwide AI company and one Americas-only company
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr(
            "remote-jobs-main/src/companies/aaico.md",
            "---\ntitle: Applied AI Company\nwebsite: https://aaico.com\nregion: worldwide\n---\n"
            "We build production Python, FastAPI, and AI agent platforms remotely worldwide. Email careers@aaico.com to apply.\n",
        )
        zf.writestr(
            "remote-jobs-main/src/companies/usonly.md",
            "---\ntitle: USOnlyTech\nwebsite: https://usonly.dev\nregion: americas\n---\n"
            "Python backend team in Americas only. Email jobs@usonly.dev.\n",
        )
    zip_bytes = buf.getvalue()

    def handler(request: httpx.Request) -> httpx.Response:
        if "remoteintech/remote-jobs" in str(request.url):
            return httpx.Response(200, content=zip_bytes)
        return httpx.Response(404, text="not found")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = discover_email_outreach_leads(db, kb, max_leads=20, sources=["remoteintech"], client=client)
    assert len(res["leads"]) == 1
    lead = res["leads"][0]
    assert lead["company"] == "Applied AI Company"
    assert lead["recipient_email"] == "careers@aaico.com"
    assert lead["source_platform"] == "remoteintech"

    draft = draft_outreach_email(kb, lead, variant_index=0)
    assert "careers page" in draft["body"].lower()
    assert kb.check_confidential(draft["subject"] + "\n" + draft["body"]) == []


def test_curated_remote_directories_parses_table_and_extracts_careers_email(tmp_path: Path):
    import httpx
    from job_automation.db import ApplicationDB
    from job_automation.discovery.social_posts import discover_email_outreach_leads
    from job_automation.kb_bridge import CandidateKB

    db = ApplicationDB(tmp_path / "rdirs.db")
    kb = CandidateKB()

    est_md = (
        "Company | Business | Tech stack | Global comp | Links\n"
        "--- | --- | --- | --- | ---\n"
        "[NebulaDB](https://nebuladb.io/) | Distributed database | Python, Go, Postgres, Cloud | Yes | [Jobs](https://nebuladb.io/careers)\n"
    )
    aw_md = (
        "## Companies with \"remote DNA\"\n"
        "1. [WordPressShop](https://wpshop.example/) - Pure WordPress agency.\n"
    )

    def handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if "established-remote" in u:
            return httpx.Response(200, text=est_md)
        if "awesome-remote-job" in u:
            return httpx.Response(200, text=aw_md)
        if "nebuladb.io/careers" in u:
            return httpx.Response(
                200,
                text="<html><body><h1>Careers at NebulaDB</h1><p>Hiring Backend Software Engineer (Python, Postgres, Distributed Systems). Email careers@nebuladb.io</p></body></html>",
            )
        return httpx.Response(404, text="not found")

    client = httpx.Client(transport=httpx.MockTransport(handler))
    res = discover_email_outreach_leads(db, kb, max_leads=20, sources=["remote_dirs"], client=client)
    assert len(res["leads"]) == 1
    assert res["leads"][0]["company"] == "NebulaDB"
    assert res["leads"][0]["recipient_email"] == "careers@nebuladb.io"
    assert res["leads"][0]["source_platform"] == "remote_dirs"


def test_outreach_bounce_tracking_support_survey_filter_and_checked_timestamps(tmp_path: Path, monkeypatch):
    """DSN bounces/delays update outreach reply_stage cleanly, support-survey auto-replies are ignored
    and cleared, 'not hiring right now' marks rejected, and all sent rows get last_reply_checked_at."""
    import json as _json
    import subprocess
    from fastapi.testclient import TestClient
    from job_automation.email_tracker import check_outreach_replies, extract_dsn_bounce_info
    from job_automation.web import create_app

    db = ApplicationDB(tmp_path / "bounces.db")
    sent_iso = (datetime.now(timezone.utc) - timedelta(hours=6)).isoformat()

    def _seed(email: str, company: str, *, prev_stage: str = "awaiting_reply", prev_subj: str = "", prev_snip: str = ""):
        rec, _ = db.upsert_outreach_email(
            {
                "source_platform": "yc_hiring",
                "post_url": f"https://{company.lower()}.ai/careers",
                "post_author": company,
                "post_date": "",
                "post_text": "Hiring AI Engineer",
                "recipient_email": email,
                "recipient_name": "",
                "company": company,
                "role_title": "AI Systems Engineer",
                "draft_subject": f"AI Systems Engineer - Alex Rivera",
                "draft_body": "Hi team",
                "resume_filename": "r.pdf",
            }
        )
        db.update_outreach_status(rec["outreach_id"], status="sent", sent_at=sent_iso, gmail_message_id=f"m_{company}")
        if prev_stage != "awaiting_reply":
            db.update_outreach_reply(
                rec["outreach_id"],
                reply_stage=prev_stage,
                reply_subject=prev_subj,
                reply_date="Mon, 21 Dec 2026",
                reply_snippet=prev_snip,
            )
        return rec["outreach_id"]

    oid_velt = _seed("careers@velt.dev", "Velt")
    oid_stradem = _seed("recruiting@stradem.com", "Stradem")
    oid_hatagi = _seed("hataginow@gmail.com", "Hatagi")
    oid_tempo = _seed(
        "hello@tempo.fit",
        "Tempo",
        prev_stage="replied",
        prev_subj="Help us serve you better: Rate your support experience with us.",
        prev_snip="Rate your support experience",
    )
    oid_hyper = _seed("hello@hyperspell.com", "Hyperspell")
    oid_quiet = _seed("jobs@quietco.ai", "QuietCo")

    now_ms = str(int((datetime.now(timezone.utc) - timedelta(minutes=20)).timestamp() * 1000))
    dsn_payload = [
        {
            "id": "dsn1", "threadId": "tdsn1", "internalDate": now_ms,
            "snippet": "Address not found Your message wasn't delivered to careers@velt.dev 550 5.1.1",
            "payload": {
                "headers": [
                    {"name": "From", "value": "Mail Delivery Subsystem <mailer-daemon@googlemail.com>"},
                    {"name": "Subject", "value": "Delivery Status Notification (Failure)"},
                    {"name": "Date", "value": "Sun, 20 Dec 2026 20:53:04 -0800"},
                ],
                "mimeType": "text/plain", "body": {},
            },
        },
        {
            "id": "dsn2", "threadId": "tdsn2", "internalDate": now_ms,
            "snippet": "The group you tried to contact (recruiting) may not exist... stradem.com admins",
            "payload": {
                "headers": [
                    {"name": "From", "value": "Mail Delivery Subsystem <mailer-daemon@googlemail.com>"},
                    {"name": "Subject", "value": "Delivery Status Notification (Failure)"},
                    {"name": "Date", "value": "Thu, 17 Dec 2026 14:36:56 -0800"},
                ],
                "mimeType": "text/plain", "body": {},
            },
        },
        {
            "id": "dsn3", "threadId": "tdsn3", "internalDate": now_ms,
            "snippet": "Delivery incomplete delivering your message to hataginow@gmail.com 452 4.2.2 out of storage space",
            "payload": {
                "headers": [
                    {"name": "From", "value": "Mail Delivery Subsystem <mailer-daemon@googlemail.com>"},
                    {"name": "Subject", "value": "Delivery Status Notification (Delay)"},
                    {"name": "Date", "value": "Tue, 22 Dec 2026 05:34:42 -0800"},
                ],
                "mimeType": "text/plain", "body": {},
            },
        },
    ]
    reply_payload = [
        {
            "id": "rep_tempo", "threadId": "ttempo", "internalDate": now_ms,
            "snippet": "Help us serve you better: Rate your support experience with us.",
            "payload": {
                "headers": [
                    {"name": "From", "value": "Tempo Support <hello@tempo.fit>"},
                    {"name": "Subject", "value": "Help us serve you better: Rate your support experience with us."},
                    {"name": "Date", "value": "Mon, 21 Dec 2026 10:00:00 +0000"},
                ],
                "mimeType": "text/plain", "body": {},
            },
        },
        {
            "id": "rep_hyper", "threadId": "thyper", "internalDate": now_ms,
            "snippet": "Thanks Alex! We're not hiring right now, but we will keep your resume on file.",
            "payload": {
                "headers": [
                    {"name": "From", "value": "Manu Ebert <manu@hyperspell.com>"},
                    {"name": "Subject", "value": "Re: AI Systems Engineer - Alex Rivera"},
                    {"name": "Date", "value": "Mon, 21 Dec 2026 22:26:19 +0000"},
                ],
                "mimeType": "text/plain", "body": {},
            },
        },
    ]

    def fake_run(cmd, **kwargs):
        q = cmd[-1]
        if "mailer-daemon" in q:
            return subprocess.CompletedProcess(cmd, 0, stdout=_json.dumps(dsn_payload), stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout=_json.dumps(reply_payload), stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)
    res = check_outreach_replies(db, "gmail.cmd")
    assert res["checked"] == 6
    assert res["bounces_found"] == 3
    assert res["replies_found"] == 0
    assert res["wrong_contact_found"] == 1

    assert db.get_outreach_email(oid_velt)["reply_stage"] == "bounced"
    assert db.get_outreach_email(oid_stradem)["reply_stage"] == "bounced"
    assert db.get_outreach_email(oid_hatagi)["reply_stage"] == "delivery_delayed"
    assert db.get_outreach_email(oid_tempo)["reply_stage"] == "wrong_contact"
    assert db.get_outreach_email(oid_hyper)["reply_stage"] == "rejected"
    assert db.get_outreach_email(oid_quiet)["reply_stage"] == "awaiting_reply"
    assert db.get_outreach_email(oid_quiet)["last_reply_checked_at"] != ""

    # Verify API counts separate bounces, rejections, and wrong_contact from real replies
    app = create_app(db_path=tmp_path / "bounces.db", packets_root=tmp_path / "pkts", enable_auto_email_sync=False)
    counts = TestClient(app).get("/api/outreach").json()["counts"]
    assert counts["replies"] == 0
    assert counts["wrong_contact"] == 1
    assert counts["rejected"] == 1
    assert counts["bounced"] == 3
    assert counts["failed"] == 2  # 2 hard bounces appear in failed count


def test_outreach_recipient_hygiene_no_fake_re_and_clean_hn_parsing():
    from job_automation.discovery.social_posts import (
        _infer_company_role_and_location,
        _infer_recipient_name,
        _pick_best_company_hiring_email,
        is_hiring_email,
    )
    from job_automation.kb_bridge import CandidateKB
    from job_automation.outreach_writer import draft_outreach_email

    for bad in (
        "legalnotices@deepgram.com",
        "accessiblity@celonis.com",
        "atendimento@vendah.com.br",
        "submissions@hedgespecialty.com",
        "business@creex.team",
        "reviewee@intryc.com",
    ):
        assert is_hiring_email(bad) is False, f"Expected {bad} to be blocked"

    # Scraped company pages must reject generic footer hello@/contact@/hi@ when no dedicated hiring email exists
    assert _pick_best_company_hiring_email(["hello@tempo.fit", "contact@tempo.fit"], "tempo.fit", is_careers_page=True) == ""
    assert _pick_best_company_hiring_email(["hello@acme.ai", "careers@acme.ai"], "acme.ai", is_careers_page=True) == "careers@acme.ai"

    # Freemail handles must never become awkward personal greetings
    assert _infer_recipient_name("", "ayazzssaifi@gmail.com", source_platform="hn") == ""
    assert _infer_recipient_name("", "hataginow@gmail.com", source_platform="hn") == ""

    # Role title in HN first pipe slot must not become company name
    comp, role, _ = _infer_company_role_and_location(
        "Founding Technologist + Full Stack Developer | Remote | Python React",
        "hataginow@gmail.com",
        source_platform="hn",
    )
    assert comp == "Hiring Team"

    # Draft subjects across all 4 variants must never use fake "Re:" and must not turn en-dash into "to"
    kb = CandidateKB()
    lead = {
        "source_platform": "hn",
        "company": "Microcom",
        "role_title": "Generative AI Engineer \u2013 LLM, RAG, Python",
        "recipient_name": "",
        "recipient_email": "careers@microcom.ca",
        "post_text": "Hiring Generative AI Engineer with Python, LLM, RAG.",
    }
    for i in range(4):
        d = draft_outreach_email(kb, lead, variant_index=i)
        assert not d["subject"].lower().startswith("re:"), f"Fake Re: found: {d['subject']}"
        assert "Engineer to LLM" not in d["subject"]
        assert "Engineer to LLM" not in d["body"]


def test_transient_per_minute_quota_retries_instead_of_halting_batch(tmp_path: Path, monkeypatch):
    """Per-minute Gmail API quota errors must retry cleanly instead of raising OutreachFatalError and halting the batch."""
    import asyncio
    import subprocess
    import pytest
    from job_automation.kb_bridge import CandidateKB
    from job_automation.outreach_sender import (
        OutreachBatchController,
        OutreachTransientQuotaError,
        send_outreach_email_via_gmail,
    )

    # 1. Verify send_outreach_email_via_gmail raises OutreachTransientQuotaError (not OutreachFatalError)
    resume = tmp_path / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4 test")
    err_text = (
        "sending: googleapi: Error 403: Quota exceeded for quota metric 'Total Query Cost' "
        "and limit 'Units per minute per user' of service 'gmail.googleapis.com'"
    )
    monkeypatch.delenv("AGY_UNATTENDED", raising=False)
    monkeypatch.setattr(
        "job_automation.outreach_sender.subprocess.run",
        lambda *a, **kw: subprocess.CompletedProcess(a[0], 1, stdout="", stderr=err_text),
    )
    with pytest.raises(OutreachTransientQuotaError):
        send_outreach_email_via_gmail(
            recipient_email="hiring@quotaco.ai",
            subject="AI Systems Engineer",
            body="Hello team",
            resume_path=resume,
            gmail_bin="gmail.cmd",
        )

    # 2. Verify OutreachBatchController retries and succeeds instead of aborting
    db = ApplicationDB(tmp_path / "quota_retry.db")
    kb = CandidateKB()
    row, _ = db.upsert_outreach_email(
        {
            "source_platform": "hn",
            "post_url": "https://news.ycombinator.com/item?id=99999",
            "post_author": "founder",
            "post_date": "",
            "post_text": "Hiring AI Systems Engineer remote worldwide",
            "recipient_email": "hiring@quotaco.ai",
            "recipient_name": "",
            "company": "QuotaCo",
            "role_title": "AI Systems Engineer",
            "draft_subject": "AI Systems Engineer - Alex Rivera",
            "draft_body": "Hi team, sharing my background.",
            "resume_filename": "resume.pdf",
        }
    )
    calls = {"n": 0}

    def flaky_send(**kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OutreachTransientQuotaError(err_text)
        return {"message_id": "m-ok", "thread_id": "t-ok", "thread_url": "https://mail.google.com/mail/u/0/#all/t-ok"}

    monkeypatch.setattr("job_automation.outreach_sender.send_outreach_email_via_gmail", flaky_send)
    monkeypatch.setattr("job_automation.outreach_sender.resolve_main_resume_path", lambda _kb: resume)
    monkeypatch.setattr("job_automation.outreach_sender.reconcile_stale_sending_rows", lambda _db, **kw: {"reconciled_sent": 0, "marked_failed": 0})
    monkeypatch.setattr("job_automation.outreach_sender.discover_email_outreach_leads", lambda *a, **kw: {"leads": [], "discovered_count": 0, "eligible_count": 0, "source_counts": {}, "errors": []})

    async def _run():
        ctrl = OutreachBatchController(db, kb, daily_cap=None)
        await ctrl.start_batch(batch_limit=5, min_delay_sec=0.0, max_delay_sec=0.0)
        await ctrl.wait_done()
        return ctrl.state()

    state = asyncio.run(_run())
    assert calls["n"] == 2
    assert state["status"] == "completed"
    assert state["sent_in_batch"] == 1
    assert state["failed_in_batch"] == 0
    assert db.get_outreach_email(row["outreach_id"])["status"] == "sent"


def test_outreach_writer_balances_enterprise_and_side_projects_across_roles():
    import re
    from job_automation.human_writer import audit_human_writing
    from job_automation.kb_bridge import CandidateKB
    from job_automation.outreach_writer import draft_outreach_email

    vanity_re = re.compile(r"\b(?:\d+\s+(?:prs?|commits?|merged|test\s+files?)|\d+-commit|81\s+of\s+83)\b", re.I)
    kb = CandidateKB()
    cases = [
        (
            "Java / Spring Boot Engineer",
            "Looking for Spring Boot, Java, Oracle, multi-tenant gateway experience.",
            ("Northstar Cloud", "Spring Boot", "Oracle VPD"),
        ),
        (
            "Document AI & RAG Engineer",
            "FastAPI, OCR, RAG, Celery, voice TTS pipelines.",
            ("Northstar Cloud", "DocPilot", "CivicSpark Labs", "Gemini"),
        ),
        (
            "Full Stack Engineer",
            "React, TypeScript, Node.js, PostgreSQL full stack product.",
            ("Northstar Cloud", "CivicSpark Labs", "FinSight"),
        ),
        (
            "Backend Payments Engineer",
            "Python webhook middleware, Stripe/Cashfree payout automation, MCP workflows.",
            ("PulseFlow Systems", "webhook idempotency", "Northstar Cloud"),
        ),
    ]
    for role, post_text, must_include in cases:
        lead = {
            "source_platform": "hn",
            "company": "AcmeLabs",
            "role_title": role,
            "recipient_name": "Jordan",
            "recipient_email": "jordan@acmelabs.io",
            "post_text": post_text,
        }
        d = draft_outreach_email(kb, lead, variant_index=0)
        wc = len(d["body"].split())
        assert 70 <= wc <= 165, f"{role} word count {wc}: {d['body']}"
        for token in must_include:
            assert token in d["body"], f"Missing '{token}' in {role} draft: {d['body']}"
        assert "ChromaDB" not in d["body"]
        assert not vanity_re.search(d["body"]), f"Vanity count leaked in {role} draft: {d['body']}"
        assert audit_human_writing(d["body"]) == []
        assert kb.check_confidential(d["subject"] + "\n" + d["body"]) == []

    # Default branch rotates enterprise emphasis across even/odd variants without dumping both side repos
    default_lead = {
        "source_platform": "hn",
        "company": "VectorCo",
        "role_title": "AI Systems Engineer",
        "recipient_name": "Lee",
        "recipient_email": "lee@vectorco.ai",
        "post_text": "Hiring remote AI Systems Engineer working with Python and FastAPI.",
    }
    d_even = draft_outreach_email(kb, default_lead, variant_index=0)
    d_odd = draft_outreach_email(kb, default_lead, variant_index=1)
    assert "Oracle VPD" in d_even["body"] and "FinSight" in d_even["body"] and "IncidentBench" not in d_even["body"]
    assert "PulseFlow Systems" in d_odd["body"] and "IncidentBench" in d_odd["body"] and "FinSight" not in d_odd["body"]
    assert not vanity_re.search(d_even["body"])
    assert not vanity_re.search(d_odd["body"])





