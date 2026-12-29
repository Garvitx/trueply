"""Swaps personal details for placeholders before any LLM call, and back again afterwards.

The name, phone and email come back the way the profile spells them. Everything else (links, user
names, addresses, other people's emails) comes back exactly as it was written.
"""

from __future__ import annotations

import re
import unicodedata
from functools import lru_cache
from typing import Any, Iterable, Iterator, NamedTuple
from urllib.parse import urlsplit

PLACEHOLDER = re.compile(r"\[\[([A-Z][A-Z_]*(?:_\d+)?)\]\]")
_ANY_PLACEHOLDER = re.compile(r"\[\[\s*([A-Za-z][\w ]*?)\s*\]\]")  # models sometimes change the capitals
_EMAIL = re.compile(r"[\w.+\-]{1,64}@(?:[\w\-]{1,63}\.){1,8}[^\W\d_]{2,24}(?![\w\-])")
_URL = re.compile(r"(?:https?://)?(?<![\w.@\-])(?:[\w\-]{1,63}\.){1,8}[^\W\d_]{2,24}(?![\w\-])(?:[:/?#][^\s<>\"'\[\])|,]*)?", re.I)
_INVISIBLE = re.compile("[\x00\u00ad\u200b\u200c\u200e\u200f\u202a-\u202e\u2060-\u2064\ufeff]|(?<=\\w)\u200d|\u200d(?=\\w)")
_LIGATURE = re.compile("[\ufb00-\ufb06]")  # PDF text often has "fi" and "ffi" as one character
_GAP = r"[\s\-\u2010-\u2015\u00b7\u2022|:#._,()/]*"
_START, _END = r"(?<![^\W_])", r"(?![^\W_])"  # word edges, where an underscore counts as a gap
_NO_ACCENT = {"ł": "l", "Ł": "L", "ø": "o", "Ø": "O", "đ": "d", "Đ": "D", "ı": "i"}
_USER_SITES = {"github.com", "gitlab.com", "linkedin.com", "x.com", "twitter.com", "medium.com", "leetcode.com",
               "kaggle.com", "instagram.com", "facebook.com", "behance.net", "dribbble.com", "dev.to", "linktr.ee",
               "youtube.com", "hackerrank.com", "hackerearth.com", "codepen.io", "codeforces.com", "codechef.com",
               "geeksforgeeks.org", "stackoverflow.com"}
_BEFORE_USER = {"in", "u", "user", "users", "profile", "c", "people"}
_NOT_A_USER = {"channel", "watch", "playlist", "gallery", "shots", "p", "company"}
_SHORT_FORMS = {"street": "st", "road": "rd", "avenue": "ave", "lane": "ln", "drive": "dr", "boulevard": "blvd",
                "apartment": "apt", "apartments": "apt", "number": "no"}
_BEFORE_NUMBER = {"flat", "apt", "unit", "no", "house", "plot", "suite", "floor", "tower", "block", "phase", "sector"}
_FILLER = "\u16a0"  # an odd letter that stands in for our own placeholders while matching


class UnknownPlaceholder(ValueError):
    """The model made up a placeholder that stands for nothing."""


class Found(NamedTuple):
    start: int
    end: int
    kind: str
    detail: str | None = None  # the profile's spelling, or None to bring back what was written


