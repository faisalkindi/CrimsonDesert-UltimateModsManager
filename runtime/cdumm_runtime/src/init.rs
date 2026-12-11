//! The deferred init thread: build gate, manifest, table, locate, cross-check, patch, watchdog.
//! Every refusal logs why and returns without touching the game.

use crate::gate::{self, BuildId, KnownBuild};
use crate::handler::{HANDLER_VTBL, LIVE_HANDLERS};
use crate::hooks::{self, Entry, PathcRedirect, Table, COUNTERS};
use crate::locate::{self, FileLoaderLocated, Located};
use crate::loose::{self, Pin};
use crate::manifest::{self, Manifest, Mode};
use crate::patch::{self, Site};
use crate::pe::{self, Headers, Image};
use crate::sha256;
use crate::win::*;
use crate::logf;
use core::sync::atomic::Ordering;
use std::path::{Path, PathBuf};

pub const POLL_MS: u32 = 500;
pub const LOCATE_TIMEOUT_MS: u64 = 120_000;
pub const WATCH_MS: u32 = 10_000;

pub struct Paths {
    pub exe: PathBuf,
    pub bin64: PathBuf,
    pub root: PathBuf,
    pub cdumm: PathBuf,
    pub files: PathBuf,
    pub manifest: PathBuf,
    pub paver: PathBuf,
    pub vanilla_pathc: PathBuf,
    pub log: PathBuf,
}

impl Paths {
    pub fn from_exe(exe: &Path) -> Option<Paths> {
        let bin64 = exe.parent()?.to_path_buf();
        let root = bin64.parent()?.to_path_buf();
        let cdumm = bin64.join("cdumm");
        Some(Paths {
            exe: exe.to_path_buf(),
            files: cdumm.join("files"),
            manifest: cdumm.join("manifest.tsv"),
            log: cdumm.join("runtime.log"),
            paver: root.join("meta").join("0.paver"),
            vanilla_pathc: root.join("meta").join("0.pathc"),
            bin64,
            root,
            cdumm,
        })
    }
}

/// The running module's PE headers, read from memory.
pub(crate) unsafe fn running_headers(base: *const u8) -> Result<Headers, String> {
    let mut mbi: MEMORY_BASIC_INFORMATION = core::mem::zeroed();
    if VirtualQuery(base as *const _, &mut mbi, core::mem::size_of::<MEMORY_BASIC_INFORMATION>()) == 0 {
        return Err("VirtualQuery on the exe base failed".into());
    }
    let avail = (mbi.BaseAddress as usize + mbi.RegionSize).saturating_sub(base as usize).min(0x1000);
    if mbi.State != MEM_COMMIT || mbi.Protect & (PAGE_GUARD | PAGE_NOACCESS) != 0 || avail < 0x200 {
        return Err("the exe's header page is not readable".into());
    }
    pe::parse_headers(core::slice::from_raw_parts(base, avail))
}

/// Locates the loader classes in the running exe.
unsafe fn locate_running(base: *const u8, hdr: &Headers, want_file_loader: bool) -> Result<(Located, Option<FileLoaderLocated>), String> {
    let ranges = pe::readable_ranges_in_memory(base, hdr.size_of_image);
    let mem = core::slice::from_raw_parts(base, hdr.size_of_image as usize);
    let img = Image::new(mem, base as u64, hdr.clone(), Some(ranges));
    let loc = locate::locate(&img)?;
    let fl = if want_file_loader { Some(locate::locate_file_loader(&img)?) } else { None };
    Ok((loc, fl))
}

/// Checks the locator's result against what the known build expects.
pub fn cross_check(loc: &Located, known: &KnownBuild) -> Result<(), String> {
    if loc.package.entries.len() != known.slot_count {
        return Err(format!("Package vtable has {} slots, {} expects {}", loc.package.entries.len(), known.name, known.slot_count));
    }
    if loc.package.vtable_rva != known.package_vtable_rva {
        return Err(format!(
            "Package vtable at {:#x}, {} expects {:#x}",
            loc.package.vtable_rva, known.name, known.package_vtable_rva
        ));
    }
    if loc.slots != known.slots {
        return Err(format!("slots by behaviour {:?} disagree with {}'s {:?}", loc.slots, known.name, known.slots));
    }
    Ok(())
}

