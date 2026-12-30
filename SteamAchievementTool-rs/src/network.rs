//! Async non-blocking network helpers (runs strictly off the UI thread!).
//! - Global achievement rarity percentages from Steam Web API
//! - Localized Chinese game names from Steam Store API
//! - Local image bytes -> base64 data URL (zero CORS / asset-protocol issues)

use base64::engine::general_purpose::STANDARD as B64;
use base64::Engine;
use std::collections::HashMap;
use std::fs;
use std::path::Path;
use std::time::Duration;

fn build_client(timeout_secs: u64) -> reqwest::Client {
    reqwest::Client::builder()
        .timeout(Duration::from_secs(timeout_secs))
        .user_agent("SteamAchieveTool-NEXUS/3.0")
        .build()
        .unwrap_or_else(|_| reqwest::Client::new())
}

/// Convert a local image file to a `data:image/...;base64,...` URI.
pub fn file_to_data_url(path: &str) -> Option<String> {
    if path.is_empty() {
        return None;
    }
    let p = Path::new(path);
    if !p.is_file() {
        return None;
    }
    let bytes = fs::read(p).ok()?;
    if bytes.len() < 32 || bytes.len() > 2_000_000 {
        return None;
    }
    let mime = match p.extension().and_then(|e| e.to_str()).map(|s| s.to_ascii_lowercase()).as_deref() {
        Some("png") => "image/png",
        Some("webp") => "image/webp",
        _ => "image/jpeg",
    };
    Some(format!("data:{mime};base64,{}", B64.encode(bytes)))
}

/// Fetch global achievement percentages for `appid` from Steam's public Web API.
pub async fn fetch_rarity(appid: u32) -> Result<HashMap<String, f64>, String> {
    let url = format!(
        "https://api.steampowered.com/ISteamUserStats/GetGlobalAchievementPercentagesForApp/v2/?gameid={appid}"
    );
    let client = build_client(6);
    let resp = client.get(&url).send().await.map_err(|e| e.to_string())?;
    let json: serde_json::Value = resp.json().await.map_err(|e| e.to_string())?;
    let mut map = HashMap::new();
    if let Some(arr) = json
        .pointer("/achievementpercentages/achievements")
        .and_then(|v| v.as_array())
    {
        for item in arr {
            let name = item.get("name").and_then(|v| v.as_str()).unwrap_or("");
            let pct = item.get("percent").and_then(|v| {
                v.as_f64().or_else(|| v.as_str().and_then(|s| s.parse::<f64>().ok()))
            });
            if !name.is_empty() {
                if let Some(f) = pct {
                    map.insert(name.to_string(), f);
                }
            }
        }
    }
    Ok(map)
}

/// Fetch localized Chinese game name via Steam Store `appdetails` API.
pub async fn fetch_store_name(appid: u32) -> Option<String> {
    let url = format!(
        "https://store.steampowered.com/api/appdetails?appids={appid}&l=schinese&filters=basic"
    );
    let client = build_client(5);
    let resp = client.get(&url).send().await.ok()?;
    let json: serde_json::Value = resp.json().await.ok()?;
    let key = appid.to_string();
    let entry = json.get(&key)?;
    if !entry.get("success").and_then(|v| v.as_bool()).unwrap_or(false) {
        return None;
    }
    let name = entry.pointer("/data/name")?.as_str()?.trim().to_string();
    if name.is_empty() { None } else { Some(name) }
}

/// Fetch and cache an achievement icon from Steam CDN, returning its local path.
pub async fn ensure_icon_cached(icon_cache: &Path, appid: u32, icon_hash: &str) -> Option<String> {
    if icon_hash.is_empty() {
        return None;
    }
    let dir = icon_cache.join(appid.to_string());
    let file_name = if icon_hash.contains('.') {
        icon_hash.to_string()
    } else {
        format!("{icon_hash}.jpg")
    };
    let target = dir.join(&file_name);
    if target.is_file() {
        return Some(target.to_string_lossy().into_owned());
    }
    let _ = fs::create_dir_all(&dir);
    let url = format!(
        "https://cdn.steamstatic.com/steamcommunity/public/images/apps/{appid}/{file_name}"
    );
    let client = build_client(6);
    let resp = client.get(&url).send().await.ok()?;
    if !resp.status().is_success() {
        return None;
    }
    let bytes = resp.bytes().await.ok()?;
    if bytes.len() < 64 {
        return None;
    }
    fs::write(&target, &bytes).ok()?;
    Some(target.to_string_lossy().into_owned())
}
