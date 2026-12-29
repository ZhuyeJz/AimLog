from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import logging
import os
import shutil
import subprocess
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from . import 分析 as analytics, 周期 as periods, 数据库 as db, 鼠标输入 as rawinput, 路径 as paths, 录像保留 as retention, 时间工具 as timeutil

LOG = logging.getLogger("aimlog.capture")

CREATE_NO_WINDOW = 0x08000000
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
BELOW_NORMAL_PRIORITY_CLASS = 0x00004000
CLIP_PENDING_HOURS = periods.VIDEO_PENDING_HOURS
CLIP_POLL_INTERVAL = 0.15

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
user32.GetForegroundWindow.restype = wt.HWND
user32.GetWindowThreadProcessId.argtypes = [wt.HWND, ctypes.POINTER(wt.DWORD)]
user32.GetWindowRect.argtypes = [wt.HWND, ctypes.POINTER(wt.RECT)]
user32.IsWindowVisible.argtypes = [wt.HWND]
kernel32.OpenProcess.restype = wt.HANDLE
kernel32.QueryFullProcessImageNameW.argtypes = [wt.HANDLE, wt.DWORD, wt.LPWSTR, ctypes.POINTER(wt.DWORD)]
kernel32.CloseHandle.argtypes = [wt.HANDLE]


def ffmpeg_exe() -> Path | None:
    candidate = paths.APP_DIR / "内置工具" / "音视频编码器" / "音视频编码器.exe"
    if candidate.is_file():
        return candidate
    for env in ("AIMLOG_FFMPEG",):
        p = os.environ.get(env)
        if p and Path(p).is_file():
            return Path(p)
    return None


def audio_capture_exe() -> Path | None:
    candidate = paths.APP_DIR / "内置工具" / "桌面声音采集器" / "桌面声音采集器.exe"
    if candidate.is_file():
        return candidate
    p = os.environ.get("AIMLOG_AUDIO_CAPTURE_EXE")
    if p and Path(p).is_file():
        return Path(p)
    return None


def normalize_audio_source(value: Any) -> str:
    return "desktop" if str(value or "").lower() == "desktop" else "game"


