"""轻量配置与探测结果缓存（JSON，存放在工具目录下）。"""

from __future__ import annotations

import json
import os
import tempfile
import time
from typing import Any, Dict, List, Optional

__all__ = ["Store"]

CONFIG_NAME = "config.json"
CACHE_NAME = "probe_cache.json"

# 提升此值会让旧的探测/风险缓存整体失效。
# v2：修复了同进程切换 appid 不生效导致的「所有游戏成就都一样」的脏缓存。
CACHE_VERSION = 2


class Store:
    def __init__(self, root: str):
        self.root = os.path.abspath(root)
        os.makedirs(self.root, exist_ok=True)
        self.config_path = os.path.join(self.root, CONFIG_NAME)
        self.cache_path = os.path.join(self.root, CACHE_NAME)
        self.config: Dict[str, Any] = self._load(self.config_path)
        # 语言选择功能已经移除（成就文本固定简体中文），清掉旧配置里的残留键
        if self.config.pop("language", None) is not None:
            self.save_config()
        self.cache: Dict[str, Any] = self._load(self.cache_path)
        if self.cache.get("__version__") != CACHE_VERSION:
            # 旧版本写过错误的探测结果，直接丢弃，避免继续显示错数据
            self.cache = {"__version__": CACHE_VERSION}
            self._save(self.cache_path, self.cache)

    # -- 基础 IO -----------------------------------------------------------

    @staticmethod
    def _load(path: str) -> Dict[str, Any]:
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _save(path: str, data: Dict[str, Any]) -> None:
        tmp = path + ".tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(data, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
        except OSError:
            try:
                os.remove(tmp)
            except OSError:
                pass

    def save_config(self) -> None:
        self._save(self.config_path, self.config)

    def save_cache(self) -> None:
        self._save(self.cache_path, self.cache)

    # -- 配置项 ------------------------------------------------------------

    def get(self, key: str, default=None):
        return self.config.get(key, default)

    def set(self, key: str, value) -> None:
        self.config[key] = value

    # -- 手动添加的游戏 -----------------------------------------------------

    @property
    def manual_appids(self) -> List[int]:
        out = []
        for value in self.config.get("manual_appids", []):
            try:
                out.append(int(value))
            except (TypeError, ValueError):
                continue
        return out

    def add_manual(self, appid: int) -> None:
        current = self.manual_appids
        if appid not in current:
            current.append(appid)
            self.config["manual_appids"] = current
            self.save_config()

    def remove_manual(self, appid: int) -> None:
        current = [a for a in self.manual_appids if a != appid]
        self.config["manual_appids"] = current
        self.save_config()

    # -- 自定义存档路径 ----------------------------------------------------

    def custom_save_paths(self, appid: int) -> List[str]:
        table = self.config.get("save_paths")
        if not isinstance(table, dict):
            return []
        values = table.get(str(appid))
        if not isinstance(values, list):
            return []
        return [str(v) for v in values if isinstance(v, str) and v.strip()]

    def add_save_path(self, appid: int, path: str) -> None:
        table = self.config.get("save_paths")
        if not isinstance(table, dict):
            table = {}
        values = [str(v) for v in table.get(str(appid), []) if isinstance(v, str)]
        norm = os.path.normpath(path)
        if norm.lower() not in {v.lower() for v in values}:
            values.append(norm)
        table[str(appid)] = values
        self.config["save_paths"] = table
        self.save_config()

    def remove_save_path(self, appid: int, path: str) -> None:
        table = self.config.get("save_paths")
        if not isinstance(table, dict):
            return
        norm = os.path.normcase(os.path.normpath(path))
        values = [v for v in table.get(str(appid), [])
                  if isinstance(v, str) and os.path.normcase(os.path.normpath(v)) != norm]
        table[str(appid)] = values
        self.config["save_paths"] = table
        self.save_config()

    # -- 上次用于恢复的备份 ------------------------------------------------

    def last_restore(self, appid: int) -> str:
        """返回上次用来恢复的备份目录名（用于在列表里高亮）。"""
        table = self.config.get("last_restore")
        if not isinstance(table, dict):
            return ""
        value = table.get(str(appid))
        return str(value) if isinstance(value, str) else ""

    def set_last_restore(self, appid: int, name: str) -> None:
        table = self.config.get("last_restore")
        if not isinstance(table, dict):
            table = {}
        table[str(appid)] = name
        self.config["last_restore"] = table
        self.save_config()

    # -- 探测缓存 ----------------------------------------------------------

    def get_probe(self, appid: int, language: str = "") -> Optional[Dict[str, Any]]:
        """取探测缓存。

        旧版本的缓存没有 ``lang`` 字段（当年跟着 Steam 客户端语言走，可能存的是
        韩文/英文文本），这里按“语言对不上就作废”处理，让界面重新探测一遍。
        """
        entry = self.cache.get(str(appid))
        if not isinstance(entry, dict):
            return None
        if language:
            stored = entry.get("lang")
            if stored is None or stored != language:
                return None
        return entry

    def set_probe(self, appid: int, payload: Dict[str, Any]) -> None:
        payload["cached_at"] = int(time.time())
        self.cache[str(appid)] = payload
        self.save_cache()

    # -- 风险判定缓存（磁盘扫描较慢，缓存后启动即秒开） ---------------------

    def get_risk(self, appid: int) -> Optional[Dict[str, Any]]:
        entry = self.cache.get(f"risk:{appid}")
        return entry if isinstance(entry, dict) else None

    def set_risk(self, appid: int, payload: Dict[str, Any]) -> None:
        payload["cached_at"] = int(time.time())
        self.cache[f"risk:{appid}"] = payload
        self.save_cache()

    def clear_probe(self) -> None:
        self.cache = {"__version__": CACHE_VERSION}
        self.save_cache()
