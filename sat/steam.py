"""Steam 客户端与游戏库的本地探测。

不依赖任何第三方库，也不访问网络：全部信息来自 Steam 安装目录下的
配置文件、appmanifest、图标缓存与 HTTP 缓存。
"""

from __future__ import annotations

import ctypes
import hashlib
import os
import re
import struct
from ctypes import wintypes
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Tuple

from . import vdf

__all__ = [
    "SteamGame",
    "SteamAccount",
    "is_steam_running",
    "steam_client_pid",
    "HttpCache",
    "find_steam_root",
    "library_folders",
    "installed_games",
    "iter_installed_games",
    "current_account",
    "owned_appids",
    "game_assets",
    "detect_appid_from_path",
    "find_steam_api_dll",
    "steam_ui_language",
    "app_name_from_registry",
    "NON_GAME_APPIDS",
]

# 已知的“非游戏” appid（运行库 / Proton / SteamLinuxRuntime 等），列表中默认折叠
NON_GAME_APPIDS = {
    228980,   # Steamworks Common Redistributables
    1070560,  # Steam Linux Runtime
    1391110,  # Steam Linux Runtime - Soldier
    2180100,  # Steam Linux Runtime - Solder
    1493710,  # Proton Experimental
    2348590,  # Proton Hotfix
    961940,   # SteamVR? 保留在列表里也行，这里只列确定非游戏的
    250820,   # SteamVR
    3658110,  # SteamOS 相关
}


# --------------------------------------------------------------------------
# 数据结构
# --------------------------------------------------------------------------


_STEAMID64_BASE = 76561197960265728      # 个人账号的 SteamID64 基准值


@dataclass
class SteamAccount:
    steamid64: str = ""
    account_name: str = ""
    persona_name: str = ""
    auto_login: bool = False
    # 当前是不是**真的**登录着。loginusers.vdf 只是历史记录，不能当登录状态用。
    signed_in: bool = False
    offline_reason: str = ""      # 没登录的原因，直接给界面显示
    last_login: int = 0           # loginusers.vdf 里的 Timestamp（只在挑「最近用过」时用）

    @property
    def account_id(self) -> str:
        """64 位 SteamID 转 32 位账号 ID（userdata 目录名）。"""
        try:
            return str(int(self.steamid64) - _STEAMID64_BASE)
        except (TypeError, ValueError):
            return ""

    @property
    def display(self) -> str:
        if not self.signed_in:
            return "未登录" + (f"（{self.offline_reason}）" if self.offline_reason else "")
        name = self.persona_name or self.account_name or self.steamid64 or "未知账号"
        return f"{name}（{self.account_name}）" if self.persona_name and self.account_name else name


@dataclass
class SteamGame:
    appid: int
    name: str
    installdir: str = ""
    library: str = ""
    install_path: str = ""
    size_on_disk: int = 0
    state_flags: int = 0
    last_updated: int = 0
    source: str = "manifest"          # manifest | manual | userdata
    localized_name: str = ""          # 商店/客户端显示名（中文等）
    playtime_minutes: int = 0         # 该账号的游玩时长（来自 localconfig.vdf）
    last_played: int = 0              # 最后游玩时间（unix 秒）
    assets: Dict[str, str] = field(default_factory=dict)
    # 运行时填充
    achievements: List[object] = field(default_factory=list)
    risk: object = None
    probed: bool = False
    probe_error: str = ""

    @property
    def display_name(self) -> str:
        """界面上显示的名字：优先本地化名，没有就退回清单里的英文名。"""
        return self.localized_name or self.name

    @property
    def is_tool(self) -> bool:
        return self.appid in NON_GAME_APPIDS

    @property
    def size_text(self) -> str:
        n = float(self.size_on_disk or 0)
        for unit in ("B", "KB", "MB", "GB", "TB"):
            if n < 1024 or unit == "TB":
                return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
            n /= 1024
        return f"{n:.1f} TB"

    @property
    def acquired(self) -> int:
        return sum(1 for a in self.achievements if getattr(a, "unlocked", False))

    @property
    def total(self) -> int:
        return len(self.achievements)

    @property
    def perfect(self) -> bool:
        return self.total > 0 and self.acquired >= self.total

    @property
    def completion(self) -> float:
        return (self.acquired / self.total) if self.total else 0.0


