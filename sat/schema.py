"""从 Steam 本地成就 schema 读取完整的成就定义。

Steam 客户端把每个 app 的统计/成就 schema 缓存在
``appcache/stats/UserGameStatsSchema_<appid>.bin``（二进制 KeyValues）。
这份缓存里**包含成就的多语言名称、描述、隐藏标记和图标哈希**，
因此可以完全离线地拿到中文成就文本与图标文件名。

结构::

    "<appid>"
    {
        "stats"
        {
            "1"                                  # 分组序号
            {
                "type"  "ACHIEVEMENTS"
                "bits"
                {
                    "0"                          # 成就序号，即 Steam 的显示顺序
                    {
                        "name"  "POST_SCENE_WALLPAPER"
                        "display"
                        {
                            "name" { "english" "...", "schinese" "..." }
                            "desc" { "english" "...", "schinese" "..." }
                            "hidden" 0
                            "icon" "7aaf59fd….jpg"
                            "icon_gray" "51a1d954….jpg"
                        }
                    }
                    ...
                }
            }
            "2" { "type" "INT" ... }             # 普通统计项
        }
        "version" "N"
        "gamename" "..."
    }

图标文件按哈希命名，可从 Steam 的 HTTP 缓存离线取到，
URL 形如 ``https://cdn.steamstatic.com/steamcommunity/public/images/apps/<appid>/<hash>``。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from . import vdf

__all__ = ["SchemaAchievement", "load_achievements", "LANGUAGE_CHAIN", "pick_language"]

# 语言回退顺序：优先简体中文，其次其它中文变体，最后英文
LANGUAGE_CHAIN = ("schinese", "sc_schinese", "tchinese", "english")

_SCHEMA_DIR = os.path.join("appcache", "stats")


@dataclass
class SchemaAchievement:
    index: int
    api_name: str = ""
    hidden: bool = False
    icon: str = ""
    icon_gray: str = ""
    names: Dict[str, str] = field(default_factory=dict)
    descriptions: Dict[str, str] = field(default_factory=dict)

    # -- 本地化取值 --------------------------------------------------------

    def name_for(self, language: str = "") -> str:
        return pick_language(self.names, language)

    def description_for(self, language: str = "") -> str:
        return pick_language(self.descriptions, language)

    @property
    def has_localization(self) -> bool:
        return bool(self.names)


def pick_language(mapping: Dict[str, str], language: str = "") -> str:
    """按 指定语言 → 中文链 → 任意非空值 的顺序取值。"""
    if not mapping:
        return ""
    if language:
        value = mapping.get(language)
        if value:
            return value
        # 客户端可能返回 "zh" 之类，做一次宽松匹配
        low = language.lower()
        for key, value in mapping.items():
            if value and (key.lower().startswith(low) or low.startswith(key.lower())):
                return value
    for key in LANGUAGE_CHAIN:
        value = mapping.get(key)
        if value:
            return value
    for value in mapping.values():
        if value:
            return value
    return ""


# --------------------------------------------------------------------------
# 解析
# --------------------------------------------------------------------------


def schema_path(steam_root: str, appid: int) -> str:
    return os.path.join(steam_root, _SCHEMA_DIR, f"UserGameStatsSchema_{appid}.bin")


def _as_language_map(node) -> Dict[str, str]:
    """把 {语言: 文本} 结构规整成纯 str 字典。"""
    if isinstance(node, str):
        return {"english": node} if node else {}
    if not isinstance(node, dict):
        return {}
    out: Dict[str, str] = {}
    for key, value in node.items():
        if isinstance(value, str) and value.strip():
            out[str(key)] = value
        elif isinstance(value, (int, float)) and str(value).strip():
            out[str(key)] = str(value)
    return out


def _parse_bit(index: int, node) -> Optional[SchemaAchievement]:
    if not isinstance(node, dict):
        return None
    api_name = node.get("name")
    if not isinstance(api_name, str) or not api_name:
        return None
    display = node.get("display")
    display = display if isinstance(display, dict) else {}

    hidden_raw = display.get("hidden", 0)
    try:
        hidden = int(hidden_raw) == 1
    except (TypeError, ValueError):
        hidden = str(hidden_raw).strip() in ("1", "true", "True")

    entry = SchemaAchievement(
        index=index,
        api_name=api_name,
        hidden=hidden,
        icon=str(display.get("icon", "") or ""),
        icon_gray=str(display.get("icon_gray", "") or display.get("icongray", "") or ""),
        names=_as_language_map(display.get("name")),
        descriptions=_as_language_map(display.get("desc") or display.get("description")),
    )
    if not entry.icon and api_name:
        entry.icon = ""
    return entry


def _collect_from_bits(bits, out: List[SchemaAchievement], ordinal: int) -> int:
    """按 bit 序号（数字序）追加，返回下一个可用序号。"""
    if not isinstance(bits, dict):
        return ordinal

    def sort_key(item):
        try:
            return (0, int(item[0]))
        except (TypeError, ValueError):
            return (1, str(item[0]))

    for key, node in sorted(bits.items(), key=sort_key):
        try:
            bit_index = int(key)
        except (TypeError, ValueError):
            bit_index = ordinal
        entry = _parse_bit(ordinal, node)
        if entry is not None:
            entry.index = ordinal
            entry.bit = bit_index  # type: ignore[attr-defined]
            out.append(entry)
            ordinal += 1
    return ordinal


def load_achievements(steam_root: str, appid: int, app_node=None) -> List[SchemaAchievement]:
    """读取该 app 的成就定义；没有本地 schema 时返回空列表。

    顺序与 Steam 客户端一致：先按 schema 里的分组出现顺序，
    组内再按 bit 序号数字序。
    """
    node = app_node
    if node is None:
        path = schema_path(steam_root, appid)
        if not os.path.isfile(path):
            return []
        try:
            with open(path, "rb") as fh:
                raw = fh.read()
        except OSError:
            return []
        try:
            parsed, _ = vdf.parse_binary(raw)
        except Exception:
            return []
        node = parsed.get(str(appid))
        if node is None:
            node = parsed
    if not isinstance(node, dict):
        return []

    out: List[SchemaAchievement] = []
    seen = set()
    ordinal = 0

    # 主布局：stats -> <group> -> {type: ACHIEVEMENTS, bits: {...}}
    stats = node.get("stats")
    if isinstance(stats, dict):
        for _group_key, group in stats.items():
            if not isinstance(group, dict):
                continue
            gtype = str(group.get("type", "")).upper()
            bits = group.get("bits")
            if gtype == "ACHIEVEMENTS" or (isinstance(bits, dict) and bits):
                before = len(out)
                ordinal = _collect_from_bits(bits, out, ordinal)
                for entry in out[before:]:
                    seen.add(entry.api_name)

    # 兼容布局：顶层直接挂 achievements
    legacy = node.get("achievements")
    if isinstance(legacy, dict):
        before = len(out)
        ordinal = _collect_from_bits(legacy, out, ordinal)
        for entry in out[before:]:
            if entry.api_name in seen:
                out.remove(entry)
                ordinal -= 1
            else:
                seen.add(entry.api_name)

    for position, entry in enumerate(out):
        entry.index = position
    return out
