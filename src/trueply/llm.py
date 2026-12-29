"""One client for every OpenAI-compatible LLM, used through LLM.ask().

ask() hides personal details, tries the providers in the order of config.yaml, waits out short
rate limits, checks the JSON that comes back, and remembers every good answer.
"""

from __future__ import annotations

import hashlib
import json
import math
import time
from dataclasses import dataclass
from typing import Any, Callable, Generic, TypeVar

import httpx
from pydantic import BaseModel, ValidationError

from .config import Config, Provider, load_keys
from .privacy import Redactor, Session
from .replies import Problem, classify, error_status, error_text, find_json, wait_seconds
from .store import Store

T = TypeVar("T", bound=BaseModel)

MODES = ["json_schema", "json_object", "text"]
MIN_REPLY_TOKENS = 500
MAX_WAITS_PER_CALL = 5
MAX_SERVER_ERRORS = 2


class PromptTooLong(ValueError):
    """The caller put too much in one prompt. Trim it, nothing was sent."""


@dataclass
class Failure:
    provider: str
    reason: str
    retry_at: float | None = None


class NoProviderWorked(Exception):
    """Every provider failed. The job should be parked and resumed at retry_at, if known."""

    def __init__(self, failures: list[Failure]):
        self.failures = failures
        times = [f.retry_at for f in failures if f.retry_at]
        self.retry_at = min(times) if times else None
        super().__init__("No LLM could do this. " + " ".join(f"{f.provider}: {f.reason}" for f in failures))


class ProviderFailed(Exception):
    def __init__(self, reason: str, *, problem: Problem, pause: float | None = None):
        super().__init__(reason)
        self.problem, self.pause = problem, pause


@dataclass
class Reply(Generic[T]):
    value: T
    provider: str
    model: str
    cached: bool = False
    prompt_tokens: int | None = None


