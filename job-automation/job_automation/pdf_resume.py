"""ATS-clean tailored PDF Résumé and Cover Letter generator using fpdf2."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fpdf import FPDF


def _clean_latin1(text: str) -> str:
    """Normalize typography to clean Latin-1/ASCII so standard Helvetica PDF fonts render reliably."""
    replacements = {
        "\u2014": " - ",
        "\u2013": "-",
        "\u2018": "'",
        "\u2019": "'",
        "\u201c": '"',
        "\u201d": '"',
        "\u2022": "-",
        "\u00a0": " ",
        "\u2265": ">=",
        "\u2264": "<=",
        "\u2192": "->",
        "\u20b9": "INR ",
    }
    out = text or ""
    for k, v in replacements.items():
        out = out.replace(k, v)
    return out.encode("latin-1", "replace").decode("latin-1")


class _ATSResumePDF(FPDF):
    def footer(self) -> None:
        self.set_y(-10)
        self.set_font("Helvetica", "", 7.5)
        self.set_text_color(120, 125, 135)
        self.cell(0, 5, f"Page {self.page_no()}", align="R")


def _section_heading(pdf: FPDF, title: str) -> None:
    pdf.ln(2.5)
    pdf.set_font("Helvetica", "B", 10)
    pdf.set_text_color(20, 45, 85)
    pdf.cell(0, 5.5, _clean_latin1(title.upper()), new_x="LMARGIN", new_y="NEXT")
    y = pdf.get_y()
    pdf.set_draw_color(180, 195, 215)
    pdf.set_line_width(0.3)
    pdf.line(pdf.l_margin, y, pdf.w - pdf.r_margin, y)
    pdf.ln(1.8)
    pdf.set_text_color(30, 34, 42)


def _bullet(pdf: FPDF, text: str) -> None:
    pdf.set_font("Helvetica", "", 8.8)
    x_start = pdf.l_margin
    pdf.set_x(x_start + 2)
    pdf.cell(3.5, 4.3, "-")
    pdf.multi_cell(pdf.w - pdf.r_margin - (x_start + 5.5), 4.3, _clean_latin1(text), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(0.5)


def generate_tailored_resume_pdf(
    output_path: Path,
    *,
    personal: dict[str, Any],
    role_profile: dict[str, Any],
    employment_roles: list[dict[str, Any]],
    skills_grouped: list[tuple[str, list[str]]],
    featured_projects: list[dict[str, Any]],
    education_data: dict[str, Any],
    include_education: bool = False,
) -> Path:
    """Render an ATS-parsable, single-column tailored PDF résumé from verified KB facts."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    pdf = _ATSResumePDF(orientation="P", unit="mm", format="A4")
    pdf.set_margins(14, 12, 14)
    pdf.set_auto_page_break(auto=True, margin=13)
    pdf.add_page()

    # Header
    pdf.set_font("Helvetica", "B", 17)
    pdf.set_text_color(15, 32, 65)
    pdf.cell(0, 7.5, _clean_latin1(personal.get("full_name", "Candidate")), new_x="LMARGIN", new_y="NEXT")

    role_title = role_profile.get("role_title") or personal.get("headline", "Software Engineer")
    pdf.set_font("Helvetica", "B", 10)
    pdf.set_text_color(55, 75, 110)
    pdf.cell(0, 5, _clean_latin1(f"{role_title}  |  Production AI Platforms, Agents & Backend Systems"), new_x="LMARGIN", new_y="NEXT")

    contact = personal.get("contact", {})
    links = personal.get("links", {})
    loc = personal.get("location", {})
    meta_line = " | ".join(
        p
        for p in [
            f"{loc.get('city', '')}, {loc.get('country', '')} (Remote)".strip(" ,"),
            contact.get("phone", ""),
            contact.get("email", ""),
            (links.get("linkedin", "")).replace("https://", ""),
            (links.get("github", "")).replace("https://", ""),
        ]
        if p
    )
    pdf.set_font("Helvetica", "", 8.5)
    pdf.set_text_color(70, 76, 86)
    pdf.cell(0, 4.5, _clean_latin1(meta_line), new_x="LMARGIN", new_y="NEXT")

    # Summary
    _section_heading(pdf, "Professional Summary")
    pdf.set_font("Helvetica", "", 9)
    pdf.multi_cell(0, 4.4, _clean_latin1(role_profile.get("tailored_summary", "").strip()))

    # Technical Skills
    _section_heading(pdf, "Technical Skills")
    for label, items in skills_grouped:
        if not items:
            continue
        pdf.set_font("Helvetica", "B", 8.6)
        label_str = _clean_latin1(f"{label}: ")
        pdf.write(4.3, label_str)
        pdf.set_font("Helvetica", "", 8.6)
        pdf.multi_cell(0, 4.3, _clean_latin1(", ".join(items)))
        pdf.ln(0.4)

    # Professional Experience (canonical employment history; role-tailored highlights where available)
    _section_heading(pdf, "Professional Experience")
    tailored_map: dict[str, list[str]] = role_profile.get("tailored_resume_highlights", {})

    for role in employment_roles:
        rid = role["id"]
        header_left = f"{role['company']} - {role['title']}"
        date_range = f"{role['start_date']} - {role['end_date']}"
        sub_meta = f"{role.get('employment_type', '')}, {role.get('work_mode', 'Remote')}"

        pdf.set_font("Helvetica", "B", 9.6)
        pdf.set_text_color(18, 35, 65)
        w_total = pdf.w - pdf.l_margin - pdf.r_margin
        pdf.cell(w_total * 0.72, 4.8, _clean_latin1(header_left))
        pdf.set_font("Helvetica", "B", 8.6)
        pdf.set_text_color(80, 88, 100)
        pdf.cell(w_total * 0.28, 4.8, _clean_latin1(date_range), align="R", new_x="LMARGIN", new_y="NEXT")

        pdf.set_font("Helvetica", "I", 8.3)
        pdf.set_text_color(90, 96, 108)
        pdf.cell(0, 4.0, _clean_latin1(sub_meta), new_x="LMARGIN", new_y="NEXT")
        pdf.set_text_color(30, 34, 42)

        bullets = tailored_map.get(rid) or role.get("key_verified_contributions") or [role.get("summary", "")]
        for b in bullets[:4]:
            if b:
                _bullet(pdf, b)
        pdf.ln(1.2)

    # Featured Open-Source / Independent Projects
    if featured_projects:
        _section_heading(pdf, "Selected Engineering Projects")
        for proj in featured_projects[:4]:
            pdf.set_font("Helvetica", "B", 9.2)
            pdf.set_text_color(18, 35, 65)
            pdf.cell(0, 4.6, _clean_latin1(proj["name"]), new_x="LMARGIN", new_y="NEXT")
            pdf.set_text_color(30, 34, 42)
            p_bullets = proj.get("descriptions", {}).get("resume_bullets", [])
            if p_bullets:
                _bullet(pdf, p_bullets[0])
            pdf.ln(0.5)

    # Education (respects candidate's compulsory_fields_only disclosure rule!)
    if include_education:
        insts = education_data.get("institutions", [])
        if insts:
            inst = insts[0]
            _section_heading(pdf, "Education")
            pdf.set_font("Helvetica", "B", 9.2)
            pdf.cell(0, 4.5, _clean_latin1(inst.get("institution", "")), new_x="LMARGIN", new_y="NEXT")
            pdf.set_font("Helvetica", "", 8.8)
            deg_line = f"{inst.get('degree', '')} | CGPA: {inst.get('gpa', '')}/{inst.get('gpa_scale', '10.0')}"
            pdf.cell(0, 4.4, _clean_latin1(deg_line), new_x="LMARGIN", new_y="NEXT")

    pdf.output(str(output_path))
    return output_path


