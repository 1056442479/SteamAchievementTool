//! Lightweight JSON persistence for config, probe cache, localized names, and rarity cache.
//! Shares the exact directory layout as the Python tool so existing caches stay valid!

use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::Mutex;

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct CachedAchievement {
    pub api_name: String,
    #[serde(default)]
    pub display_name: String,
    #[serde(default)]
    pub description: String,
    #[serde(default)]
    pub hidden: bool,
    #[serde(default)]
    pub unlocked: bool,
    #[serde(default)]
    pub unlock_time: u32,
    #[serde(default)]
    pub icon_path: String,
    #[serde(default)]
    pub icon_hash: String,
    #[serde(default)]
    pub percent: Option<f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct CachedProbe {
    #[serde(default)]
    pub lang: String,
    #[serde(default)]
    pub perfect: bool,
    #[serde(default)]
    pub achievements: Vec<CachedAchievement>,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct AppConfig {
    #[serde(default)]
    pub steam_root: String,
    #[serde(default)]
    pub steam_api_dll: String,
    #[serde(default)]
    pub backup_root: String,
    #[serde(default)]
    pub proxy: String,
    #[serde(default)]
    pub cloud_provider: String,
    #[serde(default)]
    pub manual_appids: Vec<u32>,
    #[serde(default)]
    pub custom_save_paths: HashMap<String, Vec<String>>,
    #[serde(flatten)]
    pub extra: HashMap<String, serde_json::Value>,
}

pub struct Store {
    pub root: PathBuf,
    pub config: Mutex<AppConfig>,
    pub probes: Mutex<HashMap<String, CachedProbe>>,
    pub names: Mutex<HashMap<String, String>>,
    pub rarities: Mutex<HashMap<String, HashMap<String, f64>>>,
}

impl Store {
    pub fn new(root: PathBuf) -> Self {
        let _ = fs::create_dir_all(&root);
        let config = read_json::<AppConfig>(&root.join("config.json")).unwrap_or_default();
        let probes = read_probe_cache(&root.join("probe_cache.json"));
        let names = read_name_cache(&root.join("namecache.json"));
        let rarities = read_rarity_cache(&root.join("raritycache.json"));
        Self {
            root,
            config: Mutex::new(config),
            probes: Mutex::new(probes),
            names: Mutex::new(names),
            rarities: Mutex::new(rarities),
        }
    }

    pub fn save_config(&self) {
        if let Ok(cfg) = self.config.lock() {
            let _ = write_json(&self.root.join("config.json"), &*cfg);
        }
    }

    pub fn get_probe(&self, account: u64, appid: u32) -> Option<CachedProbe> {
        let guard = self.probes.lock().ok()?;
        let p = guard.get(&format!("{account}:{appid}"))?;
        if !p.lang.is_empty() && p.lang != "schinese" {
            return None;
        }
        Some(p.clone())
    }

    pub fn set_probe(&self, account: u64, appid: u32, probe: CachedProbe) {
        if let Ok(mut guard) = self.probes.lock() {
            guard.insert(format!("{account}:{appid}"), probe);
            let _ = write_json(&self.root.join("probe_cache.json"), &*guard);
        }
    }

    pub fn get_cached_name(&self, appid: u32) -> Option<String> {
        self.names.lock().ok()?.get(&appid.to_string()).cloned()
    }

    pub fn set_cached_names(&self, updates: &[(u32, String)]) {
        if updates.is_empty() {
            return;
        }
        if let Ok(mut guard) = self.names.lock() {
            for (appid, name) in updates {
                guard.insert(appid.to_string(), name.clone());
            }
            let _ = write_json(&self.root.join("namecache.json"), &*guard);
        }
    }

    pub fn get_rarity(&self, appid: u32) -> Option<HashMap<String, f64>> {
        self.rarities.lock().ok()?.get(&appid.to_string()).cloned()
    }

    pub fn set_rarity(&self, appid: u32, map: HashMap<String, f64>) {
        if let Ok(mut guard) = self.rarities.lock() {
            guard.insert(appid.to_string(), map);
            let _ = write_json(&self.root.join("raritycache.json"), &*guard);
        }
    }

    pub fn backup_root(&self) -> PathBuf {
        let custom = self
            .config
            .lock()
            .map(|c| c.backup_root.trim().to_string())
            .unwrap_or_default();
        if !custom.is_empty() {
            PathBuf::from(custom)
        } else {
            self.root.join("backups")
        }
    }

    pub fn custom_save_paths(&self, appid: u32) -> Vec<String> {
        self.config
            .lock()
            .ok()
            .and_then(|c| c.custom_save_paths.get(&appid.to_string()).cloned())
            .unwrap_or_default()
    }

    pub fn add_custom_save_path(&self, appid: u32, path: String) {
        if let Ok(mut c) = self.config.lock() {
            let entry = c.custom_save_paths.entry(appid.to_string()).or_default();
            if !entry.iter().any(|p| p.eq_ignore_ascii_case(&path)) {
                entry.push(path);
            }
        }
        self.save_config();
    }

    pub fn add_manual_appid(&self, appid: u32) {
        if let Ok(mut c) = self.config.lock() {
            if !c.manual_appids.contains(&appid) {
                c.manual_appids.push(appid);
            }
        }
        self.save_config();
    }
}

fn read_json<T: for<'de> Deserialize<'de>>(path: &Path) -> Option<T> {
    let raw = fs::read_to_string(path).ok()?;
    serde_json::from_str(&raw).ok()
}

fn write_json<T: Serialize>(path: &Path, value: &T) -> std::io::Result<()> {
    let tmp = path.with_extension("json.tmp");
    let data = serde_json::to_string_pretty(value)
        .map_err(|e| std::io::Error::new(std::io::ErrorKind::InvalidData, e))?;
    fs::write(&tmp, data)?;
    let _ = fs::rename(&tmp, path);
    Ok(())
}

fn read_probe_cache(path: &Path) -> HashMap<String, CachedProbe> {
    // Support both flat map and Python's {"probes": {...}} wrapper
    let Some(val) = read_json::<serde_json::Value>(path) else {
        return HashMap::new();
    };
    let source = val
        .get("probes")
        .and_then(|v| v.as_object())
        .or_else(|| val.as_object());
    let mut out = HashMap::new();
    if let Some(obj) = source {
        for (k, v) in obj {
            if let Ok(p) = serde_json::from_value::<CachedProbe>(v.clone()) {
                out.insert(k.clone(), p);
            }
        }
    }
    out
}

fn read_name_cache(path: &Path) -> HashMap<String, String> {
    let Some(val) = read_json::<serde_json::Value>(path) else {
        return HashMap::new();
    };
    let mut out = HashMap::new();
    if let Some(obj) = val.as_object() {
        for (k, v) in obj {
            if let Some(s) = v.as_str() {
                if !s.is_empty() {
                    let clean_key = k.split(':').next().unwrap_or(k).to_string();
                    out.insert(clean_key, s.to_string());
                }
            } else if let Some(s) = v.get("name").and_then(|n| n.as_str()) {
                if !s.is_empty() {
                    let clean_key = k.split(':').next().unwrap_or(k).to_string();
                    out.insert(clean_key, s.to_string());
                }
            }
        }
    }
    out
}

fn read_rarity_cache(path: &Path) -> HashMap<String, HashMap<String, f64>> {
    let Some(val) = read_json::<serde_json::Value>(path) else {
        return HashMap::new();
    };
    let mut out = HashMap::new();
    if let Some(obj) = val.as_object() {
        for (k, v) in obj {
            let map_val = v.get("data").or(Some(v));
            if let Some(inner) = map_val.and_then(|m| m.as_object()) {
                let mut m = HashMap::new();
                for (name, pct) in inner {
                    if let Some(f) = pct.as_f64() {
                        m.insert(name.clone(), f);
                    }
                }
                if !m.is_empty() {
                    out.insert(k.clone(), m);
                }
            }
        }
    }
    out
}
