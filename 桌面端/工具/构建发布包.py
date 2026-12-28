"""构建自包含的 AimLog 便携包、ZIP 和发布清单。

用法（可从项目根目录或任意目录运行）：
    python 桌面端/工具/构建发布包.py

运行时需要的全部文件都放在 发布包/<版本>/ 和最终 ZIP 中。
不需要联网，也不依赖第三方 Python 包。
"""
from __future__ import annotations

import hashlib
import json
import shutil
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DESKTOP = ROOT / "桌面端"
VERSION = "0.6.9"
SLUG = f"瞄准日志-{VERSION}-Windows64位"
RUNTIME_ZIP = ROOT / "运行时" / "Python3.13.7嵌入式运行时.zip"


def ignore_junk(_dir, names):
    # 本机教练资料只存在个人数据目录/仓库的本机资料目录，不能随公开包分发。
    private = {"本机资料", "教练资料"}
    return [n for n in names if n == "__pycache__" or n in private or n.endswith((".pyc", ".pyo", ".log"))]


def build() -> None:
    if not RUNTIME_ZIP.is_file():
        raise SystemExit(f"缺少嵌入式 Python 运行时压缩包：{RUNTIME_ZIP}")
    stage = ROOT / "发布包" / SLUG
    if stage.exists():
        shutil.rmtree(stage)
    (stage / "运行时").mkdir(parents=True)
    with zipfile.ZipFile(RUNTIME_ZIP) as zf:
        zf.extractall(stage / "运行时")
    # python313._pth 和解释器文件名是 Python 的固定技术标识，不能本地化。
    (stage / "运行时" / "python313._pth").write_text(
        "python313.zip\n.\nLib\\site-packages\nimport site\n", encoding="utf-8"
    )
    (stage / "运行时" / "Lib" / "site-packages").mkdir(parents=True, exist_ok=True)

    app = stage / "程序"
    app.mkdir()
    for directory in ("瞄准日志", "界面资源", "辅助脚本", "配置", "内置工具"):
        src = DESKTOP / directory
        if src.exists():
            shutil.copytree(src, app / directory, ignore=ignore_junk)
    shutil.copy2(DESKTOP / "启动器.py", app / "启动器.py")
    for name in ("许可证.txt", "上游来源说明.md", "第三方组件声明.md"):
        p = ROOT / name
        if p.exists():
            shutil.copy2(p, app / name)
    for name in ("安装.ps1", "卸载.ps1", "安装.cmd"):
        shutil.copy2(DESKTOP / "安装打包" / name, stage / name)
    docs = ROOT / "docs" / "使用说明.md"
    if docs.is_file():
        shutil.copy2(docs, stage / "使用说明.md")
    (stage / "版本号.txt").write_text(VERSION + "\n", encoding="utf-8")
    (stage / "使用前必读.txt").write_text(
        f"AimLog {VERSION}\n\n"
        "1. 把整个压缩包解压到任意文件夹（不要直接在压缩包里运行）。\n"
        "2. 双击 安装.cmd。安装后桌面和开始菜单会有 AimLog，登录 Windows 后默认静默启动到托盘。\n"
        "3. 详细操作见 使用说明.md。\n\n"
        "数据默认单独保存在 AimLog Data 文件夹里，不放在程序目录里。\n"
        "本项目按 AGPL-3.0 发布；第三方组件、许可证与来源说明见 程序/第三方组件声明.md "
        "与 程序/上游来源说明.md。\n",
        encoding="utf-8",
    )

    releases = ROOT / "发布包"
    releases.mkdir(exist_ok=True)
    zip_path = releases / f"{SLUG}.zip"
    if zip_path.exists():
        zip_path.unlink()
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in sorted(stage.rglob("*")):
            if p.is_file():
                zf.write(p, (Path(SLUG) / p.relative_to(stage)).as_posix())
    digest = hashlib.sha256(zip_path.read_bytes()).hexdigest()
    size = zip_path.stat().st_size
    manifest = {
        "version": VERSION,
        "file": zip_path.name,
        "download_path": f"下载/{zip_path.name}",
        "size": size,
        "sha256": digest,
        "released_at": time.strftime("%Y-%m-%d"),
        "min_os": "Windows 10 / 11 x64",
        "notes": "0.6.9：本机训练法支持可选的「教练示范视频精讲」——在训练法详情页直接看示范视频，按时间线章节跳转，对照关键帧与逐帧拆解，并有实时 PB / 近 20 局中位数对照与不改变教练局数的照练处方；视频、章节与关键帧只保存在本机教练资料，不随安装包或公开仓库分发。同时新增训练法媒体白名单与视频 Range 播放、收紧 /media/ 目录边界、修复后缀 Range。保留 0.6.8 的周/日目标与项目平均分、0.6.7 的最低极值配色、0.6.6 的自动复盘及此前全部功能。",
    }
    (releases / "版本清单.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

    website = ROOT / "网站"
    downloads = website / "下载"
    downloads.mkdir(parents=True, exist_ok=True)
    shutil.copy2(zip_path, downloads / zip_path.name)
    (website / "版本清单.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"zip": str(zip_path), "size": size, "sha256": digest}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    try:
        build()
    except Exception as exc:
        print(f"构建失败：{exc}", file=sys.stderr)
        raise
