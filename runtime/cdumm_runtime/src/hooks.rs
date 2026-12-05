//! The four Package-worker vtable overrides. Every hook:
//! - looks the path up in an immutable table built before patching (lock-free, no allocation);
//! - on a miss, or anything unexpected, calls the game's original function with the same arguments;
//! - never lets a panic cross into the game (catch_unwind, then the original).
//!
//! The table's files are checked (opened, pinned, size and sha256) after the patch, by a verifier
//! thread, so the patch is in place before the game's first loads (#519 QC G007). A hook that
//! needs an entry the thread hasn't reached checks it itself first ([`Entry::verify`]).
//!
//! An entry whose open fails at run time is marked broken: from then on all three hooks send its
//! path to the game, so exists, getFileSize and open agree again (the game serves its own copy, or
//! says "not found" for a file the archives don't have).

use crate::handler::{new_plain, Handler, PaPath, PaStrNode};
use crate::loose::{self, Pin, OPEN_SHARE};
use crate::path::{is_base_meta_pathc, is_dds_path, lookup_form, MAX_KEY};
use crate::win::*;
use core::ffi::c_void;
use core::sync::atomic::{AtomicBool, AtomicPtr, AtomicU32, AtomicU64, AtomicUsize, Ordering};
use std::collections::HashMap;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::OnceLock;

// ---- signatures (MS x64) -------------------------------------------------------------------

/// slot 3: `ResourceHandler** open(self, out, path, reqFlags, status*)` (status = 5th arg, stack).
pub type OpenFn = unsafe extern "system" fn(*mut c_void, *mut *mut Handler, *const PaPath, usize, *mut u8) -> *mut *mut Handler;
/// slot 11: `bool exists(self, path)`.
pub type ExistsFn = unsafe extern "system" fn(*mut c_void, *const PaPath) -> bool;
/// slot 12: `bool getFileSize(self, path, u64* out)`.
pub type SizeFn = unsafe extern "system" fn(*mut c_void, *const PaPath, *mut u64) -> bool;
/// slot 14: loadResourceFileAsync. Its full argument list is not established (RE-NOTES 2.6 shows 9
/// slots in use), so the hook forwards 16 pointer-sized slots untouched: over-forwarding only copies
/// caller stack words the callee ignores; under-forwarding would corrupt arguments.
pub type LoadAsyncFn = unsafe extern "system" fn(
    *mut c_void, *mut c_void, *const PaPath, usize, usize, usize, usize, usize,
    usize, usize, usize, usize, usize, usize, usize, usize,
) -> *mut c_void;
/// FileLoaderWindows slot 1: `FileWrapper** open(self, out, const char* path, i64 size_hint, u32 mode)`.
pub type FileLoaderOpenFn = unsafe extern "system" fn(*mut c_void, *mut c_void, *const u8, i64, u32) -> *mut c_void;

pub static ORIG_OPEN: AtomicUsize = AtomicUsize::new(0);
pub static ORIG_EXISTS: AtomicUsize = AtomicUsize::new(0);
pub static ORIG_SIZE: AtomicUsize = AtomicUsize::new(0);
pub static ORIG_ASYNC: AtomicUsize = AtomicUsize::new(0);
pub static ORIG_FILE_OPEN: AtomicUsize = AtomicUsize::new(0);

/// The game's `ResourceHandler_Paz` vptr (image base + vtable RVA), 0 if unknown. Observe mode reads
/// the fields of a handler the game's open returned only when its vptr is this one.
pub static PAZ_VPTR: AtomicUsize = AtomicUsize::new(0);

/// Serve (true) or observe-only (false). Set before patching.
pub static SERVE: AtomicBool = AtomicBool::new(true);

/// How many more open paths to log (manifest `trace_opens`); 0 = off, the normal case.
pub static TRACE_OPENS_LEFT: AtomicU32 = AtomicU32::new(0);

/// Atomically decrements a bounded log/trace budget if still > 0.
/// Uses `compare_exchange_weak` instead of `fetch_update` (deprecated in Rust 1.97)
/// or `try_update` (absent on older toolchains) so every Rust version compiles
/// warning-free.
fn try_dec_budget(counter: &AtomicU32) -> bool {
    let mut cur = counter.load(Ordering::Relaxed);
    while cur > 0 {
        match counter.compare_exchange_weak(
            cur,
            cur - 1,
            Ordering::Relaxed,
            Ordering::Relaxed,
        ) {
            Ok(_) => return true,
            Err(next) => cur = next,
        }
    }
    false
}

/// Logs the raw path the open slot was given, while the trace budget lasts.
unsafe fn trace_open(path: *const PaPath) {
    if !try_dec_budget(&TRACE_OPENS_LEFT) {
        return;
    }
    match path_bytes(path) {
        Some(raw) => {
            let mut buf = [0u8; MAX_KEY + 1];
            let key = lookup_form(raw, &mut buf);
            let hit = key.is_some_and(|k| {
                let t = TABLE.load(Ordering::Acquire);
                !t.is_null() && (*t).get(k).is_some()
            });
            crate::logf!("trace: open \"{}\"{}", String::from_utf8_lossy(raw), if hit { " (in manifest)" } else { "" });
        }
        None => crate::log::line("trace: open with an empty or unreadable path"),
    }
}

// ---- the table ------------------------------------------------------------------------------

