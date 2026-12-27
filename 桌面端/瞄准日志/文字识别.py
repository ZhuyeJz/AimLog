from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import unicodedata
from pathlib import Path
from typing import Any

from datetime import timedelta

from . import 分析 as analytics, 数据库 as db, 导入 as importer, 路径 as paths, 时间工具 as timeutil

CREATE_NO_WINDOW = 0x08000000

LABEL_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("score", re.compile(r"\b(?:total\s+score|score|points?|pts)\b", re.I)),
    ("accuracy", re.compile(r"\b(?:accuracy|acc)\b", re.I)),
    ("kills_per_sec", re.compile(r"\b(?:kps|kills?\s*/\s*(?:sec|s)|kills?\s+per\s+sec(?:ond)?)\b", re.I)),
    ("avg_kill_time", re.compile(r"\b(?:(?:avg|average)\.?\s*ttk|ttk|time\s+to\s+kill|avg\.?\s+kill\s+time)\b", re.I)),
    ("reaction_time", re.compile(r"\b(?:avg\.?\s*)?react(?:ion)?\s*time\b", re.I)),
    ("damage", re.compile(r"\b(?:damage(?:\s+done)?)\b", re.I)),
    ("kills", re.compile(r"\b(?:kills?)\b", re.I)),
    ("shots", re.compile(r"\b(?:shots?(?:\s+fired)?)\b", re.I)),
    ("hits", re.compile(r"\b(?:hits?)\b", re.I)),
    ("misses", re.compile(r"\b(?:miss(?:es)?)\b", re.I)),
]
NUM_RE = re.compile(r"(?<![\w.])[-+]?(?:\d{1,3}(?:[,\s]\d{3})+|\d+)(?:\.\d+)?")
# "Current High Score: 80.71" is the all-time best shown on the in-game HUD,
# not the score of the round that just ended. Never accept it as round score.
HIGH_SCORE_RE = re.compile(
    r"(?:high(?:est)?|best|top|record|personal\s+best)\s*score|最高分|最高得分|历史最高|个人最佳|历史最佳",
    re.I,
)


def _norm(text: str) -> str:
    out = unicodedata.normalize("NFKC", text or "").replace("％", "%").strip()
    # Windows OCR's CJK recognizer often separates punctuation and percent signs
    # with spaces (e.g. "12 ， 345"). Rejoin them before reading numbers.
    out = re.sub(r"\s*([,.%:/\-])\s*", r"\1", out)
    out = re.sub(r"(?<=\d)\s+(?=\d)", "", out)
    return out


def run_ocr(image_path: str | Path, language: str = "en-US", timeout: int = 45) -> dict:
    helper = paths.HELPERS_DIR / "窗口文字识别.ps1"
    ps = os.environ.get("SystemRoot", r"C:\Windows") + r"\System32\WindowsPowerShell\v1.0\powershell.exe"
    cmd = [
        ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
        "-File", str(helper), "-Path", str(Path(image_path).resolve()), "-Language", language,
    ]
    try:
        # AimLog 运行在没有控制台的 pythonw.exe 里；不隐藏窗口的话，Windows 会为
        # powershell.exe 新建一个可见的大控制台，打断游戏并抢走前台焦点。
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return {"engine": "windows_ocr", "error": str(exc), "lines": []}
    out = (proc.stdout or "").strip()
    if proc.returncode != 0 or not out:
        return {"engine": "windows_ocr", "error": (proc.stderr or out or "OCR failed").strip()[:500], "lines": []}
    try:
        return json.loads(out.splitlines()[-1])
    except ValueError:
        return {"engine": "windows_ocr", "error": "could not parse OCR output", "lines": []}


def _number_from_text(text: str) -> float | None:
    m = NUM_RE.search(text)
    if not m:
        return None
    raw = m.group(0).replace(",", "").replace(" ", "")
    try:
        return float(raw)
    except ValueError:
        return None


def parse_summary_lines(lines: list[dict]) -> list[dict]:
    """Read conservative label→number pairs from OCR lines.

    A field is given a high heuristic confidence only when a known label and a
    number occur on the same OCR line. Loose single-number guesses are never
    accepted automatically.
    """
    norm_lines = [{"raw": l.get("text", ""), "text": _norm(l.get("text", "")), "words": l.get("words") or []} for l in lines]
    found: dict[str, dict] = {}
    for i, line in enumerate(norm_lines):
        text = line["text"]
        if not text:
            continue
        for key, pat in LABEL_PATTERNS:
            if key == "score" and HIGH_SCORE_RE.search(text):
                continue
            m = pat.search(text)
            if not m:
                continue
            rest = text[m.end():]
            val = _number_from_text(rest)
            confidence = 0.88
            if val is None:
                # Label and value in adjacent rows is common on summary cards.
                for nxt in norm_lines[i + 1:i + 3]:
                    if len(nxt["text"]) <= 30 and _number_from_text(nxt["text"]) is not None and not re.search(r"[A-Za-z]{3,}", nxt["text"]):
                        val = _number_from_text(nxt["text"])
                        confidence = 0.80
                        break
            if val is None:
                continue
            if key == "accuracy" and not (0 <= val <= 100):
                confidence = 0.40
            if key in ("score", "kills", "shots", "hits", "misses", "damage", "kills_per_sec") and val < 0:
                confidence = 0.40
            metric = importer.make_metric(
                key,
                val,
                source="ocr",
                # One OCR pass is never enough to silently write a number.
                # A second, independent pass with the same value promotes it.
                state="pending",
                raw_text=text,
                confidence=confidence,
            )
            # First occurrence is usually the main summary KPI.
            if key not in found or metric["confidence"] > found[key]["confidence"]:
                found[key] = metric
    return list(found.values())


