"""Create a deterministic synthetic library for documentation screenshots and manual demos."""
from __future__ import annotations

import os
import random
import sys
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from 瞄准日志 import 数据库 as db, 导入 as importer, 路径 as paths, 时间工具 as timeutil  # noqa: E402


def main() -> None:
    target = Path(sys.argv[1]) if len(sys.argv) > 1 else paths.get_data_dir() / "demo"
    os.environ["AIMLOG_DATA_DIR"] = str(target)
    os.environ["AIMLOG_CONFIG_DIR"] = str(target / "config")
    if paths.db_path().exists():
        paths.db_path().unlink()
    db.init_db()
    conn = db.connect()
    db.set_setting(conn, "retention_mode", "extremes")
    db.set_setting(conn, "retention_confirmed", "1")
    conn.commit()
    rng = random.Random(42)
    today = timeutil.now_local().date()
    projects = [
        ("aimlabs", "Gridshot", 38500, 8200, 0.55, 86),
        ("aimlabs", "Sixshot", 27500, 5200, 0.36, 142),
        ("aimlabs", "VT Angleswitch Novice", 52500, 7800, 0.48, 88),
        ("kovaaks", "1wall9000targets small (60 sec)", 9820, 1200, 0.18, 138),
        ("kovaaks", "Smoothbot Voltaic", 22400, 4700, 0.42, 93),
        ("kovaaks", "PGTI Voltaic Easy", 37600, 6500, 0.50, 27),
    ]
    uid_n = 0
    for day_offset in range(47, -1, -1):
        d = today - timedelta(days=day_offset)
        if rng.random() < 0.16:
            continue
        for game, name, base, span, growth, focus in projects:
            if rng.random() > (0.34 if day_offset < 12 else 0.22):
                continue
            n_today = 2 if rng.random() < 0.35 else 1
            for rep in range(n_today):
                uid_n += 1
                t = rng.uniform(0.0, 1.0)
                score = max(1, round((base + span * (growth * (47 - day_offset) / 47 + rng.gauss(0, 0.10))) / 10) * 10)
                accuracy = max(20, min(99.8, focus + rng.gauss(0, 5.0) + (47 - day_offset) * 0.05))
                minute = 19 + (uid_n * 7) % 90
                end = datetime(d.year, d.month, d.day, 20, 0, tzinfo=timeutil.now_local().tzinfo) + timedelta(minutes=minute)
                start = end - timedelta(seconds=60)
                metrics = [
                    importer.make_metric("score", score, source="demo", confidence=1.0),
                    importer.make_metric("accuracy", accuracy, source="demo", confidence=1.0),
                    importer.make_metric("kills", round(rng.uniform(40, 160)), source="demo", confidence=1.0),
                ]
                if game == "aimlabs":
                    metrics += [
                        importer.make_metric("shots", round(rng.uniform(90, 260)), source="demo", confidence=1.0),
                        importer.make_metric("kills_per_sec", round(rng.uniform(1.8, 3.3), 2), source="demo", confidence=1.0),
                        importer.make_metric("reaction_time", round(rng.uniform(360, 520), 1), source="demo", confidence=1.0),
                    ]
                else:
                    metrics += [
                        importer.make_metric("avg_kill_time", round(rng.uniform(0.3, 0.65), 3), source="demo", confidence=1.0),
                        importer.make_metric("misses", round(rng.uniform(5, 60)), source="demo", confidence=1.0),
                    ]
                data = {
                    "uid": f"demo:{uid_n}", "game": game, "project": name,
                    "started_at": timeutil.iso_local(start), "ended_at": timeutil.iso_local(end),
                    "local_date": end.date().isoformat(), "duration_ms": 60000,
                    "score": score, "score_state": "confirmed", "metrics": metrics,
                    "config": {"input_device": "MOUSE"} if game == "aimlabs" else {"dpi": 1600, "fov": 105, "resolution": "2560x1600"},
                    "source": "demo", "source_ref": "synthetic",
                }
                db.insert_round(conn, data)
    conn.commit()
    total = conn.execute("SELECT COUNT(*) FROM rounds").fetchone()[0]
    conn.close()
    print(f"demo data ready at {target}: {total} synthetic rounds")


if __name__ == "__main__":
    main()
