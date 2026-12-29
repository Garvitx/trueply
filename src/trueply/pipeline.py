"""One application from start to finish. Each stage saves its result in runs/<job-id>/, so a run
that stops can go on where it was."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import traceback
from dataclasses import asdict
from datetime import datetime
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urljoin, urlsplit

from playwright.sync_api import BrowserContext, Frame, Page, Playwright, Request
from playwright.sync_api import Error as BrowserError

from .answers import Answer, Blocked, JobInfo, Missing, by_code, country_in, is_open_question, may_work_in
from .checks import problems, without_long_dashes
from .config import Config
from .form import Field, FillError, NoOption, Option, matches, norm, read_back, read_choices, read_form, visible_errors
from .jobs import Job, Jobs, tomorrow
from .llm import LLM, NoProviderWorked, PromptTooLong
from .pdf import build_resume, contact_line, letter_html, resume_html, save_pdf
from .profile import QUESTIONS, Profile
from .sites import (CODE, NEXT, SUBMIT, Posting, Site, Stop, apply_button, body_text, captcha, embedded_job, find_elsewhere, go, more_steps, sends_a_form, settle,
                    site_for, stop_if_blocked)
from .think import (Claim, Fit, Source, Tailored, Understanding, cite, doubtful, entry_of, everything, fit, join, map_fields, next_step, research, rewrite,
                    sources_text, tailor, understand, write)

STAGES = ["intake", "understand", "fit", "research", "tailor", "write", "check", "fill", "submit"]
STAGE_NAMES = {"intake": "Reading the job", "understand": "Understanding what it asks for", "fit": "Comparing it with your facts",
               "research": "Researching the company", "tailor": "Tailoring your resume", "write": "Writing", "check": "Checking every claim",
               "fill": "Filling in the form", "submit": "Submitting"}
PERSON = ("captcha", "login", "code")  # only a person can get past these, in the browser window
NOT_ACCEPTED = re.compile(r"required|invalid|must |please (?:enter|select|complete|fill|provide|choose|correct)|not (?:a )?valid|can'?t be blank|missing|too (?:long|short)", re.I)


class Run:
    """The work on one job. The worker makes one for each job it takes from the queue."""

    confirm_seconds = 25  # how long to wait for the site to say thank you

    def __init__(self, job: Job, jobs: Jobs, config: Config, profile: Profile, llm: LLM, playwright: Playwright,
                 context: BrowserContext, folder: Path, say: Callable[[str], None], page: Page | None = None):
        self.job, self.jobs, self.config, self.profile, self.llm = job, jobs, config, profile, llm
        self.playwright, self.context, self.folder, self._say = playwright, context, folder, say
        self.id = str(job.id)
        self.page = page
        self.site: Site = site_for(job.url)
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)

    # Saved results

    def load(self, name: str) -> Any | None:
        path = self.folder / f"{name}.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def save(self, name: str, value: Any) -> None:
        path = self.folder / f"{name}.json"
        path.with_suffix(".new").write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")
        path.with_suffix(".new").replace(path)

    def stage(self, name: str) -> None:
        self.jobs.update(self.job.id, stage=name)
        self.jobs.event(self.job.id, STAGE_NAMES[name], name)
        self._say(f"  {STAGE_NAMES[name]} ...")

    def note(self, text: str) -> None:
        self.jobs.event(self.job.id, text, self.jobs.get(self.job.id).stage)
        self._say(f"    {text}")

    def picture(self, name: str) -> None:
        try:
            self.page.screenshot(path=self.folder / f"{name}.png", full_page=True, timeout=15000)
        except BrowserError:
            pass

    # The whole run

    def go(self) -> str:
        """Returns the final status. Raises Stop when the person is needed."""
        if self.page is None:
            self.page = self.context.new_page()
        self._think()
        return self._send()

    def _forget_old_thoughts(self) -> None:
        """What was written is only good for the facts it was written from. After a failed check, start again too."""
        facts = hashlib.sha256(json.dumps([self.profile.facts.model_dump(), [s.model_dump() for s in self.profile.stories]]).encode()).hexdigest()
        saved = self.load("facts")
        if saved != facts or self.load("again"):
            if saved is not None or self.load("again"):
                for name in ("fit", "tailor", "write", "check"):
                    (self.folder / f"{name}.json").unlink(missing_ok=True)
            self.llm.use_cache = not self.load("again")
            (self.folder / "again.json").unlink(missing_ok=True)
            self.save("facts", facts)

    def _choose_resume(self) -> None:
        """A tailored resume, or the person's own PDF. A change since the last run is checked and reviewed again."""
        own = self.folder.parents[1] / "profile" / "resume.pdf"
        self.own_resume = own if self.config.apply.resume == "original" else None
        if self.own_resume and not own.is_file():
            raise Stop("profile", "Settings say to send your own resume, but there is none. Add the PDF on the Profile page, then resume.")
        choice = f"original {hashlib.sha256(own.read_bytes()).hexdigest()}" if self.own_resume else "tailored"
        if choice != (self.load("choice") or "tailored"):
            (self.folder / "check.json").unlink(missing_ok=True)
            if self.job.approved:
                self.jobs.update(self.job.id, approved=0)
                self.note("The resume changed after your review, so I show you the form again.")
        self.save("choice", choice)

    def _think(self) -> None:
        self._forget_old_thoughts()
        self._choose_resume()
        self.written: dict[str, Any] = {"letter": [], "answers": {}}
        self.posting, self.fields = self._intake()
        self.info = JobInfo(self.posting.company, self.posting.title, self.posting.location)
        self.understanding = self._once("understand", Understanding, lambda: understand(self.llm, self.posting.description, self.id))
        self._stop_without_permit()
        self.fit = self._once("fit", Fit, lambda: fit(self.llm, self.understanding, self.profile.facts, self.id))
        self.sources = self._research()
        self.tailored = None if self.own_resume else self._once("tailor", Tailored, lambda: tailor(self.llm, self.posting.title, self.understanding, self.profile.facts, self.id))
        self.written = self._write()
        self._check()

    def _once(self, name: str, kind, make):
        if (saved := self.load(name)) is not None:
            return kind.model_validate(saved)
        self.stage(name)
        value = make()
        self.save(name, value.model_dump())
        return value

    # 1. Intake

    def _intake(self) -> tuple[Posting, list[Field]]:
        if saved := self.load("intake"):
            self.site = site_for(saved["posting"]["form_url"])
            return Posting(**saved["posting"]), [Field.model_validate(f) for f in saved["fields"]]
        self.stage("intake")
        (self.folder / "filled.json").unlink(missing_ok=True)
        url = self.job.url
        host = urlsplit(url).hostname or ""
        if any(host == site or host.endswith("." + site) for site in self.config.apply.no_automation):
            url = self._own_careers_page(url, host)
        self.site = site_for(url)
        self.site.open_posting(self.page, url)
        stop_if_blocked(self.page)
        if type(self.site) is Site and (original := embedded_job(self.page)):
            self.site = site_for(original)
            self.site.open_posting(self.page, original)
        posting = self.site.posting(self.page)
        (self.folder / "job.txt").write_text(posting.description, encoding="utf-8")
        self.note(f"{posting.title} at {posting.company}" + (f", {posting.location}" if posting.location else ""))
        self._stop_if_applied(posting, posting.form_url)
        where = self._open_form()
        posting.form_url = self.page.url
        self._stop_if_applied(posting, posting.form_url)
        fields = self._read(where)
        self.picture("job")
        self.save("intake", {"posting": asdict(posting), "fields": [f.model_dump() for f in fields]})
        return posting, fields

    def _own_careers_page(self, url: str, host: str) -> str:
        go(self.page, url)
        title = self.page.title()
        found = re.match(r"(?P<company>.+?) hiring (?P<title>.+?) in (?P<place>.+?) \|", title)
        posting = Posting("", found["company"], found["title"], found["place"], "", url) if found else Site().posting(self.page)
        if other := find_elsewhere(posting.company, posting.title, posting.location):
            self.note(f"{host} bans automated applications, so I use the same job on the company's own site: {other}")
            return other
        raise Stop("terms", f"{host} bans automated applications, and I could not find this job on the company's own site."
                            " Apply there yourself, or give me the link from the company's careers page.")

    def _stop_if_applied(self, posting: Posting, url: str) -> None:
        earlier = self.jobs.identify(self.job.id, platform=posting.platform, company=posting.company, title=posting.title,
                                     location=posting.location, final_url=url)
        if earlier:
            raise Stop("applied", f"You already applied to this job. See job {earlier.id}.")

    def _open_form(self) -> Page | Frame:
        try:
            return self.site.open_form(self.page)
        except BrowserError:
            stop_if_blocked(self.page)
            raise Stop("form", "The application form did not load.") from None
        except Stop as stop:
            if stop.kind != "form":
                raise
        # No button that code recognises, so ask which one leads to the form.
        for _ in range(2):
            name = next_step(self.llm, self.page.locator("body").aria_snapshot(), "leads to the application form for this job", self.id)
            target = self.page.get_by_role("link", name=name).or_(self.page.get_by_role("button", name=name)) if name else None
            if target is None or not target.count() or sends_a_form(target.first):
                break
            before = self.page.url
            target.first.click(timeout=5000)
            settle(self.page, moved_from=before)
            try:
                return Site().open_form(self.page)
            except Stop as stop:
                if stop.kind != "form":
                    raise
        raise Stop("form", "No application form was found on this page.")

    def _read(self, where: Page | Frame) -> list[Field]:
        fields = read_form(where)
        for field in fields:
            if field.kind == "combobox" and not field.options and not re.search(r"location|city|address|school|university|college", field.label, re.I):
                field.options = [Option(text=text) for text in read_choices(where, field)]
        return fields

    # 3. Fit

    def _stop_without_permit(self) -> None:
        found = self.understanding
        country = country_in(found.permit_country or "") if found.permit_quote else None
        if country and not may_work_in(self.profile, country) and not found.sponsorship_offered:
            raise Stop("blocker", f"This job needs a permit to work in {country.title()}, which your profile says you do not have."
                                  f" The page says: \"{found.permit_quote}\"")

    # 4. Research

    def _research(self) -> list[Source]:
        if (saved := self.load("research")) is not None:
            return [Source.model_validate(s) for s in saved]
        self.stage("research")
        found = research(self.llm, self.posting.company, self._company_pages(), self.id)
        self.save("research", [s.model_dump() for s in found])
        return found

    def _company_pages(self) -> list[tuple[str, str]]:
        """Up to two pages of the company's own site. If it has none that can be read, its own job advert."""
        slug = norm(self.posting.company).split(" ")[0] if self.posting.company else ""
        links = sorted(self.posting.links, key=lambda link: slug not in (urlsplit(link).hostname or ""))
        pages: list[tuple[str, str]] = []
        tab = self.context.new_page()
        try:
            for link in links[:2]:
                home = f"{urlsplit(link).scheme}://{urlsplit(link).netloc}/"
                try:
                    if go(tab, home) >= 400 or len(body_text(tab)) < 300:
                        continue
                except Stop:
                    continue
                pages.append((tab.url, body_text(tab)))
                about = tab.evaluate("() => [...document.querySelectorAll('a[href]')].map(a => [a.innerText.trim(), a.href])")
                target = next((urljoin(home, href) for text, href in about if re.match(r"(?:about|company|product|platform|our story|what we do|how it works)", text, re.I)
                               and urlsplit(href).netloc == urlsplit(tab.url).netloc and href.split("#")[0] != tab.url.split("#")[0]), None)
                if target:
                    try:
                        if go(tab, target) < 400 and len(body_text(tab)) > 300:
                            pages.append((tab.url, body_text(tab)))
                    except Stop:
                        pass
                break
        finally:
            tab.close()
        if not pages:
            self.note("The company's website could not be read, so I use what the job page says about it.")
        return pages or [(self.posting.form_url, self.posting.description)]

    # 6. Write

    def _write(self) -> dict[str, Any]:
        if (saved := self.load("write")) is not None:
            return self._refresh(saved)
        self.stage("write")
        letter_field = next((f for f in self.fields if _is_letter(f)), None)
        written = {"letter": [], "answers": {}}
        self._resolve(self.fields, written, want_letter=letter_field is not None)
        self.save("write", written)
        return written

    def _refresh(self, written: dict[str, Any]) -> dict[str, Any]:
        """The profile may have changed since. Everything that comes from it is looked up again."""
        self.written = written
        old = {key: entry["value"] for key, entry in written["answers"].items() if not entry.get("claims")}
        kept = {key: entry for key, entry in written["answers"].items() if entry.get("claims")}
        fresh: dict[str, Any] = {"letter": written["letter"], "answers": dict(kept)}
        self._resolve([f for f in self.fields if f.key not in kept], fresh)
        changed = [key for key, entry in fresh["answers"].items() if key in old and old[key] != entry["value"]]
        if changed and self.job.approved:
            self.jobs.update(self.job.id, approved=0)
            self.note("Your profile changed after your review, so I show you the form again.")
        self.save("write", fresh)
        return fresh

    def _resolve(self, fields: list[Field], into: dict[str, Any], want_letter: bool = False) -> None:
        """Find an answer for every field: from the profile by code, or written from the facts. Asks the person for the rest."""
        missing: list[Field] = []
        open_questions: list[Field] = []
        unknown: list[Field] = []
        for field in fields:
            if field.kind == "file":
                if _is_resume(field) or _is_letter(field):
                    continue
                if (own := by_code(field, self.profile, self.info)) is not None:
                    into["answers"][field.key] = _entry(field, str(Path(own.value).expanduser()), own.source)
                elif field.required:
                    missing.append(field)
                continue
            if _is_letter(field):
                continue
            try:
                answer = by_code(field, self.profile, self.info)
            except Missing:
                missing.append(field)
                continue
            except Blocked as error:
                raise Stop("blocker", str(error)) from None
            if answer is not None:
                into["answers"][field.key] = _entry(field, answer.value, answer.source)
            elif is_open_question(field):
                open_questions.append(field)
            elif field.required or field.value and field.kind in ("select", "number", "date") or any(o.on for o in field.options):
                unknown.append(field)  # also when the site has already chosen an answer
        plain = [f for f in unknown if f.kind in ("text", "longtext")]
        if plain and type(self.site) is Site:  # an unusual form may only use unusual names
            keys = {q.key: q.ask for q in QUESTIONS if self.profile.answers.get(q.key) and q.group == "contact"}
            shown = [f.model_copy(update={"label": self._hide(f.label)}) for f in plain]
            for index, key in map_fields(self.llm, shown, keys, self.id).items():
                into["answers"][plain[index].key] = _entry(plain[index], self.profile.answers[key], "your profile")
            unknown = [f for f in unknown if f.key not in into["answers"]]
        missing += unknown  # only the person can know these, so an LLM is never asked
        if missing:
            raise self._ask(missing)
        questions = [f.model_copy(update={"label": self._hide(f.label)}) for f in open_questions]
        originals = open_questions
        if questions or want_letter:
            useful = [i for m in self.fit.matches for i in m.fact_ids]
            result = write(self.llm, self.posting.company, self.posting.title, self.understanding, self.profile, self.sources, questions,
                           want_letter, useful, self.id)
            into["letter"] = into["letter"] or [c.model_dump() for c in result.letter]
            for answer in result.answers:
                field = originals[answer.question - 1]
                if not answer.only_the_person_knows:
                    into["answers"][field.key] = _entry(field, join(answer.sentences), "written from your facts", answer.sentences)
                elif field.required:
                    missing.append(field)
        if missing:
            raise self._ask(missing)

    def _ask(self, fields: list[Field]) -> Stop:
        labels = "; ".join(f.label for f in fields)
        text = f"The form asks something only you know: {labels}"
        if any(f.kind == "file" for f in fields):
            text += f". For a file, answer with its full path, such as {Path.home() / 'Documents' / 'transcript.pdf'}"
        return Stop("question", text,
                    {"fields": [{"label": f.label, "kind": f.kind, "options": f.choices[:300], "limit": f.limit} for f in fields]})

    # 7. Check

    def _claims(self) -> list[tuple[str, Claim]]:
        """Every sentence that will be sent, with where it goes."""
        found = [("summary", self.tailored.summary), *((f"bullet {i}", b) for i, b in enumerate(self.tailored.bullets))] if self.tailored else []
        found += [(f"letter {i}", Claim.model_validate(c)) for i, c in enumerate(self.written["letter"])]
        for key, entry in self.written["answers"].items():
            found += [(f"answer {i} {key}", Claim.model_validate(c)) for i, c in enumerate(entry.get("claims", []))]
        return found

    def _put(self, where: str, claim: Claim) -> None:
        kind, _, rest = where.partition(" ")
        if kind == "summary":
            self.tailored.summary = claim
        elif kind == "bullet":
            self.tailored.bullets[int(rest)] = claim
        elif kind == "letter":
            self.written["letter"][int(rest)] = claim.model_dump()
        else:
            index, _, key = rest.partition(" ")
            entry = self.written["answers"][key]
            entry["claims"][int(index)] = claim.model_dump()
            entry["value"] = " ".join(c["text"] for c in entry["claims"])

    def _question(self, where: str) -> str:
        """The form question a claim answers, so that the check can tell what a short answer means."""
        kind, _, rest = where.partition(" ")
        return self._hide(self.written["answers"][rest.partition(" ")[2]]["label"]) if kind == "answer" else ""

    def _hide(self, label: str) -> str:
        """Labels can sit next to things already filled in. Those must not travel to the LLM with them."""
        values = [v for entry in self.written["answers"].values() if not entry.get("claims") for v in (entry["value"] if isinstance(entry["value"], list) else [entry["value"]])]
        values += [v for v in self.profile.answers.values()]
        for value in sorted({str(v) for v in values if len(str(v)) >= 4 and str(v).lower() not in ("company website",)}, key=len, reverse=True):
            label = label.replace(value, "...")
        return label

    def _faults(self, claims: list[tuple[str, Claim]]) -> dict[int, str]:
        """Part one: plain code. Part two: a separate LLM call for what code cannot see."""
        bank, wanted = self.profile.facts, self.understanding.keywords
        for i, (where, claim) in enumerate(claims):
            only = None
            if where.startswith("bullet"):  # a bullet may only draw on its own job, and on the list of skills
                entry = entry_of(claim, bank)
                only = {entry, *(c.id for c in bank.children(entry or "")), *(f.id for f in bank.facts if f.kind == "skill")}
            claim = claim.model_copy(update={"text": without_long_dashes(claim.text)})
            claims[i] = (where, cite(claim, self.profile, self.sources, only))
            self._put(*claims[i])
        everything_true = everything(bank, self.profile)
        frame = f"{self.posting.company} {self.posting.title} {self.posting.location} {self.profile.answers.get('full_name', '')}"
        found: dict[int, str] = {}
        for i, (where, claim) in enumerate(claims):
            source = sources_text(claim.sources, bank, self.profile, self.sources)
            can_say = f"{everything_true} {frame}"
            if not where.startswith(("summary", "bullet")):
                if not _ABOUT_ME.search(claim.text):  # a sentence about the company may name what the company does
                    can_say = f"{can_say} {source}"
                if _ABOUT_ME.search(claim.text):  # what the company does is not what the applicant did
                    source = sources_text([s for s in claim.sources if not s.startswith("R")], bank, self.profile)
                source = f"{source} {everything_true} {frame}"
            allowed = source
            if faults := problems(claim.text, allowed, wanted=wanted, known=can_say):
                found[i] = "; ".join(faults)
        rest = [i for i in range(len(claims)) if i not in found]
        context = f"The applicant applies for {self.posting.title} at {self.posting.company}. The applicant does not work there."
        asked = [self._question(claims[i][0]) for i in rest]
        for number, reason in doubtful(self.llm, [claims[i][1] for i in rest], self.profile, self.sources, self.id, context, asked).items() if rest else ():
            found[rest[number]] = reason
        return found

    def _check(self) -> None:
        if self.load("check") is None:
            self.stage("check")
            claims, history = self._claims(), []
            faults = self._faults(claims)
            for attempt in (1, 2):
                if not faults:
                    break
                history += [{"text": claims[i][1].text, "problem": reason} for i, reason in faults.items()]
                self.note(f"{len(faults)} of {len(claims)} sentences went beyond your facts. Rewriting them.")
                order = list(faults)
                fixed = rewrite(self.llm, [claims[i][1] for i in order], [faults[i] for i in order], self.profile, self.sources, self.id)
                for i, new in zip(order, fixed):
                    where, old = claims[i]
                    fact = self.profile.facts.get(old.sources[0]) if old.sources else None
                    if where == "summary":
                        fact = next((f for f in self.profile.facts.facts if f.kind == "summary"), None)
                    if attempt == 2 and where.startswith(("bullet", "summary")) and fact:
                        new = Claim(text=fact.text, sources=[fact.id])  # the resume's own words cannot be wrong
                    self._put(where, Claim(text=new.text, sources=new.sources or old.sources))
                changed = [pair for i, pair in enumerate(self._claims()) if i in order]
                again = self._faults(changed)
                claims = self._claims()
                faults = {order[i]: reason for i, reason in again.items()}
            if faults:
                self.save("again", True)
                first = next(iter(faults))
                raise Stop("check", f"{len(faults)} sentences still say more than your facts do, for example: \"{claims[first][1].text}\""
                                    f" ({faults[first]}). Add the missing fact to your profile, or resume to write it again.")
            if self.tailored:
                self.save("tailor", self.tailored.model_dump())
            self.save("write", self.written)
            self.save("check", {"claims": len(claims), "rewritten": history})
        self._make_files()

    def _make_files(self) -> None:
        name = self.profile.answers.get("full_name", "")
        base = re.sub(r"[^\w\-]+", "_", name).strip("_") or "Resume"
        self.resume_pdf, self.letter_pdf = self.folder / f"{base}_Resume.pdf", self.folder / f"{base}_Cover_Letter.pdf"
        if self.own_resume:
            (self.folder / "resume.json").unlink(missing_ok=True)
            shutil.copyfile(self.own_resume, self.resume_pdf)
        else:
            doc = build_resume(self.profile, self.tailored)
            self.save("resume", doc.model_dump())
            save_pdf(self.playwright, resume_html(doc), self.resume_pdf)
        if self.written["letter"]:
            save_pdf(self.playwright, letter_html(name, contact_line(self.profile), self.posting.company, self._paragraphs()), self.letter_pdf)

    def _paragraphs(self) -> list[str]:
        """The letter as 3 paragraphs: the opening, the work, the ending."""
        sentences = [c["text"] for c in self.written["letter"]]
        return [" ".join(part) for part in (sentences[:2], sentences[2:-1], sentences[-1:]) if part] if len(sentences) > 3 else [" ".join(sentences)]

    # 8. Fill

    def _send(self) -> str:
        self.stage("fill")
        (self.folder / "filled.json").unlink(missing_ok=True)
        self.sent: list[dict[str, Any]] = []
        go(self.page, self.posting.form_url)
        where = self._open_form()
        for step in range(1, 13):
            self._fill_page(where)
            self.picture(f"form-{step}")
            submit, forward = self.site.button(where, SUBMIT), self.site.button(where, NEXT)
            if forward and not submit and more_steps(where):
                where = self._next_page(where, forward)
                continue
            if not (submit or forward):
                raise Stop("form", "I filled in the form but found no button to send it.")
            result = self._submit(where)  # a lone "Continue" may be the one that sends, so it gets the same care
            if result != "next":
                return result
            where = self.page if where == self.page or where.is_detached() else where
        raise Stop("form", "This form has more than 12 pages.")

    def _fill_page(self, where: Page | Frame) -> None:
        self.save("filled", True)  # from here on, a form that is gone may have been sent
        done: set[str] = set()
        for _ in range(4):  # an answer can make new questions appear
            fields = [f for f in self._read_known(where) if f.key not in done]
            if not fields:
                break
            new = [f for f in fields if f.key not in self.written["answers"] and not (f.kind == "file" or _is_letter(f))]
            if new:
                self._resolve_later(new)
            for field in fields:
                done.add(field.key)
                self._fill_one(where, field)
        if captcha(self.page):
            raise Stop("captcha", "The form has a CAPTCHA. Solve it in the browser window, then resume.")

    def _read_known(self, where: Page | Frame) -> list[Field]:
        """Options of a drop-down are only read again for fields that were not seen before."""
        known = {f.key: f for f in self.fields}
        fields = read_form(where)
        for field in fields:
            if field.kind == "combobox":
                field.options = known[field.key].options if field.key in known else []
        unseen = [f for f in fields if f.key not in known]
        if unseen:
            read = {f.key: f for f in self._read(where)}
            fields = [read.get(f.key, f) if f in unseen else f for f in fields]
            self.fields += [f for f in fields if f.key not in known]
        return fields

    def _resolve_later(self, new: list[Field]) -> None:
        """Questions on a later page of the form get the same treatment, and the same checks."""
        extra: dict[str, Any] = {"letter": self.written["letter"], "answers": {}}
        self._resolve(new, extra, want_letter=False)
        before = set(self.written["answers"])
        self.written["answers"].update(extra["answers"])
        claims = [(where, claim) for where, claim in self._claims() if where.startswith("answer") and where.split(" ", 2)[2] not in before]
        if claims:
            for attempt in range(3):
                faults = self._faults(claims)
                if not faults:
                    break
                if attempt == 2:
                    raise Stop("check", f"An answer still says more than your facts do: \"{claims[next(iter(faults))][1].text}\"")
                order = list(faults)
                for i, fixed in zip(order, rewrite(self.llm, [claims[i][1] for i in order], list(faults.values()), self.profile, self.sources, self.id)):
                    self._put(claims[i][0], Claim(text=fixed.text, sources=fixed.sources or claims[i][1].sources))
                    claims[i] = (claims[i][0], fixed)
        self.save("write", self.written)

    def _value(self, field: Field) -> tuple[Any, str, list[dict]]:
        if field.kind == "file":
            if _is_resume(field):
                return self.resume_pdf, "your own resume" if self.own_resume else "tailored resume", []
            if _is_letter(field) and self.written["letter"]:
                return self.letter_pdf, "cover letter", self.written["letter"]
            entry = self.written["answers"].get(field.key)
            return (Path(entry["value"]), entry["source"], []) if entry and entry["value"] else ("", "", [])
        if _is_letter(field):
            text = "\n\n".join(self._paragraphs())
            if field.limit and len(text) > field.limit:  # cut only between sentences
                text = ""
                for claim in self.written["letter"]:
                    if len(text) + len(claim["text"]) + 1 <= field.limit:
                        text = f"{text} {claim['text']}".strip()
            return text, "cover letter", self.written["letter"]
        entry = self.written["answers"].get(field.key) or {"value": "", "source": ""}
        return entry["value"], entry["source"], entry.get("claims", [])

    def _fill_one(self, where: Page | Frame, field: Field) -> None:
        value, source, claims = self._value(field)
        if not value:
            if field.kind == "checkbox" and field.value:  # ticked by the site, for example for a newsletter
                where.locator(field.selector).first.uncheck(timeout=3000, force=True)
                self.note(f"The site had already ticked '{field.label}'. I took the tick away.")
            elif field.required and not field.value and not any(o.on for o in field.options):
                raise self._ask([field])
            elif shown := (field.value or ", ".join(o.text for o in field.options if o.on)):
                self.sent.append({"key": field.key, "label": field.label, "kind": field.kind, "value": shown, "source": "left as the site had it", "claims": []})
            return
        for attempt in (1, 2):
            try:
                self.site.fill(where, field, value)
            except NoOption:
                if field.required:
                    raise self._ask([field]) from None
                self.note(f"No option of '{field.label}' fits your answer, and it is optional, so it stays empty.")
                return
            found = read_back(where, field)
            if not found and not field.required:  # the site emptied it, and does not need it
                self.note(f"The site did not keep '{field.label}', which is optional, so it stays empty.")
                return
            if matches(field, value, found):
                break
            if attempt == 2:
                shown = ", ".join(found) if isinstance(found, list) else str(found)[:80]
                raise FillError(f"'{field.label}' should be '{str(value)[:80]}', but the form shows '{shown}'.")
        self.sent = [s for s in self.sent if s["key"] != field.key]
        if field.kind in ("select", "combobox", "radio", "buttons"):  # record what the form holds, in the form's own words
            value = field.value if field.kind == "combobox" and field.value else found[0] if isinstance(found, list) else found
        elif field.kind == "checkboxes":
            value = found
        self.sent.append({"key": field.key, "label": field.label, "kind": field.kind, "value": value.name if isinstance(value, Path) else value,
                          "source": source, "claims": claims})

    def _next_page(self, where: Page | Frame, button) -> Page | Frame:
        for attempt in range(4):
            before = [f.key for f in read_form(where)]
            button.click(timeout=5000)
            settle(self.page)
            where = where if where != self.page and not where.is_detached() else self.page
            stop_if_blocked(self.page)
            if [f.key for f in read_form(where)] != before:
                return where
            if attempt == 3 or not self._repair(where):
                raise self._refused(where)
            button = self.site.button(where, NEXT)
        return where

    def _refused(self, where: Page | Frame) -> Stop:
        messages = [f"{f.label}: {f.error}" for f in read_form(where) if f.error] or visible_errors(where)
        return Stop("form", "The form does not accept an answer. It says: " + ("; ".join(messages[:4]) or "nothing"))

    def _repair(self, where: Page | Frame) -> bool:
        """The form complained. Write the same facts in another form, such as a phone number without spaces."""
        repaired = False
        for field in read_form(where):
            if not field.error:
                continue
            value, source, claims = self._value(field)
            tried = self.__dict__.setdefault("_tried", {}).setdefault(field.key, [str(value)])
            variant = next((v for v in _variants(field, str(value), claims) if v not in tried), None)
            if variant is None:
                return False
            tried.append(variant)
            self.site.fill(where, field, variant)
            for item in self.sent:
                if item["key"] == field.key:
                    item["value"] = variant
            self.written["answers"].setdefault(field.key, _entry(field, variant, source))["value"] = variant
            self.note(f"The form did not accept '{field.label}' as written, so I tried it as '{variant[:40]}'.")
            repaired = True
        return repaired

    # 9. Submit

    def _last_look(self, where: Page | Frame) -> None:
        """Some sites read the resume after it is attached and write over what was filled in. Put it right again."""
        for attempt in range(4):
            wrong = []
            for field in self._read_known(where):
                value, *_ = self._value(field)
                mine = next((s for s in self.sent if s["key"] == field.key), None)
                if mine and field.kind != "file" and not matches(field, mine["value"], read_back(where, field)):
                    wrong.append(field)
                elif not mine and not value and field.kind in ("text", "longtext", "number") and field.value.strip():
                    where.locator(field.selector).first.fill("")  # the site guessed something you did not say
                    wrong.append(field)
            if not wrong:
                return
            if attempt == 3:
                raise FillError(f"The site keeps changing '{wrong[0].label}'.")
            self.note(f"The site changed {len(wrong)} field{'s' if len(wrong) > 1 else ''} by itself. Putting your answers back.")
            for field in wrong:
                if mine := next((s for s in self.sent if s["key"] == field.key), None):
                    self.site.fill(where, field, mine["value"])
            self.page.wait_for_timeout(700)

    def _submit(self, where: Page | Frame) -> str:
        self.site.settled(where)
        self._last_look(where)
        self.save("sent", self._record())
        self.picture("before-submit")
        job = self.jobs.get(self.job.id)
        final = SUBMIT if self.site.button(where, SUBMIT) else NEXT
        if job.dry_run:
            self.note("Dry run: everything is filled in, and nothing was sent." if final is SUBMIT else
                      "Dry run: I stopped before the 'Continue' button, because it may send the application.")
            return "dry_run"
        if self.config.apply.review_before_submitting and not job.approved:
            self.note("Everything is filled in. Waiting for your review.")
            return "review"
        if self.jobs.sent_today() >= self.config.apply.daily_limit:
            self.jobs.update(self.job.id, status="queued", retry_at=tomorrow(self.jobs.now()), reason_kind="limit",
                             reason=f"The daily limit of {self.config.apply.daily_limit} applications is reached. This one goes out tomorrow.")
            return "queued"
        self.stage("submit")
        for attempt in range(4):
            button = self.site.button(where, final)
            if button is None:
                raise Stop("form", "The button to send the form has disappeared.")
            before, thanked = [f.key for f in read_form(where)], self.site.thanks(self.page, where)
            if not self.jobs.begin_submit(self.job.id):  # recorded on disk before the click
                raise Stop("applied", "This job was already sent, or is being sent, so I did not press the button.")
            traffic: list[Request] = []
            def listen(request: Request) -> None:
                traffic.append(request)
            self.page.on("request", listen)
            try:
                button.click(timeout=10000, no_wait_after=True)
                outcome = self._outcome(where, before, thanked, traffic)
            finally:
                self.page.remove_listener("request", listen)
            if outcome == "sent":
                self.picture("after-submit")
                self.save("sent", self._record(datetime.now().isoformat(timespec="seconds")))
                return "submitted"
            if outcome == "unknown":
                self.picture("after-submit")
                raise Stop("unconfirmed", "I pressed the button, but the site did not confirm it. Check your email or the site.")
            self.jobs.not_sent(self.job.id)
            if outcome == "next":
                return "next"
            if outcome in PERSON:
                raise Stop(outcome, {"captcha": "The site wants a CAPTCHA solved before it accepts the form. Solve it in the browser window, then resume.",
                                     "code": "The site sent you a one-time code. Enter it in the browser window, then resume.",
                                     "login": "The site wants you to log in. Do that in the browser window, then resume."}[outcome])
            if attempt == 3 or not self._repair(where):
                raise self._refused(where)
        raise self._refused(where)

    def _outcome(self, where: Page | Frame, before: list[str], thanked: set[str], traffic: list[Request]) -> str:
        """sent, next (it was only a step), refused (an error, and nothing got through), captcha, code, or unknown."""
        for _ in range(self.confirm_seconds * 2):
            self.page.wait_for_timeout(500)
            try:
                if self.site.thanks(self.page, where) - thanked:
                    return "sent"
                if captcha(self.page):
                    return "captcha"
                area = where if where == self.page or not where.is_detached() else self.page
                if self.site.button(area, SUBMIT) is None and self.site.button(area, NEXT) is None:
                    continue
                fields = read_form(area)
                if fields and [f.key for f in fields] != before and not set(f.key for f in fields) & set(before):
                    return "next"
                if any(f.error for f in fields) or any(NOT_ACCEPTED.search(text) for text in visible_errors(area)):
                    self.page.wait_for_timeout(1500)
                    if self.site.thanks(self.page, where) - thanked:
                        return "sent"
                    # An error after the site took the data may be about something else. Then only the person can tell.
                    return "unknown" if any(_got_through(request) for request in traffic) else "refused"
                if CODE.search(body_text(self.page)):
                    return "code"
            except BrowserError:
                continue  # the page is changing
        return "unknown"

    def finish_in_window(self) -> str:
        """The person used the open window. Carry on there, without loading the page again."""
        self._think()
        saved = self.load("sent") or {"fields": []}
        self.sent = saved["fields"]
        form = next((w for w in [self.page, *self.page.frames] if self.site.button(w, SUBMIT)), None)
        if form is None and self.site.thanks(self.page, self.page):
            self.note("You sent the form yourself.")
            self.save("sent", self._record(datetime.now().isoformat(timespec="seconds")))
            return "submitted"
        if captcha(self.page):
            raise Stop("captcha", "The CAPTCHA is not solved yet. Solve it in the browser window, then resume.")
        if form is None:
            if self.load("filled"):  # it was filled in, and now it is gone
                self.picture("after-submit")
                raise Stop("unconfirmed", "The form is no longer in the window. If you sent it yourself, say that it was submitted.")
            return self._send()
        self._fill_page(form)
        result = self._submit(form)
        return self._send() if result == "next" else result

    def _record(self, sent_at: str | None = None) -> dict[str, Any]:
        """Exactly what is in the form."""
        return {"url": self.posting.form_url, "sent_at": sent_at, "fields": self.sent,
                "files": [p.name for p in (self.resume_pdf, self.letter_pdf) if p.exists() and any(s["value"] == p.name for s in self.sent)]}


