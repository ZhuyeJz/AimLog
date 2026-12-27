from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from . import 路径 as paths

CREATE_NO_WINDOW = 0x08000000
APP_WINDOW_TITLE = "AimLog · 瞄准训练复盘"
WM_SETICON = 0x0080
WM_CLOSE = 0x0010
IMAGE_ICON = 1
LR_LOADFROMFILE = 0x0010
_CHROME = {
    "dark": {"caption": "#0A0C10", "text": "#ECEEF2", "border": "#262C38"},
    "light": {"caption": "#EFEFEB", "text": "#17191E", "border": "#E4E4DF"},
}

user32 = ctypes.WinDLL("user32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi")
user32.IsWindowVisible.argtypes = [wt.HWND]
user32.IsWindowVisible.restype = wt.BOOL
user32.GetWindowTextLengthW.argtypes = [wt.HWND]
user32.GetWindowTextLengthW.restype = ctypes.c_int
user32.GetWindowTextW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetWindowTextW.restype = ctypes.c_int
user32.GetClassNameW.argtypes = [wt.HWND, wt.LPWSTR, ctypes.c_int]
user32.GetClassNameW.restype = ctypes.c_int
dwmapi.DwmSetWindowAttribute.argtypes = [wt.HWND, wt.DWORD, ctypes.c_void_p, wt.DWORD]
dwmapi.DwmSetWindowAttribute.restype = ctypes.c_long
user32.LoadImageW.argtypes = [wt.HINSTANCE, wt.LPCWSTR, wt.UINT, ctypes.c_int, ctypes.c_int, wt.UINT]
user32.LoadImageW.restype = wt.HANDLE
user32.SendMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.SendMessageW.restype = ctypes.c_ssize_t
user32.PostMessageW.argtypes = [wt.HWND, wt.UINT, wt.WPARAM, wt.LPARAM]
user32.PostMessageW.restype = wt.BOOL

_UI_PROCESS: subprocess.Popen | None = None
_UI_ICON_HANDLES: dict[int, int] = {}


def _colorref(hex_color: str) -> int:
    h = hex_color.lstrip("#")
    r, g, b = int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    return r | (g << 8) | (b << 16)


def _dwm_set(hwnd: int, attr: int, value: int, unsigned: bool = False) -> bool:
    try:
        v = ctypes.c_uint(value) if unsigned else ctypes.c_int(value)
        res = dwmapi.DwmSetWindowAttribute(wt.HWND(hwnd), wt.DWORD(attr), ctypes.byref(v), ctypes.sizeof(v))
        return res == 0
    except OSError:
        return False


def find_app_windows() -> list[int]:
    """找出 AimLog 的 Edge --app 窗口（按精确标题与 Chromium 窗口类，不碰其它 Edge 窗口）。"""
    found: list[int] = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def _cb(hwnd, _lparam):
        try:
            if not user32.IsWindowVisible(hwnd):
                return True
            n = user32.GetWindowTextLengthW(hwnd)
            if n <= 0:
                return True
            buf = ctypes.create_unicode_buffer(n + 1)
            user32.GetWindowTextW(hwnd, buf, n + 1)
            if buf.value != APP_WINDOW_TITLE:
                return True
            cls = ctypes.create_unicode_buffer(128)
            user32.GetClassNameW(hwnd, cls, 128)
            if cls.value == "Chrome_WidgetWin_1":
                found.append(int(hwnd))
        except Exception:
            pass
        return True

    try:
        user32.EnumWindows(_cb, 0)
    except OSError:
        pass
    return found


def apply_window_chrome(theme: str | None = None) -> int:
    """把 AimLog 的 Edge 应用窗标题栏设为与页面一致的深/浅品牌色。

    Windows 11 使用 DWMWA_CAPTION_COLOR/TEXT_COLOR/BORDER_COLOR；旧系统只支持
    沉浸式深色模式（失败会静默忽略，不影响窗口本身）。
    """
    if theme not in ("dark", "light"):
        try:
            from . import 数据库 as db
            conn = db.connect()
            try:
                theme = db.get_setting(conn, "theme", "dark") or "dark"
            finally:
                conn.close()
        except Exception:
            theme = "dark"
    palette = _CHROME.get(theme, _CHROME["dark"])
    dark = 1 if theme == "dark" else 0
    windows = find_app_windows()
    for hwnd in windows:
        if not _dwm_set(hwnd, 20, dark):  # DWMWA_USE_IMMERSIVE_DARK_MODE
            _dwm_set(hwnd, 19, dark)      # Win10 1809 之前的属性号
        _dwm_set(hwnd, 35, _colorref(palette["caption"]), unsigned=True)  # DWMWA_CAPTION_COLOR
        _dwm_set(hwnd, 36, _colorref(palette["text"]), unsigned=True)     # DWMWA_TEXT_COLOR
        _dwm_set(hwnd, 34, _colorref(palette["border"]), unsigned=True)   # DWMWA_BORDER_COLOR
    return len(windows)


