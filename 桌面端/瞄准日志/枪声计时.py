"""本机逐枪声音计时（只读分析，仅用于 AI 复盘的确定性证据）。

把 AimLog 已封存的这一局录像中的声音解码成 PCM，检测枪声起音，再与
KovaaK's Stats CSV 的逐杀时间对齐，得到“第一枪离上一杀多久”“补枪花了
多久”等统计。这里只产出数字，不上传音频，也不在用户对局时调用。
"""
from __future__ import annotations

import array
import math
import os
import statistics as st
import subprocess
from pathlib import Path
from typing import Any

SAMPLE_RATE = 48000
HOP = 48          # 1 ms
WINDOW = 240      # 5 ms
CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


class AudioUnavailable(Exception):
    """带用户可读原因的音频分析降级。"""


def decode_pcm(video_path: str | Path, max_seconds: float, ffmpeg: str | Path) -> array.array:
    """用 AimLog 自带的 ffmpeg 把音轨解码为 48kHz 单声道 s16 PCM。"""
    video_path = Path(video_path)
    if not video_path.is_file():
        raise AudioUnavailable("这一局的录像文件不存在")
    cmd = [
        str(ffmpeg), "-hide_banner", "-loglevel", "error", "-i", str(video_path),
        "-vn", "-t", f"{max(1.0, float(max_seconds)):.1f}", "-ac", "1", "-ar", str(SAMPLE_RATE),
        "-f", "s16le", "pipe:1",
    ]
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=35, creationflags=CREATE_NO_WINDOW)
    except subprocess.TimeoutExpired as exc:
        raise AudioUnavailable("读取录像声音超时") from exc
    except OSError as exc:
        raise AudioUnavailable(f"无法启动音视频编码器：{exc}") from exc
    if proc.returncode != 0 or not proc.stdout:
        raise AudioUnavailable("这局录像没有可用的音轨（可能录制时关闭了声音）")
    pcm = array.array("h")
    pcm.frombytes(proc.stdout[: len(proc.stdout) // 2 * 2])
    if os.sys.byteorder == "big":
        pcm.byteswap()
    return pcm


def _envelope(pcm: array.array) -> list[float]:
    pref = [0] * (len(pcm) + 1)
    total = 0
    for i, x in enumerate(pcm):
        total += x * x
        pref[i + 1] = total
    env: list[float] = []
    for i in range(0, len(pcm) - WINDOW, HOP):
        env.append(math.sqrt((pref[i + WINDOW] - pref[i]) / WINDOW))
    return env


def detect_attacks(pcm: array.array) -> list[dict[str, float]]:
    """检测“尖锐起音”事件，返回 [{attack_ms, peak_ms, peak}]。

    5ms RMS 包络、1ms 步进；相对全曲最大包络自适应阈值，能适应不同录音音量。
    """
    if not pcm:
        return []
    env = _envelope(pcm)
    n = len(env)
    if n < 30:
        return []
    peak_global = max(env)
    if peak_global <= 0:
        return []
    # 实测正常游戏音频峰值约 2400：原固定阈值 750/1600 ≈ 0.30/0.65 峰值。
    rise_thr = max(120.0, peak_global * 0.28)
    peak_thr = max(450.0, peak_global * 0.55)
    cand: list[int] = []
    for t in range(10, n - 12):
        if env[t + 8] - env[t] > rise_thr and max(env[t:t + 12]) > peak_thr:
            cand.append(t)
    groups: list[list[int]] = []
    for t in cand:
        if groups and t - groups[-1][-1] <= 30:
            groups[-1].append(t)
        else:
            groups.append([t])
    events: list[dict[str, float]] = []
    for g in groups:
        t0 = g[0]
        pk = max(range(t0, min(n, t0 + 25)), key=lambda k: env[k])
        events.append({"attack_ms": float(t0), "peak_ms": float(pk), "peak": round(float(env[pk]), 1)})
    merged: list[dict[str, float]] = []
    for e in events:
        if merged and e["attack_ms"] - merged[-1]["attack_ms"] < 90:
            if e["peak"] > merged[-1]["peak"]:
                merged[-1] = e
        else:
            merged.append(e)
    return merged


def _median_ms(values: list[float]) -> float | None:
    return round(st.median(values) * 1000, 1) if values else None


def _pct(values: list[float], q: float) -> float | None:
    if not values:
        return None
    s = sorted(values)
    pos = (len(s) - 1) * q
    lo = int(math.floor(pos))
    hi = min(len(s) - 1, lo + 1)
    return round((s[lo] + (s[hi] - s[lo]) * (pos - lo)) * 1000, 1)


def _summary(values: list[float]) -> dict[str, Any]:
    if not values:
        return {"n": 0, "mean_ms": None, "median_ms": None, "p25_ms": None, "p75_ms": None, "min_ms": None, "max_ms": None}
    return {
        "n": len(values),
        "mean_ms": round(st.mean(values) * 1000, 1),
        "median_ms": _median_ms(values),
        "p25_ms": _pct(values, 0.25),
        "p75_ms": _pct(values, 0.75),
        "min_ms": round(min(values) * 1000, 1),
        "max_ms": round(max(values) * 1000, 1),
    }


def analyze_events(events: list[dict[str, float]], rows: list[dict[str, Any]]) -> dict[str, Any]:
    """纯函数：把枪声事件与 CSV 逐杀行对齐并派生统计（用于单测）。"""
    if not events or not rows:
        return {"available": False, "reason": "缺乏可对齐的枪声或逐杀数据"}
    clean_rows = [r for r in rows if r.get("t_ms") is not None and r.get("ttk_s") is not None]
    if len(clean_rows) != len(rows):
        return {"available": False, "reason": "CSV 中有击杀缺少时间戳"}
    expected_shots = int(round(sum(max(0.0, float(r.get("shots") or 0)) for r in rows)))
    if expected_shots <= 0:
        return {"available": False, "reason": "CSV 没有有效射击数"}
    ev = sorted(e["attack_ms"] / 1000.0 for e in events)

    # 每个击杀的“首枪”（多枪目标）与“终枪”是 CSV 已知端点。
    endpoints: list[tuple[float, int, str]] = []
    for i, r in enumerate(rows):
        shots = int(round(float(r.get("shots") or 0)))
        t = float(r["t_ms"]) / 1000.0
        ttk = max(0.0, float(r.get("ttk_s") or 0.0))
        if shots >= 2:
            endpoints.append((t - ttk, i, "first"))
        endpoints.append((t, i, "final"))
    endpoints.sort()
    first_anchor = endpoints[0][0]

    # 未知的回合起始偏移：尝试把第一个端点对齐到开头附近每个事件，选命中端点最多者。
    best: tuple[int, float] | None = None
    for e in ev:
        off = e - first_anchor
        if off < -0.5 or off > 8.0:
            continue
        matched = sum(1 for t, _, _ in endpoints if any(abs(x - (t + off)) <= 0.06 for x in ev))
        if best is None or matched > best[0]:
            best = (matched, off)
    if best is None or best[0] < max(2, len(endpoints) // 2):
        return {"available": False, "reason": "枪声与击杀时间无法对齐"}
    off = best[1]
    first_t = endpoints[0][0] + off
    last_t = max(t for t, _, _ in endpoints) + off
    in_window = [x for x in ev if first_t - 0.08 <= x <= last_t + 0.12]
    endpoint_times = [(t + off, i, kind) for t, i, kind in endpoints]
    used: set[int] = set()
    assigned: dict[int, list[float]] = {i: [] for i in range(len(rows))}
    residuals: list[float] = []
    for et, i, _kind in endpoint_times:
        candidates = [(abs(x - et), j) for j, x in enumerate(in_window) if j not in used and abs(x - et) <= 0.06]
        if not candidates:
            return {"available": False, "reason": "有击杀端点找不到对应的枪声（可能是背景噪声或音轨不同步）"}
        d, j = min(candidates)
        used.add(j)
        assigned[i].append(round(in_window[j], 3))
        residuals.append(d * 1000.0)
    extra = [x for j, x in enumerate(in_window) if j not in used]
    for x in extra:
        placed = False
        for i, r in enumerate(rows):
            shots = int(round(float(r.get("shots") or 0)))
            if shots < 3:
                continue
            tf = float(r["t_ms"]) / 1000.0 - max(0.0, float(r["ttk_s"] or 0.0)) + off
            tl = float(r["t_ms"]) / 1000.0 + off
            if tf + 0.03 < x < tl - 0.03 and len(assigned[i]) < shots:
                assigned[i].append(round(x, 3))
                placed = True
                break
        if not placed:
            return {"available": False, "reason": "回合内出现无法归属的额外声音，计时结果不可靠"}
    total_assigned = 0
    for i, r in enumerate(rows):
        assigned[i] = sorted(set(assigned[i]))
        total_assigned += len(assigned[i])
        if len(assigned[i]) != int(round(float(r.get("shots") or 0))):
            return {"available": False, "reason": "检测到的枪声数量与 CSV 射数不一致"}
    if total_assigned != expected_shots:
        return {"available": False, "reason": "检测到的枪声数量与 CSV 射数不一致"}

    # 与 assigned 同一时间轴（录像内的秒）：CSV 相对 Challenge Start 的时间 + 对齐偏移。
    kill_times = [float(r["t_ms"]) / 1000.0 + off for r in rows]
    clean_delay: list[float] = []
    multi_first: list[float] = []
    recovery: list[float] = []
    inter_shot: list[float] = []
    multi_targets: list[dict[str, Any]] = []
    for i, r in enumerate(rows):
        shots = int(round(float(r.get("shots") or 0)))
        ts = assigned[i]
        if i == 0:
            continue
        prev = kill_times[i - 1]
        if shots == 1:
            clean_delay.append(ts[-1] - prev)
        else:
            fd = ts[0] - prev
            rec = kill_times[i] - ts[0]
            ivs = [b - a for a, b in zip(ts, ts[1:])]
            multi_first.append(fd)
            recovery.append(rec)
            inter_shot.extend(ivs)
            multi_targets.append({
                "kill_no": int(r.get("kill_no") or (i + 1)),
                "shots": shots,
                "first_shot_delay_ms": round(fd * 1000, 1),
                "recovery_ms": round(rec * 1000, 1),
                "inter_shot_ms": [round(v * 1000) for v in ivs],
            })
    clean_med = _median_ms(clean_delay)
    under_thr = 0.5
    return {
        "available": True,
        "method": "local_audio_onsets_v1",
        "matched_shots": total_assigned,
        "expected_shots": expected_shots,
        "max_endpoint_residual_ms": round(max(residuals), 1) if residuals else None,
        "audio_offset_s": round(off, 3),
        "summary": {
            "clean_kill_delay": _summary(clean_delay),
            "multi_first_shot_delay": _summary(multi_first),
            "multi_recovery": _summary(recovery),
            "multi_inter_shot": _summary(inter_shot),
            "multi_kills": len(multi_targets),
            "multi_first_under_500ms": sum(1 for v in multi_first if v < under_thr),
            "clean_under_500ms": sum(1 for v in clean_delay if v < under_thr),
            "multi_first_earlier_than_clean_median": (
                sum(1 for v in multi_first if v < clean_med / 1000.0) if clean_med is not None else None
            ),
        },
        "multi_targets": multi_targets,
    }


def analyze_video(video_path: str | Path, rows: list[dict[str, Any]], duration_ms: int | None,
                  ffmpeg: str | Path) -> dict[str, Any]:
    """离线分析一个已封存录像的枪声时间；任何异常都返回 available=false。"""
    try:
        seconds = max(10.0, (float(duration_ms or 60000) / 1000.0) + 12.0)
        pcm = decode_pcm(video_path, seconds, ffmpeg)
        events = detect_attacks(pcm)
        if not events:
            return {"available": False, "reason": "录像声音里没有检测到清晰的枪声起音"}
        result = analyze_events(events, rows)
        result["source"] = "本局录像的游戏声音（本机离线分析，未上传）"
        return result
    except AudioUnavailable as exc:
        return {"available": False, "reason": str(exc)}
    except Exception as exc:  # 音频只是增强证据，绝不能拖垮整次复盘
        return {"available": False, "reason": f"声音计时分析失败：{exc}"}
