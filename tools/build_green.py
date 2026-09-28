"""把本机 Python 一起打进包里，做成「对方不用装 Python」的绿色版压缩包。

为什么不用 exe：PyInstaller 打出来的单文件 exe 里 `sys.executable` 就是 exe 自己，
探针子进程（sat/probe_worker.py）起不来；绿色版保留真实 python.exe，子进程照常工作。

做法：把**当前这个 Python 安装目录**里运行必需的部件复制进包的 `python\`
（排掉 site-packages / test / idlelib 等），再把工具本体放旁边，最后打成一个 zip。
启动器 `启动(无控制台).vbs` 会优先使用同目录的 `python\pythonw.exe`。
"""

from __future__ import annotations

import os
import shutil
import sys
import zipfile

# 行缓冲：日志是重定向到文件的，默认块缓冲。一旦进程意外死掉，缓冲区里的
# 文字会跟着一起消失，日志里只剩 bat 自己的 echo —— 查起来毫无线索。
try:
    sys.stdout.reconfigure(line_buffering=True)
    sys.stderr.reconfigure(line_buffering=True)
except Exception:
    pass

TOOL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
OUT_DIR = os.path.join(TOOL, "dist", "green")
PKG = os.path.join(OUT_DIR, "SteamAchieveTool")
ZIP = os.path.join(TOOL, "dist", "SteamAchieveTool-green.zip")

# Python 安装目录里这些不复制（用不到，白白撑大体积）
SKIP_DIRS = {
    "site-packages", "test", "tests", "idlelib", "lib2to3", "ensurepip", "distutils",
    "unittest", "tkinter/test", "config-3.10", "Scripts", "include", "libs", "Doc",
    "Tools", "pythonwin", "__pycache__", "dist-info", "doc",
    "venv", "pydoc_data",
}
SKIP_SUFFIX = (".pyc", ".pyo", ".pdb", ".chm", ".lib", ".exp", ".a")
# 必须留下、缺了就起不来界面的东西（由 main() 里的存在性检查核对）：
#   python.exe / pythonw.exe / python3.dll / vcruntime140*.dll / DLLs\_tkinter.pyd
#   tcl\         —— tcl 资源
#   tcl\tk8.6\   —— tk 资源（Windows 上**没有**顶层 tk\ 目录，别再检查它了）

APP_FILES = ["main.py", "README.md", "启动.bat", "启动(无控制台).vbs", "创建桌面快捷方式.bat"]
APP_DIRS = ["sat", "assets"]

LAUNCH_BAT = """@echo off
REM Steam Achievement Tool - console launcher (for troubleshooting)
setlocal
cd /d "%~dp0"
if exist "python\\python.exe" (
    "python\\python.exe" main.py %*
) else (
    python main.py %*
)
if errorlevel 1 pause
endlocal
"""


def _kill_running(prefix: str) -> int:
    """把正在使用目标目录里 python 的进程关掉（否则 dll 被锁，覆盖会 PermissionError）。

    安全护栏（2026-09-27 修）：kill 的匹配前缀如果覆盖了**本脚本自己的解释器**，
    那它会把正在运行的自己杀掉 —— 进程在复制之前就没了，缓冲的输出一起消失，
    于是 bat 打印「[3/3] done / DONE」，dist 里却什么都没有。
    所以：前缀包含本解释器时直接跳过，并且始终排除本进程 pid。
    """
    if os.name != "nt" or not prefix:
        return 0
    me = os.path.abspath(sys.executable).lower()
    if me.startswith(os.path.abspath(prefix).lower()):
        print(f"  ! 跳过 _kill_running({prefix})：该前缀包含本解释器 {sys.executable}，会自杀")
        return 0
    import subprocess
    script = (
        "Get-Process -ErrorAction SilentlyContinue | "
        "Where-Object { $_.Path -and $_.Id -ne %d -and "
        "$_.Path.StartsWith('%s', 'OrdinalIgnoreCase') } | "
        "ForEach-Object { try { $_.Kill() } catch {} }"
        % (os.getpid(), prefix.replace("'", "''"))
    )
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", script],
                       capture_output=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        pass
    return 0


def _rmtree_writable(path: str) -> None:
    """删目录：先把只读属性去掉，删不掉的（被占用）留给下面改名让路。"""
    if not os.path.isdir(path):
        return
    for root, dirs, files in os.walk(path):
        for name in files:
            try:
                os.chmod(os.path.join(root, name), 0o666)
            except OSError:
                pass
        for name in dirs:
            try:
                os.chmod(os.path.join(root, name), 0o777)
            except OSError:
                pass
    shutil.rmtree(path, ignore_errors=True)


