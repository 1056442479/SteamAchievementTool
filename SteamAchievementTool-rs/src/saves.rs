//! Game save discovery, read-only location listing, snapshot backup (ZIP + SHA-256),
//! lock, note editing, 7-day soft-delete trash, and restore.

use chrono::{DateTime, Local};
use serde::{Deserialize, Serialize};
use sha2::{Digest, Sha256};
use std::fs::{self, File};
use std::io::{self, Read, Write};
use std::path::{Path, PathBuf};
use walkdir::WalkDir;
use zip::write::SimpleFileOptions;
use zip::{ZipArchive, ZipWriter};

const TRASH_DIR: &str = ".trash";
const MANIFEST_NAME: &str = "manifest.json";
const DATA_NAME: &str = "data.zip";

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SaveLocation {
    pub kind: String,
    pub path: String,
    pub total_size: u64,
    pub file_count: usize,
    pub modified: String,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BackupSource {
    pub kind: String,
    pub path: String,
}

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct BackupManifest {
    pub appid: u32,
    pub name: String,
    pub created: i64,
    pub total_size: u64,
    pub file_count: usize,
    pub sha256: String,
    #[serde(default)]
    pub note: String,
    #[serde(default)]
    pub locked: bool,
    #[serde(default)]
    pub deleted_at: i64,
    #[serde(default)]
    pub cloud_provider: String,
    #[serde(default)]
    pub sources: Vec<BackupSource>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct BackupInfo {
    pub name: String,
    pub created_text: String,
    pub created: i64,
    pub total_size: u64,
    pub file_count: usize,
    pub note: String,
    pub locked: bool,
    pub verified: bool,
    pub deleted: bool,
    pub cloud_provider: String,
    pub folder: String,
}

fn dir_stats(path: &Path) -> (u64, usize, String) {
    let mut size = 0u64;
    let mut count = 0usize;
    let mut latest = None;
    for entry in WalkDir::new(path)
        .max_depth(8)
        .into_iter()
        .filter_map(|e| e.ok())
    {
        if entry.file_type().is_file() {
            if let Ok(meta) = entry.metadata() {
                size += meta.len();
                count += 1;
                if let Ok(m) = meta.modified() {
                    if latest.map(|l| m > l).unwrap_or(true) {
                        latest = Some(m);
                    }
                }
            }
        }
    }
    let modified = latest
        .map(|t| {
            let dt: DateTime<Local> = t.into();
            dt.format("%Y-%m-%d %H:%M").to_string()
        })
        .unwrap_or_else(|| "—".into());
    (size, count, modified)
}

fn safe_name(raw: &str) -> String {
    raw.chars()
        .map(|c| {
            if "<>:\"/\\|?*".contains(c) || c.is_control() {
                '_'
            } else {
                c
            }
        })
        .collect::<String>()
        .trim()
        .to_string()
}

fn local_low_saves(
    base: &Path,
    install: &Path,
    cache: &Path,
    appid: u32,
    names: &[String],
) -> Vec<PathBuf> {
    let mut result = Vec::new();
    let mut products = names.to_vec();
    let mut exact = Vec::new();
    // Only accept individual Windows directory names from game metadata.
    let valid =
        |s: &str| !s.is_empty() && !s.ends_with(['.', ' ']) && !s.contains(['/', '\\', ':', '\0']);
    let inside = |p: &Path| match (base.canonicalize(), p.canonicalize()) {
        (Ok(root), Ok(full)) => full.starts_with(&root) && root != full,
        _ => false,
    };
    if !install.as_os_str().is_empty() {
        for entry in fs::read_dir(install).into_iter().flatten().flatten() {
            let name = entry.file_name().to_string_lossy().to_lowercase();
            let Some(stem) = name.strip_suffix("_data") else {
                continue;
            };
            if !entry.file_type().is_ok_and(|t| t.is_dir()) {
                continue;
            }
            if stem.len() >= 3 {
                products.push(stem.into());
            }
            if let Ok(text) = fs::read_to_string(entry.path().join("app.info")) {
                let mut lines = text.trim_start_matches('\u{feff}').lines().map(str::trim);
                if let (Some(company), Some(product)) = (lines.next(), lines.next()) {
                    if valid(company) && valid(product) {
                        let p = base.join(company).join(product);
                        if p.is_dir() && inside(&p) {
                            exact.push(p);
                        }
                    }
                }
            }
        }
    }
    if exact.is_empty() {
        for company in fs::read_dir(base).into_iter().flatten().flatten() {
            if !company.file_type().is_ok_and(|t| t.is_dir()) {
                continue;
            }
            for entry in fs::read_dir(company.path()).into_iter().flatten().flatten() {
                if products
                    .iter()
                    .any(|s| s.to_lowercase() == entry.file_name().to_string_lossy().to_lowercase())
                    && entry.path().is_dir()
                    && inside(&entry.path())
                {
                    exact.push(entry.path());
                }
            }
        }
    }
    for dir in exact {
        let mut found = false;
        for sub in [
            "Saves",
            "Save",
            "SaveData",
            "SaveGames",
            "Saved",
            "SaveGame",
        ] {
            let p = dir.join(sub);
            if p.is_dir()
                && inside(&p)
                && fs::read_dir(&p).is_ok_and(|mut entries| entries.next().is_some())
            {
                result.push(p);
                found = true;
            }
        }
        if !found
            && fs::read_dir(&dir).into_iter().flatten().flatten().any(|e| {
                let n = e.file_name().to_string_lossy().to_lowercase();
                !matches!(
                    n.as_str(),
                    "player.log" | "player-prev.log" | "steam_autocloud.vdf"
                )
            })
        {
            result.push(dir);
        }
    }
    // Steam Auto-Cloud root 12 is WinAppDataLocalLow. Verify the actual file.
    if cache.is_file() {
        let map = crate::vdf::load_text(cache);
        if let Some(files) = map.get(&appid.to_string()).and_then(|v| v.as_map()) {
            for (key, v) in files {
                if v.as_map()
                    .and_then(|m| m.get("root"))
                    .and_then(|v| v.as_u64())
                    != Some(12)
                {
                    continue;
                }
                let parts: Vec<_> = key.split(['/', '\\']).collect();
                if parts.len() < 3 || !parts.iter().all(|s| valid(s)) {
                    continue;
                }
                let file = base.join(parts.iter().collect::<PathBuf>());
                if file.is_file() && inside(&file) {
                    let dir = file.parent().unwrap();
                    if !result
                        .iter()
                        .any(|p| dir.starts_with(p) || p.starts_with(dir))
                    {
                        result.push(dir.to_owned());
                    }
                }
            }
        }
    }
    result
}

#[test]
fn unity_save_locations() {
    let root = PathBuf::from("target").join(format!(
        "unity-save-{}",
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    ));
    let base = root.join("LocalLow");
    let install = root.join("Escape from Duckov");
    let data = install.join("Duckov_Data");
    let saves = base.join("TeamSoda/Duckov/Saves");
    let cache = root.join("remotecache.vdf");
    fs::create_dir_all(&data).unwrap();
    fs::create_dir_all(&saves).unwrap();
    fs::write(data.join("app.info"), "TeamSoda\r\nDuckov").unwrap();
    fs::write(saves.join("Save_1.sav"), b"test").unwrap();
    fs::write(saves.parent().unwrap().join("Player.log"), b"log").unwrap();
    fs::write(&cache,r#""3167020" { "TeamSoda/Duckov/Saves/Save_1.sav" { "root" "12" } "../Escape from Duckov/Duckov_Data/app.info" { "root" "12" } }"#).unwrap();
    let scan = || local_low_saves(&base, &install, &cache, 3167020, &[]);
    assert_eq!(scan(), vec![saves.clone()]);
    fs::remove_file(data.join("app.info")).unwrap();
    assert_eq!(
        local_low_saves(&base, &install, Path::new(""), 3167020, &[]),
        vec![saves.clone()]
    );
    assert_eq!(
        local_low_saves(&base, Path::new(""), &cache, 3167020, &[]),
        vec![saves]
    );
    assert!(local_low_saves(&base, Path::new(""), &cache, 1, &[]).is_empty());
    fs::remove_dir_all(root).unwrap();
}

pub fn discover_saves(
    appid: u32,
    game_name: &str,
    installdir: &str,
    install_path: &str,
    steam_root: &Path,
    account_id: u64,
    custom_paths: &[String],
) -> Vec<SaveLocation> {
    let mut out = Vec::new();
    let mut seen = std::collections::HashSet::new();

    let mut push_if_exists = |kind: &str, p: PathBuf| {
        if p.is_dir() {
            let key = p.to_string_lossy().to_ascii_lowercase();
            if seen.insert(key) {
                let (total_size, file_count, modified) = dir_stats(&p);
                if file_count > 0 {
                    out.push(SaveLocation {
                        kind: kind.into(),
                        path: p.to_string_lossy().into_owned(),
                        total_size,
                        file_count,
                        modified,
                    });
                }
            }
        }
    };

    // 1. Steam Cloud remote folder
    if account_id > 0 && !steam_root.as_os_str().is_empty() {
        let remote = steam_root
            .join("userdata")
            .join(account_id.to_string())
            .join(appid.to_string())
            .join("remote");
        push_if_exists("Steam 云存档", remote);
    }

    // 2. Custom paths
    for c in custom_paths {
        push_if_exists("自定义路径", PathBuf::from(c));
    }

    // 3. Common Windows save roots matching game name / installdir
    let needles: Vec<String> = [game_name, installdir]
        .iter()
        .map(|s| s.trim().to_ascii_lowercase())
        .filter(|s| s.len() >= 3)
        .collect();

    if let Some(home) = dirs::home_dir() {
        let cache = if account_id > 0 && !steam_root.as_os_str().is_empty() {
            steam_root
                .join("userdata")
                .join(account_id.to_string())
                .join(appid.to_string())
                .join("remotecache.vdf")
        } else {
            PathBuf::new()
        };
        for p in local_low_saves(
            &home.join("AppData/LocalLow"),
            Path::new(install_path),
            &cache,
            appid,
            &needles,
        ) {
            push_if_exists("本地存档 · LocalLow", p);
        }
        let candidates = [
            ("已保存的游戏", home.join("Saved Games")),
            ("文档", home.join("Documents")),
            ("文档\\My Games", home.join("Documents").join("My Games")),
            ("AppData\\Local", home.join("AppData").join("Local")),
            ("AppData\\Roaming", home.join("AppData").join("Roaming")),
            ("AppData\\LocalLow", home.join("AppData").join("LocalLow")),
        ];
        for (kind, base) in candidates {
            if !base.is_dir() {
                continue;
            }
            if let Ok(entries) = fs::read_dir(&base) {
                for entry in entries.flatten() {
                    let p = entry.path();
                    if !p.is_dir() {
                        continue;
                    }
                    let fname = entry.file_name().to_string_lossy().to_ascii_lowercase();
                    if needles
                        .iter()
                        .any(|n| fname == *n || fname.contains(n.as_str()))
                    {
                        push_if_exists(kind, p);
                    }
                }
            }
        }
    }

    // 4. Common installdir/Saved subfolders
    if !install_path.is_empty() {
        for sub in [
            "Saved",
            "Saves",
            "Save",
            "SaveData",
            "SaveGames",
            "SaveGame",
            "userdata",
        ] {
            push_if_exists("游戏目录", Path::new(install_path).join(sub));
        }
    }

    out
}

pub fn list_backups(backup_root: &Path, appid: u32, trash: bool) -> Vec<BackupInfo> {
    let dir = if trash {
        backup_root.join(TRASH_DIR).join(appid.to_string())
    } else {
        backup_root.join(appid.to_string())
    };
    let mut out = Vec::new();
    let Ok(entries) = fs::read_dir(&dir) else {
        return out;
    };
    for entry in entries.flatten() {
        let folder = entry.path();
        if !folder.is_dir() {
            continue;
        }
        let manifest_path = folder.join(MANIFEST_NAME);
        let Ok(raw) = fs::read_to_string(&manifest_path) else {
            continue;
        };
        let Ok(m) = serde_json::from_str::<BackupManifest>(&raw) else {
            continue;
        };
        let dt = DateTime::from_timestamp(m.created, 0)
            .map(|u| {
                u.with_timezone(&Local)
                    .format("%Y-%m-%d %H:%M:%S")
                    .to_string()
            })
            .unwrap_or_else(|| "—".into());
        out.push(BackupInfo {
            name: m.name,
            created_text: dt,
            created: m.created,
            total_size: m.total_size,
            file_count: m.file_count,
            note: m.note,
            locked: m.locked,
            verified: !m.sha256.is_empty(),
            deleted: trash || m.deleted_at > 0,
            cloud_provider: m.cloud_provider,
            folder: folder.to_string_lossy().into_owned(),
        });
    }
    out.sort_by(|a, b| b.created.cmp(&a.created));
    out
}

fn sha256_file(path: &Path) -> Result<String, String> {
    let mut file = File::open(path).map_err(|e| e.to_string())?;
    let mut hasher = Sha256::new();
    let mut buf = [0u8; 65536];
    loop {
        let n = file.read(&mut buf).map_err(|e| e.to_string())?;
        if n == 0 {
            break;
        }
        hasher.update(&buf[..n]);
    }
    Ok(format!("{:x}", hasher.finalize()))
}

pub fn create_backup(
    backup_root: &Path,
    appid: u32,
    game_name: &str,
    locations: &[SaveLocation],
    note: &str,
) -> Result<BackupInfo, String> {
    if locations.is_empty() {
        return Err("没有可备份的存档位置".into());
    }
    let now = Local::now();
    let snap_name = format!(
        "{}_{}",
        safe_name(game_name).replace(' ', ""),
        now.format("%Y%m%d-%H%M%S")
    );
    let folder = backup_root.join(appid.to_string()).join(&snap_name);
    fs::create_dir_all(&folder).map_err(|e| format!("创建备份目录失败: {e}"))?;

    let zip_path = folder.join(DATA_NAME);
    let zip_file = File::create(&zip_path).map_err(|e| format!("创建压缩包失败: {e}"))?;
    let mut zip = ZipWriter::new(zip_file);
    let opts = SimpleFileOptions::default().compression_method(zip::CompressionMethod::Deflated);

    let mut total_size = 0u64;
    let mut file_count = 0usize;
    let mut sources = Vec::new();

    for (idx, loc) in locations.iter().enumerate() {
        let root = Path::new(&loc.path);
        if !root.is_dir() {
            continue;
        }
        sources.push(BackupSource {
            kind: loc.kind.clone(),
            path: loc.path.clone(),
        });
        for entry in WalkDir::new(root).into_iter().filter_map(|e| e.ok()) {
            if !entry.file_type().is_file() {
                continue;
            }
            let rel = entry.path().strip_prefix(root).unwrap_or(entry.path());
            let zip_name = format!("{idx}/{}", rel.to_string_lossy().replace('\\', "/"));
            zip.start_file(&zip_name, opts).map_err(|e| e.to_string())?;
            let mut f = File::open(entry.path()).map_err(|e| e.to_string())?;
            let written = io::copy(&mut f, &mut zip).map_err(|e| e.to_string())?;
            total_size += written;
            file_count += 1;
        }
    }
    zip.finish().map_err(|e| e.to_string())?;
    let sha256 = sha256_file(&zip_path)?;
    let ts = now.timestamp();

    let manifest = BackupManifest {
        appid,
        name: snap_name.clone(),
        created: ts,
        total_size,
        file_count,
        sha256,
        note: note.to_string(),
        locked: false,
        deleted_at: 0,
        cloud_provider: String::new(),
        sources,
    };
    let json = serde_json::to_string_pretty(&manifest).map_err(|e| e.to_string())?;
    fs::write(folder.join(MANIFEST_NAME), json).map_err(|e| e.to_string())?;

    Ok(BackupInfo {
        name: snap_name,
        created_text: now.format("%Y-%m-%d %H:%M:%S").to_string(),
        created: ts,
        total_size,
        file_count,
        note: note.to_string(),
        locked: false,
        verified: true,
        deleted: false,
        cloud_provider: String::new(),
        folder: folder.to_string_lossy().into_owned(),
    })
}

pub fn toggle_lock(backup_root: &Path, appid: u32, name: &str) -> Result<bool, String> {
    let mp = backup_root
        .join(appid.to_string())
        .join(name)
        .join(MANIFEST_NAME);
    let raw = fs::read_to_string(&mp).map_err(|e| e.to_string())?;
    let mut m: BackupManifest = serde_json::from_str(&raw).map_err(|e| e.to_string())?;
    m.locked = !m.locked;
    fs::write(&mp, serde_json::to_string_pretty(&m).unwrap()).map_err(|e| e.to_string())?;
    Ok(m.locked)
}

pub fn verify_backup(backup_root: &Path, appid: u32, name: &str) -> Result<bool, String> {
    let dir = backup_root.join(appid.to_string()).join(name);
    let raw = fs::read_to_string(dir.join(MANIFEST_NAME)).map_err(|e| e.to_string())?;
    let m: BackupManifest = serde_json::from_str(&raw).map_err(|e| e.to_string())?;
    let actual = sha256_file(&dir.join(DATA_NAME))?;
    Ok(actual == m.sha256)
}

pub fn soft_delete_backup(backup_root: &Path, appid: u32, name: &str) -> Result<(), String> {
    let src = backup_root.join(appid.to_string()).join(name);
    let mp = src.join(MANIFEST_NAME);
    let raw = fs::read_to_string(&mp).map_err(|e| e.to_string())?;
    let mut m: BackupManifest = serde_json::from_str(&raw).map_err(|e| e.to_string())?;
    if m.locked {
        return Err("锁定的备份不能删除，请先解锁".into());
    }
    m.deleted_at = Local::now().timestamp();
    fs::write(&mp, serde_json::to_string_pretty(&m).unwrap()).map_err(|e| e.to_string())?;
    let dst_parent = backup_root.join(TRASH_DIR).join(appid.to_string());
    fs::create_dir_all(&dst_parent).map_err(|e| e.to_string())?;
    fs::rename(&src, dst_parent.join(name)).map_err(|e| e.to_string())?;
    Ok(())
}

pub fn restore_from_trash(backup_root: &Path, appid: u32, name: &str) -> Result<(), String> {
    let src = backup_root
        .join(TRASH_DIR)
        .join(appid.to_string())
        .join(name);
    let mp = src.join(MANIFEST_NAME);
    let raw = fs::read_to_string(&mp).map_err(|e| e.to_string())?;
    let mut m: BackupManifest = serde_json::from_str(&raw).map_err(|e| e.to_string())?;
    m.deleted_at = 0;
    fs::write(&mp, serde_json::to_string_pretty(&m).unwrap()).map_err(|e| e.to_string())?;
    let dst_parent = backup_root.join(appid.to_string());
    fs::create_dir_all(&dst_parent).map_err(|e| e.to_string())?;
    fs::rename(&src, dst_parent.join(name)).map_err(|e| e.to_string())?;
    Ok(())
}

pub fn restore_backup(backup_root: &Path, appid: u32, name: &str) -> Result<usize, String> {
    let dir = backup_root.join(appid.to_string()).join(name);
    let raw = fs::read_to_string(dir.join(MANIFEST_NAME)).map_err(|e| e.to_string())?;
    let m: BackupManifest = serde_json::from_str(&raw).map_err(|e| e.to_string())?;
    let zf = File::open(dir.join(DATA_NAME)).map_err(|e| e.to_string())?;
    let mut archive = ZipArchive::new(zf).map_err(|e| e.to_string())?;
    let mut count = 0usize;
    for i in 0..archive.len() {
        let mut entry = archive.by_index(i).map_err(|e| e.to_string())?;
        let name_str = entry.name().to_string();
        let Some((idx_str, rel)) = name_str.split_once('/') else {
            continue;
        };
        let Ok(idx) = idx_str.parse::<usize>() else {
            continue;
        };
        let Some(src) = m.sources.get(idx) else {
            continue;
        };
        let out_path = Path::new(&src.path).join(rel);
        if let Some(parent) = out_path.parent() {
            let _ = fs::create_dir_all(parent);
        }
        let mut out_file = File::create(&out_path).map_err(|e| e.to_string())?;
        let mut buf = Vec::new();
        entry.read_to_end(&mut buf).map_err(|e| e.to_string())?;
        out_file.write_all(&buf).map_err(|e| e.to_string())?;
        count += 1;
    }
    Ok(count)
}
