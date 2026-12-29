"""Finding the application form. One small adapter for each platform, and a general one for the rest."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
from playwright.sync_api import Error as BrowserError
from playwright.sync_api import Frame, Page

from .form import Field, FillError, fill, norm, pick_place, read_form

SUBMIT = re.compile(r"^\W*(?:submit(?: (?:my |your )?application)?|submit form|send(?: (?:my |your )?application)?|apply(?: now)?|finish|complete application)\W*$", re.I)
NEXT = re.compile(r"^\W*(?:next(?: step| page)?|continue|save (?:and|&) (?:continue|next)|proceed|review(?: application)?)\W*$", re.I)
APPLY = re.compile(r"^\W*(?:apply|apply (?:now|here|online|for this (?:job|role|position)|to this job|today|manually)|i'?m interested|start (?:your )?application)\W*$", re.I)
SUCCESS = re.compile(r"thank(?:s| you) for (?:applying|your (?:application|interest|submission))|application (?:has been |was |is )?(?:successfully )?(?:submitted|received|sent)"
                     r"|(?:we(?:'ve| have)? |successfully )(?:received|submitted) your application|your application (?:has been|was) (?:submitted|received|sent)|application complete", re.I)
CLOSED = re.compile(r"no longer (?:accepting|available|open|active)|position (?:has been|is) (?:filled|closed)|job (?:is|has) (?:closed|expired)|job (?:posting )?(?:was |is )?not found"
                    r"|posting (?:has )?(?:closed|expired)|this job (?:post )?(?:doesn.t|does not) exist|couldn.t find anything here", re.I)
LOGIN = re.compile(r"\b(?:sign in|log ?in) to (?:continue|apply)|create an account to apply|please (?:sign|log) ?in", re.I)
CODE = re.compile(r"(?:verification|security|one[- ]time|confirmation) code|\bOTP\b|enter the code", re.I)


@dataclass
class Posting:
    platform: str
    company: str
    title: str
    location: str
    description: str
    form_url: str
    links: list[str] = field(default_factory=list)  # links to the company's own site


class Stop(Exception):
    """This job cannot go on by itself. kind says why, the message is written for the person."""

    def __init__(self, kind: str, message: str, question: dict | None = None):
        super().__init__(message)
        self.kind, self.question = kind, question


class Site:
    """The general adapter: works from labels and button texts."""

    name = "other"
    hosts: tuple[str, ...] = ()

    @classmethod
    def owns(cls, url: str) -> bool:
        host = urlsplit(url).hostname or ""
        return any(host == h or host.endswith("." + h) for h in cls.hosts)

    # Reading the job

    def open_posting(self, page: Page, url: str) -> None:
        response = go(page, url)
        if response in (404, 410):
            raise Stop("closed", "This job page no longer exists.")
        if response >= 400:
            raise Stop("site", f"The site answered with an error ({response}). It may block automated visits.")

    def posting(self, page: Page) -> Posting:
        title = text_of(page, "h1") or text_of(page, "h2") or page.title()
        name = meta(page, "og:site_name") or re.split(r"\s+[|\u2013\u2014\-@]\s+| at ", page.title())[-1]
        structured = json_ld(page)
        return Posting(self.name, structured.get("company") or name.strip(), structured.get("title") or title,
                       structured.get("location") or "", body_text(page), page.url, company_links(page))

    def open_form(self, page: Page) -> Page | Frame:
        """Go from the job page to the form itself."""
        for _ in range(3):
            stop_if_blocked(page)
            for where in [page, *(frame for frame in page.frames if frame != page.main_frame)]:
                if looks_like_application(where):
                    return where
            button = apply_button(page)
            if button is None:
                break
            before = page.url
            try:
                with page.context.expect_page(timeout=1500) as opened:
                    button.click(timeout=5000)
                new = opened.value
                new.wait_for_load_state("domcontentloaded")
                address = new.url
                new.close()
                go(page, address)
            except BrowserError:
                settle(page, moved_from=before)
        raise Stop("form", "No application form was found on this page.")

    # Filling

    def fill(self, where: Page | Frame, field: Field, value: Any) -> None:
        fill(where, field, value)

    def settled(self, where: Page | Frame) -> None:
        """Wait until the site has finished whatever it does with the attached resume."""
        for _ in range(20):
            if not re.search(r"(?:analy[sz]ing|parsing|reading|uploading|processing)[\w ]{0,20}(?:resume|cv|file|\.\.\.|\u2026)", body_text(where), re.I):
                return
            where.wait_for_timeout(500)

    # Sending it

    def button(self, where: Page | Frame, pattern: re.Pattern[str]):
        for candidate in where.locator("button:visible, input[type=submit]:visible, input[type=button]:visible, a[role=button]:visible").all():
            label = candidate.inner_text().strip() or candidate.get_attribute("value") or candidate.get_attribute("aria-label") or ""
            if pattern.match(" ".join(label.split())) and candidate.is_enabled():
                return candidate
        return None

    def thanks(self, page: Page, where: Page | Frame) -> set[str]:
        """The words on the page that sound like a confirmation. Only those that appear after the click count."""
        texts = [body_text(page)]
        try:
            if where != page and not where.is_detached():
                texts.append(where.inner_text("body"))
        except BrowserError:
            pass
        return {" ".join(match[0].lower().split()) for text in texts for match in SUCCESS.finditer(text)}


class Greenhouse(Site):
    name, hosts = "greenhouse", ("greenhouse.io",)

    def posting(self, page: Page) -> Posting:
        match = re.match(r"Job Application for (.+) at (.+)$", page.title())
        title = text_of(page, "h1") or (match[1] if match else page.title())
        company = match[2] if match else text_of(page, ".company-name").removeprefix("at ")
        return Posting(self.name, company, title, text_of(page, ".job__location, .location"),
                       text_of(page, ".job__description, #content", lines=True) or body_text(page), page.url, company_links(page))

    def open_form(self, page: Page) -> Page | Frame:
        page.wait_for_selector("#first_name", timeout=15000)
        return page


class Lever(Site):
    name, hosts = "lever", ("lever.co",)

    def open_posting(self, page: Page, url: str) -> None:
        super().open_posting(page, re.sub(r"/apply/?(?:\?.*)?$", "", url))

    def posting(self, page: Page) -> Posting:
        title = text_of(page, ".posting-headline h2")
        company = page.title().removesuffix(title).strip(" -\u2013") or meta(page, "og:title").split(" - ")[0]
        return Posting(self.name, company, title, text_of(page, ".posting-categories .location, .location"),
                       text_of(page, ".section-wrapper.page-full-width", lines=True) or body_text(page),
                       page.url.split("?")[0].rstrip("/") + "/apply", company_links(page))

    def open_form(self, page: Page) -> Page | Frame:
        if not page.url.rstrip("/").endswith("/apply"):
            go(page, page.url.split("?")[0].rstrip("/") + "/apply")
        page.wait_for_selector("input[name=email]", timeout=15000)
        return page

    def fill(self, where: Page | Frame, field: Field, value: Any) -> None:
        """Lever empties the location again unless one of its suggestions is chosen."""
        if field.selector != '[id="location-input"]':
            return super().fill(where, field, value)
        box = where.locator(field.selector)
        box.fill("", timeout=5000)
        box.press_sequentially(str(value), delay=25)
        suggestions = where.locator(".dropdown-location:visible")
        for _ in range(24):
            where.wait_for_timeout(250)
            if (index := pick_place(suggestions.all_inner_texts(), str(value))) is not None:
                suggestions.nth(index).click(timeout=3000)
                return
        if field.required:
            raise FillError(f"'{field.label}' does not know the place '{value}'.")


class Ashby(Site):
    name, hosts = "ashby", ("ashbyhq.com",)

    def open_posting(self, page: Page, url: str) -> None:
        super().open_posting(page, re.sub(r"/application/?(?:\?.*)?$", "", url))
        try:
            page.wait_for_selector("h1", timeout=15000)
        except BrowserError:
            raise Stop("closed", "This job page is empty. The job may be closed.") from None

    def posting(self, page: Page) -> Posting:
        title, _, company = page.title().rpartition(" @ ")
        text = body_text(page)
        place = re.search(r"^Location\s*\n+\s*(.+)$", text, re.M)
        return Posting(self.name, company, title or text_of(page, "h1"), place[1].strip() if place else "", text,
                       page.url.split("?")[0].rstrip("/") + "/application", company_links(page))

    def open_form(self, page: Page) -> Page | Frame:
        if not page.url.split("?")[0].rstrip("/").endswith("/application"):
            go(page, page.url.split("?")[0].rstrip("/") + "/application")
        page.wait_for_selector("[id=_systemfield_name], form input, [data-field-path]", timeout=15000)
        return page


ADAPTERS: list[type[Site]] = [Greenhouse, Lever, Ashby]


def site_for(url: str) -> Site:
    return next((adapter() for adapter in ADAPTERS if adapter.owns(url)), Site())


def embedded_job(page: Page) -> str | None:
    """Many company sites show a Greenhouse, Lever or Ashby form inside their own page. Go to the original."""
    for frame in page.frames:
        parts = urlsplit(frame.url)
        query = parse_qs(parts.query)
        if (parts.hostname or "").endswith("greenhouse.io") and query.get("for") and query.get("token"):
            return f"https://job-boards.greenhouse.io/{query['for'][0]}/jobs/{query['token'][0]}"
        if (parts.hostname or "").endswith(("lever.co", "ashbyhq.com")) and len(parts.path) > 20:
            return frame.url
    return None


def find_elsewhere(company: str, title: str, location: str) -> str | None:
    """The same job on the company's own board, for sites that ban automated applications."""
    slug = re.sub(r"\W+", "", company).lower()
    boards = [(f"https://boards-api.greenhouse.io/v1/boards/{slug}/jobs", "absolute_url", "title"),
              (f"https://api.lever.co/v0/postings/{slug}?mode=json", "hostedUrl", "text"),
              (f"https://api.ashbyhq.com/posting-api/job-board/{slug}", "jobUrl", "title")]
    for address, link, name in boards:
        try:
            data = httpx.get(address, timeout=15).json()
        except (httpx.HTTPError, ValueError):
            continue
        for job in (data if isinstance(data, list) else data.get("jobs", [])):
            place = job.get("location") or (job.get("categories") or {}).get("location") or ""
            place = place.get("name", "") if isinstance(place, dict) else str(place)
            if norm(job.get(name, "")) == norm(title) and (not location or not place or set(norm(place).split()) & set(norm(location).split())):
                return job.get(link)
    return None


