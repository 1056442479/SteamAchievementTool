"""从 appinfo.vdf 提取本地化游戏名（语言分组启发式）。

真正的 ``common.name_localized`` 在文件里表现为**一组连续条目**：
同一个英文前缀、不同的语言索引（japanese / schinese / tchinese / koreana / thai …）。
DLC、物品名那种零散条目不会形成这种分组，据此过滤掉假阳性。
"""

from __future__ import annotations

import os
import re
import struct
from typing import Dict, List, Optional, Tuple

__all__ = ["load_localized_names", "lookup", "has_cjk", "split_prefixed",
           "looks_like_title", "cjk_core"]

_SEPARATORS = (" / ", "／", "：", ": ", " - ")
_LANGS = ("schinese", "sc_schinese", "tchinese", "japanese", "koreana", "thai",
          "english", "russian", "german", "french", "spanish", "latam",
          "portuguese", "brazilian", "italian", "polish", "turkish",
          "vietnamese", "ukrainian", "czech", "dutch", "finnish", "hungarian",
          "norwegian", "romanian", "swedish", "danish", "greek", "bulgarian",
          "arabic", "indonesian")
_GROUP_WINDOW = 3000      # 同组条目的最大字节跨度
_MIN_GROUP_LANGS = 3      # 至少出现这么多种语言才算真分组


def has_cjk(text: str) -> bool:
    return any("\u4e00" <= ch <= "\u9fff" for ch in text or "")


# DLC / 道具名几乎都带这些符号；真正的游戏标题不会有
_BAD_TITLE_CHARS = set('“”‘’「」『』（）()【】[]{}<>/\\|*·•、,，.。!！?？—+&#@$%^~`"\'')
_TITLE_MAX_LEN = 48


_ASCII_RUN = re.compile(r"[A-Za-z0-9][A-Za-z0-9\s'’\":.\-–—_/]*")


def cjk_core(text: str) -> str:
    """从中英混排的本地化串里取出中文部分（仅在整串实在不像标题时兜底用）。

    例：``"Wallpaper Engine - 编辑器扩展"`` → ``"编辑器扩展"``。
    """
    if not text:
        return ""
    best = ""
    for part in _ASCII_RUN.split(text):
        part = part.strip(" \t-–—:：·•/|")
        if has_cjk(part) and len(part) > len(best):
            best = part
    if best:
        return best
    stripped = text.strip()
    return stripped if has_cjk(stripped) else ""


def looks_like_title(text: str) -> bool:
    """判断一个本地化串像不像**游戏标题**。

    Steam 的本地化名**不保证纯中文**，``鬼武者 Way of the Sword`` 就是官方写法，
    所以这里允许中英混排：只要含中文、长度合理、没有描述性符号即可。
    宁可退回过英文名，也不要把 DLC / 道具名当成游戏名显示出去。
    """
    if not text:
        return False
    stripped = text.strip()
    if not (1 < len(stripped) <= _TITLE_MAX_LEN):
        return False
    if not has_cjk(stripped):
        return False
    if "\n" in stripped or "\t" in stripped:
        return False
    return not any(ch in _BAD_TITLE_CHARS for ch in stripped)


def split_prefixed(value: str) -> Tuple[str, str]:
    """把 "English / 本地化名" 拆成 (english, localized)；拆不开返回 ("", value)。"""
    if not value:
        return "", ""
    for sep in _SEPARATORS:
        idx = value.rfind(sep)
        if idx <= 0:
            continue
        head = value[:idx].strip()
        tail = value[idx + len(sep):].strip()
        # 英文前缀本身不能含中文，本地化名必须含中文
        if head and tail and not has_cjk(head) and has_cjk(tail):
            return head, tail
    return "", value.strip()


def _norm(text: str) -> str:
    return "".join(ch for ch in (text or "").lower() if ch.isalnum())


def _string_pool(raw: bytes) -> List[str]:
    if len(raw) < 16 or struct.unpack_from("<I", raw, 0)[0] != 0x07564429:
        return []
    offset = struct.unpack_from("<Q", raw, 8)[0]
    if not (0 < offset < len(raw)):
        return []
    try:
        count = struct.unpack_from("<I", raw, offset)[0]
    except struct.error:
        return []
    if not (0 < count < 200000):
        return []
    pos = offset + 4
    out: List[str] = []
    for _ in range(count):
        try:
            end = raw.index(b"\x00", pos)
        except ValueError:
            break
        out.append(raw[pos:end].decode("utf-8", "replace"))
        pos = end + 1
    return out


