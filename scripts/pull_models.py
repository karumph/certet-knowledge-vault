"""Pull and test local Ollama models one at a time. Never selects a cloud tag."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from kvpkg.config import load, write_json  # noqa: E402

ROOT = Path(load()["_root"])


def log(message: str) -> None:
    line = datetime.now().strftime("%H:%M:%S") + " " + message
    print(line, flush=True)
    path = ROOT / "logs" / "models.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def ollama_exe() -> str:
    found = shutil.which("ollama")
    if found:
        return found
    local = Path.home() / "AppData" / "Local" / "Programs" / "Ollama" / "ollama.exe"
    if local.exists():
        return str(local)
    raise SystemExit("Ollama is not installed")


def free_gb() -> float:
    return shutil.disk_usage(ROOT).free / 1024**3


def reserve_gb() -> float:
    return float(load().get("min_free_gb") or 45)


def run(cmd: list[str], timeout: int = 7200) -> subprocess.CompletedProcess:
    log(" ".join(cmd[:6]))
    return subprocess.run(
        cmd,
        text=True,
        capture_output=True,
        timeout=timeout,
        encoding="utf-8",
        errors="replace",
    )


def post(path: str, payload: dict) -> dict:
    cfg = load()
    host = cfg.get("ollama", {}).get("host") or "127.0.0.1:11434"
    data = json.dumps(payload).encode("utf-8")
    request = urllib.request.Request(
        f"http://{host}{path}",
        data=data,
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=600) as response:
        return json.loads(response.read().decode("utf-8"))


def unload(tag: str) -> None:
    try:
        post("/api/generate", {"model": tag, "keep_alive": 0})
    except Exception as exc:
        log(f"unload {tag}: {exc}")


def gpu() -> str:
    try:
        out = subprocess.check_output(
            ["nvidia-smi", "--query-gpu=memory.used,memory.total,utilization.gpu", "--format=csv,noheader"],
            text=True,
            timeout=20,
            encoding="utf-8",
            errors="replace",
        )
        return out.strip()
    except Exception as exc:
        return f"nvidia-smi unavailable: {exc}"


def ensure_image() -> Path:
    path = ROOT / "tests" / "vision-sample.png"
    if path.exists():
        return path
    import struct
    import zlib

    font = {
        "L": ["10000", "10000", "10000", "10000", "10000", "10000", "11111"],
        "E": ["11111", "10000", "10000", "11110", "10000", "10000", "11111"],
        "V": ["10001", "10001", "10001", "10001", "01010", "01010", "00100"],
        "R": ["11110", "10001", "10001", "11110", "10100", "10010", "10001"],
        "-": ["00000", "00000", "00000", "11111", "00000", "00000", "00000"],
        "4": ["00100", "01100", "10100", "11111", "00100", "00100", "00100"],
        "2": ["01110", "10001", "00001", "00010", "00100", "01000", "11111"],
    }
    text = "LEVER-42"
    scale = 8
    width, height = (len(text) * 6 * scale) + 16, (7 * scale) + 16
    rows = []
    for y in range(height):
        row = bytearray([0])
        for x in range(width):
            gx, gy = x - 8, y - 8
            on = False
            if 0 <= gx and 0 <= gy:
                cell, dy = divmod(gy, scale)
                col = gx // scale
                char_index, dx = divmod(col, 6)
                if char_index < len(text) and cell < 7 and dx < 5 and dy < scale:
                    glyph = font.get(text[char_index])
                    on = bool(glyph and glyph[cell][dx] == "1")
            row.extend((0, 0, 0) if on else (255, 255, 255))
        rows.append(bytes(row))
    raw = b"".join(rows)

    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    png = b"\x89PNG\r\n\x1a\n"
    png += chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
    png += chunk(b"IDAT", zlib.compress(raw, 9))
    png += chunk(b"IEND", b"")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(png)
    return path


def already_passed(tag: str) -> bool:
    path = ROOT / "logs" / "model-tests.jsonl"
    if not path.exists():
        return False
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        if row.get("tag") == tag and row.get("text_ok"):
            return True
    return False


def record(row: dict) -> None:
    path = ROOT / "logs" / "model-tests.jsonl"
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(row) + "\n")


def test_embed(tag: str) -> dict:
    started = time.time()
    response = post("/api/embed", {"model": tag, "input": "A lever multiplies force.", "keep_alive": 0})
    vectors = response.get("embeddings") or []
    dim = len(vectors[0]) if vectors and isinstance(vectors[0], list) else 0
    return {
        "tag": tag,
        "time": datetime.now(timezone.utc).isoformat(),
        "text_ok": dim > 8,
        "embed_dim": dim,
        "total_seconds": round(time.time() - started, 1),
        "gpu": gpu(),
        "vision": "not-applicable",
    }


def test_tag(tag: str, vision: bool) -> dict:
    started = time.time()
    response = post(
        "/api/chat",
        {
            "model": tag,
            "messages": [
                {"role": "user", "content": "In two short sentences, explain how a lever multiplies force."}
            ],
            "stream": False,
            "keep_alive": "1m",
            "think": False,
            "options": {"num_ctx": 2048, "num_predict": 400, "temperature": 0.2},
        },
    )
    text = ((response.get("message") or {}).get("content")) or ""
    eval_count = response.get("eval_count") or 0
    eval_duration = response.get("eval_duration") or 0
    speed = None
    if eval_count and eval_duration:
        speed = eval_count / (eval_duration / 1e9)
    row = {
        "tag": tag,
        "time": datetime.now(timezone.utc).isoformat(),
        "text_ok": len(text.strip()) > 20,
        "answer_preview": text.strip()[:400],
        "eval_count": eval_count,
        "tokens_per_second": speed,
        "load_duration": response.get("load_duration"),
        "total_seconds": round(time.time() - started, 1),
        "gpu": gpu(),
        "vision": "not-tested",
    }
    if vision:
        image = ensure_image()
        import base64

        try:
            vision_response = post(
                "/api/chat",
                {
                    "model": tag,
                    "messages": [{
                        "role": "user",
                        "content": "What code is printed in this image? Reply with the code only.",
                        "images": [base64.b64encode(image.read_bytes()).decode("ascii")],
                    }],
                    "stream": False,
                    "keep_alive": 0,
                    "think": False,
                    "options": {"num_ctx": 2048, "num_predict": 80},
                },
            )
            seen = ((vision_response.get("message") or {}).get("content") or "")
            row["vision"] = "pass" if "LEVER" in seen.upper() else "fail"
            row["vision_answer"] = seen.strip()[:200]
        except Exception as exc:
            row["vision"] = "unsupported"
            row["vision_error"] = str(exc)[:300]
    unload(tag)
    return row


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--only", default="")
    parser.add_argument("--skip-tested", action="store_true")
    args = parser.parse_args()
    cfg = load()
    exe = ollama_exe()
    models = cfg.get("models", {})
    tags = [args.only] if args.only else [models.get("first")] + list(models.get("chat") or [])
    embed = models.get("embedding")
    if embed and not args.only:
        tags.append(embed)
    # unique, keep order
    ordered = []
    for tag in tags:
        if tag and tag not in ordered:
            ordered.append(tag)
    vision_families = models.get("vision_families") or []
    estimates = models.get("estimates_gb") or {}
    fallbacks = models.get("fallbacks") or {}
    listed = run([exe, "list"], timeout=60)
    summary = []
    for tag in ordered:
        if "cloud" in tag.lower():
            log(f"refuse cloud tag {tag}")
            continue
        if args.skip_tested and already_passed(tag):
            log(f"already tested {tag}")
            summary.append({"tag": tag, "text_ok": True, "skipped": "already tested"})
            continue
        needed = float(estimates.get(tag) or 8)
        if free_gb() - needed < reserve_gb():
            log(f"skip {tag}: about {needed} GB would break the free-space reserve ({free_gb():.1f} GB free)")
            row = {"tag": tag, "text_ok": False, "status": "skipped", "reason": "disk reserve"}
            record(row)
            summary.append(row)
            continue
        candidates = [tag] + [item for item in fallbacks.get(tag, []) if "cloud" not in item.lower()]
        done = False
        for candidate in candidates:
            pull = run([exe, "pull", candidate])
            if pull.returncode != 0:
                log((pull.stderr or pull.stdout or "pull failed")[-500:])
                continue
            show = run([exe, "show", candidate, "--modelfile"], timeout=120)
            try:
                if "embed" in candidate.lower():
                    row = test_embed(candidate)
                else:
                    row = test_tag(candidate, any(candidate.startswith(prefix) for prefix in vision_families))
            except Exception as exc:
                row = {"tag": candidate, "text_ok": False, "error": str(exc)[:400]}
                unload(candidate)
            row["requested"] = tag
            row["substituted"] = candidate != tag
            row["show_head"] = (show.stdout or "")[:500]
            row["list_head"] = (listed.stdout or "")[:200]
            record(row)
            summary.append(row)
            done = True
            break
        if not done:
            row = {"tag": tag, "text_ok": False, "status": "failed", "reason": "pull failed"}
            record(row)
            summary.append(row)
    write_json(ROOT / "logs" / "model-summary.json", {"models": summary})
    return 0 if any(item.get("text_ok") for item in summary) or not summary else 1


if __name__ == "__main__":
    sys.exit(main())