def _same_value(a: float, b: float) -> bool:
    tol = max(1.0 if abs(a) >= 1000 else 0.05, abs(a) * 0.005)
    return abs(a - b) <= tol


def merge_fields(conn: sqlite3.Connection, round_id: int, fields: list[dict], screenshot_path: str | None = None) -> dict:
    """Merge OCR candidates into a round without overwriting confirmed contradictions."""
    r = conn.execute("SELECT id, uid, game, score, score_state FROM rounds WHERE id = ?", (round_id,)).fetchone()
    if not r:
        raise ValueError("round not found")
    accepted: list[str] = []
    pending: list[str] = []
    conflicts: list[str] = []
    now = timeutil.utc_now_iso()
    for m in fields:
        key = m["key"]
        val = m.get("value")
        if val is None:
            continue
        existing = conn.execute("SELECT * FROM metrics WHERE round_id = ? AND key = ?", (round_id, key)).fetchone()
        # Kovaak's score is the one value that local CSV cannot provide. Other
        # OCR-only numbers are not allowed to create new automatic metrics;
        # they can still be entered manually after looking at the screenshot.
        if key != "score" and existing is None:
            continue
        state = m.get("state") or "pending"
        # OCR is only a fallback suggestion. Never downgrade or overwrite a
        # value confirmed by the game's own CSV/JSON or entered by the user.
        if existing and existing["state"] == "confirmed" and existing["source"] != "ocr":
            if existing["value"] is not None and not _same_value(float(existing["value"]), float(val)):
                conflicts.append(key)
                db.log_change(conn, rid, key, existing["value"], val, "ocr_conflict")
            continue
        if existing and existing["state"] == "confirmed" and existing["value"] is not None:
            if not _same_value(float(existing["value"]), float(val)):
                conflicts.append(key)
                db.log_change(conn, round_id, key, existing["value"], val, "ocr_conflict")
            continue
        if existing and existing["source"] == "user" and existing["state"] == "confirmed":
            continue
        if existing:
            conn.execute(
                """
                UPDATE metrics SET label=?, value=?, value_text=?, unit=?, direction=?, decimals=?, primary_metric=?,
                                   source=?, raw_text=?, confidence=?, state=?, updated_at=?
                WHERE round_id=? AND key=?
                """,
                (
                    m["label"], val, m.get("raw_text"), m.get("unit", ""), m.get("direction", "higher"),
                    int(m.get("decimals", 2)), int(m.get("primary", 1)), "ocr", m.get("raw_text"),
                    m.get("confidence"), state, now, round_id, key,
                ),
            )
        else:
            conn.execute(
                """
                INSERT INTO metrics(round_id, key, label, value, value_text, unit, direction, decimals, primary_metric,
                                    source, raw_text, confidence, state, updated_at)
                VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 'ocr', ?, ?, ?, ?)
                """,
                (
                    round_id, key, m["label"], val, m.get("raw_text"), m.get("unit", ""), m.get("direction", "higher"),
                    int(m.get("decimals", 2)), int(m.get("primary", 1)), m.get("raw_text"), m.get("confidence"), state, now,
                ),
            )
        if key == "score":
            if state == "confirmed":
                conn.execute("UPDATE rounds SET score = ?, score_state = 'confirmed' WHERE id = ?", (val, round_id))
                accepted.append(key)
            else:
                conn.execute("UPDATE rounds SET score_state = 'pending', updated_at = ? WHERE id = ?", (now, round_id))
                pending.append(key)
        else:
            (accepted if state == "confirmed" else pending).append(key)
    if screenshot_path:
        conn.execute("UPDATE rounds SET screenshot_path = COALESCE(screenshot_path, ?) WHERE id = ?", (screenshot_path, round_id))
    db.recompute_status(conn, round_id)
    return {"accepted": accepted, "pending": pending, "conflicts": conflicts}