/// Checks the FileLoaderWindows locator result against what the known build expects.
pub fn cross_check_file_loader(fl: &FileLoaderLocated, known: &KnownBuild) -> Result<(), String> {
    if fl.class.entries.len() != known.file_loader_slot_count {
        return Err(format!(
            "FileLoaderWindows vtable has {} slots, {} expects {}",
            fl.class.entries.len(),
            known.name,
            known.file_loader_slot_count
        ));
    }
    if fl.class.vtable_rva != known.file_loader_vtable_rva {
        return Err(format!(
            "FileLoaderWindows vtable at {:#x}, {} expects {:#x}",
            fl.class.vtable_rva, known.name, known.file_loader_vtable_rva
        ));
    }
    if fl.open_slot != known.file_loader_open_slot {
        return Err(format!(
            "FileLoaderWindows open slot by behaviour ({}) disagrees with {}'s ({})",
            fl.open_slot, known.name, known.file_loader_open_slot
        ));
    }
    Ok(())
}

/// The single vtable write for `pa::FileLoaderWindows::open`.
pub fn file_loader_site_for(fl: &FileLoaderLocated, base: usize) -> Site {
    let vt = base + fl.class.vtable_rva as usize;
    Site {
        name: "FileLoaderWindows::open",
        slot: fl.open_slot,
        addr: vt + fl.open_slot * 8,
        original: fl.class.entries[fl.open_slot] as usize,
        hook: hooks::hook_file_open as *const () as usize,
    }
}

/// A staged `0.pathc` file that passed the startup open, size, and full structural check, pinned.
pub struct CheckedPathc {
    pub wpath: Vec<u16>,
    pub cpath: Vec<u8>,
    pub display: String,
    pub size: u32,
    pub sha256: [u8; 32],
    pub staged_sha_got: [u8; 32],
    pub vanilla_sha256: [u8; 32],
    pub pin: Pin,
}

pub use crate::pathc::{validate_pathc_bytes, validate_pathc_header};

/// Maximum staged `0.pathc` size accepted in memory (128 MiB; vanilla is ~7.6 MiB).
const MAX_STAGED_PATHC_BYTES: u64 = 128 * 1024 * 1024;

/// Opens, pins, size-checks, and structurally validates the staged `0.pathc` listed in the
/// manifest header. Returns `Ok(None)` when the manifest lists no `pathc`.
pub fn check_pathc(m: &Manifest, cdumm_dir: &Path) -> Result<Option<CheckedPathc>, String> {
    let Some(rel) = &m.header.pathc else {
        return Ok(None);
    };
    let sha256 = m.header.pathc_sha256.ok_or_else(|| "header has pathc without required pathc_sha256".to_string())?;
    let vanilla_sha256 = m
        .header
        .pathc_vanilla_sha256
        .ok_or_else(|| "header has pathc without required pathc_vanilla_sha256".to_string())?;
    let wpath = loose::extended_path(&cdumm_dir.join(rel));
    let display = loose::display(&wpath);
    let (pin, len) = loose::probe(&wpath)?;
    if !(28..=MAX_STAGED_PATHC_BYTES).contains(&len) {
        return Err(format!("{display}: invalid size {len} bytes (expected 28..={MAX_STAGED_PATHC_BYTES})"));
    }
    let data = std::fs::read(loose::to_path(&wpath)).map_err(|e| format!("can't read {display}: {e}"))?;
    if data.len() as u64 != len {
        return Err(format!("{display}: read {} bytes, expected {len}", data.len()));
    }
    validate_pathc_bytes(&data).map_err(|e| format!("{display}: {e}"))?;
    let staged_sha_got = sha256::digest(&data);

    let wlen = wpath.iter().position(|&c| c == 0).unwrap_or(wpath.len());
    let utf8_ext = String::from_utf16(&wpath[..wlen]).map_err(|_| format!("{display}: path is not valid UTF-8"))?;
    // Prefer a plain Win32 path when <= 248 chars so FileLoaderWindows::open doesn't choke on `\\?\`,
    // falling back to the extended-length prefix only for long paths.
    let stripped = utf8_ext.strip_prefix(r"\\?\").unwrap_or(&utf8_ext);
    let use_path = if stripped.len() <= 248 && !stripped.starts_with("UNC\\") {
        stripped
    } else {
        &utf8_ext
    };
    let mut cpath = use_path.as_bytes().to_vec();
    cpath.push(0);
    Ok(Some(CheckedPathc {
        wpath,
        cpath,
        display,
        size: len as u32,
        sha256,
        staged_sha_got,
        vanilla_sha256,
        pin,
    }))
}

/// Fail-closed texture drop policy: if ANY `.dds` line was dropped (at manifest parse, open/size,
/// or sha256 verification), refuse the staged `0.pathc` redirect and strip every remaining `.dds`
/// entry so the game never mixes modded `.dds` bytes with vanilla headers (or vice versa).
/// Returns `(surviving_entries, allow_pathc_redirect, stripped_dds_count)`.
pub fn apply_dds_drop_policy(checked: Vec<Checked>, dds_dropped: usize, has_pathc: bool) -> (Vec<Checked>, bool, usize) {
    if !has_pathc || dds_dropped == 0 {
        return (checked, has_pathc, 0);
    }
    let mut keep = Vec::with_capacity(checked.len());
    let mut stripped = 0usize;
    for c in checked {
        if crate::path::is_dds_path(&c.game_path) {
            stripped += 1;
        } else {
            keep.push(c);
        }
    }
    (keep, false, stripped)
}

/// The four vtable writes: slot address = image base + vtable RVA + 8 * index, holding the entry the
/// locator read; the hook to put there.
pub fn sites_for(loc: &Located, base: usize) -> [Site; 4] {
    let vt = base + loc.package.vtable_rva as usize;
    let site = |name: &'static str, slot: usize, hook: usize| Site {
        name,
        slot,
        addr: vt + slot * 8,
        original: loc.package.entries[slot] as usize,
        hook,
    };
    [
        site("open", loc.slots.open, hooks::hook_open as *const () as usize),
        site("exists", loc.slots.exists, hooks::hook_exists as *const () as usize),
        site("getFileSize", loc.slots.size, hooks::hook_size as *const () as usize),
        site("loadAsync", loc.slots.load_async, hooks::hook_load_async as *const () as usize),
    ]
}

