//! Game path rules (RE-NOTES 2.1): the game's normalizer (2.06 RVA 0x15d2470) turns `\` into `/`,
//! lower-cases A-Z only (bytes >= 0x80 pass through), and drops the second and later `/` of a run.
//! The package lookup then skips one leading `/`.

/// Byte-for-byte mirror of the game's path normalizer (stops at a NUL, like the game).
pub fn game_normalize(input: &[u8]) -> Vec<u8> {
    let mut out = Vec::with_capacity(input.len());
    let mut prev_slash = false;
    for &b in input {
        if b == 0 {
            break;
        }
        let c = match b {
            b'\\' => b'/',
            b'A'..=b'Z' => b + 0x20,
            other => other,
        };
        if c == b'/' {
            if prev_slash {
                continue;
            }
            prev_slash = true;
        } else {
            prev_slash = false;
        }
        out.push(c);
    }
    out
}

/// Longest key the hooks will look up (they normalise into a stack buffer of this size).
pub const MAX_KEY: usize = 1024;

/// Why a manifest game path is refused, or Ok when it is a key the hooks can match exactly.
/// Refuses `.dds` unless `allow_dds` is true (i.e. the manifest lists a staged `0.pathc`).
pub fn validate_key_ext(key: &[u8], allow_dds: bool) -> Result<(), &'static str> {
    if key.is_empty() {
        return Err("empty game path");
    }
    if key.len() > MAX_KEY {
        return Err("game path too long");
    }
    if key.iter().any(|&b| b < 0x20 || b == 0x7f) {
        return Err("control character in game path");
    }
    if game_normalize(key) != key {
        return Err("game path is not normalised (upper case, '\\' or '//')");
    }
    if key[0] == b'/' {
        return Err("game path has a leading '/'");
    }
    if key[key.len() - 1] == b'/' {
        return Err("game path ends with '/'");
    }
    if key.split(|&b| b == b'/').any(|seg| seg == b"." || seg == b"..") {
        return Err("game path has a '.' or '..' segment");
    }
    if key.starts_with(b"meta/") {
        return Err("meta/ files are read by the file loader directly, not by the package worker");
    }
    if !allow_dds && key.ends_with(b".dds") {
        return Err("textures (.dds) require pathc=<file> in the manifest header (their headers come from meta/0.pathc)");
    }
    Ok(())
}

/// Strict default key validation (`.dds` refused).
pub fn validate_key(key: &[u8]) -> Result<(), &'static str> {
    validate_key_ext(key, false)
}

/// True when `raw` (a narrow path passed to `FileLoaderWindows::open`) names the base game's
/// `meta/0.pathc` and NOT a DLC `dlc/.../meta/0.pathc` or our own `bin64/cdumm/0.pathc`.
/// Case-insensitive on ASCII, accepts `/` or `\`, collapses consecutive slashes, no allocation.
pub fn is_base_meta_pathc(raw: &[u8]) -> bool {
    let mut buf = [0u8; 4096];
    let mut n = 0usize;
    let mut prev_slash = false;
    for &b in raw {
        if b == 0 {
            break;
        }
        let c = match b {
            b'\\' => b'/',
            b'A'..=b'Z' => b + 0x20,
            other => other,
        };
        if c == b'/' {
            if prev_slash {
                continue;
            }
            prev_slash = true;
        } else {
            prev_slash = false;
        }
        if n >= buf.len() {
            return false;
        }
        buf[n] = c;
        n += 1;
    }
    let s = &buf[..n];
    let is_meta_pathc = s == b"meta/0.pathc" || s.ends_with(b"/meta/0.pathc");
    if !is_meta_pathc {
        return false;
    }
    // Never redirect DLC meta/0.pathc (e.g. dlc/dlc_01/meta/0.pathc) to base 0.pathc.
    if s.starts_with(b"dlc/") || s.windows(5).any(|w| w == b"/dlc/") {
        return false;
    }
    true
}

/// The key the hooks look up for a path the game passes: one leading `/` stripped, and normalised
/// the game's way if needed. Uses `buf` only when the path is not already normal. No allocation.
pub fn lookup_form<'a>(raw: &'a [u8], buf: &'a mut [u8; MAX_KEY + 1]) -> Option<&'a [u8]> {
    let needs = raw.iter().any(|&b| b == b'\\' || b.is_ascii_uppercase())
        || raw.windows(2).any(|w| w == b"//");
    let s: &'a [u8] = if !needs {
        raw
    } else {
        let mut n = 0usize;
        let mut prev_slash = false;
        for &b in raw {
            if b == 0 {
                break;
            }
            let c = match b {
                b'\\' => b'/',
                b'A'..=b'Z' => b + 0x20,
                other => other,
            };
            if c == b'/' {
                if prev_slash {
                    continue;
                }
                prev_slash = true;
            } else {
                prev_slash = false;
            }
            if n >= buf.len() {
                return None;
            }
            buf[n] = c;
            n += 1;
        }
        &buf[..n]
    };
    let s = s.strip_prefix(b"/").unwrap_or(s);
    if s.is_empty() || s.len() > MAX_KEY {
        None
    } else {
        Some(s)
    }
}

/// Validates a manifest file path relative to bin64\cdumm\files and returns it with `\` separators.
pub fn validate_rel_file(rel: &str) -> Result<String, &'static str> {
    if rel.is_empty() {
        return Err("empty file path");
    }
    if rel.chars().any(|c| (c as u32) < 0x20 || matches!(c, ':' | '*' | '?' | '"' | '<' | '>' | '|')) {
        return Err("file path has a character Windows paths can't hold (or a drive letter)");
    }
    if rel.starts_with('/') || rel.starts_with('\\') {
        return Err("file path must be relative");
    }
    let mut parts = Vec::new();
    for seg in rel.split(['/', '\\']) {
        if seg.is_empty() {
            return Err("file path has an empty segment");
        }
        if seg == "." || seg == ".." {
            return Err("file path has a '.' or '..' segment");
        }
        if seg.ends_with(' ') || seg.ends_with('.') {
            return Err("file path segment ends with a space or dot");
        }
        parts.push(seg);
    }
    Ok(parts.join("\\"))
}
