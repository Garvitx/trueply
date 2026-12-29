"""Reads what servers send back: errors, wait times, and JSON inside model output.

Providers call themselves OpenAI-compatible but word their errors differently, so everything
here works from the status code and the text, never from the provider's name.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from enum import Enum
from typing import Any, Mapping

import httpx


class Problem(Enum):
    WAIT = "rate limit"
    QUOTA = "daily quota used up"
    TOO_BIG = "too big"
    BAD_KEY = "key refused"
    NO_MODEL = "model not found"
    BAD_JSON = "bad JSON"
    MODE = "JSON mode refused"
    TOKEN_PARAM = "token setting refused"
    DOWN = "server trouble"
    OTHER = "refused"


# "Daily" has to be read from the text: the status, code and wait time look the same as for a
# per-minute limit, and a daily limit that refills bit by bit can still ask for a short wait.
_DAILY = re.compile(r"per[\s_-]?(?:day|month)|\((?:TPD|RPD)\)|\bdaily\b|_daily\b|duration_s: ?86400|limit: ?0(?![\d.])"
                    r'|"type": ?"insufficient_quota', re.I)
_CONTEXT = re.compile(r"context (?:size|length|window)|exceed_context|prompt is too long|maximum context|too many (?:input )?tokens", re.I)
_MODE = re.compile(r"response_format|json_schema|json_object|json schema|json mode|structured output", re.I)
_TOKENS = re.compile(r"max_tokens.{0,80}(?:not supported|unsupported|deprecated|max_completion_tokens)|unsupported.{0,40}max_tokens", re.I | re.S)
_NO_MODEL = re.compile(r"model_not_found|model_decommissioned|model .{0,120}(?:not found|does not exist|decommissioned|not a valid)|not a valid model", re.I | re.S)
_AGAIN_IN = re.compile(r"(?:try again|retry|reset\w*) (?:in|after) ((?:[\d.]+ ?(?:ms|h|m|s)(?:[a-z]*) ?)+)", re.I)
_PIECE = re.compile(r"([\d.]+) ?(ms|h|m|s)", re.I)
_SECONDS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600}


def error_text(response: httpx.Response) -> str | None:
    """The error in a response, as text, or None if it is a normal reply."""
    try:
        body = response.json()
    except ValueError:
        body = None
    if isinstance(body, list) and body:  # Google wraps its error in a list
        body = body[0]
    if response.is_success:
        if not isinstance(body, dict):
            return "the reply was not JSON"
        choices = body.get("choices")
        inner = choices[0].get("error") if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None
        found = body.get("error") or inner
        if not found:
            return None if choices else "the reply had no answer in it"
        return _flatten(found)
    if isinstance(body, dict):
        return _flatten(body.get("error") or body)
    return re.sub(r"<[^>]+>|\s+", " ", response.text).strip()[:500] or response.reason_phrase


def _flatten(error: Any) -> str:
    if isinstance(error, str):
        return error
    if not isinstance(error, dict):
        return str(error)
    message = str(error.get("message") or error.get("title") or error.get("detail") or "")
    rest = {k: v for k, v in error.items() if k not in ("message", "title", "failed_generation") and v is not None}
    return f"{message} {json.dumps(rest, ensure_ascii=False)}".strip() if rest else message


def error_status(response: httpx.Response) -> int:
    """The real status. Some servers send an error inside a 200 reply."""
    if not response.is_success:
        return response.status_code
    try:
        body = response.json()
        error = body.get("error") or body["choices"][0]["error"]
        return int(error["code"])
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        return 429 if re.search(r"rate.?limit", response.text, re.I) else 502


def classify(status: int, text: str) -> Problem:
    if status == 413:
        return Problem.TOO_BIG
    if status == 402:
        return Problem.QUOTA
    if status == 429:
        return Problem.QUOTA if _DAILY.search(text) else Problem.WAIT
    if status in (401, 403):
        return Problem.BAD_KEY
    if status == 404 or _NO_MODEL.search(text):
        return Problem.NO_MODEL
    if status in (408, 409, 425, 498) or status >= 500:
        return Problem.DOWN
    if re.search(r"json_validate_failed|failed to (?:generate|validate) JSON|does not match the expected schema", text, re.I):
        return Problem.BAD_JSON
    if _CONTEXT.search(text):
        return Problem.TOO_BIG
    if _MODE.search(text):
        return Problem.MODE
    if _TOKENS.search(text):
        return Problem.TOKEN_PARAM
    return Problem.OTHER


def wait_seconds(headers: Mapping[str, str], text: str, now: float) -> float | None:
    """How long the server asks us to wait, or None if it does not say."""
    if (ms := _number(headers.get("retry-after-ms"))) is not None:
        return max(0.0, ms / 1000)
    if (after := headers.get("retry-after")) is not None:
        if (seconds := _number(after)) is not None:
            return max(0.0, seconds)
        try:
            return max(0.0, parsedate_to_datetime(after).timestamp() - now)
        except (ValueError, TypeError):
            pass
    if match := re.search(r'"retryDelay": ?"([\d.]+)s"', text):
        return float(match[1])
    if match := _AGAIN_IN.search(text):
        return _duration(match[1])
    waits = []
    for name, value in headers.items():
        name = name.lower()
        if name.startswith("x-ratelimit-reset"):
            left = _number(headers.get(name.replace("reset", "remaining", 1)))
            seconds = _reset(value, now)
            if left == 0 and seconds is not None:
                waits.append(seconds)
    return max(waits) if waits else None


def _reset(value: str, now: float) -> float | None:
    """A reset header can be seconds, a duration, a clock time in s or ms, or an ISO time."""
    number = _number(value)
    if number is not None:
        at = number / 1000 if number > 1e11 else number
        return max(0.0, at - now) if at > 1e9 else max(0.0, number)
    if _PIECE.fullmatch(value.strip()) or re.fullmatch(r"(?:[\d.]+(?:ms|h|m|s))+", value.strip()):
        return _duration(value)
    try:
        at = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        return max(0.0, (at if at.tzinfo else at.replace(tzinfo=timezone.utc)).timestamp() - now)
    except ValueError:
        return None


def _duration(text: str) -> float | None:
    pieces = _PIECE.findall(text)
    try:
        return sum(float(n) * _SECONDS[unit.lower()] for n, unit in pieces) if pieces else None
    except ValueError:
        return None


def _number(value: str | None) -> float | None:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return number if number == number and abs(number) != float("inf") else None


def find_json(text: str) -> Any:
    """The JSON object in a model's reply. Copes with thinking text, code fences and chatter."""
    # The opening tag can be missing, and a cut-off reply can lack the closing one.
    text = re.sub(r"^.*</think(?:ing)?>|<think(?:ing)?>.*", "", text, flags=re.S | re.I).strip()
    if not text:
        raise ValueError("The reply was empty.")
    # Start at the first real object. If that one is broken, an object inside it is not the answer.
    start = re.search(r"\{\s*[\"}]", text)
    if not start:
        raise ValueError("The reply had no JSON object in it.")
    try:
        return json.JSONDecoder().raw_decode(text, start.start())[0]
    except (ValueError, RecursionError) as error:
        raise ValueError(f"The reply was not valid JSON: {error}") from None
