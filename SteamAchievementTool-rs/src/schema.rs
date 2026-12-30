//! Parser for `appcache/stats/UserGameStatsSchema_<appid>.bin`.
//! Provides offline Chinese names, descriptions, hidden flags, icon hashes, and Steam sort order.

use crate::vdf::{self, Value};
use std::collections::{HashMap, HashSet};
use std::path::Path;

const LANGUAGE_CHAIN: &[&str] = &["schinese", "sc_schinese", "tchinese", "english"];

#[derive(Debug, Clone)]
pub struct SchemaAchievement {
    pub index: usize,
    pub api_name: String,
    pub hidden: bool,
    pub icon: String,
    pub icon_gray: String,
    pub names: HashMap<String, String>,
    pub descriptions: HashMap<String, String>,
}

impl SchemaAchievement {
    pub fn name_for(&self, language: &str) -> String {
        pick_language(&self.names, language)
    }

    pub fn description_for(&self, language: &str) -> String {
        pick_language(&self.descriptions, language)
    }
}

pub fn pick_language(map: &HashMap<String, String>, language: &str) -> String {
    if map.is_empty() {
        return String::new();
    }
    if !language.is_empty() {
        if let Some(v) = map.get(language) {
            if !v.is_empty() {
                return v.clone();
            }
        }
        let low = language.to_ascii_lowercase();
        for (k, v) in map {
            let kl = k.to_ascii_lowercase();
            if !v.is_empty() && (kl.starts_with(&low) || low.starts_with(&kl)) {
                return v.clone();
            }
        }
    }
    for &lang in LANGUAGE_CHAIN {
        if let Some(v) = map.get(lang) {
            if !v.is_empty() {
                return v.clone();
            }
        }
    }
    for v in map.values() {
        if !v.is_empty() {
            return v.clone();
        }
    }
    String::new()
}

fn as_lang_map(val: Option<&Value>) -> HashMap<String, String> {
    let mut out = HashMap::new();
    let Some(val) = val else { return out };
    match val {
        Value::Str(s) if !s.trim().is_empty() => {
            out.insert("english".into(), s.clone());
        }
        Value::Map(m) => {
            for (k, v) in m {
                let s = v.to_string_lossy();
                if !s.trim().is_empty() {
                    out.insert(k.clone(), s);
                }
            }
        }
        _ => {}
    }
    out
}

fn parse_bit(index: usize, node: &Value) -> Option<SchemaAchievement> {
    let map = node.as_map()?;
    let api_name = vdf::get_ci(map, "name")?.as_str()?.to_string();
    if api_name.is_empty() {
        return None;
    }
    let display = vdf::get_ci(map, "display").and_then(|v| v.as_map());
    let (hidden, icon, icon_gray, names, descriptions) = if let Some(d) = display {
        let hidden_val = vdf::get_str_ci(d, "hidden");
        let hidden = hidden_val == "1" || hidden_val.eq_ignore_ascii_case("true");
        let icon = vdf::get_str_ci(d, "icon");
        let mut icon_gray = vdf::get_str_ci(d, "icon_gray");
        if icon_gray.is_empty() {
            icon_gray = vdf::get_str_ci(d, "icongray");
        }
        let names = as_lang_map(vdf::get_ci(d, "name"));
        let desc = as_lang_map(vdf::get_ci(d, "desc").or_else(|| vdf::get_ci(d, "description")));
        (hidden, icon, icon_gray, names, desc)
    } else {
        (false, String::new(), String::new(), HashMap::new(), HashMap::new())
    };
    Some(SchemaAchievement {
        index,
        api_name,
        hidden,
        icon,
        icon_gray,
        names,
        descriptions,
    })
}

fn collect_bits(bits: &HashMap<String, Value>, out: &mut Vec<SchemaAchievement>, seen: &mut HashSet<String>) {
    let mut keys: Vec<(&String, &Value)> = bits.iter().collect();
    keys.sort_by(|(ka, _), (kb, _)| {
        match (ka.parse::<i64>(), kb.parse::<i64>()) {
            (Ok(a), Ok(b)) => a.cmp(&b),
            (Ok(_), Err(_)) => std::cmp::Ordering::Less,
            (Err(_), Ok(_)) => std::cmp::Ordering::Greater,
            (Err(_), Err(_)) => ka.cmp(kb),
        }
    });
    for (_, node) in keys {
        if let Some(entry) = parse_bit(out.len(), node) {
            if seen.insert(entry.api_name.clone()) {
                out.push(entry);
            }
        }
    }
}

pub fn load_achievements(steam_root: &Path, appid: u32) -> Vec<SchemaAchievement> {
    let path = steam_root
        .join("appcache")
        .join("stats")
        .join(format!("UserGameStatsSchema_{appid}.bin"));
    if !path.is_file() {
        return Vec::new();
    }
    let parsed = vdf::load_binary(&path);
    if parsed.is_empty() {
        return Vec::new();
    }
    let appid_key = appid.to_string();
    let root = parsed
        .get(&appid_key)
        .and_then(|v| v.as_map())
        .unwrap_or(&parsed);

    let mut out = Vec::new();
    let mut seen = HashSet::new();

    if let Some(stats) = vdf::get_ci(root, "stats").and_then(|v| v.as_map()) {
        let mut groups: Vec<(&String, &Value)> = stats.iter().collect();
        groups.sort_by(|(a, _), (b, _)| match (a.parse::<i64>(), b.parse::<i64>()) {
            (Ok(x), Ok(y)) => x.cmp(&y),
            _ => a.cmp(b),
        });
        for (_, group) in groups {
            let Some(gmap) = group.as_map() else { continue };
            let gtype = vdf::get_str_ci(gmap, "type").to_ascii_uppercase();
            if let Some(bits) = vdf::get_ci(gmap, "bits").and_then(|v| v.as_map()) {
                if gtype == "ACHIEVEMENTS" || !bits.is_empty() {
                    collect_bits(bits, &mut out, &mut seen);
                }
            }
        }
    }

    if let Some(legacy) = vdf::get_ci(root, "achievements").and_then(|v| v.as_map()) {
        collect_bits(legacy, &mut out, &mut seen);
    }

    for (i, item) in out.iter_mut().enumerate() {
        item.index = i;
    }
    out
}
