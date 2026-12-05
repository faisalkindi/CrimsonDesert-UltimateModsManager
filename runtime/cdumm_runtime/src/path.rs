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

/// True when `raw` (a narrow path passed to `FileLoaderWindows::open` / `FileLoaderApple::openFile`)
/// names the base game's `meta/0.pathc`, and NOT a DLC `dlc/.../meta/0.pathc` or our own staged
/// `cdumm/0.pathc`. Uses the running platform's rules (see [`is_base_meta_pathc_os`]).
pub fn is_base_meta_pathc(raw: &[u8], game_root_norm: Option<&[u8]>, cwd_norm: Option<&[u8]>) -> bool {
    is_base_meta_pathc_os(raw, game_root_norm, cwd_norm, cfg!(target_os = "macos"))
}

/// [`is_base_meta_pathc`] with the platform chosen by `macos`, so both rule sets are testable on
/// either host. No allocation.
///
/// The path is normalised the game's way (`\` -> `/`, A-Z lower-cased, `//` collapsed, a leading
/// `\\?\` dropped) and its `.` and `..` segments resolved. A `..` that would climb above the start
/// of the path (or above a drive root) makes it a non-match: it is never silently dropped.
///
/// * Windows (`macos == false`): only an absolute `<game_root_norm>/meta/0.pathc` matches. The game
///   passes that form (live 2.06.1 log: `"e:/steamlibrary/.../crimson desert/meta/0.pathc"`); no
///   relative or root-less form has been seen, so none is accepted, and `packages/...` never is.
/// * macOS (`macos == true`): an absolute `<game_root_norm>/meta/0.pathc` (`game_root_norm` is the
///   `packages` folder there) matches. A relative path is resolved against `cwd_norm` (the game's
///   working directory, normalised like a root; empty for `/`) when given, and must then name that
///   same absolute file. Without `cwd_norm`, only the exact relative forms `meta/0.pathc` and
///   `packages/meta/0.pathc` match. The hook passes the working directory at the time of the open
///   ([`is_base_meta_pathc_at_call`]).
pub fn is_base_meta_pathc_os(
    raw: &[u8],
    game_root_norm: Option<&[u8]>,
    cwd_norm: Option<&[u8]>,
    macos: bool,
) -> bool {
    const CAP: usize = 4096;
    let mut buf = [0u8; CAP];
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
        if n >= CAP {
            return false;
        }
        buf[n] = c;
        n += 1;
    }
    let mut s: &[u8] = &buf[..n];
    if let Some(rest) = s.strip_prefix(b"/?/") {
        s = rest;
    }
    if s.is_empty() {
        return false;
    }
    let is_abs = |p: &[u8]| p.starts_with(b"/") || (p.len() >= 2 && p[1] == b':');
    let relative = !is_abs(s);
    if relative && !macos {
        return false;
    }

    // A relative macOS path is resolved against the working directory when it is known. An
    // empty normalised cwd is the filesystem root `/` (normalising drops its trailing `/`).
    let mut joined = [0u8; CAP];
    let (input, resolved): (&[u8], bool) = match (relative, cwd_norm) {
        (true, Some(cwd)) if cwd.is_empty() || is_abs(cwd) => {
            if cwd.len() + 1 + s.len() > CAP {
                return false;
            }
            joined[..cwd.len()].copy_from_slice(cwd);
            joined[cwd.len()] = b'/';
            joined[cwd.len() + 1..cwd.len() + 1 + s.len()].copy_from_slice(s);
            let jl = cwd.len() + 1 + s.len();
            (&joined[..jl], true)
        }
        _ => (s, false),
    };

    let mut canon_buf = [0u8; CAP];
    let Some(cn) = canonicalize(input, &mut canon_buf) else {
        return false;
    };
    let canon = &canon_buf[..cn];

    if relative && !resolved {
        // macOS only (Windows returned above), cwd unknown: exact short forms, no climbing.
        return canon == b"meta/0.pathc" || canon == b"packages/meta/0.pathc";
    }
    match game_root_norm {
        Some(root) if !root.is_empty() && canon.starts_with(root) => &canon[root.len()..] == b"/meta/0.pathc",
        _ => false,
    }
}

/// True when `raw` is a relative path (no leading `/` or `\`, no drive letter) whose last
/// component is `0.pathc` in any case: the only paths whose match depends on a working directory.
pub fn is_relative_pathc(raw: &[u8]) -> bool {
    let n = raw.iter().position(|&b| b == 0).unwrap_or(raw.len());
    let s = &raw[..n];
    if s.is_empty() || s[0] == b'/' || s[0] == b'\\' || (s.len() >= 2 && s[1] == b':') {
        return false;
    }
    const TAIL: &[u8] = b"0.pathc";
    if s.len() < TAIL.len() || !s[s.len() - TAIL.len()..].eq_ignore_ascii_case(TAIL) {
        return false;
    }
    s.len() == TAIL.len() || matches!(s[s.len() - TAIL.len() - 1], b'/' | b'\\')
}

