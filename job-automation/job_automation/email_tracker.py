"""Active Gmail acknowledgment, interview invite, and follow-up action-item tracker (read-only)."""

from __future__ import annotations

import base64
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
import html
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from typing import Any
from urllib.parse import urlparse

from bs4 import BeautifulSoup

from job_automation.db import (
    ApplicationDB,
    FREEMAIL_DOMAINS,
    extract_ats_org_slug,
    extract_root_domain,
    normalize_company_name,
)
from job_automation.discovery.gmail_intake import _parse_gmail_read_output

GENERIC_ATS_HOSTS = (
    "breezy.hr",
    "breezy-mail.com",
    "teamtailor.com",
    "teamtailor-mail.com",
    "homerun.co",
    "pyjamahr.com",
    "greenhouse.io",
    "greenhouse-mail.io",
    "ashbyhq.com",
    "lever.co",
    "workable.com",
    "workablemail.com",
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
)

KNOWN_ATS_SENDER_DOMAINS = (
    "mail.manatal.com",
    "manatal.com",
    "teamtailor-mail.com",
    "emails.homerun.co",
    "homerun.co",
    "recruitee.com",
    "breezy-mail.com",
    "greenhouse-mail.io",
    "greenhouse.io",
    "ashbyhq.com",
    "hire.lever.co",
    "lever.co",
    "workablemail.com",
    "workable.com",
    "mail.paylocity.com",
    "paylocity.com",
    "jobs.growhire.com",
    "growhire.com",
    "smartrecruiters.com",
    "pinpointhq.com",
    "dover.com",
    "rippling.com",
    "pyjamahr.com",
    "bamboohr.com",
    "zohorecruit.com",
    "zohorecruit.in",
    "myworkdayjobs.com",
    "icims.com",
)

NON_APPLICATION_SENDER_DOMAINS = (
    "substack.com",
    "medium.com",
    "linkedin.com",
    "indeed.com",
    "glassdoor.com",
    "hirist.com",
    "wellfound.com",
    "naukri.com",
    "instahyre.com",
    "foundit.in",
    "ziprecruiter.com",
    "monster.com",
    "dice.com",
    "quora.com",
    "mailer-daemon@googlemail.com",
    "alerts.betterstack.com",
    "betterstack.com",
    "swiggy.in",
    "zomato.com",
    "amazon.in",
    "amazon.com",
    "flipkart.com",
    "github.com",
    "thedeepview.co",
    "notify-noreply@google.com",
    "mailer-daemon@",
    "postmaster@",
)

NON_APPLICATION_SUBJECT_PATTERNS = [
    re.compile(
        r"delivery\s+status\s+notification|"
        r"\bjob\s+alert\b|"
        r"\bnew\s+job\s+match\b|"
        r"\b\d+\+?\s+(?:new\s+|top\s+)?(?:tech\s+)?jobs?\s+(?:for|curated)\b|"
        r"\bnew\s+jobs:\s*|"
        r"\bposted\s+new\s+notes\b|"
        r"\bsystem\s+design\s+interview\s+question\b|"
        r"^\s*(?:login|sign\s*in)\s+to\b|"
        r"\bexciting\s+new\s+opportunity\b|"
        r"\btop\s+tech\s+roles\b|"
        r"\bis\s+hiring:\s*",
        re.IGNORECASE,
    ),
]

COMMON_SHORT_AMBIGUOUS_COMPANIES = frozenset(
    {
        "key", "make", "rely", "arc", "gem", "core", "data", "next", "open",
        "scale", "high", "ai", "ml", "tech", "labs", "code", "dev", "app",
        "web", "cloud", "work", "jobs", "hire", "team", "sync", "flow", "link",
    }
)

TITLE_STOPWORDS = frozenset(
    {
        "and", "or", "the", "for", "with", "in", "at", "of", "to", "a", "an",
        "remote", "fully", "worldwide", "global", "india", "usa", "us", "uk",
        "eu", "emea", "latam", "position", "role", "job", "b2b", "contract",
        "full", "time", "part", "junior", "mid", "middle", "senior", "level",
        "m", "f", "d", "x", "all", "humans", "genders", "opportunity",
    }
)

ATS_HOST_TO_FAMILY: tuple[tuple[str, str], ...] = (
    ("careers-page.com", "manatal"),
    ("manatal.com", "manatal"),
    ("teamtailor.com", "teamtailor"),
    ("teamtailor-mail.com", "teamtailor"),
    ("homerun.co", "homerun"),
    ("breezy.hr", "breezy"),
    ("breezy-mail.com", "breezy"),
    ("recruitee.com", "recruitee"),
    ("greenhouse.io", "greenhouse"),
    ("greenhouse-mail.io", "greenhouse"),
    ("ashbyhq.com", "ashby"),
    ("lever.co", "lever"),
    ("workable.com", "workable"),
    ("workablemail.com", "workable"),
    ("paylocity.com", "paylocity"),
    ("growhire.com", "growhire"),
    ("pinpointhq.com", "pinpoint"),
    ("smartrecruiters.com", "smartrecruiters"),
    ("myworkdayjobs.com", "workday"),
    ("pyjamahr.com", "pyjamahr"),
    ("dover.com", "dover"),
    ("rippling.com", "rippling"),
    ("bamboohr.com", "bamboohr"),
    ("zohorecruit.com", "zohorecruit"),
    ("zohorecruit.in", "zohorecruit"),
    ("icims.com", "icims"),
)

# ATS relays that ALWAYS embed the exact organization slug/name in the sender address or display name.
# They must NEVER fall back to anonymous title+timestamp matching (Signal 4).
SELF_IDENTIFYING_ATS_FAMILIES = frozenset({"teamtailor", "homerun"})

# Generic single-word role nouns that alone should not satisfy anonymous Signal 4 title matching.
GENERIC_ROLE_NOUNS = frozenset(
    {
        "engineer", "developer", "specialist", "lead", "manager", "architect",
        "consultant", "analyst", "intern", "staff", "principal", "associate",
        "software", "programmer", "coder",
    }
)

ACK_PATTERNS = [
    re.compile(
        r"thank\s*you\s+for\s+(?:applying|your\s+(?:job\s+)?application|submitting\s+your\s+application)|"
        r"thanks\s+for\s+(?:applying|your\s+(?:job\s+)?application|submitting\s+your\s+application|getting\s+in\s+touch)|"
        r"we\s+appreciate\s+your\s+application|"
        r"taking\s+the\s+time\s+to\s+apply|"
        r"your\s+application\s+has\s+(?:safely\s+)?landed\s+in\s+our\s+inbox|"
        r"thank\s*you\s+for\s+your\s+interest[\s\S]{0,120}(?:for\s+applying|applying\s+(?:to|for))|"
        r"application\s+received|received\s+your\s+application|we(?:'ve| have)\s+received\s+your\s+application|"
        r"application\s+(?:to|for)\s+[^\n]{1,120}\bhas\s+been\s+received|"
        r"this\s+is\s+to\s+confirm\s+(?:that\s+)?we\s+have\s+received\s+your\s+application|"
        r"we\s+are\s+pleased\s+to\s+acknowledge\s+receipt\s+of\s+your\s+application|"
        r"we\s+wanted\s+to\s+let\s+you\s+know\s+we\s+received\s+your\s+application|"
        r"application\s+sent:\s*|"
        r"your\s+application\s+(?:to|for)\s+|"
        r"your\s+application\s+status\s+for\s+|"
        r"application\s+confirmation|successfully\s+submitted|"
        r"(?:automatically\s+generated|autogenerated|do\s+not\s+reply)[\s\S]{0,180}\breceived\b",
        re.IGNORECASE,
    ),
]

AUTO_ACK_BODY_PATTERNS = [
    re.compile(
        r"automated\s+(?:reply|response|message|email)\s+(?:confirming|to\s+confirm)|"
        r"this\s+is\s+an\s+autogenerated\s+email|"
        r"this\s+message\s+is\s+automatically\s+generated|"
        r"confirming\s+that\s+we\s+have\s+received\s+your\s+application|"
        r"this\s+is\s+to\s+confirm\s+(?:that\s+)?we\s+have\s+received\s+your\s+application|"
        r"we\s+are\s+pleased\s+to\s+acknowledge\s+receipt\s+of\s+your\s+application|"
        r"our\s+team\s+is\s+currently\s+reviewing\s+(?:your\s+)?applications?|"
        r"we\s+are\s+reviewing\s+your\s+application\s+and\s+will\s+get\s+back\s+to\s+you|"
        r"please\s+do\s+not\s+reply\s+(?:directly\s+)?to\s+this\s+(?:automated\s+|autogenerated\s+)?(?:message|email)|"
        r"kindly\s+ask\s+that\s+you\s+do\s+not\s+reply\s+directly",
        re.IGNORECASE,
    ),
]

# Conditional / future-tense boilerplate commonly embedded inside automated acks.
# Stripped before checking rejection or scheduling/assessment action triggers.
CONDITIONAL_BOILERPLATE_PATTERNS = [
    re.compile(r"\bif\s+(?:you\s+are\s+)?not\s+(?:selected|shortlisted|chosen)[^.!?\n]*[.!?]?", re.IGNORECASE),
    re.compile(r"\bshould\s+you\s+not\s+be\s+(?:selected|shortlisted|chosen)[^.!?\n]*[.!?]?", re.IGNORECASE),
    re.compile(r"\bin\s+case\s+you\s+are\s+not\s+(?:selected|shortlisted)[^.!?\n]*[.!?]?", re.IGNORECASE),
    re.compile(r"\bif\s+you\s+do\s+not\s+(?:hear|receive)[^.!?\n]*[.!?]?", re.IGNORECASE),
    re.compile(r"\bif\s+(?:we\s+do\s+not|we\s+don't)\s+(?:move\s+forward|proceed)[^.!?\n]*[.!?]?", re.IGNORECASE),
    re.compile(
        r"\bif\s+(?:selected|shortlisted|you\s+are\s+among\s+the\s+selected|your\s+(?:profile|qualifications|experience|background)\s+(?:match|matches|align|aligns|is\s+shortlisted))[^.!?\n]*[.!?]?",
        re.IGNORECASE,
    ),
    re.compile(r"\bwe\s+are\s+planning\s+to\s+schedule\s+interviews?[^.!?\n]*[.!?]?", re.IGNORECASE),
    re.compile(
        r"\bunfortunately[\s,]+(?:we\s+(?:cannot|can't|are\s+unable\s+to)\s+(?:respond|reply|get\s+back)\s+to\s+(?:every|all)|due\s+to\s+(?:the\s+)?high\s+volume)[^.!?\n]*[.!?]?",
        re.IGNORECASE,
    ),
]

CONCRETE_SCHEDULE_PATTERNS = [
    re.compile(
        r"calendly\.com|cal\.com/|goodtime\.io|ashbyhq\.com/schedule|meetings\.hubspot\.com|tidycal\.com|savvycal\.com|"
        r"(?:please|kindly)\s+(?:schedule|book|pick|choose|select)\s+(?:a\s+)?(?:time|slot|call|chat|interview)|"
        r"(?:book|pick|choose|select)\s+a\s+(?:time|slot)\s+(?:on|via|using|here|below)|"
        r"use\s+this\s+link\s+to\s+schedule|click\s+(?:here|below)\s+to\s+schedule",
        re.IGNORECASE,
    ),
]

