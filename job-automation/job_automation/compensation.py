"""Dynamic role- and market-calibrated compensation engine (respects >=10 LPA INR hard floor)."""

from __future__ import annotations

import re
from typing import Any

USD_TO_INR = 86.0
FLOOR_INR = 1_000_000  # 10 LPA INR hard minimum confirmed by candidate

# Competitive mid-level (~2.5 YoE) market bands in INR (India remote) and USD (global remote hiring in India)
ROLE_MARKET_BANDS_INR: dict[str, tuple[int, int]] = {
    "ai-systems-engineer": (1_600_000, 2_400_000),
    "ai-infrastructure-engineer": (1_600_000, 2_400_000),
    "ai-agent-engineer": (1_500_000, 2_200_000),
    "applied-ai-engineer": (1_400_000, 2_200_000),
    "llm-engineer": (1_500_000, 2_200_000),
    "generative-ai-engineer": (1_400_000, 2_000_000),
    "forward-deployed-engineer": (1_500_000, 2_300_000),
    "python-backend-engineer": (1_400_000, 2_000_000),
    "machine-learning-engineer": (1_400_000, 2_100_000),
}

ROLE_MARKET_BANDS_USD: dict[str, tuple[int, int]] = {
    "ai-systems-engineer": (40_000, 70_000),
    "ai-infrastructure-engineer": (42_000, 72_000),
    "ai-agent-engineer": (38_000, 65_000),
    "applied-ai-engineer": (36_000, 62_000),
    "llm-engineer": (38_000, 65_000),
    "generative-ai-engineer": (35_000, 60_000),
    "forward-deployed-engineer": (40_000, 68_000),
    "python-backend-engineer": (34_000, 58_000),
    "machine-learning-engineer": (36_000, 62_000),
}


def parse_salary_range(text: str) -> dict[str, Any] | None:
    """Extract published INR LPA or USD annual salary band from JD or salary string."""
    if not text:
        return None

    # INR LPA: e.g. "15-22 LPA", "₹18L - ₹25L", "12 to 18 lakhs"
    m_lpa = re.search(
        r"(?:₹|rs\.?|inr)?\s*(\d{1,2}(?:\.\d+)?)\s*(?:lpa|l\b|lakhs?)?\s*(?:-|to|–|—)\s*(?:₹|rs\.?|inr)?\s*(\d{1,2}(?:\.\d+)?)\s*(?:lpa|lakhs?|l\b)",
        text,
        re.IGNORECASE,
    )
    if m_lpa:
        lo, hi = float(m_lpa.group(1)) * 100_000, float(m_lpa.group(2)) * 100_000
        if 300_000 <= lo <= hi <= 20_000_000:
            return {"currency": "INR", "min": int(lo), "max": int(hi), "raw": m_lpa.group(0)}

    # USD annual: e.g. "$60,000 - $90,000", "$80k - $120k"
    m_usd = re.search(
        r"\$\s*(\d{2,3}(?:,\d{3})?|\d{2,3}\s*k)\s*(?:-|to|–|—)\s*\$?\s*(\d{2,3}(?:,\d{3})?|\d{2,3}\s*k)",
        text,
        re.IGNORECASE,
    )
    if m_usd:
        def _to_usd(s: str) -> int:
            s_clean = s.lower().replace(",", "").replace(" ", "")
            if s_clean.endswith("k"):
                return int(float(s_clean[:-1]) * 1000)
            return int(float(s_clean))

        lo, hi = _to_usd(m_usd.group(1)), _to_usd(m_usd.group(2))
        if 10_000 <= lo <= hi <= 500_000:
            return {"currency": "USD", "min": lo, "max": hi, "raw": m_usd.group(0)}

    return None


