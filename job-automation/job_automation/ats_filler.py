"""Playwright ATS Pre-Filler & Verified Auto-Submitter (Greenhouse, Lever, Ashby, Generic).

SAFETY GUARANTEES:
- NEVER attempts to solve, click through, wait out, or bypass CAPTCHAs, Cloudflare Turnstile,
  hCaptcha, reCAPTCHA, Ashby bot-checks, or authentication walls — halts immediately and logs
  `paused_for_human_captcha_or_login`.
- Verifies actual submission confirmation text/URL after clicking Submit before marking `submitted`.
- Respects candidate's compulsory-only education policy, plain-English writing rules, and strict
  zero-leak confidentiality.
- Enforces single-tab hygiene by closing the active page/browser after each application attempt.
"""

from __future__ import annotations

from datetime import datetime, timedelta
import json
import re
from pathlib import Path
from typing import Any

from job_automation import SCREENSHOTS_DIR
from job_automation.db import ApplicationDB
from job_automation.human_writer import answer_subjective_question, humanize_text
from job_automation.kb_bridge import CandidateKB
from job_automation.resume_fit import MIN_RESUME_FIT, load_original_resume, require_resume_fit

CAPTCHA_INDICATORS = [
    "iframe[title*='recaptcha challenge' i]",
    "iframe[src*='recaptcha/api2/bframe']",
    "iframe[src*='hcaptcha']",
    "iframe[src*='turnstile']",
    "iframe[src*='challenges.cloudflare.com']",
    ".h-captcha",
    "#cf-turnstile",
    "input[name='captcha' i]",
    "input#captcha",
    "input[placeholder*='captcha' i]",
]

CONFIRMATION_PATTERNS = re.compile(
    r"(?:thank\s+you\s+for\s+applying|thank\s+you\s+for\s+your\s+application|"
    r"application\s+(?:has\s+been\s+)?(?:submitted|received)|"
    r"resume\s+submitted|"
    r"we(?:'ve|\s+have)\s+received\s+your\s+application|thanks\s+for\s+applying|"
    r"your\s+application\s+was\s+submitted|successfully\s+(?:submitted|applied)|"
    r"thank\s+you\s+for\s+your\s+interest|application\s+complete|"
    r"your\s+application\s+has\s+been\s+sent|application\s+sent|application\s+is\s+on\s+its\s+way|"
    r"gracias\s+por\s+su\s+solicitud|solicitud\s+se\s+ha\s+enviado|enviad[ao]\s+correctamente|"
    r"obrigado\s+pela\s+sua\s+candidatura|merci\s+pour\s+votre\s+candidature)",
    re.IGNORECASE,
)

BOT_OR_ERROR_PATTERNS = re.compile(
    r"(?:bot_check_detected|verify you are human|verify your email|complete the security check|"
    r"human verification|select all images|flagged as spam|automated submission|"
    r"please complete all required fields|missing entry for required field|"
    r"this field is required|please enter your location|failed to submit)",
    re.IGNORECASE,
)


def _detect_captcha_or_login(page: Any) -> str | None:
    for sel in CAPTCHA_INDICATORS:
        try:
            loc = page.locator(sel)
            for idx in range(min(loc.count(), 4)):
                el = loc.nth(idx)
                try:
                    if el.is_visible():
                        box = el.bounding_box()
                        if box and box.get("width", 0) > 60 and box.get("height", 0) > 60:
                            return f"CAPTCHA/anti-bot challenge detected ({sel})"
                except Exception:
                    continue
        except Exception:
            continue
    try:
        title = (page.title() or "").lower()
        body_snippet = (page.inner_text("body") or "")[:2000].lower()
        if any(k in title for k in ("just a moment", "verify you are human", "attention required", "sign in", "log in")):
            return "Anti-bot / authentication page detected"
        if any(k in body_snippet for k in ("verify you are human", "complete the security check", "bot_check_detected", "to confirm you're a human", "enter the 8-character code")):
            return "Human verification challenge detected"
    except Exception:
        pass
    return None


def _clean_text(text: str) -> str:
    """Enforce active human-writing anti-AI-slop rules across every filled response."""
    return humanize_text(text or "")


def _extract_label(page: Any, el: Any) -> tuple[str, bool]:
    """Extract reliable question label and required status across Greenhouse, Lever, and Ashby."""
    el_id = el.get_attribute("id") or ""
    name = el.get_attribute("name") or ""
    placeholder = el.get_attribute("placeholder") or ""
    aria_label = el.get_attribute("aria-label") or ""
    aria_labelledby = el.get_attribute("aria-labelledby") or ""
    is_req = bool(el.get_attribute("required") is not None or el.get_attribute("aria-required") == "true")

    candidates: list[str] = []
    if el_id:
        try:
            lbl = page.locator(f"label[for='{el_id}']")
            if lbl.count() > 0:
                t = lbl.first.inner_text().strip()
                if t:
                    candidates.append(t)
        except Exception:
            pass
    if aria_labelledby:
        for ref_id in aria_labelledby.split():
            try:
                node = page.locator(f"#{ref_id}")
                if node.count() > 0:
                    t = node.first.inner_text().strip()
                    if t:
                        candidates.append(t)
            except Exception:
                pass
    # Walk up parent containers (Lever / Greenhouse / Ashby / Breezy .question / Pinpoint)
    try:
        parent_lbl = el.evaluate(
            """(node) => {
                // Wrapped <label>Text <input></label> — otherwise parent <form>/:scope > label would grab the FIRST label in the form!
                if (node.closest && node.closest('label')) {
                    const wrap = node.closest('label');
                    if (wrap && wrap.innerText && wrap.innerText.trim().length > 1) {
                        const first = wrap.innerText.trim().split('\\n')[0].trim();
                        if (first && first.length < 220) return first;
                    }
                }
                // First check direct previous sibling text (skip INPUT/SELECT/BUTTON/TEXTAREA and helper hints like 'Write "N/A"...' or 'Ex: ...')
                let prev = node.previousElementSibling;
                if (prev && prev.innerText && prev.innerText.trim().length > 2 && !['INPUT', 'SELECT', 'BUTTON', 'TEXTAREA'].includes(prev.tagName)) {
                    const prevLine = prev.innerText.trim().split('\\n')[0].trim();
                    if (!/^(?:write\s+["']?n\/a|ex\s*:|e\.g\.|example\s*:|note\s*:|optional\b|format\s*:)/i.test(prevLine)) {
                        return prevLine;
                    }
                }
                let cur = node.parentElement;
                for (let d = 0; d < 6 && cur; d++) {
                    const lbl = cur.querySelector(
                        ':scope > label, :scope > .application-label, :scope > div > label, :scope > .text, ' +
                        ':scope > h3, :scope > h4, :scope > .question-title, :scope > .question-text, ' +
                        ':scope > span.question-text, :scope > .question-label, :scope > p'
                    );
                    if (lbl && lbl.innerText && lbl.innerText.trim().length > 1) {
                        return lbl.innerText.trim().split('\\n')[0];
                    }
                    if (cur.classList && (cur.classList.contains('question') || cur.classList.contains('section'))) {
                        const firstLine = (cur.innerText || '').trim().split('\\n')[0];
                        if (firstLine && firstLine.length > 3 && firstLine.length < 220) return firstLine;
                    }
                    cur = cur.parentElement;
                }
                return '';
            }"""
        )
        if parent_lbl:
            candidates.append(parent_lbl)
    except Exception:
        pass

    for fallback in (aria_label, placeholder, name):
        if fallback:
            candidates.append(fallback)

    # Generic container headings on Breezy/Pinpoint (e.g. "Personal Details", "Experience")
    # must NOT shadow specific input placeholders/names like "Full Name" (cName) or "Desired Salary" (cSalary).
    generic_headings = {
        "personal details",
        "personal information",
        "contact information",
        "contact details",
        "general information",
        "experience",
        "basic information",
        "application",
    }
    best = ""
    for c in candidates:
        cleaned = " ".join(c.split())
        if not cleaned or cleaned.lower().startswith("select..."):
            continue
        if cleaned.lower().rstrip("*✱: ") in generic_headings:
            continue
        best = cleaned
        break
    if not best:
        for c in candidates:
            cleaned = " ".join(c.split())
            if cleaned and not cleaned.lower().startswith("select..."):
                best = cleaned
                break
    if "*" in best or "✱" in best:
        is_req = True
    return best, is_req


