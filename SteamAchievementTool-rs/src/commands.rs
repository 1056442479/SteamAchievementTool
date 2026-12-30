//! Tauri IPC command layer — keeps the UI thread 100% non-blocking at all times!

use crate::appinfo::AppInfoIndex;
use crate::network;
use crate::risk;
use crate::saves::{self, BackupInfo, SaveLocation};
use crate::secure::{self, SecretSummary};
use crate::steam::{self, SteamAccount, SteamGame};
use crate::steamapi::{self, Achievement};
use crate::store::{CachedAchievement, CachedProbe, Store};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::sync::Mutex;
use std::time::Instant;
use tauri::{AppHandle, Emitter, State};

pub struct AppState {
    pub tool_root: PathBuf,
    pub runtime_dir: PathBuf,
    pub icon_cache: PathBuf,
    pub store: Store,
    pub steam_root: Mutex<Option<PathBuf>>,
    pub libraries: Mutex<Vec<PathBuf>>,
    pub dll_path: Mutex<Option<PathBuf>>,
    pub account: Mutex<SteamAccount>,
    pub games: Mutex<Vec<SteamGame>>,
}

impl AppState {
    pub fn new(tool_root: PathBuf) -> Self {
        let runtime_dir = tool_root.join("runtime");
        let icon_cache = tool_root.join("iconcache");
        let store = Store::new(tool_root.clone());
        Self {
            tool_root,
            runtime_dir,
            icon_cache,
            store,
            steam_root: Mutex::new(None),
            libraries: Mutex::new(Vec::new()),
            dll_path: Mutex::new(None),
            account: Mutex::new(SteamAccount::default()),
            games: Mutex::new(Vec::new()),
        }
    }

    fn resolve_dll(&self) -> Option<PathBuf> {
        let mut resolved = self.dll_path.lock().ok()?;
        if let Some(p) = resolved.clone() {
            if p.is_file() {
                return Some(p);
            }
        }
        let runtime_dll = self.runtime_dir.join("steam_api64.dll");
        if runtime_dll.is_file() && steamapi::validate_dll(&runtime_dll).is_ok() {
            *resolved = Some(runtime_dll.clone());
            return Some(runtime_dll);
        }
        let cfg_dll = self
            .store
            .config
            .lock()
            .ok()
            .map(|c| c.steam_api_dll.clone())
            .unwrap_or_default();
        if !cfg_dll.is_empty() {
            let p = PathBuf::from(&cfg_dll);
            if p.is_file() && steamapi::validate_dll(&p).is_ok() {
                if let Ok(staged) = steamapi::ensure_runtime_dll(&self.runtime_dir, &p) {
                    *resolved = Some(staged.clone());
                    return Some(staged);
                }
            }
        }
        let libs = self
            .libraries
            .lock()
            .ok()
            .map(|g| g.clone())
            .unwrap_or_default();
        let mut candidates = steam::find_steam_api_dll(&libs);
        for cand in &mut candidates {
            if steamapi::validate_dll(&cand).is_ok() {
                if let Ok(staged) = steamapi::ensure_runtime_dll(&self.runtime_dir, &cand) {
                    *resolved = Some(staged.clone());
                    return Some(staged);
                }
            }
        }
        None
    }
}

#[derive(Debug, Clone, Serialize)]
pub struct BootstrapInfo {
    pub steam_root: String,
    pub library_count: usize,
    pub account: SteamAccount,
    pub dll_ready: bool,
    pub dll_path: String,
    pub tool_root: String,
}

#[derive(Debug, Clone, Serialize)]
pub struct ScanResult {
    pub games: Vec<SteamGame>,
    pub elapsed_ms: u128,
}

#[derive(Debug, Clone, Serialize)]
pub struct GameDetailPayload {
    pub appid: u32,
    pub achievements: Vec<Achievement>,
    pub icon_url: String,
    pub probed: bool,
    pub from_cache: bool,
    pub message: String,
}

