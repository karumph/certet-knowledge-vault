"""Portable pack plans. Manifests stay in the vault; bytes are copied only on export."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

from .config import load, root_path

PROFILES = {
    "minimal": 5 * 1024**3,
    "standard": 25 * 1024**3,
    "expanded": 100 * 1024**3,
}

FAT32_LIMIT = 4 * 1024**3 - 1024


def _files(folder: Path, patterns: tuple[str, ...]) -> list[Path]:
    if not folder.exists():
        return []
    found = []
    for pattern in patterns:
        found.extend(path for path in folder.glob(pattern) if path.is_file() and not path.name.endswith(".partial"))
    return found


def _add(plan: list[dict], path: Path, role: str, vault: Path) -> None:
    if not path.exists() or not path.is_file():
        return
    rel = str(path.resolve().relative_to(vault.resolve()))
    if any(item["source"] == rel for item in plan):
        return
    plan.append({"source": rel, "bytes": path.stat().st_size, "role": role})


def build_plan(profile: str) -> dict:
    if profile not in PROFILES:
        raise ValueError("profile must be minimal, standard, or expanded")
    cfg = load()
    vault = root_path(cfg)
    budget = PROFILES[profile]
    plan: list[dict] = []
    missing = []

    def room() -> int:
        return budget - sum(item["bytes"] for item in plan)

    def consider(path: Path, role: str, required: bool = False) -> bool:
        if not path.exists() or not path.is_file():
            if required:
                missing.append({"path": str(path), "role": role})
            return False
        size = path.stat().st_size
        if size > room():
            missing.append({"path": str(path.relative_to(vault)), "role": role, "reason": "over remaining pack budget", "bytes": size})
            return False
        _add(plan, path, role, vault)
        return True

    guides = [
        vault / "README.md",
        vault / "portable" / "Android" / "SETUP.md",
        vault / "portable" / "iOS" / "SETUP_CHECKLIST.md",
        vault / "portable" / "Windows" / "README.md",
        vault / "docs" / "PAPER_BOOKS.md",
    ]
    for guide in guides:
        consider(guide, "instructions")

    ggufs = sorted(_files(vault / "portable" / "GGUF", ("*.gguf",)), key=lambda path: path.stat().st_size)
    if not ggufs:
        missing.append({"path": "portable/GGUF", "role": "portable model", "reason": "no GGUF downloaded yet"})
    else:
        if profile == "minimal":
            consider(ggufs[0], "portable-model", required=True)
        elif profile == "standard":
            for path in ggufs[:2]:
                consider(path, "portable-model")
        else:
            for path in ggufs:
                consider(path, "portable-model")

    llama = list((vault / "portable" / "Windows").rglob("llama-server.exe"))
    if llama:
        # Copy the whole extracted runtime folder if it fits, else the exe only.
        runtime = llama[0].parent
        size = sum(p.stat().st_size for p in runtime.rglob("*") if p.is_file())
        if size <= room():
            for path in runtime.rglob("*"):
                if path.is_file():
                    _add(plan, path, "llama.cpp", vault)
        else:
            consider(llama[0], "llama.cpp")
    else:
        missing.append({"path": "portable/Windows", "role": "llama.cpp", "reason": "Windows CPU runtime not present yet"})

    library = vault / "library"
    order = ["medicine", "survival", "agriculture", "engineering", "science", "computing", "mathematics", "general", "history"]
    if profile == "minimal":
        order = ["medicine", "survival", "agriculture"]
    elif profile == "standard":
        order = ["medicine", "survival", "agriculture", "engineering", "science"]
    for category in order:
        folder = library / category
        files = sorted(_files(folder, ("*.pdf", "*.epub", "*.html", "*.htm", "*.txt", "*.md")), key=lambda p: p.stat().st_size)
        for path in files:
            if path.stat().st_size > room():
                continue
            consider(path, f"library-{category}")

    zims = sorted(_files(vault / "archives", ("*.zim",)), key=lambda path: path.stat().st_size)
    for path in zims:
        name = path.name.lower()
        if profile == "minimal" and "medicine" not in name and "100_full" not in name:
            continue
        if profile == "standard" and "all_maxi" in name:
            continue
        consider(path, "zim")

    if profile != "minimal":
        for path in _files(vault / "maps", ("*.*",)):
            if path.suffix.lower() in {".pbf", ".zip", ".pdf", ".geojson"}:
                consider(path, "map")
        apk_dir = vault / "portable" / "Android" / "APKs"
        for path in _files(apk_dir, ("*.apk", "*.zip")):
            consider(path, "android-apk")

    total = sum(item["bytes"] for item in plan)
    return {
        "profile": profile,
        "budget_bytes": budget,
        "total_bytes": total,
        "fits_budget": total <= budget,
        "files": plan,
        "missing": missing,
        "note": "This is a measured plan of files that exist now. It is not a completed copy until you export.",
    }


def _filesystem(dest: Path) -> str:
    anchor = dest.anchor
    if len(anchor) < 2 or not anchor[0].isalpha():
        return ""
    letter = anchor[0]
    import subprocess

    try:
        out = subprocess.check_output(
            [
                "powershell",
                "-NoProfile",
                "-Command",
                f"(Get-CimInstance Win32_LogicalDisk -Filter \"DeviceID='{letter}:'\").FileSystem",
            ],
            text=True,
            timeout=20,
        )
        return out.strip()
    except Exception:
        return ""


def export_plan(profile: str, destination: str) -> dict:
    plan = build_plan(profile)
    dest = Path(destination).expanduser()
    if not str(dest).strip():
        raise ValueError("destination is required")
    vault = root_path().resolve()
    try:
        dest_resolved = dest.resolve()
    except Exception:
        dest_resolved = dest
    if dest_resolved == vault or vault in dest_resolved.parents:
        raise ValueError("export destination must be outside the vault")
    if "windows" in str(dest_resolved).lower() and str(dest_resolved).lower().startswith("c:\\windows"):
        raise ValueError("refusing a Windows system directory")
    dest.mkdir(parents=True, exist_ok=True)
    usage = __import__("shutil").disk_usage(dest)
    if usage.free < plan["total_bytes"] + 1024**3:
        raise ValueError(
            f"destination has {usage.free} bytes free; the pack needs {plan['total_bytes']} plus 1 GB margin"
        )
    fs = _filesystem(dest)
    too_big = [item for item in plan["files"] if item["bytes"] >= FAT32_LIMIT]
    if fs.upper() == "FAT32" and too_big:
        raise ValueError(
            "destination is FAT32 and the pack contains a file of 4 GB or larger. "
            "Use NTFS or exFAT. This tool will not format a drive."
        )
    copied = []
    for item in plan["files"]:
        src = vault / item["source"]
        target = dest / item["source"]
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, target)
        if target.stat().st_size != item["bytes"]:
            raise IOError(f"size mismatch after copy: {item['source']}")
        digest = None
        if item["bytes"] <= 512 * 1024**2:
            digest = _sha256(target)
        copied.append({**item, "sha256": digest, "copied": True})
    from .config import write_json

    manifest = {
        "profile": profile,
        "destination": str(dest),
        "filesystem": fs,
        "total_bytes": plan["total_bytes"],
        "budget_bytes": plan["budget_bytes"],
        "files": copied,
        "missing": plan["missing"],
    }
    write_json(vault / "portable" / "packs" / f"{profile}.json", manifest)
    write_json(dest / "PACK.json", manifest)
    return manifest


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()
