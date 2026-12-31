"""Hard candidate policy gates + weighted JD compatibility scoring (Section 11)."""

from __future__ import annotations

import re
from typing import Any

from job_automation.compensation import recommend_compensation
from job_automation.kb_bridge import CandidateKB

ONSITE_OR_HYBRID_PATTERNS = [
    re.compile(r"\bon[- ]?site\s+only\b|\bin[- ]?office\s+only\b|\bmust\s+work\s+in\s+(?:our\s+)?office\b|\bin[- ]office\b", re.IGNORECASE),
    re.compile(r"\bhybrid\b(?:\s*\(|:\s*|\s+role|\s+position|\s+work|\s+schedule|\s+in\s+)", re.IGNORECASE),
    re.compile(r"\b\d+\s+days?\s+(?:a|per)\s+week\s+in\s+(?:the\s+)?office\b", re.IGNORECASE),
]

REMOTE_POSITIVE_PATTERNS = [
    re.compile(r"\bremote\b|\bwork\s+from\s+home\b|\bwfh\b|\bdistributed\s+team\b|\banywhere\b|\bhome\s+based\b|\bworldwide\b", re.IGNORECASE),
]

NON_INDIA_LOCATION_COUNTRIES = re.compile(
    r"(?:\bu\.s\.a?\.|\b(?:united\s+states|usa|\bus\b|united\s+kingdom|\buk\b|canada|germany|france|poland|israel|spain|italy|"
    r"netherlands|ireland|sweden|switzerland|austria|belgium|portugal|australia|new\s+zealand|brazil|mexico|"
    r"argentina|colombia|japan|korea|south\s+korea|singapore|middle\s+east|saudi\s+arabia|dammam|riyadh|belgrade|serbia|"
    r"finland|bulgaria|bucharest|romania|greece|estonia|latvia|lithuania|czech|hungary|croatia|slovakia|ukraine|ottawa|dubai|uae|remoto|european\s+union|west\s+coast|east\s+coast|"
    r"europe|emea|\beu\b|latam|amer|americas|north\s+america|latin\s+america|south\s+america|san\s+francisco|"
    r"new\s+york|london|berlin|paris|toronto|austin|seattle|boston|mountain\s+view|palo\s+alto|san\s+mateo)\b)",
    re.IGNORECASE,
)

NON_JOB_NOISE_PATTERNS = re.compile(
    r"\b(?:thank\s+you\s+for\s+applying|we['’]ve\s+received\s+your\s+application|more\s+.*jobs\s+for\s+you|"
    r"job\s+alert|sales\s+executive|partner\s+manager|product\s+manager|program\s+manager|account\s+executive|"
    r"public\s+sector|security\s+clearance|ts/sci)\b",
    re.IGNORECASE,
)

NON_INDIA_RESTRICTION_PATTERNS = [
    re.compile(r"\b(?:us|u\.s\.|uk|eu|canada|germany|australia)\s+only\b|\bunited\s+states\s+only\b|\bremote\s*\(\s*(?:us|u\.s\.|uk|eu|canada|emea|americas)\s*\)|\bremote\s*[-–—,]\s*(?:u\.s\.|(?:us|uk|eu|canada)\b)", re.IGNORECASE),
    re.compile(r"\bmust\s+be\s+(?:located|authorized\s+to\s+work)\s+in\s+the\s+(?:us|united\s+states|uk|united\s+kingdom|eu|europe|canada)\b", re.IGNORECASE),
    re.compile(r"\b(?:us|eu|uk|emea|americas|latam|north\s+america)\s+remote\s+only\b", re.IGNORECASE),
    re.compile(r"\bsecurity\s+clearance\b|\bus\s+citizenship\s+required\b|\bitar\b", re.IGNORECASE),
]

INDIA_ELIGIBLE_PATTERNS = [
    re.compile(r"\bindia\b|\bapac\b|\bworldwide\b|\bglobal\b|\banywhere\b|\bremote\s*\(\s*global\s*\)|\bist\b", re.IGNORECASE),
]

ROLE_FIT_TERMS = [
    "ai", "llm", "agent", "langgraph", "langchain", "mcp", "rag", "fastapi", "python",
    "backend", "platform", "infrastructure", "bedrock", "gemini", "openai", "claude",
    "litellm", "opentelemetry", "postgresql", "oracle", "redis", "celery", "spring boot",
    "java", "docker", "aws", "gcp", "ocr", "vlm", "evaluation", "forward deployed",
]


