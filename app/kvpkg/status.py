"""Live disk, download, and service status. Never invents a completed download."""

from __future__ import annotations

import os
import socket
import time
from pathlib import Path

import httpx

from .config import load, read_json, root_path

_SIZE_CACHE = {"t": 0.0, "n": 0}


def disk_of(path: Path) -> dict:
    usage = __import__("shutil").disk_usage(path)
    return {"total": usage.total, "free": usage.free, "used": usage.used}


def vault_size(force: bool = False) -> int:
    now = time.time()
    if not force and now - _SIZE_CACHE["t"] < 5:
        return _SIZE_CACHE["n"]
    root = root_path()
    total = 0
    if root.exists():
        for dirpath, _dirnames, filenames in os.walk(root, followlinks=False):
            for name in filenames:
                try:
                    total += (Path(dirpath) / name).stat().st_size
                except OSError:
                    pass
    _SIZE_CACHE["t"] = now
    _SIZE_CACHE["n"] = total
    return total


def port_open(host: str, port: int, timeout: float = 0.4) -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True
    except OSError:
        return False


def service_snapshot() -> dict:
    cfg = load()
    host = cfg.get("bind", "127.0.0.1")
    ports = cfg.get("ports", {})
    ollama_port = int(ports.get("ollama", 11434))
    kiwix_port = int(ports.get("kiwix", 8081))
    ollama = {"up": False, "version": None, "models_loaded": [], "error": None}
    if port_open(host, ollama_port):
        try:
            version = httpx.get(f"http://{host}:{ollama_port}/api/version", timeout=2)
            ps = httpx.get(f"http://{host}:{ollama_port}/api/ps", timeout=2)
            ollama["up"] = version.status_code == 200
            ollama["version"] = (version.json() or {}).get("version") if version.status_code == 200 else None
            models = []
            if ps.status_code == 200:
                for item in (ps.json() or {}).get("models", []):
                    models.append(
                        {
                            "name": item.get("name") or item.get("model"),
                            "size": item.get("size"),
                            "vram": item.get("size_vram"),
                            "expires_at": item.get("expires_at"),
                        }
                    )
            ollama["models_loaded"] = models
        except Exception as exc:
            ollama["error"] = str(exc)
            ollama["up"] = True
    kiwix = {"up": port_open(host, kiwix_port), "port": kiwix_port}
    return {"ollama": ollama, "kiwix": kiwix, "bind": host}


def manifest_items() -> list[dict]:
    data = read_json(root_path() / "manifest.json", {"items": []}) or {"items": []}
    return list(data.get("items") or [])


def download_snapshot() -> dict:
    root = root_path()
    items = manifest_items()
    current = read_json(root / "logs" / "acquire-status.json", {}) or {}
    counts = {"pending": 0, "downloading": 0, "complete": 0, "failed": 0, "skipped": 0, "partial": 0}
    rows = []
    for item in items:
        status = item.get("status") or "pending"
        counts[status] = counts.get(status, 0) + 1
        dest = item.get("dest")
        bytes_on_disk = None
        partial = False
        if dest:
            path = root / dest
            partial_path = Path(str(path) + ".partial")
            if path.exists():
                bytes_on_disk = path.stat().st_size
            elif partial_path.exists():
                bytes_on_disk = partial_path.stat().st_size
                partial = True
                if status == "complete":
                    status = "partial"
        rows.append(
            {
                "id": item.get("id"),
                "title": item.get("title") or item.get("id"),
                "status": status,
                "priority": item.get("priority", 100),
                "bytes": item.get("bytes"),
                "bytes_on_disk": bytes_on_disk,
                "partial": partial,
                "dest": dest,
                "error": item.get("error"),
                "reason": item.get("reason"),
                "profile": item.get("profile"),
                "license": item.get("license"),
            }
        )
    active = any(row["status"] in {"pending", "downloading", "partial"} for row in rows)
    return {
        "counts": counts,
        "active": active,
        "current": current,
        "items": rows,
        "paused": (root / "logs" / "acquire.pause").exists(),
    }