def generate_cover_letter_pdf(output_path: Path, *, personal: dict[str, Any], company: str, title: str, body_paragraphs: list[str]) -> Path:
    """Render a crisp, ATS-clean tailored cover letter PDF."""
    output_path.parent.mkdir(parents=True, exist_ok=True)
    pdf = FPDF(orientation="P", unit="mm", format="A4")
    pdf.set_margins(20, 18, 20)
    pdf.set_auto_page_break(auto=True, margin=18)
    pdf.add_page()

    pdf.set_font("Helvetica", "B", 15)
    pdf.set_text_color(15, 32, 65)
    pdf.cell(0, 7, _clean_latin1(personal.get("full_name", "Candidate")), new_x="LMARGIN", new_y="NEXT")

    contact = personal.get("contact", {})
    links = personal.get("links", {})
    pdf.set_font("Helvetica", "", 8.8)
    pdf.set_text_color(80, 88, 100)
    pdf.cell(
        0,
        4.5,
        _clean_latin1(f"{contact.get('email', '')} | {contact.get('phone', '')} | {links.get('github', '')}"),
        new_x="LMARGIN",
        new_y="NEXT",
    )
    pdf.ln(5)

    pdf.set_font("Helvetica", "B", 10.5)
    pdf.set_text_color(20, 45, 85)
    pdf.cell(0, 5.5, _clean_latin1(f"Application: {title} - {company}"), new_x="LMARGIN", new_y="NEXT")
    pdf.ln(4)

    pdf.set_font("Helvetica", "", 10)
    pdf.set_text_color(30, 34, 42)
    for para in body_paragraphs:
        pdf.multi_cell(0, 5.2, _clean_latin1(para.strip()))
        pdf.ln(3.5)

    pdf.output(str(output_path))
    return output_path
