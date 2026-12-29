"""Settings from config.yaml, and API keys from .env."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit

import yaml
from dotenv import dotenv_values
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator


class ConfigError(Exception):
    """config.yaml is missing or wrong. The message is written for the user."""


def home() -> Path:
    """The project folder: config.yaml, .env, profile/, runs/ and the database live here."""
    override = os.environ.get("TRUEPLY_HOME")
    return Path(override).expanduser() if override else Path(__file__).resolve().parents[2]


class Provider(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    base_url: str
    model: str = Field(min_length=1)
    key_env: str | None = None
    # "auto" starts with JSON schema mode and steps down if the server refuses it.
    json_mode: Literal["auto", "json_schema", "json_object", "text"] = "auto"
    # Sent as they are with every request, for example reasoning_effort or temperature.
    params: dict[str, Any] = Field(default_factory=dict)

    @field_validator("base_url")
    @classmethod
    def _url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError("must be a full address such as https://api.example.com/v1")
        parts.port  # raises for a port that is not a number
        if parts.scheme == "http" and not _is_local(parts.hostname):
            raise ValueError("must start with https:// unless the server runs on this computer")
        return value.rstrip("/").removesuffix("/chat/completions")

    @field_validator("key_env", mode="before")
    @classmethod
    def _no_key(cls, value: Any) -> Any:
        if value is None or str(value).strip().lower() in ("", "none"):
            return None
        if not re.fullmatch(r"[A-Z][A-Z0-9_]*", str(value)):
            raise ValueError("must be the name of an entry in .env, such as GROQ_API_KEY, and never the key itself")
        return value

    @field_validator("params")
    @classmethod
    def _reserved(cls, value: dict[str, Any]) -> dict[str, Any]:
        taken = {"model", "messages", "response_format", "stream", "max_tokens", "max_completion_tokens"} & set(value)
        if taken:
            raise ValueError(f"cannot set {', '.join(sorted(taken))}, the app sets it")
        return value

    @property
    def is_local(self) -> bool:
        return _is_local(urlsplit(self.base_url).hostname or "")


def _is_local(host: str) -> bool:
    return host in ("localhost", "127.0.0.1", "::1")


class LLMSettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_tokens_per_call: int = Field(6000, ge=1000)
    retries_on_bad_output: int = Field(2, ge=0, le=5)
    timeout_seconds: float = Field(180, gt=0)
    max_wait_seconds: float = Field(300, gt=0)


class ApplySettings(BaseModel):
    model_config = ConfigDict(extra="forbid")

    daily_limit: int = Field(15, ge=0)
    review_before_submitting: bool = False
    show_browser: bool = True
    resume: Literal["tailored", "original"] = "tailored"  # original: send the person's own PDF as it is
    # Sites whose terms ban automated applications. Jobs there are looked up on the company's own site.
    no_automation: list[str] = Field(default_factory=list)


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid")

    providers: list[Provider] = Field(min_length=1)
    llm: LLMSettings = Field(default_factory=LLMSettings)
    apply: ApplySettings = Field(default_factory=ApplySettings)

    @field_validator("providers")
    @classmethod
    def _unique(cls, value: list[Provider]) -> list[Provider]:
        names = [p.name for p in value]
        twice = {n for n in names if names.count(n) > 1}
        if twice:
            raise ValueError(f"two providers are both named {', '.join(sorted(twice))}")
        return value


def load_config(folder: Path | None = None) -> Config:
    path = (folder or home()) / "config.yaml"
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise ConfigError(f"There is no config.yaml in {path.parent}. Run bash install.sh there, which makes one.") from None
    except UnicodeDecodeError:
        raise ConfigError("config.yaml is not saved as plain UTF-8 text.") from None
    except yaml.YAMLError as error:
        mark = getattr(error, "problem_mark", None)
        where = f" near line {mark.line + 1}" if mark else ""
        raise ConfigError(f"config.yaml is not valid YAML{where}.") from None
    try:
        return Config.model_validate(data if data is not None else {})
    except ValidationError as error:
        lines = []
        for item in error.errors():
            place = ".".join(str(part + 1) if isinstance(part, int) else part for part in item["loc"])
            lines.append(f"  {place or 'file'}: {item['msg'].removeprefix('Value error, ')}")
        raise ConfigError("config.yaml has a problem:\n" + "\n".join(lines)) from None


def load_keys(folder: Path | None = None) -> dict[str, str]:
    """Keys from .env, falling back to the environment. Read fresh so edits apply at once."""
    try:
        found = dotenv_values((folder or home()) / ".env")
    except UnicodeDecodeError:
        raise ConfigError(".env is not saved as plain UTF-8 text.") from None
    return {**os.environ, **{k: v.strip() for k, v in found.items() if v and v.strip()}}
