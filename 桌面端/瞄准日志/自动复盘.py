"""自动复盘：按训练计划自动打包最近 N 局交给 DeepSeek 复盘。

规则：
- 默认关闭；开启后由后台循环按当前模式触发——``project`` 按项目分别触发（可多条规则），
  ``all`` 把所有项目合并成一条规则；同一时间只激活当前模式的规则，避免项目规则与全局
  规则重叠导致重复扣费。
- 只统计 ``rounds.status = 'complete'`` 的对局；``watermark_round_id`` 记录已消费到的
  最新 round id。新建规则、规则关→开、主开关关→开、切换模式时把相关 watermark 重置到
  当前 scope 最大 round id，避免历史对局补触发。
- 某条规则积压的已完成对局 ≥ N 时，取最近 N 局（``pending[-N:]``）作为一批；更早积压的
  计入 ``skipped_before`` 并一并消费。失败不自动重试（避免重复扣费），由用户在报告里手动
  重新生成。
- 默认只在 DeepSeek 空闲时段（约 5 折）触发，录制中/游戏在前台时等待；缺 Key/模型目录/
  启用规则时不触发。模型与推理强度沿用 AI 复盘页当前选择，可选结合本机训练法包。
"""
from __future__ import annotations

import logging
import sqlite3
import threading
from typing import Any

from . import AI复盘 as ai, 对比复盘 as group_ai, 数据库 as db, 时间工具 as timeutil, 训练法 as guides, 峰谷价

AUTO_MIN_ROUNDS = 2
AUTO_MAX_ROUNDS = group_ai.MAX_AUTO_ROUNDS
ALL_SCOPE_NAME = "全部项目"
_MODES = ("project", "all")
_SOURCES = ("manual", "guide")
_SETTING_KEYS = {
    "enabled": "auto_review_enabled",
    "mode": "auto_review_mode",
    "offpeak_only": "auto_review_offpeak_only",
    "use_guide": "auto_review_use_guide",
    "guide_id": "auto_review_guide_id",
}
_YES = ("1", "true", "yes", "on", "是", "开")

# 后台循环与设置/规则/导入写入共用一把模块级可重入锁：串行触发，避免同时检查或一边改
# 设置一边触发导致 watermark 被重复消费。
_lock = threading.RLock()


# ------------------------------------------------------------------ 基础解析

def _to_int(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value) if value.is_integer() else None
    if isinstance(value, str):
        s = value.strip()
        if s and (s.isdigit() or (s[0] in "+-" and s[1:].isdigit())):
            return int(s)
    return None


def _as_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        return value.strip().lower() in _YES
    return bool(value)


# ------------------------------------------------------------------ 设置 / 训练法

def get_settings(conn: sqlite3.Connection) -> dict[str, Any]:
    mode = str(db.get_setting(conn, "auto_review_mode", "project") or "project").strip().lower()
    if mode not in _MODES:
        mode = "project"
    guide_id = str(db.get_setting(conn, "auto_review_guide_id", "") or "").strip() or None
    return {
        "enabled": db.get_setting_bool(conn, "auto_review_enabled", False),
        "mode": mode,
        "offpeak_only": db.get_setting_bool(conn, "auto_review_offpeak_only", True),
        "use_guide": db.get_setting_bool(conn, "auto_review_use_guide", True),
        "guide_id": guide_id,
    }


def resolve_guide(conn: sqlite3.Connection, guide_id: Any = None) -> dict[str, Any] | None:
    """按设置/指定 id 读取训练法：空取第一个；指定 id 不存在时回退第一个；无包返回 None。"""
    items, _ = guides.discover_guides()
    if not items:
        return None
    gid = str(guide_id or "").strip()
    if gid:
        found = next((g for g in items if g["id"] == gid), None)
        if found is not None:
            return found
    return items[0]


