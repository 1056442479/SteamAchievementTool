"""Windows DPI 感知与界面缩放。

**为什么必须做这件事**
    进程若不声明 DPI 感知，Windows 会把整个窗口按缩放比例做**位图拉伸**。
    在 2560×1600 @150% 的屏幕上，系统给进程看到的是 1707×1067 的虚拟桌面，
    然后把它放大 1.5 倍画到屏幕上——文字和图标因此发虚。
    开启 Per-Monitor V2 感知后进程拿到真实像素，界面才会锐利。

**缩放因子**
    ``SCALE = 实际 DPI / 96``。所有像素尺寸（字体、图标、行高、间距、窗口大小）
    都乘上它，界面在高 DPI 下才不会显得过小。
"""

from __future__ import annotations

import ctypes
import os
import sys

__all__ = ["enable_dpi_awareness", "system_dpi", "scale_for", "SCALE",
           "system_ui_font_px", "system_font_family"]

# DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2
_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
# DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE
_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE = -3

SCALE = 1.0


def system_dpi() -> int:
    """当前系统 DPI（96 为基准）。"""
    if os.name != "nt":
        return 96
    try:
        user32 = ctypes.WinDLL("user32")
        return int(user32.GetDpiForSystem())
    except Exception:
        pass
    try:
        user32 = ctypes.WinDLL("user32")
        gdi32 = ctypes.WinDLL("gdi32")
        hdc = user32.GetDC(0)
        try:
            return int(gdi32.GetDeviceCaps(hdc, 88)) or 96  # LOGPIXELSX
        finally:
            user32.ReleaseDC(0, hdc)
    except Exception:
        return 96


def _set_context(context: int) -> bool:
    try:
        user32 = ctypes.WinDLL("user32")
        fn = user32.SetProcessDpiAwarenessContext
        fn.argtypes = [ctypes.c_void_p]
        fn.restype = ctypes.c_bool
        # 负值句柄需要按指针宽度补码
        handle = ctypes.c_void_p(context & ((1 << (ctypes.sizeof(ctypes.c_void_p) * 8)) - 1))
        return bool(fn(handle))
    except Exception:
        return False


def _set_shcore(level: int) -> bool:
    try:
        shcore = ctypes.WinDLL("shcore")
        fn = shcore.SetProcessDpiAwareness
        fn.argtypes = [ctypes.c_int]
        fn.restype = ctypes.c_int
        return fn(level) == 0  # S_OK
    except Exception:
        return False


def _set_legacy() -> bool:
    try:
        user32 = ctypes.WinDLL("user32")
        return bool(user32.SetProcessDPIAware())
    except Exception:
        return False


def enable_dpi_awareness(force_scale: float = 0.0) -> float:
    """开启 DPI 感知并返回缩放因子。**必须在创建 Tk 根窗口之前调用。**

    force_scale > 0 时直接使用该值（便于测试与手动覆盖）。
    """
    global SCALE
    if force_scale > 0:
        SCALE = float(force_scale)
        return SCALE

    if os.name != "nt":
        SCALE = 1.0
        return SCALE

    if not (sys.getwindowsversion().major >= 10 and _set_context(
            _DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)):
        if not _set_context(_DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE):
            if not _set_shcore(2):  # PROCESS_PER_MONITOR_DPI_AWARE
                _set_legacy()

    dpi = system_dpi()
    SCALE = max(1.0, round(dpi / 96.0, 3))
    return SCALE


def scale_for(value: float) -> int:
    """把设计稿像素换算成当前缩放下的像素。"""
    return max(1, int(round(value * SCALE)))


def font_size_for(value: float) -> int:
    """字体用**像素**单位（Tk 里负值表示像素），避免再被 tk scaling 二次放大。"""
    return -max(1, int(round(value * SCALE)))


# --------------------------------------------------------------------------
# 系统 UI 字体
# --------------------------------------------------------------------------


class _LOGFONTW(ctypes.Structure):
    _fields_ = [
        ("lfHeight", ctypes.c_long),
        ("lfWidth", ctypes.c_long),
        ("lfEscapement", ctypes.c_long),
        ("lfOrientation", ctypes.c_long),
        ("lfWeight", ctypes.c_long),
        ("lfItalic", ctypes.c_byte),
        ("lfUnderline", ctypes.c_byte),
        ("lfStrikeOut", ctypes.c_byte),
        ("lfCharSet", ctypes.c_byte),
        ("lfOutPrecision", ctypes.c_byte),
        ("lfClipPrecision", ctypes.c_byte),
        ("lfQuality", ctypes.c_byte),
        ("lfPitchAndFamily", ctypes.c_byte),
        ("lfFaceName", ctypes.c_wchar * 32),
    ]


class _NONCLIENTMETRICSW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("iBorderWidth", ctypes.c_int),
        ("iScrollWidth", ctypes.c_int),
        ("iScrollHeight", ctypes.c_int),
        ("iCaptionWidth", ctypes.c_int),
        ("iCaptionHeight", ctypes.c_int),
        ("lfCaptionFont", _LOGFONTW),
        ("iSmCaptionWidth", ctypes.c_int),
        ("iSmCaptionHeight", ctypes.c_int),
        ("lfSmCaptionFont", _LOGFONTW),
        ("iMenuWidth", ctypes.c_int),
        ("iMenuHeight", ctypes.c_int),
        ("lfMenuFont", _LOGFONTW),
        ("lfStatusFont", _LOGFONTW),
        ("lfMessageFont", _LOGFONTW),
        ("iPaddedBorderWidth", ctypes.c_int),
    ]


def system_ui_font_px(fallback: int = 12) -> int:
    """系统 UI 字体的像素高度。

    读 ``SystemParametersInfoW(SPI_GETNONCLIENTMETRICS)`` 里的 message 字体。
    在 DPI 感知进程里这个值已经是物理像素，所以**不需要**再乘缩放。
    """
    if os.name != "nt":
        return fallback
    try:
        metrics = _NONCLIENTMETRICSW()
        metrics.cbSize = ctypes.sizeof(_NONCLIENTMETRICSW)
        SPI_GETNONCLIENTMETRICS = 0x0029
        ok = ctypes.WinDLL("user32").SystemParametersInfoW(
            SPI_GETNONCLIENTMETRICS, metrics.cbSize, ctypes.byref(metrics), 0)
        if not ok:
            return fallback
        height = int(metrics.lfMessageFont.lfHeight)
        if height < 0:
            height = -height
        if 8 <= height <= 48:
            return height
    except Exception:
        pass
    return fallback


def system_font_family() -> str:
    """系统 UI 字体的字体名。"""
    if os.name != "nt":
        return ""
    try:
        metrics = _NONCLIENTMETRICSW()
        metrics.cbSize = ctypes.sizeof(_NONCLIENTMETRICSW)
        if ctypes.WinDLL("user32").SystemParametersInfoW(
                0x0029, metrics.cbSize, ctypes.byref(metrics), 0):
            name = (metrics.lfMessageFont.lfFaceName or "").strip("\x00").strip()
            if name and name.lower() not in ("ms shell dlg", "ms shell dlg 2"):
                return name
    except Exception:
        pass
    return ""