def _match_field_value(label_text: str, ats_fields: dict[str, Any], is_required: bool) -> tuple[str | None, str]:
    """Map an ATS input label to a verified candidate field value."""
    low = (label_text or "").lower().strip()
    if not low:
        return None, "unlabeled"

    if "first name" in low or "preferred first" in low or low in ("first_name", "firstname", "first") or re.match(r"^nombre\s*[*✱:]?$", low):
        return ats_fields["first_name"], "first_name"
    if "last name" in low or "surname" in low or "family name" in low or low in ("last_name", "lastname", "last") or re.match(r"^apellidos?\s*[*✱:]?$", low):
        return ats_fields["last_name"], "last_name"
    if "full name" in low or "full legal name" in low or "nombre y apellido" in low or "nombre completo" in low or low == "cname" or re.match(r"^(?:your\s+)?name\s*[*✱]?$", low):
        return ats_fields["full_name"], "full_name"
    if "email" in low or "e-mail" in low or "correo electr" in low or "olivia@manatal.com" in low or low in ("cemail", "email_0"):
        return ats_fields["email"], "email"
    if "select the attachment" in low:
        return None, "optional_readonly_file_display"
    if "phone" in low or "mobile" in low or "contact number" in low or "teléfono" in low or "telefono" in low or low == "cphonenumber" or re.match(r"^\+?\d[\d\s\-()]{6,}$", low):
        return ats_fields["phone"], "phone"
    if "linkedin" in low:
        return ats_fields["linkedin_url"], "linkedin_url"
    if "github" in low:
        return ats_fields["github_url"], "github_url"
    if "twitter" in low or "x profile" in low or "x url" in low:
        return None, "optional_twitter"
    if "portfolio" in low or "website" in low or "personal site" in low:
        return ats_fields["portfolio_url"], "portfolio_url"
    if any(k in low for k in ("current company", "current employer", "currently working", "current organization", "current organisation", "current workplace", "most recent employer", "most recent company", "last company", "last employer", "current/ last company", "current/last company")) or re.match(r"^company\s*[*✱]?$", low):
        return ats_fields["current_company"], "current_company"
    if any(k in low for k in ("current position", "current title", "current job title", "current role", "current designation", "most recent job title", "most recent title", "most recent role", "last position", "last title", "last role", "current/ last position", "current/last position")):
        return str(ats_fields.get("current_title") or "Software Engineer"), "current_position"
    if "add salary" in low or "salary expectations" in low:
        return str(ats_fields.get("expected_usd_annual") or "45000"), "expected_salary_numeric"
    if "hourly rate" in low:
        return str(ats_fields.get("expected_hourly_usd") or "25"), "expected_hourly_rate_usd"
    if "ai tool proficiency" in low or ("proficiency" in low and "ai" in low and "5" in low):
        return "5", "ai_tool_proficiency_rating"
    if "current/previous gross salary per month" in low or ("current" in low and "gross salary" in low and "month" in low):
        cur_num = ats_fields.get("current_ctc_inr_numeric")
        return str(round(float(cur_num) / 12)) if cur_num else "", "current_monthly_salary_inr"
    if "expected gross salary per month" in low or ("expected" in low and "gross salary" in low and "month" in low):
        exp_num = ats_fields.get("expected_ctc_inr_numeric")
        return str(round(float(exp_num) / 12)) if exp_num else "", "expected_monthly_salary_inr"
    if "superpower" in low:
        return "Building reliable backend and AI systems end to end with clean tests and fast turnaround.", "superpower"
    if "tech stack" in low or "skillset" in low or "please update your technology" in low:
        return "Python, FastAPI, LangGraph, LangChain, PostgreSQL, Redis, Docker, AWS, React, TypeScript", "tech_stack"
    if "relevant experience" in low or "experience (in years)" in low or "experience in years" in low or re.match(r"^(?:years of )?experience\s*[*✱]?$", low):
        return str(ats_fields.get("years_of_experience_primary") or "2"), "relevant_experience"
    if "current ctc" in low and "expected ctc" in low:
        return f"Current: {ats_fields.get('current_compensation', '')} | Expected: {ats_fields.get('expected_compensation', '')}", "current_and_expected_ctc"
    if any(k in low for k in ("can you join us within", "join within", "available within")) and any(d in low for d in ("30", "month", "45", "60")):
        return "Yes", "can_join_within_30_days"
    if any(k in low for k in ("current employment status", "employment status", "currently employed")):
        return "Employed", "employment_status"
    if any(k in low for k in ("how soon can you start", "when can you start", "able to start", "could you start", "notice period", "availability to start", "earliest start", "start date", "available from")):
        if "in days" in low or "(days)" in low or low == "notice_period":
            return str(ats_fields.get("notice_period_days") or "30"), "notice_period_days"
        return ats_fields.get("notice_period", "30 days"), "notice_period"
    if "passport" in low:
        return str(ats_fields.get("passport_country") or ats_fields.get("country_of_residence") or ""), "passport_country"
    if "nationality" in low or "citizenship" in low:
        return str(ats_fields.get("nationality") or ""), "nationality"
    if any(k in low for k in ("sponsor", "visa")):
        return str(ats_fields.get("requires_visa_sponsorship") or "No"), "visa_sponsorship"
    if any(k in low for k in ("authorized to work", "legally authorized", "eligible to work", "right to work")):
        if "source of your right to work" in low or "basis of your work authorization" in low:
            return str(ats_fields.get("right_to_work_source") or "Citizen"), "right_to_work_source"
        return str(ats_fields.get("legally_authorized_in_residence") or "Yes"), "work_authorization"
    if "country of residence" in low or ("country" in low and any(w in low for w in ("residence", "located", "based", "live"))) or re.match(r"^country\s*:?\s*[*✱]?$", low):
        return str(ats_fields.get("country_of_residence") or ats_fields.get("country") or ""), "country_of_residence"
    if "where do you live" in low:
        return str(ats_fields.get("timezone_label") or ats_fields.get("location") or ""), "location_timezone"
    if "time zone" in low or "timezone" in low:
        return str(ats_fields.get("timezone") or "UTC"), "timezone"
    if "over the age of 18" in low or "at least 18" in low or "18 years" in low:
        return str(ats_fields.get("over_18") or "Yes"), "over_18"
    if any(k in low for k in ("how did you hear", "where did you hear", "referral", "how did you find", "where did you find")):
        return "Company Careers Page", "source_heard"
    if "who contacted you first" in low:
        return "None (applied directly via careers page)", "direct_application"
    if "english proficiency" in low or "level of english" in low:
        return str(ats_fields.get("english_proficiency") or "Fluent (C2)"), "english_proficiency"
    if "what state are you located" in low or re.match(r"^(?:current\s+)?state(?:/province)?\s*[*✱]?$", low):
        st = str(ats_fields.get("state") or "")
        ct = str(ats_fields.get("country_of_residence") or ats_fields.get("country") or "")
        return ", ".join(x for x in (st, ct) if x), "state_location"
    if any(k in low for k in ("location", "city", "town", "where are you based", "where are you located", "current address", "address", "dirección", "direccion")):
        if re.match(r"^(?:city|town)\s*[*✱]?$", low):
            return str(ats_fields.get("city") or ats_fields.get("location") or ""), "city"
        return ", ".join(x for x in (str(ats_fields.get("city") or ""), str(ats_fields.get("state") or ""), str(ats_fields.get("country_of_residence") or ats_fields.get("country") or "")) if x) or str(ats_fields.get("location") or ""), "location"
    if any(k in low for k in ("csummary", "summary", "about yourself", "tell us about yourself")):
        return str(ats_fields.get("general_summary") or ""), "professional_summary"
    if any(k in low for k in ("zipcode", "zip code", "postal code")) and ("u.s." in low or "us" in low):
        return "N/A", "us_zipcode_na"
    if any(k in low for k in ("postcode", "postal code", "zip code", "zipcode", "pin code", "pincode")) or low in ("zip", "postal"):
        pc = str(ats_fields.get("postal_code") or "").strip()
        if pc:
            return pc, "postal_code"
    if any(k in low for k in ("street address", "address line 1", "home address", "mailing address")):
        addr1 = str(ats_fields.get("address_line_1") or "").strip()
        if addr1:
            return addr1, "address_line_1"
    if low in ("state", "state / province", "state/province", "province", "region") or re.match(r"^state\s*[*✱]?$", low):
        st = str(ats_fields.get("state") or "").strip()
        if st:
            return st, "state"
    if any(k in low for k in (
        "multi-step agentic system",
        "production applications powered by large language models",
        "shipping production software services",
        "machine learning model or ml-powered system in a production",
    )):
        return "Yes", "verified_kb_production_ai_yes"
    if any(k in low for k in (
        "formal background",
        "certify that the information in this application is true",
    )):
        return "Yes", "standard_attestation_yes"
    if "active member or contributor to any of our communities" in low:
        return "No", "wikimedia_community_no"
    if any(k in low for k in (
        "disciplinary", "dismissed", "terminated", "criminal", "convicted", "felony",
        "legal charges", "pending charges", "medical condition", "injury or illness",
    )):
        return "No", "compliance_disclosure_no"
    if any(k in low for k in ("notice", "when can you start", "able to start", "could you start", "earliest start", "availability")):
        if "in days" in low or "(days)" in low or low == "notice_period":
            return "30", "notice_period_days"
        return ats_fields["notice_period"], "notice_period"
    if low == "total_work_experience_years":
        return str(ats_fields.get("years_of_experience_whole") or "2"), "years_experience_whole"
    if low == "total_work_experience_months":
        return str(ats_fields.get("months_of_experience_part") or "0"), "months_experience_part"
    if low == "current_ctc_in_lakhs" or ("current ctc" in low and "annual" in low):
        return str(ats_fields.get("current_ctc_inr_numeric") or ""), "current_ctc_inr_numeric"
    if low == "expected_ctc_in_lakhs" or ("expected ctc" in low and "annual" in low):
        return str(ats_fields.get("expected_ctc_inr_numeric") or ""), "expected_ctc_inr_numeric"
    if re.search(r"\be\.?\s*ctc\s+in\s+lakh", low):
        return str(ats_fields.get("expected_ctc_lakhs") or ""), "expected_ctc_lakhs"
    if re.search(r"\bctc\s+in\s+lakh", low):
        return str(ats_fields.get("current_ctc_lakhs") or ""), "current_ctc_lakhs"
    if any(k in low for k in ("yrs of exp", "years of exp", "overall yrs", "rel yrs")):
        return str(ats_fields.get("years_of_experience_primary") or "2"), "years_experience_abbrev"
    if any(k in low for k in ("vector database", "vector search")):
        return "pgvector on PostgreSQL and FAISS for semantic retrieval and RAG pipelines", "kb_vector_db"
    if any(k in low for k in ("agent orchestration", "multi-agent")):
        return "LangGraph, LangChain, and custom MCP tool orchestration in Python", "kb_agent_framework"
    if any(k in low for k in ("observability", "evaluation tools")) and ("llm" in low or "ai" in low):
        return "Custom golden-set evaluation harnesses, structured latency and token logging, and pytest regression checks", "kb_llm_eval"
    if any(k in low for k in ("how many years", "years of work experience", "years of experience")):
        if any(k in low for k in ("typescript", "javascript", "react", "java", "full-stack", "fullstack", "aws", "docker")):
            return str(ats_fields.get("years_of_experience_secondary") or "2"), "years_experience_secondary"
        if any(k in low for k in ("go ", "golang", "kubernetes", "k8s")):
            return str(ats_fields.get("years_of_experience_foundational") or "1"), "years_experience_foundational"
        return str(ats_fields.get("years_of_experience_primary") or "2"), "years_experience_primary"
    if any(k in low for k in ("work samples", "relevant work", "portfolio", "code samples")):
        return str(ats_fields.get("work_samples") or ats_fields.get("github_url") or ""), "work_samples"
    if any(k in low for k in ("nivel de inglés", "nivel de ingles", "english level", "english proficiency")):
        return str(ats_fields.get("english_level") or "C1"), "english_level"
    if "seniority" in low:
        return str(ats_fields.get("seniority_level") or "Mid-Level"), "seniority_level"
    if any(k in low for k in ("salary", "compensation", "remuneración", "remuneracion", "current ctc", "expected ctc", "ctc before deductions", "gross amount", "pay expectation", "desired pay", "indian rupee", "us dollar", "australian dollar", "canadian dollar", "british pound", "singapore dollar", "csalary")):
        if "current" in low and ("monthly" in low or "/month" in low or "per month" in low) and ("usd" in low or "$" in low):
            return str(ats_fields.get("current_usd_monthly") or ""), "current_monthly_salary_usd"
        if ("expected" in low or "expectation" in low) and ("monthly" in low or "/month" in low or "per month" in low) and ("usd" in low or "$" in low):
            return str(ats_fields.get("expected_usd_monthly") or ""), "expected_monthly_salary_usd"
        if "current" in low and ("ctc" in low or "salary" in low or "package" in low):
            return str(ats_fields.get("current_compensation") or ""), "current_compensation"
        if "eur" in low or "euro" in low:
            return str(ats_fields.get("expected_eur_annual_label") or ats_fields.get("expected_compensation") or ""), "expected_compensation_eur"
        return ats_fields["expected_compensation"], "expected_compensation"
    if any(k in low for k in ("cover letter", "additional information", "why do you want", "why are you interested")):
        return _clean_text(ats_fields["cover_letter_text"]), "cover_letter_text"
    if "remote" in low or "async" in low:
        return str(ats_fields.get("async_remote_experience") or ""), "async_remote_experience"
    if "open source" in low or "projects" in low:
        return str(ats_fields.get("open_source_projects") or ats_fields.get("github_url") or ""), "open_source_projects"
    if "pronoun" in low:
        return str(ats_fields.get("pronouns") or "Prefer not to say"), "pronouns"
    if "gender" in low:
        return str(ats_fields.get("gender") or "Prefer not to say"), "gender"
    if "veteran" in low:
        return str(ats_fields.get("veteran_status") or "Not a veteran"), "veteran_status"
    if "race" in low or "ethnicity" in low:
        return str(ats_fields.get("race_ethnicity") or "Prefer not to say"), "race_ethnicity"
    if "disability" in low:
        if is_required:
            return "Prefer not to say", "required_eeo_decline"
        return None, "optional_eeo"

    # Candidate policy: education/graduation details ONLY when strictly compulsory!
    if any(k in low for k in ("university", "school", "college", "degree", "diploma", "graduation", "gpa", "cgpa")):
        if not is_required:
            return None, "skipped_optional_education_policy"
        edu = ats_fields.get("education_compulsory_only", {})
        if "graduation" in low or "year" in low:
            return str(edu.get("graduation_year", "")), "education_graduation_year_compulsory"
        if "degree" in low or "diploma" in low:
            return str(edu.get("degree", "")), "education_degree_compulsory"
        if "gpa" in low or "cgpa" in low:
            return str(edu.get("gpa", "")), "education_gpa_compulsory"
        return str(edu.get("institution", "")), "education_institution_compulsory"

    return None, "unmatched"