/// A manifest line whose file passed the startup open and size check, pinned (see loose.rs).
pub struct Checked {
    pub line_no: usize,
    pub game_path: String,
    /// Extended-length, NUL-terminated: the exact string the open hook passes to CreateFileW.
    pub wpath: Vec<u16>,
    pub size: u32,
    pub sha256: Option<[u8; 32]>,
    pub pin: Pin,
}

/// Opens every manifest file with the open hook's own call on the extended path, pins it and
/// checks its size. Cheap (no reads), so it runs before the locator.
/// Returns the files that pass and one message per dropped line.
pub fn check_files(m: &Manifest, files_dir: &Path) -> (Vec<Checked>, Vec<String>) {
    let mut ok = Vec::new();
    let mut drops: Vec<String> = m.rejected.iter().map(|(n, e)| format!("manifest line {n} dropped: {e}")).collect();
    for l in &m.lines {
        let wpath = loose::extended_path(&files_dir.join(&l.rel_path));
        let (pin, len) = match loose::probe(&wpath) {
            Ok(p) => p,
            Err(e) => {
                drops.push(format!("manifest line {} dropped: missing, not a file or unreadable: {e}", l.line_no));
                continue;
            }
        };
        if len != l.size as u64 {
            drops.push(format!(
                "manifest line {} dropped: {} is {len} bytes, manifest says {}",
                l.line_no,
                loose::display(&wpath),
                l.size
            ));
            continue;
        }
        ok.push(Checked { line_no: l.line_no, game_path: l.game_path.clone(), wpath, size: l.size, sha256: l.sha256, pin });
    }
    (ok, drops)
}

#[derive(Clone, Copy, Debug, Default)]
pub struct HashStats {
    pub files: usize,
    pub bytes: u64,
    pub ms: u64,
}

/// Hashes every checked file that has a sha256 in the manifest (the files are pinned, so the bytes
/// hashed are the bytes served). Returns the files that pass, one message per drop, and timings.
pub fn verify_hashes(checked: Vec<Checked>) -> (Vec<Checked>, Vec<String>, HashStats) {
    let t0 = unsafe { GetTickCount64() };
    let mut stats = HashStats::default();
    let mut ok = Vec::with_capacity(checked.len());
    let mut drops = Vec::new();
    for c in checked {
        let Some(want) = c.sha256 else {
            ok.push(c);
            continue;
        };
        stats.files += 1;
        stats.bytes += c.size as u64;
        match sha256::file_digest(&loose::to_path(&c.wpath)) {
            Ok(got) if got == want => ok.push(c),
            Ok(got) => drops.push(format!(
                "manifest line {} dropped: sha256 of {} is {}, manifest says {}",
                c.line_no,
                loose::display(&c.wpath),
                sha256::hex(&got),
                sha256::hex(&want)
            )),
            Err(e) => drops.push(format!("manifest line {} dropped: can't read {} ({e})", c.line_no, loose::display(&c.wpath))),
        }
    }
    stats.ms = unsafe { GetTickCount64() } - t0;
    (ok, drops, stats)
}

/// The lookup table of the files that passed.
pub fn into_table(checked: Vec<Checked>) -> Table {
    Table::new(checked.into_iter().map(|c| Entry::new(&c.game_path, c.wpath, c.size, c.pin)).collect())
}

