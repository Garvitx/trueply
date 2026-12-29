"""Makes the resume and cover letter PDFs: one column, selectable text, no pictures."""

from __future__ import annotations

from datetime import date
from html import escape
from pathlib import Path

from playwright.sync_api import Playwright
from pydantic import BaseModel, Field

from .facts import FactBank
from .profile import Profile
from .think import Claim, Tailored, entry_of

STYLE = """@page{size:A4;margin:13mm 16mm}*{box-sizing:border-box;margin:0;padding:0}
body{font:10pt/1.38 -apple-system,"Helvetica Neue",Arial,"Liberation Sans",sans-serif;color:#1a1a1a}
h1{font-size:20pt;line-height:1.15}.contact{font-size:9pt;color:#333;margin-top:1mm}
h2{font-size:10.5pt;letter-spacing:.3px;border-bottom:.8pt solid #888;margin:4mm 0 1.6mm;padding-bottom:.6mm}
.item{margin-bottom:2.2mm}.head{break-after:avoid}.head b{font-size:10.3pt}.meta{color:#444}
ul{padding-left:4.6mm;margin-top:.5mm}li{margin-bottom:.4mm;break-inside:avoid}p{margin-bottom:1mm}
.letter{font-size:11pt;line-height:1.5}.letter p{margin-bottom:4mm}"""


class Line(BaseModel):
    """One line of the resume and where it comes from."""

    text: str
    sources: list[str] = Field(default_factory=list)


class Block(BaseModel):
    head: str
    meta: str = ""
    lines: list[Line] = Field(default_factory=list)


class ResumeDoc(BaseModel):
    name: str
    contact: str
    summary: Line | None = None
    sections: list[tuple[str, list[Block]]] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)


def contact_line(profile: Profile) -> str:
    get = profile.answers.get
    links = [(get(k) or "").removeprefix("https://").removeprefix("www.").rstrip("/") for k in ("linkedin", "github", "website")]
    return " | ".join(filter(None, [", ".join(filter(None, (get("city"), get("country")))), get("phone"), get("email"), *links]))


def build_resume(profile: Profile, tailored: Tailored) -> ResumeDoc:
    """Dates, titles and employers come straight from the fact bank. Only the bullets were reworded."""
    bank, get = profile.facts, profile.answers.get
    chosen: dict[str, list[Claim]] = {}
    for bullet in tailored.bullets:
        chosen.setdefault(entry_of(bullet, bank) or "", []).append(bullet)

    def block(fact, bullets: list[Line]) -> Block:
        head = ", ".join(filter(None, (fact.title, fact.organisation))) or fact.text
        return Block(head=head, meta=" | ".join(filter(None, (" - ".join(filter(None, (fact.start, fact.end))), fact.place))), lines=bullets)

    def bullets(fact) -> list[Line]:
        if picked := chosen.get(fact.id):
            return [Line(text=b.text, sources=b.sources) for b in picked]
        return [Line(text=c.text, sources=[c.id]) for c in bank.children(fact.id)]

    jobs = [block(f, bullets(f)) for f in bank.facts if f.kind == "job"]
    projects = [f for f in bank.facts if f.kind == "project"]
    order = {entry: i for i, entry in enumerate(chosen)}
    projects = sorted((f for f in projects if f.id in chosen), key=lambda f: order[f.id]) or projects[:3]
    skills = {f.id: f.text for f in bank.facts if f.kind == "skill"}
    ordered = [s for s in dict.fromkeys(tailored.skill_ids) if s in skills] + [s for s in skills if s not in tailored.skill_ids]
    sections = [("Experience", jobs), ("Projects", [block(f, bullets(f)) for f in projects]),
                ("Education", [block(f, [Line(text=c.text, sources=[c.id]) for c in bank.children(f.id)]) for f in bank.facts if f.kind == "education"]),
                ("Other", [Block(head="", lines=[Line(text=f.text, sources=[f.id]) for f in bank.facts if f.kind == "other"])])]
    return ResumeDoc(name=get("full_name", ""), contact=contact_line(profile),
                     summary=Line(text=tailored.summary.text, sources=tailored.summary.sources),
                     sections=[(title, blocks) for title, blocks in sections if any(b.head or b.lines for b in blocks)],
                     skills=[skills[s] for s in ordered])


def resume_html(doc: ResumeDoc) -> str:
    parts = [f"<h1>{escape(doc.name)}</h1><p class=contact>{escape(doc.contact)}</p>"]
    if doc.summary:
        parts.append(f"<h2>SUMMARY</h2><p>{escape(doc.summary.text)}</p>")
    for title, blocks in doc.sections:
        parts.append(f"<h2>{escape(title.upper())}</h2>")
        for block in blocks:
            head = f"<div class=head><b>{escape(block.head)}</b>" + (f"<div class=meta>{escape(block.meta)}</div>" if block.meta else "") + "</div>" if block.head else ""
            lines = "<ul>" + "".join(f"<li>{escape(line.text)}</li>" for line in block.lines) + "</ul>" if block.lines else ""
            parts.append(f"<div class=item>{head}{lines}</div>")
    if doc.skills:
        parts.append(f"<h2>SKILLS</h2><p>{escape(', '.join(doc.skills))}</p>")
    return _page(f"{doc.name} - Resume", "".join(parts))


def letter_html(name: str, contact: str, company: str, paragraphs: list[str]) -> str:
    body = "".join(f"<p>{escape(p)}</p>" for p in paragraphs)
    return _page(f"{name} - Cover letter", f"<h1>{escape(name)}</h1><p class=contact>{escape(contact)}</p><br><div class=letter>"
                 f"<p>{date.today():%d %B %Y}</p><p>Dear {escape(company)} hiring team,</p>{body}<p>Best regards,<br>{escape(name)}</p></div>")


def _page(title: str, body: str) -> str:
    return f'<!doctype html><html lang="en"><head><meta charset="utf-8"><title>{escape(title)}</title><style>{STYLE}</style></head><body>{body}</body></html>'


def save_pdf(playwright: Playwright, html: str, path: Path) -> None:
    browser = playwright.chromium.launch(headless=True)
    try:
        page = browser.new_page()
        page.set_content(html)
        page.pdf(path=path, prefer_css_page_size=True)
    finally:
        browser.close()
