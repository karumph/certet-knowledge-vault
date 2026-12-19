"""Load the vault configuration.

Data always lives at config["vault_root"] (E:\\KnowledgeVault on this machine).
The code directory may be the OneDrive project until setup copies it onto E:.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

CODE_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_VAULT = Path(r"E:\KnowledgeVault")


def config_path() -> Path:
    env = os.environ.get("KV_CONFIG")
    if env:
        return Path(env)
    local = CODE_ROOT / "config.json"
    if local.exists():
        return local
    return DEFAULT_VAULT / "config.json"


def load() -> dict:
    path = config_path()
    cfg = json.loads(path.read_text(encoding="utf-8-sig"))
    root = Path(cfg.get("vault_root") or DEFAULT_VAULT)
    cfg["_root"] = str(root)
    cfg["_code_root"] = str(CODE_ROOT)
    cfg["_config_path"] = str(path)
    return cfg


def root_path(cfg: dict | None = None) -> Path:
    cfg = cfg or load()
    return Path(cfg["_root"])


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def read_json(path: Path, default=None):
    if not path.exists():
        return default
    return json.loads(path.read_text(encoding="utf-8-sig"))