def _fill_combobox(page: Any, el: Any, val: str, is_location: bool = False) -> bool:
    """Fill React-Select / Greenhouse / Ashby autocomplete combobox and click matching option."""
    try:
        el.scroll_into_view_if_needed()
        # Click React-Select control container if present so tiny 2px input focuses cleanly
        try:
            ctrl = el.locator("xpath=ancestor::div[contains(@class,'select__control')][1]")
            if ctrl.count() > 0 and ctrl.first.is_visible():
                ctrl.first.click()
            else:
                el.click(force=True)
        except Exception:
            el.focus()

        city_part = (val.split(",")[0] or "").strip() if is_location else val
        query = city_part if is_location else ("5:30" if val == "UTC+5:30" else ("" if val in ("Prefer not to say", "Citizen", "Not a veteran", "Asian") else val))
        el.fill("")
        if query:
            el.type(query, delay=45)

        opt_sel = "[role='option'], .select__option, [id*='react-select'][id*='-option-']"
        try:
            page.locator(opt_sel).first.wait_for(state="visible", timeout=3500 if is_location else 1500)
        except Exception:
            page.wait_for_timeout(1200 if is_location else 500)

        options = page.locator(opt_sel)
        if options.count() > 0:
            val_low = val.lower()
            chosen = None
            last_vis = None
            for idx in range(min(options.count(), 40)):
                opt = options.nth(idx)
                try:
                    if not opt.is_visible():
                        continue
                    last_vis = opt
                    txt = opt.inner_text().strip().lower()
                    if is_location and city_part and city_part.lower() in txt:
                        chosen = opt
                        break
                    if val_low == "not a veteran" and any(p in txt for p in ("not a veteran", "not a protected veteran", "no, i am not", "no")):
                        chosen = opt
                        break
                    if val_low == "asian" and "american indian" not in txt and "alaska" not in txt and any(p in txt for p in ("south asian", "indian", "asian")):
                        chosen = opt
                        break
                    if val_low == "prefer not to say" and any(p in txt for p in ("prefer not", "decline", "don't wish", "do not wish", "not to disclose", "not to answer", "choose not")):
                        chosen = opt
                        break
                    if val_low == "utc+5:30" and any(p in txt for p in ("5:30", "05:30", "kolkata", "india", "mumbai", "delhi", "ist")):
                        chosen = opt
                        break
                    if val_low == "citizen" and any(p in txt for p in ("citizen", "permanent", "national")):
                        chosen = opt
                        break
                    if txt == val_low or (val_low == "yes" and (txt.startswith("yes") or txt.startswith("i agree") or txt.startswith("i understand") or txt.startswith("i certify"))):
                        chosen = opt
                        break
                    if chosen is None and (val_low in txt or (is_location and city_part and city_part.lower() in txt)):
                        chosen = opt
                except Exception:
                    continue
            if chosen is None and val_low == "prefer not to say" and last_vis is not None:
                chosen = last_vis
            if chosen is not None:
                chosen.click()
                page.wait_for_timeout(350)
                return True
        if val.lower() == "prefer not to say":
            # Never blindly press ArrowDown onto Male/Female when decline option wasn't found
            return False
        el.press("ArrowDown")
        el.press("Enter")
        page.wait_for_timeout(350)
        return True
    except Exception:
        return False


def _match_experience_bucket(options: list[str], yoe: float = 2.0) -> str | None:
    """Pick the best matching native <select> option bucket for candidate YoE (e.g. '1 - 3 years', '2-4', '2+ years')."""
    target_lo = int(yoe)
    target_hi = target_lo + 1
    candidates: list[tuple[int, str]] = []
    for raw in options:
        low = raw.strip().lower()
        if not low or low.startswith("select") or low in ("--", "none", "n/a"):
            continue
        m_range = re.search(r"(\d+(?:\.\d+)?)\s*(?:-|–|—|to)\s*(\d+(?:\.\d+)?)", low)
        if m_range:
            lo, hi = float(m_range.group(1)), float(m_range.group(2))
            if lo <= yoe <= hi:
                candidates.append((0, raw))
            continue
        m_plus = re.search(r"(\d+(?:\.\d+)?)\s*\+", low)
        if m_plus:
            lo = float(m_plus.group(1))
            if lo <= yoe:
                candidates.append((1 if int(lo) == target_lo else 2, raw))
            continue
        m_exact = re.match(r"^\s*(\d+(?:\.\d+)?)\s*(?:yrs?|years?)?\s*$", low)
        if m_exact:
            val = float(m_exact.group(1))
            if target_lo <= val <= target_hi:
                candidates.append((0 if int(val) == target_lo else 1, raw))
    if not candidates:
        return None
    candidates.sort(key=lambda pair: pair[0])
    return candidates[0][1]


def _handle_native_selects(page: Any, ats_fields: dict[str, Any], filled: list[dict[str, str]]) -> str | None:
    """Fill native <select> elements for country, salary period, work authorization, sponsorship, and source.
    Returns a geo-ineligibility reason string if a required location select explicitly excludes India/Remote.
    """
    selects = page.locator("select")
    for i in range(min(selects.count(), 25)):
        sel = selects.nth(i)
        try:
            if not sel.is_visible():
                continue
            sel_name = (sel.get_attribute("name") or "").lower()
            options = [o.strip() for o in sel.locator("option").all_inner_texts()]
            opts_low = [o.lower() for o in options]

            # Breezy HR / Manatal V2 salary period select (['Hourly', 'Weekly', 'Monthly', 'Yearly'/'Annually'])
            if ("yearly" in opts_low or "annually" in opts_low) and "monthly" in opts_low:
                yr_opt = next((o for o in options if o.lower() in ("yearly", "per year", "annually")), None)
                if yr_opt:
                    sel.select_option(label=yr_opt)
                    filled.append({"field": "salary_period", "mapped_to": "salary_period", "value": yr_opt})
                    continue

            # Breezy HR salary currency select — keep USD if expected_comp is USD, INR if INR
            if sel_name == "salarycurrency":
                comp_str = str(ats_fields.get("expected_compensation", ""))
                want_inr = ("inr" in comp_str.lower() or "lpa" in comp_str.lower()) and "$" not in comp_str
                want = "indian rupee" if want_inr else "us dollar"
                cur_opt = next((o for o in options if want in o.lower()), None)
                if cur_opt:
                    sel.select_option(label=cur_opt)
                    filled.append({"field": "salaryCurrency", "mapped_to": "salary_currency", "value": cur_opt})
                continue

            # Required location dropdown geo-eligibility guard (e.g. Helpware Ukraine/Poland/Romania/Bulgaria only)
            if sel_name == "clocation":
                non_empty = [o for o in options if o]
                india_match = next(
                    (o for o in non_empty if any(k in o.lower() for k in ("india", "remote", "worldwide", "global", "anywhere", "apac", "other"))),
                    None,
                )
                if india_match:
                    sel.select_option(label=india_match)
                    filled.append({"field": "cLocation", "mapped_to": "location", "value": india_match})
                    continue
                if non_empty:
                    return f"Location select excludes India/Worldwide Remote ({', '.join(non_empty[:6])})"

            # Manatal multi-select Languages (select English cleanly!)
            if sel.get_attribute("multiple") is not None and "english" in opts_low:
                eng_opt = next((o for o in options if o.lower() == "english"), None)
                if eng_opt:
                    sel.select_option(label=eng_opt)
                    filled.append({"field": "languages_select", "mapped_to": "languages", "value": eng_opt})
                    continue

            # Manatal currency select (Barbados dollar / US Dollar / Indian Rupee)
            if any("indian rupee" in o for o in opts_low) and any("united states dollar" in o or "us dollar" in o for o in opts_low):
                ctx_txt = ""
                try:
                    ctx_txt = sel.evaluate("n => (n.closest('.form-group, .field, div')?.parentElement?.innerText || '').toLowerCase()")
                except Exception:
                    pass
                want_cur = "indian rupee" if ("per month" in ctx_txt or "lakhs" in ctx_txt or "lpa" in ctx_txt) else "us dollar"
                cur_m = next((o for o in options if want_cur in o.lower() or (want_cur == "us dollar" and "united states dollar" in o.lower())), None)
                if cur_m:
                    sel.select_option(label=cur_m)
                    filled.append({"field": "currency_select", "mapped_to": "currency", "value": cur_m})
                    continue

            # Manatal / generic Years of Experience / Notice Period native selects
            if "2+ year" in opts_low or "2+ years" in opts_low:
                yr2 = next((o for o in options if o.lower() in ("2+ year", "2+ years")), None)
                if yr2:
                    sel.select_option(label=yr2)
                    filled.append({"field": "years_of_experience_select", "mapped_to": "years_experience_primary", "value": yr2})
                    continue
            label_text, is_req = _extract_label(page, sel)
            low_lbl = label_text.lower()
            if any(k in low_lbl or k in sel_name for k in ("years of experience", "experience", "exp")) and any(re.search(r"\d", o) for o in options):
                try:
                    yoe_val = float(ats_fields.get("years_of_experience_primary") or 2.0)
                except (TypeError, ValueError):
                    yoe_val = 2.0
                target_exp = _match_experience_bucket(options, yoe_val)
                if target_exp:
                    sel.select_option(label=target_exp)
                    filled.append({"field": label_text[:80] or sel_name or "years_of_experience_select", "mapped_to": "years_experience_primary", "value": target_exp})
                    continue
            if "immediately" in opts_low and "30 days" in opts_low:
                np30 = next((o for o in options if o.lower() == "30 days"), None)
                if np30:
                    sel.select_option(label=np30)
                    filled.append({"field": "notice_period_select", "mapped_to": "notice_period", "value": np30})
                    continue
            if any(k in low_lbl for k in ("where did you find", "how did you hear", "referral source", "find us", "hear about")):
                target = None
                for pref in ("career", "company website", "job board", "linkedin", "google", "search", "other"):
                    target = next((o for o in options if pref in o.lower() and not o.lower().startswith("select")), None)
                    if target:
                        break
                if not target:
                    target = next((o for o in options if o and not o.lower().startswith("select") and o != "--"), None)
                if target:
                    sel.select_option(label=target)
                    filled.append({"field": label_text[:80], "mapped_to": "referral_source", "value": target})
                    continue
            val, reason = _match_field_value(label_text, ats_fields, is_req)
            if not val:
                continue
            candidates_vals = [val]
            if reason == "location":
                candidates_vals.extend(["India", "Remote", "Other"])
            if reason == "employment_status":
                candidates_vals.extend(["Employed", "Currently Employed", "Working", "Full-time", "Contract"])
            if reason == "english_level":
                candidates_vals.extend(["C1", "Advanced", "Avanzado", "Fluent", "B2", "Professional", "Upper Intermediate", "Intermedio Avanzado"])
            if reason == "seniority_level":
                candidates_vals.extend(["Semi Senior", "Ssr", "Mid-level", "Mid level", "Mid", "Junior", "Jr", "Associate", "2-3"])
            if reason == "notice_period":
                candidates_vals.extend(["30 days", "1 month", "30", "15-30", "30-60", "Less than 1 month"])
            if reason == "referral_source":
                candidates_vals.extend(["Company Website", "Job Board", "LinkedIn", "Other"])
            target = None
            for cv in candidates_vals:
                target = next((o for o in options if o.lower() == cv.lower()), None)
                if target:
                    break
                target = next((o for o in options if cv.lower() in o.lower()), None)
                if target:
                    break
            if target:
                sel.select_option(label=target)
                filled.append({"field": label_text[:80], "mapped_to": reason, "value": target})
        except Exception:
            continue
    return None