# --------------------------------------------------------------------------
# 定位 Steam
# --------------------------------------------------------------------------

_COMMON_ROOTS = (
    r"C:\Program Files (x86)\Steam",
    r"C:\Program Files\Steam",
    r"D:\Steam",
    r"D:\SteamLibrary",
    r"E:\Steam",
    r"E:\SteamLibrary",
    r"F:\Steam",
    r"F:\SteamLibrary",
    r"G:\Steam",
    r"G:\SteamLibrary",
)


def _looks_like_steam(path: str) -> bool:
    if not path or not os.path.isdir(path):
        return False
    return os.path.isfile(os.path.join(path, "steam.exe")) or os.path.isdir(
        os.path.join(path, "steamapps")
    )


def _registry_steam_paths() -> List[str]:
    paths: List[str] = []
    try:
        import winreg  # type: ignore
    except ImportError:
        return paths

    probes = (
        (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
    )
    for hive, key, value in probes:
        try:
            with winreg.OpenKey(hive, key) as handle:
                raw, _ = winreg.QueryValueEx(handle, value)
                if raw:
                    paths.append(str(raw))
        except OSError:
            continue
    return paths


def _running_steam_path() -> Optional[str]:
    """通过 Toolhelp 快照找到正在运行的 steam.exe 所在目录。"""
    try:
        import ctypes
        from ctypes import wintypes

        TH32CS_SNAPPROCESS = 0x00000002
        MAX_PATH = 260
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

        class PROCESSENTRY32(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", ctypes.c_char * MAX_PATH),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        if snap == -1:
            return None
        try:
            entry = PROCESSENTRY32()
            entry.dwSize = ctypes.sizeof(PROCESSENTRY32)
            ok = k32.Process32First(snap, ctypes.byref(entry))
            while ok:
                if entry.szExeFile.decode("mbcs", "replace").lower() == "steam.exe":
                    handle = k32.OpenProcess(
                        PROCESS_QUERY_LIMITED_INFORMATION, False, entry.th32ProcessID
                    )
                    if handle:
                        try:
                            buf = ctypes.create_unicode_buffer(MAX_PATH * 2)
                            size = wintypes.DWORD(len(buf))
                            if k32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
                                return os.path.dirname(buf.value)
                        finally:
                            k32.CloseHandle(handle)
                ok = k32.Process32Next(snap, ctypes.byref(entry))
        finally:
            k32.CloseHandle(snap)
    except Exception:
        return None
    return None


def find_steam_root(explicit: Optional[str] = None) -> Optional[str]:
    """定位 Steam 安装根目录，找不到返回 None。"""
    candidates: List[str] = []
    if explicit:
        candidates.append(explicit)
    candidates.extend(_registry_steam_paths())
    env = os.environ.get("STEAM_PATH")
    if env:
        candidates.append(env)
    running = _running_steam_path()
    if running:
        candidates.append(running)
    candidates.extend(_COMMON_ROOTS)

    for raw in candidates:
        path = os.path.normpath(raw.replace("/", "\\").strip())
        if _looks_like_steam(path):
            return path
    return None


# --------------------------------------------------------------------------
# 游戏库
# --------------------------------------------------------------------------


def library_folders(steam_root: str) -> List[str]:
    """返回所有 Steam 库根目录（含 Steam 自身），已去重并保持顺序。"""
    libs: List[str] = []
    seen = set()

    def add(path: str) -> None:
        if not path:
            return
        norm = os.path.normpath(path.replace("/", "\\"))
        key = norm.lower()
        if key not in seen:
            seen.add(key)
            libs.append(norm)

    add(steam_root)

    for vdf_path in (
        os.path.join(steam_root, "steamapps", "libraryfolders.vdf"),
        os.path.join(steam_root, "config", "libraryfolders.vdf"),
        os.path.join(steam_root, "libraryfolders.vdf"),
    ):
        data = vdf.load_text(vdf_path)
        if not data:
            continue
        node = data.get("libraryfolders") or data.get("LibraryFolders") or data
        if not isinstance(node, dict):
            continue
        for key, value in node.items():
            if isinstance(value, dict):
                add(value.get("path", ""))
            elif isinstance(value, str) and re.match(r"^[A-Za-z]:[\\/]", value):
                # 旧版格式："1" "D:\\SteamLibrary"
                add(value)
    # 只保留真实存在且带 steamapps 的库
    return [p for p in libs if os.path.isdir(os.path.join(p, "steamapps"))]


def _parse_acf(path: str) -> Dict[str, str]:
    data = vdf.load_text(path)
    node = data.get("AppState") or data.get("appstate") or {}
    if not isinstance(node, dict):
        return {}
    out: Dict[str, str] = {}
    for key in ("appid", "name", "installdir", "SizeOnDisk", "StateFlags", "LastUpdated", "LastPlayed"):
        if key in node:
            out[key] = str(node[key])
    # UserConfig 里可能有语言等，这里不需要
    return out


def iter_installed_games(libraries: Iterable[str], include_tools: bool = True):
    """流式枚举已安装游戏（生成器）。

    和 ``installed_games`` 内容一致，但**边扫边吐**，便于界面扫到一个渲染一个，
    游戏很多时不用干等。
    """
    seen = set()
    for lib in libraries:
        steamapps = os.path.join(lib, "steamapps")
        if not os.path.isdir(steamapps):
            continue
        try:
            entries = os.listdir(steamapps)
        except OSError:
            continue
        for entry in entries:
            if not (entry.startswith("appmanifest_") and entry.endswith(".acf")):
                continue
            full = os.path.join(steamapps, entry)
            info = _parse_acf(full)
            try:
                appid = int(info.get("appid") or entry[len("appmanifest_"):-4])
            except ValueError:
                continue
            if appid in seen:
                continue
            seen.add(appid)
            if not include_tools and appid in NON_GAME_APPIDS:
                continue
            installdir = info.get("installdir", "")
            yield SteamGame(
                appid=appid,
                name=info.get("name") or f"App {appid}",
                installdir=installdir,
                library=lib,
                install_path=os.path.join(steamapps, "common", installdir) if installdir else "",
                size_on_disk=_safe_int(info.get("SizeOnDisk")),
                state_flags=_safe_int(info.get("StateFlags")),
                last_updated=_safe_int(info.get("LastUpdated")),
                source="manifest",
            )


def installed_games(libraries: Iterable[str], include_tools: bool = True) -> List[SteamGame]:
    """扫描所有库的 appmanifest_*.acf，返回已安装游戏列表。"""
    games = list(iter_installed_games(libraries, include_tools))
    games.sort(key=lambda g: g.name.lower())
    return games


def _safe_int(value) -> int:
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return 0


# --------------------------------------------------------------------------
# 账号
# --------------------------------------------------------------------------


def steam_ui_language() -> str:
    """读取 Steam 客户端界面语言（只读注册表，不修改任何设置）。"""
    try:
        import winreg  # type: ignore

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam") as key:
            value, _kind = winreg.QueryValueEx(key, "Language")
            return str(value or "").strip()
    except Exception:
        return ""


def app_name_from_registry(appid: int) -> str:
    """从注册表读取 Steam 记录的游戏名（只读）。

    Steam 会为接触过的每个 app 在 HKCU\\Software\\Valve\\Steam\\Apps\\<appid>
    下写一个 Name，因此即使游戏不在任何库里也能拿到名字。
    """
    try:
        import winreg  # type: ignore

        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, rf"Software\Valve\Steam\Apps\{appid}"
        ) as key:
            value, _kind = winreg.QueryValueEx(key, "Name")
            return str(value or "").strip()
    except Exception:
        return ""


def login_users(steam_root: str) -> Dict[str, SteamAccount]:
    """``loginusers.vdf`` 里**登录过**的账号：``{steamid64: SteamAccount}``。

    ⚠️ 这是「这台机器上登录过哪些账号」的**历史记录**，不是当前登录状态：
    Steam 没开、或者开着停在登录界面，这个文件照样有内容。
    """
    data = vdf.load_text(os.path.join(steam_root, "config", "loginusers.vdf"))
    users = data.get("users") or {}
    if not isinstance(users, dict):
        return {}
    out: Dict[str, SteamAccount] = {}
    for steamid, info in users.items():
        if not isinstance(info, dict):
            continue
        out[str(steamid)] = SteamAccount(
            steamid64=str(steamid),
            account_name=str(info.get("AccountName", "")),
            persona_name=str(info.get("PersonaName", "")),
            auto_login=str(info.get("AutoLogin", "0")) == "1",
            last_login=_safe_int(info.get("Timestamp")),
        )
    return out


def active_user_id() -> int:
    """**当前登录**的账号 ID（32 位）；没人登录就是 0。

    Steam 客户端自己把这个值维护在
    ``HKCU\\Software\\Valve\\Steam\\ActiveProcess\\ActiveUser``：
    登录后写入账号 ID，退到登录界面时归 0。
    这是判断「现在到底有没有人登录」最可靠的本地信号 ——
    ``loginusers.vdf`` 和 ``AutoLoginUser`` 都只是「上次是谁」，不能用。
    """
    if os.name != "nt":
        return 0
    try:
        import winreg                                            # noqa: PLC0415 Windows 专用
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Valve\Steam\ActiveProcess") as key:
            value, _kind = winreg.QueryValueEx(key, "ActiveUser")
            return int(value) or 0
    except (OSError, ValueError, TypeError):
        return 0


def current_account(steam_root: str) -> SteamAccount:
    """当前账号。

    优先返回 **Steam 此刻真正登录着的**那个账号；没人登录时**照样返回最近用过的
    那个**（不带 ``signed_in``），因为存档 / 游玩时长这些数据路径还需要它的
    ``account_id`` 才能找到 ``userdata/<id>/``。

    ⚠ 用户报过的 bug：以前这里只看 ``loginusers.vdf``，于是**不管 Steam 有没有
    登录，界面永远显示上一次用的账号名**。现在以 ``ActiveUser`` 为准：

    * Steam 没在跑            → 未登录（Steam 未运行）
    * 在跑但 ActiveUser 为 0   → 未登录（未选择账号）
    * 否则                    → 用它去 loginusers.vdf 里取名字，标成已登录
    """
    users = login_users(steam_root)

    def most_recent() -> SteamAccount:
        """最近用过的那个（auto_login 优先，再比时间戳）—— 老实现的口径。"""
        if not users:
            return SteamAccount()
        return max(users.values(),
                   key=lambda a: (1 if a.auto_login else 0, a.last_login))

    if not is_steam_running():
        account = most_recent()
        account.signed_in = False
        account.offline_reason = "Steam 未运行"
        return account

    uid = active_user_id()
    if uid <= 0:
        account = most_recent()
        account.signed_in = False
        account.offline_reason = "未选择账号"
        return account

    steamid64 = str(uid + _STEAMID64_BASE)
    account = users.get(steamid64) or SteamAccount(steamid64=steamid64)
    account.signed_in = True
    account.offline_reason = ""
    return account


def playtime_by_appid(steam_root: str, account_id: str) -> Dict[int, Tuple[int, int]]:
    """从 ``localconfig.vdf`` 读出 {appid: (游玩分钟数, 最后游玩时间)}。

    ``appmanifest_*.acf`` 里只有安装信息，游玩时长只存在于这个文件里::

        UserLocalConfigStore / Software / Valve / Steam / apps / <appid>
            "Playtime"   "1234"       单位：分钟
            "LastPlayed" "1759252847" unix 秒

    读不到就返回空表（界面只是排序会退化，不影响别的功能）。
    """
    out: Dict[int, Tuple[int, int]] = {}
    if not steam_root or not account_id:
        return out
    path = os.path.join(steam_root, "userdata", str(account_id), "config", "localconfig.vdf")
    if not os.path.isfile(path):
        return out
    try:
        data = vdf.load_text(path)
    except Exception:  # noqa: BLE001 本地文件千奇百怪，读不动就当没有
        return out

    node = data
    for key in ("UserLocalConfigStore", "Software", "Valve", "Steam", "apps"):
        if not isinstance(node, dict):
            return out
        nxt = node.get(key)
        if nxt is None:                      # 有些版本大小写不同
            nxt = next((v for k, v in node.items()
                        if isinstance(k, str) and k.lower() == key.lower()), None)
        node = nxt
    if not isinstance(node, dict):
        return out

    for appid_text, info in node.items():
        if not isinstance(info, dict):
            continue
        try:
            appid = int(appid_text)
        except (TypeError, ValueError):
            continue
        playtime = _safe_int(info.get("Playtime"))
        last = _safe_int(info.get("LastPlayed"))
        if playtime or last:
            out[appid] = (playtime, last)
    return out


def apply_playtime(games: Iterable[SteamGame], table: Dict[int, Tuple[int, int]]) -> int:
    """把游玩时长填进游戏对象，返回命中数量。"""
    hits = 0
    for game in games:
        info = table.get(game.appid)
        if not info:
            continue
        game.playtime_minutes, game.last_played = info
        hits += 1
    return hits


def _pid_alive(pid: int) -> bool:
    """这个 PID 现在还活着吗。"""
    if pid <= 0 or os.name != "nt":
        return False
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    k32.OpenProcess.restype = wintypes.HANDLE
    k32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    handle = k32.OpenProcess(0x1000, False, int(pid))       # QUERY_LIMITED_INFORMATION
    if not handle:
        return False
    try:
        code = wintypes.DWORD()
        if not k32.GetExitCodeProcess(handle, ctypes.byref(code)):
            return False
        return code.value == 259                             # STILL_ACTIVE
    finally:
        k32.CloseHandle(handle)


def _process_running(name: str) -> bool:
    """按进程名找（兜底用：注册表读不到时看看 steam.exe 在不在）。"""
    if os.name != "nt":
        return False
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)

    class PROCESSENTRY32W(ctypes.Structure):
        _fields_ = [("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD),
                    ("th32ProcessID", wintypes.DWORD),
                    ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
                    ("th32ModuleID", wintypes.DWORD), ("cntThreads", wintypes.DWORD),
                    ("th32ParentProcessID", wintypes.DWORD),
                    ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD),
                    ("szExeFile", ctypes.c_wchar * 260)]

    k32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
    k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
    k32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
    k32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]

    snapshot = k32.CreateToolhelp32Snapshot(0x00000002, 0)    # TH32CS_SNAPPROCESS
    if snapshot == wintypes.HANDLE(-1).value or not snapshot:
        return False
    try:
        entry = PROCESSENTRY32W()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
        if not k32.Process32FirstW(snapshot, ctypes.byref(entry)):
            return False
        target = name.lower()
        while True:
            if entry.szExeFile.lower() == target:
                return True
            if not k32.Process32NextW(snapshot, ctypes.byref(entry)):
                return False
    finally:
        k32.CloseHandle(snapshot)


