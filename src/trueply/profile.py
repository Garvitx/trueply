"""The person's profile, kept in profile/ on this computer, and the questions that fill it.

The questions are data, so the terminal and the web form ask the same ones with the same checks.
"""

from __future__ import annotations

import os
import re
import shutil
from dataclasses import dataclass
from datetime import date
from pathlib import Path

import yaml
from pydantic import BaseModel, Field

from .facts import FactBank
from .privacy import Redactor

NOT_SAY = "Prefer not to say"
MIN_STORIES, MAX_STORIES = 3, 5


@dataclass(frozen=True)
class Question:
    key: str
    ask: str
    kind: str = "text"  # text, name, email, phone, link, yes_no, days, money, currency, date, list
    group: str = "contact"
    required: bool = True
    default: str = ""
    help: str = ""
    only_if: tuple[str, str] | None = None  # ask only when that answer has that value


LATER = "Leave empty if you like. If a form needs it, that job waits and asks you."
QUESTIONS = [
    Question("full_name", "Full name", "name"),
    Question("email", "Email", "email"),
    Question("phone", "Phone, with country code", "phone", help="For example +91 98765 43210"),
    Question("street", "Street address", required=False, help=LATER),
    Question("city", "City"),
    Question("state", "State or region", required=False),
    Question("postcode", "PIN or postcode", required=False),
    Question("country", "Country"),
    Question("linkedin", "LinkedIn link", "link", required=False),
    Question("github", "GitHub link", "link", required=False),
    Question("website", "Portfolio or website", "link", required=False),
    Question("work_countries", "Countries where you may work without a visa or permit", "list", "work"),
    Question("sponsorship", "Do you need visa sponsorship to work in other countries?", "yes_no", "work"),
    Question("notice_days", "Notice period", "days", "work", help="For example 30 days, 2 months, or none"),
    Question("start_date", "Earliest start date", "date", "work", default="after my notice period",
             help="A date such as 2027-02-15, or: after my notice period"),
    Question("currency", "Currency for salaries", "currency", "work", help="Three letters, such as INR or USD"),
    Question("current_salary", "Current yearly salary", "money", "work", required=False,
             help="For example 1200000, 12 LPA or 90k. " + LATER),
    Question("expected_salary", "Expected yearly salary", "money", "work", required=False, help=LATER),
    Question("locations", "Places you want to work, most wanted first", "list", "work", help="Separate them with commas"),
    Question("remote", "Are you open to remote work?", "yes_no", "work", default="yes"),
    Question("relocate", "Would you move to another city for a job?", "yes_no", "work"),
    Question("heard_from", "How should the app answer 'How did you hear about this job?'", group="work", default="Company website"),
    Question("consent", "May the app tick the boxes a form needs, such as 'I agree to the privacy notice'?", "yes_no", "work",
             default="yes"),
    Question("demographics", "Answer 'prefer not to say' to all questions on gender, ethnicity, disability and so on?",
             "yes_no", "demographics", default="yes"),
    *[Question(key, ask, group="demographics", default=NOT_SAY, only_if=("demographics", "no")) for key, ask in (
        ("gender", "Gender"), ("ethnicity", "Race or ethnicity"), ("disability", "Disability status"),
        ("veteran", "Veteran status"), ("orientation", "Sexual orientation"))],
]
STORY_IDEAS = [
    "A hard problem you solved at work or in a project, and how",
    "Something you built that you are proud of, and why",
    "A time something went wrong, and what you did",
    "A time you worked with someone difficult, or helped a teammate",
    "Something you had to learn quickly",
]


def questions_for(answers: dict[str, str], group: str | None = None) -> list[Question]:
    return [q for q in QUESTIONS if (group is None or q.group == group)
            and (q.only_if is None or answers.get(q.only_if[0]) == q.only_if[1])]


def clean_answer(question: Question, raw: str) -> str:
    """The answer in one standard form. Raises ValueError with a plain explanation."""
    text = " ".join(raw.split())
    if not text:
        if question.required:
            raise ValueError("This one is needed.")
        return ""
    return _CLEANERS.get(question.kind, lambda t: t)(text)