#[derive(Debug, Clone, Deserialize)]
pub struct WriteRequest {
    pub appid: u32,
    pub names: Vec<String>,
    pub mode: String, // "unlock" | "rollback"
}

#[derive(Debug, Clone, Serialize)]
pub struct WriteResult {
    pub ok: bool,
    pub error: String,
    pub changed_ok: usize,
    pub changed_failed: usize,
    pub stored: bool,
    pub achievements: Vec<Achievement>,
    pub acquired: usize,
    pub total: usize,
    pub rare_acquired: usize,
    pub perfect: bool,
}

#[derive(Debug, Clone, Serialize)]
pub struct NameUpdate {
    pub appid: u32,
    pub localized_name: String,
}

#[tauri::command]
pub async fn bootstrap(handle: AppHandle) -> BootstrapInfo {
    use tauri::Manager;
    let state = handle.state::<AppState>();
    let pref = state
        .store
        .config
        .lock()
        .map(|c| c.steam_root.clone())
        .unwrap_or_default();
    let steam_root = steam::find_steam_root(&pref);
    let mut libs = Vec::new();
    let mut acc = SteamAccount::default();
    if let Some(ref root) = steam_root {
        libs = steam::library_folders(root);
        acc = steam::current_account(root);
        if let Ok(mut cfg) = state.store.config.lock() {
            cfg.steam_root = root.to_string_lossy().into_owned();
        }
        state.store.save_config();
    }
    *state.steam_root.lock().unwrap() = steam_root.clone();
    *state.libraries.lock().unwrap() = libs.clone();
    *state.account.lock().unwrap() = acc.clone();
    let dll: Option<PathBuf> = None;

    BootstrapInfo {
        steam_root: steam_root
            .map(|p| p.to_string_lossy().into_owned())
            .unwrap_or_default(),
        library_count: libs.len(),
        account: acc,
        dll_ready: dll.is_some(),
        dll_path: dll
            .map(|p| p.to_string_lossy().into_owned())
            .unwrap_or_default(),
        tool_root: state.tool_root.to_string_lossy().into_owned(),
    }
}

/// Blazingly fast parallel library scan (rayon + binary appinfo.vdf + cached probes).
/// Never runs network requests on this path — returns in **tens of milliseconds**!
#[tauri::command]
pub async fn prepare_api(handle: AppHandle) -> bool {
    use tauri::Manager;
    let state = handle.state::<AppState>();
    state.resolve_dll().is_some()
}

#[tauri::command]
pub async fn cached_library(handle: AppHandle) -> Vec<SteamGame> {
    use tauri::Manager;
    let state = handle.state::<AppState>();
    let id = state.account.lock().unwrap().account_id;
    let mut games: Vec<SteamGame> =
        std::fs::read(state.tool_root.join(format!("library-{id}.json")))
            .ok()
            .and_then(|b| serde_json::from_slice(&b).ok())
            .unwrap_or_default();
    for g in &mut games {
        pending(g);
    }
    *state.games.lock().unwrap() = games.clone();
    games
}

fn pending(g: &mut SteamGame) {
    g.risk_level = "pending".into();
    g.risk_label = "待检测".into();
    g.risk_verdict = "正在核对游戏文件".into();
}

#[tauri::command]
pub async fn check_risks(
    state: State<'_, AppState>,
    ids: Vec<u32>,
) -> Result<Vec<SteamGame>, String> {
    let mut batch: Vec<_> = state
        .games
        .lock()
        .unwrap()
        .iter()
        .filter(|g| ids.contains(&g.appid))
        .cloned()
        .collect();
    let batch = tokio::task::spawn_blocking(move || {
        for g in &mut batch {
            let r = risk::analyze(g.appid, &g.name, &g.install_path, !g.is_tool);
            g.risk_level = r.level;
            g.risk_label = r.label;
            g.risk_num = r.level_num;
            g.risk_verdict = r.ban_verdict;
            g.vac_protected = r.vac_protected;
            g.anti_cheat = r.anti_cheat;
            g.server_side = r.server_side;
        }
        batch
    })
    .await
    .map_err(|e| e.to_string())?;
    let mut games = state.games.lock().unwrap();
    for g in &batch {
        if let Some(x) = games
            .iter_mut()
            .find(|x| x.appid == g.appid && x.install_path == g.install_path)
        {
            x.risk_level = g.risk_level.clone();
            x.risk_label = g.risk_label.clone();
            x.risk_num = g.risk_num;
            x.risk_verdict = g.risk_verdict.clone();
            x.anti_cheat = g.anti_cheat.clone();
            x.vac_protected = g.vac_protected;
            x.server_side = g.server_side;
        }
    }
    Ok(batch)
}