def steam_client_pid() -> int:
    """Steam 客户端进程 PID；没在跑就是 0。"""
    if os.name != "nt":
        return 0
    try:
        import winreg                                            # noqa: PLC0415 Windows 专用
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Valve\Steam\ActiveProcess") as key:
            value, _kind = winreg.QueryValueEx(key, "pid")
            return int(value)
    except (OSError, ValueError):
        return 0


def is_steam_running() -> bool:
    """Steam 客户端在不在跑（注册表里的 PID 优先，进程名兜底）。"""
    pid = steam_client_pid()
    if pid > 0 and _pid_alive(pid):
        return True
    return _process_running("steam.exe")


def cloud_status(steam_root: str, appid: int, game_name: str = "",
                 installdir: str = "", account_id: str = "") -> Tuple[bool, str]:
    """这个游戏支持 / 启用了 Steam 云存档吗？返回 ``(是否支持, 说明文字)``。

    两个来源：
    1. **账号的云存档目录** ``userdata/<账号ID>/<appid>/remote`` —— 存在就说明
       云存档确实在用（能看到文件数和占用），最直观；
    2. **appinfo.vdf 里的 ``ufs`` 配置** —— Steam 的云存档声明，没同步过的游戏也能判断。
    """
    remote = os.path.join(steam_root, "userdata", str(account_id), str(appid), "remote")
    if account_id and os.path.isdir(remote):
        return True, "支持 Steam 云存档（已同步）"
    try:
        from . import appinfo as _appinfo
        flag = _appinfo.ufs_for_appids(steam_root, [appid]).get(appid)
    except Exception:  # noqa: BLE001
        flag = None
    if flag:
        return True, "支持 Steam 云存档"
    return False, "不支持 Steam 云存档"


