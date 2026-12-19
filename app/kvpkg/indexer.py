"""Extract text from local library files and keep the FTS5 index current."""

from __future__ import annotations

import hashlib
import re
import threading
from datetime import datetime, timezone
from pathlib import Path

from .config import load, root_path, write_json
from .db import WRITE, connect, init_db

LIBRARY_EXT = {".pdf", ".epub", ".html", ".htm", ".txt", ".md"}
_status = {
    "running": False,
    "processed": 0,
    "total": 0,
    "last_error": None,
    "last_finished": None,
}
_status_lock = threading.Lock()


def index_status() -> dict:
    with _status_lock:
        return dict(_status)


def _set(**kwargs) -> None:
    with _status_lock:
        _status.update(kwargs)


def _now() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _doc_id(relpath: str) -> str:
    return hashlib.sha256(relpath.encode("utf-8")).hexdigest()[:16]


def _category(relpath: str) -> str:
    parts = relpath.split("/")
    if len(parts) >= 2 and parts[0] == "library":
        return parts[1]
    return "general"


def _chunk_words(text: str, size: int = 450, overlap: int = 60) -> list[str]:
    words = text.split()
    if not words:
        return []
    if len(words) <= 800:
        return [" ".join(words)]
    chunks = []
    index = 0
    while index < len(words):
        piece = words[index : index + size]
        chunks.append(" ".join(piece))
        if index + size >= len(words):
            break
        index += max(1, size - overlap)
    return chunks


def _clean(text: str) -> str:
    text = text.replace("\x00", " ")
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def extract_pdf(path: Path) -> tuple[list[tuple[int, str, str]], dict]:
    from pypdf import PdfReader

    reader = PdfReader(str(path))
    meta = reader.metadata or {}
    info = {
        "title": str(getattr(meta, "title", "") or "") or None,
        "author": str(getattr(meta, "author", "") or "") or None,
        "published": str(getattr(meta, "creation_date", "") or "") or None,
    }
    pages = []
    limit = min(len(reader.pages), 5000)
    for number in range(limit):
        try:
            raw = reader.pages[number].extract_text() or ""
        except Exception:
            raw = ""
        cleaned = _clean(raw)
        if cleaned:
            pages.append((number + 1, "", cleaned))
    if limit < len(reader.pages):
        info["truncated_pages"] = len(reader.pages)
    return pages, info


