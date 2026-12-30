//! Valve Data Format (KeyValues) parser — both text VDF and binary KV.

use std::collections::HashMap;
use std::fs;
use std::path::Path;

#[derive(Debug, Clone)]
pub enum Value {
    Map(HashMap<String, Value>),
    Str(String),
    Int32(i32),
    Float32(f32),
    Uint64(u64),
    Int64(i64),
}

impl Value {
    pub fn as_map(&self) -> Option<&HashMap<String, Value>> {
        match self {
            Value::Map(m) => Some(m),
            _ => None,
        }
    }

    pub fn as_str(&self) -> Option<&str> {
        match self {
            Value::Str(s) => Some(s.as_str()),
            _ => None,
        }
    }

    pub fn as_i64(&self) -> Option<i64> {
        match self {
            Value::Int32(v) => Some(*v as i64),
            Value::Int64(v) => Some(*v),
            Value::Uint64(v) => Some(*v as i64),
            Value::Str(s) => s.trim().parse::<i64>().ok(),
            _ => None,
        }
    }

    pub fn as_u64(&self) -> Option<u64> {
        match self {
            Value::Uint64(v) => Some(*v),
            Value::Int32(v) if *v >= 0 => Some(*v as u64),
            Value::Int64(v) if *v >= 0 => Some(*v as u64),
            Value::Str(s) => s.trim().parse::<u64>().ok(),
            _ => None,
        }
    }

    pub fn to_string_lossy(&self) -> String {
        match self {
            Value::Str(s) => s.clone(),
            Value::Int32(v) => v.to_string(),
            Value::Float32(v) => v.to_string(),
            Value::Uint64(v) => v.to_string(),
            Value::Int64(v) => v.to_string(),
            Value::Map(_) => String::new(),
        }
    }
}

/// Case-insensitive lookup helper inside a VDF map.
pub fn get_ci<'a>(map: &'a HashMap<String, Value>, key: &str) -> Option<&'a Value> {
    if let Some(v) = map.get(key) {
        return Some(v);
    }
    let low = key.to_ascii_lowercase();
    map.iter()
        .find(|(k, _)| k.to_ascii_lowercase() == low)
        .map(|(_, v)| v)
}

pub fn get_str_ci(map: &HashMap<String, Value>, key: &str) -> String {
    get_ci(map, key)
        .map(|v| v.to_string_lossy())
        .unwrap_or_default()
}

// ---------------------------------------------------------------------------
// Text VDF
// ---------------------------------------------------------------------------

enum Token {
    LBrace,
    RBrace,
    Str(String),
}

fn tokenize(text: &str) -> Vec<Token> {
    let bytes = text.as_bytes();
    let mut i = 0;
    let n = bytes.len();
    let mut tokens = Vec::with_capacity(n / 12);

    while i < n {
        let b = bytes[i];
        if matches!(b, b' ' | b'\t' | b'\r' | b'\n') {
            i += 1;
            continue;
        }
        // Skip UTF-8 BOM
        if b == 0xEF && i + 2 < n && bytes[i + 1] == 0xBB && bytes[i + 2] == 0xBF {
            i += 3;
            continue;
        }
        // Line comment //
        if b == b'/' && i + 1 < n && bytes[i + 1] == b'/' {
            while i < n && bytes[i] != b'\n' {
                i += 1;
            }
            continue;
        }
        if b == b'{' {
            tokens.push(Token::LBrace);
            i += 1;
            continue;
        }
        if b == b'}' {
            tokens.push(Token::RBrace);
            i += 1;
            continue;
        }
        if b == b'"' {
            i += 1;
            let mut out = Vec::new();
            while i < n {
                let c = bytes[i];
                if c == b'\\' && i + 1 < n {
                    let nxt = bytes[i + 1];
                    match nxt {
                        b'n' => out.push(b'\n'),
                        b't' => out.push(b'\t'),
                        b'r' => out.push(b'\r'),
                        b'\\' => out.push(b'\\'),
                        b'"' => out.push(b'"'),
                        other => out.push(other),
                    }
                    i += 2;
                    continue;
                }
                if c == b'"' {
                    i += 1;
                    break;
                }
                out.push(c);
                i += 1;
            }
            tokens.push(Token::Str(String::from_utf8_lossy(&out).into_owned()));
            continue;
        }
        // Bare token fallback
        let start = i;
        while i < n && !matches!(bytes[i], b' ' | b'\t' | b'\r' | b'\n' | b'{' | b'}' | b'"') {
            i += 1;
        }
        if i > start {
            tokens.push(Token::Str(String::from_utf8_lossy(&bytes[start..i]).into_owned()));
        } else {
            i += 1;
        }
    }
    tokens
}

fn parse_object(tokens: &[Token], pos: &mut usize) -> HashMap<String, Value> {
    let mut map = HashMap::new();
    let mut pending_key: Option<String> = None;

    while *pos < tokens.len() {
        let tok = &tokens[*pos];
        *pos += 1;
        match tok {
            Token::RBrace => return map,
            Token::LBrace => {
                if let Some(key) = pending_key.take() {
                    let child = parse_object(tokens, pos);
                    map.insert(key, Value::Map(child));
                }
            }
            Token::Str(s) => {
                if let Some(key) = pending_key.take() {
                    map.insert(key, Value::Str(s.clone()));
                } else {
                    pending_key = Some(s.clone());
                }
            }
        }
    }
    map
}

