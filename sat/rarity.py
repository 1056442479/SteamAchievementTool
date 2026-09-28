"""稀有成就：全球解锁率抓取 + 稀有判定 + 金光配色（对齐 Steam 客户端）。

## 规则和配色是哪来的

不是拍脑袋定的，是从**本机 Steam 客户端自己的前端资源**里挖出来的
（``D:\\Steam\\steamui``，2026-09-27 实测）：

* **稀有阈值 10%** —— ``steamui/chunk~2dcc5aaf7.js`` 里成就图标组件的判定函数：

      function W(e, t) { return e && void 0 !== t && t < L }      // 同模块 L = 10

  ``e`` 是「是否已解锁」（``bAchieved``），``t`` 是「全球解锁率」（``flAchieved``）。
  也就是说 **只有「你已经解锁了」且「全球不到 10% 的人有」的成就才发光** ——
  它展示的是「你拿到的东西有多稀罕」，不是单纯的低解锁率。

* **图标金晕**（``Icon`` + ``IconGlow``）：

      box-shadow: 0 0 2px 1px rgba(255,184,78,.6), 0 0 16px 1px rgba(255,184,78,.4)

* **旋转流光**（``RareAchievementIconGlow``，罩在图标后面，溢出 10px）：

      background: repeating-conic-gradient(
          rgba(255,217,0,.178) 0%, rgba(255,184,78,0) 6%, rgba(255,217,0,.178) 10%,
          rgb(255,184,78) 26%, rgba(255,217,0,.178) 35%, rgb(255,184,78) 40%,
          rgba(255,217,0,.178) 60%, rgb(255,184,78) 82%, rgba(255,217,0,.178) 100%);
      animation: rotate 6s linear infinite;          /* 内层：快、正转 */
      mix-blend-mode: overlay;

  外层容器 ``RareAchievementIconGlowContainer`` 是同一个关键帧但
  ``18s`` + ``animation-direction: reverse``（慢、反转），并叠一张 mask 纹理，
  于是看起来像一层缓慢翻滚的金色云光。

* **稀有百分比文字** ``RareLabel``：#e4a74a

* Steam 还留了两个「别动」的开关：``RareAchievementNoAnimation`` 与
  ``LowPerfMode``（把 ``animation-duration`` 设成 0）。本工具对应
  ``config.json`` 里的 ``rare_animation``。

## 数据来源

公开 Web API，不需要 key：

    https://api.steampowered.com/ISteamUserStats/GetGlobalAchievementPercentagesForApp/v2/?gameid=<appid>

返回 ``achievementpercentages.achievements[] = {name, percent}``，注意
**percent 是字符串**（"92.4"），要自己转 float。解锁率变化很慢，缓存 7 天。
"""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
import urllib.request
from typing import Dict, Optional

__all__ = [
    "RARE_THRESHOLD", "GOLD_CORE", "GOLD_GLOW", "GOLD_TEXT", "GOLD_DIM",
    "is_rare", "is_rare_percent", "RarityStore", "percent_text",
]

# -- 取自 Steam 客户端（见模块 docstring）----------------------------------

RARE_THRESHOLD = 10.0              # 全球解锁率低于这个值才算稀有（Valve: L = 10）
GOLD_CORE = (255, 217, 0)          # rgba(255, 217, 0)  —— 光晕内侧的高光金
GOLD_GLOW = (255, 184, 78)         # rgb(255, 184, 78)  —— 金晕主体
GOLD_TEXT = "#e4a74a"              # RareLabel 文字色（已获得的稀有成就）
GOLD_DIM = "#8a6a2f"               # 暗金：稀有但**还没拿到**，只标解锁率不加边框

API_URL = ("https://api.steampowered.com/ISteamUserStats/"
           "GetGlobalAchievementPercentagesForApp/v2/?gameid={appid}")
CACHE_NAME = "raritycache.json"
CACHE_TTL = 60 * 60 * 24 * 7       # 成功：7 天（解锁率变得很慢）
MISS_TTL = 60 * 60 * 6             # 失败：6 小时后再试，别每次都白等超时
_ATTEMPTS = 3                      # 这个接口在本机实测 6 次里只成功 1 次，得多试
_TIMEOUT = 4.0                     # 注意 urllib 的超时是**每个 socket 操作**的，
                                   # 实际总耗时会比它长，所以别设太大
_UA = {"User-Agent": "SteamAchieveTool/1.0"}


def is_rare(achieved: bool, percent: Optional[float]) -> bool:
    """Valve 的原文判定：``achieved && percent !== undefined && percent < 10``。

    只管「要不要加金色边框」—— 必须是**你已经拿到**的稀有成就。
    """
    if not achieved:
        return False
    return is_rare_percent(percent)


def is_rare_percent(percent: Optional[float]) -> bool:
    """只看全球解锁率够不够低（不管你有没有解锁）。

    「稀有成就」这个筛选项用它 —— 筛选是给你**浏览**用的，
    「我还没拿到的稀有成就」同样属于稀有成就，值得能筛出来。
    金色边框仍然只给 ``is_rare()`` 为真的那些（Steam 的规则）。
    """
    if percent is None:
        return False
    try:
        value = float(percent)
    except (TypeError, ValueError):
        return False
    if value < 0:                  # -1 = 拿不到数据，不算稀有
        return False
    return value < RARE_THRESHOLD


def percent_text(percent: Optional[float]) -> str:
    """给界面用：``8.4%``。取不到返回空串。"""
    if percent is None:
        return ""
    try:
        value = float(percent)
    except (TypeError, ValueError):
        return ""
    if value < 0:
        return ""
    return f"{value:.1f}%"