pub struct Entry {
    /// Game path, leaked NUL-terminated buffer (len excludes the NUL) so `PaStrNode.data` provenance stays valid.
    pub key_ptr: *const u8,
    pub key_len: usize,
    /// Extended-length (`\\?\`) path of the loose file, NUL-terminated UTF-16 (see loose.rs).
    pub wpath: Box<[u16]>,
    pub size: u32,
    /// The manifest line this entry came from (0 when unknown), for log lines.
    pub line_no: usize,
    /// The manifest's sha256 for the file, checked by [`Entry::verify`].
    pub sha256: Option<[u8; 32]>,
    /// Immortal string node our handlers point at (data = `key_ptr`).
    pub node: *mut PaStrNode,
    /// The startup check (open, pin, size, sha256), done once: by the verifier thread, or by the
    /// first hook that needs the entry before that thread gets to it. `Ok` holds the pin, a
    /// read-only handle kept for the life of the process, so nobody can change the file after it
    /// was checked. See [`Entry::verify`].
    checked: OnceLock<Result<Pin, String>>,
    /// True when this entry targets a `.dds` texture (gated on `PATHC_SERVED`).
    pub is_dds: bool,
    /// Set when an open of this file failed at run time; then every hook forwards its path.
    pub broken: AtomicBool,
    pub seen_open: AtomicBool,
    pub seen_open_null: AtomicBool,
    pub seen_exists: AtomicBool,
    pub seen_size: AtomicBool,
    pub seen_async: AtomicBool,
    pub seen_fail: AtomicBool,
    pub seen_dds_gated: AtomicBool,
    /// A `.dds` open failed once after `PATHC_SERVED` and the retry served it (logged once).
    pub seen_dds_retry: AtomicBool,
}

unsafe impl Send for Entry {}
unsafe impl Sync for Entry {}

impl Entry {
    /// An entry whose file was already checked (open, pin, size, sha256): `pin` is its pin.
    /// `wpath` is the NUL-terminated path the hook opens (normally `loose::extended_path`).
    pub fn new(game_path: &str, wpath: Vec<u16>, size: u32, pin: Pin) -> Entry {
        let e = Entry::build(game_path, wpath, size, 0, None);
        let _ = e.checked.set(Ok(pin));
        e
    }

    /// An entry whose file is checked later, by [`Entry::verify`]: by the verifier thread init
    /// starts, or by the first hook that needs it.
    pub fn unverified(game_path: &str, wpath: Vec<u16>, size: u32, line_no: usize, sha256: Option<[u8; 32]>) -> Entry {
        Entry::build(game_path, wpath, size, line_no, sha256)
    }

    fn build(game_path: &str, wpath: Vec<u16>, size: u32, line_no: usize, sha256: Option<[u8; 32]>) -> Entry {
        let mut key = game_path.as_bytes().to_vec();
        let key_len = key.len();
        key.push(0);
        let key_ptr = Box::into_raw(key.into_boxed_slice()) as *const u8;
        let node = Box::into_raw(Box::new(PaStrNode {
            data: key_ptr,
            len: key_len as i32,
            _u0c: 0,
            refcnt: i32::MIN,
            _pad: 0,
        }));
        let mut wpath = wpath;
        if wpath.last() != Some(&0) {
            wpath.push(0);
        }
        let is_dds = is_dds_path(game_path);
        Entry {
            key_ptr,
            key_len,
            wpath: wpath.into_boxed_slice(),
            size,
            line_no,
            sha256,
            node,
            checked: OnceLock::new(),
            is_dds,
            broken: AtomicBool::new(false),
            seen_open: AtomicBool::new(false),
            seen_open_null: AtomicBool::new(false),
            seen_exists: AtomicBool::new(false),
            seen_size: AtomicBool::new(false),
            seen_async: AtomicBool::new(false),
            seen_fail: AtomicBool::new(false),
            seen_dds_gated: AtomicBool::new(false),
            seen_dds_retry: AtomicBool::new(false),
        }
    }
    fn key_bytes(&self) -> &[u8] {
        unsafe { core::slice::from_raw_parts(self.key_ptr, self.key_len) }
    }
    pub fn game_path(&self) -> &str {
        std::str::from_utf8(self.key_bytes()).unwrap_or("?")
    }
    fn is_broken(&self) -> bool {
        self.broken.load(Ordering::Relaxed)
    }

    /// Whether this entry's file passed its startup check, running the check first if nobody has
    /// yet. The check runs once per entry: a caller that arrives while another thread runs it
    /// waits for that result. A file that fails is marked broken (every hook then sends its path
    /// to the game) and logged once; a failed `.dds` also stops the staged `0.pathc` redirect if
    /// the game hasn't opened `0.pathc` yet (see [`decide_file_open`]).
    pub fn verify(&self) -> bool {
        self.checked
            .get_or_init(|| {
                let r = check_loose(&self.wpath, self.size, self.sha256);
                if let Err(why) = &r {
                    self.check_failed(why);
                }
                r
            })
            .is_ok()
    }

    /// `verify` that never unwinds (for the hooks); a panic counts as a failed check.
    fn verify_quiet(&self) -> bool {
        match catch_unwind(AssertUnwindSafe(|| self.verify())) {
            Ok(ok) => ok,
            Err(_) => {
                COUNTERS.panics.fetch_add(1, Ordering::Relaxed);
                self.broken.store(true, Ordering::Relaxed);
                false
            }
        }
    }