/// The lookup table of every manifest line, unchecked: no file I/O, so it is ready at once.
/// Each entry is checked later by [`Entry::verify`] (see [`start_verifier`]). With `drop_dds`,
/// `.dds` lines are left out. Returns the table and how many `.dds` lines were left out.
pub fn unverified_table(m: &Manifest, files_dir: &Path, drop_dds: bool) -> (Table, usize) {
    let mut entries = Vec::with_capacity(m.lines.len());
    let mut stripped = 0usize;
    for l in &m.lines {
        if drop_dds && crate::path::is_dds_path(&l.game_path) {
            stripped += 1;
            continue;
        }
        let wpath = loose::extended_path(&files_dir.join(&l.rel_path));
        entries.push(Entry::unverified(&l.game_path, wpath, l.size, l.line_no, l.sha256));
    }
    (Table::new(entries), stripped)
}

/// One message per `.dds` manifest line whose file is missing, not a file, or not the size the
/// manifest gives. Reads file metadata only (no open, so no bytes read and no on-access scan):
/// cheap enough to run before the patch, where any drop keeps every texture vanilla, as the
/// startup open-and-size check did before the hashing moved after the patch.
pub fn dds_size_drops(m: &Manifest, files_dir: &Path) -> Vec<String> {
    let mut drops = Vec::new();
    for l in m.lines.iter().filter(|l| crate::path::is_dds_path(&l.game_path)) {
        let p = loose::to_path(&loose::extended_path(&files_dir.join(&l.rel_path)));
        match std::fs::metadata(&p) {
            Ok(md) if md.is_file() && md.len() == l.size as u64 => {}
            Ok(md) if md.is_file() => drops.push(format!(
                "manifest line {} dropped: {} is {} bytes, manifest says {}",
                l.line_no,
                p.display(),
                md.len(),
                l.size
            )),
            Ok(_) => drops.push(format!("manifest line {} dropped: {} is not a file", l.line_no, p.display())),
            Err(e) => drops.push(format!("manifest line {} dropped: missing or unreadable: {} ({e})", l.line_no, p.display())),
        }
    }
    drops
}

/// What [`pre_patch_table`] decided.
pub struct PrePatch {
    pub table: Table,
    /// One message per dropped manifest line (parse rejections, missing or resized textures,
    /// and the textures left out because of them).
    pub drops: Vec<String>,
    pub dropped: usize,
    /// Set when the staged 0.pathc redirect must not be installed (every texture stays vanilla):
    /// the log line that says why.
    pub refused_redirect: Option<String>,
}

/// Everything init does to the manifest before the patch, with no file opened: the table of
/// unchecked entries, and the texture drop policy. With a staged 0.pathc (`has_pathc`), a `.dds`
/// line the manifest parse rejected, or whose file is missing or the wrong size
/// ([`dds_size_drops`], metadata only), refuses the redirect and leaves every texture out, so
/// the game never mixes modded and vanilla texture data.
pub fn pre_patch_table(m: &Manifest, files_dir: &Path, has_pathc: bool) -> PrePatch {
    let mut drops: Vec<String> = m.rejected.iter().map(|(n, e)| format!("manifest line {n} dropped: {e}")).collect();
    let size_drops = if has_pathc { dds_size_drops(m, files_dir) } else { Vec::new() };
    let dds_dropped = m.dds_rejected + size_drops.len();
    let drop_dds = has_pathc && dds_dropped > 0;
    let (table, stripped) = unverified_table(m, files_dir, drop_dds);
    let mut dropped = m.rejected.len();
    let mut refused_redirect = None;
    if drop_dds {
        let remaining = stripped - size_drops.len();
        drops.extend(size_drops);
        dropped += stripped;
        refused_redirect = Some(format!(
            "REFUSED texture redirect: {dds_dropped} .dds manifest line(s) dropped; refusing staged 0.pathc redirect and dropping {remaining} remaining .dds entr{}",
            if remaining == 1 { "y" } else { "ies" }
        ));
    }
    PrePatch { table, drops, dropped, refused_redirect }
}

/// What the verifier thread did, for its closing log line.
#[derive(Clone, Copy, Debug, Default, PartialEq, Eq)]
pub struct VerifySummary {
    pub passed: usize,
    pub failed: usize,
    /// Textures left unchecked because, in serve mode, a texture failed its check before the
    /// staged 0.pathc was served, so the redirect is refused and none of them can be served this
    /// session (a hook checks one itself if it is ever needed).
    pub skipped: usize,
    pub hashed_bytes: u64,
}