def extract_html(path: Path) -> tuple[list[tuple[int, str, str]], dict]:
    from bs4 import BeautifulSoup

    raw = path.read_text(encoding="utf-8", errors="replace")
    soup = BeautifulSoup(raw, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    title = soup.title.get_text(" ", strip=True) if soup.title else None
    text = _clean(soup.get_text("\n", strip=True))
    pages = []
    for ordinal, piece in enumerate(_chunk_words(text), start=1):
        pages.append((ordinal, title or "", piece))
    return pages, {"title": title}


def extract_epub(path: Path) -> tuple[list[tuple[int, str, str]], dict]:
    import zipfile
    from bs4 import BeautifulSoup

    pages = []
    title = None
    with zipfile.ZipFile(path) as archive:
        names = [
            name
            for name in archive.namelist()
            if name.lower().endswith((".xhtml", ".html", ".htm")) and not name.startswith("__MACOSX")
        ]
        for ordinal, name in enumerate(names, start=1):
            html = archive.read(name).decode("utf-8", errors="replace")
            soup = BeautifulSoup(html, "html.parser")
            for tag in soup(["script", "style"]):
                tag.decompose()
            if title is None and soup.title:
                title = soup.title.get_text(" ", strip=True) or None
            heading = ""
            header = soup.find(["h1", "h2"])
            if header:
                heading = header.get_text(" ", strip=True)
            text = _clean(soup.get_text("\n", strip=True))
            if text:
                pages.append((ordinal, heading, text))
    return pages, {"title": title}


def extract_text(path: Path) -> tuple[list[tuple[int, str, str]], dict]:
    text = _clean(path.read_text(encoding="utf-8", errors="replace"))
    pages = [(index, "", piece) for index, piece in enumerate(_chunk_words(text), start=1)]
    return pages, {"title": path.stem}


def extract_file(path: Path) -> tuple[list[tuple[int, str, str]], dict, str]:
    suffix = path.suffix.lower()
    try:
        if suffix == ".pdf":
            pages, info = extract_pdf(path)
        elif suffix == ".epub":
            pages, info = extract_epub(path)
        elif suffix in {".html", ".htm"}:
            pages, info = extract_html(path)
        elif suffix in {".txt", ".md"}:
            pages, info = extract_text(path)
        else:
            return [], {}, "unsupported"
    except Exception as exc:
        return [], {"error": str(exc)}, "failed"
    quality = "ok" if pages else "empty"
    return pages, info, quality


def _manifest_rights(relpath: str) -> tuple[str | None, str | None]:
    cfg = load()
    manifest = root_path(cfg) / "manifest.json"
    if not manifest.exists():
        return None, None
    import json

    data = json.loads(manifest.read_text(encoding="utf-8-sig"))
    target = relpath.replace("\\", "/")
    for item in data.get("items", []):
        dest = str(item.get("dest") or "").replace("\\", "/")
        if dest == target or target.endswith("/" + dest) or dest.endswith("/" + target):
            return item.get("url") or item.get("source_url"), item.get("license") or item.get("rights")
    return None, None


def _replace_chunks(con, doc_id: str, pieces: list[tuple[int, str, str]]) -> None:
    old = list(con.execute("SELECT id, text FROM chunks WHERE doc_id = ?", (doc_id,)))
    for row in old:
        con.execute(
            "INSERT INTO chunks_fts(chunks_fts, rowid, text) VALUES ('delete', ?, ?)",
            (row["id"], row["text"]),
        )
    con.execute("DELETE FROM embeddings WHERE chunk_id IN (SELECT id FROM chunks WHERE doc_id = ?)", (doc_id,))
    con.execute("DELETE FROM chunks WHERE doc_id = ?", (doc_id,))
    for ordinal, (page, heading, text) in enumerate(pieces):
        for sub_index, piece in enumerate(_chunk_words(text)):
            cur = con.execute(
                "INSERT INTO chunks (doc_id, page, heading, text, ordinal) VALUES (?, ?, ?, ?, ?)",
                (doc_id, page, heading, piece, ordinal * 100 + sub_index),
            )
            con.execute(
                "INSERT INTO chunks_fts(rowid, text) VALUES (?, ?)",
                (cur.lastrowid, piece),
            )


def index_path(path: Path, library_root: Path | None = None) -> str:
    cfg = load()
    library_root = library_root or (root_path(cfg) / "library")
    rel = path.resolve().relative_to(library_root.resolve()).as_posix()
    relpath = f"library/{rel}"
    stat = path.stat()
    doc_id = _doc_id(relpath)
    con = connect()
    try:
        init_db(con)
        row = con.execute("SELECT size_bytes, mtime_ns, sha256 FROM documents WHERE id = ?", (doc_id,)).fetchone()
        if row and row["size_bytes"] == stat.st_size and row["mtime_ns"] == stat.st_mtime_ns and row["sha256"]:
            return "unchanged"
        digest = _sha256(path)
        pages, info, quality = extract_file(path)
        source_url, rights = _manifest_rights(relpath)
        title = info.get("title") or path.stem.replace("_", " ")
        with WRITE:
            con.execute(
                """
                INSERT INTO documents (
                  id, relpath, title, author, published, language, category, filetype,
                  sha256, source_url, rights, bytes, pages, extraction_quality, indexed_at,
                  mtime_ns, size_bytes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                  title=excluded.title, author=excluded.author, published=excluded.published,
                  sha256=excluded.sha256, source_url=excluded.source_url, rights=excluded.rights,
                  bytes=excluded.bytes, pages=excluded.pages, extraction_quality=excluded.extraction_quality,
                  indexed_at=excluded.indexed_at, mtime_ns=excluded.mtime_ns, size_bytes=excluded.size_bytes
                """,
                (
                    doc_id,
                    relpath,
                    title,
                    info.get("author"),
                    info.get("published"),
                    "en",
                    _category(relpath),
                    path.suffix.lower().lstrip("."),
                    digest,
                    source_url,
                    rights,
                    stat.st_size,
                    len(pages),
                    quality,
                    _now(),
                    stat.st_mtime_ns,
                    stat.st_size,
                ),
            )
            flat = []
            for page, heading, text in pages:
                flat.append((page, heading, text))
            _replace_chunks(con, doc_id, flat)
            con.commit()
        return quality
    finally:
        con.close()


def iter_library_files(library: Path):
    if not library.exists():
        return
    for path in library.rglob("*"):
        if not path.is_file():
            continue
        if path.suffix.lower() not in LIBRARY_EXT:
            continue
        name = path.name.lower()
        if name.endswith(".partial") or ".partial." in name or name.endswith(".bad"):
            continue
        yield path


def index_library() -> dict:
    cfg = load()
    library = root_path(cfg) / "library"
    files = list(iter_library_files(library))
    _set(running=True, processed=0, total=len(files), last_error=None)
    counts = {"unchanged": 0, "ok": 0, "empty": 0, "failed": 0, "unsupported": 0}
    try:
        init_db().close()
        for index, path in enumerate(files, start=1):
            try:
                result = index_path(path, library)
            except Exception as exc:
                result = "failed"
                _set(last_error=f"{path.name}: {exc}")
            counts[result] = counts.get(result, 0) + 1
            _set(processed=index)
        _write_catalog()
        _set(last_finished=_now())
        return counts
    finally:
        _set(running=False)


def _write_catalog() -> None:
    cfg = load()
    con = connect()
    try:
        rows = con.execute(
            """
            SELECT id, relpath, title, author, published, language, category, filetype,
                   sha256, source_url, rights, bytes, pages, extraction_quality, indexed_at
            FROM documents ORDER BY category, title
            """
        ).fetchall()
    finally:
        con.close()
    write_json(root_path(cfg) / "catalog.json", {"documents": [dict(row) for row in rows]})


def rebuild_fts() -> None:
    con = connect()
    try:
        init_db(con)
        with WRITE:
            con.execute("INSERT INTO chunks_fts(chunks_fts) VALUES ('rebuild')")
            con.commit()
    finally:
        con.close()