# Page helpers

def go(page: Page, url: str) -> int:
    try:
        response = page.goto(url, wait_until="domcontentloaded", timeout=45000)
    except BrowserError as error:
        reason = "took too long to load" if "Timeout" in str(error) else "could not be opened"
        raise Stop("site", f"The page {reason}: {url}") from None
    settle(page)
    return response.status if response else 200


def settle(page: Page, moved_from: str | None = None) -> None:
    """Wait until the page has stopped changing, for 6 seconds at most."""
    try:
        page.wait_for_load_state("networkidle", timeout=6000)
    except BrowserError:
        pass
    page.wait_for_timeout(300)


def text_of(where: Page | Frame, selector: str, lines: bool = False) -> str:
    found = where.locator(selector)
    if not found.count():
        return ""
    if lines:
        return "\n".join(found.nth(i).inner_text().strip() for i in range(min(found.count(), 6)))
    return " ".join(found.first.inner_text().split())


def body_text(page: Page | Frame) -> str:
    try:
        return page.inner_text("body", timeout=5000)
    except BrowserError:
        return ""


def meta(page: Page, name: str) -> str:
    found = page.locator(f'meta[property="{name}"], meta[name="{name}"]')
    return (found.first.get_attribute("content") or "") if found.count() else ""


def json_ld(page: Page) -> dict[str, str]:
    """Job pages often carry a machine-readable copy of the main facts."""
    found = page.evaluate("""() => { for (const s of document.querySelectorAll('script[type="application/ld+json"]')) { try {
        const all = [JSON.parse(s.textContent)].flat(); const j = all.find(x => x['@type'] === 'JobPosting');
        if (j) { const a = [j.jobLocation].flat()[0]?.address || {}; return { title: String(j.title || ''), company: String(j.hiringOrganization?.name || ''),
          location: [a.addressLocality, a.addressRegion, a.addressCountry?.name || a.addressCountry].filter(Boolean).join(', ') }; } } catch (e) {} } return {}; }""")
    return {k: v for k, v in found.items() if v}


