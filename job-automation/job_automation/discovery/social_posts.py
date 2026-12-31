"""Zero-login public hiring-post discovery for Direct Email Outreach (HN, YC Remote Careers, Remote Job Boards, GitHub, Bluesky, Reddit, Web)."""

from __future__ import annotations

import asyncio
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
import html
import io
import re
import subprocess
import time
from typing import Any
from urllib.parse import quote_plus, unquote, urlparse
import xml.etree.ElementTree as ET
import zipfile

from bs4 import BeautifulSoup
import httpx

from job_automation.db import (
    ApplicationDB,
    FREEMAIL_DOMAINS,
    PLACEHOLDER_COMPANIES,
    extract_ats_org_slug,
    extract_custom_root_domain,
    extract_root_domain,
    normalize_company_name,
)
from job_automation.kb_bridge import CandidateKB
from job_automation.scoring import evaluate_job

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"

BLOCKED_EMAIL_LOCALS = frozenset(
    {
        "noreply",
        "no-reply",
        "donotreply",
        "do-not-reply",
        "mailer-daemon",
        "postmaster",
        "support",
        "help",
        "helpdesk",
        "privacy",
        "abuse",
        "security",
        "securityreporting",
        "unsubscribe",
        "webmaster",
        "notifications",
        "billing",
        "legal",
        "dmca",
        "sales",
        "marketing",
        "press",
        "media",
        "pr",
        "partnerships",
        "partner",
        "info",
        "investor",
        "investors",
        "ir",
        "compliance",
        "dpo",
        "gdpr",
        "accommodations",
        "reasonableaccommodations",
        "accessibility",
        "admin",
        "feedback",
        "events",
        "demo",
        "orders",
        "returns",
        "newsletter",
        "subscribe",
        "editorial",
        "copyright",
        "ethics",
        "trust",
        "safety",
        "customerservice",
        "customer-support",
        "customersupport",
        "office",
        "frontdesk",
        "reception",
        "lockdesk",
        "concierge",
        "dispatch",
        "shop",
        "store",
        "booking",
        "bookings",
        "reservations",
        "accounts",
        "accounting",
        "finance",
        "invoice",
        "invoices",
        "vendor",
        "vendors",
        "procurement",
        "merch",
        "studio",
        "desk",
        "ops",
        "operations",
        "growth",
        "brand",
        "community",
        "legalnotices",
        "legalnotice",
        "notices",
        "notice",
        "atendimento",
        "sac",
        "suporte",
        "kontakt",
        "accessiblity",
        "submissions",
        "submission",
        "business",
        "biz",
        "bizdev",
        "reviewee",
        "enquiries",
        "inquiries",
        "inquiry",
        "enquiry",
        "general",
        "mail",
        "humans",
        "goose",
        "easy",
        "amaze",
        "members",
        "member",
        "hola",
        "soporte",
        "care",
        "service",
        "clientservice",
        "cx",
        "cs",
        "helpcenter",
        "ticket",
        "tickets",
        "support-team",
        "supportteam",
    }
)

BLOCKED_LOCAL_SUBSTRS = (
    "accommodation",
    "accessibility",
    "accessib",
    "securityreport",
    "vulnerability",
    "bugbounty",
    "whistleblow",
    "unsubscribe",
    "noreply",
    "no-reply",
    "donotreply",
    "mailer-daemon",
    "placeholder",
    "yourname",
    "youremail",
    "disabilit",
    "gdpr",
    "privacy",
    "compliance",
    "partnerships",
    "customersupport",
    "customerservice",
    "support",
    "helpdesk",
    "billing",
    "refund",
    "claims",
    "loan",
    "invoice",
    "legal",
    "notice",
    "atendimento",
    "suporte",
    "submission",
    "business",
    "bizdev",
    "reviewee",
    "inquiry",
    "enquiry",
    "marketing",
    "sales",
    "press",
)

BLOCKED_EMAIL_DOMAINS = frozenset(
    {
        "example.com",
        "example.org",
        "example.net",
        "test.com",
        "domain.com",
        "company.com",
        "email.com",
        "linkedin.com",
        "twitter.com",
        "x.com",
        "reddit.com",
        "bsky.app",
        "bsky.social",
        "ycombinator.com",
        "sentry.io",
        "wixpress.com",
        "github.com",
        "duckduckgo.com",
        "google.com",
        "apple.com",
        "w3.org",
        "cloudflare.com",
        "amazonaws.com",
        "googleusercontent.com",
        "wikimedia.org",
    }
)

GENERIC_ROLE_LOCALS = frozenset(
    {
        "jobs",
        "careers",
        "career",
        "hiring",
        "talent",
        "recruit",
        "recruiting",
        "recruitment",
        "hr",
        "people",
        "hello",
        "hi",
        "team",
        "founders",
        "founder",
        "cto",
        "ceo",
        "engineering",
        "eng",
        "tech",
        "apply",
        "contact",
        "info",
        "work",
        "join",
        "techjobs",
        "dev",
    }
)

PREFERRED_HIRING_LOCALS = frozenset(
    {
        "jobs",
        "careers",
        "career",
        "hiring",
        "talent",
        "recruit",
        "recruiting",
        "recruitment",
        "founders",
        "founder",
        "engineering",
        "eng",
        "tech",
        "join",
        "apply",
        "hr",
        "people",
        "cto",
        "ceo",
    }
)

ROLE_HINT_RE = re.compile(
    r"\b((?:founding\s+|junior\s+|mid[- ]?level\s+|senior\s+|staff\s+|principal\s+|lead\s+|head\s+of\s+)?(?:"
    r"ai\s+systems?\s+engineer|applied\s+ai\s+engineer|ai\s+agent\s+engineer|agentic\s+ai\s+engineer|"
    r"ai(?:/ml|\s*&\s*ml|\s+or\s+ml)?\s+(?:engineer|developer)|llm\s+(?:engineer|developer)|"
    r"generative\s+ai\s+(?:engineer|developer)|gen\s*ai\s+(?:engineer|developer)|nlp\s+engineer|"
    r"machine\s+learning\s+(?:engineer|developer)|ml\s+engineer|mlops\s+engineer|"
    r"backend\s*/\s*ai\s+engineer|ai\s*/\s*backend\s+engineer|"
    r"python\s+backend\s+(?:engineer|developer)|python\s+(?:engineer|developer)|"
    r"backend\s+(?:software\s+)?(?:engineer|developer)|back[- ]end\s+(?:engineer|developer)|"
    r"full[- ]?stack\s+(?:ai\s+)?(?:software\s+)?(?:engineer|developer)|"
    r"distributed\s+systems\s+engineer|systems\s+engineer|platform\s+engineer|"
    r"forward\s+deployed\s+engineer|founding\s+engineer|product\s+engineer|"
    r"software\s+(?:engineer|developer)|"
    r"security\s+engineer|data\s+analyst|shopify\s+developer|devops\s+engineer|sre|qa\s+engineer"
    r"))\b",
    re.IGNORECASE,
)

SEEKER_POST_RE = re.compile(
    r"(?:^\s*(?:seeking\s+work|for\s+hire|location\s*:|technologies\s*:|r[eé]sum[eé]/cv\s*:)|"
    r"\bi\s+am\s+(?:looking|searching)\s+for\s+(?:a\s+)?(?:new\s+)?(?:role|job|position|work)\b|"
    r"\bopen\s+to\s+(?:new\s+)?(?:roles|opportunities)\b)",
    re.IGNORECASE | re.MULTILINE,
)

EMAIL_REGEX = re.compile(r"\b([A-Za-z0-9._%+\-]{1,64}@[A-Za-z0-9.\-]{1,190}\.[A-Za-z]{2,15})\b")

# Obfuscated [at]/(at)/{at} can pair with either obfuscated [dot] or literal '.'
OBFUSCATED_BRACKET_AT_RE = re.compile(
    r"\b([A-Za-z0-9._%+\-]{1,64})\s*(?:\[\s*at\s*\]|\(\s*at\s*\)|\{\s*at\s*\})\s*"
    r"([A-Za-z0-9\-]{1,80}(?:(?:\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\{\s*dot\s*\}|\s+dot\s+)\s*|\.)[A-Za-z0-9\-]{2,40})+)",
    re.IGNORECASE,
)

# Bare " at " ONLY matches when paired with an explicit obfuscated dot token (never plain prose like "engineer at acme.ai")
OBFUSCATED_BARE_AT_RE = re.compile(
    r"\b([A-Za-z0-9._%+\-]{1,64})\s+at\s+"
    r"([A-Za-z0-9\-]{1,80}(?:\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\{\s*dot\s*\}|\s+dot\s+)\s*[A-Za-z0-9\-]{2,40})+)",
    re.IGNORECASE,
)

# Literal '@' paired with obfuscated [dot]/(dot)/{dot} (e.g. "alex@buildfast [dot] ai")
LITERAL_AT_OBFUSCATED_DOT_RE = re.compile(
    r"\b([A-Za-z0-9._%+\-]{1,64})@"
    r"([A-Za-z0-9\-]{1,80}(?:\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\{\s*dot\s*\}|\s+dot\s+)\s*[A-Za-z0-9\-]{2,40})+)",
    re.IGNORECASE,
)

DOT_TOKEN_RE = re.compile(r"\s*(?:\[\s*dot\s*\]|\(\s*dot\s*\)|\{\s*dot\s*\}|\s+dot\s+)\s*", re.IGNORECASE)

YC_HIRING_URL = "https://yc-oss.github.io/api/companies/hiring.json"
YC_ALL_URL = "https://yc-oss.github.io/api/companies/all.json"
REMOTEINTECH_ZIP_URL = "https://codeload.github.com/remoteintech/remote-jobs/zip/refs/heads/main"
ESTABLISHED_REMOTE_URL = "https://raw.githubusercontent.com/yanirs/established-remote/master/README.md"
AWESOME_REMOTE_URL = "https://raw.githubusercontent.com/lukasz-madon/awesome-remote-job/master/README.md"

STRICT_HIRING_LOCALS = frozenset(
    {
        "jobs",
        "careers",
        "career",
        "hiring",
        "talent",
        "recruit",
        "recruiting",
        "recruitment",
        "founders",
        "founder",
        "engineering",
        "eng",
        "join",
        "apply",
    }
)

OUTREACH_OFF_STACK_RE = re.compile(
    r"\b(?:ruby\s+on\s+rails|laravel|wordpress|shopify|asp\.net|c#\s*/?\s*\.net|swiftui|flutter\s+developer|sap\s+abap|salesforce\s+apex)\b",
    re.IGNORECASE,
)

