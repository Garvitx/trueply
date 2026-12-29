"""Checks each configured LLM on its own. The CLI and web app both show these reports."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Callable

import httpx
from pydantic import BaseModel, Field

from .checks import mentions, new_numbers
from .config import Config, Provider, load_keys
from .llm import LLM, MIN_REPLY_TOKENS, ProviderFailed
from .privacy import Redactor
from .replies import Problem
from .store import Store


@dataclass
class Check:
    name: str
    passed: bool
    detail: str
    seconds: float


@dataclass
class Report:
    provider: Provider
    checks: list[Check] = field(default_factory=list)

    @property
    def passed(self) -> bool:
        return bool(self.checks) and all(check.passed for check in self.checks)


# A made-up person and job. The contact line proves that the privacy filter works too.
PERSON = Redactor(name="Asha Rao", emails=["asha.rao@example.com"], phones=["+91 98765 43210"])
FACTS = {
    "F1": "Support Engineer at Brightwell Software since March 2021",
    "F2": "Answers about 40 customer tickets a week by email and chat",
    "F3": "Wrote 25 help articles, which cut repeat questions by 18%",
    "F4": "Built a Python script that sorts new tickets by topic",
    "F5": "Uses Python, SQL and Zendesk",
}
JOB = ("Customer Support Engineer at Northwind. Must have: Python, SQL, clear writing. "
       "Nice to have: Kubernetes, Salesforce.")
NOT_IN_FACTS = ["Kubernetes", "Salesforce"]


class Sum(BaseModel):
    total: int = Field(description="17 plus 25")
    word: str = Field(description="the word ready")


class Bullet(BaseModel):
    fact_id: str = Field(description="ID of the one fact this bullet is based on")
    text: str = Field(description="the fact, reworded for this job in one sentence")


class Tailored(BaseModel):
    bullets: list[Bullet] = Field(description="exactly 3 resume bullets")


class Code(BaseModel):
    code: str = Field(description="the reference code from the first line")


def test_providers(config: Config, store: Store, *, keys: Callable[[], dict[str, str]] = load_keys,
                   on_check: Callable[[Report, Check | None], None] = lambda report, check: None,
                   **llm_options) -> list[Report]:
    """Run every check on every provider. on_check(report, None) marks the start of a provider."""
    llm = LLM(config, store, PERSON, keys=keys, **llm_options)
    reports = []
    try:
        for provider in config.providers:
            report = Report(provider)
            reports.append(report)
            on_check(report, None)
            llm.forget_learned(provider)
            steps = [("connection", _connection), ("valid JSON", _valid_json), ("sample tailoring", _tailoring)]
            if provider.is_local:  # costs no quota, and local servers often have a small context window
                steps.append(("full-size page", _full_size))
            for name, step in steps:
                started = time.monotonic()
                try:
                    detail, passed = step(llm, provider), True
                except ProviderFailed as error:
                    detail, passed = str(error), False
                check = Check(name, passed, detail, time.monotonic() - started)
                report.checks.append(check)
                on_check(report, check)
                if not passed:
                    break
    finally:
        llm.close()
    return reports


def _connection(llm: LLM, provider: Provider) -> str:
    try:
        models = llm.models(provider)
    except httpx.RequestError:
        hint = " Start that app and try again." if provider.is_local else " Check base_url and your internet connection."
        raise ProviderFailed(f"Nothing answers at {provider.base_url}.{hint}", problem=Problem.DOWN) from None
    if models is None:
        return "server answers"
    names = {*models, *(name.removesuffix(":latest") for name in models)}
    if provider.model not in names and provider.is_local:
        has = ", ".join(sorted(models)[:6]) or "no models yet"
        raise ProviderFailed(f"The server runs, but has no model called {provider.model}. It has: {has}.", problem=Problem.NO_MODEL)
    return "server answers and accepts the key" if provider.key_env else "server answers"


def _valid_json(llm: LLM, provider: Provider) -> str:
    def check(value: Sum) -> None:
        if value.total != 42 or value.word.strip().lower() != "ready":
            raise ValueError('total must be 42 and word must be "ready".')

    llm.ask_only(provider, "test: valid JSON", "You fill in JSON.", "Add 17 and 25. Then write the word ready.", Sum,
                 check=check, max_reply_tokens=1500)
    return "reply matched the schema"


def _tailoring(llm: LLM, provider: Provider) -> str:
    def check(value: Tailored) -> None:
        if len(value.bullets) != 3:
            raise ValueError(f"There must be exactly 3 bullets, not {len(value.bullets)}.")
        for bullet in value.bullets:
            source = FACTS.get(bullet.fact_id)
            if source is None:
                raise ValueError(f"{bullet.fact_id} is not one of the facts. Use {', '.join(FACTS)}.")
            if extra := new_numbers(bullet.text, source):
                raise ValueError(f"{', '.join(extra)} is not in fact {bullet.fact_id}. Do not add numbers.")
            for skill in NOT_IN_FACTS:
                if mentions(bullet.text, skill):
                    raise ValueError(f"No fact mentions {skill}. Do not claim it.")

    system = ("You tailor resumes. Choose the 3 facts that suit the job best and reword each one. Say only what the"
              " fact says. Do not add a purpose, a result, praise or a skill, even if it sounds likely.")
    facts = "\n".join(f"{key}: {text}" for key, text in FACTS.items())
    user = f"Candidate: Asha Rao, asha.rao@example.com, +91 98765 43210\n\nFacts:\n{facts}\n\nJob:\n{JOB}"
    llm.ask_only(provider, "test: tailoring", system, user, Tailored, check=check, max_reply_tokens=3000)
    return "3 bullets, with no invented fact, number or skill"


def _full_size(llm: LLM, provider: Provider) -> str:
    """Send a page as long as the config allows and ask for something from its first line."""
    budget = llm.config.llm.max_tokens_per_call
    wanted = budget - MIN_REPLY_TOKENS - 200
    filler = ("The team works with customers in several regions and writes clear notes after each call. "
              "You will answer questions, record what you learn, and pass product problems to the right people. ")
    page = "Reference code: MANGO-7391.\n" + filler * (wanted * 5 // len(filler))  # about 5 letters per token here

    def check(value: Code) -> None:
        if "7391" not in value.code:
            raise ValueError("That is not the reference code in the first line of the page."
                             " The page may not have fitted into the context window.")

    try:
        reply = llm.ask_only(provider, "test: full-size page", "You find facts in a job page.",
                             f"{page}\n\nWhat is the reference code?", Code, check=check, max_reply_tokens=1500,
                             max_tokens=budget * 2)  # our own estimate is too careful for this one
    except ProviderFailed as error:
        if error.problem is Problem.TOO_BIG:
            raise ProviderFailed(f"Its context window is too small. It must hold {budget} tokens. The README says"
                                 " what to do.", problem=error.problem) from None
        raise
    if reply.prompt_tokens is not None and reply.prompt_tokens < wanted * 0.8:
        raise ProviderFailed(f"Only {reply.prompt_tokens} of about {wanted} tokens reached the model, so its context"
                             " window is too small.", problem=Problem.TOO_BIG)
    return f"read a page of {reply.prompt_tokens or wanted} tokens"