/// Whether the texture redirect has been refused for this session: serve mode, a texture failed
/// its check, and the staged 0.pathc was not served.
fn texture_redirect_refused() -> bool {
    hooks::SERVE.load(Ordering::SeqCst) && hooks::DDS_CHECK_FAILED.load(Ordering::SeqCst) && !hooks::PATHC_SERVED.load(Ordering::SeqCst)
}

/// Checks every entry of `table` ([`Entry::verify`]), `.dds` entries first: a texture that fails
/// before the game opens `0.pathc` keeps every texture vanilla, so those are found soonest.
/// Entries a hook already checked are skipped, and so are textures once the redirect is refused;
/// if the redirect turns out to have gone ahead (the game's 0.pathc open was in flight when the
/// texture failed), the skipped textures are checked after all.
pub fn verify_all(table: &Table) -> VerifySummary {
    let mut s = VerifySummary::default();
    let tally = |s: &mut VerifySummary, e: &Entry| {
        let ok = match std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| e.verify())) {
            Ok(ok) => ok,
            Err(_) => {
                COUNTERS.panics.fetch_add(1, Ordering::Relaxed);
                e.broken.store(true, Ordering::Relaxed);
                false
            }
        };
        if ok {
            s.passed += 1;
            if e.sha256.is_some() {
                s.hashed_bytes += e.size as u64;
            }
        } else {
            s.failed += 1;
        }
    };
    let mut skipped: Vec<&Entry> = Vec::new();
    let dds = table.entries.iter().filter(|e| e.is_dds);
    let rest = table.entries.iter().filter(|e| !e.is_dds);
    for e in dds.chain(rest) {
        if e.is_dds && e.check_result().is_none() && texture_redirect_refused() {
            skipped.push(e);
            continue;
        }
        tally(&mut s, e);
    }
    if !texture_redirect_refused() {
        for e in skipped.drain(..) {
            tally(&mut s, e);
        }
    }
    s.skipped = skipped.len();
    s
}

/// Starts the thread that checks every entry of the installed `table` while the game runs.
pub fn start_verifier(table: &'static Table) -> std::io::Result<()> {
    std::thread::Builder::new().name("cdumm-sha256".into()).spawn(move || {
        let t0 = unsafe { GetTickCount64() };
        let s = verify_all(table);
        let skipped = if s.skipped > 0 {
            format!(", {} texture(s) left unchecked because the texture redirect was refused", s.skipped)
        } else {
            String::new()
        };
        logf!(
            "verifier: {} of {} entr{} passed the open, size and sha256 check ({:.1} MiB hashed), {} dropped{skipped}, in {} ms",
            s.passed,
            table.len(),
            if table.len() == 1 { "y" } else { "ies" },
            s.hashed_bytes as f64 / (1024.0 * 1024.0),
            s.failed,
            unsafe { GetTickCount64() } - t0
        );
    })?;
    Ok(())
}

/// Checks the staged `0.pathc`'s sha256 (hashed by [`check_pathc`]) and the live vanilla
/// `meta/0.pathc`'s against the manifest. Both are small (about 15 MiB together), so this runs
/// before the patch.
pub fn verify_pathc_hashes(p: &CheckedPathc, vanilla_pathc: &Path) -> Result<(), String> {
    if p.staged_sha_got != p.sha256 {
        return Err(format!(
            "staged pathc sha256 of {} is {}, manifest says {}",
            p.display,
            sha256::hex(&p.staged_sha_got),
            sha256::hex(&p.sha256)
        ));
    }
    match sha256::file_digest(vanilla_pathc) {
        Ok(got) if got == p.vanilla_sha256 => Ok(()),
        Ok(got) => Err(format!(
            "live vanilla {} sha256 is {}, manifest pathc_vanilla_sha256 says {} (re-apply mods)",
            vanilla_pathc.display(),
            sha256::hex(&got),
            sha256::hex(&p.vanilla_sha256)
        )),
        Err(e) => Err(format!("can't read vanilla {} ({e})", vanilla_pathc.display())),
    }
}

/// `check_files`, then (optionally) `verify_hashes`, then the table, in one call.
/// Returns the table and one message per dropped line.
pub fn build_table(m: &Manifest, files_dir: &Path, verify_sha: bool) -> (Table, Vec<String>) {
    let (checked, mut drops) = check_files(m, files_dir);
    let checked = if verify_sha {
        let (c, d, _) = verify_hashes(checked);
        drops.extend(d);
        c
    } else {
        checked
    };
    (into_table(checked), drops)
}