def _collect_entries(raw: bytes, lang_index: Dict[int, str]) -> List[Tuple[int, str, str, str]]:
    """扫描出所有 (偏移, 语言, 英文前缀, 本地化名)。"""
    entries: List[Tuple[int, str, str, str]] = []
    for idx, lang in lang_index.items():
        needle = b"\x01" + struct.pack("<I", idx)
        start = 0
        while True:
            pos = raw.find(needle, start)
            if pos < 0:
                break
            start = pos + 1
            begin = pos + len(needle)
            end = raw.find(b"\x00", begin)
            if end < 0 or end - begin > 300:
                continue
            try:
                value = raw[begin:end].decode("utf-8")
            except UnicodeDecodeError:
                continue
            english, localized = split_prefixed(value)
            if english and localized:
                entries.append((pos, lang, english, localized))
    entries.sort(key=lambda e: e[0])
    return entries


def _collect_name_localized(raw: bytes, pool: List[str],
                            lang_index: Dict[int, str]) -> List[Tuple[int, str, str, str]]:
    """从 `name_localized` 对象里取值，并归属到具体 app。

    文件里的结构是::

        ... "name" "Another Crab's Treasure" ...      普通 name 键
        00 f1 02 00 00                                类型=object + 键索引 753 = name_localized
        01 c1 01 00 00 "蟹蟹寻宝奇遇"        00        类型=string + 语言索引
        01 c2 01 00 00 "蟹蟹寻宝奇遇"        00
        08                                            对象结束

    ⚠️ 关键点：**值不一定带英文前缀**。Palworld 是 ``"Palworld / 幻兽帕鲁"``，
    而 Another Crab's Treasure 直接就是 ``"蟹蟹寻宝奇遇"``。
    早期版本要求必须有前缀才能归属，导致后一类整条被丢掉。

    这里改成用**最近的前置 `name` 键**来归属——同一 app 的 KV 块里，
    `common.name` 距离 `name_localized` 只有几十到几百字节，非常可靠。
    """
    try:
        nl_index = pool.index("name_localized")
        name_index = pool.index("name")
    except ValueError:
        return []

    # 所有 name 键的值 → 用于归属
    name_positions: List[Tuple[int, str]] = []
    name_marker = b"\x01" + struct.pack("<I", name_index)
    cursor = 0
    while True:
        pos = raw.find(name_marker, cursor)
        if pos < 0:
            break
        cursor = pos + 1
        begin = pos + len(name_marker)
        end = raw.find(b"\x00", begin)
        if 0 <= end - begin <= 160:
            try:
                name_positions.append((pos, raw[begin:end].decode("utf-8")))
            except UnicodeDecodeError:
                pass

    def nearest_name(pos: int) -> str:
        """最近的前置 name 值（限 1500 字节内，避免跨 app 误归属）。"""
        best = ""
        best_pos = -1
        for npos, value in name_positions:
            if npos < pos and npos > best_pos:
                best_pos = npos
                best = value
        if best_pos < 0 or pos - best_pos > 1500:
            return ""
        return best.strip()

    marker = b"\x00" + struct.pack("<I", nl_index)
    out: List[Tuple[int, str, str, str]] = []
    start = 0
    while True:
        pos = raw.find(marker, start)
        if pos < 0:
            break
        start = pos + 1
        owner = nearest_name(pos)
        if not owner:
            continue
        cursor = pos + len(marker)
        for _ in range(128):
            if cursor >= len(raw):
                break
            vtype = raw[cursor]
            cursor += 1
            if vtype == 0x08:
                break
            if vtype != 0x01 or cursor + 4 > len(raw):
                break
            key_idx = struct.unpack_from("<I", raw, cursor)[0]
            cursor += 4
            end = raw.find(b"\x00", cursor)
            if end < 0:
                break
            value = raw[cursor:end]
            cursor = end + 1
            lang = lang_index.get(key_idx)
            if not lang:
                continue
            try:
                text = value.decode("utf-8")
            except UnicodeDecodeError:
                continue
            # 只剥掉 "English / 本地化名" 这种前缀；**不做中文截断** ——
            # Steam 给什么就显示什么（"鬼武者 Way of the Sword" 是官方中文名）
            _english, localized = split_prefixed(text)
            if localized:
                out.append((pos, _norm(owner), lang, localized))
    return out


