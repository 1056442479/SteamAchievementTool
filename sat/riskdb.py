"""风险判定知识库。

这些是**启发式**数据，用于给出风险提示，不构成任何保证。
数据来源为公开资料与常见实践，可自行增删。
"""

from __future__ import annotations

# --------------------------------------------------------------------------
# 已知启用 VAC（Valve Anti-Cheat）保护的游戏
# 注意：VAC 只会因为“游戏内作弊”而封禁，与成就统计修改无直接关系。
# --------------------------------------------------------------------------
VAC_APPS = {
    10: "Counter-Strike",
    70: "Half-Life",
    130: "Half-Life: Blue Shift",
    220: "Half-Life 2",
    240: "Counter-Strike: Source",
    300: "Day of Defeat: Source",
    320: "Half-Life 2: Deathmatch",
    340: "Half-Life 2: Lost Coast",
    360: "Half-Life Deathmatch: Source",
    380: "Half-Life 2: Episode One",
    400: "Portal",
    420: "Half-Life 2: Episode Two",
    440: "Team Fortress 2",
    500: "Left 4 Dead",
    550: "Left 4 Dead 2",
    570: "Dota 2",
    620: "Portal 2",
    630: "Alien Swarm",
    730: "Counter-Strike 2",
    4000: "Garry's Mod",
    107410: "Arma 3",
    218620: "PAYDAY 2",
    236390: "War Thunder",
    238960: "Path of Exile",
    244850: "Space Engineers",
    252490: "Rust",
    271590: "Grand Theft Auto V",
    304930: "Unturned",
    346110: "ARK: Survival Evolved",
    359550: "Tom Clancy's Rainbow Six Siege",
    393380: "Squad",
    477160: "Human: Fall Flat",
    548430: "Deep Rock Galactic",
    578080: "PUBG: BATTLEGROUNDS",
    581320: "Insurgency: Sandstorm",
    632360: "Risk of Rain 2",
    686810: "Hell Let Loose",
    739630: "Phasmophobia",
    892970: "Valheim",
    945360: "Among Us",
    1017180: "Battlefield 2042",
    1063730: "New World",
    1071000: "Battlefield V",
    1085660: "Destiny 2",
    1172470: "Apex Legends",
    1203220: "NARAKA: BLADEPOINT",
    1237970: "Titanfall 2",
    1517290: "Battlefield 2042",
    1938090: "Call of Duty",
    2503200: "Party Animals",
}

# --------------------------------------------------------------------------
# 成就统计由服务端权威校验的游戏：用第三方工具解锁后可能被回滚或标记
# --------------------------------------------------------------------------
SERVER_AUTHORITATIVE = {
    271590: ("Grand Theft Auto V", "GTA Online 的成就与统计由 Rockstar 服务端校验，外部解锁极易被回滚，且 Rockstar 明令禁止第三方修改。"),
    1085660: ("Destiny 2", "Bungie 的服务端会校验成就与战绩，第三方修改存在账号处罚风险。"),
    230410: ("Warframe", "账号数据完全由 Digital Extremes 服务端保存，本地写入无效或被覆盖。"),
    238960: ("Path of Exile", "成就与挑战由服务端记录，第三方写入不会生效。"),
    578080: ("PUBG: BATTLEGROUNDS", "在线竞技游戏，统计由服务端校验。"),
    1172470: ("Apex Legends", "在线竞技游戏，统计由服务端校验。"),
    359550: ("Rainbow Six Siege", "在线竞技游戏，成就与统计由服务端校验。"),
    1245620: ("ELDEN RING", "联机模式下的成就与存档受服务端影响，建议仅在离线模式操作。"),
    1203220: ("NARAKA: BLADEPOINT", "在线竞技游戏，服务端校验。"),
    553850: ("Helldivers 2", "联机游戏的战局统计由服务端汇总。"),
    1063730: ("New World", "MMO，账号数据由服务端保存。"),
    306130: ("The Elder Scrolls Online", "MMO，账号数据由服务端保存。"),
    39210: ("FINAL FANTASY XIV Online", "MMO，账号数据由服务端保存。"),
    218620: ("PAYDAY 2", "联机统计受服务端与反作弊影响。"),
    236390: ("War Thunder", "在线游戏，统计由服务端校验。"),
    252490: ("Rust", "联机生存游戏，使用 EAC，统计由服务端权威保存。"),
    686810: ("Hell Let Loose", "联机游戏，服务端校验。"),
    393380: ("Squad", "联机游戏，服务端校验。"),
    581320: ("Insurgency: Sandstorm", "联机游戏，服务端校验。"),
    444200: ("World of Tanks Blitz", "在线游戏，服务端校验。"),
    1172620: ("Sea of Thieves", "联机游戏，账号统计由服务端保存。"),
    1599340: ("Lost Ark", "MMO，账号数据由服务端保存。"),
    1332010: ("Stumble Guys", "在线游戏，服务端校验。"),
}