    /// The result of the startup check, if it has run: `Some(Ok(()))` passed, `Some(Err(why))`
    /// failed, `None` not yet.
    pub fn check_result(&self) -> Option<Result<(), &str>> {
        self.checked.get().map(|r| r.as_ref().map(|_| ()).map_err(String::as_str))
    }

    fn check_failed(&self, why: &str) {
        self.broken.store(true, Ordering::Relaxed);
        if !self.is_dds {
            quiet(|| crate::logf!("manifest line {} dropped: {why}", self.line_no));
            return;
        }
        // SeqCst on both sides (here and in hook_file_open) so that if the game's 0.pathc open is
        // in flight right now, at least one of the two threads sees the other and says so.
        DDS_CHECK_FAILED.store(true, Ordering::SeqCst);
        if PATHC_SERVED.load(Ordering::SeqCst) {
            // Too late to keep the game on vanilla textures: it already loaded the staged 0.pathc.
            quiet(|| {
                crate::logf!(
                    "WARNING: texture {} (manifest line {}) failed its check after the staged 0.pathc was loaded ({why}); forwarding it to the game, which will read its own copy against the modded texture header, so this texture may look wrong until the game restarts",
                    self.game_path(),
                    self.line_no
                )
            });
        } else {
            quiet(|| {
                crate::logf!(
                    "manifest line {} dropped: {why}; a .dds failed its check before the game loaded 0.pathc, so the staged 0.pathc redirect is refused and every texture stays vanilla (unless the game was opening 0.pathc at this moment: then a WARNING follows)",
                    self.line_no
                )
            });
        }
    }
}

/// How many times `check_loose` ran per path (tests only): the run-once tests read it.
#[cfg(test)]
pub static TEST_CHECKS: std::sync::Mutex<Vec<(Vec<u16>, usize)>> = std::sync::Mutex::new(Vec::new());

#[cfg(test)]
pub fn test_checks_of(wpath: &[u16]) -> usize {
    let v = TEST_CHECKS.lock().unwrap_or_else(|e| e.into_inner());
    v.iter().find(|(p, _)| p.as_slice() == wpath).map_or(0, |(_, n)| *n)
}

/// The startup check of one loose file: pins it, checks its size, then (when the manifest gives
/// one) its sha256. The pin is taken first, so the bytes hashed are the bytes later served.
pub fn check_loose(wpath: &[u16], size: u32, sha256: Option<[u8; 32]>) -> Result<Pin, String> {
    #[cfg(test)]
    {
        let mut v = TEST_CHECKS.lock().unwrap_or_else(|e| e.into_inner());
        match v.iter_mut().find(|(p, _)| p.as_slice() == wpath) {
            Some((_, n)) => *n += 1,
            None => v.push((wpath.to_vec(), 1)),
        }
    }
    let (pin, len) = loose::probe(wpath).map_err(|e| format!("missing, not a file or unreadable: {e}"))?;
    if len != size as u64 {
        return Err(format!("{} is {len} bytes, manifest says {size}", loose::display(wpath)));
    }
    if let Some(want) = sha256 {
        match crate::sha256::file_digest(&loose::to_path(wpath)) {
            Ok(got) if got == want => {}
            Ok(got) => {
                return Err(format!(
                    "sha256 of {} is {}, manifest says {}",
                    loose::display(wpath),
                    crate::sha256::hex(&got),
                    crate::sha256::hex(&want)
                ))
            }
            Err(e) => return Err(format!("can't read {} ({e})", loose::display(wpath))),
        }
    }
    Ok(pin)
}

/// Set when a `.dds` entry failed its startup check. Before the game opens `0.pathc` this stops
/// the staged `0.pathc` redirect, so every texture stays vanilla rather than mixing modded headers
/// with vanilla bytes. Cleared by [`install_table`].
pub static DDS_CHECK_FAILED: AtomicBool = AtomicBool::new(false);

pub struct Table {
    map: HashMap<Box<[u8]>, usize>,
    pub entries: Vec<Entry>,
}

impl Table {
    pub fn new(entries: Vec<Entry>) -> Table {
        let mut map = HashMap::with_capacity(entries.len());
        for (i, e) in entries.iter().enumerate() {
            map.insert(e.key_bytes().to_vec().into_boxed_slice(), i);
        }
        Table { map, entries }
    }
    pub fn get(&self, key: &[u8]) -> Option<&Entry> {
        self.map.get(key).map(|&i| &self.entries[i])
    }
    pub fn len(&self) -> usize {
        self.entries.len()
    }
    pub fn is_empty(&self) -> bool {
        self.entries.is_empty()
    }
}

/// Installed once, never freed (handlers keep pointers into it for the life of the process).
pub static TABLE: AtomicPtr<Table> = AtomicPtr::new(core::ptr::null_mut());

/// Installs `t` and returns it (it lives for the rest of the process).
pub fn install_table(t: Table) -> &'static Table {
    DDS_CHECK_FAILED.store(false, Ordering::Release);
    let p = Box::into_raw(Box::new(t));
    let old = TABLE.swap(p, Ordering::AcqRel);
    // Only tests ever replace a table; the old one is leaked on purpose (handlers may point into it).
    let _ = old;
    // SAFETY: `p` came from Box::into_raw above and is never freed.
    unsafe { &*p }
}

