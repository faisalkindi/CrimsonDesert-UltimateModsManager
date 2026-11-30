//! bin64\cdumm\manifest.tsv: one header line naming the game build CDUMM wrote it for, then one
//! line per served file. Parsing is pure (no I/O) so it can be tested offline.
//!
//! Header (tab-separated, keys in any order, every required key exactly once, unknown keys refused):
//!   cdumm-runtime-manifest  v=1  exe_size=<dec>  pe_timestamp=0x<hex>  size_of_image=0x<hex>  paver=<hex>
//!   optional: mode=serve|observe   delay_ms=<dec, <= 600000>   trace_opens=<dec, <= 10000>
//!             pathc=<rel file under bin64\cdumm>   pathc_sha256=<64 hex>   pathc_vanilla_sha256=<64 hex>
//!             (pathc_sha256 and pathc_vanilla_sha256 are both required whenever pathc is set)
//! Entry lines (tab-separated, exactly 4 fields):
//!   <game path as the game passes it>  <file path under bin64\cdumm\files>  <size, dec>  <sha256 hex | ->
//! Blank lines and lines starting with '#' are ignored.

use crate::path::{validate_key_ext, validate_rel_file};
use crate::sha256::parse_hex;

pub const MAGIC: &str = "cdumm-runtime-manifest";
pub const VERSION: u32 = 1;
pub const MAX_DELAY_MS: u32 = 600_000;
pub const MAX_TRACE_OPENS: u32 = 10_000;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub enum Mode {
    /// Serve the manifest's files.
    Serve,
    /// Patch, log every manifest hit, but forward everything to the game (diagnostics).
    Observe,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Header {
    pub version: u32,
    pub exe_size: u64,
    pub pe_timestamp: u32,
    pub size_of_image: u32,
    /// Optional 16-byte Mach-O `LC_UUID` for macOS manifests (mutually exclusive with
    /// `pe_timestamp` / `size_of_image`).
    pub macho_uuid: Option<[u8; 16]>,
    pub paver: Vec<u8>,
    pub mode: Mode,
    pub delay_ms: u32,
    /// Log the first N paths the open slot sees (any path), to check the form the game passes.
    pub trace_opens: u32,
    /// Optional staged base `0.pathc` relative to `bin64\cdumm` (e.g. `0.pathc`), with `\` separators.
    /// When set, `pathc_sha256` and `pathc_vanilla_sha256` are both required, `FileLoaderWindows::open`
    /// redirects base `meta/0.pathc` to this file, and `.dds` entry lines are allowed.
    pub pathc: Option<String>,
    /// Expected SHA-256 of the staged `0.pathc` file (required when `pathc` is set).
    pub pathc_sha256: Option<[u8; 32]>,
    /// Expected SHA-256 of the live vanilla `<game_root>\meta\0.pathc` that the staged file was
    /// built from (required when `pathc` is set; refuses if the live vanilla file changed).
    pub pathc_vanilla_sha256: Option<[u8; 32]>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Line {
    pub line_no: usize,
    pub game_path: String,
    /// Relative to bin64\cdumm\files, with `\` separators.
    pub rel_path: String,
    pub size: u32,
    pub sha256: Option<[u8; 32]>,
}

#[derive(Clone, Debug)]
pub struct Manifest {
    pub header: Header,
    pub lines: Vec<Line>,
    /// (line number, reason) for every entry line that was dropped.
    pub rejected: Vec<(usize, String)>,
    /// Number of rejected manifest lines whose game path targeted a `.dds` texture.
    pub dds_rejected: usize,
}

fn parse_u32_hex(v: &str) -> Option<u32> {
    let h = v.strip_prefix("0x").or_else(|| v.strip_prefix("0X"))?;
    if h.is_empty() || !h.bytes().all(|b| b.is_ascii_hexdigit()) {
        return None;
    }
    u32::from_str_radix(h, 16).ok()
}

fn parse_dec<T: std::str::FromStr>(v: &str) -> Option<T> {
    if v.is_empty() || !v.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    v.parse().ok()
}

pub fn parse_header(line: &str) -> Result<Header, String> {
    let mut f = line.split('\t');
    if f.next() != Some(MAGIC) {
        return Err(format!("first line does not start with \"{MAGIC}\""));
    }
    let (mut version, mut exe_size, mut ts, mut soi, mut macho_uuid, mut paver) =
        (None, None, None, None, None, None);
    let (mut mode, mut delay, mut trace) = (None, None, None);
    let (mut pathc, mut pathc_sha256, mut pathc_vanilla_sha256) = (None, None, None);
    for kv in f {
        let (k, v) = kv.split_once('=').ok_or_else(|| format!("header field \"{kv}\" is not key=value"))?;
        let dup = |seen: bool| if seen { Err(format!("header key \"{k}\" given twice")) } else { Ok(()) };
        match k {
            "v" => {
                dup(version.is_some())?;
                version = Some(parse_dec::<u32>(v).ok_or("bad v")?);
            }
            "exe_size" => {
                dup(exe_size.is_some())?;
                exe_size = Some(parse_dec::<u64>(v).ok_or("bad exe_size")?);
            }
            "pe_timestamp" => {
                dup(ts.is_some())?;
                ts = Some(parse_u32_hex(v).ok_or("bad pe_timestamp (want 0x...)")?);
            }
            "size_of_image" => {
                dup(soi.is_some())?;
                soi = Some(parse_u32_hex(v).ok_or("bad size_of_image (want 0x...)")?);
            }
            "macho_uuid" => {
                dup(macho_uuid.is_some())?;
                let b = parse_hex(v).ok_or_else(|| format!("bad macho_uuid \"{v}\""))?;
                let a: [u8; 16] = b.try_into().map_err(|_| format!("macho_uuid \"{v}\" is not 16 bytes"))?;
                macho_uuid = Some(a);
            }
            "paver" => {
                dup(paver.is_some())?;
                let b = parse_hex(v).ok_or("bad paver hex")?;
                if b.is_empty() {
                    return Err("empty paver".into());
                }
                paver = Some(b);
            }
            "mode" => {
                dup(mode.is_some())?;
                mode = Some(match v {
                    "serve" => Mode::Serve,
                    "observe" => Mode::Observe,
                    _ => return Err(format!("unknown mode \"{v}\"")),
                });
            }
            "delay_ms" => {
                dup(delay.is_some())?;
                let d = parse_dec::<u32>(v).ok_or("bad delay_ms")?;
                if d > MAX_DELAY_MS {
                    return Err(format!("delay_ms over {MAX_DELAY_MS}"));
                }
                delay = Some(d);
            }
            "trace_opens" => {
                dup(trace.is_some())?;
                let n = parse_dec::<u32>(v).ok_or("bad trace_opens")?;
                if n > MAX_TRACE_OPENS {
                    return Err(format!("trace_opens over {MAX_TRACE_OPENS}"));
                }
                trace = Some(n);
            }
            "pathc" => {
                dup(pathc.is_some())?;
                let rel = validate_rel_file(v).map_err(|e| format!("bad pathc ({e}): \"{v}\""))?;
                pathc = Some(rel);
            }
            "pathc_sha256" => {
                dup(pathc_sha256.is_some())?;
                let b = parse_hex(v).ok_or_else(|| format!("bad pathc_sha256 \"{v}\""))?;
                let a: [u8; 32] = b.try_into().map_err(|_| format!("pathc_sha256 \"{v}\" is not 32 bytes"))?;
                pathc_sha256 = Some(a);
            }
            "pathc_vanilla_sha256" => {
                dup(pathc_vanilla_sha256.is_some())?;
                let b = parse_hex(v).ok_or_else(|| format!("bad pathc_vanilla_sha256 \"{v}\""))?;
                let a: [u8; 32] = b.try_into().map_err(|_| format!("pathc_vanilla_sha256 \"{v}\" is not 32 bytes"))?;
                pathc_vanilla_sha256 = Some(a);
            }
            _ => return Err(format!("unknown header key \"{k}\"")),
        }
    }
    if pathc_sha256.is_some() && pathc.is_none() {
        return Err("header has pathc_sha256 without pathc".into());
    }
    if pathc_vanilla_sha256.is_some() && pathc.is_none() {
        return Err("header has pathc_vanilla_sha256 without pathc".into());
    }
    if pathc.is_some() && pathc_sha256.is_none() {
        return Err("header has pathc without required pathc_sha256".into());
    }
    if pathc.is_some() && pathc_vanilla_sha256.is_none() {
        return Err("header has pathc without required pathc_vanilla_sha256".into());
    }
    let version = version.ok_or("header has no v")?;
    if version != VERSION {
        return Err(format!("manifest version {version}, this plugin reads {VERSION}"));
    }
    if macho_uuid.is_some() && (ts.is_some() || soi.is_some()) {
        return Err("header cannot mix macho_uuid with pe_timestamp/size_of_image".into());
    }
    let (pe_timestamp, size_of_image) = if macho_uuid.is_some() {
        (0, 0)
    } else {
        (
            ts.ok_or("header has no pe_timestamp")?,
            soi.ok_or("header has no size_of_image")?,
        )
    };
    Ok(Header {
        version,
        exe_size: exe_size.ok_or("header has no exe_size")?,
        pe_timestamp,
        size_of_image,
        macho_uuid,
        paver: paver.ok_or("header has no paver")?,
        mode: mode.unwrap_or(Mode::Serve),
        delay_ms: delay.unwrap_or(0),
        trace_opens: trace.unwrap_or(0),
        pathc,
        pathc_sha256,
        pathc_vanilla_sha256,
    })
}

fn parse_line(line_no: usize, line: &str, allow_dds: bool) -> Result<Line, String> {
    let f: Vec<&str> = line.split('\t').collect();
    if f.len() != 4 {
        return Err(format!("{} fields, want 4", f.len()));
    }
    validate_key_ext(f[0].as_bytes(), allow_dds).map_err(|e| format!("{e}: \"{}\"", f[0]))?;
    let rel_path = validate_rel_file(f[1]).map_err(|e| format!("{e}: \"{}\"", f[1]))?;
    let size: u64 = parse_dec(f[2]).ok_or_else(|| format!("bad size \"{}\"", f[2]))?;
    if size == 0 {
        return Err("size 0 refused".into());
    }
    if size > u32::MAX as u64 {
        return Err(format!("size {size} refused: the game's offsets and sizes are 32-bit (files >= 4 GiB)"));
    }
    let sha256 = if f[3] == "-" {
        None
    } else {
        let b = parse_hex(f[3]).ok_or_else(|| format!("bad sha256 \"{}\"", f[3]))?;
        let a: [u8; 32] = b.try_into().map_err(|_| format!("sha256 \"{}\" is not 32 bytes", f[3]))?;
        Some(a)
    };
    Ok(Line { line_no, game_path: f[0].to_string(), rel_path, size: size as u32, sha256 })
}

pub fn parse(text: &str) -> Result<Manifest, String> {
    let text = text.strip_prefix('\u{feff}').unwrap_or(text);
    let mut it = text.split('\n').enumerate();
    let (_, first) = it.next().ok_or("empty manifest")?;
    let header = parse_header(first.trim_end_matches('\r'))?;
    let mut lines: Vec<Line> = Vec::new();
    let mut rejected = Vec::new();
    let mut dds_rejected = 0usize;
    let allow_dds = header.pathc.is_some();
    for (i, raw) in it {
        let line = raw.trim_end_matches('\r');
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        match parse_line(i + 1, line, allow_dds) {
            Ok(l) => lines.push(l),
            Err(e) => {
                let first_field = line.split('\t').next().unwrap_or("");
                if crate::path::is_dds_path(first_field) {
                    dds_rejected += 1;
                }
                rejected.push((i + 1, e));
            }
        }
    }
    // A game path given twice is ambiguous: drop every copy of it.
    let mut counts: std::collections::HashMap<&str, usize> = std::collections::HashMap::new();
    for l in &lines {
        *counts.entry(l.game_path.as_str()).or_insert(0) += 1;
    }
    let mut keep = Vec::with_capacity(lines.len());
    for l in &lines {
        let n = counts[l.game_path.as_str()];
        if n > 1 {
            if crate::path::is_dds_path(&l.game_path) {
                dds_rejected += 1;
            }
            rejected.push((l.line_no, format!("game path \"{}\" appears {n} times", l.game_path)));
        } else {
            keep.push(l.clone());
        }
    }
    rejected.sort();
    Ok(Manifest { header, lines: keep, rejected, dds_rejected })
}