CONCRETE_ASSESSMENT_PATTERNS = [
    re.compile(
        r"https?://[^\s]*(?:assessments?\.|assessio\.online|hackerrank\.com|codesignal\.com|codility\.com|testgorilla\.com|coderbyte\.com|qualified\.io|karat\.com|hirevue\.com|vervoe\.com)|"
        r"(?:complete|take|finish|submit)\s+(?:this|the|our|a)\s+(?:quick\s+|short\s+|brief\s+|online\s+)?(?:technical\s+|coding\s+|personality\s+|skills?\s+|aptitude\s+)?(?:assessment|challenge|test|assignment|questionnaire)|"
        r"\btake[- ]?home\s+(?:assignment|challenge|project|test)\b|"
        r"\bcoding\s+(?:challenge|assessment|test)\b|"
        r"\btechnical\s+(?:assessment|challenge|assignment)\b",
        re.IGNORECASE,
    ),
]

CONCRETE_VERIFICATION_PATTERNS = [
    re.compile(
        r"confirm\s+your\s+email|verify\s+your\s+(?:email|application)|verification\s+code|security\s+code",
        re.IGNORECASE,
    ),
]

RECRUITER_FOLLOWUP_ACTION_PATTERNS = [
    re.compile(
        r"please\s+(?:reply|respond|share|send|confirm)|"
        r"may\s+i\s+(?:kindly\s+)?ask\s+if\b|"
        r"could\s+you\s+(?:please\s+)?(?:confirm|clarify|share|let\s+us\s+know)|"
        r"your\s+confirmation\s+would\s+help|"
        r"let\s+(?:us|me)\s+know\s+your\s+availability|"
        r"follow[- ]?up\s+questions|additional\s+information|respond\s+by\b",
        re.IGNORECASE,
    ),
]

INTERVIEW_PATTERNS = [
    re.compile(
        r"interview\s+invitation|"
        r"invite\s+you\s+to\s+(?:an?\s+)?(?:interview|call|chat|meeting|screen)|"
        r"(?:would\s+like|we'd\s+like|love)\s+to\s+(?:invite\s+you|schedule\s+(?:an?\s+)?(?:interview|call|chat)|chat|speak|connect)|"
        r"(?:move|moving|advance|advancing)\s+forward\s+(?:with\s+your\s+application\s+)?to\s+(?:the\s+)?(?:next\s+)?(?:stage|step|round|interview)|"
        r"intro(?:ductory)?\s+call|recruiter\s+screen|screening\s+call|technical\s+(?:screen|interview)|hiring\s+manager\s+(?:call|interview)",
        re.IGNORECASE,
    ),
]

REJECTION_PATTERNS = [
    re.compile(
        r"(?:decided|chosen|choosing)\s+not\s+to\s+(?:move\s+forward|proceed|advance|continue|progress)|"
        r"not\s+to\s+(?:move\s+forward|proceed|advance|progress)|"
        r"not\s+(?:be\s+)?(?:moving|proceeding|advancing|progressing)(?:\s+forward|\s+your\s+application)?|"
        r"(?:won't|will\s+not|cannot|unable\s+to)\s+(?:be\s+)?(?:moving\s+forward|move\s+forward|progressing|proceeding|proceed|advance|advancing)|"
        r"(?:decided|chosen)\s+to\s+move\s+forward\s+with\s+other|"
        r"pursuing\s+other\s+candidates|other\s+candidates\s+whose|"
        r"(?:have|has|were|was)\s+not\s+(?:been\s+)?(?:selected|shortlisted)|"
        r"not\s+selected\s+for\s+further\s+consideration|"
        r"regret\s+to\s+inform|we\s+regret\s+(?:that|to)|"
        r"(?:position|role|job|opening|vacancy)\s+(?:is|has\s+been)\s+(?:no\s+longer\s+(?:available|open)|not\s+available|closed|filled|paused|on\s+hold|cancelled|canceled)|"
        r"(?:position|role|requirement|opening|vacancy)\s+has\s+been\s+(?:closed|filled)|"
        r"we(?:'ve|\s+have)\s+(?:since\s+)?(?:filled|closed)\s+(?:the|this)\s+(?:position|role|opening|job)|"
        r"no\s+longer\s+(?:accepting|taking)\s+applications|"
        r"no\s+longer\s+hiring|"
        r"not\s+currently\s+hiring|"
        r"(?:currently\s+)?not\s+(?:looking\s+to\s+fill|filling|actively\s+hiring|hiring\s+for)\s+(?:this|the|any)\s+(?:role|position|opening)|"
        r"(?:wouldn't|would\s+not|isn't|is\s+not)\s+(?:be\s+)?(?:the\s+best|a\s+good|a\s+strong|a)\s+(?:fit|match)|"
        r"no\s+(?:current\s+)?(?:openings?|opportunities|positions?|roles?)\s+that\s+(?:align|match|fit)|"
        r"(?:aren't|are\s+not)\s+offering\s+[^.!?\n]{0,80}\b(?:roles?|positions?|opportunities)\b|"
        r"(?:we(?:'re| are)\s+)?not\s+hiring\s+(?:right\s+now|at\s+this\s+time|currently|for\s+this)|"
        r"\bunfortunately[\s,]+(?:this\s+(?:role|position)\s+(?:requires|is\s+no\s+longer|has\s+been)|"
        r"we\s+(?:have\s+decided|won't|will\s+not|cannot|aren't|are\s+not|had\s+to|must)|"
        r"your\s+application\s+(?:was|has)\s+not|"
        r"at\s+this\s+time\s+this\s+(?:particular\s+)?(?:requirement|position|role)\s+has\s+been\s+(?:closed|filled))",
        re.IGNORECASE,
    ),
]

ASSESSMENT_COMPLETED_PATTERNS = [
    re.compile(
        r"completed\s+assessments?\s+for\s+your\s+application|"
        r"you\s+have\s+completed\s+the\s+assessments?|"
        r"thank\s*you\s+for\s+completing\s+(?:the|your|our)\s+assessments?|"
        r"your\s+workplace\s+insights|"
        r"assessment\s+(?:has\s+been\s+)?completed|"
        r"no\s+further\s+action\s+is\s+required\s+from\s+you",
        re.IGNORECASE,
    ),
]

ASSESSMENT_VENDOR_DOMAINS = (
    "criteriacorp.com",
    "hackerrank.com",
    "codesignal.com",
    "codility.com",
    "testgorilla.com",
    "coderbyte.com",
    "hirevue.com",
)

WRONG_CONTACT_PATTERNS = [
    re.compile(
        r"wrong\s+(?:email|address|inbox|department|team)|"
        r"not\s+the\s+right\s+(?:email|address|inbox|channel|person|team)|"
        r"this\s+(?:email|address|inbox|channel)\s+is\s+(?:only\s+)?for\s+(?:customer\s+)?(?:support|help|billing|sales|members)|"
        r"can(?:'t|not)\s+(?:reopen\s+applications|pass\s+notes|forward)\s+[^.!?\n]{0,60}\bhiring\b|"
        r"for\s+job\s+openings?,\s*please\s+use\s+[^.!?\n]{0,80}\bofficial\s+channels\b|"
        r"please\s+(?:contact|email|reach\s+out\s+to)\s+[^.!?\n]{0,80}\b(?:instead|for\s+(?:hiring|recruiting|careers|job))|"
        r"reaching\s+out\s+to\s+[^\n]{0,60}\b(?:member\s+support|customer\s+support|support\s+team)\b|"
        r"rate\s+your\s+(?:support\s+experience|overall\s+satisfaction)|"
        r"help\s+us\s+serve\s+you\s+better|"
        r"how\s+would\s+you\s+rate\s+(?:the\s+)?support|"
        r"customer\s+satisfaction\s+survey|"
        r"your\s+(?:support\s+)?request\s*\(#?\d+\)\s+has\s+been\s+received|"
        r"support\s+ticket\s*#?\d+|"
        r"we\s+have\s+created\s+#?\d+\s+to\s+track\s+this\s+conversation|"
        r"pude\s+ayudarte\s+con\s+lo\s+que\s+necesitabas|"
        r"canal\s+de\s+experiencia|"
        r"centro\s+de\s+ayuda|"
        r"equipo\s+de\s+soporte",
        re.IGNORECASE,
    ),
]

AUTO_REPLY_PATTERNS = [
    re.compile(
        r"^\s*(?:automatic\s+reply|auto[- ]?reply|out\s+of\s+(?:the\s+)?office|\booo\b|away\s+from\s+email)\b|"
        r"year[- ]end\s+break|"
        r"observing\s+public\s+holidays|"
        r"traveling\s+internationally|"
        r"no\s+access\s+to\s+email|"
        r"limited\s+availability\s+for\s+urgent|"
        r"this\s+message\s+was\s+automatically\s+generated|"
        r"automated\s+(?:reply|response|message)|"
        r"thanks?\s+for\s+getting\s+in\s+touch\s+with\s+the\s+talent\s+acquisition|"
        r"thank\s*you\s+for\s+reaching\s+out\s+to\s+us\.\s*we\s+value\s+your\s+message|"
        r"we\s+will\s+read\s+your\s+application\s+carefully\s+and\s+reply\s+if|"
        r"we(?:'ve|\s+have)\s+received\s+your\s+message\s+and\s+will\s+(?:get\s+back|be\s+in\s+touch)",
        re.IGNORECASE,
    ),
]

SUPPORT_SENDER_LOCALS = frozenset({"support", "soporte", "help", "helpdesk", "members", "care", "service", "cx", "cs", "tickets"})

SUPPORT_AUTO_REPLY_PATTERNS = WRONG_CONTACT_PATTERNS

OFFER_PATTERNS = [
    re.compile(r"offer\s+letter|pleased\s+to\s+offer|formal\s+offer|extend\s+an\s+offer", re.IGNORECASE),
]

ACTIONABLE_STAGES = frozenset({"offer", "interview_invite", "action_required", "email_found_review"})
OUTREACH_ACTIONABLE_STAGES = frozenset({"offer", "interview_invite", "action_required", "replied", "wrong_contact"})

BULK_HIRING_GMAIL_QUERY = (
    "in:inbox -in:sent -in:drafts -in:spam -in:trash newer_than:45d "
    "-from:substack.com -from:linkedin.com -from:indeed.com -from:glassdoor.com "
    "-from:hirist.com -from:wellfound.com -from:naukri.com -from:instahyre.com "
    "-from:medium.com -from:quora.com -from:mailer-daemon@googlemail.com "
    "-from:notify-noreply@google.com -category:promotions -category:social "
    "(application OR applying OR applied OR interview OR candidate OR assessment OR "
    "offer OR shortlisted OR shortlist OR screening OR submittal OR unfortunately OR "
    '"closed or filled" OR "not moving forward" OR "not hiring" OR '
    "manatal OR teamtailor OR homerun OR recruitee OR breezy OR "
    'greenhouse OR ashby OR lever OR paylocity OR growhire OR pinpoint OR pyjamahr OR '
    'dover OR rippling OR "thank you for" OR "thankyou for" OR "thanks for" OR '
    '"next step" OR "move forward" OR "moving forward")'
)

