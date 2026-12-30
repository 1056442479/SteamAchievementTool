//! Native `steam_api64.dll` flat API loader + isolated `--probe-worker` subprocess mode.
//!
//! Because Valve's Steam API locks the first initialized AppID inside the process,
//! every probe / unlock / lock spawns *this same binary* with `--probe-worker`.
//! In Rust that cold start takes **~15 ms** (vs ~500 ms+ for Python)!

use crate::schema;
use libloading::{Library, Symbol};
use serde::{Deserialize, Serialize};
use std::collections::HashMap;
use std::ffi::{CStr, CString};
use std::fs;
use std::os::raw::{c_char, c_int, c_void};
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{Duration, Instant};

pub const RESULT_MARK: &str = "@@RESULT@@";

#[derive(Debug, Clone, Serialize, Deserialize, Default)]
pub struct Achievement {
    pub api_name: String,
    pub display_name: String,
    pub description: String,
    pub hidden: bool,
    pub unlocked: bool,
    pub unlock_time: u32,
    pub icon_hash: String,
    pub icon_path: String,
    pub percent: Option<f64>,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct ProbeOutcome {
    pub ok: bool,
    pub error: String,
    pub appid: u32,
    pub stats_ready: bool,
    pub steamid: String,
    pub language: String,
    pub schema_used: bool,
    pub stored: bool,
    pub changed_ok: Vec<String>,
    pub changed_failed: Vec<String>,
    pub achievements: Vec<Achievement>,
}

impl ProbeOutcome {
    fn err(appid: u32, msg: impl Into<String>) -> Self {
        Self {
            ok: false,
            error: msg.into(),
            appid,
            stats_ready: false,
            steamid: String::new(),
            language: String::new(),
            schema_used: false,
            stored: false,
            changed_ok: Vec::new(),
            changed_failed: Vec::new(),
            achievements: Vec::new(),
        }
    }
}

/// Pure-Rust PE export table parser — validates `steam_api64.dll` without loading it.
pub fn load_pe_exports(path: &Path) -> Result<Vec<String>, String> {
    let data = fs::read(path).map_err(|e| format!("无法读取 DLL: {e}"))?;
    if data.len() < 0x40 || &data[0..2] != b"MZ" {
        return Err("不是有效的 PE 文件".into());
    }
    let pe = u32::from_le_bytes(data[0x3C..0x40].try_into().unwrap()) as usize;
    if pe + 24 > data.len() || &data[pe..pe + 4] != b"PE\0\0" {
        return Err("PE 头损坏".into());
    }
    let nsec = u16::from_le_bytes(data[pe + 6..pe + 8].try_into().unwrap()) as usize;
    let opt_size = u16::from_le_bytes(data[pe + 20..pe + 22].try_into().unwrap()) as usize;
    let opt = pe + 24;
    let magic = u16::from_le_bytes(data[opt..opt + 2].try_into().unwrap());
    let dd_off = opt + if magic == 0x20B { 112 } else { 96 };
    if dd_off + 4 > data.len() {
        return Err("PE 可选头截断".into());
    }
    let export_rva = u32::from_le_bytes(data[dd_off..dd_off + 4].try_into().unwrap());
    if export_rva == 0 {
        return Ok(Vec::new());
    }

    let sec_off = opt + opt_size;
    let mut sections = Vec::with_capacity(nsec);
    for i in 0..nsec {
        let base = sec_off + i * 40;
        if base + 24 > data.len() {
            break;
        }
        let vsize = u32::from_le_bytes(data[base + 8..base + 12].try_into().unwrap());
        let vaddr = u32::from_le_bytes(data[base + 12..base + 16].try_into().unwrap());
        let raw_size = u32::from_le_bytes(data[base + 16..base + 20].try_into().unwrap());
        let raw_addr = u32::from_le_bytes(data[base + 20..base + 24].try_into().unwrap());
        sections.push((vaddr, vsize, raw_addr, raw_size));
    }

    let rva_to_off = |rva: u32| -> Option<usize> {
        for &(vaddr, vsize, raw_addr, raw_size) in &sections {
            let span = vsize.max(raw_size);
            if rva >= vaddr && rva < vaddr.saturating_add(span) {
                return Some((raw_addr + (rva - vaddr)) as usize);
            }
        }
        None
    };

    let exp = rva_to_off(export_rva).ok_or("找不到导出表")?;
    let n_names = u32::from_le_bytes(data[exp + 24..exp + 28].try_into().unwrap()) as usize;
    let names_rva = u32::from_le_bytes(data[exp + 32..exp + 36].try_into().unwrap());
    let names_off = rva_to_off(names_rva).ok_or("找不到导出名表")?;

    let mut out = Vec::with_capacity(n_names);
    for i in 0..n_names {
        let entry = names_off + i * 4;
        if entry + 4 > data.len() {
            break;
        }
        let name_rva = u32::from_le_bytes(data[entry..entry + 4].try_into().unwrap());
        if let Some(off) = rva_to_off(name_rva) {
            if let Some(end) = data.get(off..).and_then(|s| s.iter().position(|&b| b == 0)) {
                out.push(String::from_utf8_lossy(&data[off..off + end]).into_owned());
            }
        }
    }
    Ok(out)
}

pub fn validate_dll(path: &Path) -> Result<String, String> {
    let exports = load_pe_exports(path)?;
    if !exports.iter().any(|n| n == "SteamAPI_InitFlat") {
        return Err("缺少 SteamAPI_InitFlat 导出（需要较新的 steam_api64.dll）".into());
    }
    if !exports.iter().any(|n| n.starts_with("SteamAPI_SteamUserStats_v")) {
        return Err("缺少 SteamAPI_SteamUserStats_v* 导出".into());
    }
    Ok(format!("{} 个导出", exports.len()))
}

fn find_versioned_accessor(exports: &[String], prefix: &str) -> Option<String> {
    let pat = format!("{prefix}_v");
    let mut matches: Vec<&String> = exports
        .iter()
        .filter(|name| {
            name.strip_prefix(&pat)
                .map(|rest| !rest.is_empty() && rest.chars().all(|c| c.is_ascii_digit()))
                .unwrap_or(false)
        })
        .collect();
    matches.sort();
    matches.last().map(|s| (*s).clone())
}

fn init_error_text(rc: c_int) -> String {
    match rc {
        1 => "SteamAPI_InitFlat 失败：请确认 Steam 正在运行且已登录账号".into(),
        2 => "未检测到 Steam 客户端进程（NoSteamClient）".into(),
        3 => "Steamworks 版本不匹配（VersionMismatch）".into(),
        other => format!("SteamAPI_InitFlat 返回错误码 {other}"),
    }
}

/// Entrypoint for `--probe-worker` subprocess mode.
pub fn run_probe_worker(args: &[String]) -> i32 {
    let mut appid: u32 = 0;
    let mut dll_path = String::new();
    let mut runtime = String::new();
    let mut steam_root = String::new();
    let mut lang = "schinese".to_string();
    let mut unlock_list: Vec<String> = Vec::new();
    let mut lock_list: Vec<String> = Vec::new();
    let mut mode = "";

    let mut i = 0;
    while i < args.len() {
        match args[i].as_str() {
            "--appid" => {
                if let Some(v) = args.get(i + 1) {
                    appid = v.parse().unwrap_or(0);
                    i += 1;
                }
                mode = "";
            }
            "--dll" => {
                if let Some(v) = args.get(i + 1) {
                    dll_path = v.clone();
                    i += 1;
                }
                mode = "";
            }
            "--runtime" => {
                if let Some(v) = args.get(i + 1) {
                    runtime = v.clone();
                    i += 1;
                }
                mode = "";
            }
            "--steam-root" => {
                if let Some(v) = args.get(i + 1) {
                    steam_root = v.clone();
                    i += 1;
                }
                mode = "";
            }
            "--lang" => {
                if let Some(v) = args.get(i + 1) {
                    lang = v.clone();
                    i += 1;
                }
                mode = "";
            }
            "--unlock" => mode = "unlock",
            "--lock" => mode = "lock",
            other => {
                if mode == "unlock" {
                    unlock_list.push(other.to_string());
                } else if mode == "lock" {
                    lock_list.push(other.to_string());
                }
            }
        }
        i += 1;
    }

    let outcome = worker_exec(
        appid,
        Path::new(&dll_path),
        Path::new(&runtime),
        Path::new(&steam_root),
        &lang,
        &unlock_list,
        &lock_list,
    );
    if let Ok(json) = serde_json::to_string(&outcome) {
        println!("{RESULT_MARK}{json}");
    }
    if outcome.ok { 0 } else { 1 }
}

fn worker_exec(
    appid: u32,
    dll_path: &Path,
    runtime: &Path,
    steam_root: &Path,
    lang: &str,
    unlock_list: &[String],
    lock_list: &[String],
) -> ProbeOutcome {
    if appid == 0 {
        return ProbeOutcome::err(0, "缺少有效 appid");
    }
    let exports = match load_pe_exports(dll_path) {
        Ok(e) => e,
        Err(e) => return ProbeOutcome::err(appid, e),
    };
    let acc_stats = match find_versioned_accessor(&exports, "SteamAPI_SteamUserStats") {
        Some(n) => n,
        None => return ProbeOutcome::err(appid, "DLL 缺少 SteamAPI_SteamUserStats_v*"),
    };
    let acc_user = find_versioned_accessor(&exports, "SteamAPI_SteamUser");
    let acc_apps = find_versioned_accessor(&exports, "SteamAPI_SteamApps");

    let _ = fs::create_dir_all(runtime);
    let _ = fs::write(runtime.join("steam_appid.txt"), appid.to_string());

    let prev_cwd = std::env::current_dir().ok();
    let _ = std::env::set_current_dir(runtime);

    let lib = match unsafe { Library::new(dll_path) } {
        Ok(l) => l,
        Err(e) => {
            if let Some(p) = prev_cwd {
                let _ = std::env::set_current_dir(p);
            }
            return ProbeOutcome::err(appid, format!("加载 steam_api64.dll 失败: {e}"));
        }
    };

    unsafe {
        let init_flat: Symbol<unsafe extern "C" fn(*mut c_char) -> c_int> =
            match lib.get(b"SteamAPI_InitFlat\0") {
                Ok(s) => s,
                Err(e) => return ProbeOutcome::err(appid, format!("找不到 InitFlat: {e}")),
            };
        let shutdown: Symbol<unsafe extern "C" fn()> = match lib.get(b"SteamAPI_Shutdown\0") {
            Ok(s) => s,
            Err(e) => return ProbeOutcome::err(appid, format!("找不到 Shutdown: {e}")),
        };
        let run_cb: Symbol<unsafe extern "C" fn()> = match lib.get(b"SteamAPI_RunCallbacks\0") {
            Ok(s) => s,
            Err(e) => return ProbeOutcome::err(appid, format!("找不到 RunCallbacks: {e}")),
        };

        let rc = init_flat(std::ptr::null_mut());
        if let Some(p) = prev_cwd {
            let _ = std::env::set_current_dir(p);
        }
        if rc != 0 {
            return ProbeOutcome::err(appid, init_error_text(rc));
        }

        let us_fn: Symbol<unsafe extern "C" fn() -> *mut c_void> =
            match lib.get(format!("{acc_stats}\0").as_bytes()) {
                Ok(s) => s,
                Err(e) => {
                    shutdown();
                    return ProbeOutcome::err(appid, format!("获取 UserStats 失败: {e}"));
                }
            };
        let us = us_fn();
        if us.is_null() {
            shutdown();
            return ProbeOutcome::err(appid, "SteamUserStats 指针为空");
        }

        let steamid = acc_user
            .and_then(|acc| lib.get::<unsafe extern "C" fn() -> *mut c_void>(format!("{acc}\0").as_bytes()).ok())
            .and_then(|u_fn| {
                let u = u_fn();
                if u.is_null() { return None; }
                let get_id = lib.get::<unsafe extern "C" fn(*mut c_void) -> u64>(b"SteamAPI_ISteamUser_GetSteamID\0").ok()?;
                Some(get_id(u).to_string())
            })
            .unwrap_or_default();

        let game_lang = acc_apps
            .and_then(|acc| lib.get::<unsafe extern "C" fn() -> *mut c_void>(format!("{acc}\0").as_bytes()).ok())
            .and_then(|a_fn| {
                let a = a_fn();
                if a.is_null() { return None; }
                let get_l = lib.get::<unsafe extern "C" fn(*mut c_void) -> *const c_char>(b"SteamAPI_ISteamApps_GetCurrentGameLanguage\0").ok()?;
                let ptr = get_l(a);
                if ptr.is_null() { None } else { Some(CStr::from_ptr(ptr).to_string_lossy().into_owned()) }
            })
            .unwrap_or_default();

        if let Ok(req) = lib.get::<unsafe extern "C" fn(*mut c_void) -> bool>(b"SteamAPI_ISteamUserStats_RequestCurrentStats\0") {
            let _ = req(us);
        }

        let get_num = lib.get::<unsafe extern "C" fn(*mut c_void) -> u32>(b"SteamAPI_ISteamUserStats_GetNumAchievements\0").ok();
        let mut stats_ready = false;
        let deadline = Instant::now() + Duration::from_secs(6);
        if let Some(ref gn) = get_num {
            while Instant::now() < deadline {
                run_cb();
                if gn(us) > 0 {
                    stats_ready = true;
                    break;
                }
                std::thread::sleep(Duration::from_millis(20));
            }
        }

        let mut changed_ok = Vec::new();
        let mut changed_failed = Vec::new();
        let mut stored = false;

        if !unlock_list.is_empty() {
            if let Ok(set_ach) = lib.get::<unsafe extern "C" fn(*mut c_void, *const c_char) -> bool>(b"SteamAPI_ISteamUserStats_SetAchievement\0") {
                for name in unlock_list {
                    if let Ok(cname) = CString::new(name.as_str()) {
                        if set_ach(us, cname.as_ptr()) {
                            changed_ok.push(name.clone());
                        } else {
                            changed_failed.push(name.clone());
                        }
                    }
                }
            }
            if let Ok(store_fn) = lib.get::<unsafe extern "C" fn(*mut c_void) -> bool>(b"SteamAPI_ISteamUserStats_StoreStats\0") {
                stored = store_fn(us);
                for _ in 0..8 {
                    run_cb();
                    std::thread::sleep(Duration::from_millis(25));
                }
            }
        } else if !lock_list.is_empty() {
            if let Ok(clr_ach) = lib.get::<unsafe extern "C" fn(*mut c_void, *const c_char) -> bool>(b"SteamAPI_ISteamUserStats_ClearAchievement\0") {
                for name in lock_list {
                    if let Ok(cname) = CString::new(name.as_str()) {
                        if clr_ach(us, cname.as_ptr()) {
                            changed_ok.push(name.clone());
                        } else {
                            changed_failed.push(name.clone());
                        }
                    }
                }
            }
            if let Ok(store_fn) = lib.get::<unsafe extern "C" fn(*mut c_void) -> bool>(b"SteamAPI_ISteamUserStats_StoreStats\0") {
                stored = store_fn(us);
                for _ in 0..8 {
                    run_cb();
                    std::thread::sleep(Duration::from_millis(25));
                }
            }
        }

        // Read all achievements
        let schema_items = if !steam_root.as_os_str().is_empty() {
            schema::load_achievements(steam_root, appid)
        } else {
            Vec::new()
        };
        let schema_used = !schema_items.is_empty();
        let mut schema_map: HashMap<String, &schema::SchemaAchievement> = HashMap::new();
        for s in &schema_items {
            schema_map.insert(s.api_name.clone(), s);
        }

        let get_name = lib.get::<unsafe extern "C" fn(*mut c_void, u32) -> *const c_char>(b"SteamAPI_ISteamUserStats_GetAchievementName\0").ok();
        let get_auth = lib.get::<unsafe extern "C" fn(*mut c_void, *const c_char, *mut bool, *mut u32) -> bool>(b"SteamAPI_ISteamUserStats_GetAchievementAndUnlockTime\0").ok();
        let get_disp = lib.get::<unsafe extern "C" fn(*mut c_void, *const c_char, *const c_char) -> *const c_char>(b"SteamAPI_ISteamUserStats_GetAchievementDisplayAttribute\0").ok();

        let mut raw_map: HashMap<String, Achievement> = HashMap::new();
        if let (Some(gn), Some(gname)) = (get_num, get_name) {
            let total = gn(us);
            for idx in 0..total {
                let ptr = gname(us, idx);
                if ptr.is_null() {
                    continue;
                }
                let api_name = CStr::from_ptr(ptr).to_string_lossy().into_owned();
                let cname = CString::new(api_name.as_str()).ok();
                let mut unlocked = false;
                let mut unlock_time = 0u32;
                if let (Some(ref ga), Some(ref cn)) = (&get_auth, &cname) {
                    let _ = ga(us, cn.as_ptr(), &mut unlocked, &mut unlock_time);
                }

                let (mut display_name, mut description, mut hidden, mut icon_hash) = (
                    String::new(),
                    String::new(),
                    false,
                    String::new(),
                );
                if let Some(sc) = schema_map.get(&api_name) {
                    display_name = sc.name_for(lang);
                    description = sc.description_for(lang);
                    hidden = sc.hidden;
                    icon_hash = if unlocked || sc.icon_gray.is_empty() {
                        sc.icon.clone()
                    } else {
                        sc.icon_gray.clone()
                    };
                }
                if let (Some(ref gd), Some(ref cn)) = (&get_disp, &cname) {
                    if display_name.is_empty() {
                        let k = CString::new("name").unwrap();
                        let p = gd(us, cn.as_ptr(), k.as_ptr());
                        if !p.is_null() {
                            display_name = CStr::from_ptr(p).to_string_lossy().into_owned();
                        }
                    }
                    if description.is_empty() {
                        let k = CString::new("desc").unwrap();
                        let p = gd(us, cn.as_ptr(), k.as_ptr());
                        if !p.is_null() {
                            description = CStr::from_ptr(p).to_string_lossy().into_owned();
                        }
                    }
                }

                raw_map.insert(
                    api_name.clone(),
                    Achievement {
                        api_name,
                        display_name,
                        description,
                        hidden,
                        unlocked,
                        unlock_time,
                        icon_hash,
                        icon_path: String::new(),
                        percent: None,
                    },
                );
            }
        }

        shutdown();

        // Keep exact Steam client order via schema!
        let mut achievements = Vec::with_capacity(raw_map.len());
        if schema_used {
            for sc in &schema_items {
                if let Some(item) = raw_map.remove(&sc.api_name) {
                    achievements.push(item);
                }
            }
        }
        let mut rest: Vec<Achievement> = raw_map.into_values().collect();
        rest.sort_by(|a, b| a.api_name.cmp(&b.api_name));
        achievements.extend(rest);

        ProbeOutcome {
            ok: true,
            error: String::new(),
            appid,
            stats_ready,
            steamid,
            language: game_lang,
            schema_used,
            stored,
            changed_ok,
            changed_failed,
            achievements,
        }
    }
}

/// Parent-side invocation: runs current exe in `--probe-worker` mode (ultra-fast!).
pub fn run_worker_subprocess(
    appid: u32,
    dll_path: &Path,
    runtime_dir: &Path,
    steam_root: &Path,
    unlock: &[String],
    lock: &[String],
) -> Result<ProbeOutcome, String> {
    let exe = std::env::current_exe().map_err(|e| format!("无法获取当前 exe 路径: {e}"))?;
    let mut cmd = Command::new(exe);
    cmd.arg("--probe-worker")
        .arg("--appid")
        .arg(appid.to_string())
        .arg("--dll")
        .arg(dll_path)
        .arg("--runtime")
        .arg(runtime_dir)
        .arg("--steam-root")
        .arg(steam_root)
        .arg("--lang")
        .arg("schinese");

    if !unlock.is_empty() {
        cmd.arg("--unlock");
        for n in unlock {
            cmd.arg(n);
        }
    } else if !lock.is_empty() {
        cmd.arg("--lock");
        for n in lock {
            cmd.arg(n);
        }
    }

    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        const CREATE_NO_WINDOW: u32 = 0x0800_0000;
        cmd.creation_flags(CREATE_NO_WINDOW);
    }

    let output = cmd.output().map_err(|e| format!("启动探测进程失败: {e}"))?;
    let stdout = String::from_utf8_lossy(&output.stdout);
    for line in stdout.lines().rev() {
        if let Some(json) = line.strip_prefix(RESULT_MARK) {
            return serde_json::from_str::<ProbeOutcome>(json)
                .map_err(|e| format!("解析探测结果失败: {e}"));
        }
    }
    Err(format!(
        "探测进程未返回结果（退出码 {:?}）",
        output.status.code()
    ))
}

pub fn ensure_runtime_dll(runtime_dir: &Path, candidate: &Path) -> Result<PathBuf, String> {
    fs::create_dir_all(runtime_dir).map_err(|e| format!("创建 runtime 目录失败: {e}"))?;
    let target = runtime_dir.join("steam_api64.dll");
    if target != candidate {
        fs::copy(candidate, &target).map_err(|e| format!("复制 steam_api64.dll 失败: {e}"))?;
    }
    Ok(target)
}