_TRACKING = re.compile(r"google|doubleclick|datadog|sentry|segment\.|amplitude|hotjar|facebook|linkedin|clarity|newrelic|nr-data|fullstory|intercom|mixpanel|"
                       r"cookie|captcha|snowplow|spl\.greenhouse|/(?:collect|track|events?|analytics|metrics|beacon|log)s?(?:[/?]|$)", re.I)


def _got_through(request: Request) -> bool:
    """True if this request may have carried the application to the site."""
    if request.method not in ("POST", "PUT", "PATCH") or _TRACKING.search(request.url):
        return False
    try:
        response = request.response() if not request.failure else None
    except BrowserError:
        return True
    return response is not None and not 400 <= response.status < 500


_ABOUT_ME = re.compile(r"\b(?:I|my)\b(?!(?:'d| would| want| hope| am applying| like| love| admire| am (?:interested|drawn|excited|keen)| look forward| apply))", re.I)


def _entry(field: Field, value: Any, source: str, claims: list[Claim] = ()) -> dict[str, Any]:
    return {"label": field.label, "value": value, "source": source, "claims": [c.model_dump() for c in claims]}


def _is_resume(field: Field) -> bool:
    return bool(re.search(r"resume|r\u00e9sum\u00e9|\bcv\b|curriculum", field.label + " " + field.name, re.I)) and not _is_letter(field)