/// Staged `0.pathc` redirect for `pa::FileLoaderWindows::open` (slot 1).
pub struct PathcRedirect {
    /// Extended-length (`\\?\...`) NUL-terminated UTF-8 path passed to `FileLoaderWindows::open`.
    pub cpath: Box<[u8]>,
    pub display: String,
    pub size: u32,
    /// Normalised game root (ASCII-lowercase `/`-separated, no trailing `/`) used to match
    /// absolute `<root>/meta/0.pathc` paths safely even under folders named `DLC`.
    pub game_root_norm: Option<Box<[u8]>>,
    /// Read-only pin handle held for the life of the process (FILE_SHARE_READ matches CreateFile2).
    pub pin: Pin,
    pub seen: AtomicBool,
}

unsafe impl Send for PathcRedirect {}
unsafe impl Sync for PathcRedirect {}

impl PathcRedirect {
    pub fn new(
        mut cpath: Vec<u8>,
        display: String,
        size: u32,
        game_root_norm: Option<Vec<u8>>,
        pin: Pin,
    ) -> PathcRedirect {
        if cpath.last() != Some(&0) {
            cpath.push(0);
        }
        PathcRedirect {
            cpath: cpath.into_boxed_slice(),
            display,
            size,
            game_root_norm: game_root_norm.map(Vec::into_boxed_slice),
            pin,
            seen: AtomicBool::new(false),
        }
    }
}

/// Installed once before patching `FileLoaderWindows::open`, or null when the manifest lists no `pathc`.
pub static PATHC_REDIRECT: AtomicPtr<PathcRedirect> = AtomicPtr::new(core::ptr::null_mut());

/// True only after `hook_file_open` in serve mode has actually redirected base `meta/0.pathc`
/// to the staged file AND the game's open succeeded (non-null `*out`). Until this is true,
/// every `.dds` lookup in `open`, `exists`, and `getFileSize` forwards to the game untouched.
pub static PATHC_SERVED: AtomicBool = AtomicBool::new(false);

/// Bounded log budget for non-matching paths reaching `FileLoaderWindows::open`.
pub const DEFAULT_FILE_OPEN_OTHER_LOG_LIMIT: u32 = 16;
pub static FILE_OPEN_OTHER_LOGS_LEFT: AtomicU32 = AtomicU32::new(DEFAULT_FILE_OPEN_OTHER_LOG_LIMIT);

pub fn install_pathc_redirect(r: Option<PathcRedirect>) {
    PATHC_SERVED.store(false, Ordering::Release);
    FILE_OPEN_OTHER_LOGS_LEFT.store(DEFAULT_FILE_OPEN_OTHER_LOG_LIMIT, Ordering::Relaxed);
    let p = match r {
        Some(v) => Box::into_raw(Box::new(v)),
        None => core::ptr::null_mut(),
    };
    let old = PATHC_REDIRECT.swap(p, Ordering::AcqRel);
    let _ = old;
}

// ---- counters (for the periodic log line) -------------------------------------------------

pub struct Counters {
    pub open_served: AtomicU64,
    pub open_fallback: AtomicU64,
    pub open_observed: AtomicU64,
    pub exists_hit: AtomicU64,
    pub size_hit: AtomicU64,
    pub async_hit: AtomicU64,
    pub panics: AtomicU64,
    pub pathc_redirected: AtomicU64,
    pub pathc_observed: AtomicU64,
    pub pathc_other: AtomicU64,
    pub dds_gated: AtomicU64,
}

pub static COUNTERS: Counters = Counters {
    open_served: AtomicU64::new(0),
    open_fallback: AtomicU64::new(0),
    open_observed: AtomicU64::new(0),
    exists_hit: AtomicU64::new(0),
    size_hit: AtomicU64::new(0),
    async_hit: AtomicU64::new(0),
    panics: AtomicU64::new(0),
    pathc_redirected: AtomicU64::new(0),
    pathc_observed: AtomicU64::new(0),
    pathc_other: AtomicU64::new(0),
    dds_gated: AtomicU64::new(0),
};

impl Counters {
    pub fn snapshot(&self) -> [u64; 11] {
        [
            self.open_served.load(Ordering::Relaxed),
            self.open_fallback.load(Ordering::Relaxed),
            self.open_observed.load(Ordering::Relaxed),
            self.exists_hit.load(Ordering::Relaxed),
            self.size_hit.load(Ordering::Relaxed),
            self.async_hit.load(Ordering::Relaxed),
            self.panics.load(Ordering::Relaxed),
            self.pathc_redirected.load(Ordering::Relaxed),
            self.pathc_observed.load(Ordering::Relaxed),
            self.pathc_other.load(Ordering::Relaxed),
            self.dds_gated.load(Ordering::Relaxed),
        ]
    }
}

/// True when `e` may be served right now. Non-`.dds` entries are always allowed; `.dds` entries
/// are gated on `PATHC_SERVED` so modded texture bytes are never served against vanilla headers.
fn dds_gated_off(e: &Entry) -> bool {
    if e.is_dds && !PATHC_SERVED.load(Ordering::Acquire) {
        COUNTERS.dds_gated.fetch_add(1, Ordering::Relaxed);
        // After a texture failed its check the redirect is refused for the session, which
        // check_failed and decide_file_open log once; no line per texture.
        if !DDS_CHECK_FAILED.load(Ordering::Relaxed) && first(&e.seen_dds_gated) {
            quiet(|| {
                crate::logf!(
                    "gated .dds {}: staged 0.pathc redirect has not served yet; forwarding to game",
                    e.game_path()
                )
            });
        }
        true
    } else {
        false
    }
}

