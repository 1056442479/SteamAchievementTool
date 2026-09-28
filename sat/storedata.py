"""游戏本地化名称解析。

`appmanifest_*.acf` 里的名字其实就是安装目录名（英文），Steam 客户端显示的中文名
不在这份清单里。本模块按下面的优先级取名字：

1. **Steam 商店接口**（`store.steampowered.com/api/appdetails`）—— 官方本地化名，
   覆盖面最全。结果按 appid + 语言缓存到 `namecache.json`，之后启动直接命中缓存。
2. **本地 `appinfo.vdf`**（`sat/appinfo.py`）—— 离线兜底，能覆盖一部分游戏。
3. 都没有就沿用清单里的英文名。

网络不可用或超时时静默降级，不会阻塞界面。
"""

from __future__ import annotations

import json
import os
import socket
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, Iterable, Optional

__all__ = ["NameResolver", "STEAM_LANG", "is_online"]

# 工具的界面语言码与 Steam 接口用的语言码一致
STEAM_LANG = {
    "schinese": "schinese",
    "tchinese": "tchinese",
    "english": "english",
    "japanese": "japanese",
    "koreana": "koreana",
}

CACHE_NAME = "namecache.json"
CACHE_TTL = 60 * 60 * 24 * 30      # 成功的结果存 30 天
MISS_TTL = 60 * 60 * 24 * 3        # 取不到的结果存 3 天：别每次都白等 5 秒超时
PRICE_TTL = 60 * 60 * 24 * 7       # 价格 7 天：促销/调价变得快，不宜存太久
API_URL = "https://store.steampowered.com/api/appdetails"
MAX_WORKERS = 5                    # 并行取名字，避免一个个排队等超时
_PROBE_HOSTS = (("store.steampowered.com", 443), ("api.steampowered.com", 443))
_online_state = {"at": 0.0, "value": False}


def is_online(timeout: float = 2.0, force: bool = False) -> bool:
    """能不能连上 Steam 的服务器。

    用 TCP 443 探测（DNS + 建连），**不发 HTTP 请求**、不占配额，失败也很快返回。
    结果缓存 10 秒，避免同一个流程里反复探测；``force=True`` 用于用户点「重试」。
    """
    now = time.time()
    if not force and now - _online_state["at"] < 10.0:
        return bool(_online_state["value"])
    value = False
    for host, port in _PROBE_HOSTS:
        try:
            with socket.create_connection((host, port), timeout=timeout):
                value = True
                break
        except OSError:
            continue
    _online_state["at"] = now
    _online_state["value"] = value
    return value


