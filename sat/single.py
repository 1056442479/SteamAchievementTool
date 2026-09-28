"""单实例保护：重复点启动器时不再开第二个窗口，而是把已有的窗口叫到前面来。

Windows 上用命名互斥体（kernel32.CreateMutexW）实现：第二个进程会发现
``GetLastError() == ERROR_ALREADY_EXISTS``，于是不建窗口、直接把老窗口激活后退出。
纯 ctypes，没有第三方依赖。
"""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes
from typing import List, Optional

__all__ = ["acquire", "release", "focus_existing"]

_ERROR_ALREADY_EXISTS = 183
_SW_RESTORE = 9
_MUTEX_NAME = "Local\\SteamAchieveTool.SingleInstance"

_handle: Optional[int] = None


def _kernel32():
    return ctypes.WinDLL("kernel32", use_last_error=True)


def acquire(name: str = _MUTEX_NAME) -> bool:
    """尝试成为唯一实例。返回 False 表示已经有实例在跑了。"""
    global _handle
    if os.name != "nt":
        return True
    k32 = _kernel32()
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, ctypes.c_wchar_p]
    k32.CreateMutexW.restype = wintypes.HANDLE
    handle = k32.CreateMutexW(None, False, name)
    if not handle:
        return True                     # 建不出来就别拦着用户用
    if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        _handle = None
        k32.CloseHandle(handle)
        return False
    _handle = handle                    # 全程持有，进程退出自动释放
    return True


def release() -> None:
    global _handle
    if _handle and os.name == "nt":
        try:
            _kernel32().CloseHandle(_handle)
        except OSError:
            pass
    _handle = None


def focus_existing(title_prefix: str = "Steam 一键成就工具") -> bool:
    """把已经在跑的那个窗口恢复并激活。"""
    if os.name != "nt":
        return False
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    user32.EnumWindows.argtypes = [ctypes.c_void_p, wintypes.LPARAM]
    user32.EnumWindows.restype = wintypes.BOOL
    user32.GetWindowTextW.argtypes = [wintypes.HWND, ctypes.c_wchar_p, ctypes.c_int]
    user32.GetWindowTextW.restype = ctypes.c_int
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.SetForegroundWindow.argtypes = [wintypes.HWND]

    found: List[int] = []

    def callback(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if buf.value.startswith(title_prefix):
            found.append(hwnd)
            return False                # 找到一个就够了
        return True

    try:
        user32.EnumWindows(ctypes.cast(
            ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)(callback),
            ctypes.c_void_p), 0)
    except OSError:
        return False

    for hwnd in found:
        try:
            user32.ShowWindow(hwnd, _SW_RESTORE)
            user32.SetForegroundWindow(hwnd)
        except OSError:
            return False
        return True
    return False
