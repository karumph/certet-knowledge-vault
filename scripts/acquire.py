"""Resumable vault downloads. Re-running skips files that already match."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))
from kvpkg.config import load, read_json, write_json  # noqa: E402

UA = "KnowledgeVaultSetup/2.0 (offline-archive; local use)"
RESOLVE_KINDS = {
    "openstax",
    "html-collection",
    "page-pdfs",
    "zim-latest",
    "zim-choice",
    "zim-find",
    "huggingface",
    "github-apk",
    "github-asset",
    "llamacpp",
    "sqlite-docs",
}


def vault() -> Path:
    return Path(load()["_root"])


def log(message: str) -> None:
    line = datetime.now().strftime("%Y-%m-%d %H:%M:%S") + " " + message
    print(line, flush=True)
    path = vault() / "logs" / "acquire.log"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def manifest_path() -> Path:
    return vault() / "manifest.json"


def load_manifest() -> dict:
    data = read_json(manifest_path(), {"items": []}) or {"items": []}
    data.setdefault("items", [])
    return data


def save_manifest(data: dict) -> None:
    write_json(manifest_path(), data)
    lines = []
    for item in data["items"]:
        digest = item.get("sha256")
        dest = item.get("dest")
        if item.get("status") == "complete" and digest and dest:
            lines.append(f"{digest}  {dest}")
    (vault() / "checksums.sha256").write_text("\n".join(lines) + ("\n" if lines else ""), encoding="utf-8")


def merge_seed(data: dict) -> None:
    seed_path = Path(__file__).with_name("catalog_seed.json")
    seed = json.loads(seed_path.read_text(encoding="utf-8-sig"))
    by_id = {item["id"]: item for item in data["items"]}
    for item in seed["items"]:
        current = by_id.get(item["id"])
        if current is None:
            data["items"].append(dict(item))
            by_id[item["id"]] = data["items"][-1]
            continue
        if current.get("status") in {None, "", "pending"}:
            for key, value in item.items():
                if key not in {"status", "error", "attempts"}:
                    current.setdefault(key, value)


def pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    import ctypes

    handle = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return False
    ctypes.windll.kernel32.CloseHandle(handle)
    return True


def enter_lock() -> bool:
    path = vault() / "logs" / "acquire.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        info = read_json(path, {}) or {}
        if pid_alive(int(info.get("pid") or 0)):
            log(f"acquire already running as pid {info.get('pid')}")
            return False
        log("removing stale acquire lock")
    write_json(path, {"pid": os.getpid(), "started": datetime.now(timezone.utc).isoformat()})
    return True


def exit_lock() -> None:
    path = vault() / "logs" / "acquire.lock"
    info = read_json(path, {}) or {}
    if int(info.get("pid") or 0) == os.getpid() and path.exists():
        path.unlink()


def limits() -> tuple[int, int]:
    cfg = load()
    return int(cfg.get("budget_gb", 155)) * 1024**3, int(cfg.get("min_free_gb", 45)) * 1024**3


def disk_free() -> int:
    return shutil.disk_usage(vault()).free


def vault_used() -> int:
    total = 0
    root = vault()
    if not root.exists():
        return 0
    for dirpath, _dirs, files in os.walk(root, followlinks=False):
        for name in files:
            try:
                total += (Path(dirpath) / name).stat().st_size
            except OSError:
                pass
    return total


def paused() -> bool:
    return (vault() / "logs" / "acquire.pause").exists()


def http_get(url: str, limit: int = 8_000_000) -> tuple[bytes, str, str]:
    agents = [
        UA,
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    ]
    last_error: Exception | None = None
    for agent in agents:
        request = urllib.request.Request(url, headers={"User-Agent": agent, "Accept": "text/html,application/xhtml+xml,*/*"})
        try:
            with urllib.request.urlopen(request, timeout=90) as response:
                data = response.read(limit + 1)
                if len(data) > limit:
                    raise RuntimeError("response larger than expected for a page fetch")
                ctype = response.headers.get("Content-Type", "")
                final = response.geturl()
            return data, ctype, final
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code not in {403, 406}:
                raise
    if last_error:
        raise last_error
    raise RuntimeError("page fetch failed")


def head_length(url: str) -> int | None:
    try:
        out = subprocess.check_output(
            ["curl.exe", "-sI", "-L", "--max-time", "40", "-A", UA, url],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=50,
        )
    except Exception:
        return None
    length = None
    for line in out.splitlines():
        if line.lower().startswith("content-length:"):
            try:
                length = int(line.split(":", 1)[1].strip())
            except ValueError:
                pass
    return length


class LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "a":
            return
        href = dict(attrs).get("href")
        if href:
            self.hrefs.append(href)


def page_links(url: str, html: str) -> list[str]:
    parser = LinkParser()
    parser.feed(html)
    out = []
    for href in parser.hrefs:
        if href.startswith(("mailto:", "javascript:", "#")):
            continue
        out.append(urllib.parse.urljoin(url, href))
    return out


def looks_html(path: Path) -> bool:
    with path.open("rb") as handle:
        head = handle.read(400).lstrip().lower()
    return head.startswith(b"<!doctype html") or head.startswith(b"<html") or head.startswith(b"<head")


def magic_ok(path: Path, kind: str | None) -> bool:
    with path.open("rb") as handle:
        head = handle.read(16)
    if kind == "exe":
        return head.startswith(b"MZ")
    if kind == "zip":
        return head.startswith(b"PK")
    if kind == "zim":
        return head.startswith(b"ZIM")
    if kind == "pdf":
        return head.startswith(b"%PDF")
    if kind == "html":
        return looks_html(path)
    if kind == "gguf":
        return head.startswith(b"GGUF")
    return not looks_html(path)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def md5_file(path: Path) -> str:
    digest = hashlib.md5()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def status_write(item: dict, current: int) -> None:
    write_json(
        vault() / "logs" / "acquire-status.json",
        {
            "pid": os.getpid(),
            "id": item.get("id"),
            "title": item.get("title"),
            "bytes": current,
            "expected": item.get("bytes"),
            "updated": datetime.now(timezone.utc).isoformat(),
        },
    )


def fits(extra: int) -> tuple[bool, str]:
    budget, reserve = limits()
    free = disk_free()
    used = vault_used()
    if extra and free - extra < reserve:
        return False, f"would leave less than the {reserve} byte reserve on the vault disk"
    if extra and used + extra > budget:
        return False, f"would pass the {budget} byte vault budget"
    if free < reserve:
        return False, "vault disk is already under the free-space reserve"
    return True, ""


def download_file(item: dict) -> str:
    dest = vault() / item["dest"]
    dest.parent.mkdir(parents=True, exist_ok=True)
    partial = Path(str(dest) + ".partial")
    urls = item.get("urls") or ([item["url"]] if item.get("url") else [])
    if not urls:
        raise RuntimeError("no url")
    expected = item.get("bytes")
    if dest.exists() and dest.stat().st_size > 0:
        if expected and dest.stat().st_size != expected:
            log(f"{item['id']} exists but size differs; leaving it and not overwriting")
        elif magic_ok(dest, item.get("magic")):
            if item.get("sha256") and sha256_file(dest).lower() != item["sha256"].lower():
                raise RuntimeError("existing file hash does not match the publisher hash")
            item["bytes"] = dest.stat().st_size
            if not item.get("sha256") and dest.stat().st_size <= 2 * 1024**3:
                item["sha256"] = sha256_file(dest)
                item["hash_note"] = item.get("hash_note") or "local SHA-256"
            return "complete"
    ok, reason = fits(int(expected or item.get("max_bytes") or 0))
    if not ok and expected:
        item["status"] = "skipped"
        item["reason"] = reason
        return "skipped"
    last_error = "download failed"
    for url in urls:
        item["url"] = url
        log(f"GET {url}")
        cmd = ["curl.exe", "-L", "--fail", "--retry", "5", "--retry-delay", "3", "-A", UA]
        if partial.exists() and partial.stat().st_size > 0:
            cmd.extend(["-C", "-"])
        cmd.extend(["-o", str(partial), url])
        log_path = vault() / "logs" / f"curl-{item['id']}.log"
        with log_path.open("ab") as err:
            proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=err)
            last_size = -1
            stall = 0
            outcome = None
            while proc.poll() is None:
                if paused():
                    proc.kill()
                    outcome = "paused"
                    break
                size = partial.stat().st_size if partial.exists() else 0
                status_write(item, size)
                if size == last_size:
                    stall += 1
                else:
                    stall = 0
                    last_size = size
                if stall >= 180:
                    proc.kill()
                    outcome = "stalled"
                    break
                if disk_free() < limits()[1]:
                    proc.kill()
                    outcome = "budget"
                    break
                cap = item.get("max_bytes")
                if cap and size > cap:
                    proc.kill()
                    outcome = "too-large"
                    break
                time.sleep(5)
            if outcome == "paused":
                item["status"] = "pending"
                item["reason"] = "paused"
                return "paused"
            if outcome == "budget":
                item["status"] = "skipped"
                item["reason"] = "stopped to protect the free-space reserve"
                return "skipped"
            if outcome == "too-large":
                item["status"] = "skipped"
                item["reason"] = "file exceeded its size cap"
                if partial.exists():
                    partial.unlink()
                return "skipped"
            if outcome == "stalled":
                last_error = "transfer stalled"
                continue
            if proc.returncode != 0:
                last_error = f"curl exit {proc.returncode}"
                continue
        if not partial.exists() or partial.stat().st_size == 0:
            last_error = "empty file"
            continue
        if item.get("magic") == "html":
            if not looks_html(partial):
                last_error = "expected an HTML page"
                partial.unlink(missing_ok=True)
                continue
        elif looks_html(partial) and item.get("magic") != "html":
            last_error = "server returned an HTML page instead of the file"
            partial.unlink(missing_ok=True)
            continue
        elif item.get("magic") and not magic_ok(partial, item.get("magic")):
            last_error = f"file magic is not {item.get('magic')}"
            partial.unlink(missing_ok=True)
            continue
        if expected and partial.stat().st_size != expected:
            last_error = f"size {partial.stat().st_size} != {expected}"
            partial.unlink(missing_ok=True)
            continue
        if item.get("sha256"):
            digest = sha256_file(partial)
            if digest.lower() != item["sha256"].lower():
                last_error = "SHA-256 does not match"
                partial.unlink(missing_ok=True)
                continue
        elif item.get("md5"):
            digest = md5_file(partial)
            if digest.lower() != item["md5"].lower():
                last_error = "MD5 does not match"
                partial.unlink(missing_ok=True)
                continue
        else:
            item["sha256"] = sha256_file(partial)
            item["hash_note"] = item.get("hash_note") or "local SHA-256, not a publisher signature"
        partial.replace(dest)
        item["bytes"] = dest.stat().st_size
        item["retrieved_at"] = datetime.now(timezone.utc).isoformat()
        item.pop("error", None)
        return "complete"
    raise RuntimeError(last_error)


def add_item(data: dict, item: dict) -> None:
    if any(existing["id"] == item["id"] for existing in data["items"]):
        return
    data["items"].append(item)


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:80]


def resolve(item: dict, data: dict) -> None:
    kind = item["kind"]
    if kind == "openstax":
        resolve_openstax(item, data)
    elif kind == "html-collection":
        resolve_html_collection(item, data)
    elif kind == "page-pdfs":
        resolve_page_pdfs(item, data)
    elif kind == "zim-latest":
        resolve_zim_latest(item, data)
    elif kind == "zim-choice":
        resolve_zim_choice(item, data)
    elif kind == "zim-find":
        resolve_zim_find(item, data)
    elif kind == "huggingface":
        resolve_hf(item, data)
    elif kind == "github-apk":
        resolve_github_apk(item, data)
    elif kind == "github-asset":
        resolve_github_asset(item, data)
    elif kind == "llamacpp":
        resolve_llamacpp(item, data)
    elif kind == "sqlite-docs":
        resolve_sqlite(item, data)
    else:
        raise RuntimeError(f"unknown kind {kind}")


def resolve_openstax(item: dict, data: dict) -> None:
    books = []
    offset = 0
    while offset < 400:
        url = f"https://openstax.org/apps/cms/api/v2/pages/?type=books.Book&limit=20&offset={offset}"
        raw, _ctype, _final = http_get(url)
        payload = json.loads(raw.decode("utf-8", errors="replace"))
        batch = payload.get("items") or []
        if not batch:
            break
        books.extend(batch)
        offset += len(batch)
        if offset >= int((payload.get("meta") or {}).get("total_count") or offset):
            break

    def norm(text: str) -> str:
        return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()

    found = 0
    for title in item.get("titles") or []:
        match = next((book for book in books if norm(book.get("title", "")) == norm(title)), None)
        if not match:
            add_item(data, {
                "id": f"{item['id']}-missing-{slug(title)}",
                "title": title,
                "kind": "note",
                "status": "failed",
                "profile": item.get("profile"),
                "priority": item.get("priority", 40),
                "error": "OpenStax title was not in the current catalog",
                "license": item.get("license"),
            })
            continue
        detail_url = match["meta"]["detail_url"]
        detail_raw, _c, _f = http_get(detail_url)
        detail = json.loads(detail_raw.decode("utf-8", errors="replace"))
        pdfs = []

        def walk(node, key=""):
            if isinstance(node, dict):
                for child_key, child in node.items():
                    walk(child, child_key)
            elif isinstance(node, list):
                for child in node:
                    walk(child, key)
            elif isinstance(node, str) and ".pdf" in node.lower() and node.startswith("http"):
                pdfs.append((key, node))

        walk(detail)
        if not pdfs:
            add_item(data, {
                "id": f"openstax-{slug(title)}",
                "title": title,
                "kind": "note",
                "status": "failed",
                "profile": item.get("profile"),
                "priority": item.get("priority", 40),
                "error": "No PDF URL in the OpenStax book record",
                "license": item.get("license"),
            })
            continue
        pdfs.sort(key=lambda pair: (0 if "pdf" in pair[0].lower() else 1, len(pair[1])))
        url = pdfs[0][1]
        dest = f"{item.get('dest_dir','library/science')}/{slug(title)}.pdf"
        add_item(data, {
            "id": f"openstax-pdf-{slug(title)}",
            "title": title,
            "kind": "file",
            "profile": item.get("profile"),
            "priority": item.get("priority", 40),
            "url": url,
            "dest": dest,
            "license": item.get("license"),
            "magic": "pdf",
            "source_url": match["meta"].get("html_url"),
            "status": "pending",
        })
        found += 1
    item["status"] = "complete" if found else "failed"
    item["retrieved_at"] = datetime.now(timezone.utc).isoformat()
    if not found:
        item["error"] = "no OpenStax PDFs resolved"


def resolve_html_collection(item: dict, data: dict) -> None:
    raw, _ctype, final = http_get(item["url"])
    html = raw.decode("utf-8", errors="replace")
    host = urllib.parse.urlparse(final).netloc
    needle = item.get("include") or host
    links = []
    for link in page_links(final, html):
        if needle in link and urllib.parse.urlparse(link).netloc == host:
            links.append(link.split("#")[0])
    links = list(dict.fromkeys(links))[: int(item.get("max_pages") or 10)]
    if not links:
        links = [final]
    saved = 0
    for link in links:
        try:
            page, _c, page_url = http_get(link)
        except Exception as exc:
            log(f"skip page {link}: {exc}")
            continue
        name = slug(urllib.parse.urlparse(page_url).path) or f"page-{saved}"
        dest = f"{item['dest_dir']}/{name}.html"
        target = vault() / dest
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(page)
        add_item(data, {
            "id": f"{item['id']}-{slug(name)}",
            "title": name,
            "kind": "file",
            "profile": item.get("profile"),
            "priority": item.get("priority", 40),
            "url": page_url,
            "dest": dest,
            "license": item.get("license"),
            "status": "complete",
            "bytes": target.stat().st_size,
            "sha256": sha256_file(target),
            "magic": "html",
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
        })
        saved += 1
        text = page.decode("utf-8", errors="replace")
        for pdf in page_links(page_url, text):
            if pdf.lower().split("?")[0].endswith(".pdf"):
                add_item(data, {
                    "id": f"{item['id']}-pdf-{slug(Path(urllib.parse.urlparse(pdf).path).name)}",
                    "title": Path(urllib.parse.urlparse(pdf).path).name,
                    "kind": "file",
                    "profile": item.get("profile"),
                    "priority": item.get("priority", 40),
                    "url": pdf,
                    "dest": f"{item['dest_dir']}/{Path(urllib.parse.urlparse(pdf).path).name}",
                    "license": item.get("license"),
                    "magic": "pdf",
                    "status": "pending",
                })
    item["status"] = "complete" if saved else "failed"
    item["retrieved_at"] = datetime.now(timezone.utc).isoformat()
    if not saved:
        item["error"] = "no pages saved"


def resolve_page_pdfs(item: dict, data: dict) -> None:
    found = 0
    for url in item.get("urls") or []:
        try:
            raw, _c, final = http_get(url)
        except Exception as exc:
            log(f"{url} {exc}")
            continue
        html = raw.decode("utf-8", errors="replace")
        for link in page_links(final, html):
            if not link.lower().split("?")[0].endswith(".pdf"):
                continue
            name = Path(urllib.parse.urlparse(link).path).name
            add_item(data, {
                "id": f"{item['id']}-{slug(name)}",
                "title": name,
                "kind": "file",
                "profile": item.get("profile"),
                "priority": item.get("priority", 40),
                "url": link,
                "dest": f"{item['dest_dir']}/{name}",
                "license": item.get("license"),
                "magic": "pdf",
                "max_bytes": 80 * 1024 * 1024,
                "status": "pending",
            })
            found += 1
            if found >= int(item.get("max_files") or 8):
                break
        if found >= int(item.get("max_files") or 8):
            break
    item["status"] = "complete" if found else "failed"
    item["retrieved_at"] = datetime.now(timezone.utc).isoformat()
    if not found:
        item["error"] = "no direct PDF links on the publisher page"


def zim_names(catalog: str) -> list[str]:
    raw, _c, final = http_get(catalog, limit=5_000_000)
    html = raw.decode("utf-8", errors="replace")
    names = []
    for link in page_links(final, html):
        name = urllib.parse.urlparse(link).path.split("/")[-1]
        if name.endswith(".zim"):
            names.append(name)
    return list(dict.fromkeys(names))


def latest_name(names: list[str], pattern: str) -> str | None:
    matched = [name for name in names if pattern in name]
    if not matched:
        return None

    def stamp(name: str) -> str:
        found = re.findall(r"20\d\d-\d\d", name)
        return found[-1] if found else ""

    return sorted(matched, key=stamp)[-1]


def queue_zim(item: dict, data: dict, catalog: str, name: str) -> None:
    url = catalog.rstrip("/") + "/" + name
    dest = f"{item.get('dest_dir', 'archives')}/{name}"
    if (vault() / dest).exists():
        item["status"] = "complete"
        item["dest"] = dest
        item["bytes"] = (vault() / dest).stat().st_size
        return
    length = head_length(url)
    ok, reason = fits(int(length or 0))
    if length and not ok:
        item["status"] = "skipped"
        item["reason"] = f"{name} is {length} bytes; {reason}"
        item["url"] = url
        return
    add_item(data, {
        "id": f"zim-{slug(name)}",
        "title": name,
        "kind": "file",
        "profile": item.get("profile"),
        "priority": item.get("priority", 50),
        "url": url,
        "dest": dest,
        "bytes": length,
        "license": item.get("license"),
        "magic": "zim",
        "status": "pending",
    })
    item["status"] = "complete"
    item["resolved_to"] = name
    item["retrieved_at"] = datetime.now(timezone.utc).isoformat()


def resolve_zim_latest(item: dict, data: dict) -> None:
    names = zim_names(item["catalog"])
    name = latest_name(names, item["pattern"])
    if not name:
        raise RuntimeError("no matching ZIM in the catalog")
    existing = list((vault() / "archives").glob(item["pattern"] + "*.zim"))
    if existing:
        item["status"] = "complete"
        item["reason"] = f"already have {existing[0].name}"
        return
    queue_zim(item, data, item["catalog"], name)


def resolve_zim_choice(item: dict, data: dict) -> None:
    names = zim_names(item["catalog"])
    notes = []
    for pattern in item.get("patterns") or []:
        name = latest_name(names, pattern)
        if not name:
            notes.append(f"{pattern}: not in catalog")
            continue
        length = head_length(item["catalog"].rstrip("/") + "/" + name) or 0
        ok, reason = fits(length)
        if ok:
            notes.append(f"selected {name} ({length} bytes)")
            item["reason"] = "; ".join(notes)
            queue_zim(item, data, item["catalog"], name)
            return
        notes.append(f"skipped {name} ({length} bytes): {reason}")
    item["status"] = "skipped"
    item["reason"] = "; ".join(notes) or "no Wikipedia variant fit"


def resolve_zim_find(item: dict, data: dict) -> None:
    raw, _c, final = http_get("https://download.kiwix.org/zim/")
    folders = []
    for link in page_links(final, raw.decode("utf-8", errors="replace")):
        path = urllib.parse.urlparse(link).path
        if path.rstrip("/").split("/")[-1] and link.endswith("/"):
            folders.append(link)
    query = item["query"].lower()
    folders = [folder for folder in folders if query in folder.lower()]
    if not folders:
        item["status"] = "skipped"
        item["reason"] = f"no Kiwix folder matching {query}"
        return
    best = None
    for folder in folders:
        try:
            names = zim_names(folder)
        except Exception:
            continue
        english = [name for name in names if "_en" in name.lower()]
        pool = english or []
        if not pool:
            continue
        preferred = None
        for token in ("maxi", "nopic", "mini"):
            preferred = latest_name(pool, token)
            if preferred:
                break
        chosen = preferred or sorted(pool)[-1]
        best = (folder, chosen)
        break
    if not best:
        item["status"] = "skipped"
        item["reason"] = "no English ZIM found"
        return
    length = head_length(best[0].rstrip("/") + "/" + best[1]) or 0
    cap = int(item.get("max_bytes") or 0)
    if cap and length and length > cap:
        item["status"] = "skipped"
        item["reason"] = f"{best[1]} is {length} bytes, over the {cap} byte cap"
        return
    queue_zim(item, data, best[0], best[1])


def resolve_hf(item: dict, data: dict) -> None:
    url = f"https://huggingface.co/api/models/{item['repo']}"
    try:
        raw, _c, _f = http_get(url)
    except urllib.error.HTTPError as exc:
        if exc.code in {401, 403}:
            item["status"] = "pending"
            item["hold"] = True
            item["reason"] = "The model is gated. Accept the license on Hugging Face while online, then run RESUME.bat. GGUF remains the fallback."
            return
        raise
    payload = json.loads(raw.decode("utf-8", errors="replace"))
    if payload.get("gated") and not payload.get("siblings"):
        item["status"] = "pending"
        item["hold"] = True
        item["reason"] = "Gated Hugging Face model. Accept the license online, then resume. Not a blocker."
        return
    names = [sib.get("rfilename", "") for sib in payload.get("siblings") or []]
    want = item.get("want") or ""
    chosen = next((name for name in names if want in name and name.endswith((".gguf", ".litertlm", ".bin"))), None)
    if chosen is None:
        chosen = next((name for name in names if name.endswith((".gguf", ".litertlm"))), None)
    if not chosen:
        raise RuntimeError("no matching file in the model repo")
    file_url = f"https://huggingface.co/{item['repo']}/resolve/main/{urllib.parse.quote(chosen)}?download=true"
    dest = f"{item['dest_dir']}/{Path(chosen).name}"
    add_item(data, {
        "id": f"{item['id']}-file",
        "title": Path(chosen).name,
        "kind": "file",
        "profile": item.get("profile"),
        "priority": item.get("priority", 30),
        "url": file_url,
        "dest": dest,
        "license": item.get("license"),
        "magic": "gguf" if chosen.endswith(".gguf") else None,
        "source_url": f"https://huggingface.co/{item['repo']}",
        "status": "pending",
    })
    item["status"] = "complete"
    item["resolved_to"] = chosen


def github_release(repo: str) -> dict:
    raw, _c, _f = http_get(f"https://api.github.com/repos/{repo}/releases/latest")
    return json.loads(raw.decode("utf-8", errors="replace"))


def github_releases(repo: str) -> list[dict]:
    raw, _c, _f = http_get(f"https://api.github.com/repos/{repo}/releases?per_page=8")
    payload = json.loads(raw.decode("utf-8", errors="replace"))
    return payload if isinstance(payload, list) else []


def resolve_github_apk(item: dict, data: dict) -> None:
    release = github_release(item["repo"])
    assets = release.get("assets") or []
    apks = [asset for asset in assets if asset["name"].lower().endswith(".apk")]
    if not apks:
        names = ", ".join(asset["name"] for asset in assets[:12]) or "no assets"
        item["status"] = "pending"
        item["hold"] = True
        item["reason"] = f"No APK in {release.get('tag_name')}. Assets: {names}. Install from the store while it is online if needed."
        return

    def rank(asset: dict) -> tuple:
        name = asset["name"].lower()
        arm = 0 if ("arm64" in name or "aarch64" in name) else 1
        return (arm, asset.get("size") or 0)

    asset = sorted(apks, key=rank)[0]
    if asset.get("size") and asset["size"] > 400 * 1024 * 1024:
        item["status"] = "skipped"
        item["reason"] = f"APK {asset['name']} is larger than 400 MB"
        return
    add_item(data, {
        "id": f"{item['id']}-{slug(asset['name'])}",
        "title": asset["name"],
        "kind": "file",
        "profile": item.get("profile"),
        "priority": item.get("priority", 30),
        "url": asset["browser_download_url"],
        "dest": f"{item['dest_dir']}/{asset['name']}",
        "bytes": asset.get("size"),
        "license": item.get("license"),
        "magic": "zip" if asset["name"].endswith(".apk") else None,
        "status": "pending",
        "version": release.get("tag_name"),
    })
    item["status"] = "complete"
    item["resolved_to"] = asset["name"]
    item["version"] = release.get("tag_name")


def resolve_github_asset(item: dict, data: dict) -> None:
    release = github_release(item["repo"])
    assets = release.get("assets") or []
    chosen = None
    for needle in item.get("prefer") or []:
        chosen = next((asset for asset in assets if needle.lower() in asset["name"].lower()), None)
        if chosen:
            break
    if not chosen:
        item["status"] = "failed"
        item["error"] = "no matching release asset"
        return
    add_item(data, {
        "id": f"{item['id']}-{slug(chosen['name'])}",
        "title": chosen["name"],
        "kind": "file",
        "profile": item.get("profile"),
        "priority": item.get("priority", 40),
        "url": chosen["browser_download_url"],
        "dest": f"{item['dest_dir']}/{chosen['name']}",
        "bytes": chosen.get("size"),
        "license": item.get("license"),
        "magic": "pdf" if chosen["name"].lower().endswith(".pdf") else None,
        "status": "pending",
    })
    item["status"] = "complete"
    item["resolved_to"] = chosen["name"]


def resolve_llamacpp(item: dict, data: dict) -> None:
    # GitHub's "latest" release for this repo is a stub tag with no binaries.
    releases = github_releases(item["repo"]) or [github_release(item["repo"])]
    cpu = None
    release = {}
    seen = []
    for release in releases:
        assets = release.get("assets") or []
        seen.extend(asset["name"] for asset in assets[:8])

        def pick(pred, assets=assets) -> dict | None:
            matches = [asset for asset in assets if pred(asset["name"].lower()) and asset["name"].lower().endswith(".zip")]
            return sorted(matches, key=lambda asset: asset.get("size") or 0)[0] if matches else None

        cpu = pick(lambda name: "win" in name and "x64" in name and "cpu" in name and "arm64" not in name and "cuda" not in name)
        if cpu is None:
            cpu = pick(lambda name: "win" in name and "x64" in name and "arm64" not in name and "cuda" not in name)
        if cpu is not None:
            break
    if cpu is None:
        item["status"] = "failed"
        item["error"] = "no Windows CPU zip in the recent llama.cpp releases"
        item["reason"] = ", ".join(seen[:15])
        return
    add_item(data, {
        "id": "llamacpp-win-zip",
        "title": cpu["name"],
        "kind": "file",
        "profile": item.get("profile"),
        "priority": item.get("priority", 22),
        "url": cpu["browser_download_url"],
        "dest": f"portable/Windows/{cpu['name']}",
        "bytes": cpu.get("size"),
        "license": "MIT",
        "magic": "zip",
        "version": release.get("tag_name"),
        "status": "pending",
    })
    item["status"] = "complete"
    item["resolved_to"] = cpu["name"]
    item["version"] = release.get("tag_name")


def resolve_sqlite(item: dict, data: dict) -> None:
    raw, _c, final = http_get(item["url"])
    html = raw.decode("utf-8", errors="replace")
    match = re.search(r"href=\"([^\"]*sqlite-doc-[^\"]+\.zip)\"", html)
    if not match:
        # The download page puts the real path in a script, and the visible link is a placeholder.
        match = re.search(r"((?:20\d\d/)?sqlite-doc-\d+\.zip)", html)
    if not match:
        raise RuntimeError("sqlite doc zip not found")
    url = urllib.parse.urljoin(final, match.group(1))
    name = Path(urllib.parse.urlparse(url).path).name
    add_item(data, {
        "id": "sqlite-doc-zip",
        "title": name,
        "kind": "file",
        "profile": item.get("profile"),
        "priority": item.get("priority", 42),
        "url": url,
        "dest": f"{item['dest_dir']}/{name}",
        "license": item.get("license"),
        "magic": "zip",
        "status": "pending",
    })
    item["status"] = "complete"
    item["resolved_to"] = name


def wanted(item: dict, profile: str) -> bool:
    if item.get("hold"):
        return False
    if item.get("kind") == "note":
        return False
    if item.get("status") not in {None, "", "pending", "downloading"}:
        return False
    if profile == "all":
        return True
    return item.get("profile") == profile


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=["g1", "rest", "all"], default="g1")
    args = parser.parse_args()
    if not enter_lock():
        return 0
    try:
        data = load_manifest()
        merge_seed(data)
        for item in data["items"]:
            if item.get("status") == "downloading":
                item["status"] = "pending"
        save_manifest(data)
        log(f"profile {args.profile}")
        while not paused():
            data = load_manifest()
            pending = [item for item in data["items"] if wanted(item, args.profile)]
            pending.sort(key=lambda item: int(item.get("priority") or 100))
            if not pending:
                log("nothing left in this profile")
                break
            item = pending[0]
            if item.get("kind") in RESOLVE_KINDS:
                log(f"resolve {item['id']}")
                try:
                    resolve(item, data)
                    if item.get("status") in {None, "", "pending", "downloading"} and not item.get("hold"):
                        item["status"] = "failed"
                        item["error"] = "resolver finished without a result"
                    if item.get("status") == "complete":
                        item.pop("error", None)
                except Exception as exc:
                    item["attempts"] = int(item.get("attempts") or 0) + 1
                    item["error"] = str(exc)
                    item["status"] = "failed" if item["attempts"] >= 3 else "pending"
                    log(f"resolve failed {item['id']}: {exc}")
                save_manifest(data)
                continue
            if item.get("kind") == "html-page":
                item["magic"] = "html"
            item["status"] = "downloading"
            save_manifest(data)
            try:
                result = download_file(item)
                if result == "complete":
                    item["status"] = "complete"
                    log(f"complete {item['id']} {item.get('bytes')} bytes")
                elif result == "paused":
                    log("paused")
                    save_manifest(data)
                    return 0
                elif result == "skipped":
                    log(f"skipped {item['id']}: {item.get('reason')}")
            except Exception as exc:
                item["attempts"] = int(item.get("attempts") or 0) + 1
                item["error"] = str(exc)
                item["status"] = "failed" if item["attempts"] >= 3 else "pending"
                log(f"failed {item['id']}: {exc}")
            save_manifest(data)
        write_json(vault() / "logs" / "acquire-status.json", {"pid": None, "id": None, "updated": datetime.now(timezone.utc).isoformat()})
        return 0
    finally:
        exit_lock()


if __name__ == "__main__":
    sys.exit(main())
