"""Changes config.yaml without losing the comments in it."""

from __future__ import annotations

import io
from pathlib import Path

from ruamel.yaml import YAML

from .config import Config, ConfigError, load_config


def change_config(folder: Path, change) -> Config:
    """change gets the file's data and edits it. A change that makes the file invalid is not saved."""
    path, yaml = folder / "config.yaml", YAML()
    yaml.preserve_quotes, yaml.width = True, 200
    before = path.read_text(encoding="utf-8")
    data = yaml.load(before)
    change(data)
    text = io.StringIO()
    yaml.dump(data, text)
    path.write_text(text.getvalue(), encoding="utf-8")
    try:
        return load_config(folder)
    except ConfigError:
        path.write_text(before, encoding="utf-8")
        raise


def move_provider(folder: Path, name: str, step: int) -> Config:
    def change(data):
        items = data["providers"]
        here = next(i for i, item in enumerate(items) if item["name"] == name)
        there = max(0, min(len(items) - 1, here + step))
        items[here], items[there] = items[there], items[here]
    return change_config(folder, change)


def edit_provider(folder: Path, name: str, base_url: str, model: str) -> Config:
    def change(data):
        item = next(item for item in data["providers"] if item["name"] == name)
        item["base_url"], item["model"] = base_url.strip(), model.strip()
    return change_config(folder, change)


def edit_apply(folder: Path, daily_limit: int, review: bool, resume: str) -> Config:
    def change(data):
        section = data.setdefault("apply", {})
        section["daily_limit"], section["review_before_submitting"], section["resume"] = daily_limit, review, resume
    return change_config(folder, change)