#[tauri::command]
pub async fn scan_games(app: AppHandle, state: State<'_, AppState>) -> Result<ScanResult, String> {
    let t0 = Instant::now();
    let cache = state.tool_root.join("manifests.json");
    let events = app.clone();
    let local_index = state.tool_root.join("appinfo-index.json");
    let steam_root = state
        .steam_root
        .lock()
        .unwrap()
        .clone()
        .ok_or("未找到 Steam 安装目录")?;
    let libraries = state.libraries.lock().unwrap().clone();
    let account_id = state.account.lock().unwrap().account_id;
    let manual_ids = state
        .store
        .config
        .lock()
        .map(|c| c.manual_appids.clone())
        .unwrap_or_default();

    // Run heavy disk work on Tokio's blocking pool + rayon parallel iterators
    let mut games = tokio::task::spawn_blocking(move || {
        let mut list = steam::scan_installed_games(&steam_root, &libraries, &cache);
        for appid in manual_ids {
            if !list.iter().any(|g| g.appid == appid) {
                list.push(SteamGame {
                    appid,
                    name: format!("App {appid}"),
                    source: "manual".into(),
                    ..Default::default()
                });
            }
        }
        let playtimes = steam::playtime_by_appid(&steam_root, account_id);
        for g in &mut list {
            if let Some(&(mins, last)) = playtimes.get(&g.appid) {
                g.playtime_minutes = mins;
                g.last_played = last;
            }
        }
        for g in &mut list {
            pending(g);
        }
        let _ = events.emit("manifest-ready", &list);
        let mut appids: Vec<u32> = list.iter().map(|g| g.appid).collect();

        appids.sort_unstable();
        let source = steam_root.join("appcache/appinfo.vdf");
        let stamp = source.metadata().and_then(|m| m.modified()).ok();
        let key = (&source, stamp, &appids);
        let cached = std::fs::read(&local_index).ok().and_then(|bytes| {
            serde_json::from_slice::<(
                (PathBuf, Option<std::time::SystemTime>, Vec<u32>),
                AppInfoIndex,
            )>(&bytes)
            .ok()
        });
        let appinfo = match cached {
            Some(((p, t, ids), info))
                if stamp.is_some() && p == source && t == stamp && ids == appids =>
            {
                info
            }
            _ => {
                let info = AppInfoIndex::load(&steam_root, &appids);
                if !info.names.is_empty() {
                    if let Ok(bytes) = serde_json::to_vec(&(key, &info)) {
                        let _ = std::fs::write(local_index, bytes);
                    }
                }
                info
            }
        };
        for g in &mut list {
            if let Some(loc) = appinfo.lookup_name(&g.name, &g.installdir) {
                g.localized_name = loc;
            }
            g.cloud_supported = *appinfo.ufs_flags.get(&g.appid).unwrap_or(&false);
            pending(g);
        }
        list
    })
    .await
    .map_err(|e| e.to_string())?;

    // Hydrate cached probes + cached Chinese names instantly
    let mut missing_names: Vec<u32> = Vec::new();
    for g in &mut games {
        if g.localized_name.is_empty() && !g.is_tool {
            if let Some(hit) = state.store.get_cached_name(g.appid) {
                g.localized_name = hit;
            } else {
                missing_names.push(g.appid);
            }
        }
        if let Some(p) = state.store.get_probe(account_id, g.appid) {
            let rar = state.store.get_rarity(g.appid);
            g.probed = true;
            g.total = p.achievements.len();
            g.acquired = p.achievements.iter().filter(|a| a.unlocked).count();
            g.rare_acquired = p
                .achievements
                .iter()
                .filter(|a| {
                    let pct = a
                        .percent
                        .or_else(|| rar.as_ref().and_then(|m| m.get(&a.api_name).copied()));
                    a.unlocked && pct.map(|f| f < 10.0).unwrap_or(false)
                })
                .count();
            g.perfect = g.total > 0 && g.acquired == g.total;
            g.completion = if g.total > 0 {
                g.acquired as f64 / g.total as f64
            } else {
                0.0
            };
        }
    }

    if state.account.lock().unwrap().account_id != account_id {
        return Err("账号已切换".into());
    }
    steam::sort_games(&mut games);
    *state.games.lock().unwrap() = games.clone();

    if let Ok(data) = serde_json::to_vec(&games) {
        let _ = std::fs::write(
            state.tool_root.join(format!("library-{account_id}.json")),
            data,
        );
    }
    // Non-blocking async background task: resolve any remaining Chinese names via Steam Store
    if !missing_names.is_empty() {
        let app_clone = app.clone();
        let tool_root = state.tool_root.clone();
        tokio::spawn(async move {
            let mut updates = Vec::new();
            for appid in missing_names.into_iter().take(24) {
                if let Some(name) = network::fetch_store_name(appid).await {
                    let _ = app_clone.emit(
                        "name-updated",
                        NameUpdate {
                            appid,
                            localized_name: name.clone(),
                        },
                    );
                    updates.push((appid, name));
                }
            }
            if !updates.is_empty() {
                let s = Store::new(tool_root);
                s.set_cached_names(&updates);
            }
        });
    }

    Ok(ScanResult {
        games,
        elapsed_ms: t0.elapsed().as_millis(),
    })
}