SENIOR_OVERQUALIFIED_TITLE_PATTERNS = re.compile(
    r"\b(?:senior|sr\.?|staff|principal|lead|tech\s+lead|team\s+lead|architect|director|vp|vice\s+president|head\s+of|manager|distinguished|fellow|ic4|ic5|ic6|l5|l6|sde\s*[- ]?(?:iii|3))\b",
    re.IGNORECASE,
)

# Strict preferred-role alignment policy (confirmed by candidate 2026-12-16)
PREFERRED_ROLE_TITLE_PATTERNS = re.compile(
    r"\b(?:"
    r"ai\s*(?:/\s*ml\s*)?(?:systems?\s+|software\s+|platform\s+|infrastructure\s+|automation\s+|product\s+|applied\s+|application\s+|agent(?:ic)?\s+|inference\s+|research\s+|harness\s+)?(?:engineer|developer)|"
    r"artificial\s+intelligence\s+(?:engineer|developer)|"
    r"applied\s+ai|ai\s+agent|llm\s+(?:engineer|developer)|gen(?:erative)?\s*ai\s+(?:engineer|developer)|"
    r"(?:ml|machine\s+learning|mlops)\s+(?:engineer|developer|scientist)|"
    r"back[- ]?end\s+(?:software\s+)?(?:engineer|developer)|"
    r"back[- ]?end\s+(?:python|django|fastapi|node(?:\.?js)?|java|go(?:lang)?)\b|"
    r"python\s+(?:backend\s+|software\s+|ai\s+|api\s+)?(?:engineer|developer)|"
    r"(?:golang|go|java|node(?:\.?js)?|typescript)\s+(?:backend\s+|software\s+)?(?:engineer|developer)|"
    r"full[- ]?stack\s+(?:software\s+|web\s+)?(?:engineer|developer)|"
    r"software\s+(?:development\s+)?(?:engineer|developer)|"
    r"sde(?:\s*[- ]?(?:i|ii|1|2))?(?:\s*[-–—/]\s*(?:backend|back[- ]?end|full[- ]?stack|ai|ml|platform|systems|software))?|"
    r"back[- ]?end\s*[-–—]\s*sde(?:\s*[- ]?(?:i|ii|1|2))?|"
    r"(?:distributed\s+|cloud\s+|ai\s+|backend\s+|software\s+|platform\s+)?systems?\s+engineer|"
    r"(?:platform|ai\s+infrastructure|founding|product|api|forward\s+deployed)\s+engineer"
    r")\b",
    re.IGNORECASE,
)

EXCLUDED_ROLE_TITLE_PATTERNS = re.compile(
    r"\b(?:"
    r"shopify|wordpress|drupal|magento|webflow|wix|bubble|no[- ]?code|seo\b|"
    r"php\b|laravel|symfony|codeigniter|cakephp|vb\.?net|cobol|abap|"
    r"power\s*bi|tableau|looker|data\s+analyst|bi\s+(?:analyst|developer)|business\s+(?:intelligence|analyst)|reporting\s+analyst|"
    r"sql\s*/\s*etl|etl\s+developer|pl\s*/\s*sql|oracle\s+forms|db2\b|dba\b|database\s+admin|"
    r"qa\b|quality\s+assurance|tester|test\s+engineer|sdet|manual\s+testing|"
    r"technical\s+support|support\s+(?:representative|engineer|specialist)|help\s*desk|it\s+support|sysadmin|system\s+admin|network\s+(?:engineer|admin)|"
    r"guidewire|workday|servicenow|sap\b|salesforce|icims|mulesoft|dynamics\s*365|sharepoint|"
    r"front[- ]?end|ui\s+developer|css\b|tailwind|vue\.?js|angular\b|react\s+native|ios\b|android\b|flutter\b|mobile\s+(?:app\s+)?(?:developer|engineer)|"
    r"spacecraft|satellite|aerospace|avionics|mechanical|electrical|hardware|embedded|firmware|pcb|fpga|oil\s*(?:&|and)\s*gas|artificial\s+lift|civil|bim\b|"
    r"security\s+engineer|secops|devsecops|soc\s+analyst|cybersecurity|pentest|information\s+security|"
    r"devops\s+engineer|site\s+reliability|sre\b|solutions\s+engineer|integration\s+developer|"
    r"(?:german|french|spanish|dutch|italian|polish|portuguese|japanese|korean|mandarin|arabic)[- ]speaking|"
    r"intern\b|interns\b|internship|trainee|apprentice|fresher"
    r")\b",
    re.IGNORECASE,
)