def owned_appids(steam_root: str, account: SteamAccount) -> List[int]:
    """从 userdata/<accountid>/ 推断该账号接触过的 appid（含未安装）。"""
    account_id = account.account_id
    if not account_id:
        return []
    base = os.path.join(steam_root, "userdata", account_id)
    if not os.path.isdir(base):
        return []
    out: List[int] = []
    try:
        for name in os.listdir(base):
            if name.isdigit():
                out.append(int(name))
    except OSError:
        pass
    return sorted(out)


# --------------------------------------------------------------------------
# 图标资源（Steam 本地 librarycache）
# --------------------------------------------------------------------------

_HASHED_ICON = re.compile(r"^[0-9a-f]{40}\.jpg$", re.I)
_CAPSULE_ORDER = (
    "library_600x900",
    "library_600x900_2x",
    "header",
    "library_header",
    "library_hero",
    "logo",
)


def game_assets(steam_root: str, appid: int) -> Dict[str, str]:
    """返回该游戏的本地图片资源。

    icon_small : 列表用的小图标（32x32 的缓存 jpg 优先）
    icon_large : 详情页用的胶囊/头图
    """
    folder = os.path.join(steam_root, "appcache", "librarycache", str(appid))
    assets: Dict[str, str] = {}
    if not os.path.isdir(folder):
        return assets
    try:
        files = os.listdir(folder)
    except OSError:
        return assets
    files = [f for f in files if os.path.getsize(os.path.join(folder, f)) > 64]

    def pick(names: Iterable[str], prefer_suffixes=("_schinese", "_english", "")) -> Optional[str]:
        for want in names:
            for suffix in prefer_suffixes:
                stem, ext = os.path.splitext(want)
                cand = f"{stem}{suffix}{ext}"
                if cand in files:
                    return os.path.join(folder, cand)
            # 任意语言变体
            for f in files:
                if f.startswith(os.path.splitext(want)[0]) and f.lower().endswith(
                    os.path.splitext(want)[1].lower()
                ):
                    return os.path.join(folder, f)
        return None

    small = None
    hashed = sorted(f for f in files if _HASHED_ICON.match(f))
    if hashed:
        small = os.path.join(folder, hashed[0])
    if not small:
        small = pick(["logo.png"])
    if not small:
        small = pick(["library_600x900.jpg", "header.jpg", "library_hero.jpg"])

    large = pick([f"{n}.jpg" for n in _CAPSULE_ORDER])
    if not large:
        large = pick(["logo.png"])
    if not large:
        large = small

    if small:
        assets["icon_small"] = small
    if large:
        assets["icon_large"] = large
    return assets