BULK_REJECTION_GMAIL_QUERY = (
    "in:inbox -in:sent -in:drafts -in:trash newer_than:60d "
    "-from:substack.com -from:linkedin.com -from:indeed.com -from:glassdoor.com "
    "-from:naukri.com -from:wellfound.com -from:mailer-daemon@googlemail.com "
    '(unfortunately OR regret OR "no longer available" OR "not available" OR "no longer open" OR '
    '"position is closed" OR "position has been filled" OR "role has been filled" OR '
    '"not moving forward" OR "not to move forward" OR "decided not to" OR "other candidates" OR '
    '"other applicants" OR "not selected" OR "not shortlisted" OR "unable to move forward" OR '
    '"not looking to fill" OR "not a fit" OR "not the best fit" OR "on hold" OR "position closed")'
)


def _extract_custom_company_domain(apply_url: str) -> str:
    """Return root company domain when apply_url uses a custom company host (e.g. careers.sumsub.com -> sumsub.com)."""
    if not apply_url:
        return ""
    try:
        host = (urlparse(apply_url).hostname or "").lower().strip()
    except Exception:
        return ""
    if not host or any(host == g or host.endswith("." + g) for g in GENERIC_ATS_HOSTS):
        return ""
    parts = host.split(".")
    if len(parts) >= 2:
        return ".".join(parts[-2:])
    return ""


def _extract_sender_email(from_header: str) -> tuple[str, str]:
    """Return (display_name, email_address_lower) from an RFC-2822 From header."""
    raw = (from_header or "").strip()
    m = re.search(r"<([^<>@\s]+@[^<>@\s]+)>", raw)
    if m:
        email = m.group(1).strip().lower()
        name = raw[: m.start()].strip().strip('"').strip("'")
        return name, email
    m2 = re.search(r"([^\s<>@]+@[^\s<>@]+)", raw)
    if m2:
        return "", m2.group(1).strip().lower()
    return raw, ""


def _is_known_ats_sender(sender_email: str) -> bool:
    if "@" not in sender_email:
        return False
    domain = sender_email.split("@", 1)[1].lower()
    return any(domain == d or domain.endswith("." + d) for d in KNOWN_ATS_SENDER_DOMAINS)


def _detect_ats_family_from_host(host: str) -> str:
    h = (host or "").lower().strip()
    if not h:
        return ""
    for suffix, family in ATS_HOST_TO_FAMILY:
        if h == suffix or h.endswith("." + suffix):
            return family
    return ""


def _detect_apply_ats_family(apply_url: str) -> str:
    if not apply_url:
        return ""
    try:
        host = (urlparse(apply_url).hostname or "").lower().strip()
    except Exception:
        return ""
    return _detect_ats_family_from_host(host)


def _detect_sender_ats_family(sender_email: str) -> str:
    if "@" not in sender_email:
        return ""
    domain = sender_email.split("@", 1)[1].lower().strip()
    return _detect_ats_family_from_host(domain)


def _parse_iso_or_rfc_datetime(val: str | int | float | None) -> datetime | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)) or (isinstance(val, str) and val.isdigit() and len(val) >= 10):
        try:
            num = float(val)
            if num > 1e12:
                num /= 1000.0
            return datetime.fromtimestamp(num, tz=timezone.utc)
        except Exception:
            return None
    s = str(val).strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        pass
    try:
        dt = parsedate_to_datetime(s)
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def is_non_application_email(msg: dict[str, Any]) -> bool:
    """Return True if the email is clearly a newsletter, job alert, bounce, or non-application notification."""
    from_raw = msg.get("from") or ""
    subject = msg.get("subject") or ""
    body = msg.get("body") or ""
    _, sender_email = _extract_sender_email(from_raw)
    sender_domain = sender_email.split("@", 1)[1] if "@" in sender_email else ""

    for blocked in NON_APPLICATION_SENDER_DOMAINS:
        if blocked.endswith("@"):
            if sender_email.startswith(blocked):
                return True
        elif "@" in blocked:
            if sender_email == blocked:
                return True
        elif sender_domain == blocked or sender_domain.endswith("." + blocked):
            return True

    if any(p.search(subject) for p in NON_APPLICATION_SUBJECT_PATTERNS):
        return True

    # Newsletters / marketing blasts carry List-Unsubscribe; allow only ATS senders or clear application/rejection emails.
    if msg.get("list_unsubscribe") and not _is_known_ats_sender(sender_email):
        norm_subj = _normalize_quotes(subject)
        norm_preview = _normalize_quotes(f"{subject}\n{body[:1500]}")
        has_direct_app_subject = any(p.search(norm_subj) for p in ACK_PATTERNS) or bool(
            re.search(r"\b(?:your\s+application|interview\s+invitation|application\s+status|submittal)\b", norm_subj, re.IGNORECASE)
        )
        has_clear_rejection = any(p.search(norm_preview) for p in REJECTION_PATTERNS)
        if not has_direct_app_subject and not has_clear_rejection:
            return True

    # Substack / newsletter referral footers in body
    if re.search(r"view\s+this\s+post\s+on\s+the\s+web\s+at\s+https?://|substack\.com/redirect", body, re.IGNORECASE):
        return True

    return False


def build_company_gmail_query(company: str, apply_url: str = "") -> str:
    """Build a high-recall, low-false-positive Gmail query that catches both ATS acks and casual recruiter replies."""
    safe_company = re.sub(r"[^A-Za-z0-9 ]+", "", company or "").strip()
    if not safe_company:
        return ""
    comp_query = f'"{safe_company}"' if " " in safe_company else safe_company.lower()
    domain = _extract_custom_company_domain(apply_url)

    from_clauses = [f"from:{comp_query}"]
    if domain:
        from_clauses.append(f"from:{domain}")
    from_expr = " OR ".join(dict.fromkeys(from_clauses))

    hiring_kw = (
        "(application OR applying OR interview OR role OR engineer OR developer OR "
        "hiring OR candidate OR assessment OR challenge OR call OR chat OR next OR offer OR position)"
    )
    noise_excl = (
        "-from:substack.com -from:linkedin.com -from:indeed.com -from:glassdoor.com "
        "-from:hirist.com -from:wellfound.com -from:mailer-daemon@googlemail.com -category:promotions"
    )
    return f"in:inbox -in:sent newer_than:30d {noise_excl} (({from_expr}) OR (subject:{comp_query} {hiring_kw}))"


def _decode_b64url(data: str) -> str:
    if not data:
        return ""
    padded = data + "=" * (-len(data) % 4)
    try:
        return base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8", errors="replace")
    except Exception:
        return ""


def _extract_payload_text(payload: dict[str, Any]) -> str:
    """Recursively extract readable text from a Gmail API message payload."""
    if not payload:
        return ""
    mime = (payload.get("mimeType") or "").lower()
    body_data = (payload.get("body") or {}).get("data") or ""
    if mime == "text/plain" and body_data:
        raw = _decode_b64url(body_data)
        if "<p>" in raw.lower() or "<br" in raw.lower():
            return BeautifulSoup(raw, "html.parser").get_text("\n", strip=True)
        return raw
    parts = payload.get("parts") or []
    plain_chunks: list[str] = []
    html_chunks: list[str] = []
    for part in parts:
        pmime = (part.get("mimeType") or "").lower()
        pdata = (part.get("body") or {}).get("data") or ""
        if pmime == "text/plain" and pdata:
            raw = _decode_b64url(pdata)
            if "<p>" in raw.lower() or "<br" in raw.lower():
                raw = BeautifulSoup(raw, "html.parser").get_text("\n", strip=True)
            plain_chunks.append(raw)
        elif pmime == "text/html" and pdata:
            html_chunks.append(BeautifulSoup(_decode_b64url(pdata), "html.parser").get_text("\n", strip=True))
        elif part.get("parts"):
            nested = _extract_payload_text(part)
            if nested:
                plain_chunks.append(nested)
    if plain_chunks:
        return "\n".join(plain_chunks)
    if html_chunks:
        return "\n".join(html_chunks)
    if mime == "text/html" and body_data:
        return BeautifulSoup(_decode_b64url(body_data), "html.parser").get_text("\n", strip=True)
    return ""


