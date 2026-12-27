from __future__ import annotations

import json
import logging
import os
import shutil
import sqlite3
import threading
import time
from pathlib import Path

from . import 路径 as paths

# 旧界面缓存由当前 Edge 进程占用，无法在切换指针的请求内直接删除。
# 指针切换成功后由后台线程关闭/重建 AimLog 专用窗口，再清理旧目录；失败的会留到下次启动重试。
_IGNORED_DIRS = {"ui-profile"}
_IGNORED_FILES = {".move.lock"}
_IGNORED_SUFFIXES = (".db-wal", ".db-shm")
_PENDING_NAME = "pending_data_cleanup.json"
_PENDING_LOCK = threading.Lock()
_CLEANUP_DELAY_SECONDS = 1.2


def _same_path(a: str | os.PathLike, b: str | os.PathLike) -> bool:
    return os.path.normcase(os.path.abspath(os.fspath(a))) == os.path.normcase(os.path.abspath(os.fspath(b)))


def _pending_file() -> Path:
    return paths.ptr_config_file().parent / _PENDING_NAME


def _load_pending() -> list[str]:
    try:
        raw = json.loads(_pending_file().read_text(encoding="utf-8"))
        if isinstance(raw, list):
            return [str(x) for x in raw if isinstance(x, str) and x.strip()]
    except (OSError, ValueError):
        pass
    return []


def _save_pending(items: list[str]) -> None:
    p = _pending_file()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_name(f"{p.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, p)


def _add_pending(path: Path) -> None:
    with _PENDING_LOCK:
        items = _load_pending()
        if not any(_same_path(x, path) for x in items):
            items.append(str(path))
            _save_pending(items)


def _discard_pending(path: Path) -> None:
    with _PENDING_LOCK:
        items = _load_pending()
        kept = [x for x in items if not _same_path(x, path)]
        if kept != items:
            _save_pending(kept)


def pending_cleanup_dirs() -> list[str]:
    with _PENDING_LOCK:
        return _load_pending()


def _manifest(root: Path) -> dict[str, int]:
    """列出 copytree 应复制的普通文件及大小，忽略当前界面缓存和 SQLite 临时文件。"""
    result: dict[str, int] = {}
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _IGNORED_DIRS]
        for name in filenames:
            if name in _IGNORED_FILES or name.endswith(_IGNORED_SUFFIXES):
                continue
            p = Path(dirpath) / name
            result[p.relative_to(root).as_posix()] = p.stat().st_size
    return result


def _verify_copy(manifest: dict[str, int], new: Path) -> None:
    """核对复制后的文件清单与大小，并检查 SQLite 数据库可读且结构完整。"""
    for rel, size in manifest.items():
        dst = new / rel
        if not dst.is_file():
            raise OSError(f"复制校验失败：缺少 {rel}")
        if dst.stat().st_size != size:
            raise OSError(f"复制校验失败：文件大小不一致 {rel}")
    db_file = new / "aimlog.db"
    if not db_file.is_file():
        raise OSError("复制校验失败：新目录缺少 aimlog.db")
    conn = sqlite3.connect(db_file.as_uri() + "?mode=ro", uri=True)
    try:
        row = conn.execute("PRAGMA quick_check").fetchone()
        if not row or row[0] != "ok":
            raise OSError("复制校验失败：新数据库完整性检查未通过")
    finally:
        conn.close()


def move_data_dir(new_dir: str) -> dict:
    """把整个数据目录复制到新的空目录，校验并切换指针；旧目录随后由清理流程删除。"""
    old = paths.get_data_dir(create=True).resolve()
    new = Path(new_dir).expanduser().resolve()
    if _same_path(old, new):
        raise ValueError("新目录和当前数据目录相同")
    if old.parent == old or new.parent == new:
        raise ValueError("不能把磁盘根目录作为数据目录")
    if new.is_relative_to(old) or old.is_relative_to(new):
        raise ValueError("新旧数据目录不能互相包含")
    if not (old / "aimlog.db").is_file():
        raise ValueError("当前数据目录缺少数据库，无法迁移")
    if new.exists():
        if not new.is_dir():
            raise ValueError("新数据目录位置不是文件夹")
        if any(new.iterdir()):
            raise ValueError("新数据目录必须是空文件夹或尚不存在，请换一个目录")

    new.mkdir(parents=True, exist_ok=True)
    lock = old / ".move.lock"
    lock.write_text("moving", encoding="utf-8")
    try:
        time.sleep(0.6)  # 让后台导入循环看到锁并暂停
        conn = sqlite3.connect(str(old / "aimlog.db"), timeout=30)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()
        manifest = _manifest(old)
        shutil.copytree(
            old,
            new,
            dirs_exist_ok=True,
            ignore=shutil.ignore_patterns("ui-profile", "*.db-wal", "*.db-shm", ".move.lock"),
        )
        _verify_copy(manifest, new)
        paths.set_data_dir(new)
        if not _same_path(paths.get_data_dir(create=False).resolve(), new):
            raise OSError("数据目录已写入设置，但被环境变量覆盖，未完成迁移")
        from . import 数据库 as db

        db.init_db()
        # 新数据目录已经校验并初始化成功，旧目录才进入待清理清单；即使后台清理被中断，
        # 下次启动也会从清单继续删除，而不会在迁移失败时误删唯一可用的副本。
        _add_pending(old)
        return {"ok": True, "moved": True, "data_dir": str(new), "old_dir": str(old)}
    finally:
        try:
            lock.unlink(missing_ok=True)
        except OSError:
            pass