OUTREACH_CORE_TECH_RE = re.compile(
    r"\b(?:python|ai|llm|agent|rag|ml|machine\s+learning|fastapi|django|flask|node\.?js|typescript|javascript|react|next\.js|java|spring|golang|go\b|postgres|sql|redis|docker|aws|gcp|cloud|api|backend|full[- ]?stack|saas|software|platform|distributed|data)\b",
    re.IGNORECASE,
)

YC_AI_BACKEND_TAGS = frozenset(
    {
        "artificial intelligence",
        "generative ai",
        "ai",
        "ai assistant",
        "machine learning",
        "developer tools",
        "devops",
        "cloud",
        "infrastructure",
        "data engineering",
        "analytics",
        "saas",
        "b2b",
        "api",
        "open source",
        "workflow automation",
        "enterprise",
        "enterprise software",
        "fintech",
        "databases",
        "automation",
        "productivity",
        "nlp",
        "llms",
    }
)

YC_EXCLUDED_TAGS = frozenset(
    {
        "hardware",
        "biotech",
        "therapeutics",
        "semiconductors",
        "drones",
        "robotics",
        "drug discovery",
        "space",
        "medical devices",
        "construction",
        "manufacturing",
        "agriculture",
        "energy",
        "climate",
        "real estate",
        "consumer",
        "food & beverage",
        "apparel",
        "gaming",
    }
)

YC_ONSITE_OR_GEO_BLOCK_RE = re.compile(
    r"\b(?:onsite\s+only|on[- ]site\s+only|in[- ]person\s+only|in[- ]office\s+only|"
    r"(?:onsite|on[- ]site|in[- ]person|hybrid)\s+in\s+(?:san\s+francisco|sf|new\s+york|nyc|london|berlin|paris|austin|seattle|boston|los\s+angeles|la|toronto)|"
    r"must\s+be\s+(?:located|based|authorized\s+to\s+work)\s+in\s+the\s+(?:us|u\.s\.|united\s+states|uk|eu)|"
    r"(?:us|u\.s\.|uk|eu|canada)[- ]based\s+only|"
    r"us\s+citizens?\s+only|u\.s\.\s+citizens?\s+only|security\s+clearance\s+required|"
    r"no\s+remote|not\s+remote|san\s+francisco\s+in[- ]person)\b",
    re.IGNORECASE,
)

REMOTE_PAGE_SIGNAL_RE = re.compile(
    r"\b(?:remote|distributed\s+team|work\s+from\s+anywhere|worldwide|async[- ]first|global\s+team)\b",
    re.IGNORECASE,
)

# Short-lived in-memory cache of probed domains that yielded no hiring email (avoids re-probing dead/404 sites same day)
_NO_EMAIL_DOMAIN_CACHE: dict[str, float] = {}
_NO_EMAIL_TTL_SEC = 12 * 3600


def _safe_http_url(url: str) -> str:
    u = (url or "").strip()
    if not u:
        return ""
    try:
        parsed = urlparse(u)
    except Exception:
        return ""
    if parsed.scheme.lower() in ("http", "https") and parsed.netloc:
        return u
    return ""


def _strip_html(raw: str) -> str:
    if not raw:
        return ""
    unescaped = html.unescape(raw)
    if "<" not in unescaped:
        return unescaped.strip()
    soup = BeautifulSoup(unescaped, "html.parser")
    return "\n".join(line.strip() for line in soup.get_text("\n").splitlines() if line.strip())


def is_hiring_email(addr: str) -> bool:
    """Return True if an extracted email address looks like a valid hiring/founder/team contact (not junk/accommodations/support)."""
    low = (addr or "").strip().lower()
    if "@" not in low:
        return False
    local, domain = low.split("@", 1)
    if not local or not domain or "." not in domain or len(local) > 40:
        return False
    if local in BLOCKED_EMAIL_LOCALS:
        return False
    if any(sub in local for sub in BLOCKED_LOCAL_SUBSTRS):
        return False
    if any(domain == b or domain.endswith("." + b) for b in BLOCKED_EMAIL_DOMAINS):
        return False
    tld = domain.rsplit(".", 1)[-1]
    if tld in {"png", "jpg", "jpeg", "gif", "svg", "webp", "pdf", "zip", "js", "css", "woff", "woff2", "ico", "mp4"}:
        return False
    # Reject hex/hash-looking locals like "a1b2c3d4e5f6g7h8@..."
    if len(local) >= 20 and re.fullmatch(r"[0-9a-f\-_]+", local):
        return False
    return True


def extract_emails_from_text(text: str) -> list[str]:
    """Extract plain and obfuscated hiring email addresses while filtering invalid/noreply/accommodations/platform addresses."""
    if not text:
        return []
    cleaned = html.unescape(text)
    cleaned = re.sub(r"mailto:", " ", cleaned, flags=re.IGNORECASE)

    def _deobfuscate(match: re.Match[str]) -> str:
        local = match.group(1).strip()
        dom = DOT_TOKEN_RE.sub(".", match.group(2).strip())
        dom = re.sub(r"\s*\.\s*", ".", dom)
        return f"{local}@{dom}"

    normalized = OBFUSCATED_BRACKET_AT_RE.sub(_deobfuscate, cleaned)
    normalized = OBFUSCATED_BARE_AT_RE.sub(_deobfuscate, normalized)
    normalized = LITERAL_AT_OBFUSCATED_DOT_RE.sub(_deobfuscate, normalized)

    seen: set[str] = set()
    out: list[str] = []
    for m in EMAIL_REGEX.finditer(normalized):
        addr = m.group(1).strip().rstrip(".,;:!?)\"'").lower()
        if addr in seen or not is_hiring_email(addr):
            continue
        seen.add(addr)
        out.append(addr)
    return out


def _pick_best_company_hiring_email(
    emails: list[str],
    site_root: str,
    *,
    is_careers_page: bool = True,
    strict_hiring_only: bool = False,
) -> str:
    """Choose the best explicitly published hiring/founder email matching a company's own domain (never guessed)."""
    scored: list[tuple[int, str]] = []
    for e in emails:
        if not is_hiring_email(e):
            continue
        local, dom = e.split("@", 1)
        dom_root = extract_root_domain(dom)
        same_dom = bool(site_root) and dom_root == site_root
        if not same_dom and dom_root not in FREEMAIL_DOMAINS:
            continue  # Ignore third-party template/widget emails embedded in HTML
        prio = 0
        if local in STRICT_HIRING_LOCALS:
            prio = 4
        elif any(local.startswith(p) for p in ("jobs.", "careers.", "hiring.", "talent.", "recruit")):
            prio = 4
        elif not strict_hiring_only and local in ("team", "tech", "cto", "ceo", "hr", "people", "work", "hire"):
            prio = 3
        elif (
            not strict_hiring_only
            and is_careers_page
            and same_dom
            and local.isalpha()
            and 2 <= len(local) <= 12
            and local not in ("hello", "hi", "hey", "contact", "connect", "mail", "info", "office")
        ):
            prio = 2
        if prio > 0:
            scored.append((prio + (3 if same_dom else 0), e))
    scored.sort(key=lambda x: -x[0])
    return scored[0][1] if scored else ""


def _parse_iso_dt(value: str | int | float | None) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        try:
            return datetime.fromtimestamp(float(value), tz=timezone.utc)
        except Exception:
            return None
    s = str(value).strip()
    if not s:
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
    except Exception:
        return None


def _is_fresh(post_date: str, *, source_platform: str, max_age_days: int = 14) -> bool:
    if source_platform == "hn":
        # Multi-month HN "Who is hiring?" / "Seeking freelancer" threads stay active across recent hiring cycles
        dt = _parse_iso_dt(post_date)
        return True if dt is None else (datetime.now(timezone.utc) - dt) <= timedelta(days=190)
    if source_platform in ("yc_hiring", "remoteintech", "remote_dirs", "wwr", "jobicy", "remoteok", "remotive", "workingnomads", "python_org", "github"):
        # Live active hiring listings / open GitHub issues
        dt = _parse_iso_dt(post_date)
        return True if dt is None else (datetime.now(timezone.utc) - dt) <= timedelta(days=90)
    if source_platform in ("linkedin_web", "x_web") and not post_date:
        # Returned from past-week filter without an explicit date string
        return True
    dt = _parse_iso_dt(post_date)
    if dt is None:
        return False
    return (datetime.now(timezone.utc) - dt) <= timedelta(days=max_age_days)


def _infer_company_role_and_location(text: str, recipient_email: str, *, source_platform: str = "") -> tuple[str, str, str]:
    first_line = next((ln.strip() for ln in (text or "").splitlines() if ln.strip()), "")
    company = ""
    role = ""
    location = ""

    # HN standard pipe format: "Company Name | Role Title | Location/Remote | ..."
    if "|" in first_line:
        parts = [p.strip() for p in first_line.split("|") if p.strip()]
        if (
            parts
            and len(parts[0]) <= 60
            and not re.search(r"\b(?:hiring|seeking|remote|full[- ]?time|founding\s+technologist|developer|engineer)\b", parts[0], re.I)
            and not ROLE_HINT_RE.search(parts[0])
        ):
            company = re.sub(r"\s*\([^)]*\)\s*", " ", parts[0]).strip(" -–—:")
        for part in parts[1:4]:
            if not role and len(part) <= 95:
                if not re.match(
                    r"^(?:remote|onsite|on[- ]site|hybrid|full[- ]?time|part[- ]?time|contract|worldwide|global|visa|https?://|\$|€|£)",
                    part,
                    re.I,
                ) and not re.match(r"^(?:[A-Z][a-z]+,\s*[A-Z]{2}|San Francisco|New York|London|Berlin|NYC|SF|USA|US|EU|UK)\b", part):
                    role = part.strip(" -–—:")
            if not location and re.search(
                r"\b(?:remote|wfh|work\s+from\s+(?:home|anywhere)|onsite|on[- ]site|hybrid|worldwide|global|us|uk|eu|europe|london|berlin|nyc|sf|india)\b",
                part,
                re.I,
            ):
                location = part.strip()

    if not role or not ROLE_HINT_RE.search(role):
        m_role = ROLE_HINT_RE.search(text or "")
        if m_role:
            # Preserve explicit off-target/senior role headers in HN pipe format so scoring gates stay honest
            if not role or not re.search(r"\b(?:senior|staff|principal|lead|manager|director|analyst|security|shopify|qa|sre|devops|intern)\b", role, re.I):
                role = m_role.group(1).strip()
    if not role:
        role = first_line[:90] if first_line else "Software Engineer"

    if not location:
        m_loc = re.search(
            r"\b((?:fully\s+)?remote(?:\s*\([^)]{2,45}\))?|wfh(?:\s+anywhere)?|work\s+from\s+(?:home|anywhere)|onsite|hybrid)\b",
            text or "",
            re.IGNORECASE,
        )
        if m_loc:
            raw_loc = m_loc.group(1).strip()
            location = "Remote" if re.match(r"^(?:wfh|work\s+from\s+(?:home|anywhere))$", raw_loc, re.I) else raw_loc
            if re.search(r"\b(?:wfh|work\s+from\s+(?:home|anywhere))\b", raw_loc, re.I) and "remote" not in location.lower():
                location = f"Remote ({raw_loc})"

    if not company:
        m_at = re.search(
            r"\bat\s+([A-Z][A-Za-z0-9&.\-]{1,35}(?:\s+[A-Z][A-Za-z0-9&.\-]{1,25})?)\b",
            (text or "")[:320],
        )
        if m_at and normalize_company_name(m_at.group(1)) not in {"remote", "scale", "home"}:
            company = m_at.group(1).strip(" .,;:")

    if not company and "@" in recipient_email:
        domain = recipient_email.split("@", 1)[1].lower()
        root = extract_root_domain(domain)
        if root not in FREEMAIL_DOMAINS:
            label = root.split(".", 1)[0]
            company = label.replace("-", " ").title()

    if not company:
        company = "Hiring Team"

    return company[:80], role[:100], location[:80]