# --------------------------------------------------------------------------
# 明确不建议使用第三方工具解锁的游戏（反作弊激进 / 官方明令禁止）
# --------------------------------------------------------------------------
NO_TOUCH = {
    271590: ("Grand Theft Auto V", "Rockstar 明确禁止第三方修改，且 GTA Online 反作弊会检测异常数据。"),
    1245620: ("ELDEN RING", "使用 Easy Anti-Cheat，联机状态下的异常数据存在风险。"),
    1938090: ("Call of Duty", "Ricochet 内核级反作弊，账号处罚严格。"),
    1172470: ("Apex Legends", "EAC + 服务端校验，账号处罚严格。"),
    359550: ("Rainbow Six Siege", "BattlEye + 服务端校验。"),
    252490: ("Rust", "EAC 保护，官方对数据异常处理严格。"),
    578080: ("PUBG: BATTLEGROUNDS", "BattlEye + 服务端校验。"),
    1203220: ("NARAKA: BLADEPOINT", "ACE 反作弊 + 服务端校验。"),
}

# --------------------------------------------------------------------------
# 反作弊组件文件名特征（在游戏安装目录中扫描）
# --------------------------------------------------------------------------
ANTI_CHEAT_SIGNATURES = (
    ("Easy Anti-Cheat (EAC)", ("easyanticheat", "easyanticheat_eos", "eac_launcher", "start_protected_game"), 2),
    ("BattlEye", ("battleye", "beservice", "beclient", "beruntime"), 2),
    ("Riot Vanguard", ("vanguard", "vgk.sys", "riotclient"), 3),
    ("腾讯 ACE (Anti-Cheat Expert)", ("anticheatexpert", "ace-game", "ace_game", "sguard", "acebase"), 3),
    ("nProtect GameGuard", ("nprotect", "gameguard", "npggnt"), 2),
    ("Wellbia XIGNCODE3", ("xigncode", "x3.xem", "wellbia"), 2),
    ("腾讯 TP / TenProtect", ("tenprotect", "tp3helper", "tprtp"), 2),
    ("PunkBuster", ("punkbuster", "pbcl.dll", "pbsvc"), 2),
    ("FairFight", ("fairfight",), 2),
    ("Ricochet (Call of Duty)", ("ricochet", "cod_anticheat"), 3),
    ("miHoYo mhyprot", ("mhyprot", "anticheat_module"), 2),
    ("Denuvo Anti-Cheat", ("denuvo_anticheat", "denuvo-anti-cheat"), 2),
)

# --------------------------------------------------------------------------
# 风险等级
# --------------------------------------------------------------------------
LEVELS = {
    "safe": ("安全", "#2e9e5b", "该游戏未检测到 VAC / 反作弊，成就由 Steam 本地统计管理，一键解锁通常可直接生效。"),
    "low": ("低风险", "#6aa84f", "检测到 VAC 保护，但 VAC 只针对游戏内作弊，不检测成就写入。仍建议先退出游戏再操作。"),
    "medium": ("中风险", "#d9a441", "检测到反作弊组件或联机统计。成就写入有可能被服务端回滚，建议仅离线使用并自行评估。"),
    "high": ("高风险", "#e07b39", "该游戏的服务端会校验成就/统计，一键解锁很可能被回滚，且存在账号处罚可能。"),
    "extreme": ("极高风险", "#cc3b3b", "该游戏使用内核级反作弊或官方明令禁止第三方修改，强烈建议不要使用本工具。"),
}
