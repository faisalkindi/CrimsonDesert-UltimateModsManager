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

/// True when `path` ends with `.dds` (ASCII case-insensitive).
pub fn is_dds_path(path: &str) -> bool {
    let b = path.as_bytes();
    b.len() >= 4 && b[b.len() - 4..].eq_ignore_ascii_case(b".dds")
}

/// Normalise a game root directory to ASCII-lowercase `/`-separated bytes with no extended-path
/// prefix (`\\?\`) and no trailing `/`. Used to match absolute paths passed to
/// `FileLoaderWindows::open` without rejecting installs under folders named `DLC`.
pub fn normalize_game_root(root: &std::path::Path) -> Vec<u8> {
    let raw = root.to_string_lossy();
    let mut norm = game_normalize(raw.as_bytes());
    if norm.starts_with(b"/?/") {
        norm.drain(..3);
    }
    while norm.last() == Some(&b'/') {
        norm.pop();
    }
    norm
}

/// True when `raw` (a narrow path passed to `FileLoaderWindows::open`) names the base game's
/// `meta/0.pathc` and NOT a DLC `dlc/.../meta/0.pathc` or our own `bin64/cdumm/0.pathc`.
///
/// Relative paths (after canonicalizing `.` and `..` segments and stripping any leading `/`)
/// must equal `"meta/0.pathc"` or `"packages/meta/0.pathc"` verbatim. Absolute paths (after
/// canonicalizing `.` and `..`) must begin with `game_root_norm` (when provided) followed by
/// `"/meta/0.pathc"`, so an install under `D:\Games\DLC\Crimson Desert\meta\0.pathc` or
/// `/.../CrimsonDesert_Steam.app/Contents/MacOS/../../packages/meta/0.pathc` still matches
/// while `<root>/dlc/dlc_01/meta/0.pathc` or `<root>/cdumm/0.pathc` never matches. No allocation.
pub fn is_base_meta_pathc(raw: &[u8], game_root_norm: Option<&[u8]>) -> bool {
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
    let mut s = &buf[..n];
    if let Some(rest) = s.strip_prefix(b"/?/") {
        s = rest;
    }
    // Canonicalize `.` and `..` segments in-place on the stack (no heap) so
    // macOS relative paths from `CrimsonDesert_Steam.app/Contents/MacOS/`
    // (e.g. `../../../packages/meta/0.pathc` or
    // `/.../CrimsonDesert_Steam.app/Contents/MacOS/../../../packages/meta/0.pathc`)
    // and Windows `bin64/../meta/0.pathc` resolve uniformly without weakening
    // DLC or staged `cdumm/0.pathc` rejection.
    let leading_slash = s.starts_with(b"/");
    let has_drive = s.len() >= 2 && s[1] == b':';
    let mut segs: [(usize, usize); 64] = [(0, 0); 64];
    let mut depth = 0usize;
    let mut pos = 0usize;
    while pos < s.len() {
        while pos < s.len() && s[pos] == b'/' {
            pos += 1;
        }
        if pos >= s.len() {
            break;
        }
        let start = pos;
        while pos < s.len() && s[pos] != b'/' {
            pos += 1;
        }
        let seg = &s[start..pos];
        if seg == b"." {
            continue;
        }
        if seg == b".." {
            if depth > 0 && !(depth == 1 && has_drive) {
                depth -= 1;
            }
            continue;
        }
        if depth >= segs.len() {
            return false;
        }
        segs[depth] = (start, pos);
        depth += 1;
    }

    let mut canon_buf = [0u8; 4096];
    let mut cn = 0usize;
    if leading_slash {
        canon_buf[0] = b'/';
        cn = 1;
    }
    for (i, &(st, en)) in segs[..depth].iter().enumerate() {
        if i > 0 {
            if cn >= canon_buf.len() {
                return false;
            }
            canon_buf[cn] = b'/';
            cn += 1;
        }
        let len = en - st;
        if cn + len > canon_buf.len() {
            return false;
        }
        canon_buf[cn..cn + len].copy_from_slice(&s[st..en]);
        cn += len;
    }
    let canon = &canon_buf[..cn];

    // Check relative / root-less short forms: "meta/0.pathc", "/meta/0.pathc",
    // "./meta/0.pathc", "../meta/0.pathc", "../../../packages/meta/0.pathc".
    let rel = canon.strip_prefix(b"/").unwrap_or(canon);
    if rel == b"meta/0.pathc" || rel == b"packages/meta/0.pathc" {
        return true;
    }
    // Check absolute form relative to the running game root (e.g.
    // D:/Games/DLC/Crimson Desert/meta/0.pathc or
    // /Users/.../Crimson Desert/packages/meta/0.pathc).
    if let Some(root) = game_root_norm {
        if !root.is_empty() && canon.starts_with(root) {
            let tail = &canon[root.len()..];
            if tail == b"/meta/0.pathc" {
                return true;
            }
        }
    }
    false
}

/// The key the hooks look up for a path the game passes: one leading `/` stripped, and normalised
/// the game's way if needed. Uses `buf` only when the path is not already normal. No allocation.
pub fn lookup_form<'a>(raw: &'a [u8], buf: &'a mut [u8; MAX_KEY + 1]) -> Option<&'a [u8]> {
    let raw = match raw.iter().position(|&b| b == 0) {
        Some(pos) => &raw[..pos],
        None => raw,
    };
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