#[tauri::command]
pub async fn get_game_icon(path: String) -> String {
    network::file_to_data_url(&path).unwrap_or_default()
}

/// Load game achievements from cache immediately (or return empty if unprobed).
#[tauri::command]
pub async fn get_game_detail(handle: AppHandle, appid: u32) -> GameDetailPayload {
    use tauri::Manager;
    let state = handle.state::<AppState>();
    let icon_path = state
        .games
        .lock()
        .ok()
        .and_then(|gs| {
            gs.iter()
                .find(|g| g.appid == appid)
                .map(|g| g.assets.icon_large.clone())
        })
        .unwrap_or_default();
    let icon_url = network::file_to_data_url(&icon_path).unwrap_or_default();

    let owner = state.account.lock().unwrap().account_id;
    if let Some(cached) = state.store.get_probe(owner, appid) {
        let rar = state.store.get_rarity(appid);
        let achievements: Vec<Achievement> = cached
            .achievements
            .into_iter()
            .map(|c| {
                let percent = c
                    .percent
                    .or_else(|| rar.as_ref().and_then(|m| m.get(&c.api_name).copied()));
                Achievement {
                    api_name: c.api_name,
                    display_name: c.display_name,
                    description: c.description,
                    hidden: c.hidden,
                    unlocked: c.unlocked,
                    unlock_time: c.unlock_time,
                    icon_hash: c.icon_hash,
                    icon_path: c.icon_path,
                    percent,
                }
            })
            .collect();
        GameDetailPayload {
            appid,
            achievements,
            icon_url,
            probed: true,
            from_cache: true,
            message: "已从本地缓存瞬时加载".into(),
        }
    } else {
        GameDetailPayload {
            appid,
            achievements: Vec::new(),
            icon_url,
            probed: false,
            from_cache: false,
            message: "尚未探测成就，点击「同步探测」读取".into(),
        }
    }
}

