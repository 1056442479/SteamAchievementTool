"""Steamworks flat API 的 ctypes 绑定（读取与写入成就）。

设计要点
--------
* Steam 客户端**不自带** ``steam_api64.dll``，它随游戏分发。本工具从已安装游戏
  里借用一份（与 SAM 等工具做法一致），复制到 ``runtime/`` 后加载。
* flat API 的导出名带接口版本后缀（如 ``SteamAPI_SteamUserStats_v013``），
  且不同 SDK 版本后缀不同。这里直接解析 PE 导出表动态解析，保证跨版本可用。
* 通过 CWD 下的 ``steam_appid.txt`` 指定目标 appid；切换游戏需要
  ``SteamAPI_Shutdown`` → 改写 appid → 重新 Init。
* **不注册任何 CCallbackBase 回调**。原生回调需要构造带虚表的 C++ 对象，
  传裸函数指针会导致 RunCallbacks 访问非法内存而崩溃；改为轮询式等待
  stats 就绪（``GetNumAchievements`` 变为非 0），实测稳定。
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import time
from dataclasses import dataclass, field
from ctypes import wintypes
from typing import Callable, Dict, List, Optional, Sequence, Tuple

__all__ = [
    "Achievement",
    "SteamApiError",
    "SteamApi",
    "ProbeClient",
    "load_pe_exports",
    "validate_dll",
    "RESULT_MARK",
]

# worker 进程与父进程之间的结果标记
RESULT_MARK = "@@RESULT@@"


class SteamApiError(Exception):
    """Steam API 调用失败。"""


@dataclass
class Achievement:
    api_name: str
    display_name: str = ""
    description: str = ""
    hidden: bool = False
    unlocked: bool = False
    unlock_time: int = 0
    icon_handle: int = 0
    icon_path: str = ""
    icon_hash: str = ""          # schema 里的图标哈希，本地没图时用它去 CDN 下
    percent: Optional[float] = None   # 全球解锁率（%）；稀有成就的金光靠它判定
    # UI 状态
    selected: bool = False
    icon_png: Optional[bytes] = None

    @property
    def title(self) -> str:
        return self.display_name or self.api_name

    @property
    def unlock_time_text(self) -> str:
        if not self.unlocked or not self.unlock_time:
            return ""
        try:
            return time.strftime("%Y-%m-%d %H:%M", time.localtime(self.unlock_time))
        except (OSError, ValueError):
            return ""


# --------------------------------------------------------------------------
# PE 导出表解析
# --------------------------------------------------------------------------


def load_pe_exports(path: str) -> List[str]:
    """解析 PE 文件的导出函数名列表（纯 struct，不加载 DLL）。"""
    with open(path, "rb") as fh:
        data = fh.read()
    if data[:2] != b"MZ":
        raise SteamApiError(f"不是有效的 PE 文件：{path}")
    pe = struct.unpack_from("<I", data, 0x3C)[0]
    if data[pe : pe + 4] != b"PE\0\0":
        raise SteamApiError(f"PE 头损坏：{path}")
    nsec = struct.unpack_from("<H", data, pe + 6)[0]
    opt_size = struct.unpack_from("<H", data, pe + 20)[0]
    opt = pe + 24
    magic = struct.unpack_from("<H", data, opt)[0]
    dd_off = opt + (112 if magic == 0x20B else 96)
    export_rva = struct.unpack_from("<I", data, dd_off)[0]
    if not export_rva:
        return []

    sections = []
    sec_off = opt + opt_size
    for i in range(nsec):
        base = sec_off + i * 40
        vsize, vaddr, raw_size, raw_addr = struct.unpack_from("<IIII", data, base + 8)
        sections.append((vaddr, vsize, raw_addr, raw_size))

    def rva_to_off(rva: int) -> Optional[int]:
        for vaddr, vsize, raw_addr, raw_size in sections:
            if vaddr <= rva < vaddr + max(vsize, raw_size):
                return raw_addr + (rva - vaddr)
        return None

    exp = rva_to_off(export_rva)
    if exp is None:
        return []
    n_names = struct.unpack_from("<I", data, exp + 24)[0]
    names_rva = struct.unpack_from("<I", data, exp + 32)[0]
    names_off = rva_to_off(names_rva)
    if names_off is None:
        return []
    out: List[str] = []
    for i in range(n_names):
        name_rva = struct.unpack_from("<I", data, names_off + i * 4)[0]
        off = rva_to_off(name_rva)
        if off is None:
            continue
        end = data.index(b"\x00", off)
        out.append(data[off:end].decode("ascii", "replace"))
    return out


# --------------------------------------------------------------------------
# 主类
# --------------------------------------------------------------------------


class SteamApi:
    """一次只能针对一个 appid。切换游戏请调用 ``start`` 重新初始化。"""

    def __init__(self, work_dir: str, log: Optional[Callable[[str], None]] = None):
        self.work_dir = os.path.abspath(work_dir)
        self.log = log or (lambda msg: None)
        self._dll: Optional[ctypes.CDLL] = None
        self._exports: set = set()
        self._dll_path: str = os.path.join(self.work_dir, "steam_api64.dll")
        self._appid: Optional[int] = None
        self._running = False
        self._fn: Dict[str, object] = {}
        self._us = None
        self._utils = None
        self._user = None
        self._stats_ready = False
        self.dll_version: str = ""

    # -- 加载 --------------------------------------------------------------

    @property
    def loaded(self) -> bool:
        return self._dll is not None

    @property
    def running(self) -> bool:
        return self._running

    @property
    def appid(self) -> Optional[int]:
        return self._appid

    def stage_dll(self, source_path: str) -> str:
        """把外部 steam_api64.dll 复制到工作目录并返回目标路径。"""
        os.makedirs(self.work_dir, exist_ok=True)
        target = self._dll_path
        if os.path.abspath(source_path) != os.path.abspath(target):
            shutil.copy2(source_path, target)
        return target

    def load(self, source_path: Optional[str] = None, stage: bool = True) -> None:
        """加载 steam_api64.dll 并解析导出。

        stage=True 时先把 DLL 复制到工作目录（单进程使用）；
        stage=False 时直接从给定路径加载，不复制——子进程用这个模式，
        避免与已加载该 DLL 的父进程产生文件占用冲突。
        """
        if source_path and stage:
            self.stage_dll(source_path)
        elif source_path and not stage:
            self._dll_path = os.path.abspath(source_path)
        if not os.path.isfile(self._dll_path):
            raise SteamApiError(
                "找不到 steam_api64.dll。Steam 客户端本身不附带该文件，"
                "请从任意已安装游戏中指定一份（工具会自动搜索）。"
            )
        self.dll_version = _file_version(self._dll_path)
        try:
            self._exports = set(load_pe_exports(self._dll_path))
        except SteamApiError:
            self._exports = set()
        self._dll = ctypes.CDLL(self._dll_path)
        self._resolve()
        self.log(
            f"已加载 steam_api64.dll（版本 {self.dll_version or '未知'}，"
            f"{len(self._exports)} 个导出）"
        )

    def _resolve(self) -> None:
        assert self._dll is not None
        dll = self._dll

        def accessor(prefix: str) -> Optional[str]:
            pattern = re.compile("^" + re.escape(prefix) + r"_v\d+$")
            matches = sorted(n for n in self._exports if pattern.match(n))
            return matches[-1] if matches else None

        self._acc_stats = accessor("SteamAPI_SteamUserStats")
        self._acc_utils = accessor("SteamAPI_SteamUtils")
        self._acc_user = accessor("SteamAPI_SteamUser")
        self._acc_apps = accessor("SteamAPI_SteamApps")

        def bind(name: str, argtypes=None, restype=ctypes.c_int):
            if self._exports and name not in self._exports:
                return None
            try:
                fn = getattr(dll, name)
            except AttributeError:
                return None
            if argtypes is not None:
                fn.argtypes = argtypes
            fn.restype = restype
            self._fn[name] = fn
            return fn

        dll.SteamAPI_InitFlat.argtypes = [ctypes.c_char_p]
        dll.SteamAPI_InitFlat.restype = ctypes.c_int
        dll.SteamAPI_Shutdown.argtypes = []
        dll.SteamAPI_Shutdown.restype = None
        dll.SteamAPI_RunCallbacks.argtypes = []
        dll.SteamAPI_RunCallbacks.restype = None

        P = ctypes.c_void_p
        bind("SteamAPI_ISteamUserStats_GetNumAchievements", [P], ctypes.c_uint32)
        bind("SteamAPI_ISteamUserStats_GetAchievementName", [P, ctypes.c_uint32], ctypes.c_char_p)
        bind(
            "SteamAPI_ISteamUserStats_GetAchievementAndUnlockTime",
            [P, ctypes.c_char_p, ctypes.POINTER(ctypes.c_bool), ctypes.POINTER(ctypes.c_uint32)],
            ctypes.c_bool,
        )
        bind(
            "SteamAPI_ISteamUserStats_GetAchievementDisplayAttribute",
            [P, ctypes.c_char_p, ctypes.c_char_p],
            ctypes.c_char_p,
        )
        bind("SteamAPI_ISteamUserStats_GetAchievementIcon", [P, ctypes.c_char_p], ctypes.c_int)
        bind("SteamAPI_ISteamUserStats_SetAchievement", [P, ctypes.c_char_p], ctypes.c_bool)
        bind("SteamAPI_ISteamUserStats_ClearAchievement", [P, ctypes.c_char_p], ctypes.c_bool)
        bind("SteamAPI_ISteamUserStats_StoreStats", [P], ctypes.c_bool)
        bind("SteamAPI_ISteamUserStats_RequestCurrentStats", [P], ctypes.c_bool)
        bind(
            "SteamAPI_ISteamUtils_GetImageSize",
            [P, ctypes.c_int, ctypes.POINTER(ctypes.c_uint32), ctypes.POINTER(ctypes.c_uint32)],
            ctypes.c_bool,
        )
        bind(
            "SteamAPI_ISteamUtils_GetImageRGBA",
            [P, ctypes.c_int, ctypes.POINTER(ctypes.c_ubyte), ctypes.c_int],
            ctypes.c_bool,
        )
        bind("SteamAPI_ISteamUser_GetSteamID", [P], ctypes.c_uint64)
        bind(
            "SteamAPI_ISteamApps_BIsSubscribedApp",
            [P, ctypes.c_uint32],
            ctypes.c_bool,
        )
        bind("SteamAPI_ISteamApps_BIsVACBanned", [P], ctypes.c_bool)
        bind(
            "SteamAPI_ISteamApps_GetAppInstallDir",
            [P, ctypes.c_uint32, ctypes.c_char_p, ctypes.c_uint32],
            ctypes.c_uint32,
        )
        bind("SteamAPI_ISteamApps_GetCurrentGameLanguage", [P], ctypes.c_char_p)

    # -- 生命周期 ----------------------------------------------------------

    def start(self, appid: int, timeout: float = 8.0) -> None:
        """针对指定 appid 初始化 Steam API 并等待 stats 就绪。"""
        if self._dll is None:
            raise SteamApiError("steam_api64.dll 尚未加载")
        if self._running:
            self.stop()

        os.makedirs(self.work_dir, exist_ok=True)
        appid_file = os.path.join(self.work_dir, "steam_appid.txt")
        with open(appid_file, "w", encoding="ascii") as fh:
            fh.write(str(appid))

        previous_cwd = os.getcwd()
        try:
            os.chdir(self.work_dir)
            rc = self._dll.SteamAPI_InitFlat(None)
        finally:
            try:
                os.chdir(previous_cwd)
            except OSError:
                pass

        if rc != 0:
            raise SteamApiError(_init_error_text(rc))
        self._running = True
        self._appid = appid
        self._stats_ready = False

        # 取得各接口指针（必须显式声明 restype 为 c_void_p，否则指针会被截断）
        for attr, acc in (
            ("_us", self._acc_stats),
            ("_utils", self._acc_utils),
            ("_user", self._acc_user),
            ("_apps", self._acc_apps),
        ):
            if not acc:
                setattr(self, attr, None)
                continue
            fn = getattr(self._dll, acc)
            fn.argtypes = []
            fn.restype = ctypes.c_void_p
            try:
                setattr(self, attr, fn())
            except OSError:
                setattr(self, attr, None)

        request = self._fn.get("SteamAPI_ISteamUserStats_RequestCurrentStats")
        if request is not None and self._us:
            try:
                request(self._us)
            except OSError:
                pass

        self._wait_for_stats(timeout)

    def _wait_for_stats(self, timeout: float) -> None:
        get_num = self._fn.get("SteamAPI_ISteamUserStats_GetNumAchievements")
        if get_num is None or not self._us:
            return
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            self.pump(0.05)
            try:
                if get_num(self._us):
                    self._stats_ready = True
                    return
            except OSError:
                return
        # 超时不视为错误：有些游戏确实没有成就

    def pump(self, seconds: float = 0.0) -> None:
        """驱动 Steam 回调队列。seconds>0 时循环到时间耗尽。"""
        if self._dll is None or not self._running:
            return
        run = self._dll.SteamAPI_RunCallbacks
        if seconds <= 0:
            run()
            return
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            run()
            time.sleep(0.01)

    def stop(self) -> None:
        if self._dll is not None and self._running:
            try:
                self._dll.SteamAPI_Shutdown()
            except OSError:
                pass
        self._running = False
        self._appid = None
        self._stats_ready = False
        self._us = self._utils = self._user = self._apps = None

    @property
    def stats_ready(self) -> bool:
        return self._stats_ready

    @property
    def steamid64(self) -> str:
        fn = self._fn.get("SteamAPI_ISteamUser_GetSteamID")
        if fn is None or not self._user:
            return ""
        try:
            return str(fn(self._user))
        except OSError:
            return ""

    @property
    def game_language(self) -> str:
        fn = self._fn.get("SteamAPI_ISteamApps_GetCurrentGameLanguage")
        if fn is None or not self._apps:
            return ""
        try:
            raw = fn(self._apps)
            return raw.decode("ascii", "replace") if raw else ""
        except OSError:
            return ""

    @property
    def vac_banned_self(self) -> bool:
        """当前账号是否处于 VAC 封禁状态（仅反映封禁，不代表本工具的风险）。"""
        fn = self._fn.get("SteamAPI_ISteamApps_BIsVACBanned")
        if fn is None or not self._apps:
            return False
        try:
            return bool(fn(self._apps))
        except OSError:
            return False

    # -- 读取成就 ----------------------------------------------------------

    def read_achievements(self, with_icons: bool = True) -> List[Achievement]:
        """读取当前 appid 的全部成就及其解锁状态。"""
        if not self._running or not self._us:
            raise SteamApiError("Steam API 尚未初始化")
        get_num = self._fn.get("SteamAPI_ISteamUserStats_GetNumAchievements")
        get_name = self._fn.get("SteamAPI_ISteamUserStats_GetAchievementName")
        get_auth = self._fn.get("SteamAPI_ISteamUserStats_GetAchievementAndUnlockTime")
        get_disp = self._fn.get("SteamAPI_ISteamUserStats_GetAchievementDisplayAttribute")
        if not (get_num and get_name):
            raise SteamApiError("当前 steam_api64.dll 缺少读取成就所需的导出函数")

        total = get_num(self._us)
        if not total:
            return []

        result: List[Achievement] = []
        for index in range(total):
            raw = get_name(self._us, index)
            if not raw:
                continue
            api_name = raw.decode("utf-8", "replace")

            unlocked = False
            unlock_time = 0
            if get_auth:
                flag = ctypes.c_bool(False)
                stamp = ctypes.c_uint32(0)
                try:
                    get_auth(self._us, api_name.encode("utf-8"), ctypes.byref(flag), ctypes.byref(stamp))
                    unlocked = bool(flag.value)
                    unlock_time = int(stamp.value)
                except OSError:
                    pass

            item = Achievement(
                api_name=api_name,
                unlocked=unlocked,
                unlock_time=unlock_time,
            )
            if get_disp:
                item.display_name = _attr(get_disp, self._us, api_name, "name")
                item.description = _attr(get_disp, self._us, api_name, "desc")
                item.hidden = _attr(get_disp, self._us, api_name, "hidden") == "1"
            result.append(item)

        if with_icons:
            self._attach_icons(result)
        return result

    def _attach_icons(self, items: Sequence[Achievement]) -> None:
        get_icon = self._fn.get("SteamAPI_ISteamUserStats_GetAchievementIcon")
        if get_icon is None or not self._us:
            return
        for item in items:
            try:
                handle = get_icon(self._us, item.api_name.encode("utf-8"))
            except OSError:
                return
            if handle:
                item.icon_handle = int(handle)

    def icon_rgba(self, handle: int) -> Optional[Tuple[int, int, bytes]]:
        """把 GetAchievementIcon 返回的句柄取成 RGBA 像素。"""
        get_size = self._fn.get("SteamAPI_ISteamUtils_GetImageSize")
        get_rgba = self._fn.get("SteamAPI_ISteamUtils_GetImageRGBA")
        if not (get_size and get_rgba and self._utils and handle):
            return None
        width = ctypes.c_uint32(0)
        height = ctypes.c_uint32(0)
        try:
            if not get_size(self._utils, handle, ctypes.byref(width), ctypes.byref(height)):
                return None
            if not width.value or not height.value:
                return None
            size = width.value * height.value * 4
            buffer = (ctypes.c_ubyte * size)()
            if not get_rgba(self._utils, handle, buffer, size):
                return None
            return width.value, height.value, bytes(buffer)
        except OSError:
            return None

    # -- 写入成就 ----------------------------------------------------------

    def unlock(
        self,
        api_names: Sequence[str],
        progress: Optional[Callable[[int, int, str], None]] = None,
    ) -> Dict[str, object]:
        """解锁给定成就并提交。返回 {'ok':[...], 'failed':[...], 'stored':bool}。"""
        if not self._running or not self._us:
            raise SteamApiError("Steam API 尚未初始化")
        set_ach = self._fn.get("SteamAPI_ISteamUserStats_SetAchievement")
        store = self._fn.get("SteamAPI_ISteamUserStats_StoreStats")
        if set_ach is None:
            raise SteamApiError("当前 steam_api64.dll 不支持 SetAchievement")

        ok: List[str] = []
        failed: List[str] = []
        names = list(api_names)
        for index, name in enumerate(names, 1):
            try:
                if set_ach(self._us, name.encode("utf-8")):
                    ok.append(name)
                else:
                    failed.append(name)
            except OSError:
                failed.append(name)
            if progress:
                progress(index, len(names), name)
            if index % 25 == 0:
                self.pump(0.02)

        stored = False
        if store is not None and ok:
            try:
                stored = bool(store(self._us))
            except OSError:
                stored = False
            # 给客户端一点时间把写操作推到 Steam
            self.pump(0.6 if stored else 0.2)
        return {"ok": ok, "failed": failed, "stored": stored}

    def lock(self, api_names: Sequence[str]) -> Dict[str, object]:
        """撤销解锁（用于回滚/测试）。"""
        if not self._running or not self._us:
            raise SteamApiError("Steam API 尚未初始化")
        clear = self._fn.get("SteamAPI_ISteamUserStats_ClearAchievement")
        store = self._fn.get("SteamAPI_ISteamUserStats_StoreStats")
        if clear is None:
            raise SteamApiError("当前 steam_api64.dll 不支持 ClearAchievement")
        ok, failed = [], []
        for name in api_names:
            try:
                (ok if clear(self._us, name.encode("utf-8")) else failed).append(name)
            except OSError:
                failed.append(name)
        stored = False
        if store is not None and ok:
            try:
                stored = bool(store(self._us))
            except OSError:
                stored = False
            self.pump(0.6)
        return {"ok": ok, "failed": failed, "stored": stored}


# --------------------------------------------------------------------------
# 辅助
# --------------------------------------------------------------------------


def validate_dll(path: str) -> Tuple[bool, str]:
    """只做静态校验：文件存在、能解析导出、包含必需的关键导出。

    刻意 **不** 加载 DLL——加载会锁住文件，导致其它进程（包括 worker）无法使用。
    """
    if not path or not os.path.isfile(path):
        return False, "文件不存在"
    try:
        exports = set(load_pe_exports(path))
    except SteamApiError as exc:
        return False, str(exc)
    except OSError as exc:
        return False, f"读取失败：{exc}"
    if "SteamAPI_InitFlat" not in exports:
        return False, "缺少 SteamAPI_InitFlat（不是 steam_api64.dll？）"
    if not any(re.match(r"^SteamAPI_SteamUserStats_v\d+$", n) for n in exports):
        return False, "缺少 ISteamUserStats 接口导出"
    if "SteamAPI_ISteamUserStats_SetAchievement" not in exports:
        return False, "缺少 SetAchievement 导出"
    return True, f"{len(exports)} 个导出"


def achievements_from_payload(rows: Sequence[dict]) -> List[Achievement]:
    """把 worker 返回的 JSON 列表还原成 Achievement 对象。"""
    items: List[Achievement] = []
    for raw in rows or []:
        items.append(
            Achievement(
                api_name=str(raw.get("api_name", "")),
                display_name=str(raw.get("display_name", "")),
                description=str(raw.get("description", "")),
                hidden=bool(raw.get("hidden")),
                unlocked=bool(raw.get("unlocked")),
                unlock_time=int(raw.get("unlock_time") or 0),
                icon_handle=int(raw.get("icon_handle") or 0),
                icon_path=str(raw.get("icon_path") or ""),
                icon_hash=str(raw.get("icon_hash") or ""),
                percent=(float(raw["percent"]) if raw.get("percent") is not None else None),
            )
        )
    return items


class ProbeClient:
    """通过独立子进程读写成就。

    **为什么必须开子进程**
        steam_api 会把首次 ``SteamAPI_InitFlat`` 读到的 appid 锁死在进程内；
        之后改写 ``steam_appid.txt`` 并 ``Shutdown`` → 重新 Init 仍然返回第一个
        appid 的数据。因此每探测一个游戏都必须用全新进程。
    """

    def __init__(self, tool_root: str, runtime_dir: str, dll_path: str = "",
                 python: Optional[str] = None, worker_timeout: float = 240.0,
                 steam_root: str = "", language: str = "", icon_cache: str = ""):
        self.tool_root = os.path.abspath(tool_root)
        self.runtime_dir = os.path.abspath(runtime_dir)
        self.dll_path = ""
        # 缓存的 DLL 校验结果：available 不能只看「文件在不在」，
        # 还得确认它真的是 64 位的 steam_api64.dll（32 位/损坏的都得挡在前面）
        self._dll_ok = False
        self.dll_detail = ""
        self.python = python or sys.executable
        self.worker_script = os.path.join(self.tool_root, "sat", "probe_worker.py")
        self.worker_timeout = worker_timeout
        self.steam_root = steam_root
        self.language = language
        self.icon_cache = icon_cache or os.path.join(self.tool_root, "iconcache")
        os.makedirs(self.runtime_dir, exist_ok=True)
        if dll_path:
            self.set_dll(dll_path)

    # -- 状态 --------------------------------------------------------------

    @property
    def available(self) -> bool:
        return (bool(self.dll_path) and self._dll_ok
                and os.path.isfile(self.dll_path)
                and os.path.isfile(self.worker_script))

    def set_dll(self, path: str) -> None:
        """设定 DLL 并**立即校验**（解析 PE 导出表，确认是 64 位的 steam_api64）。

        以前这里只存个路径，``available`` 也只判断文件存在 —— 于是把 32 位 DLL、
        或者别的什么同名文件填进来，``available`` 照样是 True，直到真正写入时
        才在子进程里炸掉，报错还看不懂。现在校验结果跟着路径一起缓存。
        """
        self.dll_path = path or ""
        self._dll_ok = False
        self.dll_detail = "未设置 DLL" if not self.dll_path else ""
        if not self.dll_path:
            return
        try:
            ok, detail = validate_dll(self.dll_path)
        except Exception as exc:  # noqa: BLE001 校验本身出错就当不可用，不要把异常抛给界面
            ok, detail = False, f"校验失败：{type(exc).__name__} {exc}"
        self._dll_ok = bool(ok)
        self.dll_detail = str(detail)

    def configure(self, steam_root: str = "", language: str = "") -> None:
        if steam_root:
            self.steam_root = steam_root
        self.language = language

    @property
    def dll_version(self) -> str:
        return _file_version(self.dll_path) if self.dll_path else ""

    # -- 调用 --------------------------------------------------------------

    def run(
        self,
        appid: int,
        unlock: Optional[Sequence[str]] = None,
        lock: Optional[Sequence[str]] = None,
        wait: float = 8.0,
        with_icons: bool = True,
    ) -> Dict[str, object]:
        if not self.available:
            raise SteamApiError(
                "尚未就绪：需要可用的 steam_api64.dll 与 probe_worker.py。\n"
                "Steam 客户端本身不附带 steam_api64.dll，它随游戏分发——"
                "请确认至少安装了一款使用 Steamworks 的游戏，或手动指定一份。"
            )

        # 打包成单文件 exe 后 sys.executable 就是**这个 exe 自己**，直接拿它跑
        # probe_worker.py 会变成「再启动一遍主程序」（探针永远没结果）。所以冻结模式
        # 改成「让 exe 以 worker 身份再跑一次」，由 main.py 识别 --probe-worker 转发。
        if getattr(sys, "frozen", False):
            cmd = [self.python, "--probe-worker"]
        else:
            cmd = [
                self.python,
                self.worker_script,
            ]
        cmd += [
            "--appid", str(appid),
            "--dll", self.dll_path,
            "--runtime", self.runtime_dir,
            "--timeout", str(wait),
        ]
        if self.steam_root:
            cmd += ["--steam-root", self.steam_root]
        if self.language:
            cmd += ["--lang", self.language]
        if self.icon_cache:
            cmd += ["--icon-cache", self.icon_cache]
        if not with_icons:
            cmd.append("--no-icons")
        if unlock:
            cmd += ["--unlock", *unlock]
        if lock:
            cmd += ["--lock", *lock]

        creationflags = 0x08000000 if os.name == "nt" else 0  # CREATE_NO_WINDOW
        env = dict(os.environ)
        env["PYTHONIOENCODING"] = "utf-8"
        try:
            proc = subprocess.run(
                cmd,
                cwd=self.tool_root,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.worker_timeout,
                creationflags=creationflags,
                env=env,
            )
        except subprocess.TimeoutExpired as exc:
            raise SteamApiError(
                f"探测 appid={appid} 超时（超过 {self.worker_timeout:.0f} 秒）。"
            ) from exc

        payload = None
        for line in reversed((proc.stdout or "").splitlines()):
            if line.startswith(RESULT_MARK):
                try:
                    payload = json.loads(line[len(RESULT_MARK):])
                except ValueError:
                    payload = None
                break

        if payload is None:
            detail = (proc.stderr or "").strip().splitlines()
            tail = " / ".join(detail[-3:]) if detail else (proc.stdout or "").strip()[-200:]
            raise SteamApiError(
                f"探测 appid={appid} 失败：worker 未返回结果（退出码 {proc.returncode}）。\n{tail}"
            )
        if not payload.get("ok"):
            raise SteamApiError(payload.get("error") or f"worker 报告失败（appid={appid}）")
        return payload

    def probe(self, appid: int, wait: float = 8.0) -> Dict[str, object]:
        payload = self.run(appid, wait=wait)
        return {
            "achievements": achievements_from_payload(payload.get("achievements", [])),
            "stats_ready": bool(payload.get("stats_ready")),
            "steamid": payload.get("steamid", ""),
            "language": payload.get("language", ""),
            "schema_used": bool(payload.get("schema_used")),
            "vac_banned": bool(payload.get("vac_banned")),
        }

    def unlock(self, appid: int, names: Sequence[str], wait: float = 8.0) -> Dict[str, object]:
        payload = self.run(appid, unlock=list(names), wait=wait)
        return {
            "achievements": achievements_from_payload(payload.get("achievements", [])),
            "unlock": payload.get("unlock") or {"ok": [], "failed": list(names), "stored": False},
            "steamid": payload.get("steamid", ""),
        }

    def lock(self, appid: int, names: Sequence[str], wait: float = 8.0) -> Dict[str, object]:
        """回退（撤销解锁）指定成就。"""
        payload = self.run(appid, lock=list(names), wait=wait)
        return {
            "achievements": achievements_from_payload(payload.get("achievements", [])),
            "unlock": payload.get("unlock") or {"ok": [], "failed": list(names), "stored": False},
            "steamid": payload.get("steamid", ""),
        }


def _attr(fn, us, api_name: str, key: str) -> str:
    try:
        raw = fn(us, api_name.encode("utf-8"), key.encode("ascii"))
    except OSError:
        return ""
    if not raw:
        return ""
    return raw.decode("utf-8", "replace")


def _init_error_text(code: int) -> str:
    mapping = {
        1: "SteamAPI_Init 失败：Steam 客户端未运行，或当前进程无法连接 Steam。",
        2: "SteamAPI_Init 失败：找不到 Steam 客户端（Steam 可能未启动）。",
        3: "SteamAPI_Init 失败：Steam 客户端上下文无效，请重启 Steam 后重试。",
    }
    return mapping.get(code, f"SteamAPI_Init 失败，返回码 {code}。")


def _file_version(path: str) -> str:
    try:
        size = ctypes.WinDLL("version").GetFileVersionInfoSizeW(path, None)
        if not size:
            return ""
        buf = ctypes.create_string_buffer(size)
        if not ctypes.WinDLL("version").GetFileVersionInfoW(path, 0, size, buf):
            return ""
        value = ctypes.c_void_p()
        length = wintypes.UINT()
        if not ctypes.WinDLL("version").VerQueryValueW(
            buf, "\\", ctypes.byref(value), ctypes.byref(length)
        ):
            return ""

        class VS_FIXEDFILEINFO(ctypes.Structure):
            _fields_ = [
                ("dwSignature", wintypes.DWORD),
                ("dwStrucVersion", wintypes.DWORD),
                ("dwFileVersionMS", wintypes.DWORD),
                ("dwFileVersionLS", wintypes.DWORD),
                ("dwProductVersionMS", wintypes.DWORD),
                ("dwProductVersionLS", wintypes.DWORD),
                ("dwFileFlagsMask", wintypes.DWORD),
                ("dwFileFlags", wintypes.DWORD),
                ("dwFileOS", wintypes.DWORD),
                ("dwFileType", wintypes.DWORD),
                ("dwFileSubtype", wintypes.DWORD),
                ("dwFileDateMS", wintypes.DWORD),
                ("dwFileDateLS", wintypes.DWORD),
            ]

        info = ctypes.cast(value, ctypes.POINTER(VS_FIXEDFILEINFO)).contents
        ms, ls = info.dwFileVersionMS, info.dwFileVersionLS
        return f"{ms >> 16}.{ms & 0xFFFF}.{ls >> 16}.{ls & 0xFFFF}"
    except Exception:
        return ""
