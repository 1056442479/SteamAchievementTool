"""启动 GUI，等它加载完成后用 PrintWindow 抓取窗口图像（用于人工检查外观）。

用法::

    python screenshot.py 1145350          # 抓主窗口
    python screenshot.py 1623730 saves    # 抓存档管理对话框
"""

import ctypes
import os
import sys
import time
from ctypes import wintypes

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from sat import dpi, gdiimage, steam, ui  # noqa: E402
from tkinter import messagebox  # noqa: E402

# 抓图是无人值守的：Steam 没启动时不要弹模态框，直接当它启动了
steam.is_steam_running = lambda: True
ui.steam.is_steam_running = lambda: True

# 抓图是无人值守的：任何模态对话框都会把脚本永久卡住，改成打印后继续
def _no_modal(kind):
    def handler(title, message="", **kw):
        print(f"[{kind}] {title}: {message}", flush=True)
        return "ok"
    return handler


for _name in ("showinfo", "showwarning", "showerror"):
    setattr(messagebox, _name, _no_modal(_name))
messagebox.askyesno = lambda title, message="", **kw: (print(f"[askyesno] {title}"), True)[1]
messagebox.askretrycancel = lambda title, message="", **kw: (
    print(f"[askretrycancel] {title}"), False)[1]
ui.messagebox = messagebox

TOOL = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TARGET = int(sys.argv[1]) if len(sys.argv) > 1 else 1145350
MODE = sys.argv[2] if len(sys.argv) > 2 else "main"
OUT = os.path.join(TOOL, {"saves": "screenshot-saves.png",
                          "scan": "screenshot-scan.png",
                          "status": "screenshot-status.png"}.get(MODE, "screenshot.png"))
# 可选：只截一块区域做 1:1 检查（例如看按钮边框有没有断）
# 第 4 个参数写成 x,y,w,h，第 5 个参数写 screen 就从屏幕取图（所见即所得）
CROP = None
FROM_SCREEN = len(sys.argv) > 4 and sys.argv[4].lower() == "screen"
if len(sys.argv) > 3 and sys.argv[3].lower() != "screen":
    try:
        CROP = tuple(int(v) for v in sys.argv[3].split(","))
        if len(CROP) != 4:
            CROP = None
    except ValueError:
        CROP = None
elif len(sys.argv) > 3:
    FROM_SCREEN = True

# 和 main.py 一样先开 DPI 感知，否则截出来的是被系统拉伸过的模糊图
SCALE = dpi.enable_dpi_awareness()

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

user32.GetAncestor.argtypes = [wintypes.HWND, ctypes.c_uint]
user32.GetAncestor.restype = wintypes.HWND
user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.BringWindowToTop.argtypes = [wintypes.HWND]
user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, ctypes.c_uint]
user32.PrintWindow.restype = wintypes.BOOL
user32.GetWindowDC.argtypes = [wintypes.HWND]
user32.GetWindowDC.restype = wintypes.HDC
user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
gdi32.BitBlt.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                         ctypes.c_int, wintypes.HDC, ctypes.c_int, ctypes.c_int, ctypes.c_uint]
gdi32.BitBlt.restype = wintypes.BOOL
user32.GetDC.argtypes = [wintypes.HWND]
user32.GetDC.restype = wintypes.HDC
gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
gdi32.CreateCompatibleDC.restype = wintypes.HDC
gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
gdi32.SelectObject.restype = wintypes.HGDIOBJ
gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
gdi32.DeleteDC.argtypes = [wintypes.HDC]