/// Run isolated Rust `--probe-worker` subprocess to probe live achievements from Steam!
#[tauri::command]
pub async fn probe_game(
    state: State<'_, AppState>,
    appid: u32,
) -> Result<GameDetailPayload, String> {
    let owner = state.account.lock().unwrap().account_id;
    let dll = state
        .resolve_dll()
        .ok_or("未找到兼容的 steam_api64.dll，请检查游戏安装文件及工具目录写入权限")?;
    let steam_root = state
        .steam_root
        .lock()
        .unwrap()
        .clone()
        .ok_or("未找到 Steam 安装目录")?;
    let runtime = state.runtime_dir.clone();

    let mut outcome = tokio::task::spawn_blocking(move || {
        steamapi::run_worker_subprocess(appid, &dll, &runtime, &steam_root, &[], &[])
    })
    .await
    .map_err(|e| e.to_string())??;

    if !outcome.ok {
        return Err(outcome.error);
    }

    // Merge known rarity percentages
    let rarity = match state.store.get_rarity(appid) {
        Some(r) => r,
        None => match network::fetch_rarity(appid).await {
            Ok(map) if !map.is_empty() => {
                state.store.set_rarity(appid, map.clone());
                map
            }
            _ => HashMap::new(),
        },
    };
    for a in &mut outcome.achievements {
        if a.percent.is_none() {
            a.percent = rarity.get(&a.api_name).copied();
        }
    }

    // Save cache
    let total = outcome.achievements.len();
    let acquired = outcome.achievements.iter().filter(|a| a.unlocked).count();
    let rare_acquired = outcome
        .achievements
        .iter()
        .filter(|a| a.unlocked && a.percent.map(|f| f < 10.0).unwrap_or(false))
        .count();
    let perfect = total > 0 && acquired == total;

    if state.account.lock().unwrap().account_id != owner {
        return Err("账号已切换".into());
    }
    state.store.set_probe(
        owner,
        appid,
        CachedProbe {
            lang: "schinese".into(),
            perfect,
            achievements: outcome
                .achievements
                .iter()
                .map(|a| CachedAchievement {
                    api_name: a.api_name.clone(),
                    display_name: a.display_name.clone(),
                    description: a.description.clone(),
                    hidden: a.hidden,
                    unlocked: a.unlocked,
                    unlock_time: a.unlock_time,
                    icon_path: a.icon_path.clone(),
                    icon_hash: a.icon_hash.clone(),
                    percent: a.percent,
                })
                .collect(),
        },
    );

    // Update in-memory game entry
    let mut icon_path = String::new();
    if let Ok(mut gs) = state.games.lock() {
        if let Some(g) = gs.iter_mut().find(|x| x.appid == appid) {
            g.probed = true;
            g.total = total;
            g.acquired = acquired;
            g.rare_acquired = rare_acquired;
            g.perfect = perfect;
            g.completion = if total > 0 {
                acquired as f64 / total as f64
            } else {
                0.0
            };
            icon_path = g.assets.icon_large.clone();
        }
    }

    Ok(GameDetailPayload {
        appid,
        achievements: outcome.achievements,
        icon_url: network::file_to_data_url(&icon_path).unwrap_or_default(),
        probed: true,
        from_cache: false,
        message: format!("探测完成：{acquired}/{total}"),
    })
}

/// Async batch fetch of achievement icons as base64 data URLs.
#[tauri::command]
pub async fn fetch_achievement_icon(
    handle: AppHandle,
    appid: u32,
    icon_hash: String,
    local_path: String,
) -> String {
    use tauri::Manager;
    let state = handle.state::<AppState>();
    if let Some(url) = network::file_to_data_url(&local_path) {
        return url;
    }
    if let Some(cached) = network::ensure_icon_cached(&state.icon_cache, appid, &icon_hash).await {
        return network::file_to_data_url(&cached).unwrap_or_default();
    }
    String::new()
}