def _app_theme() -> str:
    try:
        from . import 数据库 as db
        conn = db.connect()
        try:
            value = db.get_setting(conn, "theme", "dark") or "dark"
            return value if value in ("dark", "light") else "dark"
        finally:
            conn.close()
    except Exception:
        return "dark"


def apply_window_icon() -> int:
    """给 AimLog 的 Edge 应用窗直接设置多尺寸高分辨率图标。

    Edge 的 --app 窗口默认把 favicon 缓存里的 32px 位图拉伸到高分屏任务栏，看起来会发糊。
    这里从 瞄准日志.ico 的小尺寸增强帧加载 HICON（96/64），通过 WM_SETICON 同时替换
    ICON_BIG / ICON_SMALL；Windows 任务栏、Alt+Tab、标题栏都拿到清晰位图。
    HICON 缓存在模块级字典里，只要 AimLog 进程活着就一直有效。
    """
    ico = paths.STATIC_DIR / "图标" / "瞄准日志.ico"
    if not ico.is_file():
        return 0

    def load(size: int) -> int:
        h = _UI_ICON_HANDLES.get(size)
        if not h:
            h = int(user32.LoadImageW(None, str(ico), IMAGE_ICON, size, size, LR_LOADFROMFILE) or 0)
            if h:
                _UI_ICON_HANDLES[size] = h
        return h

    big, small = load(96), load(64)
    if not big or not small:
        return 0
    windows = find_app_windows()
    for hwnd in windows:
        try:
            user32.SendMessageW(wt.HWND(hwnd), WM_SETICON, 1, big)
            user32.SendMessageW(wt.HWND(hwnd), WM_SETICON, 0, small)
        except Exception:
            pass
    return len(windows)


def _window_chrome_worker(theme: str, seconds: float = 20.0) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            apply_window_icon()
            # DWM 属性对 Edge 自绘标题栏不起作用，保留为其它 Chromium 版本/窗口的兼容兜底；
            # Edge 标题栏颜色实际由 ui-profile 的 browser.theme.color_scheme2 决定。
            apply_window_chrome(theme)
        except Exception:
            pass
        time.sleep(0.25)


def start_window_chrome(theme: str | None = None) -> None:
    """非阻塞地反复给新出现的 AimLog 窗口套用标题栏配色（窗口创建有延迟）。"""
    if theme not in ("dark", "light"):
        theme = None
    threading.Thread(target=_window_chrome_worker, args=(theme or "",), name="aimlog-window-chrome", daemon=True).start()


def _port() -> int:
    return int(os.environ.get("AIMLOG_PORT", "52731"))


def _url() -> str:
    return f"http://127.0.0.1:{_port()}/?app=1"


def find_edge() -> Path | None:
    roots = [
        os.environ.get("ProgramFiles(x86)"), os.environ.get("ProgramFiles"),
        os.environ.get("LOCALAPPDATA"),
    ]
    for root in filter(None, roots):
        for rel in (Path("Microsoft") / "Edge" / "Application" / "msedge.exe", Path("Programs") / "Microsoft" / "Edge" / "Application" / "msedge.exe"):
            p = Path(root) / rel
            if p.is_file():
                return p
    for p in (Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"), Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe")):
        if p.is_file():
            return p
    return None


def _edge_preferences(profile: Path) -> Path:
    return profile / "Default" / "Preferences"


def read_edge_theme(profile: Path) -> str | None:
    """读取 AimLog 专用 Edge profile 的整体外观（color_scheme2：2=深色，1=浅色）。"""
    try:
        data = json.loads(_edge_preferences(profile).read_text(encoding="utf-8"))
        scheme = data.get("browser", {}).get("theme", {}).get("color_scheme2")
        if scheme == 2:
            return "dark"
        if scheme == 1:
            return "light"
    except Exception:
        pass
    return None


def sync_edge_theme(profile: Path, theme: str) -> bool:
    """在 Edge 未使用该 profile 时写入整体外观，让 Edge 自绘标题栏随 AimLog 主题变色。

    Edge 在 Windows 上自绘画布与标题栏，DWMWA_USE_IMMERSIVE_DARK_MODE/ caption 颜色对它
    不起作用；实测 browser.theme.color_scheme2=2 才得到深色标题栏（1 为浅色）。
    """
    theme = theme if theme in ("dark", "light") else "dark"
    pref = _edge_preferences(profile)
    try:
        data = json.loads(pref.read_text(encoding="utf-8")) if pref.is_file() else {}
        if not isinstance(data, dict):
            return False
        browser = data.setdefault("browser", {})
        theme_obj = browser.get("theme")
        if not isinstance(theme_obj, dict):
            theme_obj = {}
        value = 2 if theme == "dark" else 1
        if theme_obj.get("color_scheme2") == value:
            return False
        theme_obj["color_scheme2"] = value
        browser["theme"] = theme_obj
        pref.parent.mkdir(parents=True, exist_ok=True)
        tmp = pref.with_name("Preferences.aimlog.tmp")
        tmp.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        os.replace(tmp, pref)
        return True
    except Exception:
        return False


