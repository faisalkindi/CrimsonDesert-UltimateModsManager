//! The four Package-worker vtable overrides. Every hook:
//! - looks the path up in an immutable table built before patching (lock-free, no allocation);
//! - on a miss, or anything unexpected, calls the game's original function with the same arguments;
//! - never lets a panic cross into the game (catch_unwind, then the original).

use crate::handler::{new_plain, Handler, PaPath, PaStrNode};
use crate::path::{lookup_form, MAX_KEY};
use crate::win::*;
use core::ffi::c_void;
use core::sync::atomic::{AtomicBool, AtomicPtr, AtomicU32, AtomicU64, AtomicUsize, Ordering};
use std::collections::HashMap;
use std::panic::{catch_unwind, AssertUnwindSafe};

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

pub static ORIG_OPEN: AtomicUsize = AtomicUsize::new(0);
pub static ORIG_EXISTS: AtomicUsize = AtomicUsize::new(0);
pub static ORIG_SIZE: AtomicUsize = AtomicUsize::new(0);
pub static ORIG_ASYNC: AtomicUsize = AtomicUsize::new(0);

/// Serve (true) or observe-only (false). Set before patching.
pub static SERVE: AtomicBool = AtomicBool::new(true);

/// How many more open paths to log (manifest `trace_opens`); 0 = off, the normal case.
pub static TRACE_OPENS_LEFT: AtomicU32 = AtomicU32::new(0);

