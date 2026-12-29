"""Reads any web form as a list of plain fields, fills them, and reads them back.

This is ordinary code with no LLM. It works from labels and roles, the way a screen reader does.
"""

from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any, Literal

from playwright.sync_api import Error as BrowserError
from playwright.sync_api import Frame, Locator, Page
from pydantic import BaseModel, Field as Default

Kind = Literal["text", "longtext", "number", "date", "select", "combobox", "radio", "checkboxes", "checkbox", "buttons", "file"]

READ = r"""
() => {
  const text = e => (e?.innerText || e?.textContent || '').replace(/\s+/g, ' ').trim();
  const shown = e => { const r = e.getBoundingClientRect(), s = getComputedStyle(e);
    return r.width > 1 && r.height > 1 && s.visibility !== 'hidden' && s.display !== 'none'; };
  const byIds = ids => (ids || '').split(/\s+/).map(i => text(document.getElementById(i))).filter(Boolean).join(' ');
  const own = e => (e.labels?.length ? [...e.labels].map(l => (l.innerText || '').split('\n').map(s => s.trim()).filter(Boolean)[0] || text(l)).join(' ') : '')
    || byIds(e.getAttribute('aria-labelledby')) || e.getAttribute('aria-label') || '';
  const controls = 'input:not([type=hidden]),textarea,select,button,[role=combobox],[role=option],[role=listbox],script,style';
  const around = first => {           // the nearest text above or beside a control that is not part of the control
    for (let box = first.parentElement, i = 0; box && i < 7 && box.tagName !== 'FORM' && box !== document.body; box = box.parentElement, i++) {
      const walk = document.createTreeWalker(box, NodeFilter.SHOW_TEXT); const parts = []; let last = null;
      while (walk.nextNode()) { const n = walk.currentNode;
        if (first.compareDocumentPosition(n) & Node.DOCUMENT_POSITION_FOLLOWING) break;
        if (n.parentElement.closest(controls) || !shown(n.parentElement)) continue;
        let block = n.parentElement; while (block !== box && /^inline/.test(getComputedStyle(block).display)) block = block.parentElement;
        if (block === last) parts[parts.length - 1] += ' ' + n.textContent; else parts.push(n.textContent); last = block; }
      let found = '';                 // the last paragraph is the question, what stands above it is not
      while (parts.length && found.replace(/[*✱\s]/g, '').length < 3) found = (parts.pop() + ' ' + found).replace(/\s+/g, ' ').trim();
      if (found.replace(/[*✱]/g, '').trim()) return found.slice(-400);
    } return ''; };
  let n = window.__trueply || 0;
  const pick = e => { if (e.id && document.querySelectorAll(`[id="${CSS.escape(e.id)}"]`).length === 1) return `[id="${CSS.escape(e.id)}"]`;
    if (!e.dataset.trueply) { e.dataset.trueply = ++n; window.__trueply = n; } return `[data-trueply="${e.dataset.trueply}"]`; };
  const out = [], done = new Set();
  const add = (first, f) => { const raw = f.label || ''; const star = /[*✱]|\(required\)/i.test(raw);
    f.label = raw.replace(/[*✱]|\(required\)/gi, '').replace(/\s+/g, ' ').trim();
    f.required = !!(f.required || star); f.limit = first.maxLength > 0 && first.maxLength < 100000 ? first.maxLength : null;
    f.name = first.name || first.id || ''; f.error = '';
    const err = byIds(first.getAttribute('aria-errormessage')) || (first.getAttribute('aria-invalid') === 'true' ? byIds(first.getAttribute('aria-describedby')) || 'This value is not accepted.' : '');
    f.error = err; out.push(f); };
  const required = e => e.required || e.getAttribute('aria-required') === 'true' || e.closest('[aria-required=true]') !== null;
  const group = e => e.closest('fieldset,[role=radiogroup],[role=group]');
  const title = (g, first) => (g && (text(g.querySelector('legend')) || byIds(g.getAttribute('aria-labelledby')) || g.getAttribute('aria-label')
      || [...g.querySelectorAll('label')].filter(l => !l.control || !['radio', 'checkbox'].includes(l.control.type)).map(text)[0])) || around(first);

  for (const e of document.querySelectorAll('input,textarea,select,[role=combobox],[role=group]')) {
    if (done.has(e) || e.disabled || e.closest('[aria-hidden=true]')) continue;
    const type = (e.type || '').toLowerCase(), role = e.getAttribute('role');
    if (role === 'group') { const buttons = [...e.querySelectorAll('button[aria-pressed]')];
      if (buttons.length > 1 && shown(e)) { e.querySelectorAll('input').forEach(i => done.add(i));
        const holder = e.parentElement; add(buttons[0], { kind: 'buttons', label: around(buttons[0]), selector: pick(e), required: required(e) || /_required/.test(holder?.innerHTML || ''),
          options: buttons.map(b => ({ text: text(b), selector: pick(b), on: b.getAttribute('aria-pressed') === 'true' })) }); }
      continue; }
    if (['hidden', 'submit', 'button', 'image', 'reset', 'password', 'search'].includes(type)) continue;
    if (type === 'radio' || type === 'checkbox') {
      const seen = shown(e) || (e.labels && [...e.labels].some(shown)); if (!seen) continue;
      const g = group(e); let all = type === 'radio' && e.name ? [...document.querySelectorAll('input[type=radio]')].filter(o => o.name === e.name)
        : g ? [...g.querySelectorAll(`input[type=${type}]`)] : e.name ? [...document.querySelectorAll('input[type=checkbox]')].filter(o => o.name === e.name) : [e];
      if (!all.includes(e)) all = [e]; all.forEach(o => done.add(o));
      if (type === 'checkbox' && all.length === 1) { add(e, { kind: 'checkbox', label: own(e) || around(e), selector: pick(e), required: required(e), value: e.checked ? 'yes' : '' }); continue; }
      add(e, { kind: type === 'radio' ? 'radio' : 'checkboxes', label: title(group(e), all[0]), selector: pick(all[0]), required: all.some(required),
        options: all.map(o => ({ text: own(o) || text(o.parentElement) || o.value, selector: pick(o), on: o.checked })) }); continue; }
    if (type === 'file') { const box = text(e.parentElement?.parentElement?.parentElement); if (/autofill/i.test(around(e) + box.slice(0, 80))) continue;
      const g = group(e); add(e, { kind: 'file', label: (g && (byIds(g.getAttribute('aria-labelledby')) || text(g.querySelector('legend')))) || (/^(attach|upload|choose|browse)/i.test(own(e)) ? '' : own(e)) || around(e) || own(e),
        selector: pick(e), required: required(e) || (g && /[*✱]/.test(byIds(g.getAttribute('aria-labelledby')))), value: e.files?.[0]?.name || '' }); continue; }
    if (!shown(e) || e.tabIndex < 0 || e.readOnly && role !== 'combobox') continue;
    const label = own(e) || around(e) || e.placeholder || '';
    if (e.tagName === 'SELECT') { add(e, { kind: 'select', label: e.labels?.length ? label : around(e) || label, selector: pick(e), required: required(e), value: e.value ? text(e.selectedOptions[0]) : '',
        options: [...e.options].filter(o => o.value && !o.disabled).map(o => ({ text: text(o) })) }); continue; }
    const placeholderOnly = /^(type|enter|select|your)\b/i.test(label) && around(e);
    const kind = role === 'combobox' || e.getAttribute('aria-autocomplete') === 'list' ? 'combobox' : e.tagName === 'TEXTAREA' ? 'longtext' : type === 'number' ? 'number' : type === 'date' ? 'date' : 'text';
    add(e, { kind, label: placeholderOnly || label, selector: pick(e), required: required(e), value: kind === 'combobox' ? '' : e.value, hint: [type, e.autocomplete, e.placeholder].join(' ') });
  }
  return out;
}
"""