/// [`normalize_game_root`] into a stack buffer: the game's normalisation, a leading `\\?\` and
/// trailing `/` dropped. None when it doesn't fit.
pub fn normalize_root_into(raw: &[u8], out: &mut [u8; 4096]) -> Option<usize> {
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
        if n >= out.len() {
            return None;
        }
        out[n] = c;
        n += 1;
    }
    let mut start = 0usize;
    if out[..n].starts_with(b"/?/") {
        start = 3;
    }
    while n > start && out[n - 1] == b'/' {
        n -= 1;
    }
    out.copy_within(start..n, 0);
    Some(n - start)
}

/// [`is_base_meta_pathc`] for a file-open hook, with the working directory taken when the path is
/// opened (see [`is_base_meta_pathc_at_call_os`]).
pub fn is_base_meta_pathc_at_call<F>(raw: &[u8], game_root_norm: Option<&[u8]>, init_cwd_norm: Option<&[u8]>, live_cwd: F) -> bool
where
    F: FnOnce(&mut [u8; 4096]) -> Option<usize>,
{
    is_base_meta_pathc_at_call_os(raw, game_root_norm, init_cwd_norm, live_cwd, cfg!(target_os = "macos"))
}

/// [`is_base_meta_pathc_os`] where a relative `0.pathc` path (macOS only) is resolved against the
/// working directory at the time of the call: `live_cwd` writes it (raw, like `getcwd`) and returns
/// its length. That is the directory the game's own open resolves the path against; the one
/// captured when the plugin started (`init_cwd_norm`, normalised) can be older, because the plugin
/// starts before the game's `main()`, which may change directory. `init_cwd_norm` is used only
/// when `live_cwd` returns None. `live_cwd` is called only for a relative `0.pathc` path, so other
/// opens cost nothing extra.
pub fn is_base_meta_pathc_at_call_os<F>(
    raw: &[u8],
    game_root_norm: Option<&[u8]>,
    init_cwd_norm: Option<&[u8]>,
    live_cwd: F,
    macos: bool,
) -> bool
where
    F: FnOnce(&mut [u8; 4096]) -> Option<usize>,
{
    if !macos || !is_relative_pathc(raw) {
        return is_base_meta_pathc_os(raw, game_root_norm, init_cwd_norm, macos);
    }
    relative_with_live_cwd(raw, game_root_norm, init_cwd_norm, live_cwd)
}

#[inline(never)]
fn relative_with_live_cwd<F>(raw: &[u8], game_root_norm: Option<&[u8]>, init_cwd_norm: Option<&[u8]>, live_cwd: F) -> bool
where
    F: FnOnce(&mut [u8; 4096]) -> Option<usize>,
{
    let mut cwd_raw = [0u8; 4096];
    match live_cwd(&mut cwd_raw) {
        Some(len) => {
            // A working directory we can't hold: never guess with the older one.
            if len > cwd_raw.len() {
                return false;
            }
            let mut norm = [0u8; 4096];
            match normalize_root_into(&cwd_raw[..len], &mut norm) {
                Some(m) => is_base_meta_pathc_os(raw, game_root_norm, Some(&norm[..m]), true),
                None => false,
            }
        }
        None => is_base_meta_pathc_os(raw, game_root_norm, init_cwd_norm, true),
    }
}

/// Resolves `.` and `..` segments of a normalised path into `out`, returning its length, or None
/// when a `..` would climb above the start of the path (or above a drive root like `d:`), or when
/// the path has more than 64 segments or doesn't fit.
fn canonicalize(s: &[u8], out: &mut [u8; 4096]) -> Option<usize> {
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
            if depth == 0 || (depth == 1 && has_drive) {
                return None;
            }
            depth -= 1;
            continue;
        }
        if depth >= segs.len() {
            return None;
        }
        segs[depth] = (start, pos);
        depth += 1;
    }
    let mut cn = 0usize;
    if leading_slash {
        out[0] = b'/';
        cn = 1;
    }
    for (i, &(st, en)) in segs[..depth].iter().enumerate() {
        if i > 0 {
            if cn >= out.len() {
                return None;
            }
            out[cn] = b'/';
            cn += 1;
        }
        let len = en - st;
        if cn + len > out.len() {
            return None;
        }
        out[cn..cn + len].copy_from_slice(&s[st..en]);
        cn += len;
    }
    Some(cn)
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