def on_theme_changed(theme: str | None = None, delay: float = 0.6) -> bool:
    """主题切换后重建 AimLog 的 Edge 窗口，让自绘标题栏随新主题刷新。

    在后台线程调用：先让当前设置请求返回，再关闭 AimLog 的 Edge 窗口、写入 profile 的
    color_scheme2、重新打开；没有窗口时只写 profile，下次显式打开时生效。
    """
    try:
        time.sleep(max(0.0, delay))
    except Exception:
        pass
    global _UI_PROCESS
    theme = theme if theme in ("dark", "light") else _app_theme()
    profile = paths.get_data_dir() / "ui-profile"
    windows = find_app_windows()
    had_window = bool(windows)
    proc = _UI_PROCESS
    for hwnd in windows:
        try:
            user32.PostMessageW(wt.HWND(hwnd), WM_CLOSE, 0, 0)
        except Exception:
            pass
    if windows:
        deadline = time.monotonic() + 4.0
        while time.monotonic() < deadline and find_app_windows():
            time.sleep(0.1)
        # 等 Edge 把 Preferences 刷盘并退出，否则我们写入的主题会被它退出时覆盖。
        end = time.monotonic() + 2.5
        while time.monotonic() < end:
            if proc is not None and proc.poll() is not None:
                break
            if proc is None and not find_app_windows():
                break
            time.sleep(0.1)
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=1.2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        time.sleep(0.5)
    sync_edge_theme(profile, theme)
    if had_window:
        try:
            show_ui()
        except Exception:
            pass
    return had_window


def close_ui_for_quit(wait_seconds: float = 2.0) -> int:
    """退出 AimLog 时关闭它自己的 Edge 应用窗，避免留下连不上本地服务的空壳。

    托盘或本地 API 的退出路径会先停止服务；这里给 AimLog 的 --app 窗口发
    WM_CLOSE（与主题切换相同的精确标题/窗口类判定），等窗口退场。超时且
    自身启动的 Edge 进程仍存活时，只结束这个专用进程树（它使用独立
    ui-profile，不是用户日常 Edge）。找不到窗口就什么也不做。
    """
    windows = find_app_windows()
    if not windows:
        return 0
    for hwnd in windows:
        try:
            user32.PostMessageW(wt.HWND(hwnd), WM_CLOSE, 0, 0)
        except Exception:
            pass
    deadline = time.monotonic() + max(0.0, float(wait_seconds))
    while time.monotonic() < deadline and find_app_windows():
        time.sleep(0.05)
    remaining = find_app_windows()
    proc = _UI_PROCESS
    if remaining and proc is not None and proc.poll() is None:
        try:
            subprocess.run(
                ["taskkill", "/PID", str(proc.pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
                timeout=4.0,
                check=False,
            )
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
    return len(windows)


def show_ui() -> None:
    """Open AimLog in a dedicated frameless Edge app window.

    This is only called on an explicit user action (tray / shortcut / button),
    never by the Windows autostart path.
    """
    edge = find_edge()
    if edge:
        profile = paths.get_data_dir() / "ui-profile"
        profile.mkdir(parents=True, exist_ok=True)
        theme = _app_theme()
        sync_edge_theme(profile, theme)
        args = [
            str(edge), f"--app={_url()}", "--window-size=1480,940",
            f"--user-data-dir={profile}", "--no-first-run", "--no-default-browser-check",
            "--disable-sync", "--disable-features=msEdgeSidebarV2,msEdgeFirstRunExperience",
        ]
        try:
            global _UI_PROCESS
            _UI_PROCESS = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
            start_window_chrome(theme)
            return
        except OSError:
            pass
    webbrowser.open(_url())


def open_data_dir() -> None:
    p = paths.get_data_dir()
    p.mkdir(parents=True, exist_ok=True)
    os.startfile(str(p))


def launch_tray() -> bool:
    """Start the silent WinForms tray helper. It exits if another copy exists."""
    icon = paths.STATIC_DIR / "图标" / "瞄准日志.ico"
    script = paths.HELPERS_DIR / "托盘.ps1"
    if not script.is_file():
        return False
    cmd = ["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-ExecutionPolicy", "Bypass", "-File", str(script), "-Port", str(_port()), "-IconPath", str(icon)]
    try:
        subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW)
        return True
    except OSError:
        return False


def post_local(path: str, body: dict | None = None, timeout: float = 2.0) -> dict | None:
    data = json.dumps(body or {}).encode("utf-8")
    req = urllib.request.Request(f"http://127.0.0.1:{_port()}{path}", data=data, headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8"))
    except Exception:
        return None
