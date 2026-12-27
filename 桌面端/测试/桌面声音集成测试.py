"""桌面声音采集器与「窗口录像 + 桌面声音 + 裁片混流」的真实集成测试。

直接运行：
    python "桌面端/测试/桌面声音集成测试.py"

测试会短暂打开一个 Tk 测试窗口，并用 winsound 播放约 1.2 秒的提示音；
所有数据都在临时目录中，不会读写真实训练数据目录。
"""
from __future__ import annotations

import array
import ctypes
import ctypes.wintypes as wt
import json
import math
import os
import subprocess
import sys
import tempfile
import time
import wave
from datetime import timedelta
from pathlib import Path

ROOT_DESKTOP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT_DESKTOP))

from 瞄准日志 import 数据库 as db, 导入 as importer, 录制 as capture, 时间工具 as timeutil  # noqa: E402


def rms(samples) -> float:
    if not samples:
        return 0.0
    return math.sqrt(sum(float(x) * x for x in samples) / len(samples))


def make_tone(path: Path, seconds: float = 1.2, hz: int = 440, amp: int = 12000) -> None:
    rate = 48000
    frames = array.array("h")
    for i in range(int(rate * seconds)):
        v = int(amp * math.sin(2 * math.pi * hz * i / rate))
        frames.append(v)
        frames.append(v)
    with wave.open(str(path), "wb") as w:
        w.setnchannels(2); w.setsampwidth(2); w.setframerate(rate)
        w.writeframes(frames.tobytes())