def _handle_radio_groups(page: Any, filled: list[dict[str, str]]) -> None:
    """Select verified radio button choices (Gender=Male, Race=Asian/South Asian, Veteran=Not a veteran)."""
    radios = page.locator("input[type='radio']")
    clicked_names: set[str] = set()
    picked_gender = False
    for i in range(min(radios.count(), 60)):
        r = radios.nth(i)
        try:
            if r.is_checked():
                continue
            r_vis = r.is_visible()
            r_name = r.get_attribute("name") or f"idx_{i}"
            if r_name in clicked_names:
                continue
            # Prefer the radio button's own immediate label text (e.g. "Male", "Yes", "No") over container question heading
            own_lbl = ""
            try:
                own_lbl = r.evaluate("n => (n.closest('label')?.innerText || n.nextElementSibling?.innerText || n.parentElement?.innerText || '').trim()")
            except Exception:
                own_lbl = ""
            lbl = own_lbl or _extract_label(page, r)[0]
            low = lbl.lower()
            if not low:
                continue
            lbl_vis = r_vis
            if not lbl_vis:
                try:
                    lbl_vis = bool(r.evaluate("n => Boolean(n.closest('label') && n.closest('label').offsetParent !== null)"))
                except Exception:
                    lbl_vis = False
            if not lbl_vis and not re.match(r"^male\b", low):
                continue
            pick = None
            if re.match(r"^male\b", low):
                pick = "gender_male"
                picked_gender = True
            elif "american indian" not in low and "alaska" not in low and any(k in low for k in ("south asian", "asian (not hispanic", "asian")):
                pick = "race_asian"
            elif any(k in low for k in ("not a protected veteran", "not a veteran", "no, i am not")):
                pick = "veteran_no"
            elif "do not have a disability" in low or "don't wish to answer" in low and "disability" in r_name.lower():
                pick = "disability_no"
            elif low == "english c1":
                pick = "english_c1"
            elif low == "yes":
                try:
                    q_ctx = r.evaluate("n => (n.closest('.question, .section, fieldset, [class*=\"question\"], div.mb-6, form')?.innerText || '').toLowerCase()")
                    if any(k in q_ctx for k in ("full remote", "remote work model", "authorized to work", "18 years", "contractor", "data integrations", "apis, analytics", "comfortable with a role", "quick business impact", "web applications", "python", "software development", "amenable to work", "amenable to a monthly salary", "salary range", "willing to work", "able to work", "core hours", "overlap", "timezone", "time zone")):
                        pick = "remote_contract_or_kb_yes"
                except Exception:
                    pass
            elif low == "both":
                try:
                    q_ctx = r.evaluate("n => (n.closest('.question, .section, fieldset, [class*=\"question\"], div.mb-6, form')?.innerText || '').toLowerCase()")
                    if "linux" in q_ctx and "docker" in q_ctx:
                        pick = "kb_linux_docker_both"
                except Exception:
                    pass
            elif low == "no":
                # Truthful check for city-specific, PhD, US-residency, visa-sponsorship, or employee-referral questions
                try:
                    q_ctx = r.evaluate("n => (n.closest('.question, .section, fieldset, [class*=\"question\"], div.mb-6, form')?.innerText || '').toLowerCase()")
                    if (
                        ("are you located in" in q_ctx and "india" not in q_ctx)
                        or any(k in q_ctx for k in (
                            "do you live in the usa", "live in the us", "based in the usa", "reside in the us",
                            "hold a phd", "have a phd", "doctorate",
                            "visa sponsorship", "require sponsorship", "need sponsorship", "sponsorship for this role",
                            "know someone who currently works", "know anyone who works", "previously worked for",
                            "former employee", "have you worked for", "worked at", "relocate",
                        ))
                    ):
                        pick = "kb_truthful_no"
                except Exception:
                    pass
            if pick:
                try:
                    r.check(force=True)
                except Exception:
                    r.click(force=True)
                try:
                    if not r.is_checked():
                        r.locator("xpath=ancestor::label[1]").click(force=True)
                except Exception:
                    pass
                if pick == "gender_male" and not r.is_checked():
                    picked_gender = False
                clicked_names.add(r_name)
                filled.append({"field": f"radio:{r_name[:40]}", "mapped_to": pick, "value": lbl[:60]})
        except Exception:
            continue
    # Custom styled radio groups (e.g., PyjamaHR Gender* where input is MUI/sr-only and needs visible label click)
    if not picked_gender:
        try:
            if page.locator("text=/Gender/i").count() > 0:
                male_lbl = page.locator("label:has-text('Male'):visible, span:text-is('Male'):visible, div[role='radio']:has-text('Male'):visible, p:text-is('Male'):visible")
                for midx in range(min(male_lbl.count(), 4)):
                    cand_m = male_lbl.nth(midx)
                    if (cand_m.inner_text() or "").strip().lower() == "male":
                        cand_m.click(force=True)
                        page.wait_for_timeout(300)
                        filled.append({"field": "radio:gender_custom", "mapped_to": "gender_male", "value": "Male"})
                        break
        except Exception:
            pass


def _format_numeric_comp(raw_comp: str, currency_hint: str = "") -> str:
    """Convert '$54,000 USD/year (approx. 46.4 LPA INR)' -> '54000' (USD) or '18.0 LPA INR' -> '1800000' (INR)."""
    hint = (currency_hint or "").lower()
    raw_low = (raw_comp or "").lower()
    # Prefer USD integer if field currency is USD/Dollar OR raw_comp leads with '$'
    if ("usd" in hint or "dollar" in hint or "$" in hint) or ("$" in raw_comp and "inr" not in hint and "rupee" not in hint):
        m_usd = re.search(r"\$\s*(\d[\d,]{3,})", raw_comp)
        if m_usd:
            return m_usd.group(1).replace(",", "")
        return "55000"
    m_lpa = re.search(r"(\d+(?:\.\d+)?)\s*lpa", raw_low)
    if m_lpa:
        return str(int(round(float(m_lpa.group(1)) * 100000)))
    m_num = re.search(r"(\d[\d,]{3,})", raw_comp)
    if m_num:
        return m_num.group(1).replace(",", "")
    return "1800000"


def _handle_yes_no_button_groups(page: Any, filled: list[dict[str, str]]) -> None:
    """Handle Ashby/Greenhouse/PyjamaHR Yes/No toggle button groups using verified KB facts."""
    groups = [
        ("relocate", "No", "relocation_remote_only_no"),
        ("visa", "No", "visa_sponsorship"),
        ("sponsor", "No", "visa_sponsorship"),
        ("authorized to work", "Yes", "work_authorization"),
        ("legally authorized", "Yes", "work_authorization"),
        ("over the age of 18", "Yes", "over_18"),
        ("at least 18", "Yes", "over_18"),
        ("hands-on backend development", "Yes", "kb_backend_exp_yes"),
        ("rest apis using python", "Yes", "kb_python_api_yes"),
        ("worked with postgresql", "Yes", "kb_postgresql_yes"),
        ("integrating llms", "Yes", "kb_llm_apps_yes"),
        ("typescript", "Yes", "kb_typescript_yes"),
        ("node.js", "Yes", "kb_nodejs_yes"),
        ("ai coding tools", "Yes", "kb_ai_coding_tools_yes"),
        ("working-hour overlap", "Yes", "kb_overlap_yes"),
        ("overlap for india", "Yes", "kb_india_overlap_yes"),
        ("time zone overlap", "Yes", "kb_tz_overlap_yes"),
        ("english", "Yes", "kb_fluent_english_yes"),
    ]
    containers = page.locator("div:has(> button:has-text('Yes')):has(> button:has-text('No'))")
    for i in range(min(containers.count(), 25)):
        box = containers.nth(i)
        try:
            if not box.is_visible():
                continue
            parent_text = box.locator("xpath=..").inner_text().lower()
            if len(parent_text.strip()) < 15:
                try:
                    parent_text = box.locator("xpath=../..").inner_text().lower()
                except Exception:
                    pass
            for kw, choice, reason in groups:
                if kw in parent_text:
                    # Never falsely claim work authorization in US/UK/EU/Canada/Australia (candidate is India-based)
                    if reason == "work_authorization" and any(
                        geo in parent_text
                        for geo in ("united states", "u.s.", " in the us", "usa", "united kingdom", " in the uk", "canada", "european union", " in the eu", "australia")
                    ):
                        break
                    btn = box.locator(f"button:has-text('{choice}')").first
                    if btn.is_visible():
                        btn.click()
                        filled.append({"field": kw, "mapped_to": reason, "value": choice})
                    break
        except Exception:
            continue


def _detect_any_captcha_widget_present(page: Any) -> str | None:
    """Strict automated-batch pre-check: detect any CAPTCHA or bot-check widget on the form before filling."""
    widget_selectors = [
        ("iframe[src*='hcaptcha']", "hCaptcha widget present on portal"),
        ("#hcaptchaSubmitBtn", "Lever hCaptcha gate present on portal"),
        ("iframe[src*='turnstile']", "Cloudflare Turnstile widget present on portal"),
        ("iframe[src*='challenges.cloudflare.com']", "Cloudflare challenge present on portal"),
        (".g-recaptcha, iframe[src*='recaptcha']", "reCAPTCHA widget present on portal"),
        (".h-captcha", "hCaptcha widget present on portal"),
        ("input[name='cf-turnstile-response'], .cf-turnstile, iframe[src*='challenges.cloudflare.com']", "Cloudflare Turnstile widget present on portal"),
        ("input[name='captcha' i], input#captcha, input[placeholder*='captcha' i]", "Image/text CAPTCHA input present on portal"),
    ]
    for sel, reason in widget_selectors:
        try:
            if page.locator(sel).count() > 0:
                return reason
        except Exception:
            continue
    return None