# Off-stack primary-language titles/JDs outside candidate's core stack
OFF_STACK_TITLE_PATTERNS = re.compile(
    r"\b(?:ruby\s+on\s+rails|rails\s+developer|\.net\s+developer|c#\s*/?\s*\.net|asp\.net|elixir|erlang|perl|scala\s+only)\b",
    re.IGNORECASE,
)

CORE_STACK_SIGNALS = (
    "python", "fastapi", "django", "flask", "langgraph", "langchain", "llm", "rag", "agent",
    "openai", "anthropic", "claude", "gemini", "bedrock", "pytorch", "machine learning",
    "java", "spring boot", "typescript", "javascript", "node.js", "nodejs", "react", "next.js",
    "golang", "postgresql", "postgres", "redis", "docker", "aws", "gcp", "rest api", "microservice",
    "distributed system", "sql",
)

MIN_COMPATIBILITY_SCORE = 55.0


def evaluate_target_role_policy(
    *,
    title: str,
    jd_text: str,
    min_stack_hits: int = 2,
) -> tuple[bool, list[str]]:
    """Enforce strict alignment with candidate's preferred roles:
    Backend Engineer, AI Engineer, AI Systems Engineer, ML Engineer,
    Software/Cloud Systems Engineer, Full Stack Developer/Engineer, Software Engineer."""
    reasons: list[str] = []
    t = (title or "").strip()
    t_low = t.lower()
    jd_low = (jd_text or "").lower()

    # 1. Hard-block explicitly excluded non-target titles (allow Full Stack even if mentions React/Vue/Frontend)
    m_excl = EXCLUDED_ROLE_TITLE_PATTERNS.search(t)
    if m_excl:
        hit = m_excl.group(0).lower()
        # Allow "Full Stack Developer (React/Next.js)" — only block pure Frontend/Vue/Angular when NOT full stack / AI / backend
        is_fullstack_or_ai_be = bool(re.search(r"\b(?:full[- ]?stack|back[- ]?end|ai\b|ml\b|llm|python)\b", t_low))
        if not (is_fullstack_or_ai_be and hit in ("vue.js", "angular", "tailwind", "css", "front-end", "frontend")):
            reasons.append(
                f"Blocked (role gate): title '{t}' matches excluded non-target category '{m_excl.group(0)}'. "
                "Target strictly AI/ML/LLM, Backend, Software/AI Systems, or Full Stack roles."
            )
            return False, reasons

    # 2. Hard-block off-stack primary language titles (PHP/Laravel/Shopify already caught above; also block RoR/.NET-only)
    m_off = OFF_STACK_TITLE_PATTERNS.search(t)
    if m_off:
        reasons.append(
            f"Blocked (stack gate): title '{t}' requires primary stack '{m_off.group(0)}' outside candidate's core Python/AI/Java/TS/Node/Go stack."
        )
        return False, reasons

    # 3. Title MUST explicitly match one of the preferred engineering role families
    if not PREFERRED_ROLE_TITLE_PATTERNS.search(t):
        reasons.append(
            f"Blocked (role gate): title '{t}' does not match preferred target roles "
            "(AI/ML/LLM Engineer, AI Systems Engineer, Backend Engineer, Software/Systems Engineer, Full Stack Developer)."
        )
        return False, reasons

    # 4. If title is generic "Systems Engineer", verify it's software/AI/cloud systems (not IT helpdesk/hardware/aerospace)
    if re.search(r"\bsystems?\s+engineer\b", t_low) and not re.search(r"\b(?:ai|software|distributed|backend|cloud|platform|ml)\b", t_low):
        if any(bad in jd_low for bad in ("spacecraft", "satellite", "avionics", "mechanical", "office 365", "microsoft 365", "helpdesk", "active directory", "desktop support")):
            reasons.append(
                f"Blocked (role gate): '{t}' JD is hardware/aerospace/IT-helpdesk rather than software/AI systems engineering."
            )
            return False, reasons

    # 5. If JD text is substantial (>120 chars), require at least min_stack_hits core stack overlaps so off-stack Ruby/C#/PHP roles don't slip under generic "Software Engineer"
    if min_stack_hits > 0 and len(jd_low) > 120:
        stack_hits = sum(1 for s in CORE_STACK_SIGNALS if s in jd_low)
        if stack_hits < min_stack_hits:
            reasons.append(
                f"Blocked (stack gate): JD has only {stack_hits} overlap(s) with candidate's core Python/AI/Java/TS/Node/Go/Cloud stack."
            )
            return False, reasons

    return True, reasons

