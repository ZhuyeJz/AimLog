from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import threading
import time
import urllib.request
from pathlib import Path

# When launched from a shortcut, the current directory may be unrelated.
sys.path.insert(0, str(Path(__file__).resolve().parent))

from 瞄准日志 import 分析 as analytics, 开机自启 as autostart, 自动复盘 as auto_review, 录制 as capture, 数据库 as db, 桌面 as desktop, 导入 as importer, 路径 as paths, 录像保留 as retention, 服务 as server  # noqa: E402


def _setup_logging() -> None:
    try:
        paths.get_data_dir(create=True)
        logfile = paths.logs_dir() / "aimlog.log"
        logging.basicConfig(
            level=logging.INFO,
            format="%(asctime)s %(levelname)s %(name)s %(message)s",
            handlers=[logging.FileHandler(logfile, encoding="utf-8")],
        )
    except OSError:
        logging.basicConfig(level=logging.INFO)


def _post_for_show(port: int) -> bool:
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/ui/show", data=b"{}", headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=3) as r:
            return r.status == 200
    except Exception:
        return False


def _background(stop_event: threading.Event, port: int) -> None:
    last_scan = 0.0
    while not stop_event.is_set():
        conn = None
        try:
            if (paths.get_data_dir() / ".move.lock").exists():
                stop_event.wait(0.5)
                continue
            conn = db.connect()
            interval = max(2, int(float(db.get_setting(conn, "scan_interval_seconds", "5") or 5)))
            now = time.time()
            if now - last_scan >= interval:
                if db.get_setting_bool(conn, "auto_import_enabled", True):
                    try:
                        importer.scan_and_import(conn)
                    except Exception:
                        logging.exception("auto import failed")
                last_scan = now
            # 自动复盘：正在录制或游戏在前台时传 busy 让它等待；每轮检查，命中规则才请求模型。
            try:
                busy = bool(capture.get_manager().state().get("recording")) or capture.foreground_game() is not None
                auto_review.check_and_queue(conn, busy=busy)
            except Exception:
                logging.exception("auto review check failed")
            try:
                retention.apply(conn)
            except Exception:
                logging.exception("retention maintenance failed")
        except Exception:
            logging.exception("background loop error")
        finally:
            if conn:
                conn.close()
        stop_event.wait(2.0)


def run_server(show_window: bool, port: int) -> int:
    stop_event = threading.Event()
    srv = None
    try:
        srv = server.create_server(port)
    except OSError:
        # Another AimLog instance (or another local service) already owns the port.
        if server.is_running(port):
            if show_window:
                _post_for_show(port)
            return 0
        logging.exception("cannot bind local AimLog port %s", port)
        return 1

    def quit_app() -> None:
        logging.info("quit requested")
        stop_event.set()
        try:
            capture.stop_manager()
        except Exception:
            pass
        try:
            db.backup_database()
        except Exception:
            logging.exception("backup on quit failed")
        # 必须先关界面，再 shutdown HTTP 服务：shutdown 会让主线程的
        # serve_forever 返回并结束进程，计时器线程可能在 os._exit 之前被一起
        # 带走，若把关闭窗口放在 shutdown 之后会形成残留空壳。
        try:
            desktop.close_ui_for_quit(wait_seconds=1.5)
        except Exception:
            logging.exception("close UI on quit failed")
        try:
            srv.shutdown()
            srv.server_close()
        except Exception:
            pass
        # The HTTP response has already been written.
        os._exit(0)

    server.set_quit_callback(quit_app)
    # 上一次进程遗留的 AI 复盘任务已经不可能完成：在开始服务前统一标为失败。
    from 瞄准日志 import AI复盘
    AI复盘.recover_interrupted()
    from 瞄准日志 import 对比复盘
    对比复盘.recover_interrupted_group()
    worker = threading.Thread(target=_background, args=(stop_event, port), name="aimlog-background", daemon=True)
    worker.start()
    capture.start_manager()
    desktop.launch_tray()
    if show_window:
        threading.Timer(0.15, desktop.show_ui).start()
    logging.info("AimLog %s started on 127.0.0.1:%s silent=%s", server.APP_VERSION, port, not show_window)
    try:
        srv.serve_forever(poll_interval=0.5)
    except KeyboardInterrupt:
        quit_app()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="AimLog")
    parser.add_argument("--silent", action="store_true", help="start in tray with no window or popup")
    parser.add_argument("--show", action="store_true", help="show the AimLog window (if not already open)")
    parser.add_argument("--install-startup", action="store_true")
    parser.add_argument("--uninstall-startup", action="store_true")
    parser.add_argument("--status", action="store_true")
    args = parser.parse_args(argv)
    _setup_logging()
    port = int(os.environ.get("AIMLOG_PORT", "52731"))
    if args.install_startup:
        db.init_db()
        ok = autostart.set_enabled(True)
        conn = db.connect()
        db.set_setting(conn, "autostart_enabled", "1")
        conn.commit()
        conn.close()
        print("AimLog 开机自启动已开启" if ok else "无法写入开机自启动")
        return 0 if ok else 1
    if args.uninstall_startup:
        autostart.set_enabled(False)
        print("AimLog 开机自启动已关闭")
        return 0
    if args.status:
        print(json.dumps({"running": server.is_running(port), "autostart": autostart.is_enabled(), "command": autostart.get_registered_command()}, ensure_ascii=False))
        return 0
    try:
        db.init_db()
    except Exception:
        logging.exception("db init failed")
        if not args.silent:
            raise
    # Default autostart stays on until the user explicitly turns it off in settings.
    try:
        conn = db.connect()
        enabled = db.get_setting_bool(conn, "autostart_enabled", True)
        conn.close()
        if enabled and not autostart.is_enabled():
            autostart.set_enabled(True)
    except Exception:
        logging.exception("autostart registration failed")
    show_window = not args.silent
    # Even a normal launch may find the silent tray instance already running.
    if server.is_running(port):
        if show_window:
            _post_for_show(port)
        return 0
    try:
        from 瞄准日志 import 数据迁移

        数据迁移.cleanup_pending_old_dirs()
    except Exception:
        logging.exception("pending data dir cleanup failed")
    return run_server(show_window, port)


if __name__ == "__main__":
    sys.exit(main())