def guide_options(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    items, _ = guides.discover_guides()
    return [ai.guide_brief(g) for g in items if ai.guide_brief(g)]


def guide_suggestions(conn: sqlite3.Connection, guide: dict[str, Any] | None) -> list[dict[str, Any]]:
    """从训练法每日 routine 的 kind='rounds' 步骤推导每项建议局数。

    同一 task 有多步时取单步最大 count（不是求和）；只导入同游戏、完整项目名
    NFKC+casefold 精确匹配到本地项目的 task；weekly 清单不导入。
    """
    if not isinstance(guide, dict):
        return []
    counts: dict[str, int] = {}
    for block in guide.get("routine") or []:
        if not isinstance(block, dict):
            continue
        for step in block.get("steps") or []:
            if not isinstance(step, dict) or step.get("kind") != "rounds":
                continue
            key = str(step.get("task") or "")
            count = _to_int(step.get("count"))
            if not key or count is None or count <= 0:
                continue
            counts[key] = max(counts.get(key, 0), count)
    if not counts:
        return []
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    for task in guides.matched_tasks(conn, guide):
        key = str(task.get("key") or "")
        if key not in counts:
            continue
        every_n = max(AUTO_MIN_ROUNDS, min(AUTO_MAX_ROUNDS, int(counts[key])))
        for proj in task.get("projects") or []:
            pid = int(proj["id"])
            if pid in seen:
                continue
            seen.add(pid)
            out.append({
                "project_id": pid, "project_name": proj["name"], "game": proj["game"],
                "every_n": every_n, "task_key": key, "task_label": str(task.get("label") or key),
            })
    return out


# ------------------------------------------------------------------ 规则与进度

def _scope_max_round_id(conn: sqlite3.Connection, scope: str, project_id: Any = None) -> int:
    if scope == "all":
        row = conn.execute("SELECT COALESCE(MAX(id), 0) AS m FROM rounds").fetchone()
    elif project_id is None:
        return 0
    else:
        row = conn.execute("SELECT COALESCE(MAX(id), 0) AS m FROM rounds WHERE project_id = ?", (int(project_id),)).fetchone()
    return int(row["m"] or 0) if row else 0


def _pending_ids(conn: sqlite3.Connection, scope: str, project_id: Any, watermark: int) -> list[int]:
    """当前 scope 中 id > watermark 的已完成对局（按 id 升序）。"""
    if scope == "all":
        rows = conn.execute(
            "SELECT id FROM rounds WHERE status = 'complete' AND id > ? ORDER BY id", (int(watermark),)
        ).fetchall()
    elif project_id is None:
        return []
    else:
        rows = conn.execute(
            "SELECT id FROM rounds WHERE status = 'complete' AND id > ? AND project_id = ? ORDER BY id",
            (int(watermark), int(project_id)),
        ).fetchall()
    return [int(r["id"]) for r in rows]


def rules_with_progress(conn: sqlite3.Connection) -> list[dict[str, Any]]:
    """全部规则 + 当前待处理局数（含暂停/非当前模式规则；前端自行标注暂停）。"""
    rows = conn.execute(
        """SELECT r.*, p.name AS p_name, p.game AS p_game
           FROM auto_review_rules r LEFT JOIN projects p ON p.id = r.project_id ORDER BY r.id"""
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        scope = "all" if row["scope"] == "all" else "project"
        if scope == "all":
            pid, pname, game = None, ALL_SCOPE_NAME, None
        else:
            pid = int(row["project_id"]) if row["project_id"] is not None else None
            pname = row["p_name"] if row["p_name"] else "（项目已删除）"
            game = row["p_game"]
        watermark = int(row["watermark_round_id"] or 0)
        pending = len(_pending_ids(conn, scope, pid, watermark))
        every_n = int(row["every_n"] or 0)
        out.append({
            "id": int(row["id"]), "scope": scope, "project_id": pid, "project_name": pname, "game": game,
            "every_n": every_n, "enabled": bool(row["enabled"]), "source": str(row["source"] or "manual"),
            "pending": pending, "remaining": max(0, every_n - pending),
            "watermark_round_id": watermark,
            "last_triggered_at": row["last_triggered_at"], "last_review_id": row["last_review_id"],
        })
    out.sort(key=lambda r: (0 if r["scope"] == "project" else 1, str(r["project_name"] or ""), r["id"]))
    return out


def candidates(conn: sqlite3.Connection, guide: dict[str, Any] | None = None,
               rules: list[Any] | None = None) -> list[dict[str, Any]]:
    """所有本地项目（训练计划候选），带已有规则 id 与训练法建议局数。"""
    if guide is None:
        guide = resolve_guide(conn)
    if rules is None:
        rules = rules_with_progress(conn)
    suggestions = {int(s["project_id"]): s for s in guide_suggestions(conn, guide)} if guide else {}
    rule_by_pid: dict[int, Any] = {}
    for rule in rules or []:
        if not isinstance(rule, dict):
            try:
                rule = dict(rule)
            except (TypeError, ValueError):
                continue
        if rule.get("scope") == "project" and rule.get("project_id") is not None:
            rule_by_pid.setdefault(int(rule["project_id"]), rule.get("id"))
    rows = conn.execute(
        """SELECT p.id, p.game, p.name, COUNT(r.id) AS total_rounds
           FROM projects p LEFT JOIN rounds r ON r.project_id = p.id GROUP BY p.id"""
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        pid = int(row["id"])
        sug = suggestions.get(pid) or {}
        out.append({
            "project_id": pid, "project_name": row["name"], "game": row["game"],
            "total_rounds": int(row["total_rounds"] or 0),
            "rule_id": rule_by_pid.get(pid),
            "suggested_every_n": sug.get("every_n"), "task_label": sug.get("task_label"),
        })
    out.sort(key=lambda x: (-int(x["total_rounds"]), str(x["project_name"] or "").casefold(), int(x["project_id"])))
    return out


def workspace(conn: sqlite3.Connection, *, busy: bool = False) -> dict[str, Any]:
    """自动复盘页签/总览所需的状态、规则、候选项目、训练法与最近自动报告。"""
    settings = get_settings(conn)
    config = ai.get_config(conn)
    selected = config.get("selected") if isinstance(config.get("selected"), dict) else {}
    configured = bool(config.get("configured"))
    model = selected.get("model") if selected else None
    effort = selected.get("effort") if selected else None
    period = 峰谷价.period_at()
    is_peak = bool(period.get("is_peak"))
    period_label = str(period.get("label") or "")
    next_change_text = str(period.get("next_change_text") or "")
    rules = rules_with_progress(conn)
    guide = resolve_guide(conn, settings["guide_id"])
    guide_brief = ai.guide_brief(guide) if guide else None
    options = guide_options(conn)
    suggestions = guide_suggestions(conn, guide) if guide else []
    reports = group_ai.list_group_reviews(conn, kind="auto", limit=20)
    mode = settings["mode"]
    active_rules = [r for r in rules if r["enabled"] and r["scope"] == mode]
    blockers: list[dict[str, str]] = []
    if settings["enabled"]:
        if not configured:
            blockers.append({"code": "no_key", "message": "还没有配置 DeepSeek API Key，自动复盘不会请求模型。"})
        elif not model or not effort:
            blockers.append({"code": "no_catalog", "message": "模型列表尚未就绪，请到「单局复盘」刷新模型列表。"})
        if not active_rules:
            blockers.append({"code": "no_rules", "message": "当前触发方式还没有启用的规则。"})
        if settings["offpeak_only"] and is_peak:
            blockers.append({
                "code": "peak",
                "message": f"现在是 DeepSeek 高峰时段，已设为只在空闲时段自动运行；下一次切换：{next_change_text}。",
            })
        if bool(busy):
            blockers.append({"code": "busy", "message": "检测到正在录制或游戏在前台，会等离开游戏后再自动复盘。"})
        if not configured or not model or not effort or not active_rules:
            state = "blocked"
        elif settings["offpeak_only"] and is_peak:
            state = "peak"
        elif bool(busy):
            state = "busy"
        elif any(r["pending"] >= r["every_n"] for r in active_rules):
            state = "ready"
        else:
            state = "waiting"
    else:
        state = "disabled"
    return {
        "settings": settings,
        "status": {
            "configured": configured, "model": model, "effort": effort,
            "is_peak": is_peak, "period_label": period_label, "next_change_text": next_change_text,
            "busy": bool(busy), "state": state, "blockers": blockers,
        },
        "rules": rules,
        "candidates": candidates(conn, guide=guide, rules=rules),
        "guide": guide_brief,
        "guide_options": options,
        "guide_suggestions": suggestions,
        "reports": reports,
    }


# ------------------------------------------------------------------ 写入（设置/规则/导入）

def _reset_mode_watermarks(conn: sqlite3.Connection, mode: str, now: str) -> None:
    """把 mode 对应规则（含停用规则）的 watermark 重置为当前 scope 最大 round id。"""
    if mode == "all":
        conn.execute(
            "UPDATE auto_review_rules SET watermark_round_id = ?, updated_at = ? WHERE scope = 'all'",
            (_scope_max_round_id(conn, "all"), now),
        )
        return
    rows = conn.execute("SELECT id, project_id FROM auto_review_rules WHERE scope = 'project'").fetchall()
    for row in rows:
        cutoff = _scope_max_round_id(conn, "project", row["project_id"]) if row["project_id"] is not None else 0
        conn.execute(
            "UPDATE auto_review_rules SET watermark_round_id = ?, updated_at = ? WHERE id = ?",
            (cutoff, now, int(row["id"])),
        )


def save_settings(conn: sqlite3.Connection, body: dict[str, Any]) -> dict[str, Any]:
    """只更新 body 中出现的键；主开关关→开或切换模式时重置新当前模式规则的基线。"""
    if not isinstance(body, dict):
        raise ValueError("请求体应为 JSON 对象")
    with _lock:
        old = get_settings(conn)
        new = dict(old)
        if "enabled" in body:
            new["enabled"] = _as_bool(body.get("enabled"))
        if "offpeak_only" in body:
            new["offpeak_only"] = _as_bool(body.get("offpeak_only"))
        if "use_guide" in body:
            new["use_guide"] = _as_bool(body.get("use_guide"))
        if "mode" in body:
            mode = str(body.get("mode") or "").strip().lower()
            if mode not in _MODES:
                raise ValueError("自动复盘触发方式无效")
            new["mode"] = mode
        if "guide_id" in body:
            raw = body.get("guide_id")
            gid = str(raw).strip() if raw is not None else ""
            if gid:
                items, _ = guides.discover_guides()
                if not any(g["id"] == gid for g in items):
                    raise ai.AIError("no_guide", "没有找到这个本机训练法包", 404)
            new["guide_id"] = gid or None
        db.set_setting(conn, _SETTING_KEYS["enabled"], "1" if new["enabled"] else "0")
        db.set_setting(conn, _SETTING_KEYS["mode"], new["mode"])
        db.set_setting(conn, _SETTING_KEYS["offpeak_only"], "1" if new["offpeak_only"] else "0")
        db.set_setting(conn, _SETTING_KEYS["use_guide"], "1" if new["use_guide"] else "0")
        db.set_setting(conn, _SETTING_KEYS["guide_id"], new["guide_id"] or "")
        now = timeutil.utc_now_iso()
        turn_on = (not old["enabled"]) and new["enabled"]
        if turn_on or new["mode"] != old["mode"]:
            _reset_mode_watermarks(conn, new["mode"], now)
        conn.commit()
        return workspace(conn, busy=False)


def _write_rule(conn: sqlite3.Connection, scope: str, project_id: int | None, every_n: int,
                enabled: bool, source: str) -> tuple[int, bool]:
    """按 (scope, COALESCE(project_id,0)) upsert 规则；返回 (rule_id, created)。

    新规则基线=当前 scope 最大 round id；既有规则关闭→开启重置；其余保留 watermark。
    修改 every_n 不重置进度。
    """
    now = timeutil.utc_now_iso()
    key_pid = int(project_id) if (scope == "project" and project_id is not None) else 0
    existing = conn.execute(
        "SELECT * FROM auto_review_rules WHERE scope = ? AND COALESCE(project_id, 0) = ?", (scope, key_pid)
    ).fetchone()
    baseline = _scope_max_round_id(conn, scope, project_id)
    if existing is not None:
        watermark = int(existing["watermark_round_id"] or 0)
        if (not bool(existing["enabled"])) and enabled:
            watermark = baseline
        conn.execute(
            """UPDATE auto_review_rules SET every_n = ?, enabled = ?, watermark_round_id = ?, source = ?, updated_at = ?
               WHERE id = ?""",
            (every_n, 1 if enabled else 0, watermark, source, now, int(existing["id"])),
        )
        return int(existing["id"]), False
    cur = conn.execute(
        """INSERT INTO auto_review_rules(scope, project_id, every_n, enabled, watermark_round_id, source, created_at, updated_at)
           VALUES(?, ?, ?, ?, ?, ?, ?, ?)""",
        (scope, int(project_id) if scope == "project" else None, every_n, 1 if enabled else 0,
         baseline, source, now, now),
    )
    return int(cur.lastrowid), True


def save_rule(conn: sqlite3.Connection, body: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(body, dict):
        raise ValueError("请求体应为 JSON 对象")
    with _lock:
        scope = str(body.get("scope") or "").strip().lower()
        if scope not in _MODES:
            raise ValueError("触发方式无效")
        project_id: int | None
        if scope == "project":
            project_id = _to_int(body.get("project_id"))
            if project_id is None or project_id <= 0:
                raise ValueError("请选择项目")
            if not conn.execute("SELECT 1 FROM projects WHERE id = ?", (project_id,)).fetchone():
                raise ValueError("项目不存在")
        else:
            project_id = None
        every_n = _to_int(body.get("every_n"))
        if every_n is None or not (AUTO_MIN_ROUNDS <= every_n <= AUTO_MAX_ROUNDS):
            raise ValueError(f"每打局数需为 {AUTO_MIN_ROUNDS}–{AUTO_MAX_ROUNDS} 的整数")
        raw_enabled = body.get("enabled")
        enabled = True if raw_enabled is None else _as_bool(raw_enabled)
        source = str(body.get("source") or "manual").strip().lower()
        if source not in _SOURCES:
            raise ValueError("规则来源无效")
        _write_rule(conn, scope, project_id, every_n, enabled, source)
        conn.commit()
        return workspace(conn, busy=False)


def delete_rule(conn: sqlite3.Connection, rule_id: Any) -> dict[str, Any]:
    with _lock:
        rid = _to_int(rule_id)
        if rid is None or rid <= 0:
            raise ai.AIError("bad_rule", "规则编号无效", 400)
        row = conn.execute("SELECT id FROM auto_review_rules WHERE id = ?", (rid,)).fetchone()
        if not row:
            raise ai.AIError("not_found", "这条自动复盘规则不存在", 404)
        conn.execute("DELETE FROM auto_review_rules WHERE id = ?", (rid,))
        conn.commit()
        return workspace(conn, busy=False)


def import_guide(conn: sqlite3.Connection, guide_id: Any = None) -> dict[str, Any]:
    """按训练法每日 routine 导入/更新项目规则（不打开主开关，不删除其它规则）。

    若原先不是 project 模式（从 all 切回），先把全部 project 规则 watermark 重置到各自
    项目最大 round id；随后新建/关→开规则重置，已启用规则保留。返回值：
    ``{"imported": [{rule_id, project_id, project_name, game, every_n, task_key, task_label, created}], **workspace}``。
    """
    with _lock:
        items, _ = guides.discover_guides()
        gid = str(guide_id or "").strip()
        if gid:
            guide = next((g for g in items if g["id"] == gid), None)
            if guide is None:
                raise ai.AIError("no_guide", "没有找到这个本机训练法包", 404)
        else:
            guide = items[0] if items else None
            if guide is None:
                raise ai.AIError("no_guide", "还没有可用的本机训练法包，无法导入", 404)
        suggestions = guide_suggestions(conn, guide)
        if not suggestions:
            raise ai.AIError("no_match", "训练法里的练习项目没有匹配到本地项目，未导入规则", 400)
        now = timeutil.utc_now_iso()
        old_mode = get_settings(conn)["mode"]
        db.set_setting(conn, _SETTING_KEYS["mode"], "project")
        if old_mode != "project":
            _reset_mode_watermarks(conn, "project", now)
        imported: list[dict[str, Any]] = []
        for sug in suggestions:
            rule_id, created = _write_rule(conn, "project", int(sug["project_id"]), int(sug["every_n"]), True, "guide")
            imported.append({
                "rule_id": rule_id, "project_id": sug["project_id"], "project_name": sug["project_name"],
                "game": sug["game"], "every_n": sug["every_n"], "task_key": sug["task_key"],
                "task_label": sug["task_label"], "created": created,
            })
        conn.commit()
        return {"imported": imported, **workspace(conn, busy=False)}


# ------------------------------------------------------------------ 后台触发

def check_and_queue(conn: sqlite3.Connection, *, now: Any = None, busy: bool = False,
                    start_thread: bool = True) -> dict[str, Any]:
    """检查启用中的当前模式规则并按需各创建一份自动复盘任务。

    ``reason``：disabled / busy / peak / no_key / no_catalog / no_rules / ok。
    每次检查每条符合条件规则最多创建一份；某条规则创建失败只记入 ``errors`` 并保留其
    watermark（不推进），其余规则继续；已创建任务的 watermark 立刻消费，生成失败不会自动
    重试。任何异常都只记录日志/错误，不向调用方抛出。
    """
    with _lock:
        result: dict[str, Any] = {"reason": "ok", "triggered": [], "waiting": [], "errors": []}
        try:
            settings = get_settings(conn)
            if not settings["enabled"]:
                result["reason"] = "disabled"
                return result
            config = ai.get_config(conn)
            selected = config.get("selected") if isinstance(config.get("selected"), dict) else {}
            if not config.get("configured"):
                result["reason"] = "no_key"
                return result
            if not selected or not selected.get("model") or not selected.get("effort"):
                result["reason"] = "no_catalog"
                return result
            rules = rules_with_progress(conn)
            mode = settings["mode"]
            active_rules = [r for r in rules if r["enabled"] and r["scope"] == mode]
            if not active_rules:
                result["reason"] = "no_rules"
                return result
            period = 峰谷价.period_at(now)
            if settings["offpeak_only"] and period.get("is_peak"):
                result["reason"] = "peak"
                return result
            if busy:
                result["reason"] = "busy"
                return result

            guide = resolve_guide(conn, settings["guide_id"]) if settings["use_guide"] else None
            guide_id = guide["id"] if guide else None
            model, effort = str(selected["model"]), str(selected["effort"])
            for rule in active_rules:
                try:
                    every_n = int(rule["every_n"] or 0)
                    pending_ids = _pending_ids(conn, rule["scope"], rule["project_id"], int(rule["watermark_round_id"] or 0))
                    if every_n <= 0 or len(pending_ids) < every_n:
                        result["waiting"].append({
                            "rule_id": rule["id"], "scope": rule["scope"], "project_id": rule["project_id"],
                            "project_name": rule["project_name"], "pending": len(pending_ids),
                            "every_n": every_n, "remaining": max(0, every_n - len(pending_ids)),
                        })
                        continue
                    batch = pending_ids[-every_n:]
                    skipped = len(pending_ids) - every_n
                    body = {
                        "kind": "auto", "round_ids": batch,
                        "auto": {
                            "mode": mode, "every_n": every_n, "project_id": rule["project_id"],
                            "project_name": rule["project_name"], "rule_id": rule["id"], "skipped_before": skipped,
                        },
                        "model": model, "effort": effort, "guide_id": guide_id,
                    }
                    try:
                        _status, payload = group_ai.create_group_review(conn, body, start_thread=start_thread)
                    except ai.AIError as exc:
                        logging.warning("自动复盘创建失败（规则 %s）：%s", rule["id"], exc.message)
                        result["errors"].append({"rule_id": rule["id"], "code": exc.code, "error": exc.message})
                        continue
                    review = payload.get("review") if isinstance(payload, dict) else None
                    review_id = int(review["id"]) if isinstance(review, dict) and review.get("id") is not None else None
                    deduplicated = bool(payload.get("deduplicated")) if isinstance(payload, dict) else False
                    stamp = timeutil.utc_now_iso()
                    conn.execute(
                        """UPDATE auto_review_rules SET watermark_round_id = ?, last_triggered_at = ?,
                           last_review_id = ?, updated_at = ? WHERE id = ?""",
                        (pending_ids[-1], stamp, review_id, stamp, int(rule["id"])),
                    )
                    conn.commit()
                    result["triggered"].append({
                        "rule_id": rule["id"], "review_id": review_id, "round_ids": batch,
                        "skipped_before": skipped, "deduplicated": deduplicated,
                    })
                except Exception as exc:
                    logging.exception("auto review rule %s failed", rule.get("id"))
                    try:
                        conn.rollback()
                    except Exception:
                        pass
                    result["errors"].append({"rule_id": rule.get("id"), "code": "internal", "error": str(exc)[:200]})
            result["reason"] = "ok"
            return result
        except Exception as exc:
            logging.exception("auto review check failed")
            result["errors"].append({"rule_id": None, "code": "internal", "error": str(exc)[:200]})
            return result