def _name(text: str) -> str:
    if len(text.split()) < 2 or re.search(r"[\d@/]", text):
        raise ValueError("Write your first and last name.")
    return text


def _email(text: str) -> str:
    if not re.fullmatch(r"[\w.+\-]+@[\w\-]+(\.[\w\-]+)+", text):
        raise ValueError("That is not an email address.")
    return text


def _phone(text: str) -> str:
    digits = re.sub(r"\D", "", text)
    if not text.startswith("+") or not 9 <= len(digits) <= 15 or re.search(r"[^\d\s+().\-]", text):
        raise ValueError("Write it with the country code first, such as +91 98765 43210.")
    return text


def _link(text: str) -> str:
    link = text if re.match(r"https?://", text, re.I) else f"https://{text}"
    if not re.fullmatch(r"https?://[\w\-]+(\.[\w\-]+)+(:\d+)?(/\S*)?", link, re.I):
        raise ValueError("That is not a web address.")
    return link


def _yes_no(text: str) -> str:
    if text.lower() in ("y", "yes"):
        return "yes"
    if text.lower() in ("n", "no"):
        return "no"
    raise ValueError("Answer yes or no.")


def _days(text: str) -> str:
    low = text.lower()
    if low in ("0", "none", "no", "immediate", "immediately"):
        return "0"
    match = re.fullmatch(r"(\d+) ?(days?|weeks?|months?)?", low)
    if not match:
        raise ValueError("Write it in days, weeks or months, such as 30 days. Write none if you have no notice period.")
    return str(int(match[1]) * {"w": 7, "m": 30}.get((match[2] or "d")[0], 1))


def _money(text: str) -> str:
    match = re.fullmatch(r"\D{0,4}?([\d,]+(?:\.\d+)?) ?(lpa|lakhs?|l|k|cr|crores?|m)?", text.lower())
    if not match:
        raise ValueError("Write one yearly amount, such as 1200000, 12 LPA or 90k.")
    unit = match[2] or ""
    times = 100_000 if unit[:1] == "l" else 10_000_000 if unit[:1] == "c" else {"k": 1000, "m": 1_000_000}.get(unit, 1)
    amount = round(float(match[1].replace(",", "")) * times)
    if amount < 1000:
        raise ValueError(f"{amount} a year looks too low. For lakhs, write for example 12 LPA.")
    return str(amount)


def _currency(text: str) -> str:
    if not re.fullmatch(r"[A-Za-z]{3}", text):
        raise ValueError("Write three letters, such as INR.")
    return text.upper()


def _date(text: str) -> str:
    if "notice" in text.lower():
        return "after my notice period"
    try:
        day = date.fromisoformat(text)
    except ValueError:
        raise ValueError("Write a date such as 2027-02-15, or: after my notice period") from None
    if day < date.today():
        raise ValueError("That date is in the past.")
    return day.isoformat()


def _list(text: str) -> str:
    return ", ".join(dict.fromkeys(item.strip() for item in text.split(",") if item.strip()))


_CLEANERS = {"name": _name, "email": _email, "phone": _phone, "link": _link, "yes_no": _yes_no, "days": _days,
             "money": _money, "currency": _currency, "date": _date, "list": _list}


class SavedAnswer(BaseModel):
    """An answer the person gave when a job was parked. It is never asked again."""

    question: str
    answer: str
    company: str | None = None  # set when the question is about one company


class Story(BaseModel):
    id: str
    text: str