# --------------------------------------------------------------------------
# 手动添加：从路径反查 appid
# --------------------------------------------------------------------------


def detect_appid_from_path(path: str, games: Iterable[SteamGame],
                           deep: bool = False) -> Optional[int]:
    """用户给出 exe / 游戏目录（也可以是游戏内的深层子目录）时推断 appid。

    顺序：任一祖先目录里的 steam_appid.txt → install_path 精确匹配
        → 祖先目录名匹配 installdir → install_path 是目标的祖先。
    deep=True 时会再往下扫描子目录找 steam_appid.txt（用于绿色版/非 Steam 库安装）。
    """
    if not path:
        return None
    target = path
    if os.path.isfile(target):
        target = os.path.dirname(target)
    if not os.path.isdir(target):
        return None

    normalized = os.path.normpath(target)
    ancestors: List[str] = []
    current = normalized
    while True:
        ancestors.append(current)
        parent = os.path.dirname(current)
        if parent == current:
            break
        current = parent

    # 1) steam_appid.txt：最权威，从最近的祖先开始找
    for base in ancestors:
        appid = _appid_from_txt(os.path.join(base, "steam_appid.txt"))
        if appid:
            return appid

    games = list(games)

    # 2) 恰好等于某个游戏的安装目录
    wanted = os.path.normcase(normalized)
    for game in games:
        if game.install_path and os.path.normcase(os.path.normpath(game.install_path)) == wanted:
            return game.appid

    # 3) 某一级祖先目录名 == installdir（覆盖用户选了深层子目录的情况）
    names = {os.path.basename(a).lower() for a in ancestors}
    for game in games:
        if game.installdir and game.installdir.lower() in names:
            return game.appid

    # 4) 某个游戏的安装目录是目标的祖先
    for game in games:
        if not game.install_path:
            continue
        root = os.path.normcase(os.path.normpath(game.install_path))
        if wanted.startswith(root + os.sep):
            return game.appid

    # 5) 深度扫描：往下找 steam_appid.txt / 匹配 installdir 的子目录名
    if deep:
        return _deep_detect(normalized, games)
    return None