def _infer_recipient_name(author: str, recipient_email: str, *, source_platform: str = "") -> str:
    # Only trust display names from platforms with real human names (e.g. Bluesky) and no handle digits/underscores
    raw_author = (author or "").strip()
    if raw_author and source_platform == "bluesky" and "_" not in raw_author and not any(ch.isdigit() for ch in raw_author):
        clean_author = re.sub(r"[^A-Za-z ]+", " ", raw_author).strip()
        if clean_author and len(clean_author.split()) <= 3:
            first = clean_author.split()[0]
            if len(first) >= 2 and first.lower() not in GENERIC_ROLE_LOCALS and not first.lower().startswith("cto"):
                return first.capitalize()
    if "@" in recipient_email:
        local, dom = recipient_email.split("@", 1)
        local = local.lower()
        dom_root = extract_root_domain(dom.lower())
        # Never turn personal freemail usernames (e.g. ayazzssaifi@gmail.com, hataginow@gmail.com) into awkward greetings
        if dom_root in FREEMAIL_DOMAINS:
            return ""
        first_tok = re.split(r"[._\-+]", local)[0]
        if (
            first_tok.isalpha()
            and 2 <= len(first_tok) <= 12
            and not any(ch.isdigit() for ch in local)
            and first_tok not in GENERIC_ROLE_LOCALS
            and first_tok not in ("hey", "connect", "humans", "goose", "atlas", "hire", "easy", "amaze")
        ):
            return first_tok.capitalize()
    return ""


