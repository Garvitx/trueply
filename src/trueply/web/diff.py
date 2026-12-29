"""The tailored resume beside the original wording, with the changed words marked."""

from __future__ import annotations

import re
from difflib import SequenceMatcher
from typing import Any

Piece = tuple[bool, str]  # changed or not, and the text


def words_changed(before: str, after: str) -> tuple[list[Piece], list[Piece]]:
    old, new = re.findall(r"\s+|[^\s]+", before), re.findall(r"\s+|[^\s]+", after)
    left, right = [], []
    for kind, a, b, c, d in SequenceMatcher(None, old, new, autojunk=False).get_opcodes():
        left.append((kind != "equal", "".join(old[a:b])))
        right.append((kind != "equal", "".join(new[c:d])))
    return [p for p in left if p[1]], [p for p in right if p[1]]


def side_by_side(doc: dict[str, Any] | None, texts: dict[str, str]) -> dict[str, Any] | None:
    if doc is None:
        return None

    def row(line: dict[str, Any]) -> dict[str, Any]:
        before, after = words_changed(" ".join(texts.get(s, "") for s in line["sources"]), line["text"])
        return {"before": before, "after": after, "sources": line["sources"], "same": not any(changed for changed, _ in after)}

    return {"name": doc["name"], "contact": doc["contact"], "summary": row(doc["summary"]) if doc["summary"] else None, "skills": doc["skills"],
            "sections": [(title, [{"head": b["head"], "meta": b["meta"], "rows": [row(line) for line in b["lines"]]} for b in blocks]) for title, blocks in doc["sections"]]}
