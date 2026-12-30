// Hide console window in release builds (still prints stdout when invoked with --probe-worker!)
#![cfg_attr(not(debug_assertions), windows_subsystem = "windows")]

mod appinfo;
mod commands;
mod network;
mod risk;
mod saves;
mod schema;
mod secure;
mod steam;
mod steamapi;
mod store;
mod vdf;

use commands::AppState;
use std::path::PathBuf;
use std::time::Duration;
use tauri::{Emitter, Manager};

fn resolve_tool_root() -> PathBuf {
    let exe_dir = std::env::current_exe()
        .ok()
        .and_then(|p| p.parent().map(|d| d.to_path_buf()))
        .unwrap_or_else(|| PathBuf::from("."));
    exe_dir.join("NexusData")
}

fn main() {
    let args: Vec<String> = std::env::args().collect();
    // Ultra-fast isolated probe worker mode: never boots WebView2/Tauri (~15ms cold start!)
    if let Some(pos) = args.iter().position(|a| a == "--probe-worker") {
        let code = steamapi::run_probe_worker(&args[pos + 1..]);
        std::process::exit(code);
    }

    let tool_root = resolve_tool_root();
    let _ = std::fs::create_dir_all(&tool_root);
    let state = AppState::new(tool_root);

    tauri::Builder::default()
        .manage(state)
        .setup(|app| {
            // Live 3-second Steam login watchdog emitting events without blocking UI
            let handle = app.handle().clone();
            tauri::async_runtime::spawn(async move {
                let mut last_sig: Option<(bool, u32)> = None;
                loop {
                    let sig = (steam::is_steam_running(), steam::active_user_id());
                    if Some(sig) != last_sig {
                        last_sig = Some(sig);
                        let state = handle.state::<AppState>();
                        let root_opt = state.steam_root.lock().ok().and_then(|g| g.clone());
                        if let Some(root) = root_opt {
                            let acc = steam::current_account(&root);
                            *state.account.lock().unwrap() = acc.clone();
                            let _ = handle.emit("account-changed", acc);
                        }
                    }
                    tokio::time::sleep(Duration::from_secs(3)).await;
                }
            });
            Ok(())
        })
        .invoke_handler(tauri::generate_handler![
            commands::bootstrap,
            commands::prepare_api,
            commands::cached_library,
            commands::check_risks,
            commands::cached_library,
            commands::prepare_api,
            commands::scan_games,
            commands::get_game_icon,
            commands::get_game_detail,
            commands::probe_game,
            commands::fetch_achievement_icon,
            commands::write_achievements,
            commands::add_manual_game,
            commands::open_folder,
            commands::get_save_locations,
            commands::list_save_backups,
            commands::create_save_backup,
            commands::backup_action,
            commands::get_backup_root,
            commands::get_cloud_summary,
            commands::save_cloud_secret,
            commands::clear_cloud_secret,
        ])
        .run(tauri::generate_context!())
        .expect("error while running Steam Achievement Tool (NEXUS HUD v3.0)");
}