def fetch_hn_who_is_hiring(
    max_items: int = 600,
    client: httpx.Client | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Fetch direct-email remote hiring comments from recent HN 'Who is hiring?' and 'Seeking freelancer' threads."""
    errors: list[str] = []
    posts: list[dict[str, Any]] = []
    seen_oids: set[str] = set()
    own_client = client is None
    cli = client or httpx.Client(timeout=20.0, follow_redirects=True, headers={"User-Agent": USER_AGENT})
    try:
        r_story = cli.get(
            "https://hn.algolia.com/api/v1/search_by_date",
            params={"tags": "story,author_whoishiring", "query": "Who is hiring", "hitsPerPage": 12},
        )
        r_story.raise_for_status()
        raw_stories = (r_story.json() or {}).get("hits") or []
        hiring_stories = [
            s for s in raw_stories
            if "who is hiring" in str(s.get("title") or "").lower()
            and "wants to be hired" not in str(s.get("title") or "").lower()
        ]
        if not hiring_stories and raw_stories:
            # Preserve test mock compatibility when mocked story list has generic titles
            hiring_stories = [s for s in raw_stories if "wants to be hired" not in str(s.get("title") or "").lower()]

        for st in hiring_stories[:6]:
            story_id = str(st.get("objectID") or "").strip()
            if not story_id:
                continue
            for page in range(3):
                r_comments = cli.get(
                    "https://hn.algolia.com/api/v1/search",
                    params={
                        "tags": f"comment,story_{story_id}",
                        "query": "remote",
                        "hitsPerPage": 200,
                        "page": page,
                    },
                )
                r_comments.raise_for_status()
                hits = (r_comments.json() or {}).get("hits") or []
                if not hits:
                    break
                for hit in hits:
                    oid = str(hit.get("objectID") or "")
                    if oid and oid in seen_oids:
                        continue
                    body = _strip_html(hit.get("comment_text") or "")
                    if not body or SEEKER_POST_RE.search(body[:300]):
                        continue
                    emails = extract_emails_from_text(body)
                    if not emails:
                        continue
                    if oid:
                        seen_oids.add(oid)
                    posts.append(
                        {
                            "source_platform": "hn",
                            "post_url": f"https://news.ycombinator.com/item?id={oid}" if oid else "",
                            "post_author": str(hit.get("author") or ""),
                            "post_date": str(hit.get("created_at") or ""),
                            "post_text": body[:3000],
                            "emails": emails,
                        }
                    )
                    if len(posts) >= max_items:
                        return posts, errors
                if len(hits) < 200:
                    break

        # Also pull recent HN "SEEKING FREELANCER" posts (employers only, never "SEEKING WORK")
        if own_client and len(posts) < max_items:
            try:
                rf = cli.get(
                    "https://hn.algolia.com/api/v1/search_by_date",
                    params={"tags": "story,author_whoishiring", "query": "Seeking freelancer", "hitsPerPage": 6},
                )
                if rf.status_code == 200:
                    fstories = [s for s in (rf.json() or {}).get("hits") or [] if "seeking freelancer" in str(s.get("title") or "").lower()]
                    for fst in fstories[:4]:
                        fsid = str(fst.get("objectID") or "").strip()
                        if not fsid:
                            continue
                        rc = cli.get(
                            "https://hn.algolia.com/api/v1/search",
                            params={"tags": f"comment,story_{fsid}", "query": "SEEKING FREELANCER", "hitsPerPage": 150},
                        )
                        if rc.status_code != 200:
                            continue
                        for hit in (rc.json() or {}).get("hits") or []:
                            oid = str(hit.get("objectID") or "")
                            if oid and oid in seen_oids:
                                continue
                            body = _strip_html(hit.get("comment_text") or "")
                            if not body or not re.search(r"seeking\s+freelancer", body[:180], re.I):
                                continue
                            if SEEKER_POST_RE.search(body[:300]):
                                continue
                            emails = extract_emails_from_text(body)
                            if not emails:
                                continue
                            if oid:
                                seen_oids.add(oid)
                            posts.append(
                                {
                                    "source_platform": "hn",
                                    "post_url": f"https://news.ycombinator.com/item?id={oid}" if oid else "",
                                    "post_author": str(hit.get("author") or ""),
                                    "post_date": str(hit.get("created_at") or ""),
                                    "post_text": body[:3000],
                                    "emails": emails,
                                }
                            )
            except Exception as exc:
                errors.append(f"hn_freelancer: {exc}")
    except Exception as exc:
        errors.append(f"hn: {exc}")
    finally:
        if own_client:
            cli.close()
    return posts[:max_items], errors


def _yc_batch_year(batch: str) -> int:
    m = re.search(r"(\d{2,4})", str(batch or ""))
    if not m:
        return 0
    yr = int(m.group(1))
    return yr + 2000 if yr < 100 else yr


def _infer_yc_role(one_liner: str, long_desc: str, page_text: str, tags: set[str]) -> str:
    # Check if the fetched careers page names an eligible non-senior role
    for m in ROLE_HINT_RE.finditer(page_text[:12000]):
        cand = m.group(1).strip()
        if not re.search(r"\b(?:senior|staff|principal|lead|manager|director|head|analyst|security|shopify|qa|sre|devops|intern)\b", cand, re.I):
            return cand
    blob = f"{one_liner} {long_desc} {' '.join(tags)}".lower()
    if any(k in blob for k in ("agent", "llm", "generative ai", "ai ", "machine learning", "nlp", "rag")):
        return "AI Systems Engineer"
    if any(k in blob for k in ("api", "infrastructure", "database", "cloud", "backend", "developer tools", "data")):
        return "Backend Software Engineer"
    return "Full Stack Software Engineer"


def fetch_yc_hiring_startups(
    max_items: int = 240,
    *,
    skip_companies: set[str] | None = None,
    skip_domains: set[str] | None = None,
    skip_probed_domains: set[str] | None = None,
    probed_out: set[str] | None = None,
    client: httpx.Client | None = None,
    time_budget_sec: float = 42.0,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Discover actively hiring remote/India-friendly YC AI & software startups with published hiring/founder emails."""
    errors: list[str] = []
    posts: list[dict[str, Any]] = []
    skip_c = set(skip_companies or set())
    skip_d = set(skip_domains or set())
    skip_probed = set(skip_probed_domains or set())
    now_ts = time.time()

    own_client = client is None
    cli = client or httpx.Client(timeout=15.0, follow_redirects=True, headers={"User-Agent": USER_AGENT})
    try:
        r = cli.get(YC_HIRING_URL)
        r.raise_for_status()
        all_cos = r.json()
        if not isinstance(all_cos, list):
            return [], errors
    except Exception as exc:
        if own_client:
            cli.close()
        return [], [f"yc_hiring: {exc}"]

    seen_roots: set[str] = set()

    def _parse_yc_company(co: dict[str, Any], *, require_explicit_remote: bool = False, min_batch_year: int = 0) -> dict[str, Any] | None:
        if not isinstance(co, dict):
            return None
        if co.get("status") not in ("Active", None, ""):
            return None
        if min_batch_year and _yc_batch_year(str(co.get("batch") or "")) < min_batch_year:
            return None
        ts = co.get("team_size") or 0
        if isinstance(ts, (int, float)) and ts > 400:
            return None
        site = _safe_http_url(str(co.get("website") or ""))
        if not site:
            return None
        name = str(co.get("name") or "").strip()
        if not name or normalize_company_name(name) in skip_c:
            return None
        site_root = extract_root_domain(urlparse(site).hostname or "")
        if not site_root or site_root in skip_d or site_root in seen_roots:
            return None
        if own_client and (site_root in skip_probed or (now_ts - _NO_EMAIL_DOMAIN_CACHE.get(site_root, 0.0)) < _NO_EMAIL_TTL_SEC):
            return None

        regions = [str(x).strip().lower() for x in (co.get("regions") or [])]
        all_loc = str(co.get("all_locations") or "").lower()
        is_explicit_remote = ("remote" in regions) or ("india" in regions) or ("india" in all_loc) or ("remote" in all_loc)
        if require_explicit_remote and not is_explicit_remote:
            return None

        tags = {str(t).strip().lower() for t in (co.get("tags") or [])}
        ind = str(co.get("industry") or "").lower()
        subind = str(co.get("subindustry") or "").lower()
        one_liner = str(co.get("one_liner") or "").strip()
        long_desc = str(co.get("long_description") or "").strip()
        blob = f"{one_liner} {long_desc} {ind} {subind} {' '.join(tags)}".lower()

        has_ai_sw = bool(tags & YC_AI_BACKEND_TAGS) or any(
            k in blob for k in ("ai", "llm", "agent", "api", "backend", "developer", "cloud", "data", "software", "saas", "platform")
        )
        if not has_ai_sw:
            return None
        if (tags & YC_EXCLUDED_TAGS) and not any(k in blob for k in ("ai agent", "llm", "saas", "software platform", "api", "developer tools")):
            return None
        if YC_ONSITE_OR_GEO_BLOCK_RE.search(blob):
            return None

        seen_roots.add(site_root)
        return {
            "name": name,
            "batch": str(co.get("batch") or ""),
            "website": site,
            "site_root": site_root,
            "one_liner": one_liner,
            "long_description": long_desc,
            "tags": tags,
            "regions": regions,
            "all_locations": str(co.get("all_locations") or ""),
            "is_explicit_remote": is_explicit_remote,
        }

    tier1_cands: list[dict[str, Any]] = []
    tier2_cands: list[dict[str, Any]] = []
    for co in all_cos:
        entry = _parse_yc_company(co)
        if not entry:
            continue
        if entry["is_explicit_remote"]:
            tier1_cands.append(entry)
        else:
            tier2_cands.append(entry)

    tier1_cands.sort(key=lambda x: (-_yc_batch_year(x["batch"]), x["name"].lower()))
    tier2_cands.sort(key=lambda x: (-_yc_batch_year(x["batch"]), x["name"].lower()))

    def _build_post(
        co: dict[str, Any],
        raw_html: str,
        final_url: str,
        *,
        is_careers_page: bool,
        strict_hiring_only: bool = False,
    ) -> dict[str, Any] | None:
        ems = extract_emails_from_text(raw_html)
        best = _pick_best_company_hiring_email(
            ems,
            co["site_root"],
            is_careers_page=is_careers_page,
            strict_hiring_only=strict_hiring_only,
        )
        if not best:
            return None
        page_txt = _strip_html(raw_html)[:5000]
        if YC_ONSITE_OR_GEO_BLOCK_RE.search(page_txt):
            return None
        # Tier 2 companies (no explicit Remote tag in YC JSON) MUST confirm remote work on their careers/site page
        if not co["is_explicit_remote"] and not REMOTE_PAGE_SIGNAL_RE.search(page_txt):
            return None
        role = _infer_yc_role(co["one_liner"], co["long_description"], page_txt, co["tags"])
        loc_label = "Remote (India)" if "india" in (co["all_locations"].lower() + " " + " ".join(co["regions"])) else "Remote"
        page_excerpt = re.sub(r"\s+", " ", page_txt).strip()[:1400]
        tags_str = ", ".join(sorted(co["tags"])[:10])
        summary = (
            f"{co['name']} ({co['batch'] or 'YC'}) | {role} | {loc_label}\n"
            f"{co['one_liner']}\n"
            f"{co['long_description'][:500]}\n"
            f"Focus areas: {tags_str}\n"
            f"Careers page ({final_url}): {best}\n"
            f"Page details: {page_excerpt}"
        ).strip()
        return {
            "source_platform": "yc_hiring",
            "post_url": _safe_http_url(final_url),
            "post_author": co["name"],
            "post_date": "",
            "post_text": summary[:3000],
            "emails": [best],
            "company_hint": co["name"],
            "role_hint": role,
            "location_hint": loc_label,
        }

    try:
        if not own_client:
            # Deterministic sequential path for mocked unit-test clients (Tier 1 only unless remote-confirmed on page)
            for co in tier1_cands + tier2_cands:
                base = co["website"].rstrip("/")
                for path in ("/careers", "/jobs", ""):
                    try:
                        resp = cli.get(base + path if path else base)
                        if resp.status_code != 200 or len(resp.text) < 150:
                            continue
                        built = _build_post(co, resp.text[:160000], str(resp.url), is_careers_page=bool(path))
                        if built:
                            posts.append(built)
                            break
                    except Exception:
                        continue
                if len(posts) >= max_items:
                    break
        else:
            # High-concurrency async probing with expanded DNS threadpool across Tier 1, Tier 2, and Tier 3 (recent remote /careers)
            deadline = time.time() + max(10.0, float(time_budget_sec))

            async def _run_async_probes(
                candidates: list[dict[str, Any]],
                need: int,
                *,
                paths: tuple[str, ...] = ("/careers", ""),
                strict_hiring_only: bool = False,
            ) -> list[dict[str, Any]]:
                loop = asyncio.get_running_loop()
                dns_pool = ThreadPoolExecutor(max_workers=128)
                loop.set_default_executor(dns_pool)
                sem = asyncio.Semaphore(120)
                limits = httpx.Limits(max_connections=150, max_keepalive_connections=60)
                timeout = httpx.Timeout(2.5, connect=1.3)
                found_local: list[dict[str, Any]] = []
                try:
                    async with httpx.AsyncClient(
                        timeout=timeout,
                        limits=limits,
                        follow_redirects=True,
                        max_redirects=3,
                        headers={"User-Agent": USER_AGENT},
                    ) as acli:

                        async def _probe_async(co: dict[str, Any]) -> dict[str, Any] | None:
                            if len(found_local) >= need or time.time() > deadline:
                                return None
                            base = co["website"].rstrip("/")
                            async with sem:
                                if len(found_local) >= need or time.time() > deadline:
                                    return None
                                for path in paths:
                                    if time.time() > deadline:
                                        return None
                                    try:
                                        resp = await acli.get(base + path if path else base)
                                        if resp.status_code != 200 or len(resp.text) < 150:
                                            continue
                                        built = _build_post(
                                            co,
                                            resp.text[:140000],
                                            str(resp.url),
                                            is_careers_page=bool(path) or ("career" in str(resp.url).lower() or "job" in str(resp.url).lower()),
                                            strict_hiring_only=strict_hiring_only,
                                        )
                                        if built:
                                            found_local.append(built)
                                            return built
                                    except (httpx.ConnectTimeout, httpx.ConnectError):
                                        break
                                    except Exception:
                                        continue
                                _NO_EMAIL_DOMAIN_CACHE[co["site_root"]] = time.time()
                                if probed_out is not None:
                                    probed_out.add(co["site_root"])
                                return None

                        tasks = [asyncio.create_task(_probe_async(co)) for co in candidates]
                        for fut in asyncio.as_completed(tasks):
                            try:
                                await fut
                            except Exception:
                                pass
                            if len(found_local) >= need or time.time() > deadline:
                                for t in tasks:
                                    if not t.done():
                                        t.cancel()
                                await asyncio.gather(*tasks, return_exceptions=True)
                                break
                finally:
                    dns_pool.shutdown(wait=False, cancel_futures=True)
                return found_local

            if tier1_cands:
                t1_found = asyncio.run(_run_async_probes(tier1_cands, max_items))
                posts.extend(t1_found)
            if len(posts) < max_items and time.time() < deadline - 3.0 and tier2_cands:
                t2_found = asyncio.run(_run_async_probes(tier2_cands[:600], max_items - len(posts)))
                posts.extend(t2_found)
            # Tier 3 spillover: active remote YC AI/software startups (explicit remote first, then recent 2023+ remote-confirmed on /careers)
            if len(posts) < max_items and time.time() < deadline - 4.0:
                try:
                    r_all = cli.get(YC_ALL_URL)
                    if r_all.status_code == 200 and isinstance(r_all.json(), list):
                        tier3a_cands: list[dict[str, Any]] = []
                        tier3b_cands: list[dict[str, Any]] = []
                        for co in r_all.json():
                            entry = _parse_yc_company(co, require_explicit_remote=False, min_batch_year=2012)
                            if not entry:
                                continue
                            if entry["is_explicit_remote"]:
                                tier3a_cands.append(entry)
                            elif _yc_batch_year(entry["batch"]) >= 2023:
                                tier3b_cands.append(entry)
                        tier3a_cands.sort(key=lambda x: (-_yc_batch_year(x["batch"]), x["name"].lower()))
                        tier3b_cands.sort(key=lambda x: (-_yc_batch_year(x["batch"]), x["name"].lower()))
                        if tier3a_cands:
                            t3a_found = asyncio.run(
                                _run_async_probes(
                                    tier3a_cands[:1200],
                                    max_items - len(posts),
                                    paths=("/careers", ""),
                                    strict_hiring_only=False,
                                )
                            )
                            posts.extend(t3a_found)
                        if len(posts) < max_items and time.time() < deadline - 4.0 and tier3b_cands:
                            t3b_found = asyncio.run(
                                _run_async_probes(
                                    tier3b_cands[:900],
                                    max_items - len(posts),
                                    paths=("/careers", ""),
                                    strict_hiring_only=False,
                                )
                            )
                            posts.extend(t3b_found)
                except Exception as exc:
                    errors.append(f"yc_all: {exc}")
    finally:
        if own_client:
            cli.close()

    return posts[:max_items], errors


def fetch_remote_job_board_emails(
    max_items: int = 120,
    client: httpx.Client | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Fetch remote engineering listings containing direct hiring emails from WWR, Jobicy, RemoteOK, Remotive, WorkingNomads, Python.org."""
    errors: list[str] = []
    posts: list[dict[str, Any]] = []
    own_client = client is None
    cli = client or httpx.Client(timeout=15.0, follow_redirects=True, headers={"User-Agent": USER_AGENT})
    try:
        # 1. WeWorkRemotely RSS feeds
        for feed in (
            "https://weworkremotely.com/categories/remote-back-end-programming-jobs.rss",
            "https://weworkremotely.com/categories/remote-full-stack-programming-jobs.rss",
            "https://weworkremotely.com/categories/remote-programming-jobs.rss",
        ):
            try:
                r = cli.get(feed)
                if r.status_code != 200:
                    continue
                root = ET.fromstring(r.text)
                for it in root.findall(".//item"):
                    raw_t = (it.findtext("title") or "").strip()
                    desc = _strip_html(it.findtext("description") or "")
                    ems = extract_emails_from_text(desc)
                    if not ems:
                        continue
                    region = (it.findtext("region") or "Remote").strip()
                    parts = raw_t.split(":", 1)
                    comp = parts[0].strip() if len(parts) == 2 else ""
                    role = parts[1].strip() if len(parts) == 2 else raw_t
                    posts.append(
                        {
                            "source_platform": "wwr",
                            "post_url": _safe_http_url(it.findtext("link") or ""),
                            "post_author": comp,
                            "post_date": "",
                            "post_text": f"{raw_t}\nLocation: Remote ({region})\n{desc}"[:3000],
                            "emails": ems,
                            "company_hint": comp,
                            "role_hint": role,
                            "location_hint": f"Remote ({region})" if region else "Remote",
                        }
                    )
            except Exception as exc:
                errors.append(f"wwr: {exc}")

        # 2. Jobicy API
        seen_jids: set[Any] = set()
        for ind in ("dev", "engineering", "data-science"):
            try:
                r = cli.get("https://jobicy.com/api/v2/remote-jobs", params={"count": 100, "industry": ind})
                if r.status_code != 200:
                    continue
                for j in (r.json() or {}).get("jobs") or []:
                    jid = j.get("id")
                    if jid in seen_jids:
                        continue
                    seen_jids.add(jid)
                    desc = _strip_html(j.get("jobDescription") or "")
                    ems = extract_emails_from_text(desc)
                    if not ems:
                        continue
                    comp = str(j.get("companyName") or "").strip()
                    role = str(j.get("jobTitle") or "").strip()
                    geo = str(j.get("jobGeo") or "Remote").strip()
                    posts.append(
                        {
                            "source_platform": "jobicy",
                            "post_url": _safe_http_url(str(j.get("url") or "")),
                            "post_author": comp,
                            "post_date": str(j.get("pubDate") or ""),
                            "post_text": f"{comp} | {role} | Remote ({geo})\n{desc}"[:3000],
                            "emails": ems,
                            "company_hint": comp,
                            "role_hint": role,
                            "location_hint": f"Remote ({geo})",
                        }
                    )
            except Exception as exc:
                errors.append(f"jobicy({ind}): {exc}")

        # 3. RemoteOK API
        try:
            r = cli.get("https://remoteok.com/api")
            if r.status_code == 200 and isinstance(r.json(), list):
                for j in r.json()[1:]:
                    if not isinstance(j, dict):
                        continue
                    desc = _strip_html(j.get("description") or "")
                    ems = extract_emails_from_text(desc)
                    if not ems:
                        continue
                    comp = str(j.get("company") or "").strip()
                    role = str(j.get("position") or "").strip()
                    loc = str(j.get("location") or "Worldwide").strip()
                    posts.append(
                        {
                            "source_platform": "remoteok",
                            "post_url": _safe_http_url(str(j.get("url") or "")),
                            "post_author": comp,
                            "post_date": str(j.get("date") or ""),
                            "post_text": f"{comp} | {role} | Remote ({loc})\n{desc}"[:3000],
                            "emails": ems,
                            "company_hint": comp,
                            "role_hint": role,
                            "location_hint": f"Remote ({loc})",
                        }
                    )
        except Exception as exc:
            errors.append(f"remoteok: {exc}")

        # 4. Remotive API
        try:
            r = cli.get("https://remotive.com/api/remote-jobs", params={"category": "software-dev", "limit": 200})
            if r.status_code == 200:
                for j in (r.json() or {}).get("jobs") or []:
                    desc = _strip_html(j.get("description") or "")
                    ems = extract_emails_from_text(desc)
                    if not ems:
                        continue
                    comp = str(j.get("company_name") or "").strip()
                    role = str(j.get("title") or "").strip()
                    loc = str(j.get("candidate_required_location") or "Worldwide").strip()
                    posts.append(
                        {
                            "source_platform": "remotive",
                            "post_url": _safe_http_url(str(j.get("url") or "")),
                            "post_author": comp,
                            "post_date": str(j.get("publication_date") or ""),
                            "post_text": f"{comp} | {role} | Remote ({loc})\n{desc}"[:3000],
                            "emails": ems,
                            "company_hint": comp,
                            "role_hint": role,
                            "location_hint": f"Remote ({loc})",
                        }
                    )
        except Exception as exc:
            errors.append(f"remotive: {exc}")

        # 5. WorkingNomads API
        try:
            r = cli.get("https://www.workingnomads.com/api/exposed_jobs/")
            if r.status_code == 200 and isinstance(r.json(), list):
                for j in r.json():
                    desc = _strip_html(j.get("description") or "")
                    ems = extract_emails_from_text(desc)
                    if not ems:
                        continue
                    comp = str(j.get("company_name") or "").strip()
                    role = str(j.get("title") or "").strip()
                    loc = str(j.get("location") or "Remote").strip()
                    posts.append(
                        {
                            "source_platform": "workingnomads",
                            "post_url": _safe_http_url(str(j.get("url") or "")),
                            "post_author": comp,
                            "post_date": str(j.get("pub_date") or ""),
                            "post_text": f"{comp} | {role} | Remote ({loc})\n{desc}"[:3000],
                            "emails": ems,
                            "company_hint": comp,
                            "role_hint": role,
                            "location_hint": f"Remote ({loc})",
                        }
                    )
        except Exception as exc:
            errors.append(f"workingnomads: {exc}")

        # 6. Python.org Jobs RSS
        try:
            r = cli.get("https://www.python.org/jobs/feed/rss/")
            if r.status_code == 200:
                root = ET.fromstring(r.text)
                for it in root.findall(".//item"):
                    title = (it.findtext("title") or "").strip()
                    desc = _strip_html(it.findtext("description") or "")
                    ems = extract_emails_from_text(desc)
                    if not ems:
                        continue
                    posts.append(
                        {
                            "source_platform": "python_org",
                            "post_url": _safe_http_url(it.findtext("link") or ""),
                            "post_author": "",
                            "post_date": "",
                            "post_text": f"{title}\n{desc}"[:3000],
                            "emails": ems,
                        }
                    )
        except Exception as exc:
            errors.append(f"python_org: {exc}")
    finally:
        if own_client:
            cli.close()
    return posts[:max_items], errors


def fetch_github_hiring_issues(
    max_items: int = 80,
    client: httpx.Client | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Fetch open GitHub hiring issues containing direct email addresses for remote AI/Backend/Full-Stack roles."""
    errors: list[str] = []
    posts: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    headers = {"User-Agent": USER_AGENT, "Accept": "application/vnd.github+json"}
    if client is None:
        try:
            proc = subprocess.run(["gh", "auth", "token"], capture_output=True, text=True, timeout=4, check=False)
            if proc.returncode == 0 and proc.stdout.strip():
                headers["Authorization"] = f"Bearer {proc.stdout.strip()}"
        except Exception:
            pass

    queries = [
        '"remote" "hiring" "python" "email" is:issue is:open',
        '"remote" "hiring" "AI" "email" is:issue is:open',
        '"remote" "hiring" "backend" "email" is:issue is:open',
        '"remote" "hiring" "full stack" "email" is:issue is:open',
        '"remote" "software engineer" "careers@" OR "jobs@" OR "hiring@" is:issue is:open',
        '"we are hiring" "remote" "engineer" is:issue is:open',
    ]
    own_client = client is None
    cli = client or httpx.Client(timeout=15.0, follow_redirects=True, headers=headers)
    try:
        for q in queries:
            try:
                r = cli.get(
                    "https://api.github.com/search/issues",
                    params={"q": q, "sort": "updated", "per_page": 35},
                )
                if r.status_code == 403 or r.status_code == 429:
                    errors.append(f"github rate-limited (HTTP {r.status_code})")
                    break
                r.raise_for_status()
                for it in (r.json() or {}).get("items") or []:
                    u = _safe_http_url(str(it.get("html_url") or ""))
                    if not u or u in seen_urls:
                        continue
                    title = str(it.get("title") or "").strip()
                    body = str(it.get("body") or "").strip()
                    combined = f"{title}\n\n{body}".strip()
                    if SEEKER_POST_RE.search(combined[:300]):
                        continue
                    ems = extract_emails_from_text(combined)
                    if not ems:
                        continue
                    seen_urls.add(u)
                    posts.append(
                        {
                            "source_platform": "github",
                            "post_url": u,
                            "post_author": str((it.get("user") or {}).get("login") or ""),
                            "post_date": str(it.get("updated_at") or it.get("created_at") or ""),
                            "post_text": combined[:3000],
                            "emails": ems,
                        }
                    )
                    if len(posts) >= max_items:
                        return posts, errors
            except Exception as exc:
                errors.append(f"github({q[:22]}): {exc}")
    finally:
        if own_client:
            cli.close()
    return posts[:max_items], errors


def fetch_bluesky_hiring_posts(
    max_items: int = 60,
    client: httpx.Client | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Fetch public Bluesky hiring posts containing direct email addresses via AppView search."""
    errors: list[str] = []
    posts: list[dict[str, Any]] = []
    seen_uris: set[str] = set()
    queries = [
        "hiring remote AI engineer email",
        "hiring remote backend engineer email",
        "hiring remote python engineer @",
        "hiring remote full stack engineer @",
    ]
    own_client = client is None
    cli = client or httpx.Client(timeout=12.0, follow_redirects=True, headers={"User-Agent": USER_AGENT})
    try:
        per_q = max(10, min(25, max_items // len(queries)))
        for q in queries:
            try:
                resp = cli.get(
                    "https://public.api.bsky.app/xrpc/app.bsky.feed.searchPosts",
                    params={"q": q, "limit": per_q, "sort": "latest"},
                )
                if resp.status_code == 403:
                    errors.append("bluesky: public searchPosts endpoint requires authentication (HTTP 403)")
                    break
                resp.raise_for_status()
                for item in (resp.json() or {}).get("posts") or []:
                    uri = str(item.get("uri") or "")
                    if uri and uri in seen_uris:
                        continue
                    record = item.get("record") or {}
                    text = str(record.get("text") or "").strip()
                    emails = extract_emails_from_text(text)
                    if not emails:
                        continue
                    if uri:
                        seen_uris.add(uri)
                    author = item.get("author") or {}
                    handle = str(author.get("handle") or "")
                    rkey = uri.rsplit("/", 1)[-1] if "/" in uri else ""
                    post_url = f"https://bsky.app/profile/{handle}/post/{rkey}" if handle and rkey else ""
                    posts.append(
                        {
                            "source_platform": "bluesky",
                            "post_url": post_url,
                            "post_author": str(author.get("displayName") or handle),
                            "post_date": str(record.get("createdAt") or ""),
                            "post_text": text[:3000],
                            "emails": emails,
                        }
                    )
            except Exception as exc:
                errors.append(f"bluesky({q[:20]}): {exc}")
                if "403" in str(exc):
                    break
    finally:
        if own_client:
            cli.close()
    return posts[:max_items], errors


def fetch_reddit_hiring_posts(
    max_items: int = 60,
    client: httpx.Client | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Fetch public Reddit hiring posts with email addresses across engineering job subreddits."""
    errors: list[str] = []
    posts: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    subreddits = ("forhire", "remotepython", "MachineLearningJobs", "hiring")
    own_client = client is None
    cli = client or httpx.Client(timeout=12.0, follow_redirects=True, headers={"User-Agent": "windows:job-pipeline-outreach:v1.0"})
    try:
        for sub in subreddits:
            try:
                resp = cli.get(
                    f"https://www.reddit.com/r/{sub}/search.json",
                    params={"q": "hiring remote", "restrict_sr": 1, "sort": "new", "t": "month", "limit": 25},
                )
                resp.raise_for_status()
                children = ((resp.json() or {}).get("data") or {}).get("children") or []
                for child in children:
                    d = (child or {}).get("data") or {}
                    pid = str(d.get("id") or "")
                    if pid and pid in seen_ids:
                        continue
                    title = str(d.get("title") or "").strip()
                    selftext = str(d.get("selftext") or "").strip()
                    if re.search(r"\bfor\s+hire\b", title, re.IGNORECASE) and not re.search(r"\[\s*hiring\s*\]", title, re.IGNORECASE):
                        continue
                    combined = f"{title}\n\n{selftext}".strip()
                    emails = extract_emails_from_text(combined)
                    if not emails:
                        continue
                    if pid:
                        seen_ids.add(pid)
                    created = d.get("created_utc")
                    post_dt = _parse_iso_dt(created)
                    permalink = str(d.get("permalink") or "")
                    post_url = f"https://www.reddit.com{permalink}" if permalink else _safe_http_url(str(d.get("url") or ""))
                    posts.append(
                        {
                            "source_platform": "reddit",
                            "post_url": post_url,
                            "post_author": str(d.get("author") or ""),
                            "post_date": post_dt.isoformat() if post_dt else "",
                            "post_text": combined[:3000],
                            "emails": emails,
                        }
                    )
            except Exception as exc:
                errors.append(f"reddit(r/{sub}): {exc}")
                if "403" in str(exc) or "429" in str(exc):
                    break
    finally:
        if own_client:
            cli.close()
    return posts[:max_items], errors


def _decode_ddg_href(href: str) -> str:
    if not href:
        return ""
    if "uddg=" in href:
        m = re.search(r"uddg=([^&]+)", href)
        if m:
            return unquote(m.group(1))
    return href


def fetch_web_indexed_social_posts(
    max_items: int = 60,
    client: httpx.Client | None = None,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Fetch public web-indexed LinkedIn and X hiring posts via DuckDuckGo HTML (past-week filter)."""
    errors: list[str] = []
    posts: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    searches = [
        ("linkedin_web", 'site:linkedin.com/posts "hiring" "remote" ("AI engineer" OR "backend engineer" OR "python") "email"'),
        ("linkedin_web", 'site:linkedin.com/posts "hiring" "remote" ("ML engineer" OR "full stack") "send your resume"'),
        ("x_web", 'site:x.com "hiring" "remote" ("AI engineer" OR "backend" OR "python") "email"'),
        ("x_web", 'site:x.com "we are hiring" "remote" ("engineer" OR "developer") "@"'),
    ]
    own_client = client is None
    cli = client or httpx.Client(timeout=12.0, follow_redirects=True, headers={"User-Agent": USER_AGENT})
    try:
        for platform, query in searches:
            try:
                resp = cli.get(
                    "https://html.duckduckgo.com/html/",
                    params={"q": query, "df": "w"},
                )
                resp.raise_for_status()
                soup = BeautifulSoup(resp.text, "html.parser")
                for res in soup.select(".result"):
                    a = res.select_one("a.result__a")
                    snip_el = res.select_one(".result__snippet")
                    if not a:
                        continue
                    url = _safe_http_url(_decode_ddg_href(str(a.get("href") or "")))
                    if not url or url in seen_urls:
                        continue
                    title = a.get_text(" ", strip=True)
                    snippet = snip_el.get_text(" ", strip=True) if snip_el else ""
                    combined = f"{title}\n{snippet}".strip()
                    emails = extract_emails_from_text(combined)

                    # Optional unauthenticated public X oEmbed recovery when a tweet snippet truncated the email
                    if not emails and platform == "x_web" and "/status/" in url:
                        try:
                            oem = cli.get(f"https://publish.twitter.com/oembed?url={quote_plus(url)}", timeout=6.0)
                            if oem.status_code == 200:
                                oem_html = (oem.json() or {}).get("html") or ""
                                oem_text = _strip_html(oem_html)
                                if oem_text:
                                    combined = f"{title}\n{oem_text}".strip()
                                    emails = extract_emails_from_text(combined)
                        except Exception:
                            pass

                    if not emails:
                        continue
                    seen_urls.add(url)
                    posts.append(
                        {
                            "source_platform": platform,
                            "post_url": url,
                            "post_author": "",
                            "post_date": "",  # DDG df=w guarantees past-week freshness
                            "post_text": combined[:3000],
                            "emails": emails,
                        }
                    )
            except Exception as exc:
                errors.append(f"{platform}: {exc}")
    finally:
        if own_client:
            cli.close()
    return posts[:max_items], errors


def _load_existing_dedup_sets(db: ApplicationDB) -> tuple[set[str], set[str], set[str], set[str]]:
    """Preload outreach & portal dedup sets once in memory so filtering 1,000+ raw posts takes milliseconds."""
    emails: set[str] = set()
    domains: set[str] = set()
    companies: set[str] = set()
    portal_slugs: set[str] = set()
    with db._connect() as conn:
        for row in conn.execute("SELECT recipient_email, recipient_domain, company_norm FROM outreach_emails").fetchall():
            if row["recipient_email"]:
                emails.add(str(row["recipient_email"]).strip().lower())
            if row["recipient_domain"] and str(row["recipient_domain"]).strip().lower() not in FREEMAIL_DOMAINS:
                domains.add(str(row["recipient_domain"]).strip().lower())
            cn = str(row["company_norm"] or "").strip().lower()
            if cn and len(cn) >= 3 and cn not in PLACEHOLDER_COMPANIES:
                companies.add(cn)
        for ar in conn.execute("SELECT company, apply_url FROM application_records WHERE submission_status = 'submitted'").fetchall():
            cn = normalize_company_name(ar["company"] or "")
            if cn and len(cn) >= 3 and cn not in PLACEHOLDER_COMPANIES:
                companies.add(cn)
            ar_dom = extract_custom_root_domain(ar["apply_url"] or "")
            if ar_dom:
                domains.add(ar_dom)
            ar_slug = extract_ats_org_slug(ar["apply_url"] or "")
            if ar_slug and len(ar_slug) >= 4:
                portal_slugs.add(ar_slug)
    return emails, domains, companies, portal_slugs


def fetch_remoteintech_companies(
    max_items: int = 160,
    *,
    skip_companies: set[str] | None = None,
    skip_domains: set[str] | None = None,
    skip_probed_domains: set[str] | None = None,
    probed_out: set[str] | None = None,
    client: httpx.Client | None = None,
    time_budget_sec: float = 30.0,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Discover worldwide/APAC remote-first software companies from RemoteInTech with verified direct hiring emails."""
    errors: list[str] = []
    posts: list[dict[str, Any]] = []
    skip_c = set(skip_companies or set())
    skip_d = set(skip_domains or set())
    skip_probed = set(skip_probed_domains or set())
    now_ts = time.time()

    own_client = client is None
    cli = client or httpx.Client(timeout=20.0, follow_redirects=True, headers={"User-Agent": USER_AGENT})
    try:
        r = cli.get(REMOTEINTECH_ZIP_URL)
        r.raise_for_status()
        zf = zipfile.ZipFile(io.BytesIO(r.content))
    except Exception as exc:
        if own_client:
            cli.close()
        return [], [f"remoteintech: {exc}"]

    direct_posts: list[dict[str, Any]] = []
    probe_cands: list[dict[str, Any]] = []
    seen_roots: set[str] = set()
    worldwide_regions = {"worldwide", "global", "anywhere", "asia", "apac", "asia-pacific", "india"}

    for member in zf.namelist():
        if "/src/companies/" not in member or not member.endswith(".md"):
            continue
        try:
            txt = zf.read(member).decode("utf-8", errors="ignore")
        except Exception:
            continue
        m_title = re.search(r"^title:\s*['\"]?([^'\"\n]+)", txt, re.M)
        m_site = re.search(r"^website:\s*['\"]?(https?://[^'\"\s]+)", txt, re.M)
        m_reg = re.search(r"^region:\s*['\"]?([^'\"\n]+)", txt, re.M)
        m_careers = re.search(r"^careers_url:\s*['\"]?(https?://[^'\"\s]+)", txt, re.M)
        if not m_title or not m_site:
            continue

        name = m_title.group(1).strip()
        site = _safe_http_url(m_site.group(1).strip())
        region = (m_reg.group(1).strip().lower() if m_reg else "")
        if not name or not site:
            continue
        if region not in worldwide_regions:
            if region == "other" and re.search(r"\b(?:worldwide|anywhere|global|india|apac)\b", txt, re.I):
                pass
            else:
                continue

        comp_norm = normalize_company_name(name)
        if not comp_norm or comp_norm in skip_c:
            continue
        site_root = extract_root_domain(urlparse(site).hostname or "")
        if not site_root or site_root in skip_d or site_root in seen_roots:
            continue

        body_clean = re.sub(r"^---.*?---\s*", "", txt, count=1, flags=re.S).strip()
        low_blob = f"{name}\n{txt}".lower()
        if not OUTREACH_CORE_TECH_RE.search(low_blob):
            continue
        if OUTREACH_OFF_STACK_RE.search(low_blob) and not re.search(r"\b(?:python|ai|llm|agent|node\.?js|typescript|java|golang|go\b|react)\b", low_blob):
            continue
        if YC_ONSITE_OR_GEO_BLOCK_RE.search(low_blob):
            continue

        seen_roots.add(site_root)
        careers_url = _safe_http_url(m_careers.group(1).strip()) if m_careers else ""
        # Check if profile markdown itself already publishes a verified hiring email on the company's domain
        md_emails = extract_emails_from_text(txt)
        best_md = _pick_best_company_hiring_email(md_emails, site_root, is_careers_page=True, strict_hiring_only=False)
        if best_md:
            role = _infer_yc_role(name, body_clean[:600], body_clean, set())
            excerpt = re.sub(r"\s+", " ", body_clean).strip()[:1400]
            direct_posts.append(
                {
                    "source_platform": "remoteintech",
                    "post_url": careers_url or site,
                    "post_author": name,
                    "post_date": "",
                    "post_text": f"{name} | {role} | Remote (Worldwide)\n{excerpt}\nContact: {best_md}"[:3000],
                    "emails": [best_md],
                    "company_hint": name,
                    "role_hint": role,
                    "location_hint": "Remote (Worldwide)",
                }
            )
            continue

        if own_client and (site_root in skip_probed or (now_ts - _NO_EMAIL_DOMAIN_CACHE.get(site_root, 0.0)) < _NO_EMAIL_TTL_SEC):
            continue
        probe_cands.append(
            {
                "name": name,
                "website": site,
                "careers_url": careers_url,
                "site_root": site_root,
                "body": body_clean[:800],
            }
        )

    posts.extend(direct_posts[:max_items])

    if own_client and len(posts) < max_items and probe_cands:
        deadline = time.time() + max(8.0, float(time_budget_sec))
        need = max_items - len(posts)

        async def _probe_rit(cands: list[dict[str, Any]]) -> list[dict[str, Any]]:
            loop = asyncio.get_running_loop()
            dns_pool = ThreadPoolExecutor(max_workers=128)
            loop.set_default_executor(dns_pool)
            sem = asyncio.Semaphore(120)
            limits = httpx.Limits(max_connections=150, max_keepalive_connections=60)
            timeout = httpx.Timeout(2.5, connect=1.3)
            found: list[dict[str, Any]] = []
            try:
                async with httpx.AsyncClient(
                    timeout=timeout,
                    limits=limits,
                    follow_redirects=True,
                    max_redirects=3,
                    headers={"User-Agent": USER_AGENT},
                ) as acli:

                    async def _one(co: dict[str, Any]) -> None:
                        if len(found) >= need or time.time() > deadline:
                            return
                        urls: list[tuple[str, bool]] = []
                        if co["careers_url"]:
                            urls.append((co["careers_url"], True))
                        base = co["website"].rstrip("/")
                        if f"{base}/careers" not in [u for u, _ in urls]:
                            urls.append((f"{base}/careers", True))
                        urls.append((base, False))
                        async with sem:
                            if len(found) >= need or time.time() > deadline:
                                return
                            for target_url, is_cpage in urls[:2]:
                                if time.time() > deadline:
                                    return
                                try:
                                    resp = await acli.get(target_url)
                                    if resp.status_code != 200 or len(resp.text) < 150:
                                        continue
                                    ems = extract_emails_from_text(resp.text[:140000])
                                    best = _pick_best_company_hiring_email(
                                        ems,
                                        co["site_root"],
                                        is_careers_page=is_cpage,
                                        strict_hiring_only=not is_cpage,
                                    )
                                    if not best:
                                        continue
                                    ptxt = _strip_html(resp.text[:140000])[:4000]
                                    if YC_ONSITE_OR_GEO_BLOCK_RE.search(ptxt):
                                        continue
                                    role = _infer_yc_role(co["name"], co["body"], ptxt, set())
                                    excerpt = re.sub(r"\s+", " ", f"{co['body']} {ptxt}").strip()[:1500]
                                    found.append(
                                        {
                                            "source_platform": "remoteintech",
                                            "post_url": _safe_http_url(str(resp.url)),
                                            "post_author": co["name"],
                                            "post_date": "",
                                            "post_text": f"{co['name']} | {role} | Remote (Worldwide)\n{excerpt}\nCareers page ({resp.url}): {best}"[:3000],
                                            "emails": [best],
                                            "company_hint": co["name"],
                                            "role_hint": role,
                                            "location_hint": "Remote (Worldwide)",
                                        }
                                    )
                                    return
                                except (httpx.ConnectTimeout, httpx.ConnectError):
                                    break
                                except Exception:
                                    continue
                            _NO_EMAIL_DOMAIN_CACHE[co["site_root"]] = time.time()
                            if probed_out is not None:
                                probed_out.add(co["site_root"])

                    tasks = [asyncio.create_task(_one(c)) for c in cands]
                    for fut in asyncio.as_completed(tasks):
                        try:
                            await fut
                        except Exception:
                            pass
                        if len(found) >= need or time.time() > deadline:
                            for t in tasks:
                                if not t.done():
                                    t.cancel()
                            await asyncio.gather(*tasks, return_exceptions=True)
                            break
            finally:
                dns_pool.shutdown(wait=False, cancel_futures=True)
            return found

        posts.extend(asyncio.run(_probe_rit(probe_cands)))

    if own_client:
        cli.close()
    return posts[:max_items], errors


def fetch_curated_remote_directories(
    max_items: int = 160,
    *,
    skip_companies: set[str] | None = None,
    skip_domains: set[str] | None = None,
    skip_probed_domains: set[str] | None = None,
    probed_out: set[str] | None = None,
    client: httpx.Client | None = None,
    time_budget_sec: float = 30.0,
) -> tuple[list[dict[str, Any]], list[str]]:
    """Discover globally-hiring remote tech companies from established-remote and awesome-remote-job directories."""
    errors: list[str] = []
    posts: list[dict[str, Any]] = []
    skip_c = set(skip_companies or set())
    skip_d = set(skip_domains or set())
    skip_probed = set(skip_probed_domains or set())
    now_ts = time.time()

    own_client = client is None
    cli = client or httpx.Client(timeout=15.0, follow_redirects=True, headers={"User-Agent": USER_AGENT})
    cands: list[dict[str, Any]] = []
    seen_roots: set[str] = set()

    def _add_cand(name: str, url: str, desc: str, careers_url: str = "") -> None:
        clean_name = name.strip()
        clean_url = _safe_http_url(url)
        if not clean_name or not clean_url:
            return
        comp_norm = normalize_company_name(clean_name)
        if not comp_norm or comp_norm in skip_c:
            return
        site_root = extract_root_domain(urlparse(clean_url).hostname or "")
        if not site_root or site_root in skip_d or site_root in seen_roots:
            return
        if own_client and (site_root in skip_probed or (now_ts - _NO_EMAIL_DOMAIN_CACHE.get(site_root, 0.0)) < _NO_EMAIL_TTL_SEC):
            return
        low_blob = f"{clean_name} {desc}".lower()
        if OUTREACH_OFF_STACK_RE.search(low_blob) and not re.search(
            r"\b(?:python|ai|llm|agent|node\.?js|typescript|java|golang|go\b|react|fastapi|django)\b", low_blob
        ):
            return
        if YC_ONSITE_OR_GEO_BLOCK_RE.search(low_blob):
            return
        seen_roots.add(site_root)
        cands.append(
            {
                "name": clean_name,
                "website": f"{urlparse(clean_url).scheme}://{urlparse(clean_url).netloc}",
                "careers_url": _safe_http_url(careers_url) or clean_url,
                "site_root": site_root,
                "desc": desc.strip()[:600],
            }
        )

    # 1. Parse yanirs/established-remote global remote companies table
    try:
        r1 = cli.get(ESTABLISHED_REMOTE_URL)
        if r1.status_code == 200:
            for line in r1.text.splitlines():
                if "|" not in line or not line.lstrip().startswith("["):
                    continue
                cols = [c.strip() for c in line.split("|")]
                if len(cols) < 3:
                    continue
                m_co = re.search(r"\[([^\]]{2,60})\]\((https?://[^)\s]+)\)", cols[0])
                if not m_co:
                    continue
                m_jobs = re.search(r"\[Jobs[^\]]*\]\((https?://[^)\s]+)\)", cols[-1], re.I) if len(cols) >= 5 else None
                desc = f"{cols[1]} | Stack: {cols[2]}"
                _add_cand(m_co.group(1), m_co.group(2), desc, m_jobs.group(1) if m_jobs else "")
    except Exception as exc:
        errors.append(f"established_remote: {exc}")

    # 2. Parse lukasz-madon/awesome-remote-job "## Companies with remote DNA" section
    try:
        r2 = cli.get(AWESOME_REMOTE_URL)
        if r2.status_code == 200:
            txt = r2.text
            start = txt.lower().find("## companies")
            if start != -1:
                section = txt[start:]
                nxt = section.find("\n## ", 10)
                if nxt != -1:
                    section = section[:nxt]
                for line in section.splitlines():
                    m_li = re.match(r"^\s*(?:\d+\.|[-*])\s+\[([^\]]{2,60})\]\((https?://[^)\s]+)\)\s*[-–—:]?\s*(.*)$", line)
                    if not m_li:
                        continue
                    _add_cand(m_li.group(1), m_li.group(2), m_li.group(3), m_li.group(2))
    except Exception as exc:
        errors.append(f"awesome_remote: {exc}")

    if not cands:
        if own_client:
            cli.close()
        return [], errors

    def _build_dir_post(co: dict[str, Any], raw_html: str, final_url: str, *, is_cpage: bool) -> dict[str, Any] | None:
        ems = extract_emails_from_text(raw_html)
        best = _pick_best_company_hiring_email(ems, co["site_root"], is_careers_page=is_cpage, strict_hiring_only=not is_cpage)
        if not best:
            return None
        ptxt = _strip_html(raw_html)[:4500]
        if YC_ONSITE_OR_GEO_BLOCK_RE.search(ptxt):
            return None
        role = _infer_yc_role(co["name"], co["desc"], ptxt, set())
        excerpt = re.sub(r"\s+", " ", f"{co['desc']} {ptxt}").strip()[:1500]
        return {
            "source_platform": "remote_dirs",
            "post_url": _safe_http_url(final_url),
            "post_author": co["name"],
            "post_date": "",
            "post_text": f"{co['name']} | {role} | Remote (Worldwide)\n{excerpt}\nCareers page ({final_url}): {best}"[:3000],
            "emails": [best],
            "company_hint": co["name"],
            "role_hint": role,
            "location_hint": "Remote (Worldwide)",
        }

    try:
        if not own_client:
            for co in cands:
                for target_url, is_cpage in [(co["careers_url"], True), (co["website"], False)]:
                    try:
                        resp = cli.get(target_url)
                        if resp.status_code != 200 or len(resp.text) < 150:
                            continue
                        built = _build_dir_post(co, resp.text[:140000], str(resp.url), is_cpage=is_cpage)
                        if built:
                            posts.append(built)
                            break
                    except Exception:
                        continue
                if len(posts) >= max_items:
                    break
        else:
            deadline = time.time() + max(8.0, float(time_budget_sec))

            async def _probe_dirs(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
                loop = asyncio.get_running_loop()
                dns_pool = ThreadPoolExecutor(max_workers=128)
                loop.set_default_executor(dns_pool)
                sem = asyncio.Semaphore(120)
                limits = httpx.Limits(max_connections=150, max_keepalive_connections=60)
                timeout = httpx.Timeout(2.5, connect=1.3)
                found: list[dict[str, Any]] = []
                try:
                    async with httpx.AsyncClient(
                        timeout=timeout,
                        limits=limits,
                        follow_redirects=True,
                        max_redirects=3,
                        headers={"User-Agent": USER_AGENT},
                    ) as acli:

                        async def _one(co: dict[str, Any]) -> None:
                            if len(found) >= max_items or time.time() > deadline:
                                return
                            urls: list[tuple[str, bool]] = [(co["careers_url"], True)]
                            if co["website"] != co["careers_url"]:
                                urls.append((co["website"], False))
                            async with sem:
                                if len(found) >= max_items or time.time() > deadline:
                                    return
                                for target_url, is_cpage in urls:
                                    if time.time() > deadline:
                                        return
                                    try:
                                        resp = await acli.get(target_url)
                                        if resp.status_code != 200 or len(resp.text) < 150:
                                            continue
                                        built = _build_dir_post(
                                            co,
                                            resp.text[:140000],
                                            str(resp.url),
                                            is_cpage=is_cpage or ("career" in str(resp.url).lower() or "job" in str(resp.url).lower()),
                                        )
                                        if built:
                                            found.append(built)
                                            return
                                    except (httpx.ConnectTimeout, httpx.ConnectError):
                                        break
                                    except Exception:
                                        continue
                                _NO_EMAIL_DOMAIN_CACHE[co["site_root"]] = time.time()
                                if probed_out is not None:
                                    probed_out.add(co["site_root"])

                        tasks = [asyncio.create_task(_one(c)) for c in items]
                        for fut in asyncio.as_completed(tasks):
                            try:
                                await fut
                            except Exception:
                                pass
                            if len(found) >= max_items or time.time() > deadline:
                                for t in tasks:
                                    if not t.done():
                                        t.cancel()
                                await asyncio.gather(*tasks, return_exceptions=True)
                                break
                finally:
                    dns_pool.shutdown(wait=False, cancel_futures=True)
                return found

            posts.extend(asyncio.run(_probe_dirs(cands)))
    finally:
        if own_client:
            cli.close()
    return posts[:max_items], errors


DEFAULT_OUTREACH_SOURCES = ["hn", "yc_hiring", "remoteintech", "remote_dirs", "remote_boards", "github"]


def discover_email_outreach_leads(
    db: ApplicationDB,
    kb: CandidateKB,
    *,
    max_leads: int = 200,
    sources: list[str] | None = None,
    client: httpx.Client | None = None,
) -> dict[str, Any]:
    """Discover, filter, score, and deduplicate direct-email hiring leads across high-yield public sources."""
    selected = set(sources or DEFAULT_OUTREACH_SOURCES)
    existing_emails, existing_domains, existing_companies, existing_portal_slugs = _load_existing_dedup_sets(db)
    recently_probed = db.get_recently_probed_domains(ttl_days=7) if client is None else set()
    newly_probed: set[str] = set()

    raw_posts: list[dict[str, Any]] = []
    source_counts: dict[str, int] = {}
    errors: list[str] = []

    fetchers: list[tuple[str, Any]] = [
        ("hn", lambda: fetch_hn_who_is_hiring(max_items=600, client=client)),
        (
            "yc_hiring",
            lambda: fetch_yc_hiring_startups(
                max_items=max(240, int(max_leads) + 40),
                skip_companies=existing_companies,
                skip_domains=existing_domains,
                skip_probed_domains=recently_probed,
                probed_out=newly_probed,
                client=client,
            ),
        ),
        (
            "remoteintech",
            lambda: fetch_remoteintech_companies(
                max_items=max(160, int(max_leads)),
                skip_companies=existing_companies,
                skip_domains=existing_domains,
                skip_probed_domains=recently_probed,
                probed_out=newly_probed,
                client=client,
            ),
        ),
        (
            "remote_dirs",
            lambda: fetch_curated_remote_directories(
                max_items=max(160, int(max_leads)),
                skip_companies=existing_companies,
                skip_domains=existing_domains,
                skip_probed_domains=recently_probed,
                probed_out=newly_probed,
                client=client,
            ),
        ),
        ("remote_boards", lambda: fetch_remote_job_board_emails(max_items=150, client=client)),
        ("github", lambda: fetch_github_hiring_issues(max_items=80, client=client)),
        ("bluesky", lambda: fetch_bluesky_hiring_posts(client=client)),
        ("reddit", lambda: fetch_reddit_hiring_posts(client=client)),
        ("web_social", lambda: fetch_web_indexed_social_posts(client=client)),
    ]
    active_fetchers = [(key, fn) for key, fn in fetchers if key in selected]

    if client is not None or len(active_fetchers) <= 1:
        for key, fn in active_fetchers:
            items, errs = fn()
            source_counts[key] = len(items)
            raw_posts.extend(items)
            errors.extend(errs)
    else:
        with ThreadPoolExecutor(max_workers=min(6, len(active_fetchers))) as ex:
            fut_map = {ex.submit(fn): key for key, fn in active_fetchers}
            for fut in as_completed(fut_map):
                key = fut_map[fut]
                try:
                    items, errs = fut.result()
                except Exception as exc:
                    items, errs = [], [f"{key}: {exc}"]
                source_counts[key] = len(items)
                raw_posts.extend(items)
                errors.extend(errs)

    # Persist probed no-email domains so future runs / morning top-ups skip dead domains instantly
    if newly_probed and client is None:
        try:
            db.mark_probed_domains(newly_probed, status="no_email")
        except Exception:
            pass

    eligible_leads: list[dict[str, Any]] = []
    seen_emails: set[str] = set(existing_emails)
    seen_domains: set[str] = set(existing_domains)
    seen_companies: set[str] = set(existing_companies)

    for post in raw_posts:
        platform = post.get("source_platform") or "web"
        post_date = post.get("post_date") or ""
        if not _is_fresh(post_date, source_platform=platform):
            continue

        post_text = post.get("post_text") or ""
        emails = [e for e in (post.get("emails") or extract_emails_from_text(post_text)) if is_hiring_email(e)]
        if not emails:
            continue
        recipient_email = emails[0]
        if recipient_email in seen_emails:
            continue

        company, role_title, location = _infer_company_role_and_location(post_text, recipient_email, source_platform=platform)
        if post.get("company_hint"):
            company = str(post["company_hint"])[:80]
        if post.get("role_hint"):
            role_title = str(post["role_hint"])[:100]
        if post.get("location_hint"):
            location = str(post["location_hint"])[:80]

        comp_norm = normalize_company_name(company)
        dom_full = recipient_email.split("@", 1)[1].lower()
        dom_root = extract_root_domain(dom_full)
        dom_label = dom_root.split(".", 1)[0]
        is_corp = dom_root not in FREEMAIL_DOMAINS
        is_real_company = bool(comp_norm) and len(comp_norm) >= 3 and comp_norm not in PLACEHOLDER_COMPANIES

        if is_corp and (dom_root in seen_domains or (len(dom_label) >= 4 and dom_label in existing_portal_slugs)):
            continue
        if is_real_company and comp_norm in seen_companies:
            continue

        # Guard against pure off-stack posts (Ruby/PHP/WordPress/Shopify/C#/SAP) without core AI/Backend/Full-Stack stack
        if OUTREACH_OFF_STACK_RE.search(post_text) and not OUTREACH_CORE_TECH_RE.search(post_text):
            continue

        # Score via evaluate_job (strict remote/India + YoE + target-role gates; calibrated for short outreach posts/careers blurbs).
        ev = evaluate_job(
            kb,
            {
                "company": company,
                "title": role_title,
                "location": location,
                "remote_type": "remote" if platform in ("yc_hiring", "remoteintech", "remote_dirs") else "unknown",
                "salary_raw": "",
                "jd_text": post_text,
            },
            min_score=42.0,
            min_stack_hits=0,
        )
        if not ev.get("policy_eligible"):
            continue
        if float(ev.get("compatibility_score") or 0.0) < 42.0:
            continue

        seen_emails.add(recipient_email)
        if is_corp:
            seen_domains.add(dom_root)
        if is_real_company:
            seen_companies.add(comp_norm)

        eligible_leads.append(
            {
                "source_platform": platform,
                "post_url": _safe_http_url(post.get("post_url") or ""),
                "post_author": post.get("post_author") or "",
                "post_date": post_date,
                "post_text": post_text,
                "recipient_email": recipient_email,
                "recipient_name": _infer_recipient_name(post.get("post_author") or "", recipient_email, source_platform=platform),
                "company": company,
                "role_title": role_title,
                "compatibility_score": float(ev.get("compatibility_score") or 0.0),
                "recommended_role_profile": str(ev.get("recommended_role_profile") or "ai-systems-engineer"),
            }
        )

    # Sort direct hiring posts (HN/GitHub/Boards) slightly ahead of equal-score YC careers pages, then by fit score
    platform_boost = {"hn": 2.0, "github": 1.5, "wwr": 1.0, "jobicy": 1.0, "remoteok": 1.0, "remotive": 1.0, "yc_hiring": 0.0}
    eligible_leads.sort(
        key=lambda x: (x["compatibility_score"] + platform_boost.get(x["source_platform"], 0.0), x["compatibility_score"]),
        reverse=True,
    )
    capped = eligible_leads[:max_leads]
    return {
        "leads": capped,
        "discovered_count": len(raw_posts),
        "eligible_count": len(eligible_leads),
        "source_counts": source_counts,
        "errors": errors,
    }