_NOT_COMPANY = re.compile(r"greenhouse|lever\.co|ashby|linkedin|facebook|twitter|x\.com|instagram|youtube|google|apple\.com|github|glassdoor|indeed|medium\.com|cookie|recaptcha|cloudflare|t\.co|goo\.gl|bit\.ly|notion\.", re.I)


def company_links(page: Page) -> list[str]:
    links = page.evaluate("() => [...document.querySelectorAll('a[href^=http]')].map(a => a.href)")
    here = urlsplit(page.url).hostname
    return list(dict.fromkeys(link for link in links if not _NOT_COMPANY.search(urlsplit(link).netloc) or urlsplit(link).hostname == here
                              and not any(a.owns(link) for a in ADAPTERS)))[:12]


def looks_like_application(where: Page | Frame) -> bool:
    try:
        fields = read_form(where)
    except BrowserError:
        return False
    labels = " ".join(f.label.lower() for f in fields)
    return len(fields) >= 2 and (any(f.kind == "file" for f in fields) or (len(fields) >= 3 and bool(re.search(r"name|e-?mail", labels))))


def apply_button(page: Page):
    for candidate in page.locator("a:visible, button:visible, input[type=button]:visible").all():
        label = " ".join((candidate.inner_text() or candidate.get_attribute("value") or "").split())
        if label and len(label) < 40 and APPLY.match(label) and not sends_a_form(candidate):
            return candidate
    return None