def _copy_file(src: str, dst: str) -> bool:
    """复制单个文件；目标被占用时先把它改名让路，再试一次。"""
    try:
        shutil.copy2(src, dst)
        return True
    except PermissionError:
        try:
            if os.path.exists(dst):
                os.replace(dst, dst + ".locked")
            shutil.copy2(src, dst)
            return True
        except OSError:
            return False
    except OSError:
        return False

def copy_python(src: str, dst: str) -> int:
    """复制 Python 运行时（去掉用不到的部分），返回文件数。"""
    count = 0
    for root, dirs, files in os.walk(src):
        rel = os.path.relpath(root, src)
        rel_parts = [] if rel == "." else rel.replace("\\", "/").split("/")
        # 顶层就排除掉的重目录
        if rel_parts and rel_parts[0].lower() in ("scripts", "include", "libs", "doc", "tools"):
            dirs[:] = []
            continue
        if any(part.lower() in SKIP_DIRS for part in rel_parts):
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs if d.lower() not in SKIP_DIRS]
        target_root = os.path.join(dst, rel)
        os.makedirs(target_root, exist_ok=True)
        for name in files:
            low = name.lower()
            if low.endswith(SKIP_SUFFIX):
                continue
            # Lib 下只保留 .py；DLLs/tcl/tk 下要保留 .pyd/.dll/.tcl 等
            if rel_parts and rel_parts[0].lower() == "lib" and not low.endswith((".py", ".json")):
                continue
            if _copy_file(os.path.join(root, name), os.path.join(target_root, name)):
                count += 1
    return count


def main() -> int:
    if os.name != "nt":
        print("这个脚本只在 Windows 上用")
        return 1
    if not getattr(sys, "frozen", False) and os.path.basename(sys.executable).lower() not in (
            "python.exe", "pythonw.exe"):
        print("请用 python 运行本脚本")
    py_root = getattr(sys, "base_prefix", sys.prefix)
    print(f"本机 Python: {py_root}")
    # 注意：Windows 上 CPython 没有 tk\ 目录，tk 资源在 tcl\tk8.6 里。
    # 以前这里把 "tk" 当成必须存在的目录，于是每次构建都会误报一次
    # 「缺少 tk 资源目录（tkinter 会不可用）」。
    for need, label in (("tcl", "tcl 资源目录"), (os.path.join("tcl", "tk8.6"), "tk 资源目录")):
        if not os.path.isdir(os.path.join(py_root, need)):
            print(f"  ! 缺少 {label} {need}\\（tkinter 会不可用）")
    if not os.path.isfile(os.path.join(py_root, "DLLs", "_tkinter.pyd")):
        print("  ! 找不到 DLLs\\_tkinter.pyd —— 这个 Python 没带 tkinter，绿色版会起不来界面。")

    # 只可能锁住包内 python\*.dll 的是「从包目录启动的进程」。
    # 以前这里还多杀了一次 py_root（本机 Python 目录），结果是把自己杀掉。
    _kill_running(os.path.join(OUT_DIR, ""))
    _rmtree_writable(OUT_DIR)
    os.makedirs(PKG, exist_ok=True)

    print("[1/4] 复制 Python 运行时…")
    py_dst = os.path.join(PKG, "python")
    count = copy_python(py_root, py_dst)
    size = sum(os.path.getsize(os.path.join(r, f))
               for r, _d, fs in os.walk(py_dst) for f in fs)
    print(f"      {count} 个文件，{size / 1048576:.1f} MB")

    print("[2/4] 复制工具本体…")
    for name in APP_FILES:
        src = os.path.join(TOOL, name)
        if os.path.isfile(src):
            shutil.copy2(src, os.path.join(PKG, name))
    for name in APP_DIRS:
        src = os.path.join(TOOL, name)
        if os.path.isdir(src):
            shutil.copytree(src, os.path.join(PKG, name),
                            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    with open(os.path.join(PKG, "启动.bat"), "w", encoding="utf-8") as fh:
        fh.write(LAUNCH_BAT.replace("\\n", "\n"))

    print("[3/4] 打包 zip…")
    if os.path.isfile(ZIP):
        os.remove(ZIP)
    with zipfile.ZipFile(ZIP, "w", zipfile.ZIP_DEFLATED) as archive:
        for root, _dirs, files in os.walk(PKG):
            for name in files:
                full = os.path.join(root, name)
                archive.write(full, os.path.relpath(full, OUT_DIR))

    print("[4/4] 完成")
    print(f"      目录: {PKG}")
    print(f"      压缩包: {ZIP}  ({os.path.getsize(ZIP) / 1048576:.1f} MB)")
    print("      用法: 解压后双击 启动(无控制台).vbs —— 对方不需要装 Python")
    return 0


if __name__ == "__main__":
    sys.exit(main())