pub fn read_build_id(exe: &Path, hdr: &Headers, paver: &Path) -> Result<BuildId, String> {
    let exe_size = std::fs::metadata(exe).map_err(|e| format!("can't stat {}: {e}", exe.display()))?.len();
    let paver = std::fs::read(paver).map_err(|e| format!("can't read {}: {e}", paver.display()))?;
    Ok(BuildId { exe_size, pe_timestamp: hdr.timestamp, size_of_image: hdr.size_of_image, paver })
}

/// Sidecar processes living alongside `CrimsonDesert.exe` in `bin64\` (such as
/// `crashpad_handler.exe`) also load `winmm.dll` -> `CdummRuntime.asi`. Skipping them
/// before opening `runtime.log` prevents them from truncating the running game's log.
pub fn is_ignored_helper_exe(exe: &Path) -> bool {
    let Some(name) = exe.file_name().and_then(|s| s.to_str()) else {
        return false;
    };
    let lower = name.to_ascii_lowercase();
    lower.starts_with("crashpad")
        || lower == "crashsender.exe"
        || lower == "cefsubprocess.exe"
        || lower == "steamwebhelper.exe"
}

/// The init thread body.
///
/// # Safety
/// Runs inside the game process; `module` is this plugin's HMODULE.
pub unsafe fn run(module: HMODULE) {
    let Some(exe) = module_path(core::ptr::null_mut()) else {
        crate::log::line("can't get the exe path; doing nothing");
        return;
    };
    if is_ignored_helper_exe(&exe) {
        return;
    }
    let Some(paths) = Paths::from_exe(&exe) else {
        crate::log::line("can't derive bin64 from the exe path; doing nothing");
        return;
    };
    if let Err(e) = crate::log::init(&paths.log) {
        logf!("can't open {}: {e} (logging to OutputDebugString only)", paths.log.display());
    }
    let me_path = module_path(module);
    let me = me_path.as_ref().map(|p| p.display().to_string()).unwrap_or_default();
    logf!("{} loaded from {me}", crate::build_identity());
    // The file's own sha256 ties this run to a build even when the commit is "unknown".
    match me_path.as_deref().map(crate::sha256::file_digest) {
        Some(Ok(d)) => logf!("plugin file sha256 {}", crate::sha256::hex(&d)),
        Some(Err(e)) => logf!("plugin file sha256 unknown (can't read {me}: {e})"),
        None => crate::log::line("plugin file sha256 unknown (no module path)"),
    }
    logf!("game exe {} (pid {})", exe.display(), GetCurrentProcessId());

    let base = GetModuleHandleW(core::ptr::null()) as *const u8;
    let hdr = match running_headers(base) {
        Ok(h) => h,
        Err(e) => return logf!("REFUSED: {e}"),
    };
    let running = match read_build_id(&paths.exe, &hdr, &paths.paver) {
        Ok(b) => b,
        Err(e) => return logf!("REFUSED: {e}"),
    };
    logf!("running build: {}", gate::describe(&running));

    let text = match std::fs::read(&paths.manifest) {
        Ok(b) => b,
        Err(e) => return logf!("no manifest ({}: {e}); nothing to do, the game runs unmodified", paths.manifest.display()),
    };
    let text = match String::from_utf8(text) {
        Ok(t) => t,
        Err(_) => return logf!("REFUSED: {} is not UTF-8", paths.manifest.display()),
    };
    let m = match manifest::parse(&text) {
        Ok(m) => m,
        Err(e) => return logf!("REFUSED: manifest header: {e}"),
    };
    let known = match gate::check(&m.header, &running) {
        Ok(k) => k,
        Err(e) => return logf!("REFUSED: {e}"),
    };
    logf!("build gate passed: game {} matches the manifest", known.name);

    // Staged 0.pathc (optional): fail closed if the manifest lists one and it is missing or corrupt.
    let mut checked_pathc = match check_pathc(&m, &paths.cdumm) {
        Ok(p) => p,
        Err(e) => return logf!("REFUSED: staged pathc: {e}; nothing patched"),
    };

    if let Some(p) = &checked_pathc {
        // Both pathc files are small (about 15 MiB together): check them before the patch.
        if let Err(e) = verify_pathc_hashes(p, &paths.vanilla_pathc) {
            return logf!("REFUSED: {e}; nothing patched");
        }
        logf!("staged pathc: {} ({} bytes; staged and vanilla sha256 verified)", p.display, p.size);
    }

    // The table is built without opening the served files. Each one is opened, pinned,
    // size-checked and hashed after the patch, by the verifier thread, or by the first hook that
    // needs it before then (Entry::verify). Hashing them all first put the patch after the game's
    // one open of meta/0.pathc once a texture set passed about 1 GiB, and every texture then
    // stayed vanilla (#519 QC G007). A .dds line the manifest parse rejected, or whose file is
    // missing or the wrong size (metadata only, no open), still keeps every texture vanilla.
    let pre = pre_patch_table(&m, &paths.files, checked_pathc.is_some());
    for d in &pre.drops {
        crate::log::line(d);
    }
    if let Some(why) = &pre.refused_redirect {
        crate::log::line(why);
        checked_pathc = None;
    }
    let dropped = pre.dropped;
    let table = pre.table;
    let want_file_loader = checked_pathc.is_some();
    if table.is_empty() && checked_pathc.is_none() {
        return logf!("manifest: no usable entries ({dropped} dropped); nothing patched");
    }
    logf!(
        "manifest: {} entr{}, {dropped} dropped; their files are checked (open, size, sha256) after the patch",
        table.len(),
        if table.len() == 1 { "y" } else { "ies" }
    );
    let mode = m.header.mode;
    if m.header.delay_ms > 0 {
        logf!("waiting delay_ms={} before patching", m.header.delay_ms);
        Sleep(m.header.delay_ms);
    }

    // Wait until the loader classes are in memory and stable (two identical reads in a row).
    let start = GetTickCount64();
    let mut prev: Option<(Located, Option<FileLoaderLocated>)> = None;
    let mut last_err = String::new();
    let (loc, fl_loc) = loop {
        match locate_running(base, &hdr, want_file_loader) {
            Ok(l) => {
                if prev.as_ref() == Some(&l) {
                    break l;
                }
                prev = Some(l);
            }
            Err(e) => {
                if e != last_err {
                    logf!("locator: {e} (retrying)");
                    last_err = e;
                }
                prev = None;
            }
        }
        if GetTickCount64() - start > LOCATE_TIMEOUT_MS {
            return logf!("REFUSED: loader classes not found and stable within {} s", LOCATE_TIMEOUT_MS / 1000);
        }
        Sleep(POLL_MS);
    };
    match (&loc.base, &loc.map) {
        (Some(b), Some(m)) => logf!(
            "located after {} ms: Package vtable {:#x} ({} slots, TD {:#x}, COL {:#x}); Base vtable {:#x}; BasePackageResourceMap vtable {:#x}",
            GetTickCount64() - start,
            loc.package.vtable_rva,
            loc.package.entries.len(),
            loc.package.td_rva,
            loc.package.col_rva,
            b.vtable_rva,
            m.vtable_rva
        ),
        _ => logf!(
            "located after {} ms: Package vtable {:#x} ({} slots, no RTTI: found from \"{}\")",
            GetTickCount64() - start,
            loc.package.vtable_rva,
            loc.package.entries.len(),
            crate::locate::LOAD_ASYNC_STRING
        ),
    };
    logf!(
        "slots by behaviour: open={} ({:#x}) exists={} ({:#x}) getFileSize={} ({:#x}) loadAsync={} ({:#x})",
        loc.slots.open,
        loc.slot_rva(loc.slots.open),
        loc.slots.exists,
        loc.slot_rva(loc.slots.exists),
        loc.slots.size,
        loc.slot_rva(loc.slots.size),
        loc.slots.load_async,
        loc.slot_rva(loc.slots.load_async)
    );
    if let Some(fl) = &fl_loc {
        logf!(
            "located FileLoaderWindows: vtable {:#x} ({} slots, TD {:#x}, COL {:#x}); open={} ({:#x}) read={} ({:#x})",
            fl.class.vtable_rva,
            fl.class.entries.len(),
            fl.class.td_rva,
            fl.class.col_rva,
            fl.open_slot,
            fl.open_rva(),
            fl.read_slot,
            fl.class.entry_rvas[fl.read_slot]
        );
    }
    if let Err(e) = cross_check(&loc, known) {
        return logf!("REFUSED: {e}");
    }
    if let Some(fl) = &fl_loc {
        if let Err(e) = cross_check_file_loader(fl, known) {
            return logf!("REFUSED: {e}");
        }
    }

    // Once the vtable points into this module it must never be unloaded.
    match pin_this_module() {
        Ok(_) => crate::log::line("pinned CdummRuntime in memory: it can't be unloaded from now on"),
        Err(e) => return logf!("REFUSED: can't pin the plugin module (GetModuleHandleExW error {e}); nothing patched"),
    }

    // Everything the hooks read is in place before the first pointer is swapped.
    let entry = |i: usize| loc.package.entries[i] as usize;
    hooks::ORIG_OPEN.store(entry(loc.slots.open), Ordering::Release);
    hooks::ORIG_EXISTS.store(entry(loc.slots.exists), Ordering::Release);
    hooks::ORIG_SIZE.store(entry(loc.slots.size), Ordering::Release);
    hooks::ORIG_ASYNC.store(entry(loc.slots.load_async), Ordering::Release);
    if let Some(paz) = &loc.handler_paz {
        let col_ptr = patch::read_slot(base as usize + paz.vtable_rva as usize - 8);
        HANDLER_VTBL.0.col.store(col_ptr as *mut _, Ordering::Release);
        hooks::PAZ_VPTR.store(base as usize + paz.vtable_rva as usize, Ordering::Release);
    } else {
        logf!("note: ResourceHandler_Paz RTTI not found; our handler vtable has no RTTI locator");
    }
    hooks::SERVE.store(mode == Mode::Serve, Ordering::Release);
    hooks::TRACE_OPENS_LEFT.store(m.header.trace_opens, Ordering::Release);
    if m.header.trace_opens > 0 {
        logf!("trace_opens={}: the first {} paths the open slot sees will be logged", m.header.trace_opens, m.header.trace_opens);
    }
    let has_table = !table.is_empty();
    let table = hooks::install_table(table);

    let mut sites: Vec<Site> = Vec::with_capacity(5);
    if has_table {
        sites.extend_from_slice(&sites_for(&loc, base as usize));
    }
    if let (Some(fl), Some(p)) = (&fl_loc, checked_pathc) {
        hooks::ORIG_FILE_OPEN.store(fl.class.entries[fl.open_slot] as usize, Ordering::Release);
        let root_norm = crate::path::normalize_game_root(&paths.root);
        hooks::install_pathc_redirect(Some(PathcRedirect::new(p.cpath, p.display, p.size, Some(root_norm), p.pin)));
        sites.push(file_loader_site_for(fl, base as usize));
    } else {
        hooks::install_pathc_redirect(None);
    }

    match patch::apply(&sites) {
        Ok(()) => {
            logf!(
                "PATCHED {} vtable slot(s) ({}{}) in {} mode; paths not in the manifest go to the game untouched",
                sites.len(),
                if has_table { "Package: 4" } else { "" },
                if fl_loc.is_some() {
                    if has_table { ", FileLoaderWindows: 1" } else { "FileLoaderWindows: 1" }
                } else {
                    ""
                },
                if mode == Mode::Serve { "serve" } else { "observe" }
            );
            if has_table {
                if let Err(e) = start_verifier(table) {
                    logf!("note: can't start the verifier thread ({e}); each file is checked by the first hook that needs it");
                }
            }
            watchdog(&sites);
        }
        Err(e) if e.left_patched.is_empty() => logf!("REFUSED: patch failed: {e}"),
        Err(e) => {
            // A rollback failed: some slots hold our hook, the rest the game's. Disable serving so
            // any stuck slots pass straight through to the game's originals rather than mixing
            // modded exists/getFileSize answers with vanilla opens. Taking the table away too keeps
            // the stuck hooks from checking (and hashing) any file on the game's threads. The table
            // itself is never freed, so a handler served before this still points at valid memory.
            hooks::SERVE.store(false, core::sync::atomic::Ordering::Release);
            hooks::TABLE.store(core::ptr::null_mut(), Ordering::Release);
            logf!("WARNING: patch failed part-way (serving disabled): {e}");
            logf!(
                "WARNING: {} of {} slots still hold our hook; those hooks pass through for the rest of this session",
                e.left_patched.len(),
                sites.len()
            );
            watchdog(&e.left_patched);
        }
    }
}

/// Logs if a patched slot stops holding our hook (we do not fight it), and logs hit counts.
unsafe fn watchdog(sites: &[Site]) {
    let mut reported = vec![false; sites.len()];
    let mut last = COUNTERS.snapshot();
    let mut last_live = u64::MAX;
    loop {
        Sleep(WATCH_MS);
        for (i, s) in sites.iter().enumerate() {
            let cur = patch::read_slot(s.addr);
            if cur != s.hook && !reported[i] {
                reported[i] = true;
                logf!("WARNING: slot {} ({}) no longer holds our hook (now {:#x}); something rewrote the vtable", s.slot, s.name, cur);
            }
        }
        let now = COUNTERS.snapshot();
        let live = LIVE_HANDLERS.load(Ordering::Relaxed);
        if now != last || live != last_live {
            logf!(
                "counts: open served={} fallback={} observed={} | exists hits={} | size hits={} | slot14 hits={} | pathc redirected={} observed={} other={} dds_gated={} | live handlers={} | panics caught={}",
                now[0], now[1], now[2], now[3], now[4], now[5], now[7], now[8], now[9], now[10], live, now[6]
            );
            last = now;
            last_live = live;
        }
    }
}
