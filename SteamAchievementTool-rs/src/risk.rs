//! VAC / anti-cheat / server-side risk analysis engine.
//! Ported from `sat/risk.py` + `sat/riskdb.py` with fast `walkdir` scanning.

use serde::{Deserialize, Serialize};
use std::path::Path;
use walkdir::WalkDir;

const SCAN_DEPTH: usize = 6;
const SCAN_BUDGET: usize = 12_000;

pub const VAC_EXPLANATION: &str =
    "VAC（Valve Anti-Cheat）只检测游戏运行时的作弊行为（内存篡改、注入、修改对抗等）。\
     通过 Steam API 写入成就是官方开放的统计数据通道，本身不会触发 VAC 封禁。\
     真正的风险来自「服务端权威统计的游戏」和「厂商反作弊/用户协议」。";

const VAC_APPS: &[(u32, &str)] = &[
    (10, "Counter-Strike"),
    (70, "Half-Life"),
    (220, "Half-Life 2"),
    (240, "Counter-Strike: Source"),
    (400, "Portal"),
    (440, "Team Fortress 2"),
    (500, "Left 4 Dead"),
    (550, "Left 4 Dead 2"),
    (570, "Dota 2"),
    (620, "Portal 2"),
    (730, "Counter-Strike 2"),
    (4000, "Garry's Mod"),
    (107410, "Arma 3"),
    (218620, "PAYDAY 2"),
    (236390, "War Thunder"),
    (238960, "Path of Exile"),
    (252490, "Rust"),
    (271590, "Grand Theft Auto V"),
    (304930, "Unturned"),
    (346110, "ARK: Survival Evolved"),
    (359550, "Tom Clancy's Rainbow Six Siege"),
    (393380, "Squad"),
    (548430, "Deep Rock Galactic"),
    (578080, "PUBG: BATTLEGROUNDS"),
    (581320, "Insurgency: Sandstorm"),
    (632360, "Risk of Rain 2"),
    (686810, "Hell Let Loose"),
    (739630, "Phasmophobia"),
    (892970, "Valheim"),
    (945360, "Among Us"),
    (1063730, "New World"),
    (1085660, "Destiny 2"),
    (1172470, "Apex Legends"),
    (1203220, "NARAKA: BLADEPOINT"),
    (1237970, "Titanfall 2"),
    (1517290, "Battlefield 2042"),
    (1938090, "Call of Duty"),
    (2503200, "Party Animals"),
];

const SERVER_AUTHORITATIVE: &[(u32, &str)] = &[
    (
        271590,
        "GTA Online 的成就与统计由 Rockstar 服务端校验，外部解锁极易被回滚。",
    ),
    (
        1085660,
        "Bungie 的服务端会校验成就与战绩，第三方修改存在账号处罚风险。",
    ),
    (
        230410,
        "账号数据完全由 Digital Extremes 服务端保存，本地写入无效或被覆盖。",
    ),
    (238960, "成就与挑战由服务端记录，第三方写入不会生效。"),
    (578080, "在线竞技游戏，统计由服务端校验。"),
    (1172470, "在线竞技游戏，统计由服务端校验。"),
    (359550, "在线竞技游戏，成就与统计由服务端校验。"),
    (
        1245620,
        "联机模式下的成就与存档受服务端影响，建议仅在离线模式操作。",
    ),
    (1203220, "在线竞技游戏，服务端校验。"),
    (553850, "联机游戏的战局统计由服务端汇总。"),
    (1063730, "MMO，账号数据由服务端保存。"),
    (306130, "MMO，账号数据由服务端保存。"),
    (39210, "MMO，账号数据由服务端保存。"),
    (218620, "联机统计受服务端与反作弊影响。"),
    (236390, "在线游戏，统计由服务端校验。"),
    (252490, "联机生存游戏，使用 EAC，统计由服务端权威保存。"),
    (686810, "联机游戏，服务端校验。"),
    (393380, "联机游戏，服务端校验。"),
    (581320, "联机游戏，服务端校验。"),
    (1172620, "联机游戏，账号统计由服务端保存。"),
    (1599340, "MMO，账号数据由服务端保存。"),
];

const NO_TOUCH: &[(u32, &str)] = &[
    (
        271590,
        "Rockstar 明确禁止第三方修改，且 GTA Online 反作弊会检测异常数据。",
    ),
    (
        1245620,
        "使用 Easy Anti-Cheat，联机状态下的异常数据存在风险。",
    ),
    (1938090, "Ricochet 内核级反作弊，账号处罚严格。"),
    (1172470, "EAC + 服务端校验，账号处罚严格。"),
    (359550, "BattlEye + 服务端校验。"),
    (252490, "EAC 保护，官方对数据异常处理严格。"),
    (578080, "BattlEye + 服务端校验。"),
    (1203220, "ACE 反作弊 + 服务端校验。"),
];

