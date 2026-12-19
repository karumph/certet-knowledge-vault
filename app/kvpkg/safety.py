"""Citation checks. The model may only keep source IDs we actually retrieved."""

from __future__ import annotations

import re

CITE = re.compile(r"\[S(\d+)\]")


def sanitize_citations(text: str, allowed_ids: set[str]) -> tuple[str, bool]:
    stripped = False

    def repl(match: re.Match) -> str:
        nonlocal stripped
        if match.group(1) in allowed_ids:
            return match.group(0)
        stripped = True
        return ""

    cleaned = CITE.sub(repl, text or "")
    cleaned = re.sub(r"[ \t]{2,}", " ", cleaned)
    cleaned = re.sub(r" +([.,;:])", r"\1", cleaned)
    return cleaned.strip(), stripped