def ocr_round_image(conn: sqlite3.Connection, round_id: int, image_path: str | Path, *, save_screenshot: bool = False) -> dict:
    r = conn.execute("SELECT id, game, screenshot_path FROM rounds WHERE id = ?", (round_id,)).fetchone()
    if not r:
        raise ValueError("round not found")
    image_path = Path(image_path)
    shot_rel = None
    if save_screenshot:
        dest = paths.media_dir("screenshots") / f"round-{round_id}-{int(timeutil.now_local().timestamp())}.png"
        import shutil

        shutil.copyfile(image_path, dest)
        shot_rel = str(dest.relative_to(paths.get_data_dir())).replace("\\", "/")
    result = run_ocr(image_path)
    fields = parse_summary_lines(result.get("lines") or [])
    # Two independent frames that agree on the same number are our confidence
    # gate. Windows OCR does not expose a numeric confidence, so this is more
    # honest than treating one heuristic pass as ground truth.
    prior = conn.execute(
        "SELECT result_json FROM ocr_attempts WHERE round_id = ? ORDER BY id DESC LIMIT 6", (round_id,)
    ).fetchall()
    prior_fields: list[dict] = []
    for row in prior:
        try:
            old = json.loads(row["result_json"] or "{}")
            prior_fields.extend(parse_summary_lines(old.get("lines") or []))
        except (ValueError, TypeError, AttributeError):
            pass
    for f in fields:
        val = f.get("value")
        if val is None:
            continue
        # Only the score has no independent local source for Kovaak's. Other
        # summary numbers are cross-checked against CSV/JSON and stay pending
        # unless the user confirms them; this prevents a two-frame repeat of
        # the same OCR misread from becoming "confirmed".
        if r["game"] != "kovaaks" and f["key"] == "score" and any(p.get("key") == f["key"] and p.get("value") is not None and _same_value(float(p["value"]), float(val)) for p in prior_fields):
            f["state"] = "confirmed"
    merge = merge_fields(conn, round_id, fields, screenshot_path=shot_rel)
    conn.execute(
        """
        INSERT INTO ocr_attempts(round_id, screenshot_path, engine, text, result_json, confidence, status, created_at)
        VALUES(?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            round_id, shot_rel, result.get("engine", "windows_ocr"),
            "\n".join(l.get("text", "") for l in (result.get("lines") or [])),
            json.dumps(result, ensure_ascii=False),
            max([f.get("confidence") or 0 for f in fields], default=0.0),
            "error" if result.get("error") else ("conflict" if merge["conflicts"] else ("ok" if fields else "no_fields")),
            timeutil.utc_now_iso(),
        ),
    )
    conn.commit()
    return {"fields": fields, "merge": merge, "ocr_error": result.get("error"), "lines": [l.get("text", "") for l in (result.get("lines") or [])]}


def live_ocr_once(conn: sqlite3.Connection, *, now=None, max_attempts: int = 3, window_seconds: int = 40) -> dict:
    """Capture and read the just-finished game's summary while it is still on screen.

    This is deliberately conservative: only the foreground game's own recent
    rounds are considered, a round gets at most three attempts, and no values
    are invented if no summary labels are visible.
    """
    from . import 录制 as capture

    info = capture.foreground_game()
    if not info:
        return {"processed": 0, "reason": "no supported foreground game"}
    if info.get("game") == "kovaaks":
        # KovaaK's score comes from the official Stats CSV footer, not OCR.
        return {"processed": 0, "reason": "kovaaks scores come from stats csv"}
    now = now or timeutil.now_local()
    lo = timeutil.iso_local(now - timedelta(seconds=window_seconds))
    hi = timeutil.iso_local(now - timedelta(seconds=0.8))
    rows = conn.execute(
        """
        SELECT id, game, ended_at FROM rounds
        WHERE ended_at >= ? AND ended_at <= ? AND (screenshot_path IS NULL OR status = 'pending')
        ORDER BY ended_at DESC, id DESC
        """,
        (lo, hi),
    ).fetchall()
    processed = 0
    for r in rows:
        if r["game"] != info["game"]:
            continue
        rid = int(r["id"])
        attempts = conn.execute(
            "SELECT created_at FROM ocr_attempts WHERE round_id = ? ORDER BY id DESC", (rid,)
        ).fetchall()
        if len(attempts) >= max_attempts:
            continue
        last_dt = timeutil.parse_iso(attempts[0]["created_at"]) if attempts else None
        if last_dt and (now - last_dt).total_seconds() < 3.0:
            continue
        shot_dir = paths.media_dir("screenshots")
        shot = shot_dir / f"round-{rid}-summary.png"
        if not capture.grab_window_png(info["hwnd"], shot):
            continue
        processed += 1
        result = ocr_round_image(conn, rid, shot, save_screenshot=False)
        got_fields = bool(result.get("fields"))
        if got_fields or r["game"] == "aimlabs" or len(attempts) + 1 >= max_attempts:
            rel = str(shot.relative_to(paths.get_data_dir())).replace("\\", "/")
            conn.execute("UPDATE rounds SET screenshot_path = COALESCE(screenshot_path, ?) WHERE id = ?", (rel, rid))
            conn.commit()
    return {"processed": processed}