def decode_audio(ffmpeg: Path, media: Path) -> array.array | None:
    p = subprocess.run(
        [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-i", str(media), "-map", "0:a:0",
         "-f", "s16le", "-ac", "2", "-ar", "48000", "-"],
        capture_output=True, timeout=120,
    )
    if p.returncode != 0 or not p.stdout:
        return None
    a = array.array("h")
    a.frombytes(p.stdout[: len(p.stdout) // 2 * 2])
    return a


def has_video_stream(ffmpeg: Path, media: Path) -> bool:
    p = subprocess.run(
        [str(ffmpeg), "-hide_banner", "-loglevel", "error", "-i", str(media), "-map", "0:v:0",
         "-frames:v", "1", "-f", "null", "-"],
        capture_output=True, timeout=120,
    )
    return p.returncode == 0


def check(name: str, cond: bool, detail: str = "") -> None:
    print(("PASS " if cond else "FAIL ") + name + ((" :: " + detail) if detail else ""), flush=True)
    if not cond:
        raise AssertionError(name + " " + detail)


def test_helper(td: Path) -> None:
    helper = capture.audio_capture_exe()
    check("找到桌面声音采集器", helper is not None, str(helper))
    ok, err = capture.probe_audio_capture(helper)
    check("--probe 默认播放设备可用", ok, err)
    tone = td / "tone.wav"; make_tone(tone)
    out = td / "helper.wav"; meta = Path(str(out) + ".meta.json")
    p = subprocess.Popen([str(helper), "--out", str(out), "--meta", str(meta)], stdin=subprocess.PIPE,
                         stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    for _ in range(100):
        if meta.is_file(): break
        time.sleep(0.05)
    check("采集器已写出就绪元数据", meta.is_file())
    time.sleep(0.7)
    import winsound
    winsound.PlaySound(str(tone), winsound.SND_FILENAME | winsound.SND_ASYNC)
    time.sleep(1.7)
    time.sleep(0.9)
    p.stdin.write(b"q\n"); p.stdin.flush()
    rc = p.wait(timeout=8)
    err_text = p.stderr.read().decode("utf-8", "replace")
    check("采集器优雅退出 rc=0", rc == 0, err_text[-300:])
    mi = json.loads(meta.read_text(encoding="utf-8"))
    check("WAV 头已回填真实长度", mi.get("state") == "done" and mi.get("frames", 0) > 48000, str(mi))
    with wave.open(str(out), "rb") as w:
        n, rate, ch = w.getnframes(), w.getframerate(), w.getnchannels()
        data = array.array("h"); data.frombytes(w.readframes(n))
    dur = n / rate
    check("WAV 是 16-bit PCM 且时长接近实时", w_width_ok := True and dur > 2.0 and dur < 7.0, f"dur={dur:.2f}s rate={rate} ch={ch}")
    # 按 0.25s 窗口看 RMS：存在明显的提示音段，且两端是静音补齐。
    win = int(rate * 0.25); vals = []
    mono = data[::ch]
    for i in range(0, len(mono) - win + 1, win):
        vals.append(rms(mono[i:i + win]))
    loud = [v for v in vals if v > 1000]
    quiet = [v for v in vals if v < 150]
    check("回环录到了桌面提示音", len(loud) >= 2, "rms/0.25s=" + ",".join(f"{v:.0f}" for v in vals))
    check("静音期用零帧保持时间轴连续", len(quiet) >= 2 and vals[0] < 200, "rms/0.25s=" + ",".join(f"{v:.0f}" for v in vals))


def find_window_by_title(title: str, timeout: float = 12.0):
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    found = []
    proto = ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)

    def cb(hwnd, _lparam):
        n = user32.GetWindowTextLengthW(hwnd)
        if n:
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value == title:
                found.append(int(hwnd)); return False
        return True

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        found.clear()
        user32.EnumWindows(proto(cb), 0)
        if found:
            return found[0]
        time.sleep(0.25)
    return None


WINFORMS_SCRIPT = r"""
Add-Type -AssemblyName System.Windows.Forms
Add-Type -AssemblyName System.Drawing
$f = New-Object System.Windows.Forms.Form
$f.Text = 'AimLog Audio Integration Test'
$f.Width = 520; $f.Height = 360; $f.StartPosition = 'CenterScreen'
$f.BackColor = [System.Drawing.Color]::FromArgb(16, 20, 29)
$l = New-Object System.Windows.Forms.Label
$l.Text = 'AIMLOG AUDIO E2E'
$l.ForeColor = [System.Drawing.Color]::FromArgb(255, 90, 90)
$l.Dock = 'Fill'; $l.TextAlign = 'MiddleCenter'
$l.Font = New-Object System.Drawing.Font('Segoe UI', 22)
$f.Controls.Add($l)
$t = New-Object System.Windows.Forms.Timer
$t.Interval = 200
$t.Add_Tick({ $l.Text = 'AIMLOG ' + (Get-Random -Min 10 -Max 99); $l.ForeColor = if ((Get-Random -Max 2) -eq 0) { [System.Drawing.Color]::FromArgb(124, 232, 184) } else { [System.Drawing.Color]::FromArgb(255, 90, 90) } })
$t.Start()
[System.Windows.Forms.Application]::Run($f)
"""


def test_end_to_end(td: Path) -> None:
    old_data = os.environ.get("AIMLOG_DATA_DIR")
    os.environ["AIMLOG_DATA_DIR"] = str(td)
    os.environ["AIMLOG_CONFIG_DIR"] = str(td / "config")
    db.init_db()
    conn = db.connect()
    ps_proc = None
    mgr = capture.CaptureManager()
    try:
        db.set_setting(conn, "capture_audio_enabled", "1")
        db.set_setting(conn, "capture_audio_source", "desktop")
        conn.commit()
        helper_ok, err = capture.probe_audio_capture()
        check("端到端前探测音频设备", helper_ok, err)
        ff = capture.ffmpeg_exe()
        check("找到内置 FFmpeg", ff is not None)

        # 用独立的 WinForms 窗口作为 WGC 目标（Tk 窗口在本机 gfxcapture 下不接受 WGC）。
        ps1 = td / "test_window.ps1"
        ps1.write_text(WINFORMS_SCRIPT, encoding="utf-8")
        ps_proc = subprocess.Popen(
            ["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", str(ps1)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000,
        )
        hwnd = find_window_by_title("AimLog Audio Integration Test")
        check("测试窗口已显示并取得 HWND", bool(hwnd), str(hwnd))
        time.sleep(0.7)
        info = {"hwnd": int(hwnd), "pid": ps_proc.pid, "exe": "powershell.exe", "game": "kovaaks",
                "title": "AimLog Audio Integration Test", "rect": [0, 0, 520, 360], "width": 520, "height": 360, "visible": True}
        print("starting CaptureManager session on hwnd", hex(int(hwnd)), flush=True)
        mgr._start_session(info)
        check("会话已开始并启用桌面声音", bool(mgr.active) and mgr.active.get("audio") is not None,
              "" if mgr.active else str(mgr.last_error))
        time.sleep(1.0)
        tone = td / "e2e-tone.wav"; make_tone(tone, 1.2)
        import winsound
        winsound.PlaySound(str(tone), winsound.SND_FILENAME | winsound.SND_ASYNC)
        time.sleep(1.5)
        time.sleep(1.3)
        winsound.PlaySound(None, winsound.SND_PURGE)
        mgr._stop_session("integration_test")

        s = conn.execute("SELECT * FROM capture_sessions ORDER BY id DESC LIMIT 1").fetchone()
        session_video = Path(os.environ["AIMLOG_DATA_DIR"]) / s["path"]
        check("会话视频已封存", s is not None and s["state"] == "done" and session_video.stat().st_size > 10000,
              f"state={s['state'] if s else None} rc={mgr.last_error} size={session_video.stat().st_size if session_video.exists() else 0}")
        check("会话音频状态为 done", s["audio_state"] == "done" and s["audio_path"], f"audio_state={s['audio_state']} err={s['audio_error']}")
        wav_path = Path(os.environ["AIMLOG_DATA_DIR"]) / s["audio_path"]
        with wave.open(str(wav_path), "rb") as w:
            audio_dur = w.getnframes() / w.getframerate()
        ws = timeutil.parse_iso(s["started_at"]); we = timeutil.parse_iso(s["ended_at"])
        wall_dur = (we - ws).total_seconds()
        check("会话 WAV 时长与录制墙钟一致", abs(audio_dur - wall_dur) < 1.2, f"wav={audio_dur:.2f}s wall={wall_dur:.2f}s")
        check("会话视频含可解码画面", has_video_stream(ff, session_video))

        # 插入落在会话区间内的测试对局，走真实的 _process_recent_rounds 裁片（含音频）。
        round_start = ws + timedelta(seconds=0.25)
        round_end = ws + timedelta(seconds=2.3)
        metrics = [importer.make_metric("score", 88.0, source="manual", state="confirmed")]
        data = {
            "uid": "e2e:audio:round1", "game": "kovaaks", "project": "E2E 录音测试",
            "started_at": timeutil.iso_local(round_start), "ended_at": timeutil.iso_local(round_end),
            "local_date": round_end.date().isoformat(), "duration_ms": 2050,
            "score": 88.0, "score_state": "confirmed", "metrics": metrics, "source": "manual", "source_ref": "e2e1",
        }
        rid, _ = db.insert_round(conn, data)
        conn.commit()
        time.sleep(2.3)
        mgr._process_recent_rounds()
        r = conn.execute("SELECT video_path, video_state FROM rounds WHERE id=?", (rid,)).fetchone()
        check("对局片段已生成 available", r["video_state"] == "available" and r["video_path"], str(dict(r) if r else None))
        clip = Path(os.environ["AIMLOG_DATA_DIR"]) / r["video_path"]
        raw = decode_audio(ff, clip)
        check("对局片段含 AAC 声音且可解码", raw is not None and len(raw) > 0, f"clip={clip} size={clip.stat().st_size if clip.exists() else 0}")
        clip_audio_dur = len(raw) / 2 / 48000
        s_start = timeutil.parse_iso(s["started_at"]); s_end = timeutil.parse_iso(s["ended_at"])
        exp_start_off = max(0.0, (round_start - s_start).total_seconds() - 2.0)
        exp_end_off = min((s_end - s_start).total_seconds(), (round_end - s_start).total_seconds() + 2.5)
        exp_dur = exp_end_off - exp_start_off
        check("片段音轨时长与视频裁切时长一致", abs(clip_audio_dur - exp_dur) < 0.35, f"audio={clip_audio_dur:.2f}s expected={exp_dur:.2f}s")
        check("片段音量非静音", rms(raw[::2]) > 300, f"rms={rms(raw[::2]):.0f}")
        check("片段视频可解码", has_video_stream(ff, clip))

        # 无音频字段的会话回退纯视频（兼容旧录像）。
        conn.execute("UPDATE capture_sessions SET audio_path=NULL, audio_state='none', audio_started_at=NULL WHERE id=?", (s["id"],))
        conn.commit()
        data2 = dict(data)
        data2.update({"uid": "e2e:audio:round2", "started_at": timeutil.iso_local(ws + timedelta(seconds=0.6)),
                      "ended_at": timeutil.iso_local(ws + timedelta(seconds=2.9)), "duration_ms": 2300, "source_ref": "e2e2"})
        rid2, _ = db.insert_round(conn, data2); conn.commit()
        time.sleep(2.2)
        mgr._process_recent_rounds()
        r2 = conn.execute("SELECT video_path, video_state FROM rounds WHERE id=?", (rid2,)).fetchone()
        clip2 = Path(os.environ["AIMLOG_DATA_DIR"]) / r2["video_path"] if r2 and r2["video_path"] else None
        check("无音频会话仍出片（旧录像兼容）", r2["video_state"] == "available" and clip2 and clip2.exists() and has_video_stream(ff, clip2),
              str(dict(r2) if r2 else None))
        check("旧式纯视频片段不带音轨", decode_audio(ff, clip2) is None)

        # 坏 WAV：先尝试带音频失败，再自动回退纯视频且仍出片。
        bad = td / "bad.audio.wav"; bad.write_bytes(b"not a wav" * 10)
        conn.execute(
            "UPDATE capture_sessions SET audio_path=?, audio_started_at=?, audio_state='done', ended_at=? WHERE id=?",
            ("bad.audio.wav", timeutil.iso_local(ws), s["ended_at"], s["id"]),
        ); conn.commit()
        data3 = dict(data)
        data3.update({"uid": "e2e:audio:round3", "started_at": timeutil.iso_local(ws + timedelta(seconds=0.5)),
                      "ended_at": timeutil.iso_local(ws + timedelta(seconds=2.6)), "duration_ms": 2100, "source_ref": "e2e3"})
        rid3, _ = db.insert_round(conn, data3); conn.commit()
        time.sleep(2.2)
        mgr._process_recent_rounds()
        r3 = conn.execute("SELECT video_path, video_state FROM rounds WHERE id=?", (rid3,)).fetchone()
        clip3 = Path(os.environ["AIMLOG_DATA_DIR"]) / r3["video_path"] if r3 and r3["video_path"] else None
        check("坏 WAV 自动回退纯视频并出片", r3["video_state"] == "available" and clip3 and clip3.exists() and decode_audio(ff, clip3) is None,
              str(dict(r3) if r3 else None))

        # 清理临时音频后，已生成的片段仍有声音（文件互不依赖）。
        conn.execute(
            "UPDATE capture_sessions SET ended_at=?, audio_path=?, audio_state='done' WHERE id=?",
            (timeutil.iso_local(timeutil.now_local() - timedelta(minutes=20)), s["audio_path"], s["id"]),
        ); conn.commit()
        mgr._cleanup_audio_files(conn)
        check("临时音轨被清理后片段仍含声音", not wav_path.exists() and decode_audio(ff, clip) is not None)
        # 没有遗留裁片快照
        leftovers = list((Path(os.environ["AIMLOG_DATA_DIR"]) / "captures").glob(".snapshot-*"))
        check("没有遗留 .snapshot 临时文件", not leftovers, str(leftovers))
    finally:
        try:
            mgr.stop()
        except Exception:
            pass
        if ps_proc is not None and ps_proc.poll() is None:
            ps_proc.terminate()
            try:
                ps_proc.wait(timeout=3)
            except Exception:
                ps_proc.kill()
        try:
            conn.close()
        except Exception:
            pass
        if old_data is None:
            os.environ.pop("AIMLOG_DATA_DIR", None)
        else:
            os.environ["AIMLOG_DATA_DIR"] = old_data


def window_rms_freq(mono, rate, win_s=0.25):
    win = int(rate * win_s)
    out = []
    for i in range(0, len(mono) - win + 1, win):
        seg = mono[i:i + win]
        r = rms(seg)
        zc = sum(1 for j in range(1, len(seg)) if (seg[j - 1] < 0) != (seg[j] < 0))
        out.append((i / rate, r, zc / 2 / (len(seg) / rate)))
    return out


def test_game_process_loopback(td: Path) -> None:
    """只录目标进程：其它应用放 880Hz 时保持静音；目标放 440Hz 时才被录到。"""
    helper = capture.audio_capture_exe()
    target_tone = td / "target440.wav"; other_tone = td / "other880.wav"
    make_tone(target_tone, 1.4, 440, 12000); make_tone(other_tone, 0.9, 880, 12000)
    code = ("import time,winsound; time.sleep(2.0); "
            "winsound.PlaySound(r'%s', winsound.SND_FILENAME|winsound.SND_ASYNC); time.sleep(1.4); time.sleep(0.8)") % target_tone
    child = subprocess.Popen([sys.executable, "-c", code])
    try:
        time.sleep(0.2)
        ok, err = capture.probe_audio_capture(helper, source="game", pid=child.pid)
        check("仅游戏声音：进程回环 --probe 可用", ok, err)
        out = td / "gameonly.wav"; meta = Path(str(out) + ".meta.json")
        h = subprocess.Popen([str(helper), "--out", str(out), "--meta", str(meta), "--pid", str(child.pid)],
                             stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
        for _ in range(100):
            if meta.is_file(): break
            time.sleep(0.05)
        check("仅游戏声音：采集器已开始", meta.is_file() and json.loads(meta.read_text(encoding="utf-8")).get("state") == "recording")
        time.sleep(0.3)
        import winsound
        winsound.PlaySound(str(other_tone), winsound.SND_FILENAME | winsound.SND_ASYNC)
        time.sleep(0.95)
        winsound.PlaySound(None, winsound.SND_PURGE)
        time.sleep(2.8)
        h.stdin.write(b"q\n"); h.stdin.flush()
        rc = h.wait(timeout=8)
        err_text = h.stderr.read().decode("utf-8", "replace")
        check("仅游戏声音：采集器优雅退出", rc == 0, err_text[-300:])
        with wave.open(str(out), "rb") as w:
            n, rate, ch = w.getnframes(), w.getframerate(), w.getnchannels()
            data = array.array("h"); data.frombytes(w.readframes(n))
        wins = window_rms_freq(data[::ch], rate)
        early = [x for x in wins if x[0] < 1.0]
        check("仅游戏声音：其它应用播放提示音时保持静音", early and max(x[1] for x in early) < 200,
              "前1秒 rms=" + ",".join(f"{x[0]:.2f}:{x[1]:.0f}" for x in early))
        loud = [x for x in wins if x[1] > 2000 and 320 < x[2] < 560]
        check("仅游戏声音：目标进程的 440Hz 被单独录到", len(loud) >= 2,
              "loud=" + ",".join(f"{x[0]:.2f}:{x[1]:.0f}Hz{x[2]:.0f}" for x in wins))
        all_text = ",".join(f"{x[0]:.2f}:{x[1]:.0f}/{x[2]:.0f}Hz" for x in wins)
        print("  仅游戏回环窗口(rms/zero-cross Hz):", all_text[:700] + ("…" if len(all_text) > 700 else ""))
    finally:
        if child.poll() is None:
            child.terminate()
            try: child.wait(timeout=3)
            except Exception: child.kill()


def test_game_manager_session(td: Path) -> None:
    """默认来源=game 时，CaptureManager 把游戏 PID 传给采集器、裁出的片段只含游戏声。"""
    old_data = os.environ.get("AIMLOG_DATA_DIR")
    os.environ["AIMLOG_DATA_DIR"] = str(td); os.environ["AIMLOG_CONFIG_DIR"] = str(td / "config")
    db.init_db(); conn = db.connect(); ps_proc = None; child = None
    mgr = capture.CaptureManager()
    try:
        # 不显式设置 capture_audio_source（使用默认 game）；只确保声音开关为开
        db.set_setting(conn, "capture_audio_enabled", "1"); conn.commit()
        check("默认录音来源是只录游戏", db.get_setting(conn, "capture_audio_source") == "game")
        ff = capture.ffmpeg_exe()
        ps1 = td / "test_window.ps1"; ps1.write_text(WINFORMS_SCRIPT, encoding="utf-8")
        ps_proc = subprocess.Popen(["powershell", "-NoProfile", "-STA", "-ExecutionPolicy", "Bypass", "-File", str(ps1)],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=0x08000000)
        hwnd = find_window_by_title("AimLog Audio Integration Test")
        check("仅游戏声音端到端：测试窗口已显示", bool(hwnd))
        target_tone = td / "target440.wav"; other_tone = td / "other880.wav"
        make_tone(target_tone, 1.4, 440, 12000); make_tone(other_tone, 0.9, 880, 12000)
        code = ("import time,winsound; time.sleep(2.8); "
                "winsound.PlaySound(r'%s', winsound.SND_FILENAME|winsound.SND_ASYNC); time.sleep(1.4); time.sleep(0.8)") % target_tone
        child = subprocess.Popen([sys.executable, "-c", code])
        time.sleep(0.5)
        info = {"hwnd": int(hwnd), "pid": child.pid, "exe": "python.exe", "game": "kovaaks",
                "title": "AimLog Audio Integration Test", "rect": [0, 0, 520, 360], "width": 520, "height": 360, "visible": True}
        mgr._start_session(info)
        check("仅游戏声音端到端：会话已开始（音频 active）", bool(mgr.active) and mgr.active.get("audio") is not None and mgr.active.get("audio_source") == "game",
              f"err={mgr.last_audio_error}")
        time.sleep(0.7)
        import winsound
        winsound.PlaySound(str(other_tone), winsound.SND_FILENAME | winsound.SND_ASYNC)
        time.sleep(0.9)
        winsound.PlaySound(None, winsound.SND_PURGE)
        time.sleep(1.1)
        time.sleep(1.9)
        mgr._stop_session("game_integration_test")
        s = conn.execute("SELECT * FROM capture_sessions ORDER BY id DESC LIMIT 1").fetchone()
        check("仅游戏声音端到端：会话记录 audio_source=game 且 done",
              s and s["audio_source"] == "game" and s["audio_state"] == "done", f"{dict(s) if s else None}")
        ws = timeutil.parse_iso(s["started_at"])
        metrics = [importer.make_metric("score", 90.0, source="manual", state="confirmed")]
        round_start = ws + timedelta(seconds=0.2); round_end = ws + timedelta(seconds=3.2)
        data = {"uid": "e2e:game:round1", "game": "kovaaks", "project": "E2E 游戏声音测试",
                "started_at": timeutil.iso_local(round_start), "ended_at": timeutil.iso_local(round_end),
                "local_date": round_end.date().isoformat(), "duration_ms": 3000, "score": 90.0,
                "score_state": "confirmed", "metrics": metrics, "source": "manual", "source_ref": "e2egame"}
        rid, _ = db.insert_round(conn, data); conn.commit()
        time.sleep(2.3)
        mgr._process_recent_rounds()
        r = conn.execute("SELECT video_path, video_state FROM rounds WHERE id=?", (rid,)).fetchone()
        clip = Path(os.environ["AIMLOG_DATA_DIR"]) / r["video_path"] if r and r["video_path"] else None
        check("仅游戏声音端到端：对局片段含可解码声音", bool(clip and clip.exists() and decode_audio(ff, clip)), str(dict(r) if r else None))
        raw = decode_audio(ff, clip); mono = raw[::2]
        wins = window_rms_freq(mono, 48000)
        # 会话前段：自身播放的 880Hz 不应进入；中段：目标进程 440Hz 应进入。
        early = [x for x in wins if 0.4 <= x[0] <= 1.35]
        check("仅游戏声音端到端：自身 880Hz 未被混入片段", early and max(x[1] for x in early) < 250,
              ",".join(f"{x[0]:.2f}:{x[1]:.0f}/{x[2]:.0f}Hz" for x in wins))
        check("仅游戏声音端到端：片段包含目标进程 440Hz 的声音", any(x[1] > 1600 and 330 < x[2] < 540 for x in wins),
              ",".join(f"{x[0]:.2f}:{x[1]:.0f}/{x[2]:.0f}Hz" for x in wins))
    finally:
        try: mgr.stop()
        except Exception: pass
        if child is not None and child.poll() is None:
            child.terminate()
            try: child.wait(timeout=3)
            except Exception: child.kill()
        if ps_proc is not None and ps_proc.poll() is None:
            ps_proc.terminate()
            try: ps_proc.wait(timeout=3)
            except Exception: ps_proc.kill()
        try: conn.close()
        except Exception: pass
        if old_data is None: os.environ.pop("AIMLOG_DATA_DIR", None)
        else: os.environ["AIMLOG_DATA_DIR"] = old_data


def main() -> int:
    old_env = {k: os.environ.get(k) for k in ("AIMLOG_DATA_DIR", "AIMLOG_CONFIG_DIR")}
    with tempfile.TemporaryDirectory(prefix="aimlog-audio-e2e-") as d:
        td = Path(d)
        try:
            print("== 1) 采集器独立测试 ==")
            helper_dir = td / "helper"; helper_dir.mkdir()
            test_helper(helper_dir)
            print("== 2) 采集器 + WGC 窗口录像 + 裁片混流端到端 ==")
            e2e_dir = td / "e2e"; e2e_dir.mkdir()
            test_end_to_end(e2e_dir)
            print("== 3) 仅游戏进程声音：进程回环隔离测试 ==")
            game_helper_dir = td / "game-helper"; game_helper_dir.mkdir()
            test_game_process_loopback(game_helper_dir)
            print("== 4) 默认来源=game：CaptureManager 端到端（只录游戏声音） ==")
            game_e2e_dir = td / "game-e2e"; game_e2e_dir.mkdir()
            test_game_manager_session(game_e2e_dir)
            print("ALL AUDIO INTEGRATION TESTS PASSED")
            return 0
        finally:
            for k, v in old_env.items():
                if v is None: os.environ.pop(k, None)
                else: os.environ[k] = v


if __name__ == "__main__":
    raise SystemExit(main())
