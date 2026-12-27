from __future__ import annotations

import json
import os
from pathlib import Path

APP_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = APP_DIR.parent
STATIC_DIR = APP_DIR / "界面资源"
CONFIG_DIR = APP_DIR / "配置"
HELPERS_DIR = APP_DIR / "辅助脚本"


def _pointer_file() -> Path:
    base = os.environ.get("AIMLOG_CONFIG_DIR")
    if not base:
        local = os.environ.get("LOCALAPPDATA")
        base = str(Path(local) / "AimLog") if local else str(Path.home() / ".aimlog")
    return Path(base) / "config.json"


def _read_pointer() -> dict:
    try:
        return json.loads(_pointer_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def _install_drive_root() -> str | None:
    """Return the drive root (for example ``C:\\``) where AimLog itself is installed."""
    try:
        anchor = Path(APP_DIR).anchor
    except (TypeError, ValueError):
        return None
    if len(anchor) >= 2 and anchor[1] == ":":
        return anchor
    return None


def default_data_dir() -> Path:
    """Default data/recording location: ``AimLog Data`` on the install drive.

    An explicit ``AIMLOG_DATA_DIR`` or a saved data_dir pointer (set by the
    "migrate data" action) still takes precedence in get_data_dir(). With no
    override, the default follows the drive the program itself lives on and is
    stable no matter which drive has more free space.
    """
    override = os.environ.get("AIMLOG_DATA_DIR")
    if override:
        return Path(override)
    root = _install_drive_root()
    if root:
        return Path(root) / "AimLog Data"
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "AimLog" / "Data"


def set_data_dir(path: str | os.PathLike) -> None:
    p = _pointer_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    payload = _read_pointer()
    payload["data_dir"] = str(Path(path).expanduser().resolve())
    p.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def get_data_dir(create: bool = True) -> Path:
    override = os.environ.get("AIMLOG_DATA_DIR")
    if override:
        out = Path(override)
    else:
        ptr = _read_pointer().get("data_dir")
        out = Path(ptr) if ptr else default_data_dir()
    if create:
        out.mkdir(parents=True, exist_ok=True)
    return out


def db_path() -> Path:
    return get_data_dir() / "aimlog.db"


def media_dir(kind: str = "") -> Path:
    p = get_data_dir() / "media" / kind if kind else get_data_dir() / "media"
    p.mkdir(parents=True, exist_ok=True)
    return p


def logs_dir() -> Path:
    p = get_data_dir() / "logs"
    p.mkdir(parents=True, exist_ok=True)
    return p


def backup_dir() -> Path:
    p = get_data_dir() / "backups"
    p.mkdir(parents=True, exist_ok=True)
    return p


def ptr_config_file() -> Path:
    return _pointer_file()