def probe_audio_capture(
    exe: Path | None = None, timeout: float = 3.0, *, source: str = "desktop", pid: int | None = None,
) -> tuple[bool, str]:
    """检查声音采集是否可用；source=game 只用进程回环，绝不回退到整个桌面。"""
    exe = exe or audio_capture_exe()
    if not exe:
        return False, "未找到桌面声音采集器"
    source = normalize_audio_source(source)
    args = [str(exe), "--probe"]
    if source == "game":
        if not pid or int(pid) <= 0:
            return False, "仅录游戏声音需要有效的游戏进程编号"
        args += ["--pid", str(int(pid))]
    try:
        proc = subprocess.run(
            args, capture_output=True, timeout=timeout, creationflags=CREATE_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"桌面声音设备探测失败：{exc}"
    text = (proc.stdout or b"").decode("utf-8", "replace").strip()
    data: dict[str, Any] = {}
    if text:
        try:
            data = json.loads(text.splitlines()[-1])
        except (ValueError, IndexError):
            data = {}
    if proc.returncode == 0 and data.get("ok"):
        return True, ""
    label = "游戏进程声音" if source == "game" else "桌面声音设备"
    return False, str(data.get("error") or f"{label}不可用（探测退出码 {proc.returncode}）")


def build_clip_command(
    ffmpeg: str | Path,
    input_path: str | Path,
    out: str | Path,
    start_offset: float,
    duration: float,
    *,
    audio_input: str | Path | None = None,
    audio_offset: float | None = None,
    audio_delay: float = 0.0,
) -> list[str]:
    """生成裁片命令（纯函数，便于单元测试）。

    audio_input 为 None 或坏文件回退时输出纯视频；有音频时把 16-bit PCM WAV 与
    视频按共同墙钟起点对齐后编码成 AAC。audio_delay > 0 表示音频比片段开头晚，
    用 -itsoffset 在开头补同等时长的静音。
    """
    cmd: list[str] = [
        str(ffmpeg), "-hide_banner", "-loglevel", "warning", "-nostdin", "-y",
        "-ss", f"{max(0.0, start_offset):.3f}", "-i", str(input_path),
    ]
    if audio_input is not None and audio_offset is not None:
        if audio_delay > 0.0005:
            cmd += ["-itsoffset", f"{audio_delay:.3f}"]
        cmd += ["-ss", f"{max(0.0, audio_offset):.3f}", "-i", str(audio_input)]
        cmd += [
            "-t", f"{max(0.0, duration):.3f}",
            "-map", "0:v:0", "-map", "1:a:0?",
            "-c:v", "h264_nvenc", "-preset", "p5", "-cq", "26", "-g", "60", "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "48000", "-ac", "2",
            "-movflags", "+faststart", str(out),
        ]
    else:
        cmd += [
            "-t", f"{max(0.0, duration):.3f}",
            "-map", "0:v:0",
            "-c:v", "h264_nvenc", "-preset", "p5", "-cq", "26", "-g", "60", "-pix_fmt", "yuv420p",
            "-an", "-movflags", "+faststart", str(out),
        ]
    return cmd


def compute_audio_timing(
    video_start: datetime, clip_start_offset: float, audio_start: datetime | None,
) -> tuple[float, float] | None:
    """按共同墙钟计算裁片时音频输入的 (-ss 偏移, 需要前置补齐的秒数)。

    video_start 是会话记录的 started_at；clip_start_offset 是片段起点相对视频
    会话起点的秒数；audio_start 是采集器报告的开始墙钟。音频开始得比片段早时
    直接 seek 到对应位置；晚于片段开头时从 0 开始并在输出开头补静音。
    """
    if audio_start is None:
        return None
    clip_wall_start = video_start + timedelta(seconds=clip_start_offset)
    delta = (clip_wall_start - audio_start).total_seconds()
    if delta >= 0:
        return delta, 0.0
    return 0.0, -delta


def _window_info(hwnd: int) -> dict[str, Any] | None:
    if not hwnd:
        return None
    pid = wt.DWORD(0)
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    if not pid.value:
        return None
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not handle:
        return None
    try:
        buf = ctypes.create_unicode_buffer(2048)
        size = wt.DWORD(len(buf))
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return None
        exe = buf.value
    finally:
        kernel32.CloseHandle(handle)
    name = Path(exe).name.lower()
    game = None
    if ("aimlab" in name and not any(x in name for x in ("crash", "link", "handler"))) or name == "aimlab.exe":
        game = "aimlabs"
    elif "fpsaimtrainer" in name and ("shipping" in name or name == "fpsaimtrainer.exe"):
        game = "kovaaks"
    if not game:
        return None
    rect = wt.RECT()
    if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
        return None
    return {
        "hwnd": int(hwnd),
        "pid": int(pid.value),
        "exe": exe,
        "game": game,
        "title": "",
        "rect": [rect.left, rect.top, rect.right, rect.bottom],
        "width": rect.right - rect.left,
        "height": rect.bottom - rect.top,
        "visible": bool(user32.IsWindowVisible(hwnd)),
    }


def foreground_game() -> dict[str, Any] | None:
    hwnd = user32.GetForegroundWindow()
    if not hwnd:
        return None
    info = _window_info(int(hwnd))
    if not info or not info["visible"]:
        return None
    if info["width"] < 320 or info["height"] < 240:
        return None
    return info


def grab_window_png(hwnd: int, out_file: str | Path, timeout: int = 20) -> bool:
    """Take a still of the game window currently visible on screen.

    Called only for a very recent round while the same game is still the
    foreground window, to keep the game-provided summary as evidence.
    """
    helper = paths.HELPERS_DIR / "截取窗口.ps1"
    ps = os.environ.get("SystemRoot", r"C:\Windows") + r"\System32\WindowsPowerShell\v1.0\powershell.exe"
    try:
        proc = subprocess.run(
            [ps, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(helper),
             "-Hwnd", str(hwnd), "-OutFile", str(out_file)],
            capture_output=True, timeout=timeout, creationflags=CREATE_NO_WINDOW,
        )
        return proc.returncode == 0 and Path(out_file).is_file() and Path(out_file).stat().st_size > 1000
    except (OSError, subprocess.TimeoutExpired):
        return False


def _log(message: str) -> None:
    LOG.info(message)


class CaptureManager:
    """Silent per-game-session recorder and per-round clip extractor.

    It records only while the supported game window is the foreground window.
    The complete session is written as MPEG-TS (crash-tolerant); each completed
    round is then cut from the session using its game-supplied start/end time.
    """

    def __init__(self, process_started: datetime | None = None):
        self.stop_event = threading.Event()
        self.wake_event = threading.Event()
        self.thread: threading.Thread | None = None
        self.processor_thread: threading.Thread | None = None
        self.active: dict[str, Any] | None = None
        self.last_supported: datetime | None = None
        self._lock = threading.RLock()
        self.process_started = process_started or timeutil.now_local()
        self.last_error: str | None = None
        self.last_audio_error: str | None = None
        self._retry_after: dict[int, float] = {}
        self._missing_marked: set[int] = set()
        self._clip_running = threading.Event()

    def start(self) -> None:
        if self.thread and self.thread.is_alive():
            return
        self._cleanup_stale_snapshots()
        self.thread = threading.Thread(target=self._monitor_loop, name="aimlog-capture-monitor", daemon=True)
        self.processor_thread = threading.Thread(target=self._process_loop, name="aimlog-capture-clips", daemon=True)
        self.thread.start()
        self.processor_thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        self.wake_event.set()
        with self._lock:
            if self.active:
                self._stop_session("app_exit")

    def wake(self) -> None:
        self.wake_event.set()

    def _monitor_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                self._tick()
            except Exception:
                LOG.exception("capture monitor error")
            self.wake_event.wait(1.0)
            self.wake_event.clear()

    def _process_loop(self) -> None:
        while not self.stop_event.is_set():
            try:
                self._process_recent_rounds()
                conn = db.connect()
                try:
                    self._cleanup_audio_files(conn)
                    retention.apply(conn)
                finally:
                    conn.close()
            except Exception:
                LOG.exception("clip processing error")
            self.stop_event.wait(2.0)

    def _clip_should_yield(self) -> bool:
        """实时录制优先：录制会话存在或支持的游戏在前台时，不启动/继续裁片重编码。"""
        if self.active is not None:
            return True
        return foreground_game() is not None

    def _run_clip_process(self, cmd: list[str], out: Path) -> tuple[int, bytes, bool]:
        """执行一次裁片 FFmpeg；游戏回到前台/录制开始时中止并留给稍后重试。

        返回 (exit_code, stderr_tail, yielded)。yielded=True 表示本次主动让路，
        输出文件可能残留，调用方应删除并保持 round 待处理。裁片进程降为
        低于正常优先级，避免与游戏/实时采集争抢 CPU。
        """
        log_path = out.parent / f".{out.stem}.clip-stderr.log"
        try:
            log_path.unlink(missing_ok=True)
        except OSError:
            pass
        self._clip_running.set()
        try:
            if self._clip_should_yield():
                return -1, b"", True
            try:
                log_fh = open(log_path, "wb")
            except OSError as exc:
                return -1, str(exc).encode("utf-8", "replace"), False
            try:
                proc = subprocess.Popen(
                    cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=log_fh,
                    creationflags=CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS,
                )
                deadline = time.monotonic() + 180.0
                yielded = False
                while proc.poll() is None:
                    if self._clip_should_yield():
                        yielded = True
                        break
                    if time.monotonic() >= deadline:
                        break
                    try:
                        proc.wait(timeout=CLIP_POLL_INTERVAL)
                    except subprocess.TimeoutExpired:
                        pass
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=3)
                rc = int(proc.returncode if proc.returncode is not None else -1)
            finally:
                log_fh.close()
            try:
                err = log_path.read_bytes()[-8192:]
            except OSError:
                err = b""
            return rc, err, yielded
        finally:
            self._clip_running.clear()
            try:
                log_path.unlink(missing_ok=True)
            except OSError:
                pass

    def _capture_enabled(self) -> bool:
        conn = db.connect()
        try:
            return db.get_setting_bool(conn, "capture_enabled", True)
        finally:
            conn.close()

    def _audio_enabled(self) -> bool:
        conn = db.connect()
        try:
            return db.get_setting_bool(conn, "capture_audio_enabled", True)
        finally:
            conn.close()

    def _audio_source(self) -> str:
        conn = db.connect()
        try:
            return normalize_audio_source(db.get_setting(conn, "capture_audio_source", "game"))
        finally:
            conn.close()

    def _cleanup_stale_snapshots(self) -> None:
        """清理上次异常退出可能遗留的裁片快照（超过 1 小时的）。"""
        cap = paths.get_data_dir() / "captures"
        if not cap.is_dir():
            return
        cutoff = time.time() - 3600
        for p in cap.glob(".snapshot-*"):
            try:
                if p.is_file() and p.stat().st_mtime < cutoff:
                    p.unlink(missing_ok=True)
            except OSError:
                pass

    def _start_audio_capture(
        self, video_out: Path, *, source: str = "desktop", pid: int | None = None,
    ) -> tuple[dict[str, Any] | None, str | None]:
        """启动声音采集器并等到它写出首帧时间戳；失败只返回错误，不抛异常。

        source='game' 只抓目标游戏进程树的音频（Windows 进程回环），失败不会偷偷改录桌面。
        source='desktop' 抓默认播放设备的全部桌面混音。
        """
        source = normalize_audio_source(source)
        exe = audio_capture_exe()
        if not exe:
            return None, "未找到桌面声音采集器"
        ok, err = probe_audio_capture(exe, source=source, pid=pid)
        if not ok:
            return None, err
        wav = video_out.with_name(video_out.stem + ".audio.wav")
        meta = Path(str(wav) + ".meta.json")
        try:
            meta.unlink(missing_ok=True)
        except OSError:
            pass
        log_fh = None
        try:
            log_path = paths.logs_dir() / "audio-capture.log"
            log_fh = open(log_path, "ab")
            log_fh.write((f"\n--- {time.strftime('%Y-%m-%d %H:%M:%S')} {wav.name} source={source} pid={pid if source == 'game' else '-'} ---\n").encode("utf-8", "replace"))
            log_fh.flush()
            args = [str(exe), "--out", str(wav), "--meta", str(meta)]
            if source == "game":
                args += ["--pid", str(int(pid))]
            proc = subprocess.Popen(
                args,
                stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log_fh, creationflags=CREATE_NO_WINDOW,
            )
        except OSError as exc:
            if log_fh:
                try:
                    log_fh.close()
                except OSError:
                    pass
            return None, f"启动桌面声音采集器失败：{exc}"
        data: dict[str, Any] | None = None
        deadline = time.monotonic() + 2.5
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            if meta.is_file():
                try:
                    raw = json.loads(meta.read_text(encoding="utf-8"))
                    if raw.get("started_unix_ms") and raw.get("state") == "recording":
                        data = raw
                        break
                except (OSError, ValueError):
                    pass
            time.sleep(0.03)
        if data is None:
            msg = "桌面声音采集器启动失败"
            try:
                if meta.is_file():
                    msg = json.loads(meta.read_text(encoding="utf-8")).get("error") or msg
            except (OSError, ValueError):
                pass
            try:
                if proc.poll() is None:
                    proc.terminate()
                    try:
                        proc.wait(timeout=2)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                elif proc.stdin:
                    proc.stdin.close()
            except (OSError, ValueError):
                pass
            try:
                if log_fh:
                    log_fh.close()
            except OSError:
                pass
            return None, f"{msg}（详见 logs/audio-capture.log）"
        started_dt = timeutil.local_dt_from_epoch(float(data["started_unix_ms"]))
        rel = (Path("captures") / "sessions" / wav.name).as_posix()
        return {
            "proc": proc, "path": wav, "rel_path": rel, "meta": meta, "log_fh": log_fh,
            "started_at": timeutil.iso_local(started_dt), "started_dt": started_dt,
            "source": source, "pid": int(pid) if source == "game" and pid else None,
        }, None

    def _stop_audio_capture(self, audio: dict[str, Any], timeout: float = 5.0) -> tuple[str, str | None]:
        """优雅停止采集器并回填 WAV 头；返回 (audio_state, error)。"""
        state = "failed"
        err: str | None = None
        proc: subprocess.Popen | None = audio.get("proc")
        try:
            if proc is not None and proc.poll() is None:
                try:
                    if proc.stdin:
                        proc.stdin.write(b"q\n")
                        proc.stdin.flush()
                except (OSError, ValueError):
                    pass
                try:
                    proc.wait(timeout=timeout)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=2)
            if proc is not None:
                if proc.returncode == 0:
                    state = "done"
                else:
                    err = f"桌面声音采集器退出码 {proc.returncode}"
        except OSError as exc:
            err = str(exc)
        try:
            if audio.get("log_fh"):
                audio["log_fh"].close()
        except OSError:
            pass
        return state, err

    def _cleanup_audio_files(self, conn) -> None:
        """删除已不再被任何待处理对局需要的临时音频（会话结束 10 分钟后）。"""
        cutoff = timeutil.iso_local(timeutil.now_local() - timedelta(minutes=10))
        rows = conn.execute(
            """
            SELECT id, game, started_at, ended_at, audio_path FROM capture_sessions
            WHERE audio_path IS NOT NULL AND state != 'recording' AND ended_at IS NOT NULL
              AND ended_at <= ? AND audio_state IN ('done', 'failed')
            """,
            (cutoff,),
        ).fetchall()
        for s in rows:
            pending = conn.execute(
                "SELECT COUNT(*) FROM rounds WHERE video_state = 'none' AND ended_at >= ? AND ended_at <= ?",
                (s["started_at"], s["ended_at"]),
            ).fetchone()[0]
            if pending:
                continue
            p = paths.get_data_dir() / s["audio_path"]
            done = True
            for q in (p, Path(str(p) + ".meta.json")):
                try:
                    q.unlink(missing_ok=True)
                except OSError as exc:
                    done = False
                    LOG.warning("audio cleanup failed %s: %s", q, exc)
            if done:
                conn.execute("UPDATE capture_sessions SET audio_state = 'removed' WHERE id = ?", (s["id"],))
        # 24 小时以上、没有任何会话引用的孤立 WAV/meta（上次崩溃遗留）。
        sess_dir = paths.get_data_dir() / "captures" / "sessions"
        if sess_dir.is_dir():
            known = {row["audio_path"] for row in conn.execute("SELECT audio_path FROM capture_sessions WHERE audio_path IS NOT NULL")}
            old = time.time() - 24 * 3600
            for p in list(sess_dir.glob("*.audio.wav")) + list(sess_dir.glob("*.audio.wav.meta.json")):
                try:
                    rel = (Path("captures") / "sessions" / p.name.split(".meta.json")[0]).as_posix()
                    if rel not in known and p.stat().st_mtime < old:
                        p.unlink(missing_ok=True)
                except OSError:
                    pass
        conn.commit()

    def _tick(self) -> None:
        now = timeutil.now_local()
        if not self._capture_enabled():
            if self.active:
                self._stop_session("paused")
            return
        info = foreground_game()
        if info:
            self.last_supported = now
            if not self.active:
                self._start_session(info)
            elif self.active["hwnd"] != info["hwnd"] or self.active["game"] != info["game"]:
                self._stop_session("window_changed")
                self._start_session(info)
            return
        if self.active and self.last_supported and (now - self.last_supported).total_seconds() > 3:
            self._stop_session("game_not_foreground")

    def _start_session(self, info: dict) -> None:
        ff = ffmpeg_exe()
        if not ff:
            self.last_error = "未找到 FFmpeg，无法录制"
            return
        # 后台裁片与实时录制共用 GPU/NVENC。开始抓帧前先让裁片进程退出，
        # 避免上一局的裁片重编码把这一局开头的采集帧挤掉。
        wait_until = time.monotonic() + 1.5
        while self._clip_running.is_set() and time.monotonic() < wait_until:
            time.sleep(0.05)
        if self._clip_running.is_set():
            _log("clip job still finishing when recording starts; live capture takes priority")
        rel_dir = Path("captures") / "sessions"
        out_dir = paths.get_data_dir() / rel_dir
        out_dir.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S")
        rel = rel_dir / f"{stamp}_{info['game']}_{info['pid']}.mp4"
        out = paths.get_data_dir() / rel
        # 先启动声音采集（仅游戏进程树 / 整个桌面），保证声音时间轴从画面第一帧之前就已开始。
        audio_enabled = self._audio_enabled()
        audio_source = self._audio_source()
        audio_info: dict[str, Any] | None = None
        audio_error: str | None = None
        if audio_enabled:
            audio_info, audio_error = self._start_audio_capture(out, source=audio_source, pid=info.get("pid"))
        audio_state = "recording" if audio_info else ("failed" if audio_error else "none")
        # Windows Graphics Capture targets one HWND; never records the desktop.
        graph = f"gfxcapture=hwnd=0x{info['hwnd']:X}:max_framerate=60:capture_cursor=0"
        cmd = [
            str(ff), "-hide_banner", "-loglevel", "warning",
            "-f", "lavfi", "-i", graph,
            "-c:v", "h264_nvenc", "-preset", "p5", "-cq", "26", "-g", "60",
            "-an", "-movflags", "+frag_keyframe+empty_moov+default_base_moof", "-flush_packets", "1", "-y", str(out),
        ]
        log_path = paths.logs_dir() / "ffmpeg-capture.log"
        log_fh = open(log_path, "ab")
        try:
            proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log_fh, creationflags=CREATE_NO_WINDOW)
        except OSError as exc:
            log_fh.close()
            if audio_info:
                try:
                    self._stop_audio_capture(audio_info)
                except Exception:
                    pass
            self.last_error = f"启动录制失败：{exc}"
            _log(self.last_error)
            return
        started = timeutil.now_local()
        conn = db.connect()
        try:
            cur = conn.execute(
                """
                INSERT INTO capture_sessions(game, pid, hwnd, exe, started_at, path, state,
                                             audio_path, audio_started_at, audio_state, audio_error, audio_source)
                VALUES(?, ?, ?, ?, ?, ?, 'recording', ?, ?, ?, ?, ?)
                """,
                (info["game"], info["pid"], info["hwnd"], info["exe"], timeutil.iso_local(started), rel.as_posix(),
                 audio_info["rel_path"] if audio_info else None,
                 audio_info["started_at"] if audio_info else None,
                 audio_state, audio_error, audio_source if audio_enabled else None),
            )
            session_id = int(cur.lastrowid)
            conn.commit()
        finally:
            conn.close()
        with self._lock:
            raw = rawinput.RawInputCapture(out.with_suffix(".input.bin"), label=f"{info['game']}:{info['pid']}")
            raw_ok = raw.start(wait_seconds=1.5)
            if not raw_ok:
                _log(f"raw input capture unavailable: {raw.error or 'unknown'}")
            self.active = {
                "session_id": session_id, "game": info["game"], "pid": info["pid"], "hwnd": info["hwnd"],
                "exe": info["exe"], "started": started, "started_iso": timeutil.iso_local(started),
                "rel_path": rel.as_posix(), "path": out, "proc": proc, "log_fh": log_fh,
                "audio": audio_info, "audio_state": audio_state, "audio_error": audio_error,
                "audio_source": audio_source if audio_enabled else None,
                "input": raw, "input_ok": raw_ok, "input_error": raw.error,
            }
            self.last_error = None
            self.last_audio_error = None if audio_info or not audio_enabled else audio_error
        _log(f"recording started: {info['game']} hwnd=0x{info['hwnd']:X} path={rel} audio={audio_state} source={audio_source if audio_enabled else 'off'}")

    def _stop_session(self, reason: str) -> None:
        with self._lock:
            active = self.active
            self.active = None
        if not active:
            return
        raw = active.get("input")
        if raw:
            try:
                raw.stop()
                if raw.error:
                    _log(f"raw input capture note: {raw.error}")
            except Exception as exc:
                _log(f"raw input stop failed: {exc}")
        proc: subprocess.Popen = active["proc"]
        try:
            if proc.poll() is None:
                try:
                    if proc.stdin:
                        proc.stdin.write(b"q\n")
                        proc.stdin.flush()
                except (OSError, ValueError):
                    pass
                try:
                    proc.wait(timeout=8)
                except subprocess.TimeoutExpired:
                    proc.terminate()
                    try:
                        proc.wait(timeout=4)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                        proc.wait(timeout=3)
        except OSError:
            pass
        try:
            active["log_fh"].close()
        except OSError:
            pass
        audio_state = active.get("audio_state", "none")
        audio_error = active.get("audio_error")
        audio = active.get("audio")
        if audio:
            audio_state, audio_err = self._stop_audio_capture(audio)
            if audio_err:
                audio_error = audio_err
                self.last_audio_error = audio_err
        ended = timeutil.now_local()
        conn = db.connect()
        try:
            conn.execute(
                "UPDATE capture_sessions SET ended_at = ?, state = ?, audio_state = ?, audio_error = ? WHERE id = ?",
                (timeutil.iso_local(ended), "done" if proc.returncode in (0, None) else "aborted",
                 audio_state, audio_error, active["session_id"]),
            )
            conn.commit()
        finally:
            conn.close()
        _log(f"recording stopped: session={active['session_id']} reason={reason} rc={proc.returncode} audio={audio_state}")

    def _recent_rounds(self) -> list[sqlite3.Row]:
        import sqlite3

        conn = db.connect()
        try:
            since = (self.process_started - timedelta(hours=3)).isoformat(timespec="seconds")
            now_s = timeutil.now_local().isoformat(timespec="seconds")
            return conn.execute(
                """
                SELECT r.*, p.name AS project_name, p.game AS pgame
                FROM rounds r JOIN projects p ON p.id = r.project_id
                WHERE r.video_state = 'none' AND r.local_date >= ? AND r.ended_at <= ?
                ORDER BY r.ended_at, r.id
                """,
                ((self.process_started - timedelta(hours=3)).date().isoformat(), now_s),
            ).fetchall()
        finally:
            conn.close()

    def _process_recent_rounds(self) -> None:
        if self._clip_should_yield():
            return
        now = timeutil.now_local()
        conn = db.connect()
        try:
            rounds = conn.execute(
                """
                SELECT r.id, r.uid, r.game, r.started_at, r.ended_at, r.video_state, r.source, r.created_at,
                       p.name AS project_name
                FROM rounds r JOIN projects p ON p.id = r.project_id
                WHERE r.video_state = 'none' AND r.ended_at IS NOT NULL
                  AND r.ended_at >= ? AND r.ended_at <= ?
                ORDER BY r.ended_at DESC, r.id DESC
                """,
                (
                    timeutil.iso_local(self.process_started - timedelta(hours=CLIP_PENDING_HOURS)),
                    timeutil.iso_local(now - timedelta(seconds=2)),
                ),
            ).fetchall()
            for r in rounds:
                if self._clip_should_yield():
                    break
                rid = int(r["id"])
                end_dt = timeutil.parse_iso(r["ended_at"])
                if not end_dt or (now - end_dt).total_seconds() < 2:
                    continue
                if time.monotonic() < self._retry_after.get(rid, 0):
                    continue
                sessions = conn.execute(
                    """
                    SELECT * FROM capture_sessions
                    WHERE game = ? AND started_at <= ?
                    ORDER BY started_at DESC
                    """,
                    (r["game"], r["ended_at"]),
                ).fetchall()
                chosen = None
                for s in sessions:
                    s_start = timeutil.parse_iso(s["started_at"])
                    s_end = timeutil.parse_iso(s["ended_at"]) if s["ended_at"] else now
                    if not s_start or not s_end:
                        continue
                    start_dt = timeutil.parse_iso(r["started_at"]) or end_dt
                    if s_start <= start_dt + timedelta(seconds=3) and s_end >= end_dt + timedelta(seconds=1):
                        chosen = (s, s_start, s_end, start_dt)
                        break
                if not chosen:
                    # If there was no recording session around this round, mark it missing
                    # after a grace period. Historical imports are excluded by the query.
                    if (now - end_dt).total_seconds() > 45:
                        conn.execute("UPDATE rounds SET video_state = 'missing' WHERE id = ?", (rid,))
                        conn.commit()
                    continue
                s, s_start, s_end, start_dt = chosen
                source_path = paths.get_data_dir() / s["path"]
                if not source_path.is_file() or source_path.stat().st_size < 1024:
                    if (now - end_dt).total_seconds() > 45:
                        conn.execute("UPDATE rounds SET video_state = 'missing' WHERE id = ?", (rid,))
                        conn.commit()
                    continue
                # If the session is still recording, work from a stable snapshot of the TS.
                active = self.active if self.active and self.active["session_id"] == s["id"] else None
                snapshot = None
                audio_snapshot = None
                try:
                    if active:
                        snapshot = paths.get_data_dir() / "captures" / f".snapshot-{rid}.ts"
                        shutil.copyfile(source_path, snapshot)
                        input_path = snapshot
                    else:
                        input_path = source_path
                    start_offset = max(0.0, (start_dt - s_start).total_seconds() - 2.0)
                    end_offset = min((s_end - s_start).total_seconds(), (end_dt - s_start).total_seconds() + 2.5)
                    if end_offset <= start_offset + 0.5:
                        continue
                    clip_dir = paths.media_dir("clips")
                    rel = Path("media") / "clips" / f"round-{rid}.mp4"
                    out = paths.get_data_dir() / rel
                    ff = ffmpeg_exe()
                    if not ff:
                        continue
                    audio_input: Path | None = None
                    audio_offset_val: float | None = None
                    audio_delay = 0.0
                    a_start = timeutil.parse_iso(s["audio_started_at"]) if s["audio_started_at"] else None
                    if s["audio_state"] in ("recording", "done") and s["audio_path"] and a_start:
                        apath = paths.get_data_dir() / s["audio_path"]
                        if apath.is_file() and apath.stat().st_size > 44:
                            try:
                                if active and active.get("audio") and active["audio"].get("rel_path") == s["audio_path"]:
                                    audio_snapshot = paths.get_data_dir() / "captures" / f".snapshot-{rid}.audio.wav"
                                    shutil.copyfile(apath, audio_snapshot)
                                    audio_input = audio_snapshot
                                else:
                                    audio_input = apath
                                timing = compute_audio_timing(s_start, start_offset, a_start)
                                if timing:
                                    audio_offset_val, audio_delay = timing
                            except OSError as exc:
                                _log(f"audio snapshot failed round={rid}: {exc}")
                                audio_input = None
                    attempts: list[tuple[Path | None, float | None, float]] = []
                    if audio_input is not None and audio_offset_val is not None:
                        attempts.append((audio_input, audio_offset_val, audio_delay))
                    attempts.append((None, None, 0.0))
                    success = False
                    last_err = b""
                    audio_failed: bytes | None = None
                    for attempt_audio, attempt_offset, attempt_delay in attempts:
                        if self._clip_should_yield():
                            _log(f"clip deferred round={rid}: live recording or game foreground")
                            return
                        cmd = build_clip_command(
                            ff, input_path, out, start_offset, end_offset - start_offset,
                            audio_input=attempt_audio, audio_offset=attempt_offset, audio_delay=attempt_delay,
                        )
                        rc, last_err, yielded = self._run_clip_process(cmd, out)
                        if yielded:
                            try:
                                out.unlink(missing_ok=True)
                            except OSError:
                                pass
                            _log(f"clip deferred round={rid}: live recording or game foreground")
                            return
                        if rc == 0 and out.is_file() and out.stat().st_size > 500:
                            success = True
                            if attempt_audio is not None:
                                audio_failed = None
                            break
                        if attempt_audio is not None:
                            audio_failed = last_err
                        try:
                            out.unlink(missing_ok=True)
                        except OSError:
                            pass
                    if success:
                        conn.execute(
                            "UPDATE rounds SET video_path = ?, video_state = 'available', updated_at = ? WHERE id = ?",
                            (rel.as_posix(), timeutil.utc_now_iso(), rid),
                        )
                        db.log_change(conn, rid, "video", None, rel.as_posix(), "capture")
                        conn.commit()
                        audio_ok = len(attempts) == 2 and audio_failed is None
                        _log(f"round clip ready: round={rid} project={r['project_name']} audio={'yes' if audio_ok else 'no'}")
                        if audio_failed is not None:
                            _log(f"clip audio fallback round={rid}: {audio_failed[-300:]!r}")
                        retention.apply(conn)
                        # End the session if the game is no longer foreground and nothing else is recording.
                        if self.active is None and not foreground_game():
                            pass
                    else:
                        self._retry_after[rid] = time.monotonic() + 20
                        _log(f"clip failed round={rid}: {last_err[-400:]!r}")
                except Exception as exc:
                    self._retry_after[rid] = time.monotonic() + 20
                    _log(f"clip error round={rid}: {exc}")
                finally:
                    for snap in (snapshot, audio_snapshot):
                        if snap:
                            try:
                                snap.unlink(missing_ok=True)
                            except OSError:
                                pass
        finally:
            conn.close()

    def state(self) -> dict:
        with self._lock:
            a = None if not self.active else {
                "game": self.active["game"], "project": None,
                "since": self.active["started_iso"], "hwnd": self.active["hwnd"],
                "path": self.active["rel_path"],
            }
            audio_active = bool(self.active and self.active.get("audio"))
            active_source = self.active.get("audio_source") if self.active else None
        enabled = self._audio_enabled()
        source = self._audio_source()
        if audio_active:
            audio = {"enabled": enabled, "active": True, "state": "recording", "error": None,
                     "source": active_source or source}
        elif not enabled:
            audio = {"enabled": False, "active": False, "state": "disabled", "error": None, "source": source}
        elif self.last_audio_error:
            audio = {"enabled": True, "active": False, "state": "failed", "error": self.last_audio_error, "source": source}
        else:
            audio = {"enabled": True, "active": False, "state": "idle", "error": None, "source": source}
        return {
            "recording": bool(a), "active": a, "last_error": self.last_error,
            "audio": audio, "audio_enabled": enabled, "last_audio_error": self.last_audio_error,
        }


_manager: CaptureManager | None = None


def get_manager() -> CaptureManager:
    global _manager
    if _manager is None:
        _manager = CaptureManager()
    return _manager


def start_manager() -> CaptureManager:
    m = get_manager()
    m.start()
    return m


def stop_manager() -> None:
    global _manager
    if _manager:
        _manager.stop()


def attach_video_for_test(conn, round_id: int, source_file: Path, video_rel: str) -> None:
    conn.execute("UPDATE rounds SET video_path = ?, video_state = 'available' WHERE id = ?", (video_rel, round_id))