def _appid_from_txt(candidate: str) -> Optional[int]:
    if not os.path.isfile(candidate):
        return None
    try:
        with open(candidate, "r", encoding="ascii", errors="ignore") as fh:
            for line in fh:
                line = line.strip()
                if line.isdigit():
                    return int(line)
    except OSError:
        return None
    return None


def _deep_detect(root: str, games: List[SteamGame], max_depth: int = 5,
                 budget: int = 4000) -> Optional[int]:
    """有预算地向下扫描，找 steam_appid.txt 或与 installdir 同名的子目录。"""
    by_install = {g.installdir.lower(): g.appid for g in games if g.installdir}
    base_depth = root.rstrip("\\").count("\\")
    queue = [root]
    steps = 0
    found_dir_match: Optional[int] = None

    while queue and steps < budget:
        current = queue.pop(0)
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue

        appid = _appid_from_txt(os.path.join(current, "steam_appid.txt"))
        if appid:
            return appid

        for entry in entries:
            steps += 1
            if steps >= budget:
                break
            name = entry.name.lower()
            if not entry.is_dir():
                continue
            if name == "steam_appid.txt":
                continue
            if found_dir_match is None and name in by_install:
                found_dir_match = by_install[name]
            if current.count("\\") - base_depth >= max_depth:
                continue
            if name in _SKIP_DIRS:
                continue
            queue.append(entry.path)

    return found_dir_match