class Option(BaseModel):
    text: str
    selector: str = ""
    on: bool = False


class Field(BaseModel):
    kind: Kind
    label: str
    selector: str
    required: bool = False
    options: list[Option] = Default(default_factory=list)
    limit: int | None = None
    name: str = ""
    value: str = ""
    hint: str = ""
    error: str = ""

    @property
    def key(self) -> str:
        """The same field gets the same key when the page is loaded again."""
        return re.sub(r"[\W_]+", " ", self.label or self.name).strip().casefold()[:200] + "|" + self.kind

    @property
    def choices(self) -> list[str]:
        return [option.text for option in self.options]


class FillError(Exception):
    """A field did not take its value. The message is written for the user."""


class NoOption(FillError):
    """None of the options is the answer from the profile, so the person has to choose."""


Where = Page | Frame


def read_form(page: Where) -> list[Field]:
    fields = [Field.model_validate({k: v for k, v in raw.items() if v is not None}) for raw in page.evaluate(READ)]
    seen: dict[str, int] = {}
    for field in fields:  # two fields can carry the same label
        seen[field.key] = seen.get(field.key, 0) + 1
        if seen[field.key] > 1:
            field.label = f"{field.label} ({seen[field.key]})"
    return [field for field in fields if field.label or field.required]


def read_choices(page: Where, field: Field, most: int = 400) -> list[str]:
    """Open a drop-down that only shows its options when it is open."""
    box = page.locator(field.selector).first
    try:
        box.click(timeout=3000)
        page.wait_for_timeout(250)
        return [" ".join(text.split()) for text in _open_options(page, box).all_inner_texts()[:most]]
    except BrowserError:
        return []
    finally:
        _close(box)


