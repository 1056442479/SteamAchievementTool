"""小黑盒（xiaoheihe）价格源。

国内直连即可访问，**不需要给 Steam 挂加速**，用来补「国区价格」和中文名。

用到的接口（页面 https://xiaoheihe.cn/app/topic/game/pc/<appid> 背后调的就是它）::

    https://api.xiaoheihe.cn/game/web/get_game_detail/?appid=<appid>

响应里 ``result.heybox_price`` 是价格，单位是**千分之一元**（coin）::

    "heybox_price": {
        "original_coin": 108000,     # 原价 ¥108
        "cost_coin": 75600,          # 折后 ¥75.60
        "discount": 30,              # 折扣百分比
        "is_lowest": 0, "new_lowest": 0
    }

``result.name`` 是中文名（如「幻兽帕鲁」），所以拿不到 Steam 商店接口时也能用它兜底。
接口是第三方非官方的，字段哪天变了就静默降级（返回空），不影响其它功能。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.parse
import urllib.request
from typing import Dict, Iterable, List, Optional

__all__ = ["API", "fetch_detail", "fetch_many", "parse_detail", "price_text"]

API = "https://api.xiaoheihe.cn/game/web/get_game_detail/"
TIMEOUT = 6.0
MAX_WORKERS = 5
_UA = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                   "(KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept": "application/json, text/plain, */*",
    "Referer": "https://xiaoheihe.cn/",
}


def _fmt(coin: int) -> str:
    """coin（千分之一元）→ 价格文本：108000 → ¥108，75600 → ¥75.60。"""
    if not coin:
        return ""
    value = coin / 1000.0
    if abs(value - round(value)) < 0.005:
        return f"¥{int(round(value))}"
    return f"¥{value:.2f}"


def price_text(coin: int) -> str:
    return _fmt(int(coin or 0))


def parse_detail(payload: dict) -> Dict[str, object]:
    """把接口响应解析成 ``{"name": 中文名, "price": {...}}``。"""
    if not isinstance(payload, dict):
        return {}
    node = payload.get("result")
    if not isinstance(node, dict):
        return {}
    out: Dict[str, object] = {}

    name = node.get("name")
    if isinstance(name, str) and name.strip():
        out["name"] = name.strip()

    # 图床地址（国内直连）：优先主题图，其次 Steam 的 header
    topic = node.get("topic_detail")
    if isinstance(topic, dict) and isinstance(topic.get("pic_url"), str):
        out["image"] = topic["pic_url"]
    elif isinstance(node.get("image"), str):
        out["image"] = node["image"]

    price = node.get("heybox_price")
    if isinstance(price, dict):
        try:
            cost = int(price.get("cost_coin") or 0)
            original = int(price.get("original_coin") or 0)
            discount = int(price.get("discount") or 0)
        except (TypeError, ValueError):
            cost = original = discount = 0
        final = cost or original
        if final:
            entry: Dict[str, object] = {
                "currency": "CNY",
                "final": final,
                "final_text": _fmt(final),
                "source": "xiaoheihe",
            }
            if original and original != final:
                entry["initial"] = original
                entry["initial_text"] = _fmt(original)
            if discount:
                entry["discount"] = discount
            out["price"] = entry
        elif original == 0 and cost == 0 and price.get("style"):
            out["price"] = {"free": True, "source": "xiaoheihe"}
    return out


def _open(url: str, timeout: float, proxy: str = "") -> Optional[bytes]:
    handlers: List[urllib.request.BaseHandler] = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        handlers.append(urllib.request.ProxyHandler())
    opener = urllib.request.build_opener(*handlers)
    request = urllib.request.Request(url, headers=_UA)
    try:
        with opener.open(request, timeout=timeout) as response:
            return response.read()
    except (urllib.error.URLError, OSError, ValueError):
        return None


def fetch_detail(appid: int, timeout: float = TIMEOUT, proxy: str = "") -> Dict[str, object]:
    """取一个游戏的价格/中文名；失败返回空字典。"""
    url = f"{API}?{urllib.parse.urlencode({'appid': int(appid)})}"
    raw = _open(url, timeout, proxy)
    if not raw:
        return {}
    try:
        payload = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        return {}
    return parse_detail(payload)


def fetch_many(appids: Iterable[int], timeout: float = TIMEOUT, proxy: str = "",
               progress=None) -> Dict[int, Dict[str, object]]:
    """并行取多个游戏；返回 {appid: {"name":..., "price":...}}。"""
    wanted = list(dict.fromkeys(int(a) for a in appids))
    out: Dict[int, Dict[str, object]] = {}
    if not wanted:
        return out

    from concurrent.futures import ThreadPoolExecutor, as_completed

    done = 0
    with ThreadPoolExecutor(max_workers=min(MAX_WORKERS, len(wanted))) as pool:
        futures = {pool.submit(fetch_detail, appid, timeout, proxy): appid
                   for appid in wanted}
        for future in as_completed(futures):
            appid = futures[future]
            done += 1
            if progress:
                progress(done, len(wanted), appid)
            try:
                detail = future.result()
            except Exception:  # noqa: BLE001 单个失败不影响其它
                detail = {}
            if detail:
                out[appid] = detail
    return out
