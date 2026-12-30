//! Windows DPAPI encryption + user environment variable storage (`SAT_CLOUD_*`).
//! Secrets NEVER touch config.json — only masked tails are ever sent to the UI.

use base64::engine::general_purpose::STANDARD as B64;
use base64::Engine;
use serde::{Deserialize, Serialize};
use std::collections::HashMap;

const PREFIX: &str = "dpapi:";
const ENTROPY: &[u8] = b"SteamAchieveTool.cloud.v1";

pub fn env_name(provider: &str) -> String {
    format!("SAT_CLOUD_{}", provider.to_ascii_uppercase())
}

pub fn mask(value: &str) -> String {
    let chars: Vec<char> = value.chars().collect();
    if chars.len() <= 4 {
        "****".to_string()
    } else {
        let tail: String = chars[chars.len() - 4..].iter().collect();
        format!("****{tail}")
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
pub struct SecretSummary {
    pub provider: String,
    pub env_var: String,
    pub source: String, // "dpapi" | "json" | "none"
    pub masked_fields: HashMap<String, String>,
}

#[cfg(windows)]
fn dpapi_protect(plain: &[u8]) -> Result<Vec<u8>, String> {
    use windows_sys::Win32::Foundation::LocalFree;
    use windows_sys::Win32::Security::Cryptography::{
        CryptProtectData, CRYPTPROTECT_UI_FORBIDDEN, CRYPT_INTEGER_BLOB,
    };

    unsafe {
        let input = CRYPT_INTEGER_BLOB {
            cbData: plain.len() as u32,
            pbData: plain.as_ptr() as *mut u8,
        };
        let entropy = CRYPT_INTEGER_BLOB {
            cbData: ENTROPY.len() as u32,
            pbData: ENTROPY.as_ptr() as *mut u8,
        };
        let mut output = CRYPT_INTEGER_BLOB {
            cbData: 0,
            pbData: std::ptr::null_mut(),
        };
        let ok = CryptProtectData(
            &input,
            std::ptr::null(),
            &entropy,
            std::ptr::null(),
            std::ptr::null(),
            CRYPTPROTECT_UI_FORBIDDEN,
            &mut output,
        );
        if ok == 0 {
            return Err("DPAPI CryptProtectData 失败".into());
        }
        let slice = std::slice::from_raw_parts(output.pbData, output.cbData as usize);
        let result = slice.to_vec();
        LocalFree(output.pbData as _);
        Ok(result)
    }
}

#[cfg(windows)]
fn dpapi_unprotect(cipher: &[u8]) -> Result<Vec<u8>, String> {
    use windows_sys::Win32::Foundation::LocalFree;
    use windows_sys::Win32::Security::Cryptography::{
        CryptUnprotectData, CRYPTPROTECT_UI_FORBIDDEN, CRYPT_INTEGER_BLOB,
    };

    unsafe {
        let input = CRYPT_INTEGER_BLOB {
            cbData: cipher.len() as u32,
            pbData: cipher.as_ptr() as *mut u8,
        };
        let entropy = CRYPT_INTEGER_BLOB {
            cbData: ENTROPY.len() as u32,
            pbData: ENTROPY.as_ptr() as *mut u8,
        };
        let mut output = CRYPT_INTEGER_BLOB {
            cbData: 0,
            pbData: std::ptr::null_mut(),
        };
        let ok = CryptUnprotectData(
            &input,
            std::ptr::null_mut(),
            &entropy,
            std::ptr::null(),
            std::ptr::null(),
            CRYPTPROTECT_UI_FORBIDDEN,
            &mut output,
        );
        if ok == 0 {
            return Err("DPAPI 解密失败".into());
        }
        let slice = std::slice::from_raw_parts(output.pbData, output.cbData as usize);
        let result = slice.to_vec();
        LocalFree(output.pbData as _);
        Ok(result)
    }
}

fn read_raw_env(var: &str) -> Option<String> {
    if let Ok(v) = std::env::var(var) {
        if !v.trim().is_empty() {
            return Some(v);
        }
    }
    #[cfg(windows)]
    {
        use winreg::enums::*;
        use winreg::RegKey;
        if let Ok(key) = RegKey::predef(HKEY_CURRENT_USER).open_subkey("Environment") {
            if let Ok(val) = key.get_value::<String, _>(var) {
                if !val.trim().is_empty() {
                    return Some(val);
                }
            }
        }
    }
    None
}

pub fn load_secret(provider: &str) -> (String, HashMap<String, String>) {
    let var = env_name(provider);
    let Some(raw) = read_raw_env(&var) else {
        return ("none".into(), HashMap::new());
    };
    if let Some(b64) = raw.strip_prefix(PREFIX) {
        #[cfg(windows)]
        {
            if let Ok(cipher) = B64.decode(b64.trim()) {
                if let Ok(plain) = dpapi_unprotect(&cipher) {
                    if let Ok(map) = serde_json::from_slice::<HashMap<String, String>>(&plain) {
                        return ("dpapi".into(), map);
                    }
                }
            }
        }
        return ("none".into(), HashMap::new());
    }
    if let Ok(map) = serde_json::from_str::<HashMap<String, String>>(&raw) {
        return ("json".into(), map);
    }
    ("none".into(), HashMap::new())
}

pub fn secret_summary(provider: &str) -> SecretSummary {
    let (source, map) = load_secret(provider);
    let mut masked_fields = HashMap::new();
    for (k, v) in map {
        let lower = k.to_ascii_lowercase();
        if lower.contains("secret") || lower.contains("key") && !lower.contains("bucket") {
            masked_fields.insert(k, mask(&v));
        } else {
            masked_fields.insert(k, v);
        }
    }
    SecretSummary {
        provider: provider.to_string(),
        env_var: env_name(provider),
        source,
        masked_fields,
    }
}

pub fn save_secret(provider: &str, mut updates: HashMap<String, String>) -> Result<String, String> {
    let (_, mut existing) = load_secret(provider);
    for (k, v) in updates.drain() {
        let trimmed = v.trim().to_string();
        if !trimmed.is_empty() {
            existing.insert(k, trimmed);
        }
    }
    let json = serde_json::to_vec(&existing).map_err(|e| e.to_string())?;
    #[cfg(windows)]
    {
        use winreg::enums::*;
        use winreg::RegKey;
        let cipher = dpapi_protect(&json)?;
        let encoded = format!("{PREFIX}{}", B64.encode(cipher));
        let var = env_name(provider);
        let (key, _) = RegKey::predef(HKEY_CURRENT_USER)
            .create_subkey("Environment")
            .map_err(|e| format!("无法写入用户环境变量: {e}"))?;
        key.set_value(&var, &encoded)
            .map_err(|e| format!("写入 {var} 失败: {e}"))?;
        std::env::set_var(&var, &encoded);
        Ok(var)
    }
    #[cfg(not(windows))]
    {
        let _ = json;
        Err("DPAPI 仅支持 Windows".into())
    }
}

pub fn clear_secret(provider: &str) -> Result<(), String> {
    let var = env_name(provider);
    std::env::remove_var(&var);
    #[cfg(windows)]
    {
        use winreg::enums::*;
        use winreg::RegKey;
        if let Ok(key) = RegKey::predef(HKEY_CURRENT_USER).open_subkey_with_flags("Environment", KEY_WRITE) {
            let _ = key.delete_value(&var);
        }
    }
    Ok(())
}