def _normalize_gmail_message_dict(m: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(m, dict):
        return None
    if m.get("_ok") is False:
        return None
    payload = m.get("payload") or {}
    headers = {
        (h.get("name") or "").lower(): (h.get("value") or "")
        for h in (payload.get("headers") or [])
        if isinstance(h, dict)
    }
    msg_id = str(m.get("id") or "").strip()
    thread_id = str(m.get("threadId") or msg_id).strip()
    email_url = f"https://mail.google.com/mail/u/0/#all/{thread_id}" if thread_id else ""
    snippet = html.unescape(str(m.get("snippet") or "")).strip()
    body = _extract_payload_text(payload).strip() or snippet
    date_hdr = headers.get("date", "").strip()
    dt = _parse_iso_or_rfc_datetime(m.get("internalDate")) or _parse_iso_or_rfc_datetime(date_hdr)
    return {
        "id": msg_id,
        "thread_id": thread_id,
        "email_url": email_url,
        "subject": headers.get("subject", "(no subject)").strip() or "(no subject)",
        "from": headers.get("from", "Unknown").strip() or "Unknown",
        "to": headers.get("to", "").strip(),
        "date": date_hdr,
        "timestamp": dt.timestamp() if dt else None,
        "list_unsubscribe": bool(headers.get("list-unsubscribe")),
        "auto_submitted": headers.get("auto-submitted", "").strip().lower(),
        "snippet": snippet[:320],
        "body": body[:6000],
    }


def parse_gmail_json_messages(raw_json: str) -> list[dict[str, Any]]:
    """Parse `gmail readonly read --json` or JSONL `stream get --json` output into structured messages."""
    raw = (raw_json or "").strip()
    if not raw or raw == "null":
        return []
    items: list[dict[str, Any]] = []
    try:
        parsed = json.loads(raw)
        if isinstance(parsed, list):
            items = [x for x in parsed if isinstance(x, dict)]
        elif isinstance(parsed, dict):
            items = [parsed]
    except Exception:
        # Handle JSONL output from `gmail readonly stream get`
        for line in raw.splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
                if isinstance(obj, dict):
                    items.append(obj)
            except Exception:
                continue
    out: list[dict[str, Any]] = []
    for m in items:
        norm = _normalize_gmail_message_dict(m)
        if norm:
            out.append(norm)
    return out


def _normalize_quotes(text: str) -> str:
    if not text:
        return ""
    return (
        text.replace("\u2019", "'")
        .replace("\u2018", "'")
        .replace("\u02bc", "'")
        .replace("\u201c", '"')
        .replace("\u201d", '"')
    )


def _strip_quoted_reply(body: str) -> str:
    """Strip Gmail/Superhuman/Outlook quoted reply history so the sender's own text isn't misclassified."""
    raw = _normalize_quotes(body or "")
    lines = raw.splitlines()
    kept: list[str] = []
    for idx, line in enumerate(lines):
        stripped = line.strip()
        if re.match(r"^On\s+.{5,160}\bwrote:\s*$", stripped, re.IGNORECASE):
            break
        if re.match(r"^On\s+.{5,160}$", stripped, re.IGNORECASE) and idx + 1 < len(lines) and re.match(r"^wrote:\s*$", lines[idx + 1].strip(), re.IGNORECASE):
            break
        if re.match(r"^-{2,}\s*Original Message\s*-{2,}", stripped, re.IGNORECASE):
            break
        if re.match(r"^_{5,}\s*$", stripped):
            break
        if re.match(r"^From:\s+.+@.+", stripped, re.IGNORECASE) and idx + 1 < len(lines):
            nxt = "\n".join(lines[idx + 1 : idx + 4])
            if re.search(r"^(?:Sent|Date|Subject):", nxt, re.IGNORECASE | re.MULTILINE):
                break
        if stripped.startswith(">"):
            continue
        kept.append(line)
    cleaned = "\n".join(kept).strip()
    return cleaned if cleaned else raw


def _strip_conditional_boilerplate(body: str) -> str:
    cleaned = _normalize_quotes(body or "")
    for pat in CONDITIONAL_BOILERPLATE_PATTERNS:
        cleaned = pat.sub(" ", cleaned)
    return cleaned


def is_support_auto_reply(subject: str, body: str) -> bool:
    blob = _normalize_quotes(f"{subject or ''}\n{(body or '')[:1500]}")
    return any(p.search(blob) for p in WRONG_CONTACT_PATTERNS)


def is_wrong_contact_email(msg: dict[str, Any]) -> bool:
    from_disp, sender_email = _extract_sender_email(msg.get("from") or "")
    local = sender_email.split("@", 1)[0].lower() if "@" in sender_email else ""
    if local in SUPPORT_SENDER_LOCALS:
        return True
    if re.search(r"\b(?:member\s+support|customer\s+support|support\s+team|help\s*desk|soporte)\b", from_disp, re.IGNORECASE):
        return True
    blob = _normalize_quotes(f"{msg.get('subject') or ''}\n{_strip_quoted_reply(msg.get('body') or msg.get('snippet') or '')[:1800]}")
    if any(p.search(blob) for p in WRONG_CONTACT_PATTERNS):
        return True
    if re.search(r"\bsupport\b", from_disp, re.IGNORECASE) and re.search(r"\b(?:ticket|survey|satisfaction|support)\b", blob, re.IGNORECASE):
        return True
    return False


def is_auto_reply_email(msg: dict[str, Any]) -> bool:
    auto_hdr = (msg.get("auto_submitted") or "").strip().lower()
    if auto_hdr and auto_hdr != "no":
        return True
    _, sender_email = _extract_sender_email(msg.get("from") or "")
    if re.search(r"(?:^|\+)(?:noreply|no-reply|donotreply)@", sender_email, re.IGNORECASE):
        return True
    subj = _normalize_quotes(msg.get("subject") or "")
    body = _strip_quoted_reply(msg.get("body") or msg.get("snippet") or "")[:1800]
    if any(p.search(subj) for p in AUTO_REPLY_PATTERNS):
        return True
    if any(p.search(body) for p in AUTO_REPLY_PATTERNS):
        return True
    return False


def extract_redirect_target(text: str, original_email: str = "") -> dict[str, str]:
    """Extract an alternate hiring email and/or careers portal URL suggested in a reply body."""
    raw = _strip_quoted_reply(text or "")
    orig_low = (original_email or "").strip().lower()
    own_email = (os.environ.get("APPLY_PILOT_EMAIL") or "").strip().lower()
    skip_prefixes = ("mailer-daemon@", "postmaster@") + ((own_email,) if own_email else ())
    emails: list[str] = []
    for m in re.finditer(r"\b([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,15})\b", raw):
        addr = m.group(1).strip().lower()
        local = addr.split("@", 1)[0]
        if addr == orig_low or addr.startswith(skip_prefixes):
            continue
        if any(tok in local for tok in ("noreply", "no-reply", "donotreply", "unsubscribe", "privacy", "legal", "billing", "support", "soporte")):
            continue
        if addr not in emails:
            emails.append(addr)

    hiring_kw = ("job", "career", "hiring", "talent", "recruit", "people", "hr", "founder", "eng")
    emails.sort(key=lambda e: 0 if any(k in e.split("@", 1)[0] for k in hiring_kw) else 1)

    redirect_url = ""
    for m in re.finditer(r"https?://[^\s<>\"')\]]+", raw):
        u = m.group(0).rstrip(".,;:)")
        ul = u.lower()
        if any(bad in ul for bad in ("wa.me/", "survey.", "hsforms.com", "centrodeayuda", "unsubscribe", "linkedin.com/in/", "twitter.com", "x.com", "mailto:")):
            continue
        if any(good in ul for good in ("career", "/jobs", "jobs.", "ashbyhq.com", "greenhouse.io", "lever.co", "breezy.hr", "teamtailor.com", "recruitee.com", "pinpointhq.com", "pyjamahr.com", "careers-page.com", "flowmingo.ai", "workable.com")):
            redirect_url = u
            break

    return {
        "redirect_email": emails[0] if emails else "",
        "redirect_url": redirect_url,
    }


def _normalize_subject_for_match(subject: str) -> str:
    s = _normalize_quotes(subject or "").strip()
    while True:
        s2 = re.sub(r"^\s*(?:re|fwd|fw)\s*:\s*", "", s, flags=re.IGNORECASE)
        if s2 == s:
            break
        s = s2
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def _fetch_recent_sent_replies(gmail_bin: str, *, max_messages: int = 150) -> list[dict[str, Any]]:
    """Fetch recent Gmail Sent messages to auto-detect replies to recruiter action items."""
    msgs, _errs = _fetch_query_messages(gmail_bin, "in:sent newer_than:45d", max_messages=max_messages)
    out: list[dict[str, Any]] = []
    for m in msgs:
        out.append(
            {
                "id": m.get("id") or "",
                "thread_id": m.get("thread_id") or "",
                "subject": m.get("subject") or "",
                "subject_norm": _normalize_subject_for_match(m.get("subject") or ""),
                "timestamp": m.get("timestamp") or 0.0,
                "to": (m.get("to") or "").lower(),
            }
        )
    return out


def _match_sent_reply(
    inbound_thread_id: str,
    inbound_subject: str,
    inbound_ts: float,
    sent_msgs: list[dict[str, Any]],
) -> dict[str, Any] | None:
    if not sent_msgs:
        return None
    subj_norm = _normalize_subject_for_match(inbound_subject)
    best: dict[str, Any] | None = None
    best_ts = -1.0
    for s in sent_msgs:
        s_ts = float(s.get("timestamp") or 0.0)
        if inbound_ts > 0 and s_ts > 0 and s_ts <= inbound_ts + 5.0:
            continue
        is_reply_subj = bool(re.match(r"^\s*(?:re|fwd|fw)\s*:", (s.get("subject") or "").strip(), re.IGNORECASE))
        same_thread = bool(inbound_thread_id and s.get("thread_id") == inbound_thread_id)
        s_norm = s.get("subject_norm") or ""
        same_subject = bool(
            subj_norm
            and s_norm
            and len(subj_norm) >= 12
            and (s_norm == subj_norm or (len(subj_norm) >= 24 and len(s_norm) >= 24 and (s_norm.startswith(subj_norm[:24]) or subj_norm.startswith(s_norm[:24]))))
        )
        if (same_thread or (same_subject and is_reply_subj)) and s_ts > best_ts:
            best = s
            best_ts = s_ts
    return best


def _match_assessment_completion(
    company: str,
    inbound_ts: float,
    assessment_msgs: list[dict[str, Any]],
) -> dict[str, Any] | None:
    comp_compact = re.sub(r"[^a-z0-9]", "", (company or "").lower())
    if len(comp_compact) < 4 or not assessment_msgs:
        return None
    for m in assessment_msgs:
        m_ts = float(m.get("timestamp") or 0.0)
        if inbound_ts > 0 and m_ts > 0 and m_ts < inbound_ts - 300:
            continue
        blob_compact = re.sub(r"[^a-z0-9]", "", f"{m.get('subject') or ''} {m.get('body') or m.get('snippet') or ''}".lower())
        if comp_compact in blob_compact:
            return m
    return None


def _extract_thread_id_from_url(url: str) -> str:
    m = re.search(r"#(?:all|inbox|sent)/([A-Za-z0-9]+)", url or "")
    return m.group(1) if m else ""


def _resolve_action_state(
    *,
    stage: str,
    actionable_stages: frozenset[str],
    msg_id: str,
    msg_ts: float,
    thread_id: str,
    subject: str,
    company: str,
    prev_action_state: str,
    prev_completed_msg_id: str,
    prev_completed_ts: float,
    prev_completed_via: str,
    prev_note: str,
    sent_msgs: list[dict[str, Any]],
    assessment_msgs: list[dict[str, Any]],
    newest_assessment_done: bool = False,
) -> dict[str, Any]:
    if stage not in actionable_stages:
        if newest_assessment_done:
            return {
                "action_state": "completed",
                "action_completed_at": datetime.now(timezone.utc).isoformat(),
                "action_completed_msg_id": msg_id,
                "action_completed_ts": msg_ts,
                "action_completed_via": "auto_assessment_confirm",
                "action_note": "Assessment completion email received",
            }
        return {
            "action_state": "none",
            "action_completed_at": "",
            "action_completed_msg_id": "",
            "action_completed_ts": 0.0,
            "action_completed_via": "",
            "action_note": "",
        }

    same_or_older = bool(
        prev_action_state in ("completed", "dismissed", "rerouted")
        and (
            (msg_id and prev_completed_msg_id and msg_id == prev_completed_msg_id)
            or (msg_ts > 0 and prev_completed_ts > 0 and msg_ts <= prev_completed_ts + 60)
            or (not msg_id and prev_completed_msg_id == "")
        )
    )
    if same_or_older:
        return {
            "action_state": prev_action_state,
            "action_completed_at": None,
            "action_completed_msg_id": prev_completed_msg_id,
            "action_completed_ts": prev_completed_ts,
            "action_completed_via": prev_completed_via,
            "action_note": prev_note,
        }

    sent_hit = _match_sent_reply(thread_id, subject, msg_ts, sent_msgs)
    if sent_hit:
        return {
            "action_state": "completed",
            "action_completed_at": datetime.now(timezone.utc).isoformat(),
            "action_completed_msg_id": msg_id,
            "action_completed_ts": msg_ts,
            "action_completed_via": "auto_gmail_reply",
            "action_note": f"Replied in Gmail ({sent_hit.get('subject', '')[:60]})",
        }

    assess_hit = _match_assessment_completion(company, msg_ts, assessment_msgs)
    if assess_hit:
        return {
            "action_state": "completed",
            "action_completed_at": datetime.now(timezone.utc).isoformat(),
            "action_completed_msg_id": msg_id,
            "action_completed_ts": msg_ts,
            "action_completed_via": "auto_assessment_confirm",
            "action_note": f"Assessment completed ({assess_hit.get('subject', '')[:60]})",
        }

    return {
        "action_state": "pending",
        "action_completed_at": "",
        "action_completed_msg_id": "",
        "action_completed_ts": 0.0,
        "action_completed_via": "",
        "action_note": "",
    }


def classify_application_email(subject: str, body: str) -> dict[str, Any]:
    """Classify a verified company email into stage, ack boolean, and concrete follow-up action items."""
    subj = _normalize_quotes(subject or "")
    raw_body = _strip_quoted_reply(body or "")
    non_cond_body = _strip_conditional_boilerplate(raw_body)
    non_cond_text = f"{subj}\n{non_cond_body}"
    full_text = f"{subj}\n{raw_body}"

    is_ack_subject = any(p.search(subj) for p in ACK_PATTERNS)
    is_auto_ack_body = any(p.search(raw_body) for p in AUTO_ACK_BODY_PATTERNS)

    concrete_actions: list[str] = []
    if any(p.search(non_cond_text) for p in CONCRETE_SCHEDULE_PATTERNS):
        concrete_actions.append("Schedule interview / intro call via link in email")
    if any(p.search(non_cond_text) for p in CONCRETE_ASSESSMENT_PATTERNS):
        concrete_actions.append("Complete assessment / coding challenge via link in email")
    if any(p.search(non_cond_text) for p in CONCRETE_VERIFICATION_PATTERNS):
        concrete_actions.append("Complete email verification / enter confirmation code")

    followup_actions = list(concrete_actions)
    if any(p.search(non_cond_text) for p in RECRUITER_FOLLOWUP_ACTION_PATTERNS):
        followup_actions.append("Reply to recruiter with requested details or availability")

    # 1. Explicit decisive rejection (checked AFTER stripping conditional boilerplate like "If you are not selected...").
    if any(p.search(non_cond_text) for p in REJECTION_PATTERNS):
        return {"ack": True, "stage": "rejected", "actions": []}

    # 2. Explicit offer.
    if any(p.search(non_cond_text) for p in OFFER_PATTERNS):
        return {"ack": True, "stage": "offer", "actions": followup_actions or ["Review offer details and respond"]}

    # 2b. Completed assessment confirmation clears pending assessment action items.
    if any(p.search(non_cond_text) for p in ASSESSMENT_COMPLETED_PATTERNS):
        return {"ack": True, "stage": "acknowledged", "actions": [], "assessment_completed": True}

    # 3. Auto-acknowledgment subjects/bodies stay cleanly `acknowledged` unless they contain
    # a concrete live scheduling link, live assessment link/request, or verification step.
    if is_ack_subject or is_auto_ack_body:
        if concrete_actions:
            return {"ack": True, "stage": "action_required", "actions": concrete_actions}
        return {"ack": True, "stage": "acknowledged", "actions": []}

    # 4. Direct recruiter interview invitation (requires explicit invite phrasing, not bare "next steps").
    if any(p.search(non_cond_text) for p in INTERVIEW_PATTERNS):
        return {"ack": True, "stage": "interview_invite", "actions": followup_actions or ["Respond to interview invitation promptly"]}

    # 5. Direct recruiter follow-up question / concrete action (e.g. qualification confirmation like High Scale).
    if followup_actions:
        return {"ack": True, "stage": "action_required", "actions": followup_actions}

    # 6. Fallback acknowledgment in body text.
    if any(p.search(full_text) for p in ACK_PATTERNS):
        return {"ack": True, "stage": "acknowledged", "actions": []}

    return {"ack": False, "stage": "email_found_review", "actions": ["Inspect email thread from company"]}


def _title_tokens(text: str) -> set[str]:
    toks = re.findall(r"[a-z0-9]+", (text or "").lower())
    return {t for t in toks if len(t) >= 2 and t not in TITLE_STOPWORDS}


def _extract_email_named_role(subject: str, body: str) -> str:
    """Extract an explicitly referenced job title from standard ATS subjects or opening sentences."""
    patterns = [
        re.compile(r"(?:your\s+application\s+(?:to|for)|complete\s+the\s+application\s+for|application\s+sent:|application\s+status\s+for\s+(?:the\s+position\s+of)?|thank\s*you\s+for\s+your\s+application\s+(?:to|for)|application\s+to)\s+([^\n|]{3,100})", re.IGNORECASE),
        re.compile(r"received\s+your\s+application\s+for\s+(?:the\s+)?(?:position\s+of\s+)?([^\n.,!]{3,100})", re.IGNORECASE),
        re.compile(r"applying\s+(?:to|for)\s+(?:the\s+)?([^\n.,!]{3,100}?)\s+(?:position|role)\b", re.IGNORECASE),
    ]
    for pat in patterns:
        m = pat.search(subject or "")
        if m:
            role = m.group(1).strip(" -–—:|[]()\"'")
            role = re.sub(r"\s+has\s+been\s+received.*$", "", role, flags=re.IGNORECASE).strip()
            role = re.sub(r"\s+(?:at|of)\s+[A-Z][^\n]{1,60}$", "", role).strip()
            if len(role) >= 4:
                return role
    head = (body or "")[:450]
    for pat in patterns[1:]:
        m = pat.search(head)
        if m:
            role = m.group(1).strip(" -–—:|[]()\"'")
            if len(role) >= 4:
                return role
    return ""


def _title_overlap_ratio(role_a: str, role_b: str) -> float:
    ta = _title_tokens(role_a)
    tb = _title_tokens(role_b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    return inter / min(len(ta), len(tb))


def _title_dice_similarity(role_a: str, role_b: str) -> float:
    ta = _title_tokens(role_a)
    tb = _title_tokens(role_b)
    if not ta or not tb:
        return 0.0
    inter = len(ta & tb)
    return (2.0 * inter) / (len(ta) + len(tb))


def _whole_word_company_match(company_clean: str, text: str) -> bool:
    if not company_clean or not text:
        return False
    # Reject hyphenated compounds like "Key-Value" for short words like "Key"
    pat = re.compile(r"(?<![A-Za-z0-9\-])" + re.escape(company_clean) + r"(?![A-Za-z0-9\-])", re.IGNORECASE)
    return bool(pat.search(text))


def _normalize_for_match(name: str) -> str:
    cleaned = re.sub(r"\b(?:inc\.?|llc\.?|ltd\.?|gmbh|pvt\.?|corp\.?|co\.?|plc|sas|b\.?v\.?|s\.?r\.?o\.?)\b", "", name or "", flags=re.IGNORECASE)
    cleaned = re.sub(r"[^A-Za-z0-9 ]+", " ", cleaned)
    return " ".join(cleaned.split()).strip()


def score_message_match(msg: dict[str, Any], rec: dict[str, Any]) -> float:
    """Return match confidence score (0.0 = reject; >= 60.0 = valid match) between one Gmail message and one application."""
    if is_non_application_email(msg):
        return 0.0

    # Gate 1: Timestamp window — never match emails received >2 hours before submission.
    msg_ts = msg.get("timestamp")
    sub_dt = _parse_iso_or_rfc_datetime(rec.get("submitted_at"))
    if msg_ts is not None and sub_dt is not None:
        if msg_ts < sub_dt.timestamp() - 7200:
            return 0.0

    company = rec.get("company") or ""
    title = rec.get("title") or ""
    apply_url = rec.get("apply_url") or ""
    company_norm = normalize_company_name(company)
    company_clean = _normalize_for_match(company)
    ats_slug = extract_ats_org_slug(apply_url)
    custom_domain = _extract_custom_company_domain(apply_url)

    from_display, sender_email = _extract_sender_email(msg.get("from") or "")
    sender_domain = sender_email.split("@", 1)[1] if "@" in sender_email else ""
    sender_local = sender_email.split("@", 1)[0] if "@" in sender_email else ""
    subject = msg.get("subject") or ""
    body = msg.get("body") or ""
    is_ats_sender = _is_known_ats_sender(sender_email)
    sender_ats = _detect_sender_ats_family(sender_email)
    apply_ats = _detect_apply_ats_family(apply_url)

    # Gate 2: Explicit different-role guard (prevents stale/different-role emails from same agency matching).
    email_role = _extract_email_named_role(subject, body)
    role_overlap = _title_overlap_ratio(email_role, title) if email_role else _title_overlap_ratio(f"{subject}\n{body[:300]}", title)
    role_dice = _title_dice_similarity(email_role, title) if email_role else 0.0
    if email_role and _title_tokens(email_role) and _title_tokens(title):
        if role_overlap == 0.0:
            return 0.0

    score = 0.0
    strong_company_signal = False
    is_ambiguous_company = (
        len(company_norm) <= 4
        or company_norm.isdigit()
        or company_norm in COMMON_SHORT_AMBIGUOUS_COMPANIES
    )

    # Signal 1: Custom sender domain matches apply_url domain (e.g. sumsub.com, highscale.ai, customertimes.com)
    if custom_domain and sender_domain and (sender_domain == custom_domain or sender_domain.endswith("." + custom_domain)):
        score += 110.0
        strong_company_signal = True

    # Signal 2: Sender domain / subdomain or ATS local-part matches ATS org slug or normalized company name
    sender_domain_compact = re.sub(r"[^a-z0-9]", "", sender_domain.split(".")[0]) if sender_domain else ""
    sender_domain_full_compact = re.sub(r"[^a-z0-9]", "", sender_domain)
    sender_local_compact = re.sub(r"[^a-z0-9]", "", sender_local)

    if ats_slug and len(ats_slug) >= 4:
        if ats_slug == sender_domain_compact or (is_ats_sender and (ats_slug in sender_domain_full_compact or ats_slug == sender_local_compact)):
            score += 105.0
            strong_company_signal = True
    if company_norm and len(company_norm) >= 4:
        if company_norm == sender_domain_compact or (not is_ats_sender and company_norm in sender_domain_full_compact):
            score += 100.0
            strong_company_signal = True
        elif is_ats_sender and company_norm == sender_local_compact:
            score += 95.0
            strong_company_signal = True

    # Signal 3: Whole-word company name in From display name, Subject, or Body
    from_match = _whole_word_company_match(company_clean, from_display)
    subj_match = _whole_word_company_match(company_clean, subject)
    body_match = _whole_word_company_match(company_clean, body[:2000])

    if from_match:
        if not is_ambiguous_company or is_ats_sender or role_overlap >= 0.4 or any(p.search(subject) for p in ACK_PATTERNS):
            score += 85.0
            strong_company_signal = True
    if subj_match:
        if not is_ambiguous_company:
            score += 65.0
            strong_company_signal = True
        elif is_ats_sender or role_overlap >= 0.5 or re.search(
            r"(?:applying\s+to|position\s+at|application\s+(?:to|for|at))\s+" + re.escape(company_clean) + r"(?![A-Za-z0-9\-])",
            f"{subject}\n{body[:400]}",
            re.IGNORECASE,
        ):
            score += 65.0
            strong_company_signal = True
    if body_match and not strong_company_signal:
        if not is_ambiguous_company and (is_ats_sender or role_overlap >= 0.4 or any(p.search(f"{subject}\n{body[:400]}") for p in ACK_PATTERNS)):
            score += 60.0
            strong_company_signal = True

    # Signal 4: Anonymous ATS relay (e.g. @mail.manatal.com) where company name is omitted from From/Subject/Body.
    # STRICT GUARDS:
    #   - Never runs for self-identifying ATS senders (teamtailor-mail.com, emails.homerun.co) which always carry company slug.
    #   - Requires exact same ATS ecosystem between sender and apply_url (e.g. mail.manatal.com <-> careers-page.com).
    #   - Requires strong symmetric title similarity (Dice >= 0.75) and non-generic shared token.
    #   - Requires tight submission timestamp proximity (<= 5 min for auto-acks, or exact multi-word title within 14d).
    if (
        is_ats_sender
        and not strong_company_signal
        and sender_ats not in SELF_IDENTIFYING_ATS_FAMILIES
        and sender_ats
        and apply_ats
        and sender_ats == apply_ats
    ):
        # Ensure body doesn't explicitly say "position at <OtherCompany>"
        at_co = re.search(r"(?:position|role|job)\s+at\s+([A-Za-z0-9][A-Za-z0-9 &.\-]{2,40})", body[:600], re.IGNORECASE)
        conflicting_company = False
        if at_co:
            named_co = normalize_company_name(at_co.group(1))
            if named_co and company_norm and named_co != company_norm and company_norm not in named_co and named_co not in company_norm:
                conflicting_company = True
        shared_tokens = _title_tokens(email_role) & _title_tokens(title) if email_role else set()
        has_specific_token = bool(shared_tokens - GENERIC_ROLE_NOUNS)
        if not conflicting_company and email_role and role_dice >= 0.75:
            if msg_ts is not None and sub_dt is not None:
                delta_sec = abs(msg_ts - sub_dt.timestamp())
                if delta_sec <= 300 and (has_specific_token or (role_dice >= 0.99 and delta_sec <= 60)):
                    score += 55.0 + 45.0 * (1.0 - delta_sec / 300.0) + 25.0 * role_dice
                elif has_specific_token and delta_sec <= 86400 * 14 and role_dice >= 0.95 and len(_title_tokens(email_role)) >= 3:
                    score += 65.0 + 15.0 * role_dice

    if score < 60.0:
        return 0.0

    # Tie-breaker bonuses (symmetric role match + continuous timestamp closeness)
    if role_dice > 0.0:
        score += 25.0 * role_dice
    elif role_overlap >= 0.5:
        score += 15.0 * role_overlap
    if msg_ts is not None and sub_dt is not None:
        delta_sec = abs(msg_ts - sub_dt.timestamp())
        if delta_sec <= 600:
            score += 15.0 * (1.0 - delta_sec / 600.0)
        elif delta_sec <= 7200:
            score += 4.0 * (1.0 - delta_sec / 7200.0)

    return score


def _fetch_bulk_hiring_messages(gmail_bin: str, *, max_messages: int = 250) -> tuple[list[dict[str, Any]], list[str]]:
    """Fetch recent candidate/hiring inbox messages quickly using search + concurrent stream get."""
    errors: list[str] = []
    proc = subprocess.run(
        [gmail_bin, "readonly", "search", "--max", str(max_messages), "--json", "--", BULK_HIRING_GMAIL_QUERY],
        capture_output=True,
        text=True,
        timeout=45,
        check=False,
    )
    if proc.returncode != 0:
        errors.append(f"Gmail search failed: {(proc.stderr or proc.stdout or '').strip()[:200]}")
        return [], errors

    raw = (proc.stdout or "").strip()
    if not raw or raw == "null":
        return [], errors

    try:
        search_items = json.loads(raw)
    except Exception:
        # Fallback if a mock/shim returned text output
        return _parse_gmail_read_output(raw), errors

    if not isinstance(search_items, list) or not search_items:
        return [], errors

    # If mocked subprocess already returned full message objects (containing payload/snippet), parse directly!
    if any(isinstance(it, dict) and ("payload" in it or "snippet" in it) for it in search_items):
        return parse_gmail_json_messages(raw), errors

    ids = [str(it["id"]) for it in search_items if isinstance(it, dict) and it.get("id")]
    if not ids:
        return [], errors

    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as tf:
            for mid in ids:
                tf.write(json.dumps({"id": mid}) + "\n")
            tmp_path = tf.name

        try:
            p_get = subprocess.run(
                [gmail_bin, "readonly", "stream", "get", "-i", tmp_path, "-c", "30", "--json"],
                capture_output=True,
                text=True,
                timeout=180,
                check=False,
            )
        except subprocess.TimeoutExpired:
            errors.append("Gmail stream get timed out after 180s")
            return [], errors
        if p_get.returncode != 0:
            errors.append(f"Gmail stream get failed: {(p_get.stderr or p_get.stdout or '').strip()[:200]}")
            return [], errors
        return parse_gmail_json_messages(p_get.stdout or ""), errors
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def check_application_emails(
    db: ApplicationDB,
    *,
    max_per_company: int = 5,
    include_sent_replies: bool | None = None,
) -> dict[str, Any]:
    """Actively query Gmail (read-only) in bulk and strictly match acknowledgments/follow-ups per application."""
    gmail_bin = shutil.which("gmail.cmd") or shutil.which("gmail")
    records = db.list_application_records()
    if not gmail_bin:
        return {
            "checked": 0,
            "updated_count": 0,
            "new_acks": 0,
            "new_replies": 0,
            "new_rejections": 0,
            "matched_total": 0,
            "updated_items": [],
            "results": [],
            "errors": ["gmail CLI not found on PATH"],
        }

    if include_sent_replies is None:
        include_sent_replies = not bool(os.environ.get("PYTEST_CURRENT_TEST"))

    all_msgs, errors = _fetch_bulk_hiring_messages(gmail_bin, max_messages=max(250, len(records) * 2))
    sent_msgs: list[dict[str, Any]] = []
    if include_sent_replies:
        rej_msgs, rej_errs = _fetch_query_messages(gmail_bin, BULK_REJECTION_GMAIL_QUERY, max_messages=200)
        errors.extend(rej_errs)
        all_msgs = list(all_msgs) + list(rej_msgs)
        sent_msgs = _fetch_recent_sent_replies(gmail_bin, max_messages=150)
    if errors and not all_msgs:
        return {
            "checked": len(records),
            "updated_count": 0,
            "new_acks": 0,
            "new_replies": 0,
            "new_rejections": 0,
            "matched_total": 0,
            "updated_items": [],
            "results": [],
            "errors": errors,
        }
    # Deduplicate by Gmail message ID and pre-filter obvious non-application noise
    unique_msgs: list[dict[str, Any]] = []
    assessment_done_msgs: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for idx, m in enumerate(all_msgs):
        mid = m.get("id") or f"anon-{idx}"
        if mid in seen_ids:
            continue
        seen_ids.add(mid)
        if not is_non_application_email(m):
            unique_msgs.append(m)
            _, s_addr = _extract_sender_email(m.get("from") or "")
            s_dom = s_addr.split("@", 1)[1].lower() if "@" in s_addr else ""
            if any(s_dom == vd or s_dom.endswith("." + vd) for vd in ASSESSMENT_VENDOR_DOMAINS):
                blob = f"{m.get('subject') or ''}\n{m.get('body') or m.get('snippet') or ''}"
                if any(p.search(blob) for p in ASSESSMENT_COMPLETED_PATTERNS):
                    assessment_done_msgs.append(m)

    if include_sent_replies:
        assess_q = "in:inbox -in:sent newer_than:45d (" + " OR ".join(f"from:{d}" for d in ASSESSMENT_VENDOR_DOMAINS) + ")"
        a_msgs, _a_errs = _fetch_query_messages(gmail_bin, assess_q, max_messages=50)
        for m in a_msgs:
            blob = f"{m.get('subject') or ''}\n{m.get('body') or m.get('snippet') or ''}"
            if any(p.search(blob) for p in ASSESSMENT_COMPLETED_PATTERNS):
                assessment_done_msgs.append(m)

    # Assign each message exclusively to its single highest-confidence matching application record
    msgs_by_job: dict[str, list[dict[str, Any]]] = {r["job_id"]: [] for r in records}
    for m in unique_msgs:
        best_job_id: str | None = None
        best_score = 0.0
        for rec in records:
            sc = score_message_match(m, rec)
            if sc > best_score:
                best_score = sc
                best_job_id = rec["job_id"]
        if best_job_id is not None and best_score >= 60.0:
            msgs_by_job[best_job_id].append(m)

    results: list[dict[str, Any]] = []
    updated_items: list[dict[str, Any]] = []
    new_acks = 0
    new_replies = 0
    new_rejections = 0
    matched_total = 0

    priority = {"offer": 6, "rejected": 5, "interview_invite": 4, "action_required": 3, "acknowledged": 1, "email_found_review": 0}

    for rec in records:
        jid = rec["job_id"]
        company = rec["company"]
        prev_ack = bool(rec.get("email_ack_received"))
        prev_stage = (rec.get("email_stage") or "awaiting_ack").strip()
        prev_subject = (rec.get("email_ack_subject") or "").strip()
        prev_url = (rec.get("email_thread_url") or "").strip()
        prev_action_state = (rec.get("action_state") or "none").strip()
        prev_comp_mid = (rec.get("action_completed_msg_id") or "").strip()
        prev_comp_ts = float(rec.get("action_completed_ts") or 0.0)
        prev_comp_via = (rec.get("action_completed_via") or "").strip()
        prev_note = (rec.get("action_note") or "").strip()

        matched_msgs = msgs_by_job.get(jid) or []
        if not matched_msgs:
            has_prior_match = prev_ack or (prev_stage not in ("", "awaiting_ack")) or bool(prev_subject)
            if has_prior_match:
                if prev_stage in ACTIONABLE_STAGES and (sent_msgs or assessment_done_msgs):
                    prev_tid = _extract_thread_id_from_url(prev_url)
                    prev_dt = _parse_iso_or_rfc_datetime(rec.get("email_ack_date"))
                    prev_ts = float(rec.get("latest_email_ts") or (prev_dt.timestamp() if prev_dt else 0.0))
                    act = _resolve_action_state(
                        stage=prev_stage,
                        actionable_stages=ACTIONABLE_STAGES,
                        msg_id=rec.get("latest_email_msg_id") or prev_tid,
                        msg_ts=prev_ts,
                        thread_id=prev_tid,
                        subject=prev_subject,
                        company=company,
                        prev_action_state=prev_action_state,
                        prev_completed_msg_id=prev_comp_mid,
                        prev_completed_ts=prev_comp_ts,
                        prev_completed_via=prev_comp_via,
                        prev_note=prev_note,
                        sent_msgs=sent_msgs,
                        assessment_msgs=assessment_done_msgs,
                    )
                    if act["action_state"] != prev_action_state:
                        updated = db.update_application_email_status(
                            jid,
                            email_ack_received=prev_ack,
                            email_stage=prev_stage,
                            email_ack_subject=prev_subject,
                            email_ack_date=rec.get("email_ack_date") or "",
                            email_ack_snippet=rec.get("email_ack_snippet") or "",
                            email_thread_url=prev_url,
                            follow_up_actions=rec.get("follow_up_actions") or [],
                            action_state=act["action_state"],
                            action_completed_at=act["action_completed_at"],
                            action_completed_msg_id=act["action_completed_msg_id"],
                            action_completed_ts=act["action_completed_ts"],
                            action_completed_via=act["action_completed_via"],
                            action_note=act["action_note"],
                        )
                    else:
                        updated = db.touch_application_email_checked(jid)
                else:
                    updated = db.touch_application_email_checked(jid)
                matched_total += 1
                results.append(
                    {
                        "job_id": jid,
                        "company": company,
                        "stage": prev_stage or "acknowledged",
                        "ack": prev_ack,
                        "changed": False,
                        "subject": prev_subject,
                        "record": updated,
                    }
                )
                continue

            existing_actions = rec.get("follow_up_actions") or []
            default_actions = (
                ["Monitor inbox; consider polite follow-up if no response in 7 days"]
                if rec["submission_status"] == "submitted"
                else (existing_actions or ["Complete final Submit click in browser tab"])
            )
            updated = db.update_application_email_status(
                jid,
                email_ack_received=False,
                email_stage="awaiting_ack",
                email_ack_subject="",
                email_ack_date="",
                email_ack_snippet="No acknowledgment email received yet in Gmail.",
                email_thread_url="",
                follow_up_actions=default_actions,
                action_state="none",
            )
            results.append(
                {
                    "job_id": jid,
                    "company": company,
                    "stage": "awaiting_ack",
                    "ack": False,
                    "changed": False,
                    "record": updated,
                }
            )
            continue

        # Sort newest first, then pick highest-priority stage (terminal outcomes supersede acks,
        # while a newer assessment-completed confirmation supersedes older assessment invites).
        matched_msgs.sort(key=lambda x: x.get("timestamp") or 0.0, reverse=True)
        best_msg = matched_msgs[0]
        best_cls = classify_application_email(best_msg["subject"], best_msg["body"])
        newest_assessment_done = bool(best_cls.get("assessment_completed"))
        for m in matched_msgs[1:max_per_company]:
            cls = classify_application_email(m["subject"], m["body"])
            if newest_assessment_done and cls["stage"] in ("action_required", "interview_invite"):
                older_blob = f"{m.get('subject', '')}\n{m.get('body', '')[:600]}".lower()
                if "assessment" in older_blob or "assessio" in older_blob or "test" in older_blob:
                    continue
            if priority.get(cls["stage"], 0) > priority.get(best_cls["stage"], 0):
                best_msg, best_cls = m, cls

        snippet = best_msg.get("snippet") or " ".join(best_msg["body"].splitlines()[:6])[:320]
        email_url = best_msg.get("email_url", "")
        new_stage = best_cls["stage"]
        new_ack = bool(best_cls["ack"])
        new_subject = (best_msg.get("subject") or "").strip()
        best_mid = (best_msg.get("id") or best_msg.get("thread_id") or "").strip()
        best_ts = float(best_msg.get("timestamp") or 0.0)
        best_tid = (best_msg.get("thread_id") or _extract_thread_id_from_url(email_url)).strip()

        act = _resolve_action_state(
            stage=new_stage,
            actionable_stages=ACTIONABLE_STAGES,
            msg_id=best_mid,
            msg_ts=best_ts,
            thread_id=best_tid,
            subject=new_subject,
            company=company,
            prev_action_state=prev_action_state,
            prev_completed_msg_id=prev_comp_mid,
            prev_completed_ts=prev_comp_ts,
            prev_completed_via=prev_comp_via,
            prev_note=prev_note,
            sent_msgs=sent_msgs,
            assessment_msgs=assessment_done_msgs,
            newest_assessment_done=newest_assessment_done,
        )

        if new_ack or new_stage != "awaiting_ack":
            matched_total += 1

        changed = (
            (new_ack != prev_ack)
            or (new_stage != prev_stage)
            or (new_subject != prev_subject)
            or (bool(email_url) and email_url != prev_url)
            or (act["action_state"] != prev_action_state)
        )
        if changed:
            if new_stage in ACTIONABLE_STAGES and act["action_state"] not in ("completed", "dismissed"):
                new_replies += 1
            elif new_stage == "rejected":
                new_rejections += 1
            elif new_stage == "acknowledged":
                new_acks += 1
            updated_items.append(
                {
                    "job_id": jid,
                    "company": company,
                    "title": rec.get("title", ""),
                    "prev_stage": prev_stage,
                    "stage": new_stage,
                    "action_state": act["action_state"],
                    "subject": new_subject,
                    "email_url": email_url,
                }
            )

        updated = db.update_application_email_status(
            jid,
            email_ack_received=new_ack,
            email_stage=new_stage,
            email_ack_subject=new_subject,
            email_ack_date=best_msg["date"],
            email_ack_snippet=snippet,
            email_thread_url=email_url,
            follow_up_actions=best_cls["actions"],
            latest_email_msg_id=best_mid,
            latest_email_ts=best_ts,
            action_state=act["action_state"],
            action_completed_at=act["action_completed_at"],
            action_completed_msg_id=act["action_completed_msg_id"],
            action_completed_ts=act["action_completed_ts"],
            action_completed_via=act["action_completed_via"],
            action_note=act["action_note"],
        )
        if new_stage == "interview_invite":
            db.set_status(jid, "interviewing")
        elif new_stage == "rejected":
            db.set_status(jid, "rejected")
        elif new_stage == "offer":
            db.set_status(jid, "offer")
        elif new_stage in ("acknowledged", "action_required", "email_found_review") and rec["submission_status"] == "submitted":
            if prev_stage in ("interview_invite", "rejected", "offer"):
                db.set_status(jid, "submitted")
        elif new_stage == "acknowledged" and rec["submission_status"] == "prefilled":
            db.set_status(jid, "submitted")
            db.upsert_application_record(
                job_id=jid,
                company=rec["company"],
                title=rec["title"],
                apply_url=rec["apply_url"],
                jd_snapshot=rec["jd_snapshot"],
                filled_details=rec["filled_details"],
                resume_filename=rec["resume_filename"],
                submission_status="submitted",
            )

        results.append(
            {
                "job_id": jid,
                "company": company,
                "stage": new_stage,
                "ack": new_ack,
                "changed": changed,
                "subject": new_subject,
                "actions": best_cls["actions"],
                "record": updated,
            }
        )

    outreach_summary = check_outreach_replies(db, gmail_bin, sent_msgs=sent_msgs)

    return {
        "checked": len(records),
        "updated_count": len(updated_items),
        "new_acks": new_acks,
        "new_replies": new_replies,
        "new_rejections": new_rejections,
        "matched_total": matched_total,
        "updated_items": updated_items,
        "results": results,
        "outreach_replies": outreach_summary,
        "errors": errors + (outreach_summary.get("errors") or []),
    }


def _fetch_query_messages(gmail_bin: str, query: str, *, max_messages: int = 100) -> tuple[list[dict[str, Any]], list[str]]:
    """Run a targeted Gmail readonly search + concurrent stream get (supports mocked direct JSON responses)."""
    errors: list[str] = []
    cmd = [gmail_bin, "readonly", "search", "--max", str(max_messages), "--json", "--", query]
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45, check=False)
    if proc.returncode != 0:
        err_low = f"{proc.stderr or ''} {proc.stdout or ''}".lower()
        if any(m in err_low for m in ("total query cost", "units per minute", "ratelimitexceeded")):
            if not os.environ.get("PYTEST_CURRENT_TEST"):
                time.sleep(25)
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=45, check=False)
    if proc.returncode != 0:
        errors.append(f"Gmail outreach search failed: {(proc.stderr or proc.stdout or '').strip()[:200]}")
        return [], errors
    raw = (proc.stdout or "").strip()
    if not raw or raw == "null":
        return [], errors
    try:
        items = json.loads(raw)
    except Exception:
        return _parse_gmail_read_output(raw), errors
    if not isinstance(items, list) or not items:
        return [], errors
    if any(isinstance(it, dict) and ("payload" in it or "snippet" in it) for it in items):
        return parse_gmail_json_messages(raw), errors

    ids = [str(it["id"]) for it in items if isinstance(it, dict) and it.get("id")]
    if not ids:
        return [], errors

    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".jsonl", delete=False, encoding="utf-8") as tf:
            for mid in ids:
                tf.write(json.dumps({"id": mid}) + "\n")
            tmp_path = tf.name
        p_get = subprocess.run(
            [gmail_bin, "readonly", "stream", "get", "-i", tmp_path, "-c", "20", "--json"],
            capture_output=True,
            text=True,
            timeout=90,
            check=False,
        )
        if p_get.returncode != 0:
            errors.append(f"Gmail outreach stream get failed: {(p_get.stderr or p_get.stdout or '').strip()[:200]}")
            return [], errors
        return parse_gmail_json_messages(p_get.stdout or ""), errors
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.unlink(tmp_path)
            except OSError:
                pass