def load_localized_names(steam_root: str, prefer=("schinese", "sc_schinese", "tchinese")
                         ) -> Dict[str, str]:
    """返回 {归一化英文名: 本地化名}。"""
    path = os.path.join(steam_root, "appcache", "appinfo.vdf")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return {}

    pool = _string_pool(raw)
    if not pool:
        return {}
    lang_index = {}
    for name in _LANGS:
        try:
            lang_index[pool.index(name)] = name
        except ValueError:
            continue
    if not lang_index:
        return {}

    # 同一前缀可能有多个对象（本体 + 各 DLC）。appinfo 按 appid 升序，
    # 因此对「前缀 + 语言」只保留**文件中最靠前**的那条。
    best: Dict[Tuple[str, str], Tuple[int, str]] = {}
    for pos, key, lang, localized in _collect_name_localized(raw, pool, lang_index):
        if not key or not looks_like_title(localized):
            continue
        slot = (key, lang)
        if slot not in best or pos < best[slot][0]:
            best[slot] = (pos, localized)

    result: Dict[str, str] = {}
    for key in {k for k, _lang in best}:
        for want in prefer:
            hit = best.get((key, want))
            if hit:
                result[key] = hit[1]
                break
    return result


def ufs_for_appids(steam_root: str, appids: Iterable[int]) -> Dict[int, bool]:
    """按 **appid** 判断有没有 Steam 云存档（ufs）配置。

    为什么不按游戏名找：``name`` 与 ``name_localized`` 的距离可能超过归属上限
    （Hades II 就是），名字归属会失败；而 appid 的字节就出现在每个 app 块的开头，
    从它往后扫一整个块（40KB）最可靠 —— ufs 无论排在 name_localized 前后都在块内。
    """
    path = os.path.join(steam_root, "appcache", "appinfo.vdf")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return {}
    pool = _string_pool(raw)
    if not pool:
        return {}
    try:
        ufs_index = pool.index("ufs")
    except ValueError:
        return {}
    marker = b"\x00" + struct.pack("<I", ufs_index)
    window = 40000
    out: Dict[int, bool] = {}
    for appid in appids:
        start = raw.find(struct.pack("<I", int(appid)))
        if start < 0:
            continue
        out[int(appid)] = raw.find(marker, start, min(len(raw), start + window)) >= 0
    return out


def load_ufs_flags(steam_root: str) -> Dict[str, bool]:
    """返回 {归一化英文名: 是否带 Steam 云存档配置}。

    云存档（Steam Cloud / User File System）在 appinfo.vdf 里就是一个 ``ufs`` 对象，
    位置紧跟在同一个 app 的 ``common.name_localized`` 之后。于是：先按既有逻辑定位
    每个 app 的 ``name_localized`` 偏移，再往后扫一小段找 ``ufs`` 键即可。
    """
    path = os.path.join(steam_root, "appcache", "appinfo.vdf")
    if not os.path.isfile(path):
        return {}
    try:
        with open(path, "rb") as fh:
            raw = fh.read()
    except OSError:
        return {}
    pool = _string_pool(raw)
    if not pool:
        return {}
    lang_index = {}
    for name in _LANGS:
        try:
            lang_index[pool.index(name)] = name
        except ValueError:
            continue
    if not lang_index:
        return {}
    try:
        ufs_index = pool.index("ufs")
    except ValueError:
        return {}
    marker = b"\x00" + struct.pack("<I", ufs_index)
    # ⚠️ ufs 与 name_localized 的**先后顺序不固定**（实测 Hades II 的 ufs 在
    # name_localized 之前 7.5KB，Palworld 在其后 5.3KB），所以前后都要看。
    radius = 16000

    first_pos: Dict[str, int] = {}
    for pos, key, _lang, _localized in _collect_name_localized(raw, pool, lang_index):
        if key and (key not in first_pos or pos < first_pos[key]):
            first_pos[key] = pos
    return {key: raw.find(marker, max(0, pos - radius), min(len(raw), pos + radius)) >= 0
            for key, pos in first_pos.items()}


def lookup_ufs(flags: Dict[str, bool], game_name: str, installdir: str = "") -> Optional[bool]:
    for candidate in (game_name, installdir):
        key = _norm(candidate)
        if key and key in flags:
            return flags[key]
    return None


def lookup(names: Dict[str, str], game_name: str, installdir: str = "") -> Optional[str]:
    for candidate in (game_name, installdir):
        key = _norm(candidate)
        if key and key in names:
            return names[key]
    return None