def remove_old_data_dir(old_dir: str, *, attempts: int = 15, delay: float = 0.35) -> dict:
    """只删除已登记为迁移旧目录的文件夹；当前数据目录、根目录和嵌套关系一律拒绝。"""
    try:
        old = Path(old_dir).expanduser().resolve()
        current = paths.get_data_dir(create=False).resolve()
        trusted = any(_same_path(x, old) for x in pending_cleanup_dirs())
        if _same_path(old, current):
            return {"ok": False, "removed": False, "error": "旧目录仍是当前数据目录，未删除"}
        if old.parent == old or old.is_relative_to(current) or current.is_relative_to(old):
            return {"ok": False, "removed": False, "error": "旧目录与当前数据目录存在包含关系，未删除"}
        if not trusted:
            return {"ok": False, "removed": False, "error": "旧目录没有待清理登记，未删除"}
        if not old.exists():
            _discard_pending(old)
            return {"ok": True, "removed": True, "already_gone": True}
        last_error = ""
        ok = False
        for attempt in range(max(1, int(attempts))):
            try:
                shutil.rmtree(old)
                ok = True
                break
            except FileNotFoundError:
                ok = True
                break
            except OSError as exc:
                last_error = str(exc)
                if attempt + 1 < max(1, int(attempts)):
                    time.sleep(max(0.0, float(delay)))
        if ok and not old.exists():
            _discard_pending(old)
            return {"ok": True, "removed": True}
        return {"ok": False, "removed": False, "error": last_error or "旧目录仍存在"}
    except OSError as exc:
        return {"ok": False, "removed": False, "error": str(exc)}


def redirect_file_logging() -> bool:
    """把主日志的文件句柄改到当前数据目录，避免继续写旧盘并放掉旧目录占用。"""
    target = (paths.logs_dir() / "aimlog.log").resolve()
    root = logging.getLogger()
    changed = False
    for handler in list(root.handlers):
        if not isinstance(handler, logging.FileHandler):
            continue
        try:
            if _same_path(Path(handler.baseFilename), target):
                continue
            fmt = handler.formatter
            level = handler.level
            root.removeHandler(handler)
            handler.close()
            new_handler = logging.FileHandler(target, encoding="utf-8")
            if fmt is not None:
                new_handler.setFormatter(fmt)
            new_handler.setLevel(level)
            root.addHandler(new_handler)
            changed = True
        except Exception:
            logging.getLogger(__name__).exception("redirecting log file failed")
    return changed


def _finish_cleanup(old_dir: str, reopen_ui: bool) -> None:
    try:
        time.sleep(_CLEANUP_DELAY_SECONDS)
    except Exception:
        pass
    if reopen_ui:
        try:
            from . import 桌面 as desktop

            # 关闭使用旧 ui-profile 的 AimLog 专用 Edge 窗口，再用新目录缓存重新打开。
            # 该函数只匹配 AimLog 自己的窗口，不会动用户其它 Edge 窗口。
            desktop.on_theme_changed(None, delay=0.0)
        except Exception:
            logging.getLogger(__name__).exception("reopening UI after data move failed")
    result = remove_old_data_dir(old_dir)
    if result.get("removed"):
        logging.getLogger(__name__).info("旧数据目录已自动清理：%s", old_dir)
    else:
        logging.getLogger(__name__).warning("旧数据目录清理未完成，将在下次启动重试：%s（%s）", old_dir, result.get("error"))


def schedule_cleanup(old_dir: str, *, reopen_ui: bool = True) -> None:
    threading.Thread(
        target=_finish_cleanup,
        args=(old_dir, reopen_ui),
        name="aimlog-data-cleanup",
        daemon=True,
    ).start()


def cleanup_pending_old_dirs() -> list[dict]:
    """在启动时重试上次未清理完的旧目录（例如退出瞬间界面缓存还没释放）。"""
    results: list[dict] = []
    for raw in pending_cleanup_dirs():
        result = remove_old_data_dir(raw, attempts=4, delay=0.25)
        results.append({"path": raw, **result})
        if not result.get("removed"):
            logging.getLogger(__name__).warning("启动时清理旧数据目录未完成：%s（%s）", raw, result.get("error"))
    return results