fn first(flag: &AtomicBool) -> bool {
    !flag.swap(true, Ordering::Relaxed)
}

/// Runs a logging closure without letting a panic out.
fn quiet(f: impl FnOnce()) {
    if catch_unwind(AssertUnwindSafe(f)).is_err() {
        COUNTERS.panics.fetch_add(1, Ordering::Relaxed);
    }
}

fn mode_word() -> &'static str {
    if SERVE.load(Ordering::Relaxed) {
        "serve"
    } else {
        "observe"
    }
}

// ---- lookup ---------------------------------------------------------------------------------

const MAX_RAW: usize = 4096;

/// The path bytes of a PaPath, without writing to the node (RE-NOTES 7.3.2).
unsafe fn path_bytes<'a>(p: *const PaPath) -> Option<&'a [u8]> {
    if p.is_null() {
        return None;
    }
    let node = (*p).node;
    if node.is_null() {
        return None;
    }
    let data = (*node).data;
    if data.is_null() {
        return None;
    }
    let len = (*node).len;
    let n = if len >= 0 {
        len as usize
    } else {
        let mut n = 0usize;
        while n < MAX_RAW && *data.add(n) != 0 {
            n += 1;
        }
        n
    };
    if n == 0 || n >= MAX_RAW {
        return None;
    }
    Some(core::slice::from_raw_parts(data, n))
}

/// The manifest entry for `path`, if any. No allocation.
unsafe fn find(path: *const PaPath) -> Option<&'static Entry> {
    let t = TABLE.load(Ordering::Acquire);
    if t.is_null() {
        return None;
    }
    let table: &'static Table = &*t;
    let raw = path_bytes(path)?;
    let mut buf = [0u8; MAX_KEY + 1];
    let key = lookup_form(raw, &mut buf)?;
    table.get(key)
}

/// `find` that never unwinds.
unsafe fn find_quiet(path: *const PaPath) -> Option<&'static Entry> {
    match catch_unwind(AssertUnwindSafe(|| unsafe { find(path) })) {
        Ok(e) => e,
        Err(_) => {
            COUNTERS.panics.fetch_add(1, Ordering::Relaxed);
            None
        }
    }
}

// ---- originals --------------------------------------------------------------------------------

unsafe fn call_orig_open(this: *mut c_void, out: *mut *mut Handler, path: *const PaPath, req: usize, status: *mut u8) -> *mut *mut Handler {
    let p = ORIG_OPEN.load(Ordering::Acquire);
    if p == 0 {
        // Only reachable in tests: behave like "not found, try the next worker".
        if !out.is_null() {
            *out = core::ptr::null_mut();
        }
        if !status.is_null() {
            *status = 3;
        }
        return out;
    }
    let f: OpenFn = core::mem::transmute(p);
    f(this, out, path, req, status)
}

unsafe fn call_orig_exists(this: *mut c_void, path: *const PaPath) -> bool {
    let p = ORIG_EXISTS.load(Ordering::Acquire);
    if p == 0 {
        return false;
    }
    let f: ExistsFn = core::mem::transmute(p);
    f(this, path)
}

unsafe fn call_orig_size(this: *mut c_void, path: *const PaPath, out: *mut u64) -> bool {
    let p = ORIG_SIZE.load(Ordering::Acquire);
    if p == 0 {
        if !out.is_null() {
            *out = u64::MAX;
        }
        return false;
    }
    let f: SizeFn = core::mem::transmute(p);
    f(this, path, out)
}

// ---- hooks ------------------------------------------------------------------------------------