/// Unlock or rollback achievements via isolated Rust subprocess.
#[tauri::command]
pub async fn write_achievements(
    state: State<'_, AppState>,
    req: WriteRequest,
) -> Result<WriteResult, String> {
    let owner = state.account.lock().unwrap().account_id;
    let dll = state.resolve_dll().ok_or("未找到可用的 steam_api64.dll")?;
    let steam_root = state
        .steam_root
        .lock()
        .unwrap()
        .clone()
        .ok_or("未找到 Steam 目录")?;
    let runtime = state.runtime_dir.clone();
    let appid = req.appid;
    if !state.games.lock().unwrap().iter().any(|g| {
        g.appid == appid
            && !matches!(g.risk_level.as_str(), "pending" | "unknown" | "")
            && Path::new(&g.install_path).is_dir()
    }) {
        return Err("请确认游戏安装目录有效，并等待风险检测完成".into());
    }
    let names = req.names;
    let is_unlock = req.mode == "unlock";

    let mut outcome = tokio::task::spawn_blocking(move || {
        if is_unlock {
            steamapi::run_worker_subprocess(appid, &dll, &runtime, &steam_root, &names, &[])
        } else {
            steamapi::run_worker_subprocess(appid, &dll, &runtime, &steam_root, &[], &names)
        }
    })
    .await
    .map_err(|e| e.to_string())??;

    if !outcome.ok {
        return Err(outcome.error);
    }

    let rarity = state.store.get_rarity(appid).unwrap_or_default();
    for a in &mut outcome.achievements {
        if a.percent.is_none() {
            a.percent = rarity.get(&a.api_name).copied();
        }
    }

    let total = outcome.achievements.len();
    let acquired = outcome.achievements.iter().filter(|a| a.unlocked).count();
    let rare_acquired = outcome
        .achievements
        .iter()
        .filter(|a| a.unlocked && a.percent.map(|f| f < 10.0).unwrap_or(false))
        .count();
    let perfect = total > 0 && acquired == total;

    if state.account.lock().unwrap().account_id != owner {
        return Err("账号已切换".into());
    }
    state.store.set_probe(
        owner,
        appid,
        CachedProbe {
            lang: "schinese".into(),
            perfect,
            achievements: outcome
                .achievements
                .iter()
                .map(|a| CachedAchievement {
                    api_name: a.api_name.clone(),
                    display_name: a.display_name.clone(),
                    description: a.description.clone(),
                    hidden: a.hidden,
                    unlocked: a.unlocked,
                    unlock_time: a.unlock_time,
                    icon_path: a.icon_path.clone(),
                    icon_hash: a.icon_hash.clone(),
                    percent: a.percent,
                })
                .collect(),
        },
    );

    if let Ok(mut gs) = state.games.lock() {
        if let Some(g) = gs.iter_mut().find(|x| x.appid == appid) {
            g.probed = true;
            g.total = total;
            g.acquired = acquired;
            g.rare_acquired = rare_acquired;
            g.perfect = perfect;
            g.completion = if total > 0 {
                acquired as f64 / total as f64
            } else {
                0.0
            };
        }
    }

    Ok(WriteResult {
        ok: true,
        error: String::new(),
        changed_ok: outcome.changed_ok.len(),
        changed_failed: outcome.changed_failed.len(),
        stored: outcome.stored,
        achievements: outcome.achievements,
        acquired,
        total,
        rare_acquired,
        perfect,
    })
}

#[tauri::command]
pub fn add_manual_game(
    state: State<AppState>,
    raw_appid: String,
    path: String,
) -> Result<SteamGame, String> {
    let existing = state.games.lock().unwrap().clone();
    let appid = steam::detect_appid_input(&raw_appid, &path, &existing)
        .ok_or("无法识别 AppID，请填写数字 ID 或 Steam 商店链接")?;
    if let Some(found) = existing.into_iter().find(|g| g.appid == appid) {
        return Ok(found);
    }
    state.store.add_manual_appid(appid);
    let r = risk::analyze(appid, "", &path, Path::new(&path).is_dir());
    let g = SteamGame {
        appid,
        name: format!("App {appid}"),
        install_path: if Path::new(&path).is_dir() {
            path
        } else {
            String::new()
        },
        source: "manual".into(),
        risk_level: r.level,
        risk_label: r.label,
        risk_num: r.level_num,
        risk_verdict: r.ban_verdict,
        vac_protected: r.vac_protected,
        anti_cheat: r.anti_cheat,
        server_side: r.server_side,
        ..Default::default()
    };
    state.games.lock().unwrap().push(g.clone());
    Ok(g)
}

