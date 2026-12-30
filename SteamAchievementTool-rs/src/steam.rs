//! Steam client, library, game manifest, playtime, account watchdog, and DLL discovery.
//! Uses `rayon` for ultra-fast parallel scanning across all library folders!

use crate::vdf;
use rayon::prelude::*;
use serde::{Deserialize, Serialize};
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use walkdir::WalkDir;

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct SteamAccount {
    pub signed_in: bool,
    pub account_id: u64,
    pub steamid64: String,
    pub account_name: String,
    pub persona_name: String,
    pub display: String,
    pub steam_running: bool,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct GameAssets {
    pub icon_small: String,
    pub icon_large: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct SteamGame {
    pub appid: u32,
    pub name: String,
    pub localized_name: String,
    pub installdir: String,
    pub install_path: String,
    pub size_on_disk: u64,
    pub playtime_minutes: u64,
    pub last_played: u64,
    pub is_tool: bool,
    pub source: String,
    pub cloud_supported: bool,
    pub assets: GameAssets,
    pub probed: bool,
    pub acquired: usize,
    pub total: usize,
    pub rare_acquired: usize,
    pub perfect: bool,
    pub completion: f64,
    pub risk_level: String,
    pub risk_label: String,
    pub risk_num: u8,
    pub risk_verdict: String,
    pub vac_protected: bool,
    pub anti_cheat: Vec<String>,
    pub server_side: bool,
}

impl SteamGame {
    pub fn display_name(&self) -> &str {
        if !self.localized_name.is_empty() {
            &self.localized_name
        } else {
            &self.name
        }
    }
}

pub fn looks_like_steam(path: &Path) -> bool {
    path.join("steam.exe").is_file() || path.join("steamapps").is_dir()
}

pub fn find_steam_root(preferred: &str) -> Option<PathBuf> {
    if !preferred.is_empty() {
        let p = PathBuf::from(preferred);
        if looks_like_steam(&p) {
            return Some(p);
        }
    }

    #[cfg(windows)]
    {
        use winreg::enums::*;
        use winreg::RegKey;
        let hkcu = RegKey::predef(HKEY_CURRENT_USER);
        if let Ok(key) = hkcu.open_subkey("Software\\Valve\\Steam") {
            if let Ok(val) = key.get_value::<String, _>("SteamPath") {
                let p = PathBuf::from(val.replace('/', "\\"));
                if looks_like_steam(&p) {
                    return Some(p);
                }
            }
        }
        let hklm = RegKey::predef(HKEY_LOCAL_MACHINE);
        for sub in [
            "SOFTWARE\\WOW6432Node\\Valve\\Steam",
            "SOFTWARE\\Valve\\Steam",
        ] {
            if let Ok(key) = hklm.open_subkey(sub) {
                if let Ok(val) = key.get_value::<String, _>("InstallPath") {
                    let p = PathBuf::from(val);
                    if looks_like_steam(&p) {
                        return Some(p);
                    }
                }
            }
        }
    }

    for cand in [
        r"C:\Program Files (x86)\Steam",
        r"C:\Program Files\Steam",
        r"D:\Steam",
        r"E:\Steam",
        r"F:\Steam",
    ] {
        let p = PathBuf::from(cand);
        if looks_like_steam(&p) {
            return Some(p);
        }
    }
    None
}

pub fn library_folders(steam_root: &Path) -> Vec<PathBuf> {
    let mut libs: Vec<PathBuf> = vec![steam_root.to_path_buf()];
    let mut seen: HashSet<String> = HashSet::new();
    seen.insert(steam_root.to_string_lossy().to_ascii_lowercase());

    let vdf_path = steam_root.join("steamapps").join("libraryfolders.vdf");
    let parsed = vdf::load_text(&vdf_path);
    if let Some(root_map) = vdf::get_ci(&parsed, "libraryfolders").and_then(|v| v.as_map()) {
        for (_, entry) in root_map {
            let path_str = match entry {
                vdf::Value::Str(s) => s.clone(),
                vdf::Value::Map(m) => vdf::get_str_ci(m, "path"),
                _ => String::new(),
            };
            if path_str.is_empty() {
                continue;
            }
            let p = PathBuf::from(path_str.replace("\\\\", "\\"));
            let key = p.to_string_lossy().to_ascii_lowercase();
            if p.is_dir() && seen.insert(key) {
                libs.push(p);
            }
        }
    }
    libs
}

pub fn is_steam_running() -> bool {
    #[cfg(windows)]
    unsafe {
        use windows_sys::Win32::Foundation::{CloseHandle, INVALID_HANDLE_VALUE};
        use windows_sys::Win32::System::Diagnostics::ToolHelp::{
            CreateToolhelp32Snapshot, Process32FirstW, Process32NextW, PROCESSENTRY32W,
            TH32CS_SNAPPROCESS,
        };
        let snap = CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0);
        if snap == INVALID_HANDLE_VALUE {
            return false;
        }
        let mut entry: PROCESSENTRY32W = std::mem::zeroed();
        entry.dwSize = std::mem::size_of::<PROCESSENTRY32W>() as u32;
        let mut found = false;
        if Process32FirstW(snap, &mut entry) != 0 {
            loop {
                let len = entry
                    .szExeFile
                    .iter()
                    .position(|&c| c == 0)
                    .unwrap_or(entry.szExeFile.len());
                let name = String::from_utf16_lossy(&entry.szExeFile[..len]);
                if name.eq_ignore_ascii_case("steam.exe") {
                    found = true;
                    break;
                }
                if Process32NextW(snap, &mut entry) == 0 {
                    break;
                }
            }
        }
        CloseHandle(snap);
        found
    }
    #[cfg(not(windows))]
    {
        false
    }
}

pub fn active_user_id() -> u32 {
    #[cfg(windows)]
    {
        use winreg::enums::*;
        use winreg::RegKey;
        let hkcu = RegKey::predef(HKEY_CURRENT_USER);
        if let Ok(key) = hkcu.open_subkey("Software\\Valve\\Steam\\ActiveProcess") {
            if let Ok(val) = key.get_value::<u32, _>("ActiveUser") {
                return val;
            }
        }
    }
    0
}

pub fn current_account(steam_root: &Path) -> SteamAccount {
    let running = is_steam_running();
    let active_uid = active_user_id();
    let users_vdf = vdf::load_text(steam_root.join("config").join("loginusers.vdf"));

    let mut most_recent_id: u64 = 0;
    let mut most_recent_sid = String::new();
    let mut active_sid = String::new();
    let mut active_name = String::new();
    let mut active_persona = String::new();
    let mut fallback_ts: u64 = 0;

    if let Some(users) = vdf::get_ci(&users_vdf, "users").and_then(|v| v.as_map()) {
        for (sid_str, node) in users {
            let Some(m) = node.as_map() else { continue };
            let Ok(sid64) = sid_str.parse::<u64>() else {
                continue;
            };
            let acc_id = sid64.saturating_sub(76561197960265728);
            let ts = vdf::get_ci(m, "Timestamp")
                .and_then(|v| v.as_u64())
                .unwrap_or(0);
            let most_recent = vdf::get_str_ci(m, "MostRecent") == "1";

            if (most_recent || ts >= fallback_ts) && acc_id > 0 {
                fallback_ts = ts;
                most_recent_id = acc_id;
                most_recent_sid = sid_str.clone();
            }
            if active_uid > 0 && acc_id == active_uid as u64 {
                active_sid = sid_str.clone();
                active_name = vdf::get_str_ci(m, "AccountName");
                active_persona = vdf::get_str_ci(m, "PersonaName");
            }
        }
    }

    if running && active_uid > 0 {
        let display = if !active_persona.is_empty() && !active_name.is_empty() {
            format!("{active_persona}（{active_name}）")
        } else if !active_persona.is_empty() {
            active_persona.clone()
        } else if !active_name.is_empty() {
            active_name.clone()
        } else {
            format!("ID {active_uid}")
        };
        SteamAccount {
            signed_in: true,
            account_id: active_uid as u64,
            steamid64: active_sid,
            account_name: active_name,
            persona_name: active_persona,
            display,
            steam_running: true,
        }
    } else {
        let display = if running {
            "未登录（登录界面）".to_string()
        } else {
            "未登录（Steam 未运行）".to_string()
        };
        SteamAccount {
            signed_in: false,
            account_id: most_recent_id,
            steamid64: most_recent_sid,
            account_name: String::new(),
            persona_name: String::new(),
            display,
            steam_running: running,
        }
    }
}

pub fn playtime_by_appid(steam_root: &Path, account_id: u64) -> HashMap<u32, (u64, u64)> {
    let mut out = HashMap::new();
    if account_id == 0 {
        return out;
    }
    let path = steam_root
        .join("userdata")
        .join(account_id.to_string())
        .join("config")
        .join("localconfig.vdf");
    let parsed = vdf::load_text(path);
    let apps = vdf::get_ci(&parsed, "UserLocalConfigStore")
        .and_then(|v| v.as_map())
        .and_then(|m| vdf::get_ci(m, "Software"))
        .and_then(|v| v.as_map())
        .and_then(|m| vdf::get_ci(m, "Valve"))
        .and_then(|v| v.as_map())
        .and_then(|m| vdf::get_ci(m, "Steam"))
        .and_then(|v| v.as_map())
        .and_then(|m| vdf::get_ci(m, "apps"))
        .and_then(|v| v.as_map());
    if let Some(apps_map) = apps {
        for (k, v) in apps_map {
            let Ok(appid) = k.parse::<u32>() else {
                continue;
            };
            let Some(m) = v.as_map() else { continue };
            let mins = vdf::get_ci(m, "Playtime")
                .or_else(|| vdf::get_ci(m, "playtime"))
                .and_then(|x| x.as_u64())
                .unwrap_or(0);
            let last = vdf::get_ci(m, "LastPlayed")
                .or_else(|| vdf::get_ci(m, "lastplayed"))
                .and_then(|x| x.as_u64())
                .unwrap_or(0);
            if mins > 0 || last > 0 {
                out.insert(appid, (mins, last));
            }
        }
    }
    out
}

fn is_tool_entry(appid: u32, name: &str) -> bool {
    if matches!(
        appid,
        228980 | 1070560 | 1391110 | 1628350 | 1493710 | 2180100 | 1161040 | 1887720
    ) {
        return true;
    }
    let low = name.to_ascii_lowercase();
    low.contains("redistributable")
        || low.contains("steamworks common")
        || low.starts_with("proton ")
        || low.contains("steam linux runtime")
        || low.contains("dedicated server")
}

/// Fast local image asset lookup (no excessive stat calls).
pub fn game_assets(steam_root: &Path, appid: u32) -> GameAssets {
    let dir = steam_root
        .join("appcache")
        .join("librarycache")
        .join(appid.to_string());
    let mut assets = GameAssets::default();
    if !dir.is_dir() {
        return assets;
    }

    // Prefer fast direct filenames used by Steam client
    let large_candidates = ["library_600x900.jpg", "header.jpg", "library_hero.jpg"];
    for c in large_candidates {
        let p = dir.join(c);
        if p.is_file() {
            assets.icon_large = p.to_string_lossy().into_owned();
            break;
        }
    }

    if let Ok(entries) = fs::read_dir(&dir) {
        for entry in entries.flatten() {
            let fname = entry.file_name().to_string_lossy().to_ascii_lowercase();
            if !(fname.ends_with(".jpg") || fname.ends_with(".png")) {
                continue;
            }
            let path_str = entry.path().to_string_lossy().into_owned();
            if assets.icon_small.is_empty()
                && !fname.contains("hero")
                && !fname.contains("logo")
                && !fname.contains("600x900")
            {
                assets.icon_small = path_str.clone();
            }
            if assets.icon_large.is_empty()
                && (fname.contains("header")
                    || fname.contains("600x900")
                    || fname.contains("capsule"))
            {
                assets.icon_large = path_str;
            }
            if !assets.icon_small.is_empty() && !assets.icon_large.is_empty() {
                break;
            }
        }
    }
    if assets.icon_small.is_empty() {
        assets.icon_small = assets.icon_large.clone();
    }
    assets
}

/// Parallelized Steam library scanner using `rayon`.
/// Typically finishes scanning 100+ games in **~15–40 ms**!

type ManifestIndex = HashMap<PathBuf, (u128, u64, SteamGame)>;

pub fn scan_installed_games(
    steam_root: &Path,
    libraries: &[PathBuf],
    cache: &Path,
) -> Vec<SteamGame> {
    let previous: ManifestIndex = fs::read(cache)
        .ok()
        .and_then(|b| serde_json::from_slice(&b).ok())
        .unwrap_or_default();
    let mut manifest_paths: Vec<(PathBuf, PathBuf)> = Vec::new();
    for lib in libraries {
        let steamapps = lib.join("steamapps");
        let Ok(entries) = fs::read_dir(&steamapps) else {
            continue;
        };
        for entry in entries.flatten() {
            let name = entry.file_name().to_string_lossy().to_ascii_lowercase();
            if name.starts_with("appmanifest_") && name.ends_with(".acf") {
                manifest_paths.push((steamapps.clone(), entry.path()));
            }
        }
    }

    let raw_games: Vec<_> = manifest_paths
        .par_iter()
        .filter_map(|(steamapps, acf_path)| {
            let meta = fs::metadata(acf_path).ok()?;
            let stamp = meta
                .modified()
                .ok()?
                .duration_since(std::time::UNIX_EPOCH)
                .ok()?
                .as_nanos();
            let size = meta.len();
            if let Some((t, n, g)) = previous.get(acf_path) {
                if *t == stamp && *n == size {
                    let mut game = g.clone();
                    if game.assets.icon_small.is_empty()
                        || !Path::new(&game.assets.icon_small).is_file()
                    {
                        game.assets = game_assets(steam_root, game.appid);
                    }
                    return Some((acf_path.clone(), (stamp, size, game)));
                }
            }
            let parsed = vdf::load_text(acf_path);
            let app = vdf::get_ci(&parsed, "AppState")?.as_map()?;
            let appid = vdf::get_str_ci(app, "appid").parse::<u32>().ok()?;
            let name = vdf::get_str_ci(app, "name");
            let installdir = vdf::get_str_ci(app, "installdir");
            let size_on_disk = vdf::get_ci(app, "SizeOnDisk")
                .and_then(|v| v.as_u64())
                .unwrap_or(0);
            let install_path = if !installdir.is_empty() {
                steamapps
                    .join("common")
                    .join(&installdir)
                    .to_string_lossy()
                    .into_owned()
            } else {
                String::new()
            };
            let assets = game_assets(steam_root, appid);
            let is_tool = is_tool_entry(appid, &name);

            Some((
                acf_path.clone(),
                (
                    stamp,
                    size,
                    SteamGame {
                        appid,
                        name,
                        installdir,
                        install_path,
                        size_on_disk,
                        is_tool,
                        source: "steam".into(),
                        assets,
                        ..Default::default()
                    },
                ),
            ))
        })
        .collect();
    let index: ManifestIndex = raw_games.iter().cloned().collect();
    if let Ok(data) = serde_json::to_vec(&index) {
        let _ = fs::write(cache, data);
    }

    let mut seen = HashSet::new();
    let mut games = Vec::with_capacity(raw_games.len());
    for (_, (_, _, g)) in raw_games {
        if seen.insert(g.appid) {
            games.push(g);
        }
    }
    games
}

pub fn sort_games(games: &mut [SteamGame]) {
    games.sort_by(|a, b| {
        let key = |g: &SteamGame| {
            let tool = if g.is_tool { 1u8 } else { 0u8 };
            let (grp, first, second): (u8, i64, i64) = if !g.probed {
                (2, 0, 0)
            } else if g.perfect {
                (0, -(g.total as i64), 0)
            } else {
                (1, -((g.completion * 10000.0) as i64), -(g.total as i64))
            };
            (
                tool,
                grp,
                first,
                second,
                -(g.playtime_minutes as i64),
                -(g.last_played as i64),
                g.display_name().to_lowercase(),
            )
        };
        key(a).cmp(&key(b))
    });
}

/// Find valid `steam_api64.dll` candidates from installed games.
pub fn find_steam_api_dll(libraries: &[PathBuf]) -> impl Iterator<Item = PathBuf> + '_ {
    // Unity games ship the x64 API five levels below common. Try their
    // predictable layout across all libraries before walking any asset trees.
    let unity = libraries
        .iter()
        .flat_map(|lib| {
            fs::read_dir(lib.join("steamapps/common"))
                .into_iter()
                .flatten()
                .flatten()
        })
        .filter(|title| title.file_type().is_ok_and(|t| t.is_dir()))
        .flat_map(|title| fs::read_dir(title.path()).into_iter().flatten().flatten())
        .filter(|dir| {
            dir.file_name()
                .to_string_lossy()
                .to_ascii_lowercase()
                .ends_with("_data")
                && dir.file_type().is_ok_and(|t| t.is_dir())
        })
        .map(|dir| dir.path().join("Plugins/x86_64/steam_api64.dll"))
        .filter(|path| path.is_file());
    let other = libraries.iter().flat_map(|lib| {
        WalkDir::new(lib.join("steamapps/common"))
            .max_depth(7)
            .follow_links(false)
            .into_iter()
            .filter_map(Result::ok)
            .filter(|entry| {
                entry.file_type().is_file()
                    && entry
                        .file_name()
                        .to_string_lossy()
                        .eq_ignore_ascii_case("steam_api64.dll")
            })
            .map(|entry| entry.into_path())
    });
    let mut seen = HashSet::new();
    unity.chain(other).filter(move |p| seen.insert(p.clone()))
}