# --------------------------------------------------------------------------
# steam_api64.dll
# --------------------------------------------------------------------------

_SKIP_DIRS = {
    "steamapps", "$recycle.bin", "system volume information", "__pycache__",
    "windows", "program files", "program files (x86)", "appdata",
}


def find_steam_api_dll(libraries: Iterable[str], extra_dirs: Iterable[str] = ()) -> List[str]:
    """在游戏目录里搜集 steam_api64.dll，按文件版本从新到旧排序。

    Steam 客户端本身不附带 steam_api64.dll，它随游戏分发，因此我们从已安装
    游戏里借用一份——这与 SAM 等工具的做法一致。
    """
    found: List[str] = []
    seen = set()

    def add(p: str) -> None:
        if p and p.lower() not in seen and os.path.isfile(p):
            seen.add(p.lower())
            found.append(p)

    for extra in extra_dirs:
        if os.path.isdir(extra):
            for root, _dirs, files in os.walk(extra):
                for name in files:
                    if name.lower() == "steam_api64.dll":
                        add(os.path.join(root, name))

    for lib in libraries:
        common = os.path.join(lib, "steamapps", "common")
        if not os.path.isdir(common):
            continue
        try:
            titles = os.listdir(common)
        except OSError:
            continue
        for title in titles:
            title_dir = os.path.join(common, title)
            if not os.path.isdir(title_dir):
                continue
            base_depth = title_dir.rstrip("\\").count("\\")
            for root, dirs, files in os.walk(title_dir):
                if root.count("\\") - base_depth > 5:
                    dirs[:] = []
                    continue
                dirs[:] = [d for d in dirs if d.lower() not in _SKIP_DIRS]
                for name in files:
                    if name.lower() == "steam_api64.dll":
                        add(os.path.join(root, name))
            # 只要凑够几个候选就停：到处找一个够用就行，库特别大时别把首次启动拖慢
            if len(found) >= 5:
                found.sort(key=_dll_version_key, reverse=True)
                return found
    found.sort(key=_dll_version_key, reverse=True)
    return found


def _dll_version_key(path: str) -> Tuple:
    version = _file_version_tuple(path)
    size = 0
    try:
        size = os.path.getsize(path)
    except OSError:
        pass
    return (version, size)


def _file_version_tuple(path: str) -> Tuple[int, ...]:
    """不加载 DLL，直接读取 PE 资源里的 FileVersion 数字段。"""
    try:
        import ctypes
        from ctypes import wintypes

        size = ctypes.WinDLL("version").GetFileVersionInfoSizeW(path, None)
        if not size:
            return (0,)
        buf = ctypes.create_string_buffer(size)
        if not ctypes.WinDLL("version").GetFileVersionInfoW(path, 0, size, buf):
            return (0,)
        value = ctypes.c_void_p()
        length = wintypes.UINT()
        if not ctypes.WinDLL("version").VerQueryValueW(
            buf, "\\", ctypes.byref(value), ctypes.byref(length)
        ):
            return (0,)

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
        return (ms >> 16, ms & 0xFFFF, ls >> 16, ls & 0xFFFF)
    except Exception:
        return (0,)