/// Logs the raw path the open slot was given, while the trace budget lasts.
unsafe fn trace_open(path: *const PaPath) {
    if TRACE_OPENS_LEFT.load(Ordering::Relaxed) == 0 {
        return;
    }
    if TRACE_OPENS_LEFT
        .fetch_update(Ordering::Relaxed, Ordering::Relaxed, |n| n.checked_sub(1))
        .is_err()
    {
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
    /// Game path, NUL-terminated (len excludes the NUL).
    pub key: Box<[u8]>,
    pub key_len: usize,
    /// Absolute path of the loose file, NUL-terminated UTF-16.
    pub wpath: Box<[u16]>,
    pub size: u32,
    /// Immortal string node our handlers point at (data = `key`).
    pub node: *mut PaStrNode,
    pub seen_open: AtomicBool,
    pub seen_exists: AtomicBool,
    pub seen_size: AtomicBool,
    pub seen_async: AtomicBool,
    pub seen_fail: AtomicBool,
}

unsafe impl Send for Entry {}
unsafe impl Sync for Entry {}

impl Entry {
    pub fn new(game_path: &str, file: &std::path::Path, size: u32) -> Entry {
        let mut key = game_path.as_bytes().to_vec();
        let key_len = key.len();
        key.push(0);
        let key = key.into_boxed_slice();
        let node = Box::into_raw(Box::new(PaStrNode {
            data: key.as_ptr(),
            len: key_len as i32,
            _u0c: 0,
            refcnt: i32::MIN,
            _pad: 0,
        }));
        Entry {
            key,
            key_len,
            wpath: wide(file).into_boxed_slice(),
            size,
            node,
            seen_open: AtomicBool::new(false),
            seen_exists: AtomicBool::new(false),
            seen_size: AtomicBool::new(false),
            seen_async: AtomicBool::new(false),
            seen_fail: AtomicBool::new(false),
        }
    }
    pub fn game_path(&self) -> &str {
        std::str::from_utf8(&self.key[..self.key_len]).unwrap_or("?")
    }
}

pub struct Table {
    map: HashMap<Box<[u8]>, usize>,
    pub entries: Vec<Entry>,
}

impl Table {
    pub fn new(entries: Vec<Entry>) -> Table {
        let mut map = HashMap::with_capacity(entries.len());
        for (i, e) in entries.iter().enumerate() {
            map.insert(e.key[..e.key_len].to_vec().into_boxed_slice(), i);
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

pub fn install_table(t: Table) {
    let p = Box::into_raw(Box::new(t));
    let old = TABLE.swap(p, Ordering::AcqRel);
    // Only tests ever replace a table; the old one is leaked on purpose (handlers may point into it).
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
}

pub static COUNTERS: Counters = Counters {
    open_served: AtomicU64::new(0),
    open_fallback: AtomicU64::new(0),
    open_observed: AtomicU64::new(0),
    exists_hit: AtomicU64::new(0),
    size_hit: AtomicU64::new(0),
    async_hit: AtomicU64::new(0),
    panics: AtomicU64::new(0),
};

impl Counters {
    pub fn snapshot(&self) -> [u64; 7] {
        [
            self.open_served.load(Ordering::Relaxed),
            self.open_fallback.load(Ordering::Relaxed),
            self.open_observed.load(Ordering::Relaxed),
            self.exists_hit.load(Ordering::Relaxed),
            self.size_hit.load(Ordering::Relaxed),
            self.async_hit.load(Ordering::Relaxed),
            self.panics.load(Ordering::Relaxed),
        ]
    }
}

fn first(flag: &AtomicBool) -> bool {
    !flag.swap(true, Ordering::Relaxed)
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

/// Runs `f` with the manifest entry for `path`, if any. No allocation.
unsafe fn with_entry<R>(path: *const PaPath, f: impl FnOnce(&'static Entry) -> Option<R>) -> Option<R> {
    let t = TABLE.load(Ordering::Acquire);
    if t.is_null() {
        return None;
    }
    let table: &'static Table = &*t;
    let raw = path_bytes(path)?;
    let mut buf = [0u8; MAX_KEY + 1];
    let key = lookup_form(raw, &mut buf)?;
    let e = table.get(key)?;
    f(e)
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

/// slot 3 override.
pub unsafe extern "system" fn hook_open(
    this: *mut c_void,
    out: *mut *mut Handler,
    path: *const PaPath,
    req_flags: usize,
    status: *mut u8,
) -> *mut *mut Handler {
    let served = catch_unwind(AssertUnwindSafe(|| unsafe { try_open(this, out, path) }));
    match served {
        Ok(Some(r)) => r,
        Ok(None) => call_orig_open(this, out, path, req_flags, status),
        Err(_) => {
            COUNTERS.panics.fetch_add(1, Ordering::Relaxed);
            call_orig_open(this, out, path, req_flags, status)
        }
    }
}

unsafe fn try_open(this: *mut c_void, out: *mut *mut Handler, path: *const PaPath) -> Option<*mut *mut Handler> {
    trace_open(path);
    with_entry(path, |e| {
        if !SERVE.load(Ordering::Relaxed) {
            COUNTERS.open_observed.fetch_add(1, Ordering::Relaxed);
            if first(&e.seen_open) {
                crate::logf!("observe: open {} (forwarded to the game)", e.game_path());
            }
            return None;
        }
        if out.is_null() {
            return None;
        }
        let h = CreateFileW(
            e.wpath.as_ptr(),
            GENERIC_READ,
            FILE_SHARE_READ | FILE_SHARE_DELETE,
            core::ptr::null_mut(),
            OPEN_EXISTING,
            FILE_FLAG_OVERLAPPED,
            core::ptr::null_mut(),
        );
        if h == INVALID_HANDLE_VALUE || h.is_null() {
            let err = GetLastError();
            COUNTERS.open_fallback.fetch_add(1, Ordering::Relaxed);
            if first(&e.seen_fail) {
                crate::logf!("open {}: CreateFileW failed (error {err}); the game reads its own copy", e.game_path());
            }
            return None;
        }
        let mut sz: i64 = 0;
        if GetFileSizeEx(h, &mut sz) == 0 || sz != e.size as i64 {
            CloseHandle(h);
            COUNTERS.open_fallback.fetch_add(1, Ordering::Relaxed);
            if first(&e.seen_fail) {
                crate::logf!(
                    "open {}: file is now {sz} bytes, manifest says {}; the game reads its own copy",
                    e.game_path(),
                    e.size
                );
            }
            return None;
        }
        let hd = new_plain(h, e.size, this, e.node);
        if hd.is_null() {
            CloseHandle(h);
            COUNTERS.open_fallback.fetch_add(1, Ordering::Relaxed);
            return None;
        }
        *out = hd;
        COUNTERS.open_served.fetch_add(1, Ordering::Relaxed);
        if first(&e.seen_open) {
            crate::logf!("serve: open {} -> loose file, {} bytes", e.game_path(), e.size);
        }
        Some(out)
    })
}

/// slot 11 override.
pub unsafe extern "system" fn hook_exists(this: *mut c_void, path: *const PaPath) -> bool {
    let r = catch_unwind(AssertUnwindSafe(|| unsafe {
        with_entry(path, |e| {
            COUNTERS.exists_hit.fetch_add(1, Ordering::Relaxed);
            let serve = SERVE.load(Ordering::Relaxed);
            if first(&e.seen_exists) {
                crate::logf!("{}: exists {}", if serve { "serve" } else { "observe" }, e.game_path());
            }
            if serve {
                Some(true)
            } else {
                None
            }
        })
    }));
    match r {
        Ok(Some(v)) => v,
        Ok(None) => call_orig_exists(this, path),
        Err(_) => {
            COUNTERS.panics.fetch_add(1, Ordering::Relaxed);
            call_orig_exists(this, path)
        }
    }
}

/// slot 12 override.
pub unsafe extern "system" fn hook_size(this: *mut c_void, path: *const PaPath, out: *mut u64) -> bool {
    let r = catch_unwind(AssertUnwindSafe(|| unsafe {
        with_entry(path, |e| {
            COUNTERS.size_hit.fetch_add(1, Ordering::Relaxed);
            let serve = SERVE.load(Ordering::Relaxed);
            if first(&e.seen_size) {
                crate::logf!("{}: getFileSize {} = {}", if serve { "serve" } else { "observe" }, e.game_path(), e.size);
            }
            if serve && !out.is_null() {
                *out = e.size as u64;
                Some(true)
            } else {
                None
            }
        })
    }));
    match r {
        Ok(Some(v)) => v,
        Ok(None) => call_orig_size(this, path, out),
        Err(_) => {
            COUNTERS.panics.fetch_add(1, Ordering::Relaxed);
            call_orig_size(this, path, out)
        }
    }
}

/// slot 14 override, v1: log manifest hits, always run the game's own function (RE-NOTES 7.3.7).
/// The original calls the original open directly, so a manifest path here gets the vanilla file
/// (or a clean "not found" for a file the archives don't have).
#[allow(clippy::too_many_arguments)]
pub unsafe extern "system" fn hook_load_async(
    this: *mut c_void, ret: *mut c_void, path: *const PaPath, a3: usize, a4: usize, a5: usize, a6: usize, a7: usize,
    a8: usize, a9: usize, a10: usize, a11: usize, a12: usize, a13: usize, a14: usize, a15: usize,
) -> *mut c_void {
    let _ = catch_unwind(AssertUnwindSafe(|| unsafe {
        with_entry(path, |e| {
            COUNTERS.async_hit.fetch_add(1, Ordering::Relaxed);
            if first(&e.seen_async) {
                crate::logf!("slot 14 (loadResourceFileAsync) asked for manifest path {}: served vanilla (v1 does not serve slot 14)", e.game_path());
            }
            Some(())
        })
    }));
    let p = ORIG_ASYNC.load(Ordering::Acquire);
    if p == 0 {
        return ret;
    }
    let f: LoadAsyncFn = core::mem::transmute(p);
    f(this, ret, path, a3, a4, a5, a6, a7, a8, a9, a10, a11, a12, a13, a14, a15)
}