def _open_options(page: Where, box: Locator) -> Locator:
    listed = box.get_attribute("aria-controls") or box.get_attribute("aria-owns")
    if listed and page.locator(f'[id="{listed}"] [role=option]').count():
        return page.locator(f'[id="{listed}"] [role=option]:visible')
    return page.locator("[role=option]:visible")


def _close(box: Locator) -> None:
    try:
        box.press("Escape", timeout=1000)
        box.blur(timeout=1000)
    except BrowserError:
        pass


# Choosing among options

_DECLINE = re.compile(r"\b(?:decline|prefer not|rather not|not (?:wish|want)|do(?:n't| not) (?:wish|want)|choose not|not to (?:say|answer|disclose))\b", re.I)
_YES = re.compile(r"^(?:yes|i agree|i consent|i accept|true)\b", re.I)
_NO = re.compile(r"^(?:no|false)\b(?!t)", re.I)


def norm(text: str) -> str:
    return re.sub(r"[\W_]+", " ", text.replace("\u2019", "'").replace("'", "")).strip().casefold()


_CHANGES = re.compile(r"\b(?:not|never|non|no|except|less|fewer|under|below|within|up to|more|over|above|than|at least|without)\b|[<>]", re.I)


def _option(text: str) -> str:
    """Like norm, but keeps the marks that make C, C++ and C# or 5 and 5+ different things."""
    return " ".join(re.sub(r"[^\w+#<>]+", " ", text.replace("\u2019", "'").replace("'", "").replace("_", " ")).split()).casefold()


def pick_option(options: list[str], wanted: str) -> int | None:
    """The option that means the wanted answer, or None. Never the nearest guess."""
    goal = _option(wanted)
    if not goal:
        return None
    exact = [i for i, option in enumerate(options) if option.strip().casefold() == wanted.strip().casefold()]
    if exact:
        return exact[0]
    if _DECLINE.search(wanted):
        return next((i for i, option in enumerate(options) if _DECLINE.search(option)), None)
    texts = [_option(option) for option in options]
    if goal in texts:
        return texts.index(goal)
    if goal in ("yes", "no"):
        matching = [i for i, option in enumerate(options) if (_YES if goal == "yes" else _NO).search(option.strip())]
        return matching[0] if len(matching) == 1 else None

    def rest(text: str, part: str) -> str:
        return f" {text} ".replace(f" {part} ", " ", 1).strip()

    inside = [i for i, text in enumerate(texts) if f" {goal} " in f" {text} " and not _CHANGES.search(rest(text, goal))]
    bare = [i for i in inside if not re.search(r"[^\W\d_]", rest(texts[i], goal))]  # India +91 is still India
    if len(bare) == 1 or len(inside) == 1:
        return bare[0] if len(bare) == 1 else inside[0]
    if inside:
        return None  # several could be meant
    covering = [i for i, text in enumerate(texts) if len(text) > 3 and f" {text} " in f" {goal} " and not _CHANGES.search(rest(goal, text))]
    return covering[0] if len(covering) == 1 else None


