"""成就图标：本地 HTTP 缓存优先，缺的按 schema 哈希去 Steam CDN 取。

Steam 客户端的成就图标藏在 ``appcache/httpcache`` 里，但只有**你在客户端里看过**
的那些成就才有；剩下的一律拿不到（``GetAchievementIcon`` 对「隐藏且未解锁」的成就
只会返回 Steam 的默认占位图）。所以这里补一条：拿 schema 里的图标哈希去公开 CDN 下。

    https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps/<appid>/<hash>.jpg

下回来是 JPG，tkinter 的 PhotoImage 读不了，统一用 GDI+ 转成 PNG 存到
``iconcache/<appid>/<hash>.png``，下次直接用。
"""

from __future__ import annotations

import concurrent.futures
import os
import threading
import time
import urllib.error
import urllib.request
from typing import Callable, Dict, Iterable, List, Optional

from . import gdiimage, steam

__all__ = ["IconStore", "icon_url", "CDN_HOSTS", "CAPSULE_URLS",
           "DEFAULT_WORKERS"]

# 顺序 = 实测连通性排序（2026-09-27）：
#   https://cdn.cloudflare.steamstatic.com 的 TLS 握手会卡死（~9 秒后超时），
#   而 akamai / media.steampowered 同一个文件 0.4~0.9 秒就回来了。
#   以前 cloudflare 排**第一位**，于是每张图都要先白等 9 秒才回落 —— 这就是
#   「图标加载缓慢」的主因。现在把它降到末位，并配合下面的主机拉黑。
CDN_HOSTS = (
    "https://cdn.akamai.steamstatic.com/steamcommunity/public/images/apps",
    "https://media.steampowered.com/steamcommunity/public/images/apps",
    "https://cdn.steamstatic.com/steamcommunity/public/images/apps",
    "https://steamcdn-a.akamaihd.net/steamcommunity/public/images/apps",
    "https://cdn.cloudflare.steamstatic.com/steamcommunity/public/images/apps",
)

# 详情页大图：本地 librarycache 里常常只有 32x32 的小图标，拉大就糊。
# 下面是 Steam 客户端的图床地址（和客户端用的同一套图）。
# 顺序同样按实测连通性排：cloudflare 会被卡住，放最后。
CAPSULE_URLS = (
    "https://cdn.akamai.steamstatic.com/steam/apps/{appid}/library_600x900.jpg",
    "https://media.steampowered.com/steam/apps/{appid}/library_600x900.jpg",
    "https://cdn.akamai.steamstatic.com/steam/apps/{appid}/header.jpg",
    "https://media.steampowered.com/steam/apps/{appid}/header.jpg",
    "https://cdn.akamai.steamstatic.com/steam/apps/{appid}/capsule_616x353.jpg",
    "https://cdn.cloudflare.steamstatic.com/steam/apps/{appid}/library_600x900.jpg",
)
_TIMEOUT = 3.0            # 单次尝试的 socket 超时。以前是 6 秒 —— urllib 的超时是
                          # **每个 socket 操作**各自的，DNS+建连+TLS+读叠起来能到
                          # 十几秒，所以宁可短一点、多换主机。
DEFAULT_WORKERS = 6       # 并发补图标的线程数
_HOST_FAIL_LIMIT = 2      # 同一主机连续失败几次就临时拉黑
_HOST_DOWN_COOLDOWN = 600.0
_NET_FAIL_LIMIT = 8       # 全局连续失败到这个数就熔断，别让用户一张张干等
_NET_COOLDOWN = 300.0
_MAX_HOSTS_PER_ICON = 3   # 一张图最多试几个主机（失败就赶紧放弃）
_UA = {"User-Agent": "SteamAchieveTool/1.0"}


def _split_ext(name: str):
    """schema 里的图标名可能是 ``<hash>.jpg`` 也可能只有哈希。"""
    stem, ext = os.path.splitext(name or "")
    if ext.lower() in (".jpg", ".jpeg", ".png", ".gif"):
        return stem, ext.lower()
    return name or "", ".jpg"


def icon_url(appid: int, name: str, host_index: int = 0) -> str:
    stem, ext = _split_ext(name)
    if not stem:
        return ""
    base = CDN_HOSTS[host_index % len(CDN_HOSTS)]
    return f"{base}/{appid}/{stem}{ext}"


