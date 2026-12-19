"""Keyword search, optional embeddings, and on-demand Kiwix passages."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import quote

import httpx

from .config import load, root_path
from .db import connect, init_db

HIGH_RISK = {"medicine", "survival", "agriculture", "engineering"}


def _terms(query: str) -> list[str]:
    return [term for term in re.findall(r"\w+", query or "") if len(term) > 1][:8]


def _match(query: str) -> str | None:
    terms = _terms(query)
    if not terms:
        return None
    parts = []
    for index, term in enumerate(terms):
        if index == len(terms) - 1 and len(term) >= 3:
            parts.append(f'"{term}"*')
        else:
            parts.append(f'"{term}"')
    return " AND ".join(parts)


def _warnings(category: str | None, published: str | None, title: str | None, rights: str | None) -> list[str]:
    notes = []
    blob = " ".join(str(part or "") for part in (title, rights)).lower()
    if category in HIGH_RISK:
        notes.append("High-risk topic. Read the original document before acting.")
    if "stack" in blob or "forum" in blob:
        notes.append("This is not an authoritative source on its own.")
    year = None
    match = re.search(r"(19|20)\d{2}", str(published or ""))
    if match:
        year = int(match.group(0))
    if year and year < 2010:
        notes.append(f"Publication date looks old ({year}). Treat it as historical unless a newer local source agrees.")
    if "historical" in blob or "public domain" in blob and category in HIGH_RISK:
        notes.append("Historical text. Do not treat it as current safety guidance.")
    return notes


def search_documents(query: str, limit: int = 8, category: str = "") -> list[dict]:
    match = _match(query)
    if not match:
        return []
    con = connect()
    try:
        init_db(con)
        rows = con.execute(
            """
            SELECT c.id AS chunk_id, c.doc_id, c.page, c.heading, c.text,
                   d.title, d.relpath, d.category, d.filetype, d.source_url, d.rights,
                   d.published, d.extraction_quality,
                   bm25(chunks_fts) AS rank
            FROM chunks_fts
            JOIN chunks c ON c.id = chunks_fts.rowid
            JOIN documents d ON d.id = c.doc_id
            WHERE chunks_fts MATCH ?
              AND (? = '' OR d.category = ?)
            ORDER BY rank
            LIMIT ?
            """,
            (match, category or "", category or "", max(1, min(limit, 30))),
        ).fetchall()
    except Exception:
        return []
    finally:
        con.close()
    hits = []
    for row in rows:
        text = row["text"] or ""
        hits.append(
            {
                "kind": "document",
                "chunk_id": row["chunk_id"],
                "doc_id": row["doc_id"],
                "title": row["title"] or row["relpath"],
                "page": row["page"],
                "heading": row["heading"] or "",
                "snippet": text[:700],
                "relpath": row["relpath"],
                "category": row["category"],
                "filetype": row["filetype"],
                "source_url": row["source_url"],
                "published": row["published"],
                "score": float(row["rank"]),
                "warnings": _warnings(row["category"], row["published"], row["title"], row["rights"]),
                "href": f"/api/documents/{row['doc_id']}/file",
            }
        )
    return hits


def semantic_available() -> dict:
    con = connect()
    try:
        init_db(con)
        row = con.execute("SELECT COUNT(*) AS n, MIN(model) AS model FROM embeddings").fetchone()
        return {"count": row["n"] or 0, "model": row["model"], "ready": bool(row["n"])}
    except Exception as exc:
        return {"count": 0, "model": None, "ready": False, "error": str(exc)}
    finally:
        con.close()


def _embed_query(text: str) -> list[float] | None:
    cfg = load()
    model = cfg.get("models", {}).get("embedding") or "qwen3-embedding:0.6b"
    host = cfg.get("ollama", {}).get("host") or "127.0.0.1:11434"
    url = f"http://{host}/api/embed"
    try:
        response = httpx.post(url, json={"model": model, "input": text[:2000]}, timeout=60)
        response.raise_for_status()
        data = response.json()
        vectors = data.get("embeddings") or []
        if vectors and isinstance(vectors[0], list):
            return vectors[0]
    except Exception:
        return None
    return None


def semantic_search(query: str, limit: int = 8) -> list[dict]:
    info = semantic_available()
    if not info.get("ready"):
        return []
    vector = _embed_query(query)
    if not vector:
        return []
    try:
        import numpy as np
    except Exception:
        return []
    query_vec = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(query_vec))
    if norm == 0:
        return []
    query_vec = query_vec / norm
    con = connect()
    try:
        rows = con.execute(
            """
            SELECT e.chunk_id, e.dim, e.vector, c.doc_id, c.page, c.heading, c.text,
                   d.title, d.relpath, d.category, d.filetype, d.source_url, d.rights, d.published
            FROM embeddings e
            JOIN chunks c ON c.id = e.chunk_id
            JOIN documents d ON d.id = c.doc_id
            """
        ).fetchall()
    finally:
        con.close()
    scored = []
    for row in rows:
        if row["dim"] != len(query_vec):
            continue
        vec = np.frombuffer(row["vector"], dtype=np.float32)
        denom = float(np.linalg.norm(vec))
        if denom == 0:
            continue
        score = float(np.dot(query_vec, vec / denom))
        scored.append((score, row))
    scored.sort(key=lambda item: item[0], reverse=True)
    hits = []
    for score, row in scored[:limit]:
        hits.append(
            {
                "kind": "document",
                "chunk_id": row["chunk_id"],
                "doc_id": row["doc_id"],
                "title": row["title"] or row["relpath"],
                "page": row["page"],
                "heading": row["heading"] or "",
                "snippet": (row["text"] or "")[:700],
                "relpath": row["relpath"],
                "category": row["category"],
                "filetype": row["filetype"],
                "source_url": row["source_url"],
                "published": row["published"],
                "score": score,
                "semantic": True,
                "warnings": _warnings(row["category"], row["published"], row["title"], row["rights"]),
                "href": f"/api/documents/{row['doc_id']}/file",
            }
        )
    return hits


def combine_hits(lexical: list[dict], semantic: list[dict], limit: int = 4) -> list[dict]:
    if not semantic:
        return lexical[:limit]
    by_id = {}
    def _norm(rows, key):
        scores = [row.get(key, 0) for row in rows]
        if not scores:
            return
        # bm25 is more negative for better matches. Semantic cosine is higher-better.
        if key == "score" and rows and rows[0].get("semantic"):
            lo, hi = min(scores), max(scores)
            for row in rows:
                row["_n"] = 0.0 if hi == lo else (row["score"] - lo) / (hi - lo)
        else:
            # lower bm25 (more negative) is better
            lo, hi = min(scores), max(scores)
            for row in rows:
                row["_n"] = 0.0 if hi == lo else (hi - row["score"]) / (hi - lo)
    _norm(lexical, "score")
    _norm(semantic, "score")
    for row in lexical:
        by_id[row["chunk_id"]] = {**row, "_lex": row.get("_n", 0), "_sem": 0}
    for row in semantic:
        current = by_id.get(row["chunk_id"])
        if current:
            current["_sem"] = row.get("_n", 0)
            current["semantic"] = True
        else:
            by_id[row["chunk_id"]] = {**row, "_lex": 0, "_sem": row.get("_n", 0)}
    ranked = sorted(by_id.values(), key=lambda row: 0.45 * row["_lex"] + 0.55 * row["_sem"], reverse=True)
    for row in ranked:
        row.pop("_n", None)
        row.pop("_lex", None)
        row.pop("_sem", None)
    return ranked[:limit]


def kiwix_base() -> str:
    cfg = load()
    port = int(cfg.get("ports", {}).get("kiwix", 8081))
    host = cfg.get("bind", "127.0.0.1")
    return f"http://{host}:{port}"


def kiwix_up() -> bool:
    try:
        response = httpx.get(kiwix_base() + "/", timeout=2)
        return response.status_code < 500
    except Exception:
        return False


def _clean_kiwix_path(path: str) -> str:
    if not path or path.startswith("http://") or path.startswith("https://") or path.startswith("//"):
        raise ValueError("path not allowed")
    if ".." in path:
        raise ValueError("path not allowed")
    if not path.startswith("/"):
        path = "/" + path
    return path


def search_kiwix(query: str, limit: int = 5) -> dict:
    query = (query or "").strip()
    if not query:
        return {"ok": False, "error": "empty query", "hits": []}
    if not kiwix_up():
        return {"ok": False, "error": "Kiwix is not running", "hits": [], "retrieval": "unavailable"}
    base = kiwix_base()
    url = f"{base}/search?pattern={quote(query)}&pageLength={max(1, min(limit, 20))}"
    try:
        response = httpx.get(url, timeout=30, headers={"Accept": "text/html"})
        response.raise_for_status()
    except Exception as exc:
        return {"ok": False, "error": str(exc), "hits": [], "retrieval": "unavailable"}
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(response.text, "html.parser")
    hits = []
    seen = set()
    for anchor in soup.find_all("a", href=True):
        href = anchor["href"]
        text = anchor.get_text(" ", strip=True)
        if not text or href.startswith("/search") or href in ("/", "#"):
            continue
        if "/search" in href or "content" not in href and "/A/" not in href and "viewer#" not in href:
            # Kiwix result links usually contain the book name and /A/ or /content/.
            if not re.search(r"/[^/]+/(A|content)/", href) and "viewer" not in href:
                continue
        full = href if href.startswith("/") else "/" + href
        try:
            full = _clean_kiwix_path(full.split("#")[0])
        except ValueError:
            continue
        if full in seen:
            continue
        seen.add(full)
        hits.append(
            {
                "kind": "zim",
                "title": text[:240],
                "href": full,
                "url": base + full,
                "snippet": "",
                "warnings": [],
            }
        )
        if len(hits) >= limit:
            break
    # Fill snippets from the first articles. Failures leave the title link usable.
    for hit in hits[: min(3, len(hits))]:
        try:
            title, text = fetch_kiwix_article(hit["href"])
            hit["title"] = title or hit["title"]
            hit["snippet"] = text[:700]
            name = hit["href"].lower()
            if "stack" in name or "forum" in name:
                hit["warnings"].append("Forum-style archive. Not authoritative on its own.")
        except Exception:
            continue
    return {"ok": True, "hits": hits, "retrieval": "kiwix-search", "count": len(hits)}


def fetch_kiwix_article(path: str) -> tuple[str, str]:
    path = _clean_kiwix_path(path)
    response = httpx.get(kiwix_base() + path, timeout=30)
    response.raise_for_status()
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(response.text, "html.parser")
    for tag in soup(["script", "style", "noscript"]):
        tag.decompose()
    title = soup.title.get_text(" ", strip=True) if soup.title else path
    text = soup.get_text("\n", strip=True)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return title[:240], text[:5000]


def gather_sources(query: str) -> tuple[list[dict], dict]:
    lexical = search_documents(query, limit=12)
    semantic_info = semantic_available()
    semantic = semantic_search(query, limit=12) if semantic_info.get("ready") else []
    docs = combine_hits(lexical, semantic, limit=4)
    wiki = search_kiwix(query, limit=3)
    sources = []
    for hit in docs:
        sources.append(hit)
    for hit in wiki.get("hits", []):
        if hit.get("snippet") or hit.get("title"):
            sources.append(hit)
    sources = sources[:6]
    for index, source in enumerate(sources, start=1):
        source["id"] = str(index)
        source["label"] = f"S{index}"
    meta = {
        "semantic": "ready" if semantic else ("unavailable" if not semantic_info.get("ready") else "no-match"),
        "kiwix": "ok" if wiki.get("ok") else "unavailable",
        "kiwix_error": wiki.get("error"),
        "document_hits": len(docs),
        "retrieved_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat(),
    }
    return sources, meta


def list_archives() -> list[dict]:
    folder = root_path() / "archives"
    rows = []
    if not folder.exists():
        return rows
    for path in sorted(folder.glob("*.zim")):
        rows.append({"name": path.name, "bytes": path.stat().st_size, "partial": False})
    for path in sorted(folder.glob("*.partial")):
        rows.append({"name": path.name, "bytes": path.stat().st_size, "partial": True})
    return rows
