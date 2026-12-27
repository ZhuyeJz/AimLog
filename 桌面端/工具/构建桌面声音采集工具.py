"""用 Windows 自带的 .NET Framework csc.exe 编译桌面声音采集器（仅开发/构建期需要）。

用法：
    python "桌面端/工具/构建桌面声音采集工具.py"
"""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC_DIR = ROOT / "内置工具" / "桌面声音采集器"
SRC = SRC_DIR / "桌面声音采集器.cs"
OUT = SRC_DIR / "桌面声音采集器.exe"


def find_csc() -> Path:
    env = os.environ.get("AIMLOG_CSC")
    if env and Path(env).is_file():
        return Path(env)
    for rel in (r"Microsoft.NET\Framework64\v4.0.30319\csc.exe", r"Microsoft.NET\Framework\v4.0.30319\csc.exe"):
        p = Path(os.environ.get("SystemRoot", r"C:\Windows")) / rel
        if p.is_file():
            return p
    raise SystemExit("未找到 .NET Framework 4 的 csc.exe，可通过 AIMLOG_CSC 指定")


def main() -> int:
    csc = find_csc()
    cmd = [
        str(csc), "/nologo", "/target:exe", "/platform:x64", "/optimize+", "/debug-",
        f"/out:{OUT}", str(SRC),
    ]
    print("编译：", " ".join(cmd))
    proc = subprocess.run(cmd, capture_output=True)
    out = b""
    for raw in (proc.stdout or b"", proc.stderr or b""):
        if not raw.strip():
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            text = raw.decode("gb18030", "replace")
        out += text.encode("utf-8", "replace")
    if out.strip():
        print(out.decode("utf-8", "replace").strip())
    if proc.returncode != 0 or not OUT.is_file():
        print("编译失败", file=sys.stderr)
        return 1
    print(f"已生成 {OUT} ({OUT.stat().st_size} 字节)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
