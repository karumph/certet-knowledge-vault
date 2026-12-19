"""Optional local embeddings. Keyword search keeps working if this fails."""

from __future__ import annotations

import threading

import httpx

from .config import load
from .db import WRITE, connect, init_db

_lock = threading.Lock()
_state = {"running": False, "done": 0, "error": None}


def embed_status() -> dict:
    with _lock:
        return dict(_state)


def build_embeddings(limit: int = 64) -> dict:
    if not _lock.acquire(blocking=False):
        return {"started": False, "reason": "already running"}

    def run() -> None:
        try:
            _state.update(running=True, done=0, error=None)
            cfg = load()
            model = cfg.get("models", {}).get("embedding") or "qwen3-embedding:0.6b"
            host = cfg.get("ollama", {}).get("host") or "127.0.0.1:11434"
            con = connect()
            init_db(con)
            rows = con.execute(
                """
                SELECT c.id, c.text FROM chunks c
                LEFT JOIN embeddings e ON e.chunk_id = c.id
                WHERE e.chunk_id IS NULL
                LIMIT ?
                """,
                (max(1, min(limit, 200)),),
            ).fetchall()
            import numpy as np

            done = 0
            with httpx.Client(timeout=120) as client:
                for row in rows:
                    response = client.post(
                        f"http://{host}/api/embed",
                        json={"model": model, "input": (row["text"] or "")[:2000], "keep_alive": "2m"},
                    )
                    response.raise_for_status()
                    vectors = response.json().get("embeddings") or []
                    if not vectors:
                        continue
                    vec = np.asarray(vectors[0], dtype=np.float32)
                    with WRITE:
                        con.execute(
                            "INSERT OR REPLACE INTO embeddings (chunk_id, model, dim, vector) VALUES (?, ?, ?, ?)",
                            (row["id"], model, int(vec.shape[0]), vec.tobytes()),
                        )
                        con.commit()
                    done += 1
                    _state["done"] = done
            con.close()
        except Exception as exc:
            _state["error"] = str(exc)
        finally:
            _state["running"] = False
            _lock.release()

    threading.Thread(target=run, daemon=True).start()
    return {"started": True}