class Profile(BaseModel):
    answers: dict[str, str] = Field(default_factory=dict)
    facts: FactBank = Field(default_factory=FactBank)
    stories: list[Story] = Field(default_factory=list)
    writing_sample: str = ""
    saved: list[SavedAnswer] = Field(default_factory=list)

    def saved_answer(self, question: str, company: str) -> str | None:
        wanted = _same(question)
        return next((s.answer for s in self.saved if _same(s.question) == wanted and s.company in (None, company)), None)

    def save_answer(self, question: str, answer: str, company: str) -> None:
        """Questions about 'us' or 'this role' belong to one company. All others hold everywhere."""
        if not answer.strip():
            raise ValueError("Please write an answer.")
        about_them = re.search(r"\b(?:us|our|we|here|this (?:company|role|job|position|team)|worked for|employed by)\b", question, re.I)
        self.saved = [s for s in self.saved if not (_same(s.question) == _same(question) and s.company in (None, company))]
        self.saved.append(SavedAnswer(question=question, answer=answer.strip(), company=company if about_them and company else None))

    def set_answer(self, key: str, raw: str) -> str:
        question = next(q for q in QUESTIONS if q.key == key)
        self.answers[key] = clean_answer(question, raw)
        return self.answers[key]

    def set_stories(self, texts: list[str]) -> None:
        self.stories = [Story(id=f"S{i}", text=text.strip()) for i, text in enumerate(texts, 1)]

    def missing(self) -> list[str]:
        """What is still to do, in plain words. Empty when setup is finished."""
        todo = [q.ask for q in questions_for(self.answers) if q.key not in self.answers]
        if not self.facts.confirmed:
            todo.append("Check the facts from your resume")
        if len(self.stories) < MIN_STORIES:
            todo.append(f"At least {MIN_STORIES} short stories")
        if not self.writing_sample:
            todo.append("A sample of your writing")
        return todo

    def redactor(self) -> Redactor:
        get = self.answers.get
        address = ", ".join(filter(None, (get("street"), get("city"), get("state"), get("postcode"))))
        return Redactor(name=get("full_name", ""), emails=[get("email", "")], phones=[get("phone", "")],
                        addresses=[address] if get("street") or get("postcode") else [],
                        links=[get("linkedin", ""), get("github", ""), get("website", "")])


def _same(question: str) -> str:
    return re.sub(r"[\W_]+", " ", question).strip().casefold()


class ProfileError(Exception):
    """A file in profile/ was edited by hand and can no longer be read."""


def load_profile(folder: Path) -> Profile:
    def read(name: str):
        path = folder / name
        try:
            return yaml.safe_load(path.read_text(encoding="utf-8")) if path.exists() else None
        except (yaml.YAMLError, UnicodeDecodeError):
            raise ProfileError(f"{path} is not valid any more. Undo your last change to it.") from None

    sample = folder / "writing-sample.txt"
    try:
        return Profile(answers={k: str(v) for k, v in (read("answers.yaml") or {}).items()},
                       facts=read("facts.yaml") or {}, stories=read("stories.yaml") or [],
                       saved=read("saved-answers.yaml") or [],
                       writing_sample=sample.read_text(encoding="utf-8") if sample.exists() else "")
    except (ValueError, AttributeError):
        raise ProfileError(f"A file in {folder} is not valid any more. Undo your last change to it.") from None


def save_profile(profile: Profile, folder: Path) -> None:
    """Files are readable only by this user. Each one is replaced in one step, never left half written."""
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    folder.chmod(0o700)

    def write(name: str, text: str) -> None:
        temporary = folder / f".{name}.new"
        with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as file:
            file.write(text)
        temporary.replace(folder / name)

    def as_yaml(value) -> str:
        return yaml.safe_dump(value, allow_unicode=True, sort_keys=False, width=110)

    write("answers.yaml", as_yaml(profile.answers))
    write("facts.yaml", as_yaml(profile.facts.model_dump(exclude_none=True)))
    write("stories.yaml", as_yaml([story.model_dump() for story in profile.stories]))
    write("writing-sample.txt", profile.writing_sample)
    write("saved-answers.yaml", as_yaml([item.model_dump(exclude_none=True) for item in profile.saved]))


def keep_resume(path: Path, folder: Path) -> None:
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    kept = folder / "resume.pdf"
    if path.resolve() != kept.resolve():
        shutil.copyfile(path, kept)
    kept.chmod(0o600)
