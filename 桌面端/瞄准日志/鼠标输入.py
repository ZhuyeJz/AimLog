"""AimLog 本机 Raw Input 鼠标轨迹记录（仅游戏前台录制会话期间）。

这里只记录相对位移、左键/右键等按钮位和本机收到消息的单调时间；不读取
鼠标品牌、序列号、其他进程或桌面画面。文件留在数据目录，不联网。
"""
from __future__ import annotations

import ctypes
import json
import os
import struct
import threading
import time
from pathlib import Path
from typing import Any, BinaryIO, Iterator

MAGIC = b"AIMINPUT1\n"
RECORD = struct.Struct("<qqiiIHH")  # unix_us, perf_us, dx, dy, ulButtons, usFlags, reserved
MAX_LOG_BYTES = 128 * 1024 * 1024
RI_MOUSE_LEFT_BUTTON_DOWN = 0x0001
RI_MOUSE_LEFT_BUTTON_UP = 0x0002
RI_MOUSE_RIGHT_BUTTON_DOWN = 0x0004
RI_MOUSE_RIGHT_BUTTON_UP = 0x0008
WM_INPUT = 0x00FF
WM_CLOSE = 0x0010
RID_INPUT = 0x10000003
RIDEV_INPUTSINK = 0x00000100
RIM_TYPEMOUSE = 0


class RawInputError(RuntimeError):
    pass


def build_log(header: dict[str, Any], records: list[dict[str, Any]] | list[tuple[Any, ...]]) -> bytes:
    """Build the small binary container (also used by synthetic unit tests)."""
    hb = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    out = bytearray(MAGIC)
    out += struct.pack("<I", len(hb))
    out += hb
    for r in records:
        if isinstance(r, dict):
            out += RECORD.pack(
                int(r["unix_us"]), int(r.get("perf_us", r["unix_us"])), int(r.get("dx", 0)), int(r.get("dy", 0)),
                int(r.get("buttons", 0)), int(r.get("us_flags", 0)), 0,
            )
        else:
            out += RECORD.pack(*r)
    return bytes(out)


