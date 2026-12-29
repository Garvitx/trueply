"""The fact bank: everything the resume says, one fact at a time, each with an ID.

The LLM only says which resume lines belong together. The wording is copied from the resume by
code, so a fact cannot contain anything the resume does not.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from .llm import LLM
from .privacy import Redactor
from .resume import Resume

Section = Literal["job", "project", "education", "other"]
FIELDS = ("title", "organisation", "place", "start", "end")
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_DATE = re.compile(rf"\b(?:(?:\d{{1,2}} )?{_MONTH},? ?)?(?:19|20)\d\d\b(?!\s?%)|(?<=[\-\u2013\u2014] )(?:present|current|now|ongoing)\b", re.I)
_NUMBER = re.compile(r"(?<![\w+.,\-/])[$\u20b9\u20ac\u00a3~]?\d+(?:[,:]\d+)*(?:\.\d+)?(?:%|\+|[xkm]\b|/\d+(?:\.\d+)?|(?! (?:of|to|and|in|or|with|for)\b) [^\W\d_][\w\-]*)?(?![\w+]|-\d)", re.I)
_HEADING = re.compile(r"(?:professional |career |work |technical |key |top |core |personal |academic )?(?:summary|profile|objective|about(?: me)?|"
                      r"experience|employment(?: history)?|projects?|education|skills|achievements|awards|activities|"
                      r"certifications?|languages|interests|publications|references|contact)[\s:]*", re.I)
_SKILLS_HEADING = re.compile(r"(?:technical |key |top |core )?skills(?: (?:and|&) \w+)?[\s:]*", re.I)
_BULLET = re.compile(r"^[\s\u2022\u25cf\u25aa\u25e6\u2023\u2043\u00b7*\-\u2013\u2014>]+(?=\S)")


class Value(BaseModel):
    """One number or date inside a fact."""

    id: str
    text: str


class Fact(BaseModel):
    id: str
    kind: Literal["job", "project", "education", "other", "detail", "skill", "summary"]
    text: str
    parent: str | None = None
    title: str | None = None
    organisation: str | None = None
    place: str | None = None
    start: str | None = None
    end: str | None = None
    values: list[Value] = Field(default_factory=list)


class FactBank(BaseModel):
    facts: list[Fact] = Field(default_factory=list)
    last_id: int = 0
    confirmed: bool = False  # the person has looked at it

    def get(self, fact_id: str) -> Fact | None:
        return next((fact for fact in self.facts if fact.id == fact_id.upper()), None)

    def children(self, fact_id: str) -> list[Fact]:
        return [fact for fact in self.facts if fact.parent == fact_id]

    def add(self, kind: str, text: str, *, parent: str | None = None, **fields: str | None) -> Fact:
        """IDs are never used twice, so an old reference cannot point at a new fact."""
        text = " ".join(text.split())
        if not text:
            raise ValueError("A fact cannot be empty.")
        self.last_id += 1
        fact = Fact(id=f"F{self.last_id}", kind=kind, text=text, parent=parent, **fields)
        _find_values(fact)
        siblings = [i for i, other in enumerate(self.facts) if parent and parent in (other.id, other.parent)]
        self.facts.insert(siblings[-1] + 1 if siblings else len(self.facts), fact)
        return fact

    def change(self, fact_id: str, text: str | None = None, **fields: str | None) -> Fact:
        fact = self.get(fact_id)
        if fact is None:
            raise ValueError(f"There is no fact {fact_id}.")
        if text is not None:
            if not text.strip():
                raise ValueError("A fact cannot be empty.")
            fact.text = " ".join(text.split())
        for name, new in fields.items():
            old, new = getattr(fact, name), (new or "").strip() or None
            if old != new:
                if old and old in fact.text:  # keep the full text in step with its parts
                    fact.text = " ".join(fact.text.replace(old, new or "", 1).split())
                elif new:
                    fact.text = f"{fact.text} | {new}"
                setattr(fact, name, new)
        _find_values(fact)
        return fact

    def remove(self, fact_id: str) -> None:
        fact = self.get(fact_id)
        if fact is None:
            raise ValueError(f"There is no fact {fact_id}.")
        self.facts = [other for other in self.facts if fact.id not in (other.id, other.parent)]


def _find_values(fact: Fact) -> None:
    text = fact.text
    dates = list(_DATE.finditer(text))
    rest = "".join(" " if any(d.start() <= i < d.end() for d in dates) else char for i, char in enumerate(text))
    found = sorted([*((d.start(), d[0]) for d in dates), *((n.start(), n[0]) for n in _NUMBER.finditer(rest))])
    fact.values = [Value(id=f"{fact.id}.{i}", text=value.strip()) for i, (_, value) in enumerate(found, 1)]


# What the LLM is asked for

class Point(BaseModel):
    lines: list[int] = Field(description="line numbers of one bullet or sentence, more than one if it wraps")


class Entry(BaseModel):
    section: Section
    title: str = Field(description="job title, project name or degree")
    organisation: str | None = Field(description="company or college, or null")
    place: str | None = Field(description="city or country, or null")
    start: str | None = Field(description="start date exactly as written, or null")
    end: str | None = Field(description="end date exactly as written, or null")
    header_lines: list[int] = Field(description="only the lines with the title, organisation, place and dates")
    points: list[Point] = Field(description="every other line under this entry, one point for each bullet or sentence")


    @field_validator("organisation", "place", "start", "end", mode="before")
    @classmethod
    def _empty(cls, value: object) -> object:
        return None if str(value).strip().lower() in ("", "null", "none", "n/a") else value


class ResumeMap(BaseModel):
    entries: list[Entry]
    skills: list[str] = Field(description="every language, library, tool and technology named on any line, also those"
                              " only named in a job or project. One each, spelled as in the resume")
    summary_lines: list[int] = Field(description="lines of the summary or objective, if there is one")


SYSTEM = """You sort the numbered lines of a resume. Do not rewrite anything. Copy names and dates exactly as written.
Use every line once, except section headings. Each job, project, degree, award or activity is one entry. Two roles at the same
company are two entries. A bullet that continues on the next line is one point with both line numbers."""


def build_facts(llm: LLM, resume: Resume) -> FactBank:
    """One LLM call. Lines it leaves out are kept as facts, for the person to look at."""
    lines = {n: line for n, line in enumerate(resume.lines, 1) if not _is_contact(line, llm.redactor)}
    skill_lines = _skills_section(lines)
    shown = {n: line for n, line in lines.items() if n not in skill_lines}
    content = {n for n, line in shown.items() if not _HEADING.fullmatch(line)}
    numbered = "\n".join(f"{n}| {line}" for n, line in shown.items())
    whole = _squash(resume.text)

    def check(found: ResumeMap) -> None:
        problems = []
        used = [n for entry in found.entries for n in [*entry.header_lines, *(n for p in entry.points for n in p.lines)]]
        used += found.summary_lines
        if wrong := sorted(set(used) - set(shown)):
            problems.append(f"There are no lines {wrong}.")
        for entry in found.entries:
            if not entry.header_lines:
                problems.append(f"{entry.title!r} has no header_lines.")
            for name in FIELDS:
                value = getattr(entry, name)
                if value and _squash(value) not in whole:
                    problems.append(f"{name} {value!r} is not in the resume.")
        problems += [f"Skill {skill!r} is not in the resume." for skill in found.skills if _squash(skill) not in whole]
        missing = sorted(n for n in content - set(used) if not shown[n].isupper())
        if len(missing) > len(content) / 5:
            problems.append(f"Lines {missing} are not used.")
        if not found.entries:
            problems.append("There are no entries.")
        if problems:
            raise ValueError(" ".join(problems[:12]))

    found = llm.ask("setup: sort resume", SYSTEM, numbered, ResumeMap, check=check).value
    return _to_bank(found, {n: shown[n] for n in content}, [lines[n] for n in skill_lines])


def _is_contact(line: str, redactor: Redactor) -> bool:
    """True if hardly anything but the name, phone, email or profile links stands on this line."""
    session = redactor.session()
    hidden = session.redact(line)
    if not redactor.only_own_links(session):  # a link to a project is worth a fact
        return False
    rest = re.sub(r"\[\[\w+\]\]", " ", hidden)
    return hidden != line and not re.search(r"\d", rest) and len(re.findall(r"[^\W\d_]{2,}", rest)) <= 4


def _is_sentence(line: str) -> bool:
    words = len(line.split())
    return bool(_BULLET.match(line)) or words >= 12 or (words >= 7 and line.endswith("."))


def _skills_section(lines: dict[int, str]) -> list[int]:
    found, inside = [], False
    for n, line in lines.items():
        if _SKILLS_HEADING.fullmatch(line):
            inside = True
        elif _HEADING.fullmatch(line) or _DATE.search(line) or (_is_sentence(line) and "," not in line):
            inside = False
        elif inside:
            found.append(n)
    return found


def _split_point(numbers: list[int], lines: dict[int, str]) -> list[list[int]]:
    """Weaker models also glue bullets together. A line that ends a sentence ends the fact."""
    parts: list[list[int]] = [[]]
    for n in sorted(set(numbers)):
        parts[-1].append(n)
        if lines.get(n, "").endswith((".", "!", "?")):
            parts.append([])
    return [part for part in parts if part]


def _to_bank(found: ResumeMap, left: dict[int, str], skill_lines: list[str]) -> FactBank:
    bank, lines = FactBank(), dict(left)

    def take(numbers: list[int], joiner: str = " ") -> str:
        """The wording of these lines. Each line is used once, whatever the LLM says."""
        lines = [_BULLET.sub("", left.pop(n)) for n in sorted(set(numbers)) if n in left]
        return joiner.join(line for line in lines if not _HEADING.fullmatch(line))

    if text := take(found.summary_lines):
        bank.add("summary", text)
    for entry in sorted(found.entries, key=lambda e: min(e.header_lines)):
        # Weaker models put whole bullets in the header. They belong under it.
        header_lines = sorted(set(entry.header_lines))
        body = next((i for i, n in enumerate(header_lines) if i and _is_sentence(left.get(n, ""))), len(header_lines))
        header = take(header_lines[:body], " | ")
        points = sorted([[n] for n in header_lines[body:]] + [part for p in entry.points for part in _split_point(p.lines, left)])
        if not header:  # its lines were already used by another entry
            continue
        fields = {name: getattr(entry, name) for name in FIELDS}
        # A heading we do not know, such as OPEN SOURCE, is not a fact. What stands under it is.
        heading = header.isupper() and points and not (entry.organisation or entry.start or entry.end)
        parent = None if heading else bank.add(entry.section, header, **fields)
        previous = None
        for numbers in points:
            numbers = [n for n in numbers if n in left]
            if not numbers:
                continue
            wrapped = previous is not None and numbers[0] - 1 == previous
            text = take(numbers)
            before = bank.facts[-1]
            if text and wrapped and before.kind == "detail" and before.text[-1] not in ".!?" and (
                    text[0].islower() or before.text[-1] == ","):
                bank.change(before.id, f"{before.text} {text}")  # the LLM split one wrapped bullet in two
            elif text and parent:
                bank.add("detail", text, parent=parent.id)
            elif text:
                bank.add("other", text)
            previous = numbers[-1]
    listed = [_split_skills(re.sub(r"^[^:,(]{2,40}:\s*", "", line)) for line in skill_lines]
    seen = set()
    for skill in [*(s for line in listed for s in line), *(s for group in found.skills for s in _split_skills(group))]:
        plain = skill.partition(" (")[0].casefold()  # "SQL (basic)" is already there when the LLM says "SQL"
        if skill and plain not in seen and skill.casefold() not in seen and not _HEADING.fullmatch(skill):
            seen.add(plain)
            seen.add(skill.casefold())
            bank.add("skill", skill)
    for n, line in left.items():
        above = lines.get(n - 1, "")
        if len(above.split()) >= 12 and above[-1] not in ".!?":  # the rest of a wrapped line
            if fact := next((f for f in bank.facts if f.text.endswith(" ".join(above.split()))), None):
                bank.change(fact.id, f"{fact.text} {line}")
                continue
        words = len(line.split())
        if re.search(r"\d", line) or (words > 2 and not (words <= 5 and line.isupper())):
            bank.add("other", _BULLET.sub("", line))
    return bank


def _split_skills(text: str) -> list[str]:
    """AWS (EC2, S3) is three skills. SQL (basic) is one, and must keep the word basic."""
    text = re.sub(r"\s*\(([^()]*[,;/][^()]*)\)", r", \1", _BULLET.sub("", text))
    return [part for piece in re.split(r"[,;|\u2022\u00b7]", text) if (part := piece.strip(" ."))]


def _squash(text: str) -> str:
    return re.sub(r"[\W_]+", "", text).casefold()
