"""Write PROGRESS.md from the files and test logs that actually exist."""

from __future__ import annotations

import json
import shutil
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from kvpkg.config import load, read_json, write_json  # noqa: E402


def gb(n: int | None) -> str:
    if not n:
        return "0 GB"
    return f"{n / 1024**3:.2f} GB"


def main() -> int:
    cfg = load()
    root = Path(cfg["_root"])
    items = (read_json(root / "manifest.json", {"items": []}) or {}).get("items") or []
    tests = []
    log_path = root / "logs" / "model-tests.jsonl"
    if log_path.exists():
        for line in log_path.read_text(encoding="utf-8").splitlines():
            try:
                tests.append(json.loads(line))
            except json.JSONDecodeError:
                pass
    verify = read_json(root / "logs" / "verify-report.json", {}) or {}
    counts: dict[str, int] = {}
    for item in items:
        counts[item.get("status") or "pending"] = counts.get(item.get("status") or "pending", 0) + 1
    text_ok = [row for row in tests if row.get("text_ok")]
    zim = list((root / "archives").glob("*.zim")) if (root / "archives").exists() else []
    pdfs = list((root / "library").rglob("*.pdf")) if (root / "library").exists() else []
    pending = [item for item in items if item.get("status") in {"pending", "downloading", "partial"} and item.get("kind") != "note"]
    core = bool(text_ok) and bool(zim) and (bool(pdfs) or any(item.get("status") == "complete" and str(item.get("dest", "")).endswith((".pdf", ".html")) for item in items))
    readers_ok = bool(zim) and (bool(pdfs) or any(
        item.get("status") == "complete" and str(item.get("dest", "")).endswith((".pdf", ".html"))
        for item in items
    ))
    if verify.get("blocked"):
        overall = "BLOCKED"
    elif text_ok and readers_ok and not pending and verify.get("core_passed"):
        overall = "COMPLETE_ON_HOST"
    elif text_ok and readers_ok:
        overall = "USABLE_PARTIAL"
    else:
        overall = "IN_PROGRESS"
    if verify.get("blocked"):
        overall = "BLOCKED"
    disk = shutil.disk_usage(root if root.exists() else Path("E:/"))
    used = 0
    if root.exists():
        for path in root.rglob("*"):
            if path.is_file():
                try:
                    used += path.stat().st_size
                except OSError:
                    pass
    lines = [
        "# Knowledge Vault progress",
        "",
        f"Updated: {datetime.now().isoformat(timespec='seconds')}",
        "",
        f"**Host state:** `{overall}`",
        "",
        "Phone, tablet, and laptop packs are `PREPARED_NOT_TESTED` until those devices are checked in airplane mode. A pending large download keeps the desktop at `USABLE_PARTIAL` even when chat and search already work.",
        "",
        "## Where it lives",
        "",
        f"- Vault: `{root}`",
        f"- Project copy: `{cfg.get('source_root')}`",
        f"- App URL: http://127.0.0.1:{cfg.get('ports', {}).get('app', 8765)}/",
        f"- Kiwix: http://127.0.0.1:{cfg.get('ports', {}).get('kiwix', 8081)}/",
        f"- Disk free on the vault volume: {gb(disk.free)}",
        f"- Bytes under the vault folder: {gb(used)}",
        f"- Budget: {cfg.get('budget_gb')} GB, reserve {cfg.get('min_free_gb')} GB free",
        "",
        "## Hardware",
        "",
        f"- {cfg.get('hardware', {}).get('cpu')}",
        f"- {cfg.get('hardware', {}).get('gpu')} ({cfg.get('hardware', {}).get('vram_mib')} MiB, driver {cfg.get('hardware', {}).get('nvidia_driver')})",
        f"- {cfg.get('hardware', {}).get('disk_note')}",
        "",
        "## Downloads",
        "",
    ]
    for status, count in sorted(counts.items()):
        lines.append(f"- {status}: {count}")
    lines += ["", "| Status | Item | Note |", "|---|---|---|"]
    for item in sorted(items, key=lambda row: int(row.get("priority") or 999)):
        note = item.get("error") or item.get("reason") or item.get("resolved_to") or ""
        title = (item.get("title") or item.get("id") or "").replace("|", "/")
        lines.append(f"| {item.get('status')} | {title} | {str(note).replace('|', '/')} |")
    lines += ["", "## Model tests", ""]
    if not tests:
        lines.append("No model test has been recorded yet.")
    for row in tests:
        speed = row.get("tokens_per_second")
        speed_text = f"{speed:.1f} tok/s" if isinstance(speed, (int, float)) else "speed not measured"
        lines.append(
            f"- `{row.get('tag')}` text_ok={row.get('text_ok')} vision={row.get('vision')} {speed_text} gpu={row.get('gpu')}"
        )
    lines += [
        "",
        "## Acceptance",
        "",
        f"- Recorded verify file: `{verify.get('time', 'not run')}`",
        "- Live network isolation, reboot, and phone/tablet/laptop tests are manual. They are not marked passed.",
        "",
        "## Resume",
        "",
        "Double-click `RESUME.bat` in the vault. It continues pending downloads and does not repeat a file that already matches.",
        "Double-click `START.bat` or the Knowledge Vault desktop shortcut to open the local app.",
        "",
        cfg.get("wikipedia_policy") or "",
        "",
    ]
    text = "\n".join(lines)
    (root / "PROGRESS.md").write_text(text, encoding="utf-8")
    source = cfg.get("source_root")
    if source and Path(source).resolve() != root.resolve():
        Path(source, "PROGRESS.md").write_text(text, encoding="utf-8")
    write_json(root / "logs" / "state.json", {"overall": overall, "updated": datetime.now().isoformat(timespec="seconds")})
    print(overall)
    return 0


if __name__ == "__main__":
    sys.exit(main())