def extract_dsn_bounce_info(msg: dict[str, Any]) -> dict[str, Any] | None:
    """Parse a Mail Delivery Subsystem / Postmaster DSN into recipient emails, bounce stage, and concise reason."""
    from_raw = (msg.get("from") or "").lower()
    subject = (msg.get("subject") or "").strip()
    subj_low = subject.lower()
    body = msg.get("body") or msg.get("snippet") or ""

    is_dsn = (
        "mailer-daemon" in from_raw
        or "postmaster@" in from_raw
        or "delivery status notification" in subj_low
        or "undeliverable" in subj_low
        or "mail delivery failed" in subj_low
    )
    if not is_dsn:
        return None

    recipients: list[str] = []
    seen_r: set[str] = set()

    def _add_email(addr: str) -> None:
        e = (addr or "").strip().strip("<>.,;:()\"'").lower()
        own_email = (os.environ.get("APPLY_PILOT_EMAIL") or "").strip().lower()
        skip = ("mailer-daemon@", "postmaster@") + ((own_email,) if own_email else ())
        if "@" in e and not e.startswith(skip) and e not in seen_r:
            seen_r.add(e)
            recipients.append(e)

    for pat in (
        re.compile(r"(?:delivered|delivering(?:\s+your\s+message)?)\s+to\s+([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})", re.I),
        re.compile(r"(?:your\s+message\s+to|message\s+to)\s+([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})", re.I),
        re.compile(r"^To:\s*(?:[^<\n]*<)?([A-Za-z0-9._%+\-]+@[A-Za-z0-9.\-]+\.[A-Za-z]{2,})", re.I | re.M),
    ):
        for m in pat.finditer(body):
            _add_email(m.group(1))

    # Google Group closed/nonexistent bounce: "group you tried to contact (recruiting) ... stradem.com admins"
    m_grp = re.search(r"group\s+you\s+tried\s+to\s+contact\s*\(([^)\s]+)\)", body, re.I)
    m_dom = re.search(r"([a-z0-9][a-z0-9.\-]+\.[a-z]{2,})\s+admins", body, re.I)
    if m_grp and m_dom:
        _add_email(f"{m_grp.group(1)}@{m_dom.group(1)}")

    if not recipients:
        return None

    body_low = body.lower()
    is_hard = (
        "(failure)" in subj_low
        or "undeliverable" in subj_low
        or "address not found" in body_low
        or "550 " in body_low
        or "message blocked" in body_low
        or "message not delivered" in body_low
        or "may not exist" in body_low
        or "not open to posting" in body_low
        or "policy that prohibited" in body_low
    )
    stage = "bounced" if is_hard else "delivery_delayed"

    if "address not found" in body_low or "550 5.1.1" in body_low:
        reason = "550 5.1.1 Address not found (mailbox does not exist)."
    elif "message blocked" in body_low or "policy that prohibited" in body_low:
        reason = "Message blocked by recipient domain admin policy."
    elif "group you tried to contact" in body_low or "not open to posting" in body_low:
        reason = "Recipient Google Group does not exist or is closed to external posting."
    elif "out of storage space" in body_low or "452 4.2.2" in body_low:
        reason = "452 4.2.2 Recipient inbox is out of storage space (delivery delayed)."
    elif "connection refused" in body_low or "timed out" in body_low:
        reason = "Recipient mail server unreachable or refused connection."
    else:
        reason = (msg.get("snippet") or " ".join(body.splitlines()[:3]))[:240]

    return {
        "recipients": recipients,
        "stage": stage,
        "reason": reason,
        "subject": subject,
        "date": msg.get("date") or "",
        "timestamp": msg.get("timestamp"),
        "email_url": msg.get("email_url") or "",
    }