_CODES = {"india": "ind|in", "united states": "usa|us|united states of america", "united kingdom": "gbr|gb|uk|england", "canada": "can|ca", "germany": "deu|de",
          "ireland": "irl|ie", "france": "fra|fr", "netherlands": "nld|nl", "singapore": "sgp|sg", "australia": "aus|au", "united arab emirates": "are|ae|uae"}


def pick_place(options: list[str], place: str) -> int | None:
    """For lists of places: the right city in the right country. Hyderabad is in India and in Pakistan."""
    city, _, country = (part.strip() for part in place.rpartition(",")) if "," in place else (place, "", "")
    city = city.split(",")[0].strip()
    if not country:
        return pick_option(options, place)
    ends = re.compile(rf"(?:^|[\s,(])(?:{re.escape(country)}|{_CODES.get(country.casefold(), re.escape(country))})\W*$", re.I)
    found = [i for i, option in enumerate(options) if norm(option.split(",")[0]) == norm(city) and ends.search(option)]
    return found[0] if found else None


# Filling and reading back

def fill(page: Where, field: Field, value: Any, slow: float = 0) -> None:
    box = page.locator(field.selector).first
    try:
        if field.kind == "file":
            box.set_input_files(str(value), timeout=10000)
            page.wait_for_timeout(600)
        elif field.kind == "select":
            index = pick_option(field.choices, str(value))
            if index is None:
                raise NoOption(f"'{field.label}' has no option for '{value}'. It offers: {', '.join(field.choices[:8])}.")
            box.select_option(label=field.options[index].text, timeout=5000)
        elif field.kind in ("radio", "checkboxes", "buttons"):
            for wanted in value if isinstance(value, list) else [value]:
                index = pick_option(field.choices, str(wanted))
                if index is None:
                    raise NoOption(f"'{field.label}' has no option for '{wanted}'. It offers: {', '.join(field.choices[:8])}.")
                _press(page, field.options[index].selector, toggle=field.kind != "buttons")
        elif field.kind == "checkbox":
            if str(value) == "yes" and not box.is_checked():
                _press(page, field.selector, toggle=True)
        elif field.kind == "combobox":
            _fill_combobox(page, box, field, str(value))
        else:
            box.fill(str(value), timeout=5000)
            if slow:
                time.sleep(slow)
            box.blur(timeout=2000)
    except BrowserError as error:
        raise FillError(f"'{field.label}' could not be filled in. {str(error).splitlines()[0][:150]}") from None


def _press(page: Where, selector: str, toggle: bool) -> None:
    target = page.locator(selector).first
    if not toggle:
        target.click(timeout=5000)
        return
    try:
        target.check(timeout=1500)
    except BrowserError:  # the real box is hidden behind a styled label
        target.evaluate("e => (e.labels && e.labels[0] ? e.labels[0] : e).click()")


def is_place(field: Field) -> bool:
    return re.search(r"location|city|address|where", field.label, re.I) is not None


def _fill_combobox(page: Where, box: Locator, field: Field, value: str) -> None:
    pick = pick_place if is_place(field) else pick_option
    box.click(timeout=5000)
    page.wait_for_timeout(200)
    options = _open_options(page, box)
    index = pick(options.all_inner_texts(), value) if options.count() else None
    texts: list[str] = []
    if index is None:
        box.fill(value.split(",")[0], timeout=5000)
        for _ in range(12):  # many lists are loaded while you type
            page.wait_for_timeout(250)
            texts = _open_options(page, box).all_inner_texts()
            index = pick(texts, value)
            if index is not None:
                break
    if index is not None:
        chosen = _open_options(page, box).nth(index)
        field.value = " ".join(chosen.inner_text().split())  # read_back may only see a part of it
        chosen.click(timeout=5000)
        return
    field.options = [Option(text=" ".join(text.split())) for text in texts[:50]] or field.options
    _close(box)
    if texts or box.get_attribute("role") == "combobox" and not is_place(field):
        raise NoOption(f"'{field.label}' has no option for '{value}'.")


