from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from . import 路径 as paths, 时间工具 as timeutil

SCHEMA_VERSION = 7

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS settings (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  game TEXT NOT NULL,
  key TEXT NOT NULL,
  name TEXT NOT NULL,
  created_at TEXT NOT NULL,
  UNIQUE(game, key)
);
CREATE TABLE IF NOT EXISTS rounds (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  uid TEXT NOT NULL UNIQUE,
  game TEXT NOT NULL,
  project_id INTEGER NOT NULL REFERENCES projects(id),
  external_key TEXT UNIQUE,
  started_at TEXT,
  ended_at TEXT,
  local_date TEXT NOT NULL,
  local_offset TEXT DEFAULT '',
  duration_ms INTEGER,
  score REAL,
  score_state TEXT NOT NULL DEFAULT 'missing',
  status TEXT NOT NULL DEFAULT 'incomplete',
  video_path TEXT,
  video_state TEXT NOT NULL DEFAULT 'none',
  screenshot_path TEXT,
  tags TEXT NOT NULL DEFAULT '[]',
  notes TEXT NOT NULL DEFAULT '',
  pinned INTEGER NOT NULL DEFAULT 0,
  auto_keep TEXT NOT NULL DEFAULT '[]',
  cleanup_after TEXT,
  cleanup_reason TEXT,
  config TEXT NOT NULL DEFAULT '{}',
  source TEXT NOT NULL DEFAULT '',
  source_ref TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_rounds_project_time ON rounds(project_id, ended_at);
CREATE INDEX IF NOT EXISTS idx_rounds_date ON rounds(local_date);
CREATE TABLE IF NOT EXISTS metrics (
  round_id INTEGER NOT NULL REFERENCES rounds(id) ON DELETE CASCADE,
  key TEXT NOT NULL,
  label TEXT NOT NULL,
  value REAL,
  value_text TEXT,
  unit TEXT NOT NULL DEFAULT '',
  direction TEXT NOT NULL DEFAULT 'higher',
  decimals INTEGER NOT NULL DEFAULT 2,
  primary_metric INTEGER NOT NULL DEFAULT 1,
  source TEXT NOT NULL,
  raw_text TEXT,
  confidence REAL,
  state TEXT NOT NULL DEFAULT 'confirmed',
  updated_at TEXT NOT NULL,
  PRIMARY KEY(round_id, key)
);
CREATE INDEX IF NOT EXISTS idx_metrics_key ON metrics(key);
CREATE TABLE IF NOT EXISTS changes (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  round_id INTEGER,
  field_key TEXT,
  old_value TEXT,
  new_value TEXT,
  source TEXT,
  changed_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS imports (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,
  source_ref TEXT NOT NULL,
  path TEXT NOT NULL,
  round_id INTEGER,
  status TEXT NOT NULL,
  imported_at TEXT NOT NULL,
  UNIQUE(source, source_ref)
);
CREATE TABLE IF NOT EXISTS goals (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  title TEXT NOT NULL,
  target REAL NOT NULL,
  project_id INTEGER REFERENCES projects(id),
  metric_key TEXT DEFAULT 'score',
  period TEXT NOT NULL DEFAULT 'week',
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS plans (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  title TEXT NOT NULL,
  description TEXT NOT NULL DEFAULT '',
  week_start TEXT NOT NULL,
  active INTEGER NOT NULL DEFAULT 1,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS plan_items (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  plan_id INTEGER NOT NULL REFERENCES plans(id) ON DELETE CASCADE,
  project_id INTEGER NOT NULL REFERENCES projects(id),
  target_rounds INTEGER NOT NULL DEFAULT 1,
  UNIQUE(plan_id, project_id)
);
CREATE TABLE IF NOT EXISTS capture_sessions (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  game TEXT NOT NULL,
  pid INTEGER,
  hwnd INTEGER,
  exe TEXT,
  started_at TEXT NOT NULL,
  ended_at TEXT,
  path TEXT NOT NULL,
  state TEXT NOT NULL DEFAULT 'recording',
  error TEXT,
  audio_path TEXT,
  audio_started_at TEXT,
  audio_state TEXT NOT NULL DEFAULT 'none',
  audio_error TEXT,
  audio_source TEXT
);
CREATE TABLE IF NOT EXISTS ocr_attempts (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  round_id INTEGER,
  screenshot_path TEXT,
  engine TEXT,
  text TEXT,
  result_json TEXT,
  confidence REAL,
  status TEXT,
  created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS round_performance (
  round_id INTEGER PRIMARY KEY REFERENCES rounds(id) ON DELETE CASCADE,
  status TEXT NOT NULL DEFAULT 'missing',
  perf_version INTEGER,
  scenario_name TEXT NOT NULL DEFAULT '',
  scenario_hash TEXT NOT NULL DEFAULT '',
  challenge_start_utc INTEGER,
  event_count INTEGER NOT NULL DEFAULT 0,
  totals_json TEXT NOT NULL DEFAULT '{}',
  validation_json TEXT NOT NULL DEFAULT '{}',
  events_z BLOB,
  source_sha256 TEXT NOT NULL DEFAULT '',
  error TEXT NOT NULL DEFAULT '',
  checked_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_round_performance_status ON round_performance(status);
CREATE TABLE IF NOT EXISTS ai_reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  round_id INTEGER NOT NULL REFERENCES rounds(id) ON DELETE CASCADE,
  provider TEXT NOT NULL DEFAULT 'deepseek',
  model TEXT NOT NULL,
  reasoning_effort TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued',
  prompt_version INTEGER NOT NULL DEFAULT 1,
  round_updated_at TEXT,
  evidence_hash TEXT NOT NULL DEFAULT '',
  evidence_json TEXT NOT NULL DEFAULT '{}',
  result_json TEXT,
  raw_text TEXT,
  usage_json TEXT,
  finish_reason TEXT,
  response_model TEXT,
  error_code TEXT,
  error_message TEXT,
  latency_ms INTEGER,
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_ai_reviews_round ON ai_reviews(round_id, id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_ai_reviews_active ON ai_reviews(round_id) WHERE status IN ('queued', 'running');
CREATE TABLE IF NOT EXISTS ai_group_reviews (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,
  provider TEXT NOT NULL DEFAULT 'deepseek',
  model TEXT NOT NULL,
  reasoning_effort TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'queued',
  prompt_version INTEGER NOT NULL DEFAULT 1,
  evidence_version TEXT NOT NULL DEFAULT '',
  project_id INTEGER,
  period_type TEXT,
  period_start TEXT,
  period_end TEXT,
  scope_key TEXT,
  scope_json TEXT NOT NULL DEFAULT '{}',
  data_fingerprint TEXT NOT NULL DEFAULT '',
  evidence_hash TEXT NOT NULL DEFAULT '',
  evidence_json TEXT NOT NULL DEFAULT '',
  result_json TEXT,
  raw_text TEXT,
  usage_json TEXT,
  finish_reason TEXT,
  response_model TEXT,
  error_code TEXT,
  error_message TEXT,
  latency_ms INTEGER,
  created_at TEXT NOT NULL,
  started_at TEXT,
  finished_at TEXT
);
CREATE INDEX IF NOT EXISTS idx_ai_group_reviews_time ON ai_group_reviews(created_at, id);
CREATE UNIQUE INDEX IF NOT EXISTS idx_ai_group_reviews_active_scope
  ON ai_group_reviews(scope_key)
  WHERE scope_key IS NOT NULL AND status IN ('queued', 'preparing', 'running');
CREATE TABLE IF NOT EXISTS period_review_subscriptions (
  project_id INTEGER NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  period_type TEXT NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1,
  active_from TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  PRIMARY KEY(project_id, period_type)
);
CREATE TABLE IF NOT EXISTS period_review_skips (
  project_id INTEGER NOT NULL,
  period_type TEXT NOT NULL,
  period_start TEXT NOT NULL,
  skipped_at TEXT NOT NULL,
  PRIMARY KEY(project_id, period_type, period_start)
);
CREATE TABLE IF NOT EXISTS training_reflections (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  guide_id TEXT NOT NULL,
  local_date TEXT NOT NULL,
  best_round_id INTEGER REFERENCES rounds(id) ON DELETE SET NULL,
  worst_round_id INTEGER REFERENCES rounds(id) ON DELETE SET NULL,
  good_point TEXT NOT NULL DEFAULT '',
  distracted_point TEXT NOT NULL DEFAULT '',
  next_cue TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_training_reflections_guide_date
  ON training_reflections(guide_id, local_date DESC, id DESC);
CREATE TABLE IF NOT EXISTS auto_review_rules (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  scope TEXT NOT NULL,                -- 'project' | 'all'
  project_id INTEGER,                 -- all 模式为 NULL
  every_n INTEGER NOT NULL,
  enabled INTEGER NOT NULL DEFAULT 1,
  watermark_round_id INTEGER NOT NULL DEFAULT 0,
  source TEXT NOT NULL DEFAULT 'manual',  -- manual | guide
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  last_triggered_at TEXT,
  last_review_id INTEGER
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_auto_review_rules_scope
  ON auto_review_rules(scope, COALESCE(project_id, 0));
"""

DEFAULT_SETTINGS = {
    "retention_mode": "extremes",  # extremes | extremes_recent | all
    "retention_confirmed": "0",    # never clean up until the user has chosen
    "retention_grace_hours": "24",
    "retention_recent_days": "7",
    "retention_keep_day": "0",
    "retention_keep_week": "0",
    "retention_keep_month": "0",
    "retention_keep_breakthroughs": "0",  # 历史最高分突破录像（可选叠加，默认关）
    "retention_keep_daily_best": "0",     # 每日项目最佳录像（可选叠加，默认关）
    "capture_enabled": "1",
    "capture_audio_enabled": "1",  # 是否把声音混入新录像
    "capture_audio_source": "game",  # game=仅当前游戏进程树；desktop=整个桌面系统回环
    "auto_import_enabled": "1",
    "autostart_enabled": "1",
    "scan_interval_seconds": "5",
    "aimlabs_replays_dir": "",
    "kovaaks_stats_dir": "",
    "theme": "dark",
    "ai_preferred_model": "",
    "ai_preferred_effort": "",
    "auto_review_enabled": "0",          # 自动复盘主开关，默认关闭
    "auto_review_mode": "project",       # project=按项目规则 | all=所有项目合并一条规则
    "auto_review_offpeak_only": "1",     # 默认只在 DeepSeek 空闲时段（约 5 折）触发
    "auto_review_use_guide": "1",        # 默认结合本机训练法包
    "auto_review_guide_id": "",          # 空=取本机第一个训练法包
}


def connect() -> sqlite3.Connection:
    conn = sqlite3.connect(str(paths.db_path()), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


def init_db() -> None:
    paths.get_data_dir(create=True)
    for d in ("media/clips", "media/screenshots", "captures", "backups", "logs"):
        (paths.get_data_dir() / d).mkdir(parents=True, exist_ok=True)
    conn = connect()
    try:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        # 0.1.0 的旧库不会因 CREATE TABLE IF NOT EXISTS 获得新列，这里幂等补列。
        _migrate_capture_sessions(conn)
        conn.execute(
            "INSERT OR IGNORE INTO meta(key, value) VALUES('schema_version', ?)",
            (str(SCHEMA_VERSION),),
        )
        conn.execute("UPDATE meta SET value = ? WHERE key = 'schema_version'", (str(SCHEMA_VERSION),))
        for k, v in DEFAULT_SETTINGS.items():
            conn.execute("INSERT OR IGNORE INTO settings(key, value) VALUES(?, ?)", (k, v))
        conn.commit()
    finally:
        conn.close()


def _migrate_capture_sessions(conn: sqlite3.Connection) -> None:
    """为旧版 capture_sessions 增量补上桌面声音录制字段（幂等）。"""
    cols = {row[1] for row in conn.execute("PRAGMA table_info(capture_sessions)")}
    additions = {
        "audio_path": "TEXT",
        "audio_started_at": "TEXT",
        "audio_state": "TEXT NOT NULL DEFAULT 'none'",
        "audio_error": "TEXT",
        "audio_source": "TEXT",
    }
    for name, ddl in additions.items():
        if name not in cols:
            conn.execute(f"ALTER TABLE capture_sessions ADD COLUMN {name} {ddl}")


def get_setting(conn: sqlite3.Connection, key: str, default: Any = None) -> str | None:
    row = conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()
    return row["value"] if row else default


def set_setting(conn: sqlite3.Connection, key: str, value: Any) -> None:
    conn.execute(
        "INSERT INTO settings(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (key, str(value)),
    )


def get_setting_bool(conn: sqlite3.Connection, key: str, default: bool = False) -> bool:
    raw = get_setting(conn, key, "1" if default else "0")
    return str(raw).lower() in ("1", "true", "yes", "on")


def get_or_create_project(conn: sqlite3.Connection, game: str, name: str) -> int:
    name = name.strip()
    key = name.casefold()
    row = conn.execute(
        "SELECT id FROM projects WHERE game = ? AND key = ?", (game, key)
    ).fetchone()
    if row:
        return int(row["id"])
    cur = conn.execute(
        "INSERT INTO projects(game, key, name, created_at) VALUES(?, ?, ?, ?)",
        (game, key, name, timeutil.utc_now_iso()),
    )
    return int(cur.lastrowid)


def recompute_status(conn: sqlite3.Connection, round_id: int) -> str:
    rows = conn.execute("SELECT state, key, primary_metric FROM metrics WHERE round_id = ?", (round_id,)).fetchall()
    states = {r["key"]: r["state"] for r in rows}
    # A pending auxiliary/bucket metric must not block the whole round. Score
    # and the main game-summary metrics are the primary ones.
    if any(r["primary_metric"] and r["state"] == "pending" for r in rows):
        status = "pending"
    elif states.get("score") != "confirmed":
        status = "incomplete"
    else:
        status = "complete"
    conn.execute("UPDATE rounds SET status = ?, updated_at = ? WHERE id = ?", (status, timeutil.utc_now_iso(), round_id))
    return status


def insert_round(conn: sqlite3.Connection, data: dict) -> tuple[int, bool]:
    """Insert one normalised round. Existing uid is left untouched and returned."""
    existing = conn.execute("SELECT id FROM rounds WHERE uid = ?", (data["uid"],)).fetchone()
    if existing:
        return int(existing["id"]), False
    project_id = get_or_create_project(conn, data["game"], data["project"])
    now = timeutil.utc_now_iso()
    cur = conn.execute(
        """
        INSERT INTO rounds(uid, game, project_id, external_key, started_at, ended_at, local_date,
                           local_offset, duration_ms, score, score_state, status, video_path, video_state,
                           screenshot_path, tags, notes, pinned, config, source, source_ref, created_at, updated_at)
        VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'incomplete', ?, ?, ?, ?, ?, 0, ?, ?, ?, ?, ?)
        """,
        (
            data["uid"],
            data["game"],
            project_id,
            data.get("external_key") or data["uid"],
            data.get("started_at"),
            data.get("ended_at"),
            data["local_date"],
            data.get("local_offset", ""),
            data.get("duration_ms"),
            data.get("score"),
            data.get("score_state", "missing"),
            data.get("video_path"),
            data.get("video_state", "none"),
            data.get("screenshot_path"),
            json.dumps(data.get("tags", []), ensure_ascii=False),
            data.get("notes", ""),
            json.dumps(data.get("config", {}), ensure_ascii=False),
            data.get("source", ""),
            data.get("source_ref", ""),
            now,
            now,
        ),
    )
    round_id = int(cur.lastrowid)
    for m in data.get("metrics", []):
        conn.execute(
            """
            INSERT INTO metrics(round_id, key, label, value, value_text, unit, direction, decimals,
                                primary_metric, source, raw_text, confidence, state, updated_at)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                round_id,
                m["key"],
                m["label"],
                m.get("value"),
                m.get("value_text"),
                m.get("unit", ""),
                m.get("direction", "higher"),
                int(m.get("decimals", 2)),
                int(m.get("primary", 1)),
                m.get("source", data.get("source", "")),
                m.get("raw_text"),
                m.get("confidence"),
                m.get("state", "confirmed"),
                now,
            ),
        )
    recompute_status(conn, round_id)
    return round_id, True


def log_change(conn: sqlite3.Connection, round_id: int | None, field_key: str, old_value: Any, new_value: Any, source: str) -> None:
    conn.execute(
        "INSERT INTO changes(round_id, field_key, old_value, new_value, source, changed_at) VALUES(?, ?, ?, ?, ?, ?)",
        (round_id, field_key, None if old_value is None else str(old_value), None if new_value is None else str(new_value), source, timeutil.utc_now_iso()),
    )


def backup_database() -> Path:
    """Make a consistent SQLite backup; keep the latest 10 copies."""
    import time

    dest = paths.backup_dir() / f"aimlog-{time.strftime('%Y%m%d-%H%M%S')}.db"
    src = connect()
    out = sqlite3.connect(str(dest))
    try:
        src.backup(out)
    finally:
        out.close()
        src.close()
    backups = sorted(paths.backup_dir().glob("aimlog-*.db"), key=lambda p: p.stat().st_mtime, reverse=True)
    for old in backups[10:]:
        try:
            old.unlink()
        except OSError:
            pass
    return dest


def move_data_dir(new_dir: str) -> dict:
    """兼容入口：复制、校验、切换并登记旧目录清理；实现见 数据迁移.py。"""
    from . import 数据迁移 as datamove

    return datamove.move_data_dir(new_dir)