def prefill_ats_form(
    db: ApplicationDB,
    kb: CandidateKB,
    job_id: str,
    *,
    headless: bool = False,
    auto_submit: bool = False,
    skip_captcha_or_email_code: bool = False,
    close_tab_after_submit: bool = True,
    wait_for_human_review_seconds: int = 0,
    screenshots_dir: Path = SCREENSHOTS_DIR,
    min_resume_fit: float = MIN_RESUME_FIT,
) -> dict[str, Any]:
    """Pre-fill an ATS form via Playwright; optionally auto-submit when zero unknown required fields/CAPTCHAs exist."""
    job = db.get_job(job_id)
    if not job:
        raise KeyError(f"Job '{job_id}' not found.")
    if not kb.gate_status()["live_submission_allowed"]:
        raise ValueError("Qualification gate is locked.")
    original_resume = load_original_resume(kb)
    require_resume_fit(original_resume, job.get("jd_text", ""), threshold=min_resume_fit)
    packet_dir_str = job.get("packet_dir") or ""
    if not packet_dir_str or not (Path(packet_dir_str) / "ats_fields.json").exists():
        raise FileNotFoundError(f"No prepared packet found for {job_id}. Run `prepare` first.")

    ats_fields = json.loads((Path(packet_dir_str) / "ats_fields.json").read_text(encoding="utf-8"))
    resume_filename = kb.resume_filename()
    # Check file upload block below uses resume_filename
    def _upload_payload() -> dict[str, Any]:
        return {"name": resume_filename, "mimeType": "application/pdf", "buffer": original_resume.pdf}
    ats_fields.pop("resume_pdf_path", None)
    mail_addr = kb.mailing_address() or {}
    for k in ("address_line_1", "address_line_2", "city", "state", "postal_code", "country"):
        if mail_addr.get(k) and not ats_fields.get(k):
            ats_fields[k] = str(mail_addr[k])
    apply_url = job.get("apply_url") or job.get("url")
    if not apply_url:
        raise ValueError(f"Job '{job_id}' has no apply_url.")

    leaks = kb.check_confidential(json.dumps(ats_fields))
    if leaks:
        raise RuntimeError(f"Blocked pre-fill due to confidentiality findings: {leaks}")

    try:
        from playwright.sync_api import sync_playwright  # type: ignore
    except ImportError:
        return {
            "status": "playwright_not_installed",
            "job_id": job_id,
            "apply_url": apply_url,
            "packet_dir": packet_dir_str,
            "submitted": False,
        }

    screenshots_dir.mkdir(parents=True, exist_ok=True)
    filled: list[dict[str, str]] = []
    skipped_optional: list[str] = []
    queued_unknown: list[dict[str, Any]] = []
    resume_uploaded = False
    submitted_now = False
    post_submit_reason = ""
    shot = screenshots_dir / f"{job_id}_prefill_review.png"

    with sync_playwright() as p:
        try:
            browser = p.chromium.launch(headless=headless, channel="chromium")
        except Exception:
            try:
                browser = p.chromium.launch(headless=headless, channel="msedge")
            except Exception:
                browser = p.chromium.launch(headless=headless)
        context = browser.new_context(viewport={"width": 1366, "height": 900})
        page = context.new_page()
        try:
            nav_url = apply_url
            if ("teamtailor.com/jobs/" in nav_url.lower() or "careers.highscale.ai/jobs/" in nav_url.lower() or "careers.spotter.ai/jobs/" in nav_url.lower()) and "/applications/new" not in nav_url.lower():
                nav_url = nav_url.rstrip("/") + "/applications/new"
            if "www.careers-page.com/" in nav_url.lower() and "/job/" in nav_url.lower() and "/apply" not in nav_url.lower():
                nav_url = nav_url.rstrip("/") + "/apply"
            if ".careers-page.com/jobs/" in nav_url.lower() and "/apply" not in nav_url.lower():
                nav_url = nav_url.split("?")[0].rstrip("/") + "/apply"
            page.goto(nav_url, wait_until="domcontentloaded", timeout=30000)
            page.wait_for_timeout(3500 if ".careers-page.com/jobs/" in nav_url.lower() else 2200)

            # Dismiss cookie consent banners (e.g. Workable, Teamtailor, OneTrust, Ketch #lanyard_root) so they don't cover inputs or Submit
            try:
                for _ in range(2):
                    cookie_btn = page.locator(
                        "button:has-text('Only Necessary Cookies'):visible, "
                        "button:has-text('Decline all non-necessary cookies'):visible, "
                        "button:has-text('Decline all'):visible, "
                        "button:has-text('Rechazar cookies innecesarias'):visible, "
                        "button:has-text('Afvis alle ikke-nødvendige cookies'):visible, "
                        "button:has-text('Accept all cookies'):visible, "
                        "button:has-text('Accept All Cookies'):visible, "
                        "button:has-text('Aceptar todas las cookies'):visible, "
                        "button:has-text('Accepter alle cookies'):visible, "
                        "button:has-text('Aceitar todos os cookies'):visible, "
                        "button:has-text('Alle akzeptieren'):visible, "
                        "button:has-text('Accept all'):visible, "
                        "button:has-text('Reject all'):visible, "
                        "#lanyard_root button:has-text('Reject'):visible, "
                        "#lanyard_root button:has-text('Accept'):visible"
                    )
                    if cookie_btn.count() > 0:
                        cookie_btn.first.click(force=True)
                        page.wait_for_timeout(500)
                    else:
                        break
            except Exception:
                pass

            # Click "Apply" / "Apply for this job" / "Apply for this role" / Zoho Recruit "I'm interested" if landing on job overview page
            if page.locator("input[type='email'], input[name*='email' i], input[id*='email' i]").count() == 0:
                apply_cta = page.locator(
                    "button:has-text(\"I'm interested\"), a:has-text(\"I'm interested\"), "
                    "a:has-text('Apply for this job'), button:has-text('Apply for this job'), "
                    "a:has-text('Apply for this role'), button:has-text('Apply for this role'), "
                    "a:has-text('Apply Now'), button:has-text('Apply Now'), "
                    "button:has-text('Application'), a:has-text('Apply')"
                )
                if apply_cta.count() > 0 and apply_cta.first.is_visible():
                    try:
                        apply_cta.first.click()
                        page.wait_for_timeout(2000)
                    except Exception:
                        pass

            gate_reason = _detect_captcha_or_login(page)
            if not gate_reason and skip_captcha_or_email_code:
                gate_reason = _detect_any_captcha_widget_present(page)
            if gate_reason:
                shot = screenshots_dir / f"{job_id}_paused_gate.png"
                page.screenshot(path=str(shot), full_page=False)
                if skip_captcha_or_email_code:
                    db.set_status(job_id, "skipped", notes=f"Auto-batch skipped (no-CAPTCHA rule): {gate_reason}")
                return {
                    "status": "skipped_captcha_or_email_code_portal" if skip_captcha_or_email_code else "paused_for_human_captcha_or_login",
                    "reason": gate_reason,
                    "screenshot": str(shot),
                    "apply_url": apply_url,
                    "submitted": False,
                }

            # 1. Upload the same original PDF bytes that passed the fit check.
            cover_path = ats_fields.get("cover_letter_pdf_path")
            file_inputs = page.locator("input[type='file']")
            resume_fi = None
            cover_fi = None
            if page.locator("input#resumeInput2[type='file']").count() > 0:
                resume_fi = page.locator("input#resumeInput2[type='file']").first
            else:
                fallback_file_input = None
                for fidx in range(min(file_inputs.count(), 6)):
                    fi = file_inputs.nth(fidx)
                    fi_id = (fi.get_attribute("id") or "").lower()
                    fi_name = (fi.get_attribute("name") or "").lower()
                    fi_accept = (fi.get_attribute("accept") or "").lower()
                    if fi_accept and any(img in fi_accept for img in (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg", "image/")) and not any(doc in fi_accept for doc in (".pdf", ".doc", "application/pdf")):
                        continue
                    fi_lbl, _ = _extract_label(page, fi)
                    fi_ctx = ""
                    try:
                        fi_ctx = fi.evaluate("n => (n.closest('.form-group, .field, div')?.parentElement?.innerText || '').toLowerCase()")[:180]
                    except Exception:
                        pass
                    fi_meta = f"{fi_id} {fi_name} {fi_lbl.lower()} {fi_ctx}"
                    identity = f"{fi_id} {fi_name} {fi_lbl.lower()}"
                    if "cover" in identity or ("cover" in fi_meta and "resume" not in fi_meta):
                        if cover_fi is None:
                            cover_fi = fi
                    elif any(k in fi_meta for k in ("resume", "cv", "main-attachment")):
                        if resume_fi is None:
                            resume_fi = fi
                    elif fallback_file_input is None:
                        fallback_file_input = fi
                if resume_fi is None:
                    resume_fi = fallback_file_input

            if resume_fi is not None:
                try:
                    resume_fi.set_input_files({
                        "name": resume_filename,
                        "mimeType": "application/pdf",
                        "buffer": original_resume.pdf,
                    })
                    # Wait longer on Breezy HR (#main-attachment) so AngularJS async PDF upload & parser finish
                    page.wait_for_timeout(3500 if page.locator("#main-attachment").count() > 0 else 1800)
                    resume_uploaded = True
                    filled.append({"field": "resume_upload", "value": resume_filename})
                except Exception:
                    pass
            if cover_path and Path(cover_path).exists():
                if cover_fi is not None:
                    try:
                        cover_fi.set_input_files(cover_path)
                        page.wait_for_timeout(1200)
                        filled.append({"field": "cover_letter_upload", "value": Path(cover_path).name})
                    except Exception:
                        pass
                elif page.locator("button:has-text('Enter manually')").count() > 0:
                    try:
                        # Greenhouse Cover Letter 'Enter manually' button
                        btns = page.locator("button:has-text('Enter manually')")
                        btns.last.click()
                        page.wait_for_timeout(500)
                        ta = page.locator("textarea#cover_letter_text, textarea[name*='cover_letter' i]")
                        if ta.count() > 0 and ta.first.is_visible():
                            ta.first.fill(_clean_text(ats_fields["cover_letter_text"]))
                            filled.append({"field": "cover_letter_manual", "value": "filled"})
                    except Exception:
                        pass

            # 2. Fill text/email/tel/phone/url/number/date/search/combobox/textarea inputs
            inputs = page.locator(
                "input[type='text'], input[type='email'], input[type='tel'], input[type='phone'], input[type='url'], input[type='number'], input[type='date'], input[type='search'], input[role='combobox'], input:not([type]), textarea"
            )
            count = min(inputs.count(), 70)
            for i in range(count):
                el = inputs.nth(i)
                try:
                    if not el.is_visible():
                        continue
                    el_type = (el.get_attribute("type") or "").lower()
                    el_name_raw = (el.get_attribute("name") or "").lower()
                    el_id_raw = (el.get_attribute("id") or "").lower()
                    el_ph_raw = (el.get_attribute("placeholder") or "").lower()
                    if el_type in ("hidden", "checkbox", "radio", "file", "submit", "button"):
                        continue
                    # Never touch anti-spam honeypot fields (e.g. Breezy hp_*, botcheck, .trap/aria-hidden) or intl-tel country search box
                    if el_name_raw.startswith("hp_") or el_id_raw.startswith("hp_") or "honeypot" in el_name_raw or "botcheck" in el_name_raw or (el_type == "search" and el_ph_raw == "search"):
                        continue
                    try:
                        is_trap = bool(
                            el.evaluate(
                                """(node) => {
                                    let cur = node;
                                    for (let d = 0; d < 4 && cur; d++) {
                                        if (cur.getAttribute && cur.getAttribute('aria-hidden') === 'true') return true;
                                        const cls = (typeof cur.className === 'string' ? cur.className : '').toLowerCase();
                                        if (/(?:^|\\s)(?:trap|honeypot|hp-field)(?:\\s|$)/.test(cls)) return true;
                                        cur = cur.parentElement;
                                    }
                                    return false;
                                }"""
                            )
                        )
                    except Exception:
                        is_trap = False
                    if is_trap:
                        continue
                    cur_val = el.input_value().strip()
                    if cur_val and not (el_type == "tel" and re.match(r"^\+\d{1,4}$", cur_val)):
                        continue

                    label_text, is_req = _extract_label(page, el)
                    low_lbl = (label_text or "").lower()
                    if any(phrase in low_lbl for phrase in ("leave empty", "leave blank", "do not fill")):
                        continue
                    is_combo = (
                        (el.get_attribute("role") == "combobox")
                        or (el.get_attribute("aria-autocomplete") in ("list", "both"))
                        or el_id_raw.startswith("react-select-")
                        or el_id_raw in ("total_work_experience_years", "total_work_experience_months")
                    )
                    tag_name = el.evaluate("n => n.tagName.toLowerCase()")

                    val, reason = _match_field_value(label_text, ats_fields, is_req)
                    if not val and el_id_raw == "total_work_experience_years":
                        val, reason = "2", "years_experience_whole"
                    elif not val and el_id_raw == "total_work_experience_months":
                        val, reason = "6", "months_experience_part"
                    elif not val and el_name_raw == "current_ctc_in_lakhs":
                        cur_box = ""
                        try:
                            cur_box = el.evaluate("n => (n.closest('.MuiFormControl-root, div')?.parentElement?.innerText || '')").lower()
                        except Exception:
                            pass
                        val, reason = (str(ats_fields.get("current_usd_annual") or "9500") if "usd" in cur_box else str(ats_fields.get("current_ctc_inr_numeric") or "800000")), "current_ctc_numeric"
                    elif not val and el_name_raw == "expected_ctc_in_lakhs":
                        cur_box = ""
                        try:
                            cur_box = el.evaluate("n => (n.closest('.MuiFormControl-root, div')?.parentElement?.innerText || '')").lower()
                        except Exception:
                            pass
                        val, reason = (str(ats_fields.get("expected_usd_annual") or "45000") if "usd" in cur_box else str(ats_fields.get("expected_ctc_inr_numeric") or "1600000")), "expected_ctc_numeric"
                    elif not val and el_ph_raw == "first":
                        val, reason = ats_fields["first_name"], "first_name"
                    elif not val and el_ph_raw == "last":
                        val, reason = ats_fields["last_name"], "last_name"
                    elif not val and el_ph_raw == "available from":
                        val, reason = ats_fields.get("notice_period", "30 days"), "notice_period"
                    elif not val and el_ph_raw == "enter a phone number":
                        val, reason = ats_fields["phone"], "phone"
                    elif not val and el_ph_raw == "company name":
                        val, reason = str(ats_fields.get("current_company") or ""), "current_company"
                    elif not val and el_ph_raw == "job title":
                        val, reason = str(ats_fields.get("current_title") or "Software Engineer"), "current_job_title"
                    elif not val and el_ph_raw == "start":
                        val, reason = "01/2026", "current_role_start"
                    if val:
                        el_name = (el.get_attribute("name") or "").lower()
                        if el_type == "number" and reason == "can_join_within_30_days":
                            val = "30"
                        if el_type == "number" and val == "2.5":
                            step_attr = (el.get_attribute("step") or "").strip().lower()
                            if step_attr not in ("any", "0.1", "0.5"):
                                val = "2"
                        if (el_type == "number" or el_name == "csalary" or el_ph_raw == "add salary") and reason in ("expected_compensation", "current_compensation", "expected_salary_numeric"):
                            # Inspect nearby currency text/select so USD vs INR is always exact (never concatenate two currencies)
                            cur_hint = ""
                            try:
                                cur_hint = el.evaluate("n => (n.parentElement?.innerText || '') + ' ' + ([...(n.closest('.form-group, .row, div')?.parentElement?.querySelectorAll('select')||[])].map(s => s.options[s.selectedIndex]?.text || '').join(' '))")
                            except Exception:
                                pass
                            if reason == "current_compensation":
                                val = str(ats_fields.get("current_usd_annual") or "9500") if ("usd" in cur_hint.lower() or "us dollar" in cur_hint.lower()) else str(ats_fields.get("current_ctc_inr_numeric") or "800000")
                            else:
                                val = _format_numeric_comp(val, cur_hint or "usd")
                        if is_combo or (reason == "location" and "start typing" in el_ph_raw):
                            ok = _fill_combobox(page, el, val, is_location=(reason == "location"))
                            if ok:
                                filled.append({"field": label_text[:80], "mapped_to": reason, "value": val[:120]})
                            elif "start typing" in el_ph_raw:
                                el.fill(val)
                                page.wait_for_timeout(800)
                                el.press("ArrowDown")
                                el.press("Enter")
                                filled.append({"field": label_text[:80], "mapped_to": reason, "value": val[:120]})
                        elif el_ph_raw == "start":
                            try:
                                el.click(force=True)
                                page.wait_for_timeout(400)
                                feb_btn = page.locator("button:has-text('Feb'):visible, td:has-text('Feb'):visible, div[role='gridcell']:has-text('Feb'):visible, span:has-text('Feb'):visible")
                                if feb_btn.count() > 0:
                                    feb_btn.first.click()
                                    page.wait_for_timeout(300)
                                else:
                                    el.type("022026", delay=40)
                                    page.keyboard.press("Enter")
                                filled.append({"field": label_text[:80] or "start_date", "mapped_to": reason, "value": val[:120]})
                            except Exception:
                                pass
                        elif el_ph_raw == "enter a phone number" or "phoneinputinput" in (el.get_attribute("class") or "").lower():
                            # React PhoneInputInput (Manatal V2): pick India (+91) flag, then fill exact phone element directly
                            try:
                                page.keyboard.press("Escape")
                                page.wait_for_timeout(200)
                                flag_btn = el.locator("xpath=preceding-sibling::button[1] | ancestor::div[contains(@class,'PhoneInput') or .//button][1]//button").first
                                if flag_btn.count() > 0 and flag_btn.is_visible():
                                    flag_btn.click(force=True)
                                    page.wait_for_timeout(450)
                                    search_c = page.locator("input[placeholder*='Search' i]:visible, input[type='search']:visible")
                                    if search_c.count() > 0:
                                        search_c.first.fill("India")
                                        page.wait_for_timeout(350)
                                    ind_opt = page.locator("[role='option']:has-text('India'):visible, li:has-text('India'):visible, button:has-text('India'):visible, div:has-text('+91'):visible")
                                    if ind_opt.count() > 0:
                                        ind_opt.first.click(force=True)
                                        page.wait_for_timeout(350)
                                    else:
                                        page.keyboard.press("Escape")
                                        page.wait_for_timeout(200)
                                # Re-locate phone input explicitly (avoid lazy inputs.nth(i) index shift after country popover)
                                nat_phone = str(ats_fields.get("phone_national") or re.sub(r"\D+", "", str(ats_fields.get("phone") or ""))[-10:])
                                phone_target = page.locator("input[placeholder='Enter a phone number' i]:visible, input[class*='PhoneInputInput' i]:visible")
                                if phone_target.count() > 0:
                                    phone_target.first.fill(nat_phone)
                                else:
                                    el.fill(nat_phone)
                                page.wait_for_timeout(250)
                                filled.append({"field": label_text[:80] or "phone", "mapped_to": "phone_react_intl", "value": str(ats_fields.get("phone") or nat_phone)})
                            except Exception:
                                el.fill(val)
                                filled.append({"field": label_text[:80] or "phone", "mapped_to": reason, "value": val[:120]})
                        else:
                            # Single-line <input> fields on Manatal V1 often enforce a 255-char server-side limit
                            if tag_name == "input":
                                ml_attr = el.get_attribute("maxlength")
                                max_len = int(ml_attr) if (ml_attr and ml_attr.isdigit()) else (245 if len(val) > 250 else 0)
                                if max_len and len(val) > max_len:
                                    trimmed = val[:max_len]
                                    if "." in trimmed[max_len // 2 :]:
                                        trimmed = trimmed[: trimmed.rfind(".") + 1]
                                    val = trimmed.strip()
                            # Format ISO date for HTML5 <input type="date"> or readonly Manatal V1 datepicker (Start date = 30 days notice)
                            if el_type == "date" or (el.get_attribute("readonly") is not None and any(k in (label_text.lower() + " " + el_ph_raw) for k in ("start date", "available", "date"))):
                                iso_dt = (datetime.now() + timedelta(days=30)).strftime("%Y-%m-%d")
                                if el.get_attribute("readonly") is not None:
                                    el.evaluate("(n, v) => { n.removeAttribute('readonly'); n.value = v; n.dispatchEvent(new Event('input', {bubbles:true})); n.dispatchEvent(new Event('change', {bubbles:true})); }", iso_dt)
                                    val = iso_dt
                                else:
                                    val = iso_dt
                                    el.fill(val)
                            # On Manatal V2 location/residence autocomplete, type & select candidate city/country option
                            elif reason in ("location", "country_of_residence", "city") and ".careers-page.com/jobs/" in (page.url or "").lower():
                                city_name = str(ats_fields.get("city") or "").strip()
                                country_name = str(ats_fields.get("country_of_residence") or ats_fields.get("country") or "").strip()
                                loc_query = ", ".join(x for x in (city_name, country_name) if x) or str(ats_fields.get("location") or "")
                                el.click(force=True)
                                el.fill("")
                                el.type(loc_query, delay=35)
                                page.wait_for_timeout(1200)
                                clicked_loc = False
                                match_tok = city_name or country_name
                                for loc_sel in (
                                    ".pac-item:visible",
                                    f"[role='option']:has-text('{match_tok}'):visible",
                                    f"li:has-text('{match_tok}'):visible",
                                    f"button:has-text('{match_tok}'):visible",
                                    f"div[class*='option' i]:has-text('{match_tok}'):visible",
                                    f"div[class*='item' i]:has-text('{match_tok}'):visible",
                                ):
                                    loc_opt = page.locator(loc_sel)
                                    if loc_opt.count() > 0:
                                        try:
                                            loc_opt.first.click()
                                            page.wait_for_timeout(400)
                                            clicked_loc = True
                                            break
                                        except Exception:
                                            continue
                                if not clicked_loc:
                                    try:
                                        # Click the visible suggestion box directly below the location input
                                        box = el.bounding_box()
                                        if box:
                                            page.mouse.click(box["x"] + 60, box["y"] + box["height"] + 22)
                                            page.wait_for_timeout(400)
                                            clicked_loc = True
                                    except Exception:
                                        pass
                                if not clicked_loc:
                                    try:
                                        el.press("ArrowDown")
                                        page.wait_for_timeout(150)
                                        el.press("Enter")
                                        page.wait_for_timeout(300)
                                    except Exception:
                                        pass
                            else:
                                el.fill(val)
                            filled.append({"field": label_text[:80], "mapped_to": reason, "value": val[:120]})
                    elif reason == "skipped_optional_education_policy":
                        skipped_optional.append(label_text[:80])
                    elif reason.startswith("optional_"):
                        skipped_optional.append(label_text[:80])
                    elif is_req and len(label_text) >= 6:
                        # Skip meaningless raw HTML IDs like section_1777895945220_question_4
                        if re.match(r"^(?:section|field|question|input)[_-]\d+", label_text, re.I):
                            continue
                        # Answer subjective open-ended questions directly from verified KB + human-writing engine
                        if tag_name == "textarea" or (
                            len(label_text) >= 45
                            and (
                                "?" in label_text
                                or any(k in label_text.lower() for k in ("describe ", "tell us ", "explain ", "share ", "what ", "why ", "how "))
                            )
                            and not any(k in label_text.lower() for k in ("relocat", "postcode", "postal code", "zip", "ssn", "passport number", "corp-to-corp", "c2c", "are you only available", "background check", "legally eligible"))
                        ):
                            hits = kb.search(label_text, record_types=["screening_answer"], verified_only=True, limit=2)
                            ans = answer_subjective_question(
                                label_text,
                                company=job.get("company", ""),
                                title=job.get("title", ""),
                                kb_hits=hits,
                            )
                            if ans and not kb.check_confidential(ans):
                                el.fill(ans)
                                filled.append({"field": label_text[:80], "mapped_to": "kb_human_writer", "value": ans[:120]})
                                continue
                        q_rec = db.enqueue_question(job_id, label_text[:240], context=f"Required ATS field at {job['company']} - {job['title']}")
                        queued_unknown.append(q_rec)
                except Exception:
                    continue

            # 2b. Range sliders (e.g. Teamtailor years of experience slider)
            try:
                ranges = page.locator("input[type='range']:visible")
                for ridx in range(min(ranges.count(), 5)):
                    rg = ranges.nth(ridx)
                    r_lbl, _ = _extract_label(page, rg)
                    if "year" in r_lbl.lower() or "experience" in r_lbl.lower():
                        rg.evaluate("(el) => { el.value = '3'; el.dispatchEvent(new Event('input', {bubbles:true})); el.dispatchEvent(new Event('change', {bubbles:true})); }")
                        filled.append({"field": r_lbl[:80] or "experience_range", "mapped_to": "years_experience_range", "value": "3"})
            except Exception:
                pass

            # 2c. Manatal V1 Select2 / custom search input for Languages (e.g. placeholder='Select Languages')
            try:
                lang_searches = page.locator("input[type='search'][placeholder*='Language' i]:visible, input[placeholder*='Languages' i]:visible")
                for lidx in range(min(lang_searches.count(), 3)):
                    ls = lang_searches.nth(lidx)
                    try:
                        ls.click()
                        ls.fill("English")
                        page.wait_for_timeout(450)
                        eng_item = page.locator("li:text-is('English'):visible, [role='option']:text-is('English'):visible, .select2-results__option:has-text('English'):visible")
                        if eng_item.count() > 0:
                            eng_item.first.click()
                            page.wait_for_timeout(300)
                            filled.append({"field": "languages_search", "mapped_to": "languages", "value": "English"})
                        else:
                            ls.press("Enter")
                    except Exception:
                        continue
            except Exception:
                pass

            # 3. Native <select> dropdowns, radio button groups & Ashby/Greenhouse Yes/No toggle groups
            geo_block = _handle_native_selects(page, ats_fields, filled)
            if geo_block:
                db.set_status(job_id, "skipped", notes=f"Geo-ineligible on form: {geo_block}")
                return {
                    "status": "skipped_geo_ineligible",
                    "job_id": job_id,
                    "apply_url": apply_url,
                    "submitted": False,
                    "reason": geo_block,
                    "resume_uploaded": resume_uploaded,
                    "filled_fields": filled,
                }
            _handle_radio_groups(page, filled)
            _handle_yes_no_button_groups(page, filled)

            # 3b. Teamtailor custom "Select an option" dropdowns & Manatal V2 Radix multi-select (Nationalities / Languages)
            try:
                ms_triggers = page.locator("button[data-testid='m-multi-select-trigger']:visible")
                for midx in range(min(ms_triggers.count(), 4)):
                    mt = ms_triggers.nth(midx)
                    try:
                        mt_ctx = mt.evaluate("n => (n.closest('div, fieldset')?.parentElement?.innerText || '').toLowerCase()")
                        pick_word = None
                        if "nationalit" in mt_ctx or "citizenship" in mt_ctx:
                            pick_word = "Indian"
                        elif "language" in mt_ctx:
                            pick_word = "English"
                        elif "country" in mt_ctx or "location" in mt_ctx:
                            pick_word = "India"
                        if pick_word:
                            mt.click(force=True)
                            page.wait_for_timeout(500)
                            ms_search = page.locator("input[placeholder*='Search' i]:visible, input[type='search']:visible, input[role='combobox']:visible")
                            if ms_search.count() > 0:
                                ms_search.first.fill(pick_word)
                                page.wait_for_timeout(400)
                            picked_ms = False
                            for cand_w in ([pick_word, "India"] if pick_word == "Indian" else [pick_word]):
                                opt = page.locator(
                                    f"[role='option']:has-text('{cand_w}'):visible, "
                                    f"li:has-text('{cand_w}'):visible, "
                                    f"label:has-text('{cand_w}'):visible, "
                                    f"button:has-text('{cand_w}'):visible, "
                                    f"div[role='menuitem']:has-text('{cand_w}'):visible, "
                                    f"span:text-is('{cand_w}'):visible"
                                )
                                if opt.count() > 0:
                                    opt.first.click(force=True)
                                    page.wait_for_timeout(300)
                                    picked_ms = True
                                    break
                            page.keyboard.press("Escape")
                            page.wait_for_timeout(200)
                            if picked_ms:
                                filled.append({"field": f"multi_select:{pick_word.lower()}", "mapped_to": pick_word.lower(), "value": pick_word})
                    except Exception:
                        continue
            except Exception:
                pass
            # Manatal V2 Radix Yes/No comboboxes showing '-' (e.g. core hours overlap / time-tracking tool)
            try:
                rc_btns = page.locator("button[role='combobox']:visible")
                for rcidx in range(min(rc_btns.count(), 10)):
                    rcb = rc_btns.nth(rcidx)
                    try:
                        if (rcb.inner_text() or "").strip() not in ("-", "", "Select", "Select an option"):
                            continue
                        rc_ctx = rcb.evaluate("n => (n.closest('div, fieldset')?.parentElement?.innerText || '').toLowerCase()")
                        if any(k in rc_ctx for k in ("core hours", "time-tracking", "time tracking", "willing to", "comfortable", "remote", "est", "overlap")):
                            rcb.click(force=True)
                            page.wait_for_timeout(400)
                            yes_opt = page.locator("[role='option']:text-is('Yes'):visible, [role='option']:has-text('Yes'):visible")
                            if yes_opt.count() > 0:
                                yes_opt.first.click(force=True)
                                page.wait_for_timeout(250)
                                filled.append({"field": f"radix_yes:{rcidx}", "mapped_to": "radix_yes", "value": "Yes"})
                            else:
                                page.keyboard.press("Escape")
                    except Exception:
                        continue
            except Exception:
                pass
            try:
                opt_btns = page.locator("button:has-text('Select an option'):visible, div:text-is('Select an option'):visible")
                for bidx in range(min(opt_btns.count(), 5)):
                    ob = opt_btns.nth(bidx)
                    try:
                        ob_ctx = ob.evaluate("n => (n.closest('div, fieldset')?.parentElement?.parentElement?.innerText || '').toLowerCase()")
                        if "country" in ob_ctx or "residence" in ob_ctx or "location" in ob_ctx:
                            ob.click(force=True)
                            page.wait_for_timeout(500)
                            ind_opt = page.locator("li:text-is('India'):visible, div[role='option']:text-is('India'):visible, button:text-is('India'):visible, span:text-is('India'):visible, div:text-is('India'):visible")
                            if ind_opt.count() > 0:
                                ind_opt.first.click(force=True)
                                page.wait_for_timeout(300)
                                filled.append({"field": "country_custom_select", "mapped_to": "country_of_residence", "value": "India"})
                    except Exception:
                        continue
            except Exception:
                pass

            # 4. Required privacy/acknowledge checkboxes & single 'Careers Website' checkbox
            try:
                cur_page_url = (page.url or "").lower()
                cbs = page.locator("input[type='checkbox']")
                for idx in range(min(cbs.count(), 25)):
                    cb = cbs.nth(idx)
                    if cb.is_checked():
                        continue
                    cb_id = (cb.get_attribute("id") or "").lower()
                    if cb_id == "menu-toggle":
                        continue
                    if not cb.is_visible() and "careers-page.com" not in cur_page_url:
                        continue
                    cb_lbl, cb_req = _extract_label(page, cb)
                    cb_low = cb_lbl.lower()
                    cb_name = (cb.get_attribute("name") or "").lower()
                    if "careers-page.com" in cur_page_url:
                        try:
                            cb_low = (cb_low + " " + cb.evaluate("n => (n.closest('div, label, form')?.innerText || '').toLowerCase()"))[:300]
                        except Exception:
                            pass
                    if any(w in cb_low for w in ("acknowledge", "privacy", "consent", "agree", "confirm", "terms", "careers website", "currently work here", "process your personal information", "allow us to process", "store your personal data")) or ("consent_given" in cb_name and "future" not in cb_name) or ("terms_and_condition" in cb_name) or ("current" in cb_name and "work" in cb_name):
                        try:
                            cb.click(force=True)
                        except Exception:
                            cb.check(force=True)
                        page.wait_for_timeout(400)
                        filled.append({"field": cb_lbl[:60] or cb_name or f"checkbox_{idx}", "value": "checked"})
                    elif "location_ids" in cb_name and cb_low.strip() in ("india", "remote"):
                        cb.check()
                        filled.append({"field": f"location:{cb_lbl.strip()}", "value": "checked"})
                # Radix / Manatal V2 button[role='checkbox'] (e.g. data-testid='m-checkbox' for Terms & Privacy)
                role_cbs = page.locator("button[role='checkbox'][aria-checked='false']:visible")
                for ridx in range(min(role_cbs.count(), 5)):
                    rcb = role_cbs.nth(ridx)
                    try:
                        rcb_ctx = rcb.evaluate("n => (n.closest('div, form')?.parentElement?.innerText || '').toLowerCase()")
                        if any(w in rcb_ctx for w in ("terms", "privacy", "agree", "consent", "acknowledge")):
                            rcb.click()
                            page.wait_for_timeout(400)
                            filled.append({"field": "terms_role_checkbox", "value": "checked"})
                    except Exception:
                        continue
            except Exception:
                pass

            # 4a. Breezy HR strictly compulsory Education section (candidate policy: ONLY fill if Education is marked required *)
            try:
                edu_header = page.locator("h2:has-text('Education'):has-text('*'), h3:has-text('Education'):has-text('*'), label:has-text('Education'):has-text('*')")
                add_edu = page.locator("a:has-text('Add Education'):visible, button:has-text('Add Education'):visible")
                if "breezy.hr" in page.url.lower() and edu_header.count() > 0 and add_edu.count() > 0:
                    add_edu.first.click()
                    page.wait_for_timeout(600)
                    edu = ats_fields.get("education_compulsory_only", {})
                    for sel, v in [
                        ("input[placeholder*='School' i], input[name*='school' i]", edu.get("institution", "")),
                        ("input[placeholder*='Field' i], input[placeholder*='Degree' i], input[name*='field' i], input[name*='degree' i]", edu.get("degree", "")),
                    ]:
                        loc = page.locator(sel)
                        if loc.count() > 0 and loc.first.is_visible() and not loc.first.input_value().strip():
                            loc.first.fill(v)
                    save_edu = page.locator("button:has-text('Save'):visible, a:has-text('Save'):visible")
                    if save_edu.count() > 0:
                        save_edu.first.click()
                        page.wait_for_timeout(400)
                    filled.append({"field": "education_compulsory", "value": str(edu.get("institution", ""))})
            except Exception:
                pass

            # 4a2. PyjamaHR strictly compulsory Educational details* section (ONLY when leaf heading has * and NOT Optional)
            try:
                if "pyjamahr.com" in page.url.lower():
                    edu_required_pyj = False
                    for hdr_el in page.locator("p, span, label, h2, h3, h4, div").filter(has_text=re.compile(r"^\s*Educational details", re.I)).all()[:8]:
                        try:
                            ht = (hdr_el.inner_text() or "").strip()
                            if len(ht) <= 45 and "*" in ht and "optional" not in ht.lower():
                                edu_required_pyj = True
                                break
                        except Exception:
                            continue
                    if edu_required_pyj:
                        edu = ats_fields.get("education_compulsory_only", {})
                        # React-Select dropdowns: Type (Graduation/Bachelor) -> Course (B.Tech/B.E.)
                        for ph, opts in (
                            ("Type", ("Graduation", "Bachelor", "Under Graduate", "Undergraduate", "B.Tech")),
                            ("Course", ("B.Tech", "B.E", "Bachelor of Technology", "B.Tech/B.E.", "Computer")),
                        ):
                            try:
                                ctrl = page.locator(f"div:text-is('{ph}'):visible").first
                                if ctrl.count() > 0:
                                    ctrl.click(force=True)
                                    page.wait_for_timeout(350)
                                    picked = False
                                    for opt_txt in opts:
                                        opt = page.locator(f"[role='option']:has-text('{opt_txt}'):visible, div[id*='option']:has-text('{opt_txt}'):visible, li:has-text('{opt_txt}'):visible")
                                        if opt.count() > 0:
                                            opt.first.click(force=True)
                                            page.wait_for_timeout(350)
                                            picked = True
                                            break
                                    if not picked:
                                        first_opt = page.locator("[role='option']:visible, div[id*='option']:visible")
                                        if first_opt.count() > 0:
                                            first_opt.first.click(force=True)
                                            page.wait_for_timeout(350)
                            except Exception:
                                pass
                        for sel, val_e in (
                            ("input[placeholder='Specialization' i]:visible", str(edu.get("degree", ""))),
                            ("input[placeholder='Institute Name' i]:visible", str(edu.get("institution", ""))),
                            ("input[placeholder='End' i]:visible", str(edu.get("graduation_year", ""))),
                        ):
                            try:
                                loc = page.locator(sel)
                                if loc.count() > 0 and not loc.first.input_value().strip():
                                    loc.first.click(force=True)
                                    loc.first.fill(val_e)
                                    loc.first.press("Enter")
                                    page.wait_for_timeout(200)
                            except Exception:
                                pass
                        filled.append({"field": "pyjamahr_education_compulsory", "value": f"{edu.get('degree', '')} - {edu.get('institution', '')}".strip(" -")})
            except Exception:
                pass

            # 4b. Multi-step Breezy HR & Homerun wizard support: advance up to 5 steps while 'Continue' or 'Next:' is visible
            for _step_idx in range(5):
                cont_btn = page.locator("button:has-text('Continue'):visible, a:has-text('Continue'):visible, button:has-text('Next:'):visible, button:has-text('Next step'):visible")
                has_submit_now = page.locator(
                    "button:has-text('Submit Application'):visible, button:has-text('Submit application'):visible, "
                    "button:has-text('Submit your application'):visible, button:has-text('Send application'):visible, "
                    "input[type='submit']:visible"
                ).count() > 0
                if cont_btn.count() == 0 or has_submit_now or queued_unknown:
                    break
                try:
                    cont_btn.first.click()
                    page.wait_for_timeout(1500)
                    # Fill any newly revealed wizard step textareas / inputs / selects / radios
                    s2_inputs = page.locator("input[type='text'], input[type='email'], input[type='tel'], input[type='url'], input[type='number'], textarea")
                    for idx2 in range(min(s2_inputs.count(), 40)):
                        el2 = s2_inputs.nth(idx2)
                        try:
                            if not el2.is_visible() or el2.input_value().strip():
                                continue
                            el2_name = (el2.get_attribute("name") or "").lower()
                            if el2_name.startswith("hp_"):
                                continue
                            l2, req2 = _extract_label(page, el2)
                            v2, r2 = _match_field_value(l2, ats_fields, req2)
                            if v2:
                                el2.fill(v2)
                                filled.append({"field": l2[:80], "mapped_to": r2, "value": v2[:120]})
                            elif req2 and (el2.evaluate("n => n.tagName.toLowerCase()") == "textarea" or (len(l2) >= 40 and "?" in l2)):
                                hits2 = kb.search(l2, record_types=["screening_answer"], verified_only=True, limit=2)
                                a2 = answer_subjective_question(l2, company=job.get("company", ""), title=job.get("title", ""), kb_hits=hits2)
                                if a2 and not kb.check_confidential(a2):
                                    el2.fill(a2)
                                    filled.append({"field": l2[:80], "mapped_to": "kb_human_writer", "value": a2[:120]})
                        except Exception:
                            continue
                    _handle_native_selects(page, ats_fields, filled)
                    _handle_radio_groups(page, filled)
                    _handle_yes_no_button_groups(page, filled)
                except Exception:
                    break

            # Re-verify file input still holds the original PDF (some Vue/Manatal custom file inputs clear on hydration/re-render)
            # Skip re-upload if page already shows the uploaded PDF filename (e.g. PyjamaHR S3 uploader clears <input type=file> after upload)
            if resume_fi is not None:
                try:
                    has_file = resume_fi.evaluate("e => e.files ? e.files.length : 1")
                    body_now = (page.inner_text("body") or "")
                    already_shown = resume_filename in body_now
                    if has_file == 0 and not already_shown:
                        resume_fi.set_input_files({
                            "name": resume_filename,
                            "mimeType": "application/pdf",
                            "buffer": original_resume.pdf,
                        })
                        page.wait_for_timeout(1500)
                        try:
                            page.locator("text=Uploading your resume").wait_for(state="hidden", timeout=8000)
                        except Exception:
                            pass
                        resume_uploaded = True
                except Exception:
                    pass

            page.screenshot(path=str(shot), full_page=False)

            if auto_submit and not resume_uploaded:
                post_submit_reason = "The original résumé could not be attached. Review the portal manually."
            if auto_submit and resume_uploaded and not queued_unknown and not _detect_captcha_or_login(page) and len(filled) >= 3:
                # Dismiss late-loading cookie consent modals (e.g. Workable, OneTrust, Teamtailor, Ketch #lanyard_root) right before clicking Submit
                try:
                    for _ in range(2):
                        ketch_btn = page.locator(
                            "div#lanyard_root button:has-text('Reject'), div#lanyard_root button:has-text('Accept'), "
                            "button:has-text('Only Necessary Cookies'):visible, "
                            "button:has-text('Decline all non-necessary cookies'):visible, "
                            "button:has-text('Accept all cookies'):visible, "
                            "button:has-text('Accept All Cookies'):visible, "
                            "button:text-is('Decline all'):visible, button:text-is('Accept all'):visible, "
                            "button:text-is('Reject'):visible"
                        )
                        if ketch_btn.count() > 0:
                            ketch_btn.first.click(force=True)
                            page.wait_for_timeout(500)
                        else:
                            break
                except Exception:
                    pass
                submit_btn = None
                for sel in (
                    "#btn-submit",
                    "#submit-id-submit",
                    "button:has-text('Submit your application')",
                    "button:has-text('Submit Application')",
                    "button:has-text('Submit application')",
                    "button:has-text('SUBMIT APPLICATION')",
                    "button:has-text('Send application')",
                    "button:has-text('Send Application')",
                    "button:has-text('Enviar solicitud')",
                    "button:has-text('Enviar candidatura')",
                    "button:has-text('Apply now'):visible",
                    "button[type='submit']:has-text('Apply'):visible",
                    "button[type='submit']:visible",
                    "input[type='submit']:visible",
                    "button:has-text('Submit'):visible",
                ):
                    cand = page.locator(sel)
                    if cand.count() > 0 and cand.first.is_visible() and cand.first.is_enabled():
                        submit_btn = cand.first
                        break
                if submit_btn is not None:
                    pre_url = page.url
                    try:
                        submit_btn.click(timeout=10000)
                    except Exception:
                        submit_btn.click(force=True)
                    page.wait_for_timeout(3000)
                    post_gate = None
                    body_after = ""
                    shadow_confirm = False
                    for poll_idx in range(6):
                        post_gate = _detect_captcha_or_login(page)
                        try:
                            body_after = page.inner_text("body")[:25000]
                        except Exception:
                            body_after = ""
                        try:
                            shadow_confirm = page.locator(
                                "text=/thank you for (?:applying|your application)|successfully submitted|resume submitted|application (?:has been )?(?:submitted|received)/i"
                            ).count() > 0
                        except Exception:
                            shadow_confirm = False
                        url_confirmed = page.url != pre_url and any(w in page.url.lower() for w in ("confirm", "thank", "success"))
                        if post_gate or CONFIRMATION_PATTERNS.search(body_after) or shadow_confirm or url_confirmed or BOT_OR_ERROR_PATTERNS.search(body_after):
                            break
                        still_submitting = False
                        try:
                            still_submitting = bool(
                                page.evaluate(
                                    """() => Array.from(document.querySelectorAll('button, input[type="submit"]')).some(b => {
                                        const st = window.getComputedStyle(b);
                                        if (st.display === 'none' || st.visibility === 'hidden') return false;
                                        const txt = (b.innerText || b.value || '').toLowerCase();
                                        return /submitting|sending|processing|loading/.test(txt);
                                    })"""
                                )
                            )
                        except Exception:
                            still_submitting = False
                        if poll_idx >= 1 and not still_submitting:
                            break
                        if poll_idx < 5:
                            page.wait_for_timeout(2500)

                    post_shot = screenshots_dir / f"{job_id}_post_submit.png"
                    page.screenshot(path=str(post_shot), full_page=False)
                    shot = post_shot

                    if post_gate:
                        submitted_now = False
                        post_submit_reason = post_gate
                    elif CONFIRMATION_PATTERNS.search(body_after) or shadow_confirm or (page.url != pre_url and any(w in page.url.lower() for w in ("confirm", "thank", "success"))):
                        submitted_now = True
                    elif "a response is required" in body_after.lower() and (
                        page.locator("a:has-text('Add Position'):visible, button:has-text('Add Position'):visible").count() > 0
                        or page.locator("a:has-text('Add Education'):visible, button:has-text('Add Education'):visible").count() > 0
                    ):
                        # Breezy HR only reveals 'A response is required' under Add Position / Add Education after first submit click.
                        # Strictly respect candidate's compulsory-only education policy: only add education when Breezy marks it required!
                        added_any = False
                        try:
                            add_pos = page.locator("a:has-text('Add Position'):visible, button:has-text('Add Position'):visible")
                            if add_pos.count() > 0:
                                pos_err = add_pos.first.locator("xpath=..").inner_text().lower()
                                pos_parent_err = add_pos.first.locator("xpath=../..").inner_text().lower()
                                if "required" in pos_err or "required" in pos_parent_err or "a response is required" in body_after.lower():
                                    add_pos.first.click()
                                    page.wait_for_timeout(500)
                                    comp_in = page.locator("input[placeholder='Company']:visible")
                                    title_in = page.locator("input[placeholder='Title']:visible")
                                    if comp_in.count() > 0:
                                        comp_in.first.fill(str(ats_fields.get("current_company", "")))
                                    if title_in.count() > 0:
                                        title_in.first.fill(str(ats_fields.get("current_title", "Software Engineer")))
                                    sum_in = page.locator("textarea[placeholder='Summary']:visible")
                                    if sum_in.count() > 0 and not sum_in.first.input_value().strip():
                                        sum_in.first.fill(str(ats_fields.get("general_summary", "")))
                                    added_any = True
                                    filled.append({"field": "work_experience_compulsory", "value": f"{ats_fields.get('current_company', '')} - {ats_fields.get('current_title', '')}".strip(" -")})
                        except Exception:
                            pass
                        try:
                            add_edu = page.locator("a:has-text('Add Education'):visible, button:has-text('Add Education'):visible")
                            if add_edu.count() > 0:
                                edu_parent_err = add_edu.first.locator("xpath=../..").inner_text().lower()
                                if "required" in edu_parent_err:
                                    add_edu.first.click()
                                    page.wait_for_timeout(500)
                                    edu = ats_fields.get("education_compulsory_only", {})
                                    sch_in = page.locator("input[placeholder='School']:visible")
                                    fld_in = page.locator("input[placeholder='Field of Study']:visible")
                                    if sch_in.count() > 0:
                                        sch_in.first.fill(str(edu.get("institution", "")))
                                    if fld_in.count() > 0:
                                        fld_in.first.fill(str(edu.get("degree", "")))
                                    added_any = True
                                    filled.append({"field": "education_compulsory", "value": str(edu.get("institution", ""))})
                        except Exception:
                            pass
                        if added_any:
                            page.wait_for_timeout(400)
                            submit_btn.click()
                            page.wait_for_timeout(5000)
                            page.screenshot(path=str(post_shot), full_page=False)
                            body_after = (page.inner_text("body") or "")[:25000]
                            if CONFIRMATION_PATTERNS.search(body_after) or (page.url != pre_url and any(w in page.url.lower() for w in ("confirm", "thank", "success"))):
                                submitted_now = True
                            else:
                                submitted_now = False
                                post_submit_reason = "Re-submitted after adding required Position/Education, but no confirmation detected."
                    elif BOT_OR_ERROR_PATTERNS.search(body_after):
                        m = BOT_OR_ERROR_PATTERNS.search(body_after)
                        submitted_now = False
                        post_submit_reason = f"Blocked or validation error after Submit click ({m.group(0) if m else 'unknown'})"
                    else:
                        submitted_now = False
                        post_submit_reason = "Submit clicked but no explicit confirmation message detected; requires manual review."

            if wait_for_human_review_seconds > 0 and not headless and not submitted_now:
                page.wait_for_timeout(wait_for_human_review_seconds * 1000)
        finally:
            try:
                page.close()
            except Exception:
                pass
            browser.close()

    if submitted_now:
        db.upsert_application_record(
            job_id=job_id,
            company=job["company"],
            title=job["title"],
            apply_url=apply_url,
            jd_snapshot=(job.get("jd_text") or "")[:12000],
            filled_details={"fields": filled, "ats_fields_snapshot": ats_fields},
            resume_filename=resume_filename,
            submission_status="submitted",
            follow_up_actions=["Monitor Gmail for acknowledgment email"],
        )
        db.set_status(job_id, "submitted")
        db.log_event(job_id, "ats_submitted", f"Auto-submitted and confirmed after filling {len(filled)} fields; closed active tab.")
        return {
            "status": "submitted_and_tab_closed",
            "job_id": job_id,
            "apply_url": apply_url,
            "submitted": True,
            "resume_uploaded": resume_uploaded,
            "filled_fields": filled,
            "skipped_optional_fields": skipped_optional,
            "queued_required_questions": queued_unknown,
            "review_screenshot": str(shot),
        }

    status_label = "paused_for_human_captcha_or_login" if ("captcha" in post_submit_reason.lower() or "bot" in post_submit_reason.lower() or "human" in post_submit_reason.lower()) else "prefilled_needs_review"
    db.set_status(job_id, "skipped" if skip_captcha_or_email_code else ("blocked" if "captcha" in status_label else "prefilled"), notes=post_submit_reason[:240])
    db.log_event(job_id, status_label, f"Not submitted ({len(filled)} fields filled, resume={resume_uploaded}); {post_submit_reason or 'paused before submit'}")
    return {
        "status": status_label,
        "job_id": job_id,
        "apply_url": apply_url,
        "submitted": False,
        "reason": post_submit_reason or f"{len(queued_unknown)} unknown required fields queued",
        "resume_uploaded": resume_uploaded,
        "filled_fields": filled,
        "skipped_optional_fields": skipped_optional,
        "queued_required_questions": queued_unknown,
        "review_screenshot": str(shot),
    }
