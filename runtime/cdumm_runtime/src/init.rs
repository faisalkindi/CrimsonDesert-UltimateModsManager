//! The deferred init thread: build gate, manifest, table, locate, cross-check, patch, watchdog.
//! Every refusal logs why and returns without touching the game.

use crate::gate::{self, BuildId, KnownBuild};
use crate::handler::{HANDLER_VTBL, LIVE_HANDLERS};
use crate::hooks::{self, Entry, Table, COUNTERS};
use crate::locate::{self, Located};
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
    pub cdumm: PathBuf,
    pub files: PathBuf,
    pub manifest: PathBuf,
    pub paver: PathBuf,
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
            bin64,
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
unsafe fn locate_running(base: *const u8, hdr: &Headers) -> Result<Located, String> {
    let ranges = pe::readable_ranges_in_memory(base, hdr.size_of_image);
    let mem = core::slice::from_raw_parts(base, hdr.size_of_image as usize);
    let img = Image::new(mem, base as u64, hdr.clone(), Some(ranges));
    locate::locate(&img)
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

/// Verifies every manifest line against its file and builds the lookup table.
/// Returns the table and one message per dropped line.
pub fn build_table(m: &Manifest, files_dir: &Path, verify_sha: bool) -> (Table, Vec<String>) {
    let mut entries = Vec::new();
    let mut drops: Vec<String> = m.rejected.iter().map(|(n, e)| format!("manifest line {n} dropped: {e}")).collect();
    for l in &m.lines {
        let file = files_dir.join(&l.rel_path);
        let md = match std::fs::metadata(&file) {
            Ok(md) => md,
            Err(e) => {
                drops.push(format!("manifest line {} dropped: {} missing ({e})", l.line_no, file.display()));
                continue;
            }
        };
        if !md.is_file() {
            drops.push(format!("manifest line {} dropped: {} is not a file", l.line_no, file.display()));
            continue;
        }
        if md.len() != l.size as u64 {
            drops.push(format!(
                "manifest line {} dropped: {} is {} bytes, manifest says {}",
                l.line_no,
                file.display(),
                md.len(),
                l.size
            ));
            continue;
        }
        if let (true, Some(want)) = (verify_sha, l.sha256) {
            match sha256::file_digest(&file) {
                Ok(got) if got == want => {}
                Ok(got) => {
                    drops.push(format!(
                        "manifest line {} dropped: sha256 of {} is {}, manifest says {}",
                        l.line_no,
                        file.display(),
                        sha256::hex(&got),
                        sha256::hex(&want)
                    ));
                    continue;
                }
                Err(e) => {
                    drops.push(format!("manifest line {} dropped: can't read {} ({e})", l.line_no, file.display()));
                    continue;
                }
            }
        }
        entries.push(Entry::new(&l.game_path, &file, l.size));
    }
    (Table::new(entries), drops)
}

pub fn read_build_id(exe: &Path, hdr: &Headers, paver: &Path) -> Result<BuildId, String> {
    let exe_size = std::fs::metadata(exe).map_err(|e| format!("can't stat {}: {e}", exe.display()))?.len();
    let paver = std::fs::read(paver).map_err(|e| format!("can't read {}: {e}", paver.display()))?;
    Ok(BuildId { exe_size, pe_timestamp: hdr.timestamp, size_of_image: hdr.size_of_image, paver })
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
    let Some(paths) = Paths::from_exe(&exe) else {
        crate::log::line("can't derive bin64 from the exe path; doing nothing");
        return;
    };
    if let Err(e) = crate::log::init(&paths.log) {
        logf!("can't open {}: {e} (logging to OutputDebugString only)", paths.log.display());
    }
    let me = module_path(module).map(|p| p.display().to_string()).unwrap_or_default();
    logf!("CdummRuntime {} loaded from {me}", env!("CARGO_PKG_VERSION"));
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

    let (table, drops) = build_table(&m, &paths.files, true);
    for d in &drops {
        crate::log::line(d);
    }
    logf!("manifest: {} entr{} usable, {} dropped", table.len(), if table.len() == 1 { "y" } else { "ies" }, drops.len());
    if table.is_empty() {
        return logf!("no usable entries; nothing patched");
    }
    let mode = m.header.mode;
    if m.header.delay_ms > 0 {
        logf!("waiting delay_ms={} before patching", m.header.delay_ms);
        Sleep(m.header.delay_ms);
    }

    // Wait until the loader classes are in memory and stable (two identical reads in a row).
    let start = GetTickCount64();
    let mut prev: Option<Located> = None;
    let mut last_err = String::new();
    let loc = loop {
        match locate_running(base, &hdr) {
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
    logf!(
        "located after {} ms: Package vtable {:#x} ({} slots, TD {:#x}, COL {:#x}); Base vtable {:#x}; BasePackageResourceMap vtable {:#x}",
        GetTickCount64() - start,
        loc.package.vtable_rva,
        loc.package.entries.len(),
        loc.package.td_rva,
        loc.package.col_rva,
        loc.base.vtable_rva,
        loc.map.vtable_rva
    );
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
    if let Err(e) = cross_check(&loc, known) {
        return logf!("REFUSED: {e}");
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
    } else {
        logf!("note: ResourceHandler_Paz RTTI not found; our handler vtable has no RTTI locator");
    }
    hooks::SERVE.store(mode == Mode::Serve, Ordering::Release);
    hooks::TRACE_OPENS_LEFT.store(m.header.trace_opens, Ordering::Release);
    if m.header.trace_opens > 0 {
        logf!("trace_opens={}: the first {} paths the open slot sees will be logged", m.header.trace_opens, m.header.trace_opens);
    }
    hooks::install_table(table);

    let sites = sites_for(&loc, base as usize);
    if let Err(e) = patch::apply(&sites) {
        return logf!("REFUSED: patch failed: {e}");
    }
    logf!(
        "PATCHED the Package worker vtable (4 slots) in {} mode; paths not in the manifest go to the game untouched",
        if mode == Mode::Serve { "serve" } else { "observe" }
    );

    watchdog(&sites);
}

/// Logs if a patched slot stops holding our hook (we do not fight it), and logs hit counts.
unsafe fn watchdog(sites: &[Site]) {
    let mut reported = [false; 4];
    let mut last = COUNTERS.snapshot();
    let mut last_live = u64::MAX;
    loop {
        Sleep(WATCH_MS);
        for (i, s) in sites.iter().enumerate().take(4) {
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
                "counts: open served={} fallback={} observed={} | exists hits={} | size hits={} | slot14 hits={} | live handlers={} | panics caught={}",
                now[0], now[1], now[2], now[3], now[4], now[5], live, now[6]
            );
            last = now;
            last_live = live;
        }
    }
}
