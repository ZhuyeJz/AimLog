"""本机训练法包与练习复盘。

训练法包是放在数据目录 ``教练资料/*.json`` 的只读内容，不随公开安装包分发。
本模块只校验和读取它，不执行其中的任何代码，也不访问网络。
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import unicodedata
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
