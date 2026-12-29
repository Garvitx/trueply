"""Answers form questions from the profile, with plain code. Salary, work permit and personal
questions are only ever answered here, never by an LLM."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from pathlib import Path
from typing import Callable

from .facts import Fact
from .form import Field, is_place, pick_option, pick_place
from .profile import NOT_SAY, Profile


@dataclass
class JobInfo:
    """What the answers may depend on."""

    company: str = ""
    title: str = ""
    location: str = ""


@dataclass
class Answer:
    value: str | list[str]
    source: str  # where it comes from, shown to the person


class Missing(Exception):
    """Only the person can answer this. The message is the exact question."""


class Blocked(Exception):
    """A hard blocker, such as a work permit the person does not have."""


COUNTRIES = {
    "united states": r"\b(?:[Uu]nited [Ss]tates|USA|US)\b|\bU\.S\.", "united kingdom": r"\b(?:united kingdom|u\.?k\.?|great britain|england)\b",
    "india": r"\bindia\b", "canada": r"\bcanada\b", "germany": r"\bgermany\b", "ireland": r"\bireland\b", "france": r"\bfrance\b",
    "netherlands": r"\b(?:the )?netherlands\b", "spain": r"\bspain\b", "poland": r"\bpoland\b", "singapore": r"\bsingapore\b",
    "australia": r"\baustralia\b", "japan": r"\bjapan\b", "brazil": r"\bbrazil\b", "mexico": r"\bmexico\b", "israel": r"\bisrael\b",
    "united arab emirates": r"\b(?:united arab emirates|uae|dubai)\b", "european union": r"\b(?:european union|the eu|eea)\b",
}
_CITIES = {"india": r"\b(?:bengaluru|bangalore|mumbai|delhi|gurugram|gurgaon|noida|hyderabad|pune|chennai|kolkata|ahmedabad|kochi|jaipur|coimbatore|indore|chandigarh|"
                    r"tamil nadu|karnataka|maharashtra|telangana|kerala|haryana|uttar pradesh|west bengal|gujarat|rajasthan|andhra pradesh|punjab)\b",
           "united states": r"\b(?:new york|san francisco|seattle|austin|boston|chicago|los angeles|denver|atlanta)\b",
           "united kingdom": r"\blondon\b", "germany": r"\b(?:berlin|munich)\b", "ireland": r"\bdublin\b", "canada": r"\b(?:toronto|vancouver)\b"}


def country_in(text: str) -> str | None:
    """The one country a text names, by name or by a well-known city."""
    found = [name for name, pattern in COUNTRIES.items() if re.search(pattern, text, 0 if name == "united states" else re.I)]
    if not found:
        found = [name for name, pattern in _CITIES.items() if re.search(pattern, text, re.I)]
    return found[0] if len(set(found)) == 1 else None


def _country_asked(label: str, job: JobInfo) -> str | None:
    """Which country a permit question is about. None if that is not clear, because a wrong guess would be a false statement."""
    named = [name for name, pattern in COUNTRIES.items() if re.search(pattern, label, 0 if name == "united states" else re.I)]
    if named:
        return named[0] if len(named) == 1 else None
    if re.search(r"\b(?:in|for) (?:the )?(?!United|US\b|UK\b|EU\b)[A-Z][a-z]+", label):
        return None  # a country this list does not know
    return country_in(job.location)


def may_work_in(profile: Profile, country: str) -> bool:
    return any(country == (country_in(own) or own.casefold()) for own in _items(profile, "work_countries"))


# However these are worded, the answer is a fact about the person that an LLM must never see or make up.
_FACTUAL = re.compile(r"\b(?:ctc|salary|compensation|remuneration|notice period|visa|sponsorship|work (?:permit|authori[sz]ation)|citizen\w*|date of birth|passport|aadhaar|pan (?:card|number))\b", re.I)
_OTHER_PERSON = re.compile(r"\b(?:refer(?:red|ral|rer|ee)\w*|references?|manager|supervisor|emergency|recruiter|spouse|parent|father|mother|guardian|friend|relative|family)\b", re.I)


def is_open_question(field: Field) -> bool:
    """Wants words, not a fact: why, describe, tell us about."""
    return field.kind in ("text", "longtext") and not _FACTUAL.search(field.label) and re.search(
        r"^\W*(?:why|describe|tell|share|explain|walk us|give (?:us )?an example|what (?:interests|excites|motivates|makes|draws|attracts|is your (?:greatest|biggest|proudest)|are you (?:most )?proud)"
        r"|how (?:would|do|have|did) you (?!hear|find|learn|know)|in \d+|please (?:describe|tell|share|explain))|\bwhy (?:do|are|would|should) (?:you|we)\b|cover letter|"
        r"anything else|additional information|about yourself|proud(?:est)? (?:of|project)", field.label, re.I) is not None


def by_code(field: Field, profile: Profile, job: JobInfo, today: date | None = None) -> Answer | None:
    """The answer, or None if no rule knows this question. Raises Missing or Blocked."""
    saved = profile.saved_answer(field.label, job.company)
    if saved is not None and field.kind == "file":
        return Answer(saved, "your saved answer") if Path(saved).expanduser().is_file() else None
    if saved is not None:
        return _fit(field, saved, "your saved answer")
    if field.kind == "file" or is_open_question(field):
        return None
    label = field.label
    if _OTHER_PERSON.search(label) and not re.search(r"how did you|where did you", label, re.I):
        return None  # about somebody else
    about_experience = re.search(r"\bexperience|\bexpertise|\bproficien|\bskill|\bfamiliar", label, re.I)
    for pattern, rule in RULES:
        if about_experience and rule is not _years:
            continue
        if re.search(pattern, label, re.I):
            answer = rule(field, profile, job, today or date.today())
            if answer is PASS:
                continue
            if not answer:
                if field.required:
                    raise Missing(label)
                return Answer("", "left empty, because your profile has no answer")
            return _fit(field, answer, "your profile")
    return None


def _fit(field: Field, text: str, source: str) -> Answer:
    """Turn an answer into something this kind of field can take."""
    if field.kind == "checkbox":
        return Answer("yes" if text.casefold() in ("yes", "y", "true") else "", source)
    if field.kind in ("select", "radio", "checkboxes", "buttons") or (field.kind == "combobox" and field.options):
        index = pick_place(field.choices, text) if is_place(field) and "," in text else None
        index = pick_option(field.choices, text) if index is None else index
        if index is not None and is_place(field) and "," in field.choices[index] and "," not in text:
            index = None  # London, ON, Canada is not the London meant
        if index is None and len(field.choices) >= 400:  # a long list that was only read in part
            return Answer(text, source)
        if index is None:
            if field.required:
                raise Missing(field.label)
            return Answer("", "left empty, because no option fits your answer")
        return Answer([field.choices[index]] if field.kind == "checkboxes" else field.choices[index], source)
    if field.kind == "number":
        number = re.search(r"\d+(?:\.\d+)?", text.replace(",", ""))
        if not number:
            raise Missing(field.label)
        return Answer(number[0], source)
    if (day := re.fullmatch(r"(\d{4})-(\d\d)-(\d\d)", text)) and field.kind == "text":
        if re.search(r"dd\W?mm\W?yyyy", field.hint, re.I):
            text = f"{day[3]}/{day[2]}/{day[1]}"
        elif re.search(r"mm\W?dd\W?yyyy", field.hint, re.I):
            text = f"{day[2]}/{day[3]}/{day[1]}"
    if field.limit and len(text) > field.limit:
        raise Missing(field.label)
    return Answer(text, source)


# The rules. Each returns text, "" if the profile has no answer, or PASS to let a later rule try.

PASS = "\0pass"
Rule = Callable[[Field, Profile, JobInfo, date], str]


def _items(profile: Profile, key: str) -> list[str]:
    return [item.strip() for item in profile.answers.get(key, "").split(",") if item.strip()]


def _get(key: str) -> Rule:
    return lambda field, profile, job, today: profile.answers.get(key, "")


def _personal(key: str) -> Rule:
    def rule(field, profile, job, today):
        if profile.answers.get("demographics") == "yes":
            return NOT_SAY
        return profile.answers.get(key) or NOT_SAY
    return rule


def _name(part: str) -> Rule:
    def rule(field, profile, job, today):
        words = profile.answers.get("full_name", "").split()
        return {"first": words[0], "last": words[-1], "middle": " ".join(words[1:-1])}[part] if words else ""
    return rule


def _first_and_middle(field, profile, job, today):
    return " ".join(profile.answers.get("full_name", "").split()[:-1])


_DETAILS = re.compile(r"\b(?:specify|describe|explain|details?|elaborate|if (?:yes|so|applicable)|(?:what|which) (?:type|kind|visa|status)|type of|when does|expir|assistance|support|package|allowance)", re.I)


def _permit(field, profile, job, today):
    label = field.label
    if _DETAILS.search(label) or re.search(r"restrict|limit|condition|\bhold\b|\bcurrently (?:on|have)\b", label, re.I):
        return ""  # a follow-up, or a question that wants more than yes or no
    country = _country_asked(label, job)
    if country is None:
        return ""
    allowed = may_work_in(profile, country)
    if re.search(r"\b(?:require|need)s?\b(?!.{0,40}\bwithout\b)", label, re.I) and not re.search(r"without (?:requiring|needing|the need)", label, re.I):
        return "no" if allowed else "yes"  # do you need a permit, not do you have one
    if allowed:
        return "yes"
    if field.required and re.search(r"must be", label, re.I):
        raise Blocked(f"The form asks for a work permit you do not have: {label}")
    return "no"


def _sponsor(field, profile, job, today):
    if _DETAILS.search(field.label):
        return ""
    country = _country_asked(field.label, job)
    if country is None:
        return ""
    allowed = may_work_in(profile, country)
    if re.search(r"\bwithout\b.{0,60}sponsor", field.label, re.I):  # can you work there without it
        return "yes" if allowed else "no"
    return "no" if allowed else profile.answers.get("sponsorship", "")


_MONEY_SIGNS = {"USD": r"\bUSD\b|\$", "EUR": r"\bEUR\b|\u20ac", "GBP": r"\bGBP\b|\u00a3", "INR": r"\bINR\b|\u20b9|\bRs\b|\b(?:LPA|[Ll]akhs?)\b"}


def _money(key: str) -> Rule:
    def rule(field, profile, job, today):
        amount, currency = profile.answers.get(key, ""), profile.answers.get("currency", "")
        if re.search(r"month|hour|week|daily|per day|\bfixed\b|\bvariable\b|\bbonus|in.?hand", field.label, re.I):
            return ""  # the profile only knows the yearly total
        if re.search(r"current|present", field.label, re.I) and re.search(r"expect|desired", field.label, re.I):
            return ""  # two questions in one
        if any(code != currency and re.search(sign, field.label) for code, sign in _MONEY_SIGNS.items()):
            return ""  # another currency
        if not amount or field.kind == "number":
            if amount and re.search(r"\b(?:lpa|lakhs?)\b", field.label, re.I):
                return f"{int(amount) / 100000:g}"
            return amount
        if field.kind in ("select", "radio", "combobox"):
            return PASS
        if currency == "INR":
            return f"{int(amount) / 100000:g} LPA (INR {_indian(int(amount))} per year)"
        return f"{currency} {int(amount):,} per year"
    return rule


def _indian(amount: int) -> str:
    digits = str(amount)
    head, tail = digits[:-3], digits[-3:]
    return ",".join(filter(None, [re.sub(r"(?<=\d)(?=(?:\d\d)+$)", ",", head), tail]))


def _notice(field, profile, job, today):
    days = profile.answers.get("notice_days", "")
    for unit, size in (("month", 30), ("week", 7)):
        if days and re.search(rf"\bin {unit}s?\b|\({unit}s?\)|number of {unit}s", field.label, re.I):
            return str(int(days) // size) if int(days) % size == 0 else ""
    if not days or field.kind == "number":
        return days
    return "No notice period, I can start immediately" if days == "0" else f"{days} days"


def _start(field, profile, job, today):
    if re.search(r"\b(?:year|month|school|degree|education|college)\b", field.label, re.I):
        return ""  # when the studies started
    chosen = profile.answers.get("start_date", "")
    if "notice" in chosen:
        chosen = (today + timedelta(days=int(profile.answers.get("notice_days") or 0))).isoformat()
    return chosen


def _relocate(field, profile, job, today):
    if _DETAILS.search(field.label):
        return ""
    return "yes" if _lives_near(profile, job) else profile.answers.get("relocate", "")


def _on_site(field, profile, job, today):
    """Can you work from our office: yes if it is a place they want, or if they would move."""
    if country_in(job.location) and not may_work_in(profile, country_in(job.location)):
        return ""
    near = _lives_near(profile, job) or any(_place(p) in _place(job.location + " " + field.label) for p in _items(profile, "locations"))
    yes = near or profile.answers.get("relocate") == "yes"
    if field.kind in ("text", "longtext"):
        return "Yes, that works for me." if yes else "No, I cannot work from that location."
    return "yes" if yes else "no"


def _place(text: str) -> str:
    for old, new in (("bangalore", "bengaluru"), ("blr", "bengaluru"), ("gurgaon", "gurugram"), ("bombay", "mumbai")):
        text = re.sub(rf"\b{old}\b", new, text, flags=re.I)
    return text.casefold()


def _lives_near(profile: Profile, job: JobInfo) -> bool:
    city = profile.answers.get("city", "")
    return bool(city) and _place(city) in _place(job.location)


def _location(field, profile, job, today):
    if field.kind in ("select", "radio", "combobox") and field.options and len(field.choices) < 25 and re.search(r"applying|prefer|which", field.label, re.I):
        for place in [*_items(profile, "locations"), profile.answers.get("city", "")]:
            if place and (i := next((i for i, c in enumerate(field.choices) if _place(place) in _place(c)), None)) is not None:
                return field.choices[i]
        return ""
    whole = ", ".join(filter(None, (profile.answers.get("city"), profile.answers.get("country"))))
    if field.kind == "select" and pick_place(field.choices, whole) is None:  # a list of countries that is only called location
        return profile.answers.get("country", "")
    return ", ".join(filter(None, (profile.answers.get("city"), profile.answers.get("country"))))


def _preferred(field, profile, job, today):
    return profile.answers.get("locations", "") if field.kind in ("text", "longtext") else _location(field, profile, job, today)


def _address(field, profile, job, today):
    if not profile.answers.get("street"):
        return ""
    return ", ".join(filter(None, (profile.answers.get(k) for k in ("street", "city", "state", "postcode", "country"))))


def current_job(profile: Profile) -> Fact | None:
    jobs = [fact for fact in profile.facts.facts if fact.kind == "job"]
    now = [fact for fact in jobs if re.search(r"present|current|now|ongoing", fact.end or "", re.I)]
    return (now or jobs or [None])[0]


def _current(part: str) -> Rule:
    def rule(field, profile, job, today):
        fact = current_job(profile)
        return re.sub(r"\s*\(.*?\)", "", getattr(fact, part) or "") if fact else ""
    return rule


def _month(text: str | None, today: date) -> date | None:
    if not text:
        return None
    if re.search(r"present|current|now|ongoing", text, re.I):
        return today
    year = re.search(r"(?:19|20)\d\d", text)
    if not year:
        return None
    names = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
    month = next((i for i, name in enumerate(names, 1) if name in text.lower()), None)
    return date(int(year[0]), month, 1) if month else None


def years_of_work(profile: Profile, today: date) -> float | None:
    """Full-time years, without counting overlapping jobs twice. None if a date is unclear."""
    spans = []
    for fact in profile.facts.facts:
        if fact.kind == "job" and not re.search(r"\bintern(?:ship)?\b|trainee", fact.title or fact.text, re.I):
            start, end = _month(fact.start, today), _month(fact.end, today)
            if not start or not end:
                return None
            spans.append((start, end))
    total, reached = 0, date.min
    for start, end in sorted(spans):
        start = max(start, reached)
        if end > start:
            total += (end - start).days
            reached = end
    return round(total / 365.25, 1)


_YEARS_WORDS = set("""how many number of total overall what is are your you do have the a an in years year yrs yoe experience experiences professional relevant
    work working full time fulltime career industry to date so far please enter specify select current currently and or gained post qualification""".split())


def _years(field, profile, job, today):
    if set(re.findall(r"[a-z]+", field.label.lower())) - _YEARS_WORDS:
        return ""  # years with one skill or in one field: a resume does not say that
    years = years_of_work(profile, today)
    if years is None:
        return ""
    if field.kind in ("select", "radio", "combobox") and field.options:
        return _range(field.choices, years)
    return f"{years:g}" if field.kind == "number" or years == 0 else f"{years:g} year{'' if years == 1 else 's'}"


def _range(choices: list[str], years: float) -> str:
    spans = [(choice, [float(n) for n in re.findall(r"\d+(?:\.\d+)?", choice)]) for choice in choices]
    for extra in (0, 1):  # 3-5 and 6-8 leave 5.5 to the first of the two
        for choice, numbers in spans:
            if len(numbers) == 2 and numbers[0] <= years < numbers[1] + extra:
                return choice
    for choice, numbers in spans:
        if len(numbers) == 1 and re.search(r"\+|more|over|above", choice, re.I) and years >= numbers[0]:
            return choice
        if len(numbers) == 1 and re.search(r"less|under|below|up to|<", choice, re.I) and years < numbers[0]:
            return choice
    return ""


def _study(part: str) -> Rule:
    def rule(field, profile, job, today):
        schools = [fact for fact in profile.facts.facts if fact.kind == "education"]
        if not schools:
            return ""
        if part == "gpa":
            if re.search(r"\b(?:10th|12th|x|xii|class|high school|secondary|intermediate|diploma|master|post.?grad\w*|ph\.?d)\b", field.label, re.I):
                return ""
            text = " ".join([schools[0].text, *(c.text for c in profile.facts.children(schools[0].id))])
            found = re.search(r"c?gpa\D{0,4}(\d+(?:\.\d+)?(?:/\d+)?)", text, re.I) or re.search(r"(\d\.\d+(?:/\d+)?)\s*c?gpa", text, re.I)
            return found[1] if found and "percent" not in field.label.lower() else ""
        return getattr(schools[0], part) or ""
    return rule


def _consent(field, profile, job, today):
    """Only boxes about privacy, terms, or the form being true, and only if the form insists."""
    if re.search(r"market|newsletter|promot|\bsms\b|text message|future (?:job|role|opportunit|opening)|talent|convict|felony|crim|compete|clearance|\b18\b|sponsor|background|drug", field.label, re.I):
        return ""
    return "yes" if profile.answers.get("consent") == "yes" and field.required else ""


RULES: list[tuple[str, Rule]] = [
    # Personal questions first, so that nothing else can catch them.
    (r"\bgender\b|\bsex\b(?!ual)", _personal("gender")),
    (r"\brace\b|ethnic|hispanic|latin[oax]", _personal("ethnicity")),
    (r"\bveteran|military", _personal("veteran")),
    (r"disabilit|disabled", _personal("disability")),
    (r"sexual orientation|lgbt|transgender", _personal("orientation")),
    (r"pronoun|date of birth|\bage\b|marital|religio|caste|nationality|citizen", lambda *_: ""),
    # Work permit
    (r"sponsor", _sponsor),
    (r"authori[sz]ed to work|legal authori[sz]ation to work|(?:full )?working rights|permitted to work|legally (?:authori[sz]ed|eligible|entitled|allowed|able)|right to work|work (?:permit|authori[sz]ation)|eligible to work|\bvisa\b", _permit),
    # Consent boxes
    (r"privacy (?:policy|notice|statement)|terms (?:and|of|&)|\bi (?:agree|consent|accept)\b.*\b(?:data|privacy|terms|process|stor|retain|policy)|"
     r"\b(?:information|details|answers|statements|everything)\b.{0,60}\b(?:true|accurate|correct|complete)\b", _consent),
    # Money and time
    (r"notice period|notice\b.*\bdays", _notice),
    (r"(?:current|present|last|existing).{0,25}(?:ctc|salary|compensation|pay\b)|\bcctc\b", _money("current_salary")),
    (r"(?:expected|desired|expectation|target|require).{0,25}(?:ctc|salary|compensation|pay\b)|(?:ctc|salary|compensation|pay).{0,25}(?:expect|require|desired|range)|\bectc\b", _money("expected_salary")),
    (r"start date|joining date|when (?:can|could|would) you (?:start|join)|available (?:to (?:start|join)|from)|earliest|date available|availability", _start),
    # Places
    (r"relocat|willing to move", _relocate),
    (r"(?:work|working|come|commut|be) .{0,30}(?:from (?:the |our )?office|on-?site|in[- ]office|in[- ]person|in the office)|work from office|office.{0,40}days? (?:a|per|in a) week|days? (?:a|per|in a) week.{0,40}office"
     r"|comfortable commut|hybrid (?:work|schedule|role|model|arrangement|set-?up|basis|position)", _on_site),
    (r"(?:open to|comfortable|able to|willing to).{0,30}remote", _get("remote")),
    (r"preferred (?:work )?location|location preference|locations? (?:do|would) you prefer", _preferred),
    # Links and contact
    (r"linked\s?in", _get("linkedin")),
    (r"git\s?hub", _get("github")),
    (r"portfolio|personal (?:web)?site|\bwebsite\b|\bblog\b|other (?:url|link|website)", _get("website")),
    (r"twitter|\bx profile|instagram|facebook|dribbble|behance|gitlab|stack ?overflow", lambda *_: ""),
    (r"e-?mail", _get("email")),
    (r"country (?:calling |phone |dial(?:ling)? )?code|phone (?:country|code)|^country(?: of residence)?$|which country|current country", _get("country")),
    (r"\bphone\b(?! interview)|mobile (?:number|no\b)|^mobile$|telephone|contact number|whatsapp number", _get("phone")),
    # Work and study
    (r"(?:years|yrs)[\w\s().,]*experience|experience[\w\s()]*(?:in )?(?:years|yrs)|total experience", _years),
    (r"(?:current|present|most recent|latest) (?:company|employer|organi[sz]ation)|^(?:company|employer|organi[sz]ation)(?: name)?$", _current("organisation")),
    (r"(?:current|present|most recent|latest) (?:job )?(?:title|role|position|designation)|^(?:job )?title$", _current("title")),
    (r"\b(?:c?gpa|grade point|percentage)\b", _study("gpa")),
    (r"graduat\w* (?:year|date)|year of (?:graduation|passing)|passing year", _study("end")),
    (r"^(?:school|college|university|institut\w+)\b|(?:name of|which) (?:your )?(?:school|college|university)", _study("organisation")),
    (r"^degree\b|highest (?:level of )?(?:education|qualification|degree)", _study("title")),
    (r"how did you (?:hear|find|learn|come)|where did you (?:hear|find|learn)|\bsource\b", _get("heard_from")),
    # Names last, because so many labels contain the word name
    (r"first (?:and middle )?name|given name|forename", lambda f, *rest: (_first_and_middle if "middle" in f.label.lower() else _name("first"))(f, *rest)),
    (r"last name|surname|family name", _name("last")),
    (r"middle name", _name("middle")),
    (r"^(?:your |full |legal |candidate |applicant |preferred )*name\b|full name|legal name", lambda f, p, j, t: _name("first")(f, p, j, t) if "preferred" in f.label.lower() else p.answers.get("full_name", "")),
    # Address, after everything that only mentions a place
    (r"street|address(?! ?book)", lambda f, p, j, t: p.answers.get("street", "") if re.search(r"street|line 1", f.label, re.I) else _address(f, p, j, t)),
    (r"^city|\bcity\b$|town", _get("city")),
    (r"^(?:state|province|region)\b", _get("state")),
    (r"zip|post(?:al)? ?code|pin ?code|^pin$", _get("postcode")),
    (r"location|where (?:are you|do you) (?:based|live|located|currently)|based in", _location),
]
