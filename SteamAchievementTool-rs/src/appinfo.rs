//! Fast parser for Steam's binary `appcache/appinfo.vdf` (version 0x07564429).
//! Extracts localized game names (Chinese) and Steam Cloud (ufs) flags offline.

use std::collections::HashMap;
use std::fs;
use std::path::Path;

const MAGIC_V29: u32 = 0x07564429;
const SEPARATORS: &[&str] = &[" / ", "／", "：", ": ", " - "];
const PREFER_LANGS: &[&str] = &["schinese", "sc_schinese", "tchinese"];
const ALL_LANGS: &[&str] = &[
    "schinese", "sc_schinese", "tchinese", "japanese", "koreana", "thai",
    "english", "russian", "german", "french", "spanish", "latam",
    "portuguese", "brazilian", "italian", "polish", "turkish",
    "vietnamese", "ukrainian", "czech", "dutch", "finnish", "hungarian",
    "norwegian", "romanian", "swedish", "danish", "greek", "bulgarian",
    "arabic", "indonesian",
];

fn has_cjk(text: &str) -> bool {
    text.chars().any(|c| ('\u{4E00}'..='\u{9FFF}').contains(&c))
}

fn looks_like_title(text: &str) -> bool {
    let s = text.trim();
    let len = s.chars().count();
    if len <= 1 || len > 48 || !has_cjk(s) {
        return false;
    }
    const BAD: &str = "“”‘’「」『』（）()【】[]{}<>/\\|*·•、,，.。!！?？—+&#@$%^~`\"'\n\t";
    !s.chars().any(|c| BAD.contains(c))
}

fn split_prefixed(value: &str) -> String {
    for sep in SEPARATORS {
        if let Some(idx) = value.rfind(sep) {
            if idx == 0 {
                continue;
            }
            let head = value[..idx].trim();
            let tail = value[idx + sep.len()..].trim();
            if !head.is_empty() && !tail.is_empty() && !has_cjk(head) && has_cjk(tail) {
                return tail.to_string();
            }
        }
    }
    value.trim().to_string()
}

pub fn norm(text: &str) -> String {
    text.chars()
        .filter(|c| c.is_alphanumeric())
        .flat_map(|c| c.to_lowercase())
        .collect()
}

fn read_u32(data: &[u8], off: usize) -> Option<u32> {
    let b: [u8; 4] = data.get(off..off + 4)?.try_into().ok()?;
    Some(u32::from_le_bytes(b))
}

fn read_u64(data: &[u8], off: usize) -> Option<u64> {
    let b: [u8; 8] = data.get(off..off + 8)?.try_into().ok()?;
    Some(u64::from_le_bytes(b))
}

fn find_bytes(haystack: &[u8], needle: &[u8], from: usize) -> Option<usize> {
    if needle.is_empty() || from >= haystack.len() {
        return None;
    }
    let slice = &haystack[from..];
    slice
        .windows(needle.len())
        .position(|w| w == needle)
        .map(|p| from + p)
}

fn parse_string_pool(raw: &[u8]) -> Option<Vec<&str>> {
    if raw.len() < 16 || read_u32(raw, 0)? != MAGIC_V29 {
        return None;
    }
    let offset = read_u64(raw, 8)? as usize;
    if offset == 0 || offset >= raw.len() {
        return None;
    }
    let count = read_u32(raw, offset)? as usize;
    if count == 0 || count > 250_000 {
        return None;
    }
    let mut pos = offset + 4;
    let mut pool = Vec::with_capacity(count.min(65536));
    for _ in 0..count {
        let rel = raw.get(pos..)?.iter().position(|&b| b == 0)?;
        let s = std::str::from_utf8(&raw[pos..pos + rel]).unwrap_or("");
        pool.push(s);
        pos += rel + 1;
    }
    Some(pool)
}

#[derive(serde::Serialize,serde::Deserialize)]
pub struct AppInfoIndex {
    pub names: HashMap<String, String>,
    pub ufs_flags: HashMap<u32, bool>,
}

impl AppInfoIndex {
    pub fn load(steam_root: &Path, target_appids: &[u32]) -> Self {
        let path = steam_root.join("appcache").join("appinfo.vdf");
        let Ok(raw) = fs::read(&path) else {
            return Self {
                names: HashMap::new(),
                ufs_flags: HashMap::new(),
            };
        };
        let Some(pool) = parse_string_pool(&raw) else {
            return Self {
                names: HashMap::new(),
                ufs_flags: HashMap::new(),
            };
        };

        let names = extract_names(&raw, &pool);
        let ufs_flags = extract_ufs(&raw, &pool, target_appids);
        Self { names, ufs_flags }
    }

    pub fn lookup_name(&self, name: &str, installdir: &str) -> Option<String> {
        for cand in [name, installdir] {
            let key = norm(cand);
            if !key.is_empty() {
                if let Some(val) = self.names.get(&key) {
                    return Some(val.clone());
                }
            }
        }
        None
    }
}