class RarityStore:
    """全球解锁率的抓取与磁盘缓存（``raritycache.json``）。

    线程安全：``get()`` 可能被多个后台线程同时调用（并发补图标那套），
    内部用一把锁保护缓存字典和落盘。
    """

    def __init__(self, tool_root: str, proxy: str = "", timeout: float = _TIMEOUT):
        self.root = os.path.abspath(tool_root)
        self.path = os.path.join(self.root, CACHE_NAME)
        self.proxy = (proxy or "").strip()
        self.timeout = timeout
        self._lock = threading.Lock()
        self._cache: Dict[str, Dict[str, object]] = self._load()
        self._opener = self._build_opener()

    # -- 网络 --------------------------------------------------------------

    def _build_opener(self):
        handlers = []
        if self.proxy:
            handlers.append(urllib.request.ProxyHandler(
                {"http": self.proxy, "https": self.proxy}))
        else:
            handlers.append(urllib.request.ProxyHandler())      # 跟随系统设置
        return urllib.request.build_opener(*handlers)

    def fetch(self, appid: int) -> Optional[Dict[str, float]]:
        """联网取一个游戏的全球解锁率；失败返回 None。

        这个接口在国内直连很不稳（实测 6 次里成功 1 次，每次 10 秒上下），
        所以**重试几次**再放弃；都失败就返回 None，由调用方按``MISS_TTL``冷却。
        """
        url = API_URL.format(appid=int(appid))
        raw = None
        for _ in range(_ATTEMPTS):
            request = urllib.request.Request(url, headers=_UA)
            try:
                with self._opener.open(request, timeout=self.timeout) as response:
                    raw = response.read()
            except (urllib.error.URLError, OSError, ValueError):
                continue
            if raw:
                break
        if not raw:
            return None
        try:
            payload = json.loads(raw.decode("utf-8", "replace"))
            rows = payload["achievementpercentages"]["achievements"]
        except (ValueError, KeyError, TypeError):
            return None
        out: Dict[str, float] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            name = str(row.get("name") or "")
            if not name:
                continue
            try:
                out[name] = float(row.get("percent"))
            except (TypeError, ValueError):
                continue
        return out

    # -- 缓存 --------------------------------------------------------------

    def _load(self) -> Dict[str, Dict[str, object]]:
        try:
            with open(self.path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def save(self) -> None:
        with self._lock:
            payload = dict(self._cache)
        tmp = self.path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def cached(self, appid: int, max_age: Optional[float] = None) -> Optional[Dict[str, float]]:
        """缓存里的解锁率（不看当初成没成功）；``max_age`` 给定时过期返回 None。"""
        entry = self._cache.get(str(appid))
        if not isinstance(entry, dict):
            return None
        if max_age is not None:
            try:
                age = time.time() - float(entry.get("at") or 0)
            except (TypeError, ValueError):
                return None
            # 用 >= 而不是 >：Windows 上 time.time() 的粒度约 15ms，
            # 刚写完就读可能拿到 age == 0.0，那样 max_age=0（要求「一律过期」）会失效。
            if age >= max_age:
                return None
        return self._pct_of(entry)

    @staticmethod
    def _pct_of(entry) -> Dict[str, float]:
        if not isinstance(entry, dict):
            return {}
        pct = entry.get("pct")
        if not isinstance(pct, dict):
            return {}
        out: Dict[str, float] = {}
        for name, value in pct.items():
            try:
                out[str(name)] = float(value)
            except (TypeError, ValueError):
                continue
        return out

    def needs_refresh(self, appid: int) -> bool:
        """要不要再去联网取一次。

        成功的缓存放 ``CACHE_TTL``（7 天），**失败的放 ``MISS_TTL``（6 小时）**。
        以前这里用同一个 7 天判断，于是网络抽风失败一次，就会把「什么都没有」
        当成新鲜结果缓存七天 —— 那七天里稀有金光永远不会出现。
        """
        entry = self._cache.get(str(appid))
        if not isinstance(entry, dict):
            return True
        try:
            age = time.time() - float(entry.get("at") or 0)
        except (TypeError, ValueError):
            return True
        return age > (CACHE_TTL if entry.get("ok") else MISS_TTL)

    def store(self, appid: int, percents: Optional[Dict[str, float]],
              ok: bool = True) -> None:
        with self._lock:
            self._cache[str(appid)] = {"at": time.time(), "ok": bool(ok),
                                       "pct": percents or {}}
        self.save()

    # -- 对外 --------------------------------------------------------------

    def get(self, appid: int, allow_network: bool = True) -> Dict[str, float]:
        """拿一个游戏的全球解锁率：新鲜缓存优先，过期/没有就联网，再不行用旧缓存。

        返回 ``{api_name: percent}``；实在没有就是空字典（界面照常工作，
        只是不显示稀有金光）。
        """
        entry = self._cache.get(str(appid))
        if not self.needs_refresh(appid):
            return self._pct_of(entry)
        stale = self._pct_of(entry)
        if allow_network:
            fetched = self.fetch(appid)
            if fetched is not None:
                # 空字典也算**成功**（有些试玩版/工具确实没有成就数据），
                # 所以必须用 ok 标记跟「压根没取到」区分开
                self.store(appid, fetched, ok=True)
                return fetched
            self.store(appid, stale, ok=False)
        return stale

    def build_map(self, appid: int, allow_network: bool = True) -> Dict[str, float]:
        """``get()`` 的包装：顺手剔除内部哨兵键。"""
        data = self.get(appid, allow_network=allow_network)
        return {k: v for k, v in data.items() if k != "__none__"}
