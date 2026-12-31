"""Automated test suite for the Assistive Job Application Automation platform."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
from fpdf import FPDF
from pypdf import PdfReader
import pytest

from job_automation.ats_filler import _match_field_value, prefill_ats_form
from job_automation.batch_runner import BatchConfig, run_automated_batch
from job_automation.compensation import parse_salary_range, recommend_compensation
from job_automation.db import ApplicationDB
from job_automation.email_tracker import classify_application_email
from job_automation.kb_bridge import CandidateKB
from job_automation.packets import prepare_application_packet
from job_automation.scoring import evaluate_job
from job_automation.web import create_app


def test_remote_and_geo_policy_gates():
    kb = CandidateKB()

    # 1. Hybrid India role -> MUST be blocked
    hybrid_job = {
        "company": "HybridCorp",
        "title": "AI Systems Engineer",
        "location": "Bengaluru, India (Hybrid)",
        "remote_type": "hybrid",
        "salary_raw": "20-28 LPA",
        "jd_text": "Hybrid role 3 days a week in office. Python FastAPI LangGraph.",
    }
    ev_h = evaluate_job(kb, hybrid_job)
    assert ev_h["policy_eligible"] is False
    assert any("strict remote-only" in r.lower() for r in ev_h["policy_reasons"])

    # 2. US-only remote role -> MUST be blocked
    us_job = {
        "company": "USOnlyAI",
        "title": "LLM Engineer",
        "location": "Remote (US)",
        "remote_type": "remote",
        "salary_raw": "$130,000 - $160,000",
        "jd_text": "Must be authorized to work in the United States. US only. FastAPI, LiteLLM, AWS.",
    }
    ev_u = evaluate_job(kb, us_job)
    assert ev_u["policy_eligible"] is False
    assert any("excludes remote hiring from india" in r.lower() for r in ev_u["policy_reasons"])

    # 2b. Country-locked non-India remote role -> MUST be blocked
    uk_job = {
        "company": "GitLab",
        "title": "Backend Engineer (Python)",
        "location": "Remote, United Kingdom",
        "remote_type": "remote",
        "salary_raw": "",
        "jd_text": "Python FastAPI backend engineering role in the United Kingdom.",
    }
    ev_uk = evaluate_job(kb, uk_job)
    assert ev_uk["policy_eligible"] is False

    # 3. Global Remote (hiring in India) AI Systems role -> ELIGIBLE & high score
    good_job = {
        "company": "GlobalAI",
        "title": "AI Systems Engineer",
        "location": "Remote (Worldwide / India)",
        "remote_type": "remote",
        "salary_raw": "$50,000 - $75,000",
        "jd_text": (
            "Fully remote global team hiring from India. Build multi-tenant AI platforms using "
            "Python, FastAPI, LangGraph, MCP, LiteLLM, Amazon Bedrock, PostgreSQL, Redis, "
            "OpenTelemetry, Docker, and AWS ECS Fargate."
        ),
    }
    ev_g = evaluate_job(kb, good_job)
    assert ev_g["policy_eligible"] is True
    assert ev_g["recommended_role_profile"] == "ai-systems-engineer"
    assert ev_g["compatibility_score"] >= 70.0


def test_dynamic_compensation_calibration_never_underprices():
    assert parse_salary_range("18 - 24 LPA")["max"] == 2_400_000
    assert parse_salary_range("$60,000 - $85,000")["min"] == 60_000

    # Below 10 LPA floor -> rejected
    low = recommend_compensation(
        role_slug="python-backend-engineer",
        location="Remote (India)",
        salary_raw="6 - 8 LPA",
        jd_text="",
        compatibility_score=80.0,
    )
    assert low["meets_floor"] is False

    # High-band India role -> scales up dynamically, NOT stuck at 10 LPA
    high_in = recommend_compensation(
        role_slug="ai-systems-engineer",
        location="Remote (India)",
        salary_raw="18 - 26 LPA",
        jd_text="",
        compatibility_score=82.0,
    )
    assert high_in["meets_floor"] is True
    assert high_in["target_amount"] >= 2_000_000

    # Global remote with no published range -> calibrated USD market band
    glob = recommend_compensation(
        role_slug="ai-systems-engineer",
        location="Remote (Worldwide)",
        salary_raw="",
        jd_text="",
        compatibility_score=80.0,
    )
    assert glob["meets_floor"] is True
    assert glob["currency"] == "USD"
    assert glob["target_amount"] >= 45_000


@pytest.fixture
def original_resume(tmp_path, monkeypatch):
    path = tmp_path / "original.pdf"
    pdf = FPDF()
    pdf.add_page()
    pdf.set_font("Helvetica", size=12)
    pdf.multi_cell(0, 8, (
        "Alex Rivera\nMetro Institute of Technology\nPython, FastAPI, LangGraph, MCP, PostgreSQL, "
        "OpenTelemetry, guardrails, Gemini, VLM, OCR, Redis, Docker"
    ))
    pdf.output(str(path))
    monkeypatch.setenv("JOB_AUTOMATION_RESUME_PDF", str(path))
    return path.read_bytes()


def test_packet_uses_original_resume_and_keeps_cover_letter_checks(tmp_path: Path, original_resume):
    db = ApplicationDB(db_path=tmp_path / "app.db")
    kb = CandidateKB()

    job, is_new = db.upsert_job(
        source="manual_text",
        company="ScaleFlow AI",
        title="AI Agent Engineer",
        location="Remote (Global / India)",
        remote_type="remote",
        url="https://boards.greenhouse.io/scaleflow/jobs/999",
        salary_raw="$55,000 - $80,000",
        jd_text=(
            "We are hiring a remote AI Agent Engineer (hiring globally including India) to build "
            "LangGraph agents, MCP tool servers, FastAPI services, PostgreSQL persistence, "
            "OpenTelemetry tracing, and guardrails."
        ),
    )
    assert is_new is True
    assert job["ats_type"] == "greenhouse"

    res = prepare_application_packet(
        db,
        kb,
        job["job_id"],
        custom_questions=[
            "What is your experience with AI agents?",
            "What is your favorite non-technical hobby for team offsites?",
        ],
        packets_root=tmp_path / "packets",
    )
    assert res["confidentiality_passed"] is True
    resume_pdf = Path(res["resume_pdf"])
    cover_pdf = Path(res["cover_letter_pdf"])
    assert resume_pdf.read_bytes() == original_resume
    assert cover_pdf.exists() and cover_pdf.stat().st_size > 1000

    # Preserve the original education section and check the generated cover letter.
    resume_text = "\n".join(page.extract_text() or "" for page in PdfReader(str(resume_pdf)).pages)
    cover_text = "\n".join(page.extract_text() or "" for page in PdfReader(str(cover_pdf)).pages)
    assert "Alex Rivera" in resume_text
    assert "Metro Institute of Technology" in resume_text
    assert "\u2014" not in cover_text
    assert "\u2013" not in cover_text
    assert "I am excited to apply" not in cover_text
    assert kb.check_confidential(resume_text) == []
    assert kb.check_confidential(cover_text) == []

    # Verify 1-role-per-organization rule blocks preparing a second role at the same company
    job2, _ = db.upsert_job(
        source="manual_text",
        company="ScaleFlow AI",
        title="Backend Python Engineer",
        location="Remote (Global / India)",
        remote_type="remote",
        url="https://boards.greenhouse.io/scaleflow/jobs/1000",
        salary_raw="$50,000 - $70,000",
        jd_text="Remote global role hiring in India. Python, FastAPI, PostgreSQL, Redis.",
    )
    with pytest.raises(ValueError, match="1-role-per-organization"):
        prepare_application_packet(db, kb, job2["job_id"], packets_root=tmp_path / "packets")

    # Verify ATS URL-slug dedup also catches shortened company aliases (e.g., DwellFi vs Dwell on same PyjamaHR slug)
    job_alias_1, _ = db.upsert_job(
        source="manual_text",
        company="DwellFi",
        title="AI Platform Engineer (India - Remote)",
        location="Remote (India)",
        remote_type="remote",
        url="https://jobs.pyjamahr.com/dwell/ai-platform-engineer-india-remote/apply",
        jd_text="Remote India role. Python, FastAPI, LangGraph, PostgreSQL.",
    )
    db.set_status(job_alias_1["job_id"], "submitted")
    assert db.active_job_for_company(
        "Dwell",
        apply_url="https://jobs.pyjamahr.com/dwell/ai-platform-engineer-india-remote/apply",
    ) is not None

    # Unknown question should have been queued in clarification_queue
    pending = db.list_questions(status="pending")
    assert any("hobby" in q["question"].lower() for q in pending)


def test_ats_field_mapper_enforces_optional_vs_compulsory_education():
    sample_fields = {
        "first_name": "Alex",
        "last_name": "Rivera",
        "full_name": "Alex Rivera",
        "email": "alex.rivera@example.com",
        "phone": "+91 9800000000",
        "linkedin_url": "https://linkedin.com/in/alex-rivera-dev",
        "github_url": "https://github.com/alex-rivera-dev",
        "portfolio_url": "https://alexrivera.dev",
        "current_company": "Northstar Cloud",
        "location": "Bengaluru, India (Remote)",
        "notice_period": "30 days (not serving)",
        "expected_compensation": "$58,000 USD/year",
        "cover_letter_text": "Cover letter body",
        "education_compulsory_only": {
            "institution": "Metro Institute of Technology, Bengaluru",
            "degree": "B.Tech in Computer Technology (Specialization in AI/DS)",
            "graduation_year": 2026,
            "gpa": "8.5/10.0",
        },
    }
    # Optional graduation year -> MUST skip
    val_opt, reason_opt = _match_field_value("Graduation Year", sample_fields, is_required=False)
    assert val_opt is None
    assert reason_opt == "skipped_optional_education_policy"

    # Compulsory graduation year -> MUST populate
    val_req, reason_req = _match_field_value("Graduation Year *", sample_fields, is_required=True)
    assert val_req == "2026"
    assert reason_req == "education_graduation_year_compulsory"


def test_fastapi_dashboard_end_to_end(tmp_path: Path, original_resume):
    app = create_app(db_path=tmp_path / "web.db", packets_root=tmp_path / "packets")
    client = TestClient(app)

    r_home = client.get("/")
    assert r_home.status_code == 200
    assert "Job Pipeline" in r_home.text

    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["qualification_gate"]["live_submission_allowed"] is True

    r_add = client.post(
        "/api/jobs/manual",
        json={
            "company": "VectorMesh",
            "title": "Applied AI Engineer",
            "location": "Remote (India)",
            "salary_raw": "16 - 22 LPA",
            "jd_text": "Remote India role. FastAPI, LangGraph, Gemini VLM/OCR, PostgreSQL, Redis, Docker.",
        },
    )
    assert r_add.status_code == 200
    job = r_add.json()["job"]
    assert job["policy_eligible"] is True

    r_prep = client.post(f"/api/jobs/{job['job_id']}/prepare", json={"custom_questions": []})
    assert r_prep.status_code == 200
    pdf_name = Path(r_prep.json()["resume_pdf"]).name

    r_dl = client.get(f"/api/jobs/{job['job_id']}/download/{pdf_name}")
    assert r_dl.status_code == 200
    assert r_dl.headers["content-type"] == "application/pdf"
    assert r_dl.content == original_resume

    fit = client.get(f"/api/jobs/{job['job_id']}").json()["job"]["resume_fit"]
    assert fit["score"] == 100.0 and fit["passes"] is True

    r_stat = client.patch(f"/api/jobs/{job['job_id']}/status", json={"status": "submitted"})
    assert r_stat.status_code == 200
    assert r_stat.json()["job"]["status"] == "submitted"


def test_resume_fit_gate_applies_to_current_jd_and_existing_packets(tmp_path: Path, original_resume):
    db = ApplicationDB(tmp_path / "app.db")
    kb = CandidateKB()
    data = dict(
        source="manual_text",
        company="Boundary Labs",
        title="Backend Engineer",
        location="Remote (India)",
        remote_type="remote",
        url="https://example.com/jobs/backend",
    )
    job, _ = db.upsert_job(**data, jd_text=(
        "Requirements:\nPython, FastAPI, Postgres, Docker and Kubernetes.\n"
        "Preferred skills:\nTerraform and Kafka."
    ))
    packet = prepare_application_packet(db, kb, job["job_id"], packets_root=tmp_path / "packets")
    assert packet["resume_fit"]["score"] == 80.0
    assert packet["resume_fit"]["missing_skills"] == ["Kubernetes"]

    db.upsert_job(**data, jd_text=(
        "Requirements: Strong hands-on production experience building services using "
        "Python and FastAPI and operating Kubernetes clusters with Terraform and Kafka."
    ))
    with pytest.raises(ValueError, match="Résumé fit is 40%"):
        prepare_application_packet(db, kb, job["job_id"], packets_root=tmp_path / "packets", allow_blocked_override=True)
    with pytest.raises(ValueError, match="Résumé fit is 40%"):
        prefill_ats_form(db, kb, job["job_id"], auto_submit=True)


def test_batch_cutoff_and_reviewed_jobs_apply_to_preparation_and_prefill(tmp_path, original_resume, monkeypatch):
    db = ApplicationDB(tmp_path / "app.db")
    kb = CandidateKB()
    jobs = []
    for company, jd_text in (
        ("Reviewed Co", "Requirements: Python, FastAPI, Docker, Terraform and Kafka."),
        ("Other Co", "Requirements: Python, FastAPI, Docker and PostgreSQL."),
    ):
        job, _ = db.upsert_job(
            source="manual_text", company=company, title="Backend Engineer", location="Remote (India)",
            remote_type="remote", url=f"https://example.test/{company.replace(' ', '-').lower()}", jd_text=jd_text,
        )
        db.update_score(
            job["job_id"], score=85.0, role_profile="python-backend-engineer", policy_eligible=True,
            policy_reasons=[], match_report={}, comp_recommendation={},
        )
        jobs.append(job)

    attempts = []

    def capture_prefill(db, kb, job_id, *, min_resume_fit, **kwargs):
        attempts.append((job_id, min_resume_fit))
        return {"status": "simulated", "submitted": False}

    monkeypatch.setattr("job_automation.batch_runner.prefill_ats_form", capture_prefill)
    result = run_automated_batch(
        db, kb, packets_root=tmp_path / "packets",
        config=BatchConfig(min_resume_fit=50, job_ids=frozenset({jobs[0]["job_id"]})),
    )
    assert result["minimum_resume_fit"] == 50
    assert attempts == [(jobs[0]["job_id"], 50)]
    assert db.get_job(jobs[0]["job_id"])["packet_dir"]
    assert not db.get_job(jobs[1]["job_id"])["packet_dir"]


def test_email_ack_and_action_item_classifier():
    ack = classify_application_email("Thank you for applying to Supabase", "We have received your application for AI Platform Engineer.")
    assert ack["ack"] is True
    assert ack["stage"] == "acknowledged"

    inv = classify_application_email("Next steps: Interview invitation", "We would like to invite you to an interview. Please pick a time on Calendly.")
    assert inv["ack"] is True
    assert inv["stage"] == "interview_invite"
    assert any("Schedule interview" in a for a in inv["actions"])

    rej = classify_application_email("Update on your application", "Unfortunately we have decided to move forward with other candidates.")
    assert rej["stage"] == "rejected"


def test_human_writer_strips_ai_tells_and_answers_subjective():
    from job_automation.human_writer import answer_subjective_question, audit_human_writing, humanize_text

    sloppy = "I am truly excited to apply! Moreover, I have a proven track record of leveraging robust cutting-edge systems \u2014 seamlessly."
    cleaned = humanize_text(sloppy)
    assert "\u2014" not in cleaned
    assert "excited to apply" not in cleaned.lower()
    assert "proven track record" not in cleaned.lower()
    assert "robust" not in cleaned.lower()
    assert audit_human_writing(cleaned) == []

    ans = answer_subjective_question("Tell us about an AI system you built that failed in production.", company="Acme", title="AI Engineer")
    assert "Northstar Cloud" in ans
    assert audit_human_writing(ans) == []

    # Legal/disciplinary/medical disclosures must return "No", never an engineering essay
    for q in (
        "Have you ever been given a disciplinary warning or been dismissed by any of your previous employers?",
        "Have you ever been convicted of a criminal offence? If yes, please provide details.",
        "Do you have any medical condition, injury or illness which may affect your ability to work?",
    ):
        assert answer_subjective_question(q) == "No"


def test_yoe_policy_gate_enforces_candidate_window():
    from job_automation.scoring import evaluate_yoe_policy

    ok1, _ = evaluate_yoe_policy(title="AI Engineer", jd_text="2+ years of Python and FastAPI experience.")
    assert ok1 is True

    ok2, _ = evaluate_yoe_policy(title="Junior Machine Learning Engineer", jd_text="1-3 years of experience with LLMs and RAG.")
    assert ok2 is True

    ok3, r3 = evaluate_yoe_policy(title="Staff AI Systems Engineer", jd_text="Build LLM systems.")
    assert ok3 is False and any("YoE gate" in x for x in r3)

    ok4, r4 = evaluate_yoe_policy(title="Senior Backend Engineer", jd_text="Python backend.")
    assert ok4 is False and any("YoE gate" in x for x in r4)

    ok5, r5 = evaluate_yoe_policy(title="Python Backend Engineer", jd_text="Requires at least 6 years of backend production experience.")
    assert ok5 is False and any("YoE gate" in x for x in r5)


def test_gmail_query_and_auto_sync_endpoint(tmp_path: Path):
    from job_automation.email_tracker import build_company_gmail_query

    q_custom = build_company_gmail_query("Sumsub", "https://careers.sumsub.com/jobs/123")
    assert "from:sumsub.com" in q_custom
    assert "from:sumsub" in q_custom

    q_ats = build_company_gmail_query("High Output Ventures", "https://high-output-ventures.breezy.hr/p/abc/apply")
    assert 'from:"High Output Ventures"' in q_ats
    assert "breezy.hr" not in q_ats

    casual_reply = classify_application_email("Quick chat?", "Hi Alex, love to connect for an intro call this week.")
    assert casual_reply["stage"] == "interview_invite"

    # Auto-ack subject with boilerplate "next steps" must stay acknowledged, not false-positive interview_invite
    ack_boilerplate = classify_application_email(
        "We have received your application!",
        "Hi Alex, thanks for applying. If selected, our team will reach out regarding next steps.",
    )
    assert ack_boilerplate["stage"] == "acknowledged"
    assert ack_boilerplate["actions"] == []

    # JSON parser extracts threadId and builds direct Gmail web URL
    from job_automation.email_tracker import parse_gmail_json_messages

    sample_json = '[{"id":"abc123","threadId":"thr999","snippet":"Hi Alex, let&#39;s chat","payload":{"headers":[{"name":"Subject","value":"Quick chat?"},{"name":"From","value":"Recruiter <r@sumsub.com>"},{"name":"Date","value":"Tue, 15 Dec 2026"}],"mimeType":"text/plain","body":{}}}]'
    parsed = parse_gmail_json_messages(sample_json)
    assert len(parsed) == 1
    assert parsed[0]["email_url"] == "https://mail.google.com/mail/u/0/#all/thr999"
    assert parsed[0]["subject"] == "Quick chat?"
    assert "let's chat" in parsed[0]["snippet"]

    app = create_app(db_path=tmp_path / "sync.db", packets_root=tmp_path / "packets", enable_auto_email_sync=False)
    client = TestClient(app)
    r_health = client.get("/api/health")
    assert r_health.status_code == 200
    assert r_health.json()["email_auto_sync"]["interval_minutes"] == 30
    assert r_health.json()["email_auto_sync"]["replies_needing_action"] == 0

    r_apps = client.get("/api/applications")
    assert r_apps.status_code == 200
    assert "email_auto_sync" in r_apps.json()

    # Every application filter tab exposes a live count pill
    r_html = client.get("/")
    for cid in ("filter-count-all", "filter-count-replies", "filter-count-acknowledged", "filter-count-awaiting"):
        assert cid in r_html.text


def test_email_sync_reports_actual_delta_counts(tmp_path: Path, monkeypatch):
    import json as _json
    import subprocess
    from job_automation.email_tracker import check_application_emails

    db = ApplicationDB(tmp_path / "delta.db")
    job, _ = db.upsert_job(
        source="test",
        company="AcmeAI",
        title="AI Engineer",
        location="Remote",
        remote_type="remote",
        url="https://careers.acmeai.com/jobs/1",
        apply_url="https://careers.acmeai.com/jobs/1",
        jd_text="Remote Python FastAPI LLM role.",
    )
    db.upsert_application_record(
        job_id=job["job_id"],
        company="AcmeAI",
        title="AI Engineer",
        apply_url="https://careers.acmeai.com/jobs/1",
        jd_snapshot="Remote Python FastAPI LLM role.",
        filled_details={},
        resume_filename="resume.pdf",
        submission_status="submitted",
    )

    monkeypatch.setattr("shutil.which", lambda name: "gmail.cmd" if "gmail" in name else None)
    payload_holder = {"msgs": []}

    def fake_run(*args, **kwargs):
        return subprocess.CompletedProcess(args=args[0], returncode=0, stdout=_json.dumps(payload_holder["msgs"]), stderr="")

    monkeypatch.setattr("subprocess.run", fake_run)

    # 1. No email yet -> 0 updated
    r0 = check_application_emails(db)
    assert r0["checked"] == 1
    assert r0["updated_count"] == 0
    assert r0["matched_total"] == 0

    # 2. First acknowledgment arrives -> 1 updated, 1 new ack
    payload_holder["msgs"] = [{
        "id": "m1", "threadId": "t1", "snippet": "We received your application.",
        "payload": {"headers": [{"name": "Subject", "value": "Thank you for applying to AcmeAI"}, {"name": "From", "value": "jobs@acmeai.com"}, {"name": "Date", "value": "Tue, 15 Dec 2026"}], "mimeType": "text/plain", "body": {}}
    }]
    r1 = check_application_emails(db)
    assert r1["updated_count"] == 1
    assert r1["new_acks"] == 1
    assert r1["new_replies"] == 0
    assert r1["matched_total"] == 1
    assert r1["updated_items"][0]["company"] == "AcmeAI"

    # 3. Repeat sync with same email -> 0 updated (still 1 matched)
    r2 = check_application_emails(db)
    assert r2["updated_count"] == 0
    assert r2["new_acks"] == 0
    assert r2["matched_total"] == 1

    # 4. Recruiter sends interview invitation -> 1 updated, 1 new reply
    payload_holder["msgs"].append({
        "id": "m2", "threadId": "t2", "snippet": "Let's schedule an interview.",
        "payload": {"headers": [{"name": "Subject", "value": "Interview invitation — AcmeAI"}, {"name": "From", "value": "recruiter@acmeai.com"}, {"name": "Date", "value": "Wed, 16 Dec 2026"}], "mimeType": "text/plain", "body": {}}
    })
    r3 = check_application_emails(db)
    assert r3["updated_count"] == 1
    assert r3["new_replies"] == 1
    assert r3["matched_total"] == 1


def test_strict_target_role_and_fit_policy_gate():
    """Verify off-target titles (Shopify, PHP, Power BI, QA, Data Analyst, Spacecraft, Interns) are hard-blocked,
    while preferred roles (Backend, AI, AI Systems, ML, Software/Cloud Systems, Full Stack) pass."""
    kb = CandidateKB()

    off_target_cases = [
        ("Shopify Developer", "Remote worldwide Shopify Liquid theme and store setup."),
        ("Laravel PHP Developer", "Fully remote PHP Laravel Vue.js web application developer."),
        ("Power BI Developer (Remote)", "Remote Power BI DAX dashboards and SQL reporting."),
        ("Data Analyst / Entry Level - Remote", "Remote entry-level SQL reporting and Tableau dashboards."),
        ("QA Automation Engineer (remote position)", "Remote E2E Playwright and manual QA testing."),
        ("Spacecraft Systems Engineer", "Remote spacecraft avionics, orbital telemetry, and flight hardware systems."),
        ("Tailwind Front-end Developer", "Remote CSS Tailwind React marketing landing pages."),
        ("Python Developer - Remote Interns", "Remote internship for students learning Python."),
        ("Technical Support Representative", "Remote VoIP and customer technical support desk."),
    ]
    for title, jd in off_target_cases:
        ev = evaluate_job(
            kb,
            {
                "company": "OffTargetCo",
                "title": title,
                "location": "Remote (Worldwide)",
                "remote_type": "remote",
                "salary_raw": "",
                "jd_text": jd,
            },
        )
        assert ev["policy_eligible"] is False, f"Expected '{title}' to be blocked, got eligible!"

    preferred_cases = [
        ("AI Engineer", "Remote globally (India welcome). Python, FastAPI, LangGraph, RAG, LLMs, OpenAI, PostgreSQL, Docker."),
        ("AI Systems Engineer", "Remote worldwide. Multi-tenant LLM gateways, Python, AWS ECS, OpenTelemetry, Redis, PostgreSQL."),
        ("Machine Learning Engineer", "Remote India. Production ML pipelines, Python, PyTorch, LLM evaluation, Docker, AWS."),
        ("Backend Engineer", "Remote globally. Scalable REST APIs in Python FastAPI or Java Spring Boot, PostgreSQL, Redis, Docker."),
        ("Full Stack Developer", "Remote worldwide. TypeScript, React, Next.js, Node.js, Python APIs, PostgreSQL, AWS."),
        ("Distributed Systems Engineer", "Remote globally. Backend services in Go and Python, PostgreSQL, Redis, Docker, observability."),
    ]
    for title, jd in preferred_cases:
        ev = evaluate_job(
            kb,
            {
                "company": "TargetCo",
                "title": title,
                "location": "Remote (Worldwide / India)",
                "remote_type": "remote",
                "salary_raw": "",
                "jd_text": jd,
            },
        )
        assert ev["policy_eligible"] is True, f"Expected '{title}' to pass, got blocked: {ev['policy_reasons']}"
        assert ev["compatibility_score"] >= 55.0


def test_rejection_email_classification_and_dashboard_tab(tmp_path: Path):
    """Rejection emails with 'Thank You For Your Application' subjects and 'decided not to move forward'
    bodies must classify as 'rejected' (never 'interview_invite' or 'acknowledged'), and UI must expose Rejected tab."""
    elsa_cls = classify_application_email(
        "[ELSA] - Thank You For Your Application",
        (
            "Dear Alex Rivera\n\n"
            "Thank you once again for your interest in the AI Security Engineering Lead position at ELSA.\n\n"
            "After careful consideration, we’ve decided not to move forward with your application at this time.\n\n"
            "We’d be happy to keep your profile on file and reach out should a more suitable opportunity arise."
        ),
    )
    assert elsa_cls["stage"] == "rejected"
    assert elsa_cls["actions"] == []

    # Verify Rejected filter tab & count badge are present in dashboard HTML
    client = TestClient(create_app(db_path=tmp_path / "rej.db"))
    html = client.get("/").text
    assert 'data-app-filter="rejected"' in html
    assert 'id="filter-count-rejected"' in html


def test_email_tracker_rejects_newsletters_wrong_roles_and_conditional_boilerplate():
    """Regression suite for Gmail sync accuracy: no newsletter collisions, no pre-submission or wrong-role matches,
    no conditional-boilerplate misclassifications, and accurate Manatal title+timestamp attribution."""
    from job_automation.email_tracker import is_non_application_email, score_message_match

    # 1. Newsletter / Substack email must never match short-name company "Key"
    substack_msg = {
        "id": "sub1",
        "from": "Neo Kim <systemdesignone@substack.com>",
        "subject": "System Design Interview Question: Design a Distributed Key-Value Store",
        "body": "View this post on the web at https://newsletter.systemdesign.one/p/key-value-store",
        "date": "Thu, 3 Dec 2026 12:26:30 +0000",
        "timestamp": 1796300790.0,
        "list_unsubscribe": True,
    }
    key_rec = {
        "job_id": "job-key",
        "company": "Key",
        "title": "Applied AI Engineer",
        "apply_url": "https://www.careers-page.com/key/job/RY68RR9X/apply",
        "submitted_at": "2026-12-16T10:14:54+00:00",
    }
    assert is_non_application_email(substack_msg) is True
    assert score_message_match(substack_msg, key_rec) == 0.0

    # 2. Wrong-role email from same agency ("AI-First Software Developer" vs "Python Backend Engineer") must be rejected
    valce_wrong_role = {
        "id": "valce-wrong",
        "from": "Valce Talent Solutions <no-reply@valcetalentsolutions.na.teamtailor-mail.com>",
        "subject": "Complete the application for AI-First Software Developer",
        "body": "Verify your email to complete the application for AI-First Software Developer.",
        "date": "Wed, 16 Dec 2026 08:52:38 +0000",
        "timestamp": 1797411158.0,
        "list_unsubscribe": False,
    }
    valce_rec = {
        "job_id": "job-valce",
        "company": "Valce Talent Solutions",
        "title": "Python Backend Engineer",
        "apply_url": "https://valcetalentsolutions.na.teamtailor.com/jobs/136918-python-backend-engineer/applications/new",
        "submitted_at": "2026-12-16T09:54:59+00:00",
    }
    assert score_message_match(valce_wrong_role, valce_rec) == 0.0

    # 3. Gradium auto-ack with "If you are not selected for this position..." must be acknowledged, NOT rejected
    gradium_cls = classify_application_email(
        "Thanks for your job application",
        (
            "Hi Alex, Thank you for your interest in Gradium! We wanted to let you know we received your "
            "application for Applied AI Engineer. Our team will review your application and will be in touch "
            "if your qualifications match our needs. If you are not selected for this position, keep an eye on our jobs page."
        ),
    )
    assert gradium_cls["stage"] == "acknowledged"
    assert gradium_cls["actions"] == []

    # 4. Customertimes / Manatal ack with "planning to schedule interviews... If you are among the selected..." -> acknowledged
    ct_cls = classify_application_email(
        "Your Application to JR-235713 Node.js Developer Middle",
        (
            "Dear Alex Rivera, Thank you for applying to the JR-235713 Node.js Developer Middle position at Customertimes. "
            "Our team is currently reviewing applications and we are planning to schedule interviews in the next one week. "
            "If you are among the selected candidates, you will receive an email from one of our recruiters to schedule a Teams Interview."
        ),
    )
    assert ct_cls["stage"] == "acknowledged"
    assert ct_cls["actions"] == []

    # 5. Gravity ack with conditional future assessment ("If selected, you will receive an assessment link...") -> acknowledged
    gravity_cls = classify_application_email(
        "Thank you for applying to Gravity! Important info inside",
        "Dear Alex, Your application for the position of Full Stack Developer has been received. If selected, you will receive an assessment link from Coderbyte as your next step.",
    )
    assert gravity_cls["stage"] == "acknowledged"
    assert gravity_cls["actions"] == []

    # 6. OrderYOYO ack with live assessment link -> action_required
    oy_cls = classify_application_email(
        "We have received your application!",
        (
            "Hi Alex, Thank you for your application for Backend Software Engineer. "
            "While we review your application, we'd love you to complete this quick personality assessment. "
            "https://assessments.assessio.online/rsu/abc123"
        ),
    )
    assert oy_cls["stage"] == "action_required"
    assert any("assessment" in a.lower() for a in oy_cls["actions"])

    # 7. Ignite Digital "Thankyou for your application..." -> acknowledged (not email_found_review)
    ignite_cls = classify_application_email(
        "Thankyou for your application to Python Developer (fully remote)",
        "Hi, Thank you for your interest in Ignite Digital Search and for applying to the Python Developer (fully remote) position. Our team is currently reviewing applications.",
    )
    assert ignite_cls["stage"] == "acknowledged"
    assert ignite_cls["ack"] is True

    # 8. High Scale PhD qualification question -> action_required (not interview_invite)
    hs_cls = classify_application_email(
        "High Scale: Software Engineer Application – Qualification Confirmation",
        (
            "Hello Alex, Thank you for applying for the Software Engineer position at HIGHSCALE! "
            "May I kindly ask if you hold a PhD in any of these fields? "
            "Your confirmation would help us determine the next steps for your application."
        ),
    )
    assert hs_cls["stage"] == "action_required"
    assert any("reply" in a.lower() for a in hs_cls["actions"])

    # 9. Generic Manatal relay without company name matches accurately via job title + timestamp
    manatal_msg = {
        "id": "man1",
        "from": "Bhavya Sharma <bhavya.sharma@mail.manatal.com>",
        "subject": "Your Application to Python Backend Developer – APIs and Cloud",
        "body": "Dear Alex Rivera, This is to confirm we have received your application for Python Backend Developer – APIs and Cloud.",
        "date": "Thu, 17 Dec 2026 18:25:35 +0000",
        "timestamp": 1797531935.0,
        "list_unsubscribe": False,
    }
    ptb_rec = {
        "job_id": "job-ptb",
        "company": "PrimeTalentBridge",
        "title": "Python Backend Developer – APIs and Cloud",
        "apply_url": "https://primetalentbridge.careers-page.com/jobs/e2631012-9b48-4baf-a16d-7643cec217b9/apply",
        "submitted_at": "2026-12-17T18:25:20+00:00",
    }
    assert score_message_match(manatal_msg, ptb_rec) >= 60.0

    # 10. Manatal email for Oxydata ("AI Engineer - Remote") must match Oxydata (careers-page.com),
    # and NEVER cross-match Breezy (Urrly) or Recruitee (Cloudary SAS).
    oxy_msg = {
        "id": "oxy1",
        "from": "Nisha Nanayakkara <subra@mail.manatal.com>",
        "subject": "Your Application to AI Engineer - Remote",
        "body": "Dear Alex Rivera, This is to confirm we have received your application for AI Engineer - Remote.",
        "date": "Thu, 17 Dec 2026 18:08:39 +0000",
        "timestamp": 1797530919.0,
        "list_unsubscribe": False,
    }
    oxy_rec = {
        "job_id": "job-oxy",
        "company": "Oxydata Software",
        "title": "AI Engineer - Remote",
        "apply_url": "https://www.careers-page.com/oxy/job/5WYV375R/apply",
        "submitted_at": "2026-12-17T18:08:28+00:00",
    }
    urrly_rec = {
        "job_id": "job-urrly",
        "company": "Urrly",
        "title": "AI Automation Engineer (Remote - U.S.)",
        "apply_url": "https://urrly.breezy.hr/p/36028fb8ea4f-ai-automation-engineer-remote-u-s/apply",
        "submitted_at": "2026-12-17T17:58:40+00:00",
    }
    cloudary_rec = {
        "job_id": "job-cloudary",
        "company": "Cloudary SAS",
        "title": "AI/ML Engineer (102)",
        "apply_url": "https://careers.cloudary.io/o/aiml-engineer-102/c/new",
        "submitted_at": "2026-12-17T18:08:13+00:00",
    }
    assert score_message_match(oxy_msg, oxy_rec) >= 60.0
    assert score_message_match(oxy_msg, urrly_rec) == 0.0
    assert score_message_match(oxy_msg, cloudary_rec) == 0.0

    # 11. Manatal email for Future Group ("Applied AI Engineer (AI-First / Vibe Coding)") must beat Key
    # and score 0.0 for Gradium (Homerun).
    fg_msg = {
        "id": "fg1",
        "from": "FG Talent Acquisition Team <fg@mail.manatal.com>",
        "subject": "Your Application to Applied AI Engineer (AI-First / Vibe Coding)",
        "body": "Dear Alex Rivera, Thank you for applying to the Applied AI Engineer (AI-First / Vibe Coding) position.",
        "date": "Wed, 16 Dec 2026 10:14:38 +0000",
        "timestamp": 1797416078.0,
        "list_unsubscribe": False,
    }
    fg_rec = {
        "job_id": "job-fg",
        "company": "Future Group",
        "title": "Applied AI Engineer (AI-First / Vibe Coding)",
        "apply_url": "https://www.careers-page.com/f-g/job/Y65XY865/apply",
        "submitted_at": "2026-12-16T10:14:39+00:00",
    }
    gradium_rec = {
        "job_id": "job-gradium",
        "company": "Gradium",
        "title": "Applied AI Engineer",
        "apply_url": "https://gradium.homerun.co/applied-ai-engineer-2/en/apply",
        "submitted_at": "2026-12-16T10:05:53+00:00",
    }
    assert score_message_match(fg_msg, fg_rec) >= 100.0
    assert score_message_match(fg_msg, gradium_rec) == 0.0
    assert score_message_match(fg_msg, fg_rec) > score_message_match(fg_msg, key_rec)

    # 12. Self-identifying Teamtailor emails (DefSecIntel / Valce / Spotter) must NEVER cross-match other companies.
    defsec_msg = {
        "id": "tt-defsec",
        "from": "DefSecIntel <no-reply@defsecintel.teamtailor-mail.com>",
        "subject": "Complete the application for Software Engineer - Platform",
        "body": "DefSecIntel Verify your email to complete the application for Software Engineer - Platform.",
        "date": "Wed, 16 Dec 2026 10:02:59 +0000",
        "timestamp": 1797415379.0,
        "list_unsubscribe": False,
    }
    pg_rec = {
        "job_id": "job-pg",
        "company": "Product Genius",
        "title": "Software Engineer (Remote)",
        "apply_url": "https://www.careers-page.com/productgenius/job/L46WR3XV/apply",
        "submitted_at": "2026-12-15T17:56:08+00:00",
    }
    crb_rec = {
        "job_id": "job-crb",
        "company": "CRB Consultants",
        "title": "Remote Junior Developer",
        "apply_url": "https://www.careers-page.com/crb-consultants/job/QVR4396R/apply",
        "submitted_at": "2026-12-15T19:16:35+00:00",
    }
    assert score_message_match(defsec_msg, pg_rec) == 0.0
    assert score_message_match(valce_wrong_role, crb_rec) == 0.0

    # 13. Manatal exact-title + 3-second proximity assigns "Python Developer" to AIDA Recruitment, NOT Vsimplifyit.
    aida_msg = {
        "id": "man-aida",
        "from": "Recruiter <r@mail.manatal.com>",
        "subject": "Your Application to Python Developer",
        "body": "Dear Alex Rivera, This is to confirm we have received your application for Python Developer.",
        "date": "Tue, 15 Dec 2026 20:49:45 +0000",
        "timestamp": 1797367785.0,
        "list_unsubscribe": False,
    }
    aida_rec = {
        "job_id": "job-aida",
        "company": "AIDA Recruitment",
        "title": "Python Developer",
        "apply_url": "https://www.careers-page.com/aida-projektai-mb/job/93373W36/apply",
        "submitted_at": "2026-12-15T20:49:48+00:00",
    }
    vsimp_rec = {
        "job_id": "job-vsimp",
        "company": "Vsimplifyit",
        "title": "Python Chatbot Developer (1099 Contractor)",
        "apply_url": "https://www.careers-page.com/vsimplifyit/job/L97W7X3Y/apply",
        "submitted_at": "2026-12-15T20:47:25+00:00",
    }
    assert score_message_match(aida_msg, aida_rec) >= 100.0
    assert score_message_match(aida_msg, vsimp_rec) == 0.0

    # 14. Addendum Group "We Appreciate Your Application!" -> acknowledged (not email_found_review)
    addendum_cls = classify_application_email(
        "We Appreciate Your Application!",
        'Hi, We just wanted to drop you a quick note to say, "Thanks a million!" for taking the time to apply to ADDENDUM. Your application has safely landed in our inbox.',
    )
    assert addendum_cls["stage"] == "acknowledged"
    assert addendum_cls["ack"] is True
    assert addendum_cls["actions"] == []

    # 15. Subject with trailing "of <Company>" strips cleanly so exact-title 2s Manatal auto-ack matches
    pgrowth_msg = {
        "id": "man-pgrowth",
        "from": "Recruiter <r@mail.manatal.com>",
        "subject": "Your Application to Software Developer of People's Growth",
        "body": "Hi Alex Rivera, Thank you for applying to the Software Developer position. Our team is currently reviewing applications and we are planning to schedule interviews in the next two weeks.",
        "date": "Tue, 15 Dec 2026 19:36:52 +0000",
        "timestamp": 1797363412.0,
        "list_unsubscribe": False,
    }
    pgrowth_rec = {
        "job_id": "job-pgrowth",
        "company": "People's Growth HR Solutions",
        "title": "Software Developer",
        "apply_url": "https://careers-page.com/peoples-growth-hr-solutions/job/QYXYY38V/apply",
        "submitted_at": "2026-12-15T19:36:54+00:00",
    }
    assert score_message_match(pgrowth_msg, pgrowth_rec) >= 100.0
    assert classify_application_email(pgrowth_msg["subject"], pgrowth_msg["body"])["stage"] == "acknowledged"


def test_email_tracker_preserves_existing_statuses_on_fetch_error(tmp_path: Path, monkeypatch):
    """When Gmail fetch fails with an error and returns zero messages, existing DB email statuses must NOT be wiped."""
    from job_automation import email_tracker

    db = ApplicationDB(tmp_path / "err_guard.db")
    job, _ = db.upsert_job(
        source="test",
        company="Sumsub",
        title="AI Automation Engineer",
        location="Remote",
        remote_type="remote",
        url="https://careers.sumsub.com/jobs/1",
        apply_url="https://careers.sumsub.com/jobs/1/applications/new",
        jd_text="Python AI Engineer",
    )
    db.upsert_application_record(
        job_id=job["job_id"],
        company="Sumsub",
        title="AI Automation Engineer",
        apply_url="https://careers.sumsub.com/jobs/1/applications/new",
        submission_status="submitted",
        jd_snapshot="Python AI Engineer",
        filled_details={},
        resume_filename="resume.pdf",
    )
    db.update_application_email_status(
        job["job_id"],
        email_ack_received=True,
        email_stage="acknowledged",
        email_ack_subject="We have received your application!",
        email_ack_snippet="Thanks for applying",
        follow_up_actions=[],
        email_thread_url="https://mail.google.com/mail/u/0/#inbox/abc",
    )

    monkeypatch.setattr(email_tracker.shutil, "which", lambda name: "gmail.cmd")
    monkeypatch.setattr(
        email_tracker,
        "_fetch_bulk_hiring_messages",
        lambda gmail_bin, max_messages=250: ([], ["Gmail stream get timed out after 180s"]),
    )

    res = email_tracker.check_application_emails(db)
    assert res["updated_count"] == 0
    assert res["errors"] == ["Gmail stream get timed out after 180s"]
    rec = db.list_application_records()[0]
    assert rec["email_stage"] == "acknowledged"
    assert rec["email_ack_received"] == 1


def test_email_tracker_curly_apostrophe_rejection_sigma_assessment_completion_and_no_30d_wipe(tmp_path: Path, monkeypatch):
    """Verify Appen curly-apostrophe rejection, Sigma recruiter closed-role rejection, OrderYOYO
    completed-assessment superseding earlier invite, and non-destructive preservation past 30d window."""
    import json as _json
    import subprocess
    from job_automation import email_tracker

    # 1. Appen curly apostrophe ("won\u2019t be progressing") -> rejected
    appen_cls = email_tracker.classify_application_email(
        "Your application for Applied AI Research Engineer at Appen",
        "Hi Alex,\n\nThank you for applying.\nUnfortunately, we won\u2019t be progressing your application on this occasion.",
    )
    assert appen_cls["stage"] == "rejected"
    assert appen_cls["actions"] == []

    # 2. Sigma Systems Inc recruiter email with List-Unsubscribe + "requirement has been closed or filled" -> rejected
    sigma_msg = {
        "id": "sig1",
        "thread_id": "tsig1",
        "email_url": "https://mail.google.com/mail/u/0/#all/tsig1",
        "from": "Kyle Joseph <kjoseph@sigmainc.com>",
        "subject": "Re: 26-01184 Remote Software Engineer (Digital) \u2013 Chat Platform Pittsburgh, PA",
        "body": (
            "Hi Alex,\nThanks kindly for reviewing your submittal to Highmark Healthcare.\n"
            "Unfortunately at this time this particular requirement has been closed or filled.\n"
            "Kyle Joseph\nSigma Systems Inc.,\n"
        ),
        "date": "Mon, 21 Dec 2026 12:38:54 -0500",
        "timestamp": 1797874734.0,
        "list_unsubscribe": True,
    }
    sigma_rec = {
        "job_id": "job-sigma",
        "company": "Sigma Systems Inc",
        "title": "Remote Software Engineer (Digital) \u2013 Chat Platform",
        "apply_url": "https://www.careers-page.com/sigma/job/123",
        "submitted_at": "2026-12-20T14:32:03+00:00",
    }
    assert email_tracker.is_non_application_email(sigma_msg) is False
    assert email_tracker.score_message_match(sigma_msg, sigma_rec) >= 60.0
    assert email_tracker.classify_application_email(sigma_msg["subject"], sigma_msg["body"])["stage"] == "rejected"

    # 3. OrderYOYO: completed assessment (newer) supersedes assessment invite (older), AND
    # 4. Aged matched app is preserved (never wiped to awaiting_ack) when missing from lookback window
    db = ApplicationDB(tmp_path / "sync_fixes.db")
    j_oy, _ = db.upsert_job(
        source="test", company="OrderYOYO", title="Backend Software Engineer",
        location="Remote", remote_type="remote", url="https://orderyoyo.com/jobs/1",
        apply_url="https://orderyoyo.com/jobs/1", jd_text="Backend",
    )
    db.upsert_application_record(
        job_id=j_oy["job_id"], company="OrderYOYO", title="Backend Software Engineer",
        apply_url="https://orderyoyo.com/jobs/1", jd_snapshot="Backend", filled_details={},
        resume_filename="r.pdf", submission_status="submitted", submitted_at="2026-12-15T13:44:10+00:00",
    )
    j_old, _ = db.upsert_job(
        source="test", company="OldAckCo", title="AI Engineer",
        location="Remote", remote_type="remote", url="https://oldack.co/jobs/1",
        apply_url="https://oldack.co/jobs/1", jd_text="AI",
    )
    db.upsert_application_record(
        job_id=j_old["job_id"], company="OldAckCo", title="AI Engineer",
        apply_url="https://oldack.co/jobs/1", jd_snapshot="AI", filled_details={},
        resume_filename="r.pdf", submission_status="submitted", submitted_at="2026-10-01T10:00:00+00:00",
    )
    db.update_application_email_status(
        j_old["job_id"],
        email_ack_received=True,
        email_stage="acknowledged",
        email_ack_subject="Old ack from 60 days ago",
        email_ack_date="Thu, 01 Oct 2026 10:05:00 +0000",
        email_ack_snippet="Received",
        email_thread_url="https://mail.google.com/mail/u/0/#all/old1",
        follow_up_actions=[],
    )

    oy_msgs = [
        {
            "id": "oy_invite", "threadId": "toy1", "internalDate": "1797545730000",
            "snippet": "Please complete this assessment https://assessments.assessio.online/abc",
            "payload": {
                "headers": [
                    {"name": "From", "value": "noreply@assessio.online"},
                    {"name": "Subject", "value": "Assessment for your application at OrderYOYO"},
                    {"name": "Date", "value": "Thu, 17 Dec 2026 22:15:30 +0000"},
                ],
                "mimeType": "text/plain",
                "body": {},
            },
        },
        {
            "id": "oy_done", "threadId": "toy2", "internalDate": "1797546160000",
            "snippet": "You have completed the assessments assigned to you for OrderYOYO. No further action is required from you at this time.",
            "payload": {
                "headers": [
                    {"name": "From", "value": "noreply@assessio.online"},
                    {"name": "Subject", "value": "Completed assessments for your application at OrderYOYO"},
                    {"name": "Date", "value": "Thu, 17 Dec 2026 22:22:40 +0000"},
                ],
                "mimeType": "text/plain",
                "body": {},
            },
        },
    ]

    monkeypatch.setattr(email_tracker.shutil, "which", lambda name: "gmail.cmd")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, **kw: subprocess.CompletedProcess(cmd, 0, stdout=_json.dumps(oy_msgs), stderr=""),
    )

    res = email_tracker.check_application_emails(db)
    assert res["matched_total"] == 2
    oy_after = db.get_application_record(j_oy["job_id"])
    assert oy_after["email_stage"] == "acknowledged"
    assert oy_after["follow_up_actions"] == []
    assert "Completed assessments" in oy_after["email_ack_subject"]

    old_after = db.get_application_record(j_old["job_id"])
    assert old_after["email_stage"] == "acknowledged"
    assert old_after["email_ack_received"] is True
    assert old_after["email_ack_subject"] == "Old ack from 60 days ago"


def test_ats_filler_employment_status_and_api_integration_prompt():
    """Verify employment status field mapping and declarative API/system integration human-writer answer."""
    from job_automation.ats_filler import _match_field_value
    from job_automation.human_writer import answer_subjective_question

    val, reason = _match_field_value("Current Employment Status *", {}, True)
    assert val == "Employed"
    assert reason == "employment_status"

    ans = answer_subjective_question(
        "In 150 words or fewer, describe an API or system integration you built or worked on and one issue you solved.",
        company="Solen Software Group",
        title="Software Developer",
    )
    assert "Northstar Cloud" in ans
    assert "Spring Boot" in ans
    assert len(ans.split()) <= 120
    low = ans.lower()
    for banned in ("acme-vendor", "restricted-client", "restricted-customer", "internal-", "ticket-"):
        assert banned not in low


def test_ats_filler_spanish_mappings_and_multilingual_confirmations():
    """Verify Spanish ATS field mappings and multilingual submit confirmation matching."""
    from job_automation.ats_filler import CONFIRMATION_PATTERNS, _match_field_value

    ats = {
        "full_name": "Alex Rivera",
        "phone": "+91 9800000000",
        "expected_compensation": "16 LPA INR",
    }
    assert _match_field_value("Nombre y Apellido: *", ats, True) == ("Alex Rivera", "full_name")
    assert _match_field_value("Teléfono:", ats, False) == ("+91 9800000000", "phone")
    assert _match_field_value("Nivel de Inglés: *", ats, True) == ("C1", "english_level")
    assert _match_field_value("Seniority: *", ats, True) == ("Mid-Level", "seniority_level")
    assert _match_field_value("Remuneración pretendida en USD:", ats, False)[1] == "expected_compensation"

    ats_extra = {
        "first_name": "Alex",
        "last_name": "Rivera",
        "email": "alex.rivera@example.com",
        "years_of_experience_primary": "2.5",
        "current_ctc_lakhs": "8",
        "expected_ctc_lakhs": "16",
    }
    assert _match_field_value("Nombre *", ats_extra, True) == ("Alex", "first_name")
    assert _match_field_value("Apellidos *", ats_extra, True) == ("Rivera", "last_name")
    assert _match_field_value("Correo electrónico *", ats_extra, True) == ("alex.rivera@example.com", "email")
    assert _match_field_value("Overall Yrs of Exp: *", ats_extra, True) == ("2.5", "years_experience_abbrev")
    assert _match_field_value("CTC in Lakh: *", ats_extra, True) == ("8", "current_ctc_lakhs")
    assert _match_field_value("e.CTC in Lakh: *", ats_extra, True) == ("16", "expected_ctc_lakhs")
    assert _match_field_value("Who contacted you first from Venon?: *", ats_extra, True) == (
        "None (applied directly via careers page)",
        "direct_application",
    )

    assert CONFIRMATION_PATTERNS.search("Gracias por su solicitud! Su solicitud se ha enviado correctamente.")
    assert CONFIRMATION_PATTERNS.search("Obrigado pela sua candidatura!")
    assert CONFIRMATION_PATTERNS.search("Merci pour votre candidature.")


def test_human_writer_and_cover_letter_balance_enterprise_and_public_projects():
    from job_automation.ats_filler import _match_field_value
    from job_automation.human_writer import answer_subjective_question, audit_human_writing
    from job_automation.kb_bridge import CandidateKB
    from job_automation.packets import _build_cover_letter_paragraphs

    kb = CandidateKB()

    # 1. "Most impressive" must lead with enterprise ADP work before FinSight
    imp = answer_subjective_question("What is the most impressive project you have built?", company="Acme", title="AI Engineer")
    assert "Northstar Cloud" in imp and "Oracle VPD" in imp and "FinSight" in imp
    assert imp.index("Northstar Cloud") < imp.index("FinSight")
    assert audit_human_writing(imp) == []
    assert kb.check_confidential(imp) == []

    # 2. "Open source / projects" balances enterprise repos + public repos
    proj = answer_subjective_question("Tell us about your recent projects or GitHub work.", company="Acme", title="Backend Engineer")
    assert "Northstar Cloud" in proj and "PulseFlow Systems" in proj and "FinSight" in proj
    assert audit_human_writing(proj) == []
    assert kb.check_confidential(proj) == []

    # 3. "Failed in production" uses verified ADP row-lock/allow-list + DocPilot sandbox fixes
    inc = answer_subjective_question("Tell us about something that failed in production and how you debugged it.")
    assert "Oracle-to-LiteLLM" in inc and "DocPilot" in inc and "event loop" in inc
    assert audit_human_writing(inc) == []
    assert kb.check_confidential(inc) == []

    # 4. ATS work_samples & open_source_projects lead with enterprise production work
    h = kb.drafting_highlights()
    ws_fields = {
        "work_samples": h.get("work_samples", ""),
        "open_source_projects": h.get("open_source_projects", ""),
    }
    ws, ws_key = _match_field_value("Work samples or code samples", ws_fields, False)
    assert ws_key == "work_samples" and "Northstar Cloud" in ws and "FinSight" in ws
    assert ws.index("Northstar Cloud") < ws.index("FinSight")
    os_val, os_key = _match_field_value("Relevant open source projects", ws_fields, False)
    assert os_key == "open_source_projects" and "Northstar Cloud" in os_val and "PulseFlow Systems" in os_val

    # 5. Cover letter tailors P2/P3 to JD stack
    personal = kb.personal_details()
    cl_java = "\n\n".join(_build_cover_letter_paragraphs(
        personal=personal, company="Acme", title="Java Backend Engineer",
        match_report={"matched_verified_skills": ["Java", "Spring Boot", "Oracle"]},
        jd_text="Spring Boot microservices, Oracle, multi-tenant gateway.",
    ))
    assert "Spring Boot" in cl_java and "PulseFlow Systems" in cl_java
    assert audit_human_writing(cl_java) == []
    assert kb.check_confidential(cl_java) == []

    cl_rag = "\n\n".join(_build_cover_letter_paragraphs(
        personal=personal, company="Acme", title="RAG AI Engineer",
        match_report={"matched_verified_skills": ["Python", "RAG", "Gemini"]},
        jd_text="Build RAG document OCR and voice TTS pipelines on Cloud Run.",
    ))
    assert "DocPilot" in cl_rag and "CivicSpark Labs" in cl_rag and "ChromaDB" not in cl_rag
    assert audit_human_writing(cl_rag) == []
    assert kb.check_confidential(cl_rag) == []

    # 6. No PR / commit / test-file vanity counts anywhere in answers, cover letters, or ATS samples
    import re
    vanity_re = re.compile(r"\b(?:\d+\s+(?:prs?|commits?|merged|test\s+files?)|\d+-commit|81\s+of\s+83)\b", re.I)
    prompts = [
        "Describe a system integration you built.",
        "What is the most impressive project you have built?",
        "Tell us about something that failed in production and how you debugged it.",
        "Describe a difficult technical decision or trade-off.",
        "Why are you interested in Acme?",
        "Tell us about your AI agent and MCP experience.",
        "Describe your LLM and RAG work.",
        "What is your AWS and Docker experience?",
        "Describe your SQL and PostgreSQL work.",
        "What is your Python and FastAPI backend experience?",
        "Tell us about your recent projects or GitHub work.",
        "Tell us about yourself.",
    ]
    for p in prompts:
        ans = answer_subjective_question(p, company="Acme", title="AI Systems Engineer")
        assert not vanity_re.search(ans), f"Vanity count in answer for {p!r}: {ans}"
    for txt in (cl_java, cl_rag, ws, os_val):
        assert not vanity_re.search(txt), f"Vanity count in text: {txt}"


def test_ats_matches_british_current_organisation():
    val, key = _match_field_value("Current Organisation", {"current_company": "Northstar Cloud"}, True)
    assert val == "Northstar Cloud"
    assert key == "current_company"


def test_match_experience_bucket_handles_ranges_and_plus():
    from job_automation.ats_filler import CONFIRMATION_PATTERNS, _match_experience_bucket

    assert _match_experience_bucket(
        ["Select...", "0 - 1 year (Fresher)", "1 - 3 years", "3 - 5 years", "5 - 8 years", "8+ years"],
        2.5,
    ) == "1 - 3 years"
    assert _match_experience_bucket(["Select...", "0-2 yrs", "2-4 yrs", "4-6 yrs"], 2.5) == "2-4 yrs"
    assert _match_experience_bucket(["Select...", "1+ years", "2+ years", "5+ years"], 2.5) == "2+ years"
    assert _match_experience_bucket(["Select...", "1", "2", "3", "4+"], 2.5) == "2"
    assert _match_experience_bucket(["Select...", "5 - 8 years", "8+ years"], 2.5) is None
    assert CONFIRMATION_PATTERNS.search("Resume submitted!")


def test_scoring_allows_sde_1_2_blocks_sde_3():
    kb = CandidateKB()
    jd = "Build backend REST APIs and microservices using Python, FastAPI, PostgreSQL, Redis, and Docker on AWS. Remote India."
    ev1 = evaluate_job(kb, {"company": "Acme", "title": "SDE I - Backend", "location": "India Fully remote", "remote_type": "remote", "jd_text": jd})
    ev2 = evaluate_job(kb, {"company": "Acme", "title": "Backend - SDE - II", "location": "India Fully remote", "remote_type": "remote", "jd_text": jd})
    ev3 = evaluate_job(kb, {"company": "Acme", "title": "SDE III - Backend", "location": "India Fully remote", "remote_type": "remote", "jd_text": jd})
    assert ev1["policy_eligible"] is True
    assert ev2["policy_eligible"] is True
    assert ev3["policy_eligible"] is False


def test_email_tracker_strips_quoted_reply_and_classifies_polite_declines_and_support():
    from job_automation.email_tracker import classify_application_email, is_support_auto_reply

    # 1. Quoted "quick intro call" must NOT trigger interview_invite; decline -> rejected
    quoted_decline = (
        "Hi Alex - Thank you for reaching out and for your interest in joining Acme AI. "
        "At the moment, there are no opportunities that align with your skill set. "
        "Happy to keep you in mind for future roles that are a closer fit!\n\n"
        "Jordan\n\n"
        "On Fri, Dec 25, 2026 at 1:38 PM, Alex Rivera <alex.rivera@example.com> wrote:\n"
        "> Let me know if it makes sense to connect for a quick intro call.\n"
    )
    assert classify_application_email("Re: AI Systems Engineer interest - Alex Rivera", quoted_decline)["stage"] == "rejected"

    # 2. Polite decline -> rejected
    polite_decline = (
        "Hi Alex,\n\nWe aren't offering Software Engineer roles, or any remote or contract "
        "opportunities open to candidates in India at this time, and we don't offer visa sponsorship."
    )
    assert classify_application_email("Re: Software Engineer - Alex Rivera", polite_decline)["stage"] == "rejected"

    # 3. Automated not-currently-hiring reply -> rejected
    paused_body = "Hi there! You are receiving this automated response since we are not currently hiring or offering internships."
    assert classify_application_email("Re: Alex Rivera - Software Engineer (OrbitChat)", paused_body)["stage"] == "rejected"

    # 4. Member Support auto-ticket -> support auto-reply
    support_ticket = (
        "Thank you for reaching out to Contoso Health Member Support! "
        "We have received your email and will respond soon. We have created 1610526 to track this conversation."
    )
    assert is_support_auto_reply("Contoso Health has received your email!", support_ticket) is True

    # 5. Support-only channel bounce & Spanish help bot -> support auto-reply
    support_only = (
        "Thanks for your interest in Globex. This channel is only for support to Globex app users, "
        "so I can't reopen applications or pass notes to the hiring team."
    )
    assert is_support_auto_reply("Re: Application for Full Stack Software Engineer (Alex Rivera)", support_only) is True
    support_es = "Hola! ¿Pude ayudarte con lo que necesitabas o te ayudo con algo mas? Centro de ayuda: https://help.globex.example"
    assert is_support_auto_reply("Re: Application for Full Stack Software Engineer (Alex Rivera)", support_es) is True

    # 6. "not looking to fill this role" -> rejected
    not_filling = (
        "Hi Alex, Thank you for reaching out and sharing your resume and profile with us. "
        "We appreciate your interest in Northwind, but we are currently not looking to fill this role."
    )
    assert classify_application_email("Re: Full Stack Software Engineer - Alex Rivera", not_filling)["stage"] == "rejected"

    # 7. Experience mismatch polite decline -> rejected
    mismatch_body = (
        "Hi Alex, Unfortunately, this role requires 8+ years of experience, "
        "so it wouldn't be the best fit at this time. Please keep an eye on our careers page."
    )
    assert classify_application_email("Re: Application for Backend Software Engineer (Alex Rivera)", mismatch_body)["stage"] == "rejected"

    # 8. Generic unavailable / closed position wording -> rejected
    assert classify_application_email("Application update", "This position is no longer available.")["stage"] == "rejected"
    assert classify_application_email("Application update", "This role is not available.")["stage"] == "rejected"


def test_wrong_contact_auto_reply_and_redirect_extraction(monkeypatch) -> None:
    from job_automation.email_tracker import (
        classify_application_email,
        extract_redirect_target,
        is_auto_reply_email,
        is_wrong_contact_email,
    )

    monkeypatch.setenv("APPLY_PILOT_EMAIL", "alex.rivera@example.com")

    support_survey = {
        "from": "Acme Support <hello@acme-fit.example>",
        "subject": "Feedback on your recent interaction with us",
        "body": "How would you rate your overall satisfaction with the assistance provided by the Acme support agent today?",
    }
    assert is_wrong_contact_email(support_survey) is True

    wrong_channel = {
        "from": "Globex <soporte@globex.example>",
        "subject": "Re: Application for Full Stack Software Engineer",
        "body": (
            "This channel is only for support to Globex app users. For job openings, please use Globex's "
            "official channels at https://careers.globex.example/jobs or write to talent@globex.example. "
            "cc: alex.rivera@example.com"
        ),
    }
    assert is_wrong_contact_email(wrong_channel) is True
    redir = extract_redirect_target(wrong_channel["body"], original_email="soporte@globex.example")
    assert redir["redirect_email"] == "talent@globex.example"
    assert redir["redirect_url"] == "https://careers.globex.example/jobs"

    auto_ta = {
        "from": "CloudBox Talent Acquisition <talent@cloudbox.example>",
        "subject": "Automatic reply: Alex Rivera - Full Stack Software Engineer",
        "body": "Hi there, Thanks for getting in touch with the Talent Acquisition team at CloudBox! Feel free to visit our Careers page.",
        "auto_submitted": "",
    }
    assert is_wrong_contact_email(auto_ta) is False
    assert is_auto_reply_email(auto_ta) is True

    noreply_ack = {
        "from": "Hiring <hiring+noreply@northwind.example>",
        "subject": "Re: Alex Rivera - Engineering, Product and Data",
        "body": "Thank you for reaching out to us. We value your message and appreciate your interest in Northwind.",
        "auto_submitted": "",
    }
    assert is_auto_reply_email(noreply_ack) is True

    ooo_msg = {
        "from": "Recruiting <recruiting@betahealth.example>",
        "subject": "OOO - Through Jan 11 Re: Backend Software Engineer interest",
        "body": "I will be traveling internationally from December 28 through January 11, with no access to email.",
        "auto_submitted": "auto-replied",
    }
    assert is_auto_reply_email(ooo_msg) is True

    closed_auto = (
        "Hi Alex, Thank you for your interest in the Product Engineer role. "
        "We've closed the position and are no longer taking applications for it.\n"
        "(This message was automatically generated.)"
    )
    assert classify_application_email("Re: Application for AI Engineer (Alex Rivera)", closed_auto)["stage"] == "rejected"


def test_action_completion_and_smart_retrigger() -> None:
    from job_automation.email_tracker import ACTIONABLE_STAGES, _resolve_action_state

    res = _resolve_action_state(
        stage="action_required",
        actionable_stages=ACTIONABLE_STAGES,
        msg_id="in-1",
        msg_ts=1000.0,
        thread_id="thr-hs",
        subject="High Scale: Software Engineer Application - Initial Screening Questions",
        company="High Scale",
        prev_action_state="pending",
        prev_completed_msg_id="",
        prev_completed_ts=0.0,
        prev_completed_via="",
        prev_note="",
        sent_msgs=[{"id": "s-1", "thread_id": "thr-hs", "subject": "Re: High Scale", "subject_norm": "high scale", "timestamp": 2000.0}],
        assessment_msgs=[],
    )
    assert res["action_state"] == "completed"
    assert res["action_completed_via"] == "auto_gmail_reply"

    res_split = _resolve_action_state(
        stage="action_required",
        actionable_stages=ACTIONABLE_STAGES,
        msg_id="in-ac",
        msg_ts=1000.0,
        thread_id="thr-ac-in",
        subject="Alex | Application Update - Agentic AI Engineer | Acme Digital",
        company="Acme Digital",
        prev_action_state="pending",
        prev_completed_msg_id="",
        prev_completed_ts=0.0,
        prev_completed_via="",
        prev_note="",
        sent_msgs=[{"id": "s-ac", "thread_id": "thr-ac-sent", "subject": "Re: Alex | Application Update - Agentic AI Engineer | Acme Digital", "subject_norm": "alex application update agentic ai engineer acme digital", "timestamp": 1800.0}],
        assessment_msgs=[],
    )
    assert res_split["action_state"] == "completed"

    res_assess = _resolve_action_state(
        stage="action_required",
        actionable_stages=ACTIONABLE_STAGES,
        msg_id="in-2",
        msg_ts=1000.0,
        thread_id="thr-2",
        subject="High Scale Screening",
        company="High Scale",
        prev_action_state="pending",
        prev_completed_msg_id="",
        prev_completed_ts=0.0,
        prev_completed_via="",
        prev_note="",
        sent_msgs=[],
        assessment_msgs=[{"subject": "Your Workplace Insights from HighScale", "body": "Thank you for completing the assessments.", "timestamp": 1500.0}],
    )
    assert res_assess["action_state"] == "completed"
    assert res_assess["action_completed_via"] == "auto_assessment_confirm"

    kept = _resolve_action_state(
        stage="action_required",
        actionable_stages=ACTIONABLE_STAGES,
        msg_id="in-1",
        msg_ts=1000.0,
        thread_id="thr-hs",
        subject="High Scale Screening",
        company="High Scale",
        prev_action_state="completed",
        prev_completed_msg_id="in-1",
        prev_completed_ts=1000.0,
        prev_completed_via="manual",
        prev_note="Done manually",
        sent_msgs=[],
        assessment_msgs=[],
    )
    assert kept["action_state"] == "completed"
    assert kept["action_note"] == "Done manually"

    reopened = _resolve_action_state(
        stage="interview_invite",
        actionable_stages=ACTIONABLE_STAGES,
        msg_id="in-new-round",
        msg_ts=5000.0,
        thread_id="thr-hs",
        subject="Round 2 Technical Interview",
        company="High Scale",
        prev_action_state="completed",
        prev_completed_msg_id="in-1",
        prev_completed_ts=1000.0,
        prev_completed_via="manual",
        prev_note="Done manually",
        sent_msgs=[],
        assessment_msgs=[],
    )
    assert reopened["action_state"] == "pending"

    no_false_complete = _resolve_action_state(
        stage="replied",
        actionable_stages=ACTIONABLE_STAGES | {"replied"},
        msg_id="in-reply",
        msg_ts=2000.0,
        thread_id="thr-orb",
        subject="Re: Application for Full Stack Software Engineer (Alex Rivera)",
        company="OrbitLabs",
        prev_action_state="none",
        prev_completed_msg_id="",
        prev_completed_ts=0.0,
        prev_completed_via="",
        prev_note="",
        sent_msgs=[{"id": "s-orig", "thread_id": "thr-orb", "subject": "Application for Full Stack Software Engineer (Alex Rivera)", "subject_norm": "application for full stack software engineer alex rivera", "timestamp": 1900.0}],
        assessment_msgs=[],
    )
    assert no_false_complete["action_state"] == "pending"


def test_pooled_overview_action_and_reroute_endpoints(tmp_path: Path) -> None:
    from fastapi.testclient import TestClient
    from job_automation.db import ApplicationDB
    from job_automation.web import create_app

    db_path = tmp_path / "overview.db"
    db = ApplicationDB(db_path=db_path)

    db.upsert_application_record(
        job_id="j1",
        company="Acme AI",
        title="AI Systems Engineer",
        apply_url="https://acme.ai/jobs/1",
        jd_snapshot="Python FastAPI",
        filled_details={},
        submission_status="submitted",
    )
    db.update_application_email_status(
        "j1",
        email_ack_received=True,
        email_stage="action_required",
        email_ack_subject="Screening questions",
        latest_email_msg_id="m1",
        latest_email_ts=100.0,
        action_state="pending",
    )
    db.upsert_application_record(
        job_id="j2",
        company="Beta Corp",
        title="Backend Engineer",
        apply_url="https://beta.io/jobs/2",
        jd_snapshot="Python",
        filled_details={},
        submission_status="submitted",
    )
    db.update_application_email_status(
        "j2",
        email_ack_received=True,
        email_stage="rejected",
        email_ack_subject="Update",
    )

    o1, _ = db.upsert_outreach_email({"recipient_email": "bad@x.io", "company": "X Corp", "role_title": "Engineer", "status": "sent"})
    db.update_outreach_reply(o1["outreach_id"], reply_stage="bounced", reply_subject="Undeliverable")

    o2, _ = db.upsert_outreach_email({"recipient_email": "support@y.io", "company": "Y Corp", "role_title": "AI Engineer", "status": "sent", "draft_subject": "AI Engineer", "draft_body": "Hi", "post_text": "Python FastAPI remote"})
    db.update_outreach_reply(o2["outreach_id"], reply_stage="wrong_contact", reply_subject="Wrong inbox", redirect_email="careers@y.io", action_state="pending")

    o3, _ = db.upsert_outreach_email({"recipient_email": "founder@z.io", "company": "Z Corp", "role_title": "Backend Engineer", "status": "sent"})
    db.update_outreach_reply(o3["outreach_id"], reply_stage="replied", reply_subject="Let's chat", action_state="pending")

    app = create_app(db_path=db_path, enable_auto_email_sync=False)
    client = TestClient(app)

    ov = client.get("/api/overview").json()
    assert ov["totals"]["sent"] == 5
    assert ov["totals"]["portal_sent"] == 2
    assert ov["totals"]["outreach_sent"] == 3
    assert ov["totals"]["delivered"] == 4
    assert ov["totals"]["bounced"] == 1
    assert ov["funnel"]["needs_action"] == 3
    assert ov["funnel"]["wrong_contact_open"] == 1
    assert ov["funnel"]["rejected"] == 1

    r_done = client.post("/api/applications/j1/action", json={"action_state": "completed", "note": "Replied on Gmail"})
    assert r_done.status_code == 200
    assert r_done.json()["application"]["action_state"] == "completed"
    ov2 = client.get("/api/overview").json()
    assert ov2["funnel"]["needs_action"] == 2
    assert ov2["funnel"]["action_completed"] == 1

    r_rr = client.post(f"/api/outreach/{o2['outreach_id']}/reroute", json={"new_email": "careers@y.io"})
    assert r_rr.status_code == 200
    rr_body = r_rr.json()
    assert rr_body["created"] is True
    assert rr_body["old_item"]["action_state"] == "rerouted"
    assert rr_body["new_item"]["recipient_email"] == "careers@y.io"
    assert rr_body["new_item"]["status"] == "queued"

    ov3 = client.get("/api/overview").json()
    assert ov3["funnel"]["wrong_contact_open"] == 0
    assert ov3["totals"]["queued_outreach"] == 1