class NameResolver:
    def __init__(self, tool_root: str, timeout: float = 5.0, proxy: str = ""):
        self.path = os.path.join(os.path.abspath(tool_root), CACHE_NAME)
        self.timeout = timeout
        self.proxy = (proxy or "").strip()
        self.cache: Dict[str, Dict[str, object]] = self._load()
        self._opener = self._build_opener()

    def _build_opener(self):
        """带代理的 opener：国内直连 store.steampowered.com 常常不通，
        有加速器时可以把它提供的本地 HTTP 代理填进 config.json 的 ``proxy``。"""
        handlers = []
        if self.proxy:
            handlers.append(urllib.request.ProxyHandler(
                {"http": self.proxy, "https": self.proxy}))
        else:
            handlers.append(urllib.request.ProxyHandler())      # 跟随系统设置
        return urllib.request.build_opener(*handlers)

    def _open(self, url: str) -> Optional[bytes]:
        request = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) SteamAchieveTool",
            "Accept": "application/json",
        })
        try:
            with self._opener.open(request, timeout=self.timeout) as response:
                return response.read()
        except (urllib.error.URLError, OSError, ValueError):
            return None

    # -- 缓存 --------------------------------------------------------------

    def _load(self) -> Dict[str, Dict[str, object]]:
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self) -> None:
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(self.cache, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass

    def cached(self, appid: int, language: str) -> str:
        entry = self.cache.get(str(appid))
        if not isinstance(entry, dict):
            return ""
        fetched = float(entry.get("fetched", 0) or 0)
        if time.time() - fetched > CACHE_TTL:
            return ""
        names = entry.get("names")
        if isinstance(names, dict):
            value = names.get(language)
            if isinstance(value, str):
                return value
        return ""

    def miss_recently(self, appid: int, language: str) -> bool:
        """这颗 appid 最近**取过但没取到**吗？

        取不到（游戏没有商店页 / 网络不通 / 超时）也要记下来：
        否则每次扫描都会为一个注定拿不到的名字白等一次超时。
        """
        entry = self.cache.get(str(appid))
        if not isinstance(entry, dict):
            return False
        misses = entry.get("miss")
        if not isinstance(misses, dict):
            return False
        stamp = float(misses.get(language, 0) or 0)
        return bool(stamp) and (time.time() - stamp) <= MISS_TTL

    def store_miss(self, appid: int, language: str) -> None:
        entry = self.cache.get(str(appid))
        if not isinstance(entry, dict):
            entry = {}
        misses = entry.get("miss")
        if not isinstance(misses, dict):
            misses = {}
        misses[language] = time.time()
        entry["miss"] = misses
        self.cache[str(appid)] = entry

    def store(self, appid: int, language: str, name: str) -> None:
        entry = self.cache.get(str(appid))
        if not isinstance(entry, dict):
            entry = {"names": {}}
        names = entry.get("names")
        if not isinstance(names, dict):
            names = {}
        names[language] = name
        entry["names"] = names
        entry["fetched"] = time.time()
        misses = entry.get("miss")
        if isinstance(misses, dict):
            misses.pop(language, None)      # 这次拿到了，失败记录清掉
        self.cache[str(appid)] = entry

    # -- 网络 --------------------------------------------------------------

    def fetch_details(self, appid: int, language: str) -> Dict[str, object]:
        """一次请求同时拿名字和价格：``{"name": str, "price": dict}``。

        ``appdetails`` 的响应里本来就有 ``price_overview``（国区价格），
        所以加价格**不需要**多发一次请求。
        """
        lang = STEAM_LANG.get(language, "schinese")
        query = urllib.parse.urlencode({"appids": appid, "l": lang, "cc": "cn"})
        raw = self._open(f"{API_URL}?{query}")
        if not raw:
            return {}
        try:
            payload = json.loads(raw.decode("utf-8", "replace"))
        except ValueError:
            return {}
        node = payload.get(str(appid))
        if not isinstance(node, dict) or not node.get("success"):
            return {}
        data = node.get("data")
        if not isinstance(data, dict):
            return {}

        result: Dict[str, object] = {}
        name = data.get("name")
        if isinstance(name, str) and name.strip():
            result["name"] = name.strip()

        # 价格：免费游戏没有 price_overview，用 is_free 标一下
        price = data.get("price_overview")
        if isinstance(price, dict):
            result["price"] = {
                "currency": str(price.get("currency", "")),
                "initial": int(price.get("initial") or 0),
                "final": int(price.get("final") or 0),
                "discount": int(price.get("discount_percent") or 0),
                "initial_text": str(price.get("initial_formatted") or ""),
                "final_text": str(price.get("final_formatted") or ""),
            }
        elif data.get("is_free"):
            result["price"] = {"free": True}
        return result

    def fetch(self, appid: int, language: str) -> str:
        """只要名字（兼容旧调用）。"""
        return str(self.fetch_details(appid, language).get("name", ""))

    # -- 价格 --------------------------------------------------------------

    def price(self, appid: int) -> Dict[str, object]:
        """缓存里的价格（超过 7 天就不要了）。"""
        entry = self.cache.get(str(appid))
        if not isinstance(entry, dict):
            return {}
        stamp = float(entry.get("price_at", 0) or 0)
        if not stamp or time.time() - stamp > PRICE_TTL:
            return {}
        price = entry.get("price")
        return price if isinstance(price, dict) else {}

    def store_price(self, appid: int, price: Dict[str, object]) -> None:
        entry = self.cache.get(str(appid))
        if not isinstance(entry, dict):
            entry = {}
        entry["price"] = price
        entry["price_at"] = time.time()
        self.cache[str(appid)] = entry

    def resolve_prices(self, appids: Iterable[int], language: str,
                       progress=None) -> Dict[int, Dict[str, object]]:
        """批量取价格：缓存命中的直接用，剩下的并行联网。"""
        wanted = list(dict.fromkeys(int(a) for a in appids))
        out: Dict[int, Dict[str, object]] = {}
        pending = []
        for appid in wanted:
            hit = self.price(appid)
            if hit:
                out[appid] = hit
            elif not self.miss_recently(appid, language):
                pending.append(appid)
        if not pending:
            return out

        from concurrent.futures import ThreadPoolExecutor, as_completed

        done = 0
        with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(pending))) as pool:
            futures = {pool.submit(self.fetch_details, appid, language): appid
                       for appid in pending}
            for future in as_completed(futures):
                appid = futures[future]
                done += 1
                if progress:
                    progress(done, len(pending), appid)
                try:
                    details = future.result()
                except Exception:  # noqa: BLE001
                    details = {}
                price = details.get("price") if isinstance(details, dict) else None
                if isinstance(price, dict) and price:
                    self.store_price(appid, price)
                    out[appid] = price
                else:
                    self.store_miss(appid, language)
        self.save()
        return out

    def resolve_many(self, appids: Iterable[int], language: str,
                     allow_network: bool = True,
                     progress=None) -> Dict[int, str]:
        """批量取名字：先命中缓存，未命中的**并行**联网（可选）。

        并行很关键：串行时一个超时就是 5 秒，10 个游戏能等上一分钟；
        而且「取不到」现在也会记 3 天，不会每次扫描都重来一遍。
        """
        wanted = list(dict.fromkeys(int(a) for a in appids))
        result: Dict[int, str] = {}
        pending = []
        for appid in wanted:
            hit = self.cached(appid, language)
            if hit:
                result[appid] = hit
            elif not self.miss_recently(appid, language):
                pending.append(appid)

        if not pending or not allow_network:
            return result

        from concurrent.futures import ThreadPoolExecutor, as_completed

        done = 0
        with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(pending))) as pool:
            futures = {pool.submit(self.fetch_details, appid, language): appid
                       for appid in pending}
            for future in as_completed(futures):
                appid = futures[future]
                done += 1
                if progress:
                    progress(done, len(pending), appid)
                try:
                    details = future.result()
                except Exception:  # noqa: BLE001 单个失败不影响其它
                    details = {}
                name = str(details.get("name", "")) if isinstance(details, dict) else ""
                price = details.get("price") if isinstance(details, dict) else None
                if isinstance(price, dict) and price:
                    self.store_price(appid, price)      # 顺手把价格也存了
                if name:
                    self.store(appid, language, name)
                    result[appid] = name
                else:
                    self.store_miss(appid, language)
        self.save()
        return result