HIGH_YOE_JD_PATTERN = re.compile(
    r"(?:(?:minimum|at\s+least|requires?|with)\s+)?(\d{1,2})\s*(?:\+|to|-|–)?\s*(?:\d{1,2})?\s*years?(?:\s+of)?(?:\s+[()a-z0-9/+&-]+){0,6}\s+(?:experience|software|backend|engineering|development|python)",
    re.IGNORECASE,
)

HIGH_YOE_TITLE_PATTERN = re.compile(
    r"\b(\d{1,2})\s*(?:\+|to|-|–)\s*(?:\d{1,2})?\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)


def evaluate_yoe_policy(
    *,
    title: str,
    jd_text: str,
    max_min_years: int = 4,
    block_senior_titles: bool = True,
) -> tuple[bool, list[str]]:
    """Enforce candidate's YoE window (~2.5 YoE -> target 0-4 YoE IC roles, no Senior/Staff/Lead/5+ YoE)."""
    reasons: list[str] = []
    if block_senior_titles:
        m_title = SENIOR_OVERQUALIFIED_TITLE_PATTERNS.search(title or "")
        if m_title:
            reasons.append(
                f"Blocked (YoE gate): title '{title}' signals '{m_title.group(0)}' seniority above candidate's ~2.5 YoE mid-level IC profile."
            )
            return False, reasons
        m_tyoe = HIGH_YOE_TITLE_PATTERN.search(title or "")
        if m_tyoe:
            yrs_t = int(m_tyoe.group(1))
            if max_min_years < yrs_t <= 15:
                reasons.append(
                    f"Blocked (YoE gate): title '{title}' requires {yrs_t}+ years ('{m_tyoe.group(0).strip()}'), exceeding candidate's ~2.5 YoE window (max {max_min_years} YoE)."
                )
                return False, reasons

    # Inspect explicit minimum years of experience in JD (ignore company-age phrases like "20 years of experience serving clients")
    for m in HIGH_YOE_JD_PATTERN.finditer(jd_text or ""):
        yrs = int(m.group(1))
        ctx_start = max(0, m.start() - 40)
        ctx = (jd_text[ctx_start : m.end() + 20] or "").lower()
        if any(org_w in ctx for org_w in ("our company", "we have", "over ", "for more than", "combined", "founded", "legacy", "industry experience")):
            continue
        if max_min_years < yrs <= 15:
            reasons.append(
                f"Blocked (YoE gate): JD requires {yrs}+ years ('{m.group(0).strip()}'), exceeding candidate's ~2.5 YoE window (max {max_min_years} YoE)."
            )
            return False, reasons
    # Also check standalone experience range badges like PyjamaHR's "5 - 13 years" or "6 - 10 years" in the top header
    for m_rng in HIGH_YOE_TITLE_PATTERN.finditer((jd_text or "")[:600]):
        yrs_r = int(m_rng.group(1))
        if max_min_years < yrs_r <= 15:
            reasons.append(
                f"Blocked (YoE gate): header badge requires {yrs_r}+ years ('{m_rng.group(0).strip()}'), exceeding candidate's ~2.5 YoE window (max {max_min_years} YoE)."
            )
            return False, reasons
    return True, reasons


def evaluate_remote_and_geo_policy(
    *,
    title: str,
    location: str,
    remote_type: str,
    jd_text: str,
) -> tuple[bool, str, list[str]]:
    """Enforce candidate's strict policy: Remote-only (no hybrid/onsite) & able to hire from home country."""
    reasons: list[str] = []
    combined_loc = f"{location} {remote_type}".strip()
    full_text = f"{title}\n{location}\n{remote_type}\n{jd_text}"

    # 1. Explicit hybrid or onsite rejection
    if any(w in combined_loc.lower() for w in ("hybrid", "on-site", "onsite", "in-office")):
        reasons.append(f"Blocked: non-remote work mode detected in location ('{combined_loc}'). Candidate requires strict remote-only.")
        return False, "non_remote", reasons

    for pat in ONSITE_OR_HYBRID_PATTERNS:
        m = pat.search(jd_text)
        if m and "fully remote" not in jd_text.lower() and "remote-first" not in jd_text.lower():
            reasons.append(f"Blocked: onsite/hybrid requirement detected ('{m.group(0)}'). Candidate requires strict remote-only.")
            return False, "non_remote", reasons

    is_remote = (
        remote_type.lower() in {"remote", "global_remote", "india_remote"}
        or any(p.search(combined_loc) for p in REMOTE_POSITIVE_PATTERNS)
        or any(p.search(title) for p in REMOTE_POSITIVE_PATTERNS)
        or bool(re.search(r"\b(?:100%|fully|completely)\s+remote\b|\bremote[- ]first\b", jd_text, re.IGNORECASE))
    )
    if not is_remote:
        reasons.append(f"Blocked: no remote signal found for location '{location or 'unspecified'}'. Candidate requires strict remote-only.")
        return False, "unspecified_non_remote", reasons

    # 2. Check non-India geographic restriction (e.g. US-only, Remote UK/Canada/Poland/Israel/Belgrade/Saudi Arabia)
    india_or_global = any(p.search(combined_loc) for p in INDIA_ELIGIBLE_PATTERNS) or bool(
        re.search(r"\bhir(?:e|ing)\s+(?:in\s+|from\s+)?(?:india|globally|worldwide|anywhere)\b", jd_text, re.IGNORECASE)
    )
    if not india_or_global and NON_INDIA_LOCATION_COUNTRIES.search(f"{combined_loc} {title}"):
        reasons.append(f"Blocked: location/title ('{location} / {title}') excludes remote hiring from India.")
        return False, "remote_geo_restricted", reasons

    for pat in NON_INDIA_RESTRICTION_PATTERNS:
        m = pat.search(full_text)
        if m and not india_or_global:
            reasons.append(f"Blocked: geographic restriction ('{m.group(0)}') excludes remote hiring from India.")
            return False, "remote_geo_restricted", reasons

    classified = "india_remote" if "india" in combined_loc.lower() else ("global_remote" if india_or_global else "remote_verify_india")
    if classified == "remote_verify_india":
        reasons.append("Caution: listing states Remote without explicit India/Worldwide confirmation — verify India hiring eligibility before applying.")
    return True, classified, reasons


def evaluate_job(
    kb: CandidateKB,
    job: dict[str, Any],
    *,
    min_score: float = MIN_COMPATIBILITY_SCORE,
    min_stack_hits: int = 2,
) -> dict[str, Any]:
    """Run Steps 1-5 of Section 11: policy gates, KB evidence match, compatibility score, dynamic comp."""
    gate = kb.gate_status()
    policy_reasons: list[str] = []
    policy_eligible = True

    if not gate["live_submission_allowed"]:
        policy_eligible = False
        policy_reasons.append("Qualification gate is locked in candidate-intelligence/profile/qualification-gate.yaml.")

    # Block non-job email notifications / non-engineering noise
    job_title = job.get("title", "")
    job_apply_url = job.get("apply_url") or job.get("url") or ""
    if NON_JOB_NOISE_PATTERNS.search(job_title) or "mail.google.com" in job_apply_url or job_apply_url.endswith(".png") or "in.indeed.com/jobs?" in job_apply_url or "glassdoor.co" in job_apply_url or "wellfound.com/jobs?from=email" in job_apply_url:
        policy_eligible = False
        policy_reasons.append("Blocked: non-engineering or non-application digest/notification entry.")

    remote_ok, remote_class, remote_reasons = evaluate_remote_and_geo_policy(
        title=job.get("title", ""),
        location=job.get("location", ""),
        remote_type=job.get("remote_type", ""),
        jd_text=job.get("jd_text", ""),
    )
    policy_reasons.extend(remote_reasons)
    if not remote_ok:
        policy_eligible = False

    yoe_ok, yoe_reasons = evaluate_yoe_policy(
        title=job.get("title", ""),
        jd_text=job.get("jd_text", ""),
    )
    policy_reasons.extend(yoe_reasons)
    if not yoe_ok:
        policy_eligible = False

    role_ok, role_reasons = evaluate_target_role_policy(
        title=job.get("title", ""),
        jd_text=job.get("jd_text", ""),
        min_stack_hits=min_stack_hits,
    )
    policy_reasons.extend(role_reasons)
    if not role_ok:
        policy_eligible = False

    # KB FTS5 matching
    full_jd = f"{job.get('title', '')}\n{job.get('company', '')}\n{job.get('location', '')}\n{job.get('jd_text', '')}"
    kb_match = kb.match_jd(full_jd)
    role_slug = kb_match["recommended_role_profile"]
    matched_skills = kb_match["matched_verified_skills"]
    gaps = kb_match["potential_gaps_or_stretch_areas"]

    # Compute transparent 0-100 compatibility score
    jd_low = full_jd.lower()
    term_hits = sum(1 for t in ROLE_FIT_TERMS if re.search(r"(?<![a-z0-9])" + re.escape(t) + r"(?![a-z0-9])", jd_low))
    title_low = (job.get("title", "")).lower()
    title_alignment = 25.0 if any(
        k in title_low
        for k in (
            "ai", "llm", "agent", "ml", "mlops", "machine learning", "python", "backend", "back-end",
            "systems engineer", "system engineer", "full stack", "full-stack", "fullstack",
            "software engineer", "software development engineer", "software developer",
            "platform", "forward deployed", "founding engineer", "product engineer", "api engineer", "gen",
        )
    ) else 8.0

    skill_score = min(45.0, len(matched_skills) * 6.5 + term_hits * 1.8)
    evidence_score = min(20.0, len(kb_match["top_projects"]) * 2.5 + len(kb_match["top_verified_achievements"]) * 1.2)
    remote_bonus = 10.0 if remote_class in ("india_remote", "global_remote") else (5.0 if remote_ok else 0.0)

    gap_penalty = 0.0
    for g in gaps:
        if "5+ years" in g:
            gap_penalty += 14.0
        elif "CUDA" in g or "Fine-tuning" in g:
            gap_penalty += 8.0
        else:
            gap_penalty += 4.0

    # Extra penalty for clear mismatch roles (e.g. pure frontend / mobile / sales / staff-principal)
    if any(w in title_low for w in ("staff ", "principal ", "director", "vp ", "head of", "ios ", "android ", "sales ", "marketing")):
        gap_penalty += 18.0
        if "Seniority/domain title mismatch" not in gaps:
            gaps.append("Seniority/domain title stretch or mismatch relative to ~2.5 YoE Mid-Level IC profile")

    raw_score = max(0.0, min(100.0, title_alignment + skill_score + evidence_score + remote_bonus - gap_penalty))

    if raw_score < min_score:
        policy_eligible = False
        policy_reasons.append(
            f"Blocked (fit gate): compatibility score {round(raw_score, 1)} is below the strict {min_score} threshold for target roles."
        )

    # Dynamic compensation check
    comp_rec = recommend_compensation(
        role_slug=role_slug,
        location=job.get("location", ""),
        salary_raw=job.get("salary_raw", ""),
        jd_text=job.get("jd_text", ""),
        compatibility_score=raw_score,
        comp_prefs=kb.compensation_preferences(),
    )
    if not comp_rec.get("meets_floor", True):
        policy_eligible = False
        policy_reasons.append(comp_rec["rationale"])

    return {
        "compatibility_score": round(raw_score, 1),
        "recommended_role_profile": role_slug,
        "policy_eligible": policy_eligible,
        "remote_type": remote_class,
        "policy_reasons": policy_reasons,
        "comp_recommendation": comp_rec,
        "match_report": {
            "matched_verified_skills": matched_skills,
            "potential_gaps": gaps,
            "top_projects": kb_match["top_projects"],
            "top_verified_achievements": kb_match["top_verified_achievements"],
            "supporting_claims": kb_match["supporting_claims"],
            "recommended_interview_stories": kb_match["recommended_interview_stories"],
        },
    }
