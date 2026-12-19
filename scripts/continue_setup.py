"""Long tail after the first model and the small archive work.

Runs one model pull at a time, then the rest of the download queue.
Safe to start again: finished files and tested models are skipped.
"""

from __future__ import annotations

import os
import subprocess
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from kvpkg.config import load  # noqa: E402

ROOT = Path(load()["_root"])
PY = sys.executable


def run(script: str, args: list[str]) -> int:
    cmd = [PY, str(ROOT / "scripts" / script), *args]
    print(" ".join(cmd), flush=True)
    return subprocess.call(cmd)


def extract_llama() -> None:
    zips = list((ROOT / "portable" / "Windows").glob("*.zip"))
    dest = ROOT / "portable" / "Windows" / "llama.cpp"
    for archive in zips:
        marker = dest / archive.name
        if marker.exists():
            continue
        dest.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(archive) as handle:
            handle.extractall(dest)
        marker.write_text("extracted\n", encoding="utf-8")
    servers = list(dest.rglob("llama-server.exe")) if dest.exists() else []
    if not servers:
        return
    server = servers[0]
    bat = ROOT / "portable" / "Windows" / "START-LLAMA.bat"
    bat.write_text(
        "\r\n".join([
            "@echo off",
            "setlocal",
            f'set "SERVER={server}"',
            f'set "GGUF={ROOT / "portable" / "GGUF"}"',
            'set "MODEL="',
            'for /f "delims=" %%F in (\'dir /b /o:s "%GGUF%\\*.gguf"\') do (',
            "  if not defined MODEL set \"MODEL=%GGUF%\\%%F\"",
            ")",
            "if not defined MODEL (",
            "  echo No GGUF file is in portable\\GGUF yet.",
            "  pause",
            "  exit /b 1",
            ")",
            'echo Starting CPU llama-server with the smallest-listed GGUF.',
            'echo Close this window to stop it.',
            'start "" http://127.0.0.1:8089/',
            '"%SERVER%" -m "%MODEL%" --host 127.0.0.1 --port 8089 -c 2048 -ngl 0',
            "",
        ]),
        encoding="utf-8",
    )


def main() -> int:
    lock = ROOT / "logs" / "continue.lock"
    lock.parent.mkdir(parents=True, exist_ok=True)
    if lock.exists():
        try:
            pid = int(lock.read_text(encoding="utf-8").strip())
            os.kill(pid, 0)
            print(f"continue already running ({pid})")
            return 0
        except OSError:
            pass
    lock.write_text(str(os.getpid()), encoding="utf-8")
    try:
        run("acquire.py", ["--profile", "g1"])
        run("pull_models.py", ["--skip-tested"])
        run("acquire.py", ["--profile", "rest"])
        extract_llama()
        run("report.py", [])
        return 0
    finally:
        if lock.exists():
            lock.unlink()


if __name__ == "__main__":
    sys.exit(main())