class IconStore:
    """管理「成就图标」的本地缓存与下载。"""

    def __init__(self, tool_root: str, steam_root: str = ""):
        self.root = os.path.abspath(tool_root)
        self.dir = os.path.join(self.root, "iconcache")
        self.httpcache = steam.HttpCache(steam_root) if steam_root else None
        self._failed: set = set()
        # -- 主机健康 / 熔断状态（可能被多个下载线程并发访问）--
        self._lock = threading.Lock()
        self._order: List[int] = list(range(len(CDN_HOSTS)))   # 粘性顺序
        self._host_fail = [0] * len(CDN_HOSTS)
        self._host_down_until = [0.0] * len(CDN_HOSTS)
        self._net_fail = 0
        self._net_down_until = 0.0

    # -- 主机健康 ----------------------------------------------------------

    def _alive_hosts(self) -> List[int]:
        """按粘性顺序给出当前可用的主机下标；全局熔断时返回空列表。"""
        now = time.time()
        with self._lock:
            if now < self._net_down_until:
                return []
            order = list(self._order)
            down = list(self._host_down_until)
        alive = [i for i in order if down[i] <= now]
        return alive[:_MAX_HOSTS_PER_ICON]

    def _note_host(self, index: int, ok: bool) -> None:
        with self._lock:
            if ok:
                self._host_fail[index] = 0
                self._net_fail = 0
                if index in self._order:            # 好用的主机提到最前
                    self._order.remove(index)
                    self._order.insert(0, index)
                return
            self._host_fail[index] += 1
            if self._host_fail[index] >= _HOST_FAIL_LIMIT:
                self._host_down_until[index] = time.time() + _HOST_DOWN_COOLDOWN
            self._net_fail += 1
            if self._net_fail >= _NET_FAIL_LIMIT:
                self._net_down_until = time.time() + _NET_COOLDOWN
                self._net_fail = 0

    def network_penalised(self) -> bool:
        """是不是处于「网络太差，暂时不试了」的熔断状态。"""
        return time.time() < self._net_down_until

    def reset_network(self) -> None:
        """用户点「重试」时清掉熔断与拉黑，让它重新试一轮。"""
        with self._lock:
            self._net_fail = 0
            self._net_down_until = 0.0
            self._host_fail = [0] * len(CDN_HOSTS)
            self._host_down_until = [0.0] * len(CDN_HOSTS)
            self._order = list(range(len(CDN_HOSTS)))
        self._failed.clear()

    # -- 查询 --------------------------------------------------------------

    def local_path(self, appid: int, name: str) -> str:
        """本地已有的图标（我们自己下载的 PNG，或 Steam 客户端的 HTTP 缓存）。"""
        stem, ext = _split_ext(name)
        if not stem:
            return ""
        own = os.path.join(self.dir, str(appid), f"{stem}.png")
        if os.path.isfile(own):
            return own
        if self.httpcache is not None:
            cached = self.httpcache.icon_path(appid, f"{stem}{ext}")
            if cached and os.path.isfile(cached):
                return cached
        return ""

    def attach_steam_root(self, steam_root: str) -> None:
        if steam_root and self.httpcache is None:
            self.httpcache = steam.HttpCache(steam_root)

    # -- 下载 --------------------------------------------------------------

    def fetch(self, appid: int, name: str, size: int = 64) -> str:
        """下载并转成 PNG；失败返回空串（静默，界面继续用占位图）。"""
        stem, _ext = _split_ext(name)
        if not stem:
            return ""
        existing = self.local_path(appid, name)
        if existing:
            return existing
        key = (appid, stem)
        if key in self._failed:
            return ""
        folder = os.path.join(self.dir, str(appid))
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError:
            self._failed.add(key)
            return ""

        raw = None
        for index in self._alive_hosts():
            url = icon_url(appid, name, index)
            if not url:
                continue
            try:
                request = urllib.request.Request(url, headers=_UA)
                with urllib.request.urlopen(request, timeout=_TIMEOUT) as response:
                    raw = response.read()
            except (urllib.error.URLError, OSError, ValueError):
                self._note_host(index, False)
                continue
            if raw:
                self._note_host(index, True)
                break
            self._note_host(index, False)
        if not raw:
            self._failed.add(key)
            return ""

        target = os.path.join(folder, f"{stem}.png")
        try:
            png = gdiimage.render_png(data=raw, size=(size, size), fit="contain")
            tmp = target + ".tmp"
            with open(tmp, "wb") as fh:
                fh.write(png)
            os.replace(tmp, target)
        except Exception:  # noqa: BLE001 图片坏了就当没有，不要影响别的功能
            self._failed.add(key)
            return ""
        return target

    def ensure(self, appid: int, name: str, allow_network: bool = True) -> Optional[str]:
        local = self.local_path(appid, name)
        if local or not allow_network:
            return local or None
        found = self.fetch(appid, name)
        return found or None

    def fetch_many(self, appid: int, names: Iterable[str],
                   workers: int = DEFAULT_WORKERS,
                   on_each: Optional[Callable[[str, str], None]] = None,
                   should_stop: Optional[Callable[[], bool]] = None) -> Dict[str, str]:
        """**并发**补齐一批成就图标，返回 ``{图标哈希: 本地路径}``。

        以前是一张一张串行下（``ui._prefetch_icons`` 里的 for 循环），配上
        cloudflare 主机每张卡 9 秒，100 个成就就要十几分钟 —— 现在 6 路并发，
        并且按块提交，``should_stop()`` 一返回 True 就立刻收手（用户切游戏时用）。

        ``on_each(name, path)`` 在**工作线程**里回调，调用方自己 post 回主线程。
        """
        todo = [n for n in names if n]
        if not todo:
            return {}
        done: Dict[str, str] = {}
        if workers <= 1 or len(todo) == 1:
            for name in todo:
                if should_stop is not None and should_stop():
                    break
                path = self.fetch(appid, name)
                if path:
                    done[name] = path
                    if on_each is not None:
                        on_each(name, path)
            return done

        pending = list(todo)
        with concurrent.futures.ThreadPoolExecutor(max_workers=workers) as pool:
            while pending:
                if should_stop is not None and should_stop():
                    break
                chunk, pending = pending[: workers * 2], pending[workers * 2:]
                futures = [pool.submit(self.fetch, appid, name) for name in chunk]
                for future, name in zip(futures, chunk):
                    try:
                        path = future.result()
                    except Exception:  # noqa: BLE001 单张失败不影响整批
                        path = ""
                    if path:
                        done[name] = path
                        if on_each is not None:
                            on_each(name, path)
        return done

    # -- 详情页大图 --------------------------------------------------------

    def capsule_path(self, appid: int) -> str:
        """已经下好的详情大图（没有就空串）。"""
        path = os.path.join(self.dir, str(appid), "capsule.png")
        return path if os.path.isfile(path) else ""

    def fetch_capsule(self, appid: int, size: int = 160, proxy: str = "",
                      extra_urls: Iterable[str] = ()) -> str:
        """下载详情大图并转成正方形 PNG；失败返回空串。

        本地 librarycache 里只有 32x32 小图标时，把它拉到 76px 显示必然是糊的 ——
        所以直接去图床拿 capsule / header（600x900 或 460x215），裁成正方形。

        ``extra_urls`` 可以塞第三方图床（例如小黑盒）的地址，国内直连更好使。
        """
        existing = self.capsule_path(appid)
        if existing:
            return existing
        urls = [template.format(appid=appid) for template in CAPSULE_URLS]
        urls.extend(u for u in extra_urls if u)
        if not urls:
            return ""
        folder = os.path.join(self.dir, str(appid))
        try:
            os.makedirs(folder, exist_ok=True)
        except OSError:
            return ""

        raw = b""
        for url in urls:
            try:
                request = urllib.request.Request(url, headers=_UA)
                if proxy:
                    opener = urllib.request.build_opener(
                        urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
                    response = opener.open(request, timeout=_TIMEOUT)
                else:
                    response = urllib.request.urlopen(request, timeout=_TIMEOUT)
                with response:
                    raw = response.read()
                if raw:
                    break
            except (urllib.error.URLError, OSError, ValueError):
                continue
        if not raw:
            return ""
        target = os.path.join(folder, "capsule.png")
        try:
            png = gdiimage.render_png(data=raw, size=(size, size), fit="cover")
            tmp = target + ".tmp"
            with open(tmp, "wb") as fh:
                fh.write(png)
            os.replace(tmp, target)
        except Exception:  # noqa: BLE001
            return ""
        return target
