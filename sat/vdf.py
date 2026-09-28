"""Valve Data Format (KeyValues) 解析器。

提供两种格式的解析：
  * 文本 VDF   —— libraryfolders.vdf / loginusers.vdf / appmanifest_*.acf
  * 二进制 KV  —— appcache/stats/*.bin 等二进制 KeyValues

两者都返回嵌套 dict，叶子节点为 str / int / float。
"""

from __future__ import annotations

import struct
from typing import Any, Dict, Iterator, Tuple

__all__ = ["VDFError", "parse_text", "parse_binary", "load_text", "load_binary"]


class VDFError(Exception):
    """VDF 解析失败。"""


# --------------------------------------------------------------------------
# 文本 VDF
# --------------------------------------------------------------------------

_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"'}


def _tokenize(text: str) -> Iterator[Tuple[str, str]]:
    """把文本 VDF 切成 (类型, 值) 流。类型为 'STR' / '{' / '}'。"""
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in " \t\r\n\ufeff":
            i += 1
            continue
        # 注释
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            j = text.find("\n", i)
            i = n if j < 0 else j + 1
            continue
        if c in "{}":
            yield (c, c)
            i += 1
            continue
        if c == '"':
            i += 1
            buf = []
            while i < n:
                ch = text[i]
                if ch == "\\" and i + 1 < n:
                    nxt = text[i + 1]
                    buf.append(_ESCAPES.get(nxt, nxt))
                    i += 2
                    continue
                if ch == '"':
                    i += 1
                    break
                buf.append(ch)
                i += 1
            yield ("STR", "".join(buf))
            continue
        # 裸 token（容错：标准 VDF 不允许，但实际文件里偶有出现）
        j = i
        while j < n and text[j] not in ' \t\r\n{}"':
            j += 1
        if j == i:
            i += 1
            continue
        yield ("STR", text[i:j])
        i = j


def parse_text(text: str) -> Dict[str, Any]:
    """解析文本 VDF，返回嵌套 dict。"""
    tokens = _tokenize(text)
    try:
        kind, key = next(tokens)
    except StopIteration:
        return {}
    if kind != "STR":
        raise VDFError("VDF 必须以键名开头")

    # 根键之后必须紧跟 '{'，其内部内容才是真正的根对象
    for next_kind, _value in tokens:
        if next_kind == "{":
            body, _closed = _parse_object(tokens)
            return {key: body}
        raise VDFError(f"根键 {key!r} 之后应为 '{{'，实际为 {next_kind!r}")
    raise VDFError(f"根键 {key!r} 之后没有对象体")


def _parse_object(tokens: Iterator[Tuple[str, str]]) -> Tuple[Dict[str, Any], bool]:
    """解析一个对象体，直到遇到匹配的 '}'。"""
    obj: Dict[str, Any] = {}
    pending_key = None
    for kind, value in tokens:
        if kind == "}":
            return obj, True
        if kind == "{":
            if pending_key is None:
                # 容错：跳过孤立的 '{'
                continue
            child, _closed = _parse_object(tokens)
            obj[pending_key] = child
            pending_key = None
            continue
        # STR
        if pending_key is None:
            pending_key = value
        else:
            obj[pending_key] = value
            pending_key = None
    return obj, False


def load_text(path: str, encoding: str = "utf-8") -> Dict[str, Any]:
    """读取并解析文本 VDF 文件；文件不存在或无法解码时返回空 dict。"""
    try:
        with open(path, "r", encoding=encoding, errors="replace") as fh:
            raw = fh.read()
    except OSError:
        return {}
    try:
        return parse_text(raw)
    except VDFError:
        return {}


# --------------------------------------------------------------------------
# 二进制 KeyValues
# --------------------------------------------------------------------------

_TYPE_NONE = 0x00
_TYPE_STRING = 0x01
_TYPE_INT32 = 0x02
_TYPE_FLOAT32 = 0x03
_TYPE_POINTER = 0x04
_TYPE_WIDESTRING = 0x05
_TYPE_COLOR = 0x06
_TYPE_UINT64 = 0x07
_TYPE_END = 0x08
_TYPE_INT64 = 0x0A
_TYPE_END_ALT = 0x0B


def parse_binary(data: bytes, offset: int = 0) -> Tuple[Dict[str, Any], int]:
    """解析二进制 KeyValues，返回 (dict, 结束偏移)。"""
    return _parse_bin_object(data, offset)


def _read_cstr(data: bytes, offset: int) -> Tuple[str, int]:
    end = data.index(b"\x00", offset)
    return data[offset:end].decode("utf-8", "replace"), end + 1


def _read_wstr(data: bytes, offset: int) -> Tuple[str, int]:
    start = offset
    n = len(data)
    while offset + 1 < n and data[offset : offset + 2] != b"\x00\x00":
        offset += 2
    return data[start:offset].decode("utf-16-le", "replace"), offset + 2


def _skip_value(data: bytes, offset: int, vtype: int) -> int:
    if vtype in (_TYPE_INT32, _TYPE_FLOAT32, _TYPE_POINTER, _TYPE_COLOR):
        return offset + 4
    if vtype in (_TYPE_UINT64, _TYPE_INT64):
        return offset + 8
    if vtype == _TYPE_STRING:
        return data.index(b"\x00", offset) + 1
    if vtype == _TYPE_WIDESTRING:
        n = len(data)
        while offset + 1 < n and data[offset : offset + 2] != b"\x00\x00":
            offset += 2
        return offset + 2
    return offset


def _parse_bin_object(data: bytes, offset: int) -> Tuple[Dict[str, Any], int]:
    out: Dict[str, Any] = {}
    while offset < len(data):
        vtype = data[offset]
        offset += 1
        if vtype in (_TYPE_END, _TYPE_END_ALT):
            return out, offset
        key, offset = _read_cstr(data, offset)
        if vtype == _TYPE_NONE:
            child, offset = _parse_bin_object(data, offset)
            out[key] = child
        elif vtype == _TYPE_STRING:
            val, offset = _read_cstr(data, offset)
            out[key] = val
        elif vtype == _TYPE_WIDESTRING:
            val, offset = _read_wstr(data, offset)
            out[key] = val
        elif vtype == _TYPE_INT32:
            out[key] = struct.unpack_from("<i", data, offset)[0]
            offset += 4
        elif vtype == _TYPE_FLOAT32:
            out[key] = struct.unpack_from("<f", data, offset)[0]
            offset += 4
        elif vtype == _TYPE_UINT64:
            out[key] = struct.unpack_from("<Q", data, offset)[0]
            offset += 8
        elif vtype == _TYPE_INT64:
            out[key] = struct.unpack_from("<q", data, offset)[0]
            offset += 8
        elif vtype in (_TYPE_POINTER, _TYPE_COLOR):
            out[key] = struct.unpack_from("<i", data, offset)[0]
            offset += 4
        else:
            # 未知类型：放弃剩余解析，返回已解析内容，避免抛异常毁掉整条链路
            return out, len(data)
    return out, offset


def load_binary(path: str) -> Dict[str, Any]:
    """读取并解析二进制 KeyValues 文件；失败返回空 dict。"""
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return {}
    try:
        obj, _ = parse_binary(data)
        return obj
    except Exception:
        return {}
