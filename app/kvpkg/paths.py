"""Path checks. Library access stays inside approved directories."""

from __future__ import annotations

from pathlib import Path


def safe_join(root: Path, relative: str) -> Path:
    root = root.resolve()
    rel = (relative or "").replace("\\", "/").strip()
    if rel.startswith("/") or rel.startswith("~"):
        raise ValueError("path not allowed")
    if ":" in rel:
        raise ValueError("path not allowed")
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        raise ValueError("path not allowed")
    candidate = root.joinpath(*parts).resolve() if parts else root
    if candidate != root and root not in candidate.parents:
        raise ValueError("path not allowed")
    return candidate
