"""本机训练法包与练习复盘。

训练法包是放在数据目录 ``教练资料/*.json`` 的只读内容，不随公开安装包分发。
本模块只校验和读取它，不执行其中的任何代码，也不访问网络。
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import statistics
import unicodedata
import urllib.parse
from datetime import date
from pathlib import Path
from typing import Any

from . import 路径 as paths, 时间工具 as timeutil

GUIDE_SCHEMA = "aimlog.training_guide.v1"
GUIDE_DIRNAME = "教练资料"
MAX_GUIDE_BYTES = 256 * 1024
MAX_GUIDES = 12
_ID_RE = re.compile(r"^[a-z][a-z0-9_-]{1,39}$")
_TASK_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,29}$")
_GUIDE_GAMES = ("kovaaks", "aimlabs")
_MAX_GOOD = 500
_MAX_BAD = 500
_MAX_CUE = 200

# 教练示范视频精讲：独立 sidecar，不进训练法包、不进 AI 证据/指纹。
BREAKDOWN_SCHEMA = "aimlog.video_breakdown.v1"
BREAKDOWN_DIRNAME = "视频精讲"
BREAKDOWN_VIDEO_DIR = "视频"
BREAKDOWN_FRAME_DIR = "精讲图"
MAX_BREAKDOWN_BYTES = 128 * 1024
MAX_BREAKDOWN_CHAPTERS = 16
MAX_BREAKDOWN_FRAMES = 24
MAX_BREAKDOWN_FRAMES_PER_CHAPTER = 4
MAX_BREAKDOWN_COMPARISONS = 6
MAX_BREAKDOWN_PRESCRIPTION = 8
MAX_BREAKDOWN_BENCHMARKS = 6
_BREAKDOWN_VIDEO_EXTS = (".mp4", ".webm")
_BREAKDOWN_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp")
_BREAKDOWN_FRAME_KINDS = ("key", "good", "issue", "handcam", "strip")
_BREAKDOWN_BENCHMARK_KINDS = ("personal_best", "recent_median")


def _text(value: Any, field: str, max_len: int, *, required: bool = True, multiline: bool = False) -> str:
    if value is None:
        value = ""
    if not isinstance(value, str):
        raise ValueError(f"{field} 必须是文本")
    value = value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if not multiline:
        value = " ".join(value.split())
    if required and not value:
        raise ValueError(f"{field} 不能为空")
    if len(value) > max_len:
        raise ValueError(f"{field} 超过 {max_len} 个字符")
    return value


def _text_list(value: Any, field: str, *, min_items: int = 0, max_items: int = 12, max_len: int = 500) -> list[str]:
    if value is None:
        value = []
    if not isinstance(value, list):
        raise ValueError(f"{field} 必须是列表")
    if len(value) < min_items or len(value) > max_items:
        raise ValueError(f"{field} 数量必须在 {min_items}–{max_items} 之间")
    return [_text(item, f"{field}[{i + 1}]", max_len) for i, item in enumerate(value)]


def _validate_tasks(raw: Any) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= 8:
        raise ValueError("tasks 必须包含 1–8 个项目")
    tasks: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, item in enumerate(raw):
        if not isinstance(item, dict):
            raise ValueError(f"tasks[{i + 1}] 必须是对象")
        key = _text(item.get("key"), f"tasks[{i + 1}].key", 30)
        if not _TASK_KEY_RE.fullmatch(key) or key in seen:
            raise ValueError(f"tasks[{i + 1}].key 无效或重复")
        seen.add(key)
        game = item.get("game")
        if game not in _GUIDE_GAMES:
            raise ValueError(f"tasks[{i + 1}].game 无效")
        aliases = _text_list(item.get("aliases"), f"tasks[{i + 1}].aliases", min_items=1, max_items=8, max_len=120)
        tasks.append({
            "key": key,
            "label": _text(item.get("label"), f"tasks[{i + 1}].label", 80),
            "game": game,
            "aliases": aliases,
            "description": _text(item.get("description"), f"tasks[{i + 1}].description", 500, required=False),
        })
    return tasks


def _validate_routine(raw: Any, task_keys: set[str]) -> list[dict[str, Any]]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= 8:
        raise ValueError("routine 必须包含 1–8 个分组")
    blocks: list[dict[str, Any]] = []
    for i, block in enumerate(raw):
        label = f"routine[{i + 1}]"
        if not isinstance(block, dict):
            raise ValueError(f"{label} 必须是对象")
        raw_steps = block.get("steps")
        if not isinstance(raw_steps, list) or not 1 <= len(raw_steps) <= 16:
            raise ValueError(f"{label}.steps 必须包含 1–16 步")
        steps: list[dict[str, Any]] = []
        for j, step in enumerate(raw_steps):
            slabel = f"{label}.steps[{j + 1}]"
            if not isinstance(step, dict):
                raise ValueError(f"{slabel} 必须是对象")
            kind = step.get("kind")
            if kind == "rounds":
                task = step.get("task")
                if task not in task_keys:
                    raise ValueError(f"{slabel}.task 未知")
                count_raw = step.get("count", 1)
                if isinstance(count_raw, bool) or not isinstance(count_raw, int) or not 1 <= count_raw <= 999:
                    raise ValueError(f"{slabel}.count 必须是 1–999 的整数")
                steps.append({
                    "kind": "rounds",
                    "task": task,
                    "count": count_raw,
                    "note": _text(step.get("note"), f"{slabel}.note", 300, required=False),
                })
            elif kind == "rest":
                steps.append({"kind": "rest", "text": _text(step.get("text"), f"{slabel}.text", 80)})
            elif kind == "text":
                steps.append({"kind": "text", "text": _text(step.get("text"), f"{slabel}.text", 500, multiline=True)})
            else:
                raise ValueError(f"{slabel}.kind 无效")
        blocks.append({
            "title": _text(block.get("title"), f"{label}.title", 80),
            "subtitle": _text(block.get("subtitle"), f"{label}.subtitle", 300, required=False),
            "steps": steps,
        })
    return blocks


def _validate_weekly(raw: Any) -> dict[str, Any] | None:
    """每周清单是独立于日常处方的项目列表；只在包里提供时才做对照。"""
    if raw is None:
        return None
    if not isinstance(raw, dict):
        raise ValueError("weekly 必须是对象")
    items_raw = raw.get("items")
    if not isinstance(items_raw, list) or not 1 <= len(items_raw) <= 24:
        raise ValueError("weekly.items 必须包含 1–24 项")
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for i, item in enumerate(items_raw):
        label = f"weekly.items[{i + 1}]"
        if not isinstance(item, dict):
            raise ValueError(f"{label} 必须是对象")
        key = _text(item.get("key"), f"{label}.key", 30)
        if not _TASK_KEY_RE.fullmatch(key) or key in seen:
            raise ValueError(f"{label}.key 无效或重复")
        seen.add(key)
        game = item.get("game")
        if game not in _GUIDE_GAMES:
            raise ValueError(f"{label}.game 无效")
        aliases = _text_list(item.get("aliases"), f"{label}.aliases", min_items=1, max_items=8, max_len=120)
        count = item.get("count", 1)
        if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 99:
            raise ValueError(f"{label}.count 必须是 1–99 的整数")
        items.append({
            "key": key,
            "label": _text(item.get("label"), f"{label}.label", 80),
            "game": game,
            "aliases": aliases,
            "count": count,
        })
    return {
        "title": _text(raw.get("title"), "weekly.title", 80, required=False) or "每周清单",
        "playlist": _text(raw.get("playlist"), "weekly.playlist", 160, required=False),
        "note": _text(raw.get("note"), "weekly.note", 500, required=False, multiline=True),
        "items": items,
    }


def _validate_source_notes(raw: Any) -> list[dict[str, str]]:
    """可选：教练原话/原文长文本，供 AI 对照时直接参考，也方便在训练法页核对。"""
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 8:
        raise ValueError("source_notes 必须是最多 8 篇的列表")
    out: list[dict[str, str]] = []
    for i, item in enumerate(raw):
        label = f"source_notes[{i + 1}]"
        if not isinstance(item, dict):
            raise ValueError(f"{label} 必须是对象")
        text = _text(item.get("text"), f"{label}.text", 40000, multiline=True)
        out.append({
            "title": _text(item.get("title"), f"{label}.title", 100),
            "source": _text(item.get("source"), f"{label}.source", 160, required=False),
            "text": text,
        })
    return out


def _validate_principles(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 16:
        raise ValueError("principles 必须是最多 16 条")
    out: list[dict[str, Any]] = []
    for i, item in enumerate(raw):
        label = f"principles[{i + 1}]"
        if not isinstance(item, dict):
            raise ValueError(f"{label} 必须是对象")
        out.append({
            "title": _text(item.get("title"), f"{label}.title", 80),
            "summary": _text(item.get("summary"), f"{label}.summary", 600, required=False, multiline=True),
            "do": _text_list(item.get("do"), f"{label}.do", max_items=8, max_len=400),
            "avoid": _text_list(item.get("avoid"), f"{label}.avoid", max_items=8, max_len=400),
        })
    return out


def validate_pack(raw: Any) -> dict[str, Any]:
    """Validate and normalize one local training-guide document."""
    if not isinstance(raw, dict):
        raise ValueError("训练法包必须是 JSON 对象")
    if raw.get("schema") != GUIDE_SCHEMA:
        raise ValueError(f"schema 必须是 {GUIDE_SCHEMA}")
    guide_id = _text(raw.get("id"), "id", 40)
    if not _ID_RE.fullmatch(guide_id):
        raise ValueError("id 只能使用小写字母、数字、下划线和连字符")
    tasks = _validate_tasks(raw.get("tasks"))
    task_keys = {t["key"] for t in tasks}
    routine = _validate_routine(raw.get("routine"), task_keys)
    weekly = _validate_weekly(raw.get("weekly"))
    if "review" not in raw or not isinstance(raw.get("review"), dict):
        raise ValueError("review 必须是对象")
    rv = raw["review"]
    review = {
        "title": _text(rv.get("title"), "review.title", 80),
        "intro": _text(rv.get("intro"), "review.intro", 700, required=False, multiline=True),
        "steps": _text_list(rv.get("steps"), "review.steps", max_items=10, max_len=400),
    }
    grad_raw = raw.get("graduation")
    graduation: dict[str, Any] | None = None
    if grad_raw is not None:
        if not isinstance(grad_raw, dict):
            raise ValueError("graduation 必须是对象")
        items_raw = grad_raw.get("items")
        if not isinstance(items_raw, list) or len(items_raw) > 8:
            raise ValueError("graduation.items 必须是最多 8 项")
        items: list[dict[str, str]] = []
        for i, it in enumerate(items_raw):
            if not isinstance(it, dict):
                raise ValueError(f"graduation.items[{i + 1}] 必须是对象")
            task = _text(it.get("task"), f"graduation.items[{i + 1}].task", 30, required=False)
            if task and task not in task_keys:
                raise ValueError(f"graduation.items[{i + 1}].task 未知")
            items.append({
                "label": _text(it.get("label"), f"graduation.items[{i + 1}].label", 80),
                "value": _text(it.get("value"), f"graduation.items[{i + 1}].value", 80),
                "task": task,
            })
        graduation = {
            "title": _text(grad_raw.get("title"), "graduation.title", 80),
            "items": items,
            "note": _text(grad_raw.get("note"), "graduation.note", 500, required=False, multiline=True),
        }
    notes_raw = raw.get("notes") or []
    if not isinstance(notes_raw, list) or len(notes_raw) > 12:
        raise ValueError("notes 必须是最多 12 个分组")
    notes: list[dict[str, Any]] = []
    for i, sec in enumerate(notes_raw):
        if not isinstance(sec, dict):
            raise ValueError(f"notes[{i + 1}] 必须是对象")
        notes.append({
            "title": _text(sec.get("title"), f"notes[{i + 1}].title", 80),
            "items": _text_list(sec.get("items"), f"notes[{i + 1}].items", min_items=1, max_items=12, max_len=500),
        })
    return {
        "schema": GUIDE_SCHEMA,
        "id": guide_id,
        "version": _text(raw.get("version"), "version", 40),
        "title": _text(raw.get("title"), "title", 100),
        "subtitle": _text(raw.get("subtitle"), "subtitle", 160, required=False),
        "summary": _text(raw.get("summary"), "summary", 800, required=False, multiline=True),
        "notice": _text(raw.get("notice"), "notice", 400, required=False, multiline=True),
        "tasks": tasks,
        "routine": routine,
        "weekly": weekly,
        "routine_notes": _text_list(raw.get("routine_notes"), "routine_notes", max_items=10, max_len=300),
        "graduation": graduation,
        "principles": _validate_principles(raw.get("principles")),
        "source_notes": _validate_source_notes(raw.get("source_notes")),
        "review": review,
        "notes": notes,
        "limits": _text_list(raw.get("limits"), "limits", max_items=12, max_len=400),
        "sources": _text_list(raw.get("sources"), "sources", max_items=12, max_len=400),
    }


def load_pack(path: str | Path) -> dict[str, Any]:
    p = Path(path)
    try:
        size = p.stat().st_size
    except OSError as exc:
        raise ValueError(f"无法读取文件：{exc}") from exc
    if size > MAX_GUIDE_BYTES:
        raise ValueError(f"文件超过 {MAX_GUIDE_BYTES // 1024} KB")
    try:
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"不是有效的 UTF-8 JSON：{exc}") from exc
    return validate_pack(raw)


def discover_guides(data_dir: str | Path | None = None) -> tuple[list[dict[str, Any]], list[str]]:
    """Read valid packs from the data directory. Never creates or modifies files."""
    root = (Path(data_dir) if data_dir is not None else paths.get_data_dir(create=False)) / GUIDE_DIRNAME
    guides: list[dict[str, Any]] = []
    problems: list[str] = []
    if not root.is_dir():
        return guides, problems
    seen: set[str] = set()
    for p in sorted(root.glob("*.json")):
        if not p.is_file():
            continue
        try:
            guide = load_pack(p)
        except ValueError as exc:
            logging.getLogger(__name__).warning("本地训练法包 %s 未加载：%s", p.name, exc)
            problems.append(f"{p.name}：{exc}")
            continue
        if guide["id"] in seen:
            problems.append(f"{p.name}：id「{guide['id']}」和其他文件重复，已跳过")
            continue
        seen.add(guide["id"])
        guides.append(guide)
        if len(guides) >= MAX_GUIDES:
            break
    return guides, problems


def guide_summary(guide: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": guide["id"],
        "title": guide["title"],
        "subtitle": guide["subtitle"],
        "summary": guide["summary"],
        "version": guide["version"],
        "task_count": len(guide["tasks"]),
    }


def find_guide(guide_id: str, data_dir: str | Path | None = None) -> dict[str, Any] | None:
    guides, _ = discover_guides(data_dir)
    return next((g for g in guides if g["id"] == guide_id), None)


def _breakdown_dirs(data_dir: str | Path | None = None) -> tuple[Path, Path]:
    root = (Path(data_dir) if data_dir is not None else paths.get_data_dir(create=False)) / GUIDE_DIRNAME
    return root / BREAKDOWN_DIRNAME, root / BREAKDOWN_VIDEO_DIR


def _number(value: Any, field: str, *, minimum: float = 0.0, maximum: float = 3600.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} 必须是数字")
    out = float(value)
    if out != out or out in (float("inf"), float("-inf")):
        raise ValueError(f"{field} 必须是有限数字")
    if out < minimum or out > maximum:
        raise ValueError(f"{field} 必须在 {minimum}–{maximum} 之间")
    return round(out, 3)


def _asset_name(value: Any, field: str, exts: tuple[str, ...]) -> str:
    """只接受纯文件名；禁止路径分隔符、控制字符、隐藏/相对名与未允许的扩展名。"""
    name = _text(value, field, 80)
    if "/" in name or "\\" in name or ":" in name or name in (".", ".."):
        raise ValueError(f"{field} 只能是文件名，不能含路径")
    if name.startswith(".") or ".." in name or any(ord(c) < 32 for c in name):
        raise ValueError(f"{field} 文件名无效")
    if Path(name).suffix.lower() not in exts:
        raise ValueError(f"{field} 只允许 {'/'.join(exts)}")
    return name


def _validate_breakdown_practice(raw: Any, field: str, task_keys: set[str] | None) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"{field} 必须是对象")
    task = _text(raw.get("task"), f"{field}.task", 30)
    if not _TASK_KEY_RE.fullmatch(task):
        raise ValueError(f"{field}.task 无效")
    if task_keys is not None and task not in task_keys:
        raise ValueError(f"{field}.task 不在训练法包 tasks 中")
    rounds = raw.get("rounds")
    if rounds is not None:
        if isinstance(rounds, bool) or not isinstance(rounds, int) or not 1 <= rounds <= 99:
            raise ValueError(f"{field}.rounds 必须是 1–99 的整数")
    return {
        "task": task,
        "rounds": rounds,
        "cue": _text(raw.get("cue"), f"{field}.cue", 180, required=False, multiline=True),
        "done_when": _text(raw.get("done_when"), f"{field}.done_when", 240, required=False, multiline=True),
    }


def _validate_breakdown_frame(raw: Any, field: str) -> dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError(f"{field} 必须是对象")
    kind = raw.get("kind")
    if kind not in (None, "") and kind not in _BREAKDOWN_FRAME_KINDS:
        raise ValueError(f"{field}.kind 无效")
    return {
        "file": _asset_name(raw.get("file"), f"{field}.file", _BREAKDOWN_IMAGE_EXTS),
        "at": _number(raw["at"], f"{field}.at") if raw.get("at") is not None else None,
        "label": _text(raw.get("label"), f"{field}.label", 140, required=False),
        "kind": kind or None,
    }


def _validate_breakdown_stats(raw: Any) -> list[dict[str, str]]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > 8:
        raise ValueError("stats 必须是最多 8 项的列表")
    out: list[dict[str, str]] = []
    for i, item in enumerate(raw):
        label = f"stats[{i + 1}]"
        if not isinstance(item, dict):
            raise ValueError(f"{label} 必须是对象")
        out.append({
            "label": _text(item.get("label"), f"{label}.label", 28),
            "value": _text(item.get("value"), f"{label}.value", 28),
            "note": _text(item.get("note"), f"{label}.note", 100, required=False),
        })
    return out


def _validate_breakdown_benchmarks(raw: Any, task_keys: set[str] | None) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list) or len(raw) > MAX_BREAKDOWN_BENCHMARKS:
        raise ValueError(f"benchmarks 必须是最多 {MAX_BREAKDOWN_BENCHMARKS} 项的列表")
    out: list[dict[str, Any]] = []
    for i, item in enumerate(raw):
        label = f"benchmarks[{i + 1}]"
        if not isinstance(item, dict):
            raise ValueError(f"{label} 必须是对象")
        kind = _text(item.get("kind"), f"{label}.kind", 20, required=False)
        if kind and kind not in _BREAKDOWN_BENCHMARK_KINDS:
            raise ValueError(f"{label}.kind 无效")
        value = _text(item.get("value"), f"{label}.value", 28, required=False)
        task = _text(item.get("task"), f"{label}.task", 30, required=False)
        window: int | None = None
        if kind:
            if not task:
                raise ValueError(f"{label}.task 不能为空")
            if not _TASK_KEY_RE.fullmatch(task):
                raise ValueError(f"{label}.task 无效")
            if task_keys is not None and task not in task_keys:
                raise ValueError(f"{label}.task 不在训练法包 tasks 中")
            if kind == "recent_median":
                raw_window = item.get("window")
                if isinstance(raw_window, bool) or not isinstance(raw_window, int) or not 2 <= raw_window <= 100:
                    raise ValueError(f"{label}.window 必须是 2–100 的整数")
                window = raw_window
        elif not value:
            raise ValueError(f"{label}.value 不能为空")
        out.append({
            "label": _text(item.get("label"), f"{label}.label", 44),
            "value": value,
            "kind": kind or None,
            "task": task,
            "window": window,
            "note": _text(item.get("note"), f"{label}.note", 110, required=False),
        })
    return out


def validate_breakdown(raw: Any, guide: dict[str, Any] | None = None) -> dict[str, Any]:
    """校验一份可选的教练示范精讲 sidecar；与训练法包分离，不影响 guide 指纹或 AI 证据。"""
    if not isinstance(raw, dict):
        raise ValueError("视频精讲必须是 JSON 对象")
    if raw.get("schema") != BREAKDOWN_SCHEMA:
        raise ValueError(f"schema 必须是 {BREAKDOWN_SCHEMA}")
    guide_id = _text(raw.get("guide_id"), "guide_id", 40)
    if not _ID_RE.fullmatch(guide_id):
        raise ValueError("guide_id 只能使用小写字母、数字、下划线和连字符")
    task_keys: set[str] | None = None
    if guide is not None:
        if guide_id != guide.get("id"):
            raise ValueError(f"guide_id 与训练法包不一致（训练法 id={guide.get('id')}）")
        task_keys = {t["key"] for t in (guide.get("tasks") or [])}

    video_raw = raw.get("video")
    if not isinstance(video_raw, dict):
        raise ValueError("video 必须是对象")
    duration = _number(video_raw.get("duration"), "video.duration", minimum=1.0, maximum=3600.0)
    video: dict[str, Any] = {
        "file": _asset_name(video_raw.get("file"), "video.file", _BREAKDOWN_VIDEO_EXTS),
        "duration": duration,
        "width": None,
        "height": None,
        "fps": None,
        "has_audio": None,
        "poster": None,
        "source": _text(video_raw.get("source"), "video.source", 360, required=False, multiline=True),
    }
    for key in ("width", "height"):
        if video_raw.get(key) is not None:
            v = video_raw[key]
            if isinstance(v, bool) or not isinstance(v, int) or not 1 <= v <= 10000:
                raise ValueError(f"video.{key} 必须是 1–10000 的整数")
            video[key] = v
    if video_raw.get("fps") is not None:
        fps = video_raw["fps"]
        if isinstance(fps, bool) or not isinstance(fps, (int, float)) or not 1 <= fps <= 240:
            raise ValueError("video.fps 必须在 1–240 之间")
        video["fps"] = round(float(fps), 2)
    if video_raw.get("has_audio") is not None:
        if not isinstance(video_raw["has_audio"], bool):
            raise ValueError("video.has_audio 必须是布尔值")
        video["has_audio"] = video_raw["has_audio"]
    if video_raw.get("poster") is not None:
        video["poster"] = _asset_name(video_raw["poster"], "video.poster", _BREAKDOWN_IMAGE_EXTS)

    task = _text(raw.get("task"), "task", 30, required=False)
    if task:
        if not _TASK_KEY_RE.fullmatch(task):
            raise ValueError("task 无效")
        if task_keys is not None and task not in task_keys:
            raise ValueError("task 不在训练法包 tasks 中")

    chapters_raw = raw.get("chapters")
    if not isinstance(chapters_raw, list) or not 1 <= len(chapters_raw) <= MAX_BREAKDOWN_CHAPTERS:
        raise ValueError(f"chapters 必须包含 1–{MAX_BREAKDOWN_CHAPTERS} 章")
    chapters: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    frame_names: list[str] = []
    if video["poster"]:
        frame_names.append(video["poster"])
    prev_end = 0.0
    for i, item in enumerate(chapters_raw):
        label = f"chapters[{i + 1}]"
        if not isinstance(item, dict):
            raise ValueError(f"{label} 必须是对象")
        cid = _text(item.get("id"), f"{label}.id", 20)
        if not re.fullmatch(r"^[a-z0-9][a-z0-9_-]{0,19}$", cid) or cid in seen_ids:
            raise ValueError(f"{label}.id 无效或重复")
        seen_ids.add(cid)
        start = _number(item.get("start"), f"{label}.start", minimum=0.0, maximum=duration)
        end = _number(item.get("end"), f"{label}.end", minimum=0.0, maximum=duration)
        if start >= end:
            raise ValueError(f"{label} 的 start 必须小于 end")
        if start < prev_end:
            raise ValueError(f"{label} 与上一章重叠（start 应 ≥ 上一章 end）")
        prev_end = end
        frames_raw = item.get("frames") or []
        if not isinstance(frames_raw, list) or len(frames_raw) > MAX_BREAKDOWN_FRAMES_PER_CHAPTER:
            raise ValueError(f"{label}.frames 必须是最多 {MAX_BREAKDOWN_FRAMES_PER_CHAPTER} 张的列表")
        frames: list[dict[str, Any]] = []
        for j, fr in enumerate(frames_raw):
            f = _validate_breakdown_frame(fr, f"{label}.frames[{j + 1}]")
            if f["at"] is not None and not (start <= f["at"] <= end):
                raise ValueError(f"{label}.frames[{j + 1}].at 必须在 {start}–{end} 秒之间")
            frames.append(f)
            frame_names.append(f["file"])
        practice = None
        if item.get("practice") is not None:
            practice = _validate_breakdown_practice(item["practice"], f"{label}.practice", task_keys)
        chapters.append({
            "id": cid,
            "start": start,
            "end": end,
            "stage": _text(item.get("stage"), f"{label}.stage", 40, required=False),
            "title": _text(item.get("title"), f"{label}.title", 80),
            "focus": _text(item.get("focus"), f"{label}.focus", 1200, required=False, multiline=True),
            "look_for": _text_list(item.get("look_for"), f"{label}.look_for", max_items=6, max_len=180),
            "frames": frames,
            "practice": practice,
        })

    comparisons_raw = raw.get("comparisons") or []
    if not isinstance(comparisons_raw, list) or len(comparisons_raw) > MAX_BREAKDOWN_COMPARISONS:
        raise ValueError(f"comparisons 必须是最多 {MAX_BREAKDOWN_COMPARISONS} 组的列表")
    comparisons: list[dict[str, Any]] = []
    for i, item in enumerate(comparisons_raw):
        label = f"comparisons[{i + 1}]"
        if not isinstance(item, dict):
            raise ValueError(f"{label} 必须是对象")
        sides: dict[str, Any] = {}
        for side in ("left", "right"):
            raw_side = item.get(side)
            if not isinstance(raw_side, dict):
                raise ValueError(f"{label}.{side} 必须是对象")
            fname = _asset_name(raw_side.get("file"), f"{label}.{side}.file", _BREAKDOWN_IMAGE_EXTS)
            frame_names.append(fname)
            sides[side] = {
                "file": fname,
                "label": _text(raw_side.get("label"), f"{label}.{side}.label", 100, required=False),
            }
        comparisons.append({
            "title": _text(item.get("title"), f"{label}.title", 100),
            "left": sides["left"],
            "right": sides["right"],
            "note": _text(item.get("note"), f"{label}.note", 500, required=False, multiline=True),
        })

    prescription_raw = raw.get("prescription") or []
    if not isinstance(prescription_raw, list) or len(prescription_raw) > MAX_BREAKDOWN_PRESCRIPTION:
        raise ValueError(f"prescription 必须是最多 {MAX_BREAKDOWN_PRESCRIPTION} 项的列表")
    prescription: list[dict[str, Any]] = []
    for i, item in enumerate(prescription_raw):
        label = f"prescription[{i + 1}]"
        if not isinstance(item, dict):
            raise ValueError(f"{label} 必须是对象")
        p = _validate_breakdown_practice(item, label, task_keys)
        prescription.append({"title": _text(item.get("title"), f"{label}.title", 80), **p})

    unique_frames = list(dict.fromkeys(frame_names))
    if len(unique_frames) > MAX_BREAKDOWN_FRAMES:
        raise ValueError(f"关键帧总数不能超过 {MAX_BREAKDOWN_FRAMES}")

    return {
        "schema": BREAKDOWN_SCHEMA,
        "guide_id": guide_id,
        "version": _text(raw.get("version"), "version", 40),
        "title": _text(raw.get("title"), "title", 100),
        "subtitle": _text(raw.get("subtitle"), "subtitle", 160, required=False),
        "summary": _text(raw.get("summary"), "summary", 1000, required=False, multiline=True),
        "task": task,
        "video": video,
        "stats": _validate_breakdown_stats(raw.get("stats")),
        "benchmarks": _validate_breakdown_benchmarks(raw.get("benchmarks"), task_keys),
        "personal_note": _text(raw.get("personal_note"), "personal_note", 1600, required=False, multiline=True),
        "chapters": chapters,
        "comparisons": comparisons,
        "prescription_note": _text(raw.get("prescription_note"), "prescription_note", 800, required=False, multiline=True),
        "prescription": prescription,
        "limits": _text_list(raw.get("limits"), "limits", max_items=8, max_len=300),
    }


def load_breakdown(guide: dict[str, Any], data_dir: str | Path | None = None) -> tuple[dict[str, Any] | None, str | None]:
    """读取一份训练法的视频精讲 sidecar；不存在→(None, None)，坏文件→(None, 原因)。只读，不抛异常。"""
    bdir, _ = _breakdown_dirs(data_dir)
    p = bdir / f"{guide['id']}.json"
    try:
        if not p.is_file():
            return None, None
        if p.stat().st_size > MAX_BREAKDOWN_BYTES:
            raise ValueError(f"文件超过 {MAX_BREAKDOWN_BYTES // 1024} KB")
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
        return validate_breakdown(raw, guide), None
    except (OSError, UnicodeError, json.JSONDecodeError, ValueError) as exc:
        logging.getLogger(__name__).warning("本地视频精讲 %s 未加载：%s", p.name, exc)
        return None, f"{p.name}：{exc}"


def _declared_frames(breakdown: dict[str, Any]) -> set[str]:
    names = {f["file"] for c in breakdown["chapters"] for f in c["frames"]}
    for c in breakdown["comparisons"]:
        names.update((c["left"]["file"], c["right"]["file"]))
    if breakdown["video"].get("poster"):
        names.add(breakdown["video"]["poster"])
    return names


def breakdown_video_path(guide: dict[str, Any], breakdown: dict[str, Any], data_dir: str | Path | None = None) -> Path | None:
    _, vroot = _breakdown_dirs(data_dir)
    try:
        base = vroot.resolve()
        p = (base / breakdown["video"]["file"]).resolve()
        return p if p.is_relative_to(base) and p.is_file() else None
    except OSError:
        return None


def breakdown_frame_path(guide: dict[str, Any], breakdown: dict[str, Any], name: str, data_dir: str | Path | None = None) -> Path | None:
    if name not in _declared_frames(breakdown):
        return None
    _, vroot = _breakdown_dirs(data_dir)
    try:
        base = (vroot / BREAKDOWN_FRAME_DIR / guide["id"]).resolve()
        p = (base / name).resolve()
        return p if p.is_relative_to(base) and p.is_file() else None
    except OSError:
        return None


def breakdown_summary(breakdown: dict[str, Any]) -> dict[str, Any]:
    return {
        "title": breakdown["title"],
        "version": breakdown["version"],
        "chapter_count": len(breakdown["chapters"]),
        "duration_seconds": breakdown["video"]["duration"],
        "key_frame_count": len(_declared_frames(breakdown)),
    }


def _breakdown_task_project_ids(conn: sqlite3.Connection, guide: dict[str, Any], task_key: str) -> list[int]:
    task = next((t for t in guide["tasks"] if t["key"] == task_key), None)
    if task is None:
        return []
    projects = conn.execute("SELECT id, game, name FROM projects ORDER BY id").fetchall()
    return _guide_project_ids(projects, task["game"], task["aliases"])


def breakdown_benchmarks(conn: sqlite3.Connection, guide: dict[str, Any], breakdown: dict[str, Any]) -> list[dict[str, Any]]:
    """给 sidecar 里的动态对照项填入实时值（来自本机已确认的 completed 对局）。"""
    out: list[dict[str, Any]] = []
    cache: dict[str, list[float]] = {}
    for item in breakdown["benchmarks"]:
        row = dict(item)
        if row["kind"]:
            key = str(row["task"])
            if key not in cache:
                pids = _breakdown_task_project_ids(conn, guide, key)
                scores: list[float] = []
                if pids:
                    marks = ",".join("?" for _ in pids)
                    for r in conn.execute(
                        f"""SELECT r.score FROM rounds r
                            WHERE r.project_id IN ({marks}) AND r.status = 'complete'
                              AND r.score_state = 'confirmed' AND r.score IS NOT NULL
                            ORDER BY COALESCE(r.ended_at, r.started_at, r.local_date) ASC, r.id ASC""",
                        pids,
                    ):
                        scores.append(float(r["score"]))
                cache[key] = scores
            scores = cache[key]
            row["missing"] = not scores
            if not scores:
                row["value"] = "—"
                row["count"] = 0
            elif row["kind"] == "personal_best":
                row["value"] = f"{max(scores):.2f}"
                row["count"] = len(scores)
            else:
                window = int(row.get("window") or 20)
                recent = scores[-window:]
                row["value"] = f"{statistics.median(recent):.2f}"
                row["count"] = len(recent)
        out.append(row)
    return out


def public_breakdown(
    guide: dict[str, Any],
    breakdown: dict[str, Any],
    conn: sqlite3.Connection | None = None,
    data_dir: str | Path | None = None,
) -> dict[str, Any]:
    """给前端的视图：sidecar 内容 + 服务端白名单媒体 URL；不返回本机路径。"""
    out = {**breakdown, "video_url": None, "frames": {}, "available": False}
    if conn is not None:
        out["benchmarks"] = breakdown_benchmarks(conn, guide, breakdown)
    if breakdown_video_path(guide, breakdown, data_dir) is not None:
        out["video_url"] = f"/api/training-guides/{guide['id']}/video"
        out["available"] = True
    base = f"/api/training-guides/{guide['id']}/video/frame/"
    for name in sorted(_declared_frames(breakdown)):
        if breakdown_frame_path(guide, breakdown, name, data_dir) is not None:
            out["frames"][name] = base + urllib.parse.quote(name)
    return out


def normalize_project_name(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", str(value)).casefold().split())


def matched_tasks(conn: sqlite3.Connection, guide: dict[str, Any], today: str | None = None) -> list[dict[str, Any]]:
    """Attach matching local projects and factual round counts to the guide tasks."""
    today = today or timeutil.now_local().date().isoformat()
    projects = conn.execute("SELECT id, game, name FROM projects ORDER BY id").fetchall()
    out: list[dict[str, Any]] = []
    for task in guide["tasks"]:
        aliases = {normalize_project_name(a) for a in task["aliases"]}
        matches: list[dict[str, Any]] = []
        for p in projects:
            if p["game"] != task["game"] or normalize_project_name(p["name"]) not in aliases:
                continue
            stats = conn.execute(
                """SELECT COUNT(*) AS total_rounds,
                          COALESCE(SUM(CASE WHEN local_date = ? THEN 1 ELSE 0 END), 0) AS today_rounds,
                          MAX(local_date) AS last_round_date
                   FROM rounds WHERE project_id = ?""",
                (today, p["id"]),
            ).fetchone()
            matches.append({
                "id": int(p["id"]),
                "game": p["game"],
                "name": p["name"],
                "total_rounds": int(stats["total_rounds"] or 0),
                "today_rounds": int(stats["today_rounds"] or 0),
                "last_round_date": stats["last_round_date"],
            })
        out.append({**task, "projects": matches})
    return out


def _guide_project_ids(projects: list[sqlite3.Row], game: str, aliases: list[str]) -> list[int]:
    """Only exact (normalized) full project names in the same game count as a match."""
    wanted = {normalize_project_name(a) for a in aliases}
    return [int(p["id"]) for p in projects if p["game"] == game and normalize_project_name(p["name"]) in wanted]


def _count_rounds(conn: sqlite3.Connection, project_ids: list[int], start: str, end: str) -> int:
    if not project_ids:
        return 0
    marks = ",".join("?" for _ in project_ids)
    row = conn.execute(
        f"SELECT COUNT(*) AS n FROM rounds WHERE project_id IN ({marks}) AND local_date >= ? AND local_date <= ?",
        [*project_ids, start, end],
    ).fetchone()
    return int(row["n"] or 0)


def home_tasks(conn: sqlite3.Connection, guide: dict[str, Any], today: date | str | None = None) -> dict[str, Any]:
    """Project a guide's practice tasks onto the training home page.

    Read-only: nothing is written to goals/plans/rounds and no project is created.

    * Routine blocks that contain ``rounds`` steps are counted for **today** (local
      natural day); each step also carries the cumulative target up to that step.
    * The weekly checklist is counted for the current natural week (Mon–Sun).

    Counts use all imported rounds of exactly matched projects, the same basis as
    the guide's task counts and the weekly plans shown on the training page.
    """
    if today is None:
        today = timeutil.now_local().date()
    elif isinstance(today, str):
        today = date.fromisoformat(today)
    week_s, week_e = timeutil.week_bounds(today)
    today_s, week_s_s, week_e_s = today.isoformat(), week_s.isoformat(), week_e.isoformat()
    projects = conn.execute("SELECT id, game, name FROM projects ORDER BY id").fetchall()
    tasks_meta = {t["key"]: t for t in guide["tasks"]}

    routine_blocks: list[dict[str, Any]] = []
    for block in guide["routine"]:
        expected: dict[str, int] = {}
        steps: list[dict[str, Any]] = []
        for step in block["steps"]:
            if step["kind"] == "rounds":
                key = step["task"]
                count = int(step.get("count") or 1)
                expected[key] = expected.get(key, 0) + count
                steps.append({
                    "kind": "rounds",
                    "task": key,
                    "label": tasks_meta.get(key, {}).get("label", key),
                    "count": count,
                    "note": step.get("note", ""),
                })
            else:
                steps.append({"kind": step["kind"], "text": step.get("text", "")})
        if not expected:
            # Text-only blocks (for example the weekly checklist intro) are not daily tasks.
            continue
        task_rows: list[dict[str, Any]] = []
        for task in guide["tasks"]:
            key = task["key"]
            if key not in expected:
                continue
            pids = _guide_project_ids(projects, task["game"], task["aliases"])
            today_rounds = _count_rounds(conn, pids, today_s, today_s)
            week_rounds = _count_rounds(conn, pids, week_s_s, week_e_s)
            target = expected[key]
            task_rows.append({
                "task": key,
                "label": task["label"],
                "game": task["game"],
                "target": target,
                "today_rounds": today_rounds,
                "week_rounds": week_rounds,
                "project_found": bool(pids),
                "done_today": today_rounds >= target,
                "progress_today": round(min(100.0, today_rounds / target * 100.0), 1) if target else 0.0,
            })
        by_task = {t["task"]: t for t in task_rows}
        cumulative: dict[str, int] = {}
        for step in steps:
            if step["kind"] != "rounds":
                continue
            key = step["task"]
            cumulative[key] = cumulative.get(key, 0) + step["count"]
            task_row = by_task.get(key, {})
            today_rounds = task_row.get("today_rounds", 0)
            step["cumulative_target"] = cumulative[key]
            step["today_rounds"] = today_rounds
            step["project_found"] = task_row.get("project_found", False)
            step["done"] = today_rounds >= cumulative[key]
            step["progress"] = round(min(100.0, today_rounds / cumulative[key] * 100.0), 1) if cumulative[key] else 0.0
        routine_blocks.append({
            "title": block["title"],
            "subtitle": block.get("subtitle", ""),
            "steps": steps,
            "tasks": task_rows,
            "has_rounds": True,
            "rounds_today": sum(t["today_rounds"] for t in task_rows),
            "rounds_target": sum(t["target"] for t in task_rows),
            "tasks_done": sum(1 for t in task_rows if t["done_today"]),
            "tasks_total": len(task_rows),
            "done_today": bool(task_rows) and all(t["done_today"] for t in task_rows),
        })

    weekly_out: dict[str, Any] | None = None
    weekly = guide.get("weekly")
    if weekly:
        items: list[dict[str, Any]] = []
        for item in weekly["items"]:
            pids = _guide_project_ids(projects, item["game"], item["aliases"])
            rounds = _count_rounds(conn, pids, week_s_s, week_e_s)
            target = int(item["count"])
            done = min(rounds, target)
            items.append({
                "key": item["key"],
                "label": item["label"],
                "game": item["game"],
                "target": target,
                "rounds": rounds,
                "done": done,
                "project_found": bool(pids),
                "completed": rounds >= target,
                "progress": round(min(100.0, rounds / target * 100.0), 1) if target else 0.0,
            })
        weekly_out = {
            "title": weekly.get("title") or "每周清单",
            "playlist": weekly.get("playlist") or "",
            "note": weekly.get("note") or "",
            "items": items,
            "items_done": sum(1 for i in items if i["completed"]),
            "items_total": len(items),
            "rounds_done": sum(i["done"] for i in items),
            "rounds_target": sum(i["target"] for i in items),
            "all_completed": bool(items) and all(i["completed"] for i in items),
        }
    return {
        "guide_id": guide["id"],
        "title": guide["title"],
        "version": guide["version"],
        "today": today_s,
        "week_start": week_s_s,
        "week_end": week_e_s,
        "routine": routine_blocks,
        "weekly": weekly_out,
    }


def _round_video_ready(row: sqlite3.Row) -> bool:
    rel = row["video_path"]
    if row["video_state"] != "available" or not rel:
        return False
    p = Path(rel)
    if not p.is_absolute():
        p = paths.get_data_dir(create=False) / p
    try:
        return p.is_file()
    except OSError:
        return False


def _round_brief(row: sqlite3.Row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "game": row["game"],
        "project_name": row["project_name"],
        "local_date": row["local_date"],
        "ended_at": row["ended_at"],
        "score": row["score"],
        "score_state": row["score_state"],
        "video_available": _round_video_ready(row),
    }


def _round_by_id(conn: sqlite3.Connection, rid: int) -> sqlite3.Row | None:
    return conn.execute(
        """SELECT r.id, r.game, r.local_date, r.ended_at, r.score, r.score_state,
                  r.video_state, r.video_path, p.name AS project_name
           FROM rounds r JOIN projects p ON p.id = r.project_id WHERE r.id = ?""",
        (rid,),
    ).fetchone()


def eligible_rounds(conn: sqlite3.Connection, guide: dict[str, Any], *, limit: int = 150) -> list[dict[str, Any]]:
    """Available-video rounds from projects explicitly named by this guide."""
    project_ids = sorted({p["id"] for task in matched_tasks(conn, guide) for p in task["projects"]})
    if not project_ids:
        return []
    marks = ",".join("?" for _ in project_ids)
    rows = conn.execute(
        f"""SELECT r.id, r.game, r.local_date, r.ended_at, r.score, r.score_state,
                   r.video_state, r.video_path, p.name AS project_name
            FROM rounds r JOIN projects p ON p.id = r.project_id
            WHERE r.project_id IN ({marks}) AND r.video_state = 'available'
            ORDER BY COALESCE(r.ended_at, r.started_at, r.local_date) DESC, r.id DESC""",
        project_ids,
    ).fetchall()
    return [_round_brief(r) for r in rows if _round_video_ready(r)][:limit]


def list_reflections(conn: sqlite3.Connection, guide_id: str, *, limit: int = 100) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM training_reflections WHERE guide_id = ? ORDER BY local_date DESC, id DESC LIMIT ?",
        (guide_id, int(limit)),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        item = {k: row[k] for k in row.keys() if k not in ("best_round_id", "worst_round_id")}
        item["best_round_id"] = row["best_round_id"]
        item["worst_round_id"] = row["worst_round_id"]
        item["best_round"] = None
        if row["best_round_id"] is not None:
            rr = _round_by_id(conn, int(row["best_round_id"]))
            item["best_round"] = _round_brief(rr) if rr else None
        item["worst_round"] = None
        if row["worst_round_id"] is not None:
            rr = _round_by_id(conn, int(row["worst_round_id"]))
            item["worst_round"] = _round_brief(rr) if rr else None
        out.append(item)
    return out


def _parse_round_id(value: Any, field: str) -> int | None:
    if value in (None, ""):
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field} 无效")
    try:
        rid = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} 无效") from exc
    if rid <= 0:
        raise ValueError(f"{field} 无效")
    return rid


def save_reflection(
    conn: sqlite3.Connection,
    guide: dict[str, Any],
    body: dict[str, Any],
    reflection_id: int | None = None,
) -> int:
    """Create or update one review note. Raises ValueError for user-facing errors."""
    existing = None
    if reflection_id is not None:
        existing = conn.execute(
            "SELECT * FROM training_reflections WHERE id = ? AND guide_id = ?",
            (reflection_id, guide["id"]),
        ).fetchone()
        if existing is None:
            raise ValueError("这条复盘记录不存在")
    today = timeutil.now_local().date()
    local_date_raw = body.get("local_date")
    if not local_date_raw and existing is not None:
        local_date_raw = existing["local_date"]
    if not local_date_raw:
        local_date_raw = today.isoformat()
    try:
        local_date = date.fromisoformat(str(local_date_raw)).isoformat()
    except ValueError as exc:
        raise ValueError("复盘日期格式无效") from exc
    if local_date > today.isoformat():
        raise ValueError("复盘日期不能晚于今天")
    best_id = _parse_round_id(body.get("best_round_id"), "最好的一局")
    worst_id = _parse_round_id(body.get("worst_round_id"), "最差的一局")
    if best_id is not None and best_id == worst_id:
        raise ValueError("最好的一局和最差的一局不能选同一局")

    eligible = {r["id"] for r in eligible_rounds(conn, guide)}
    for rid, label, old in (
        (best_id, "最好的一局", existing["best_round_id"] if existing else None),
        (worst_id, "最差的一局", existing["worst_round_id"] if existing else None),
    ):
        if rid is not None and rid not in eligible and rid != old:
            if _round_by_id(conn, rid) is None:
                raise ValueError(f"{label}不存在")
            raise ValueError(f"{label}只能选择本训练法项目里仍有录像的对局")

    good = _text(body.get("good_point"), "打得好的片段", _MAX_GOOD, required=False, multiline=True)
    bad = _text(body.get("distracted_point"), "走神的片段", _MAX_BAD, required=False, multiline=True)
    cue = _text(body.get("next_cue"), "下次只盯一件事", _MAX_CUE, required=False, multiline=True)
    if not any((best_id, worst_id, good, bad, cue)):
        raise ValueError("至少记录一条复盘内容")
    now = timeutil.utc_now_iso()
    if existing is None:
        cur = conn.execute(
            """INSERT INTO training_reflections
               (guide_id, local_date, best_round_id, worst_round_id, good_point, distracted_point,
                next_cue, created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (guide["id"], local_date, best_id, worst_id, good, bad, cue, now, now),
        )
        rid_out = int(cur.lastrowid)
    else:
        conn.execute(
            """UPDATE training_reflections SET
               local_date = ?, best_round_id = ?, worst_round_id = ?, good_point = ?,
               distracted_point = ?, next_cue = ?, updated_at = ?
               WHERE id = ? AND guide_id = ?""",
            (local_date, best_id, worst_id, good, bad, cue, now, reflection_id, guide["id"]),
        )
        rid_out = int(reflection_id)
    conn.commit()
    return rid_out


def delete_reflection(conn: sqlite3.Connection, guide_id: str, reflection_id: int) -> bool:
    cur = conn.execute(
        "DELETE FROM training_reflections WHERE id = ? AND guide_id = ?",
        (reflection_id, guide_id),
    )
    conn.commit()
    return cur.rowcount > 0