pub fn parse_text(text: &str) -> HashMap<String, Value> {
    let tokens = tokenize(text);
    if tokens.is_empty() {
        return HashMap::new();
    }
    let mut pos = 0;
    parse_object(&tokens, &mut pos)
}

pub fn load_text(path: impl AsRef<Path>) -> HashMap<String, Value> {
    let Ok(bytes) = fs::read(path) else {
        return HashMap::new();
    };
    let text = String::from_utf8_lossy(&bytes);
    parse_text(&text)
}

// ---------------------------------------------------------------------------
// Binary KeyValues (used by UserGameStatsSchema_<appid>.bin)
// ---------------------------------------------------------------------------

const TYPE_NONE: u8 = 0x00;
const TYPE_STRING: u8 = 0x01;
const TYPE_INT32: u8 = 0x02;
const TYPE_FLOAT32: u8 = 0x03;
const TYPE_POINTER: u8 = 0x04;
const TYPE_WIDESTRING: u8 = 0x05;
const TYPE_COLOR: u8 = 0x06;
const TYPE_UINT64: u8 = 0x07;
const TYPE_END: u8 = 0x08;
const TYPE_INT64: u8 = 0x0A;
const TYPE_END_ALT: u8 = 0x0B;

fn read_cstr(data: &[u8], pos: &mut usize) -> Option<String> {
    let start = *pos;
    if start >= data.len() {
        return None;
    }
    let rel = data[start..].iter().position(|&b| b == 0)?;
    let s = String::from_utf8_lossy(&data[start..start + rel]).into_owned();
    *pos = start + rel + 1;
    Some(s)
}

fn read_wstr(data: &[u8], pos: &mut usize) -> Option<String> {
    let start = *pos;
    let mut units = Vec::new();
    while *pos + 1 < data.len() {
        let u = u16::from_le_bytes([data[*pos], data[*pos + 1]]);
        *pos += 2;
        if u == 0 {
            break;
        }
        units.push(u);
    }
    if start == *pos {
        return Some(String::new());
    }
    Some(String::from_utf16_lossy(&units))
}

fn parse_bin_object(data: &[u8], pos: &mut usize, depth: usize) -> HashMap<String, Value> {
    let mut map = HashMap::new();
    if depth > 64 {
        return map;
    }
    while *pos < data.len() {
        let vtype = data[*pos];
        *pos += 1;
        if vtype == TYPE_END || vtype == TYPE_END_ALT {
            return map;
        }
        let Some(key) = read_cstr(data, pos) else {
            return map;
        };
        match vtype {
            TYPE_NONE => {
                let child = parse_bin_object(data, pos, depth + 1);
                map.insert(key, Value::Map(child));
            }
            TYPE_STRING => {
                if let Some(val) = read_cstr(data, pos) {
                    map.insert(key, Value::Str(val));
                } else {
                    return map;
                }
            }
            TYPE_WIDESTRING => {
                if let Some(val) = read_wstr(data, pos) {
                    map.insert(key, Value::Str(val));
                } else {
                    return map;
                }
            }
            TYPE_INT32 | TYPE_POINTER | TYPE_COLOR => {
                if *pos + 4 > data.len() {
                    return map;
                }
                let val = i32::from_le_bytes([data[*pos], data[*pos + 1], data[*pos + 2], data[*pos + 3]]);
                *pos += 4;
                map.insert(key, Value::Int32(val));
            }
            TYPE_FLOAT32 => {
                if *pos + 4 > data.len() {
                    return map;
                }
                let val = f32::from_le_bytes([data[*pos], data[*pos + 1], data[*pos + 2], data[*pos + 3]]);
                *pos += 4;
                map.insert(key, Value::Float32(val));
            }
            TYPE_UINT64 => {
                if *pos + 8 > data.len() {
                    return map;
                }
                let bytes: [u8; 8] = data[*pos..*pos + 8].try_into().unwrap();
                *pos += 8;
                map.insert(key, Value::Uint64(u64::from_le_bytes(bytes)));
            }
            TYPE_INT64 => {
                if *pos + 8 > data.len() {
                    return map;
                }
                let bytes: [u8; 8] = data[*pos..*pos + 8].try_into().unwrap();
                *pos += 8;
                map.insert(key, Value::Int64(i64::from_le_bytes(bytes)));
            }
            _ => {
                *pos = data.len();
                return map;
            }
        }
    }
    map
}

pub fn parse_binary(data: &[u8]) -> HashMap<String, Value> {
    let mut pos = 0;
    parse_bin_object(data, &mut pos, 0)
}

pub fn load_binary(path: impl AsRef<Path>) -> HashMap<String, Value> {
    let Ok(bytes) = fs::read(path) else {
        return HashMap::new();
    };
    parse_binary(&bytes)
}