fn extract_names(raw: &[u8], pool: &[&str]) -> HashMap<String, String> {
    let mut lang_index: HashMap<u32, &str> = HashMap::new();
    for (idx, s) in pool.iter().enumerate() {
        if ALL_LANGS.contains(s) {
            lang_index.insert(idx as u32, s);
        }
    }
    let Some(nl_idx) = pool.iter().position(|&s| s == "name_localized") else {
        return HashMap::new();
    };
    let Some(name_idx) = pool.iter().position(|&s| s == "name") else {
        return HashMap::new();
    };

    // Index all "name" string entries for fast binary-search attribution
    let mut name_marker = [0u8; 5];
    name_marker[0] = 0x01;
    name_marker[1..5].copy_from_slice(&(name_idx as u32).to_le_bytes());

    let mut name_positions: Vec<(usize, &str)> = Vec::new();
    let mut cursor = 0;
    while let Some(pos) = find_bytes(raw, &name_marker, cursor) {
        cursor = pos + 5;
        let begin = pos + 5;
        if let Some(rel) = raw.get(begin..).and_then(|s| s.iter().position(|&b| b == 0)) {
            if rel <= 160 {
                if let Ok(val) = std::str::from_utf8(&raw[begin..begin + rel]) {
                    name_positions.push((pos, val.trim()));
                }
            }
        }
    }

    let nearest_name = |pos: usize| -> Option<&str> {
        let idx = name_positions.partition_point(|&(p, _)| p < pos);
        if idx == 0 {
            return None;
        }
        let (npos, val) = name_positions[idx - 1];
        if pos - npos <= 1500 && !val.is_empty() {
            Some(val)
        } else {
            None
        }
    };

    let mut nl_marker = [0u8; 5];
    nl_marker[0] = 0x00;
    nl_marker[1..5].copy_from_slice(&(nl_idx as u32).to_le_bytes());

    let mut best: HashMap<(String, &str), (usize, String)> = HashMap::new();
    let mut start = 0;
    while let Some(pos) = find_bytes(raw, &nl_marker, start) {
        start = pos + 5;
        let Some(owner) = nearest_name(pos) else {
            continue;
        };
        let key = norm(owner);
        if key.is_empty() {
            continue;
        }
        let mut p = pos + 5;
        for _ in 0..128 {
            if p >= raw.len() {
                break;
            }
            let vtype = raw[p];
            p += 1;
            if vtype == 0x08 {
                break;
            }
            if vtype != 0x01 || p + 4 > raw.len() {
                break;
            }
            let Some(kidx) = read_u32(raw, p) else {
                break;
            };
            p += 4;
            let Some(rel) = raw.get(p..).and_then(|s| s.iter().position(|&b| b == 0)) else {
                break;
            };
            let val_bytes = &raw[p..p + rel];
            p += rel + 1;
            if let Some(&lang) = lang_index.get(&kidx) {
                if let Ok(text) = std::str::from_utf8(val_bytes) {
                    let localized = split_prefixed(text);
                    if looks_like_title(&localized) {
                        let slot = (key.clone(), lang);
                        let should_insert = best.get(&slot).map(|&(old_pos, _)| pos < old_pos).unwrap_or(true);
                        if should_insert {
                            best.insert(slot, (pos, localized));
                        }
                    }
                }
            }
        }
    }

    let mut out = HashMap::new();
    let mut seen_keys: Vec<String> = best.keys().map(|(k, _)| k.clone()).collect();
    seen_keys.sort();
    seen_keys.dedup();

    for key in seen_keys {
        for &want in PREFER_LANGS {
            if let Some((_, val)) = best.get(&(key.clone(), want)) {
                out.insert(key.clone(), val.clone());
                break;
            }
        }
    }
    out
}

fn extract_ufs(raw: &[u8], pool: &[&str], target_appids: &[u32]) -> HashMap<u32, bool> {
    let mut out = HashMap::new();
    let Some(ufs_idx) = pool.iter().position(|&s| s == "ufs") else {
        return out;
    };
    let mut ufs_marker = [0u8; 5];
    ufs_marker[0] = 0x00;
    ufs_marker[1..5].copy_from_slice(&(ufs_idx as u32).to_le_bytes());

    let mut appid_marker = [0u8; 4];
    for &appid in target_appids {
        appid_marker.copy_from_slice(&appid.to_le_bytes());
        let mut cursor = 0;
        let mut found = false;
        while let Some(pos) = find_bytes(raw, &appid_marker, cursor) {
            cursor = pos + 4;
            let end = (pos + 40_000).min(raw.len());
            if pos >= 4 {
                if let Some(size) = read_u32(raw, pos + 4) {
                    if size > 64 && size < 200_000 {
                        if find_bytes(&raw[pos..end], &ufs_marker, 0).is_some() {
                            found = true;
                        }
                        break;
                    }
                }
            }
        }
        out.insert(appid, found);
    }
    out
}