enum Open {
    /// We answered: return this.
    Served(*mut *mut Handler),
    /// Call the original; with an entry, observe mode logs what the game returned.
    Forward(Option<&'static Entry>),
}

/// slot 3 override.
///
/// # Safety
/// Called by the game through `pa::ResourceLoadWorker_Package`'s vtable with valid ABI pointers.
pub unsafe extern "system" fn hook_open(
    this: *mut c_void,
    out: *mut *mut Handler,
    path: *const PaPath,
    req_flags: usize,
    status: *mut u8,
) -> *mut *mut Handler {
    let served = catch_unwind(AssertUnwindSafe(|| unsafe { try_open(this, out, path) }));
    match served {
        Ok(Open::Served(r)) => r,
        Ok(Open::Forward(None)) => call_orig_open(this, out, path, req_flags, status),
        Ok(Open::Forward(Some(e))) => {
            let r = call_orig_open(this, out, path, req_flags, status);
            let got_handler = !out.is_null() && !(*out).is_null();
            let flag = if got_handler { &e.seen_open } else { &e.seen_open_null };
            if first(flag) {
                quiet(|| unsafe { log_game_open(e, this, out) });
            }
            r
        }
        Err(_) => {
            COUNTERS.panics.fetch_add(1, Ordering::Relaxed);
            call_orig_open(this, out, path, req_flags, status)
        }
    }
}

/// Marks `e` broken and logs why, once.
fn mark_broken(e: &Entry, why: &str) {
    e.broken.store(true, Ordering::Relaxed);
    COUNTERS.open_fallback.fetch_add(1, Ordering::Relaxed);
    if first(&e.seen_fail) {
        crate::logf!(
            "open {}: {why}; from now on exists, getFileSize and open all send this path to the game (its own copy, if it has one)",
            e.game_path()
        );
    }
}

/// A `.dds` entry that failed twice after `PATHC_SERVED`: marks it broken like [`mark_broken`],
/// but logs a distinct WARNING naming the texture, because the game now reads its own copy
/// against the modded header it already loaded from the staged `0.pathc`.
fn mark_broken_dds_after_pathc(e: &Entry, why: &str, why_retry: &str) {
    e.broken.store(true, Ordering::Relaxed);
    COUNTERS.open_fallback.fetch_add(1, Ordering::Relaxed);
    if first(&e.seen_fail) {
        crate::logf!(
            "WARNING: texture {} can't be served after the staged 0.pathc was loaded ({why}; retry: {why_retry}); forwarding it to the game, which will read its own copy against the modded texture header, so this texture may look wrong until the game restarts",
            e.game_path()
        );
    }
}

/// Tests set this to make the next N `open_checked` calls fail, to drive the retry path.
#[cfg(test)]
pub static TEST_FAIL_NEXT_OPENS: AtomicU32 = AtomicU32::new(0);

/// Opens `e`'s loose file and checks its size, or says why not.
unsafe fn open_checked(e: &Entry) -> Result<HANDLE, String> {
    #[cfg(test)]
    if TEST_FAIL_NEXT_OPENS
        .fetch_update(Ordering::SeqCst, Ordering::SeqCst, |n| n.checked_sub(1))
        .is_ok()
    {
        return Err("injected test failure".into());
    }
    let h = loose::open_loose(&e.wpath, OPEN_SHARE);
    if h == INVALID_HANDLE_VALUE || h.is_null() {
        let err = GetLastError();
        return Err(format!("CreateFileW failed (error {err})"));
    }
    let mut sz: i64 = 0;
    if GetFileSizeEx(h, &mut sz) == 0 || sz != e.size as i64 {
        CloseHandle(h);
        return Err(format!("file is now {sz} bytes, manifest says {}", e.size));
    }
    Ok(h)
}

unsafe fn try_open(this: *mut c_void, out: *mut *mut Handler, path: *const PaPath) -> Open {
    trace_open(path);
    let Some(e) = find(path) else { return Open::Forward(None) };
    if e.is_broken() {
        COUNTERS.open_fallback.fetch_add(1, Ordering::Relaxed);
        return Open::Forward(None);
    }
    if !SERVE.load(Ordering::Relaxed) {
        if !e.verify_quiet() {
            COUNTERS.open_fallback.fetch_add(1, Ordering::Relaxed);
            return Open::Forward(None);
        }
        COUNTERS.open_observed.fetch_add(1, Ordering::Relaxed);
        return Open::Forward(Some(e));
    }
    if dds_gated_off(e) {
        return Open::Forward(None);
    }
    if out.is_null() {
        return Open::Forward(None);
    }
    // The file's startup check, if the verifier thread hasn't done it yet (after the gate above, so
    // a gated texture is never hashed for nothing).
    if !e.verify_quiet() {
        COUNTERS.open_fallback.fetch_add(1, Ordering::Relaxed);
        return Open::Forward(None);
    }
    let h = match open_checked(e) {
        Ok(h) => h,
        Err(why) if e.is_dds && PATHC_SERVED.load(Ordering::Acquire) => {
            // The game already loaded the staged 0.pathc, so its header for this texture is the
            // modded one: forwarding would make it read its own bytes against that header. Try
            // the open once more before giving up, and say plainly what happens if it fails.
            match open_checked(e) {
                Ok(h) => {
                    if first(&e.seen_dds_retry) {
                        crate::logf!(
                            "WARNING: texture {}: {why} after the staged 0.pathc was served; the retry opened it, serving it",
                            e.game_path()
                        );
                    }
                    h
                }
                Err(why2) => {
                    mark_broken_dds_after_pathc(e, &why, &why2);
                    return Open::Forward(None);
                }
            }
        }
        Err(why) => {
            mark_broken(e, &why);
            return Open::Forward(None);
        }
    };
    let hd = new_plain(h, e.size, this, e.node);
    if hd.is_null() {
        // Out of memory: transient, not the file's fault; this one open goes to the game.
        CloseHandle(h);
        COUNTERS.open_fallback.fetch_add(1, Ordering::Relaxed);
        return Open::Forward(None);
    }
    *out = hd;
    COUNTERS.open_served.fetch_add(1, Ordering::Relaxed);
    if first(&e.seen_open) {
        crate::logf!("serve: open {} -> loose file, {} bytes", e.game_path(), e.size);
    }
    Open::Served(out)
}

/// Observe mode, first open of an entry: what the game's own open returned for it. The handler's
/// fields are read only when its vptr is the game's `ResourceHandler_Paz` vtable.
unsafe fn log_game_open(e: &Entry, this: *mut c_void, out: *mut *mut Handler) {
    let h = if out.is_null() { core::ptr::null_mut() } else { *out };
    if h.is_null() {
        crate::logf!(
            "observe: open {} forwarded: the Package worker has no copy (null handler) [this={this:p}]",
            e.game_path()
        );
        return;
    }
    let vptr = *(h as *const usize);
    let paz = PAZ_VPTR.load(Ordering::Relaxed);
    if paz != 0 && vptr == paz {
        let g = &*h;
        crate::logf!(
            "observe: open {} forwarded: the game's handler says offset {:#x}, stored {} bytes, decoded {} bytes, flags {:#04x}; manifest file {} bytes ({}) [this={this:p}]",
            e.game_path(),
            g.offset,
            g.stored_size,
            g.orig_size,
            g.flags,
            e.size,
            if g.orig_size == e.size { "same size" } else { "DIFFERENT size" }
        );
    } else {
        crate::logf!(
            "observe: open {} forwarded (the game's handler has vptr {vptr:#x}, not ResourceHandler_Paz) [this={this:p}]",
            e.game_path()
        );
    }
}

/// slot 11 override.
///
/// # Safety
/// Called by the game through `pa::ResourceLoadWorker_Package`'s vtable with valid ABI pointers.
pub unsafe extern "system" fn hook_exists(this: *mut c_void, path: *const PaPath) -> bool {
    let e = match find_quiet(path) {
        Some(e) if !e.is_broken() => e,
        _ => return call_orig_exists(this, path),
    };
    let serve = SERVE.load(Ordering::Relaxed);
    if serve && dds_gated_off(e) {
        return call_orig_exists(this, path);
    }
    if !e.verify_quiet() {
        return call_orig_exists(this, path);
    }
    COUNTERS.exists_hit.fetch_add(1, Ordering::Relaxed);
    let logit = first(&e.seen_exists);
    if serve {
        if logit {
            // Once per entry: does the game have its own copy (a replacement) or not (a new file)?
            let game = call_orig_exists(this, path);
            quiet(|| crate::logf!("serve: exists {} = true (the game's own answer: {game})", e.game_path()));
        }
        return true;
    }
    let r = call_orig_exists(this, path);
    if logit {
        quiet(|| crate::logf!("{}: exists {}: the game says {r}", mode_word(), e.game_path()));
    }
    r
}

/// slot 12 override.
///
/// # Safety
/// Called by the game through `pa::ResourceLoadWorker_Package`'s vtable with valid ABI pointers.
pub unsafe extern "system" fn hook_size(this: *mut c_void, path: *const PaPath, out: *mut u64) -> bool {
    let e = match find_quiet(path) {
        Some(e) if !e.is_broken() => e,
        _ => return call_orig_size(this, path, out),
    };
    let serve = SERVE.load(Ordering::Relaxed);
    if serve && dds_gated_off(e) {
        return call_orig_size(this, path, out);
    }
    if !e.verify_quiet() {
        return call_orig_size(this, path, out);
    }
    COUNTERS.size_hit.fetch_add(1, Ordering::Relaxed);
    let logit = first(&e.seen_size);
    if serve && !out.is_null() {
        if logit {
            // Once per entry: the game's own decoded size, next to the size we answer.
            let mut g = u64::MAX;
            let ok = call_orig_size(this, path, &mut g);
            quiet(|| log_size(e, ok, g));
        }
        *out = e.size as u64;
        return true;
    }
    let ok = call_orig_size(this, path, out);
    if logit {
        let g = if out.is_null() { u64::MAX } else { *out };
        quiet(|| log_size(e, ok, g));
    }
    ok
}

fn log_size(e: &Entry, game_ok: bool, game: u64) {
    let theirs = if game_ok { format!("{game}") } else { "none (not in the archives)".to_string() };
    let cmp = if !game_ok {
        "a new file"
    } else if game == e.size as u64 {
        "same size"
    } else {
        "DIFFERENT size"
    };
    if SERVE.load(Ordering::Relaxed) {
        crate::logf!("serve: getFileSize {} = {} (the game's own: {theirs}; {cmp})", e.game_path(), e.size);
    } else {
        crate::logf!("observe: getFileSize {}: the game says {theirs}, manifest file {} bytes ({cmp})", e.game_path(), e.size);
    }
}

/// slot 14 override, v1: log manifest hits, always run the game's own function (RE-NOTES 7.3.7).
/// The original calls the original open directly, so a manifest path here gets the vanilla file
/// (or a clean "not found" for a file the archives don't have).
///
/// # Safety
/// Called by the game through `pa::ResourceLoadWorker_Package`'s vtable with valid ABI arguments.
#[allow(clippy::too_many_arguments)]
pub unsafe extern "system" fn hook_load_async(
    this: *mut c_void, ret: *mut c_void, path: *const PaPath, a3: usize, a4: usize, a5: usize, a6: usize, a7: usize,
    a8: usize, a9: usize, a10: usize, a11: usize, a12: usize, a13: usize, a14: usize, a15: usize,
) -> *mut c_void {
    if let Some(e) = find_quiet(path) {
        COUNTERS.async_hit.fetch_add(1, Ordering::Relaxed);
        if first(&e.seen_async) {
            quiet(|| {
                crate::logf!(
                    "slot 14 (loadResourceFileAsync) asked for manifest path {}: served vanilla (v1 does not serve slot 14)",
                    e.game_path()
                )
            });
        }
    }
    let p = ORIG_ASYNC.load(Ordering::Acquire);
    if p == 0 {
        return ret;
    }
    let f: LoadAsyncFn = core::mem::transmute(p);
    f(this, ret, path, a3, a4, a5, a6, a7, a8, a9, a10, a11, a12, a13, a14, a15)
}

unsafe fn call_orig_file_open(this: *mut c_void, out: *mut c_void, path: *const u8, size_hint: i64, mode: u32) -> *mut c_void {
    let p = ORIG_FILE_OPEN.load(Ordering::Acquire);
    if p == 0 {
        return out;
    }
    let f: FileLoaderOpenFn = core::mem::transmute(p);
    f(this, out, path, size_hint, mode)
}

unsafe fn cstr_bytes<'a>(p: *const u8) -> Option<&'a [u8]> {
    if p.is_null() {
        return None;
    }
    let mut n = 0usize;
    while n < MAX_RAW && *p.add(n) != 0 {
        n += 1;
    }
    if n == 0 || n >= MAX_RAW {
        return None;
    }
    Some(core::slice::from_raw_parts(p, n))
}

/// Decides whether `FileLoaderWindows::open` should redirect `path` to our staged `0.pathc`.
/// Returns `Some(redirect_cpath)` in serve mode for base `meta/0.pathc`, `None` otherwise.
unsafe fn decide_file_open(path: *const u8) -> Option<*const u8> {
    let raw = cstr_bytes(path)?;
    let rp = PATHC_REDIRECT.load(Ordering::Acquire);
    if rp.is_null() {
        return None;
    }
    let redir: &'static PathcRedirect = &*rp;
    if !is_base_meta_pathc(raw, redir.game_root_norm.as_deref(), None) {
        COUNTERS.pathc_other.fetch_add(1, Ordering::Relaxed);
        if try_dec_budget(&FILE_OPEN_OTHER_LOGS_LEFT) {
            crate::logf!("FileLoaderWindows::open (unmatched): \"{}\"", String::from_utf8_lossy(raw));
        }
        return None;
    }
    if !SERVE.load(Ordering::Relaxed) {
        COUNTERS.pathc_observed.fetch_add(1, Ordering::Relaxed);
        if first(&redir.seen) {
            crate::logf!(
                "observe: FileLoaderWindows::open \"{}\" forwarded (staged pathc: {}, {} bytes)",
                String::from_utf8_lossy(raw),
                redir.display,
                redir.size
            );
        }
        return None;
    }
    if DDS_CHECK_FAILED.load(Ordering::SeqCst) && !PATHC_SERVED.load(Ordering::SeqCst) {
        // A texture failed its check before the game got here: keep every texture vanilla. (Once
        // the staged file was served, a later open of 0.pathc keeps getting it, so the headers the
        // game holds never change under the textures still served.)
        COUNTERS.pathc_observed.fetch_add(1, Ordering::Relaxed);
        if first(&redir.seen) {
            crate::logf!(
                "REFUSED texture redirect: FileLoaderWindows::open \"{}\" goes to the game, because a .dds entry failed its check; every .dds entry stays forwarded to the game",
                String::from_utf8_lossy(raw)
            );
        }
        return None;
    }
    COUNTERS.pathc_redirected.fetch_add(1, Ordering::Relaxed);
    if first(&redir.seen) {
        crate::logf!(
            "serve: FileLoaderWindows::open \"{}\" -> staged pathc \"{}\" ({} bytes)",
            String::from_utf8_lossy(raw),
            redir.display,
            redir.size
        );
    }
    Some(redir.cpath.as_ptr())
}

/// `pa::FileLoaderWindows` slot 1 override: redirects base `meta/0.pathc` opens to the staged
/// `bin64\cdumm\<pathc>` file when the manifest lists one; every other path (including DLC
/// `dlc/.../meta/0.pathc`) goes straight to the original with the same arguments.
/// Sets `PATHC_SERVED = true` only when the redirected open actually succeeded (non-null `*out`);
/// if the redirect returns null, falls back to the vanilla `meta/0.pathc` open.
///
/// # Safety
/// Called by the game through `pa::FileLoaderWindows`'s vtable with valid ABI pointers.
pub unsafe extern "system" fn hook_file_open(
    this: *mut c_void,
    out: *mut c_void,
    path: *const u8,
    size_hint: i64,
    mode: u32,
) -> *mut c_void {
    match catch_unwind(AssertUnwindSafe(|| unsafe { decide_file_open(path) })) {
        Ok(Some(redir)) => {
            let ret = call_orig_file_open(this, out, redir, -1, mode);
            let ok = !out.is_null() && !(*(out as *const *mut c_void)).is_null();
            if ok {
                PATHC_SERVED.store(true, Ordering::SeqCst);
                if DDS_CHECK_FAILED.load(Ordering::SeqCst) {
                    // A texture failed its check while this open ran (see check_failed).
                    quiet(|| {
                        crate::log::line(
                            "WARNING: a .dds failed its check while the game was opening the staged 0.pathc; the redirect went ahead, so each texture that failed is forwarded to the game against the modded texture header and may look wrong until the game restarts",
                        )
                    });
                }
                ret
            } else {
                quiet(|| {
                    crate::log::line(
                        "WARNING: redirected FileLoaderWindows::open returned null; falling back to vanilla and keeping .dds entries gated",
                    )
                });
                call_orig_file_open(this, out, path, size_hint, mode)
            }
        }
        Ok(None) => call_orig_file_open(this, out, path, size_hint, mode),
        Err(_) => {
            COUNTERS.panics.fetch_add(1, Ordering::Relaxed);
            call_orig_file_open(this, out, path, size_hint, mode)
        }
    }
}