def sends_a_form(button) -> bool:
    """True if this button belongs to a form with fields, so that pressing it could send something."""
    return button.evaluate("""e => { const f = e.closest('form'); return !!f && e.tagName !== 'A' &&
        [...f.querySelectorAll('input:not([type=hidden]):not([type=search]):not([type=submit]):not([type=button]),textarea,select')].length > 0; }""")


def more_steps(where: Page | Frame) -> bool:
    """Signs that the form goes on after this page: 'Step 1 of 3', or later fields that are still hidden."""
    if any(int(a) < int(b) for a, b in re.findall(r"\b(?:step|page)?\s*(\d{1,2})\s*(?:of|/)\s*(\d{1,2})\b", body_text(where), re.I)):
        return True
    return where.evaluate("""() => [...document.querySelectorAll('input:not([type=hidden]):not([type=file]),textarea,select')]
        .some(e => !e.closest('[aria-hidden=true]') && e.tabIndex >= 0 && !e.getClientRects().length)""")


def captcha(page: Page) -> bool:
    """A challenge a person has to solve. Invisible checks that run by themselves do not count."""
    for frame in page.frames:
        if not re.search(r"recaptcha/(?:api2|enterprise)/(?:anchor|bframe)|hcaptcha\.com|challenges\.cloudflare\.com|captcha", frame.url, re.I) or "size=invisible" in frame.url:
            continue
        try:
            box = frame.frame_element().bounding_box()
            visible = frame.frame_element().is_visible()
        except BrowserError:
            continue
        if box and visible and box["width"] > 100 and box["height"] > 40 and not _solved(page):
            return True
    widget = page.locator("[data-captcha]:visible, .g-recaptcha:visible:not([data-size=invisible]), .h-captcha:visible:not([data-size=invisible])")
    return bool(widget.count()) and not _solved(page)


def _solved(page: Page) -> bool:
    return page.evaluate("""() => [...document.querySelectorAll('[name=g-recaptcha-response],[name=h-captcha-response],[name=cf-turnstile-response],[name=captcha-response]')]
        .some(e => e.value.length > 0)""")


def stop_if_blocked(page: Page) -> None:
    text = body_text(page)
    if page.locator("input[type=password]:visible").count() or LOGIN.search(text):
        raise Stop("login", f"{urlsplit(page.url).hostname} wants you to log in first. Open the browser, log in, then resume.")
    if CODE.search(text) and not looks_like_application(page) and page.locator("input:visible").count() <= 8:
        raise Stop("code", "The site asks for a one-time code that was sent to you. Open the browser, enter it, then resume.")
    if CLOSED.search(text) and not looks_like_application(page):
        raise Stop("closed", "This job is closed.")
