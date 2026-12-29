"""Reads a resume PDF on this computer. Nothing here uses the network."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from pypdf import PdfReader
from pypdf.errors import PyPdfError

_EMAIL = re.compile(r"[\w.+\-]+@[\w\-]+(?:\.[\w\-]+)+")
_PHONE = re.compile(r"(?<![\w.])\(?\+?\d[\d\s().\-]{8,18}\d(?!\w)")
_LINK = re.compile(r"(?:https?://)?(?:www\.)?(?<![\w@.])(?:[\w\-]+\.)+[a-z]{2,}/[^\s|,<>()]+|https?://[^\s|,<>()]+", re.I)


class ResumeError(Exception):
    """The file cannot be used. The message is written for the user."""


@dataclass
class Resume:
    lines: list[str]
    links: list[str] = field(default_factory=list)  # link targets, which the visible text can hide

    @property
    def text(self) -> str:
        return "\n".join(self.lines)


def read_resume(path: Path) -> Resume:
    try:
        reader = PdfReader(path)
        if reader.is_encrypted and not reader.decrypt(""):
            raise ResumeError(f"{path.name} is locked with a password. Save a copy without one.")
        text = "\n".join(page.extract_text() or "" for page in reader.pages)
        links = [str(uri) for page in reader.pages for note in page.get("/Annots") or []
                 if (uri := (note.get_object().get("/A") or {}).get("/URI"))]
    except FileNotFoundError:
        raise ResumeError(f"There is no file at {path}.") from None
    except (PyPdfError, ValueError, KeyError, TypeError, AttributeError):
        raise ResumeError(f"{path.name} cannot be read as a PDF.") from None
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ue000-\uf8ff]", " ", text)  # icons and bullets from symbol fonts
    lines = [clean for line in text.splitlines() if (clean := " ".join(line.split()))]
    if len("".join(lines)) < 200:
        raise ResumeError(f"{path.name} has almost no text in it. It may be a scan. Export it as a PDF from the app"
                          " you wrote it in.")
    return Resume(lines, list(dict.fromkeys(links)))


def guess_answers(resume: Resume) -> dict[str, str]:
    """Contact details found with plain code. The user confirms them before they are used."""
    found: dict[str, str] = {}
    for line in resume.lines[:5]:
        words = line.split("|")[0].split()
        if 1 < len(words) <= 5 and all(re.fullmatch(r"[^\W\d_][\w.'\u2019\-]*", word) for word in words):
            found["full_name"] = " ".join(words).title() if line.isupper() else " ".join(words)
            break
    if match := _EMAIL.search(resume.text):
        found["email"] = match[0]
    for match in _PHONE.finditer(resume.text):
        if 10 <= len(re.sub(r"\D", "", match[0])) <= 13:
            found["phone"] = match[0].strip()
            break
    links = [link for link in [*resume.links, *_LINK.findall(resume.text)] if not link.startswith(("mailto:", "tel:"))]
    for key, site in (("linkedin", "linkedin.com/"), ("github", "github.com/")):
        match = next((link.rstrip("/.") for link in links if site in link.lower()), "")
        if key == "github":  # the account, not one of its projects
            match = re.sub(r"(github\.com/[^/?#]+).*", r"\1", match, flags=re.I)
        if match and not match.endswith("-"):  # a hyphen means that the link went on in the next line
            found[key] = match
    return found