def read_back(page: Where, field: Field) -> str | list[str]:
    box = page.locator(field.selector).first
    if field.kind == "file":
        name = box.evaluate("e => e.files && e.files[0] ? e.files[0].name : ''") if box.count() else ""
        return name or page.locator("body").inner_text()
    if field.kind == "select":
        return box.evaluate("e => e.value ? e.selectedOptions[0].textContent.trim() : ''")
    if field.kind in ("radio", "checkboxes", "buttons"):
        on = "e => e.checked === true || e.getAttribute('aria-pressed') === 'true' || e.getAttribute('aria-checked') === 'true'"
        return [option.text for option in field.options if page.locator(option.selector).first.evaluate(on)]
    if field.kind == "checkbox":
        return "yes" if box.is_checked() else ""
    if field.kind == "combobox":
        return box.evaluate("""e => { if (e.value) return e.value;
            for (let b = e.parentElement, i = 0; b && i < 5; b = b.parentElement, i++) { const t = (b.innerText || '').trim(); if (t) return t; } return ''; }""")
    return box.input_value()


def matches(field: Field, intended: Any, found: str | list[str]) -> bool:
    """Whether the form now holds what we meant, allowing for the site's own formatting."""
    if field.kind == "file":
        return Path(str(intended)).name in found
    if field.kind in ("radio", "checkboxes", "buttons"):
        wanted = {field.choices[i] for v in (intended if isinstance(intended, list) else [intended])
                  if (i := pick_option(field.choices, str(v))) is not None}
        return bool(wanted) and wanted == set(found)
    if field.kind == "checkbox":
        return found == str(intended)
    text = str(found)
    if field.kind == "select":
        return pick_option([text], str(intended)) == 0 if text else False
    if field.kind == "combobox":
        shown, meant = norm(text), norm(str(intended))
        chosen = field.value or next((c for c in field.choices if norm(c) == meant), "")
        if shown and shown != meant and f" {shown} " in f" {norm(chosen)} " and pick_option([chosen], str(intended)) == 0:
            # Some lists show only a part, such as +91 for India +91. Then no other option may show the same.
            return sum(f" {shown} " in f" {norm(choice)} " for choice in field.choices) <= 1
        return (pick_place if is_place(field) else pick_option)([text], str(intended)) == 0 or shown == meant
    if norm(text) == norm(str(intended)):
        return True
    if is_place(field) and "," in str(intended) and pick_place([text], str(intended)) == 0:
        return True  # New Delhi, India and New Delhi, Delhi, IND
    digits, meant = re.sub(r"\D", "", text), re.sub(r"\D", "", str(intended))
    looks_like_phone = re.fullmatch(r"[+\d\s().\-]{7,}", str(intended)) is not None
    return looks_like_phone and len(digits) >= 7 and (digits.endswith(meant[-10:]) or meant.endswith(digits))


def visible_errors(page: Where) -> list[str]:
    """Error messages the site shows after a click."""
    texts = page.evaluate(r"""() => { const shown = e => { const r = e.getBoundingClientRect(); return r.width > 1 && r.height > 1; };
      return [...document.querySelectorAll('[role=alert],[aria-invalid=true],.error,.errors,.error-message,.field-error,.invalid-feedback,[class*="error" i]')]
        .filter(shown).map(e => e.matches('input,select,textarea') ? (e.validationMessage || '') : e.innerText.replace(/\s+/g, ' ').trim())
        .filter(t => t && t.length < 300); }""")
    return list(dict.fromkeys(texts))
