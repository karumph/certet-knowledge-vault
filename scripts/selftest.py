"""Offline checks that do not need a model download."""

from __future__ import annotations

import sqlite3
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from kvpkg.paths import safe_join  # noqa: E402
from kvpkg.safety import sanitize_citations  # noqa: E402


def expect(condition: bool, message: str) -> None:
    if not condition:
        raise SystemExit(message)


def test_citations() -> None:
    text, stripped = sanitize_citations("A lever helps [S1]. Invented [S9].", {"1"})
    expect("[S1]" in text and "[S9]" not in text and stripped, "citation filter failed")
    text, stripped = sanitize_citations("No sources here.", set())
    expect(not stripped and "No sources" in text, "empty citation case failed")


def test_paths() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        (root / "library").mkdir()
        ok = safe_join(root, "library/science/a.pdf")
        expect(ok.parent.name == "science", "safe join failed")
        for bad in ("../secret", "library/../../windows", "C:/windows", "/etc/passwd"):
            try:
                safe_join(root, bad)
            except ValueError:
                continue
            raise SystemExit(f"path should have been rejected: {bad}")


def test_fts() -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "t.sqlite"
        con = sqlite3.connect(db)
        con.execute("CREATE TABLE chunks (id INTEGER PRIMARY KEY, text TEXT)")
        con.execute("CREATE VIRTUAL TABLE chunks_fts USING fts5(text, content='chunks', content_rowid='id')")
        con.execute("INSERT INTO chunks (id, text) VALUES (1, 'A lever is a simple machine')")
        con.execute("INSERT INTO chunks_fts(rowid, text) VALUES (1, 'A lever is a simple machine')")
        row = con.execute("SELECT rowid FROM chunks_fts WHERE chunks_fts MATCH 'lever'").fetchone()
        expect(row and row[0] == 1, "fts query failed")
        con.close()


def test_static_assets() -> None:
    static = Path(__file__).resolve().parents[1] / "app" / "static"
    for path in static.iterdir():
        text = path.read_text(encoding="utf-8")
        for line in text.splitlines():
            if "https://" in line or "http://" in line:
                if "127.0.0.1" in line or "localhost" in line:
                    continue
                raise SystemExit(f"external URL in {path.name}: {line.strip()[:160]}")


def main() -> int:
    test_citations()
    test_paths()
    test_fts()
    test_static_assets()
    print("selftest ok")
    return 0


if __name__ == "__main__":
    sys.exit(main())