def iter_events(path: str | Path) -> Iterator[dict[str, Any]]:
    """Yield validated movement/button records from a raw-input file."""
    p = Path(path)
    if not p.is_file():
        raise FileNotFoundError("Raw Input 记录不存在")
    if p.stat().st_size > MAX_LOG_BYTES:
        raise RawInputError("Raw Input 记录超过 128 MB，本次未读取")
    data = p.read_bytes()
    if not data.startswith(MAGIC) or len(data) < len(MAGIC) + 4:
        raise RawInputError("不是 AimLog 的 Raw Input 记录")
    pos = len(MAGIC)
    hlen = struct.unpack_from("<I", data, pos)[0]
    pos += 4
    if hlen > 65536 or pos + hlen > len(data):
        raise RawInputError("Raw Input 文件头损坏")
    try:
        header = json.loads(data[pos:pos + hlen].decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise RawInputError("Raw Input 文件头不是有效 JSON") from exc
    if not isinstance(header, dict):
        raise RawInputError("Raw Input 文件头损坏")
    pos += hlen
    body = memoryview(data)[pos:]
    if len(body) % RECORD.size:
        raise RawInputError("Raw Input 记录长度不完整")
    for unix_us, perf_us, dx, dy, buttons, us_flags, _reserved in RECORD.iter_unpack(body):
        yield {
            "unix_us": unix_us, "perf_us": perf_us, "dx": dx, "dy": dy,
            "buttons": buttons & 0xFFFFFFFF, "us_flags": us_flags,
        }


def read_log(path: str | Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return (header, events); use iter_events when reading large files."""
    p = Path(path)
    data = p.read_bytes()
    if not data.startswith(MAGIC) or len(data) < len(MAGIC) + 4:
        raise RawInputError("不是 AimLog 的 Raw Input 记录")
    pos = len(MAGIC)
    hlen = struct.unpack_from("<I", data, pos)[0]
    pos += 4
    if hlen > 65536 or pos + hlen > len(data):
        raise RawInputError("Raw Input 文件头损坏")
    try:
        header = json.loads(data[pos:pos + hlen].decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise RawInputError("Raw Input 文件头不是有效 JSON") from exc
    if not isinstance(header, dict):
        raise RawInputError("Raw Input 文件头损坏")
    return header, list(iter_events(p))


class RawInputCapture:
    """One background Raw Input message loop. Start only for a foreground game session."""

    def __init__(self, path: str | Path, *, label: str = ""):
        self.path = Path(path)
        self.label = label
        self.error: str | None = None
        self.ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._hwnd: int | None = None
        self._file: BinaryIO | None = None
        self._api: Any = None
        self._wndproc_ref: Any = None

    def start(self, wait_seconds: float = 2.0) -> bool:
        if self._thread and self._thread.is_alive():
            return self.error is None
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._thread = threading.Thread(target=self._run, name="aimlog-raw-input", daemon=True)
        self._thread.start()
        self.ready.wait(wait_seconds)
        return self.error is None and self._thread.is_alive()

    def stop(self, wait_seconds: float = 2.0) -> None:
        thread = self._thread
        if not thread or not thread.is_alive():
            return
        hwnd = self._hwnd
        api = self._api
        if hwnd and api:
            try:
                api["PostMessageW"](hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass
        thread.join(wait_seconds)
        if thread.is_alive():
            # The thread is a daemon. Never terminate the process or wait forever on shutdown.
            self.error = self.error or "Raw Input 记录线程未能及时退出"

    def _load_api(self) -> dict[str, Any]:
        if os.name != "nt":
            raise RawInputError("Raw Input 仅支持 Windows")
        from ctypes import wintypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        HANDLE = ctypes.c_void_p
        HWND = HANDLE
        WPARAM = ctypes.c_size_t
        LPARAM = ctypes.c_ssize_t
        LRESULT = ctypes.c_ssize_t
        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, HWND, wintypes.UINT, WPARAM, LPARAM)

        class WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.UINT), ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int), ("hInstance", HANDLE),
                ("hIcon", HANDLE), ("hCursor", HANDLE), ("hbrBackground", HANDLE),
                ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", HANDLE),
            ]

        class RAWINPUTDEVICE(ctypes.Structure):
            _fields_ = [("usUsagePage", wintypes.USHORT), ("usUsage", wintypes.USHORT),
                        ("dwFlags", wintypes.DWORD), ("hwndTarget", HWND)]

        class RAWINPUTHEADER(ctypes.Structure):
            _fields_ = [("dwType", wintypes.DWORD), ("dwSize", wintypes.DWORD),
                        ("hDevice", HANDLE), ("wParam", WPARAM)]

        class RAWMOUSE(ctypes.Structure):
            _fields_ = [("usFlags", wintypes.USHORT), ("ulButtons", wintypes.ULONG),
                        ("ulRawButtons", wintypes.ULONG), ("lLastX", wintypes.LONG),
                        ("lLastY", wintypes.LONG), ("ulExtraInformation", wintypes.ULONG)]

        class MSG(ctypes.Structure):
            _fields_ = [("hwnd", HWND), ("message", wintypes.UINT), ("wParam", WPARAM),
                        ("lParam", LPARAM), ("time", wintypes.DWORD), ("pt_x", wintypes.LONG),
                        ("pt_y", wintypes.LONG)]

        if ctypes.sizeof(RAWINPUTHEADER) != (24 if ctypes.sizeof(ctypes.c_void_p) == 8 else 16):
            raise RawInputError("Raw Input 文件头结构大小不符合 Windows ABI")
        if ctypes.sizeof(RAWMOUSE) != 24:
            raise RawInputError("RAWMOUSE 结构大小不符合 Windows ABI")

        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = HANDLE
        user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
        user32.RegisterClassExW.restype = wintypes.ATOM
        user32.UnregisterClassW.argtypes = [wintypes.LPCWSTR, HANDLE]
        user32.UnregisterClassW.restype = wintypes.BOOL
        user32.CreateWindowExW.argtypes = [wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
                                          ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                          HWND, HANDLE, HANDLE, ctypes.c_void_p]
        user32.CreateWindowExW.restype = HWND
        user32.DestroyWindow.argtypes = [HWND]
        user32.DestroyWindow.restype = wintypes.BOOL
        user32.DefWindowProcW.argtypes = [HWND, wintypes.UINT, WPARAM, LPARAM]
        user32.DefWindowProcW.restype = LRESULT
        user32.RegisterRawInputDevices.argtypes = [ctypes.POINTER(RAWINPUTDEVICE), wintypes.UINT, wintypes.UINT]
        user32.RegisterRawInputDevices.restype = wintypes.BOOL
        user32.GetRawInputData.argtypes = [HANDLE, wintypes.UINT, ctypes.c_void_p,
                                           ctypes.POINTER(wintypes.UINT), wintypes.UINT]
        user32.GetRawInputData.restype = wintypes.UINT
        user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), HWND, wintypes.UINT, wintypes.UINT]
        user32.GetMessageW.restype = wintypes.BOOL
        user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
        user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
        user32.DispatchMessageW.restype = LRESULT
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.PostMessageW.argtypes = [HWND, wintypes.UINT, WPARAM, LPARAM]
        user32.PostMessageW.restype = wintypes.BOOL
        return {
            "user32": user32, "kernel32": kernel32, "HANDLE": HANDLE, "HWND": HWND, "WNDPROC": WNDPROC,
            "WNDCLASSEXW": WNDCLASSEXW, "RAWINPUTDEVICE": RAWINPUTDEVICE, "RAWINPUTHEADER": RAWINPUTHEADER,
            "RAWMOUSE": RAWMOUSE, "MSG": MSG, "RegisterClassExW": user32.RegisterClassExW,
            "UnregisterClassW": user32.UnregisterClassW, "CreateWindowExW": user32.CreateWindowExW,
            "DestroyWindow": user32.DestroyWindow, "DefWindowProcW": user32.DefWindowProcW,
            "RegisterRawInputDevices": user32.RegisterRawInputDevices, "GetRawInputData": user32.GetRawInputData,
            "GetMessageW": user32.GetMessageW, "TranslateMessage": user32.TranslateMessage,
            "DispatchMessageW": user32.DispatchMessageW, "PostQuitMessage": user32.PostQuitMessage,
            "PostMessageW": user32.PostMessageW,
        }

    def _run(self) -> None:
        api: Any = None
        hwnd = None
        class_name = ""
        records = 0
        try:
            api = self._load_api()
            self._api = api
            user32 = api["user32"]
            hinst = api["kernel32"].GetModuleHandleW(None)
            class_name = f"AimLogRawInput_{os.getpid()}_{id(self)}_{int(time.time() * 1000) % 1000000}"
            WNDPROC = api["WNDPROC"]

            def wndproc(h, msg, wparam, lparam):
                if msg == WM_INPUT:
                    self._on_raw(api, lparam)
                    return 0
                if msg == WM_CLOSE:
                    api["PostQuitMessage"](0)
                    return 0
                return api["DefWindowProcW"](h, msg, wparam, lparam)

            self._wndproc_ref = WNDPROC(wndproc)
            wc = api["WNDCLASSEXW"]()
            wc.cbSize = ctypes.sizeof(wc)
            wc.lpfnWndProc = self._wndproc_ref
            wc.hInstance = hinst
            wc.lpszClassName = class_name
            if not api["RegisterClassExW"](ctypes.byref(wc)):
                raise ctypes.WinError(ctypes.get_last_error())
            hwnd = api["CreateWindowExW"](0, class_name, "AimLog Raw Input", 0, 0, 0, 0, 0,
                                          ctypes.c_void_p(-3), None, hinst, None)
            if not hwnd:
                raise ctypes.WinError(ctypes.get_last_error())
            self._hwnd = int(hwnd)
            rid = api["RAWINPUTDEVICE"](0x01, 0x02, RIDEV_INPUTSINK, hwnd)
            if not api["RegisterRawInputDevices"](ctypes.byref(rid), 1, ctypes.sizeof(rid)):
                raise ctypes.WinError(ctypes.get_last_error())
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self._file = open(self.path, "wb")
            header = {
                "version": 1, "source": "win32_rawinput_mouse", "label": self.label,
                "started_unix_us": time.time_ns() // 1000, "started_perf_us": time.perf_counter_ns() // 1000,
                "note": "相对鼠标位移(设备计数)与按钮位；不是屏幕坐标/物理力度，不含设备名或其它输入内容。",
            }
            hb = json.dumps(header, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
            self._file.write(MAGIC + struct.pack("<I", len(hb)) + hb)
            self._file.flush()
            self.ready.set()
            msg = api["MSG"]()
            while True:
                got = api["GetMessageW"](ctypes.byref(msg), None, 0, 0)
                if got <= 0:
                    break
                api["TranslateMessage"](ctypes.byref(msg))
                api["DispatchMessageW"](ctypes.byref(msg))
                records += 1
                if records % 256 == 0 and self._file:
                    self._file.flush()
        except Exception as exc:  # capture is optional; never break the game recording or app
            self.error = f"{type(exc).__name__}: {exc}"
        finally:
            if self._file:
                try:
                    self._file.close()
                except Exception:
                    pass
                self._file = None
            if api and hwnd:
                try:
                    api["DestroyWindow"](hwnd)
                except Exception:
                    pass
            if api and class_name:
                try:
                    api["UnregisterClassW"](class_name, api["kernel32"].GetModuleHandleW(None))
                except Exception:
                    pass
            self._hwnd = None
            self.ready.set()

    def _on_raw(self, api: dict[str, Any], lparam: int) -> None:
        fh = self._file
        if not fh:
            return
        try:
            size = ctypes.c_uint(0)
            handle = ctypes.c_void_p(lparam)
            got = api["GetRawInputData"](handle, RID_INPUT, None, ctypes.byref(size), ctypes.sizeof(api["RAWINPUTHEADER"]))
            if got == 0xFFFFFFFF or size.value < ctypes.sizeof(api["RAWINPUTHEADER"]):
                return
            buf = ctypes.create_string_buffer(size.value)
            got = api["GetRawInputData"](handle, RID_INPUT, buf, ctypes.byref(size), ctypes.sizeof(api["RAWINPUTHEADER"]))
            if got == 0xFFFFFFFF:
                return
            rh = ctypes.cast(buf, ctypes.POINTER(api["RAWINPUTHEADER"])).contents
            if rh.dwType != RIM_TYPEMOUSE:
                return
            rm = ctypes.cast(ctypes.byref(buf, ctypes.sizeof(api["RAWINPUTHEADER"])),
                             ctypes.POINTER(api["RAWMOUSE"])).contents
            buttons = int(rm.ulButtons) & 0xFFFFFFFF
            dx, dy = int(rm.lLastX), int(rm.lLastY)
            if not dx and not dy and not (buttons & 0xFFFF):
                return
            fh.write(RECORD.pack(time.time_ns() // 1000, time.perf_counter_ns() // 1000,
                                 dx, dy, buttons, int(rm.usFlags), 0))
        except Exception as exc:
            self.error = self.error or f"WM_INPUT 解析失败：{type(exc).__name__}: {exc}"