def _is_letter(field: Field) -> bool:
    return field.kind in ("file", "longtext") and bool(re.search(r"cover[ _-]?letter|motivation(?:al)? letter|letter of (?:interest|motivation)", field.label + " " + field.name, re.I))


def _variants(field: Field, value: str, claims: list[dict]) -> list[str]:
    """Other ways to write the same answer. Never another answer."""
    digits = re.sub(r"\D", "", value)
    if match := re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)", value):
        y, m, d = match.groups()
        day_first, month_first = f"{d}/{m}/{y}", f"{m}/{d}/{y}"
        american = re.search(r"mm\W?dd", field.hint + field.error, re.I)
        return [month_first, day_first] if american else [day_first, month_first, f"{d}-{m}-{y}", f"{d}.{m}.{y}"]
    if re.fullmatch(r"[+\d\s().\-]{8,}", value):
        return [digits[-10:], f"+{digits}", digits, f"0{digits[-10:]}"]
    if re.match(r"https?://", value):
        return [value.replace("http://", "https://"), re.sub(r"https?://(?:www\.)?", "https://www.", value), re.sub(r"https?://", "", value)]
    if claims and (limit := re.search(r"(\d{2,5})", field.error)):
        text = ""
        for claim in claims:
            if len(text) + len(claim["text"]) + 1 <= int(limit[1]):
                text = f"{text} {claim['text']}".strip()
        return [text] if text else []
    if re.search(r"number|numeric|digits", field.error, re.I) and digits:
        first = re.search(r"\d+(?:\.\d+)?", value.replace(",", ""))
        full = re.search(r"\(INR ([\d,]+)", value)
        return [full[1].replace(",", "")] if full else [first[0]] if first else []
    return []


def explain(error: Exception) -> Stop:
    """Turns anything that can go wrong into a plain message for the person."""
    if isinstance(error, Stop):
        return error
    if isinstance(error, FillError):
        return Stop("form", str(error))
    if isinstance(error, PromptTooLong):
        return Stop("llm", "A text was too long for the LLM. Raise max_tokens_per_call in config.yaml.")
    if isinstance(error, BrowserError):
        if "executable doesn't exist" in str(error).lower():
            return Stop("browser", "The browser for the forms is not installed yet. Run bash install.sh in the app's folder, then resume.")
        if "closed" in str(error).lower():
            return Stop("browser", "The browser window was closed while I was working. Resume to start again.")
        return Stop("browser", "The page did not react as expected. Resume to try again.")
    return Stop("error", "Something unexpected went wrong. Resume to try again. The details are in error.log in the job's folder.")


def save_error(folder: Path) -> None:
    (folder / "error.log").write_text(traceback.format_exc(), encoding="utf-8")


__all__ = ["Run", "STAGES", "STAGE_NAMES", "PERSON", "NoProviderWorked", "explain", "save_error", "apply_button"]