def capture(hwnd) -> bytes:
    """把窗口内容渲染成 PNG 字节。"""
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    width = rect.right - rect.left
    height = rect.bottom - rect.top

    window_dc = user32.GetWindowDC(hwnd)
    mem_dc = gdi32.CreateCompatibleDC(window_dc)
    bitmap = gdi32.CreateCompatibleBitmap(window_dc, width, height)
    old = gdi32.SelectObject(mem_dc, bitmap)
    try:
        user32.PrintWindow(hwnd, mem_dc, 2)  # PW_RENDERFULLCONTENT
        gdi, _ole, _k32 = gdiimage._ensure()
        gdi.GdipCreateBitmapFromHBITMAP.argtypes = [
            wintypes.HBITMAP, wintypes.HPALETTE, ctypes.POINTER(ctypes.c_void_p)]
        gdi.GdipCreateBitmapFromHBITMAP.restype = ctypes.c_int
        gdip_bitmap = ctypes.c_void_p()
        status = gdi.GdipCreateBitmapFromHBITMAP(bitmap, None, ctypes.byref(gdip_bitmap))
        if status != 0 or not gdip_bitmap.value:
            raise RuntimeError(f"GdipCreateBitmapFromHBITMAP 失败: {status}")
        try:
            if CROP:
                # 只导出指定区域，方便 1:1 检查按钮边框之类的细节
                x, y, cw, ch = CROP
                gdi.GdipCloneBitmapAreaI.argtypes = [
                    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                    ctypes.c_int, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
                gdi.GdipCloneBitmapAreaI.restype = ctypes.c_int
                clone = ctypes.c_void_p()
                rc = gdi.GdipCloneBitmapAreaI(int(x), int(y), int(cw), int(ch), 0x0026200A,
                                              gdip_bitmap, ctypes.byref(clone))
                if rc != 0 or not clone.value:
                    raise RuntimeError(f"GdipCloneBitmapAreaI 失败: {rc}")
                try:
                    return gdiimage._encode_png(gdi, clone)
                finally:
                    gdi.GdipDisposeImage(clone)
            return gdiimage._encode_png(gdi, gdip_bitmap)
        finally:
            gdi.GdipDisposeImage(gdip_bitmap)
    finally:
        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(hwnd, window_dc)


def capture_screen(hwnd, crop=None) -> bytes:
    """直接从屏幕 BitBlt（所见即所得）。

    ``PrintWindow`` 走的是「让窗口自己重画一遍」，和屏幕上真实的合成结果可能不同；
    要看真实观感（比如边框有没有断）就用这个。
    """
    rect = wintypes.RECT()
    user32.GetWindowRect(hwnd, ctypes.byref(rect))
    offset_x, offset_y = 0, 0
    if crop:
        offset_x, offset_y, width, height = crop
    else:
        width = rect.right - rect.left
        height = rect.bottom - rect.top

    screen_dc = user32.GetDC(None)
    mem_dc = gdi32.CreateCompatibleDC(screen_dc)
    bitmap = gdi32.CreateCompatibleBitmap(screen_dc, width, height)
    old = gdi32.SelectObject(mem_dc, bitmap)
    try:
        gdi32.BitBlt(mem_dc, 0, 0, width, height, screen_dc,
                     rect.left + offset_x, rect.top + offset_y, 0x00CC0020)  # SRCCOPY
        gdi, _ole, _k32 = gdiimage._ensure()
        gdi.GdipCreateBitmapFromHBITMAP.argtypes = [
            wintypes.HBITMAP, wintypes.HPALETTE, ctypes.POINTER(ctypes.c_void_p)]
        gdi.GdipCreateBitmapFromHBITMAP.restype = ctypes.c_int
        gdip_bitmap = ctypes.c_void_p()
        status = gdi.GdipCreateBitmapFromHBITMAP(bitmap, None, ctypes.byref(gdip_bitmap))
        if status != 0 or not gdip_bitmap.value:
            raise RuntimeError(f"GdipCreateBitmapFromHBITMAP 失败: {status}")
        try:
            return gdiimage._encode_png(gdi, gdip_bitmap)
        finally:
            gdi.GdipDisposeImage(gdip_bitmap)
    finally:
        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(bitmap)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(None, screen_dc)


app = ui.App(TOOL, scale=SCALE)
state = {"phase": 0, "waited": 0.0, "ticks": 0}


def target_window():
    if MODE == "saves":
        dialog = getattr(app, "_save_dialog", None)
        if dialog is not None and dialog.winfo_exists():
            return user32.GetAncestor(dialog.winfo_id(), 2)
    return user32.GetAncestor(app.winfo_id(), 2)


def step():
    # 注意：不能把 app.quit() 放进 finally —— 提前 return 也会触发 finally，
    # 窗口会在刚打开时就被关掉。
    state["ticks"] += 1
    if state["ticks"] % 25 == 0:
        print(f"…等待中 阶段{state['phase']}：games={len(app.games)} "
              f"busy={app._busy} 进度={getattr(app.progress, '_value', 0):.0f}", flush=True)
    if state["ticks"] > 300:          # ~2 分钟还没就绪就放弃，别把自动化卡死
        print(f"放弃：阶段{state['phase']} 一直没有就绪", flush=True)
        app.after(300, app.quit)
        return
    if state["phase"] == 0:
        if MODE == "status":
            # 抓一张「正在扫描」的状态栏：直接把进度条摆出来，不用真等扫描
            if not app.games or app._busy:
                app.after(200, step)
                return
            app.set_progress(62, "7/11 · 幻兽帕鲁")
            state["phase"] = 2
            app.after(700, step)
            return
        if MODE == "scan":
            # 扫描途中抓一张：用来看进度条动画和「边扫边显示」
            if len(app.games) < 4 or not app._busy:
                app.after(150, step)
                return
            state["phase"] = 2
            app.after(200, step)
            return
        # 进度条跑到 100% 后会停 1.6 秒再归零，等它归零再截，图里才不是一条满格蓝条
        if not app.games or app._busy or getattr(app.progress, "_value", 0) > 0:
            app.after(400, step)
            return
        state["phase"] = 1
        game = next((g for g in app.games if g.appid == TARGET), None)
        if game is None:
            game = next((g for g in app.games if not g.is_tool), None)
        print(f"选中: {game.name}", flush=True)
        app.tree.selection_set(str(game.appid))
        app.after(400, step)
        return

    if state["phase"] == 1:
        game = app.current
        if game is None or not game.probed or len(app.rows) < game.total:
            app.after(500, step)
            return
        app.select_preset("none")
        if MODE == "saves":
            state["phase"] = 15
            app.after(500, step)
            return
        state["phase"] = 2
        app.after(900, step)
        return

    if state["phase"] == 15:
        dialog = getattr(app, "_save_dialog", None)
        if dialog is None or not dialog.winfo_exists():
            print("打开存档管理…", flush=True)
            app.open_save_manager()
            app.after(800, step)
            return
        if app._busy or not dialog.locations:
            app.after(500, step)
            return
        state["phase"] = 2
        app.after(900, step)
        return

    try:
        app.update_idletasks()
        app.update()
        hwnd = target_window()
        user32.ShowWindow(hwnd, 9)      # SW_RESTORE
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        time.sleep(0.8)
        app.update()
        png = capture_screen(hwnd, CROP) if FROM_SCREEN else capture(hwnd)
        out = OUT
        if CROP:
            out = os.path.join(TOOL, "screenshot-crop.png")
        with open(out, "wb") as fh:
            fh.write(png)
        print(f"已保存 {out}（{len(png)} 字节）", flush=True)
    except Exception as exc:  # noqa: BLE001
        import traceback

        print("抓图失败:", exc, flush=True)
        traceback.print_exc()
    app.after(300, app.quit)


app.after(600, step)
app.mainloop()