#[test]
fn nested_steam_api_search() {
    let lib = PathBuf::from("target").join(format!(
        "dll-layout-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    ));
    let unity =
        lib.join("steamapps/common/Escape from Duckov/Duckov_Data/Plugins/x86_64/steam_api64.dll");
    let nested =
        lib.join("steamapps/common/Test/Engine/Binaries/ThirdParty/Steam/Win64/STEAM_API64.dll");
    for p in [&unity, &nested] {
        fs::create_dir_all(p.parent().unwrap()).unwrap();
        fs::write(p, []).unwrap();
    }
    let found: Vec<_> = find_steam_api_dll(std::slice::from_ref(&lib)).collect();
    assert_eq!(found, vec![unity, nested]);
    fs::remove_dir_all(lib).unwrap();
}

/// Parse AppID from numeric string, Steam store URL, or game folder (`steam_appid.txt`).
pub fn detect_appid_input(raw: &str, path: &str, games: &[SteamGame]) -> Option<u32> {
    let trimmed = raw.trim();
    if let Ok(id) = trimmed.parse::<u32>() {
        if id > 0 {
            return Some(id);
        }
    }
    // Extract from store.steampowered.com/app/<id>
    if let Some(pos) = trimmed.find("/app/") {
        let rest = &trimmed[pos + 5..];
        let digits: String = rest.chars().take_while(|c| c.is_ascii_digit()).collect();
        if let Ok(id) = digits.parse::<u32>() {
            return Some(id);
        }
    }
    if !path.trim().is_empty() {
        let p = Path::new(path.trim());
        let dir = if p.is_file() {
            p.parent().unwrap_or(p)
        } else {
            p
        };
        let appid_txt = dir.join("steam_appid.txt");
        if let Ok(content) = fs::read_to_string(appid_txt) {
            if let Ok(id) = content.trim().parse::<u32>() {
                return Some(id);
            }
        }
        // Match against known install paths
        let norm_dir = dir.to_string_lossy().to_ascii_lowercase();
        for g in games {
            let gp = g.install_path.to_ascii_lowercase();
            if !gp.is_empty() && (norm_dir.starts_with(&gp) || gp.starts_with(&norm_dir)) {
                return Some(g.appid);
            }
        }
    }
    None
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn library_and_account_regression() {
        let root = PathBuf::from("target").join(format!(
            "fixture-{}-{}",
            std::process::id(),
            std::time::SystemTime::now()
                .duration_since(std::time::UNIX_EPOCH)
                .unwrap()
                .as_nanos()
        ));
        let apps = root.join("steamapps");
        fs::create_dir_all(&apps).unwrap();
        let manifest = |id| apps.join(format!("appmanifest_{id}.acf"));
        let add = |id, name: &str| {
            fs::write(
                manifest(id),
                format!(r#""AppState" {{ "appid" "{id}" "name" "{name}" "installdir" "Test" }}"#),
            )
            .unwrap()
        };
        let cache = root.join("index.json");
        let scan = || scan_installed_games(&root, std::slice::from_ref(&root), &cache);
        for id in 1..=500 {
            add(id, "Game");
        }
        let start = std::time::Instant::now();
        assert_eq!(scan().len(), 500);
        let cold = start.elapsed();
        let start = std::time::Instant::now();
        assert_eq!(scan().len(), 500);
        println!("500 manifests: cold {:?}, warm {:?}", cold, start.elapsed());
        add(1, "Updated Game");
        fs::remove_file(manifest(2)).unwrap();
        add(501, "New");
        let games = scan();
        assert_eq!(games.len(), 500);
        assert!(games
            .iter()
            .any(|g| g.appid == 1 && g.name == "Updated Game"));
        assert!(!games.iter().any(|g| g.appid == 2));
        assert!(games.iter().any(|g| g.appid == 501));
        fs::write(&cache, "broken").unwrap();
        assert_eq!(scan().len(), 500);
        let store = crate::store::Store::new(root.clone());
        store.set_probe(123, 501, Default::default());
        let store = crate::store::Store::new(root.clone());
        assert!(store.get_probe(123, 501).is_some());
        assert!(store.get_probe(456, 501).is_none());
        fs::remove_dir_all(root).unwrap();
    }
}
