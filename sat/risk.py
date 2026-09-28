"""VAC / 封号风险分析引擎。

判定依据（全部离线）：
  1. 内置知识库（VAC 保护名单、服务端权威成就名单、禁止修改名单）
  2. 游戏安装目录中的反作弊组件特征文件
  3. 游戏是否自带 steam_api64.dll（说明成就走 Steamworks 统计通道）

结论会明确区分两件事：
  * **是否启用 VAC**  —— 与成就修改没有因果关系
  * **一键解锁是否会导致封禁** —— 真正的风险来源是服务端校验与厂商政策
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import List, Optional

from . import riskdb

__all__ = ["RiskReport", "analyze", "VAC_EXPLANATION"]

VAC_EXPLANATION = (
    "VAC（Valve Anti-Cheat）只检测游戏运行时的作弊行为（内存篡改、注入、修改对抗等）。"
    "通过 Steam API 写入成就是官方开放的统计数据通道，本身不会触发 VAC 封禁。"
    "真正的风险来自「服务端权威统计的游戏」和「厂商反作弊/用户协议」。"
)

_SCAN_DEPTH = 6
_SCAN_BUDGET = 12000

# 候选知识库补充：有些反作弊组件装在 Engine/Binaries/ThirdParty 下，
# 深度 6 足以覆盖；这里不做过度裁剪。


@dataclass
class RiskReport:
    appid: int
    level: str = "safe"
    label: str = "安全"
    color: str = "#2e9e5b"
    vac_protected: bool = False
    vac_evidence: List[str] = field(default_factory=list)
    anti_cheat: List[str] = field(default_factory=list)
    server_side: bool = False
    server_note: str = ""
    uses_steamworks: bool = False
    ban_verdict: str = ""
    notes: List[str] = field(default_factory=list)
    recommendation: str = ""
    scanned: int = 0

    def to_dict(self) -> dict:
        """序列化（用于缓存，避免每次启动都重新扫描磁盘）。"""
        return {
            "level": self.level,
            "label": self.label,
            "color": self.color,
            "vac_protected": self.vac_protected,
            "vac_evidence": list(self.vac_evidence),
            "anti_cheat": list(self.anti_cheat),
            "server_side": self.server_side,
            "server_note": self.server_note,
            "uses_steamworks": self.uses_steamworks,
            "ban_verdict": self.ban_verdict,
            "notes": list(self.notes),
            "recommendation": self.recommendation,
            "scanned": self.scanned,
        }

    @classmethod
    def from_dict(cls, appid: int, payload: dict) -> "RiskReport":
        report = cls(appid=appid)
        for key, value in (payload or {}).items():
            if hasattr(report, key):
                setattr(report, key, value)
        report.appid = appid
        return report

    @property
    def badge(self) -> str:
        bits = []
        bits.append("VAC: 是" if self.vac_protected else "VAC: 否")
        if self.anti_cheat:
            bits.append("反作弊: " + "/".join(self.anti_cheat[:2]))
        if self.server_side:
            bits.append("服务端校验: 是")
        return " · ".join(bits)

    @property
    def tooltip(self) -> str:
        lines = [f"风险等级：{self.label}", "", self.ban_verdict, ""]
        if self.vac_evidence:
            lines.append("VAC 判定依据：")
            lines.extend("  · " + e for e in self.vac_evidence)
            lines.append("")
        if self.anti_cheat:
            lines.append("检测到反作弊组件：")
            lines.extend("  · " + a for a in self.anti_cheat)
            lines.append("")
        if self.server_note:
            lines.append("服务端校验：" + self.server_note)
            lines.append("")
        if self.notes:
            lines.extend("· " + n for n in self.notes)
            lines.append("")
        lines.append(VAC_EXPLANATION)
        return "\n".join(lines)


def analyze(
    appid: int,
    name: str = "",
    install_path: str = "",
    scan_files: bool = True,
) -> RiskReport:
    """对单个游戏做风险分析。"""
    report = RiskReport(appid=appid)

    # ---- 1. 知识库 -------------------------------------------------------
    if appid in riskdb.VAC_APPS:
        report.vac_protected = True
        report.vac_evidence.append(f"内置名单命中：{riskdb.VAC_APPS[appid]} 使用 VAC 保护")

    no_touch = riskdb.NO_TOUCH.get(appid)
    server = riskdb.SERVER_AUTHORITATIVE.get(appid)
    if server:
        report.server_side = True
        report.server_note = server[1]
        report.notes.append(f"服务端权威成就名单命中：{server[0]}")

    # ---- 2. 安装目录扫描 -------------------------------------------------
    if scan_files and install_path and os.path.isdir(install_path):
        found, scanned = _scan_anti_cheat(install_path)
        report.scanned = scanned
        seen = set()
        for label in found:
            if label not in seen:
                seen.add(label)
                report.anti_cheat.append(label)
        report.uses_steamworks = _has_steam_api(install_path)
        if report.uses_steamworks:
            report.notes.append("游戏自带 steam_api64.dll：成就走 Steamworks 统计通道")
        if report.anti_cheat and not report.vac_protected:
            report.notes.append(
                "检测到反作弊组件，但未命中 VAC 名单——"
                "这类反作弊通常只保护联机对局，仍需留意服务端校验"
            )

    # ---- 3. 综合定级 -----------------------------------------------------
    if no_touch:
        level = "extreme"
        report.notes.insert(0, f"禁止修改名单命中：{no_touch[1]}")
    elif report.server_side:
        level = "high"
    elif report.anti_cheat:
        level = "medium"
    elif report.vac_protected:
        level = "low"
    else:
        level = "safe"

    label, color, default_advice = riskdb.LEVELS[level]
    report.level = level
    report.label = label
    report.color = color
    report.recommendation = default_advice

    # ---- 4. 封禁结论 -----------------------------------------------------
    if level == "extreme":
        report.ban_verdict = "⚠ 存在账号处罚风险，强烈建议不要解锁该游戏的成就。"
    elif level == "high":
        report.ban_verdict = (
            "⚠ 该游戏的成就/统计由服务端校验：一键解锁很可能被回滚，"
            "极端情况下可能触发账号处罚。请自行评估。"
        )
    elif level == "medium":
        report.ban_verdict = (
            "⚠ 未发现服务端权威成就的直接证据，但存在反作弊组件。"
            "解锁通常不会导致封禁，但联机状态下异常数据可能被记录，建议离线操作。"
        )
    elif level == "low":
        report.ban_verdict = (
            "✔ 该游戏使用 VAC，但 VAC 不检测成就写入，正常操作不会因此封禁。"
            "建议在游戏完全退出后操作。"
        )
    else:
        report.ban_verdict = (
            "✔ 未检测到 VAC 或反作弊组件，成就由 Steam 统计系统管理，"
            "一键解锁不会导致封禁。"
        )
    return report


# --------------------------------------------------------------------------
# 文件扫描
# --------------------------------------------------------------------------

# 这些目录体积巨大且不可能存放反作弊组件，直接跳过以提速
_SKIP_DIR_NAMES = {
    "shadercache", "temp", "downloading", "depotcache", "steamapps",
    "__pycache__", ".git", "node_modules", "movies", "video", "videos",
    "sound", "sounds", "audio", "music", "textures", "texture",
    "paks", "content", "maps", "localization", "l10n", "derivedatacache",
    "intermediate", "saved", "saves", "cache",
}


def _scan_anti_cheat(root: str) -> tuple:
    """在游戏目录内做有预算的广度优先扫描，返回 (命中标签列表, 扫描文件数)。"""
    hits: List[str] = []
    scanned = 0
    root_depth = root.rstrip("\\").count("\\")
    queue = [root]
    while queue and scanned < _SCAN_BUDGET:
        current = queue.pop(0)
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            if scanned >= _SCAN_BUDGET:
                break
            try:
                is_dir = entry.is_dir()
            except OSError:
                continue
            name = entry.name.lower()
            scanned += 1
            for label, patterns, _weight in riskdb.ANTI_CHEAT_SIGNATURES:
                for pattern in patterns:
                    if pattern in name:
                        if label not in hits:
                            hits.append(label)
                        break
            if is_dir:
                if name in _SKIP_DIR_NAMES:
                    continue
                if current.count("\\") - root_depth >= _SCAN_DEPTH:
                    continue
                queue.append(entry.path)
    return hits, scanned


def _has_steam_api(root: str) -> bool:
    """查找 steam_api64.dll / steam_api.dll。

    UE 类游戏常把它放在 Engine/Binaries/ThirdParty/Steamworks/SteamvXXX/Win64/
    下（相对根目录深度 5），因此需要足够深度。
    """
    root_depth = root.rstrip("\\").count("\\")
    queue = [root]
    budget = 6000
    steps = 0
    while queue and steps < budget:
        current = queue.pop(0)
        try:
            entries = list(os.scandir(current))
        except OSError:
            continue
        for entry in entries:
            steps += 1
            name = entry.name.lower()
            if name in ("steam_api64.dll", "steam_api.dll"):
                return True
            try:
                if (
                    entry.is_dir()
                    and current.count("\\") - root_depth < 5
                    and name not in _SKIP_DIR_NAMES
                ):
                    queue.append(entry.path)
            except OSError:
                continue
    return False