const ANTI_CHEAT_SIGS: &[(&str, &[&str], u8)] = &[
    (
        "Easy Anti-Cheat (EAC)",
        &[
            "easyanticheat",
            "easyanticheat_eos",
            "eac_launcher",
            "start_protected_game",
        ],
        2,
    ),
    (
        "BattlEye",
        &["battleye", "beservice", "beclient", "beruntime"],
        2,
    ),
    ("Riot Vanguard", &["vanguard", "vgk.sys", "riotclient"], 3),
    (
        "腾讯 ACE (Anti-Cheat Expert)",
        &[
            "anticheatexpert",
            "ace-game",
            "ace_game",
            "sguard",
            "acebase",
        ],
        3,
    ),
    (
        "nProtect GameGuard",
        &["nprotect", "gameguard", "npggnt"],
        2,
    ),
    ("Wellbia XIGNCODE3", &["xigncode", "x3.xem", "wellbia"], 2),
    (
        "腾讯 TP / TenProtect",
        &["tenprotect", "tp3helper", "tprtp"],
        2,
    ),
    ("PunkBuster", &["punkbuster", "pbcl.dll", "pbsvc"], 2),
    ("FairFight", &["fairfight"], 2),
    ("Ricochet (Call of Duty)", &["ricochet", "cod_anticheat"], 3),
    ("miHoYo mhyprot", &["mhyprot", "anticheat_module"], 2),
    (
        "Denuvo Anti-Cheat",
        &["denuvo_anticheat", "denuvo-anti-cheat"],
        2,
    ),
];

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct RiskReport {
    pub appid: u32,
    pub level: String,
    pub label: String,
    pub level_num: u8,
    pub vac_protected: bool,
    pub anti_cheat: Vec<String>,
    pub server_side: bool,
    pub uses_steamworks: bool,
    pub ban_verdict: String,
    pub notes: Vec<String>,
}

fn level_meta(level: &str) -> (&'static str, u8, &'static str) {
    match level {
        "safe" => (
            "未发现风险",
            1,
            "有限范围内未检测到已知风险，无法保证操作安全。",
        ),
        "low" => (
            "低风险",
            2,
            "检测到 VAC 保护，但 VAC 只针对游戏内作弊，不检测成就写入。建议先退出游戏。",
        ),
        "medium" => (
            "中风险",
            3,
            "检测到反作弊组件或联机统计，存在被服务端回滚的可能，建议谨慎操作。",
        ),
        "high" => (
            "高风险",
            4,
            "服务端会权威校验成就/统计，一键解锁很可能被回滚且存在处罚可能。",
        ),
        _ => (
            "极高风险",
            5,
            "使用内核级反作弊或官方明令禁止第三方修改，强烈建议不要使用本工具。",
        ),
    }
}

pub fn analyze(appid: u32, _name: &str, install_path: &str, scan_files: bool) -> RiskReport {
    let mut vac_protected = false;
    let mut server_side = false;
    let mut server_note = String::new();
    let mut anti_cheat: Vec<String> = Vec::new();
    let mut notes: Vec<String> = Vec::new();
    let mut uses_steamworks = false;
    let mut max_score: u8 = 0;

    if VAC_APPS.iter().any(|&(id, _)| id == appid) {
        vac_protected = true;
        max_score = max_score.max(1);
    }
    if let Some(&(_, reason)) = SERVER_AUTHORITATIVE.iter().find(|&&(id, _)| id == appid) {
        server_side = true;
        server_note = reason.to_string();
        notes.push(server_note.clone());
        max_score = max_score.max(3);
    }
    if let Some(&(_, reason)) = NO_TOUCH.iter().find(|&&(id, _)| id == appid) {
        notes.push(format!("高危警告：{reason}"));
        max_score = max_score.max(4);
    }

    if scan_files && !install_path.is_empty() {
        let root = Path::new(install_path);
        if root.is_dir() {
            let mut visited = 0usize;
            for entry in WalkDir::new(root)
                .max_depth(SCAN_DEPTH)
                .follow_links(false)
                .into_iter()
                .filter_map(|e| e.ok())
            {
                visited += 1;
                if visited > SCAN_BUDGET {
                    break;
                }
                let fname = entry.file_name().to_string_lossy().to_ascii_lowercase();
                if fname == "steam_api64.dll" || fname == "steam_api.dll" {
                    uses_steamworks = true;
                }
                for &(ac_name, tokens, severity) in ANTI_CHEAT_SIGS {
                    if tokens.iter().any(|tok| fname.contains(tok)) {
                        if !anti_cheat.iter().any(|s| s == ac_name) {
                            anti_cheat.push(ac_name.to_string());
                        }
                        if severity >= 3 {
                            max_score = max_score.max(4);
                        } else {
                            max_score = max_score.max(2);
                        }
                    }
                }
            }
        }
    }

    let verified =
        scan_files && !install_path.is_empty() && std::fs::read_dir(install_path).is_ok();
    let level = match max_score {
        0 => "safe",
        1 => "low",
        2 => "medium",
        3 => "high",
        _ => "extreme",
    };
    let (label, level_num, default_verdict) = level_meta(level);
    let ban_verdict = if !server_note.is_empty() && max_score >= 3 {
        server_note
    } else if !anti_cheat.is_empty() && max_score >= 2 {
        format!(
            "检测到反作弊组件：{}。{}",
            anti_cheat.join(" / "),
            default_verdict
        )
    } else {
        default_verdict.to_string()
    };

    let (level, label, level_num, ban_verdict) = if verified {
        (level, label, level_num, ban_verdict)
    } else {
        (
            "unknown",
            "未核实",
            0,
            format!(
                "无法核实安装目录，已停用写入。{}",
                if max_score > 0 {
                    ban_verdict
                } else {
                    String::new()
                }
            ),
        )
    };
    RiskReport {
        appid,
        level: level.to_string(),
        label: label.to_string(),
        level_num,
        vac_protected,
        anti_cheat,
        server_side,
        uses_steamworks,
        ban_verdict,
        notes,
    }
}

#[test]
fn missing_install_is_not_safe() {
    assert_eq!(analyze(9000001, "fixture", "", true).level, "unknown");
}