def recommend_compensation(
    *,
    role_slug: str,
    location: str,
    salary_raw: str,
    jd_text: str,
    compatibility_score: float,
    comp_prefs: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Calibrate target compensation dynamically to role, geography, and published JD range."""
    floor_inr = int((comp_prefs or {}).get("minimum_floor_inr_annual", FLOOR_INR))
    parsed = parse_salary_range(f"{salary_raw}\n{jd_text}")

    loc_low = (location or "").lower()
    is_india_domestic = ("india" in loc_low and "global" not in loc_low and "worldwide" not in loc_low and "anywhere" not in loc_low)

    # Strong fit positions toward 65-75th percentile of band; moderate fit toward 50-60th
    percentile = 0.70 if compatibility_score >= 78 else (0.58 if compatibility_score >= 65 else 0.45)

    if parsed:
        cur = parsed["currency"]
        lo, hi = parsed["min"], parsed["max"]
        if cur == "INR":
            if hi < floor_inr:
                return {
                    "meets_floor": False,
                    "currency": "INR",
                    "target_amount": floor_inr,
                    "target_label": f"{floor_inr / 100_000:.1f} LPA INR",
                    "published_band": parsed,
                    "rationale": f"Published max ({hi / 100_000:.1f} LPA) is below candidate's 10 LPA INR minimum floor.",
                }
            target = max(floor_inr, int(round((lo + (hi - lo) * percentile) / 50_000) * 50_000))
            return {
                "meets_floor": True,
                "currency": "INR",
                "target_amount": target,
                "target_label": f"{target / 100_000:.1f} LPA INR",
                "published_band": parsed,
                "rationale": f"Calibrated to published JD band ({parsed['raw']}) at {int(percentile*100)}th percentile based on fit score ({compatibility_score:.0f}/100).",
            }
        else:
            max_inr = hi * USD_TO_INR
            if max_inr < floor_inr:
                return {
                    "meets_floor": False,
                    "currency": "USD",
                    "target_amount": int(floor_inr / USD_TO_INR),
                    "target_label": f"${int(floor_inr / USD_TO_INR):,} USD/year",
                    "published_band": parsed,
                    "rationale": f"Published max (${hi:,} USD) converts below 10 LPA INR floor.",
                }
            # For US-level bands ($120k+), target realistic mid-lower of published band unless global-flat
            adj_pct = 0.50 if hi >= 140_000 else percentile
            target_usd = max(int(floor_inr / USD_TO_INR), int(round((lo + (hi - lo) * adj_pct) / 1000) * 1000))
            return {
                "meets_floor": True,
                "currency": "USD",
                "target_amount": target_usd,
                "target_label": f"${target_usd:,} USD/year (approx. {target_usd * USD_TO_INR / 100_000:.1f} LPA INR)",
                "published_band": parsed,
                "rationale": f"Calibrated dynamically to published USD band ({parsed['raw']}) rather than underpricing at minimum floor.",
            }

    # No published range: calibrate to India domestic vs global remote market bands
    if is_india_domestic:
        lo, hi = ROLE_MARKET_BANDS_INR.get(role_slug, (1_400_000, 2_000_000))
        target = max(floor_inr, int(round((lo + (hi - lo) * percentile) / 50_000) * 50_000))
        return {
            "meets_floor": True,
            "currency": "INR",
            "target_amount": target,
            "target_label": f"{target / 100_000:.1f} LPA INR (flexible within {lo / 100_000:.0f}–{hi / 100_000:.0f} LPA)",
            "published_band": None,
            "rationale": f"Role-calibrated India remote market band for {role_slug} (~2.5 YoE production AI/backend), above 10 LPA floor.",
        }

    lo_u, hi_u = ROLE_MARKET_BANDS_USD.get(role_slug, (36_000, 62_000))
    target_u = int(round((lo_u + (hi_u - lo_u) * percentile) / 1000) * 1000)
    return {
        "meets_floor": True,
        "currency": "USD",
        "target_amount": target_u,
        "target_label": f"${target_u:,} USD/year (approx. {target_u * USD_TO_INR / 100_000:.1f} LPA INR)",
        "published_band": None,
        "rationale": f"Role-calibrated global-remote (hiring in India) USD band for {role_slug}, positioned competitively above the 10 LPA INR floor.",
    }