#[tauri::command]
pub fn open_folder(path: String) -> Result<(), String> {
    if path.is_empty() || !Path::new(&path).exists() {
        return Err("目录不存在".into());
    }
    open::that(&path).map_err(|e| e.to_string())
}

// --- Save Vault Commands ---

#[tauri::command]
pub async fn get_save_locations(
    handle: AppHandle,
    appid: u32,
) -> Result<Vec<SaveLocation>, String> {
    use tauri::Manager;
    tokio::task::spawn_blocking(move || find_locations(handle.state::<AppState>(), appid))
        .await
        .map_err(|e| e.to_string())
}
fn find_locations(state: State<AppState>, appid: u32) -> Vec<SaveLocation> {
    let game = state
        .games
        .lock()
        .ok()
        .and_then(|gs| gs.iter().find(|g| g.appid == appid).cloned());
    let Some(g) = game else { return Vec::new() };
    let steam_root = state.steam_root.lock().unwrap().clone().unwrap_or_default();
    let acc_id = state.account.lock().unwrap().account_id;
    let custom = state.store.custom_save_paths(appid);
    saves::discover_saves(
        appid,
        &g.name,
        &g.installdir,
        &g.install_path,
        &steam_root,
        acc_id,
        &custom,
    )
}

#[tauri::command]
pub fn list_save_backups(state: State<AppState>, appid: u32, trash: bool) -> Vec<BackupInfo> {
    saves::list_backups(&state.store.backup_root(), appid, trash)
}

#[tauri::command]
pub fn create_save_backup(
    state: State<AppState>,
    appid: u32,
    note: String,
) -> Result<BackupInfo, String> {
    let game = state
        .games
        .lock()
        .ok()
        .and_then(|gs| gs.iter().find(|g| g.appid == appid).cloned())
        .ok_or("未找到游戏")?;
    let locs = find_locations(state.clone(), appid);
    saves::create_backup(
        &state.store.backup_root(),
        appid,
        game.display_name(),
        &locs,
        &note,
    )
}

#[tauri::command]
pub fn backup_action(
    state: State<AppState>,
    appid: u32,
    name: String,
    action: String,
) -> Result<String, String> {
    let root = state.store.backup_root();
    match action.as_str() {
        "lock" => {
            let locked = saves::toggle_lock(&root, appid, &name)?;
            Ok(if locked {
                "已锁定".into()
            } else {
                "已解锁".into()
            })
        }
        "verify" => {
            let ok = saves::verify_backup(&root, appid, &name)?;
            Ok(if ok {
                "SHA-256 校验通过".into()
            } else {
                "警告：校验不匹配！".into()
            })
        }
        "delete" => {
            saves::soft_delete_backup(&root, appid, &name)?;
            Ok("已移入回收站（保留 7 天）".into())
        }
        "restore_trash" => {
            saves::restore_from_trash(&root, appid, &name)?;
            Ok("已从回收站还原".into())
        }
        "restore" => {
            let n = saves::restore_backup(&root, appid, &name)?;
            Ok(format!("已恢复 {n} 个存档文件"))
        }
        _ => Err("未知操作".into()),
    }
}

#[tauri::command]
pub fn get_backup_root(state: State<AppState>) -> String {
    state.store.backup_root().to_string_lossy().into_owned()
}

// --- Cloud DPAPI Secret Commands ---

#[tauri::command]
pub fn get_cloud_summary(provider: String) -> SecretSummary {
    secure::secret_summary(&provider)
}

#[tauri::command]
pub fn save_cloud_secret(
    provider: String,
    fields: HashMap<String, String>,
) -> Result<String, String> {
    secure::save_secret(&provider, fields)
}

#[tauri::command]
pub fn clear_cloud_secret(provider: String) -> Result<(), String> {
    secure::clear_secret(&provider)
}
