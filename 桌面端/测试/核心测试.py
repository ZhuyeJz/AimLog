from __future__ import annotations

import json
import os
import array
import http.client
import io
import inspect
import re
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from unittest import mock
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from 瞄准日志 import 分析 as analytics, 录制 as capture, 数据库 as db, 数据迁移 as datamove, 导入 as importer, 文字识别 as ocr, 服务 as service, 路径 as paths, 录像保留 as retention, 时间工具 as timeutil, AI复盘 as ai, 枪声计时 as gun, 峰谷价 as pricing, 周期 as cycle, 对比复盘 as group_ai, 局内表现 as performance, 桌面 as desktop, 训练法 as guides, 动作分析 as action, 鼠标输入 as rawinput, 教练对照 as coach, 自动复盘 as auto_review  # noqa: E402


class DataDirDefaultTests(unittest.TestCase):
    def test_default_data_dir_follows_install_drive(self):
        with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(paths, "APP_DIR", Path(r"C:\Users\demo\AppData\Local\Programs\AimLog\程序")):
            os.environ.pop("AIMLOG_DATA_DIR", None)
            self.assertEqual(paths.default_data_dir(), Path(r"C:\AimLog Data"))
        with mock.patch.dict(os.environ, {}, clear=False), mock.patch.object(paths, "APP_DIR", Path(r"D:\Tools\AimLog\程序")):
            os.environ.pop("AIMLOG_DATA_DIR", None)
            self.assertEqual(paths.default_data_dir(), Path(r"D:\AimLog Data"))
        with mock.patch.dict(os.environ, {"LOCALAPPDATA": r"C:\Users\demo\AppData\Local"}, clear=False), mock.patch.object(paths, "APP_DIR", Path("relative/程序")):
            os.environ.pop("AIMLOG_DATA_DIR", None)
            self.assertEqual(paths.default_data_dir(), Path(r"C:\Users\demo\AppData\Local") / "AimLog" / "Data")

    def test_env_or_saved_pointer_still_overrides_default(self):
        with mock.patch.dict(os.environ, {"AIMLOG_DATA_DIR": r"Z:\CustomData"}, clear=False), mock.patch.object(paths, "APP_DIR", Path(r"C:\Apps\AimLog\程序")):
            self.assertEqual(paths.default_data_dir(), Path(r"Z:\CustomData"))
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "cfg"
            with mock.patch.dict(os.environ, {"AIMLOG_CONFIG_DIR": str(cfg)}, clear=False), mock.patch.object(paths, "APP_DIR", Path(r"C:\Apps\AimLog\程序")):
                os.environ.pop("AIMLOG_DATA_DIR", None)
                # No pointer yet: the default is the install drive, not whichever drive has the most free space.
                self.assertEqual(paths.get_data_dir(create=False), Path(r"C:\AimLog Data"))
                chosen = Path(td) / "chosen"
                chosen.mkdir()
                paths.set_data_dir(chosen)
                self.assertEqual(paths.get_data_dir(create=False), chosen.resolve())


class DataDirMoveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="aimlog-move-")
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        self.old = self.root / "C盘" / "AimLog Data"
        self.new = self.root / "D盘" / "AimLog Data"
        self.cfg = self.root / "cfg"
        env_patch = mock.patch.dict(os.environ, {"AIMLOG_CONFIG_DIR": str(self.cfg)}, clear=True)
        env_patch.start()
        self.addCleanup(env_patch.stop)
        paths.set_data_dir(self.old)
        db.init_db()
        conn = db.connect()
        try:
            db.set_setting(conn, "theme", "light")
            conn.commit()
        finally:
            conn.close()
        (self.old / "media" / "clips").mkdir(parents=True, exist_ok=True)
        (self.old / "media" / "clips" / "round-1.mp4").write_bytes(b"clip-data" * 200)
        (self.old / "captures" / "sessions").mkdir(parents=True, exist_ok=True)
        (self.old / "captures" / "sessions" / "part.bin").write_bytes(b"capture" * 33)
        (self.old / "backups" / "old.db").write_bytes(b"backup" * 17)
        (self.old / "logs" / "aimlog.log").write_text("old log line\n", encoding="utf-8")
        (self.old / "ui-profile" / "Default").mkdir(parents=True, exist_ok=True)
        (self.old / "ui-profile" / "Default" / "Cache.bin").write_bytes(b"browser cache")

    def test_move_copies_verifies_switches_and_cleanup_removes_only_old(self):
        res = db.move_data_dir(str(self.new))
        self.assertTrue(res["moved"])
        self.assertEqual(Path(res["data_dir"]), self.new.resolve())
        self.assertEqual(Path(res["old_dir"]), self.old.resolve())
        self.assertEqual(paths.get_data_dir(create=False).resolve(), self.new.resolve())
        for rel in ("media/clips/round-1.mp4", "captures/sessions/part.bin", "backups/old.db"):
            self.assertEqual((self.new / rel).read_bytes(), (self.old / rel).read_bytes())
        self.assertEqual((self.new / "logs" / "aimlog.log").read_text(encoding="utf-8"), "old log line\n")
        self.assertFalse((self.new / "ui-profile").exists(), "migrating must not copy the live Edge cache")
        self.assertTrue(self.old.exists(), "source stays until the cleanup phase finishes")
        self.assertEqual([Path(x) for x in datamove.pending_cleanup_dirs()], [self.old.resolve()])
        conn = db.connect()
        try:
            self.assertEqual(db.get_setting(conn, "theme"), "light")
            self.assertEqual(conn.execute("PRAGMA quick_check").fetchone()[0], "ok")
        finally:
            conn.close()
        result = datamove.remove_old_data_dir(res["old_dir"])
        self.assertTrue(result["removed"], result)
        self.assertFalse(self.old.exists())
        self.assertEqual(datamove.pending_cleanup_dirs(), [])
        self.assertTrue((self.new / "media" / "clips" / "round-1.mp4").is_file())
        self.assertTrue((self.new / "aimlog.db").is_file())

    def test_move_refuses_same_nested_or_nonempty_target(self):
        with self.assertRaisesRegex(ValueError, "相同"):
            db.move_data_dir(str(self.old))
        with self.assertRaisesRegex(ValueError, "互相包含"):
            db.move_data_dir(str(self.old / "nested"))
        with self.assertRaisesRegex(ValueError, "互相包含"):
            db.move_data_dir(str(self.root))
        nonempty = self.root / "existing"
        nonempty.mkdir()
        (nonempty / "keep.txt").write_text("keep", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "空文件夹"):
            db.move_data_dir(str(nonempty))
        self.assertEqual((nonempty / "keep.txt").read_text(encoding="utf-8"), "keep")
        another_dir = self.root / "old D data"
        another_dir.mkdir()
        (another_dir / "aimlog.db").write_bytes(b"existing library")
        with self.assertRaisesRegex(ValueError, "空文件夹"):
            db.move_data_dir(str(another_dir))
        self.assertEqual((another_dir / "aimlog.db").read_bytes(), b"existing library")
        self.assertEqual(paths.get_data_dir(create=False).resolve(), self.old.resolve())
        self.assertEqual(datamove.pending_cleanup_dirs(), [])

    def test_cleanup_guards_current_unregistered_and_parent(self):
        res = db.move_data_dir(str(self.new))
        current = datamove.remove_old_data_dir(str(self.new))
        self.assertFalse(current["removed"])
        self.assertTrue((self.new / "aimlog.db").is_file())
        parent_dir = datamove.remove_old_data_dir(str(self.old.parent))
        self.assertFalse(parent_dir["removed"])
        self.assertTrue(self.old.exists())
        stray = self.root / "not_registered"
        stray.mkdir()
        (stray / "aimlog.db").write_bytes(b"do not delete")
        unregistered = datamove.remove_old_data_dir(str(stray))
        self.assertFalse(unregistered["removed"])
        self.assertTrue((stray / "aimlog.db").is_file())
        self.assertTrue(datamove.remove_old_data_dir(res["old_dir"])["removed"])
        self.assertFalse(self.old.exists())

    def test_pending_cleanup_resumes_after_restart(self):
        res = db.move_data_dir(str(self.new))
        self.assertTrue(self.old.exists(), "simulate process ending before background cleanup runs")
        results = datamove.cleanup_pending_old_dirs()
        self.assertEqual(len(results), 1)
        self.assertTrue(results[0]["removed"], results)
        self.assertFalse(self.old.exists())
        self.assertEqual(datamove.pending_cleanup_dirs(), [])
        self.assertTrue((self.new / "aimlog.db").is_file())

    def test_logging_follows_new_dir_and_releases_old(self):
        import logging

        root = logging.getLogger()
        old_handlers = list(root.handlers)
        old_level = root.level
        handler = logging.FileHandler(self.old / "logs" / "aimlog.log", encoding="utf-8")
        try:
            root.handlers = [handler]
            root.setLevel(logging.INFO)
            res = db.move_data_dir(str(self.new))
            self.assertTrue(datamove.redirect_file_logging())
            logging.getLogger("aimlog.test").warning("写入新目录日志")
            for h in root.handlers:
                h.flush()
            self.assertIn("写入新目录日志", (self.new / "logs" / "aimlog.log").read_text(encoding="utf-8"))
            self.assertNotIn("写入新目录日志", (self.old / "logs" / "aimlog.log").read_text(encoding="utf-8"))
            self.assertTrue(datamove.remove_old_data_dir(res["old_dir"])["removed"])
        finally:
            for h in list(root.handlers):
                try:
                    h.close()
                except Exception:
                    pass
            root.handlers = old_handlers
            root.setLevel(old_level)


class TempDataCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix="aimlog-test-")
        os.environ["AIMLOG_DATA_DIR"] = self.tmp.name
        os.environ["AIMLOG_CONFIG_DIR"] = str(Path(self.tmp.name) / "config")
        db.init_db()
        self.conn = db.connect()

    def tearDown(self):
        self.conn.close()
        self.tmp.cleanup()

    def add_round(self, uid, *, game="aimlabs", project="Gridshot", score=100.0, ended="2026-12-21T10:00:00+08:00",
                  video=True, pinned=False, score_state=None, state="confirmed"):
        end_dt = datetime.fromisoformat(ended)
        start_dt = end_dt - timedelta(seconds=60)
        if score_state is None:
            score_state = "confirmed" if score is not None else "missing"
        if score is None:
            state = "missing"
        metrics = [importer.make_metric("score", score, source="manual", state=state)]
        data = {
            "uid": uid, "game": game, "project": project,
            "started_at": start_dt.isoformat(), "ended_at": end_dt.isoformat(),
            "local_date": end_dt.date().isoformat(), "duration_ms": 60000,
            "score": score if score_state == "confirmed" else None, "score_state": score_state,
            "metrics": metrics, "source": "manual", "source_ref": uid,
        }
        rid, _ = db.insert_round(self.conn, data)
        if video:
            rel = f"media/clips/{uid}.mp4"
            file = paths.get_data_dir() / rel
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_bytes(b"fake video for retention tests")
            self.conn.execute("UPDATE rounds SET video_path = ?, video_state = 'available', pinned = ? WHERE id = ?", (rel, int(pinned), rid))
        self.conn.commit()
        return rid


class ParserTests(unittest.TestCase):
    def test_aimlabs_parser_and_deduped_uid(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "a.json"
            p.write_text(json.dumps({
                "taskName": "Gridshot", "score": 40365, "startedAt": 1788926658898, "endedAt": 1788926718911,
                "duration": 60, "playDuration": 60013, "inputDevice": ["MOUSE"], "taskId": "gridshot",
                "appVersion": "v2.0.6.1", "metaData": {"taskCompleted": True},
                "performanceData": {"shotsTotal": 100, "hitsTotal": 80, "missesTotal": 20, "accTotal": 80.0,
                                    "killTotal": 12, "timePerKill": 0.5, "rtTotal": 382.8, "accB0": 50.0},
            }), encoding="utf-8")
            d = importer.parse_aimlabs_json(p)
            self.assertEqual(d["uid"], "aimlabs:replay:a")
            self.assertEqual(d["project"], "Gridshot")
            self.assertEqual(d["score"], 40365.0)
            m = {x["key"]: x for x in d["metrics"]}
            self.assertEqual(m["accuracy"]["value"], 80.0)
            self.assertEqual(m["kills"]["value"], 12)
            self.assertFalse(m["x_accB0"]["primary"])
            self.assertEqual(d["config"]["input_device"], "MOUSE")

    def test_kovaaks_parser_reads_official_score_and_footer_config(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "Gridshot Ultimate (60 sec) - Challenge - 2026.12.21-14.22.08 Stats.csv"
            p.write_text(
                "Kill #,Timestamp,Bot,Weapon,TTK,Shots,Hits,Accuracy,Damage Done,Damage Possible,Efficiency,Cheated,OverShots\n"
                "1,14:21:09.511,target,BB Gun,0.000000s,1,1,1.0,1.0,1.0,1.0,0,0\n"
                "2,14:21:12.511,target,BB Gun,0.500000s,3,1,0.333,1.0,3.0,0.333,0,1\n"
                "DPI:,1600,,,,\nFOV:,88.0,,,,\nScore:,67.919189,,,,\nResolution:,2560x1600,,,,\n",
                encoding="utf-8",
            )
            d = importer.parse_kovaaks_csv(p)
            self.assertEqual(d["project"], "Gridshot Ultimate (60 sec)")
            self.assertEqual(d["score_state"], "confirmed")
            self.assertAlmostEqual(d["score"], 67.919189)
            self.assertEqual(d["duration_ms"], 60000)
            self.assertEqual(d["started_at"], "2026-12-21T14:21:08.000+08:00")
            m = {x["key"]: x for x in d["metrics"]}
            self.assertEqual(m["score"]["state"], "confirmed")
            self.assertEqual(m["score"]["source"], "kovaaks_csv")
            self.assertAlmostEqual(m["score"]["value"], 67.919189)
            self.assertEqual(m["score"]["raw_text"], "Score: 67.919189")
            self.assertEqual(m["kills"]["value"], 2)
            self.assertEqual(m["shots"]["value"], 4)
            self.assertEqual(m["hits"]["value"], 2)
            self.assertAlmostEqual(m["accuracy"]["value"], 50.0)
            self.assertAlmostEqual(m["avg_kill_time"]["value"], 0.25)
            self.assertEqual(d["config"]["dpi"], 1600.0)
            self.assertEqual(d["config"]["resolution"], "2560x1600")

    def test_kovaaks_score_zero_is_valid_but_missing_or_invalid_is_unknown(self):
        with tempfile.TemporaryDirectory() as td:
            rows = (
                "Kill #,Timestamp,Bot,Weapon,TTK,Shots,Hits,Accuracy,Damage Done,Damage Possible,Efficiency,Cheated,OverShots\n"
                "1,22:58:01.000,target,BB Gun,0.000000s,1,1,1.0,1.0,1.0,1.0,0,0\n"
            )
            cases = {
                "Score:,0,,,,": (0.0, "confirmed"),
                "Score:,-1,,,,": (None, "missing"),
                "Score:,not-a-number,,,,": (None, "missing"),
                "Score:,NaN,,,,": (None, "missing"),
                "": (None, "missing"),
            }
            for i, (footer, expected) in enumerate(cases.items()):
                p = Path(td) / f"case{i} (60 sec) - Challenge - 2026.12.22-22.58.{i:02d} Stats.csv"
                p.write_text(rows + (footer + "\n" if footer else ""), encoding="utf-8")
                d = importer.parse_kovaaks_csv(p)
                m = {x["key"]: x for x in d["metrics"]}["score"]
                self.assertEqual((d["score"], d["score_state"]), expected, footer)
                self.assertEqual(m["value"], expected[0], footer)
                self.assertEqual(m["state"], expected[1], footer)


class OcrParserTests(unittest.TestCase):
    def test_fullwidth_and_split_numbers(self):
        lines = [{"text": "Score 12 ， 345"}, {"text": "Accuracy 87 ． 6 ％"}, {"text": "Kills 142"},
                 {"text": "unrelated 999"}]
        fields = {f["key"]: f for f in ocr.parse_summary_lines(lines)}
        self.assertEqual(fields["score"]["value"], 12345.0)
        self.assertEqual(fields["accuracy"]["value"], 87.6)
        self.assertEqual(fields["kills"]["value"], 142)
        self.assertEqual(fields["score"]["state"], "pending")

    def test_loose_adjacent_rows_are_pending(self):
        fields = {f["key"]: f for f in ocr.parse_summary_lines([{"text": "Accuracy"}, {"text": "88.5%"}])}
        self.assertEqual(fields["accuracy"]["value"], 88.5)
        self.assertEqual(fields["accuracy"]["state"], "pending")

    def test_high_score_is_never_taken_as_round_score(self):
        for line in ("Current High Score: 80.71", "Best Score 80.71", "历史最高分：80.71", "最高得分 80.71"):
            keys = {f["key"] for f in ocr.parse_summary_lines([{"text": line}])}
            self.assertNotIn("score", keys, line)
        fields = {f["key"]: f for f in ocr.parse_summary_lines([{"text": "Score: 67.92"}])}
        self.assertAlmostEqual(fields["score"]["value"], 67.92)
        self.assertEqual(fields["score"]["state"], "pending")


class OcrMergeProtectionTests(TempDataCase):
    def test_ocr_does_not_downgrade_confirmed_csv_score(self):
        rid = self.add_round("csv-score-guard", game="kovaaks", project="1wall", score=100.0)
        self.conn.execute("UPDATE metrics SET source='kovaaks_csv' WHERE round_id=? AND key='score'", (rid,))
        self.conn.commit()
        fields = ocr.parse_summary_lines([{"text": "Score: 100"}])
        result = ocr.merge_fields(self.conn, rid, fields)
        self.assertEqual(result["pending"], [])
        self.conn.commit()
        row = self.conn.execute("SELECT source, state, value FROM metrics WHERE round_id=? AND key='score'", (rid,)).fetchone()
        self.assertEqual(row["source"], "kovaaks_csv")
        self.assertEqual(row["state"], "confirmed")
        self.assertEqual(row["value"], 100.0)
        self.assertEqual(self.conn.execute("SELECT status FROM rounds WHERE id=?", (rid,)).fetchone()[0], "complete")


class KovaaksScoreBackfillTests(TempDataCase):
    ROWS = (
        "Kill #,Timestamp,Bot,Weapon,TTK,Shots,Hits,Accuracy,Damage Done,Damage Possible,Efficiency,Cheated,OverShots\n"
        "1,22:58:01.000,target,BB Gun,0.000000s,1,1,1.0,1.0,1.0,1.0,0,0\n"
        "2,22:58:02.000,target,BB Gun,0.500000s,3,1,0.333,1.0,3.0,0.333,0,1\n"
    )

    def _csv(self, td, stamp, score=None):
        p = Path(td) / f"Gridshot Ultimate (60 sec) - Challenge - {stamp} Stats.csv"
        footer = (f"Score:,{score},,,,\n" if score is not None else "") + "DPI:,1600,,,,\n"
        p.write_text(self.ROWS + footer, encoding="utf-8")
        return p

    def _insert_old(self, p):
        d = importer.parse_kovaaks_csv(p)
        d["score"] = None
        d["score_state"] = "missing"
        for m in d["metrics"]:
            if m["key"] == "score":
                m["value"] = None
                m["state"] = "missing"
                m["raw_text"] = None
        rid, _ = db.insert_round(self.conn, d)
        self.conn.commit()
        return rid

    def _score(self, rid):
        r = self.conn.execute("SELECT score, score_state, status FROM rounds WHERE id=?", (rid,)).fetchone()
        m = self.conn.execute("SELECT value, source, state, raw_text FROM metrics WHERE round_id=? AND key='score'", (rid,)).fetchone()
        return dict(r) | {"metric": dict(m)}

    def test_backfill_repairs_missing_and_ocr_scores_but_keeps_manual(self):
        with tempfile.TemporaryDirectory() as td:
            r_missing = self._insert_old(self._csv(td, "2026.12.22-22.58.58", "67.919189"))
            r_ocr = self._insert_old(self._csv(td, "2026.12.21-23.50.20", "67.236366"))
            self.conn.execute(
                "UPDATE metrics SET value=80.0, raw_text='Current High Score:80,71', source='ocr', state='confirmed' WHERE round_id=? AND key='score'",
                (r_ocr,),
            )
            self.conn.execute("UPDATE rounds SET score=80.0, score_state='confirmed' WHERE id=?", (r_ocr,))
            r_user = self._insert_old(self._csv(td, "2026.12.21-14.22.08", "80.705887"))
            self.conn.execute(
                "UPDATE metrics SET value=99.0, raw_text='99', source='user', state='confirmed' WHERE round_id=? AND key='score'",
                (r_user,),
            )
            self.conn.execute("UPDATE rounds SET score=99.0, score_state='confirmed' WHERE id=?", (r_user,))
            db.recompute_status(self.conn, r_user)
            self.conn.commit()

            stats = importer.backfill_kovaaks_scores(self.conn)
            self.assertEqual((stats["updated"], stats["skipped_manual"], stats["unresolved"], stats["already_ok"]), (2, 1, 0, 0))
            self.assertEqual({d["round_id"] for d in stats["details"]}, {r_missing, r_ocr})

            got = self._score(r_missing)
            self.assertAlmostEqual(got["score"], 67.919189)
            self.assertEqual(got["score_state"], "confirmed")
            self.assertEqual(got["status"], "complete")
            self.assertAlmostEqual(got["metric"]["value"], 67.919189)
            self.assertEqual((got["metric"]["source"], got["metric"]["state"]), ("kovaaks_csv", "confirmed"))
            self.assertEqual(got["metric"]["raw_text"], "Score: 67.919189")

            got = self._score(r_ocr)
            self.assertAlmostEqual(got["score"], 67.236366)
            self.assertEqual(got["score_state"], "confirmed")
            self.assertEqual(got["status"], "complete")
            self.assertAlmostEqual(got["metric"]["value"], 67.236366)
            self.assertEqual((got["metric"]["source"], got["metric"]["state"]), ("kovaaks_csv", "confirmed"))
            change = self.conn.execute(
                "SELECT old_value, new_value, source FROM changes WHERE round_id=? AND field_key='score' ORDER BY id DESC LIMIT 1", (r_ocr,)
            ).fetchone()
            self.assertEqual(change["source"], "kovaaks_csv_repair")
            self.assertIn("80.0", change["old_value"])
            self.assertAlmostEqual(float(change["new_value"]), 67.236366)

            got = self._score(r_user)
            self.assertEqual((got["score"], got["score_state"]), (99.0, "confirmed"))
            self.assertEqual((got["metric"]["source"], got["metric"]["value"]), ("user", 99.0))

            again = importer.backfill_kovaaks_scores(self.conn)
            self.assertEqual((again["updated"], again["already_ok"], again["skipped_manual"], again["unresolved"]), (0, 2, 1, 0))

    def test_backfill_counts_missing_file_and_csv_without_score_as_unresolved(self):
        with tempfile.TemporaryDirectory() as td:
            p_missing = self._csv(td, "2026.12.22-22.57.57", "70.833328")
            r_missing = self._insert_old(p_missing)
            p_missing.unlink()
            p_no_score = self._csv(td, "2026.12.22-22.54.53", None)
            r_no_score = self._insert_old(p_no_score)
            stats = importer.backfill_kovaaks_scores(self.conn)
            self.assertEqual((stats["updated"], stats["unresolved"]), (0, 2))
            for rid in (r_missing, r_no_score):
                got = self._score(rid)
                self.assertEqual((got["score"], got["score_state"], got["metric"]["source"]), (None, "missing", "kovaaks_csv"))

    def test_scan_runs_backfill_once_and_remembers_it(self):
        with tempfile.TemporaryDirectory() as td:
            rid = self._insert_old(self._csv(td, "2026.12.22-22.58.58", "67.919189"))
            with mock.patch.object(importer, "discover_aimlabs_files", return_value=[]), \
                    mock.patch.object(importer, "discover_kovaaks_files", return_value=[]):
                first = importer.scan_and_import(self.conn)
                self.assertEqual(first["repaired"]["updated"], 1)
                self.assertEqual(db.get_setting(self.conn, importer.KOVAAKS_SCORE_BACKFILL_KEY), "1")
                self.assertAlmostEqual(self._score(rid)["score"], 67.919189)
                second = importer.scan_and_import(self.conn)
                self.assertNotIn("repaired", second)
        self.assertEqual(self._score(rid)["status"], "complete")


class RoundPerformanceTests(TempDataCase):
    """KovaaK's 局内表现事件：只在校验后进入界面和 AI，不能拖垮导入。"""

    SCENARIO = "timeline test (60 sec)"
    STAMP = "2026.12.23-14.55.12"
    CSV = (
        "Kill #,Timestamp,Bot,Weapon,TTK,Shots,Hits,Accuracy,Damage Done,Damage Possible,Efficiency,Cheated,OverShots\n"
        "1,14:54:14.170,target,BB Gun,0.000000s,1,1,1.0,1.0,1.0,1.0,0,0\n"
        "2,14:54:15.133,target,BB Gun,0.500000s,2,1,0.5,1.0,2.0,0.5,0,1\n"
        "Score:,4.5,,,,\n"
    )

    @staticmethod
    def _varint(value):
        value &= (1 << 64) - 1
        out = bytearray()
        while True:
            byte = value & 0x7F
            value >>= 7
            if value:
                out.append(byte | 0x80)
            else:
                out.append(byte)
                return bytes(out)

    @classmethod
    def _tag(cls, field_no, wire_type):
        return cls._varint((field_no << 3) | wire_type)

    @classmethod
    def _vint_field(cls, field_no, value):
        return cls._tag(field_no, 0) + cls._varint(value)

    @classmethod
    def _bytes_field(cls, field_no, data):
        return cls._tag(field_no, 2) + cls._varint(len(data)) + data

    @classmethod
    def _float32_field(cls, field_no, value):
        return cls._tag(field_no, 5) + struct.pack("<f", value)

    @classmethod
    def _perf_bytes(cls, events, scenario=None):
        payload_fields = {"shotsFired": 2, "shotsHit": 3, "shotsMissed": 4, "score": 7, "kills": 8, "overshoots": 10}
        header = (
            cls._bytes_field(1, (scenario or cls.SCENARIO).encode("utf-8"))
            + cls._bytes_field(2, b"hash")
            + cls._vint_field(3, 1798008852000)
            + cls._vint_field(4, 1)
            + cls._vint_field(9, 123)  # 未知 header 字段应被跳过
        )
        data = cls._bytes_field(1, header) + cls._vint_field(99, 7)  # 未知顶层字段
        for t_sec, event_type, value in events:
            field_no = payload_fields[event_type]
            if event_type in ("score", "overshoots"):
                if event_type == "score":
                    payload = cls._float32_field(1, float(value))
                else:
                    payload = cls._vint_field(1, int(value))
            else:
                payload = cls._vint_field(1, int(value))
            event = cls._float32_field(1, float(t_sec)) + cls._bytes_field(field_no, payload) + cls._vint_field(42, 5)
            data += cls._bytes_field(2, event)
        return data

    @staticmethod
    def _ok_events():
        return [
            (1.0, "score", 1.5), (1.0, "kills", 1), (1.0, "shotsFired", 1), (1.0, "shotsHit", 1),
            (2.0, "score", 3.0), (2.0, "kills", 1), (2.0, "shotsFired", 2), (2.0, "shotsHit", 1),
        ]

    def _case(self, slug, events=None, *, write_perf=True, corrupt=None):
        self._perf_seq = getattr(self, "_perf_seq", 0) + 1
        stamp = f"2026.12.23-14.55.{10 + self._perf_seq:02d}"
        game = Path(self.tmp.name) / "games" / slug
        stats_dir = game / "stats"
        stats_dir.mkdir(parents=True)
        csv_path = stats_dir / f"{self.SCENARIO} - Challenge - {stamp} Stats.csv"
        csv_path.write_text(self.CSV, encoding="utf-8")
        data = importer.parse_kovaaks_csv(csv_path)
        rid, _ = db.insert_round(self.conn, data)
        self.conn.commit()
        perf_path = game / "performances" / f"{self.SCENARIO} - Challenge - {stamp} Performance.perf"
        if corrupt is not None:
            perf_path.parent.mkdir(parents=True, exist_ok=True)
            perf_path.write_bytes(corrupt)
        elif write_perf:
            perf_path.parent.mkdir(parents=True, exist_ok=True)
            perf_path.write_bytes(self._perf_bytes(self._ok_events() if events is None else events))
        return rid, perf_path, csv_path

    def test_parse_performance_wire_format_and_unknown_fields(self):
        events = self._ok_events() + [(1.5, "overshoots", -10)]
        parsed = performance.parse_performance_bytes(self._perf_bytes(events))
        self.assertEqual(parsed["header"]["scenario_name"], self.SCENARIO)
        self.assertEqual(parsed["header"]["scenario_hash"], "hash")
        self.assertEqual(parsed["header"]["schema_version"], 1)
        self.assertEqual(len(parsed["events"]), 9)
        self.assertEqual(next(e for e in parsed["events"] if e["type"] == "overshoots")["value"], -10)
        self.assertEqual(parsed["events"], sorted(parsed["events"], key=lambda e: e["t_ms"]))
        checked = performance.validate_performance(
            {"events": [e for e in parsed["events"] if e["type"] != "overshoots"]},
            official_score=4.5, official_kills=2, official_shots=3, official_hits=2, duration_ms=60000,
        )
        self.assertEqual(checked["status"], "available")
        self.assertTrue(checked["shots_reconciled"])
        zero = performance.validate_performance(
            {"events": [{"t_ms": 1000, "type": "shotsFired", "value": 1}]},
            official_score=0.0, official_kills=0.0, official_shots=None, official_hits=None, duration_ms=60000,
        )
        self.assertTrue(zero["available"], "0 杀局没有 kills 事件也应能与官方 0 对账")
        self.assertFalse(zero["shots_reconciled"])
        with self.assertRaises(performance.PerformanceError) as empty:
            performance.parse_performance_bytes(b"")
        self.assertEqual(empty.exception.code, "empty")
        with self.assertRaises(performance.PerformanceError) as large:
            performance.parse_performance_bytes(b"x" * (performance.MAX_PERF_BYTES + 1))
        self.assertEqual(large.exception.code, "too_large")
        with self.assertRaises(performance.PerformanceError):
            performance.parse_performance_bytes(b"\x0a\x05abc")
        self.assertEqual(performance.matching_perf_path(r"C:\Game\stats\demo Stats.csv").name, "demo Performance.perf")

    def test_scan_backfill_api_ai_and_cascade(self):
        rid, perf_path, csv_path = self._case("backfill", write_perf=False)
        with mock.patch.object(importer, "discover_aimlabs_files", return_value=[]), \
                mock.patch.object(importer, "discover_kovaaks_files", return_value=[csv_path]):
            first = importer.scan_and_import(self.conn)
            self.assertEqual(first["performance"]["missing"], 1)
        self.assertEqual(self.conn.execute("SELECT status FROM round_performance WHERE round_id=?", (rid,)).fetchone()[0], "missing")
        self.assertIn("没有找到", self.conn.execute("SELECT error FROM round_performance WHERE round_id=?", (rid,)).fetchone()[0])
        perf_path.parent.mkdir(parents=True, exist_ok=True)
        perf_path.write_bytes(self._perf_bytes(self._ok_events()))
        with mock.patch.object(importer, "discover_aimlabs_files", return_value=[]), \
                mock.patch.object(importer, "discover_kovaaks_files", return_value=[csv_path]):
            second = importer.scan_and_import(self.conn)
            self.assertEqual(second["performance"]["available"], 1)
            again = importer.scan_and_import(self.conn)
            self.assertEqual(again["performance"]["available"], 0)
            self.assertEqual(again["performance"]["checked"], 0)
        status, payload = service.api_round_performance(self.conn, rid)
        self.assertEqual(status, 200)
        self.assertTrue(payload["available"])
        self.assertEqual(payload["status"], "available")
        self.assertTrue(payload["shot_counts_reconciled"])
        self.assertEqual(payload["event_count"], 8)
        self.assertEqual(len(payload["buckets"]), 12)
        self.assertEqual(payload["series"][-1]["score"], 4.5)
        self.assertEqual(payload["series"][-1]["kills"], 2)
        self.assertNotIn(str(self.tmp.name), json.dumps(payload, ensure_ascii=False))
        status, payload = service.api_round_performance(self.conn, rid + 999)
        self.assertEqual(status, 404)
        ev = ai.build_evidence(self.conn, rid, analyze_audio=False)
        self.assertEqual(ev["schema"], "aimlog.ai_evidence.v3")
        self.assertEqual(ai.PROMPT_VERSION, 4)
        self.assertTrue(ev["performance_timeline"]["available"])
        self.assertLessEqual(len(ev["performance_timeline"]["buckets"]), 20)
        self.assertTrue(any("performance_timeline" in x["content"] for x in ai.build_messages(ev)))
        self.assertNotIn(str(self.tmp.name), json.dumps(ev, ensure_ascii=False))
        no_timeline = self.add_round("ai-no-timeline")
        self.assertTrue(any("没有可校验的局内表现时间线" in x for x in ai.build_evidence(self.conn, no_timeline, analyze_audio=False)["limitations"]))
        self.conn.execute("DELETE FROM rounds WHERE id=?", (rid,))
        self.conn.commit()
        self.assertIsNone(self.conn.execute("SELECT 1 FROM round_performance WHERE round_id=?", (rid,)).fetchone())

    def test_shot_count_mismatch_hides_accuracy_but_keeps_timeline(self):
        events = self._ok_events() + [(2.5, "shotsFired", 1), (2.5, "shotsMissed", 1)]
        rid, _, _ = self._case("shots-mismatch", events)
        res = performance.sync_round_performance(self.conn, rid)
        self.conn.commit()
        self.assertEqual(res["status"], "available")
        data = performance.get_round_performance(self.conn, rid)
        self.assertFalse(data["shot_counts_reconciled"])
        self.assertEqual(data["buckets"][0]["score_delta"], 4.5)
        self.assertNotIn("accuracy_pct", data["buckets"][0])
        self.assertTrue(all("shots" not in point for point in data["series"]))
        self.assertIn("射数", data["notes"][-1])
        ev = ai.build_evidence(self.conn, rid, analyze_audio=False)
        self.assertFalse(ev["performance_timeline"]["shot_counts_reconciled"])
        self.assertTrue(any("射数/命中" in x for x in ev["limitations"]))

    def test_bad_or_unverified_file_degrades_without_raising(self):
        rid_bad, bad_perf, bad_csv = self._case("corrupt", corrupt=b"\x0a\x05abc")
        rid_bad2, _, _ = self._case("single-kill", self._ok_events()[:-4])
        rid_bad3, _, _ = self._case("no-file", write_perf=False)
        for rid in (rid_bad, rid_bad2, rid_bad3):
            res = performance.sync_round_performance(self.conn, rid)
            self.assertIn(res["status"], ("error", "unverified", "missing"))
        self.conn.commit()
        self.assertEqual(self.conn.execute("SELECT status FROM round_performance WHERE round_id=?", (rid_bad,)).fetchone()[0], "error")
        self.assertEqual(self.conn.execute("SELECT status FROM round_performance WHERE round_id=?", (rid_bad2,)).fetchone()[0], "unverified")
        for rid in (rid_bad, rid_bad2, rid_bad3):
            data = performance.get_round_performance(self.conn, rid)
            self.assertFalse(data["available"])
            self.assertTrue(data["reason"])
            self.assertFalse(performance.evidence_for_round(self.conn, rid)["available"])
        bad_perf.write_bytes(self._perf_bytes(self._ok_events()))
        with mock.patch.object(importer, "discover_aimlabs_files", return_value=[]), \
                mock.patch.object(importer, "discover_kovaaks_files", return_value=[bad_csv]):
            status, payload = service.api_scan(self.conn, {"force": True})
        self.assertEqual(status, 200)
        self.assertGreaterEqual(payload["performance"]["checked"], 1)
        self.assertTrue(performance.get_round_performance(self.conn, rid_bad)["available"])

    def test_edited_official_metrics_revalidate_or_hide_timeline(self):
        rid, _, _ = self._case("edited-metrics")
        self.assertEqual(performance.sync_round_performance(self.conn, rid)["status"], "available")
        self.conn.commit()
        self.conn.execute("UPDATE rounds SET score=5.0 WHERE id=?", (rid,))
        self.conn.execute("UPDATE metrics SET value=5.0 WHERE round_id=? AND key='score'", (rid,))
        self.conn.commit()
        data = performance.get_round_performance(self.conn, rid)
        self.assertFalse(data["available"])
        self.assertEqual(data["status"], "unverified")
        self.assertIn("修改", data["reason"])
        self.assertFalse(performance.evidence_for_round(self.conn, rid)["available"])
        self.conn.execute("UPDATE rounds SET score=4.5 WHERE id=?", (rid,))
        self.conn.execute("UPDATE metrics SET value=4.5 WHERE round_id=? AND key='score'", (rid,))
        self.conn.execute("UPDATE metrics SET value=5.0 WHERE round_id=? AND key='shots'", (rid,))
        self.conn.commit()
        data = performance.get_round_performance(self.conn, rid)
        self.assertTrue(data["available"])
        self.assertFalse(data["shot_counts_reconciled"])
        self.assertNotIn("shots", data["series"][0])
        self.assertEqual(data["buckets"][0]["kills_delta"], 2)

    def test_schema_upgrade_is_additive_and_aimlabs_is_unsupported(self):
        rid, perf_path, _ = self._case("schema")
        before = self.conn.execute("SELECT COUNT(*), COALESCE(SUM(score),0) FROM rounds").fetchone()
        self.conn.execute("DROP TABLE round_performance")
        self.conn.execute("UPDATE meta SET value='4' WHERE key='schema_version'")
        self.conn.commit()
        db.init_db()
        after = self.conn.execute("SELECT COUNT(*), COALESCE(SUM(score),0) FROM rounds").fetchone()
        self.assertEqual(tuple(before), tuple(after))
        self.assertEqual(self.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], str(db.SCHEMA_VERSION))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM round_performance").fetchone()[0], 0)
        self.assertTrue(perf_path.is_file())
        aid = self.add_round("aimlabs-timeline", game="aimlabs", project="Gridshot")
        data = performance.get_round_performance(self.conn, aid)
        self.assertFalse(data["available"])
        self.assertEqual(data["status"], "unsupported")
        self.assertEqual(performance.sync_due_performances(self.conn)["available"], 1)


class TrainingGuideTests(TempDataCase):
    GUIDE_ID = "test-guide"
    PROJECT_9000 = "Gridshot Ultimate (60 sec)"
    PROJECT_W4TS = "smoothbot Voltaic"

    def _pack(self, **overrides):
        data = {
            "schema": guides.GUIDE_SCHEMA,
            "id": self.GUIDE_ID,
            "version": "test-1",
            "title": "测试训练法",
            "subtitle": "只在本机的测试资料",
            "summary": "先看清，再移动。",
            "notice": "不随安装包分发。",
            "tasks": [
                {"key": "gridshot", "label": "gridshot", "game": "kovaaks", "aliases": [self.PROJECT_9000], "description": "近目标"},
                {"key": "w4ts", "label": "smoothbot", "game": "kovaaks", "aliases": [self.PROJECT_W4TS], "description": "一次定位"},
            ],
            "routine": [{
                "title": "日常练习",
                "steps": [
                    {"kind": "rounds", "task": "gridshot", "count": 3, "note": "先确认"},
                    {"kind": "rest", "text": "休息 5–10 分钟"},
                    {"kind": "rounds", "task": "w4ts", "count": 2},
                ],
            }],
            "routine_notes": ["不要只追速度。"],
            "graduation": {"title": "参考", "items": [{"label": "gridshot", "value": "120–130"}], "note": "不是自动目标"},
            "principles": [{"title": "先判断", "summary": "先看清再动。", "do": ["看清位置"], "avoid": ["没看清就点"]}],
            "review": {"title": "练完回看", "intro": "写自己的观察。", "steps": ["选最好的一局", "选走神的一局"]},
            "notes": [{"title": "设置", "items": ["固定基准"]}],
            "limits": ["看不到鼠标轨迹。"],
            "sources": ["测试资料"],
        }
        data.update(overrides)
        return data

    def _install_guide(self):
        root = paths.get_data_dir() / guides.GUIDE_DIRNAME
        root.mkdir(parents=True, exist_ok=True)
        p = root / "测试资料.json"
        p.write_text(json.dumps(self._pack(), ensure_ascii=False), encoding="utf-8")
        return p

    def _add_task_rounds(self, *, video=True):
        today = timeutil.now_local().date().isoformat()
        ended = f"{today}T10:00:00+08:00"
        a = self.add_round("g-9000-a", game="kovaaks", project=self.PROJECT_9000, ended=ended, video=video)
        b = self.add_round("g-9000-b", game="kovaaks", project=self.PROJECT_9000, ended=ended, video=video)
        c = self.add_round("g-9000-c", game="kovaaks", project=self.PROJECT_9000, ended=ended, video=False)
        d = self.add_round("g-w4ts", game="kovaaks", project=self.PROJECT_W4TS, ended=ended, video=video)
        decoy = self.add_round("g-decoy", game="kovaaks", project="其他示例项目", ended=ended, video=True)
        other = self.add_round("g-other", game="aimlabs", project="Gridshot", ended=ended, video=True)
        return today, a, b, c, d, decoy, other

    def test_validation_discovery_and_bad_files(self):
        pack = guides.validate_pack(self._pack())
        self.assertEqual(pack["id"], self.GUIDE_ID)
        self.assertEqual(pack["routine"][0]["steps"][0]["count"], 3)
        for bad, message in [
            ({**self._pack(), "schema": "wrong"}, "schema"),
            ({**self._pack(), "id": "Bad ID"}, "id"),
            ({**self._pack(), "tasks": []}, "tasks"),
            ({**self._pack(), "routine": [{"title": "练", "steps": [{"kind": "video"}]}]}, "kind"),
            ({**self._pack(), "routine": [{"title": "练", "steps": [{"kind": "rounds", "task": "unknown", "count": 1}]}]}, "task"),
        ]:
            with self.assertRaisesRegex(ValueError, message):
                guides.validate_pack(bad)
        self.assertEqual(guides.discover_guides(), ([], []))
        root = paths.get_data_dir() / guides.GUIDE_DIRNAME
        root.mkdir()
        (root / "a.json").write_text(json.dumps(self._pack(), ensure_ascii=False), encoding="utf-8")
        (root / "b-坏.json").write_text("{broken", encoding="utf-8")
        (root / "c-超大.json").write_bytes(b"{" + b" " * guides.MAX_GUIDE_BYTES + b"}")
        (root / "d-重复.json").write_text(json.dumps(self._pack(), ensure_ascii=False), encoding="utf-8")
        loaded, problems = guides.discover_guides()
        self.assertEqual([g["id"] for g in loaded], [self.GUIDE_ID])
        self.assertEqual(len(problems), 3)
        self.assertTrue(any("b-坏.json" in x for x in problems))
        self.assertTrue(any("c-超大.json" in x for x in problems))
        self.assertTrue(any("重复" in x for x in problems))
        self.assertEqual(guides.find_guide(self.GUIDE_ID)["title"], "测试训练法")
        self.assertIsNone(guides.find_guide("not-there"))

    def test_weekly_and_graduation_task_validation(self):
        weekly = {
            "title": "每周一次 · 通用清单",
            "playlist": "示例训练计划",
            "note": "按已导入记录统计。",
            "items": [
                {"key": "p7", "label": "Pressure Aiming 7", "game": "kovaaks",
                 "aliases": ["Pressure Aiming 7"], "count": 3},
            ],
        }
        grad = {
            "title": "教练给出的毕业参考",
            "items": [{"label": "gridshot", "value": "120–130 分", "task": "gridshot"}],
            "note": "不是自动目标。",
        }
        notes = [{"title": "训练说明", "source": "阶段原文", "text": "先看清目标，再移动；中远目标停稳、确认再点。"}]
        pack = guides.validate_pack(self._pack(weekly=weekly, graduation=grad, source_notes=notes))
        self.assertEqual(pack["weekly"]["items"][0]["count"], 3)
        self.assertEqual(pack["graduation"]["items"][0]["task"], "gridshot")
        self.assertEqual(pack["source_notes"][0]["title"], "训练说明")
        self.assertIsNone(guides.validate_pack(self._pack())["weekly"])
        self.assertEqual(guides.validate_pack(self._pack())["source_notes"], [])
        for bad, message in [
            ({**self._pack(), "weekly": {"items": []}}, "weekly.items"),
            ({**self._pack(), "weekly": {"items": [
                {"key": "p7", "label": "A", "game": "kovaaks", "aliases": ["a"], "count": 1},
                {"key": "p7", "label": "B", "game": "kovaaks", "aliases": ["b"], "count": 1},
            ]}}, "重复"),
            ({**self._pack(), "weekly": {"items": [
                {"key": "p7", "label": "A", "game": "kovaaks", "aliases": ["a"], "count": 0},
            ]}}, "count"),
            ({**self._pack(), "weekly": {"items": [
                {"key": "p7", "label": "A", "game": "valorant", "aliases": ["a"]},
            ]}}, "game"),
            ({**self._pack(), "graduation": {"title": "参考", "items": [
                {"label": "x", "value": "120–130", "task": "not-a-task"},
            ]}}, "task"),
            ({**self._pack(), "source_notes": {"title": "x", "text": "y"}}, "source_notes"),
            ({**self._pack(), "source_notes": [{"title": "x", "text": ""}]}, "text"),
            ({**self._pack(), "source_notes": [{"title": f"x{i}", "text": "y"} for i in range(9)]}, "最多 8 篇"),
        ]:
            with self.assertRaisesRegex(ValueError, message):
                guides.validate_pack(bad)

    def test_project_matching_and_video_options(self):
        self._install_guide()
        guide = guides.find_guide(self.GUIDE_ID)
        today, a, b, c, d, decoy, other = self._add_task_rounds()
        tasks = {t["key"]: t for t in guides.matched_tasks(self.conn, guide, today)}
        self.assertEqual(len(tasks["gridshot"]["projects"]), 1)
        p = tasks["gridshot"]["projects"][0]
        self.assertEqual(p["name"], self.PROJECT_9000)
        self.assertEqual((p["total_rounds"], p["today_rounds"]), (3, 3))
        self.assertEqual(tasks["w4ts"]["projects"][0]["total_rounds"], 1)
        self.assertNotIn("其他示例项目", [x["name"] for x in tasks["gridshot"]["projects"]])
        options = guides.eligible_rounds(self.conn, guide)
        self.assertEqual({x["id"] for x in options}, {a, b, d})
        self.assertNotIn(c, {x["id"] for x in options})  # 没有录像
        self.assertNotIn(decoy, {x["id"] for x in options})  # 名字只是相似
        self.assertNotIn(other, {x["id"] for x in options})
        self.assertTrue(all(x["video_available"] for x in options))
        (paths.get_data_dir() / f"media/clips/g-9000-a.mp4").unlink()
        self.assertNotIn(a, {x["id"] for x in guides.eligible_rounds(self.conn, guide)})
        # 没有任何匹配项目时只返回空列表，不会自动创建项目。
        self.conn.execute("DELETE FROM rounds")
        self.conn.execute("DELETE FROM projects")
        self.conn.commit()
        self.assertTrue(all(not t["projects"] for t in guides.matched_tasks(self.conn, guide, today)))
        self.assertEqual(guides.eligible_rounds(self.conn, guide), [])

    def test_reflection_crud_validation_and_round_lifecycle(self):
        guide = guides.validate_pack(self._pack())
        today, best, _other_same_project, _no_video, worst, _decoy, other_project = self._add_task_rounds()
        rid = guides.save_reflection(self.conn, guide, {
            "local_date": today, "best_round_id": best, "worst_round_id": worst,
            "good_point": "先看清再移", "distracted_point": "急着甩", "next_cue": "少移一点再补",
        })
        rows = guides.list_reflections(self.conn, self.GUIDE_ID)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["id"], rid)
        self.assertEqual(rows[0]["best_round"]["id"], best)
        self.assertEqual(rows[0]["worst_round"]["id"], worst)
        self.assertTrue(rows[0]["best_round"]["video_available"])

        updated = guides.save_reflection(self.conn, guide, {
            "local_date": today, "best_round_id": best, "worst_round_id": worst,
            "good_point": "先看清再移", "distracted_point": "急着甩", "next_cue": "下一次先确认",
        }, rid)
        self.assertEqual(updated, rid)
        self.assertEqual(guides.list_reflections(self.conn, self.GUIDE_ID)[0]["next_cue"], "下一次先确认")
        for body, msg in [
            ({"best_round_id": best, "worst_round_id": best}, "不能选同一局"),
            ({"good_point": ""}, "至少记录"),
            ({"best_round_id": other_project, "good_point": "x"}, "只能选择"),
            ({"local_date": (timeutil.now_local().date() + timedelta(days=1)).isoformat(), "good_point": "x"}, "不能晚于今天"),
            ({"good_point": "x" * 501}, "超过"),
            ({"next_cue": "x" * 201}, "超过"),
        ]:
            with self.assertRaisesRegex(ValueError, msg):
                guides.save_reflection(self.conn, guide, body)
        with self.assertRaisesRegex(ValueError, "不存在"):
            guides.save_reflection(self.conn, guide, {"good_point": "x"}, 999999)

        # 原关联的录像后来被清理：不能用于新选择，但旧记录仍可改文字并保留关联。
        (paths.get_data_dir() / "media/clips/g-9000-a.mp4").unlink()
        self.assertNotIn(best, {x["id"] for x in guides.eligible_rounds(self.conn, guide)})
        guides.save_reflection(self.conn, guide, {
            "local_date": today, "best_round_id": best, "worst_round_id": worst,
            "good_point": "录像清理后补充文字", "distracted_point": "急着甩", "next_cue": "下一次先确认",
        }, rid)
        self.assertEqual(guides.list_reflections(self.conn, self.GUIDE_ID)[0]["best_round"]["video_available"], False)

        # 删除对局只把外键置空，不删复盘文字。
        self.conn.execute("DELETE FROM rounds WHERE id = ?", (best,))
        self.conn.commit()
        row = guides.list_reflections(self.conn, self.GUIDE_ID)[0]
        self.assertIsNone(row["best_round_id"])
        self.assertIsNone(row["best_round"])
        self.assertEqual(row["good_point"], "录像清理后补充文字")
        self.assertFalse(guides.delete_reflection(self.conn, "wrong-guide", rid))
        self.assertTrue(guides.delete_reflection(self.conn, self.GUIDE_ID, rid))
        self.assertEqual(guides.list_reflections(self.conn, self.GUIDE_ID), [])
        self.assertFalse(guides.delete_reflection(self.conn, self.GUIDE_ID, rid))

    def test_api_backup_and_schema_upgrade(self):
        self._install_guide()
        today, best, _other, _no_video, worst, _decoy, _other_project = self._add_task_rounds()
        status, listing = service.api_training_guides(self.conn, {})
        self.assertEqual(status, 200)
        self.assertEqual([g["id"] for g in listing["guides"]], [self.GUIDE_ID])
        self.assertEqual(listing["problems"], [])
        status, detail = service.api_training_guide_detail(self.conn, self.GUIDE_ID)
        self.assertEqual(status, 200)
        self.assertEqual(detail["today"], today)
        self.assertEqual(len(detail["round_options"]), 3)
        self.assertEqual({t["key"] for t in detail["tasks"]}, {"gridshot", "w4ts"})
        status, saved = service.api_training_reflection_save(self.conn, self.GUIDE_ID, None, {
            "local_date": today, "best_round_id": best, "worst_round_id": worst,
            "good_point": "看得清", "distracted_point": "刹太晚", "next_cue": "早一点收力",
        })
        self.assertEqual(status, 200)
        rid = saved["id"]
        status, detail2 = service.api_training_guide_detail(self.conn, self.GUIDE_ID)
        self.assertEqual(detail2["reflections"][0]["next_cue"], "早一点收力")
        self.assertNotIn(str(paths.get_data_dir()), json.dumps(detail2, ensure_ascii=False))
        status, updated = service.api_training_reflection_save(self.conn, self.GUIDE_ID, rid, {
            "local_date": today, "best_round_id": best, "worst_round_id": worst,
            "good_point": "看得清", "distracted_point": "刹太晚", "next_cue": "只改这一条",
        })
        self.assertEqual(status, 200)
        self.assertEqual(updated["reflections"][0]["next_cue"], "只改这一条")
        status, err = service.api_training_reflection_save(self.conn, self.GUIDE_ID, None, {"good_point": ""})
        self.assertEqual(status, 400)
        self.assertFalse(err["ok"])
        self.assertEqual(service.api_training_guide_detail(self.conn, "missing")[0], 404)
        status, deleted = service.api_training_reflection_delete(self.conn, self.GUIDE_ID, rid)
        self.assertEqual(status, 200)
        self.assertEqual(deleted["reflections"], [])
        self.assertEqual(service.api_training_reflection_delete(self.conn, self.GUIDE_ID, rid)[0], 404)

        status, data, ctype, filename = service.export_backup(self.conn, {})
        self.assertEqual(status, 200)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = set(zf.namelist())
            self.assertIn("aimlog.db", names)
            self.assertIn(f"{guides.GUIDE_DIRNAME}/测试资料.json", names)
            self.assertIn("rounds.json", names)
        # 模拟 0.5.x 的 schema 5 库：去掉新表后重新初始化，旧数据保留并自动补表。
        before = self.conn.execute("SELECT COUNT(*) FROM rounds").fetchone()[0]
        self.conn.execute("DROP TABLE training_reflections")
        self.conn.execute("UPDATE meta SET value='5' WHERE key='schema_version'")
        self.conn.commit()
        db.init_db()
        self.assertEqual(self.conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], str(db.SCHEMA_VERSION))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM rounds").fetchone()[0], before)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM training_reflections").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])


class TrainingGuideHomeTests(TempDataCase):
    """训练主页任务投影：每日处方按今日、每周清单按自然周；只读派生，不写 goals/plans。"""

    GUIDE_ID = "home-guide"
    P_DAILY = "Gridshot Ultimate (60 sec)"
    P_SECOND = "smoothbot Voltaic"
    P_W1 = "清单项目一"
    P_W2 = "清单项目二"
    P_W3 = "清单项目三"

    def _pack(self):
        return {
            "schema": guides.GUIDE_SCHEMA,
            "id": self.GUIDE_ID,
            "version": "home-1",
            "title": "主页任务测试训练法",
            "tasks": [
                {"key": "gridshot", "label": "gridshot", "game": "kovaaks", "aliases": [self.P_DAILY], "description": "近目标"},
                {"key": "w4ts", "label": "smoothbot", "game": "kovaaks", "aliases": [self.P_SECOND], "description": "一次定位"},
            ],
            "routine": [{
                "title": "每日练习",
                "subtitle": "按原文顺序做。",
                "steps": [
                    {"kind": "rounds", "task": "gridshot", "count": 2, "note": "先确认"},
                    {"kind": "rest", "text": "休息 5–10 分钟"},
                    {"kind": "rounds", "task": "gridshot", "count": 2, "note": "继续确认"},
                    {"kind": "rest", "text": "休息 5–10 分钟"},
                    {"kind": "rounds", "task": "w4ts", "count": 3},
                ],
            }, {
                "title": "每周一次",
                "steps": [{"kind": "text", "text": "每周清单见下。"}],
            }],
            "weekly": {
                "title": "每周一次 · 通用清单",
                "playlist": "示例训练计划",
                "note": "按已导入记录统计。",
                "items": [
                    {"key": "w1", "label": "清单项目一", "game": "kovaaks", "aliases": [self.P_W1], "count": 3},
                    {"key": "w2", "label": "清单项目二", "game": "kovaaks", "aliases": [self.P_W2], "count": 3},
                    {"key": "w3", "label": "清单项目三", "game": "kovaaks", "aliases": [self.P_W3], "count": 3},
                    {"key": "w4", "label": "清单项目四", "game": "kovaaks", "aliases": ["清单项目四"], "count": 3},
                ],
            },
            "review": {"title": "练完回看", "steps": ["选一局"]},
            "limits": ["仅作测试。"],
            "sources": ["测试资料"],
        }

    def _install(self, filename="主页任务.json"):
        root = paths.get_data_dir() / guides.GUIDE_DIRNAME
        root.mkdir(parents=True, exist_ok=True)
        (root / filename).write_text(json.dumps(self._pack(), ensure_ascii=False), encoding="utf-8")

    def _rows(self, project, ended, n=1, *, game="kovaaks", prefix="r"):
        return [self.add_round(f"{prefix}-{project}-{ended}-{i}", game=game, project=project, ended=ended, video=False) for i in range(n)]

    def test_daily_routine_tracks_today_and_cumulative_steps(self):
        guide = guides.validate_pack(self._pack())
        today = date(2026, 12, 27)
        self._rows(self.P_DAILY, "2026-12-27T09:00:00+08:00", 2, prefix="today")
        self._rows(self.P_DAILY, "2026-12-26T09:00:00+08:00", 1, prefix="yesterday")
        self._rows(self.P_SECOND, "2026-12-27T10:00:00+08:00", 3, prefix="today")
        self._rows("其他示例项目", "2026-12-27T11:00:00+08:00", 1, prefix="decoy")
        self._rows(self.P_DAILY, "2026-12-27T12:00:00+08:00", 1, game="aimlabs", prefix="othergame")
        counts_before = {
            table: self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in ("projects", "goals", "plans", "training_reflections")
        }

        home = guides.home_tasks(self.conn, guide, today)
        self.assertEqual(home["guide_id"], self.GUIDE_ID)
        self.assertEqual(home["version"], "home-1")
        self.assertEqual((home["today"], home["week_start"], home["week_end"]), ("2026-12-27", "2026-12-21", "2026-12-27"))
        self.assertEqual(len(home["routine"]), 1)  # 只有含 rounds 的每日处方；纯文字块不当作每日任务
        block = home["routine"][0]
        self.assertEqual(block["title"], "每日练习")
        self.assertEqual(block["subtitle"], "按原文顺序做。")
        self.assertTrue(block["has_rounds"])
        tasks = {t["task"]: t for t in block["tasks"]}
        self.assertEqual(set(tasks), {"gridshot", "w4ts"})
        self.assertEqual(
            {k: tasks["gridshot"][k] for k in ("label", "target", "today_rounds", "week_rounds", "project_found", "done_today", "progress_today")},
            {"label": "gridshot", "target": 4, "today_rounds": 2, "week_rounds": 3, "project_found": True, "done_today": False, "progress_today": 50.0},
        )
        self.assertEqual(
            {k: tasks["w4ts"][k] for k in ("target", "today_rounds", "week_rounds", "project_found", "done_today", "progress_today")},
            {"target": 3, "today_rounds": 3, "week_rounds": 3, "project_found": True, "done_today": True, "progress_today": 100.0},
        )
        self.assertEqual((block["rounds_today"], block["rounds_target"], block["tasks_done"], block["tasks_total"], block["done_today"]), (5, 7, 1, 2, False))

        self.assertEqual([s["kind"] for s in block["steps"]], ["rounds", "rest", "rounds", "rest", "rounds"])
        first, rest1, second, rest2, third = block["steps"]
        self.assertEqual((first["label"], first["count"], first["note"], first["cumulative_target"], first["today_rounds"], first["project_found"], first["done"], first["progress"]), ("gridshot", 2, "先确认", 2, 2, True, True, 100.0))
        self.assertEqual((rest1["text"], rest2["text"]), ("休息 5–10 分钟", "休息 5–10 分钟"))
        self.assertEqual((second["cumulative_target"], second["today_rounds"], second["done"], second["progress"]), (4, 2, False, 50.0))
        self.assertEqual((third["label"], third["count"], third["cumulative_target"], third["today_rounds"], third["done"]), ("smoothbot", 3, 3, 3, True))

        # 只读：投影本身不创建目标、计划、复盘或项目。
        counts_after = {
            table: self.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            for table in counts_before
        }
        self.assertEqual(counts_before, counts_after)

        # 再补 2 局今日 gridshot：两段各 20 累计都达标，整份每日处方完成。
        self._rows(self.P_DAILY, "2026-12-27T13:00:00+08:00", 2, prefix="extra")
        home2 = guides.home_tasks(self.conn, guide, today)
        block2 = home2["routine"][0]
        grid2 = next(t for t in block2["tasks"] if t["task"] == "gridshot")
        self.assertEqual((grid2["today_rounds"], grid2["week_rounds"], grid2["done_today"], grid2["progress_today"]), (4, 5, True, 100.0))
        self.assertEqual((block2["rounds_today"], block2["tasks_done"], block2["done_today"]), (7, 2, True))
        self.assertEqual([s["done"] for s in block2["steps"] if s["kind"] == "rounds"], [True, True, True])
        # 次日：今日进度归零，本周仍累计。
        next_day = guides.home_tasks(self.conn, guide, date(2026, 12, 28))
        self.assertEqual(next_day["routine"][0]["rounds_today"], 0)
        self.assertEqual(next_day["routine"][0]["tasks_done"], 0)
        self.assertEqual({t["task"]: t["week_rounds"] for t in next_day["routine"][0]["tasks"]}, {"gridshot": 0, "w4ts": 0})
        self.assertEqual({t["task"]: t["today_rounds"] for t in next_day["routine"][0]["tasks"]}, {"gridshot": 0, "w4ts": 0})

    def test_weekly_checklist_uses_current_week_and_caps_done(self):
        guide = guides.validate_pack(self._pack())
        today = date(2026, 12, 27)  # 周日；本周一为 12-21
        self._rows(self.P_W1, "2026-12-21T10:00:00+08:00", 2, prefix="mon")
        self._rows(self.P_W1, "2026-12-27T10:00:00+08:00", 1, prefix="sun")
        self._rows(self.P_W1, "2026-12-20T10:00:00+08:00", 1, prefix="prevweek")  # 上周日不计入本周
        self._rows(self.P_W2, "2026-12-27T11:00:00+08:00", 2, prefix="sun")
        self._rows(self.P_W3, "2026-12-25T11:00:00+08:00", 4, prefix="fri")

        home = guides.home_tasks(self.conn, guide, today)
        weekly = home["weekly"]
        self.assertEqual((weekly["title"], weekly["playlist"], weekly["note"]), ("每周一次 · 通用清单", "示例训练计划", "按已导入记录统计。"))
        items = {it["key"]: it for it in weekly["items"]}
        self.assertEqual(list(items), ["w1", "w2", "w3", "w4"])
        self.assertEqual(
            {k: items["w1"][k] for k in ("label", "target", "rounds", "done", "project_found", "completed", "progress")},
            {"label": "清单项目一", "target": 3, "rounds": 3, "done": 3, "project_found": True, "completed": True, "progress": 100.0},
        )
        self.assertEqual((items["w2"]["rounds"], items["w2"]["done"], items["w2"]["completed"], items["w2"]["progress"]), (2, 2, False, 66.7))
        self.assertEqual((items["w3"]["rounds"], items["w3"]["done"], items["w3"]["completed"], items["w3"]["progress"]), (4, 3, True, 100.0))
        self.assertEqual((items["w4"]["rounds"], items["w4"]["done"], items["w4"]["completed"], items["w4"]["project_found"]), (0, 0, False, False))
        self.assertEqual((weekly["items_done"], weekly["items_total"], weekly["rounds_done"], weekly["rounds_target"], weekly["all_completed"]), (2, 4, 8, 12, False))

        # 新的一周（周一 12-28）清零；项目仍匹配，只是本周没有记录。
        nxt = guides.home_tasks(self.conn, guide, date(2026, 12, 28))["weekly"]
        self.assertEqual((nxt["items_done"], nxt["rounds_done"]), (0, 0))
        self.assertTrue(all(it["rounds"] == 0 and not it["completed"] for it in nxt["items"]))
        self.assertEqual({it["key"]: it["project_found"] for it in nxt["items"]}, {"w1": True, "w2": True, "w3": True, "w4": False})
        # 上周（12-14 至 12-20）只包含 12-20 的那一局。
        prev = guides.home_tasks(self.conn, guide, date(2026, 12, 20))
        self.assertEqual((prev["week_start"], prev["week_end"]), ("2026-12-14", "2026-12-20"))
        self.assertEqual({it["key"]: it["rounds"] for it in prev["weekly"]["items"]}, {"w1": 1, "w2": 0, "w3": 0, "w4": 0})
        self.assertEqual(prev["weekly"]["rounds_done"], 1)
        self.assertEqual(prev["routine"][0]["rounds_today"], 0)

    def test_api_home_projection_is_read_only_and_absent_without_guide(self):
        status, empty = service.api_training_guides(self.conn, {})
        self.assertEqual(status, 200)
        self.assertEqual((empty["guides"], empty["home"], empty["problems"]), ([], [], []))
        self._install()
        today = timeutil.now_local().date().isoformat()
        self._rows(self.P_DAILY, f"{today}T10:00:00+08:00", 2, prefix="api")
        self._rows(self.P_W1, f"{today}T10:05:00+08:00", 1, prefix="api")
        projects_before = self.conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0]

        status, listing = service.api_training_guides(self.conn, {})
        self.assertEqual(status, 200)
        self.assertEqual([g["id"] for g in listing["guides"]], [self.GUIDE_ID])
        self.assertEqual(listing["problems"], [])
        self.assertEqual(len(listing["home"]), 1)
        home = listing["home"][0]
        self.assertEqual((home["guide_id"], home["today"]), (self.GUIDE_ID, today))
        self.assertEqual({t["task"]: t["today_rounds"] for t in home["routine"][0]["tasks"]}, {"gridshot": 2, "w4ts": 0})
        self.assertEqual({it["key"]: it["rounds"] for it in home["weekly"]["items"]}, {"w1": 1, "w2": 0, "w3": 0, "w4": 0})
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM projects").fetchone()[0], projects_before)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM goals").fetchone()[0], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM plans").fetchone()[0], 0)
        self.assertNotIn(str(paths.get_data_dir()), json.dumps(listing, ensure_ascii=False))

    def test_home_js_wires_daily_and_weekly_guides(self):
        root = Path(__file__).resolve().parents[1]
        js = (root / "界面资源" / "界面.js").read_text(encoding="utf-8")
        css = (root / "界面资源" / "样式.css").read_text(encoding="utf-8")
        self.assertIn("function guideDailyPlanHtml(home)", js)
        self.assertIn("function guideWeeklyPlanHtml(home)", js)
        self.assertIn("const dailyPlanHtml = homeList.map(guideDailyPlanHtml)", js)
        self.assertIn("const guidePlanHtml = homeList.map(guideWeeklyPlanHtml)", js)
        self.assertEqual(js.count("${guidePlanHtml}"), 1)
        self.assertEqual(js.count("${dailyPlanHtml}"), 1)
        self.assertIn("今日训练计划", js)
        self.assertIn("训练法 · 每周", js)
        self.assertIn(".daily-plan {", css)
        self.assertIn(".guide-plan-card {", css)


class TrainingGuideDistributionTests(unittest.TestCase):
    def test_release_builder_excludes_private_guides(self):
        import importlib.util
        p = Path(__file__).resolve().parents[1] / "工具" / "构建发布包.py"
        spec = importlib.util.spec_from_file_location("aimlog_release_builder_test", p)
        module = importlib.util.module_from_spec(spec)
        self.assertIsNotNone(spec.loader)
        spec.loader.exec_module(module)
        names = ["本机资料", "教练资料", "示例阶段.json", "keep.py", "__pycache__", "x.pyc", "log.log"]
        ignored = set(module.ignore_junk(None, names))
        self.assertTrue({"本机资料", "教练资料", "__pycache__", "x.pyc", "log.log"}.issubset(ignored))
        self.assertIn("keep.py", names)
        self.assertNotIn("keep.py", ignored)


class VideoBreakdownTests(TempDataCase):
    """教练示范视频精讲 sidecar：校验、白名单媒体、实时对照、备份与 AI 隔离。"""

    GUIDE_ID = "demo-guide"
    P_A = "演示项目甲"
    P_B = "演示项目乙"

    def _pack(self, **overrides):
        data = {
            "schema": guides.GUIDE_SCHEMA,
            "id": self.GUIDE_ID,
            "version": "demo-1",
            "title": "演示训练法",
            "subtitle": "只在本机的演示资料",
            "summary": "先看清，再移动。",
            "notice": "不随安装包分发。",
            "tasks": [
                {"key": "alpha", "label": "项目甲", "game": "kovaaks", "aliases": [self.P_A], "description": "近目标"},
                {"key": "beta", "label": "项目乙", "game": "kovaaks", "aliases": [self.P_B], "description": "一次定位"},
            ],
            "routine": [{
                "title": "日常练习",
                "steps": [
                    {"kind": "rounds", "task": "alpha", "count": 2, "note": "先确认"},
                    {"kind": "rest", "text": "休息 5 分钟"},
                    {"kind": "rounds", "task": "beta", "count": 1},
                ],
            }],
            "review": {"title": "练完回看", "intro": "写下观察。", "steps": ["选一局看"]},
            "limits": ["看不到鼠标轨迹。"],
            "sources": ["测试资料"],
        }
        data.update(overrides)
        return data

    def _breakdown(self, **overrides):
        data = {
            "schema": guides.BREAKDOWN_SCHEMA,
            "guide_id": self.GUIDE_ID,
            "version": "demo-video-1",
            "title": "演示示范精讲",
            "subtitle": "看示范，不照抄速度",
            "summary": "这是一局演示示范。",
            "task": "alpha",
            "video": {
                "file": "demo.mp4", "duration": 12.0, "width": 1280, "height": 720,
                "fps": 60, "has_audio": True, "poster": "a.jpg", "source": "演示录像",
            },
            "stats": [
                {"label": "最终得分", "value": "12.34", "note": "演示数据"},
                {"label": "命中率", "value": "90.00%"},
            ],
            "benchmarks": [
                {"label": "参考线", "value": "10–12", "note": "只作参考"},
                {"label": "你的最好成绩", "kind": "personal_best", "task": "alpha", "note": "实时读取"},
                {"label": "你最近 2 局中位数", "kind": "recent_median", "task": "alpha", "window": 2, "note": "实时读取"},
            ],
            "personal_note": "按你的记录，先练开局。",
            "chapters": [
                {"id": "ch-1", "start": 0.0, "end": 5.0, "stage": "起跑", "title": "先站住",
                 "focus": "前几秒先看清。", "look_for": ["看清", "别抢"],
                 "frames": [{"file": "a.jpg", "at": 2.0, "label": "图 A", "kind": "key"},
                            {"file": "b.jpg", "at": 3.0, "label": "图 B", "kind": "handcam"}],
                 "practice": {"task": "alpha", "rounds": 2, "cue": "只盯确认", "done_when": "回看一局"}},
                {"id": "ch-2", "start": 5.0, "end": 12.0, "stage": "后段", "title": "别崩",
                 "focus": "失误后下一枪照常。", "look_for": ["节奏稳住"],
                 "frames": [{"file": "c.jpg", "at": 6.0, "label": "图 C", "kind": "good"}],
                 "practice": {"task": "beta", "cue": "只盯下一枪"}},
            ],
            "comparisons": [{
                "title": "看得见与看不见", "left": {"file": "c.jpg", "label": "左"},
                "right": {"file": "d.jpg", "label": "右"}, "note": "只作观察。",
            }],
            "prescription_note": "不增加局数。",
            "prescription": [
                {"title": "第一组", "task": "alpha", "rounds": 2, "cue": "先准", "done_when": "回看"},
                {"title": "第二组", "task": "beta", "rounds": 1, "cue": "稳一点"},
            ],
            "limits": ["这是演示，不是你的录像。", "手部机位有裁切。"],
        }
        data.update(overrides)
        return data

    def _install(self, *, sidecar=True, video=True):
        root = paths.get_data_dir() / guides.GUIDE_DIRNAME
        root.mkdir(parents=True, exist_ok=True)
        (root / "演示训练法.json").write_text(json.dumps(self._pack(), ensure_ascii=False), encoding="utf-8")
        if sidecar:
            bdir = root / guides.BREAKDOWN_DIRNAME
            bdir.mkdir(parents=True, exist_ok=True)
            (bdir / f"{self.GUIDE_ID}.json").write_text(json.dumps(self._breakdown(), ensure_ascii=False), encoding="utf-8")
        vdir = root / guides.BREAKDOWN_VIDEO_DIR
        vdir.mkdir(parents=True, exist_ok=True)
        if video:
            (vdir / "demo.mp4").write_bytes(bytes(range(256)))
        fdir = vdir / guides.BREAKDOWN_FRAME_DIR / self.GUIDE_ID
        fdir.mkdir(parents=True, exist_ok=True)
        for name in ("a.jpg", "b.jpg", "c.jpg"):
            (fdir / name).write_bytes(b"frame-" + name.encode())
        # 对局媒体路径用于验证 /media/ 的权限收紧。
        clips = paths.get_data_dir() / "media" / "clips"
        clips.mkdir(parents=True, exist_ok=True)
        (clips / "demo.mp4").write_bytes(b"clip-bytes")

    def test_validation_errors_and_pack_isolation(self):
        guide = guides.validate_pack(self._pack())
        pack = guides.validate_breakdown(self._breakdown(), guide)
        self.assertEqual(pack["guide_id"], self.GUIDE_ID)
        self.assertEqual(len(pack["chapters"]), 2)
        self.assertEqual(pack["benchmarks"][1]["kind"], "personal_best")
        self.assertEqual(pack["video"]["poster"], "a.jpg")
        before_fingerprint = ai.guide_fingerprint(guide)
        self._install()
        loaded, problems = guides.discover_guides()
        self.assertEqual([g["id"] for g in loaded], [self.GUIDE_ID])
        self.assertEqual(problems, [])
        self.assertNotIn("video_breakdown", loaded[0])
        self.assertEqual(ai.guide_fingerprint(guides.find_guide(self.GUIDE_ID)), before_fingerprint)
        self._install(sidecar=False)
        self.assertEqual(ai.guide_fingerprint(guides.find_guide(self.GUIDE_ID)), before_fingerprint)
        # validate_pack 仍不保留未知顶层键，精讲不进 guide 内容。
        with_unknown = guides.validate_pack(self._pack(video_breakdown=self._breakdown()))
        self.assertNotIn("video_breakdown", with_unknown)

        base = self._breakdown()
        bad_cases = [
            ({**base, "schema": "wrong"}, "schema"),
            ({**base, "guide_id": "other-guide"}, "guide_id"),
            ({**base, "chapters": []}, "chapters"),
            ({**base, "chapters": [{**base["chapters"][0], "start": 6.0, "end": 5.0}]}, "start 必须小于 end"),
            ({**base, "chapters": [
                base["chapters"][0],
                {**base["chapters"][1], "start": 4.0},
            ]}, "重叠"),
            ({**base, "chapters": [{**base["chapters"][0], "end": 13.0}]}, "必须在"),
            ({**base, "chapters": [{**base["chapters"][0], "practice": {"task": "nope"}}]}, "task"),
            ({**base, "video": {**base["video"], "file": "../demo.mp4"}}, "不能含路径"),
            ({**base, "chapters": [{**base["chapters"][0], "frames": [{"file": "../a.jpg"}]}]}, "不能含路径"),
            ({**base, "chapters": [{**base["chapters"][0], "frames": [{"file": "a.jpg", "at": 9.0}]}]}, "必须在"),
            ({**base, "chapters": [{**base["chapters"][0], "frames": [{"file": "a.jpg", "kind": "bad"}]}]}, "kind"),
            ({**base, "chapters": [{**base["chapters"][0], "frames": [{"file": "a.jpg", "at": True}]}]}, "必须是数字"),
            ({**base, "benchmarks": [{"label": "x"}]}, "value 不能为空"),
            ({**base, "benchmarks": [{"label": "x", "kind": "recent_median", "task": "alpha"}]}, "window"),
            ({**base, "benchmarks": [{"label": "x", "kind": "personal_best", "task": "nope"}]}, "task"),
            ({**base, "prescription": [{"title": "x", "task": "nope"}]}, "task"),
            ({**base, "video": {**base["video"], "poster": "poster.exe"}}, "只允许"),
        ]
        for raw, message in bad_cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(ValueError, message):
                    guides.validate_breakdown(raw, guide)

    def test_bad_or_missing_sidecar_does_not_break_guide(self):
        self._install(sidecar=False)
        guide = guides.find_guide(self.GUIDE_ID)
        self.assertEqual(guides.load_breakdown(guide), (None, None))
        status, detail = service.api_training_guide_detail(self.conn, self.GUIDE_ID)
        self.assertEqual(status, 200)
        self.assertIsNone(detail["video_breakdown"])
        self.assertIsNone(detail["video_breakdown_error"])
        # 坏 JSON：guide 照常，只是精讲报错且不含绝对路径。
        bdir = paths.get_data_dir() / guides.GUIDE_DIRNAME / guides.BREAKDOWN_DIRNAME
        bdir.mkdir(parents=True, exist_ok=True)
        (bdir / f"{self.GUIDE_ID}.json").write_text("{broken", encoding="utf-8")
        loaded, err = guides.load_breakdown(guide)
        self.assertIsNone(loaded)
        self.assertIn(f"{self.GUIDE_ID}.json", err)
        self.assertNotIn(str(paths.get_data_dir()), err)
        status, detail = service.api_training_guide_detail(self.conn, self.GUIDE_ID)
        self.assertEqual(status, 200)
        self.assertIsNone(detail["video_breakdown"])
        self.assertIn("Expecting", detail["video_breakdown_error"])
        # 结构不合法（guide_id 不符）同样只影响精讲。
        (bdir / f"{self.GUIDE_ID}.json").write_text(json.dumps({**self._breakdown(), "guide_id": "other"}, ensure_ascii=False), encoding="utf-8")
        loaded, err = guides.load_breakdown(guide)
        self.assertIsNone(loaded)
        self.assertIn("guide_id", err)
        # 缺视频不阻止精讲与正文显示。
        (bdir / f"{self.GUIDE_ID}.json").write_text(json.dumps(self._breakdown(), ensure_ascii=False), encoding="utf-8")
        (paths.get_data_dir() / guides.GUIDE_DIRNAME / guides.BREAKDOWN_VIDEO_DIR / "demo.mp4").unlink()
        self._install(video=False)
        status, detail = service.api_training_guide_detail(self.conn, self.GUIDE_ID)
        self.assertEqual(status, 200)
        self.assertFalse(detail["video_breakdown"]["available"])
        self.assertIsNone(detail["video_breakdown"]["video_url"])
        self.assertIn("a.jpg", detail["video_breakdown"]["frames"])

    def test_api_detail_list_and_live_benchmarks(self):
        self._install()
        for i, score in enumerate((50.0, 80.0, 100.0, 70.0)):
            self.add_round(f"vb:{i}", game="kovaaks", project=self.P_A, score=score, ended=f"2026-12-2{i}T10:00:00+08:00", video=False)
        self.add_round("vb:b1", game="kovaaks", project=self.P_B, score=60.0, ended="2026-12-24T10:00:00+08:00", video=False)
        status, listing = service.api_training_guides(self.conn, {})
        self.assertEqual(status, 200)
        summary = listing["guides"][0]["video_breakdown"]
        self.assertEqual((summary["title"], summary["chapter_count"], summary["duration_seconds"]), ("演示示范精讲", 2, 12.0))
        self.assertNotIn("video_breakdown", listing["home"][0])
        status, detail = service.api_training_guide_detail(self.conn, self.GUIDE_ID)
        self.assertEqual(status, 200)
        vb = detail["video_breakdown"]
        self.assertTrue(vb["available"])
        self.assertEqual(vb["video_url"], f"/api/training-guides/{self.GUIDE_ID}/video")
        self.assertEqual(vb["frames"]["a.jpg"], f"/api/training-guides/{self.GUIDE_ID}/video/frame/a.jpg")
        self.assertNotIn("d.jpg", vb["frames"])  # 文件不存在时不发 URL
        by_label = {b["label"]: b for b in vb["benchmarks"]}
        self.assertEqual(by_label["参考线"]["value"], "10–12")
        self.assertEqual(by_label["你的最好成绩"]["value"], "100.00")
        self.assertEqual(by_label["你最近 2 局中位数"]["value"], "85.00")
        self.assertFalse(by_label["你的最好成绩"]["missing"])
        dumped = json.dumps(detail, ensure_ascii=False)
        self.assertNotIn(str(paths.get_data_dir()), dumped)
        # 删除视频后降级：章节仍在，只是不可播放。
        (paths.get_data_dir() / guides.GUIDE_DIRNAME / guides.BREAKDOWN_VIDEO_DIR / "demo.mp4").unlink()
        status, detail = service.api_training_guide_detail(self.conn, self.GUIDE_ID)
        self.assertFalse(detail["video_breakdown"]["available"])
        self.assertIsNone(detail["video_breakdown"]["video_url"])
        self.assertEqual(len(detail["video_breakdown"]["chapters"]), 2)

    def test_backup_contains_sidecar_but_not_coach_media(self):
        self._install()
        status, data, _ctype, _name = service.export_backup(self.conn, {})
        self.assertEqual(status, 200)
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = set(zf.namelist())
        self.assertIn(f"{guides.GUIDE_DIRNAME}/演示训练法.json", names)
        self.assertIn(f"{guides.GUIDE_DIRNAME}/{guides.BREAKDOWN_DIRNAME}/{self.GUIDE_ID}.json", names)
        self.assertNotIn(f"{guides.GUIDE_DIRNAME}/{guides.BREAKDOWN_VIDEO_DIR}/demo.mp4", names)
        self.assertFalse(any("精讲图" in n for n in names))

    def test_media_endpoints_range_and_allowlist(self):
        self._install()
        old_ref = service._server_ref
        with mock.patch.dict(os.environ, {"AIMLOG_PORT": "0"}):
            srv = service.create_server()
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        client = http.client.HTTPConnection("127.0.0.1", port, timeout=8)

        def get(path, headers=None):
            client.request("GET", path, headers=headers or {})
            resp = client.getresponse()
            body = resp.read()
            return resp.status, dict(resp.getheaders()), body

        video = bytes(range(256))
        try:
            for _ in range(80):
                try:
                    status, _h, _b = get("/api/health")
                    if status == 200:
                        break
                except (ConnectionError, OSError):
                    time.sleep(0.05)
            else:
                self.fail("临时 HTTP 服务未启动")
            status, headers, body = get(f"/api/training-guides/{self.GUIDE_ID}/video")
            self.assertEqual(status, 200)
            self.assertEqual(headers.get("Content-Type"), "video/mp4")
            self.assertEqual(headers.get("Accept-Ranges"), "bytes")
            self.assertEqual(body, video)
            status, headers, body = get(f"/api/training-guides/{self.GUIDE_ID}/video", {"Range": "bytes=4-11"})
            self.assertEqual(status, 206)
            self.assertEqual(headers.get("Content-Range"), "bytes 4-11/256")
            self.assertEqual(body, video[4:12])
            status, headers, body = get(f"/api/training-guides/{self.GUIDE_ID}/video", {"Range": "bytes=-8"})
            self.assertEqual(status, 206)
            self.assertEqual(body, video[-8:])
            self.assertEqual(headers.get("Content-Range"), "bytes 248-255/256")
            status, headers, _body = get(f"/api/training-guides/{self.GUIDE_ID}/video", {"Range": "bytes=9999-"})
            self.assertEqual(status, 416)
            self.assertEqual(headers.get("Content-Range"), "bytes */256")
            status, headers, body = get(f"/api/training-guides/{self.GUIDE_ID}/video/frame/a.jpg")
            self.assertEqual((status, headers.get("Content-Type")), (200, "image/jpeg"))
            self.assertEqual(body, b"frame-a.jpg")
            self.assertEqual(get(f"/api/training-guides/{self.GUIDE_ID}/video/frame/nope.jpg")[0], 404)
            self.assertEqual(get(f"/api/training-guides/{self.GUIDE_ID}/video/frame/..%2Fdemo.mp4")[0], 404)
            self.assertEqual(get("/api/training-guides/missing/video")[0], 404)
            # 收紧后的 /media/：旧 URL 两种形态都工作，但不能读到数据目录其它文件。
            for path in ("/media/media/clips/demo.mp4", "/media/clips/demo.mp4"):
                status, _headers, body = get(path)
                self.assertEqual((status, body), (200, b"clip-bytes"))
            status, headers, body = get("/media/media/clips/demo.mp4", {"Range": "bytes=0-3"})
            self.assertEqual((status, body), (206, b"clip"))
            self.assertEqual(get("/media/%2e%2e/aimlog.db")[0], 404)
            self.assertEqual(get("/media/media/%2e%2e/aimlog.db")[0], 404)
        finally:
            client.close()
            srv.shutdown()
            srv.server_close()
            thread.join(timeout=5)
            service._server_ref = old_ref

    def test_assets_are_allowlisted(self):
        self._install()
        guide = guides.find_guide(self.GUIDE_ID)
        breakdown, err = guides.load_breakdown(guide)
        self.assertIsNone(err)
        self.assertIsNotNone(guides.breakdown_video_path(guide, breakdown))
        self.assertIsNotNone(guides.breakdown_frame_path(guide, breakdown, "a.jpg"))
        self.assertIsNone(guides.breakdown_frame_path(guide, breakdown, "nope.jpg"))
        self.assertIsNone(guides.breakdown_frame_path(guide, breakdown, "../demo.mp4"))
        self.assertIsNone(guides.breakdown_frame_path(guide, breakdown, "..\\demo.mp4"))
        # 其它 guide 的帧目录即使同名文件存在也不能跨取。
        other = paths.get_data_dir() / guides.GUIDE_DIRNAME / guides.BREAKDOWN_VIDEO_DIR / guides.BREAKDOWN_FRAME_DIR / "other-guide"
        other.mkdir(parents=True, exist_ok=True)
        (other / "a.jpg").write_bytes(b"other")
        self.assertEqual(guides.breakdown_frame_path(guide, breakdown, "a.jpg").read_bytes(), b"frame-a.jpg")


class VideoBreakdownUiTests(unittest.TestCase):
    def test_ui_wiring_and_styles(self):
        root = Path(__file__).resolve().parents[1]
        js = (root / "界面资源" / "界面.js").read_text(encoding="utf-8")
        css = (root / "界面资源" / "样式.css").read_text(encoding="utf-8")
        html = (root / "界面资源" / "首页.html").read_text(encoding="utf-8")
        for needle in (
            "function guideVideoBreakdownHtml(vb, taskLabel)", "function bindGuideVideo()",
            "guideVideoBreakdownHtml(data.video_breakdown, taskLabel)", "bindGuideVideo();",
            "data.video_breakdown_error", "data-vb-start", "timeupdate", "currentTime",
            "guide-entry-video", "g.video_breakdown", "<video id=\"guide-video\" controls preload=\"metadata\"",
        ):
            self.assertIn(needle, js)
        self.assertNotIn("autoplay", js[js.index("function guideVideoBreakdownHtml"):js.index("async function renderTrainingGuide")])
        self.assertIn('class="vb-timeline"', js)
        for needle in (".guide-video {", ".vb-player-layout {", ".vb-timeline {", ".vb-chapter-card {",
                       ".vb-frames {", ".vb-compare {", ".vb-practice {", ".vb-missing {", ".guide-entry-video {"):
            self.assertIn(needle, css)
        self.assertIn("--body", css[css.index(".vb-summary"):css.index(".vb-summary") + 200])
        self.assertEqual(html.count("?v=20261229-dailygoal"), 2)


class RawInputActionTests(TempDataCase):
    def test_raw_input_container_roundtrip_and_validation(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "demo.input.bin"
            records = [
                {"unix_us": 1000, "perf_us": 2000, "dx": 12, "dy": -3, "buttons": 0, "us_flags": 0},
                {"unix_us": 2000, "perf_us": 3000, "dx": 0, "dy": 0, "buttons": rawinput.RI_MOUSE_LEFT_BUTTON_DOWN, "us_flags": 0},
            ]
            p.write_bytes(rawinput.build_log({"version": 1, "label": "test"}, records))
            header, events = rawinput.read_log(p)
            self.assertEqual(header["label"], "test")
            self.assertEqual([(e["dx"], e["buttons"]) for e in events], [(12, 0), (0, 1)])
            self.assertEqual([e["unix_us"] for e in rawinput.iter_events(p)], [1000, 2000])
            p.write_bytes(b"not-aimlog")
            with self.assertRaises(rawinput.RawInputError):
                rawinput.read_log(p)
            good = rawinput.build_log({"version": 1}, records[:1])
            p.write_bytes(good[:-1])
            with self.assertRaisesRegex(rawinput.RawInputError, "不完整"):
                rawinput.read_log(p)
            with self.assertRaises((FileNotFoundError, rawinput.RawInputError)):
                rawinput.read_log(Path(td) / "missing.input.bin")

    def test_motion_summary_click_speed_settle_and_reversal(self):
        start = 1_000_000
        ev: list[dict[str, Any]] = []
        # 100 ms rightward flick: 20 counts/ms = 2000 counts (~3.175 cm at 1600 DPI).
        for i in range(1, 101):
            ev.append({"unix_us": start + i * 1000, "dx": 20, "dy": 0, "buttons": 0})
        ev.append({"unix_us": start + 100_000, "dx": 0, "dy": 0, "buttons": 1})
        # 80 ms pause then click while stopped.
        ev.append({"unix_us": start + 180_000, "dx": 0, "dy": 0, "buttons": 1})
        # 20 ms right, then 20 ms left: a significant short reversal before the click.
        for i in range(1, 11):
            ev.append({"unix_us": start + 300_000 + i * 1000, "dx": 10, "dy": 0, "buttons": 0})
        for i in range(1, 11):
            ev.append({"unix_us": start + 320_000 + i * 1000, "dx": -10, "dy": 0, "buttons": 0})
        ev.append({"unix_us": start + 340_000, "dx": 0, "dy": 0, "buttons": 1})
        r = action.summarize_input(ev, start, start + 1_000_000, dpi=1600, dpi_source="test")
        self.assertTrue(r["available"])
        s = r["summary"]
        self.assertEqual(s["clicks"], 3)
        self.assertEqual(s["clicks_moving_at_click"], 2)
        self.assertEqual(s["clicks_moving_at_click_pct"], 66.7)
        self.assertGreater(s["pre_click_speed_cm_s"]["max"], 25)
        self.assertGreater(s["peak_speed_30ms_cm_s"]["max"], 25)
        self.assertEqual(s["settle_ms_when_stopped"]["n"], 1)
        self.assertEqual(r["clicks"][1]["settle_ms"], 80.0)
        self.assertEqual(r["clicks"][1]["pre_click_speed_cm_s"], 0.0)
        self.assertEqual(s["clicks_with_short_reversal"], 1)
        self.assertIn("不是屏幕像素", r["calibration"]["note"])
        self.assertTrue(any("物理测力计" in x for x in r["limitations"]))
        # No click is an explicit unavailable result, not an invented empty-success summary.
        none = action.summarize_input([e for e in ev if not e["buttons"]], start, start + 1_000_000)
        self.assertFalse(none["available"])
        self.assertIn("没有左键", none["reason"])

    def test_round_input_match_api_and_ai_evidence(self):
        rid = self.add_round("motion-round", game="kovaaks", project="Gridshot Ultimate (60 sec)",
                             ended="2026-12-21T10:01:00+08:00")
        start_dt = datetime.fromisoformat("2026-12-21T10:00:00+08:00")
        start_us = int(start_dt.timestamp() * 1_000_000)
        self.conn.execute(
            "INSERT INTO capture_sessions(game, pid, hwnd, started_at, ended_at, path, state) VALUES(?,?,?,?,?,?,?)",
            ("kovaaks", 1, 1, "2026-12-21T09:59:57+08:00", "2026-12-21T10:01:05+08:00",
             "captures/sessions/demo.mp4", "done"),
        )
        self.conn.commit()
        inp = paths.get_data_dir() / "captures/sessions/demo.input.bin"
        inp.parent.mkdir(parents=True, exist_ok=True)
        ev: list[dict[str, Any]] = []
        for i in range(1, 101):
            ev.append({"unix_us": start_us + i * 1000, "dx": 20, "dy": 0, "buttons": 0})
        ev.append({"unix_us": start_us + 100_000, "dx": 0, "dy": 0, "buttons": 1})
        ev.append({"unix_us": start_us + 180_000, "dx": 0, "dy": 0, "buttons": 1})
        inp.write_bytes(rawinput.build_log({"version": 1, "label": "unit"}, ev))
        status, data = service.api_round_motion(self.conn, rid)
        self.assertEqual(status, 200)
        self.assertTrue(data["available"])
        self.assertEqual(data["summary"]["clicks"], 2)
        self.assertEqual(data["calibration"]["dpi_source"], "default_1600_estimate")
        evid = ai.build_evidence(self.conn, rid, analyze_audio=False)
        self.assertEqual(evid["schema"], "aimlog.ai_evidence.v3")
        self.assertTrue(evid["mouse_motion"]["available"])
        self.assertEqual(evid["mouse_motion"]["summary"]["clicks_moving_at_click"], 1)
        self.assertNotIn("clicks", evid["mouse_motion"])
        self.assertNotIn("raw_events", evid["mouse_motion"])
        messages = "\n".join(x["content"] for x in ai.build_messages(evid))
        self.assertIn("mouse_motion", messages)
        self.assertIn("Raw Input", messages)
        # Historical round with no session/input gets a clear degradation, not fabricated numbers.
        old = self.add_round("no-input", game="kovaaks", project="1wall4ts", ended="2026-12-20T10:01:00+08:00")
        status2, data2 = service.api_round_motion(self.conn, old)
        self.assertEqual(status2, 200)
        self.assertFalse(data2["available"])
        self.assertIn("Raw Input", data2["reason"])
        self.assertFalse(ai.build_evidence(self.conn, old, analyze_audio=False)["mouse_motion"]["available"])
        self.assertEqual(service.api_round_motion(self.conn, 999999)[0], 404)


class HiddenOcrProcessTests(TempDataCase):
    """OCR 的 PowerShell 子进程必须隐藏窗口，不能在游戏结算时弹出控制台。"""

    def test_run_ocr_hides_powershell_console(self):
        completed = subprocess.CompletedProcess(
            [], 0, stdout=json.dumps({"engine": "windows_ocr", "lines": []}) + "\n", stderr=""
        )
        with mock.patch.object(ocr.subprocess, "run", return_value=completed) as run:
            result = ocr.run_ocr("demo.png")
        self.assertEqual(result["engine"], "windows_ocr")
        args, kwargs = run.call_args
        self.assertEqual(kwargs.get("creationflags"), 0x08000000)
        self.assertTrue(kwargs.get("capture_output"))
        self.assertTrue(any(str(a).endswith("窗口文字识别.ps1") for a in args[0]))

    def test_ocr_window_capture_hides_powershell_console(self):
        rid = self.add_round("hidden-win-capture", game="kovaaks", project="1wall9000targets", ended="2026-12-22T23:00:00+08:00")
        calls = []

        def fake_run(cmd, **kwargs):
            calls.append((cmd, kwargs))
            out = Path(cmd[cmd.index("-OutFile") + 1])
            out.write_bytes(b"fake window capture")
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with mock.patch.object(capture, "foreground_game", return_value={"hwnd": 1234, "game": "kovaaks"}), \
                mock.patch.object(service.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(service.ocr, "ocr_round_image", return_value={"fields": [], "merge": {}, "lines": []}):
            status, payload = service.api_ocr_window_capture(self.conn, rid)
        self.assertEqual(status, 200)
        self.assertEqual(len(calls), 1)
        cmd, kwargs = calls[0]
        self.assertEqual(kwargs.get("creationflags"), 0x08000000)
        self.assertEqual(kwargs.get("timeout"), 20)
        self.assertTrue(any(str(a).endswith("截取窗口.ps1") for a in cmd))


class PeriodTests(unittest.TestCase):
    def test_calendar_boundaries(self):
        self.assertEqual(timeutil.period_bounds("week", date(2026, 12, 21))[:2], (date(2026, 12, 21), date(2026, 12, 27)))
        self.assertEqual(timeutil.period_bounds("week", date(2026, 12, 21))[2:], (date(2026, 12, 14), date(2026, 12, 20)))
        self.assertEqual(timeutil.period_bounds("month", date(2026, 3, 31))[:2], (date(2026, 3, 1), date(2026, 3, 31)))
        self.assertEqual(timeutil.period_bounds("month", date(2026, 3, 31))[2:], (date(2026, 2, 1), date(2026, 2, 28)))
        self.assertEqual(timeutil.period_bounds("year", date(2026, 12, 21))[:2], (date(2026, 1, 1), date(2026, 12, 31)))
        self.assertEqual(timeutil.period_bounds("year", date(2026, 12, 21))[2:], (date(2025, 1, 1), date(2025, 12, 31)))


class AnalyticsTests(TempDataCase):
    def test_summary_and_medians_do_not_mix_projects(self):
        self.add_round("a1", project="Gridshot", score=100, ended="2026-12-21T10:00:00+08:00")
        self.add_round("a2", project="Gridshot", score=300, ended="2026-12-21T10:10:00+08:00")
        self.add_round("a3", project="Gridshot", score=200, ended="2026-12-21T10:20:00+08:00")
        self.add_round("b1", project="Sixshot", score=9, ended="2026-12-21T10:30:00+08:00")
        self.add_round("p1", project="Gridshot", score=150, ended="2026-12-20T10:00:00+08:00")
        self.add_round("k1", game="kovaaks", project="1wall", score=None, ended="2026-12-21T10:40:00+08:00")
        s = analytics.summary(self.conn, "day", "2026-12-21")
        self.assertEqual(s["current"]["rounds"], 5)
        self.assertEqual(s["current"]["scored"], 4)
        self.assertEqual(s["current"]["incomplete"], 1)
        grid = next(p for p in s["projects"] if p["project_name"] == "Gridshot")
        six = next(p for p in s["projects"] if p["project_name"] == "Sixshot")
        self.assertEqual(grid["median"], 200)
        self.assertEqual(grid["best"], 300)
        self.assertEqual(six["best"], 9)
        self.assertNotEqual(grid["best"], six["best"])
        w = analytics.summary(self.conn, "week", "2026-12-21")
        self.assertEqual(w["current"]["rounds"], 5)
        self.assertGreaterEqual(w["current"]["new_pbs"], 2)
        ov = analytics.overview(self.conn, today=date(2026, 12, 21))
        self.assertEqual(ov["today"]["rounds"], 5)
        self.assertGreaterEqual(ov["week"]["pbs"], 2)

    def test_extrema_use_only_confirmed_video_rounds(self):
        r1 = self.add_round("r1", score=100, ended="2026-12-21T10:00:00+08:00")
        r2 = self.add_round("r2", score=300, ended="2026-12-21T10:10:00+08:00")
        r3 = self.add_round("r3", score=50, ended="2026-12-21T10:20:00+08:00")
        # A higher, video-less historical result must not hide r2 from the available-video comparison.
        self.add_round("r4", score=999, ended="2026-12-20T10:00:00+08:00", video=False)
        self.add_round("r5", score=10, ended="2026-12-21T10:30:00+08:00", video=False)
        highs, lows = analytics.compute_extrema(self.conn)
        self.assertEqual(highs, {r2})
        self.assertEqual(lows, {r3})

    def test_kovaaks_score_display_metadata_keeps_raw_precision(self):
        self.add_round("kd1", game="kovaaks", project="1wall", score=67.919189, ended="2026-12-22T22:58:58+08:00")
        self.add_round("kd2", game="kovaaks", project="1wall", score=70.833328, ended="2026-12-22T22:57:57+08:00")
        kp = next(p for p in analytics.list_projects(self.conn, game="kovaaks") if p["name"] == "1wall")
        tr = analytics.trend(self.conn, kp["id"], "score", "30r", today=date(2026, 12, 22))
        self.assertEqual((tr["metric"]["decimals"], tr["metric"]["fixed_decimals"]), (2, 2))
        self.assertAlmostEqual(tr["best"], 70.833328)
        self.assertEqual([round(p["value"], 6) for p in tr["points"]], [70.833328, 67.919189])
        ov = analytics.overview(self.conn, today=date(2026, 12, 22))
        self.assertEqual(ov["today"]["best"]["game"], "kovaaks")
        self.assertAlmostEqual(ov["today"]["best"]["value"], 70.833328)
        s = analytics.summary(self.conn, "day", "2026-12-22")
        self.assertEqual(s["current"]["best"]["game"], "kovaaks")
        sess = analytics.sessions(self.conn)
        self.assertEqual(sess[-1]["best_game"], "kovaaks")
        self.assertAlmostEqual(sess[-1]["best"], 70.833328)

        self.add_round("ad1", game="aimlabs", project="Gridshot", score=40365, ended="2026-12-22T23:10:00+08:00")
        ap = next(p for p in analytics.list_projects(self.conn, game="aimlabs") if p["name"] == "Gridshot")
        ta = analytics.trend(self.conn, ap["id"], "score", "30r", today=date(2026, 12, 22))
        self.assertEqual(ta["metric"]["decimals"], 0)
        self.assertNotIn("fixed_decimals", ta["metric"])


class DailyBestTrendTests(TempDataCase):
    """分数走势的“每日最佳”虚线：按自然日取当天最佳，并随指标方向和可见范围变化。"""

    def project_id(self, name):
        return next(p["id"] for p in analytics.list_projects(self.conn) if p["name"] == name)

    def add_metric_round(self, uid, key, value, *, project="MetricOnly", ended="2026-12-25T10:00:00+08:00"):
        end_dt = datetime.fromisoformat(ended)
        data = {
            "uid": uid, "game": "aimlabs", "project": project,
            "started_at": (end_dt - timedelta(seconds=60)).isoformat(),
            "ended_at": end_dt.isoformat(), "local_date": end_dt.date().isoformat(),
            "duration_ms": 60000, "score": None, "score_state": "missing",
            "metrics": [importer.make_metric(key, value, source="manual", state="confirmed")],
            "source": "manual", "source_ref": uid,
        }
        rid, _ = db.insert_round(self.conn, data)
        self.conn.commit()
        return rid

    def test_daily_best_picks_each_days_high_and_earliest_tie(self):
        self.add_round("db:a", project="Daily", score=100, ended="2026-12-25T10:00:00+08:00")
        b = self.add_round("db:b", project="Daily", score=300, ended="2026-12-25T10:10:00+08:00")
        self.add_round("db:c", project="Daily", score=200, ended="2026-12-25T10:20:00+08:00")
        d = self.add_round("db:d", project="Daily", score=150, ended="2026-12-26T09:00:00+08:00")
        self.add_round("db:e", project="Daily", score=120, ended="2026-12-26T09:10:00+08:00")
        f = self.add_round("db:f", project="Daily", score=300, ended="2026-12-27T09:00:00+08:00")
        self.add_round("db:g", project="Daily", score=300, ended="2026-12-27T09:05:00+08:00")
        # 未确认分数、其他项目都不能混进每天的“最佳”。
        self.add_round("db:pending", project="Daily", score=999, ended="2026-12-27T09:20:00+08:00", score_state="pending", state="pending")
        self.add_round("db:other", project="Other", score=999, ended="2026-12-27T09:30:00+08:00")
        tr = analytics.trend(self.conn, self.project_id("Daily"), "score", "all", today=date(2026, 12, 27))
        self.assertEqual([x["date"] for x in tr["daily_best"]], ["2026-12-25", "2026-12-26", "2026-12-27"])
        self.assertEqual([x["value"] for x in tr["daily_best"]], [300.0, 150.0, 300.0])
        self.assertEqual([x["round_id"] for x in tr["daily_best"]], [b, d, f])
        self.assertEqual(tr["daily_best"][0]["ended_at"], "2026-12-25T10:10:00+08:00")
        self.assertAlmostEqual(tr["best"], 300.0)

    def test_daily_best_respects_direction_and_skips_neutral_metrics(self):
        self.add_metric_round("dm:1", "avg_kill_time", 1.5, ended="2026-12-25T10:00:00+08:00")
        self.add_metric_round("dm:2", "avg_kill_time", 0.8, ended="2026-12-25T10:10:00+08:00")
        self.add_metric_round("dm:3", "avg_kill_time", 1.2, ended="2026-12-26T10:00:00+08:00")
        pid = self.project_id("MetricOnly")
        tr = analytics.trend(self.conn, pid, "avg_kill_time", "all", today=date(2026, 12, 27))
        # 平均击杀时间越低越好，所以每日最佳取当天最小值。
        self.assertEqual([x["value"] for x in tr["daily_best"]], [0.8, 1.2])
        self.add_metric_round("ds:1", "shots", 10, ended="2026-12-25T10:00:00+08:00")
        self.add_metric_round("ds:2", "shots", 20, ended="2026-12-25T10:10:00+08:00")
        shots = analytics.trend(self.conn, pid, "shots", "all", today=date(2026, 12, 27))
        self.assertEqual(len(shots["points"]), 2)
        self.assertEqual(shots["daily_best"], [])

    def test_daily_best_only_uses_visible_range(self):
        self.add_round("dr:old", project="Range", score=500, ended="2026-11-01T10:00:00+08:00")
        self.add_round("dr:a", project="Range", score=100, ended="2026-12-26T10:00:00+08:00")
        self.add_round("dr:b", project="Range", score=220, ended="2026-12-26T10:10:00+08:00")
        self.add_round("dr:c", project="Range", score=180, ended="2026-12-27T10:00:00+08:00")
        pid = self.project_id("Range")
        tr = analytics.trend(self.conn, pid, "score", "30d", today=date(2026, 12, 27))
        self.assertEqual([x["date"] for x in tr["daily_best"]], ["2026-12-26", "2026-12-27"])
        self.assertEqual([x["value"] for x in tr["daily_best"]], [220.0, 180.0])
        # 个人最佳仍是全历史口径（500），不会跟着可见范围缩水。
        self.assertAlmostEqual(tr["best"], 500.0)
        tr_all = analytics.trend(self.conn, pid, "score", "all", today=date(2026, 12, 27))
        self.assertEqual(len(tr_all["daily_best"]), 3)

    def test_midnight_boundary_keeps_two_days_separate(self):
        # 用户截图里的情形：23:58 的 87.51 属于 12-22，00:11 的 89.69 属于 12-23；
        # 两点在按时间的 x 轴上几乎重合，但每日最佳必须分别归属两天、不能跳过 12-22。
        a = self.add_round("mid:a", project="Midnight", score=87.508934, ended="2026-12-22T23:58:16+08:00")
        b = self.add_round("mid:b", project="Midnight", score=89.689659, ended="2026-12-23T00:11:51+08:00")
        tr = analytics.trend(self.conn, self.project_id("Midnight"), "score", "30d", today=date(2026, 12, 27))
        self.assertEqual(
            [(x["date"], round(x["value"], 6), x["round_id"], x["ended_at"]) for x in tr["daily_best"]],
            [
                ("2026-12-22", 87.508934, a, "2026-12-22T23:58:16+08:00"),
                ("2026-12-23", 89.689659, b, "2026-12-23T00:11:51+08:00"),
            ],
        )

    def test_daily_best_line_is_wired_into_both_charts(self):
        root = Path(__file__).resolve().parents[1]
        js = (root / "界面资源" / "界面.js").read_text(encoding="utf-8")
        css = (root / "界面资源" / "样式.css").read_text(encoding="utf-8")
        html = (root / "界面资源" / "首页.html").read_text(encoding="utf-8")
        self.assertIn("chart-daily", js)
        self.assertIn("chart-daily-mark", js)
        self.assertIn("dailyMarks", js)
        self.assertIn("const dailyCoords = dailyBest.map(p => {", js)
        self.assertEqual(js.count("dailyBest: trend.daily_best || []"), 1)
        self.assertIn("dailyBest: data.daily_best || []", js)
        self.assertEqual(js.count("┄ 每日最佳"), 2)
        self.assertIn(".chart-daily {", css)
        self.assertIn(".chart-daily-mark {", css)
        self.assertIn("--daily:", css)
        # 资源版本号会随其他前端改动继续 bump（例如 extrakeep），这里只要求两个静态资源都带版本参数。
        self.assertIn("界面.js?v=", html)
        self.assertIn("样式.css?v=", html)


class RetentionTests(TempDataCase):
    def choose(self, mode):
        db.set_setting(self.conn, "retention_mode", mode)
        db.set_setting(self.conn, "retention_confirmed", "1")
        self.conn.commit()

    def test_requires_confirmation_before_cleanup(self):
        r1 = self.add_round("r1", score=100)
        r2 = self.add_round("r2", score=200)
        now = timeutil.now_local() + timedelta(days=3)
        res = retention.apply(self.conn, now=now)
        self.assertEqual(res["cleaned"], [])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM rounds WHERE video_state='available'").fetchone()[0], 2)

    def test_extremes_promote_and_clean_after_grace(self):
        r1 = self.add_round("r1", score=100, ended="2026-12-21T10:00:00+08:00")
        r2 = self.add_round("r2", score=200, ended="2026-12-21T10:10:00+08:00")
        r3 = self.add_round("r3", score=50, ended="2026-12-21T10:20:00+08:00")
        r4 = self.add_round("r4", score=200, ended="2026-12-21T10:30:00+08:00")  # tie: earliest r2 stays high
        self.choose("extremes")
        now = timeutil.now_local()
        res = retention.apply(self.conn, now=now)
        labels = {x["round_id"]: x["reasons"] for x in res["items"]}
        self.assertEqual(labels[r2], ["best"])
        self.assertEqual(labels[r3], ["worst"])
        self.assertNotIn("best", labels[r4])
        self.assertEqual(res["cleaned"], [])
        # grace period: still nothing deleted
        res2 = retention.apply(self.conn, now=now + timedelta(hours=1))
        self.assertEqual(res2["cleaned"], [])
        # after grace: r1 and r4 are cleaned, not extrema; records remain intact
        res3 = retention.apply(self.conn, now=now + timedelta(hours=25))
        cleaned = {x["round_id"] for x in res3["cleaned"]}
        self.assertEqual(cleaned, {r1, r4})
        states = {row["id"]: row["video_state"] for row in self.conn.execute("SELECT id, video_state FROM rounds")}
        self.assertEqual(states[r2], "available")
        self.assertEqual(states[r3], "available")
        self.assertEqual(states[r1], "removed")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM rounds").fetchone()[0], 4)
        self.assertFalse((paths.get_data_dir() / f"media/clips/r1.mp4").exists())

    def test_new_extreme_promotes_old_one_to_cleanup_and_pinned_survives(self):
        r1 = self.add_round("r1", score=100, ended="2026-12-21T10:00:00+08:00")
        r2 = self.add_round("r2", score=200, ended="2026-12-21T10:10:00+08:00")
        r3 = self.add_round("r3", score=50, ended="2026-12-21T10:20:00+08:00")
        self.choose("extremes")
        now = timeutil.now_local()
        retention.apply(self.conn, now=now)
        self.assertEqual({x["round_id"] for x in retention.apply(self.conn, now=now + timedelta(hours=25))["cleaned"]}, {r1})
        r6 = self.add_round("r6", score=250, ended="2026-12-21T11:00:00+08:00")
        res = retention.apply(self.conn, now=timeutil.now_local())
        labels = {x["round_id"]: x["reasons"] for x in res["items"]}
        self.assertEqual(labels[r6], ["best"])
        self.assertEqual(labels[r2], [])
        self.assertEqual(labels[r3], ["worst"])
        r7 = self.add_round("r7", score=10, ended="2026-12-21T11:10:00+08:00")
        res2 = retention.apply(self.conn, now=timeutil.now_local())
        labels = {x["round_id"]: x["reasons"] for x in res2["items"]}
        self.assertEqual(labels[r7], ["worst"])
        self.assertEqual(labels[r3], [])

    def test_pending_and_pinned_are_protected(self):
        r1 = self.add_round("r1", score=100, ended="2026-12-21T10:00:00+08:00")
        r2 = self.add_round("r2", score=None, ended="2026-12-21T10:10:00+08:00", video=True)
        r3 = self.add_round("r3", score=50, ended="2026-12-21T10:20:00+08:00")
        r4 = self.add_round("r4", score=20, ended="2026-12-21T10:30:00+08:00", pinned=True)
        r5 = self.add_round("r5", score=10, ended="2026-12-21T10:40:00+08:00")
        self.choose("extremes")
        base_now = timeutil.now_local()
        retention.apply(self.conn, now=base_now)
        res = retention.apply(self.conn, now=base_now + timedelta(hours=25))
        states = {row["id"]: row["video_state"] for row in self.conn.execute("SELECT id, video_state FROM rounds")}
        self.assertEqual(states[r1], "available")  # highest confirmed score
        self.assertEqual(states[r2], "available")  # missing/pending value is never auto-cleaned
        self.assertEqual(states[r3], "removed")  # ordinary confirmed video
        self.assertEqual(states[r4], "available")  # manually pinned
        self.assertEqual(states[r5], "available")  # lowest confirmed score

    def test_all_mode_and_recent_mode(self):
        r1 = self.add_round("r1", score=100, ended="2026-12-21T10:00:00+08:00")
        self.choose("all")
        res = retention.apply(self.conn, now=timeutil.now_local() + timedelta(days=5))
        self.assertEqual(res["cleaned"], [])
        self.choose("extremes_recent")
        res = retention.apply(self.conn, now=timeutil.now_local() + timedelta(days=5))
        self.assertEqual(res["cleaned"], [])


class ClipCommandTests(unittest.TestCase):
    def test_video_only_clip_keeps_original_shape(self):
        cmd = capture.build_clip_command("ffmpeg.exe", "session.mp4", "round-1.mp4", 2.5, 12.0)
        self.assertIn("-ss", cmd)
        self.assertEqual(cmd[cmd.index("-ss") + 1], "2.500")
        self.assertEqual(cmd[cmd.index("-t") + 1], "12.000")
        self.assertIn("-an", cmd)
        self.assertNotIn("aac", cmd)
        self.assertNotIn("1:a:0?", cmd)
        self.assertEqual(cmd[-1], "round-1.mp4")

    def test_audio_clip_maps_aac_and_offsets(self):
        cmd = capture.build_clip_command(
            "ffmpeg.exe", "session.mp4", "round-1.mp4", 5.0, 10.0,
            audio_input="session.audio.wav", audio_offset=4.25, audio_delay=0.0,
        )
        self.assertEqual(cmd.count("-i"), 2)
        self.assertIn("1:a:0?", cmd)
        self.assertEqual(cmd[cmd.index("-c:a") + 1], "aac")
        self.assertEqual(cmd[cmd.index("-b:a") + 1], "192k")
        self.assertEqual(cmd[cmd.index("-ss") + 1], "5.000")
        self.assertEqual(cmd[-1], "round-1.mp4")
        self.assertIn("4.250", cmd)
        self.assertNotIn("-itsoffset", cmd)
        self.assertNotIn("-an", cmd)

    def test_late_audio_gets_itsoffset_padding(self):
        cmd = capture.build_clip_command(
            "ffmpeg.exe", "session.mp4", "out.mp4", 0.0, 3.0,
            audio_input="a.wav", audio_offset=0.0, audio_delay=0.4,
        )
        i = cmd.index("-itsoffset")
        self.assertEqual(cmd[i + 1], "0.400")

    def test_audio_timing_from_wall_clock(self):
        t0 = datetime(2026, 12, 22, 1, 0, 0)
        a_early = t0 + timedelta(seconds=9.75)  # 片段从视频 10.0s 开始，音频比片段早 0.25s
        off, delay = capture.compute_audio_timing(t0, 10.0, a_early)
        self.assertAlmostEqual(off, 0.25)
        self.assertAlmostEqual(delay, 0.0)
        a_late = t0 + timedelta(seconds=10.2)  # 音频比片段开头晚 0.2s
        off, delay = capture.compute_audio_timing(t0, 10.0, a_late)
        self.assertAlmostEqual(off, 0.0)
        self.assertAlmostEqual(delay, 0.2)
        self.assertIsNone(capture.compute_audio_timing(t0, 10.0, None))


class ClipRecordingPriorityTests(TempDataCase):
    def _pending_round_with_session(self, uid, *, ended, session_start, session_end):
        rid = self.add_round(uid, game="kovaaks", project="优先录制测试", ended=timeutil.iso_local(ended), video=False)
        srel = f"captures/sessions/{uid}.mp4"
        spath = paths.get_data_dir() / srel
        spath.parent.mkdir(parents=True, exist_ok=True)
        spath.write_bytes(b"fake source session" * 200)
        self.conn.execute(
            "INSERT INTO capture_sessions(game, pid, hwnd, exe, started_at, ended_at, path, state, audio_state) "
            "VALUES('kovaaks', 1, 1, 'FPSAimTrainer.exe', ?, ?, ?, 'done', 'none')",
            (timeutil.iso_local(session_start), timeutil.iso_local(session_end), srel),
        )
        self.conn.commit()
        return rid

    def _manager(self):
        return capture.CaptureManager(process_started=timeutil.now_local() - timedelta(minutes=1))

    def test_clip_jobs_wait_for_live_capture_then_run_when_idle(self):
        now = timeutil.now_local()
        rid = self._pending_round_with_session(
            "priority-live", ended=now - timedelta(seconds=3),
            session_start=now - timedelta(seconds=100), session_end=now - timedelta(seconds=1),
        )
        mgr = self._manager()
        with mock.patch.object(capture, "foreground_game", return_value=None):
            with mock.patch.object(mgr, "_run_clip_process", side_effect=AssertionError("录制中不得裁片")):
                mgr.active = {"session_id": 1}
                try:
                    mgr._process_recent_rounds()
                finally:
                    mgr.active = None
            self.assertEqual(self.conn.execute("SELECT video_state FROM rounds WHERE id=?", (rid,)).fetchone()[0], "none")
            self.assertFalse((paths.get_data_dir() / "media" / "clips" / f"round-{rid}.mp4").exists())

            calls = []

            def fake_encode(cmd, out):
                calls.append(out.name)
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_bytes(b"encoded clip" * 100)
                return 0, b"", False

            with mock.patch.object(capture, "ffmpeg_exe", return_value=Path("ffmpeg.exe")), \
                    mock.patch.object(mgr, "_run_clip_process", side_effect=fake_encode):
                mgr._process_recent_rounds()
        self.assertEqual(calls, [f"round-{rid}.mp4"])
        self.assertEqual(self.conn.execute("SELECT video_state FROM rounds WHERE id=?", (rid,)).fetchone()[0], "available")

    def test_pending_clips_run_newest_round_first(self):
        now = timeutil.now_local()
        old = self._pending_round_with_session(
            "priority-old", ended=now - timedelta(seconds=30),
            session_start=now - timedelta(seconds=120), session_end=now - timedelta(seconds=1),
        )
        new = self._pending_round_with_session(
            "priority-new", ended=now - timedelta(seconds=3),
            session_start=now - timedelta(seconds=120), session_end=now - timedelta(seconds=1),
        )
        mgr = self._manager()
        calls = []

        def fake_encode(cmd, out):
            calls.append(int(out.stem.split("-")[1]))
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"encoded clip" * 100)
            return 0, b"", False

        with mock.patch.object(capture, "foreground_game", return_value=None), \
                mock.patch.object(capture, "ffmpeg_exe", return_value=Path("ffmpeg.exe")), \
                mock.patch.object(mgr, "_run_clip_process", side_effect=fake_encode):
            mgr._process_recent_rounds()
        self.assertEqual(calls, [new, old])
        states = {r["id"]: r["video_state"] for r in self.conn.execute("SELECT id, video_state FROM rounds")}
        self.assertEqual(states, {old: "available", new: "available"})

    def test_pending_clip_survives_restart_within_72_hours(self):
        now = timeutil.now_local()
        ended = now - timedelta(hours=5)
        rid = self._pending_round_with_session(
            "priority-old-pending", ended=ended,
            session_start=ended - timedelta(seconds=62), session_end=ended + timedelta(seconds=1),
        )
        mgr = self._manager()
        calls = []

        def fake_encode(cmd, out):
            calls.append(out.name)
            out.parent.mkdir(parents=True, exist_ok=True)
            out.write_bytes(b"encoded clip" * 100)
            return 0, b"", False

        with mock.patch.object(capture, "foreground_game", return_value=None), \
                mock.patch.object(capture, "ffmpeg_exe", return_value=Path("ffmpeg.exe")), \
                mock.patch.object(mgr, "_run_clip_process", side_effect=fake_encode):
            mgr._process_recent_rounds()
        self.assertEqual(calls, [f"round-{rid}.mp4"])
        self.assertEqual(self.conn.execute("SELECT video_state FROM rounds WHERE id=?", (rid,)).fetchone()[0], "available")

    def test_running_clip_process_is_aborted_when_game_returns(self):
        mgr = capture.CaptureManager()
        out = paths.get_data_dir() / "media" / "clips" / "round-999.mp4"
        out.parent.mkdir(parents=True, exist_ok=True)
        busy = {"value": False}

        def should_yield():
            return busy["value"]

        def mark_busy():
            busy["value"] = True

        timer = threading.Timer(0.25, mark_busy)
        timer.start()
        started = time.monotonic()
        try:
            with mock.patch.object(mgr, "_clip_should_yield", side_effect=should_yield):
                rc, err, yielded = mgr._run_clip_process(
                    [sys.executable, "-c", "import time; time.sleep(10)"], out,
                )
        finally:
            timer.cancel()
        elapsed = time.monotonic() - started
        self.assertTrue(yielded)
        self.assertNotEqual(rc, 0)
        self.assertLess(elapsed, 2.0, "裁片应在游戏回到前台后很快让路")
        self.assertFalse(mgr._clip_running.is_set())
        self.assertEqual(list(out.parent.glob(".round-999.clip-stderr.log")), [])


class AudioSettingTests(TempDataCase):
    def test_audio_enabled_by_default_and_can_be_disabled(self):
        self.assertEqual(db.get_setting(self.conn, "capture_audio_enabled"), "1")
        self.assertEqual(db.get_setting(self.conn, "capture_audio_source"), "game")
        mgr = capture.CaptureManager()
        self.assertTrue(mgr.state()["audio"]["enabled"])
        self.assertEqual(mgr.state()["audio"]["state"], "idle")
        self.assertEqual(mgr.state()["audio"]["source"], "game")
        db.set_setting(self.conn, "capture_audio_enabled", "0")
        self.conn.commit()
        st = mgr.state()["audio"]
        self.assertFalse(st["enabled"])
        self.assertEqual(st["state"], "disabled")
        self.assertEqual(capture.normalize_audio_source("desktop"), "desktop")
        self.assertEqual(capture.normalize_audio_source("whatever"), "game")

    def test_audio_source_validation_and_first_run_choice(self):
        from 瞄准日志 import 服务 as server
        # 首次弹窗确认保留方式时一并保存录音来源
        status, payload = server.api_retention_choose(self.conn, {"mode": "extremes", "audio_source": "desktop"})
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(db.get_setting(self.conn, "capture_audio_source"), "desktop")
        self.assertEqual(db.get_setting(self.conn, "retention_confirmed"), "1")
        # 非法来源被拒绝且不改变已有值；设置接口同样只接受两个合法值
        status, payload = server.api_retention_choose(self.conn, {"mode": "extremes", "audio_source": "mic"})
        self.assertEqual(status, 400)
        self.assertEqual(db.get_setting(self.conn, "capture_audio_source"), "desktop")
        status, payload = server.api_settings(self.conn, {"action": "update", "values": {"capture_audio_source": "bogus"}})
        self.assertEqual(status, 200)
        self.assertEqual(db.get_setting(self.conn, "capture_audio_source"), "desktop")
        status, payload = server.api_settings(self.conn, {"action": "update", "values": {"capture_audio_source": "game"}})
        self.assertEqual(db.get_setting(self.conn, "capture_audio_source"), "game")

    def test_v1_database_migrates_audio_columns(self):
        import sqlite3
        with tempfile.TemporaryDirectory(prefix="aimlog-migrate-") as td:
            old_db = Path(td) / "aimlog.db"
            con = sqlite3.connect(str(old_db))
            con.execute("CREATE TABLE capture_sessions (id INTEGER PRIMARY KEY AUTOINCREMENT, game TEXT NOT NULL, pid INTEGER, hwnd INTEGER, exe TEXT, started_at TEXT NOT NULL, ended_at TEXT, path TEXT NOT NULL, state TEXT NOT NULL DEFAULT 'recording', error TEXT)")
            con.execute("INSERT INTO capture_sessions(game, started_at, path) VALUES('kovaaks', '2026-12-21T10:00:00.000+08:00', 'captures/sessions/old.mp4')")
            con.commit(); con.close()
            old_env = os.environ.get("AIMLOG_DATA_DIR")
            try:
                os.environ["AIMLOG_DATA_DIR"] = td
                db.init_db()
                c2 = db.connect()
                try:
                    cols = {row[1] for row in c2.execute("PRAGMA table_info(capture_sessions)")}
                    self.assertTrue({"audio_path", "audio_started_at", "audio_state", "audio_error", "audio_source"} <= cols)
                    row = c2.execute("SELECT * FROM capture_sessions WHERE game='kovaaks'").fetchone()
                    self.assertIsNone(row["audio_path"])
                    self.assertEqual(row["audio_state"], "none")
                    self.assertEqual(db.get_setting(c2, "capture_audio_enabled"), "1")
                    self.assertEqual(c2.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0], str(db.SCHEMA_VERSION))
                finally:
                    c2.close()
            finally:
                if old_env is None:
                    os.environ.pop("AIMLOG_DATA_DIR", None)
                else:
                    os.environ["AIMLOG_DATA_DIR"] = old_env

    def test_audio_cleanup_keeps_wav_while_round_pending(self):
        mgr = capture.CaptureManager()
        now = timeutil.now_local()
        started = now - timedelta(minutes=25)
        ended = started + timedelta(seconds=30)
        sdir = paths.get_data_dir() / "captures" / "sessions"
        sdir.mkdir(parents=True, exist_ok=True)
        wav = sdir / "s.audio.wav"; meta = sdir / "s.audio.wav.meta.json"
        wav.write_bytes(b"RIFFfake"); meta.write_text("{}", encoding="utf-8")
        cur = self.conn.execute(
            "INSERT INTO capture_sessions(game, started_at, ended_at, path, state, audio_path, audio_started_at, audio_state) VALUES(?,?,?,?,?,?,?,?)",
            ("kovaaks", timeutil.iso_local(started), timeutil.iso_local(ended), "captures/sessions/s.mp4", "done",
             "captures/sessions/s.audio.wav", timeutil.iso_local(started), "done"),
        )
        self.conn.commit()
        # 仍有一条待处理的对局落在会话区间内 -> 不清理
        rid = self.add_round("pending-r", game="kovaaks", project="X", ended=timeutil.iso_local(ended - timedelta(seconds=1)), video=False)
        self.assertEqual(self.conn.execute("SELECT video_state FROM rounds WHERE id=?", (rid,)).fetchone()[0], "none")
        mgr._cleanup_audio_files(self.conn)
        self.assertTrue(wav.exists())
        self.assertEqual(self.conn.execute("SELECT audio_state FROM capture_sessions WHERE id=?", (cur.lastrowid,)).fetchone()[0], "done")
        # 把对局标成已处理 -> 清理临时音频并标记 removed
        self.conn.execute("UPDATE rounds SET video_state='missing' WHERE id=?", (rid,)); self.conn.commit()
        mgr._cleanup_audio_files(self.conn)
        self.assertFalse(wav.exists()); self.assertFalse(meta.exists())
        self.assertEqual(self.conn.execute("SELECT audio_state FROM capture_sessions WHERE id=?", (cur.lastrowid,)).fetchone()[0], "removed")


class PricePeriodTests(unittest.TestCase):
    def test_peak_and_offpeak_transitions_beijing_time(self):
        def at(s):
            return pricing.period_at(datetime.fromisoformat(s))
        self.assertTrue(at("2026-12-23T09:00:00+08:00")["is_peak"])
        self.assertTrue(at("2026-12-23T11:59:00+08:00")["is_peak"])
        self.assertFalse(at("2026-12-23T12:00:00+08:00")["is_peak"])
        self.assertTrue(at("2026-12-23T14:00:00+08:00")["is_peak"])
        self.assertFalse(at("2026-12-23T18:00:00+08:00")["is_peak"])
        self.assertFalse(at("2026-12-23T00:05:00+08:00")["is_peak"])
        # UTC input is converted to Beijing time (01:00 UTC = 09:00 Beijing).
        self.assertTrue(at("2026-12-23T01:00:00+00:00")["is_peak"])
        # weekend & official statutory holidays are off-peak all day
        self.assertFalse(at("2026-12-26T10:00:00+08:00")["is_peak"])
        self.assertFalse(at("2027-01-01T10:00:00+08:00")["is_peak"])
        self.assertFalse(at("2027-02-08T10:00:00+08:00")["is_peak"])
        self.assertFalse(at("2026-10-05T10:00:00+08:00")["is_peak"])
        self.assertEqual(at("2026-12-23T18:00:00+08:00")["next_change_text"], "12月24日 09:00")
        self.assertEqual(at("2026-12-26T10:00:00+08:00")["next_change_text"], "12月28日 09:00")

    def test_pricing_table_has_both_periods_and_offpeak_is_half(self):
        info = pricing.pricing_info(datetime.fromisoformat("2026-12-23T09:30:00+08:00"))
        self.assertTrue(info["current"]["is_peak"])
        flash = info["known_models"]["deepseek-flash"]
        pro = info["known_models"]["deepseek-v4-pro"]
        for m in (flash, pro):
            for k in ("input_cache_hit", "input_cache_miss", "output"):
                self.assertAlmostEqual(m["peak"][k], m["offpeak"][k] * 2)
        self.assertEqual(flash["peak"]["output"], 8.0)
        self.assertEqual(pro["peak"]["output"], 27.0)
        self.assertIn("峰谷", "峰谷价")


class ShotRowParserTests(unittest.TestCase):
    def test_kovaaks_shot_rows_and_timing(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "stats.csv"
            p.write_text(
                "\ufeffKill #,Timestamp,Bot,Weapon,TTK,Shots,Hits,Accuracy,Damage Done,Damage Possible,Efficiency,Cheated,OverShots\r\n"
                "1,00:00:02.000,target,BB Gun,0.000000s,1,1,1,1,1,1,0,0\r\n"
                "2,00:00:02.700,target,BB Gun,0.300000s,2,1,0.5,1,2,0.5,0,0\r\n"
                "3,00:00:03.500,target,BB Gun,0.000000s,1,1,1,1,1,1,0,0\r\n"
                "Avg FPS:,240.5,,,,\r\nChallenge Start:,00:00:01.000,,,,\r\nPause Count:,0,,,,\r\n",
                encoding="utf-8",
            )
            got = importer.parse_kovaaks_shot_rows(p)
            self.assertEqual(len(got["rows"]), 3)
            self.assertEqual([r["t_ms"] for r in got["rows"]], [1000, 1700, 2500])
            self.assertAlmostEqual(got["rows"][1]["ttk_s"], 0.3)
            self.assertEqual(got["rows"][1]["shots"], 2.0)
            self.assertAlmostEqual(got["avg_fps"], 240.5)
            self.assertEqual(got["pause_count"], 0)


class GunTimingTests(unittest.TestCase):
    def _rows(self):
        return [
            {"kill_no": 1, "t_ms": 1000, "ttk_s": 0.0, "shots": 1, "hits": 1},
            {"kill_no": 2, "t_ms": 1700, "ttk_s": 0.3, "shots": 2, "hits": 1},
            {"kill_no": 3, "t_ms": 2500, "ttk_s": 0.0, "shots": 1, "hits": 1},
            {"kill_no": 4, "t_ms": 3500, "ttk_s": 0.6, "shots": 3, "hits": 1},
        ]

    def test_alignment_gate_and_derived_metrics(self):
        events = [{"attack_ms": v} for v in (1000, 1400, 1700, 2500, 2900, 3200, 3500)]
        res = gun.analyze_events(events, self._rows())
        self.assertTrue(res["available"])
        self.assertEqual(res["matched_shots"], 7)
        self.assertEqual(res["expected_shots"], 7)
        s = res["summary"]
        self.assertEqual(s["clean_kill_delay"]["n"], 1)
        self.assertAlmostEqual(s["clean_kill_delay"]["median_ms"], 800.0)
        self.assertEqual(s["multi_kills"], 2)
        self.assertAlmostEqual(s["multi_first_shot_delay"]["median_ms"], 400.0)
        self.assertAlmostEqual(s["multi_recovery"]["median_ms"], 450.0)
        self.assertEqual([x["shots"] for x in res["multi_targets"]], [2, 3])
        self.assertEqual(res["multi_targets"][1]["inter_shot_ms"], [300, 300])

    def test_gate_rejects_missing_or_extra_events(self):
        missing = [{"attack_ms": v} for v in (1000, 1400, 1700, 2500, 2900, 3200)]
        self.assertFalse(gun.analyze_events(missing, self._rows())["available"])
        extra = [{"attack_ms": v} for v in (1000, 1400, 1700, 2000, 2500, 2900, 3200, 3500)]
        res = gun.analyze_events(extra, self._rows())
        self.assertFalse(res["available"])
        self.assertIn("额外", res["reason"])
        self.assertFalse(gun.analyze_events([], self._rows())["available"])

    def test_detect_attacks_from_pcm_bursts(self):
        sr = gun.SAMPLE_RATE
        samples = [0] * (sr * 3)
        for start in (0.8, 1.8):
            i = int(start * sr)
            for j in range(i, min(len(samples), i + int(0.04 * sr))):
                samples[j] = int(18000 * (1.0 if j < i + int(0.02 * sr) else 0.6))
        pcm = array.array("h", samples)
        events = gun.detect_attacks(pcm)
        self.assertGreaterEqual(len(events), 2)
        self.assertLess(abs(events[0]["attack_ms"] / 1000 - 0.8), 0.03)
        self.assertLess(abs(events[1]["attack_ms"] / 1000 - 1.8), 0.03)


class AiReviewTests(TempDataCase):
    CATALOG = [
        {"id": "deepseek-flash", "name": "DeepSeek V4.1 Flash", "effort_levels": ["low", "high", "max"], "default_effort": "high"},
        {"id": "deepseek-v4-pro", "name": "DeepSeek V4 Pro", "effort_levels": ["low", "high", "max"], "default_effort": "high"},
    ]
    KEY = "sk-unit-test-secret-1234567890abcd"

    def _write_csv(self, name="shots Stats.csv"):
        p = Path(self.tmp.name) / name
        p.write_text(
            "Kill #,Timestamp,Bot,Weapon,TTK,Shots,Hits,Accuracy,Damage Done,Damage Possible,Efficiency,Cheated,OverShots\n"
            "1,00:00:02.000,target,BB Gun,0.000000s,1,1,1,1,1,1,0,0\n"
            "2,00:00:02.700,target,BB Gun,0.300000s,2,1,0.5,1,2,0.5,0,0\n"
            "3,00:00:03.500,target,BB Gun,0.000000s,1,1,1,1,1,1,0,0\n"
            "4,00:00:04.500,target,BB Gun,0.600000s,3,1,0.333,1,3,0.333,0,0\n"
            "5,00:00:05.100,target,BB Gun,0.000000s,1,1,1,1,1,1,0,0\n"
            "6,00:00:12.000,target,BB Gun,0.000000s,1,1,1,1,1,1,0,0\n"
            "Avg FPS:,240.0,,,,\nScore:,77.0,,,,\nChallenge Start:,00:00:01.000,,,,\nPause Count:,0,,,,\n",
            encoding="utf-8-sig",
        )
        return p

    def _add_kovaaks(self, uid, ended, project, score, csv_path=None):
        rid = self.add_round(uid, game="kovaaks", project=project, score=score, ended=ended)
        if csv_path is not None:
            self.conn.execute("UPDATE rounds SET source_ref = ?, config = ? WHERE id = ?",
                              (str(csv_path), json.dumps({"average_fps": 240.0, "dpi": 1600}, ensure_ascii=False), rid))
            self.conn.commit()
        return rid

    def _configured(self):
        with mock.patch.object(ai, "fetch_models", return_value=self.CATALOG):
            return ai.save_key(self.conn, self.KEY)

    def test_evidence_from_csv_phases_clusters_and_context(self):
        csv_path = self._write_csv()
        prior = self._add_kovaaks("ai:prior", "2026-12-21T20:00:00+08:00", "Gridshot Ultimate (60 sec)", 70.0)
        rid = self._add_kovaaks("ai:target", "2026-12-22T23:52:41+08:00", "Gridshot Ultimate (60 sec)", 77.0, csv_path)
        ev = ai.build_evidence(self.conn, rid, analyze_audio=False)
        sd = ev["shot_details"]
        self.assertTrue(sd["available"])
        self.assertEqual(sd["summary"]["kills"], 6)
        self.assertEqual(sd["summary"]["shots"], 9)
        self.assertEqual(sd["summary"]["misses"], 3)
        self.assertEqual(sd["summary"]["one_shot_kills"], 4)
        self.assertEqual(sd["summary"]["two_shot_kills"], 1)
        self.assertEqual(sd["summary"]["three_plus_kills"], 1)
        self.assertEqual(len(sd["phases"]), 4)
        self.assertEqual(len(sd["error_clusters"]), 1)
        self.assertEqual(sd["error_clusters"][0]["kills_in_window"], 3)
        self.assertEqual(sd["error_clusters"][0]["misses"], 3)
        self.assertEqual(len(sd["interruptions"]), 1)
        self.assertEqual(sd["interruptions"][0]["gap_ms"], 6900)
        self.assertTrue(all(g["gap_ms"] <= 3000 for g in sd["longest_gaps"]))
        self.assertEqual(ev["audio_timing"]["available"], False)
        self.assertEqual(ev["recent_context"]["n"], 1)
        self.assertTrue(ev["recent_context"]["is_new_best"])
        self.assertEqual(ev["recent_context"]["best_before"], 70.0)
        dumped = ai.evidence_json(ev)
        self.assertNotIn(str(csv_path), dumped)
        self.assertNotIn(self.KEY, dumped)
        self.assertEqual(ai.evidence_hash(ev), ai.evidence_hash(ai.build_evidence(self.conn, rid, analyze_audio=False)))

    def test_evidence_degrades_without_csv_or_aimlabs(self):
        rid = self._add_kovaaks("ai:nocsv", "2026-12-22T23:50:00+08:00", "Gridshot Ultimate (60 sec)", 60.0)
        ev = ai.build_evidence(self.conn, rid, analyze_audio=False)
        self.assertFalse(ev["shot_details"]["available"])
        self.assertTrue(any("没有逐杀明细" in x for x in ev["limitations"]))
        self.assertEqual(ev["recent_context"]["n"], 0)
        rid2 = self.add_round("ai:aim", game="aimlabs", project="Gridshot", score=40000, ended="2026-12-22T23:51:00+08:00")
        ev2 = ai.build_evidence(self.conn, rid2, analyze_audio=False)
        self.assertFalse(ev2["shot_details"]["available"])
        self.assertIn("Aimlabs", ev2["shot_details"]["reason"])

    def test_dpapi_key_never_in_db_or_config_and_invalid_key_keeps_old(self):
        cfg = self._configured()
        self.assertEqual(ai.load_api_key(), self.KEY)
        self.assertEqual(cfg["recommended"]["model"], "deepseek-flash")
        self.assertEqual(cfg["recommended"]["effort"], "high")
        self.assertEqual(cfg["selected"], {"model": "deepseek-flash", "effort": "high"})
        self.assertEqual(cfg["key_hint"], "••••abcd")
        self.assertNotIn(self.KEY, json.dumps(cfg, ensure_ascii=False))
        self.assertTrue(ai._secret_path().is_file())
        self.assertTrue(str(ai._secret_path()).startswith(str(Path(os.environ["AIMLOG_CONFIG_DIR"]))))
        self.assertIn("secrets", ai._secret_path().parts)
        # key must not exist in any SQLite table (including reports/evidence).
        for (table,) in self.conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
            for row in self.conn.execute(f"SELECT * FROM {table}"):
                self.assertNotIn(self.KEY, str(tuple(row)))
        self.assertIn("pricing", cfg)
        self.assertIn("known_models", cfg["pricing"])
        # invalid key validation must not overwrite a valid stored key
        with mock.patch.object(ai, "fetch_models", side_effect=ai.AIError("auth", "API Key 无效或已失效", 401)):
            with self.assertRaises(ai.AIError):
                ai.save_key(self.conn, "sk-invalid-new-key-000000000000")
        self.assertEqual(ai.load_api_key(), self.KEY)
        with self.assertRaises(ai.AIError):
            ai.set_preferences(self.conn, "deepseek-flash", "ultra")
        with self.assertRaises(ai.AIError):
            ai.set_preferences(self.conn, "not-a-model", "high")
        cleared = ai.clear_key(self.conn)
        self.assertFalse(cleared["configured"])
        self.assertFalse(ai._secret_path().exists())

    def test_catalog_normalization_and_recommend_fallbacks(self):
        raw = {"data": [
            {"id": "vision-only", "name": "vision", "input_modalities": ["image"], "output_modalities": ["text"], "effort": {"supported_levels": ["low"]}},
            {"id": "deepseek-flash", "name": "Flash", "input_modalities": ["text"], "output_modalities": ["text"], "effort": {"supported_levels": ["low", "max"], "default_level": "max"}},
            {"id": "deepseek-v4-pro", "name": "Pro", "input_modalities": ["text"], "output_modalities": ["text"], "effort": {"supported_levels": ["low", "high", "max"], "default_level": "high"}},
            {"id": "plain", "name": "Plain", "input_modalities": ["text"], "output_modalities": ["text"]},
        ]}
        cat = ai._normalize_catalog(raw)
        self.assertEqual([m["id"] for m in cat], ["deepseek-flash", "deepseek-v4-pro", "plain"])
        rec = ai.recommend(cat)
        self.assertEqual(rec["model"], "deepseek-flash")
        self.assertEqual(rec["effort"], "max")  # high 不支持时回落到 default_level
        self.assertEqual(ai.recommend([{"id": "other", "name": "Other", "effort_levels": [], "default_effort": None}])["effort"], "default")
        self.assertIn("default", ai._valid_efforts({"effort_levels": []}))
        self.assertEqual(ai._valid_efforts({"effort_levels": ["low", "high"]}), {"none", "low", "high"})

    def test_request_payload_headers_and_response_parsing(self):
        seen = []
        class FakeResp:
            def __init__(self, data): self.data = data
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n=-1): return self.data[:n] if n is not None and n >= 0 else self.data
        def fake_open(req, timeout=None, context=None):
            seen.append((req, timeout))
            content = json.dumps({"summary": "hi", "strengths": [], "issues": [], "drills": [], "data_limits": []})
            return FakeResp(json.dumps({"choices": [{"message": {"content": content}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, "completion_tokens_details": {"reasoning_tokens": 3}}, "model": "deepseek-flash"}).encode())
        with mock.patch.object(ai, "_urlopen", side_effect=fake_open):
            out = ai._chat_completion(self.KEY, [{"role": "user", "content": "x"}], "deepseek-flash", "high")
        self.assertEqual(out["usage"]["reasoning_tokens"], 3)
        req, timeout = seen[0]
        self.assertEqual(req.full_url, "https://api.deepseek.com/chat/completions")
        self.assertEqual(req.get_header("Authorization"), "Bearer " + self.KEY)
        body = json.loads(req.data.decode("utf-8"))
        self.assertEqual(body["model"], "deepseek-flash")
        self.assertEqual(body["thinking"], {"type": "enabled"})
        self.assertEqual(body["reasoning_effort"], "high")
        self.assertEqual(body["response_format"], {"type": "json_object"})
        self.assertEqual(body["max_tokens"], 16384)
        self.assertFalse(body["stream"])
        self.assertNotIn("tools", body)
        self.assertEqual(timeout, 300.0)
        # none -> disabled thinking, no reasoning_effort, smaller budget
        with mock.patch.object(ai, "_urlopen", side_effect=fake_open):
            ai._chat_completion(self.KEY, [], "deepseek-flash", "none")
        body2 = json.loads(seen[-1][0].data.decode("utf-8"))
        self.assertEqual(body2["thinking"], {"type": "disabled"})
        self.assertNotIn("reasoning_effort", body2)
        self.assertEqual(body2["max_tokens"], 4096)
        # default -> omit thinking / reasoning_effort
        with mock.patch.object(ai, "_urlopen", side_effect=fake_open):
            ai._chat_completion(self.KEY, [], "plain", "default")
        body3 = json.loads(seen[-1][0].data.decode("utf-8"))
        self.assertNotIn("thinking", body3)
        self.assertNotIn("reasoning_effort", body3)

    def test_http_and_response_errors(self):
        def err_open(req, timeout=None, context=None):
            raise urllib.error.HTTPError(req.full_url, 401, "Unauthorized", {}, io.BytesIO(b'{"error":{"message":"bad key"}}'))
        with mock.patch.object(ai, "_urlopen", side_effect=err_open):
            with self.assertRaises(ai.AIError) as cm:
                ai._open_json("GET", "https://api.deepseek.com/models", self.KEY)
        self.assertEqual(cm.exception.code, "auth")
        self.assertEqual(cm.exception.status, 401)
        self.assertNotIn(self.KEY, cm.exception.message)
        class FakeResp:
            def __init__(self, obj): self.data = json.dumps(obj).encode()
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def read(self, n=-1): return self.data[:n] if n is not None and n >= 0 else self.data
        with mock.patch.object(ai, "_urlopen", side_effect=lambda req, timeout=None, context=None: FakeResp({"choices": [{"message": {"content": "partial"}, "finish_reason": "length"}]})):
            with self.assertRaises(ai.AIError) as cm2:
                ai._chat_completion(self.KEY, [], "deepseek-flash", "high")
        self.assertEqual(cm2.exception.code, "truncated")
        with mock.patch.object(ai, "_urlopen", side_effect=lambda req, timeout=None, context=None: FakeResp({"choices": [{"message": {"content": "   "}, "finish_reason": "stop"}]})):
            with self.assertRaises(ai.AIError) as cm3:
                ai._chat_completion(self.KEY, [], "deepseek-flash", "high")
        self.assertEqual(cm3.exception.code, "bad_response")

    def test_review_lifecycle_dedup_fallback_stale_and_recovery(self):
        csv_path = self._write_csv()
        rid = self._add_kovaaks("ai:life", "2026-12-22T23:52:41+08:00", "Gridshot Ultimate (60 sec)", 77.0, csv_path)
        self._configured()
        good = json.dumps({"summary": "有 3 个问题值得看", "strengths": [{"title": "好", "evidence": "证据"}], "issues": [{"title": "问题1", "severity": "high", "evidence": "证据", "cause": "推测", "fix": "改"}], "drills": [], "data_limits": ["看不到画面"]}, ensure_ascii=False)
        with mock.patch.object(ai, "_chat_completion", return_value={"content": good, "finish_reason": "stop", "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, "reasoning_tokens": 2}, "model": "deepseek-flash"}):
            st, payload = ai.create_review(self.conn, rid, "deepseek-flash", "high", start_thread=False)
            self.assertEqual(st, 202)
            rvid = payload["review"]["id"]
            self.assertEqual(payload["review"]["status"], "queued")
            st2, payload2 = ai.create_review(self.conn, rid, "deepseek-flash", "high", start_thread=False)
            self.assertEqual(st2, 200)
            self.assertTrue(payload2["deduplicated"])
            self.assertEqual(payload2["review"]["id"], rvid)
            ai.run_review(rvid)
        d = ai.get_review(self.conn, rvid)
        self.assertEqual(d["status"], "done")
        self.assertEqual(d["result"]["summary"], "有 3 个问题值得看")
        self.assertFalse(d["stale"])
        # 提示词版本升级后，旧写法的报告只标 stale，不自动重调。
        self.conn.execute("UPDATE ai_reviews SET prompt_version = ? WHERE id = ?", (ai.PROMPT_VERSION - 1, rvid))
        self.conn.commit()
        old_prompt = ai.get_review(self.conn, rvid)
        self.assertTrue(old_prompt["stale"])
        self.assertIn("旧版提示词", old_prompt["stale_reasons"])
        self.conn.execute("UPDATE ai_reviews SET prompt_version = ? WHERE id = ?", (ai.PROMPT_VERSION, rvid))
        self.conn.commit()
        self.assertFalse(ai.get_review(self.conn, rvid)["stale"])
        # editing the round makes the report stale
        self.conn.execute("UPDATE rounds SET notes = ?, updated_at = ? WHERE id = ?", ("后来改的备注", timeutil.utc_now_iso(), rid))
        self.conn.commit()
        self.assertTrue(ai.get_review(self.conn, rvid)["stale"])
        # malformed JSON is kept as raw text, not as a structured report
        with mock.patch.object(ai, "_chat_completion", return_value={"content": "这不是 JSON", "finish_reason": "stop", "usage": {}, "model": "deepseek-flash"}):
            st3, p3 = ai.create_review(self.conn, rid, "deepseek-flash", "low", start_thread=False)
            ai.run_review(p3["review"]["id"])
        d3 = ai.get_review(self.conn, p3["review"]["id"])
        self.assertEqual(d3["status"], "done")
        self.assertIsNone(d3["result"])
        self.assertEqual(d3["raw_text"], "这不是 JSON")
        # upstream error becomes a failed row with a sanitized message
        with mock.patch.object(ai, "_chat_completion", side_effect=ai.AIError("rate_limit", "请求过于频繁，请稍后再试", 429)):
            st4, p4 = ai.create_review(self.conn, rid, "deepseek-flash", "high", start_thread=False)
            ai.run_review(p4["review"]["id"])
        d4 = ai.get_review(self.conn, p4["review"]["id"])
        self.assertEqual(d4["status"], "failed")
        self.assertEqual(d4["error_code"], "rate_limit")
        # queued leftovers become failed on recovery
        st5, p5 = ai.create_review(self.conn, rid, "deepseek-flash", "high", start_thread=False)
        self.assertEqual(ai.recover_interrupted(), 1)
        d5 = ai.get_review(self.conn, p5["review"]["id"])
        self.assertEqual(d5["status"], "failed")
        self.assertEqual(d5["error_code"], "interrupted")
        # deleting a round cascades its reviews
        self.conn.execute("DELETE FROM rounds WHERE id = ?", (rid,))
        self.conn.commit()
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_reviews WHERE round_id = ?", (rid,)).fetchone()[0], 0)

    def test_backup_contains_reviews_but_not_key(self):
        csv_path = self._write_csv()
        rid = self._add_kovaaks("ai:backup", "2026-12-22T23:52:41+08:00", "Gridshot Ultimate (60 sec)", 77.0, csv_path)
        self._configured()
        good = json.dumps({"summary": "报告会进备份", "strengths": [], "issues": [], "drills": [], "data_limits": []}, ensure_ascii=False)
        with mock.patch.object(ai, "_chat_completion", return_value={"content": good, "finish_reason": "stop", "usage": {}, "model": "deepseek-flash"}):
            _, p = ai.create_review(self.conn, rid, "deepseek-flash", "high", start_thread=False)
            ai.run_review(p["review"]["id"])
        status, data, ctype, name = service.export_backup(self.conn, {})
        self.assertEqual(status, 200)
        self.assertNotIn(self.KEY.encode(), data)
        import zipfile
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            db_bytes = zf.read("aimlog.db")
        self.assertNotIn(self.KEY.encode(), db_bytes)
        # read backup DB via temp file and confirm report persisted
        with tempfile.TemporaryDirectory() as td2:
            bp = Path(td2) / "backup.db"
            bp.write_bytes(db_bytes)
            c2 = sqlite3.connect(str(bp)); c2.row_factory = sqlite3.Row
            try:
                row = c2.execute("SELECT status, result_json FROM ai_reviews WHERE round_id = ?", (rid,)).fetchone()
                self.assertEqual(row["status"], "done")
                self.assertIn("报告会进备份", row["result_json"])
            finally:
                c2.close()
        self.assertTrue(ai._secret_path().is_file())


class PeriodExtremaTests(TempDataCase):
    def test_calendar_month_week_buckets_are_clipped(self):
        self.assertEqual(cycle.period_bounds("week", "2026-12-23"), (date(2026, 12, 21), date(2026, 12, 27)))
        self.assertEqual(cycle.period_bounds("month", "2027-02-10"), (date(2027, 2, 1), date(2027, 2, 28)))
        buckets = cycle.month_week_buckets("2026-12-01", "2026-12-31")
        self.assertEqual(buckets[0], (date(2026, 12, 1), date(2026, 12, 6)))
        self.assertEqual(buckets[-1], (date(2026, 12, 28), date(2026, 12, 31)))
        self.assertEqual(sum((b - a).days + 1 for a, b in buckets), 31)
        # 跨年周在月内截断后不重复计数。
        jan = cycle.month_week_buckets("2026-12-28", "2027-01-03")
        self.assertEqual(jan, [(date(2026, 12, 28), date(2027, 1, 3))])

    def test_extrema_use_confirmed_video_scores_ties_and_local_period(self):
        a = self.add_round("pe:a", score=11.123456, ended="2026-12-15T09:00:00+08:00")
        b = self.add_round("pe:b", score=11.123456, ended="2026-12-15T10:00:00+08:00")
        c = self.add_round("pe:c", score=9.0, ended="2026-12-15T11:00:00+08:00")
        no_video = self.add_round("pe:nv", score=99.0, ended="2026-12-15T12:00:00+08:00", video=False)
        pending = self.add_round("pe:pending", score=88.0, ended="2026-12-15T13:00:00+08:00", score_state="pending", state="pending")
        other = self.add_round("pe:other", project="Other", score=77.0, ended="2026-12-15T12:00:00+08:00")
        ix = cycle.extrema_index(self.conn, ["day", "week"], now=datetime(2026, 12, 16, 8, 0))
        day = [x for x in ix["items"] if x["period_type"] == "day" and x["project_name"] == "Gridshot"][0]
        self.assertEqual(day["best"]["round_id"], a)  # 同分取最早结束
        self.assertEqual(day["worst"]["round_id"], c)
        self.assertIn("day_best", ix["reasons"][a])
        self.assertNotIn(no_video, ix["reasons"])
        self.assertNotIn(pending, ix["reasons"])
        self.assertEqual(len(ix["reasons"][c]), 2)  # 日、周最低
        self.assertTrue(day["closed"])
        open_ix = cycle.extrema_index(self.conn, ["day"], now=datetime(2026, 12, 15, 20, 0))
        self.assertFalse(open_ix["items"][0]["closed"])

    def test_month_week_extrema_only_clipped_dates(self):
        inside = self.add_round("pe:in", score=20.0, ended="2026-12-01T09:00:00+08:00")
        nov = self.add_round("pe:nov", score=50.0, ended="2026-11-30T09:00:00+08:00")
        info = cycle.extrema_for_period(self.conn, 1, "month", "2026-12-01")
        self.assertEqual(info["best"]["round_id"], inside)
        self.assertNotEqual(info["best"]["round_id"], nov)


class PeriodRetentionTests(TempDataCase):
    def _ready(self):
        db.set_setting(self.conn, "retention_confirmed", "1")
        db.set_setting(self.conn, "retention_grace_hours", "1")
        self.conn.commit()

    def test_day_extreme_protects_and_toggle_obeys_grace(self):
        self._ready()
        d1lo = self.add_round("pr:lo", score=10, ended="2026-12-15T09:00:00+08:00")
        d1mid = self.add_round("pr:mid", score=20, ended="2026-12-15T10:00:00+08:00")
        d1hi = self.add_round("pr:hi", score=30, ended="2026-12-15T11:00:00+08:00")
        d2hi = self.add_round("pr:hi2", score=50, ended="2026-12-16T10:00:00+08:00")
        d2lo = self.add_round("pr:lo2", score=40, ended="2026-12-16T11:00:00+08:00")
        retention.set_keep_periods(self.conn, ["day"])
        plan = retention.classify(self.conn, now=datetime(2026, 12, 16, 12, 0))
        states = {x["round_id"]: x for x in plan["items"]}
        self.assertIn("day_best", states[d1hi]["reasons"])
        self.assertNotIn("day_best", states[d1mid]["reasons"])
        self.assertTrue(states[d1hi]["will_keep"])
        self.assertTrue(states[d1mid]["state"] == "eligible")
        self.assertEqual(plan["counts"]["period_kept"], 4)  # 每天最高/最低；一局两角只算一次
        # 分到明天后 d1hi 不再具有任何全局/周期依据，但仍要等缓冲期。
        self.conn.execute("UPDATE rounds SET cleanup_after = ? WHERE id = ?", ("2026-12-15T10:00:00+08:00", d1mid))
        self.conn.commit()
        aware = datetime(2026, 12, 16, 12, 0).astimezone()
        out = retention.apply(self.conn, now=aware)
        cleaned = {x["round_id"] for x in out["cleaned"]}
        self.assertIn(d1mid, cleaned)
        self.assertNotIn(d1hi, cleaned)
        self.assertNotIn(d2hi, cleaned)
        self.assertNotIn(d2lo, cleaned)
        # 开启中的周期只临时保护；关闭后也只按缓冲期，不立即删除。
        retention.set_keep_periods(self.conn, [])
        rows = {r["id"]: r for r in self.conn.execute("SELECT id, video_state, cleanup_after FROM rounds WHERE id IN (?,?)", (d1hi, d2hi))}
        self.assertEqual(rows[d1hi]["video_state"], "available")
        self.assertTrue(rows[d1hi]["cleanup_after"])

    def test_periodic_summary_and_global_extreme_still_apply(self):
        self._ready()
        rid = self.add_round("pr:one", score=10, ended="2026-12-15T09:00:00+08:00")
        retention.set_keep_periods(self.conn, ["day", "week"])
        summ = retention.periodic_summary(self.conn, now=datetime(2026, 12, 16, 12, 0))
        self.assertEqual(set(summ["enabled"]), {"day", "week"})
        self.assertEqual(summ["forecast_period"], "day")
        self.assertGreater(summ["estimated_monthly_clips"], 0)
        self.assertEqual(retention.classify(self.conn)["counts"]["kept"] >= 1, True)
        # 兼容旧 API 的星标即收藏保护。
        self.conn.execute("UPDATE rounds SET pinned = 1 WHERE id = ?", (rid,))
        self.conn.commit()


class PendingVideoTagDelayTests(TempDataCase):
    """新对局还在等裁片出视频时，该项目的自动保留类标签先全部不显示。"""

    def _enable_labels(self):
        db.set_setting(self.conn, "retention_mode", "all")
        db.set_setting(self.conn, "retention_confirmed", "1")
        self.conn.commit()
        retention.set_keep_options(
            self.conn, period_types=["day", "week", "month"], breakthroughs=True, daily_best=True,
        )

    def _session(self, start: datetime, end: datetime | None, *, game="aimlabs", path="captures/sessions/pv.ts"):
        self.conn.execute(
            "INSERT INTO capture_sessions(game, started_at, ended_at, path, state) VALUES(?,?,?,?,?)",
            (game, timeutil.iso_local(start), timeutil.iso_local(end) if end else None, path, "recording" if end is None else "done"),
        )
        self.conn.commit()

    def _attach_video(self, rid: int, uid: str, now: datetime):
        rel = f"media/clips/{uid}.mp4"
        path = paths.get_data_dir() / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"fake clip for pending-label test")
        self.conn.execute(
            "UPDATE rounds SET video_path = ?, video_state = 'available', updated_at = ? WHERE id = ?",
            (rel, timeutil.utc_now_iso(), rid),
        )
        self.conn.commit()
        retention.apply(self.conn, now=now)

    def test_project_tags_wait_until_all_new_videos_are_ready(self):
        now = timeutil.now_local()
        # 全部固定到“昨天中午”，保证不受运行测试时的零点/跨日影响，同时在 72 小时等待窗口内。
        day = (now - timedelta(days=1)).replace(hour=12, minute=0, second=0, microsecond=0)
        old1 = self.add_round("pv:old1", project="PendingGate", score=10, ended=(day - timedelta(hours=2)).isoformat())
        old2 = self.add_round("pv:old2", project="PendingGate", score=30, ended=(day - timedelta(hours=1)).isoformat())
        other = self.add_round("pv:other", project="OtherGate", score=20, ended=(day - timedelta(hours=1)).isoformat())
        self._enable_labels()
        # 两个新对局都还没有视频：较新的 13:00/5 分先裁片，较旧的 12:30/3 分后裁片。
        newer = self.add_round("pv:newer", project="PendingGate", score=5, ended=(day + timedelta(hours=1)).isoformat(), video=False)
        older = self.add_round("pv:older", project="PendingGate", score=3, ended=(day + timedelta(minutes=30)).isoformat(), video=False)
        self._session(day - timedelta(hours=2), day + timedelta(hours=2))
        self.conn.commit()
        retention.apply(self.conn, now=now)

        pid = int(self.conn.execute("SELECT project_id FROM rounds WHERE id = ?", (old2,)).fetchone()[0])
        self.assertEqual(cycle.pending_project_ids(self.conn, now=now), {pid})
        stored = {int(r["id"]): json.loads(r["auto_keep"]) for r in self.conn.execute("SELECT id, auto_keep FROM rounds")}
        self.assertIn("best", stored[old2])
        self.assertIn("day_best", stored[old2])
        self.assertIn("daily_best_lock", stored[old2])
        self.assertIn("pb_breakthrough", stored[old1])

        # 只要还有一个新对局在等视频，这个项目所有对局（含旧对局）的自动保留类标签都不显示；
        # 库里的保留原因保持不变，清理/保护判定不受展示层影响。
        rows = {x["id"]: x for x in analytics.query_rounds(self.conn, project_id=pid)}
        for rid in (old1, old2, newer, older):
            self.assertEqual(rows[rid]["auto_keep"], [], rid)
            self.assertEqual(rows[rid]["period_keep"], [], rid)
            self.assertEqual(rows[rid]["extra_keep"], [], rid)
            self.assertFalse(rows[rid]["is_best"], rid)
            self.assertFalse(rows[rid]["is_worst"], rid)
        detail = analytics.get_round(self.conn, old2)
        self.assertEqual((detail["auto_keep"], detail["period_keep"], detail["is_best"]), ([], [], False))
        other_rows = analytics.query_rounds(self.conn, project_id=int(self.conn.execute("SELECT project_id FROM rounds WHERE id = ?", (other,)).fetchone()[0]))
        self.assertIn("best", other_rows[0]["auto_keep"])  # 别的项目不受影响

        # 较新的先裁完：库里会先算出临时的 最低/日最低，但展示仍然全部留空。
        self._attach_video(newer, "pv-newer", now)
        stored = {int(r["id"]): json.loads(r["auto_keep"]) for r in self.conn.execute("SELECT id, auto_keep FROM rounds")}
        self.assertIn("worst", stored[newer])
        self.assertIn("day_worst", stored[newer])
        rows = {x["id"]: x for x in analytics.query_rounds(self.conn, project_id=pid)}
        for rid in (old1, old2, newer, older):
            self.assertEqual(rows[rid]["auto_keep"], [], rid)
            self.assertFalse(rows[rid]["is_best"], rid)
            self.assertFalse(rows[rid]["is_worst"], rid)

        # 较旧的后裁完：全部视频就绪后才一次性显示最终标签，且标签落到真正最低的 3 分那局。
        self._attach_video(older, "pv-older", now)
        self.assertEqual(cycle.pending_project_ids(self.conn, now=now), set())
        rows = {x["id"]: x for x in analytics.query_rounds(self.conn, project_id=pid)}
        self.assertTrue(rows[older]["is_worst"])
        self.assertIn("worst", rows[older]["auto_keep"])
        self.assertIn("day_worst", rows[older]["auto_keep"])
        self.assertNotIn("worst", rows[newer]["auto_keep"])
        self.assertNotIn("day_worst", rows[newer]["auto_keep"])
        self.assertTrue(rows[old2]["is_best"])
        self.assertIn("best", rows[old2]["auto_keep"])
        self.assertIn("day_best", rows[old2]["auto_keep"])
        self.assertIn("daily_best_lock", rows[old2]["auto_keep"])
        self.assertIn("pb_breakthrough", rows[old1]["auto_keep"])
        other_rows = analytics.query_rounds(self.conn, project_id=int(self.conn.execute("SELECT project_id FROM rounds WHERE id = ?", (other,)).fetchone()[0]))
        self.assertIn("best", other_rows[0]["auto_keep"])

    def test_pending_detection_requires_covering_session_and_72h_window(self):
        now = timeutil.now_local()
        r_active = self.add_round("pd:active", project="DetActive", score=1, ended=(now - timedelta(minutes=5)).isoformat(), video=False)
        self._session(now - timedelta(minutes=6), None)
        r_nosession = self.add_round("pd:none", project="DetNoSession", score=2, ended=(now - timedelta(minutes=10)).isoformat(), video=False)
        r_uncovered = self.add_round("pd:uncovered", project="DetUncovered", score=3, ended=(now - timedelta(minutes=20)).isoformat(), video=False)
        self._session(now - timedelta(minutes=21), now - timedelta(minutes=20, seconds=5), game="kovaaks")
        # 上面这段会话属于 kovaaks，对局是 aimlabs，不应算覆盖；再给 aimlabs 一段在结束前就断开的会话。
        self._session(now - timedelta(minutes=22), now - timedelta(minutes=20, seconds=5))
        r_expired = self.add_round("pd:expired", project="DetExpired", score=4, ended=(now - timedelta(hours=73)).isoformat(), video=False)
        self._session(now - timedelta(hours=73, minutes=2), now - timedelta(hours=73) + timedelta(seconds=5))
        # 无会话的待确认局不会拖住同项目已有录像的标签。
        avail = self.add_round("pd:avail", project="DetNoSession", score=10, ended=(now - timedelta(minutes=12)).isoformat())
        self._enable_labels()
        retention.apply(self.conn, now=now)

        pending = {int(r["id"]) for r in cycle.pending_video_rounds(self.conn, now=now)}
        self.assertEqual(pending, {r_active})
        active_pid = int(self.conn.execute("SELECT project_id FROM rounds WHERE id = ?", (r_active,)).fetchone()[0])
        self.assertEqual(cycle.pending_project_ids(self.conn, now=now), {active_pid})
        rows = {x["id"]: x for x in analytics.query_rounds(self.conn, project_id=active_pid)}
        self.assertEqual(rows[r_active]["auto_keep"], [])
        no_session_pid = int(self.conn.execute("SELECT project_id FROM rounds WHERE id = ?", (r_nosession,)).fetchone()[0])
        rows = {x["id"]: x for x in analytics.query_rounds(self.conn, project_id=no_session_pid)}
        self.assertIn("best", rows[avail]["auto_keep"])
        self.assertIn("pb_breakthrough", rows[avail]["auto_keep"])


class GroupReviewTests(TempDataCase):
    CATALOG = [{"id": "deepseek-flash", "name": "Flash", "effort_levels": ["low", "high"], "default_effort": "high", "context_window": 128000}]
    KEY = "sk-group-unit-test-secret-1234567890"

    def _configured(self):
        with mock.patch.object(ai, "fetch_models", return_value=self.CATALOG):
            ai.save_key(self.conn, self.KEY)
        db.set_setting(self.conn, "retention_confirmed", "1")
        self.conn.commit()

    def _add_period_rounds(self):
        a = self.add_round("gr:a", score=10, ended="2026-12-15T10:00:00+08:00")
        b = self.add_round("gr:b", score=30, ended="2026-12-15T11:00:00+08:00")
        c = self.add_round("gr:c", score=20, ended="2026-12-16T10:00:00+08:00")
        hi = self.add_round("gr:hi", score=90, ended="2026-12-16T11:00:00+08:00", video=False)
        return [a, b, c, hi]

    def test_selected_evidence_is_compact_private_and_grouped(self):
        self._configured()
        a = self.add_round("gr:s1", score=10, ended="2026-12-15T10:00:00+08:00")
        b = self.add_round("gr:s2", score=20, ended="2026-12-15T11:00:00+08:00")
        c = self.add_round("gr:s3", score=30, ended="2026-12-15T12:00:00+08:00", project="Other")
        self.conn.execute("UPDATE rounds SET notes = ? WHERE id = ?", ("secret local note", a)); self.conn.commit()
        ev = group_ai._selected_evidence(self.conn, [a, b, c], analyze_audio=False)
        dumped = json.dumps(ev, ensure_ascii=False)
        self.assertEqual(ev["schema"], group_ai.GROUP_EVIDENCE_VERSION)
        self.assertEqual(len(ev["projects"]), 2)
        self.assertEqual(ev["scope"]["rounds"][0]["round_id"], a)
        self.assertIn("secret local note", dumped)
        self.assertNotIn(self.KEY, dumped)
        self.assertNotIn("media/clips", dumped)
        self.assertNotIn("video_path", dumped)
        self.assertNotIn("source_ref", dumped)
        self.assertIn("不是随机样本", dumped)
        with self.assertRaises(ai.AIError):
            group_ai._round_ids([])
        with self.assertRaises(ai.AIError):
            group_ai._round_ids(list(range(21)))

    def test_period_evidence_uses_all_runs_but_only_video_extrema_as_anchors(self):
        self._configured()
        a, b, c, hi = self._add_period_rounds()
        payload = group_ai._period_payload(self.conn, 1, "week", "2026-12-14")
        ev = group_ai._period_evidence(self.conn, payload, analyze_audio=False)
        self.assertEqual(ev["all_runs"]["n"], 4)  # 全量统计包含无录像的 90 分
        self.assertEqual(ev["all_runs"]["score"]["max"], 90)
        anchor_ids = {x["round_id"] for x in ev["anchors"]}
        self.assertNotIn(hi, anchor_ids)  # 极值案例必须是可保留录像
        self.assertIn(b, anchor_ids)
        self.assertIn(a, anchor_ids)
        self.assertEqual([b for b in ev["buckets"] if b["start"] == "2026-12-16"][0]["n"], 2)  # 分桶也含无录像局
        self.assertTrue(any("分桶少于 3 局" in x for x in ev["limitations"]))
        self.assertIn("全量统计来自数据库", ev["limitations"][0])
        self.assertEqual(ev["kind"], "period")

    def test_create_dedupe_run_once_bad_json_stale_and_recovery(self):
        self._configured()
        a, b, c, _ = self._add_period_rounds()
        status, first = group_ai.create_group_review(
            self.conn, {"kind": "selected", "round_ids": [a, b], "model": "deepseek-flash", "effort": "high"}, start_thread=False)
        self.assertEqual(status, 202)
        rid = first["review"]["id"]
        status2, second = group_ai.create_group_review(
            self.conn, {"kind": "selected", "round_ids": [b, a, a], "model": "deepseek-flash", "effort": "high"}, start_thread=False)
        self.assertEqual(status2, 200)
        self.assertTrue(second["deduplicated"])
        self.assertEqual(second["review"]["id"], rid)
        result_json = json.dumps({"summary": "同一天两局表现接近", "findings": [{"kind": "progress", "title": "稳定", "evidence": "分数 10/30", "confidence": "low"}], "actions": [], "data_limits": []}, ensure_ascii=False)
        fake = {"content": result_json, "finish_reason": "stop", "model": "deepseek-flash", "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}}
        with mock.patch.object(ai, "_chat_completion", return_value=fake) as call:
            group_ai.run_group_review(rid)
        self.assertEqual(call.call_count, 1)
        got = group_ai.get_group_review(self.conn, rid)
        self.assertEqual(got["status"], "done")
        self.assertEqual(got["result"]["findings"][0]["kind"], "progress")
        self.assertFalse(got["stale"])
        # 提示词版本升级后，旧写法的对比报告只标 stale，可在界面重新生成。
        self.conn.execute("UPDATE ai_group_reviews SET prompt_version = ? WHERE id = ?", (group_ai.GROUP_PROMPT_VERSION - 1, rid))
        self.conn.commit()
        old_group = group_ai.get_group_review(self.conn, rid)
        self.assertTrue(old_group["stale"])
        self.assertIn("旧版对比提示词", "；".join(old_group["stale_reasons"]))
        self.conn.execute("UPDATE ai_group_reviews SET prompt_version = ? WHERE id = ?", (group_ai.GROUP_PROMPT_VERSION, rid))
        self.conn.commit()
        self.assertFalse(group_ai.get_group_review(self.conn, rid)["stale"])
        # 星标/保护本身不改变证据指纹；改变分数才会让旧报告标 stale。
        self.conn.execute("UPDATE rounds SET pinned = 1 WHERE id = ?", (a,)); self.conn.commit()
        self.assertFalse(group_ai.get_group_review(self.conn, rid)["stale"])
        self.conn.execute("UPDATE rounds SET score = 11, updated_at = '2026-12-23T00:00:00Z' WHERE id = ?", (a,))
        self.conn.commit()
        self.assertTrue(group_ai.get_group_review(self.conn, rid)["stale"])
        # 坏 JSON 保原文，不让异常吞掉用量。
        a2 = self.add_round("gr:bad", score=12, ended="2026-12-17T10:00:00+08:00")
        _, rr = group_ai.create_group_review(self.conn, {"kind": "selected", "round_ids": [a2], "model": "deepseek-flash", "effort": "high"}, start_thread=False)
        with mock.patch.object(ai, "_chat_completion", return_value={**fake, "content": "not json"}):
            group_ai.run_group_review(rr["review"]["id"])
        bad = group_ai.get_group_review(self.conn, rr["review"]["id"])
        self.assertEqual(bad["status"], "done"); self.assertIsNone(bad["result"]); self.assertEqual(bad["raw_text"], "not json")
        # 重启时把中断项标失败，但不覆盖已完成项。
        self.conn.execute("UPDATE ai_group_reviews SET status='running' WHERE id=?", (rr["review"]["id"],)); self.conn.commit()
        self.assertEqual(group_ai.recover_interrupted_group(), 1)
        self.assertEqual(group_ai.get_group_review(self.conn, rr["review"]["id"])["status"], "failed")
        self.assertEqual(group_ai.get_group_review(self.conn, rid)["status"], "done")

    def test_due_subscription_skip_and_single_request_budget(self):
        self._configured()
        a, b, c, _ = self._add_period_rounds()
        frozen = datetime(2026, 12, 23, 10, 0).astimezone()
        with mock.patch.object(timeutil, "now_local", return_value=frozen):
            group_ai.set_subscription(self.conn, 1, "week", True)
            self.conn.execute("UPDATE period_review_subscriptions SET active_from='2026-12-14' WHERE project_id=1")
            self.conn.commit()
            due = group_ai.due_period_reviews(self.conn)
            self.assertEqual(len(due), 1)
            self.assertEqual(due[0]["period_start"], "2026-12-14")
            self.assertEqual(due[0]["rounds"], 4)
            group_ai.skip_period(self.conn, 1, "week", "2026-12-14")
            self.assertEqual(group_ai.due_period_reviews(self.conn), [])
            # 超过模型上下文要在请求前拒绝（0 次模型调用）。
            long_ev = "字" * (group_ai.MAX_EVIDENCE_CHARS + 1)
            with self.assertRaises(ai.AIError):
                group_ai._budget_check(self.conn, "deepseek-flash", "high", long_ev)
        with mock.patch.object(ai, "_chat_completion") as call:
            _, r = group_ai.create_group_review(self.conn, {"kind": "period", "project_id": 1, "period_type": "week", "period_start": "2026-12-14", "model": "deepseek-flash", "effort": "high"}, start_thread=False)
        self.assertEqual(r["review"]["status"], "queued")
        self.assertEqual(call.call_count, 0)


class CoachComparisonTests(TempDataCase):
    GUIDE_ID = "coach-test"
    P9000 = "Gridshot Ultimate (60 sec)"
    PW4TS = "smoothbot Voltaic"
    PPT = "Pressure Aiming 7"
    PWW = "Wide Wall 3"
    FROZEN = datetime(2026, 12, 27, 18, 0).astimezone()
    CATALOG = [{"id": "deepseek-flash", "name": "Flash", "effort_levels": ["low", "high"], "default_effort": "high", "context_window": 128000}]
    KEY = "sk-coach-unit-test-secret-1234567890"

    def _pack(self):
        return {
            "schema": guides.GUIDE_SCHEMA, "id": self.GUIDE_ID, "version": "test-1",
            "title": "测试教练训练法", "subtitle": "仅本机测试资料", "summary": "先看清，再移动。",
            "notice": "不随安装包分发。",
            "tasks": [
                {"key": "gridshot", "label": "gridshot · 60 秒", "game": "kovaaks", "aliases": [self.P9000]},
                {"key": "w4ts", "label": "smoothbot Voltaic", "game": "kovaaks", "aliases": [self.PW4TS]},
            ],
            "routine": [{
                "title": "每日练习",
                "steps": [
                    {"kind": "rounds", "task": "gridshot", "count": 3, "note": "先确认"},
                    {"kind": "rest", "text": "休息 5–10 分钟"},
                    {"kind": "rounds", "task": "w4ts", "count": 2},
                ],
            }],
            "weekly": {
                "title": "每周一次 · 每周清单", "playlist": "示例训练计划",
                "note": "按已导入记录统计。",
                "items": [
                    {"key": "p7", "label": self.PPT, "game": "kovaaks", "aliases": [self.PPT], "count": 2},
                    {"key": "ww", "label": self.PWW, "game": "kovaaks", "aliases": [self.PWW], "count": 2},
                    {"key": "missing", "label": "Not In Local DB", "game": "kovaaks", "aliases": ["Not In Local DB"], "count": 1},
                ],
            },
            "routine_notes": ["不要只追速度。"],
            "graduation": {
                "title": "教练给出的毕业参考",
                "items": [
                    {"label": "gridshot", "value": "120–130 分", "task": "gridshot"},
                    {"label": "smoothbot Voltaic", "value": "105-115 分", "task": "w4ts"},
                ],
                "note": "不是 AimLog 评级。",
            },
            "principles": [
                {"title": "先判断，再移动", "summary": "先看清再动。", "do": ["看清位置"], "avoid": ["没看清就点"]},
                {"title": "练完，选两段录像再看", "summary": "留下三句话。", "do": ["选最好和最差"], "avoid": ["只看分数"]},
            ],
            "review": {"title": "练完回看", "intro": "写自己的观察。", "steps": ["选最好的一局", "选走神的一局"]},
            "notes": [{"title": "设置基线", "items": ["参考分辨率与 FOV 设置。"]}],
            "source_notes": [{"title": "训练说明", "source": "测试原文", "text": "先看清目标，再移动；停稳后再点。"}],
            "limits": ["看不到鼠标轨迹。"],
            "sources": ["测试资料"],
        }

    def _install_guide(self, **overrides):
        root = paths.get_data_dir() / guides.GUIDE_DIRNAME
        root.mkdir(parents=True, exist_ok=True)
        data = self._pack()
        data.update(overrides)
        path = root / "测试教练资料.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def _add(self, uid, project, ended, score, *, mode="Challenge", video=False):
        rid = self.add_round(uid, game="kovaaks", project=project, score=score, ended=ended, video=video)
        cfg = {"mode": mode, "fov": 88.0, "resolution": "1920x1080", "dpi": 1600.0,
               "sensitivity_scale": "Apex Legends", "horizontal_sensitivity": 0.98}
        self.conn.execute("UPDATE rounds SET config = ? WHERE id = ?", (json.dumps(cfg, ensure_ascii=False), rid))
        self.conn.commit()
        return rid

    def _seed(self):
        self._install_guide()
        with mock.patch.object(timeutil, "now_local", return_value=self.FROZEN):
            r1 = self._add("c-9000-1", self.P9000, "2026-12-23T10:00:00+08:00", 100)
            r2 = self._add("c-9000-2", self.P9000, "2026-12-23T10:01:10+08:00", 120)
            r3 = self._add("c-9000-3", self.P9000, "2026-12-23T10:02:20+08:00", 140, video=True)
            r4 = self._add("c-9000-4", self.P9000, "2026-12-25T10:00:00+08:00", 150, video=True)
            old = self._add("c-9000-old", self.P9000, "2026-12-01T10:00:00+08:00", 155)
            w1 = self._add("c-w4ts-1", self.PW4TS, "2026-12-24T12:00:00+08:00", 100, video=True)
            w2 = self._add("c-w4ts-2", self.PW4TS, "2026-12-24T12:01:10+08:00", 90)
            p1 = self._add("c-ppt-1", self.PPT, "2026-12-23T15:00:00+08:00", 1000)
            p2 = self._add("c-ppt-2", self.PPT, "2026-12-23T15:01:10+08:00", 1100)
            ww1 = self._add("c-ww-1", self.PWW, "2026-12-23T16:00:00+08:00", 70)
            guide = guides.find_guide(self.GUIDE_ID)
            guides.save_reflection(self.conn, guide, {
                "local_date": "2026-12-23", "best_round_id": r3, "worst_round_id": w1,
                "good_point": "先看清再移，最后几枪停稳确认。", "distracted_point": "新目标出来急着甩，刹车晚。",
                "next_cue": "先少移一点，不够再补。",
            })
        return locals()

    def _configured(self):
        with mock.patch.object(ai, "fetch_models", return_value=self.CATALOG):
            ai.save_key(self.conn, self.KEY)
        db.set_setting(self.conn, "retention_confirmed", "1")
        self.conn.commit()

    def test_evidence_facts_weekly_graduation_motion_and_privacy(self):
        ids = self._seed()
        fake_summary = {
            "clicks": 20, "clicks_moving_at_click": 5, "clicks_with_short_reversal": 2,
            "settle_ms_when_stopped": {"n": 15, "median": 120.0, "p90": 200.0, "max": 300.0},
            "path_efficiency": {"n": 20, "median": 0.85, "p90": 0.9, "max": 1.0},
        }

        def fake_motion(_conn, rid):
            if int(rid) == ids["r1"]:
                return {"available": True, "summary": fake_summary, "calibration": {"dpi": 1600.0},
                        "limitations": ["不是物理力度。"]}
            return {"available": False, "status": "missing_input", "reason": "没有 Raw Input"}

        with mock.patch.object(timeutil, "now_local", return_value=self.FROZEN), \
                mock.patch.object(coach.action, "round_motion", side_effect=fake_motion):
            ev = coach.build_evidence(self.conn, self.GUIDE_ID, 7)
            preview = coach.preview(self.conn, self.GUIDE_ID, 7)
            info = coach.scope(self.conn, self.GUIDE_ID, 0)
        dumped = json.dumps(ev, ensure_ascii=False)
        self.assertEqual(ev["schema"], coach.EVIDENCE_VERSION)
        self.assertEqual(ev["scope"]["range_start"], "2026-12-21")
        self.assertEqual(ev["scope"]["range_end"], "2026-12-27")
        self.assertEqual(info["range_start"], "2026-12-01")
        self.assertEqual([x["coach_point"] for x in ev["checklist"]], [
            "处方·每日练习", "每周清单·每周一次 · 每周清单", "毕业参考",
            "原则·先判断，再移动", "原则·练完，选两段录像再看", "设置与阶段边界",
        ])
        s = ev["facts"]["summary"]
        self.assertEqual(s["rounds_in_range"], 9)
        self.assertEqual(s["guide_task_rounds"], 6)
        self.assertEqual(s["weekly_only_rounds"], 3)
        self.assertEqual(s["active_days"], 3)
        self.assertEqual(s["range_days"], 7)
        self.assertEqual(s["challenge_rounds"], 9)
        self.assertEqual(s["reflections_in_range"], 1)
        routine = ev["facts"]["routine"]
        self.assertEqual(routine["met_dates"], [])
        days = {d["date"]: d for d in routine["days"]}
        t9000 = next(x for x in days["2026-12-23"]["tasks"] if x["task_key"] == "gridshot")
        self.assertEqual((t9000["rounds"], t9000["max_consecutive_rounds"]), (3, 3))
        self.assertEqual(days["2026-12-24"]["tasks"][0]["rounds"], 0)
        self.assertEqual(days["2026-12-24"]["tasks"][1]["rounds"], 2)
        self.assertEqual(routine["inactive_dates"], ["2026-12-21", "2026-12-22", "2026-12-26"])
        grad = {x["label"]: x for x in ev["facts"]["graduation"]["items"]}
        self.assertEqual(grad["gridshot"]["best_in_range"], 150.0)
        self.assertEqual(grad["gridshot"]["best_all_time"], 155.0)
        self.assertTrue(grad["gridshot"]["reached"])
        self.assertEqual(grad["gridshot"]["gap_best_all_time_to_min"], 35.0)
        self.assertEqual(grad["smoothbot Voltaic"]["best_all_time"], 100.0)
        self.assertFalse(grad["smoothbot Voltaic"]["reached"])
        self.assertEqual(grad["smoothbot Voltaic"]["gap_best_all_time_to_min"], -5.0)
        weeks = ev["facts"]["weekly"]["weeks"]
        self.assertEqual(len(weeks), 1)
        items = {x["key"]: x for x in weeks[0]["items"]}
        self.assertEqual((items["p7"]["rounds"], items["p7"]["completed"]), (2, True))
        self.assertEqual((items["ww"]["rounds"], items["ww"]["completed"]), (1, False))
        self.assertFalse(items["missing"]["project_found"])
        self.assertEqual((weeks[0]["items_completed"], weeks[0]["items_total"]), (1, 3))
        refl = ev["facts"]["reflections"]
        self.assertEqual(refl["summary"]["in_range"], 1)
        self.assertEqual(refl["summary"]["complete_best_worst_and_three_notes"], 1)
        self.assertEqual(refl["records"][0]["next_cue"], "先少移一点，不够再补。")
        motion = ev["facts"]["motion"]
        self.assertTrue(motion["available"])
        self.assertEqual((motion["rounds_with_motion"], motion["rounds_checked"]), (1, 9))
        mt = next(x for x in motion["by_task"] if x["task_key"] == "gridshot")
        self.assertEqual(mt["clicks"], 20)
        self.assertEqual(mt["clicks_moving_at_click_pct"], 25.0)
        self.assertEqual(mt["median_settle_ms_when_stopped"], 120.0)
        self.assertEqual(mt["median_path_efficiency"], 0.85)
        self.assertEqual(mt["clicks_with_short_reversal_pct"], 10.0)
        self.assertIn("不是物理力度", dumped)
        self.assertNotIn(self.KEY, dumped)
        self.assertNotIn("video_path", dumped)
        self.assertNotIn("source_ref", dumped)
        self.assertNotIn(str(paths.get_data_dir()), dumped)
        self.assertIn("测试教练训练法", dumped)
        self.assertIn("先看清目标，再移动", dumped)
        self.assertEqual(preview["rounds_count"], 9)
        self.assertNotIn("rounds", preview["facts"])
        self.assertGreater(preview["evidence_chars"], 1000)
        self.assertTrue(any("按天总局数" in x for x in ev["limitations"]))
        with self.assertRaises(ai.AIError):
            coach.build_evidence(self.conn, "missing-guide", 7)
        with self.assertRaises(ai.AIError):
            coach.scope(self.conn, self.GUIDE_ID, 3)
        # 只选了 12/27（今天）时没有记录，应该在创建前拒绝。
        self.conn.execute("DELETE FROM rounds WHERE local_date >= '2026-12-21'")
        self.conn.commit()
        with mock.patch.object(timeutil, "now_local", return_value=self.FROZEN):
            with self.assertRaises(ai.AIError):
                coach.scope(self.conn, self.GUIDE_ID, 7)

    def test_create_run_validate_stale_bad_json_and_preview_api(self):
        self._configured()
        ids = self._seed()
        with mock.patch.object(timeutil, "now_local", return_value=self.FROZEN):
            status, first = group_ai.create_group_review(
                self.conn, {"kind": "coach", "guide_id": self.GUIDE_ID, "days": 7,
                            "model": "deepseek-flash", "effort": "high"}, start_thread=False)
            self.assertEqual(status, 202)
            rid = first["review"]["id"]
            self.assertEqual(first["review"]["kind"], "coach")
            self.assertEqual(first["review"]["scope"]["coach"]["range_start"], "2026-12-21")
            status2, second = group_ai.create_group_review(
                self.conn, {"kind": "coach", "guide_id": self.GUIDE_ID, "days": 7,
                            "model": "deepseek-flash", "effort": "high"}, start_thread=False)
            self.assertEqual(status2, 200)
            self.assertTrue(second["deduplicated"])
            self.assertEqual(second["review"]["id"], rid)
            row = self.conn.execute("SELECT prompt_version, evidence_version FROM ai_group_reviews WHERE id = ?", (rid,)).fetchone()
            self.assertEqual(row["prompt_version"], coach.PROMPT_VERSION)
            self.assertEqual(row["evidence_version"], coach.EVIDENCE_VERSION)
            payload = {
                "summary": "按已导入记录，训练量不足；动作原则缺少可核验证据。",
                "checks": [
                    {"coach_point": "处方·每日练习", "verdict": "missing",
                     "evidence": "按已导入记录，12/23 仅 gridshot 3 局、smoothbot 0 局，未达到 3+2 局。", "next": "下次按处方补齐两个项目。"},
                    {"coach_point": "原则·先判断，再移动", "verdict": "unclear",
                     "evidence": "没有目标坐标或动作证据，AimLog 也没有相关复盘记录。", "next": ""},
                ],
                "focus": [{"title": "先补齐处方", "how": "同一天按 20+20+30 的顺序完成。", "metric": "当天 gridshot 与 smoothbot 均达到处方局数"}],
                "data_limits": ["没有 Raw Input 动作数据。"],
            }
            fake = {"content": json.dumps(payload, ensure_ascii=False), "finish_reason": "stop",
                    "model": "deepseek-flash", "usage": {"prompt_tokens": 1000, "completion_tokens": 200, "total_tokens": 1200}}
            with mock.patch.object(ai, "_chat_completion", return_value=fake) as call:
                group_ai.run_group_review(rid)
            self.assertEqual(call.call_count, 1)
            messages = call.call_args.args[1]
            system, user = messages[0]["content"], messages[1]["content"]
            self.assertIn("逐项对照", system)
            self.assertIn("不能判 done", system)
            self.assertIn("测试教练训练法", user)
            self.assertIn("每周清单", user)
            self.assertIn("先判断，再移动", user)
            self.assertNotIn(self.KEY, user)
            self.assertNotIn(str(paths.get_data_dir()), user)
            self.assertNotIn("video_path", user)
            got = group_ai.get_group_review(self.conn, rid)
            self.assertEqual(got["status"], "done")
            self.assertFalse(got["stale"])
            self.conn.execute("UPDATE ai_group_reviews SET prompt_version = ? WHERE id = ?", (coach.PROMPT_VERSION - 1, rid))
            self.conn.commit()
            old_coach = group_ai.get_group_review(self.conn, rid)
            self.assertTrue(old_coach["stale"])
            self.assertIn("旧版教练对照提示词", "；".join(old_coach["stale_reasons"]))
            self.conn.execute("UPDATE ai_group_reviews SET prompt_version = ? WHERE id = ?", (coach.PROMPT_VERSION, rid))
            self.conn.commit()
            self.assertFalse(group_ai.get_group_review(self.conn, rid)["stale"])
            checks = {x["coach_point"]: x for x in got["result"]["checks"]}
            self.assertEqual(len(checks), 6)
            self.assertEqual(checks["处方·每日练习"]["verdict"], "missing")
            self.assertEqual(checks["原则·先判断，再移动"]["verdict"], "unclear")
            self.assertEqual(checks["每周清单·每周一次 · 每周清单"]["verdict"], "unclear")
            self.assertIn("没有返回这一项", checks["毕业参考"]["evidence"])
            self.assertEqual(got["result"]["focus"][0]["title"], "先补齐处方")
            self.assertEqual(got["result"]["data_limits"], ["没有 Raw Input 动作数据。"])
            self.assertEqual(group_ai.get_group_review(self.conn, rid)["scope"]["coach"]["guide_title"], "测试教练训练法")
            # 改分后旧报告只标 stale，不自动重调。
            self.conn.execute("UPDATE rounds SET score = score + 1, updated_at = '2026-12-27T00:00:00Z' WHERE id = ?", (ids["r3"],))
            self.conn.commit()
            stale = group_ai.get_group_review(self.conn, rid)
            self.assertTrue(stale["stale"])
            self.assertIn("训练法包或所选范围内的数据", "；".join(stale["stale_reasons"]))
            # 换一份不同的范围；坏 JSON 保留原文与用量。
            _, second_report = group_ai.create_group_review(
                self.conn, {"kind": "coach", "guide_id": self.GUIDE_ID, "days": 14,
                            "model": "deepseek-flash", "effort": "high"}, start_thread=False)
            bad_rid = second_report["review"]["id"]
            with mock.patch.object(ai, "_chat_completion", return_value={**fake, "content": "not json"}):
                group_ai.run_group_review(bad_rid)
            bad = group_ai.get_group_review(self.conn, bad_rid)
            self.assertEqual(bad["status"], "done")
            self.assertIsNone(bad["result"])
            self.assertEqual(bad["raw_text"], "not json")
            self.assertEqual(len(group_ai.list_group_reviews(self.conn, kind="coach")), 2)
            with mock.patch.object(timeutil, "now_local", return_value=self.FROZEN):
                status, preview = service.api_ai_coach_preview(self.conn, {"guide_id": self.GUIDE_ID, "days": "7"})
            self.assertEqual(status, 200)
            self.assertEqual(preview["facts"]["summary"]["rounds_in_range"], 9)
            self.assertEqual(service.api_ai_coach_preview(self.conn, {"guide_id": "missing", "days": "7"})[0], 404)
            self.assertEqual(service.api_ai_coach_preview(self.conn, {"guide_id": self.GUIDE_ID, "days": "3"})[0], 400)


    def test_single_review_can_include_training_guide_and_marks_stale(self):
        self._configured()
        ids = self._seed()
        plain = ai.build_evidence(self.conn, ids["r3"], analyze_audio=False)
        self.assertNotIn("training_guide", plain)
        self.assertNotIn("结合教练训练法", ai.build_messages(plain)[0]["content"])
        ev = ai.build_evidence(self.conn, ids["r3"], analyze_audio=False, guide_id=self.GUIDE_ID)
        self.assertEqual(ev["schema"], "aimlog.ai_evidence.v3")
        self.assertEqual(ev["training_guide"]["id"], self.GUIDE_ID)
        self.assertEqual(ev["training_guide"]["source_notes"][0]["text"], "先看清目标，再移动；停稳后再点。")
        self.assertTrue(ev["training_guide_fingerprint"])
        dumped = ai.evidence_json(ev)
        self.assertIn("测试教练训练法", dumped)
        self.assertNotIn(self.KEY, dumped)
        self.assertNotIn(str(paths.get_data_dir()), dumped)
        msgs = ai.build_messages(ev)
        self.assertIn("结合教练训练法", msgs[0]["content"])
        self.assertIn("先看清目标，再移动", msgs[1]["content"])
        self.assertIn("数据看不出的动作原则", msgs[1]["content"])
        self.assertNotIn("数据看不出的动作原则", ai.build_messages(plain)[1]["content"])
        with self.assertRaises(ai.AIError) as cm:
            ai.build_evidence(self.conn, ids["r3"], analyze_audio=False, guide_id="missing-guide")
        self.assertEqual(cm.exception.code, "no_guide")
        good = json.dumps({
            "summary": "结合教练原话，这一局先停稳再确认。",
            "strengths": [], "issues": [{"title": "点前确认", "severity": "medium", "evidence": "本局线索有限", "cause": "可能", "fix": "按教练原话停稳再看一眼再点"}],
            "drills": [{"name": "停稳确认", "how": "按训练法练习", "metric": "命中率"}], "data_limits": ["本局数据看不出动作原则"],
        }, ensure_ascii=False)
        calls = []

        def fake_chat(_key, messages, _model, _effort):
            calls.append(messages)
            return {"content": good, "finish_reason": "stop", "model": "deepseek-flash",
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, "reasoning_tokens": 2}}

        with mock.patch.object(ai, "_chat_completion", side_effect=fake_chat):
            st, p = ai.create_review(self.conn, ids["r3"], "deepseek-flash", "high", guide_id=self.GUIDE_ID, start_thread=False)
            self.assertEqual(st, 202)
            rvid = p["review"]["id"]
            self.assertEqual(p["review"]["used_guide"]["id"], self.GUIDE_ID)
            self.assertEqual(p["review"]["prompt_version"], ai.GUIDE_PROMPT_VERSION)
            st2, p2 = ai.create_review(self.conn, ids["r3"], "deepseek-flash", "high", guide_id=self.GUIDE_ID, start_thread=False)
            self.assertEqual(st2, 200)
            self.assertTrue(p2["deduplicated"])
            with self.assertRaises(ai.AIError) as cm2:
                ai.create_review(self.conn, ids["r3"], "deepseek-flash", "high", start_thread=False)
            self.assertEqual(cm2.exception.code, "conflict")
            ai.run_review(rvid)
        self.assertEqual(len(calls), 1)
        self.assertIn("结合教练训练法", calls[0][0]["content"])
        self.assertIn("先看清目标，再移动", calls[0][1]["content"])
        d = ai.get_review(self.conn, rvid)
        self.assertEqual(d["status"], "done")
        self.assertFalse(d["stale"])
        self.assertEqual(d["used_guide"]["title"], "测试教练训练法")
        # 改训练法包后，旧报告只标 stale，不自动重调。
        self._install_guide(version="test-2")
        stale = ai.get_review(self.conn, rvid)
        self.assertTrue(stale["stale"])
        self.assertIn("训练法包", "；".join(stale["stale_reasons"]))
        # 不带训练法的复盘保持原 prompt version 与 stale 口径。
        with mock.patch.object(ai, "_chat_completion", side_effect=fake_chat):
            _, p3 = ai.create_review(self.conn, ids["r1"], "deepseek-flash", "high", start_thread=False)
            ai.run_review(p3["review"]["id"])
        d3 = ai.get_review(self.conn, p3["review"]["id"])
        self.assertEqual(d3["prompt_version"], ai.PROMPT_VERSION)
        self.assertIsNone(d3["used_guide"])
        self.assertFalse(d3["stale"])
        with mock.patch.object(ai, "create_review", return_value=(202, {"review": {"id": 999}})) as call:
            status, _ = service.api_ai_reviews_create(self.conn, {
                "round_id": ids["r2"], "model": "deepseek-flash", "effort": "high", "guide_id": self.GUIDE_ID,
            })
        self.assertEqual(status, 202)
        self.assertEqual(call.call_args.kwargs.get("guide_id"), self.GUIDE_ID)

    def test_group_reviews_can_include_guide_for_selected_and_period(self):
        self._configured()
        ids = self._seed()
        good = json.dumps({
            "summary": "结合训练法，本组先保持停稳确认。",
            "findings": [{"kind": "pattern", "title": "确认不足的线索", "evidence": "按已导入统计", "interpretation": "可能", "confidence": "low"}],
            "actions": [{"name": "按训练法练", "how": "下一次按教练原话做", "metric": "命中率"}],
            "data_limits": ["样本少，动作原则无法核验"],
        }, ensure_ascii=False)
        calls = []

        def fake_chat(_key, messages, _model, _effort):
            calls.append(messages)
            return {"content": good, "finish_reason": "stop", "model": "deepseek-flash", "usage": {}}

        st, gp = group_ai.create_group_review(self.conn, {
            "kind": "selected", "round_ids": [ids["r1"], ids["r2"]], "guide_id": self.GUIDE_ID,
            "model": "deepseek-flash", "effort": "high",
        }, start_thread=False)
        self.assertEqual(st, 202)
        gid_report = gp["review"]["id"]
        self.assertEqual(gp["review"]["used_guide"]["id"], self.GUIDE_ID)
        self.assertEqual(gp["review"]["scope"]["guide"]["title"], "测试教练训练法")
        row = self.conn.execute("SELECT prompt_version, evidence_version FROM ai_group_reviews WHERE id = ?", (gid_report,)).fetchone()
        self.assertEqual(row["prompt_version"], group_ai.GROUP_GUIDE_PROMPT_VERSION)
        self.assertEqual(row["evidence_version"], group_ai.GROUP_EVIDENCE_VERSION)
        # 同范围不带训练法是另一份任务，不互相去重。
        st2, p2 = group_ai.create_group_review(self.conn, {
            "kind": "selected", "round_ids": [ids["r1"], ids["r2"]], "model": "deepseek-flash", "effort": "high",
        }, start_thread=False)
        self.assertEqual(st2, 202)
        plain_id = p2["review"]["id"]
        self.assertNotEqual(plain_id, gid_report)
        self.assertIsNone(p2["review"]["used_guide"])
        p9000 = self.conn.execute("SELECT id FROM projects WHERE name = ?", (self.P9000,)).fetchone()["id"]
        st3, pr = group_ai.create_group_review(self.conn, {
            "kind": "period", "project_id": p9000, "period_type": "day", "period_start": "2026-12-23",
            "guide_id": self.GUIDE_ID, "model": "deepseek-flash", "effort": "high",
        }, start_thread=False)
        self.assertEqual(st3, 202)
        period_id = pr["review"]["id"]
        self.assertEqual(pr["review"]["used_guide"]["id"], self.GUIDE_ID)
        self.assertEqual(pr["review"]["scope"]["guide"]["version"], "test-1")
        with mock.patch.object(ai, "_chat_completion", side_effect=fake_chat):
            group_ai.run_group_review(gid_report)
            group_ai.run_group_review(plain_id)
            group_ai.run_group_review(period_id)
        self.assertEqual(len(calls), 3)
        guide_call = next(c for c in calls if "结合教练训练法" in c[0]["content"])
        plain_call = next(c for c in calls if "结合教练训练法" not in c[0]["content"])
        self.assertIn("测试教练训练法", guide_call[1]["content"])
        self.assertIn("先看清目标，再移动", guide_call[1]["content"])
        self.assertNotIn("测试教练训练法", plain_call[1]["content"])
        gd = group_ai.get_group_review(self.conn, gid_report)
        self.assertEqual(gd["status"], "done")
        self.assertFalse(gd["stale"])
        self.assertEqual(gd["used_guide"]["id"], self.GUIDE_ID)
        pd = group_ai.get_group_review(self.conn, plain_id)
        self.assertFalse(pd["stale"])
        self.assertIsNone(pd["used_guide"])
        # 修改训练法包后，带训练法的报告 stale；普通对比不受影响。
        self._install_guide(version="test-2")
        self.assertTrue(group_ai.get_group_review(self.conn, gid_report)["stale"])
        self.assertTrue(group_ai.get_group_review(self.conn, period_id)["stale"])
        self.assertFalse(group_ai.get_group_review(self.conn, plain_id)["stale"])


class AutoReviewFixtureMixin:
    """自动复盘/最新报告测试共用夹具：只用通用项目名，便于公开仓库复用。"""

    GUIDE_ID = "auto-guide"
    P_GRID = "Gridshot Ultimate (60 sec)"
    P_SMOOTH = "smoothbot Voltaic"
    P_SMOOTH_LOCAL = "ｓｍｏｏｔｈｂｏｔ Ｖｏｌｔａｉｃ"
    P_WIDE = "Wide Wall 3"
    P_PRESSURE = "Pressure Aiming 7"
    KEY = "sk-auto-unit-test-secret-1234567890"
    CATALOG = [
        {"id": "deepseek-flash", "name": "Flash", "effort_levels": ["low", "high"], "default_effort": "high", "context_window": 128000},
        {"id": "deepseek-v4-pro", "name": "Pro", "effort_levels": ["low", "high", "max"], "default_effort": "high", "context_window": 128000},
    ]

    def _pack(self):
        return {
            "schema": guides.GUIDE_SCHEMA, "id": self.GUIDE_ID, "version": "test-1",
            "title": "测试自动复盘训练法", "subtitle": "仅本机测试资料", "summary": "先看清，再移动。",
            "tasks": [
                {"key": "gridshot", "label": "gridshot · 60 秒", "game": "kovaaks", "aliases": [self.P_GRID]},
                {"key": "smooth", "label": "smoothbot Voltaic", "game": "kovaaks", "aliases": [self.P_SMOOTH]},
                {"key": "pressure", "label": "pressure · 30 秒", "game": "kovaaks", "aliases": [self.P_PRESSURE]},
            ],
            "routine": [{
                "title": "每日练习",
                "steps": [
                    {"kind": "rounds", "task": "gridshot", "count": 20, "note": "先确认"},
                    {"kind": "rest", "text": "休息 5–10 分钟"},
                    {"kind": "rounds", "task": "gridshot", "count": 20},
                    {"kind": "rounds", "task": "smooth", "count": 30},
                    {"kind": "rounds", "task": "pressure", "count": 10},
                ],
            }],
            "weekly": {
                "title": "每周一次 · 每周清单", "playlist": "示例训练计划", "note": "按已导入记录统计。",
                "items": [{"key": "ww", "label": self.P_WIDE, "game": "kovaaks", "aliases": [self.P_WIDE], "count": 2}],
            },
            "review": {"title": "练完回看", "intro": "写自己的观察。", "steps": ["选最好的一局", "选走神的一局"]},
            "source_notes": [{"title": "训练说明", "source": "测试原文", "text": "先看清目标，再移动；停稳后再点。"}],
        }

    def _install_guide(self, **overrides):
        root = paths.get_data_dir() / guides.GUIDE_DIRNAME
        root.mkdir(parents=True, exist_ok=True)
        data = self._pack()
        data.update(overrides)
        path = root / "自动复盘测试资料.json"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        return path

    def _configured(self, model=None, effort=None):
        with mock.patch.object(ai, "fetch_models", return_value=self.CATALOG):
            ai.save_key(self.conn, self.KEY)
        if model:
            ai.set_preferences(self.conn, model, effort or "high")
        return ai.get_config(self.conn)

    def _project_id(self, name, game="kovaaks"):
        row = self.conn.execute("SELECT id FROM projects WHERE game = ? AND name = ?", (game, name)).fetchone()
        self.assertIsNotNone(row, f"项目不存在：{game}/{name}")
        return int(row["id"])

    def _add(self, uid, project=None, *, game="kovaaks", score=100.0, ended=None, video=False, state="confirmed"):
        return self.add_round(uid, game=game, project=project or self.P_GRID, score=score,
                              ended=ended or "2026-12-28T10:00:00+08:00", video=video, state=state)

    def _add_series(self, prefix, count, project=None, *, game="kovaaks", base="2026-12-28T10:00:00+08:00",
                    score_base=100.0, video=False):
        start = datetime.fromisoformat(base)
        out = []
        for i in range(count):
            out.append(self._add(f"{prefix}:{i}", project, game=game, score=score_base + i,
                                 ended=(start + timedelta(minutes=3 * i)).isoformat(), video=video))
        return out


class AutoReviewTests(AutoReviewFixtureMixin, TempDataCase):
    """自动复盘：schema7、规则基线、触发批次、门控、训练法导入、证据与报告生命周期。"""

    PEAK = datetime(2026, 12, 28, 10, 0, tzinfo=pricing.BEIJING)     # 周一 10:00 高峰
    OFFPEAK = datetime(2026, 12, 28, 20, 0, tzinfo=pricing.BEIJING)  # 周一 20:00 空闲

    def _rule(self, project=None, every_n=3, *, scope="project", enabled=True, source="manual"):
        body = {"scope": scope, "every_n": every_n, "enabled": enabled, "source": source}
        if scope == "project":
            body["project_id"] = self._project_id(project or self.P_GRID)
        return auto_review.save_rule(self.conn, body)

    def _rule_of(self, ws, rule_id):
        return next(r for r in ws["rules"] if r["id"] == rule_id)

    def _period(self, is_peak):
        return {
            "is_peak": is_peak,
            "label": "高峰时段" if is_peak else "空闲时段（半价）",
            "next_change_text": "12:00" if is_peak else "12月29日 09:00",
        }

    def test_schema6_database_upgrades_to_7_with_auto_rules_table(self):
        rid = self.add_round("schema:old", video=False)
        self.conn.execute("UPDATE settings SET value = 'light' WHERE key = 'theme'")
        # 模拟 0.6.5 的 schema6 库：没有 auto_review_rules 表与 auto_review_* 设置。
        self.conn.execute("DROP TABLE auto_review_rules")
        self.conn.execute("DELETE FROM settings WHERE key LIKE 'auto_review_%'")
        self.conn.execute("UPDATE meta SET value = '6' WHERE key = 'schema_version'")
        self.conn.commit()
        db.init_db()
        self.assertEqual(self.conn.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()[0], str(db.SCHEMA_VERSION))
        self.assertEqual(str(db.SCHEMA_VERSION), "7")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM rounds WHERE id = ?", (rid,)).fetchone()[0], 1)
        self.assertEqual(self.conn.execute("SELECT value FROM settings WHERE key = 'theme'").fetchone()[0], "light")
        for key, value in (("auto_review_enabled", "0"), ("auto_review_mode", "project"), ("auto_review_offpeak_only", "1"),
                           ("auto_review_use_guide", "1"), ("auto_review_guide_id", "")):
            self.assertEqual(self.conn.execute("SELECT value FROM settings WHERE key = ?", (key,)).fetchone()[0], value, key)
        self.assertIsNotNone(self.conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'auto_review_rules'").fetchone())
        idx = self.conn.execute("SELECT sql FROM sqlite_master WHERE type = 'index' AND name = 'idx_auto_review_rules_scope'").fetchone()
        self.assertIsNotNone(idx)
        self.assertIn("COALESCE(project_id, 0)", idx["sql"])
        cols = {r["name"] for r in self.conn.execute("PRAGMA table_info(auto_review_rules)")}
        self.assertTrue({"id", "scope", "project_id", "every_n", "enabled", "watermark_round_id", "source",
                         "created_at", "updated_at", "last_triggered_at", "last_review_id"} <= cols)
        now = timeutil.utc_now_iso()
        self.conn.execute("INSERT INTO auto_review_rules(scope, project_id, every_n, created_at, updated_at) VALUES('all', NULL, 5, ?, ?)", (now, now))
        self.conn.commit()
        with self.assertRaises(sqlite3.IntegrityError):
            self.conn.execute("INSERT INTO auto_review_rules(scope, project_id, every_n, created_at, updated_at) VALUES('all', NULL, 6, ?, ?)", (now, now))
        self.conn.rollback()
        self.assertEqual(self.conn.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(auto_review.get_settings(self.conn), {"enabled": False, "mode": "project", "offpeak_only": True,
                                                               "use_guide": True, "guide_id": None})

    def test_rule_baseline_progress_modify_disable_and_delete(self):
        old1 = self._add("rp:old1", score=100, ended="2026-12-28T09:00:00+08:00")
        old2 = self._add("rp:old2", score=110, ended="2026-12-28T09:03:00+08:00")
        ws = self._rule(every_n=3)
        rule = ws["rules"][0]
        rule_id = rule["id"]
        # 新规则只看基线之后新完成的对局。
        self.assertEqual(rule["watermark_round_id"], old2)
        self.assertEqual((rule["pending"], rule["remaining"]), (0, 3))
        self.assertTrue(rule["enabled"])
        self.assertEqual(rule["source"], "manual")
        self.assertEqual(rule["project_name"], self.P_GRID)
        self.assertEqual(rule["game"], "kovaaks")
        c1 = self._add("rp:c1", score=120, ended="2026-12-28T10:00:00+08:00")
        c2 = self._add("rp:c2", score=130, ended="2026-12-28T10:03:00+08:00")
        pending = self._add("rp:pending", score=140, ended="2026-12-28T10:06:00+08:00", state="pending")
        incomplete = self._add("rp:incomplete", score=None, ended="2026-12-28T10:09:00+08:00")
        self.assertEqual(self.conn.execute("SELECT status FROM rounds WHERE id = ?", (pending,)).fetchone()[0], "pending")
        self.assertEqual(self.conn.execute("SELECT status FROM rounds WHERE id = ?", (incomplete,)).fetchone()[0], "incomplete")
        rule = auto_review.rules_with_progress(self.conn)[0]
        self.assertEqual((rule["pending"], rule["remaining"]), (2, 1))  # pending/incomplete 不计
        # 修改 N 保留 watermark 与进度。
        ws = self._rule(every_n=2)
        rule = self._rule_of(ws, rule_id)
        self.assertEqual(rule["watermark_round_id"], old2)
        self.assertEqual((rule["pending"], rule["remaining"]), (2, 0))
        # 停用后仍照常计数；停用再启用则从当前最大 round id 重新计。
        ws = self._rule(every_n=2, enabled=False)
        rule = self._rule_of(ws, rule_id)
        self.assertFalse(rule["enabled"])
        self.assertEqual(rule["watermark_round_id"], old2)
        c3 = self._add("rp:c3", score=150, ended="2026-12-28T10:12:00+08:00")
        self.assertEqual(self._rule_of(auto_review.workspace(self.conn), rule_id)["pending"], 3)
        ws = self._rule(every_n=2, enabled=True)
        rule = self._rule_of(ws, rule_id)
        self.assertEqual(rule["watermark_round_id"], c3)  # 当前最大 round id（含 pending/incomplete）
        self.assertEqual((rule["pending"], rule["remaining"]), (0, 2))
        c4 = self._add("rp:c4", score=160, ended="2026-12-28T11:00:00+08:00")
        c5 = self._add("rp:c5", score=170, ended="2026-12-28T11:03:00+08:00")
        self.assertEqual(self._rule_of(auto_review.workspace(self.conn), rule_id)["pending"], 2)
        self.assertEqual(len({old1, old2, c1, c2, c3, c4, c5}), 7)

    def test_rules_candidates_validation_and_delete(self):
        self._add_series("rc:grid", 3, self.P_GRID, base="2026-12-28T09:00:00+08:00")
        self._add("rc:smooth", self.P_SMOOTH, ended="2026-12-28T09:10:00+08:00")
        self.add_round("rc:extra", game="kovaaks", project="Extra Project", score=None, ended="2026-12-28T09:12:00+08:00", video=False)
        grid_pid = self._project_id(self.P_GRID)
        smooth_pid = self._project_id(self.P_SMOOTH)
        ws = self._rule(every_n=20)
        grid_rule = ws["rules"][0]
        ws = self._rule(self.P_SMOOTH, every_n=5)
        smooth_rule = next(r for r in ws["rules"] if r["project_id"] == smooth_pid)
        ws = auto_review.save_rule(self.conn, {"scope": "all", "every_n": 10, "project_id": 12345})
        self.assertEqual([r["scope"] for r in ws["rules"]], ["project", "project", "all"])
        self.assertEqual([r["project_name"] for r in ws["rules"]], [self.P_GRID, self.P_SMOOTH, "全部项目"])
        all_rule = ws["rules"][2]
        max_round_id = self.conn.execute("SELECT MAX(id) FROM rounds").fetchone()[0]
        self.assertIsNone(all_rule["project_id"])
        self.assertIsNone(all_rule["game"])
        self.assertEqual(all_rule["watermark_round_id"], max_round_id)
        self.assertEqual((all_rule["pending"], all_rule["remaining"]), (0, 10))
        # 候选项目：所有本地项目，按总对局数降序、名称排序；带已有规则 id。
        cands = ws["candidates"]
        self.assertEqual([c["project_name"] for c in cands], [self.P_GRID, "Extra Project", self.P_SMOOTH])
        self.assertEqual([c["total_rounds"] for c in cands], [3, 1, 1])
        self.assertEqual(cands[0]["rule_id"], grid_rule["id"])
        self.assertEqual(cands[2]["rule_id"], smooth_rule["id"])
        self.assertIsNone(cands[1]["rule_id"])
        self.assertTrue(all(c["suggested_every_n"] is None and c["task_label"] is None for c in cands))
        # 修改 N 保留 watermark；source 默认 manual。
        ws = self._rule(every_n=25)
        self.assertEqual(self._rule_of(ws, grid_rule["id"])["watermark_round_id"], grid_rule["watermark_round_id"])
        self.assertEqual(self._rule_of(ws, grid_rule["id"])["source"], "manual")
        # all 规则忽略传入的 project_id；修改 N 保留进度。
        ws = auto_review.save_rule(self.conn, {"scope": "all", "every_n": 8, "project_id": 12345})
        all_rule2 = next(r for r in ws["rules"] if r["scope"] == "all")
        self.assertEqual(all_rule2["id"], all_rule["id"])
        self.assertEqual(all_rule2["watermark_round_id"], all_rule["watermark_round_id"])
        self.assertIsNone(all_rule2["project_id"])
        # 校验错误。
        for bad in (1, 51, 0, 2.5, True, "abc", None):
            with self.assertRaises(ValueError, msg=str(bad)):
                auto_review.save_rule(self.conn, {"scope": "project", "project_id": grid_pid, "every_n": bad})
        with self.assertRaises(ValueError):
            auto_review.save_rule(self.conn, {"scope": "weird", "every_n": 5})
        with self.assertRaises(ValueError):
            auto_review.save_rule(self.conn, {"scope": "project", "every_n": 5})
        with self.assertRaises(ValueError):
            auto_review.save_rule(self.conn, {"scope": "project", "project_id": 99999, "every_n": 5})
        with self.assertRaises(ValueError):
            auto_review.save_rule(self.conn, {"scope": "project", "project_id": grid_pid, "every_n": 5, "source": "weird"})
        with self.assertRaises(ValueError):
            auto_review.save_settings(self.conn, "bad")
        # 删除：不存在 404、非法 id 400；删除后候选不再带 rule_id。
        with self.assertRaises(ai.AIError) as cm:
            auto_review.delete_rule(self.conn, 99999)
        self.assertEqual((cm.exception.status, cm.exception.code), (404, "not_found"))
        with self.assertRaises(ai.AIError) as cm:
            auto_review.delete_rule(self.conn, "not-an-id")
        self.assertEqual(cm.exception.status, 400)
        ws = auto_review.delete_rule(self.conn, grid_rule["id"])
        self.assertNotIn(grid_rule["id"], [r["id"] for r in ws["rules"]])
        self.assertIsNone(next(c for c in ws["candidates"] if c["project_id"] == grid_pid)["rule_id"])
        self.assertEqual(len(ws["rules"]), 2)

    def test_check_and_queue_takes_latest_n_skips_backlog_and_runs_once(self):
        self._configured()
        old = self._add("q:old", score=80, ended="2026-12-28T09:00:00+08:00")
        grid_pid = self._project_id(self.P_GRID)
        auto_review.save_settings(self.conn, {"enabled": True})
        ws = self._rule(every_n=3)
        rule_id = ws["rules"][0]["id"]
        self.assertEqual(ws["rules"][0]["watermark_round_id"], old)
        c1 = self._add("q:c1", score=81, ended="2026-12-28T10:00:00+08:00")
        c2 = self._add("q:c2", score=82, ended="2026-12-28T10:03:00+08:00")
        c3 = self._add("q:c3", score=83, ended="2026-12-28T10:06:00+08:00")
        c4 = self._add("q:c4", score=84, ended="2026-12-28T10:09:00+08:00")
        c5 = self._add("q:c5", score=85, ended="2026-12-28T10:12:00+08:00")
        pending = self._add("q:pending", score=86, ended="2026-12-28T10:15:00+08:00", state="pending")
        incomplete = self._add("q:incomplete", score=None, ended="2026-12-28T10:18:00+08:00")
        c6 = self._add("q:c6", score=87, ended="2026-12-28T10:21:00+08:00")
        self.assertEqual(self._rule_of(auto_review.workspace(self.conn), rule_id)["pending"], 6)
        self.assertEqual(len({pending, incomplete}), 2)
        res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(res["reason"], "ok")
        self.assertEqual(res["waiting"], [])
        self.assertEqual(res["errors"], [])
        self.assertEqual(len(res["triggered"]), 1)
        trig = res["triggered"][0]
        self.assertEqual(trig["rule_id"], rule_id)
        self.assertEqual(trig["round_ids"], [c4, c5, c6])  # 最近 3 局；c1–c3 积压被跳过
        self.assertEqual(trig["skipped_before"], 3)
        self.assertFalse(trig["deduplicated"])
        review_id = trig["review_id"]
        row = self.conn.execute("SELECT * FROM ai_group_reviews WHERE id = ?", (review_id,)).fetchone()
        self.assertEqual(row["kind"], "auto")
        self.assertEqual(row["status"], "queued")
        self.assertEqual(row["prompt_version"], group_ai.GROUP_PROMPT_VERSION)
        scope = json.loads(row["scope_json"])
        self.assertEqual(scope["auto"], {"mode": "project", "every_n": 3, "project_id": grid_pid,
                                         "project_name": self.P_GRID, "skipped_before": 3, "rule_id": rule_id})
        self.assertEqual([x["round_id"] for x in scope["rounds"]], [c4, c5, c6])
        self.assertNotIn("guide", scope)
        rule = self._rule_of(auto_review.workspace(self.conn), rule_id)
        self.assertEqual(rule["watermark_round_id"], c6)
        self.assertEqual(rule["pending"], 0)
        self.assertEqual(rule["last_review_id"], review_id)
        self.assertTrue(rule["last_triggered_at"])
        # 同一批不会因再次检查而重复创建。
        res2 = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(res2["triggered"], [])
        self.assertEqual(res2["errors"], [])
        self.assertEqual([(w["rule_id"], w["pending"], w["remaining"]) for w in res2["waiting"]], [(rule_id, 0, 3)])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_group_reviews").fetchone()[0], 1)
        # mock 模型跑完：auto 报告 done，结果与证据正确。
        payload = {
            "summary": "这一批整体稳定，分数在波动中略升。",
            "findings": [{"kind": "progress", "title": "后段更稳", "interpretation": "最近几局命中质量更好。",
                          "evidence": "最后两局分数更高", "confidence": "medium"}],
            "actions": [{"name": "保持节奏", "how": "继续按训练法练。", "metric": "命中率"}],
            "data_limits": ["样本少。"],
        }
        fake = {"content": json.dumps(payload, ensure_ascii=False), "finish_reason": "stop",
                "model": "deepseek-flash", "usage": {"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150}}
        with mock.patch.object(ai, "_chat_completion", return_value=fake) as call:
            group_ai.run_group_review(review_id)
        self.assertEqual(call.call_count, 1)
        messages = call.call_args.args[1]
        system, user = messages[0]["content"], messages[1]["content"]
        self.assertIn("结论先行", system)
        self.assertIn("必须遵守的事实边界", system)
        self.assertNotIn("结合教练训练法", system)
        self.assertIn("自动截取", user)
        self.assertIn("不是用户主动多选，也不是随机样本", user)
        self.assertIn("绝不比较不同项目的分数", user)
        self.assertIn("只输出 system 约定的 JSON", user)
        self.assertNotIn(self.KEY, user)
        self.assertNotIn("video_path", user)
        self.assertNotIn("source_ref", user)
        self.assertNotIn(str(paths.get_data_dir()), user)
        for rid in (c4, c5, c6):
            self.assertIn(f'"round_id":{rid}', user)
        for rid in (old, c1, c2, c3):
            self.assertNotIn(f'"round_id":{rid}', user)
        got = group_ai.get_group_review(self.conn, review_id)
        self.assertEqual(got["status"], "done")
        self.assertEqual(got["result"]["summary"], payload["summary"])
        self.assertEqual(got["result"]["findings"][0]["kind"], "progress")
        self.assertFalse(got["stale"])
        self.assertIsNone(got["used_guide"])
        self.assertEqual(self.conn.execute("SELECT prompt_version FROM ai_group_reviews WHERE id = ?", (review_id,)).fetchone()[0],
                         group_ai.GROUP_PROMPT_VERSION)
        ev = json.loads(self.conn.execute("SELECT evidence_json FROM ai_group_reviews WHERE id = ?", (review_id,)).fetchone()[0])
        self.assertEqual(ev["kind"], "auto")
        self.assertEqual(ev["schema"], group_ai.GROUP_EVIDENCE_VERSION)
        self.assertEqual(ev["batch"], {"n": 3, "active_days": 1, "project_count": 1, "start": "2026-12-28", "end": "2026-12-28"})
        self.assertEqual([x["round_id"] for x in ev["rounds"]], [c4, c5, c6])
        self.assertIn("较早的 3 局未纳入本次复盘", "；".join(ev["limitations"]))
        self.assertNotIn("video_path", json.dumps(ev, ensure_ascii=False))
        self.assertNotIn(self.KEY, json.dumps(ev, ensure_ascii=False))
        # 生成完成后再检查也不会重试/重复。
        self.assertEqual(auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)["triggered"], [])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_group_reviews").fetchone()[0], 1)
        # 再完成 3 局 → 只打包这 3 局，skipped_before=0。
        c7 = self._add("q:c7", score=90, ended="2026-12-28T11:00:00+08:00")
        c8 = self._add("q:c8", score=91, ended="2026-12-28T11:03:00+08:00")
        c9 = self._add("q:c9", score=92, ended="2026-12-28T11:06:00+08:00")
        res3 = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(len(res3["triggered"]), 1)
        self.assertEqual(res3["triggered"][0]["round_ids"], [c7, c8, c9])
        self.assertEqual(res3["triggered"][0]["skipped_before"], 0)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_group_reviews").fetchone()[0], 2)

    def test_failed_generation_is_consumed_and_create_error_keeps_watermark(self):
        self._configured()
        old = self._add("fail:old", score=80, ended="2026-12-28T09:00:00+08:00")
        grid_pid = self._project_id(self.P_GRID)
        auto_review.save_settings(self.conn, {"enabled": True})
        ws = self._rule(every_n=2)
        rule_id = ws["rules"][0]["id"]
        a = self._add("fail:a", score=90, ended="2026-12-28T10:00:00+08:00")
        b = self._add("fail:b", score=95, ended="2026-12-28T10:03:00+08:00")
        # 创建阶段失败（未产生任务/费用）：不推进 watermark，记入 errors，下轮可再试。
        with mock.patch.object(group_ai, "create_group_review", side_effect=ai.AIError("no_key", "模拟创建失败", 409)):
            res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(res["reason"], "ok")
        self.assertEqual(res["triggered"], [])
        self.assertEqual(len(res["errors"]), 1)
        self.assertEqual(res["errors"][0]["rule_id"], rule_id)
        self.assertEqual(res["errors"][0]["code"], "no_key")
        self.assertIn("模拟创建失败", res["errors"][0]["error"])
        rule = self._rule_of(auto_review.workspace(self.conn), rule_id)
        self.assertEqual(rule["watermark_round_id"], old)
        self.assertIsNone(rule["last_review_id"])
        self.assertEqual(rule["pending"], 2)
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_group_reviews").fetchone()[0], 0)
        # 真正入队后 watermark 立即消费；模型生成失败不自动重试。
        res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(len(res["triggered"]), 1)
        review_id = res["triggered"][0]["review_id"]
        rule = self._rule_of(auto_review.workspace(self.conn), rule_id)
        self.assertEqual(rule["watermark_round_id"], b)
        self.assertEqual(rule["last_review_id"], review_id)
        with mock.patch.object(ai, "_chat_completion", side_effect=ai.AIError("upstream", "DeepSeek 服务暂时不可用", 502)):
            group_ai.run_group_review(review_id)
        got = group_ai.get_group_review(self.conn, review_id)
        self.assertEqual(got["status"], "failed")
        self.assertEqual(got["error_code"], "upstream")
        self.assertEqual(auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)["triggered"], [])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_group_reviews").fetchone()[0], 1)
        rule = self._rule_of(auto_review.workspace(self.conn), rule_id)
        self.assertEqual(rule["watermark_round_id"], b)
        self.assertEqual(rule["pending"], 0)
        # 新完成的局照常触发下一批；旧失败批次不会被自动重试。
        c = self._add("fail:c", score=100, ended="2026-12-28T11:00:00+08:00")
        d = self._add("fail:d", score=102, ended="2026-12-28T11:03:00+08:00")
        res2 = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual([t["round_ids"] for t in res2["triggered"]], [[c, d]])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_group_reviews").fetchone()[0], 2)
        # 用户可在报告里手动重新生成同一批（失败任务不占 scope_key 去重）。
        status, again = group_ai.create_group_review(self.conn, {
            "kind": "auto", "round_ids": [a, b],
            "auto": {"mode": "project", "every_n": 2, "project_id": grid_pid, "project_name": self.P_GRID},
            "model": "deepseek-flash", "effort": "high",
        }, start_thread=False)
        self.assertEqual(status, 202)
        self.assertNotEqual(again["review"]["id"], review_id)

    def test_multiple_project_rules_and_mode_exclusivity(self):
        self._configured()
        g_old = self._add("mx:g0", self.P_GRID, ended="2026-12-28T09:00:00+08:00")
        s_old = self._add("mx:s0", self.P_SMOOTH, ended="2026-12-28T09:01:00+08:00")
        w_old = self._add("mx:w0", self.P_WIDE, ended="2026-12-28T09:02:00+08:00")
        grid_pid = self._project_id(self.P_GRID)
        smooth_pid = self._project_id(self.P_SMOOTH)
        wide_pid = self._project_id(self.P_WIDE)
        auto_review.save_settings(self.conn, {"enabled": True})
        ws = self._rule(self.P_GRID, every_n=2)
        grid_rule_id = ws["rules"][0]["id"]
        ws = self._rule(self.P_SMOOTH, every_n=2)
        smooth_rule_id = next(r["id"] for r in ws["rules"] if r["project_id"] == smooth_pid)
        ws = auto_review.save_rule(self.conn, {"scope": "all", "every_n": 2})
        all_rule = next(r for r in ws["rules"] if r["scope"] == "all")
        self.assertEqual(all_rule["watermark_round_id"], w_old)
        g1 = self._add("mx:g1", self.P_GRID, ended="2026-12-28T10:00:00+08:00")
        g2 = self._add("mx:g2", self.P_GRID, ended="2026-12-28T10:03:00+08:00")
        s1 = self._add("mx:s1", self.P_SMOOTH, ended="2026-12-28T10:06:00+08:00")
        s2 = self._add("mx:s2", self.P_SMOOTH, ended="2026-12-28T10:09:00+08:00")
        w1 = self._add("mx:w1", self.P_WIDE, ended="2026-12-28T10:12:00+08:00")
        w2 = self._add("mx:w2", self.P_WIDE, ended="2026-12-28T10:15:00+08:00")
        res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(res["reason"], "ok")
        self.assertEqual(len(res["triggered"]), 2)
        self.assertEqual({t["rule_id"] for t in res["triggered"]}, {grid_rule_id, smooth_rule_id})
        rows = self.conn.execute("SELECT id, kind, scope_json FROM ai_group_reviews ORDER BY id").fetchall()
        self.assertEqual(len(rows), 2)
        triggered_projects = set()
        for row in rows:
            self.assertEqual(row["kind"], "auto")
            sc = json.loads(row["scope_json"])
            self.assertEqual(sc["auto"]["mode"], "project")
            triggered_projects.add(sc["auto"]["project_id"])
            self.assertTrue(all(x["round_id"] in ([g1, g2] if sc["auto"]["project_id"] == grid_pid else [s1, s2]) for x in sc["rounds"]))
        self.assertEqual(triggered_projects, {grid_pid, smooth_pid})
        # project 模式下 all 规则不触发、watermark 不变；无规则项目不打包。
        all_rule = next(r for r in auto_review.rules_with_progress(self.conn) if r["scope"] == "all")
        self.assertEqual(all_rule["watermark_round_id"], w_old)
        self.assertIsNone(all_rule["last_review_id"])
        self.assertEqual(all_rule["pending"], 6)  # 仍照常计数，只是暂停
        self.assertNotIn(wide_pid, triggered_projects)
        # 切到 all：重置 all 规则基线到全局最大 id；project 规则 watermark 不动。
        ws = auto_review.save_settings(self.conn, {"mode": "all"})
        all_rule = next(r for r in ws["rules"] if r["scope"] == "all")
        self.assertEqual(all_rule["watermark_round_id"], w2)
        grid_rule = next(r for r in ws["rules"] if r["id"] == grid_rule_id)
        smooth_rule = next(r for r in ws["rules"] if r["scope"] == "project" and r["project_id"] == smooth_pid)
        self.assertEqual(grid_rule["watermark_round_id"], g2)
        self.assertEqual(smooth_rule["watermark_round_id"], s2)
        # 新增 3 局跨项目：all 规则取最近 2 局，project 规则均未达 N。
        g3 = self._add("mx:g3", self.P_GRID, ended="2026-12-28T11:00:00+08:00")
        s3 = self._add("mx:s3", self.P_SMOOTH, ended="2026-12-28T11:03:00+08:00")
        w3 = self._add("mx:w3", self.P_WIDE, ended="2026-12-28T11:06:00+08:00")
        res2 = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(len(res2["triggered"]), 1)
        trig = res2["triggered"][0]
        self.assertEqual(trig["rule_id"], all_rule["id"])
        self.assertEqual(trig["round_ids"], [s3, w3])
        self.assertEqual(trig["skipped_before"], 1)
        self.assertEqual(res2["waiting"], [])  # project 规则暂停中，不算当前模式的 waiting
        all_row = self.conn.execute("SELECT scope_json FROM ai_group_reviews WHERE id = ?", (trig["review_id"],)).fetchone()
        sc = json.loads(all_row["scope_json"])
        self.assertEqual(sc["auto"]["mode"], "all")
        self.assertIsNone(sc["auto"]["project_id"])
        self.assertEqual(sc["auto"]["project_name"], "全部项目")
        self.assertEqual({x["project_id"] for x in sc["rounds"]}, {smooth_pid, wide_pid})
        self.assertEqual(len(sc["rounds"]), 2)
        # 切回 project：project 规则重置到各自项目最大 id，不立即补触发；all 保持暂停。
        ws = auto_review.save_settings(self.conn, {"mode": "project"})
        grid_rule = next(r for r in ws["rules"] if r["id"] == grid_rule_id)
        smooth_rule = next(r for r in ws["rules"] if r["scope"] == "project" and r["project_id"] == smooth_pid)
        all_rule = next(r for r in ws["rules"] if r["scope"] == "all")
        self.assertEqual(grid_rule["watermark_round_id"], g3)
        self.assertEqual(smooth_rule["watermark_round_id"], s3)
        self.assertEqual(all_rule["watermark_round_id"], w3)
        res3 = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(res3["triggered"], [])
        self.assertEqual({w["rule_id"] for w in res3["waiting"]}, {grid_rule_id, smooth_rule["id"]})
        # 再打 2 局 grid → 只触发 grid 规则。
        g4 = self._add("mx:g4", self.P_GRID, ended="2026-12-28T12:00:00+08:00")
        g5 = self._add("mx:g5", self.P_GRID, ended="2026-12-28T12:03:00+08:00")
        res4 = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual([(t["rule_id"], t["round_ids"]) for t in res4["triggered"]], [(grid_rule_id, [g4, g5])])

    def test_mode_switch_and_master_reenable_rebase_without_triggering_history(self):
        self._configured()
        old = self._add("base:old", score=80, ended="2026-12-28T09:00:00+08:00")
        grid_pid = self._project_id(self.P_GRID)
        auto_review.save_settings(self.conn, {"enabled": True})
        ws = self._rule(self.P_GRID, every_n=2)
        project_rule_id = ws["rules"][0]["id"]
        ws = auto_review.save_rule(self.conn, {"scope": "all", "every_n": 2})
        all_rule_id = next(r["id"] for r in ws["rules"] if r["scope"] == "all")
        c1 = self._add("base:c1", score=90, ended="2026-12-28T10:00:00+08:00")
        c2 = self._add("base:c2", score=95, ended="2026-12-28T10:03:00+08:00")
        # 主开关关→开：只重置当前模式（project）规则，all 规则保持原 watermark。
        auto_review.save_settings(self.conn, {"enabled": False})
        ws = auto_review.save_settings(self.conn, {"enabled": True})
        project_rule = self._rule_of(ws, project_rule_id)
        all_rule = self._rule_of(ws, all_rule_id)
        self.assertEqual(project_rule["watermark_round_id"], c2)
        self.assertEqual((project_rule["pending"], project_rule["remaining"]), (0, 2))
        self.assertEqual(all_rule["watermark_round_id"], old)  # 非当前模式，未重置
        self.assertEqual(all_rule["pending"], 2)
        res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(res["triggered"], [])
        self.assertEqual([(w["rule_id"], w["pending"]) for w in res["waiting"]], [(project_rule_id, 0)])
        # 切到 all：all 规则基线重置到全局最大 id，历史积压不触发。
        ws = auto_review.save_settings(self.conn, {"mode": "all"})
        all_rule = self._rule_of(ws, all_rule_id)
        self.assertEqual(all_rule["watermark_round_id"], c2)
        self.assertEqual(all_rule["pending"], 0)
        self.assertEqual(self._rule_of(ws, project_rule_id)["watermark_round_id"], c2)
        res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(res["triggered"], [])
        self.assertEqual([(w["rule_id"], w["pending"]) for w in res["waiting"]], [(all_rule_id, 0)])
        # 新完成 2 局（跨项目）→ all 规则触发且只含新局。
        d1 = self._add("base:d1", score=100, ended="2026-12-28T11:00:00+08:00")
        d2 = self._add("base:d2", self.P_SMOOTH, score=105, ended="2026-12-28T11:03:00+08:00")
        res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual([(t["rule_id"], t["round_ids"], t["skipped_before"]) for t in res["triggered"]], [(all_rule_id, [d1, d2], 0)])
        # 切回 project：project 规则按各自项目最大 id 重置（grid=d1），仍不补触发历史。
        ws = auto_review.save_settings(self.conn, {"mode": "project"})
        project_rule = self._rule_of(ws, project_rule_id)
        self.assertEqual(project_rule["watermark_round_id"], d1)  # 不是全局最大 d2
        self.assertEqual(project_rule["pending"], 0)
        self.assertEqual(self._rule_of(ws, all_rule_id)["watermark_round_id"], d2)
        res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(res["triggered"], [])
        self.assertEqual([(w["rule_id"], w["pending"]) for w in res["waiting"]], [(project_rule_id, 0)])
        # 新完成 2 局 grid → 正常触发。
        e1 = self._add("base:e1", score=110, ended="2026-12-28T12:00:00+08:00")
        e2 = self._add("base:e2", score=111, ended="2026-12-28T12:03:00+08:00")
        res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual([(t["rule_id"], t["round_ids"]) for t in res["triggered"]], [(project_rule_id, [e1, e2])])

    def test_gates_reasons_offpeak_busy_and_selected_model(self):
        old = self._add("gate:old", score=80, ended="2026-12-28T09:00:00+08:00")
        self._rule(every_n=2)
        # 主开关关闭：立即返回 disabled，不读取 AI 配置、不创建任务。
        with mock.patch.object(ai, "get_config", side_effect=AssertionError("master off must not touch AI")):
            res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, start_thread=False)
        self.assertEqual(res, {"reason": "disabled", "triggered": [], "waiting": [], "errors": []})
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_group_reviews").fetchone()[0], 0)
        # 主开关开但无 Key → no_key。
        auto_review.save_settings(self.conn, {"enabled": True})
        with mock.patch.object(pricing, "period_at", return_value=self._period(False)):
            ws = auto_review.workspace(self.conn, busy=False)
        self.assertEqual(ws["status"]["state"], "blocked")
        self.assertEqual([b["code"] for b in ws["status"]["blockers"]], ["no_key"])
        self.assertEqual(ws["status"]["blockers"][0]["message"], "还没有配置 DeepSeek API Key，自动复盘不会请求模型。")
        res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(res["reason"], "no_key")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_group_reviews").fetchone()[0], 0)
        # 有 Key 无模型目录 → no_catalog。
        with mock.patch.object(ai, "fetch_models", return_value=self.CATALOG):
            ai.save_key(self.conn, self.KEY)
        db.set_setting(self.conn, "ai_catalog_v1", "")
        db.set_setting(self.conn, "ai_catalog_at", "")
        self.conn.commit()
        with mock.patch.object(pricing, "period_at", return_value=self._period(False)):
            ws = auto_review.workspace(self.conn, busy=False)
        self.assertTrue(ws["status"]["configured"])
        self.assertEqual(ws["status"]["state"], "blocked")
        self.assertEqual([b["code"] for b in ws["status"]["blockers"]], ["no_catalog"])
        self.assertEqual(ws["status"]["blockers"][0]["message"], "模型列表尚未就绪，请到「单局复盘」刷新模型列表。")
        res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(res["reason"], "no_catalog")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_group_reviews").fetchone()[0], 0)
        # 恢复目录并选非默认模型/强度；后续自动任务应沿用 AI 复盘页当前选择。
        self._configured(model="deepseek-v4-pro", effort="low")
        self.assertEqual(ai.get_config(self.conn)["selected"], {"model": "deepseek-v4-pro", "effort": "low"})
        a = self._add("gate:a", score=85, ended="2026-12-28T10:00:00+08:00")
        b = self._add("gate:b", score=90, ended="2026-12-28T10:03:00+08:00")
        # 默认 offpeak_only：高峰不触发，等空闲半价。
        res = auto_review.check_and_queue(self.conn, now=self.PEAK, busy=False, start_thread=False)
        self.assertEqual(res["reason"], "peak")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_group_reviews").fetchone()[0], 0)
        self.assertEqual(auto_review.rules_with_progress(self.conn)[0]["watermark_round_id"], old)
        # 空闲但 busy（录制中/游戏前台）→ busy。
        res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=True, start_thread=False)
        self.assertEqual(res["reason"], "busy")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_group_reviews").fetchone()[0], 0)
        # 关闭 offpeak_only 后，高峰也触发，并使用选中的 deepseek-v4-pro / low。
        auto_review.save_settings(self.conn, {"offpeak_only": False})
        res = auto_review.check_and_queue(self.conn, now=self.PEAK, busy=False, start_thread=False)
        self.assertEqual(res["reason"], "ok")
        self.assertEqual(res["triggered"][0]["round_ids"], [a, b])
        row = self.conn.execute("SELECT id, model, reasoning_effort, scope_json FROM ai_group_reviews ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual((row["model"], row["reasoning_effort"]), ("deepseek-v4-pro", "low"))
        scope = json.loads(row["scope_json"])
        self.assertEqual(scope["auto"]["every_n"], 2)
        # 重新打开 offpeak_only：高峰仍拦；空闲触发。
        auto_review.save_settings(self.conn, {"offpeak_only": True})
        c = self._add("gate:c", score=86, ended="2026-12-28T11:00:00+08:00")
        d = self._add("gate:d", score=87, ended="2026-12-28T11:03:00+08:00")
        res = auto_review.check_and_queue(self.conn, now=self.PEAK, busy=False, start_thread=False)
        self.assertEqual(res["reason"], "peak")
        res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=True, start_thread=False)
        self.assertEqual(res["reason"], "busy")
        res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(res["reason"], "ok")
        self.assertEqual(res["triggered"][0]["round_ids"], [c, d])
        row = self.conn.execute("SELECT model, reasoning_effort FROM ai_group_reviews ORDER BY id DESC LIMIT 1").fetchone()
        self.assertEqual((row["model"], row["reasoning_effort"]), ("deepseek-v4-pro", "low"))
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_group_reviews").fetchone()[0], 2)
        # 当前模式没有启用规则 → no_rules。
        only_rule_id = auto_review.rules_with_progress(self.conn)[0]["id"]
        auto_review.delete_rule(self.conn, only_rule_id)
        res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(res["reason"], "no_rules")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_group_reviews").fetchone()[0], 2)

    def test_workspace_shape_and_gating_states(self):
        offpeak = self._period(False)
        peak = self._period(True)
        with mock.patch.object(pricing, "period_at", return_value=offpeak):
            ws = auto_review.workspace(self.conn, busy=False)
        self.assertEqual(set(ws), {"settings", "status", "rules", "candidates", "guide", "guide_options", "guide_suggestions", "reports"})
        self.assertEqual(set(ws["settings"]), {"enabled", "mode", "offpeak_only", "use_guide", "guide_id"})
        self.assertEqual(set(ws["status"]), {"configured", "model", "effort", "is_peak", "period_label", "next_change_text",
                                             "busy", "state", "blockers"})
        self.assertEqual(ws["settings"], {"enabled": False, "mode": "project", "offpeak_only": True, "use_guide": True, "guide_id": None})
        self.assertEqual(ws["status"]["state"], "disabled")
        self.assertEqual(ws["status"]["blockers"], [])
        self.assertFalse(ws["status"]["configured"])
        self.assertIsNone(ws["status"]["model"])
        self.assertIsNone(ws["status"]["effort"])
        self.assertFalse(ws["status"]["is_peak"])
        self.assertEqual(ws["status"]["period_label"], "空闲时段（半价）")
        self.assertEqual(ws["status"]["next_change_text"], "12月29日 09:00")
        self.assertEqual((ws["rules"], ws["candidates"], ws["guide"], ws["guide_options"], ws["guide_suggestions"], ws["reports"]),
                         ([], [], None, [], [], []))
        # master 关时不报 blockers（即使高峰且 busy）。
        with mock.patch.object(pricing, "period_at", return_value=peak):
            ws = auto_review.workspace(self.conn, busy=True)
        self.assertEqual(ws["status"]["state"], "disabled")
        self.assertTrue(ws["status"]["busy"])
        self.assertTrue(ws["status"]["is_peak"])
        self.assertEqual(ws["status"]["blockers"], [])
        # master 开但无 Key、无规则，且 busy。
        auto_review.save_settings(self.conn, {"enabled": True})
        with mock.patch.object(pricing, "period_at", return_value=offpeak):
            ws = auto_review.workspace(self.conn, busy=True)
        self.assertEqual(ws["status"]["state"], "blocked")
        self.assertEqual([b["code"] for b in ws["status"]["blockers"]], ["no_key", "no_rules", "busy"])
        # 配置 Key 与规则后：waiting → peak → busy → ready。
        self._configured()
        self._add("ws:old", score=80, ended="2026-12-28T09:00:00+08:00")
        auto_review.save_settings(self.conn, {"enabled": False})
        ws = self._rule(every_n=2)
        rule_id = ws["rules"][0]["id"]
        auto_review.save_settings(self.conn, {"enabled": True})
        with mock.patch.object(pricing, "period_at", return_value=offpeak):
            ws = auto_review.workspace(self.conn, busy=False)
        self.assertEqual(ws["status"]["state"], "waiting")
        self.assertEqual(ws["status"]["blockers"], [])
        self.assertTrue(ws["status"]["configured"])
        self.assertEqual((ws["status"]["model"], ws["status"]["effort"]), ("deepseek-flash", "high"))
        self.assertEqual(len(ws["rules"]), 1)
        self.assertTrue(ws["rules"][0]["enabled"])
        self.assertEqual((ws["rules"][0]["pending"], ws["rules"][0]["remaining"]), (0, 2))
        with mock.patch.object(pricing, "period_at", return_value=peak):
            ws = auto_review.workspace(self.conn, busy=False)
        self.assertEqual(ws["status"]["state"], "peak")
        self.assertEqual([b["code"] for b in ws["status"]["blockers"]], ["peak"])
        self.assertEqual(ws["status"]["blockers"][0]["message"],
                         "现在是 DeepSeek 高峰时段，已设为只在空闲时段自动运行；下一次切换：12:00。")
        self.assertEqual(ws["status"]["period_label"], "高峰时段")
        with mock.patch.object(pricing, "period_at", return_value=offpeak):
            ws = auto_review.workspace(self.conn, busy=True)
        self.assertEqual(ws["status"]["state"], "busy")
        self.assertEqual([b["code"] for b in ws["status"]["blockers"]], ["busy"])
        self.assertEqual(ws["status"]["blockers"][0]["message"], "检测到正在录制或游戏在前台，会等离开游戏后再自动复盘。")
        self._add_series("ws:new", 2, base="2026-12-28T11:00:00+08:00")
        with mock.patch.object(pricing, "period_at", return_value=offpeak):
            ws = auto_review.workspace(self.conn, busy=False)
        self.assertEqual(ws["status"]["state"], "ready")
        self.assertEqual((ws["rules"][0]["pending"], ws["rules"][0]["remaining"]), (2, 0))
        # ready 但高峰 → peak；关闭 offpeak_only 后高峰也 ready。
        with mock.patch.object(pricing, "period_at", return_value=peak):
            ws = auto_review.workspace(self.conn, busy=False)
        self.assertEqual(ws["status"]["state"], "peak")
        auto_review.save_settings(self.conn, {"offpeak_only": False})
        with mock.patch.object(pricing, "period_at", return_value=peak):
            ws = auto_review.workspace(self.conn, busy=False)
        self.assertEqual(ws["status"]["state"], "ready")
        self.assertEqual(ws["status"]["blockers"], [])
        self.assertFalse(ws["settings"]["offpeak_only"])
        # 无启用规则 → blocked/no_rules。
        auto_review.delete_rule(self.conn, rule_id)
        with mock.patch.object(pricing, "period_at", return_value=offpeak):
            ws = auto_review.workspace(self.conn, busy=False)
        self.assertEqual(ws["status"]["state"], "blocked")
        self.assertEqual([b["code"] for b in ws["status"]["blockers"]], ["no_rules"])
        self.assertEqual(ws["status"]["blockers"][0]["message"], "当前触发方式还没有启用的规则。")
        # 有规则但模型目录缺失 → blocked/no_catalog。
        self._rule(every_n=2)
        db.set_setting(self.conn, "ai_catalog_v1", "")
        db.set_setting(self.conn, "ai_catalog_at", "")
        self.conn.commit()
        with mock.patch.object(pricing, "period_at", return_value=offpeak):
            ws = auto_review.workspace(self.conn, busy=False)
        self.assertEqual(ws["status"]["state"], "blocked")
        self.assertEqual([b["code"] for b in ws["status"]["blockers"]], ["no_catalog"])
        # 规则被停用也算 no_rules。
        self._configured()
        self._rule(every_n=2, enabled=False)
        with mock.patch.object(pricing, "period_at", return_value=offpeak):
            ws = auto_review.workspace(self.conn, busy=False)
        self.assertEqual(ws["status"]["state"], "blocked")
        self.assertEqual([b["code"] for b in ws["status"]["blockers"]], ["no_rules"])

    def test_guide_suggestions_max_count_exact_match_and_import(self):
        g1 = self._add("gi:g1", self.P_GRID, ended="2026-12-28T09:00:00+08:00")
        self._add("gi:s1", self.P_SMOOTH_LOCAL, ended="2026-12-28T09:01:00+08:00")
        self._add("gi:a1", self.P_GRID, game="aimlabs", ended="2026-12-28T09:02:00+08:00")
        self._add("gi:w1", self.P_WIDE, ended="2026-12-28T09:03:00+08:00")
        self._add("gi:o1", "Other Project", ended="2026-12-28T09:04:00+08:00")
        self._add("gi:p1", self.P_PRESSURE, ended="2026-12-28T09:05:00+08:00")
        self._install_guide()
        grid_pid = self._project_id(self.P_GRID)
        aim_pid = self._project_id(self.P_GRID, "aimlabs")
        smooth_pid = self._project_id(self.P_SMOOTH_LOCAL)
        wide_pid = self._project_id(self.P_WIDE)
        pressure_pid = self._project_id(self.P_PRESSURE)
        guide = auto_review.resolve_guide(self.conn)
        self.assertEqual(guide["id"], self.GUIDE_ID)
        suggestions = auto_review.guide_suggestions(self.conn, guide)
        by_pid = {s["project_id"]: s for s in suggestions}
        self.assertEqual(set(by_pid), {grid_pid, smooth_pid, pressure_pid})
        self.assertNotIn(aim_pid, by_pid)  # 同游戏才匹配
        self.assertNotIn(wide_pid, by_pid)  # weekly 清单不导入
        self.assertEqual(by_pid[grid_pid]["every_n"], 20)  # 20+20 取单步最大，不是 40
        self.assertEqual(by_pid[smooth_pid]["every_n"], 30)
        self.assertEqual(by_pid[pressure_pid]["every_n"], 10)
        self.assertEqual(by_pid[grid_pid]["task_key"], "gridshot")
        self.assertEqual(by_pid[grid_pid]["task_label"], "gridshot · 60 秒")
        self.assertEqual(by_pid[smooth_pid]["project_name"], self.P_SMOOTH_LOCAL)  # NFKC+casefold 匹配到全角本地名
        self.assertEqual(by_pid[smooth_pid]["game"], "kovaaks")
        # 预置规则：grid（停用，待导入后启用并重置）、pressure（启用，保留 watermark）、wide（不在训练法里，保持原样）。
        ws = auto_review.save_rule(self.conn, {"scope": "project", "project_id": grid_pid, "every_n": 5, "enabled": False})
        grid_rule_id = next(r["id"] for r in ws["rules"] if r["project_id"] == grid_pid)
        self.assertEqual(next(r for r in ws["rules"] if r["project_id"] == grid_pid)["watermark_round_id"], g1)
        ws = auto_review.save_rule(self.conn, {"scope": "project", "project_id": pressure_pid, "every_n": 4})
        pressure_rule_id = next(r["id"] for r in ws["rules"] if r["project_id"] == pressure_pid)
        pressure_before = next(r for r in ws["rules"] if r["id"] == pressure_rule_id)
        ws = auto_review.save_rule(self.conn, {"scope": "project", "project_id": wide_pid, "every_n": 7})
        wide_rule_id = next(r["id"] for r in ws["rules"] if r["project_id"] == wide_pid)
        wide_before = next(r for r in ws["rules"] if r["id"] == wide_rule_id)
        g2 = self._add("gi:g2", self.P_GRID, ended="2026-12-28T10:00:00+08:00")
        s2 = self._add("gi:s2", self.P_SMOOTH_LOCAL, ended="2026-12-28T10:03:00+08:00")
        w2 = self._add("gi:w2", self.P_WIDE, ended="2026-12-28T10:06:00+08:00")
        p2 = self._add("gi:p2", self.P_PRESSURE, ended="2026-12-28T10:09:00+08:00")
        self.assertEqual(self.conn.execute("SELECT value FROM settings WHERE key = 'auto_review_enabled'").fetchone()[0], "0")
        data = auto_review.import_guide(self.conn)
        self.assertEqual(len(data["imported"]), 3)
        imported = {x["project_id"]: x for x in data["imported"]}
        self.assertEqual(set(imported), {grid_pid, smooth_pid, pressure_pid})
        self.assertEqual(imported[grid_pid]["rule_id"], grid_rule_id)
        self.assertFalse(imported[grid_pid]["created"])
        self.assertTrue(imported[smooth_pid]["created"])
        self.assertFalse(imported[pressure_pid]["created"])
        self.assertEqual(imported[pressure_pid]["rule_id"], pressure_rule_id)
        self.assertEqual((imported[grid_pid]["every_n"], imported[smooth_pid]["every_n"], imported[pressure_pid]["every_n"]), (20, 30, 10))
        self.assertEqual(imported[grid_pid]["project_name"], self.P_GRID)
        self.assertEqual(imported[smooth_pid]["project_name"], self.P_SMOOTH_LOCAL)
        self.assertEqual(imported[grid_pid]["task_label"], "gridshot · 60 秒")
        self.assertEqual(imported[grid_pid]["game"], "kovaaks")
        # 不自动打开主开关、不改其它设置。
        self.assertFalse(data["settings"]["enabled"])
        self.assertEqual(data["settings"]["mode"], "project")
        self.assertEqual(self.conn.execute("SELECT value FROM settings WHERE key = 'auto_review_enabled'").fetchone()[0], "0")
        rules = {r["id"]: r for r in data["rules"]}
        grid_rule = rules[grid_rule_id]
        self.assertTrue(grid_rule["enabled"])
        self.assertEqual(grid_rule["source"], "guide")
        self.assertEqual(grid_rule["every_n"], 20)
        self.assertEqual(grid_rule["watermark_round_id"], g2)  # 关→开重置到当前项目最大 id
        self.assertEqual((grid_rule["pending"], grid_rule["remaining"]), (0, 20))
        smooth_rule = next(r for r in rules.values() if r["project_id"] == smooth_pid)
        self.assertTrue(smooth_rule["enabled"])
        self.assertEqual(smooth_rule["source"], "guide")
        self.assertEqual(smooth_rule["every_n"], 30)
        self.assertEqual(smooth_rule["watermark_round_id"], s2)  # 新规则基线=当前项目最大 id
        self.assertEqual(smooth_rule["pending"], 0)
        pressure_rule = rules[pressure_rule_id]
        self.assertEqual(pressure_rule["source"], "guide")
        self.assertEqual(pressure_rule["every_n"], 10)
        self.assertEqual(pressure_rule["watermark_round_id"], pressure_before["watermark_round_id"])
        self.assertLess(pressure_rule["watermark_round_id"], p2)  # 启用中的规则保留 watermark
        self.assertEqual(pressure_rule["pending"], 1)
        wide_rule = rules[wide_rule_id]
        self.assertEqual((wide_rule["enabled"], wide_rule["source"], wide_rule["every_n"], wide_rule["watermark_round_id"]),
                         (True, "manual", 7, wide_before["watermark_round_id"]))  # 训练法之外的规则不删除也不改
        self.assertEqual(wide_rule["pending"], 1)
        cands = {c["project_id"]: c for c in data["candidates"]}
        self.assertEqual(cands[grid_pid]["suggested_every_n"], 20)
        self.assertEqual(cands[smooth_pid]["suggested_every_n"], 30)
        self.assertEqual(cands[grid_pid]["task_label"], "gridshot · 60 秒")
        self.assertEqual(cands[wide_pid]["rule_id"], wide_rule_id)
        self.assertEqual(len(data["guide_suggestions"]), 3)
        # 主开关仍关：不触发；开启后重置当前模式规则基线，不补触发导入前/期间的积压。
        res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(res["reason"], "disabled")
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_group_reviews").fetchone()[0], 0)
        self._configured()
        auto_review.save_settings(self.conn, {"enabled": True})
        for r in auto_review.rules_with_progress(self.conn):
            self.assertEqual(r["pending"], 0, r["project_name"])
        res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(res["reason"], "ok")
        self.assertEqual(res["triggered"], [])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_group_reviews").fetchone()[0], 0)

    def test_import_guide_from_all_resets_project_baselines(self):
        self._install_guide()
        g0 = self._add("iga:g0", self.P_GRID, ended="2026-12-28T09:00:00+08:00")
        s0 = self._add("iga:s0", self.P_SMOOTH_LOCAL, ended="2026-12-28T09:01:00+08:00")
        p0 = self._add("iga:p0", self.P_PRESSURE, ended="2026-12-28T09:02:00+08:00")
        w0 = self._add("iga:w0", self.P_WIDE, ended="2026-12-28T09:03:00+08:00")
        grid_pid = self._project_id(self.P_GRID)
        smooth_pid = self._project_id(self.P_SMOOTH_LOCAL)
        pressure_pid = self._project_id(self.P_PRESSURE)
        wide_pid = self._project_id(self.P_WIDE)
        ws = self._rule(self.P_GRID, every_n=2)
        grid_rule_id = ws["rules"][0]["id"]
        ws = self._rule(self.P_WIDE, every_n=3)
        wide_rule_id = next(r["id"] for r in ws["rules"] if r["project_id"] == wide_pid)
        ws = auto_review.save_rule(self.conn, {"scope": "all", "every_n": 5})
        all_rule_id = next(r["id"] for r in ws["rules"] if r["scope"] == "all")
        ws = auto_review.save_settings(self.conn, {"mode": "all"})
        self.assertEqual(self._rule_of(ws, all_rule_id)["watermark_round_id"], w0)
        g1 = self._add("iga:g1", self.P_GRID, ended="2026-12-28T10:00:00+08:00")
        g2 = self._add("iga:g2", self.P_GRID, ended="2026-12-28T10:03:00+08:00")
        s1 = self._add("iga:s1", self.P_SMOOTH_LOCAL, ended="2026-12-28T10:06:00+08:00")
        w1 = self._add("iga:w1", self.P_WIDE, ended="2026-12-28T10:09:00+08:00")
        self.assertEqual(len({g0, s0, p0, w0, g1, g2, s1, w1}), 8)
        data = auto_review.import_guide(self.conn)
        self.assertEqual(data["settings"]["mode"], "project")
        self.assertFalse(data["settings"]["enabled"])
        rules = {r["id"]: r for r in data["rules"]}
        # 从 all 切回 project：先重置全部 project 规则（包括不在训练法里的 wide）。
        self.assertEqual(rules[grid_rule_id]["watermark_round_id"], g2)
        self.assertEqual(rules[grid_rule_id]["pending"], 0)
        self.assertEqual(rules[wide_rule_id]["watermark_round_id"], w1)
        self.assertEqual(rules[wide_rule_id]["pending"], 0)
        self.assertEqual(rules[wide_rule_id]["source"], "manual")
        # all 规则保留但暂停，watermark 不动。
        self.assertEqual(rules[all_rule_id]["watermark_round_id"], w0)
        self.assertEqual(rules[all_rule_id]["pending"], 4)  # g1、g2、s1、w1
        smooth_rule = next(r for r in rules.values() if r["project_id"] == smooth_pid)
        pressure_rule = next(r for r in rules.values() if r["project_id"] == pressure_pid)
        self.assertEqual(smooth_rule["watermark_round_id"], s1)
        self.assertEqual(pressure_rule["watermark_round_id"], p0)
        self.assertEqual(len(data["imported"]), 3)
        # 主开关仍关；开启后也不补触发积压（基线已重置）。
        auto_review.save_settings(self.conn, {"enabled": True})
        res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(res["triggered"], [])
        self.assertEqual(self.conn.execute("SELECT COUNT(*) FROM ai_group_reviews").fetchone()[0], 0)

    def test_import_guide_and_settings_guide_validation(self):
        with self.assertRaises(ai.AIError) as cm:
            auto_review.import_guide(self.conn)
        self.assertEqual((cm.exception.code, cm.exception.status), ("no_guide", 404))
        ws = auto_review.workspace(self.conn, busy=False)
        self.assertIsNone(ws["guide"])
        self.assertEqual((ws["guide_options"], ws["guide_suggestions"]), ([], []))
        self._install_guide(
            id="mismatch-guide",
            tasks=[{"key": "missing", "label": "Not In Local DB", "game": "kovaaks", "aliases": ["Not In Local DB"]}],
            routine=[{"title": "每日练习", "steps": [{"kind": "rounds", "task": "missing", "count": 5}]}],
            weekly=None,
        )
        for gid in (None, "mismatch-guide"):
            with self.assertRaises(ai.AIError) as cm:
                auto_review.import_guide(self.conn, gid)
            self.assertEqual((cm.exception.code, cm.exception.status), ("no_match", 400))
        with self.assertRaises(ai.AIError) as cm:
            auto_review.import_guide(self.conn, "missing-guide")
        self.assertEqual((cm.exception.code, cm.exception.status), ("no_guide", 404))
        self.assertEqual(auto_review.rules_with_progress(self.conn), [])
        self.assertEqual(auto_review.get_settings(self.conn)["mode"], "project")
        ws = auto_review.workspace(self.conn, busy=False)
        self.assertEqual(ws["guide"], {"id": "mismatch-guide", "title": "测试自动复盘训练法", "version": "test-1"})
        self.assertEqual(ws["guide_options"], [{"id": "mismatch-guide", "title": "测试自动复盘训练法", "version": "test-1"}])
        self.assertEqual(ws["guide_suggestions"], [])
        # 指定不存在的训练法 id 会被拒绝；空值=取第一个；resolve_guide 对不存在的 id 回退第一个。
        with self.assertRaises(ai.AIError) as cm:
            auto_review.save_settings(self.conn, {"guide_id": "missing-guide"})
        self.assertEqual((cm.exception.code, cm.exception.status), ("no_guide", 404))
        self.assertIsNone(auto_review.get_settings(self.conn)["guide_id"])
        ws = auto_review.save_settings(self.conn, {"guide_id": "mismatch-guide"})
        self.assertEqual(ws["settings"]["guide_id"], "mismatch-guide")
        self.assertEqual(ws["guide"]["id"], "mismatch-guide")
        ws = auto_review.save_settings(self.conn, {"guide_id": ""})
        self.assertIsNone(ws["settings"]["guide_id"])
        self.assertEqual(ws["guide"]["id"], "mismatch-guide")
        self.assertEqual(auto_review.resolve_guide(self.conn, "nope")["id"], "mismatch-guide")
        self.assertEqual(auto_review.resolve_guide(self.conn, None)["id"], "mismatch-guide")

    def test_check_and_queue_passes_guide_and_respects_use_guide(self):
        self._configured()
        self._install_guide()
        self._add("ag:old", score=80, ended="2026-12-28T09:00:00+08:00")
        auto_review.save_settings(self.conn, {"enabled": True})
        ws = self._rule(every_n=2)
        rule_id = ws["rules"][0]["id"]
        self.assertEqual(ws["guide"]["id"], self.GUIDE_ID)  # guide_id 为空 → 第一个训练法包
        self.assertIsNone(ws["settings"]["guide_id"])
        self.assertNotEqual(ws["guide_options"], [])
        self.assertEqual(len(ws["guide_suggestions"]), 1)  # 只有本地存在的 grid 项目
        a = self._add("ag:a", score=85, ended="2026-12-28T10:00:00+08:00")
        b = self._add("ag:b", score=90, ended="2026-12-28T10:03:00+08:00")
        payload = {
            "summary": "这一批结合训练法看，停稳确认在变好。",
            "findings": [{"kind": "pattern", "title": "确认更稳", "interpretation": "和训练法要求一致。",
                          "evidence": "后段分数更高", "confidence": "low"}],
            "actions": [{"name": "按训练法练", "how": "先看清再移动。", "metric": "命中率"}],
            "data_limits": ["样本少。"],
        }
        fake = {"content": json.dumps(payload, ensure_ascii=False), "finish_reason": "stop",
                "model": "deepseek-flash", "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}
        res = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(len(res["triggered"]), 1)
        review_id = res["triggered"][0]["review_id"]
        row = self.conn.execute("SELECT * FROM ai_group_reviews WHERE id = ?", (review_id,)).fetchone()
        scope = json.loads(row["scope_json"])
        self.assertEqual(scope["guide"], {"id": self.GUIDE_ID, "title": "测试自动复盘训练法", "version": "test-1"})
        self.assertNotIn("guide_type", scope)
        self.assertEqual(row["prompt_version"], group_ai.GROUP_GUIDE_PROMPT_VERSION)
        self.assertEqual(res["triggered"][0]["rule_id"], rule_id)
        self.assertEqual(auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)["triggered"], [])
        with mock.patch.object(ai, "_chat_completion", return_value=fake) as call:
            group_ai.run_group_review(review_id)
        self.assertEqual(call.call_count, 1)
        msgs = call.call_args.args[1]
        system, user = msgs[0]["content"], msgs[1]["content"]
        self.assertIn("结合教练训练法", system)
        self.assertIn("结论先行", system)
        self.assertIn("自动截取", user)
        self.assertIn("同时结合 evidence.training_guide 复盘", user)
        self.assertIn("保持原 JSON 字段", user)
        self.assertIn("测试自动复盘训练法", user)
        self.assertIn("先看清目标，再移动", user)
        self.assertIn(self.GUIDE_ID, user)
        self.assertNotIn(self.KEY, user)
        self.assertNotIn(str(paths.get_data_dir()), user)
        got = group_ai.get_group_review(self.conn, review_id)
        self.assertEqual(got["status"], "done")
        self.assertEqual(got["result"]["summary"], payload["summary"])
        self.assertFalse(got["stale"])
        self.assertEqual(got["used_guide"]["id"], self.GUIDE_ID)
        self.assertEqual(self.conn.execute("SELECT prompt_version FROM ai_group_reviews WHERE id = ?", (review_id,)).fetchone()[0],
                         group_ai.GROUP_GUIDE_PROMPT_VERSION)
        ev = json.loads(self.conn.execute("SELECT evidence_json FROM ai_group_reviews WHERE id = ?", (review_id,)).fetchone()[0])
        self.assertEqual(ev["kind"], "auto")
        self.assertEqual(ev["training_guide"]["id"], self.GUIDE_ID)
        self.assertEqual(ev["auto_rule"]["mode"], "project")
        self.assertEqual(ev["auto_rule"]["rounds_in_batch"], 2)
        self.assertEqual(ev["projects"][0]["summary"]["n"], 2)
        # 关闭“结合训练法”：后续新批次不带 guide、用普通提示词版本。
        auto_review.save_settings(self.conn, {"use_guide": False})
        c = self._add("ag:c", score=92, ended="2026-12-28T11:00:00+08:00")
        d = self._add("ag:d", score=94, ended="2026-12-28T11:03:00+08:00")
        res2 = auto_review.check_and_queue(self.conn, now=self.OFFPEAK, busy=False, start_thread=False)
        self.assertEqual(len(res2["triggered"]), 1)
        review2 = res2["triggered"][0]["review_id"]
        row2 = self.conn.execute("SELECT * FROM ai_group_reviews WHERE id = ?", (review2,)).fetchone()
        self.assertNotIn("guide", json.loads(row2["scope_json"]))
        self.assertEqual(row2["prompt_version"], group_ai.GROUP_PROMPT_VERSION)
        with mock.patch.object(ai, "_chat_completion", return_value=fake) as call2:
            group_ai.run_group_review(review2)
        msgs2 = call2.call_args.args[1]
        self.assertNotIn("结合教练训练法", msgs2[0]["content"])
        self.assertIn("自动截取", msgs2[1]["content"])
        got2 = group_ai.get_group_review(self.conn, review2)
        self.assertEqual(got2["status"], "done")
        self.assertIsNone(got2["used_guide"])
        self.assertFalse(got2["stale"])
        ev2 = json.loads(self.conn.execute("SELECT evidence_json FROM ai_group_reviews WHERE id = ?", (review2,)).fetchone()[0])
        self.assertEqual(ev2["kind"], "auto")
        self.assertNotIn("training_guide", ev2)
        self.assertEqual(len(group_ai.list_group_reviews(self.conn, kind="auto")), 2)
        ws2 = auto_review.workspace(self.conn, busy=False)
        self.assertFalse(ws2["settings"]["use_guide"])
        self.assertEqual([r["id"] for r in ws2["reports"]], [review2, review_id])
        self.assertEqual(group_ai.period_workspace(self.conn)["auto_reports"][0]["id"], review2)
        self.assertEqual(self._rule_of(ws2, rule_id)["watermark_round_id"], d)
        self.assertEqual(len({a, b, c, d}), 4)

    def test_auto_evidence_shape_order_privacy_and_limitations(self):
        self._install_guide()
        a = self._add("ev:a", self.P_GRID, score=100, ended="2026-12-27T12:00:00+08:00", video=True)
        b = self._add("ev:b", self.P_GRID, score=120, ended="2026-12-27T10:00:00+08:00", video=True)
        c = self._add("ev:c", self.P_SMOOTH, score=50, ended="2026-12-26T09:00:00+08:00", video=False)
        grid_pid = self._project_id(self.P_GRID)
        self.conn.execute("UPDATE rounds SET notes = ?, config = ? WHERE id = ?",
                          ("注意先停稳；secret-local-note", json.dumps({"dpi": 1600.0, "resolution": "1920x1080", "input_device": "MOUSE"}), a))
        self.conn.commit()
        meta = {"mode": "project", "every_n": 2, "project_id": grid_pid, "project_name": self.P_GRID,
                "skipped_before": 3, "rule_id": 7}
        ev = group_ai._auto_evidence(self.conn, meta, [a, b], analyze_audio=False)
        self.assertEqual(ev["schema"], group_ai.GROUP_EVIDENCE_VERSION)
        self.assertEqual(ev["kind"], "auto")
        self.assertTrue(ev["generated_at"])
        self.assertEqual(ev["auto_rule"], {"mode": "project", "every_n": 2, "project_id": grid_pid,
                                           "project_name": self.P_GRID, "skipped_before": 3, "rule_id": 7, "rounds_in_batch": 2})
        self.assertIn("自动截取", ev["scope"]["description"])
        self.assertIn("不是随机样本", ev["scope"]["description"])
        # 证据按结束时间排序（id 顺序与时间顺序不同）：b(10:00) 在 a(12:00) 前。
        self.assertEqual([x["round_id"] for x in ev["scope"]["rounds"]], [b, a])
        self.assertEqual([x["round_id"] for x in ev["rounds"]], [b, a])
        self.assertEqual([x["local_date"] for x in ev["scope"]["rounds"]], ["2026-12-27", "2026-12-27"])
        self.assertEqual(ev["batch"], {"n": 2, "active_days": 1, "project_count": 1, "start": "2026-12-27", "end": "2026-12-27"})
        self.assertEqual(len(ev["projects"]), 1)
        proj = ev["projects"][0]
        self.assertEqual((proj["id"], proj["name"], proj["game"], proj["round_ids"]), (grid_pid, self.P_GRID, "kovaaks", [b, a]))
        self.assertEqual(proj["summary"]["n"], 2)
        self.assertEqual(proj["summary"]["active_days"], 1)
        self.assertEqual(proj["summary"]["score"]["median"], 110.0)
        self.assertEqual(proj["summary"]["score"]["max"], 120.0)
        self.assertEqual(proj["summary"]["score"]["min"], 100.0)
        self.assertTrue(proj["summary"]["low_sample"])  # 2 局 < 3
        self.assertEqual(ev["missing_rounds"], [])
        limits = "；".join(ev["limitations"])
        self.assertIn("不是随机样本", limits)
        self.assertIn("不同项目的分数不可比较", limits)
        self.assertIn("没有查看录像画面、准星或鼠标轨迹", limits)
        self.assertIn("逐杀与声音统计仅在有对应 CSV/录像时可用", limits)
        self.assertIn("较早的 3 局未纳入本次复盘", limits)
        self.assertIn("这一批只有 2 局，样本很少", limits)
        self.assertNotIn("这一批跨", limits)
        self.assertNotIn("这一批包含多个项目", limits)
        dumped = json.dumps(ev, ensure_ascii=False)
        self.assertIn("secret-local-note", dumped)  # 用户备注可作背景
        for forbidden in (self.KEY, "video_path", "source_ref", "media/clips", str(paths.get_data_dir()), "sk-"):
            self.assertNotIn(forbidden, dumped)
        # 混有多个项目：projects 按首次出现、batch 含跨天/项目数、限制项提示跨天与多项目、不提示样本少。
        ev2 = group_ai._auto_evidence(self.conn, {"mode": "all", "every_n": 2, "project_id": None,
                                                 "project_name": "全部项目", "skipped_before": 0, "rule_id": None},
                                      [a, b, c], analyze_audio=False)
        self.assertEqual([x["round_id"] for x in ev2["scope"]["rounds"]], [c, b, a])
        self.assertEqual([p["id"] for p in ev2["projects"]], [self._project_id(self.P_SMOOTH), grid_pid])
        self.assertEqual(ev2["batch"], {"n": 3, "active_days": 2, "project_count": 2, "start": "2026-12-26", "end": "2026-12-27"})
        self.assertEqual(ev2["auto_rule"]["mode"], "all")
        self.assertEqual(ev2["auto_rule"]["project_name"], "全部项目")
        self.assertEqual(ev2["auto_rule"]["skipped_before"], 0)
        self.assertEqual(ev2["auto_rule"]["rounds_in_batch"], 3)
        limits2 = "；".join(ev2["limitations"])
        self.assertIn("这一批跨 2 个自然日", limits2)
        self.assertIn("这一批包含多个项目", limits2)
        self.assertNotIn("样本很少", limits2)
        self.assertNotIn("未纳入本次复盘", limits2)
        # 单局证据失败：写 unavailable，列入 missing_rounds，不影响项目统计。
        with mock.patch.object(group_ai, "_compact_profile", side_effect=RuntimeError("boom")):
            ev_fail = group_ai._auto_evidence(self.conn, {"mode": "all", "every_n": 2}, [a, b], analyze_audio=False)
        self.assertEqual(ev_fail["missing_rounds"], [b, a])
        self.assertTrue(all(p.get("unavailable") == "这一局无法整理成证据" for p in ev_fail["rounds"]))
        self.assertEqual(ev_fail["projects"][0]["summary"]["n"], 2)
        # 提示词：普通 auto 与带训练法 auto 分别使用正确的 user instruction；system 仍是结论先行 + 事实边界。
        plain = group_ai._messages(ev2)
        self.assertEqual(len(plain), 2)
        self.assertIn("结论先行", plain[0]["content"])
        self.assertIn("必须遵守的事实边界", plain[0]["content"])
        self.assertNotIn("结合教练训练法", plain[0]["content"])
        self.assertIn("自动截取", plain[1]["content"])
        self.assertIn("绝不比较不同项目的分数", plain[1]["content"])
        self.assertNotIn("training_guide", plain[1]["content"])
        self.assertTrue(plain[1]["content"].startswith(group_ai.GROUP_USER_INSTRUCTIONS["auto"]))
        # 已有多选/周期提示词保持不变。
        self.assertTrue(group_ai.GROUP_USER_INSTRUCTIONS["selected"].startswith("下面是用户在记录列表中主动多选的对局"))
        self.assertTrue(group_ai.GROUP_USER_INSTRUCTIONS["period"].startswith("下面是某个项目已经结束的一个周期"))
        ev_guide = group_ai._auto_evidence(self.conn, {"mode": "all", "every_n": 2}, [a, b, c], analyze_audio=False)
        self.assertNotIn("training_guide", ev_guide)
        self.assertIsNotNone(ai.attach_guide(ev_guide, self.GUIDE_ID))
        guide_msgs = group_ai._messages(ev_guide)
        self.assertIn("结合教练训练法", guide_msgs[0]["content"])
        self.assertIn("结论先行", guide_msgs[0]["content"])
        self.assertIn("同时结合 evidence.training_guide 复盘", guide_msgs[1]["content"])
        self.assertIn("保持原 JSON 字段", guide_msgs[1]["content"])
        self.assertIn("自动截取", guide_msgs[1]["content"])
        self.assertIn("测试自动复盘训练法", guide_msgs[1]["content"])
        self.assertIn("先看清目标，再移动", guide_msgs[1]["content"])
        self.assertTrue(guide_msgs[1]["content"].startswith(group_ai.GROUP_GUIDE_USER_INSTRUCTIONS["auto"]))

    def test_create_auto_review_limits_metadata_and_dedupe(self):
        self._configured()
        ids = self._add_series("ca", 25, self.P_GRID, base="2026-12-28T10:00:00+08:00")
        grid_pid = self._project_id(self.P_GRID)
        # _round_ids 参数化：手动仍 20 局，auto 可 50 局。
        with self.assertRaises(ai.AIError):
            group_ai._round_ids([])
        with self.assertRaises(ai.AIError) as cm:
            group_ai._round_ids(list(range(21)))
        self.assertIn("一次最多对比 20 局", cm.exception.message)
        with self.assertRaises(ai.AIError) as cm:
            group_ai._round_ids(range(21))  # 非列表仍拒绝
        self.assertEqual(cm.exception.code, "bad_rounds")
        self.assertEqual(len(group_ai._round_ids(list(range(50)), max_count=50, too_many_message=group_ai.AUTO_TOO_MANY_MESSAGE)), 50)
        with self.assertRaises(ai.AIError) as cm:
            group_ai._round_ids(list(range(51)), max_count=50, too_many_message=group_ai.AUTO_TOO_MANY_MESSAGE)
        self.assertIn("这一批最多自动复盘 50 局", cm.exception.message)
        self.assertEqual(group_ai.MAX_AUTO_ROUNDS, 50)
        self.assertEqual(group_ai.GROUP_KINDS, ("selected", "period", "coach", "auto"))
        body = {"kind": "auto", "round_ids": ids,
                "auto": {"mode": "project", "every_n": 25, "project_id": grid_pid, "project_name": self.P_GRID,
                         "rule_id": 9, "skipped_before": 0},
                "model": "deepseek-flash", "effort": "high"}
        status, first = group_ai.create_group_review(self.conn, body, start_thread=False)
        self.assertEqual(status, 202)
        self.assertFalse(first["deduplicated"])
        rid = first["review"]["id"]
        self.assertEqual(first["review"]["kind"], "auto")
        self.assertIsNone(first["review"]["used_guide"])
        scope = first["review"]["scope"]
        self.assertEqual(len(scope["rounds"]), 25)  # 允许 >20
        self.assertEqual(scope["auto"], {"mode": "project", "every_n": 25, "project_id": grid_pid,
                                         "project_name": self.P_GRID, "skipped_before": 0, "rule_id": 9})
        self.assertNotIn("guide", scope)
        row = self.conn.execute("SELECT prompt_version, evidence_version, project_id, period_type, period_start, period_end FROM ai_group_reviews WHERE id = ?", (rid,)).fetchone()
        self.assertEqual(row["prompt_version"], group_ai.GROUP_PROMPT_VERSION)
        self.assertEqual(row["evidence_version"], group_ai.GROUP_EVIDENCE_VERSION)
        self.assertEqual((row["project_id"], row["period_type"], row["period_start"], row["period_end"]), (None, None, None, None))
        # 同一批（顺序无关、含重复）在任务进行中去重，不重复创建。
        status2, second = group_ai.create_group_review(self.conn, {**body, "round_ids": list(reversed(ids)) + [ids[0]]}, start_thread=False)
        self.assertEqual(status2, 200)
        self.assertTrue(second["deduplicated"])
        self.assertEqual(second["review"]["id"], rid)
        # 超过 50 局拒绝。
        with self.assertRaises(ai.AIError) as cm:
            group_ai.create_group_review(self.conn, {"kind": "auto", "round_ids": list(range(1, 52)),
                                                     "model": "deepseek-flash", "effort": "high"}, start_thread=False)
        self.assertEqual(cm.exception.code, "too_many_rounds")
        self.assertIn("这一批最多自动复盘 50 局", cm.exception.message)
        # auto 元数据清洗：非法 mode/every_n/project_id/project_name/skipped_before/rule_id。
        status3, third = group_ai.create_group_review(self.conn, {
            "kind": "auto", "round_ids": ids[:3],
            "auto": {"mode": "weird", "every_n": 99, "project_id": "bad", "project_name": "x" * 200,
                     "skipped_before": -5, "rule_id": "nope"},
            "model": "deepseek-flash", "effort": "high",
        }, start_thread=False)
        self.assertEqual(status3, 202)
        auto_clean = third["review"]["scope"]["auto"]
        self.assertEqual(auto_clean["mode"], "all")
        self.assertEqual(auto_clean["every_n"], 0)
        self.assertIsNone(auto_clean["project_id"])
        self.assertEqual(len(auto_clean["project_name"]), 120)
        self.assertEqual(auto_clean["skipped_before"], 0)
        self.assertIsNone(auto_clean["rule_id"])
        self.assertEqual(group_ai._clean_auto_meta(None), {"mode": "all", "every_n": 0, "project_id": None,
                                                           "project_name": "", "skipped_before": 0, "rule_id": None})
        # 未给 auto 时使用安全默认值；不要求规则表存在对应行。
        status4, fourth = group_ai.create_group_review(self.conn, {
            "kind": "auto", "round_ids": ids[3:5], "model": "deepseek-flash", "effort": "high",
        }, start_thread=False)
        self.assertEqual(status4, 202)
        self.assertEqual(fourth["review"]["scope"]["auto"], {"mode": "all", "every_n": 0, "project_id": None,
                                                             "project_name": "", "skipped_before": 0, "rule_id": None})
        # 不存在的对局拒绝。
        with self.assertRaises(ai.AIError) as cm:
            group_ai.create_group_review(self.conn, {"kind": "auto", "round_ids": [999999], "model": "deepseek-flash", "effort": "high"}, start_thread=False)
        self.assertEqual(cm.exception.code, "not_found")
        # 恰好 50 局可创建。
        more = self._add_series("cb", 25, self.P_GRID, base="2026-12-28T13:00:00+08:00")
        all_ids = ids + more
        self.assertEqual(len(all_ids), 50)
        status5, fifty = group_ai.create_group_review(self.conn, {
            "kind": "auto", "round_ids": all_ids, "auto": {"mode": "project", "every_n": 50, "project_id": grid_pid,
                                                           "project_name": self.P_GRID},
            "model": "deepseek-flash", "effort": "high",
        }, start_thread=False)
        self.assertEqual(status5, 202)
        self.assertEqual(len(fifty["review"]["scope"]["rounds"]), 50)

    def test_auto_review_guide_scope_stale_bad_json_and_recovery(self):
        self._configured()
        self._install_guide()
        ids = self._add_series("cg", 5, self.P_GRID, base="2026-12-28T10:00:00+08:00")
        grid_pid = self._project_id(self.P_GRID)
        base = {"kind": "auto", "round_ids": [ids[0], ids[1]],
                "auto": {"mode": "project", "every_n": 2, "project_id": grid_pid, "project_name": self.P_GRID, "skipped_before": 0},
                "model": "deepseek-flash", "effort": "high"}
        st1, plain = group_ai.create_group_review(self.conn, base, start_thread=False)
        self.assertEqual(st1, 202)
        plain_id = plain["review"]["id"]
        self.assertNotIn("guide", plain["review"]["scope"])
        self.assertEqual(plain["review"]["used_guide"], None)
        row_plain = self.conn.execute("SELECT prompt_version FROM ai_group_reviews WHERE id = ?", (plain_id,)).fetchone()
        self.assertEqual(row_plain["prompt_version"], group_ai.GROUP_PROMPT_VERSION)
        # 同一批带训练法是独立任务，不互相去重；带训练法 prompt_version 用 GUIDE 版本。
        st2, with_guide = group_ai.create_group_review(self.conn, {**base, "guide_id": self.GUIDE_ID}, start_thread=False)
        self.assertEqual(st2, 202)
        guide_id = with_guide["review"]["id"]
        self.assertNotEqual(guide_id, plain_id)
        self.assertEqual(with_guide["review"]["used_guide"], {"id": self.GUIDE_ID, "title": "测试自动复盘训练法", "version": "test-1"})
        self.assertEqual(with_guide["review"]["scope"]["guide"]["version"], "test-1")
        row_guide = self.conn.execute("SELECT prompt_version, evidence_version FROM ai_group_reviews WHERE id = ?", (guide_id,)).fetchone()
        self.assertEqual((row_guide["prompt_version"], row_guide["evidence_version"]), (group_ai.GROUP_GUIDE_PROMPT_VERSION, group_ai.GROUP_EVIDENCE_VERSION))
        st3, dedup = group_ai.create_group_review(self.conn, {**base, "guide_id": self.GUIDE_ID}, start_thread=False)
        self.assertEqual(st3, 200)
        self.assertTrue(dedup["deduplicated"])
        self.assertEqual(dedup["review"]["id"], guide_id)
        payload = {
            "summary": "这一批结合训练法看，整体更稳。",
            "findings": [{"kind": "pattern", "title": "确认更稳", "interpretation": "和训练法一致。",
                          "evidence": "后段分数更高", "confidence": "low"}],
            "actions": [{"name": "按训练法练", "how": "先看清再移动。", "metric": "命中率"}],
            "data_limits": ["样本少。"],
        }
        fake = {"content": json.dumps(payload, ensure_ascii=False), "finish_reason": "stop",
                "model": "deepseek-flash", "usage": {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}}
        with mock.patch.object(ai, "_chat_completion", return_value=fake) as call:
            group_ai.run_group_review(guide_id)
        self.assertEqual(call.call_count, 1)
        msgs = call.call_args.args[1]
        self.assertIn("结合教练训练法", msgs[0]["content"])
        self.assertIn("同时结合 evidence.training_guide 复盘", msgs[1]["content"])
        got = group_ai.get_group_review(self.conn, guide_id)
        self.assertEqual(got["status"], "done")
        self.assertEqual(got["result"]["summary"], payload["summary"])
        self.assertFalse(got["stale"])
        self.assertEqual(got["used_guide"]["id"], self.GUIDE_ID)
        ev = json.loads(self.conn.execute("SELECT evidence_json FROM ai_group_reviews WHERE id = ?", (guide_id,)).fetchone()[0])
        self.assertEqual(ev["kind"], "auto")
        self.assertEqual(ev["training_guide"]["id"], self.GUIDE_ID)
        self.assertEqual(ev["auto_rule"]["mode"], "project")
        self.assertEqual(ev["auto_rule"]["project_name"], self.P_GRID)
        self.assertEqual(ev["batch"]["n"], 2)
        self.assertIn("不是随机样本", json.dumps(ev, ensure_ascii=False))
        # 改分后 stale；改回后恢复。
        self.conn.execute("UPDATE rounds SET score = score + 1, updated_at = '2026-12-28T01:00:00Z' WHERE id = ?", (ids[0],))
        self.conn.commit()
        stale = group_ai.get_group_review(self.conn, guide_id)
        self.assertTrue(stale["stale"])
        self.assertIn("训练法包或来源对局数据在报告后发生变化", "；".join(stale["stale_reasons"]))
        self.conn.execute("UPDATE rounds SET score = 100, updated_at = '2026-12-28T01:01:00Z' WHERE id = ?", (ids[0],))
        self.conn.commit()
        self.assertFalse(group_ai.get_group_review(self.conn, guide_id)["stale"])
        # 训练法包改动后旧报告只标 stale，不自动重调。
        self._install_guide(version="test-2")
        stale_guide = group_ai.get_group_review(self.conn, guide_id)
        self.assertTrue(stale_guide["stale"])
        self.assertIn("训练法包或来源对局数据在报告后发生变化", "；".join(stale_guide["stale_reasons"]))
        self._install_guide(version="test-1")
        self.assertFalse(group_ai.get_group_review(self.conn, guide_id)["stale"])
        # 提示词版本升级后旧报告只标 stale；恢复后不 stale。
        self.conn.execute("UPDATE ai_group_reviews SET prompt_version = ? WHERE id = ?", (group_ai.GROUP_GUIDE_PROMPT_VERSION - 1, guide_id))
        self.conn.commit()
        old_prompt = group_ai.get_group_review(self.conn, guide_id)
        self.assertTrue(old_prompt["stale"])
        self.assertIn("旧版对比提示词", "；".join(old_prompt["stale_reasons"]))
        self.conn.execute("UPDATE ai_group_reviews SET prompt_version = ? WHERE id = ?", (group_ai.GROUP_GUIDE_PROMPT_VERSION, guide_id))
        self.conn.commit()
        self.assertFalse(group_ai.get_group_review(self.conn, guide_id)["stale"])
        # 非法 JSON：done 但 result=None，保留原文与用量。
        st4, bad_job = group_ai.create_group_review(self.conn, {**base, "round_ids": [ids[2], ids[3]]}, start_thread=False)
        self.assertEqual(st4, 202)
        bad_id = bad_job["review"]["id"]
        with mock.patch.object(ai, "_chat_completion", return_value={**fake, "content": "not json"}):
            group_ai.run_group_review(bad_id)
        bad = group_ai.get_group_review(self.conn, bad_id)
        self.assertEqual(bad["status"], "done")
        self.assertIsNone(bad["result"])
        self.assertEqual(bad["raw_text"], "not json")
        self.assertEqual(bad["usage"]["total_tokens"], 120)
        self.assertFalse(bad["stale"])
        # 列表包含 auto；period_workspace 新增 auto_reports 且保留原字段。
        auto_rows = group_ai.list_group_reviews(self.conn, kind="auto", limit=10)
        self.assertEqual({r["id"] for r in auto_rows}, {plain_id, guide_id, bad_id})
        pw = group_ai.period_workspace(self.conn)
        self.assertTrue({"subscriptions", "due", "reports", "selected_reports", "auto_reports"} <= set(pw))
        self.assertEqual({r["id"] for r in pw["auto_reports"]}, {plain_id, guide_id, bad_id})
        # 重启恢复：queued/running 的 auto 任务标失败，已完成项不动。
        st5, queued = group_ai.create_group_review(self.conn, {**base, "round_ids": [ids[4]]}, start_thread=False)
        self.assertEqual(st5, 202)
        queued_id = queued["review"]["id"]
        self.assertEqual(group_ai.recover_interrupted_group(), 2)  # plain 仍 queued + 新 queued
        self.assertEqual(group_ai.get_group_review(self.conn, queued_id)["status"], "failed")
        self.assertEqual(group_ai.get_group_review(self.conn, queued_id)["error_code"], "interrupted")
        self.assertEqual(group_ai.get_group_review(self.conn, plain_id)["status"], "failed")
        self.assertEqual(group_ai.get_group_review(self.conn, guide_id)["status"], "done")
        self.assertEqual(group_ai.get_group_review(self.conn, bad_id)["status"], "done")


class LatestReportTests(AutoReviewFixtureMixin, TempDataCase):
    """GET /api/ai/latest-report 的跨表汇总：最近已完成有摘要报告 + 最近进行中任务。"""

    ITEM_KEYS = {"kind", "id", "round_id", "status", "summary", "created_at", "finished_at", "model",
                 "reasoning_effort", "stale", "stale_reasons", "project_name", "round_count", "mode", "used_guide"}

    def _round(self, uid, project="Gridshot", ended="2026-12-23T10:00:00+08:00", score=100.0, **kw):
        return self.add_round(uid, project=project, score=score, ended=ended, video=False, **kw)

    def _seed_week(self):
        r1 = self._round("lr:r1", ended="2026-12-23T10:00:00+08:00", score=100)
        r2 = self._round("lr:r2", ended="2026-12-23T11:00:00+08:00", score=120)
        r3 = self._round("lr:r3", project="Other Project", ended="2026-12-24T10:00:00+08:00", score=200)
        r4 = self._round("lr:r4", ended="2026-12-22T10:00:00+08:00", score=90)
        r5 = self._round("lr:r5", ended="2026-12-23T12:00:00+08:00", score=None)
        r6 = self._round("lr:r6", ended="2026-12-28T10:00:00+08:00", score=130)
        return {"r1": r1, "r2": r2, "r3": r3, "r4": r4, "r5": r5, "r6": r6}

    def _insert_single_done(self, round_id, summary, created_at, finished_at=None, *, guide_id=None,
                            model="deepseek-flash", effort="high"):
        ev = ai.build_evidence(self.conn, round_id, analyze_audio=False, guide_id=guide_id)
        updated = self.conn.execute("SELECT updated_at FROM rounds WHERE id = ?", (round_id,)).fetchone()["updated_at"]
        prompt_version = ai.GUIDE_PROMPT_VERSION if guide_id else ai.PROMPT_VERSION
        result_json = json.dumps({"summary": summary, "strengths": [], "issues": [], "drills": [], "data_limits": []}, ensure_ascii=False) if summary is not None else None
        cur = self.conn.execute(
            """INSERT INTO ai_reviews(round_id, provider, model, reasoning_effort, status, prompt_version, round_updated_at,
                                      evidence_hash, evidence_json, result_json, raw_text, created_at, finished_at)
               VALUES(?, 'deepseek', ?, ?, 'done', ?, ?, ?, ?, ?, 'raw', ?, ?)""",
            (round_id, model, effort, prompt_version, updated, ai.evidence_hash(ev), ai.evidence_json(ev),
             result_json, created_at, finished_at),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def _insert_single_active(self, round_id, status, created_at):
        cur = self.conn.execute(
            """INSERT INTO ai_reviews(round_id, provider, model, reasoning_effort, status, prompt_version,
                                      round_updated_at, evidence_hash, evidence_json, created_at, started_at)
               VALUES(?, 'deepseek', 'deepseek-flash', 'high', ?, ?, NULL, '', '{}', ?, ?)""",
            (round_id, status, ai.PROMPT_VERSION, created_at, created_at),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def _insert_group(self, kind, scope, summary, created_at, finished_at=None, *, status="done",
                      prompt_version=None, evidence_version=None, model="deepseek-flash", effort="high"):
        has_guide = isinstance(scope.get("guide"), dict) if isinstance(scope, dict) else False
        if prompt_version is None:
            if kind == "coach":
                prompt_version = coach.PROMPT_VERSION
            elif has_guide:
                prompt_version = group_ai.GROUP_GUIDE_PROMPT_VERSION
            else:
                prompt_version = group_ai.GROUP_PROMPT_VERSION
        if evidence_version is None:
            evidence_version = coach.EVIDENCE_VERSION if kind == "coach" else group_ai.GROUP_EVIDENCE_VERSION
        result_json = json.dumps({"summary": summary, "findings": [], "actions": [], "data_limits": []}, ensure_ascii=False) if summary is not None else None
        cur = self.conn.execute(
            """INSERT INTO ai_group_reviews(kind, provider, model, reasoning_effort, status, prompt_version,
                                            evidence_version, scope_key, scope_json, data_fingerprint, evidence_json,
                                            result_json, raw_text, created_at, finished_at)
               VALUES(?, 'deepseek', ?, ?, ?, ?, ?, NULL, ?, '', '', ?, 'raw', ?, ?)""",
            (kind, model, effort, status, prompt_version, evidence_version,
             json.dumps(scope, ensure_ascii=False), result_json, created_at, finished_at),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def test_empty_database_returns_none_and_service_shape(self):
        self.assertEqual(group_ai.latest_report(self.conn), {"latest": None, "active": None})
        status, payload = service.api_ai_latest_report(self.conn)
        self.assertEqual(status, 200)
        self.assertEqual(payload, {"ok": True, "latest": None, "active": None})

    def test_latest_prefers_newest_done_with_summary_and_coalesce_order(self):
        r1 = self._round("lo:r1", ended="2026-12-23T10:00:00+08:00", score=100)
        r2 = self._round("lo:r2", ended="2026-12-23T11:00:00+08:00", score=120)
        r3 = self._round("lo:r3", project="Other Project", ended="2026-12-24T10:00:00+08:00", score=200)
        scope2 = {"rounds": [{"round_id": r1, "project_name": "Gridshot"}, {"round_id": r2, "project_name": "Gridshot"}]}
        grid_pid = self._project_id("Gridshot", "aimlabs")
        period_scope = {"period": {"project_id": grid_pid, "project_name": "Gridshot", "period_type": "day",
                                   "period_start": "2026-12-23", "period_end": "2026-12-23"}}
        coach_scope = {"coach": {"guide_id": self.GUIDE_ID, "guide_title": "测试自动复盘训练法", "guide_version": "test-1",
                                 "days": 7, "range_start": "2026-12-21", "range_end": "2026-12-27"}}
        single1 = self._insert_single_done(r1, "单局-较早", "2026-12-27T08:00:00+00:00", "2026-12-27T09:00:00+00:00")
        selected1 = self._insert_group("selected", scope2, "对比-最新", "2026-12-27T08:30:00+00:00", "2026-12-27T12:00:00+00:00")
        # 以下 done 报告更新的完成时间，但摘要为空/空白 → 忽略。
        self._insert_group("period", period_scope, "", "2026-12-27T12:10:00+00:00", "2026-12-27T13:00:00+00:00")
        self._insert_group("auto", {**scope2, "auto": {"mode": "all", "project_name": "全部项目"}}, None,
                           "2026-12-27T13:10:00+00:00", "2026-12-27T14:00:00+00:00")
        # failed 报告即使有摘要且更新，也不算。
        self._insert_group("coach", coach_scope, "失败报告", "2026-12-27T14:10:00+00:00", "2026-12-27T15:00:00+00:00", status="failed")
        # 完成时间早于 selected1，但创建时间更晚：排序按 COALESCE(finished_at, created_at)。
        self._insert_group("selected", scope2, "对比-创建晚但完成早", "2026-12-27T20:00:00+00:00", "2026-12-27T09:30:00+00:00")
        latest = group_ai.latest_report(self.conn)["latest"]
        self.assertEqual((latest["kind"], latest["id"], latest["summary"]), ("selected", selected1, "对比-最新"))
        # 无 finished_at 的 done 使用 created_at；12:30 晚于 12:00 → 成为最新。
        single2 = self._insert_single_done(r2, "单局-以创建时间胜出", "2026-12-27T12:30:00+00:00", None)
        latest = group_ai.latest_report(self.conn)["latest"]
        self.assertEqual((latest["kind"], latest["id"]), ("single", single2))
        self.assertIsNone(latest["finished_at"])
        self.assertEqual(latest["created_at"], "2026-12-27T12:30:00+00:00")
        # 跨表同一时间再按 id 降序：对比报告 id 更大 → 胜出。
        tie = self._insert_group("selected", scope2, "对比-同时间胜出", "2026-12-27T12:30:00+00:00", "2026-12-27T12:30:00+00:00")
        self.assertGreater(tie, single2)
        latest = group_ai.latest_report(self.conn)["latest"]
        self.assertEqual((latest["kind"], latest["id"], latest["summary"]), ("selected", tie, "对比-同时间胜出"))
        # 纯空白摘要仍被忽略。
        self._insert_group("auto", {**scope2, "auto": {"mode": "project", "project_name": "Gridshot"}}, "   ",
                           "2026-12-27T16:00:00+00:00", "2026-12-27T16:00:00+00:00")
        latest = group_ai.latest_report(self.conn)["latest"]
        self.assertEqual((latest["kind"], latest["id"], latest["summary"]), ("selected", tie, "对比-同时间胜出"))
        self.assertEqual((latest["project_name"], latest["round_count"]), ("Gridshot", 2))
        self.assertNotEqual(latest["id"], single1)
        self.assertNotEqual(latest["id"], r3)

    def test_metadata_for_each_kind_round_count_and_guide(self):
        ids = self._seed_week()
        r1, r2, r3 = ids["r1"], ids["r2"], ids["r3"]
        grid_pid = self._project_id("Gridshot", "aimlabs")
        self._install_guide()
        # 1. 单局（带训练法）
        single_guide = self._insert_single_done(r1, "单局带训练法", "2026-12-27T01:00:00+00:00",
                                                 "2026-12-27T01:00:05+00:00", guide_id=self.GUIDE_ID)
        data = group_ai.latest_report(self.conn)
        self.assertIsNone(data["active"])
        item = data["latest"]
        self.assertEqual(set(item), self.ITEM_KEYS)
        self.assertEqual((item["kind"], item["id"], item["round_id"], item["status"], item["summary"]),
                         ("single", single_guide, r1, "done", "单局带训练法"))
        self.assertEqual((item["created_at"], item["finished_at"], item["model"], item["reasoning_effort"]),
                         ("2026-12-27T01:00:00+00:00", "2026-12-27T01:00:05+00:00", "deepseek-flash", "high"))
        self.assertFalse(item["stale"])
        self.assertEqual(item["stale_reasons"], [])
        self.assertEqual((item["project_name"], item["round_count"], item["mode"]), ("Gridshot", 1, None))
        self.assertEqual(item["used_guide"], {"id": self.GUIDE_ID, "title": "测试自动复盘训练法", "version": "test-1"})
        # 2. 单局（不带训练法，较新）
        single_plain = self._insert_single_done(r2, "单局无训练法", "2026-12-27T02:00:00+00:00", "2026-12-27T02:00:05+00:00")
        item = group_ai.latest_report(self.conn)["latest"]
        self.assertEqual((item["kind"], item["id"], item["round_id"], item["project_name"], item["round_count"],
                          item["mode"], item["used_guide"], item["stale"]),
                         ("single", single_plain, r2, "Gridshot", 1, None, None, False))
        # 3. selected：去重项目名用「、」连接
        selected = self._insert_group("selected", {"rounds": [
            {"round_id": r1, "project_name": "Gridshot"},
            {"round_id": r2, "project_name": "Gridshot"},
            {"round_id": r3, "project_name": "Other Project"},
        ]}, "对比结论", "2026-12-27T03:00:00+00:00", "2026-12-27T03:00:05+00:00")
        item = group_ai.latest_report(self.conn)["latest"]
        self.assertEqual((item["kind"], item["id"], item["round_id"], item["project_name"], item["round_count"],
                          item["mode"], item["used_guide"], item["stale"]),
                         ("selected", selected, None, "Gridshot、Other Project", 3, None, None, False))
        # 4. auto project 模式 + 训练法
        auto_scope = {
            "rounds": [{"round_id": r1, "project_name": "Gridshot"}, {"round_id": r2, "project_name": "Gridshot"}],
            "auto": {"mode": "project", "every_n": 2, "project_id": grid_pid, "project_name": "Gridshot",
                     "rule_id": 1, "skipped_before": 0},
            "guide": {"id": self.GUIDE_ID, "title": "测试自动复盘训练法", "version": "test-1"},
        }
        auto_project = self._insert_group("auto", auto_scope, "自动项目结论", "2026-12-27T04:00:00+00:00", "2026-12-27T04:00:05+00:00")
        item = group_ai.latest_report(self.conn)["latest"]
        self.assertEqual((item["kind"], item["id"], item["project_name"], item["round_count"], item["mode"], item["stale"]),
                         ("auto", auto_project, "Gridshot", 2, "project", False))
        self.assertEqual(item["used_guide"], {"id": self.GUIDE_ID, "title": "测试自动复盘训练法", "version": "test-1"})
        # 5. auto all 模式
        auto_all = self._insert_group("auto", {
            "rounds": [{"round_id": r1, "project_name": "Gridshot"}, {"round_id": r2, "project_name": "Gridshot"},
                       {"round_id": r3, "project_name": "Other Project"}],
            "auto": {"mode": "all", "every_n": 3, "project_id": None, "project_name": "全部项目", "rule_id": 2, "skipped_before": 0},
        }, "自动全部结论", "2026-12-27T05:00:00+00:00", "2026-12-27T05:00:05+00:00")
        item = group_ai.latest_report(self.conn)["latest"]
        self.assertEqual((item["kind"], item["id"], item["project_name"], item["round_count"], item["mode"],
                          item["used_guide"], item["stale"]),
                         ("auto", auto_all, "全部项目", 3, "all", None, False))
        # 6. period：scope.period.project_name + 周期内已确认对局数（r1、r2、r4=3；r5 不完整、r6 在下周、r3 属别的项目）
        period = self._insert_group("period", {"period": {
            "project_id": grid_pid, "project_name": "Gridshot", "game": "aimlabs", "period_type": "week",
            "period_start": "2026-12-21", "period_end": "2026-12-27",
        }}, "周期结论", "2026-12-27T06:00:00+00:00", "2026-12-27T06:00:05+00:00")
        item = group_ai.latest_report(self.conn)["latest"]
        self.assertEqual((item["kind"], item["id"], item["round_id"], item["project_name"], item["round_count"],
                          item["mode"], item["used_guide"], item["stale"]),
                         ("period", period, None, "Gridshot", 3, None, None, False))
        # 7. coach：训练法标题，round_count=null
        coach_row = self._insert_group("coach", {"coach": {
            "guide_id": self.GUIDE_ID, "guide_title": "测试自动复盘训练法", "guide_version": "test-1", "days": 7,
            "range_start": "2026-12-21", "range_end": "2026-12-27",
        }}, "教练结论", "2026-12-27T07:00:00+00:00", "2026-12-27T07:00:05+00:00")
        item = group_ai.latest_report(self.conn)["latest"]
        self.assertEqual((item["kind"], item["id"], item["round_id"], item["project_name"], item["round_count"],
                          item["mode"], item["used_guide"], item["stale"]),
                         ("coach", coach_row, None, "测试自动复盘训练法", None, None, None, False))

    def test_single_stale_and_group_stale_surface_in_latest(self):
        r1 = self._round("ls:r1", ended="2026-12-23T10:00:00+08:00", score=100)
        r2 = self._round("ls:r2", ended="2026-12-23T11:00:00+08:00", score=120)
        single = self._insert_single_done(r1, "单局结论", "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:05+00:00")
        item = group_ai.latest_report(self.conn)["latest"]
        self.assertEqual((item["kind"], item["id"], item["stale"], item["stale_reasons"]), ("single", single, False, []))
        # 单局 stale 沿用 ai._review_dict 口径：改分/备注后 round.updated_at 变化。
        self.conn.execute("UPDATE rounds SET score = 111, updated_at = '2026-01-02T00:00:00+00:00' WHERE id = ?", (r1,))
        self.conn.commit()
        item = group_ai.latest_report(self.conn)["latest"]
        self.assertEqual((item["kind"], item["id"]), ("single", single))
        self.assertTrue(item["stale"])
        self.assertIn("这一局的数据或备注在复盘后有改动", "；".join(item["stale_reasons"]))
        self.conn.execute("UPDATE ai_reviews SET prompt_version = ? WHERE id = ?", (ai.PROMPT_VERSION - 1, single))
        self.conn.commit()
        item = group_ai.latest_report(self.conn)["latest"]
        self.assertIn("旧版提示词", "；".join(item["stale_reasons"]))
        self.conn.execute("UPDATE ai_reviews SET prompt_version = ? WHERE id = ?", (ai.PROMPT_VERSION, single))
        self.conn.commit()
        item = group_ai.latest_report(self.conn)["latest"]
        self.assertEqual(item["stale_reasons"], ["这一局的数据或备注在复盘后有改动"])
        # 较新的 selected 对比（真实建任务 + mock 生成）成为最新；改来源对局后 stale 仍返回。
        self._configured()
        status, created = group_ai.create_group_review(self.conn, {
            "kind": "selected", "round_ids": [r1, r2], "model": "deepseek-flash", "effort": "high",
        }, start_thread=False)
        self.assertEqual(status, 202)
        group_id = created["review"]["id"]
        fake = {"content": json.dumps({"summary": "对比结论", "findings": [], "actions": [], "data_limits": []}, ensure_ascii=False),
                "finish_reason": "stop", "model": "deepseek-flash", "usage": {}}
        with mock.patch.object(ai, "_chat_completion", return_value=fake):
            group_ai.run_group_review(group_id)
        item = group_ai.latest_report(self.conn)["latest"]
        self.assertEqual((item["kind"], item["id"], item["summary"], item["stale"]), ("selected", group_id, "对比结论", False))
        self.conn.execute("UPDATE rounds SET score = 121, updated_at = '2026-01-03T00:00:00+00:00' WHERE id = ?", (r2,))
        self.conn.commit()
        item = group_ai.latest_report(self.conn)["latest"]
        self.assertEqual((item["kind"], item["id"]), ("selected", group_id))
        self.assertTrue(item["stale"])
        self.assertIn("生成后来源对局或数据发生改动", "；".join(item["stale_reasons"]))

    def test_active_selection_fields_and_fallback(self):
        r1 = self._round("la:r1", ended="2026-12-23T10:00:00+08:00", score=100)
        r2 = self._round("la:r2", ended="2026-12-23T11:00:00+08:00", score=120)
        r3 = self._round("la:r3", project="Other Project", ended="2026-12-24T10:00:00+08:00", score=200)
        grid_pid = self._project_id("Gridshot", "aimlabs")
        single_id = self._insert_single_active(r1, "queued", "2026-12-28T01:00:00+00:00")
        period_id = self._insert_group("period", {"period": {
            "project_id": grid_pid, "project_name": "Gridshot", "period_type": "week",
            "period_start": "2026-12-21", "period_end": "2026-12-27",
        }}, None, "2026-12-28T01:30:00+00:00", status="queued")
        auto_id = self._insert_group("auto", {
            "rounds": [{"round_id": r1, "project_name": "Gridshot"}, {"round_id": r2, "project_name": "Gridshot"}],
            "auto": {"mode": "project", "every_n": 2, "project_id": grid_pid, "project_name": "Gridshot",
                     "rule_id": 1, "skipped_before": 0},
        }, None, "2026-12-28T02:00:00+00:00", status="running")
        coach_id = self._insert_group("coach", {"coach": {
            "guide_id": self.GUIDE_ID, "guide_title": "测试自动复盘训练法", "guide_version": "test-1", "days": 7,
            "range_start": "2026-12-21", "range_end": "2026-12-27",
        }}, None, "2026-12-28T02:30:00+00:00", status="preparing")
        selected_id = self._insert_group("selected", {"rounds": [
            {"round_id": r1, "project_name": "Gridshot"},
            {"round_id": r2, "project_name": "Gridshot"},
            {"round_id": r3, "project_name": "Other Project"},
        ]}, None, "2026-12-28T03:00:00+00:00", status="queued")
        data = group_ai.latest_report(self.conn)
        self.assertIsNone(data["latest"])
        active = data["active"]
        self.assertEqual(set(active), self.ITEM_KEYS)
        self.assertEqual((active["kind"], active["id"], active["round_id"], active["status"], active["summary"],
                          active["stale"], active["stale_reasons"], active["project_name"], active["round_count"],
                          active["mode"], active["used_guide"]),
                         ("selected", selected_id, None, "queued", None, False, [], "Gridshot、Other Project", 3, None, None))
        self.assertEqual((active["model"], active["reasoning_effort"], active["created_at"], active["finished_at"]),
                         ("deepseek-flash", "high", "2026-12-28T03:00:00+00:00", None))
        # 最新一项 done 但无摘要 → 不算 latest；active 回退到 coach(preparing)。
        self.conn.execute("UPDATE ai_group_reviews SET status = 'done', finished_at = '2026-12-28T03:01:00+00:00' WHERE id = ?", (selected_id,))
        self.conn.commit()
        data = group_ai.latest_report(self.conn)
        self.assertIsNone(data["latest"])
        active = data["active"]
        self.assertEqual((active["kind"], active["id"], active["status"], active["project_name"], active["round_count"], active["mode"]),
                         ("coach", coach_id, "preparing", "测试自动复盘训练法", None, None))
        # coach 失败 → auto(running)。
        self.conn.execute("UPDATE ai_group_reviews SET status = 'failed', finished_at = '2026-12-28T03:02:00+00:00' WHERE id = ?", (coach_id,))
        self.conn.commit()
        active = group_ai.latest_report(self.conn)["active"]
        self.assertEqual((active["kind"], active["id"], active["status"], active["project_name"], active["round_count"], active["mode"]),
                         ("auto", auto_id, "running", "Gridshot", 2, "project"))
        # auto 完成但无摘要 → active 回退到 period(queued)，latest 仍 None。
        self.conn.execute("UPDATE ai_group_reviews SET status = 'done', finished_at = '2026-12-28T03:03:00+00:00' WHERE id = ?", (auto_id,))
        self.conn.commit()
        data = group_ai.latest_report(self.conn)
        self.assertIsNone(data["latest"])
        active = data["active"]
        self.assertEqual((active["kind"], active["id"], active["status"], active["project_name"], active["round_count"], active["mode"]),
                         ("period", period_id, "queued", "Gridshot", 2, None))
        # period 完成且有摘要 → latest=period；active 回退到 single(queued)。
        self.conn.execute("UPDATE ai_group_reviews SET status = 'done', result_json = ?, finished_at = '2026-12-28T03:05:00+00:00' WHERE id = ?",
                          (json.dumps({"summary": "周期已完成"}, ensure_ascii=False), period_id))
        self.conn.commit()
        data = group_ai.latest_report(self.conn)
        self.assertEqual((data["latest"]["kind"], data["latest"]["id"], data["latest"]["summary"], data["latest"]["stale"]),
                         ("period", period_id, "周期已完成", False))
        active = data["active"]
        self.assertEqual((active["kind"], active["id"], active["round_id"], active["status"], active["summary"],
                          active["stale"], active["project_name"], active["round_count"], active["mode"], active["used_guide"]),
                         ("single", single_id, r1, "queued", None, False, "Gridshot", 1, None, None))
        # single 完成 → active=None；latest=single（finished_at 更新）。
        self.conn.execute("UPDATE ai_reviews SET status = 'done', result_json = ?, finished_at = '2026-12-28T03:10:00+00:00' WHERE id = ?",
                          (json.dumps({"summary": "单局已完成"}, ensure_ascii=False), single_id))
        self.conn.commit()
        data = group_ai.latest_report(self.conn)
        self.assertIsNone(data["active"])
        self.assertEqual((data["latest"]["kind"], data["latest"]["id"], data["latest"]["summary"], data["latest"]["stale"]),
                         ("single", single_id, "单局已完成", False))
        self.assertEqual(data["latest"]["finished_at"], "2026-12-28T03:10:00+00:00")


class AutoReviewServiceTests(AutoReviewFixtureMixin, TempDataCase):
    """服务层接口：自动复盘 workspace/settings/rules/import/delete 与最新报告。"""

    def test_service_workspace_settings_rules_import_delete_and_errors(self):
        with mock.patch.object(service, "_auto_review_busy", return_value=False):
            status, ws = service.api_ai_auto_workspace(self.conn)
            self.assertEqual(status, 200)
            self.assertTrue(ws["ok"])
            self.assertFalse(ws["status"]["busy"])
            self.assertEqual(ws["status"]["state"], "disabled")
            status, ws = service.api_ai_auto_settings(self.conn, {"enabled": True})
            self.assertEqual(status, 200)
            self.assertTrue(ws["settings"]["enabled"])
            self.assertTrue(ws["ok"])
            status, err = service.api_ai_auto_settings(self.conn, {"mode": "weird"})
            self.assertEqual(status, 400)
            self.assertFalse(err["ok"])
            self.assertIn("触发方式", err["error"])
            self.assertEqual(auto_review.get_settings(self.conn)["mode"], "project")
            status, err = service.api_ai_auto_settings(self.conn, {"guide_id": "missing-guide"})
            self.assertEqual(status, 404)
            self.assertEqual(err, {"ok": False, "error": "没有找到这个本机训练法包"})
            status, err = service.api_ai_auto_settings(self.conn, "not-a-dict")
            self.assertEqual(status, 400)
            self.assertFalse(err["ok"])
            self.add_round("svc:r1", game="kovaaks", project=self.P_GRID, score=100, ended="2026-12-28T10:00:00+08:00", video=False)
            pid = self._project_id(self.P_GRID)
            status, data = service.api_ai_auto_rule_save(self.conn, {"scope": "project", "project_id": pid, "every_n": 3})
            self.assertEqual(status, 200)
            self.assertEqual(len(data["rules"]), 1)
            self.assertTrue(data["rules"][0]["enabled"])
            rule_id = data["rules"][0]["id"]
            self.assertEqual((data["rules"][0]["pending"], data["rules"][0]["remaining"]), (0, 3))
            status, err = service.api_ai_auto_rule_save(self.conn, {"scope": "project", "project_id": pid, "every_n": 51})
            self.assertEqual(status, 400)
            self.assertFalse(err["ok"])
            status, err = service.api_ai_auto_rule_save(self.conn, {"scope": "project", "project_id": 99999, "every_n": 3})
            self.assertEqual(status, 400)
            # 关闭主开关后导入：导入不改主开关。
            status, data = service.api_ai_auto_settings(self.conn, {"enabled": False})
            self.assertEqual(status, 200)
            self.assertFalse(data["settings"]["enabled"])
            self._install_guide()
            status, data = service.api_ai_auto_import_guide(self.conn, {})
            self.assertEqual(status, 200)
            self.assertTrue(data["ok"])
            self.assertEqual(len(data["imported"]), 1)
            self.assertEqual(data["imported"][0]["project_name"], self.P_GRID)
            self.assertEqual(data["imported"][0]["every_n"], 20)
            self.assertFalse(data["imported"][0]["created"])  # 已有规则被更新
            self.assertEqual(data["imported"][0]["rule_id"], rule_id)
            self.assertEqual(data["settings"]["mode"], "project")
            self.assertFalse(data["settings"]["enabled"])  # 不自动打开主开关
            self.assertEqual(len(data["rules"]), 1)
            self.assertEqual(data["rules"][0]["every_n"], 20)
            self.assertEqual(data["rules"][0]["source"], "guide")
            self.assertEqual(len(data["guide_suggestions"]), 1)
            with mock.patch.object(service, "_auto_review_busy", return_value=True):
                status, data = service.api_ai_auto_workspace(self.conn)
            self.assertEqual(status, 200)
            self.assertTrue(data["status"]["busy"])
            # 删除：存在→200；不存在→404；缺 id→400。
            status, data = service.api_ai_auto_rule_delete(self.conn, {"id": rule_id})
            self.assertEqual(status, 200)
            self.assertEqual(data["rules"], [])
            status, err = service.api_ai_auto_rule_delete(self.conn, {"id": rule_id})
            self.assertEqual(status, 404)
            self.assertFalse(err["ok"])
            status, err = service.api_ai_auto_rule_delete(self.conn, {})
            self.assertEqual(status, 400)
            self.assertFalse(err["ok"])

    def test_routes_and_busy_helper(self):
        source = inspect.getsource(service)
        self.assertIn("自动复盘 as auto_review", source)
        get_src = inspect.getsource(service.Handler.do_GET)
        post_src = inspect.getsource(service.Handler.do_POST)
        for route in ("/api/ai/auto-reviews", "/api/ai/latest-report"):
            self.assertIn(f'path == "{route}"', get_src)
        for route in ("/api/ai/auto-reviews/settings", "/api/ai/auto-reviews/rules",
                      "/api/ai/auto-reviews/rules/delete", "/api/ai/auto-reviews/import-guide"):
            self.assertIn(f'path == "{route}"', post_src)
        self.assertIn("api_ai_auto_workspace(conn)", get_src)
        self.assertIn("api_ai_latest_report(conn)", get_src)
        self.assertIn("api_ai_auto_settings(conn, body)", post_src)
        self.assertIn("api_ai_auto_rule_save(conn, body)", post_src)
        self.assertIn("api_ai_auto_rule_delete(conn, body)", post_src)
        self.assertIn("api_ai_auto_import_guide(conn, body)", post_src)
        manager = mock.Mock()
        manager.state.return_value = {"recording": True}
        with mock.patch.object(service.capture, "get_manager", return_value=manager), \
                mock.patch.object(service.capture, "foreground_game") as fg:
            self.assertTrue(service._auto_review_busy())
            fg.assert_not_called()
        manager.state.return_value = {"recording": False}
        with mock.patch.object(service.capture, "get_manager", return_value=manager), \
                mock.patch.object(service.capture, "foreground_game", return_value={"hwnd": 1}):
            self.assertTrue(service._auto_review_busy())
        with mock.patch.object(service.capture, "get_manager", return_value=manager), \
                mock.patch.object(service.capture, "foreground_game", return_value=None):
            self.assertFalse(service._auto_review_busy())
        with mock.patch.object(service.capture, "get_manager", side_effect=RuntimeError("boom")):
            self.assertFalse(service._auto_review_busy())


class AutoReviewLauncherTests(TempDataCase):
    """启动器后台循环：每轮 scan 之后调用自动复盘，并传入 recording/前台游戏 busy。"""

    def _load_launcher(self):
        import importlib.util
        root = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location("aimlog_launcher_auto_test", root / "启动器.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def test_background_calls_auto_review_with_busy_after_scan(self):
        source = (Path(__file__).resolve().parents[1] / "启动器.py").read_text(encoding="utf-8")
        self.assertIn("自动复盘 as auto_review", source)
        block = source[source.index("def _background("):source.index("def run_server(")]
        self.assertLess(block.index("scan_and_import"), block.index("auto_review.check_and_queue"))
        self.assertLess(block.index("auto_review.check_and_queue"), block.index("retention.apply"))
        self.assertIn('busy = bool(capture.get_manager().state().get("recording")) or capture.foreground_game() is not None', block)
        self.assertIn("auto_review.check_and_queue(conn, busy=busy)", block)
        self.assertIn('logging.exception("auto review check failed")', block)
        module = self._load_launcher()
        calls = []
        manager = mock.Mock()
        manager.state.return_value = {"recording": False}

        def scan(_conn):
            calls.append("scan")

        def check(_conn, **kwargs):
            calls.append(("check", kwargs.get("busy")))
            return {"reason": "ok", "triggered": [], "waiting": [], "errors": []}

        def retain(_conn):
            calls.append("retention")

        def run_once(recording=False, foreground=None):
            calls.clear()
            manager.state.return_value = {"recording": recording}
            stop = mock.Mock()
            stop.is_set.side_effect = [False, True]
            with mock.patch.object(module.importer, "scan_and_import", side_effect=scan), \
                    mock.patch.object(module.auto_review, "check_and_queue", side_effect=check), \
                    mock.patch.object(module.retention, "apply", side_effect=retain), \
                    mock.patch.object(module.capture, "get_manager", return_value=manager), \
                    mock.patch.object(module.capture, "foreground_game", return_value=foreground), \
                    mock.patch.object(module.db, "get_setting", return_value="5"), \
                    mock.patch.object(module.db, "get_setting_bool", return_value=True), \
                    mock.patch.object(module.paths, "get_data_dir", return_value=Path(self.tmp.name)):
                module._background(stop, 52731)

        run_once(recording=False, foreground=None)
        self.assertEqual(calls, ["scan", ("check", False), "retention"])
        run_once(recording=False, foreground={"hwnd": 1})
        self.assertEqual(calls, ["scan", ("check", True), "retention"])
        run_once(recording=True, foreground=None)
        self.assertEqual(calls, ["scan", ("check", True), "retention"])


class QuitClosesUiTests(unittest.TestCase):
    """退出 AimLog 不能把连不上本地服务的 Edge 壳留在桌面上。"""

    def test_close_ui_posts_wm_close_to_aimlog_windows(self):
        posted = []

        class User32:
            def PostMessageW(self, *args):
                posted.append(args)
                return 1

        proc = mock.Mock()
        proc.poll.return_value = None
        proc.pid = 4321
        with mock.patch.object(desktop, "find_app_windows", side_effect=[[11, 12], [], []]), \
                mock.patch.object(desktop, "user32", User32()), \
                mock.patch.object(desktop, "_UI_PROCESS", proc), \
                mock.patch.object(desktop.subprocess, "run") as run:
            closed = desktop.close_ui_for_quit(wait_seconds=0.01)
        self.assertEqual(closed, 2)
        self.assertEqual(len(posted), 2)
        self.assertTrue(all(args[1] == desktop.WM_CLOSE for args in posted))
        run.assert_not_called()

    def test_close_ui_force_terminates_only_owned_ui_process_if_window_remains(self):
        class User32:
            def PostMessageW(self, *args):
                return 1

        proc = mock.Mock()
        proc.poll.return_value = None
        proc.pid = 4321
        with mock.patch.object(desktop, "find_app_windows", return_value=[11]), \
                mock.patch.object(desktop, "user32", User32()), \
                mock.patch.object(desktop, "_UI_PROCESS", proc), \
                mock.patch.object(desktop.subprocess, "run") as run:
            closed = desktop.close_ui_for_quit(wait_seconds=0)
        self.assertEqual(closed, 1)
        run.assert_called_once()
        self.assertEqual(run.call_args.args[0][:5], ["taskkill", "/PID", "4321", "/T", "/F"])

    def test_quit_closes_ui_before_shutdown_can_end_the_process(self):
        source = (Path(__file__).resolve().parents[1] / "启动器.py").read_text(encoding="utf-8")
        block = source[source.index("def quit_app()"):source.index("server.set_quit_callback")]
        self.assertLess(block.index("desktop.close_ui_for_quit"), block.index("srv.shutdown()"))


class SettingsIconAlignmentTests(unittest.TestCase):
    """设置导航图标：内圆与外面的 8 齿齿轮必须同心、居中（2026-12-27 修复错位）。"""

    def test_settings_gear_is_translated_onto_inner_circle_center(self):
        root = Path(__file__).resolve().parents[1]
        html = (root / "界面资源" / "首页.html").read_text(encoding="utf-8")
        start = html.index('<a href="#settings"')
        end = html.index('<span>设置</span>', start)
        block = html[start:end]
        # 内圆：圆心 (12,12)，半径 3.5。
        self.assertIn('d="M12 15.5a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7z"', block)
        # 外齿轮：原路径包围盒 x 6..21、y 5..20，中心 (13.5,12.5)；
        # 平移 (-1.5,-0.5) 后中心 (12,12)，与内圆同心且两者都居中于 24×24 视框。
        # 不要把外齿轮改回未平移的 <path d="M19.4 15…">（内圆会偏左上）。
        self.assertIn('<path transform="translate(-1.5 -0.5)" d="M19.4 15', block)
        self.assertNotIn('<path d="M19.4 15', block)
        self.assertEqual(block.count('transform="translate(-1.5 -0.5)"'), 1)


class PublicCopyTests(unittest.TestCase):
    """面向用户的公开文案不应混入只给开发者或作者本机看的备注。"""

    FILES = (
        "网站/index.html",
        "网站/下载站.js",
        "桌面端/界面资源/界面.js",
        "桌面端/界面资源/首页.html",
        "桌面端/安装打包/安装.ps1",
        "桌面端/安装打包/卸载.ps1",
        "桌面端/工具/构建发布包.py",
        "docs/使用说明.md",
        "第三方组件声明.md",
        "上游来源说明.md",
    )
    FORBIDDEN = (
        "正式发布前", "建议绑定自己的域名", "购买域名", "尚未购买",
        "这台电脑", "这台机器", "RTX 5060", "当前构建", "本机已安装", "去水印",
        "源码目录", "切换指针", "剩余空间最大的固定磁盘", "空间最大的固定磁盘",
        "更新提示", "录制线程与界面隔离", "桌面底座", "Evo 上游仓库", "参考某软件",
        "TODO", "FIXME",
    )

    def test_public_copy_has_no_internal_notes(self):
        root = Path(__file__).resolve().parents[2]
        for rel in self.FILES:
            text = (root / rel).read_text(encoding="utf-8-sig")
            for phrase in self.FORBIDDEN:
                self.assertNotIn(phrase, text, f"{rel} 仍含有不适合用户看到的内部文案：{phrase}")

    def test_user_manual_does_not_leak_installer_flag(self):
        root = Path(__file__).resolve().parents[2]
        manual = (root / "docs" / "使用说明.md").read_text(encoding="utf-8-sig")
        self.assertNotIn("-NoLaunch", manual)

    def test_ps1_console_scripts_keep_chinese_bom(self):
        """Windows PowerShell 5.1 只有看到 UTF-8 BOM 才会正确显示中文提示。"""
        root = Path(__file__).resolve().parents[2]
        for rel in ("桌面端/安装打包/安装.ps1", "桌面端/安装打包/卸载.ps1"):
            self.assertTrue((root / rel).read_bytes().startswith(b"\xef\xbb\xbf"), f"{rel} 缺少 UTF-8 BOM")


class ExtraKeepHelpers:
    """额外长期保留测试共用的小工具（不依赖真实数据目录）。"""

    def _ready(self, *, mode="extremes", confirmed=True, grace="1", recent_days="7"):
        db.set_setting(self.conn, "retention_mode", mode)
        db.set_setting(self.conn, "retention_confirmed", "1" if confirmed else "0")
        db.set_setting(self.conn, "retention_grace_hours", grace)
        db.set_setting(self.conn, "retention_recent_days", recent_days)
        self.conn.commit()

    def _labels(self, now=None, **kwargs):
        plan = retention.classify(self.conn, now=now, **kwargs) if now is not None else retention.classify(self.conn, **kwargs)
        return {x["round_id"]: x["reasons"] for x in plan["items"]}, plan

    def _video_states(self):
        return {int(r["id"]): r["video_state"] for r in self.conn.execute("SELECT id, video_state FROM rounds")}

    def _set_score(self, rid, score, state="confirmed"):
        self.conn.execute("UPDATE rounds SET score = ?, score_state = ? WHERE id = ?", (score, state, int(rid)))
        self.conn.execute("UPDATE metrics SET value = ?, state = ? WHERE round_id = ? AND key = 'score'", (score, state, int(rid)))
        self.conn.commit()

    def _set_cleanup_after(self, rid, value):
        self.conn.execute("UPDATE rounds SET cleanup_after = ? WHERE id = ?", (value, int(rid)))
        self.conn.commit()

    def _project_id(self, name):
        return int(self.conn.execute("SELECT id FROM projects WHERE name = ?", (name,)).fetchone()["id"])


class _CommitSpy:
    """统计 commit/rollback 次数；execute 透传给真实连接，用于验证 choose 只提交一次。"""

    def __init__(self, conn):
        self._conn = conn
        self.commits = 0
        self.rollbacks = 0

    def execute(self, *args, **kwargs):
        return self._conn.execute(*args, **kwargs)

    def commit(self):
        self.commits += 1
        return self._conn.commit()

    def rollback(self):
        self.rollbacks += 1
        return self._conn.rollback()


class BreakthroughRetentionTests(ExtraKeepHelpers, TempDataCase):
    """历史最高分突破（pb_breakthrough）：全确认分数作基线、严格大于、仅 available 进 reasons。"""

    def test_breakthrough_sequence_new_record_keeps_old_points_and_main_mode(self):
        self._ready(mode="extremes", grace="1")
        r50 = self.add_round("bw:50", project="Gridshot", score=50, ended="2026-12-10T10:00:00+08:00")
        r80 = self.add_round("bw:80", project="Gridshot", score=80, ended="2026-12-10T10:10:00+08:00")
        r70 = self.add_round("bw:70", project="Gridshot", score=70, ended="2026-12-11T09:00:00+08:00")
        r100 = self.add_round("bw:100", project="Gridshot", score=100, ended="2026-12-11T09:10:00+08:00")
        r100tie = self.add_round("bw:100tie", project="Gridshot", score=100, ended="2026-12-12T09:00:00+08:00")
        r120 = self.add_round("bw:120", project="Gridshot", score=120, ended="2026-12-12T09:10:00+08:00")
        now = timeutil.now_local()

        ix = cycle.breakthrough_index(self.conn)
        self.assertEqual([x["round_id"] for x in ix["items"]], [r50, r80, r100, r120])
        self.assertEqual([x["score"] for x in ix["items"]], [50.0, 80.0, 100.0, 120.0])
        self.assertTrue(all(x["video_available"] for x in ix["items"]))
        self.assertEqual(set(ix["reasons"]), {r50, r80, r100, r120})
        self.assertNotIn(r70, ix["reasons"])
        self.assertNotIn(r100tie, ix["reasons"])

        # 默认两开关关闭：旧行为不变（80/100 既非最高也非最低，按普通录像处理）。
        labels0, plan0 = self._labels(now=now)
        self.assertEqual(labels0[r50], ["worst"])
        self.assertEqual(labels0[r120], ["best"])
        self.assertEqual(labels0[r80], [])
        self.assertEqual(labels0[r100], [])
        self.assertEqual(labels0[r70], [])
        self.assertEqual(labels0[r100tie], [])
        for key in ("pb_breakthrough", "daily_best_lock", "extra_kept"):
            self.assertEqual(plan0["counts"][key], 0)
        self.assertFalse(plan0["keep_breakthroughs"])
        self.assertFalse(plan0["keep_daily_best"])

        retention.set_keep_options(self.conn, breakthroughs=True)
        labels, plan = self._labels(now=now)
        self.assertTrue(plan["keep_breakthroughs"])
        self.assertFalse(plan["keep_daily_best"])
        self.assertEqual(labels[r50], ["worst", "pb_breakthrough"])
        self.assertEqual(labels[r80], ["pb_breakthrough"])
        self.assertEqual(labels[r100], ["pb_breakthrough"])
        self.assertEqual(labels[r120], ["best", "pb_breakthrough"])
        self.assertEqual(labels[r70], [])
        self.assertEqual(labels[r100tie], [])
        self.assertEqual(plan["counts"], {
            "best": 1, "worst": 1, "recent": 0, "pinned": 0, "held": 0, "to_clean": 2, "kept": 4, "all": 6,
            "period_kept": 0, "pb_breakthrough": 4, "daily_best_lock": 0, "extra_kept": 4,
        })

        self.assertEqual(retention.apply(self.conn, now=now)["cleaned"], [])
        out = retention.apply(self.conn, now=now + timedelta(hours=2))
        self.assertEqual({x["round_id"] for x in out["cleaned"]}, {r70, r100tie})
        states = self._video_states()
        for rid in (r50, r80, r100, r120):
            self.assertEqual(states[rid], "available")
        self.assertEqual(states[r70], "removed")
        self.assertEqual(states[r100tie], "removed")

        # 以后再破纪录（130）：旧突破点仍保留；120 失去“当前最高”但仍有突破原因。
        r130 = self.add_round("bw:130", project="Gridshot", score=130, ended="2026-12-13T09:00:00+08:00")
        labels2, plan2 = self._labels(now=now + timedelta(hours=3))
        self.assertEqual(labels2[r120], ["pb_breakthrough"])
        self.assertEqual(labels2[r130], ["best", "pb_breakthrough"])
        self.assertEqual(labels2[r50], ["worst", "pb_breakthrough"])
        self.assertEqual(plan2["counts"]["pb_breakthrough"], 5)
        self.assertEqual(plan2["counts"]["extra_kept"], 5)
        self.assertEqual(plan2["counts"]["kept"], 5)
        self.assertEqual(plan2["counts"]["to_clean"], 0)
        out2 = retention.apply(self.conn, now=now + timedelta(hours=3))
        self.assertEqual(out2["cleaned"], [])
        states2 = self._video_states()
        for rid in (r50, r80, r100, r120, r130):
            self.assertEqual(states2[rid], "available")
        self.assertEqual(states2[r70], "removed")
        self.assertEqual(states2[r100tie], "removed")

    def test_first_record_zero_and_full_precision(self):
        self._ready(mode="extremes", grace="1")
        # 首局 0 分也是首条纪录；同分晚到不算；0.000001 > 0 算新突破。
        z0 = self.add_round("bz:0", project="Zero", score=0, ended="2026-12-11T10:00:00+08:00")
        z0tie = self.add_round("bz:0tie", project="Zero", score=0, ended="2026-12-11T10:10:00+08:00")
        z1 = self.add_round("bz:1", project="Zero", score=0.000001, ended="2026-12-11T10:20:00+08:00")
        # 全精度比较：80.705887 -> 80.709999 是突破，不能先四舍五入成 80.71。
        p1 = self.add_round("bp:1", project="Precision", score=80.705887, ended="2026-12-11T10:00:00+08:00")
        p2 = self.add_round("bp:2", project="Precision", score=80.705887, ended="2026-12-11T10:05:00+08:00")
        p3 = self.add_round("bp:3", project="Precision", score=80.709999, ended="2026-12-11T10:10:00+08:00")
        p4 = self.add_round("bp:4", project="Precision", score=80.709999, ended="2026-12-11T10:15:00+08:00")
        p5 = self.add_round("bp:5", project="Precision", score=80.71, ended="2026-12-11T10:20:00+08:00")

        ix = cycle.breakthrough_index(self.conn)
        zero_items = [x for x in ix["items"] if x["project_name"] == "Zero"]
        self.assertEqual([x["round_id"] for x in zero_items], [z0, z1])
        self.assertEqual([x["score"] for x in zero_items], [0.0, 0.000001])
        self.assertIsNone(zero_items[0]["previous_best"])
        self.assertEqual(zero_items[1]["previous_best"], 0.0)
        prec_items = [x for x in ix["items"] if x["project_name"] == "Precision"]
        self.assertEqual([x["round_id"] for x in prec_items], [p1, p3, p5])
        self.assertEqual([x["score"] for x in prec_items], [80.705887, 80.709999, 80.71])
        self.assertNotIn(p2, ix["reasons"])
        self.assertNotIn(p4, ix["reasons"])
        self.assertEqual(set(ix["reasons"]), {z0, z1, p1, p3, p5})

        retention.set_keep_options(self.conn, breakthroughs=True)
        labels, plan = self._labels(now=timeutil.now_local())
        # Zero：z0(0) 既是首条纪录也是当前最低；z1 是当前最高；z0tie 同分不算。
        self.assertEqual(labels[z0], ["worst", "pb_breakthrough"])
        self.assertEqual(labels[z0tie], [])
        self.assertEqual(labels[z1], ["best", "pb_breakthrough"])
        self.assertEqual(labels[p1], ["worst", "pb_breakthrough"])
        self.assertEqual(labels[p2], [])
        self.assertEqual(labels[p3], ["pb_breakthrough"])
        self.assertEqual(labels[p4], [])
        self.assertEqual(labels[p5], ["best", "pb_breakthrough"])
        self.assertEqual(plan["counts"]["pb_breakthrough"], 5)
        self.assertEqual(plan["counts"]["extra_kept"], 5)

    def test_ended_at_order_not_id_and_same_time_smaller_id_first(self):
        self._ready(mode="extremes", grace="1")
        # ID 顺序 ≠ ended_at 顺序：先插入结束最晚的，后插入结束最早的，仍按结束时间计算纪录。
        r_late = self.add_round("ord:late", project="OrderId", score=100, ended="2026-12-11T12:00:00+08:00")
        r_early = self.add_round("ord:early", project="OrderId", score=80, ended="2026-12-11T10:00:00+08:00")
        r_mid = self.add_round("ord:mid", project="OrderId", score=90, ended="2026-12-11T11:00:00+08:00")
        self.assertLess(r_late, r_early)  # 但 r_early 的 id 更大、结束时间更早
        # 同一 ended_at：按小 id 先处理；小 id 的 120 先成纪录，后面的 100 不算；100→120 都算。
        t = "2026-12-11T10:00:00+08:00"
        s1 = self.add_round("st:a", project="SameTimeA", score=120, ended=t)
        s2 = self.add_round("st:b", project="SameTimeA", score=100, ended=t)
        s3 = self.add_round("st:c", project="SameTimeB", score=100, ended=t)
        s4 = self.add_round("st:d", project="SameTimeB", score=120, ended=t)
        s5 = self.add_round("st:e", project="SameTimeB", score=120, ended=t)

        ix = cycle.breakthrough_index(self.conn)
        order = [x["round_id"] for x in ix["items"] if x["project_name"] == "OrderId"]
        self.assertEqual(order, [r_early, r_mid, r_late])
        same_a = [x["round_id"] for x in ix["items"] if x["project_name"] == "SameTimeA"]
        same_b = [x["round_id"] for x in ix["items"] if x["project_name"] == "SameTimeB"]
        self.assertEqual(same_a, [s1])
        self.assertEqual(same_b, [s3, s4])
        self.assertNotIn(s2, ix["reasons"])
        self.assertNotIn(s5, ix["reasons"])
        self.assertTrue({s1, s3, s4} <= set(ix["reasons"]))

    def test_backfill_old_date_score_date_edit_and_delete_recompute_history(self):
        self._ready(mode="extremes", grace="1")
        r1 = self.add_round("bk:r1", project="Backfill", score=100, ended="2026-12-12T10:00:00+08:00")
        r2 = self.add_round("bk:r2", project="Backfill", score=120, ended="2026-12-13T10:00:00+08:00")
        self.assertEqual([x["round_id"] for x in cycle.breakthrough_index(self.conn)["items"]], [r1, r2])
        # 补录一局更早日期的 110 分（新 id 更晚，但 ended_at 更早）：它成为首条纪录，r1 的 100 不再是突破。
        r0 = self.add_round("bk:r0", project="Backfill", score=110, ended="2026-12-11T10:00:00+08:00")
        self.assertGreater(r0, r1)
        self.assertEqual([x["round_id"] for x in cycle.breakthrough_index(self.conn)["items"]], [r0, r2])
        # 改日期：把 r1 移到 r0 之前，r1(100) 重新成为首条纪录，r0(110) 仍是突破。
        self.conn.execute("UPDATE rounds SET ended_at = ?, local_date = ? WHERE id = ?",
                          ("2026-12-10T10:00:00+08:00", "2026-12-10", r1))
        self.conn.commit()
        self.assertEqual([x["round_id"] for x in cycle.breakthrough_index(self.conn)["items"]], [r1, r0, r2])
        # 改分：r2 120 -> 104 后不再超过 r0(105)，从突破名单消失。
        self._set_score(r0, 105)
        self._set_score(r2, 104)
        self.assertEqual([x["round_id"] for x in cycle.breakthrough_index(self.conn)["items"]], [r1, r0])
        # 删局：删除 r1 后 r0(105) 成为首条纪录；删除 r0 后只剩 r2(104)。
        self.conn.execute("DELETE FROM rounds WHERE id = ?", (r1,))
        self.conn.commit()
        self.assertEqual([x["round_id"] for x in cycle.breakthrough_index(self.conn)["items"]], [r0])
        self.conn.execute("DELETE FROM rounds WHERE id = ?", (r0,))
        self.conn.commit()
        self.assertEqual([x["round_id"] for x in cycle.breakthrough_index(self.conn)["items"]], [r2])

    def test_confirmed_no_video_is_baseline_pending_ignored(self):
        self._ready(mode="extremes", grace="1")
        old100 = self.add_round("bb:old100", project="Base", score=100, ended="2026-12-11T10:00:00+08:00", video=False)
        low50 = self.add_round("bb:low50", project="Base", score=50, ended="2026-12-11T10:30:00+08:00")
        r80 = self.add_round("bb:80", project="Base", score=80, ended="2026-12-11T11:00:00+08:00")
        pending = self.add_round("bb:pending", project="Base", score=999, ended="2026-12-11T11:30:00+08:00", score_state="pending", state="pending")
        r120 = self.add_round("bb:120a", project="Base", score=120, ended="2026-12-11T12:00:00+08:00")
        r120tie = self.add_round("bb:120b", project="Base", score=120, ended="2026-12-11T13:00:00+08:00")
        missing = self.add_round("bb:missing", project="Base", score=None, ended="2026-12-11T13:30:00+08:00")
        now = timeutil.now_local()

        ix = cycle.breakthrough_index(self.conn)
        self.assertEqual([x["round_id"] for x in ix["items"]], [old100, r120])
        self.assertEqual([x["video_available"] for x in ix["items"]], [False, True])
        self.assertEqual(set(ix["reasons"]), {r120})
        self.assertNotIn(old100, ix["reasons"])
        self.assertNotIn(pending, ix["reasons"])
        self.assertNotIn(missing, ix["reasons"])

        # 开历史突破：80 低于无录像基线 100，不是突破；50 也不是；首个 120 是，晚到同分 120 不是。
        retention.set_keep_options(self.conn, breakthroughs=True)
        labels, plan = self._labels(now=now)
        self.assertEqual(labels[low50], ["worst"])
        self.assertNotIn("pb_breakthrough", labels[low50])
        self.assertNotIn("pb_breakthrough", labels[r80])
        self.assertEqual(labels[r120], ["best", "pb_breakthrough"])
        self.assertEqual(labels[r120tie], [])
        self.assertEqual(labels[pending], [])
        self.assertEqual(labels[missing], [])
        self.assertNotIn(old100, labels)
        self.assertEqual(plan["counts"]["pb_breakthrough"], 1)
        self.assertEqual(plan["counts"]["extra_kept"], 1)
        self.assertEqual(plan["counts"]["held"], 2)  # pending + missing 分数未确认/缺分数
        self.assertEqual(plan["counts"]["to_clean"], 2)  # r80 与晚到同分 120

        out = retention.apply(self.conn, now=now)
        self.assertEqual(out["cleaned"], [])
        out = retention.apply(self.conn, now=now + timedelta(hours=2))
        self.assertEqual({x["round_id"] for x in out["cleaned"]}, {r80, r120tie})
        states = self._video_states()
        for rid in (low50, r120, pending, missing):
            self.assertEqual(states[rid], "available")

    def test_cleaned_old_record_is_baseline_but_not_protected(self):
        self._ready(mode="extremes", grace="1")
        # 对应真实项目 31 的形态：60 首纪录 -> 71（无录像/已清理）仍是基线 -> 69 低于 71 不算突破。
        r60 = self.add_round("cl:60", project="Kovaak31", score=60, ended="2026-12-11T10:00:00+08:00")
        r71 = self.add_round("cl:71", project="Kovaak31", score=71, ended="2026-12-11T10:10:00+08:00")
        self.conn.execute("UPDATE rounds SET video_state = 'removed', video_path = NULL WHERE id = ?", (r71,))
        self.conn.commit()
        r69 = self.add_round("cl:69", project="Kovaak31", score=69, ended="2026-12-11T10:20:00+08:00")

        ix = cycle.breakthrough_index(self.conn)
        self.assertEqual([x["round_id"] for x in ix["items"]], [r60, r71])
        self.assertEqual([x["video_available"] for x in ix["items"]], [True, False])
        self.assertEqual(set(ix["reasons"]), {r60})
        self.assertNotIn(r71, ix["reasons"])

        retention.set_keep_options(self.conn, breakthroughs=True)
        labels, plan = self._labels(now=timeutil.now_local())
        self.assertEqual(labels[r60], ["worst", "pb_breakthrough"])
        self.assertEqual(labels[r69], ["best"])  # 69 < 71：只是当前有录像最高，不是历史突破
        self.assertNotIn("pb_breakthrough", labels[r69])
        self.assertNotIn(r71, labels)
        self.assertEqual(plan["counts"]["pb_breakthrough"], 1)
        self.assertEqual(plan["counts"]["extra_kept"], 1)

    def test_breakthrough_independent_per_project_and_game(self):
        self._ready(mode="extremes", grace="1")
        a1 = self.add_round("in:a1", project="IndA", score=100, ended="2026-12-11T10:00:00+08:00")
        a2 = self.add_round("in:a2", project="IndA", score=90, ended="2026-12-11T10:10:00+08:00")
        b1 = self.add_round("in:b1", project="IndB", score=10, ended="2026-12-11T10:20:00+08:00")
        b2 = self.add_round("in:b2", project="IndB", score=20, ended="2026-12-11T10:30:00+08:00")
        k1 = self.add_round("in:k1", game="kovaaks", project="IndK", score=7.5, ended="2026-12-11T10:40:00+08:00")
        k2 = self.add_round("in:k2", game="kovaaks", project="IndK", score=7.2, ended="2026-12-11T10:50:00+08:00")
        k3 = self.add_round("in:k3", game="kovaaks", project="IndK", score=7.8, ended="2026-12-11T11:00:00+08:00")
        ix = cycle.breakthrough_index(self.conn)
        self.assertEqual([x["round_id"] for x in ix["items"]], [a1, b1, b2, k1, k3])
        self.assertEqual(set(ix["reasons"]), {a1, b1, b2, k1, k3})
        self.assertNotIn(a2, ix["reasons"])
        self.assertNotIn(k2, ix["reasons"])
        self.assertTrue(all(x["video_available"] for x in ix["items"]))

    def test_breakthrough_index_reconciles_with_existing_pb_calculation(self):
        self._ready(mode="extremes", grace="1")
        # 混合：两游戏、多项目、同分、无录像、已清理、pending、ID 顺序≠结束时间顺序、补录更早日期。
        a = self.add_round("rec:a", project="RecA", score=80.705887, ended="2026-12-11T12:00:00+08:00")
        b = self.add_round("rec:b", project="RecA", score=80.709999, ended="2026-12-11T10:00:00+08:00")
        c = self.add_round("rec:c", project="RecA", score=80.709999, ended="2026-12-11T11:00:00+08:00")
        d = self.add_round("rec:d", project="RecB", score=0, ended="2026-12-11T09:00:00+08:00")
        e = self.add_round("rec:e", project="RecB", score=5, ended="2026-12-11T09:30:00+08:00", video=False)
        f = self.add_round("rec:f", project="RecB", score=5, ended="2026-12-11T09:40:00+08:00")
        g = self.add_round("rec:g", project="RecB", score=6, ended="2026-12-11T09:50:00+08:00")
        self.conn.execute("UPDATE rounds SET video_state = 'removed', video_path = NULL WHERE id = ?", (g,))
        self.conn.commit()
        h = self.add_round("rec:h", game="kovaaks", project="RecK", score=7.0, ended="2026-12-11T10:00:00+08:00")
        i = self.add_round("rec:i", game="kovaaks", project="RecK", score=7.000001, ended="2026-12-11T10:01:00+08:00")
        j = self.add_round("rec:j", game="kovaaks", project="RecK", score=6.9, ended="2026-12-11T10:02:00+08:00")
        p = self.add_round("rec:p", project="RecA", score=999, ended="2026-12-11T13:00:00+08:00", score_state="pending", state="pending")
        back = self.add_round("rec:back", project="RecA", score=80.70, ended="2026-12-11T08:00:00+08:00")

        ix = cycle.breakthrough_index(self.conn)
        pbs = analytics._pbs_in_period(self.conn, None, "0000-01-01", "9999-12-31")
        self.assertEqual(
            {(x["round_id"], x["project_id"], x["project_name"], x["game"], x["score"], x["local_date"]) for x in ix["items"]},
            {(x["round_id"], x["project_id"], x["project_name"], x["game"], x["score"], x["date"]) for x in pbs},
        )
        self.assertEqual(analytics._count_pbs(self.conn, None, "0000-01-01", "9999-12-31"), len(pbs))
        # 保留/清理用的历史突破名单仍按 ended_at,id 升序：back(80.70) -> b(80.709999) -> RecB d(0)->e(5)->g(6) -> RecK h(7.0)->i(7.000001)
        self.assertEqual([x["round_id"] for x in ix["items"]], [back, d, e, g, b, h, i])
        # 总结页“新纪录”列表按同一口径倒序（最新突破在前）；同一 ended_at 时后插入的 h 排在 b 前。
        self.assertEqual([x["round_id"] for x in pbs], [i, h, b, g, e, d, back])
        for game, expected in (("aimlabs", [b, g, e, d, back]), ("kovaaks", [i, h])):
            game_pbs = analytics._pbs_in_period(self.conn, game, "0000-01-01", "9999-12-31")
            game_items = [x for x in ix["items"] if x["game"] == game]
            self.assertEqual([x["round_id"] for x in game_pbs], expected)
            self.assertEqual({x["round_id"] for x in game_items}, {x["round_id"] for x in game_pbs})
        self.assertNotIn(a, ix["reasons"])  # 80.705887 低于此前最高 80.709999，不是突破
        self.assertNotIn(c, ix["reasons"])  # 同分晚到
        self.assertNotIn(f, ix["reasons"])
        self.assertNotIn(j, ix["reasons"])
        self.assertNotIn(p, ix["reasons"])
        available_ids = {int(r["id"]) for r in self.conn.execute("SELECT id FROM rounds WHERE video_state = 'available'")}
        self.assertEqual({x["round_id"] for x in ix["items"] if x["video_available"]}, {x["round_id"] for x in pbs} & available_ids)
        self.assertEqual(set(ix["reasons"]), {x["round_id"] for x in pbs} & available_ids)
        self.assertEqual(set(ix["reasons"]), {back, d, b, h, i})
        self.assertTrue(all(v == ["pb_breakthrough"] for v in ix["reasons"].values()))
        retention.set_keep_options(self.conn, breakthroughs=True)
        labels, plan = self._labels()
        self.assertEqual(plan["counts"]["pb_breakthrough"], len(ix["reasons"]))
        self.assertEqual(plan["counts"]["extra_kept"], len(ix["reasons"]))
        self.assertEqual({rid for rid, rs in labels.items() if "pb_breakthrough" in rs}, set(ix["reasons"]))


class SummaryPbOrderTests(TempDataCase):
    """总结页“新纪录”：最新突破排在最上面；保留名单升序与统计口径不变。"""

    def test_newest_breakthrough_first_within_period_and_api(self):
        a1 = self.add_round("ord:a1", project="Alpha", score=100, ended="2026-12-21T09:00:00+08:00")
        b1 = self.add_round("ord:b1", project="Beta", score=50, ended="2026-12-21T09:10:00+08:00")
        a2 = self.add_round("ord:a2", project="Alpha", score=120, ended="2026-12-21T09:20:00+08:00")
        # 同一 ended_at：后插入（id 更大）的局视为更新，倒序时排在前面。
        c1 = self.add_round("ord:c1", project="Gamma", score=10, ended="2026-12-21T09:30:00+08:00")
        d1 = self.add_round("ord:d1", project="Delta", score=20, ended="2026-12-21T09:30:00+08:00")
        # 同分、更低分都不算新突破；pending 不参与；周期外更晚的突破不进入当日列表。
        self.add_round("ord:a3", project="Alpha", score=120, ended="2026-12-21T09:40:00+08:00")
        self.add_round("ord:a4", project="Alpha", score=110, ended="2026-12-21T09:50:00+08:00")
        self.add_round("ord:p", project="Alpha", score=999, ended="2026-12-21T10:00:00+08:00", score_state="pending", state="pending")
        a5 = self.add_round("ord:a5", project="Alpha", score=130, ended="2026-12-22T00:00:01+08:00")

        day = analytics.summary(self.conn, "day", "2026-12-21")
        self.assertEqual([x["round_id"] for x in day["pbs"]], [d1, c1, a2, b1, a1])
        self.assertEqual(day["current"]["new_pbs"], 5)
        self.assertEqual([x["date"] for x in day["pbs"]], ["2026-12-21"] * 5)
        status, payload = service.api_summary(self.conn, {"period": "day", "anchor": "2026-12-21"})
        self.assertEqual(status, 200)
        self.assertEqual([x["round_id"] for x in payload["pbs"]], [d1, c1, a2, b1, a1])

        week = analytics.summary(self.conn, "week", "2026-12-21")
        self.assertEqual([x["round_id"] for x in week["pbs"]], [a5, d1, c1, a2, b1, a1])
        self.assertEqual(week["current"]["new_pbs"], 6)
        # 保留/清理使用的历史突破名单仍按 ended_at,id 升序，不被展示顺序影响。
        self.assertEqual(
            [x["round_id"] for x in cycle.record_breakthroughs(self.conn)],
            [a1, b1, a2, c1, d1, a5],
        )

    def test_newest_first_uses_ended_at_not_round_id_and_follows_game_filter(self):
        r1 = self.add_round("ord2:r1", project="Alpha", score=100, ended="2026-12-22T10:00:00+08:00")
        r2 = self.add_round("ord2:r2", project="Alpha", score=110, ended="2026-12-22T11:00:00+08:00")
        # 补录一局结束时间更早、但 id 更大的对局：列表应按 ended_at 排在 r1/r2 之后。
        back = self.add_round("ord2:back", project="Alpha", score=90, ended="2026-12-22T08:00:00+08:00")
        k1 = self.add_round("ord2:k1", game="kovaaks", project="Kovaak", score=7.0, ended="2026-12-22T10:30:00+08:00")
        k2 = self.add_round("ord2:k2", game="kovaaks", project="Kovaak", score=7.5, ended="2026-12-22T11:30:00+08:00")
        pending = self.add_round("ord2:p", project="Alpha", score=200, ended="2026-12-22T12:00:00+08:00", score_state="pending", state="pending")

        s = analytics.summary(self.conn, "day", "2026-12-22")
        self.assertEqual([x["round_id"] for x in s["pbs"]], [k2, r2, k1, r1, back])
        self.assertEqual(s["current"]["new_pbs"], 5)
        # 当前游戏筛选后顺序仍是最新在前，只含该游戏的突破。
        kovaaks = analytics.summary(self.conn, "day", "2026-12-22", game="kovaaks")
        self.assertEqual([x["round_id"] for x in kovaaks["pbs"]], [k2, k1])
        self.assertEqual(kovaaks["current"]["new_pbs"], 2)

        expected = {r1, r2, back, k1, k2}
        self.assertEqual({x["round_id"] for x in s["pbs"]}, expected)
        self.assertEqual({x["round_id"] for x in cycle.record_breakthroughs(self.conn)}, expected)
        self.assertNotIn(pending, expected)


class DailyBestRetentionTests(ExtraKeepHelpers, TempDataCase):
    """每日项目最佳（daily_best_lock）：按全部已确认分数选当天最高；仅最高局 available 才锁定。"""

    def test_daily_best_uses_all_confirmed_scores_and_locks_only_available_round(self):
        self._ready(mode="extremes", grace="1")
        a1 = self.add_round("db:a1", project="Alpha", score=100, ended="2026-12-11T09:00:00+08:00")
        a2 = self.add_round("db:a2", project="Alpha", score=300, ended="2026-12-11T10:00:00+08:00")
        a3 = self.add_round("db:a3", project="Alpha", score=200, ended="2026-12-11T11:00:00+08:00")
        a4 = self.add_round("db:a4", project="Alpha", score=50, ended="2026-12-11T12:00:00+08:00")
        a5 = self.add_round("db:a5", project="Alpha", score=150, ended="2026-12-12T09:00:00+08:00")
        a6 = self.add_round("db:a6", project="Alpha", score=150, ended="2026-12-12T09:05:00+08:00")
        a7 = self.add_round("db:a7", project="Alpha", score=120, ended="2026-12-12T09:10:00+08:00")
        a_missing = self.add_round("db:am", project="Alpha", score=None, ended="2026-12-12T09:20:00+08:00")
        a_pending = self.add_round("db:ap", project="Alpha", score=999, ended="2026-12-11T13:00:00+08:00", score_state="pending", state="pending")
        # 12-13 当天最高 400 无录像；12-14 当天最高 250 的录像已清理。两天都不应产生每日最佳锁定。
        a_novideo = self.add_round("db:anv", project="Alpha", score=400, ended="2026-12-13T09:00:00+08:00", video=False)
        a_low_video = self.add_round("db:alv", project="Alpha", score=140, ended="2026-12-13T09:10:00+08:00")
        a_removed = self.add_round("db:arem", project="Alpha", score=250, ended="2026-12-14T09:00:00+08:00")
        self.conn.execute("UPDATE rounds SET video_state = 'removed', video_path = NULL WHERE id = ?", (a_removed,))
        self.conn.commit()
        a_low_video2 = self.add_round("db:alv2", project="Alpha", score=130, ended="2026-12-14T09:10:00+08:00")
        # Beta：b2=20 也是全局最高；b3=15 既非最高 20 也非最低 5，是“非极值的每日最佳”。
        b1 = self.add_round("db:b1", project="Beta", score=10, ended="2026-12-11T09:00:00+08:00")
        b2 = self.add_round("db:b2", project="Beta", score=20, ended="2026-12-11T09:10:00+08:00")
        b3 = self.add_round("db:b3", project="Beta", score=15, ended="2026-12-12T09:00:00+08:00")
        b4 = self.add_round("db:b4", project="Beta", score=5, ended="2026-12-12T09:10:00+08:00")
        b5 = self.add_round("db:b5", project="Beta", score=15, ended="2026-12-12T09:20:00+08:00")
        c1 = self.add_round("db:c1", game="kovaaks", project="1wall", score=7.5, ended="2026-12-11T09:00:00+08:00")
        c2 = self.add_round("db:c2", game="kovaaks", project="1wall", score=8.5, ended="2026-12-12T09:00:00+08:00")
        now = timeutil.now_local()
        alpha_pid = self._project_id("Alpha")
        beta_pid = self._project_id("Beta")
        k_pid = self._project_id("1wall")

        ix = cycle.daily_best_index(self.conn)
        self.assertEqual(
            [(x["project_name"], x["local_date"], x["round_id"], x["score"], x["video_available"]) for x in ix["items"]],
            [
                ("Alpha", "2026-12-11", a2, 300.0, True),
                ("Alpha", "2026-12-12", a5, 150.0, True),
                ("Alpha", "2026-12-13", a_novideo, 400.0, False),
                ("Alpha", "2026-12-14", a_removed, 250.0, False),
                ("Beta", "2026-12-11", b2, 20.0, True),
                ("Beta", "2026-12-12", b3, 15.0, True),
                ("1wall", "2026-12-11", c1, 7.5, True),
                ("1wall", "2026-12-12", c2, 8.5, True),
            ],
        )
        # 只锁定“当天最高分那局”且它当前仍有录像；当天最高无录像/已清理时不锁，也不用低分录像顶替。
        self.assertEqual(set(ix["reasons"]), {a2, a5, b2, b3, c1, c2})
        for rid in (a_novideo, a_removed, a_low_video, a_low_video2, a_pending, a_missing, a6, a7, b4, b5):
            self.assertNotIn(rid, ix["reasons"])

        # 与走势图 trend(...,'score','all')['daily_best'] 逐日核对；锁定名单=其中当前仍有录像的 round_id。
        expected_locks = set()
        for pid in (alpha_pid, beta_pid, k_pid):
            tr = analytics.trend(self.conn, pid, "score", "all")
            self.assertEqual(
                [(x["local_date"], x["round_id"]) for x in ix["items"] if x["project_id"] == pid],
                [(x["date"], x["round_id"]) for x in tr["daily_best"]],
            )
            states = {int(r["id"]): r["video_state"] for r in self.conn.execute(
                "SELECT id, video_state FROM rounds WHERE project_id = ?", (pid,))}
            for x in tr["daily_best"]:
                if states.get(int(x["round_id"])) == "available":
                    expected_locks.add(int(x["round_id"]))
        self.assertEqual(expected_locks, set(ix["reasons"]))

        # 只开每日最佳（历史突破不开）：每日最佳中非极值的 a5 / b3 也受保护；低分录像/无录像最高日不保护。
        retention.set_keep_options(self.conn, daily_best=True)
        labels, plan = self._labels(now=now)
        self.assertFalse(plan["keep_breakthroughs"])
        self.assertTrue(plan["keep_daily_best"])
        self.assertNotIn("pb_breakthrough", labels[a1])
        self.assertEqual(labels[a2], ["best", "daily_best_lock"])
        self.assertEqual(labels[a4], ["worst"])
        self.assertEqual(labels[a5], ["daily_best_lock"])
        self.assertEqual(labels[a6], [])
        self.assertEqual(labels[a7], [])
        self.assertEqual(labels[a_low_video], [])
        self.assertEqual(labels[a_low_video2], [])
        self.assertEqual(labels[b2], ["best", "daily_best_lock"])
        self.assertEqual(labels[b3], ["daily_best_lock"])
        self.assertEqual(labels[b4], ["worst"])
        self.assertEqual(labels[b5], [])
        self.assertEqual(labels[c1], ["worst", "daily_best_lock"])
        self.assertEqual(labels[c2], ["best", "daily_best_lock"])
        self.assertEqual(labels[a_pending], [])
        self.assertEqual(labels[a_missing], [])
        self.assertNotIn(a_novideo, labels)  # 无录像不在 classify items 里
        self.assertNotIn(a_removed, labels)  # 已清理录像不在 classify items 里
        # kept 沿用既有语义：含 will_keep 的规则保留局 + 分数未确认的 held_pending 局（8 + 2 = 10）。
        self.assertEqual(plan["counts"], {
            "best": 3, "worst": 3, "recent": 0, "pinned": 0, "held": 2, "to_clean": 8, "kept": 10, "all": 18,
            "period_kept": 0, "pb_breakthrough": 0, "daily_best_lock": 6, "extra_kept": 6,
        })

        self.assertEqual(retention.apply(self.conn, now=now)["cleaned"], [])
        # 改分：a7 120 -> 160，12-12 当日最佳从 a5(150) 变成 a7(160)；原最佳失去锁定，新最佳获得。
        self._set_score(a7, 160)
        labels2, plan2 = self._labels(now=now + timedelta(hours=2))
        self.assertEqual(labels2[a5], [])
        self.assertEqual(labels2[a7], ["daily_best_lock"])
        self.assertEqual(plan2["counts"]["daily_best_lock"], 6)
        self.assertEqual(plan2["counts"]["extra_kept"], 6)
        self.assertEqual(plan2["counts"]["kept"], 10)
        self.assertEqual(plan2["counts"]["to_clean"], 8)
        self.assertEqual(plan2["counts"]["held"], 2)
        self.assertEqual(plan2["counts"]["all"], 18)

        # 时间推进：只有非保留局被清理；新每日最佳 a7 保留，失去锁定的 a5 只进入缓冲期。
        out1 = retention.apply(self.conn, now=now + timedelta(hours=2))
        self.assertEqual(
            {x["round_id"] for x in out1["cleaned"]},
            {a1, a3, a6, a_low_video, a_low_video2, b1, b5},
        )
        states1 = self._video_states()
        for rid in (a2, a4, a5, a7, b2, b3, b4, c1, c2, a_pending, a_missing):
            self.assertEqual(states1[rid], "available")
        for rid in (a1, a3, a6, a_low_video, a_low_video2, b1, b5):
            self.assertEqual(states1[rid], "removed")
        row5 = self.conn.execute("SELECT video_state, cleanup_after, auto_keep FROM rounds WHERE id = ?", (a5,)).fetchone()
        row7 = self.conn.execute("SELECT video_state, cleanup_after, auto_keep FROM rounds WHERE id = ?", (a7,)).fetchone()
        self.assertEqual(row5["video_state"], "available")
        self.assertTrue(row5["cleanup_after"])
        self.assertEqual(json.loads(row5["auto_keep"]), [])
        self.assertEqual(row7["video_state"], "available")
        self.assertIsNone(row7["cleanup_after"])
        self.assertEqual(json.loads(row7["auto_keep"]), ["daily_best_lock"])
        out2 = retention.apply(self.conn, now=now + timedelta(hours=4))
        self.assertEqual({x["round_id"] for x in out2["cleaned"]}, {a5})
        states2 = self._video_states()
        self.assertEqual(states2[a7], "available")
        self.assertEqual(states2[a5], "removed")
        self.assertEqual(states2[a_novideo], "none")
        self.assertEqual(states2[a_removed], "removed")
        self.assertTrue((paths.get_data_dir() / "media/clips/db:a7.mp4").is_file())

    def test_daily_best_tie_prefers_earliest_ended_then_id(self):
        self._ready(mode="extremes", grace="1")
        late = self.add_round("tie:late", project="TieA", score=50, ended="2026-12-11T10:00:00+08:00")
        early = self.add_round("tie:early", project="TieA", score=50, ended="2026-12-11T09:00:00+08:00")
        later_equal = self.add_round("tie:later", project="TieA", score=50, ended="2026-12-11T10:00:00+08:00")
        first = self.add_round("tie:id1", project="TieB", score=30, ended="2026-12-11T12:00:00+08:00")
        second = self.add_round("tie:id2", project="TieB", score=30, ended="2026-12-11T12:00:00+08:00")
        best_early = self.add_round("tie:best", project="TieC", score=20, ended="2026-12-11T08:00:00+08:00")
        best_late = self.add_round("tie:best2", project="TieC", score=40, ended="2026-12-11T13:00:00+08:00")
        ix = cycle.daily_best_index(self.conn)
        by_name = {x["project_name"]: x for x in ix["items"]}
        self.assertEqual(by_name["TieA"]["round_id"], early)  # 结束时间更早者优先（即使 id 更大）
        self.assertEqual(by_name["TieB"]["round_id"], first)  # ended_at 相同取小 id
        self.assertEqual(by_name["TieC"]["round_id"], best_late)  # 最高分优先于最早时间
        self.assertEqual(set(ix["reasons"]), {early, first, best_late})
        for rid in (late, later_equal, second, best_early):
            self.assertNotIn(rid, ix["reasons"])


class ExtraRetentionOptionTests(ExtraKeepHelpers, TempDataCase):
    """可选/叠加/停用：默认关、互不联动、reasons 去重、停用只进缓冲期且可恢复、mode=all 不变。"""

    def test_default_off_single_flags_independent_and_overlap_dedup(self):
        self._ready(mode="extremes", grace="1")
        p1 = self.add_round("ex:p1", project="Flag", score=100, ended="2026-12-11T10:00:00+08:00")
        p2 = self.add_round("ex:p2", project="Flag", score=80, ended="2026-12-11T10:10:00+08:00")
        p3 = self.add_round("ex:p3", project="Flag", score=120, ended="2026-12-11T10:20:00+08:00")
        p4 = self.add_round("ex:p4", project="Flag", score=90, ended="2026-12-12T10:00:00+08:00")
        now = timeutil.now_local()
        self.assertEqual(retention.EXTRA_FLAGS, {
            "breakthroughs": "retention_keep_breakthroughs",
            "daily_best": "retention_keep_daily_best",
        })
        self.assertEqual(db.get_setting(self.conn, "retention_keep_breakthroughs"), "0")
        self.assertEqual(db.get_setting(self.conn, "retention_keep_daily_best"), "0")
        self.assertEqual(retention.keep_extras(self.conn), {"breakthroughs": False, "daily_best": False})

        # 默认关闭：旧行为不变（100 分只是首局、120 最高、80 最低；90 为普通录像）。
        labels0, plan0 = self._labels(now=now)
        self.assertEqual(labels0, {p1: [], p2: ["worst"], p3: ["best"], p4: []})
        for key in ("pb_breakthrough", "daily_best_lock", "extra_kept"):
            self.assertEqual(plan0["counts"][key], 0)
        self.assertFalse(plan0["keep_breakthroughs"])
        self.assertFalse(plan0["keep_daily_best"])
        self.assertEqual(plan0["counts"]["kept"], 2)
        self.assertEqual(plan0["counts"]["to_clean"], 2)

        # 只开历史突破：100 与 120 受保护；90 既非突破也非极值，仍可清理；每日最佳不联动。
        retention.set_keep_options(self.conn, breakthroughs=True)
        labels1, plan1 = self._labels(now=now)
        self.assertEqual(labels1[p1], ["pb_breakthrough"])
        self.assertEqual(labels1[p2], ["worst"])
        self.assertEqual(labels1[p3], ["best", "pb_breakthrough"])
        self.assertEqual(labels1[p4], [])
        self.assertEqual(plan1["counts"]["pb_breakthrough"], 2)
        self.assertEqual(plan1["counts"]["daily_best_lock"], 0)
        self.assertEqual(plan1["counts"]["extra_kept"], 2)
        self.assertEqual(plan1["counts"]["kept"], 3)
        self.assertEqual(plan1["counts"]["to_clean"], 1)
        self.assertTrue(plan1["keep_breakthroughs"])
        self.assertFalse(plan1["keep_daily_best"])

        # 只开每日最佳：历史突破原因消失（互不联动）；第二天的 90 被锁定；100 不再受保护。
        retention.set_keep_options(self.conn, breakthroughs=False, daily_best=True)
        labels2, plan2 = self._labels(now=now)
        self.assertEqual(labels2[p1], [])
        self.assertEqual(labels2[p2], ["worst"])
        self.assertEqual(labels2[p3], ["best", "daily_best_lock"])
        self.assertEqual(labels2[p4], ["daily_best_lock"])
        self.assertEqual(plan2["counts"]["pb_breakthrough"], 0)
        self.assertEqual(plan2["counts"]["daily_best_lock"], 2)
        self.assertEqual(plan2["counts"]["extra_kept"], 2)
        self.assertEqual(plan2["counts"]["kept"], 3)
        self.assertEqual(plan2["counts"]["to_clean"], 1)
        self.assertFalse(plan2["keep_breakthroughs"])
        self.assertTrue(plan2["keep_daily_best"])

        # 全部叠加 + 日极值：p3 同时命中最高/日最高/突破/每日最佳，reasons 不重复，只占一份录像。
        retention.set_keep_options(self.conn, period_types=["day"], breakthroughs=True, daily_best=True)
        labels3, plan3 = self._labels(now=now)
        self.assertEqual(labels3[p1], ["pb_breakthrough"])
        self.assertEqual(labels3[p2], ["worst", "day_worst"])
        self.assertEqual(labels3[p3], ["best", "day_best", "pb_breakthrough", "daily_best_lock"])
        self.assertEqual(labels3[p4], ["day_best", "day_worst", "daily_best_lock"])
        for rid, reasons in labels3.items():
            self.assertEqual(len(reasons), len(set(reasons)), f"round {rid} reasons duplicated: {reasons}")
        self.assertEqual(plan3["counts"], {
            "best": 1, "worst": 1, "recent": 0, "pinned": 0, "held": 0, "to_clean": 0, "kept": 4, "all": 4,
            "period_kept": 3, "pb_breakthrough": 2, "daily_best_lock": 2, "extra_kept": 3,
        })
        self.assertEqual(plan3["counts"]["kept"], sum(1 for x in plan3["items"] if x["will_keep"]))
        stored = {int(r["id"]): json.loads(r["auto_keep"]) for r in self.conn.execute("SELECT id, auto_keep FROM rounds")}
        self.assertEqual(stored[p3], ["best", "day_best", "pb_breakthrough", "daily_best_lock"])
        self.assertEqual(stored[p4], ["day_best", "day_worst", "daily_best_lock"])
        self.assertEqual(len(stored[p3]), len(set(stored[p3])))

    def test_disabling_options_only_enters_grace_and_can_recover_before_due(self):
        self._ready(mode="extremes", grace="1")
        g1 = self.add_round("gr:g1", project="Grace", score=100, ended="2026-12-11T09:00:00+08:00")
        g2 = self.add_round("gr:g2", project="Grace", score=80, ended="2026-12-11T10:00:00+08:00")
        g3 = self.add_round("gr:g3", project="Grace", score=50, ended="2026-12-11T11:00:00+08:00")
        g4 = self.add_round("gr:g4", project="Grace", score=120, ended="2026-12-12T09:00:00+08:00")
        g5 = self.add_round("gr:g5", project="Grace", score=110, ended="2026-12-12T10:00:00+08:00")
        now = timeutil.now_local()
        retention.set_keep_options(self.conn, period_types=["day"], breakthroughs=True, daily_best=True)
        labels, plan = self._labels(now=now)
        self.assertEqual(set(labels), {g1, g2, g3, g4, g5})
        self.assertEqual(labels[g1], ["day_best", "pb_breakthrough", "daily_best_lock"])
        self.assertEqual(labels[g2], [])
        self.assertEqual(labels[g3], ["worst", "day_worst"])
        self.assertEqual(labels[g4], ["best", "day_best", "pb_breakthrough", "daily_best_lock"])
        self.assertEqual(labels[g5], ["day_worst"])
        self.assertEqual(plan["counts"]["kept"], 4)
        self.assertEqual(plan["counts"]["to_clean"], 1)
        self.assertEqual(plan["counts"]["extra_kept"], 2)

        # 只停额外两项：仍被日极值保护的 g1/g4 不丢保护，也不删除任何录像。
        res1 = retention.set_keep_options(self.conn, breakthroughs=False, daily_best=False)
        self.assertEqual(res1["cleaned"], [])
        labels1, plan1 = self._labels(now=now)
        self.assertEqual(labels1[g1], ["day_best"])
        self.assertEqual(labels1[g4], ["best", "day_best"])
        self.assertEqual(plan1["counts"]["pb_breakthrough"], 0)
        self.assertEqual(plan1["counts"]["daily_best_lock"], 0)
        self.assertEqual(plan1["counts"]["extra_kept"], 0)
        self.assertEqual(plan1["counts"]["kept"], 4)
        self.assertEqual(plan1["counts"]["period_kept"], 4)
        row1 = self.conn.execute("SELECT video_state, cleanup_after FROM rounds WHERE id = ?", (g1,)).fetchone()
        self.assertEqual(row1["video_state"], "available")
        self.assertIsNone(row1["cleanup_after"])
        self.assertEqual(set(self._video_states().values()), {"available"})

        # 再停日极值：g1(100) 与 g5(110) 失去保护，只进入缓冲期，本次不删除。
        res2 = retention.set_keep_options(self.conn, period_types=[])
        self.assertEqual(res2["cleaned"], [])
        labels2, plan2 = self._labels(now=now)
        self.assertEqual(labels2[g1], [])
        self.assertEqual(labels2[g2], [])
        self.assertEqual(labels2[g5], [])
        self.assertEqual(labels2[g3], ["worst"])
        self.assertEqual(labels2[g4], ["best"])
        self.assertEqual(plan2["counts"]["kept"], 2)
        self.assertEqual(plan2["counts"]["to_clean"], 3)
        self.assertEqual(plan2["counts"]["period_kept"], 0)
        rows = {int(r["id"]): r for r in self.conn.execute("SELECT id, video_state, cleanup_after FROM rounds")}
        for rid in (g1, g2, g5):
            self.assertEqual(rows[rid]["video_state"], "available")
            self.assertTrue(rows[rid]["cleanup_after"])
        for rid in (g3, g4):
            self.assertEqual(rows[rid]["video_state"], "available")
            self.assertIsNone(rows[rid]["cleanup_after"])
        self.assertEqual(set(self._video_states().values()), {"available"})

        # 缓冲期内改回：重新开启突破+每日最佳，g1 恢复保护（缓冲期清零）；越过原到期时间也不会被删。
        res3 = retention.set_keep_options(self.conn, breakthroughs=True, daily_best=True)
        self.assertEqual(res3["cleaned"], [])
        labels3, plan3 = self._labels(now=now)
        self.assertEqual(labels3[g1], ["pb_breakthrough", "daily_best_lock"])
        self.assertEqual(labels3[g3], ["worst"])
        self.assertEqual(labels3[g4], ["best", "pb_breakthrough", "daily_best_lock"])
        self.assertEqual(labels3[g5], [])
        self.assertEqual(plan3["counts"]["kept"], 3)
        self.assertEqual(plan3["counts"]["to_clean"], 2)
        self.assertEqual(plan3["counts"]["extra_kept"], 2)
        rows3 = {int(r["id"]): r for r in self.conn.execute("SELECT id, video_state, cleanup_after FROM rounds")}
        self.assertEqual(rows3[g1]["video_state"], "available")
        self.assertIsNone(rows3[g1]["cleanup_after"])
        self.assertTrue(rows3[g2]["cleanup_after"])
        self.assertTrue(rows3[g5]["cleanup_after"])
        out = retention.apply(self.conn, now=now + timedelta(hours=2))
        self.assertEqual({x["round_id"] for x in out["cleaned"]}, {g2, g5})
        states = self._video_states()
        for rid in (g1, g3, g4):
            self.assertEqual(states[rid], "available")
        for rid in (g2, g5):
            self.assertEqual(states[rid], "removed")

    def test_enabling_options_rescues_rounds_whose_cleanup_after_already_passed(self):
        self._ready(mode="extremes", grace="1")
        r_worst = self.add_round("rs:worst", project="Rescue", score=50, ended="2026-12-11T09:00:00+08:00")
        r_pb = self.add_round("rs:pb", project="Rescue", score=100, ended="2026-12-11T10:00:00+08:00")
        r_day1 = self.add_round("rs:day1", project="Rescue", score=105, ended="2026-12-11T11:00:00+08:00")
        r_best = self.add_round("rs:best", project="Rescue", score=120, ended="2026-12-12T10:00:00+08:00")
        r_daily = self.add_round("rs:daily", project="Rescue", score=110, ended="2026-12-13T10:00:00+08:00")
        r_extra = self.add_round("rs:extra", project="Rescue", score=60, ended="2026-12-13T10:10:00+08:00")
        now = timeutil.now_local()
        # 未开额外选项：r_pb / r_day1 / r_daily / r_extra 都是普通可清理局，先 apply 一次生成缓冲期。
        retention.apply(self.conn, now=now)
        rows = {int(r["id"]): r for r in self.conn.execute("SELECT id, cleanup_after, video_state FROM rounds")}
        for rid in (r_pb, r_day1, r_daily, r_extra):
            self.assertEqual(rows[rid]["video_state"], "available")
            self.assertTrue(rows[rid]["cleanup_after"])
        # 模拟休眠/停机后缓冲期已过（尚未执行清理）：r_pb/r_day1 已到期。
        past = (now - timedelta(hours=2)).isoformat(timespec="seconds")
        self._set_cleanup_after(r_pb, past)
        self._set_cleanup_after(r_day1, past)
        # 开启历史突破：apply 先按新设置算保护再考虑清理；已到期的 r_pb(100) 与 r_day1(105) 被救回，不删除。
        res = retention.set_keep_options(self.conn, breakthroughs=True)
        self.assertEqual(res["cleaned"], [])
        labels, plan = self._labels(now=now)
        self.assertEqual(labels[r_pb], ["pb_breakthrough"])
        self.assertEqual(labels[r_day1], ["pb_breakthrough"])  # 105 是突破；不是全局最高/最低
        self.assertEqual(labels[r_daily], [])  # 110 < 120 不是突破；每日最佳尚未开启
        rows2 = {int(r["id"]): r for r in self.conn.execute("SELECT id, video_state, cleanup_after, auto_keep FROM rounds")}
        for rid in (r_pb, r_day1):
            self.assertEqual(rows2[rid]["video_state"], "available")
            self.assertIsNone(rows2[rid]["cleanup_after"])
            self.assertEqual(json.loads(rows2[rid]["auto_keep"]), ["pb_breakthrough"])
        self.assertEqual(rows2[r_daily]["video_state"], "available")
        self.assertTrue(rows2[r_daily]["cleanup_after"])
        self.assertEqual(rows2[r_extra]["video_state"], "available")
        # 再把 r_daily(day3 最高 110) 的缓冲期改成已过，开启每日项目最佳：它被救回，不删除。
        self._set_cleanup_after(r_daily, past)
        res2 = retention.set_keep_options(self.conn, daily_best=True)
        self.assertEqual(res2["cleaned"], [])
        rows3 = {int(r["id"]): r for r in self.conn.execute("SELECT id, video_state, cleanup_after, auto_keep FROM rounds")}
        self.assertEqual(rows3[r_daily]["video_state"], "available")
        self.assertIsNone(rows3[r_daily]["cleanup_after"])
        self.assertEqual(json.loads(rows3[r_daily]["auto_keep"]), ["daily_best_lock"])
        self.assertEqual(rows3[r_extra]["video_state"], "available")
        # 越过缓冲期后，只有仍未命中任何规则的 r_extra 被清理；被规则保护的局继续保留。
        out = retention.apply(self.conn, now=now + timedelta(hours=3))
        self.assertEqual({x["round_id"] for x in out["cleaned"]}, {r_extra})
        states = self._video_states()
        for rid in (r_worst, r_pb, r_day1, r_best, r_daily):
            self.assertEqual(states[rid], "available")
        self.assertEqual(states[r_extra], "removed")

    def test_counts_keys_exist_in_all_modes_and_all_mode_still_keeps_everything(self):
        self._ready(mode="all", grace="1")
        a = self.add_round("cm:a", project="Modes", score=100, ended="2026-12-11T10:00:00+08:00")
        b = self.add_round("cm:b", project="Modes", score=50, ended="2026-12-11T10:10:00+08:00")
        c = self.add_round("cm:c", project="Modes", score=80, ended="2026-12-12T10:00:00+08:00")
        now = timeutil.now_local()
        retention.set_keep_options(self.conn, breakthroughs=True, daily_best=True)
        for mode in ("extremes", "extremes_recent", "all"):
            plan = retention.classify(self.conn, mode=mode, now=now)
            for key in ("pb_breakthrough", "daily_best_lock", "extra_kept"):
                self.assertIn(key, plan["counts"])
                self.assertIsInstance(plan["counts"][key], int)
            self.assertIn("keep_breakthroughs", plan)
            self.assertIn("keep_daily_best", plan)
            self.assertTrue(plan["keep_breakthroughs"])
            self.assertTrue(plan["keep_daily_best"])
        # a=100 是首条纪录/当日最佳/全局最高；b=50 是最低；c=80 是第二日每日最佳但不是突破。
        all_plan = retention.classify(self.conn, mode="all", now=now)
        self.assertEqual(all_plan["counts"]["all"], 3)
        self.assertEqual(all_plan["counts"]["kept"], 0)  # 旧语义保持：mode=all 不把任何局计入 kept
        self.assertEqual(all_plan["counts"]["pb_breakthrough"], 1)
        self.assertEqual(all_plan["counts"]["daily_best_lock"], 2)
        self.assertEqual(all_plan["counts"]["extra_kept"], 2)  # 命中局去重数，不是净新增：a 已有 best 仍计入
        self.assertEqual({x["state"] for x in all_plan["items"]}, {"keep_all"})
        self.assertTrue(all(x["will_keep"] for x in all_plan["items"]))
        out = retention.apply(self.conn, now=now + timedelta(days=5))
        self.assertEqual(out["cleaned"], [])
        self.assertEqual(self._video_states(), {a: "available", b: "available", c: "available"})


class ExtraRetentionApiTests(ExtraKeepHelpers, TempDataCase):
    """保留选项 API：bootstrap 两键、options 校验/单次 apply、preview 草稿、choose 首次单事务、hydrate。"""

    def test_bootstrap_includes_both_new_settings_and_old_rows_default_off(self):
        status, boot = service.api_bootstrap(self.conn)
        self.assertEqual(status, 200)
        self.assertEqual(boot["settings"]["retention_keep_breakthroughs"], "0")
        self.assertEqual(boot["settings"]["retention_keep_daily_best"], "0")
        # 模拟旧库还没写入这两行设置：读取仍按关闭处理，bootstrap 返回默认值；init_db 幂等补齐且保留已有值。
        self.conn.execute("DELETE FROM settings WHERE key IN ('retention_keep_breakthroughs', 'retention_keep_daily_best')")
        self.conn.commit()
        self.assertIsNone(db.get_setting(self.conn, "retention_keep_breakthroughs"))
        self.assertIsNone(db.get_setting(self.conn, "retention_keep_daily_best"))
        self.assertEqual(retention.keep_extras(self.conn), {"breakthroughs": False, "daily_best": False})
        rid = self.add_round("old:1", project="OldSettings", score=100, ended="2026-12-11T10:00:00+08:00")
        plan = retention.classify(self.conn, now=timeutil.now_local())
        # 该测试项目只有这一局：按既有极值口径它同时是最高与最低。
        self.assertEqual({x["round_id"]: x["reasons"] for x in plan["items"]}[rid], ["best", "worst"])
        self.assertEqual(plan["counts"]["pb_breakthrough"], 0)
        self.assertEqual(plan["counts"]["daily_best_lock"], 0)
        status, boot2 = service.api_bootstrap(self.conn)
        self.assertEqual(boot2["settings"]["retention_keep_breakthroughs"], "0")
        self.assertEqual(boot2["settings"]["retention_keep_daily_best"], "0")
        db.init_db()
        self.assertEqual(db.get_setting(self.conn, "retention_keep_breakthroughs"), "0")
        self.assertEqual(db.get_setting(self.conn, "retention_keep_daily_best"), "0")
        db.set_setting(self.conn, "retention_keep_breakthroughs", "1")
        self.conn.execute("DELETE FROM settings WHERE key = 'retention_keep_daily_best'")
        self.conn.commit()
        db.init_db()
        self.assertEqual(db.get_setting(self.conn, "retention_keep_breakthroughs"), "1")
        self.assertEqual(db.get_setting(self.conn, "retention_keep_daily_best"), "0")

    def test_options_endpoint_saves_applies_and_rejects_invalid_without_changes(self):
        self._ready(mode="extremes", grace="1")
        r50 = self.add_round("op:50", project="Opt", score=50, ended="2026-12-21T10:00:00+08:00")
        r80 = self.add_round("op:80", project="Opt", score=80, ended="2026-12-21T10:10:00+08:00")
        r60 = self.add_round("op:60", project="Opt", score=60, ended="2026-12-21T10:20:00+08:00")
        r100 = self.add_round("op:100", project="Opt", score=100, ended="2026-12-21T10:30:00+08:00")
        r100tie = self.add_round("op:100tie", project="Opt", score=100, ended="2026-12-21T10:40:00+08:00")
        r120 = self.add_round("op:120", project="Opt", score=120, ended="2026-12-22T10:00:00+08:00")

        # 只开历史突破：50/80/100/120 是突破；60 与晚到同分 100 仍可清理。
        # options 写入多个选项后只 apply 一次（此处单字段也确认只调用一次）。
        calls = []
        real_apply = retention.apply

        def spy_apply(conn, *args, **kwargs):
            calls.append(dict(kwargs))
            return real_apply(conn, *args, **kwargs)

        with mock.patch.object(retention, "apply", side_effect=spy_apply):
            status, p1 = service.api_retention_options(self.conn, {"breakthroughs": True})
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0], {"commit": False})
        self.assertEqual(status, 200)
        self.assertTrue(p1["ok"])
        self.assertEqual(p1["keep_periods"], [])
        self.assertTrue(p1["keep_breakthroughs"])
        self.assertFalse(p1["keep_daily_best"])
        self.assertEqual(db.get_setting(self.conn, "retention_keep_breakthroughs"), "1")
        self.assertEqual(db.get_setting(self.conn, "retention_keep_daily_best"), "0")
        self.assertEqual(p1["counts"], {
            "best": 1, "worst": 1, "recent": 0, "pinned": 0, "held": 0, "to_clean": 2, "kept": 4, "all": 6,
            "period_kept": 0, "pb_breakthrough": 4, "daily_best_lock": 0, "extra_kept": 4,
        })
        rows = {int(r["id"]): r for r in self.conn.execute("SELECT id, auto_keep, cleanup_after, video_state FROM rounds")}
        self.assertEqual(rows[r80]["auto_keep"], json.dumps(["pb_breakthrough"]))
        self.assertEqual(rows[r60]["auto_keep"], "[]")
        self.assertEqual(rows[r100tie]["auto_keep"], "[]")
        self.assertIsNone(rows[r80]["cleanup_after"])
        self.assertTrue(rows[r60]["cleanup_after"])
        self.assertTrue(rows[r100tie]["cleanup_after"])
        self.assertEqual(set(self._video_states().values()), {"available"})

        # 再开每日最佳（只传 daily_best，历史突破保持开启）：day1 100(最早同分)、day2 120。
        status, p2 = service.api_retention_options(self.conn, {"daily_best": True})
        self.assertEqual(status, 200)
        self.assertTrue(p2["keep_breakthroughs"])
        self.assertTrue(p2["keep_daily_best"])
        self.assertEqual(p2["keep_periods"], [])
        self.assertEqual(db.get_setting(self.conn, "retention_keep_day"), "0")
        self.assertEqual(p2["counts"]["pb_breakthrough"], 4)
        self.assertEqual(p2["counts"]["daily_best_lock"], 2)
        self.assertEqual(p2["counts"]["extra_kept"], 4)
        self.assertEqual(p2["counts"]["kept"], 4)
        self.assertEqual(p2["counts"]["to_clean"], 2)
        status, ret = service.api_retention(self.conn, {})
        self.assertEqual(status, 200)
        self.assertTrue(ret["keep_breakthroughs"])
        self.assertTrue(ret["keep_daily_best"])
        self.assertEqual(ret["counts"]["extra_kept"], 4)
        self.assertTrue(ret["preview"]["keep_breakthroughs"])
        self.assertTrue(ret["preview"]["keep_daily_best"])
        self.assertEqual(ret["preview"]["counts"]["daily_best_lock"], 2)
        self.assertIn("periodic", ret)

        # 再开周/日极值：day1 最高 100/最低 50，day2 120 同时最高最低 → period_kept 3。
        status, p3 = service.api_retention_options(self.conn, {"periods": ["day"]})
        self.assertEqual(status, 200)
        self.assertEqual(p3["keep_periods"], ["day"])
        self.assertTrue(p3["keep_breakthroughs"])
        self.assertTrue(p3["keep_daily_best"])
        self.assertEqual(db.get_setting(self.conn, "retention_keep_day"), "1")
        self.assertEqual(p3["counts"]["period_kept"], 3)
        self.assertEqual(p3["counts"]["pb_breakthrough"], 4)
        self.assertEqual(p3["counts"]["daily_best_lock"], 2)
        self.assertEqual(p3["counts"]["extra_kept"], 4)
        self.assertEqual(p3["counts"]["kept"], 4)
        self.assertEqual(p3["counts"]["to_clean"], 2)

        # 显式全部关闭：options 立即重算但不删除（只进缓冲期）。
        status, p4 = service.api_retention_options(self.conn, {"breakthroughs": False, "daily_best": False, "periods": []})
        self.assertEqual(status, 200)
        self.assertEqual(p4["cleaned"], [])
        self.assertEqual(p4["keep_periods"], [])
        self.assertFalse(p4["keep_breakthroughs"])
        self.assertFalse(p4["keep_daily_best"])
        self.assertEqual(p4["counts"]["kept"], 2)
        self.assertEqual(p4["counts"]["to_clean"], 4)
        self.assertEqual(p4["counts"]["pb_breakthrough"], 0)
        self.assertEqual(p4["counts"]["daily_best_lock"], 0)
        self.assertEqual(p4["counts"]["extra_kept"], 0)
        self.assertEqual(p4["counts"]["period_kept"], 0)
        for key in ("retention_keep_day", "retention_keep_week", "retention_keep_month",
                    "retention_keep_breakthroughs", "retention_keep_daily_best"):
            self.assertEqual(db.get_setting(self.conn, key), "0")
        rows = {int(r["id"]): r for r in self.conn.execute("SELECT id, video_state, cleanup_after FROM rounds")}
        self.assertEqual(set(self._video_states().values()), {"available"})
        for rid in (r60, r80, r100, r100tie):
            self.assertTrue(rows[rid]["cleanup_after"])
        for rid in (r50, r120):
            self.assertIsNone(rows[rid]["cleanup_after"])

        # 非法输入：400、不改任何设置、不改对局状态（含部分合法+部分非法的原子拒绝）。
        before_settings = {r["key"]: r["value"] for r in self.conn.execute("SELECT key, value FROM settings")}
        before_rows = [tuple(r) for r in self.conn.execute("SELECT id, auto_keep, cleanup_after, video_state FROM rounds ORDER BY id")]
        invalid_bodies = [
            {},
            {"foo": 1},
            {"breakthroughs": 1},
            {"daily_best": "1"},
            {"breakthroughs": True, "daily_best": 0},
            {"periods": "day"},
            {"periods": ["day", "year"]},
            {"periods": None},
            {"periods": [1]},
            {"breakthroughs": None},
        ]
        for body in invalid_bodies:
            status, payload = service.api_retention_options(self.conn, body)
            self.assertEqual(status, 400, body)
            self.assertFalse(payload["ok"], body)
        status, payload = service.api_retention_options(self.conn, [])
        self.assertEqual(status, 400)
        self.assertFalse(payload["ok"])
        self.assertEqual({r["key"]: r["value"] for r in self.conn.execute("SELECT key, value FROM settings")}, before_settings)
        self.assertEqual(
            [tuple(r) for r in self.conn.execute("SELECT id, auto_keep, cleanup_after, video_state FROM rounds ORDER BY id")],
            before_rows,
        )

        # 选项接口只写选项：不改 retention_mode / retention_confirmed。
        db.set_setting(self.conn, "retention_mode", "extremes_recent")
        db.set_setting(self.conn, "retention_confirmed", "0")
        self.conn.commit()
        status, p5 = service.api_retention_options(self.conn, {"breakthroughs": True})
        self.assertEqual(status, 200)
        self.assertEqual(db.get_setting(self.conn, "retention_mode"), "extremes_recent")
        self.assertEqual(db.get_setting(self.conn, "retention_confirmed"), "0")
        self.assertEqual(db.get_setting(self.conn, "retention_keep_breakthroughs"), "1")
        self.assertFalse(p5["confirmed"])

        # 兼容旧 /api/retention/periodic：只写周期，不动额外开关。
        retention.set_keep_options(self.conn, breakthroughs=False, daily_best=False)
        status, per = service.api_retention_periodic(self.conn, {"periods": ["week"]})
        self.assertEqual(status, 200)
        self.assertEqual(per["keep_periods"], ["week"])
        self.assertEqual(db.get_setting(self.conn, "retention_keep_week"), "1")
        self.assertEqual(db.get_setting(self.conn, "retention_keep_day"), "0")
        self.assertEqual(db.get_setting(self.conn, "retention_keep_breakthroughs"), "0")
        self.assertEqual(db.get_setting(self.conn, "retention_keep_daily_best"), "0")

    def test_preview_draft_options_do_not_persist_and_empty_query_means_none(self):
        self._ready(mode="extremes", grace="1")
        r50 = self.add_round("pv:50", project="Prev", score=50, ended="2026-12-21T10:00:00+08:00")
        r80 = self.add_round("pv:80", project="Prev", score=80, ended="2026-12-21T10:10:00+08:00")
        r60 = self.add_round("pv:60", project="Prev", score=60, ended="2026-12-21T10:20:00+08:00")
        r100 = self.add_round("pv:100", project="Prev", score=100, ended="2026-12-21T10:30:00+08:00")
        r100tie = self.add_round("pv:100tie", project="Prev", score=100, ended="2026-12-21T10:40:00+08:00")
        r120 = self.add_round("pv:120", project="Prev", score=120, ended="2026-12-22T10:00:00+08:00")
        fresh_settings = {r["key"]: r["value"] for r in self.conn.execute("SELECT key, value FROM settings")}
        fresh_rows = [tuple(r) for r in self.conn.execute("SELECT id, auto_keep, cleanup_after, video_state FROM rounds ORDER BY id")]

        status, p = service.api_retention_preview(self.conn, {
            "mode": "extremes", "periods": "", "breakthroughs": "1", "daily_best": "0",
        })
        self.assertEqual(status, 200)
        self.assertTrue(p["ok"])
        self.assertEqual(p["keep_periods"], [])
        self.assertTrue(p["keep_breakthroughs"])
        self.assertFalse(p["keep_daily_best"])
        self.assertEqual(p["counts"]["pb_breakthrough"], 4)
        self.assertEqual(p["counts"]["daily_best_lock"], 0)
        self.assertEqual(p["counts"]["extra_kept"], 4)
        self.assertEqual(p["counts"]["kept"], 4)
        self.assertEqual(p["counts"]["to_clean"], 2)
        status, p2 = service.api_retention_preview(self.conn, {
            "mode": "extremes", "periods": "day,week", "breakthroughs": "0", "daily_best": "1",
        })
        self.assertEqual(status, 200)
        self.assertEqual(p2["keep_periods"], ["day", "week"])
        self.assertFalse(p2["keep_breakthroughs"])
        self.assertTrue(p2["keep_daily_best"])
        self.assertEqual(p2["counts"]["pb_breakthrough"], 0)
        self.assertEqual(p2["counts"]["daily_best_lock"], 2)  # r100, r120
        self.assertEqual(p2["counts"]["extra_kept"], 2)
        self.assertEqual(p2["counts"]["period_kept"], 3)  # r50,r100,r120（日/周重合）
        self.assertEqual(p2["counts"]["kept"], 3)
        self.assertEqual(p2["counts"]["to_clean"], 3)
        # 草稿只读：设置与对局行都没有被修改；preview() 也不写设置。
        self.assertEqual({r["key"]: r["value"] for r in self.conn.execute("SELECT key, value FROM settings")}, fresh_settings)
        self.assertEqual(
            [tuple(r) for r in self.conn.execute("SELECT id, auto_keep, cleanup_after, video_state FROM rounds ORDER BY id")],
            fresh_rows,
        )
        self.assertEqual(retention.keep_periods(self.conn), [])
        self.assertEqual(retention.keep_extras(self.conn), {"breakthroughs": False, "daily_best": False})
        draft = retention.preview(self.conn, "extremes", keep_period_types=[], keep_breakthroughs=True, keep_daily_best=False)
        self.assertEqual(draft["counts"]["pb_breakthrough"], 4)
        self.assertEqual(retention.keep_extras(self.conn), {"breakthroughs": False, "daily_best": False})

        # 已保存 month + 突破开启：省略参数时沿用已保存值。
        retention.set_keep_options(self.conn, period_types=["month"], breakthroughs=True, daily_best=False)
        status, p3 = service.api_retention_preview(self.conn, {"mode": "extremes"})
        self.assertEqual(status, 200)
        self.assertEqual(p3["keep_periods"], ["month"])
        self.assertTrue(p3["keep_breakthroughs"])
        self.assertFalse(p3["keep_daily_best"])
        self.assertEqual(p3["counts"]["pb_breakthrough"], 4)
        self.assertEqual(p3["counts"]["daily_best_lock"], 0)
        self.assertEqual(p3["counts"]["period_kept"], 2)  # 月 r50/r120
        self.assertEqual(p3["counts"]["kept"], 4)
        self.assertEqual(p3["counts"]["to_clean"], 2)
        # 显式传空串/0 才是草稿关闭：省略才沿用已保存值。
        status, p4 = service.api_retention_preview(self.conn, {
            "mode": "extremes", "periods": "", "breakthroughs": "0", "daily_best": "0",
        })
        self.assertEqual(status, 200)
        self.assertEqual(p4["keep_periods"], [])
        self.assertFalse(p4["keep_breakthroughs"])
        self.assertFalse(p4["keep_daily_best"])
        self.assertEqual(p4["counts"]["period_kept"], 0)
        self.assertEqual(p4["counts"]["extra_kept"], 0)
        self.assertEqual(p4["counts"]["kept"], 2)
        self.assertEqual(p4["counts"]["to_clean"], 4)
        # 显式空串的布尔参数也表示本次关闭，而不是回退到已保存的开启值。
        retention.set_keep_options(self.conn, breakthroughs=True, daily_best=True)
        status, p5 = service.api_retention_preview(self.conn, {
            "mode": "extremes", "periods": "", "breakthroughs": "", "daily_best": "",
        })
        self.assertEqual(status, 200)
        self.assertEqual(p5["keep_periods"], [])
        self.assertFalse(p5["keep_breakthroughs"])
        self.assertFalse(p5["keep_daily_best"])
        self.assertEqual(p5["counts"]["extra_kept"], 0)
        # 草稿后已保存值保持不变。
        self.assertEqual(db.get_setting(self.conn, "retention_keep_breakthroughs"), "1")
        self.assertEqual(db.get_setting(self.conn, "retention_keep_daily_best"), "1")
        self.assertEqual(retention.keep_periods(self.conn), ["month"])
        # POST 预览也接受原生布尔值；省略 periods 沿用已保存的 month。
        status, p6 = service.api_retention_preview(self.conn, {"mode": "extremes", "breakthroughs": True, "daily_best": False})
        self.assertEqual(status, 200)
        self.assertTrue(p6["keep_breakthroughs"])
        self.assertFalse(p6["keep_daily_best"])
        self.assertEqual(p6["keep_periods"], ["month"])
        # 非法参数 400 且不写设置。
        for q in (
            {"mode": "bogus"},
            {"mode": "extremes", "breakthroughs": "2"},
            {"mode": "extremes", "daily_best": "maybe"},
            {"mode": "extremes", "periods": "day,year"},
        ):
            status, payload = service.api_retention_preview(self.conn, q)
            self.assertEqual(status, 400, q)
            self.assertFalse(payload["ok"], q)
        self.assertEqual(db.get_setting(self.conn, "retention_keep_breakthroughs"), "1")
        self.assertEqual(db.get_setting(self.conn, "retention_keep_daily_best"), "1")

    def test_choose_first_run_is_single_transaction_single_apply_and_never_deletes_old_videos(self):
        self._ready(mode="extremes", confirmed=False, grace="0")
        c100 = self.add_round("ch:100", project="Choose", score=100, ended="2026-12-11T09:00:00+08:00")
        c105 = self.add_round("ch:105", project="Choose", score=105, ended="2026-12-11T10:00:00+08:00")
        c50 = self.add_round("ch:50", project="Choose", score=50, ended="2026-12-11T11:00:00+08:00")
        c120 = self.add_round("ch:120", project="Choose", score=120, ended="2026-12-12T10:00:00+08:00")
        c90 = self.add_round("ch:90", project="Choose", score=90, ended="2026-12-13T10:00:00+08:00")
        c80 = self.add_round("ch:80", project="Choose", score=80, ended="2026-12-14T10:00:00+08:00")
        # 中间局 20 不被任何规则保护（30 首局/当日最佳/最高；10 最低）；grace=0 时普通 apply 会当场清理它。
        m30 = self.add_round("ch:m30", project="Mid", score=30, ended="2026-12-11T09:00:00+08:00")
        m20 = self.add_round("ch:m20", project="Mid", score=20, ended="2026-12-11T10:00:00+08:00")
        m10 = self.add_round("ch:m10", project="Mid", score=10, ended="2026-12-11T11:00:00+08:00")

        # 非法输入：400 且任何设置都不改、不执行 apply、视频原样保留。
        invalid = [
            {"mode": "extremes", "breakthroughs": "yes"},
            {"mode": "bogus", "audio_source": "desktop", "periods": ["day"], "breakthroughs": True, "daily_best": True},
            {"mode": "extremes", "audio_source": "mic"},
            {"mode": "extremes", "periods": ["day", "year"]},
            {"mode": "extremes", "periods": "day"},
            {"mode": "extremes", "daily_best": 1},
            {"mode": "extremes", "periods": ["day"], "breakthroughs": True, "daily_best": "true"},
        ]
        for body in invalid:
            status, payload = service.api_retention_choose(self.conn, body)
            self.assertEqual(status, 400, body)
            self.assertFalse(payload["ok"], body)
        for key, expected in (
            ("retention_mode", "extremes"), ("retention_confirmed", "0"), ("capture_audio_source", "game"),
            ("retention_keep_day", "0"), ("retention_keep_week", "0"), ("retention_keep_month", "0"),
            ("retention_keep_breakthroughs", "0"), ("retention_keep_daily_best", "0"),
        ):
            self.assertEqual(db.get_setting(self.conn, key), expected, key)
        self.assertEqual(set(self._video_states().values()), {"available"})
        self.assertTrue(all(r["cleanup_after"] is None for r in self.conn.execute("SELECT cleanup_after FROM rounds")))

        # 首次保存：全部 settings 与 apply 在同一事务，只 apply 一次、只 commit 一次。
        spy_conn = _CommitSpy(self.conn)
        calls = []
        real_apply = retention.apply

        def spy_apply(conn, *args, **kwargs):
            other = db.connect()
            try:
                committed = {"pb": db.get_setting(other, "retention_keep_breakthroughs"), "mode": db.get_setting(other, "retention_mode")}
            finally:
                other.close()
            calls.append({
                "kwargs": dict(kwargs),
                "same_conn": {
                    "mode": db.get_setting(conn, "retention_mode"),
                    "confirmed": db.get_setting(conn, "retention_confirmed"),
                    "audio": db.get_setting(conn, "capture_audio_source"),
                    "day": db.get_setting(conn, "retention_keep_day"),
                    "pb": db.get_setting(conn, "retention_keep_breakthroughs"),
                    "daily": db.get_setting(conn, "retention_keep_daily_best"),
                },
                "other_conn_before_commit": committed,
            })
            return real_apply(conn, *args, **kwargs)

        with mock.patch.object(retention, "apply", side_effect=spy_apply):
            status, payload = service.api_retention_choose(spy_conn, {
                "mode": "extremes", "audio_source": "desktop", "periods": ["day"],
                "breakthroughs": True, "daily_best": True,
            })
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["kwargs"], {"commit": False, "allow_delete": False})
        self.assertEqual(calls[0]["same_conn"], {
            "mode": "extremes", "confirmed": "1", "audio": "desktop", "day": "1", "pb": "1", "daily": "1",
        })
        self.assertEqual(calls[0]["other_conn_before_commit"], {"pb": "0", "mode": "extremes"})  # 此时尚未提交
        self.assertEqual(spy_conn.commits, 1)
        self.assertEqual(spy_conn.rollbacks, 0)

        for key, expected in (
            ("retention_mode", "extremes"), ("retention_confirmed", "1"), ("capture_audio_source", "desktop"),
            ("retention_keep_day", "1"), ("retention_keep_week", "0"), ("retention_keep_month", "0"),
            ("retention_keep_breakthroughs", "1"), ("retention_keep_daily_best", "1"),
        ):
            self.assertEqual(db.get_setting(self.conn, key), expected, key)
        # 第一次 apply 不删除任何旧视频（即使 grace=0 且有未被规则保护的中间局）。
        self.assertEqual(payload["cleaned"], [])
        self.assertEqual(set(self._video_states().values()), {"available"})
        for x in self.conn.execute("SELECT uid FROM rounds"):
            self.assertTrue((paths.get_data_dir() / "media/clips" / f"{x['uid']}.mp4").is_file(), x["uid"])
        self.assertEqual(payload["counts"], {
            "best": 2, "worst": 2, "recent": 0, "pinned": 0, "held": 0, "to_clean": 1, "kept": 8, "all": 9,
            "period_kept": 7, "pb_breakthrough": 4, "daily_best_lock": 5, "extra_kept": 6,
        })
        stored = {int(r["id"]): json.loads(r["auto_keep"]) for r in self.conn.execute("SELECT id, auto_keep FROM rounds")}
        self.assertEqual(stored[c100], ["pb_breakthrough"])
        self.assertEqual(stored[c90], ["day_best", "day_worst", "daily_best_lock"])
        self.assertEqual(stored[c120], ["best", "day_best", "day_worst", "pb_breakthrough", "daily_best_lock"])
        self.assertEqual(stored[m20], [])
        m20_row = self.conn.execute("SELECT video_state, cleanup_after FROM rounds WHERE id = ?", (m20,)).fetchone()
        self.assertEqual(m20_row["video_state"], "available")
        self.assertTrue(m20_row["cleanup_after"])
        # 已保护局没有被写清理时间。
        for rid in (c100, c105, c50, c120, c90, c80, m30, m10):
            self.assertIsNone(self.conn.execute("SELECT cleanup_after FROM rounds WHERE id = ?", (rid,)).fetchone()["cleanup_after"])

    def test_non_first_mode_change_keeps_existing_options_and_explicit_flags_clear(self):
        self._ready(mode="extremes", grace="1")
        self.add_round("nf:1", project="NonFirst", score=100, ended="2026-12-11T10:00:00+08:00")
        self.add_round("nf:2", project="NonFirst", score=50, ended="2026-12-11T10:10:00+08:00")
        status, payload = service.api_retention_choose(self.conn, {
            "mode": "extremes", "audio_source": "desktop", "periods": ["day"],
            "breakthroughs": True, "daily_best": True,
        })
        self.assertEqual(status, 200)
        self.assertEqual(payload["keep_periods"], ["day"])
        self.assertEqual((db.get_setting(self.conn, "capture_audio_source"),
                          db.get_setting(self.conn, "retention_keep_breakthroughs"),
                          db.get_setting(self.conn, "retention_keep_daily_best"),
                          db.get_setting(self.conn, "retention_keep_day")), ("desktop", "1", "1", "1"))
        # 已确认后仅改 mode：省略的选项与录音来源都保持旧值，已开启的选项不会被关掉。
        calls = []
        real_apply = retention.apply

        def spy_apply(conn, *args, **kwargs):
            calls.append(dict(kwargs))
            return real_apply(conn, *args, **kwargs)

        with mock.patch.object(retention, "apply", side_effect=spy_apply):
            status, payload2 = service.api_retention_choose(self.conn, {"mode": "all"})
        self.assertEqual(status, 200)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0], {"commit": False, "allow_delete": True})
        self.assertEqual(db.get_setting(self.conn, "retention_mode"), "all")
        self.assertEqual(db.get_setting(self.conn, "capture_audio_source"), "desktop")
        self.assertEqual(db.get_setting(self.conn, "retention_keep_day"), "1")
        self.assertEqual(db.get_setting(self.conn, "retention_keep_breakthroughs"), "1")
        self.assertEqual(db.get_setting(self.conn, "retention_keep_daily_best"), "1")
        self.assertEqual(payload2["keep_periods"], ["day"])
        self.assertTrue(payload2["keep_breakthroughs"])
        self.assertTrue(payload2["keep_daily_best"])
        # 显式清除：[]/False 才关闭；省略的 audio_source 仍保持 desktop。
        status, payload3 = service.api_retention_choose(self.conn, {
            "mode": "extremes", "periods": [], "breakthroughs": False, "daily_best": False,
        })
        self.assertEqual(status, 200)
        self.assertEqual(db.get_setting(self.conn, "capture_audio_source"), "desktop")
        self.assertEqual(db.get_setting(self.conn, "retention_keep_day"), "0")
        self.assertEqual(db.get_setting(self.conn, "retention_keep_breakthroughs"), "0")
        self.assertEqual(db.get_setting(self.conn, "retention_keep_daily_best"), "0")
        self.assertEqual(db.get_setting(self.conn, "retention_mode"), "extremes")
        self.assertEqual(payload3["keep_periods"], [])
        self.assertFalse(payload3["keep_breakthroughs"])
        self.assertFalse(payload3["keep_daily_best"])

    def test_http_routes_for_options_preview_and_choose(self):
        import threading
        import time as time_mod

        self._ready(mode="extremes", grace="1")
        self.add_round("ht:50", project="Http", score=50, ended="2026-12-11T10:00:00+08:00")
        self.add_round("ht:100", project="Http", score=100, ended="2026-12-11T10:10:00+08:00")
        self.add_round("ht:120", project="Http", score=120, ended="2026-12-12T10:00:00+08:00")
        old_ref = service._server_ref
        with mock.patch.dict(os.environ, {"AIMLOG_PORT": "0"}):
            srv = service.create_server()
        port = srv.server_address[1]
        thread = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        base = f"http://127.0.0.1:{port}"
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

        def call(method, path, body=None):
            data = json.dumps(body).encode("utf-8") if body is not None else None
            req = urllib.request.Request(base + path, data=data, method=method)
            if data is not None:
                req.add_header("Content-Type", "application/json")
            try:
                with opener.open(req, timeout=10) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                return exc.code, json.loads(exc.read().decode("utf-8"))

        try:
            for _ in range(60):
                try:
                    status, _health = call("GET", "/api/health")
                    if status == 200:
                        break
                except (urllib.error.URLError, ConnectionError, OSError):
                    time_mod.sleep(0.05)
            else:
                self.fail("临时 HTTP 服务未启动")
            status, boot = call("GET", "/api/bootstrap")
            self.assertEqual(status, 200)
            self.assertEqual(boot["settings"]["retention_keep_breakthroughs"], "0")
            self.assertEqual(boot["settings"]["retention_keep_daily_best"], "0")
            # GET 草稿预览：periods 空串=无周期，breakthroughs=1、daily_best=0，不写设置。
            status, prev = call("GET", "/api/retention/preview?mode=extremes&periods=&breakthroughs=1&daily_best=0")
            self.assertEqual(status, 200)
            self.assertEqual(prev["keep_periods"], [])
            self.assertTrue(prev["keep_breakthroughs"])
            self.assertFalse(prev["keep_daily_best"])
            self.assertEqual(prev["counts"]["pb_breakthrough"], 3)
            self.assertEqual(prev["counts"]["daily_best_lock"], 0)
            self.assertEqual(prev["counts"]["extra_kept"], 3)
            self.assertEqual(prev["counts"]["kept"], 3)
            self.assertEqual(db.get_setting(self.conn, "retention_keep_breakthroughs"), "0")
            status, err = call("POST", "/api/retention/options", {"breakthroughs": 1})
            self.assertEqual(status, 400)
            self.assertFalse(err["ok"])
            self.assertEqual(db.get_setting(self.conn, "retention_keep_breakthroughs"), "0")
            status, saved = call("POST", "/api/retention/options", {"breakthroughs": True, "daily_best": True})
            self.assertEqual(status, 200)
            self.assertTrue(saved["ok"])
            self.assertTrue(saved["keep_breakthroughs"])
            self.assertTrue(saved["keep_daily_best"])
            self.assertEqual(saved["counts"]["pb_breakthrough"], 3)
            self.assertEqual(saved["counts"]["daily_best_lock"], 2)
            self.assertEqual(saved["counts"]["extra_kept"], 3)
            self.assertEqual(saved["counts"]["kept"], 3)
            self.assertEqual(db.get_setting(self.conn, "retention_keep_breakthroughs"), "1")
            self.assertEqual(db.get_setting(self.conn, "retention_keep_daily_best"), "1")
            status, ret = call("GET", "/api/retention")
            self.assertEqual(status, 200)
            self.assertTrue(ret["keep_breakthroughs"])
            self.assertTrue(ret["keep_daily_best"])
            self.assertEqual(ret["counts"]["pb_breakthrough"], 3)
            self.assertEqual(ret["counts"]["daily_best_lock"], 2)
            self.assertEqual(ret["counts"]["extra_kept"], 3)
            self.assertTrue(ret["preview"]["keep_breakthroughs"])
            self.assertTrue(ret["preview"]["keep_daily_best"])
            # 已保存为开启时，明确传 0/空串仍表示本次草稿关闭；省略才用已保存值。
            status, prev2 = call("GET", "/api/retention/preview?mode=extremes&periods=&breakthroughs=0&daily_best=0")
            self.assertEqual(status, 200)
            self.assertEqual(prev2["keep_periods"], [])
            self.assertFalse(prev2["keep_breakthroughs"])
            self.assertFalse(prev2["keep_daily_best"])
            self.assertEqual(prev2["counts"]["extra_kept"], 0)
            self.assertEqual(prev2["counts"]["kept"], 2)
            status, prev3 = call("GET", "/api/retention/preview?mode=extremes&breakthroughs=&daily_best=")
            self.assertEqual(status, 200)
            self.assertFalse(prev3["keep_breakthroughs"])
            self.assertFalse(prev3["keep_daily_best"])
            status, prev4 = call("GET", "/api/retention/preview?mode=extremes")
            self.assertEqual(status, 200)
            self.assertTrue(prev4["keep_breakthroughs"])
            self.assertTrue(prev4["keep_daily_best"])
            self.assertEqual(prev4["counts"]["extra_kept"], 3)
            # POST /api/retention/choose 路由与原生布尔值。
            status, chosen = call("POST", "/api/retention/choose", {"mode": "extremes", "breakthroughs": False, "daily_best": False})
            self.assertEqual(status, 200)
            self.assertFalse(chosen["keep_breakthroughs"])
            self.assertFalse(chosen["keep_daily_best"])
            self.assertEqual(db.get_setting(self.conn, "retention_keep_breakthroughs"), "0")
            self.assertEqual(db.get_setting(self.conn, "retention_keep_daily_best"), "0")
        finally:
            srv.shutdown()
            srv.server_close()
            thread.join(timeout=5)
            service._server_ref = old_ref

    def test_hydrate_rounds_extracts_period_and_extra_keep(self):
        self._ready(mode="extremes", grace="1")
        h1 = self.add_round("hy:1", project="Hydrate", score=50, ended="2026-12-11T09:00:00+08:00")
        h2 = self.add_round("hy:2", project="Hydrate", score=80, ended="2026-12-11T10:00:00+08:00")
        h3 = self.add_round("hy:3", project="Hydrate", score=100, ended="2026-12-11T11:00:00+08:00")
        h4 = self.add_round("hy:4", project="Hydrate", score=120, ended="2026-12-12T10:00:00+08:00")
        retention.set_keep_options(self.conn, period_types=["day"], breakthroughs=True, daily_best=True)
        expected = {
            h1: ["worst", "day_worst", "pb_breakthrough"],
            h2: ["pb_breakthrough"],
            h3: ["day_best", "pb_breakthrough", "daily_best_lock"],
            h4: ["best", "day_best", "day_worst", "pb_breakthrough", "daily_best_lock"],
        }
        stored = {int(r["id"]): json.loads(r["auto_keep"]) for r in self.conn.execute("SELECT id, auto_keep FROM rounds")}
        self.assertEqual(stored, expected)
        rows = {x["id"]: x for x in analytics.query_rounds(self.conn, project_id=self._project_id("Hydrate"))}
        self.assertEqual(set(rows), {h1, h2, h3, h4})
        self.assertEqual((rows[h1]["period_keep"], rows[h1]["extra_keep"], rows[h1]["auto_keep"]),
                         (["day_worst"], ["pb_breakthrough"], expected[h1]))
        self.assertTrue(rows[h1]["is_worst"])
        self.assertFalse(rows[h1]["is_best"])
        self.assertEqual((rows[h2]["period_keep"], rows[h2]["extra_keep"], rows[h2]["auto_keep"]),
                         ([], ["pb_breakthrough"], ["pb_breakthrough"]))
        self.assertFalse(rows[h2]["is_best"])
        self.assertFalse(rows[h2]["is_worst"])
        self.assertEqual((rows[h3]["period_keep"], rows[h3]["extra_keep"], rows[h3]["auto_keep"]),
                         (["day_best"], ["pb_breakthrough", "daily_best_lock"], ["day_best", "pb_breakthrough", "daily_best_lock"]))
        self.assertEqual((rows[h4]["period_keep"], rows[h4]["extra_keep"], rows[h4]["auto_keep"]),
                         (["day_best", "day_worst"], ["pb_breakthrough", "daily_best_lock"], expected[h4]))
        self.assertTrue(rows[h4]["is_best"])
        self.assertFalse(rows[h4]["is_worst"])
        self.assertFalse(rows[h4]["favorite"])
        self.assertEqual(rows[h4]["project_name"], "Hydrate")
        self.assertEqual(rows[h4]["metrics"]["score"]["value"], 120.0)

        # 坏 JSON / 空值：不崩溃，按无存储原因处理；动态 best/worst 仍生效。
        self.conn.execute("UPDATE rounds SET auto_keep = ? WHERE id = ?", ("{not json", h2))
        self.conn.execute("UPDATE rounds SET auto_keep = ? WHERE id = ?", ("", h1))
        self.conn.commit()
        d_bad = analytics.get_round(self.conn, h2)
        self.assertEqual((d_bad["period_keep"], d_bad["extra_keep"], d_bad["auto_keep"]), ([], [], []))
        self.assertFalse(d_bad["is_best"])
        self.assertFalse(d_bad["is_worst"])
        d_empty = analytics.get_round(self.conn, h1)
        self.assertEqual((d_empty["period_keep"], d_empty["extra_keep"], d_empty["auto_keep"]), ([], [], ["worst"]))
        self.assertTrue(d_empty["is_worst"])
        self.conn.execute("UPDATE rounds SET auto_keep = 'null' WHERE id = ?", (h1,))
        self.conn.commit()
        self.assertEqual(analytics.get_round(self.conn, h1)["auto_keep"], ["worst"])

        # 存储里的重复/未知/旧原因不混入 extra_keep；period_keep 只取周期前缀；auto_keep 合并去重。
        mixed = ["best", "pb_breakthrough", "pb_breakthrough", "daily_best_lock", "day_best",
                 "recent", "week_worst", "junk", 7]
        self.conn.execute("UPDATE rounds SET auto_keep = ? WHERE id = ?", (json.dumps(mixed), h2))
        self.conn.commit()
        d_mixed = analytics.get_round(self.conn, h2)
        self.assertEqual(d_mixed["period_keep"], ["day_best", "week_worst"])
        self.assertEqual(d_mixed["extra_keep"], ["pb_breakthrough", "daily_best_lock"])
        self.assertEqual(d_mixed["auto_keep"], ["day_best", "week_worst", "pb_breakthrough", "daily_best_lock"])
        self.assertFalse(d_mixed["is_best"])  # 动态 best/worst 由当前分数重算，不采信存储的旧 "best"

        # 动态新增的最高分即使还没 apply（stored auto_keep='[]'），也要合并进 auto_keep。
        h5 = self.add_round("hy:5", project="Hydrate", score=200, ended="2026-12-13T10:00:00+08:00")
        d_new = analytics.get_round(self.conn, h5)
        self.assertEqual(d_new["auto_keep"], ["best"])
        self.assertTrue(d_new["is_best"])
        self.assertFalse(d_new["is_worst"])
        self.assertEqual(d_new["extra_keep"], [])
        self.assertEqual(d_new["period_keep"], [])


class ConclusionFirstReviewTests(unittest.TestCase):
    """AI 复盘结论优先：提示词、输出上限与界面折叠。"""

    ROOT = Path(__file__).resolve().parents[1]

    @classmethod
    def setUpClass(cls):
        cls.js = (cls.ROOT / "界面资源" / "界面.js").read_text(encoding="utf-8")
        cls.css = (cls.ROOT / "界面资源" / "样式.css").read_text(encoding="utf-8")
        cls.html = (cls.ROOT / "界面资源" / "首页.html").read_text(encoding="utf-8")

    @staticmethod
    def _js_fn(js, name, next_name):
        start = js.index("function " + name + "(")
        end = js.index("function " + next_name + "(", start)
        return js[start:end]

    def test_prompts_ask_for_conclusions_and_fewer_numbers(self):
        self.assertEqual((ai.PROMPT_VERSION, ai.GUIDE_PROMPT_VERSION), (4, 5))
        self.assertEqual((group_ai.GROUP_PROMPT_VERSION, group_ai.GROUP_GUIDE_PROMPT_VERSION), (2, 3))
        self.assertEqual(coach.PROMPT_VERSION, 2)

        ai_prompt = ai.SYSTEM_PROMPT
        self.assertIn("结论先行", ai_prompt)
        self.assertIn("数据从简", ai_prompt)
        self.assertIn("issues 最多 3 条", ai_prompt)
        self.assertIn("data_limits 最多 2 条", ai_prompt)
        self.assertNotIn("每个问题必须引用具体的击杀号", ai_prompt)
        for text in (ai.USER_INSTRUCTIONS, ai.GUIDE_USER_INSTRUCTIONS, ai.GUIDE_ADDENDUM):
            self.assertIn("结论先行", text)

        group_prompt = group_ai.GROUP_SYSTEM_PROMPT
        self.assertIn("结论先行", group_prompt)
        self.assertIn("findings：最多 4 条", group_prompt)
        self.assertIn("actions：最多 3 条", group_prompt)
        self.assertIn("不要按天报数", group_prompt)
        self.assertNotIn("findings 最多 8 条", group_prompt)
        for text in (group_ai.GROUP_USER_INSTRUCTIONS["selected"], group_ai.GROUP_USER_INSTRUCTIONS["period"], group_ai.GROUP_GUIDE_ADDENDUM):
            self.assertIn("结论先行", text)

        coach_prompt = coach.COACH_SYSTEM_PROMPT
        self.assertIn("结论先行", coach_prompt)
        self.assertIn("summary 2–3句、≤200字", coach_prompt)
        self.assertIn("focus 最多4条", coach_prompt)
        self.assertIn("结论先行", coach.COACH_USER_INSTRUCTIONS)

    def test_result_limits_keep_reports_short(self):
        single = ai.validate_result({
            "summary": "结论",
            "strengths": [{"title": f"好{i}", "evidence": "e"} for i in range(4)],
            "issues": [{"title": f"问题{i}", "severity": "high", "evidence": "e", "cause": "c", "fix": "f"} for i in range(5)],
            "drills": [{"name": f"练{i}", "how": "h", "metric": "m"} for i in range(5)],
            "data_limits": ["a", "b", "c"],
        })
        self.assertEqual(
            (len(single["strengths"]), len(single["issues"]), len(single["drills"]), len(single["data_limits"])),
            (2, 3, 3, 2),
        )
        grouped = group_ai.validate_group_result({
            "summary": "结论",
            "findings": [{"kind": "pattern", "title": f"发现{i}", "interpretation": "说明", "evidence": "e", "confidence": "medium"} for i in range(6)],
            "actions": [{"name": f"动作{i}", "how": "h", "metric": "m"} for i in range(5)],
            "data_limits": ["a", "b", "c", "d", "e"],
        })
        self.assertEqual((len(grouped["findings"]), len(grouped["actions"]), len(grouped["data_limits"])), (4, 3, 3))
        self.assertEqual(grouped["findings"][0]["interpretation"], "说明")
        coached = coach.validate_result({
            "summary": "结论",
            "checks": [],
            "focus": [{"title": f"重点{i}", "how": "h", "metric": "m"} for i in range(6)],
            "data_limits": ["a", "b", "c", "d", "e"],
        }, {"checklist": []})
        self.assertEqual((len(coached["focus"]), len(coached["data_limits"])), (4, 3))

    def test_report_render_keeps_conclusions_visible_and_folds_data(self):
        self.assertIn("function reviewDataHtml(", self.js)
        self.assertIn("function reviewLimitsHtml(", self.js)
        self.assertIn("function reviewStaleLabel(", self.js)
        self.assertIn("reviewStaleLabel(r)", self.js)
        self.assertIn('<details class="review-data"><summary>查看数据依据</summary>', self.js)
        self.assertIn('<details class="coach-limits review-limits">', self.js)
        self.assertNotIn('<details class="review-data" open', self.js)

        group_fn = self._js_fn(self.js, "groupReportBodyHtml", "groupReportCardHtml")
        self.assertIn("关键发现", group_fn)
        self.assertIn("reviewDataHtml(x.evidence)", group_fn)
        self.assertIn("reviewLimitsHtml('数据边界'", group_fn)
        self.assertNotIn('<span class="coach-label">证据</span>', group_fn)
        self.assertLess(group_fn.index('coach-label">解读'), group_fn.index("reviewDataHtml(x.evidence)"))

        single_fn = self._js_fn(self.js, "coachResultHtml", "updateCoachResult")
        self.assertIn("reviewDataHtml(x.evidence)", single_fn)
        self.assertIn("reviewLimitsHtml('这份复盘看不到什么'", single_fn)
        self.assertNotIn('<span class="coach-label">证据</span>', single_fn)
        issues_src = single_fn[single_fn.index("const issues ="):single_fn.index("const drills =")]
        self.assertLess(issues_src.index("怎么改"), issues_src.index("reviewDataHtml(x.evidence)"))

        check_fn = self._js_fn(self.js, "coachCheckHtml", "coachCompareReportBodyHtml")
        self.assertIn("reviewDataHtml(x.evidence)", check_fn)
        self.assertNotIn("<span>依据</span>", check_fn)
        self.assertLess(check_fn.index("下一步"), check_fn.index("reviewDataHtml(x.evidence)"))
        compare_fn = self._js_fn(self.js, "coachCompareReportBodyHtml", "currentCoachCompareReport")
        self.assertIn("reviewLimitsHtml('这份对照看不到什么'", compare_fn)

        self.assertIn(".review-data > summary", self.css)
        self.assertIn(".review-data[open] > summary::before", self.css)
        self.assertIn(".review-limits > summary", self.css)
        self.assertIn("border-left: 3px solid var(--accent)", self.css)
        versions = re.findall(r'/(?:样式\.css|界面\.js)\?v=([^"&]+)', self.html)
        self.assertEqual(versions, ["20261229-dailygoal", "20261229-dailygoal"])


class LongCopyContrastTests(unittest.TestCase):
    """重要长文可读性：正文/标签色阶、字号下限与资源版本同步。"""

    ROOT = Path(__file__).resolve().parents[1]

    @classmethod
    def setUpClass(cls):
        cls.css = (cls.ROOT / "界面资源" / "样式.css").read_text(encoding="utf-8")
        cls.html = (cls.ROOT / "界面资源" / "首页.html").read_text(encoding="utf-8")

    @staticmethod
    def _luminance(hex_color):
        h = hex_color.lstrip("#")
        channels = [int(h[i:i + 2], 16) / 255 for i in (0, 2, 4)]
        linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels]
        return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]

    @classmethod
    def _contrast(cls, fg, bg):
        a, b = sorted([cls._luminance(fg), cls._luminance(bg)], reverse=True)
        return (a + 0.05) / (b + 0.05)

    @classmethod
    def _tokens(cls, theme):
        if theme == "dark":
            block = re.search(r':root, \[data-theme="dark"\]\s*\{(.*?)\}', cls.css, re.S)
        else:
            block = re.search(r'\[data-theme="light"\]\s*\{(.*?)\}', cls.css, re.S)
        assert block is not None, f"未找到 {theme} 主题 token 块"
        return {k: v.strip() for k, v in re.findall(r"--([\w-]+):\s*([^;]+);", block.group(1))}

    @staticmethod
    def _block(css, selector):
        m = re.search(re.escape(selector) + r"\s*\{([^}]*)\}", css, re.S)
        assert m is not None, f"未找到样式块：{selector}"
        return m.group(1)

    @staticmethod
    def _font_size(block):
        m = re.search(r"(?:font-size|font):\s*([\d.]+)px", block)
        assert m is not None, f"未声明 font-size：{block[:80]}"
        return float(m.group(1))

    def test_body_tokens_meet_contrast_in_both_themes(self):
        # 正文比标题/粗体弱一档，但明显强于 muted/faint；深浅两套均需通过 AAA（7:1）。
        expectations = {
            "dark": {"card": "#151820", "card-2": "#11141B", "gradient": "#1D292C"},
            "light": {"card": "#FFFFFF", "card-2": "#F2F2EE", "gradient": "#F0E5E1"},
        }
        for theme, surfaces in expectations.items():
            tokens = self._tokens(theme)
            for name in ("body", "body-label", "text", "muted"):
                self.assertIn(name, tokens, f"{theme} 缺少 --{name}")
            for surface in ("card", "card-2", "gradient"):
                bg = surfaces[surface]
                self.assertGreaterEqual(self._contrast(tokens["body"], bg), 7.0, f"{theme}/{surface}: 正文未达 AAA")
                self.assertGreaterEqual(self._contrast(tokens["body-label"], bg), 7.0, f"{theme}/{surface}: 标签未达 AAA")
            self.assertLess(self._contrast(tokens["body"], surfaces["card-2"]), self._contrast(tokens["text"], surfaces["card-2"]))
            self.assertGreater(self._contrast(tokens["body"], surfaces["card-2"]), self._contrast(tokens["muted"], surfaces["card-2"]))

    def test_key_long_copy_uses_body_token_and_readable_typography(self):
        body_min_sizes = {
            ".coach-point": 13,
            ".coach-issue-row": 13,
            ".coach-drill": 13,
            ".group-finding": 13,
            ".coach-check-row": 13,
            ".coach-send-note": 13,
            ".summary-copy p": 14,
            ".setting-desc": 13,
            ".setting-row .desc": 12.5,
            ".info-box": 13,
            ".ro-desc": 13,
            ".retention-note": 13,
            ".retention-section-desc": 12.5,
            ".extra-keep-desc": 12.5,
            ".confirm-text": 13.5,
            ".guide-hero-summary": 14,
            ".guide-step-copy p": 13,
            ".guide-reflect-copy p": 13,
            ".guide-review-intro": 13,
            ".guide-source-note > pre": 13,
            ".guide-note ul": 13,
            ".daily-step-note": 12.5,
        }
        for selector, min_size in body_min_sizes.items():
            block = self._block(self.css, selector)
            self.assertIn("var(--body)", block, f"{selector} 未使用正文色")
            self.assertGreaterEqual(self._font_size(block), min_size, f"{selector} 字号偏小")
        for selector in (".coach-issue-row", ".coach-check-row"):
            block = self._block(self.css, selector)
            self.assertRegex(block, r"grid-template-columns:\s*50px", f"{selector} 标签列需留足宽度")
            self.assertRegex(block, r"line-height:\s*24px", f"{selector} 行高需固定 24px 以对齐标签")

        # 正文里的行标签、边界、脚注从 faint 提到可读的标签/次级色，不再低于 AA。
        for selector in (".coach-label", ".coach-check-row > span"):
            block = self._block(self.css, selector)
            self.assertIn("var(--body-label)", block)
            self.assertGreaterEqual(self._font_size(block), 12)
            self.assertRegex(block, r"font-weight:\s*600")
        limits = self._block(self.css, ".coach-limits")
        self.assertIn("var(--muted)", limits)
        self.assertNotIn("var(--faint)", limits)
        self.assertGreaterEqual(self._font_size(limits), 12)
        foot = self._block(self.css, ".coach-result-foot")
        self.assertIn("var(--muted)", foot)
        self.assertNotIn("var(--faint)", foot)
        self.assertGreaterEqual(self._font_size(foot), 11.5)

        # 标题/结论仍保持最高层级；元数据、标签、按钮不跟着正文提亮。
        summary = self._block(self.css, ".coach-summary")
        self.assertIn("var(--text)", summary)
        self.assertGreaterEqual(self._font_size(summary), 13.5)
        for selector in (".card-sub", ".coach-ai-tag", ".group-kind", ".group-confidence", ".tag-muted", ".chip"):
            block = self._block(self.css, selector)
            self.assertNotIn("var(--body)", block, f"{selector} 是元数据/标签，不应抢正文层级")
        note = self._block(self.css, ".note-box")
        self.assertIn("var(--warn)", note)
        self.assertNotIn("var(--body)", note)

    def test_resource_versions_and_token_definitions_synced(self):
        versions = re.findall(r'/(?:样式\.css|界面\.js)\?v=([^"&]+)', self.html)
        self.assertEqual(len(versions), 2, "首页应同时给样式与脚本带版本参数")
        self.assertEqual(len(set(versions)), 1, "样式与脚本资源版本应一致")
        self.assertEqual(len(re.findall(r"--body:", self.css)), 2, "--body 需同时定义在深浅主题")
        self.assertEqual(len(re.findall(r"--body-label:", self.css)), 2, "--body-label 需同时定义在深浅主题")


class AutoReviewUiTests(unittest.TestCase):
    """自动复盘页签与总览最近 AI 复盘报告卡：前端接线、深链、样式与资源版本。"""

    ROOT = Path(__file__).resolve().parents[1]

    @classmethod
    def setUpClass(cls):
        cls.js = (cls.ROOT / "界面资源" / "界面.js").read_text(encoding="utf-8")
        cls.css = (cls.ROOT / "界面资源" / "样式.css").read_text(encoding="utf-8")
        cls.html = (cls.ROOT / "界面资源" / "首页.html").read_text(encoding="utf-8")

    @staticmethod
    def _js_fn(js, name, next_name):
        start = js.index("function " + name + "(")
        end = js.index("function " + next_name + "(", start)
        return js[start:end]

    def test_overview_replaces_today_scored_with_latest_ai_report(self):
        self.assertNotIn("今日有效成绩", self.js)
        overview = self._js_fn(self.js, "renderOverview", "bindRoundTrigger")
        self.assertIn("/api/ai/latest-report", overview)
        self.assertIn("overviewAiCardHtml(latestData)", overview)
        row = overview[overview.index('<div class="stat-row">'):overview.index('<div class="ov-bottom">')]
        labels = ["今日局数", "今日时长", "本周新纪录", "累计与项目"]
        positions = [row.index(x) for x in labels]
        self.assertEqual(positions, sorted(positions), "六张统计卡顺序应为 今日→本周→累计→今日目标→AI 复盘")
        self.assertLess(row.index("累计与项目"), row.index("overviewDailyGoalCardHtml(goalsData?.goals || [])"))
        self.assertLess(row.index("overviewDailyGoalCardHtml(goalsData?.goals || [])"), row.index("overviewAiCardHtml(latestData)"))
        self.assertNotIn("待确认记录", row, "总览卡片行的待确认记录应已换成今日目标模块")
        self.assertNotIn("本周新纪录", row[:row.index("今日局数")])
        self.assertNotIn("今日有效成绩", row)
        self.assertIn("aiCard.addEventListener('click', open)", overview)
        self.assertIn("aiCard.addEventListener('keydown'", overview)
        self.assertIn("openGoalModal('day')", overview)
        self.assertIn("goalCard.addEventListener('click', open)", overview)
        self.assertIn("goalCard.addEventListener('keydown'", overview)

        card = self._js_fn(self.js, "overviewAiCardHtml", "openAiReport")
        for needle in ("latest.summary", "ai-stat-summary", "查看 →", "data-ai-review-kind", "data-ai-review-id",
                       "data-ai-round-id", "data-ai-group-kind", "还没有 AI 复盘", "新报告生成中", "来源已变"):
            self.assertIn(needle, card)
        self.assertIn("latest || active", card)
        open_fn = self._js_fn(self.js, "openAiReport", "scrollToReport")
        self.assertIn("state.coach.openReport = target || null", open_fn)
        self.assertIn("location.hash = 'coach'", open_fn)

    def test_deep_link_opens_exact_report_and_falls_back_when_out_of_page(self):
        rc = self._js_fn(self.js, "renderCoach", "coachRangeLabel")
        self.assertIn("state.coach.openReport = null", rc)
        self.assertIn("target.kind === 'single'", rc)
        self.assertIn("state.coach.reviewId = Number(target.id)", rc)
        self.assertIn("state.coach.roundId = Number(target.roundId)", rc)
        self.assertIn("state.coach.groupActiveId = Number(target.id)", rc)
        self.assertIn("state.coach.coachActiveId = Number(target.id)", rc)
        self.assertIn("scrollToReport('#coach-result')", rc)
        self.assertIn("scrollToReport('#group-detail')", rc)
        self.assertIn("scrollToReport('#coach-compare-report')", rc)
        self.assertIn("/api/rounds/' + state.coach.roundId", rc)

        refresh = self._js_fn(self.js, "refreshCoachReviews", "scheduleCoachPoll")
        self.assertIn("'/api/ai/reviews/' + wanted", refresh)
        self.assertIn("unshift(extra)", refresh)

        group = self._js_fn(self.js, "renderCoachGroup", "bindGroupRegenerate")
        self.assertIn("auto_reports", group)
        self.assertIn("'/api/ai/group-reviews/' + state.coach.groupActiveId", group)
        compare = self._js_fn(self.js, "renderCoachCompare", "groupProjectName")
        self.assertIn("'/api/ai/group-reviews/' + state.coach.coachActiveId", compare)
        self.assertIn("reports.unshift(extra)", compare)

        self.assertIn("function aiReviewTarget(", self.js)
        self.assertIn("function aiReviewContextText(", self.js)
        self.assertIn("coach: '教练对照'", self.js)
        self.assertIn("auto: '自动复盘'", self.js)

    def test_auto_tab_ui_and_api_wiring(self):
        tabs = self._js_fn(self.js, "coachTabsHtml", "bindCoachTabs")
        self.assertIn('data-coach-tab="auto"', tabs)
        self.assertIn("自动复盘</button>", tabs)
        bind_tabs = self._js_fn(self.js, "bindCoachTabs", "clearCoachTimers")
        self.assertIn("'auto'", bind_tabs)
        render = self._js_fn(self.js, "renderCoach", "coachRangeLabel")
        self.assertIn("renderCoachAuto", render)

        auto = self._js_fn(self.js, "renderCoachAuto", "autoRuleById")
        for needle in ("/api/ai/auto-reviews", "autoStatusHtml(data)", "autoProjectSectionHtml(data)",
                       "autoAllSectionHtml(data)", "autoGuideCardHtml(data)", "autoReportsHtml(data)",
                       "auto-master", "auto-offpeak", "按项目分别触发", "所有项目一起触发"):
            self.assertIn(needle, auto)
        reports = self._js_fn(self.js, "autoReportsHtml", "renderCoachAuto")
        for needle in ("自动复盘记录", "data-auto-report", "查看报告", "在对比 / 周期中查看", "reviewStaleLabel"):
            self.assertIn(needle, reports)
        guide = self._js_fn(self.js, "autoGuideCardHtml", "autoReportsHtml")
        for needle in ("从训练法导入每项局数", "自动复盘时结合训练法", "auto-guide-select", "训练法日常处方建议"):
            self.assertIn(needle, guide)
        status = self._js_fn(self.js, "autoStatusHtml", "autoRuleRowHtml")
        for needle in ("高峰时段暂停", "正在让路给录制或游戏", "正在自动提交", "自动复盘运行中", "自动复盘未开启"):
            self.assertIn(needle, status)
        row = self._js_fn(self.js, "autoRuleRowHtml", "autoProjectSectionHtml")
        for needle in ("rule.pending", "rule.remaining", "data-auto-n", "data-auto-rule-save",
                       "data-auto-rule-toggle", "data-auto-rule-delete", "来自训练法"):
            self.assertIn(needle, row)

        controls = self._js_fn(self.js, "bindAutoControls", "scheduleAutoPoll")
        for needle in ("/api/ai/auto-reviews/settings", "/api/ai/auto-reviews/rules",
                       "/api/ai/auto-reviews/rules/delete", "/api/ai/auto-reviews/import-guide",
                       "开启并允许自动计费", "切换并重新计数", "data-auto-mode", "data-auto-rule-toggle",
                       "data-auto-rule-delete", "data-auto-report", "auto-all-add", "auto-add-rule",
                       "auto-go-key", "auto-open-group", "guide_id"):
            self.assertIn(needle, controls)
        self.assertIn("请先在「单局复盘」页配置 DeepSeek API Key", controls)
        poll = self._js_fn(self.js, "scheduleAutoPoll", "openRetentionModal")
        self.assertIn("state.coach.auto.pollTimer", poll)
        self.assertIn("/api/ai/auto-reviews", poll)
        self.assertIn("自动复盘已完成", poll)
        clear = self._js_fn(self.js, "clearCoachTimers", "coachMoney")
        self.assertIn("auto?.pollTimer", clear)

        # 对比 / 周期页支持自动复盘报告：标题、历史、重生成、轮询与“查看报告”跳转。
        self.assertIn("自动复盘 · ${groupProjectName(r)} · ${n} 局", self.js)
        self.assertIn("重新生成这份自动复盘", self.js)
        regen = self._js_fn(self.js, "bindGroupRegenerate", "updateGroupDetail")
        self.assertIn("cur.kind === 'auto'", regen)
        self.assertIn("kind: 'auto'", regen)
        self.assertIn("cur.scope?.auto", regen)
        self.assertIn("auto_reports", self._js_fn(self.js, "groupAllReports", "currentGroupReport"))
        self.assertIn("auto_reports", self._js_fn(self.js, "scheduleGroupPoll", "maybeShowPeriodDue"))

    def test_styles_and_resource_versions(self):
        for sel in (".stat-card.stat-ai", ".ai-stat-summary", ".ai-stat-go", ".auto-rule", ".auto-status-on",
                    ".auto-status-warn", ".auto-status-wait", ".auto-mode-row", ".auto-guide-row",
                    ".auto-report-row", ".auto-option-row"):
            self.assertIn(sel, self.css)
        self.assertIn("-webkit-line-clamp: 2", self.css)
        self.assertIn("grid-template-columns: repeat(6, minmax(0, 1fr))", self.css)
        versions = re.findall(r'/(?:样式\.css|界面\.js)\?v=([^"&]+)', self.html)
        self.assertEqual(versions, ["20261229-dailygoal", "20261229-dailygoal"])


class ExtremeTagColorTests(unittest.TestCase):
    """最低/最差极值标签统一用红色系，最高仍为绿色；周期极值区分最高/最低。"""

    ROOT = Path(__file__).resolve().parents[1]

    @classmethod
    def setUpClass(cls):
        cls.js = (cls.ROOT / "界面资源" / "界面.js").read_text(encoding="utf-8")
        cls.css = (cls.ROOT / "界面资源" / "样式.css").read_text(encoding="utf-8")
        cls.html = (cls.ROOT / "界面资源" / "首页.html").read_text(encoding="utf-8")

    @staticmethod
    def _js_fn(js, name, next_name):
        start = js.index("function " + name + "(")
        end = js.index("function " + next_name + "(", start)
        return js[start:end]

    def test_css_keeps_best_green_and_marks_worst_red(self):
        best = re.search(r"^\.tag-extreme\s*\{([^}]*)\}", self.css, re.M).group(1)
        self.assertIn("var(--good)", best)
        worst = re.search(r"^\.tag-extreme-worst\s*\{([^}]*)\}", self.css, re.M)
        self.assertIsNotNone(worst, "需新增最低极值的红色样式")
        self.assertIn("var(--bad)", worst.group(1))
        self.assertNotIn("var(--good)", worst.group(1))
        # 深/浅主题都必须定义 --bad，红色系标签才能在两套主题下都可用。
        self.assertEqual(len(re.findall(r"--bad:", self.css)), 2)

    def test_keep_reason_tags_color_every_lowest_extreme(self):
        keep = self._js_fn(self.js, "keepReasonTags", "keepTags")
        self.assertIn('tag-extreme tag-extreme-worst" title="项目当前最低分录像"', keep)
        self.assertNotIn('<span class="tag-muted tag-extreme" title="项目当前最低分录像">', keep)
        self.assertIn("raw.endsWith('_worst')", keep)
        self.assertIn("raw.endsWith('_best')", keep)
        self.assertIn("${low ? ' tag-extreme-worst' : ''}", keep)
        self.assertIn("${name}${low ? '最低' : high ? '最高' : '极值'}", keep)
        self.assertIn('<span class="tag-muted tag-extreme" title="项目当前最高分录像">', keep)

    def test_overview_recent_row_uses_red_for_worst(self):
        recent = self._js_fn(self.js, "recentRow", "aiReviewKindLabel")
        self.assertIn('if (r.is_best) tags.push(\'<span class="tag-muted tag-extreme">最高</span>\');', recent)
        self.assertIn('if (r.is_worst) tags.push(\'<span class="tag-muted tag-extreme tag-extreme-worst">最低</span>\');', recent)

    def test_no_literal_lowest_tag_left_green(self):
        # 静态写死的纯绿色 .tag-extreme 标签里不再出现“最低”；最低只能走带 -worst 的红色类。
        plain = re.findall(r'<span class="tag-muted tag-extreme">([^<]*)</span>', self.js)
        self.assertTrue(plain)
        self.assertTrue(all("最低" not in text for text in plain), plain)
        versions = re.findall(r'/(?:样式\.css|界面\.js)\?v=([^"&]+)', self.html)
        self.assertEqual(versions, ["20261229-dailygoal", "20261229-dailygoal"])


class GoalTests(TempDataCase):
    """周/日目标：新增项目平均分按周期已确认分数求均值；日目标按自然日归零。"""

    TODAY = date(2026, 12, 28)

    def _pid(self, name: str) -> int:
        row = self.conn.execute("SELECT id FROM projects WHERE name = ?", (name,)).fetchone()
        self.assertIsNotNone(row, f"project {name} should exist")
        return int(row[0])

    def _goal(self, goals: list[dict], kind: str, target: float) -> dict:
        for g in goals:
            if g["kind"] == kind and abs(float(g["target"]) - target) < 1e-9:
                return g
        self.fail(f"goal {kind} target={target} not found in {[(g['kind'], g['target']) for g in goals]}")

    def _add_metric(self, rid: int, key: str, value: float, *, state: str = "confirmed") -> None:
        d = importer.METRIC_DEFS[key]
        self.conn.execute(
            """
            INSERT OR REPLACE INTO metrics(round_id, key, label, value, value_text, unit, direction,
                                           decimals, primary_metric, source, raw_text, state, updated_at)
            VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, 'manual', ?, ?, ?)
            """,
            (rid, key, d["label"], value, str(value), d["unit"], d["direction"], d["decimals"],
             1, str(value), state, timeutil.utc_now_iso()),
        )
        self.conn.commit()

    def test_weekly_average_uses_only_this_week_confirmed_project_scores(self):
        self.add_round("avg:1", game="kovaaks", project="AimAvg", score=80, ended="2026-12-28T10:00:00+08:00")
        self.add_round("avg:2", game="kovaaks", project="AimAvg", score=60, ended="2026-12-28T10:10:00+08:00")
        self.add_round("avg:3", game="kovaaks", project="AimAvg", score=100, ended="2026-12-28T10:20:00+08:00")
        self.add_round("avg:old", game="kovaaks", project="AimAvg", score=200, ended="2026-12-21T10:00:00+08:00")
        self.add_round("avg:pending", game="kovaaks", project="AimAvg", score=999, ended="2026-12-28T10:30:00+08:00",
                       score_state="pending", state="pending")
        self.add_round("avg:other", game="kovaaks", project="Other", score=50, ended="2026-12-28T10:40:00+08:00")
        self.add_round("avg:zero", project="ZeroAvg", score=0, ended="2026-12-28T10:50:00+08:00")
        self.add_round("avg:miss", project="EmptyAvg", score=None, ended="2026-12-28T11:00:00+08:00")
        pid = self._pid("AimAvg")

        svc = service
        status, _ = svc.api_goal_create(self.conn, {"kind": "weekly_avg_score", "target": 80, "project_id": pid})
        self.assertEqual(status, 200)
        status, _ = svc.api_goal_create(self.conn, {"kind": "weekly_avg_score", "target": 90, "project_id": pid})
        self.assertEqual(status, 200)
        status, _ = svc.api_goal_create(self.conn, {"kind": "project_score", "target": 200, "project_id": pid})
        self.assertEqual(status, 200)
        status, _ = svc.api_goal_create(self.conn, {"kind": "weekly_avg_score", "target": 50,
                                                     "project_id": self._pid("ZeroAvg")})
        self.assertEqual(status, 200)
        status, _ = svc.api_goal_create(self.conn, {"kind": "weekly_avg_score", "target": 50,
                                                     "project_id": self._pid("EmptyAvg")})
        self.assertEqual(status, 200)

        goals = analytics.goals_with_progress(self.conn, today=self.TODAY)
        g80 = self._goal(goals, "weekly_avg_score", 80)
        self.assertEqual(g80["period"], "week")
        self.assertEqual(g80["scope"], "period")
        self.assertEqual(g80["sample"], 3)
        self.assertAlmostEqual(g80["current"], 80.0)
        self.assertTrue(g80["done"])
        self.assertAlmostEqual(g80["progress"], 100.0)
        self.assertEqual(g80["unit"], "分")
        self.assertEqual(g80["period_start"], "2026-12-28")
        self.assertEqual(g80["period_end"], "2027-01-03")

        g90 = self._goal(goals, "weekly_avg_score", 90)
        self.assertFalse(g90["done"])
        self.assertAlmostEqual(g90["progress"], 80.0 / 90.0 * 100.0)

        # 旧的“项目最高分”仍然看历史最高（不是平均，也不是本周最高），避免破坏已有目标语义。
        high = self._goal(goals, "project_score", 200)
        self.assertEqual(high["scope"], "all")
        self.assertEqual(high["sample"], 4)
        self.assertAlmostEqual(high["current"], 200.0)
        self.assertTrue(high["done"])

        # 0 分是有效已确认分数；缺分数的局不计入，也不把平均值拉低成 0。
        zero = next(g for g in goals if g["kind"] == "weekly_avg_score" and g["project_name"] == "ZeroAvg")
        self.assertEqual((zero["sample"], zero["current"], zero["done"]), (1, 0.0, False))
        empty = next(g for g in goals if g["kind"] == "weekly_avg_score" and g["project_name"] == "EmptyAvg")
        self.assertIsNone(empty["current"])
        self.assertEqual((empty["sample"], empty["progress"], empty["done"]), (0, 0.0, False))

    def test_daily_goals_reset_at_midnight_and_use_today_only(self):
        self.add_round("day:1", game="kovaaks", project="DailyProj", score=80, ended="2026-12-28T10:00:00+08:00")
        self.add_round("day:2", game="kovaaks", project="DailyProj", score=100, ended="2026-12-28T10:10:00+08:00")
        self.add_round("day:miss", game="kovaaks", project="DailyProj", score=None, ended="2026-12-28T10:20:00+08:00")
        self.add_round("day:yday", game="kovaaks", project="DailyProj", score=200, ended="2026-12-27T10:00:00+08:00")
        self.add_round("day:other", game="kovaaks", project="DailyOther", score=10, ended="2026-12-28T10:30:00+08:00")
        pid = self._pid("DailyProj")
        self._add_metric(self.conn.execute("SELECT id FROM rounds WHERE uid = 'day:1'").fetchone()[0], "avg_kill_time", 0.40)
        self._add_metric(self.conn.execute("SELECT id FROM rounds WHERE uid = 'day:2'").fetchone()[0], "avg_kill_time", 0.50)

        svc = service
        for body in (
            {"kind": "daily_count", "target": 4},
            {"kind": "daily_minutes", "target": 4},
            {"kind": "daily_score", "target": 95, "project_id": pid},
            {"kind": "daily_avg_score", "target": 90, "project_id": pid},
            {"kind": "daily_metric", "target": 0.45, "project_id": pid, "metric_key": "avg_kill_time"},
            {"kind": "daily_metric", "target": 0.35, "project_id": pid, "metric_key": "avg_kill_time"},
            {"kind": "weekly_avg_score", "target": 90, "project_id": pid},
        ):
            status, payload = svc.api_goal_create(self.conn, body)
            self.assertEqual(status, 200, payload)

        goals = analytics.goals_with_progress(self.conn, today=self.TODAY)
        self.assertTrue(all(g["period"] == "day" for g in goals if g["kind"].startswith("daily_")))
        # 今日局数/分钟统计全部项目（含同一天的 DailyOther 和缺分数局），不要求已确认。
        count = self._goal(goals, "daily_count", 4)
        self.assertEqual((count["current"], count["sample"], count["done"]), (4.0, 4, True))
        minutes = self._goal(goals, "daily_minutes", 4)
        self.assertEqual((minutes["current"], minutes["unit"], minutes["done"]), (4.0, "分钟", True))
        dscore = self._goal(goals, "daily_score", 95)
        self.assertEqual((dscore["current"], dscore["sample"], dscore["done"]), (100.0, 2, True))
        davg = self._goal(goals, "daily_avg_score", 90)
        self.assertEqual((davg["current"], davg["sample"], davg["done"]), (90.0, 2, True))
        dmetric_ok = self._goal(goals, "daily_metric", 0.45)
        self.assertEqual(dmetric_ok["direction"], "lower")
        self.assertAlmostEqual(dmetric_ok["current"], 0.40)
        self.assertTrue(dmetric_ok["done"])
        self.assertAlmostEqual(dmetric_ok["progress"], 100.0)
        dmetric_wait = self._goal(goals, "daily_metric", 0.35)
        self.assertFalse(dmetric_wait["done"])
        self.assertAlmostEqual(dmetric_wait["progress"], 0.35 / 0.40 * 100.0)

        # 跨过午夜：日目标全部从头计算；周平均仍包含本周内昨天和今天的已确认分数。
        tomorrow = analytics.goals_with_progress(self.conn, today=date(2026, 12, 29))
        for kind, target, expect in (("daily_count", 4, 0.0), ("daily_minutes", 4, 0.0), ("daily_score", 95, None),
                                     ("daily_avg_score", 90, None), ("daily_metric", 0.45, None)):
            g = self._goal(tomorrow, kind, target)
            if expect is None:
                self.assertIsNone(g["current"], kind)
            else:
                self.assertAlmostEqual(g["current"], expect)
            self.assertEqual(g["progress"], 0.0, kind)
            self.assertFalse(g["done"], kind)
        self.assertAlmostEqual(self._goal(tomorrow, "weekly_avg_score", 90)["current"], 90.0)

    @mock.patch.object(timeutil, "now_local", return_value=datetime(2026, 12, 28, 12, 0))
    def test_daily_accuracy_goals_average_and_max_today_confirmed(self, _now):
        """每日目标新增项目平均命中率 / 最高命中率：只取今天所选项目的已确认准确率（accuracy）。"""
        r1 = self.add_round("acc:1", game="kovaaks", project="AccProj", score=80, ended="2026-12-28T10:00:00+08:00")
        r2 = self.add_round("acc:2", game="kovaaks", project="AccProj", score=90, ended="2026-12-28T10:05:00+08:00")
        r3 = self.add_round("acc:3", game="kovaaks", project="AccProj", score=100, ended="2026-12-28T10:10:00+08:00")
        r4 = self.add_round("acc:pending", game="kovaaks", project="AccProj", score=70, ended="2026-12-28T10:15:00+08:00")
        r5 = self.add_round("acc:old", game="kovaaks", project="AccProj", score=120, ended="2026-12-27T10:00:00+08:00")
        r6 = self.add_round("acc:other", game="kovaaks", project="AccOther", score=50, ended="2026-12-28T10:20:00+08:00")
        self.add_round("acc:missing", game="kovaaks", project="AccProj", score=None, ended="2026-12-28T10:25:00+08:00")
        for rid, value in ((r1, 60.0), (r2, 75.0), (r3, 90.0), (r4, 99.0), (r5, 30.0), (r6, 100.0)):
            self._add_metric(rid, "accuracy", value, state="pending" if rid == r4 else "confirmed")
        rz = self.add_round("acc:zero", game="kovaaks", project="AccZero", score=10, ended="2026-12-28T10:30:00+08:00")
        self._add_metric(rz, "accuracy", 0.0)
        pid = self._pid("AccProj")
        zpid = self._pid("AccZero")

        for body in (
            {"kind": "daily_avg_accuracy", "target": 75, "project_id": pid},
            {"kind": "daily_accuracy", "target": 85, "project_id": pid},
            {"kind": "daily_accuracy", "target": 95, "project_id": pid},
            {"kind": "daily_avg_accuracy", "target": 50, "project_id": zpid},
            {"kind": "daily_accuracy", "target": 100, "project_id": zpid},
        ):
            status, payload = service.api_goal_create(self.conn, body)
            self.assertEqual(status, 200, payload)
        for kind in ("daily_accuracy", "daily_avg_accuracy"):
            status, payload = service.api_goal_create(self.conn, {"kind": kind, "target": 80})
            self.assertEqual(status, 400, payload)
            self.assertIn("项目", payload["error"])
            status, payload = service.api_goal_create(self.conn, {"kind": kind, "target": 100.1, "project_id": pid})
            self.assertEqual(status, 400, payload)
            self.assertIn("100", payload["error"])
        status, dup = service.api_goal_create(self.conn, {"kind": "daily_avg_accuracy", "target": 75, "project_id": pid})
        self.assertEqual(status, 400)
        self.assertIn("已存在", dup["error"])
        stored = self.conn.execute(
            "SELECT metric_key, period FROM goals WHERE kind IN ('daily_accuracy', 'daily_avg_accuracy')"
        ).fetchall()
        self.assertTrue(stored)
        self.assertTrue(all((r[0], r[1]) == ("accuracy", "day") for r in stored), [tuple(r) for r in stored])

        goals = analytics.goals_with_progress(self.conn, today=self.TODAY)
        avg = self._goal(goals, "daily_avg_accuracy", 75)
        self.assertEqual((avg["period"], avg["scope"], avg["direction"], avg["unit"], avg["metric_key"]),
                         ("day", "period", "higher", "%", "accuracy"))
        self.assertEqual((avg["title"], avg["kind_label"]), ("项目平均命中率", "项目平均命中率"))
        self.assertEqual((avg["sample"], avg["current"], avg["done"]), (3, 75.0, True))
        self.assertAlmostEqual(avg["progress"], 100.0)
        high = self._goal(goals, "daily_accuracy", 85)
        self.assertEqual((high["title"], high["sample"], high["current"], high["done"]),
                         ("项目最高命中率", 3, 90.0, True))
        self.assertAlmostEqual(high["progress"], 100.0)
        high_wait = self._goal(goals, "daily_accuracy", 95)
        self.assertAlmostEqual(high_wait["current"], 90.0)
        self.assertFalse(high_wait["done"])
        self.assertAlmostEqual(high_wait["progress"], 90.0 / 95.0 * 100.0)
        # 0% 是有效已确认命中率：已计入 1 局，均值/最高都为 0，不能因为数值为 0 被当成无样本。
        zero = next(g for g in goals if g["kind"] == "daily_avg_accuracy" and g["project_name"] == "AccZero")
        self.assertEqual((zero["sample"], zero["current"], zero["done"], zero["progress"]), (1, 0.0, False, 0.0))
        zero_high = next(g for g in goals if g["kind"] == "daily_accuracy" and g["project_name"] == "AccZero")
        self.assertEqual((zero_high["sample"], zero_high["current"], zero_high["done"]), (1, 0.0, False))
        # 命中率目标与其它项目目标一样跟随当前游戏筛选。
        aim = analytics.goals_with_progress(self.conn, today=self.TODAY, game="aimlabs")
        self.assertNotIn("daily_accuracy", {g["kind"] for g in aim})
        self.assertNotIn("daily_avg_accuracy", {g["kind"] for g in aim})

        # 跨天重置：昨天的 30% 不计入，今天没有样本时平均/最高命中率都为空、进度 0。
        tomorrow = analytics.goals_with_progress(self.conn, today=date(2026, 12, 29))
        for kind, target in (("daily_avg_accuracy", 75), ("daily_accuracy", 85)):
            g = self._goal(tomorrow, kind, target)
            self.assertIsNone(g["current"], kind)
            self.assertEqual((g["sample"], g["progress"], g["done"]), (0, 0.0, False), kind)

    @mock.patch.object(timeutil, "now_local", return_value=datetime(2026, 12, 28, 12, 0))
    def test_goal_api_validates_and_stores_period(self, _now):
        rid = self.add_round("api:1", project="Gridshot", score=100, ended="2026-12-28T10:00:00+08:00")
        pid = self._pid("Gridshot")
        self.assertIsNotNone(rid)

        status, payload = service.api_goal_create(self.conn, {"kind": "weekly_avg_score", "target": 80})
        self.assertEqual(status, 400)
        self.assertIn("项目", payload["error"])
        for bad in (0, -1, "abc", float("nan"), float("inf")):
            status, _ = service.api_goal_create(self.conn, {"kind": "daily_count", "target": bad})
            self.assertEqual(status, 400, f"target={bad!r}")
        status, _ = service.api_goal_create(self.conn, {"kind": "unknown", "target": 1})
        self.assertEqual(status, 400)
        status, _ = service.api_goal_create(self.conn, {"kind": "daily_avg_score", "target": 80, "project_id": 999999})
        self.assertEqual(status, 400)
        for bad_metric in ("nonexistent_metric", 123, ["accuracy"], {"a": 1}, "shots"):
            status, _ = service.api_goal_create(self.conn, {"kind": "project_metric", "target": 70, "project_id": pid,
                                                            "metric_key": bad_metric})
            self.assertEqual(status, 400, f"metric_key={bad_metric!r}")

        status, payload = service.api_goal_create(self.conn, {"kind": "daily_avg_score", "target": 80, "project_id": pid})
        self.assertEqual(status, 200)
        self.assertEqual(payload["today"], "2026-12-28")
        self.assertEqual((payload["week_start"], payload["week_end"]), ("2026-12-28", "2027-01-03"))
        rows = {r["kind"]: r for r in payload["goals"]}
        self.assertEqual(rows["daily_avg_score"]["period"], "day")
        self.assertEqual(rows["daily_avg_score"]["title"], "今日项目平均分")
        self.assertAlmostEqual(rows["daily_avg_score"]["current"], 100.0)
        status, dup = service.api_goal_create(self.conn, {"kind": "daily_avg_score", "target": 80, "project_id": pid})
        self.assertEqual(status, 400)
        self.assertIn("已存在", dup["error"])
        status, payload = service.api_goal_create(self.conn, {"kind": "weekly_count", "target": 5})
        self.assertEqual(status, 200)
        weekly = next(g for g in payload["goals"] if g["kind"] == "weekly_count")
        self.assertEqual((weekly["period"], weekly["project_id"]), ("week", None))

        status, payload = service.api_goal_delete(self.conn, rows["daily_avg_score"]["id"])
        self.assertEqual(status, 200)
        self.assertNotIn("daily_avg_score", {g["kind"] for g in payload["goals"]})

    def test_legacy_project_metric_direction_and_all_time(self):
        r_old = self.add_round("pm:old", game="kovaaks", project="MetricProj", score=80, ended="2026-12-20T10:00:00+08:00")
        r_new = self.add_round("pm:new", game="kovaaks", project="MetricProj", score=90, ended="2026-12-28T10:00:00+08:00")
        self._add_metric(r_old, "avg_kill_time", 0.50)
        self._add_metric(r_new, "avg_kill_time", 0.40)
        self._add_metric(r_old, "accuracy", 60.0)
        self._add_metric(r_new, "accuracy", 90.0)
        pid = self._pid("MetricProj")
        for body in (
            {"kind": "project_metric", "target": 0.45, "project_id": pid, "metric_key": "avg_kill_time"},
            {"kind": "project_metric", "target": 0.30, "project_id": pid, "metric_key": "avg_kill_time"},
            {"kind": "project_metric", "target": 80, "project_id": pid, "metric_key": "accuracy"},
            {"kind": "daily_metric", "target": 0.45, "project_id": pid, "metric_key": "avg_kill_time"},
        ):
            status, payload = service.api_goal_create(self.conn, body)
            self.assertEqual(status, 200, payload)

        goals = analytics.goals_with_progress(self.conn, today=self.TODAY)
        lower_ok = self._goal(goals, "project_metric", 0.45)
        self.assertEqual((lower_ok["scope"], lower_ok["period"], lower_ok["direction"]), ("all", "week", "lower"))
        self.assertAlmostEqual(lower_ok["current"], 0.40)
        self.assertTrue(lower_ok["done"])
        self.assertAlmostEqual(lower_ok["progress"], 100.0)
        lower_wait = self._goal(goals, "project_metric", 0.30)
        self.assertFalse(lower_wait["done"])
        self.assertAlmostEqual(lower_wait["progress"], 75.0)
        acc = self._goal(goals, "project_metric", 80)
        self.assertAlmostEqual(acc["current"], 90.0)
        self.assertTrue(acc["done"])
        daily = self._goal(goals, "daily_metric", 0.45)
        self.assertEqual((daily["scope"], daily["period"]), ("period", "day"))
        self.assertAlmostEqual(daily["current"], 0.40)
        self.assertEqual(daily["sample"], 1)
        self.assertTrue(daily["done"])

    @mock.patch.object(timeutil, "now_local", return_value=datetime(2026, 12, 28, 12, 0))
    def test_goals_follow_current_game_filter(self, _now):
        self.add_round("gf:k1", game="kovaaks", project="GameK", score=80, ended="2026-12-28T10:00:00+08:00")
        self.add_round("gf:k2", game="kovaaks", project="GameK", score=100, ended="2026-12-28T10:05:00+08:00")
        self.add_round("gf:a1", game="aimlabs", project="GameA", score=50, ended="2026-12-28T10:10:00+08:00")
        self.add_round("gf:a2", game="aimlabs", project="GameA", score=60, ended="2026-12-28T10:15:00+08:00")
        self.add_round("gf:a3", game="aimlabs", project="GameA", score=70, ended="2026-12-28T10:20:00+08:00")
        kid = self._pid("GameK")
        for body in (
            {"kind": "weekly_count", "target": 10},
            {"kind": "daily_count", "target": 10},
            {"kind": "weekly_avg_score", "target": 80, "project_id": kid},
        ):
            status, payload = service.api_goal_create(self.conn, body)
            self.assertEqual(status, 200, payload)

        all_goals = analytics.goals_with_progress(self.conn, today=self.TODAY)
        self.assertEqual({g["kind"] for g in all_goals}, {"weekly_count", "daily_count", "weekly_avg_score"})
        aim = analytics.goals_with_progress(self.conn, today=self.TODAY, game="aimlabs")
        kov = analytics.goals_with_progress(self.conn, today=self.TODAY, game="kovaaks")
        self.assertNotIn("weekly_avg_score", {g["kind"] for g in aim})
        self.assertIn("weekly_avg_score", {g["kind"] for g in kov})
        self.assertEqual(next(g for g in aim if g["kind"] == "weekly_count")["current"], 3.0)
        self.assertEqual(next(g for g in kov if g["kind"] == "weekly_count")["current"], 2.0)
        self.assertEqual(next(g for g in all_goals if g["kind"] == "weekly_count")["current"], 5.0)
        self.assertEqual(next(g for g in aim if g["kind"] == "daily_count")["current"], 3.0)
        self.assertAlmostEqual(next(g for g in kov if g["kind"] == "weekly_avg_score")["current"], 90.0)

        status, payload = service.api_goals(self.conn, {"game": "aimlabs"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["today"], "2026-12-28")
        self.assertNotIn("weekly_avg_score", {g["kind"] for g in payload["goals"]})
        self.assertEqual(next(g for g in payload["goals"] if g["kind"] == "weekly_count")["current"], 3.0)


class GoalUiTests(unittest.TestCase):
    """界面静态校验：周/日目标小模块、点击浮层、平均分选项与资源版本。"""

    ROOT = Path(__file__).resolve().parents[1]

    @classmethod
    def setUpClass(cls):
        cls.js = (cls.ROOT / "界面资源" / "界面.js").read_text(encoding="utf-8")
        cls.css = (cls.ROOT / "界面资源" / "样式.css").read_text(encoding="utf-8")
        cls.html = (cls.ROOT / "界面资源" / "首页.html").read_text(encoding="utf-8")

    @staticmethod
    def _js_fn(js, name, next_name):
        start = js.index("function " + name + "(")
        end = js.index("function " + next_name + "(", start)
        return js[start:end]

    def test_average_score_options_and_explanation(self):
        self.assertIn("['weekly_avg_score', '项目平均分']", self.js)
        self.assertIn("['daily_avg_score', '项目平均分']", self.js)
        self.assertIn("GOAL_KIND_OPTIONS", self.js)
        hint = self._js_fn(self.js, "goalKindHint", "goalFormStateFromDom")
        self.assertIn("按所选项目本周已确认分数求平均", hint)
        self.assertIn("不是最高分，也不是单局分数", hint)
        self.assertIn("按所选项目今天已确认分数求平均", hint)
        meta = self._js_fn(self.js, "goalMeta", "goalCardHtml")
        self.assertIn("${day ? '今日' : '本周'}平均分${sample}", meta)
        self.assertIn("已计入", meta)
        pct = self._js_fn(self.js, "goalPct", "goalCardHtml")
        self.assertIn("g.done ? 100 : Math.min(99, Math.round(pct))", pct, "未达成时不应显示 100%")
        fmt = self._js_fn(self.js, "goalValueText", "goalAmountText")
        self.assertIn("fmtScore(value, g.game)", fmt)
        self.assertIn("fmtFixed(value, 2)", fmt)
        self.assertIn("fmtNum(value, 3)", fmt)
        texts = self._js_fn(self.js, "goalProgressTexts", "goalMeta")
        self.assertIn("cur === tgt", texts, "展示取整相等但未达成时应提高精度")

    def test_weekly_and_daily_are_compact_modules_opening_a_modal(self):
        mini = self._js_fn(self.js, "goalMiniHtml", "localWeekBounds")
        self.assertIn('data-open-goal="${period}"', mini)
        self.assertIn('role="button" tabindex="0"', mini)
        self.assertIn("aria-label=", mini)
        self.assertIn("本周目标", mini)
        self.assertIn("今日目标", mini)
        self.assertIn("展开", mini)
        self.assertIn("另 ${list.length - 1} 个目标", mini)
        training = self._js_fn(self.js, "renderTraining", "renderSettings")
        self.assertIn("goalMiniHtml('week'", training)
        self.assertIn("goalMiniHtml('day'", training)
        self.assertIn("goalDockHtml", training)
        self.assertIn("data-open-goal", training)
        self.assertIn("api('/api/goals' + gameQ)", training)
        self.assertIn("goalsData.today", training)
        self.assertNotIn('id="goal-form"', training, "目标添加表单应移入浮层，不再占训练主页空间")
        modal = self._js_fn(self.js, "goalModalHtml", "paintGoalModal")
        for needle in ('role="dialog" aria-modal="true"', 'id="goal-modal"', "goal-modal-list",
                       'id="goal-form"', 'id="goal-kind"', 'id="goal-target"', 'id="goal-project"',
                       'id="goal-metric"', 'id="goal-add"', "goal-form-hint", "跨天自动重新开始",
                       "仅统计当前游戏", 'formState.targetValue'):
            self.assertIn(needle, modal)
        paint = self._js_fn(self.js, "paintGoalModal", "openGoalModal")
        for needle in ("/api/goals", "/delete", "paintGoalModal(period", "data-del-goal", "closeModal()",
                       "goalFormStateFromDom", "goalKindInfo", "goalTargetUnit", "refreshGoalsState",
                       "goalModalIsOpen", "openedAt", "backdropDown", "performance.now() - openedAt > 250"):
            self.assertIn(needle, paint)
        open_fn = self._js_fn(self.js, "openGoalModal", "guideRoundOptionLabel")
        for needle in ("await refreshGoalsState()", "goalDialogSeq", "state.training.goalModalPeriod = period"):
            self.assertIn(needle, open_fn)
        self.assertIn("paintGoalModal(period, state.training.goals", open_fn)
        close_fn = self._js_fn(self.js, "closeModal", "renderView")
        self.assertIn("goalPeriod", close_fn)
        self.assertIn("data-open-goal", close_fn)
        self.assertIn("state.training.goalModalPeriod = null", close_fn)
        self.assertIn("goalDialogSeq", close_fn)
        form_state = self._js_fn(self.js, "goalFormStateFromDom", "goalModalHtml")
        self.assertIn("targetValue: $('#goal-target')?.value", form_state)
        static = self._js_fn(self.js, "bindStatic", "scanNow")
        for needle in ("refreshTrainingOnDayChange", "visibilitychange", "setInterval(refreshTrainingOnDayChange, 60000)"):
            self.assertIn(needle, static)

    def test_accuracy_goal_options_and_explanations(self):
        self.assertIn("['daily_avg_accuracy', '项目平均命中率']", self.js)
        self.assertIn("['daily_accuracy', '项目最高命中率']", self.js)
        self.assertNotIn("weekly_avg_accuracy", self.js)
        self.assertIn("GOAL_ACCURACY_KINDS", self.js)
        hint = self._js_fn(self.js, "goalKindHint", "goalFormStateFromDom")
        self.assertIn("按所选项目今天已确认的命中率（记录页的准确率）求平均", hint)
        self.assertIn("不是最高命中率，也不是单局命中率", hint)
        self.assertIn("达到今天已确认的最高命中率即算完成", hint)
        meta = self._js_fn(self.js, "goalMeta", "goalCardHtml")
        self.assertIn("今日最高命中率${sample}", meta)
        self.assertIn("今日平均命中率${sample}", meta)
        fmt = self._js_fn(self.js, "goalValueText", "goalAmountText")
        self.assertIn("GOAL_ACCURACY_KINDS.has(g.kind)", fmt)
        self.assertIn("fmtNum(value, precise ? 3 : 1)", fmt)
        unit = self._js_fn(self.js, "goalTargetUnit", "goalTargetPlaceholder")
        self.assertIn("GOAL_ACCURACY_KINDS.has(kind)", unit)
        self.assertIn("return '%'", unit)
        self.assertIn("return '例如 85'", self._js_fn(self.js, "goalTargetPlaceholder", "goalKindHint"))
        info = self._js_fn(self.js, "goalKindInfo", "goalValueText")
        self.assertIn("GOAL_PROJECT_KINDS.has(kind)", info)
        self.assertIn("usesMetric: GOAL_METRIC_KINDS.has(kind)", info)
        self.assertIn("daily_accuracy", self.js[self.js.index("const GOAL_PROJECT_KINDS"):self.js.index("const GOAL_METRIC_KINDS")])
        self.assertIn("daily_avg_accuracy", self.js[self.js.index("const GOAL_PROJECT_KINDS"):self.js.index("const GOAL_METRIC_KINDS")])
        paint = self._js_fn(self.js, "paintGoalModal", "openGoalModal")
        self.assertIn("targetEl.max = GOAL_ACCURACY_KINDS.has(kind) ? '100' : ''", paint)
        self.assertIn("命中率目标不能超过 100", paint)

    def test_overview_daily_goal_card_and_modal_jump(self):
        overview = self._js_fn(self.js, "renderOverview", "bindRoundTrigger")
        self.assertIn("api('/api/goals' + gameQ)", overview)
        self.assertIn("goalsData.today", overview)
        self.assertIn("state.training.goalCtx", overview)
        self.assertIn("overviewDailyGoalCardHtml(goalsData?.goals || [])", overview)
        self.assertIn("openGoalModal('day')", overview)
        self.assertNotIn("待确认记录", overview)
        self.assertIn("待确认 · 缺分数", overview, "hero 小统计里的待确认信息应保留")
        self.assertIn("setNavCount(totals.pending + totals.incomplete)", overview, "侧栏待确认角标应保留")
        card = self._js_fn(self.js, "overviewDailyGoalCardHtml", "renderOverview")
        for needle in ('id="ov-daily-goal"', 'data-open-goal="day"', 'role="button" tabindex="0"', "今日目标",
                       "查看 →", "添加 →", "还没有今日目标", "goal-stat-focus", "goal-stat-progress",
                       "goalPct", "goalProgressTexts", "已达成", "goalPeriod(g) === 'day'"):
            self.assertIn(needle, card)
        paint = self._js_fn(self.js, "paintGoalModal", "openGoalModal")
        self.assertIn("state.view === 'overview'", paint)
        self.assertIn("renderOverview()", paint)
        static = self._js_fn(self.js, "bindStatic", "scanNow")
        self.assertIn("state.view === 'overview'", static)
        self.assertIn("renderOverview()", static)
        for sel in (".stat-card.stat-goal", ".goal-stat-label", ".goal-stat-focus", ".goal-stat-progress",
                    ".goal-stat-go", ".goal-stat-empty"):
            self.assertIn(sel, self.css)

    def test_modal_styles_and_resource_versions(self):
        for sel in (".goal-dock", ".goal-mini", ".goal-mini-day", ".goal-mini-focus", ".goal-done-tag",
                    ".goal-modal", ".goal-form-grid", ".goal-target-wrap", ".goal-form-hint",
                    "@keyframes goal-modal-in", "grid-template-columns: repeat(2, minmax(0, 1fr))"):
            self.assertIn(sel, self.css)
        self.assertIn(".goal-mini:focus-visible", self.css)
        self.assertIn("max-width: 560px", self.css)
        self.assertIn('id="toast-root" class="toast-root"', self.html, "浮层里的添加/删除提示需要可定位的 toast 容器")
        versions = re.findall(r'/(?:样式\.css|界面\.js)\?v=([^"&]+)', self.html)
        self.assertEqual(versions, ["20261229-dailygoal", "20261229-dailygoal"])


class FirstRecordLabelTests(ExtraKeepHelpers, TempDataCase):
    """「首次纪录」与「突破」区分：首条已确认分数仍按 pb_breakthrough 保留，但只标首次纪录。"""

    def test_first_record_flag_and_labels_follow_confirmed_chain(self):
        self._ready(mode="extremes", grace="1")
        a1 = self.add_round("fr:a1", project="Wide Wall", score=68, ended="2026-12-26T17:39:16+08:00")
        a2 = self.add_round("fr:a2", project="Wide Wall", score=73, ended="2026-12-26T17:40:25+08:00")
        a3 = self.add_round("fr:a3", project="Wide Wall", score=70, ended="2026-12-26T17:41:25+08:00")
        # 项目 B：更早的首条纪录没有录像，仍是后续突破的基线；后来的 120 是突破但不是首条纪录。
        b0 = self.add_round("fr:b0", project="Other", score=100, ended="2026-12-20T10:00:00+08:00", video=False)
        b1 = self.add_round("fr:b1", project="Other", score=120, ended="2026-12-26T18:00:00+08:00")
        # 未确认（pending）与缺分数（missing）即使时间更早，也不参与首条纪录与突破链。
        p0 = self.add_round("fr:p0", project="Wide Wall", score=200, ended="2026-12-25T10:00:00+08:00", score_state="pending", state="pending")
        m0 = self.add_round("fr:m0", project="Wide Wall", score=None, ended="2026-12-24T10:00:00+08:00")

        retention.set_keep_options(self.conn, breakthroughs=True)
        retention.apply(self.conn, allow_delete=False)
        rows = {int(x["id"]): x for x in analytics.query_rounds(self.conn, limit=100)}

        self.assertTrue(rows[a1]["is_first_record"])
        self.assertIn("pb_breakthrough", rows[a1]["auto_keep"])
        self.assertTrue(rows[a1]["is_worst"])
        self.assertFalse(rows[a2]["is_first_record"])
        self.assertIn("pb_breakthrough", rows[a2]["auto_keep"])
        self.assertTrue(rows[a2]["is_best"])
        self.assertFalse(rows[a3]["is_first_record"])
        self.assertNotIn("pb_breakthrough", rows[a3]["auto_keep"])
        self.assertTrue(rows[b0]["is_first_record"])
        self.assertNotIn("pb_breakthrough", rows[b0]["auto_keep"])
        self.assertFalse(rows[b1]["is_first_record"])
        self.assertIn("pb_breakthrough", rows[b1]["auto_keep"])
        self.assertFalse(rows[p0]["is_first_record"])
        self.assertFalse(rows[m0]["is_first_record"])

        # 保留/清理规则不变：首条纪录与真正的突破仍在名单中；首条纪录 a1 同时是「首次纪录」和当前最低。
        labels, plan = self._labels()
        self.assertEqual(labels[a1], ["worst", "pb_breakthrough"])
        self.assertEqual(labels[a2], ["best", "pb_breakthrough"])
        # b1 是项目 B 唯一有录像的局，所以同时是当前最高/最低；但它的首条纪录是更早的无录像 b0，故不是「首次纪录」。
        self.assertEqual(labels[b1], ["best", "worst", "pb_breakthrough"])
        self.assertEqual(plan["counts"]["pb_breakthrough"], 3)
        # 对局详情（get_round）也带同一派生标记。
        self.assertTrue(analytics.get_round(self.conn, a1)["is_first_record"])
        self.assertFalse(analytics.get_round(self.conn, a2)["is_first_record"])

    def test_backfilled_earlier_round_becomes_first_record_and_old_first_is_breakthrough(self):
        self._ready(mode="extremes", grace="1")
        r1 = self.add_round("bf:r1", project="Alpha", score=100, ended="2026-12-26T10:00:00+08:00")
        r2 = self.add_round("bf:r2", project="Alpha", score=120, ended="2026-12-26T11:00:00+08:00")
        retention.set_keep_options(self.conn, breakthroughs=True)
        retention.apply(self.conn, allow_delete=False)
        rows = {int(x["id"]): x for x in analytics.query_rounds(self.conn, limit=100)}
        self.assertTrue(rows[r1]["is_first_record"])
        self.assertFalse(rows[r2]["is_first_record"])

        # 补录一局更早日期的 50 分：它成为首条纪录；r1(100) 与 r2(120) 都变成真正的「突破」。
        r0 = self.add_round("bf:r0", project="Alpha", score=50, ended="2026-12-20T10:00:00+08:00")
        retention.apply(self.conn, allow_delete=False)
        rows = {int(x["id"]): x for x in analytics.query_rounds(self.conn, limit=100)}
        self.assertTrue(rows[r0]["is_first_record"])
        self.assertFalse(rows[r1]["is_first_record"])
        self.assertFalse(rows[r2]["is_first_record"])
        self.assertEqual([x for x in (r0, r1, r2) if "pb_breakthrough" in rows[x]["auto_keep"]], [r0, r1, r2])


class FirstRecordTagTests(unittest.TestCase):
    """前端：首条纪录标签显示「首次纪录」，真正刷新纪录才显示「突破」。"""

    ROOT = Path(__file__).resolve().parents[1]

    @classmethod
    def setUpClass(cls):
        cls.js = (cls.ROOT / "界面资源" / "界面.js").read_text(encoding="utf-8")
        cls.html = (cls.ROOT / "界面资源" / "首页.html").read_text(encoding="utf-8")

    @staticmethod
    def _js_fn(js, name, next_name):
        start = js.index("function " + name + "(")
        end = js.index("function " + next_name + "(", start)
        return js[start:end]

    def test_helper_distinguishes_first_record_from_breakthrough(self):
        helper = self._js_fn(self.js, "keepReasonLabelFor", "extraKeepKeys")
        self.assertIn("k === 'pb_breakthrough' && r?.is_first_record", helper)
        self.assertIn("return '首次纪录'", helper)
        self.assertTrue(helper.rstrip().endswith("return keepReasonLabel(k);\n}") or "return keepReasonLabel(k);" in helper)

        keep = self._js_fn(self.js, "keepReasonTags", "keepTags")
        self.assertIn("const first = x === 'pb_breakthrough' && Boolean(r.is_first_record);", keep)
        self.assertIn("const title = first ? '项目首个已确认分数（首次纪录）' : keepReasonLabel(x);", keep)
        self.assertIn("const text = first ? '首次纪录' : keepReasonLabel(x);", keep)
        self.assertIn("const shortText = x === 'pb_breakthrough' ? (first ? '首次纪录' : '突破') : '每日最佳';", keep)
        self.assertIn("${compact ? shortText : esc(text)}", keep)

    def test_detail_and_settings_copy_use_first_record(self):
        self.assertIn("r.auto_keep.map(x => keepReasonLabelFor(r, x)).join('、')", self.js)
        self.assertIn("界面标为「首次纪录」", self.js)
        self.assertIn("才标「突破」", self.js)
        versions = re.findall(r'/(?:样式\.css|界面\.js)\?v=([^"&]+)', self.html)
        self.assertEqual(versions, ["20261229-dailygoal", "20261229-dailygoal"])


class SummaryPbOrderTests(TempDataCase):
    """总结页“新纪录”：最新突破排在最上面；保留名单升序与统计口径不变。"""

    def test_newest_breakthrough_first_within_period_and_api(self):
        a1 = self.add_round("ord:a1", project="Alpha", score=100, ended="2026-12-21T09:00:00+08:00")
        b1 = self.add_round("ord:b1", project="Beta", score=50, ended="2026-12-21T09:10:00+08:00")
        a2 = self.add_round("ord:a2", project="Alpha", score=120, ended="2026-12-21T09:20:00+08:00")
        # 同一 ended_at：后插入（id 更大）的局视为更新，倒序时排在前面。
        c1 = self.add_round("ord:c1", project="Gamma", score=10, ended="2026-12-21T09:30:00+08:00")
        d1 = self.add_round("ord:d1", project="Delta", score=20, ended="2026-12-21T09:30:00+08:00")
        # 同分、更低分都不算新突破；pending 不参与；周期外更晚的突破不进入当日列表。
        self.add_round("ord:a3", project="Alpha", score=120, ended="2026-12-21T09:40:00+08:00")
        self.add_round("ord:a4", project="Alpha", score=110, ended="2026-12-21T09:50:00+08:00")
        self.add_round("ord:p", project="Alpha", score=999, ended="2026-12-21T10:00:00+08:00", score_state="pending", state="pending")
        a5 = self.add_round("ord:a5", project="Alpha", score=130, ended="2026-12-22T00:00:01+08:00")

        day = analytics.summary(self.conn, "day", "2026-12-21")
        self.assertEqual([x["round_id"] for x in day["pbs"]], [d1, c1, a2, b1, a1])
        self.assertEqual(day["current"]["new_pbs"], 5)
        self.assertEqual([x["date"] for x in day["pbs"]], ["2026-12-21"] * 5)
        status, payload = service.api_summary(self.conn, {"period": "day", "anchor": "2026-12-21"})
        self.assertEqual(status, 200)
        self.assertEqual([x["round_id"] for x in payload["pbs"]], [d1, c1, a2, b1, a1])

        week = analytics.summary(self.conn, "week", "2026-12-21")
        self.assertEqual([x["round_id"] for x in week["pbs"]], [a5, d1, c1, a2, b1, a1])
        self.assertEqual(week["current"]["new_pbs"], 6)
        # 保留/清理使用的历史突破名单仍按 ended_at,id 升序，不被展示顺序影响。
        self.assertEqual(
            [x["round_id"] for x in cycle.record_breakthroughs(self.conn)],
            [a1, b1, a2, c1, d1, a5],
        )

    def test_newest_first_uses_ended_at_not_round_id_and_follows_game_filter(self):
        r1 = self.add_round("ord2:r1", project="Alpha", score=100, ended="2026-12-22T10:00:00+08:00")
        r2 = self.add_round("ord2:r2", project="Alpha", score=110, ended="2026-12-22T11:00:00+08:00")
        # 补录一局结束时间更早、但 id 更大的对局：列表应按 ended_at 排在 r1/r2 之后。
        back = self.add_round("ord2:back", project="Alpha", score=90, ended="2026-12-22T08:00:00+08:00")
        k1 = self.add_round("ord2:k1", game="kovaaks", project="Kovaak", score=7.0, ended="2026-12-22T10:30:00+08:00")
        k2 = self.add_round("ord2:k2", game="kovaaks", project="Kovaak", score=7.5, ended="2026-12-22T11:30:00+08:00")
        pending = self.add_round("ord2:p", project="Alpha", score=200, ended="2026-12-22T12:00:00+08:00", score_state="pending", state="pending")

        s = analytics.summary(self.conn, "day", "2026-12-22")
        self.assertEqual([x["round_id"] for x in s["pbs"]], [k2, r2, k1, r1, back])
        self.assertEqual(s["current"]["new_pbs"], 5)
        # 当前游戏筛选后顺序仍是最新在前，只含该游戏的突破。
        kovaaks = analytics.summary(self.conn, "day", "2026-12-22", game="kovaaks")
        self.assertEqual([x["round_id"] for x in kovaaks["pbs"]], [k2, k1])
        self.assertEqual(kovaaks["current"]["new_pbs"], 2)

        expected = {r1, r2, back, k1, k2}
        self.assertEqual({x["round_id"] for x in s["pbs"]}, expected)
        self.assertEqual({x["round_id"] for x in cycle.record_breakthroughs(self.conn)}, expected)
        self.assertNotIn(pending, expected)


if __name__ == "__main__":
    unittest.main(verbosity=2)