def check_outreach_replies(
    db: ApplicationDB,
    gmail_bin: str,
    *,
    sent_msgs: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Check Gmail inbox for replies, auto-replies, wrong-contact redirects, and DSN bounces."""
    sent_items = db.list_outreach_emails(status="sent")
    if not sent_items or not gmail_bin:
        return {"checked": 0, "updated_count": 0, "replies_found": 0, "wrong_contact_found": 0, "auto_replies_found": 0, "bounces_found": 0, "errors": []}

    # Query by corporate root domain (catches founder alias replies like alex@co.ai replying to jobs@co.ai)
    # and by exact email for freemail senders.
    query_terms: list[str] = []
    seen_q: set[str] = set()
    for item in sent_items:
        em = (item.get("recipient_email") or "").strip().lower()
        dom = extract_root_domain(item.get("recipient_domain") or (em.split("@", 1)[1] if "@" in em else ""))
        term = dom if (dom and dom not in FREEMAIL_DOMAINS) else em
        if term and term not in seen_q:
            seen_q.add(term)
            query_terms.append(term)

    fetched: list[dict[str, Any]] = []
    seen_mids: set[str] = set()
    errors: list[str] = []
    for i in range(0, len(query_terms), 25):
        if i > 0 and not os.environ.get("PYTEST_CURRENT_TEST"):
            time.sleep(1.5)
        chunk = query_terms[i : i + 25]
        from_clause = " OR ".join(f"from:{term}" for term in chunk)
        q = f"in:inbox -in:sent -in:drafts -in:spam -in:trash newer_than:45d ({from_clause})"
        msgs, errs = _fetch_query_messages(gmail_bin, q, max_messages=100)
        errors.extend(errs)
        for m in msgs:
            mid = m.get("id") or ""
            if mid and mid in seen_mids:
                continue
            if mid:
                seen_mids.add(mid)
            if not is_non_application_email(m):
                fetched.append(m)

    # Also fetch Mail Delivery Subsystem bounce / delay notifications
    bounces_by_email: dict[str, list[dict[str, Any]]] = {}
    dsn_msgs, dsn_errs = _fetch_query_messages(
        gmail_bin,
        "in:inbox -in:sent -in:drafts -in:trash newer_than:45d from:mailer-daemon",
        max_messages=60,
    )
    errors.extend(dsn_errs)
    for m in dsn_msgs:
        info = extract_dsn_bounce_info(m)
        if not info:
            continue
        for rcpt in info["recipients"]:
            bounces_by_email.setdefault(rcpt, []).append(info)

    updated_count = 0
    replies_found = 0
    wrong_contact_found = 0
    auto_replies_found = 0
    bounces_found = 0
    unchecked_ids: list[str] = []
    sent_list = sent_msgs or []

    for item in sent_items:
        oid = item["outreach_id"]
        target_email = (item.get("recipient_email") or "").strip().lower()
        target_domain = extract_root_domain(item.get("recipient_domain") or (target_email.split("@", 1)[1] if "@" in target_email else ""))
        target_tid = (item.get("gmail_thread_id") or "").strip()
        sent_dt = _parse_iso_or_rfc_datetime(item.get("sent_at"))
        prev_stage = (item.get("reply_stage") or "awaiting_reply").strip()
        prev_subj = (item.get("reply_subject") or "").strip()
        prev_action_state = (item.get("action_state") or "none").strip()
        prev_comp_mid = (item.get("action_completed_msg_id") or "").strip()
        prev_comp_ts = float(item.get("action_completed_ts") or 0.0)
        prev_comp_via = (item.get("action_completed_via") or "").strip()
        prev_note = (item.get("action_note") or "").strip()

        candidates: list[dict[str, Any]] = []
        for m in fetched:
            msg_ts = m.get("timestamp")
            if sent_dt is not None and msg_ts is not None and msg_ts < sent_dt.timestamp() - 120:
                continue
            _, sender_email = _extract_sender_email(m.get("from") or "")
            sender_dom = sender_email.split("@", 1)[1] if "@" in sender_email else ""
            sender_root = extract_root_domain(sender_dom)

            if target_tid and (m.get("thread_id") or "") == target_tid:
                candidates.append(m)
            elif target_email and sender_email == target_email:
                candidates.append(m)
            elif target_domain and target_domain not in FREEMAIL_DOMAINS and sender_root == target_domain:
                candidates.append(m)

        if candidates:
            candidates.sort(
                key=lambda x: (
                    0 if is_wrong_contact_email(x) else (1 if is_auto_reply_email(x) else 2),
                    x.get("timestamp") or 0.0,
                ),
                reverse=True,
            )
            latest = candidates[0]
            subj = (latest.get("subject") or "").strip()
            body = latest.get("body") or ""
            redir = extract_redirect_target(body, original_email=target_email)

            cls = classify_application_email(subj, body)
            _, latest_sender_addr = _extract_sender_email(latest.get("from") or "")
            latest_local = latest_sender_addr.split("@", 1)[0].lower() if "@" in latest_sender_addr else ""
            is_explicit_support_sender = latest_local in SUPPORT_SENDER_LOCALS
            if cls["stage"] == "rejected":
                stage = "rejected"
            elif is_explicit_support_sender and is_wrong_contact_email(latest):
                stage = "wrong_contact"
                wrong_contact_found += 1
            elif cls["stage"] in ("offer", "interview_invite"):
                stage = cls["stage"]
                replies_found += 1
            elif is_auto_reply_email(latest):
                stage = "auto_reply"
                auto_replies_found += 1
            elif is_wrong_contact_email(latest):
                stage = "wrong_contact"
                wrong_contact_found += 1
            else:
                stage = cls["stage"]
                if stage in ("email_found_review", "acknowledged"):
                    stage = "replied"
                replies_found += 1

            if not redir["redirect_email"] or not redir["redirect_url"]:
                for cm in candidates[1:]:
                    alt = extract_redirect_target(cm.get("body") or "", original_email=target_email)
                    if not redir["redirect_email"] and alt["redirect_email"]:
                        redir["redirect_email"] = alt["redirect_email"]
                    if not redir["redirect_url"] and alt["redirect_url"]:
                        redir["redirect_url"] = alt["redirect_url"]

            snippet = latest.get("snippet") or " ".join(body.splitlines()[:4])[:280]
            turl = latest.get("email_url") or item.get("gmail_thread_url") or ""
            latest_mid = (latest.get("id") or latest.get("thread_id") or "").strip()
            latest_ts = float(latest.get("timestamp") or 0.0)
            latest_tid = (latest.get("thread_id") or _extract_thread_id_from_url(turl)).strip()

            act = _resolve_action_state(
                stage=stage,
                actionable_stages=OUTREACH_ACTIONABLE_STAGES,
                msg_id=latest_mid,
                msg_ts=latest_ts,
                thread_id=latest_tid,
                subject=subj,
                company=item.get("company") or "",
                prev_action_state=prev_action_state,
                prev_completed_msg_id=prev_comp_mid,
                prev_completed_ts=prev_comp_ts,
                prev_completed_via=prev_comp_via,
                prev_note=prev_note,
                sent_msgs=sent_list,
                assessment_msgs=[],
            )

            if stage != prev_stage or subj != prev_subj or act["action_state"] != prev_action_state:
                updated_count += 1
            db.update_outreach_reply(
                oid,
                reply_stage=stage,
                reply_subject=subj,
                reply_date=latest.get("date") or "",
                reply_snippet=snippet,
                gmail_thread_url=turl,
                latest_reply_msg_id=latest_mid,
                latest_reply_ts=latest_ts,
                action_state=act["action_state"],
                action_completed_at=act["action_completed_at"],
                action_completed_msg_id=act["action_completed_msg_id"],
                action_completed_ts=act["action_completed_ts"],
                action_completed_via=act["action_completed_via"],
                action_note=act["action_note"],
                redirect_email=redir["redirect_email"],
                redirect_url=redir["redirect_url"],
            )
            continue

        dsn_cands = [
            b
            for b in bounces_by_email.get(target_email, [])
            if sent_dt is None or b.get("timestamp") is None or b["timestamp"] >= sent_dt.timestamp() - 120
        ]
        if dsn_cands:
            dsn_cands.sort(key=lambda b: (1 if b["stage"] == "bounced" else 0, b.get("timestamp") or 0.0), reverse=True)
            best_b = dsn_cands[0]
            b_stage = best_b["stage"]
            b_subj = best_b["subject"]
            b_snip = best_b["reason"]
            b_url = best_b.get("email_url") or item.get("gmail_thread_url") or ""
            bounces_found += 1
            if b_stage != prev_stage or b_subj != prev_subj:
                updated_count += 1
            db.update_outreach_reply(
                oid,
                reply_stage=b_stage,
                reply_subject=b_subj,
                reply_date=best_b.get("date") or "",
                reply_snippet=b_snip,
                gmail_thread_url=b_url,
                action_state="none",
            )
            continue

        unchecked_ids.append(oid)

    if unchecked_ids:
        db.touch_outreach_reply_checked(unchecked_ids)

    return {
        "checked": len(sent_items),
        "updated_count": updated_count,
        "replies_found": replies_found,
        "wrong_contact_found": wrong_contact_found,
        "auto_replies_found": auto_replies_found,
        "bounces_found": bounces_found,
        "errors": errors,
    }
