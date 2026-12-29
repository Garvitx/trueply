"""Plain-code checks that text says nothing its sources do not."""

from __future__ import annotations

import re
import unicodedata

_NUMBER = re.compile(r"\d+(?:[.,]\d+)*")
_WORD = re.compile(r"[^\W_][\w+#]*(?:[.'\u2019&/\-][\w+#]+)*[+#]*")
_COMMON = set("""i i'm i've i'd i'll my me the a an and or but so if when while after before since as at in on for to of by with from
into over under about this that these those it its they their we our you your he she who which what why how there here also then
one two three four five six seven eight nine ten january february march april may june july august september october november
december jan feb mar apr jun jul aug sep sept oct nov dec monday tuesday wednesday thursday friday saturday sunday english
dear hi hello thanks thank regards sincerely best kind yes no hiring team manager""".split())
_SPELLED = re.compile(r"\b(?:eleven|twelve|thirteen|fourteen|fifteen|sixteen|seventeen|eighteen|nineteen|twenty|thirty|forty|fifty|sixty|seventy|"
                      r"eighty|ninety|hundred|thousand|million|billion|dozen)s?\b", re.I)
_SMALL = {word: str(n) for n, word in enumerate("two three four five six seven eight nine ten".split(), 2)}
CLICHES = re.compile(r"\b(?:passionate about|thrilled|excited to apply|i am writing to|perfect fit|dream (?:job|company)|fast-paced|"
                     r"hit the ground running|team player|think outside the box|go-getter|proven track record|leverag\w+|synerg\w+|"
                     r"cutting[- ]edge|results[- ]driven|detail[- ]oriented|self[- ]starter|spearhead\w*|seamless\w*|delve\w*|testament to|"
                     r"i believe i would be|esteemed|mindset|impact-driven|demonstrating|showcasing|aligns? with|showing (?:that )?i)\b|\u2014", re.I)


def without_long_dashes(text: str) -> str:
    text = re.sub(r"(?<=\d)\s*\u2014\s*(?=\d)", "-", text)
    return re.sub(r"\s*\u2014\s*", ", ", text)


def numbers(text: str) -> set[str]:
    """Every number in the text, written one way: 1,200 and 1200 are the same."""
    return {re.sub(r",(?=\d{2,3}(?:\D|$))", "", n) for n in _NUMBER.findall(text)}


def new_numbers(text: str, source: str) -> list[str]:
    """Numbers in the text that the source does not contain."""
    return sorted(numbers(text) - numbers(source))


def mentions(text: str, term: str) -> bool:
    pattern = r"[\s\-]+".join(map(re.escape, re.split(r"[\s\-]+", term.strip())))  # full-stack is full stack
    return re.search(rf"(?<!\w){pattern}(?!\w)", text, re.IGNORECASE) is not None


def _plain(word: str) -> str:
    word = "".join(c for c in unicodedata.normalize("NFD", word) if not unicodedata.combining(c)).casefold().replace("\u2019", "'")
    return re.sub(r"'s$|'$", "", word)


def _known(text: str) -> set[str]:
    words = {_plain(word) for word in _WORD.findall(text)}
    return words | {part for word in words for part in re.split(r"[.&/\-]", word) if part}


def new_names(text: str, source: str) -> list[str]:
    """Names of companies, products, places and skills in the text that the source does not contain."""
    known, found = _known(source), []
    for match in _WORD.finditer(text):
        word = match[0]
        starts_sentence = re.search(r"(?:^|[.!?:;\n\"\u201c(]\s*)$", text[: match.start()]) is not None
        technical = re.search(r"[+#]|\w\.\w|[a-z][A-Z]|^[A-Z]{2,}|\d", word) is not None and not word.isdigit()
        if not (technical or (word[0].isupper() and not starts_sentence)):
            continue
        plain = _plain(word)
        if plain in _COMMON or plain in known or plain.rstrip("s") in known or re.fullmatch(r"[\d.,]+[a-z%+]{0,2}", plain):
            continue
        if all(part in known or part in _COMMON for part in re.split(r"[.&/\-]", plain)):
            continue
        found.append(word)
    return list(dict.fromkeys(found))


def problems(text: str, source: str, *, wanted: list[str] = (), known: str = "") -> list[str]:
    """What is wrong with a sentence, in plain words. wanted: skills the job asks for. known: everything the person can claim."""
    found = [f"{n} is not in its source" for n in new_numbers(text, source)]
    found += [f"'{word}' is not in its source" for word, digit in _SMALL.items() if mentions(text, word) and not mentions(source, word) and digit not in numbers(source)]
    found += [f"'{word}' must be written as digits" for word in dict.fromkeys(_SPELLED.findall(text)) if not mentions(source, word)]
    found += [f"'{name}' is not in its source" for name in new_names(text, source)]
    found += [f"'{term}' is something the job asks for, but no fact says you have it" for term in wanted
              if mentions(text, term) and not mentions(known, term)]
    if match := CLICHES.search(text):
        found.append(f"'{match[0]}' is a cliche" if match[0] != "\u2014" else "it uses a long dash")
    if "[[" in text or re.search(r"\[(?:your|company|name|role)\b", text, re.I):
        found.append("it has an unfilled placeholder")
    return list(dict.fromkeys(found))