class Redactor:
    """Knows the person's details. Use one session() per LLM task."""

    def __init__(self, *, name: str = "", emails: Iterable[str] = (), phones: Iterable[str] = (),
                 addresses: Iterable[str] = (), links: Iterable[str] = ()):
        self._emails = {_plain(email).casefold(): email for email in _filled(emails)}
        self._phones = [(phone, _phone_pattern(phone)) for phone in _filled(phones) if len(_digits(phone)) >= 7]
        self._addresses = [{_word(word) for word in re.findall(r"\w+", _plain(a))} for a in _filled(addresses)]
        self._postcodes = [re.compile(rf"(?<!\w){word[:3]} ?{word[3:]}(?!\w)") for words in self._addresses
                           for word in words if word.isdigit() and len(word) >= 5]
        self._name = _clean(name).strip()
        self._name_parts = [part for part in re.split(r"[\s,.'\u2018\u2019\-\u2010-\u2015]+", _plain(self._name)) if part]
        self._user_names: list[str] = []
        self._own_links: list[str] = []  # letters and digits only
        self._wrapped_links: list[re.Pattern[str]] = []
        for link in _filled(links):
            self._add_link(_plain(link))
        full_name = _squash("".join(self._name_parts))
        self._in_links = [*self._own_links, *(_squash(user) for user in self._user_names if len(user) >= 5),
                          *([full_name] if len(self._name_parts) > 1 and len(full_name) >= 7 else [])]
        self._name_rules = list(self._make_name_rules())

    def _add_link(self, link: str) -> None:
        parts = urlsplit(link if "://" in link else f"https://{link}")
        host = (parts.hostname or "").removeprefix("www.")
        if not host:
            return
        self._own_links.append(_squash(host + parts.path + parts.query))
        if path := parts.path.strip("/"):  # narrow columns break a link after a hyphen or slash
            self._wrapped_links.append(_pattern(re.sub(r"(/|\\-)", r"\1\\s*", re.escape(f"{host}/{path}"))))
        folders = [folder for folder in parts.path.split("/") if folder and not folder.isdigit()]
        if folders and folders[0] in _BEFORE_USER:
            folders = folders[1:]
        site = ".".join(host.split(".")[-2:])  # in.linkedin.com is linkedin.com
        if folders and folders[0] not in _NOT_A_USER and (site in _USER_SITES or folders[0].startswith("@")):
            self._user_names.append(folders[0].lstrip("@"))

    def _make_name_rules(self) -> Iterator[tuple[str, re.Pattern[str], str]]:
        long = [part for part in self._name_parts if len(part) > 1]
        forms = [form for form in (self._name_parts, long, [long[0], long[-1]] if long else []) if len(form) > 1]
        for form in dict.fromkeys(map(tuple, forms)):
            start, end = _START, r"(?![^\W\d_])"  # digits may follow, as in janedoe42
            if len("".join(form)) >= 7:  # long enough to be sure of it when joined to another word: JaneDoeResume
                start = rf"(?:{start}|(?-i:(?<=[a-z])(?=[A-Z])))"
                end = rf"(?:{end}|(?-i:(?=[A-Z][a-z])))"
            yield "NAME", _pattern(start + _GAP.join(map(re.escape, form)) + end), self._name
            yield "NAME", _pattern(_spread("".join(form))), self._name
        kinds = ["FIRST_NAME", *["MIDDLE_NAME"] * (len(long) - 2), "LAST_NAME"] if len(self._name_parts) > 1 else ["NAME"]
        spelled = [part for part in re.split(r"[\s,.'\u2018\u2019\-\u2010-\u2015]+", self._name) if len(part) > 1]
        for kind, part, spelling in zip(kinds, long, spelled):
            # Names such as Mark and Will are also ordinary words, so a lone one needs its capital.
            yield kind, _pattern(f"{_START}(?-i:{re.escape(part[0].upper())}){re.escape(part[1:])}{_END}"), spelling
            yield kind, _pattern(_START + r"[\W_]+".join(map(re.escape, part)) + _END), spelling

    def session(self) -> Session:
        return Session(self)

    def only_own_links(self, session: Session) -> bool:
        """True if every link hidden in this session is one from the profile, not a page below it."""
        links = [detail for token, detail in session._real.items() if token.startswith("LINK")]
        return all(any(_squash(link).endswith(own) for own in self._own_links) for link in links)

    # Each finder looks at a copy of the text without accents, which has the same length.

    def find_emails(self, text: str) -> Iterator[Found]:
        for m in _EMAIL.finditer(text):
            known = self._emails.get(m[0].casefold())
            yield Found(m.start(), m.end(), "EMAIL" if known else "OTHER_EMAIL", known)

    def find_spaced_emails(self, text: str) -> Iterator[Found]:
        for email in self._emails:
            for m in _pattern(_spread(email)).finditer(text):
                yield Found(m.start(), m.end(), "EMAIL", self._emails[email])

    def find_wrapped_links(self, text: str) -> Iterator[Found]:
        for pattern in self._wrapped_links:
            for m in pattern.finditer(text):
                if re.search(r"\s", m[0]):
                    yield Found(m.start(), m.end(), "LINK")

    def find_links(self, text: str) -> Iterator[Found]:
        names = {part.casefold() for part in self._name_parts if len(part) > 2} | {u.casefold() for u in self._user_names}
        for m in _URL.finditer(text):
            url = m[0].rstrip(".,;:!?")
            squashed = _squash(url)
            if any(own in squashed for own in self._in_links) or names & set(re.split(r"[\W_]+", url.casefold())):
                yield Found(m.start(), m.start() + len(url), "LINK")

    def find_phones(self, text: str) -> Iterator[Found]:
        for phone, pattern in self._phones:
            for m in pattern.finditer(text):
                yield Found(m.start(), m.end(), "PHONE", phone)

    def find_addresses(self, text: str) -> Iterator[Found]:
        """Places where several words of an address stand close together, in any order or spelling."""
        words = [(m.start(), m.end(), _word(m[0])) for m in re.finditer(r"\w+", text)]
        for address in self._addresses:
            pieces = address | {part for word in address if word.isdigit() and len(word) == 6 for part in (word[:3], word[3:])}
            run: list[int] = []
            for i in [*(i for i, word in enumerate(words) if word[2] in pieces), None]:
                if i is not None and run and i - run[-1] <= 3:
                    between = " ".join(text[words[run[-1]][1]:words[i][0]].split())
                    if len(between) <= 30:
                        run.append(i)
                        continue
                yield from self._address_in(words, run)
                run = [] if i is None else [i]

    @staticmethod
    def _address_in(words: list[tuple[int, int, str]], run: list[int]) -> Iterator[Found]:
        def small(i: int) -> bool:
            return words[i][2].isdigit() and len(words[i][2]) <= 2

        # A small number at either end is more likely "Austin, TX, 2 weeks ago" than part of the address.
        if len(run) > 1 and small(run[-1]) and words[run[-1] - 1][2] not in _BEFORE_NUMBER:
            run = run[:-1]
        if len(run) > 1 and small(run[0]) and run[1] != run[0] + 1:
            run = run[1:]
        seen = {words[i][2] for i in run}
        if len(seen) < (3 if any(char.isdigit() for word in seen for char in word) else 5):
            return
        start = run[0]
        for i, following in zip(run, [*run[1:], None]):  # an email or phone may stand between two lines of it
            if following is None or any(_FILLER in words[j][2] for j in range(i + 1, following)):
                yield Found(words[start][0], words[i][1], "ADDRESS")
                start = following

    def find_postcodes(self, text: str) -> Iterator[Found]:
        for pattern in self._postcodes:
            for m in pattern.finditer(text):
                yield Found(m.start(), m.end(), "ADDRESS")

    def find_user_names(self, text: str) -> Iterator[Found]:
        names = {part.casefold() for part in self._name_parts}
        for user in self._user_names:
            bare = f"(?-i:{re.escape(user)})" if user.casefold() in names else re.escape(user) if len(user) >= 5 else "(?!)"
            for m in _pattern(f"@{re.escape(user)}{_END}|{_START}{bare}{_END}").finditer(text):
                yield Found(m.start(), m.end(), "USER_NAME")

    def find_names(self, text: str) -> Iterator[Found]:
        for kind, pattern, spelling in self._name_rules:
            for m in pattern.finditer(text):
                joined = len(self._name_parts) > 1 and kind == "NAME" and not re.search(r"\s", m[0])
                yield Found(m.start(), m.end(), *(("USER_NAME", None) if joined else (kind, spelling)))


