"""Start the local server. Logging stays on the vault disk."""

from __future__ import annotations

import logging
from logging.handlers import RotatingFileHandler
from pathlib import Path

import uvicorn

from kvpkg.config import load
from kvpkg.server import app


def main() -> None:
    cfg = load()
    root = Path(cfg["_root"])
    log_path = root / "logs" / "app.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    handler = RotatingFileHandler(log_path, maxBytes=2_000_000, backupCount=2, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", handlers=[handler, logging.StreamHandler()])
    uvicorn.run(
        app,
        host=cfg.get("bind", "127.0.0.1"),
        port=int(cfg.get("ports", {}).get("app", 8765)),
        log_level="info",
    )


if __name__ == "__main__":
    main()