class LLM:
    def __init__(self, config: Config, store: Store, redactor: Redactor, *,
                 keys: Callable[[], dict[str, str]] = load_keys,
                 say: Callable[[str], None] = lambda message: None,
                 sleep: Callable[[float], None] = time.sleep, now: Callable[[], float] = time.time):
        self.config, self.store, self.redactor = config, store, redactor
        self.use_cache = True
        self._keys, self._say, self._sleep, self._now = keys, say, sleep, now
        timeout = httpx.Timeout(config.llm.timeout_seconds, connect=10)
        self._remote = httpx.Client(timeout=timeout)
        self._local = httpx.Client(timeout=timeout, trust_env=False)  # never send localhost through a proxy

    def close(self) -> None:
        self._remote.close()
        self._local.close()

    def ask(self, task: str, system: str, user: str, schema: type[T], *, job_id: str | None = None,
            check: Callable[[T], None] | None = None, max_reply_tokens: int | None = None) -> Reply[T]:
        """Do one small task and return validated data.

        check may raise ValueError with a plain explanation. The model then gets it as feedback,
        exactly like a schema error.
        """
        call = self._prepare(task, system, user, schema, job_id, check, max_reply_tokens)
        for provider in self.config.providers if self.use_cache else ():
            if (found := self._from_cache(provider, call)) is not None:
                return found
        failures = []
        for provider in self.config.providers:
            identity = self._identity(provider)
            if paused := self.store.paused(identity):
                failures.append(Failure(provider.name, paused[1], paused[0]))
                continue
            try:
                return self._ask_provider(provider, call)
            except ProviderFailed as error:
                retry_at = None if error.pause is None else self._now() + error.pause
                if retry_at:
                    self.store.pause(identity, retry_at, str(error))
                failures.append(Failure(provider.name, str(error), retry_at))
                self._say(f"{provider.name}: {error}")
        raise NoProviderWorked(failures)

    def ask_only(self, provider: Provider, task: str, system: str, user: str, schema: type[T], *,
                 check: Callable[[T], None] | None = None, max_reply_tokens: int | None = None,
                 max_tokens: int | None = None) -> Reply[T]:
        """Ask one provider directly, ignoring the cache and earlier pauses. Used by test-llm."""
        call = self._prepare(task, system, user, schema, None, check, max_reply_tokens, max_tokens)
        reply = self._ask_provider(provider, call)
        self.store.resume(self._identity(provider))
        return reply

    # One task

    def _prepare(self, task, system, user, schema, job_id, check, max_reply_tokens, max_tokens=None) -> _Call:
        session = self.redactor.session()
        user = session.redact(user)
        system = session.redact(system)
        if session.used:
            system += f"\nThese stand for private details: {', '.join(session.used)}. Copy them exactly if you need them."
        shape = strict_schema(schema)
        system += "\nReply with one JSON object and nothing else. It must match this JSON schema:\n" + _compact(shape)
        call = _Call(task, [_message("system", system), _message("user", user)], schema, shape, job_id, check,
                     session, max_reply_tokens, max_tokens or self.config.llm.max_tokens_per_call)
        room = call.max_tokens - MIN_REPLY_TOKENS
        if (size := estimate_tokens(call.messages)) > room:
            raise PromptTooLong(f"The prompt for '{task}' is about {size} tokens and must stay under {room}.")
        return call

    def _from_cache(self, provider: Provider, call: _Call[T]) -> Reply[T] | None:
        raw = self.store.cached(_cache_key(provider, call))
        if raw is None:
            return None
        try:
            return Reply(call.read(raw), provider.name, provider.model, cached=True)
        except ValueError:  # the check has become stricter since, so ask again
            return None

    def _ask_provider(self, provider: Provider, call: _Call[T]) -> Reply[T]:
        messages, call.steps_down = call.messages, 0
        for attempt in range(self.config.llm.retries_on_bad_output + 1):
            answer = self._send(provider, call, messages)
            try:
                raw = find_json(answer.text)
                value = call.read(raw)
            except ValueError as error:
                problem = _explain(error)
                if answer.cut:
                    problem += " The reply ran out of room. Think briefly and keep it shorter."
                messages = self._with_feedback(call, "" if answer.cut else answer.text, problem)
                if answer.cut and not answer.text.strip():
                    problem = ("The model spent its whole reply thinking. In config.yaml, set reasoning_effort to"
                               " low or none under params for this provider.")
                self._say(f"{provider.name}: reply {attempt + 1} for '{call.task}' was rejected. {problem}")
                continue
            self.store.cache(_cache_key(provider, call), raw)
            return Reply(value, provider.name, provider.model, prompt_tokens=answer.prompt_tokens)
        raise ProviderFailed(f"no usable reply after {attempt + 1} tries. {problem}", problem=Problem.BAD_JSON)

    def _with_feedback(self, call: _Call, text: str, problem: str) -> list[dict[str, str]]:
        problem = call.session.redact(problem)[:800]
        advice = _message("user", f"That reply was rejected: {problem}\nSend the whole corrected JSON object.")
        if not text.strip():
            return [*call.messages, advice]
        old = _message("assistant", call.session.redact(text))
        room = call.max_tokens - max(MIN_REPLY_TOKENS, estimate_tokens([old]) * 5 // 4)  # the new one needs space too
        with_reply = [*call.messages, old, advice]
        return with_reply if estimate_tokens(with_reply) <= room else [*call.messages, advice]

    # One request, with waiting

    def _send(self, provider: Provider, call: _Call, messages: list[dict[str, str]]) -> _Answer:
        key = self._key(provider)
        identity = self._identity(provider)
        learned = self.store.learned(identity)
        waits = server_errors = 0
        size = estimate_tokens(messages)

        while True:
            mode = provider.json_mode
            if mode == "auto":
                known = MODES.index(learned.get("mode", MODES[0]))
                mode = MODES[min(known + call.steps_down, len(MODES) - 1)]
            limit = min(call.max_tokens - size, call.max_reply_tokens or 10**9)
            body: dict[str, Any] = {**provider.params, "model": provider.model, "messages": messages,
                                    learned.get("token_param", "max_tokens"): max(limit, 1)}
            if mode == "json_schema":
                body["response_format"] = {"type": "json_schema", "json_schema": {
                    "name": call.schema.__name__[:64], "strict": True, "schema": call.shape}}
            elif mode == "json_object":
                body["response_format"] = {"type": "json_object"}

            started = time.monotonic()
            try:
                response = self._http(provider, "POST", "/chat/completions", key, json=body)
            except httpx.RequestError as error:
                self._log(provider, call, None, started, False, type(error).__name__)
                if isinstance(error, httpx.ConnectError) and provider.is_local:
                    raise ProviderFailed(f"nothing is running at {provider.base_url}. Start that app.",
                                         problem=Problem.DOWN) from None
                server_errors += 1
                if isinstance(error, httpx.ReadTimeout) or server_errors > MAX_SERVER_ERRORS:
                    raise ProviderFailed(f"could not be reached ({_plain(error)}).",
                                         problem=Problem.DOWN, pause=60) from None
                self._sleep(2 * server_errors)
                continue

            text = error_text(response)
            if text is None:
                answer = self._read_reply(provider, call, response, started)
                if not answer.text.strip() and not answer.cut:
                    call.steps_down += 1  # some servers answer with nothing when they lack this JSON mode
                return answer

            text = text.replace(key, "[key]") if key else text
            status = error_status(response)
            problem = classify(status, text)
            answered = problem is Problem.BAD_JSON
            self._log(provider, call, status, started, answered, text)
            wait = wait_seconds(response.headers, text, self._now())

            if problem is Problem.BAD_JSON:
                return _Answer(_failed_generation(response), cut="max completion tokens" in text)
            if problem is Problem.WAIT:
                waits += 1
                wait = wait if wait is not None else min(5 * 2**waits, 60)
                if wait > self.config.llm.max_wait_seconds or waits > MAX_WAITS_PER_CALL:
                    raise ProviderFailed(f"rate limited for another {_span(wait)}.", problem=problem, pause=wait)
                self._say(f"{provider.name}: rate limit reached, waiting {_span(wait)} as asked.")
                self._sleep(wait + 0.5)
            elif problem is Problem.QUOTA:
                raise ProviderFailed("today's free quota is used up.", problem=problem, pause=wait or 3600)
            elif problem is Problem.DOWN:
                server_errors += 1
                if server_errors > MAX_SERVER_ERRORS:
                    raise ProviderFailed(f"the server has a problem ({status}: {text[:200]}).",
                                         problem=problem, pause=max(wait or 0, 60))
                self._sleep(min(wait or 2 * server_errors, 30))
            elif problem is Problem.MODE and provider.json_mode == "auto" and mode != MODES[-1]:
                if call.steps_down:
                    call.steps_down += 1
                else:
                    learned["mode"] = MODES[MODES.index(mode) + 1]
                    self.store.learn(identity, learned)
            elif problem is Problem.TOKEN_PARAM and "token_param" not in learned:
                learned["token_param"] = "max_completion_tokens"
                self.store.learn(identity, learned)
            else:
                raise ProviderFailed(self._describe(provider, problem, status, text), problem=problem)

    def _read_reply(self, provider, call, response, started) -> _Answer:
        try:
            body = response.json()
            choice, usage = body["choices"][0], body.get("usage") or {}
            text = (choice.get("message") or {}).get("content") or ""
            if isinstance(text, list):  # some servers split the text into parts
                text = "".join(part.get("text") or "" for part in text)
            text = text.encode("utf-8", "replace").decode()
            cut = choice.get("finish_reason") == "length"
            tokens = [n if isinstance(n := usage.get(key), int) else None for key in ("prompt_tokens", "completion_tokens")]
        except (AttributeError, KeyError, IndexError, TypeError):
            self._log(provider, call, response.status_code, started, True, "unexpected form")
            raise ProviderFailed("its reply had an unexpected form.", problem=Problem.DOWN, pause=60) from None
        self._log(provider, call, response.status_code, started, True, "cut off" if cut else None, *tokens)
        return _Answer(text, cut, tokens[0])

    def _describe(self, provider: Provider, problem: Problem, status: int, text: str) -> str:
        if status == 403:
            return f"access was refused (403). A VPN or office network can cause this. It said: {text[:200]}"
        if problem is Problem.BAD_KEY:
            return f"the key was refused ({status}). Check {provider.key_env or 'key_env'} in .env. {text[:200]}".strip()
        if problem is Problem.NO_MODEL:
            return (f"it has no model called {provider.model}. Check model and base_url in config.yaml."
                    f" It said: {text[:200]}")
        if problem is Problem.TOO_BIG:
            return (f"it cannot take a call of {self.config.llm.max_tokens_per_call} tokens. Raise the model's "
                    f"context window, or lower max_tokens_per_call in config.yaml. It said: {text[:200]}")
        return f"it refused the request ({status}: {text[:300]})."

    # Plumbing

    def models(self, provider: Provider) -> list[str] | None:
        """Model names the server offers, or None if it does not say. Uses no quota."""
        key = self._key(provider)
        response = self._http(provider, "GET", "/models", key, timeout=15)
        if response.status_code in (401, 403):
            text = (error_text(response) or "").replace(key or "\n", "[key]")
            raise ProviderFailed(self._describe(provider, Problem.BAD_KEY, response.status_code, text), problem=Problem.BAD_KEY)
        try:
            body = response.json()
            items = body["data"] if isinstance(body, dict) else body
            return [str(item["id"]) for item in items] if response.is_success else None
        except (ValueError, KeyError, TypeError):
            return None

    def forget_learned(self, provider: Provider) -> None:
        self.store.learn(self._identity(provider), {})

    def _http(self, provider: Provider, method: str, path: str, key: str | None, **options) -> httpx.Response:
        client = self._local if provider.is_local else self._remote
        headers = {"Authorization": f"Bearer {key}"} if key else {}
        return client.request(method, provider.base_url + path, headers=headers, **options)

    def _key(self, provider: Provider) -> str | None:
        if provider.key_env is None:
            return None
        key = self._keys().get(provider.key_env)
        if not key:
            raise ProviderFailed(f"{provider.key_env} is missing. Add it to .env.", problem=Problem.BAD_KEY)
        if not (key.isascii() and key.isprintable()):
            raise ProviderFailed(f"{provider.key_env} in .env has a character that no key has, such as a curly quote."
                                 " Paste it again.", problem=Problem.BAD_KEY)
        return key

    def _identity(self, provider: Provider) -> str:
        key = self._keys().get(provider.key_env, "") if provider.key_env else ""
        return _hash([provider.base_url, provider.model, key])

    def _log(self, provider, call, status, started, answered, note, prompt_tokens=None, reply_tokens=None) -> None:
        self.store.log_call(job_id=call.job_id, task=call.task, provider=provider.name, model=provider.model,
                            answered=answered, http_status=status, prompt_tokens=prompt_tokens,
                            reply_tokens=reply_tokens, seconds=time.monotonic() - started, note=note and note[:300])


@dataclass
class _Answer:
    text: str
    cut: bool = False
    prompt_tokens: int | None = None


@dataclass
class _Call(Generic[T]):
    task: str
    messages: list[dict[str, str]]
    schema: type[T]
    shape: dict[str, Any]
    job_id: str | None
    check: Callable[[T], None] | None
    session: Session
    max_reply_tokens: int | None
    max_tokens: int  # prompt and reply together
    steps_down: int = 0  # simpler JSON modes to use for this task only

    def read(self, raw: Any) -> T:
        value = self.schema.model_validate(self.session.restore(raw))
        if self.check:
            self.check(value)
        return value


def strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """The model's JSON schema, cut down to what strict modes accept. Pydantic still checks the rest."""
    keep = {"type", "properties", "required", "items", "enum", "const", "anyOf", "$ref", "$defs", "description",
            "additionalProperties"}

    def tidy(node: Any) -> Any:
        if not isinstance(node, dict):
            return node
        out = {k: v for k, v in node.items() if k in keep}
        for name in ("properties", "$defs"):
            if name in out:
                out[name] = {k: tidy(v) for k, v in out[name].items()}
        if "items" in out:
            out["items"] = tidy(out["items"])
        if "anyOf" in out:
            out["anyOf"] = [tidy(option) for option in out["anyOf"]]
        if "properties" in out:
            out["required"] = list(out["properties"])
            out["additionalProperties"] = False
        elif out.get("type") == "object":
            raise TypeError(f"{model.__name__} has an open-ended dict, which strict JSON modes do not allow.")
        return out

    return tidy(model.model_json_schema())


def estimate_tokens(messages: list[dict[str, str]]) -> int:
    """A slightly high guess that needs no tokenizer. English is about 4 bytes per token."""
    return sum(math.ceil(len(m["content"].encode()) / 3.5) + 6 for m in messages)


def _explain(error: ValueError) -> str:
    if isinstance(error, ValidationError):
        found = [f"{'.'.join(map(str, e['loc'])) or 'the object'}: {e['msg']}" for e in error.errors()[:6]]
        return "; ".join(found) + "."
    return str(error)


def _failed_generation(response: httpx.Response) -> str:
    try:
        return str(response.json()["error"].get("failed_generation") or "")
    except (ValueError, KeyError, TypeError, AttributeError):
        return ""


def _cache_key(provider: Provider, call: _Call) -> str:
    return _hash([provider.base_url, provider.model, provider.params, call.messages, call.shape])


def _hash(value: Any) -> str:
    return hashlib.sha256(_compact(value).encode()).hexdigest()


def _compact(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=False)


def _message(role: str, content: str) -> dict[str, str]:
    return {"role": role, "content": content}


def _plain(error: httpx.RequestError) -> str:
    return "it took too long to answer" if isinstance(error, httpx.TimeoutException) else "the connection failed"


def _span(seconds: float) -> str:
    seconds = math.ceil(seconds)
    if seconds < 120:
        return f"{seconds} seconds"
    return f"{round(seconds / 60)} minutes" if seconds < 7200 else f"{round(seconds / 3600)} hours"