class Session:
    """Remembers which placeholder stands for what, for the length of one LLM task."""

    def __init__(self, redactor: Redactor):
        self._redactor = redactor
        self._real: dict[str, str] = {}  # placeholder: what it stands for

    @property
    def used(self) -> list[str]:
        """The placeholders handed out so far."""
        return [f"[[{token}]]" for token in self._real]

    def redact(self, text: str) -> str:
        # Double brackets that we did not write are plain text, so nothing can hide in them.
        text = PLACEHOLDER.sub(lambda m: m[0] if m[1] in self._real else m[1], _clean(text))
        r = self._redactor
        for finder in (r.find_emails, r.find_spaced_emails, r.find_wrapped_links, r.find_links, r.find_phones, r.find_addresses,
                       r.find_postcodes, r.find_user_names, r.find_names):
            text = self._swap(text, finder)
        return text

    def _swap(self, text: str, finder) -> str:
        # Our own placeholders become one odd word, so nothing matches inside or across them.
        plain = PLACEHOLDER.sub(lambda m: f"[[{_FILLER * len(m[1])}]]", _plain(text))
        out, end = [], 0
        for found in sorted(set(finder(plain)), key=lambda f: (f.start, -f.end)):
            if found.start >= end:
                out += [text[end:found.start], self._token(found.kind, found.detail or text[found.start:found.end])]
                end = found.end
        return "".join([*out, text[end:]])

    def _token(self, kind: str, detail: str) -> str:
        same_kind = [token for token in self._real if re.fullmatch(kind + r"(_\d+)?", token)]
        token = next((token for token in same_kind if self._real[token] == detail), None)
        if token is None:
            token = f"{kind}_{len(same_kind) + 1}" if same_kind else kind
            self._real[token] = detail
        return f"[[{token}]]"

    def restore(self, value: Any) -> Any:
        """Put the real details back, in every string of a JSON value."""
        if isinstance(value, str):
            return _ANY_PLACEHOLDER.sub(self._put_back, value)
        if isinstance(value, list):
            return [self.restore(item) for item in value]
        if isinstance(value, dict):
            return {key: self.restore(item) for key, item in value.items()}
        return value

    def _put_back(self, match: re.Match[str]) -> str:
        token = match[1].upper().replace(" ", "_")
        if token not in self._real:
            raise UnknownPlaceholder(f"{match[0]} stands for nothing. Only use placeholders found in the input.")
        return self._real[token]


