"""游戏存档的发现、备份、恢复，以及备份本身的管理。

职责边界（按需求约定）
----------------------
* **原始存档是只读的**：工具不提供对来源存档的删除 / 锁定 / 改名等任何操作，
  只在「从备份恢复」时写入它，也就是做一次存档替换。
* **备份是可管理的**：可以备份、恢复、加锁、改备注、校验完整性、删除。
* **删除是"假删除"**：只把它移到回收站并从列表隐藏，保留 7 天且随时可还原，
  超过 7 天才会真正抹掉。

目录结构::

    backups/
      <appid>/
        <游戏名>_<YYYYmmdd-HHMMSS>/
            manifest.json     # 来源清单 + 备注 + 锁定 + 校验结果
            data.zip          # 条目 "0/<相对路径>"，序号对应 manifest 的 sources
      .trash/
        <appid>/
          <同名目录>/         # 已软删除；manifest 里记 deleted_at

存档位置怎么找见下面的 ``discover_saves``。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import time
import zipfile
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Sequence, Tuple

__all__ = [
    "SaveLocation",
    "BackupInfo",
    "SaveManager",
    "SaveError",
    "known_folders",
    "discover_saves",
    "human_size",
    "TRASH_DIR",
    "TRASH_KEEP_DAYS",
]

TRASH_DIR = ".trash"
TRASH_KEEP_DAYS = 7
MANIFEST_NAME = "manifest.json"
DATA_NAME = "data.zip"

_UNSAFE_NAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')


# --------------------------------------------------------------------------
# 工具
# --------------------------------------------------------------------------


def human_size(num: float) -> str:
    value = float(num or 0)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} TB"


def _norm(text: str) -> str:
    return "".join(ch for ch in (text or "").lower() if ch.isalnum())


def _safe_name(text: str, fallback: str = "backup") -> str:
    cleaned = _UNSAFE_NAME.sub("_", (text or "").strip()).strip(" .")
    return cleaned[:60] or fallback


def _dir_stats(path: str, limit: int = 200000) -> Tuple[int, int, float]:
    """返回 (文件数, 总字节, 最近修改时间)。"""
    if not os.path.exists(path):
        return 0, 0, 0.0
    if os.path.isfile(path):
        try:
            info = os.stat(path)
            return 1, info.st_size, info.st_mtime
        except OSError:
            return 0, 0, 0.0
    count = 0
    total = 0
    latest = 0.0
    for root, _dirs, files in os.walk(path):
        for name in files:
            full = os.path.join(root, name)
            try:
                info = os.stat(full)
            except OSError:
                continue
            count += 1
            total += info.st_size
            latest = max(latest, info.st_mtime)
            if count >= limit:
                return count, total, latest
    return count, total, latest


def _is_inside(child: str, parent: str) -> bool:
    """``child`` 是否等于 ``parent`` 或位于 ``parent`` 之内。

    ⚠ 注意父路径**自己就以分隔符结尾**的情况（盘符根 ``E:\\``、UNC 根）。
    以前直接写 ``c.startswith(p + os.sep)``，于是 p = ``e:\\`` 会变成 ``e:\\\\``，
    永远匹配不上 —— 结果 ``E:\\`` 被当成「工具目录之外」，护栏形同虚设：
    谁要是把存档目录设成盘符根，恢复备份时的 ``_clear_dir`` 就能把整个盘清空。
    """
    if not child or not parent:
        return False
    c = os.path.normcase(os.path.abspath(child))
    p = os.path.normcase(os.path.abspath(parent))
    if c == p:
        return True
    if not p.endswith(os.sep):
        p += os.sep
    return c.startswith(p)


def safe_join(base: str, rel: str) -> Optional[str]:
    """把 zip 里的相对路径安全地拼到 ``base`` 下；越界就返回 None。

    **为什么需要它（Zip Slip）**：恢复备份时，zip 里的成员名会被直接拼到目标目录
    后面。正常备份里当然是 ``0/sub/file.sav``，但**别人给的 or 从云端下回来的**
    zip 完全可以塞一条名字叫 ``0/../../../../Users/x/Desktop/evil.bat`` 的成员 ——
    拼出来就跑到目标目录外面去了，等于任意位置写文件。
    所以：先挡掉 ``..``、绝对路径、盘符，再用 ``_is_inside`` 复核一次最终路径。
    """
    if not rel:
        return None
    text = str(rel).replace("\\", "/")
    if text.startswith("/") or ":" in text.split("/")[0]:
        return None                       # 绝对路径 / 带盘符
    parts = [p for p in text.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    dest = os.path.join(base, *parts)
    if not _is_inside(dest, base):        # 兜底复核
        return None
    return dest


# --------------------------------------------------------------------------
# 已知文件夹（从注册表读真实路径）
# --------------------------------------------------------------------------

_SHELL_FOLDERS = r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders"
_SAVED_GAMES_GUID = "{4C5C32FF-BB9D-43B0-B5B4-2D72E54EAAA4}"


def _shell_folder(name: str) -> str:
    try:
        import winreg  # type: ignore

        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _SHELL_FOLDERS) as key:
            value, _kind = winreg.QueryValueEx(key, name)
            return os.path.normpath(os.path.expandvars(str(value)))
    except Exception:
        return ""


def known_folders() -> Dict[str, str]:
    """各类存档常用根目录的真实路径。

    ⚠ 文档目录必须从注册表取：很多机器把它重定向到了别的盘，
    直接拼 ``%USERPROFILE%\\Documents`` 会完全找不到。
    """
    home = os.path.expanduser("~")
    documents = _shell_folder("Personal") or os.path.join(home, "Documents")
    saved_games = _shell_folder(_SAVED_GAMES_GUID) or os.path.join(home, "Saved Games")
    local = os.environ.get("LOCALAPPDATA") or os.path.join(home, "AppData", "Local")
    roaming = os.environ.get("APPDATA") or os.path.join(home, "AppData", "Roaming")
    locallow = os.path.join(home, "AppData", "LocalLow")
    return {
        "documents": documents,
        "my_games": os.path.join(documents, "My Games"),
        "saved_games": saved_games,
        "localappdata": local,
        "appdata": roaming,
        "locallow": locallow,
    }


_ROOT_LABELS = {
    "documents": "文档",
    "my_games": "文档\\My Games",
    "saved_games": "已保存的游戏",
    "localappdata": "AppData\\Local",
    "appdata": "AppData\\Roaming",
    "locallow": "AppData\\LocalLow",
}


# --------------------------------------------------------------------------
# 存档位置
# --------------------------------------------------------------------------


@dataclass
class SaveLocation:
    appid: int
    path: str
    kind: str = "custom"
    label: str = ""
    file_count: int = 0
    size: int = 0
    modified: float = 0.0
    is_dir: bool = True
    missing: bool = False

    @property
    def exists(self) -> bool:
        return os.path.exists(self.path)

    @property
    def size_text(self) -> str:
        return human_size(self.size)

    @property
    def modified_text(self) -> str:
        if not self.modified:
            return "—"
        try:
            return time.strftime("%Y-%m-%d %H:%M", time.localtime(self.modified))
        except (OSError, ValueError):
            return "—"

    def refresh(self) -> "SaveLocation":
        self.is_dir = os.path.isdir(self.path)
        self.missing = not os.path.exists(self.path)
        self.file_count, self.size, self.modified = _dir_stats(self.path)
        return self


@dataclass
class BackupInfo:
    appid: int
    game: str = ""
    folder: str = ""
    created: float = 0.0
    note: str = ""
    total_size: int = 0
    file_count: int = 0
    sha256: str = ""
    sources: List[dict] = field(default_factory=list)
    locked: bool = False
    deleted_at: float = 0.0
    verified_at: float = 0.0
    verify_status: str = ""      # ok / corrupt / missing
    verify_detail: str = ""
    cloud: str = ""              # 已上传到哪些云：``aliyun`` / ``aliyun,tencent``

    # -- 展示 --------------------------------------------------------------

    @property
    def name(self) -> str:
        return os.path.basename(self.folder.rstrip("\\/"))

    @property
    def deleted(self) -> bool:
        return self.deleted_at > 0

    @property
    def size_text(self) -> str:
        return human_size(self.total_size)

    @property
    def created_text(self) -> str:
        if not self.created:
            return "—"
        try:
            return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(self.created))
        except (OSError, ValueError):
            return "—"

    @property
    def deleted_text(self) -> str:
        if not self.deleted_at:
            return ""
        try:
            return time.strftime("%Y-%m-%d %H:%M", time.localtime(self.deleted_at))
        except (OSError, ValueError):
            return ""

    @property
    def purge_days_left(self) -> int:
        """距离被彻底删除还剩几天（已删除的才有意义）。"""
        if not self.deleted_at:
            return TRASH_KEEP_DAYS
        elapsed = time.time() - self.deleted_at
        return max(0, TRASH_KEEP_DAYS - int(elapsed // 86400))

    @property
    def verify_text(self) -> str:
        return {
            "ok": "完好",
            "corrupt": "已损坏",
            "missing": "文件缺失",
        }.get(self.verify_status, "未校验")

    @property
    def verify_ok(self) -> bool:
        return self.verify_status == "ok"


# --------------------------------------------------------------------------
# 发现存档
# --------------------------------------------------------------------------


def _ue_project_names(install_path: str) -> List[str]:
    """虚幻工程名：<安装目录>/<工程名>/Binaries/Win64/*.exe → 存档在 %LOCALAPPDATA%\\<工程名>。"""
    names: List[str] = []
    if not install_path or not os.path.isdir(install_path):
        return names
    try:
        children = os.listdir(install_path)
    except OSError:
        return names
    for child in children:
        if child.lower() in ("engine", "launcher", "directxredist", "redist", "thirdparty"):
            continue
        if os.path.isdir(os.path.join(install_path, child, "Binaries", "Win64")):
            names.append(child)
    return names


def _unity_product_names(install_path: str) -> List[str]:
    """Unity 产品名：<安装目录>/<产品名>_Data → 存档在 %USERPROFILE%\\AppData\\LocalLow\\<公司>\\<产品>。"""
    names: List[str] = []
    if not install_path or not os.path.isdir(install_path):
        return names
    try:
        children = os.listdir(install_path)
    except OSError:
        return names
    for child in children:
        if child.lower().endswith("_data") and os.path.isdir(os.path.join(install_path, child)):
            stem = child[: -len("_Data")]
            if stem and not stem.lower().endswith("_burstdebuginformation_donot"):
                names.append(stem)
    return names


def _match_child(child: str, tokens: Iterable[str]) -> bool:
    norm = _norm(child)
    if len(norm) < 3:
        return False
    for token in tokens:
        if not token:
            continue
        if norm == token:
            return True
        if len(norm) >= 5 and len(token) >= 5 and (norm.startswith(token) or token.startswith(norm)):
            return True
    return False


def discover_saves(
    appid: int,
    game_name: str = "",
    installdir: str = "",
    install_path: str = "",
    steam_root: str = "",
    account_id: str = "",
    custom_paths: Sequence[str] = (),
    extra_roots: Optional[Dict[str, str]] = None,
    root_folders: Optional[Dict[str, str]] = None,
) -> List[SaveLocation]:
    """列出某游戏可能的存档位置（四种策略叠加，详见 README）。"""
    roots = dict(root_folders) if root_folders is not None else known_folders()
    if extra_roots:
        roots.update(extra_roots)

    found: List[SaveLocation] = []
    seen: set = set()

    def add(path: str, kind: str, label: str, require_exists: bool = True) -> None:
        if not path:
            return
        norm = os.path.normcase(os.path.normpath(path))
        if norm in seen:
            return
        if require_exists and not os.path.exists(path):
            return
        seen.add(norm)
        found.append(SaveLocation(appid=appid, path=os.path.normpath(path), kind=kind,
                                  label=label).refresh())

    # 1. Steam 云存档
    if steam_root and account_id:
        remote = os.path.join(steam_root, "userdata", account_id, str(appid), "remote")
        if os.path.isdir(remote) and _dir_stats(remote)[0]:
            add(remote, "steamcloud", "Steam 云存档")

    # 2. 名称 / UE 工程名 / Unity 产品名 匹配
    tokens = {_norm(t) for t in (game_name, installdir) if t}
    tokens |= {_norm(p) for p in _ue_project_names(install_path)}
    tokens |= {_norm(p) for p in _unity_product_names(install_path)}
    tokens.discard("")

    for key in ("documents", "my_games", "saved_games", "localappdata", "appdata", "locallow"):
        root = roots.get(key)
        if not root or not os.path.isdir(root):
            continue
        try:
            children = os.listdir(root)
        except OSError:
            continue
        for child in children:
            if child.startswith(".") or child.lower() in ("microsoft", "packages", "temp"):
                continue
            if _match_child(child, tokens):
                add(os.path.join(root, child), key, f"{_ROOT_LABELS.get(key, key)}\\{child}")

    # LocalLow 常为两级：<公司>/<产品>
    locallow = roots.get("locallow")
    if locallow and os.path.isdir(locallow):
        try:
            companies = os.listdir(locallow)
        except OSError:
            companies = []
        for company in companies:
            company_dir = os.path.join(locallow, company)
            if not os.path.isdir(company_dir):
                continue
            try:
                products = os.listdir(company_dir)
            except OSError:
                continue
            for product in products:
                if _match_child(product, tokens):
                    add(os.path.join(company_dir, product), "locallow",
                        f"AppData\\LocalLow\\{company}\\{product}")

    # 游戏目录内部
    if install_path and os.path.isdir(install_path):
        for candidate in ("save", "saves", "SaveGames", "Saved", "savegame", "userdata"):
            sub = os.path.join(install_path, candidate)
            if os.path.isdir(sub) and _dir_stats(sub)[0]:
                add(sub, "installdir", f"游戏目录\\{candidate}")

    # 3. 自定义
    for path in custom_paths:
        if path:
            add(path, "custom", "自定义路径", require_exists=False)

    return found


# --------------------------------------------------------------------------
# 只读属性 / ACL（仅用于恢复前清除历史上遗留的锁定，不再提供锁定入口）
# --------------------------------------------------------------------------

FILE_ATTRIBUTE_READONLY = 0x01
INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF


def _get_attrs(path: str) -> int:
    try:
        import ctypes

        return ctypes.windll.kernel32.GetFileAttributesW(str(path))
    except Exception:
        return INVALID_FILE_ATTRIBUTES


def _set_attrs(path: str, attrs: int) -> bool:
    try:
        import ctypes

        return bool(ctypes.windll.kernel32.SetFileAttributesW(str(path), attrs))
    except Exception:
        return False


def clear_readonly(path: str, recurse: bool = True) -> int:
    """清除只读属性（写回存档前调用，避免被历史锁定挡住）。"""
    changed = 0
    targets = [path]
    if recurse and os.path.isdir(path):
        for root, dirs, files in os.walk(path):
            targets.extend(os.path.join(root, d) for d in dirs)
            targets.extend(os.path.join(root, f) for f in files)
    for target in targets:
        attrs = _get_attrs(target)
        if attrs == INVALID_FILE_ATTRIBUTES:
            continue
        if attrs & FILE_ATTRIBUTE_READONLY and _set_attrs(target, attrs & ~FILE_ATTRIBUTE_READONLY):
            changed += 1
    return changed


def has_readonly(path: str) -> bool:
    attrs = _get_attrs(path)
    return attrs != INVALID_FILE_ATTRIBUTES and bool(attrs & FILE_ATTRIBUTE_READONLY)


def _user_candidates() -> List[str]:
    out: List[str] = []
    user = os.environ.get("USERNAME") or ""
    domain = os.environ.get("USERDOMAIN") or ""
    computer = os.environ.get("COMPUTERNAME") or ""
    if user:
        out.append(user)
    if domain and user and domain.lower() != computer.lower():
        out.append(f"{domain}\\{user}")
    if computer and user:
        out.append(f"{computer}\\{user}")
    seen, uniq = set(), []
    for item in out:
        if item.lower() not in seen:
            seen.add(item.lower())
            uniq.append(item)
    return uniq


def _run_icacls(args: Sequence[str]) -> Tuple[int, str]:
    creationflags = 0x08000000 if os.name == "nt" else 0
    try:
        proc = subprocess.run(["icacls", *args], capture_output=True,
                              creationflags=creationflags, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, str(exc)
    raw = (proc.stdout or b"") + b"\n" + (proc.stderr or b"")
    for encoding in ("mbcs", "utf-8", "gbk"):
        try:
            return proc.returncode, raw.decode(encoding, "replace")
        except (LookupError, UnicodeDecodeError):
            continue
    return proc.returncode, raw.decode("utf-8", "replace")


def has_deny(path: str) -> bool:
    candidates = {u.lower() for u in _user_candidates()}
    if not candidates:
        return False
    code, out = _run_icacls([path])
    if code != 0:
        return False
    for line in out.splitlines():
        if "(DENY)" not in line.upper():
            continue
        low = line.lower()
        if any(c in low for c in candidates):
            return True
    return False


def clear_deny(path: str) -> Tuple[bool, str]:
    last = ""
    for user in _user_candidates():
        code, out = _run_icacls([path, "/remove:d", user])
        last = out.strip()
        if code == 0 and "Failed processing" not in out:
            return True, last
    return False, last or "icacls 执行失败"


# --------------------------------------------------------------------------
# 管理入口
# --------------------------------------------------------------------------


class SaveError(Exception):
    """存档操作失败。"""


class SaveManager:
    def __init__(self, tool_root: str, backup_root: str = ""):
        self.tool_root = os.path.abspath(tool_root)
        self.backup_root = os.path.abspath(backup_root or os.path.join(self.tool_root, "backups"))
        os.makedirs(self.backup_root, exist_ok=True)

    # -- 安全护栏 ----------------------------------------------------------

    def guard(self, path: str) -> None:
        """拒绝在工具目录 / 备份目录上做破坏性操作。"""
        if not path:
            raise SaveError("路径为空")
        for protected, label in ((self.tool_root, "工具目录"), (self.backup_root, "备份目录")):
            if protected and (_is_inside(path, protected) or _is_inside(protected, path)):
                raise SaveError(
                    f"出于安全考虑拒绝对该路径执行此操作：\n{path}\n"
                    f"它与{label}（{protected}）存在包含关系。"
                )

    def is_guarded(self, path: str) -> bool:
        try:
            self.guard(path)
            return False
        except SaveError:
            return True

    # -- 目录 --------------------------------------------------------------

    def _appid_dir(self, appid: int) -> str:
        return os.path.join(self.backup_root, str(appid))

    def _trash_appid_dir(self, appid: int) -> str:
        return os.path.join(self.backup_root, TRASH_DIR, str(appid))

    # -- 备份目录切换 ------------------------------------------------------

    def change_backup_root(self, new_root: str, move: bool = False) -> str:
        new_root = os.path.abspath(new_root)
        if os.path.normcase(new_root) == os.path.normcase(self.backup_root):
            return "备份目录没有变化"
        old_root = self.backup_root
        moved = skipped = 0
        if move and os.path.isdir(old_root):
            os.makedirs(new_root, exist_ok=True)
            for name in os.listdir(old_root):
                src = os.path.join(old_root, name)
                dst = os.path.join(new_root, name)
                if os.path.exists(dst):
                    skipped += 1
                    continue
                try:
                    shutil.move(src, dst)
                    moved += 1
                except OSError:
                    skipped += 1
            try:
                if not os.listdir(old_root):
                    os.rmdir(old_root)
            except OSError:
                pass
        self.backup_root = new_root
        os.makedirs(new_root, exist_ok=True)
        parts = [f"备份目录已切换为 {new_root}"]
        if moved:
            parts.append(f"已迁移 {moved} 个条目")
        if skipped:
            parts.append(f"{skipped} 个条目在目标目录已存在，已跳过")
        return "；".join(parts)

    # -- 读取备份 ----------------------------------------------------------

    def _read_manifest(self, folder: str, appid: int, in_trash: bool) -> Optional[BackupInfo]:
        manifest = os.path.join(folder, MANIFEST_NAME)
        if not os.path.isfile(manifest):
            return None
        try:
            with open(manifest, "r", encoding="utf-8") as fh:
                data = json.load(fh)
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict):
            return None
        return BackupInfo(
            appid=appid,
            game=str(data.get("game", "")),
            folder=folder,
            created=float(data.get("created", 0) or 0),
            note=str(data.get("note", "")),
            total_size=int(data.get("total_size", 0) or 0),
            file_count=int(data.get("file_count", 0) or 0),
            sha256=str(data.get("sha256", "")),
            sources=list(data.get("sources", [])),
            locked=bool(data.get("locked", False)),
            deleted_at=float(data.get("deleted_at", 0) or 0),
            verified_at=float(data.get("verified_at", 0) or 0),
            verify_status=str(data.get("verify_status", "")),
            verify_detail=str(data.get("verify_detail", "")),
            cloud=str(data.get("cloud", "")),
        )

    def mark_cloud(self, appid: int, backup_name: str, provider: str) -> str:
        """记下「这份备份已经传到哪个云」，供界面显示是否已云备份。

        存在备份目录自己的 manifest 里（备份跟着目录走，删掉目录记录也没了），
        只记云服务名，**不记任何密钥**。
        """
        folder = os.path.join(self._appid_dir(appid), backup_name)
        if not os.path.isdir(folder):
            folder = os.path.join(self._trash_appid_dir(appid), backup_name)
        manifest_path = os.path.join(folder, MANIFEST_NAME)
        data: Dict[str, object] = {}
        try:
            with open(manifest_path, "r", encoding="utf-8") as fh:
                loaded = json.load(fh)
                if isinstance(loaded, dict):
                    data = loaded
        except (OSError, ValueError):
            data = {}
        current = str(data.get("cloud") or "")
        providers = [p for p in current.split(",") if p]
        if provider not in providers:
            providers.append(provider)
        data["cloud"] = ",".join(providers)
        try:
            with open(manifest_path, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=1)
        except OSError:
            pass
        return str(data["cloud"])

    def list_backups(self, appid: int, include_deleted: bool = False) -> List[BackupInfo]:
        """列出备份；默认不含回收站里的（假删除）条目。"""
        out: List[BackupInfo] = []
        normal = self._appid_dir(appid)
        if os.path.isdir(normal):
            for name in os.listdir(normal):
                folder = os.path.join(normal, name)
                if os.path.isdir(folder):
                    info = self._read_manifest(folder, appid, False)
                    if info:
                        out.append(info)
        if include_deleted:
            trash = self._trash_appid_dir(appid)
            if os.path.isdir(trash):
                for name in os.listdir(trash):
                    folder = os.path.join(trash, name)
                    if os.path.isdir(folder):
                        info = self._read_manifest(folder, appid, True)
                        if info:
                            if not info.deleted_at:
                                info.deleted_at = _dir_stats(folder)[2] or time.time()
                            out.append(info)
        return out

    def trash_count(self, appid: int) -> int:
        trash = self._trash_appid_dir(appid)
        if not os.path.isdir(trash):
            return 0
        return sum(1 for n in os.listdir(trash) if os.path.isdir(os.path.join(trash, n)))

    # -- 创建备份 ----------------------------------------------------------

    def create_backup(
        self,
        appid: int,
        game_name: str,
        locations: Sequence[SaveLocation],
        note: str = "",
        progress=None,
    ) -> BackupInfo:
        usable = [loc for loc in locations if os.path.exists(loc.path)]
        usable = [loc for loc in usable if not self.is_guarded(loc.path)]
        if not usable:
            raise SaveError("没有可备份的存档（选中的位置都不存在，或位于工具/备份目录内）")

        base_stamp = time.strftime("%Y%m%d-%H%M%S")
        label = _safe_name(game_name, f"App{appid}")
        folder = ""
        for attempt in range(1, 1000):
            stamp = base_stamp if attempt == 1 else f"{base_stamp}_{attempt:02d}"
            candidate = os.path.join(self._appid_dir(appid), f"{label}_{stamp}")
            try:
                os.makedirs(candidate, exist_ok=False)
            except FileExistsError:
                continue
            except OSError as exc:
                raise SaveError(f"无法创建备份目录：{exc}") from exc
            folder = candidate
            break
        if not folder:
            raise SaveError("同一秒内创建了太多备份，请稍后重试")

        zip_path = os.path.join(folder, DATA_NAME)
        sources: List[dict] = []
        total_files = 0
        total_bytes = 0
        try:
            with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
                for index, loc in enumerate(usable):
                    if loc.path in ("", os.sep):
                        continue
                    is_dir = os.path.isdir(loc.path)
                    entry = {"index": index, "path": loc.path, "kind": loc.kind,
                             "label": loc.label, "is_dir": is_dir}
                    files = size = 0
                    if is_dir:
                        base_parent = os.path.dirname(loc.path)
                        for root, _dirs, names in os.walk(loc.path):
                            for name in names:
                                full = os.path.join(root, name)
                                rel = os.path.relpath(full, base_parent).replace("\\", "/")
                                try:
                                    zf.write(full, f"{index}/{rel}")
                                    size += os.path.getsize(full)
                                    files += 1
                                except (OSError, ValueError):
                                    continue
                    else:
                        zf.write(loc.path, f"{index}/{os.path.basename(loc.path)}")
                        size = os.path.getsize(loc.path)
                        files = 1
                    entry["files"] = files
                    entry["size"] = size
                    sources.append(entry)
                    total_files += files
                    total_bytes += size
                    if progress:
                        progress(index + 1, len(usable), loc.label or loc.path)
        except Exception as exc:  # noqa: BLE001
            shutil.rmtree(folder, ignore_errors=True)
            raise SaveError(f"打包失败：{exc}") from exc

        digest = hashlib.sha256()
        try:
            with open(zip_path, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    digest.update(chunk)
        except OSError:
            pass

        manifest = {
            "appid": appid,
            "game": game_name,
            "created": time.time(),
            "note": note,
            "total_size": os.path.getsize(zip_path),
            "source_bytes": total_bytes,
            "file_count": total_files,
            "sha256": digest.hexdigest(),
            "sources": sources,
            "locked": False,
            "deleted_at": 0,
            "verified_at": 0,
            "verify_status": "",
            "verify_detail": "",
        }
        self._write_manifest(folder, manifest)
        info = self._read_manifest(folder, appid, False)
        if info is None:
            raise SaveError("备份清单写入后无法读回")
        return info

    def _write_manifest(self, folder: str, data: dict) -> None:
        path = os.path.join(folder, MANIFEST_NAME)
        tmp = path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
        except OSError as exc:
            raise SaveError(f"写入清单失败：{exc}") from exc

    def _load_manifest_raw(self, folder: str) -> dict:
        try:
            with open(os.path.join(folder, MANIFEST_NAME), "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    # -- 备份属性 ----------------------------------------------------------

    def set_note(self, backup: BackupInfo, note: str) -> None:
        if backup.locked:
            raise SaveError("该备份已锁定，请先解锁再修改备注")
        data = self._load_manifest_raw(backup.folder)
        data["note"] = note
        self._write_manifest(backup.folder, data)
        backup.note = note

    def set_locked(self, backup: BackupInfo, locked: bool) -> str:
        data = self._load_manifest_raw(backup.folder)
        data["locked"] = bool(locked)
        self._write_manifest(backup.folder, data)
        backup.locked = bool(locked)
        return "已锁定，该备份无法被删除或修改" if locked else "已解锁"

    def verify_backup(self, backup: BackupInfo) -> Tuple[str, str]:
        """校验备份是否损坏。返回 (status, detail)，status ∈ ok/corrupt/missing。"""
        zip_path = os.path.join(backup.folder, DATA_NAME)
        if not os.path.isfile(zip_path):
            status, detail = "missing", "备份文件不存在"
        else:
            status, detail = "ok", "校验通过"
            try:
                with zipfile.ZipFile(zip_path) as zf:
                    bad = zf.testzip()
                if bad:
                    status, detail = "corrupt", f"压缩包内文件已损坏：{bad}"
            except (zipfile.BadZipFile, OSError) as exc:
                status, detail = "corrupt", f"压缩包无法读取：{exc}"
            if status == "ok" and backup.sha256:
                digest = hashlib.sha256()
                try:
                    with open(zip_path, "rb") as fh:
                        for chunk in iter(lambda: fh.read(1 << 20), b""):
                            digest.update(chunk)
                except OSError as exc:
                    status, detail = "corrupt", f"读取失败：{exc}"
                else:
                    if digest.hexdigest() != backup.sha256:
                        status, detail = "corrupt", "SHA-256 与清单不一致（文件被改动或损坏）"
        try:
            data = self._load_manifest_raw(backup.folder)
            data["verified_at"] = time.time()
            data["verify_status"] = status
            data["verify_detail"] = detail
            self._write_manifest(backup.folder, data)
        except SaveError:
            pass
        backup.verify_status = status
        backup.verify_detail = detail
        backup.verified_at = time.time()
        return status, detail

    # -- 删除 / 还原 / 清理 ------------------------------------------------

    def soft_delete(self, backups: Sequence[BackupInfo]) -> Tuple[int, List[str]]:
        """假删除：移入回收站并从列表隐藏；锁定中的会拒绝。"""
        moved = 0
        refused: List[str] = []
        for backup in backups:
            if backup.locked:
                refused.append(f"{backup.name}（已锁定）")
                continue
            if backup.deleted:
                continue
            trash_dir = self._trash_appid_dir(backup.appid)
            os.makedirs(trash_dir, exist_ok=True)
            target = os.path.join(trash_dir, backup.name)
            if os.path.exists(target):
                target = f"{target}_{int(time.time() % 1000):03d}"
            try:
                data = self._load_manifest_raw(backup.folder)
                data["deleted_at"] = time.time()
                self._write_manifest(backup.folder, data)
                shutil.move(backup.folder, target)
                moved += 1
            except (OSError, SaveError):
                refused.append(f"{backup.name}（移动失败）")
        return moved, refused

    def restore_deleted(self, backups: Sequence[BackupInfo]) -> Tuple[int, List[str]]:
        """从回收站还原（只对已软删除的有效）。"""
        moved = 0
        refused: List[str] = []
        for backup in backups:
            if not backup.deleted:
                continue
            live_dir = self._appid_dir(backup.appid)
            os.makedirs(live_dir, exist_ok=True)
            target = os.path.join(live_dir, backup.name)
            if os.path.exists(target):
                refused.append(f"{backup.name}（同名备份已存在）")
                continue
            try:
                data = self._load_manifest_raw(backup.folder)
                data["deleted_at"] = 0
                self._write_manifest(backup.folder, data)
                shutil.move(backup.folder, target)
                moved += 1
            except (OSError, SaveError):
                refused.append(f"{backup.name}（移动失败）")
        return moved, refused

    def purge_forever(self, backups: Sequence[BackupInfo]) -> Tuple[int, List[str]]:
        """彻底删除（只在回收站界面里允许）。锁定中的会拒绝。"""
        removed = 0
        refused: List[str] = []
        for backup in backups:
            if backup.locked:
                refused.append(f"{backup.name}（已锁定）")
                continue
            if not _is_inside(backup.folder, self.backup_root):
                refused.append(f"{backup.name}（路径不在备份目录内）")
                continue
            try:
                shutil.rmtree(backup.folder)
                removed += 1
            except OSError:
                refused.append(f"{backup.name}（删除失败）")
        return removed, refused

    def purge_expired(self, days: int = TRASH_KEEP_DAYS) -> int:
        """清掉回收站里超过保留期的条目。返回彻底删除的数量。"""
        trash_root = os.path.join(self.backup_root, TRASH_DIR)
        if not os.path.isdir(trash_root):
            return 0
        deadline = time.time() - days * 86400
        removed = 0
        for appid_name in os.listdir(trash_root):
            appid_dir = os.path.join(trash_root, appid_name)
            if not os.path.isdir(appid_dir):
                continue
            for name in os.listdir(appid_dir):
                folder = os.path.join(appid_dir, name)
                if not os.path.isdir(folder):
                    continue
                data = self._load_manifest_raw(folder)
                deleted_at = float(data.get("deleted_at", 0) or 0)
                if not deleted_at:
                    deleted_at = _dir_stats(folder)[2] or time.time()
                if data.get("locked"):
                    continue          # 锁定中的即使过期也不自动清
                if deleted_at < deadline:
                    try:
                        shutil.rmtree(folder)
                        removed += 1
                    except OSError:
                        continue
            try:
                if not os.listdir(appid_dir):
                    os.rmdir(appid_dir)
            except OSError:
                pass
        return removed

    # -- 恢复（写入原始存档，即"存档替换"）--------------------------------

    def restore_backup(self, backup: BackupInfo, progress=None) -> Dict[str, object]:
        zip_path = os.path.join(backup.folder, DATA_NAME)
        if not os.path.isfile(zip_path):
            raise SaveError("备份文件缺失，无法恢复")

        digest = hashlib.sha256()
        try:
            with open(zip_path, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    digest.update(chunk)
        except OSError as exc:
            raise SaveError(f"读取备份失败：{exc}") from exc
        if backup.sha256 and digest.hexdigest() != backup.sha256:
            self.verify_backup(backup)
            raise SaveError("备份校验未通过（可能已损坏），已中止恢复")

        restored_files = 0
        restored_bytes = 0
        skipped = 0
        targets: List[str] = []

        with zipfile.ZipFile(zip_path, "r") as zf:
            for entry in backup.sources:
                index = int(entry.get("index", 0))
                path = str(entry.get("path", ""))
                if not path:
                    continue
                self.guard(path)
                # 清掉历史遗留的锁定，否则写不进去
                if has_readonly(path):
                    clear_readonly(path)
                if has_deny(path):
                    clear_deny(path)
                is_dir = bool(entry.get("is_dir", True))
                prefix = f"{index}/"
                members = [n for n in zf.namelist() if n.startswith(prefix)]
                if not members:
                    continue

                if is_dir:
                    if os.path.isdir(path):
                        _clear_dir(path)
                    base_parent = os.path.dirname(path)
                    for name in members:
                        rel = name[len(prefix):]
                        if not rel:
                            continue
                        # ⚠ 必须过 safe_join：zip 成员名可能是 "../../x"（Zip Slip），
                        # 直接 os.path.join 会写到目标目录外面去。
                        dest = safe_join(base_parent, rel)
                        if dest is None:
                            skipped += 1
                            continue
                        _ensure_parent(dest)
                        try:
                            with zf.open(name) as src, open(dest, "wb") as dst:
                                shutil.copyfileobj(src, dst)
                            restored_files += 1
                            restored_bytes += os.path.getsize(dest)
                        except OSError:
                            continue
                else:
                    _ensure_parent(path)
                    with zf.open(members[0]) as src, open(path, "wb") as dst:
                        shutil.copyfileobj(src, dst)
                    restored_files += 1
                    restored_bytes += os.path.getsize(path)
                targets.append(path)
                if progress:
                    progress(len(targets), len(backup.sources), path)

        return {"files": restored_files, "bytes": restored_bytes,
                "targets": targets, "skipped": skipped}


# --------------------------------------------------------------------------
# 内部工具
# --------------------------------------------------------------------------


def _ensure_parent(path: str) -> None:
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)


def _clear_dir(path: str) -> None:
    """清空目录内容但保留目录本身；先清只读属性，否则删不掉。"""
    for root, dirs, files in os.walk(path, topdown=False):
        for name in files:
            full = os.path.join(root, name)
            attrs = _get_attrs(full)
            if attrs != INVALID_FILE_ATTRIBUTES and attrs & FILE_ATTRIBUTE_READONLY:
                _set_attrs(full, attrs & ~FILE_ATTRIBUTE_READONLY)
            try:
                os.remove(full)
            except OSError:
                pass
        for name in dirs:
            try:
                os.rmdir(os.path.join(root, name))
            except OSError:
                pass