# --------------------------------------------------------------------------
# HTTP 缓存（离线读取 Steam 已缓存的网络资源）
# --------------------------------------------------------------------------


class HttpCache:
    """Steam appcache/httpcache 读取器。

    缓存文件名规则为 ``sha1(host + path) + "_" + sha1("")``，因此可以用
    URL 直接反查本地是否已缓存该资源。这样可以离线取到成就图标等。
    """

    EMPTY_SHA1 = hashlib.sha1(b"").hexdigest()

    def __init__(self, steam_root: str):
        self.root = os.path.join(steam_root, "appcache", "httpcache")
        self._index: Optional[Dict[str, str]] = None

    @property
    def available(self) -> bool:
        return os.path.isdir(self.root)

    def _path_for(self, url: str) -> Optional[str]:
        m = re.match(r"^(?:https?://)?([^/]+)(/.*)?$", url.strip())
        if not m:
            return None
        host, path = m.group(1).lower(), m.group(2) or "/"
        digest = hashlib.sha1((host + path).encode("utf-8")).hexdigest()
        candidate = os.path.join(self.root, digest[:2], f"{digest}_{self.EMPTY_SHA1}")
        return candidate if os.path.isfile(candidate) else None

    def get(self, url: str) -> Optional[bytes]:
        path = self._path_for(url)
        if not path:
            return None
        try:
            with open(path, "rb") as fh:
                return fh.read()
        except OSError:
            return None

    def has(self, url: str) -> bool:
        return self._path_for(url) is not None

    # -- 成就图标 ----------------------------------------------------------

    ICON_URL_TEMPLATES = (
        "https://cdn.steamstatic.com/steamcommunity/public/images/apps/{appid}/{name}",
        "https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/{appid}/{name}",
        "https://steamcdn-a.akamaihd.net/steamcommunity/public/images/apps/{appid}/{name}",
        "http://cdn.steamstatic.com/steamcommunity/public/images/apps/{appid}/{name}",
    )

    def icon_path(self, appid: int, filename: str) -> str:
        """按 schema 里给出的图标文件名（哈希.jpg）在本地缓存中找图。

        找不到返回空字符串——此时调用方应回退到 GetAchievementIcon。
        """
        if not filename:
            return ""
        for template in self.ICON_URL_TEMPLATES:
            found = self._path_for(template.format(appid=appid, name=filename))
            if found:
                return found
        return ""

    def icon_bytes(self, appid: int, filename: str) -> Optional[bytes]:
        if not filename:
            return None
        for template in self.ICON_URL_TEMPLATES:
            data = self.get(template.format(appid=appid, name=filename))
            if data:
                return data
        return None

    # -- 反向索引：按 appid 列出缓存的成就图标 -----------------------------
    def build_index(self) -> Dict[str, str]:
        """扫描整个缓存，返回 {"host+path": 本地文件} 映射（懒加载并缓存）。"""
        if self._index is not None:
            return self._index
        index: Dict[str, str] = {}
        if not self.available:
            self._index = index
            return index
        pattern = re.compile(rb"([A-Za-z0-9][A-Za-z0-9\.\-]{3,80}\.[a-z]{2,})\x00(/[^\x00]{0,400})")
        try:
            subs = os.listdir(self.root)
        except OSError:
            subs = []
        for sub in subs:
            subdir = os.path.join(self.root, sub)
            if not os.path.isdir(subdir):
                continue
            try:
                names = os.listdir(subdir)
            except OSError:
                continue
            for name in names:
                full = os.path.join(subdir, name)
                try:
                    with open(full, "rb") as fh:
                        head = fh.read(4096)
                except OSError:
                    continue
                m = pattern.search(head)
                if m:
                    key = (m.group(1) + m.group(2)).decode("latin1")
                    index.setdefault(key, full)
        self._index = index
        return index

    def cached_achievement_icons(self, appid: int) -> List[str]:
        """返回该 appid 已缓存的成就图标 URL 列表。"""
        index = self.build_index()
        needle = f"cdn.steamstatic.com/steamcommunity/public/images/apps/{appid}/"
        alt = f"cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/{appid}/"
        urls = [f"https://{key}" for key in index if key.startswith(needle) or key.startswith(alt)]
        return sorted(urls)