def _phone_pattern(phone: str) -> re.Pattern[str]:
    """Finds the number with or without its country code, however it is grouped."""
    country, local = _digits(phone)[:-10], _digits(phone)[-10:]
    codes = r"\+\d{1,3}|0" + (rf"|(?:00)?{country}" if country else "")
    bracket = r"(?:\((?=\+?\d{1,5}\)))?"  # belongs to the number only if it closes around the code
    return _pattern(rf"(?<!\d){bracket}(?:(?:{codes})\)?[\s\-.]*{bracket})?" + _GAP.join(local) + r"(?!\d)"
                    + "|" + _spread(local))


def _spread(detail: str) -> str:
    """The same letters with anything in between, as in a heading set as J A N E  D O E."""
    letters = re.sub(r"[\W_]+", "", detail)
    between = r"[\W_]*" if len(letters) >= 7 else r"[\W_]+"  # short ones would match ordinary text
    return _START + between.join(map(re.escape, letters)) + _END


def _pattern(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, re.IGNORECASE)


def _filled(values: Iterable[str]) -> list[str]:
    return [text for value in values if (text := _clean(value).strip())]


def _clean(text: str) -> str:
    text = _LIGATURE.sub(lambda m: unicodedata.normalize("NFKC", m[0]), text)
    return _INVISIBLE.sub("", unicodedata.normalize("NFC", text))


def _plain(text: str) -> str:
    """The text without accents or fancy letters, for matching only. Same length as the input."""
    return "".join(map(_plain_letter, text))


@lru_cache(maxsize=4096)
def _plain_letter(letter: str) -> str:
    first = unicodedata.normalize("NFKD", letter)[0]
    return _NO_ACCENT.get(letter) or (first if first.isascii() else letter)


def _word(word: str) -> str:
    return _SHORT_FORMS.get(word.casefold(), word.casefold())


def _squash(text: str) -> str:
    return re.sub(r"[\W_]+", "", text).casefold()


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)
