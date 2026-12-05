//! Native macOS Apple Silicon (ARM64) runtime plugin (`libCdummRuntime.dylib`).
//!
//! Loaded into unmodified, Apple-notarized `CrimsonDesert_Steam` via `DYLD_INSERT_LIBRARIES`
//! (permitted by the game's `allow-dyld-environment-variables` and `disable-library-validation`
//! entitlements). Mirrors the Windows plugin's fail-closed design:
//! - Runs build gate, file verification, Mach-O locator, and vtable patching synchronously in
//!   `__DATA,__mod_init_func` before `main()` starts (so early `meta/0.pathc` and table opens
//!   cannot race initialization), spawning a background thread only for the watchdog (or when an
//!   explicit `delay_ms` is set).
//! - Verifies exact `exe_size`, `LC_UUID`, and `packages/meta/0.paver` against `manifest.tsv`
//!   and `KNOWN_MACOS_BUILDS`.
//! - Locates `pa::ResourceLoadWorker_Package` and `pa::FileLoaderApple` via Itanium RTTI +
//!   ARM64 behavioural slot verification, cross-checked against the known build.
//! - Atomically swaps vtable pointers in `__DATA_CONST` via `mach_vm_protect` + CAS (with full
//!   rollback on error; plain ARM64, no PAC).
//! - Uses ARM64 `naked_asm!` trampolines for `x8` indirect-return slots (`Package::open` and
//!   `FileLoaderApple::openFile`).

#![cfg(target_os = "macos")]

use crate::logf;
use crate::loose_ident::{open_failure_reason, FileIdent};
use crate::macho::{
    self, cross_check_file_loader_macos, cross_check_macos, locate_file_loader_macos, locate_macos,
    MacBuildId, MachoImage,
};
use crate::manifest::{self, Manifest, Mode};
use crate::path::{is_base_meta_pathc_at_call, is_dds_path, is_relative_pathc, lookup_form, normalize_game_root, MAX_KEY};
use crate::pathc::validate_pathc_bytes;
use crate::sha256;
use core::ffi::{c_char, c_int, c_uint, c_void, CStr};
use core::mem::{offset_of, size_of, ManuallyDrop};
use core::sync::atomic::{AtomicBool, AtomicPtr, AtomicU32, AtomicU64, AtomicUsize, Ordering};
use std::collections::HashMap;
use std::ffi::CString;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::MetadataExt;
use std::os::unix::io::{AsRawFd, FromRawFd};
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::path::{Path, PathBuf};

// ---- Darwin / Mach / dyld / POSIX FFI (zero external crates) --------------------------------

const O_RDONLY: c_int = 0x0000;
const O_NOFOLLOW: c_int = 0x0100;
const O_CLOEXEC: c_int = 0x0100_0000;
const _SC_PAGESIZE: c_int = 29;
const VM_PROT_READ: c_int = 0x01;
const VM_PROT_WRITE: c_int = 0x02;
const VM_PROT_COPY: c_int = 0x10;
const KERN_SUCCESS: c_int = 0;

#[repr(C)]
struct DlInfo {
    dli_fname: *const c_char,
    dli_fbase: *mut c_void,
    dli_sname: *const c_char,
    dli_saddr: *mut c_void,
}

extern "C" {
    static mach_task_self_: c_uint;
    fn mach_vm_protect(
        target_task: c_uint,
        address: u64,
        size: u64,
        set_maximum: c_int,
        new_protection: c_int,
    ) -> c_int;
    fn _dyld_image_count() -> u32;
    fn _dyld_get_image_header(image_index: u32) -> *const u8;
    fn _dyld_get_image_vmaddr_slide(image_index: u32) -> isize;
    fn _dyld_get_image_name(image_index: u32) -> *const c_char;
    fn dladdr(addr: *const c_void, info: *mut DlInfo) -> c_int;
    fn sysconf(name: c_int) -> isize;
    fn open(path: *const c_char, oflag: c_int, ...) -> c_int;
    fn pread(fd: c_int, buf: *mut c_void, nbyte: usize, offset: i64) -> isize;
    fn close(fd: c_int) -> c_int;
    fn getcwd(buf: *mut c_char, size: usize) -> *mut c_char;
}

/// The working directory now, raw, into `buf`; its length, or None when `getcwd` fails.
fn live_cwd(buf: &mut [u8; 4096]) -> Option<usize> {
    // SAFETY: getcwd writes at most buf.len() bytes, NUL included, into buf.
    let p = unsafe { getcwd(buf.as_mut_ptr() as *mut c_char, buf.len()) };
    if p.is_null() {
        return None;
    }
    buf.iter().position(|&b| b == 0)
}

// ---- constructor entry point ----------------------------------------------------------------

#[used]
#[link_section = "__DATA,__mod_init_func"]
static CDUMM_MACOS_INIT: extern "C" fn() = on_dylib_load;

extern "C" fn on_dylib_load() {
    let r = catch_unwind(|| unsafe { run_init() });
    if r.is_err() {
        crate::log::line("macOS init panicked; nothing (more) patched by it");
    }
}

// ---- game structs (ARM64 Itanium ABI, verified by disassembly) ------------------------------

#[repr(C)]
pub struct PaStrNode {
    pub data: *const u8,
    pub len: i32,
    pub _u0c: i32,
    pub refcnt: i32,
    pub _pad: i32,
}

#[repr(C)]
pub struct PaPath {
    pub node: *mut PaStrNode,
}

/// Game `FileWrapper` on macOS (`0x18` bytes; verified in `FileWrapper::init` / `FileLoaderApple`).
#[repr(C)]
#[derive(Clone, Copy)]
pub struct FileWrapperMac {
    /// POSIX file descriptor (`-1` when invalid), stored as 64-bit integer.
    pub fd: isize,
    pub mode: u32,
    /// `1` = cached `size` at `+0x10` is valid (`FileLoaderApple::slot[6]` reads it directly).
    pub b0c: u8,
    /// `0` = game's `FileWrapper::close_dtor` does not close our fd; our `Handler` dtor closes it.
    pub owns: u8,
    pub b0e: u8,
    pub no_close: u8,
    pub size: u64,
}

/// Game `ResourceHandler_Paz` layout on macOS (`0x48` bytes; identical offsets to Windows).
#[repr(C)]
pub struct HandlerMac {
    pub vtbl: *const HandlerVtblMac,
    pub file: FileWrapperMac,
    pub worker: *mut c_void,
    pub path: *mut PaStrNode,
    pub offset: u32,
    pub stored_size: u32,
    pub orig_size: u32,
    pub flags: u8,
    pub _p: [u8; 3],
    pub path_hash: u32,
    pub _p2: u32,
}

const _: () = {
    assert!(size_of::<PaStrNode>() == 0x18);
    assert!(offset_of!(PaStrNode, len) == 0x08);
    assert!(offset_of!(PaStrNode, refcnt) == 0x10);
    assert!(size_of::<FileWrapperMac>() == 0x18);
    assert!(offset_of!(FileWrapperMac, mode) == 0x08);
    assert!(offset_of!(FileWrapperMac, b0c) == 0x0c);
    assert!(offset_of!(FileWrapperMac, owns) == 0x0d);
    assert!(offset_of!(FileWrapperMac, b0e) == 0x0e);
    assert!(offset_of!(FileWrapperMac, no_close) == 0x0f);
    assert!(offset_of!(FileWrapperMac, size) == 0x10);
    assert!(size_of::<HandlerMac>() == 0x48);
    assert!(offset_of!(HandlerMac, file) == 0x08);
    assert!(offset_of!(HandlerMac, worker) == 0x20);
    assert!(offset_of!(HandlerMac, path) == 0x28);
    assert!(offset_of!(HandlerMac, offset) == 0x30);
    assert!(offset_of!(HandlerMac, stored_size) == 0x34);
    assert!(offset_of!(HandlerMac, orig_size) == 0x38);
    assert!(offset_of!(HandlerMac, flags) == 0x3c);
    assert!(offset_of!(HandlerMac, path_hash) == 0x40);
};

/// Itanium C++ ABI vtable: `[offset_to_top (0), rtti (_ZTI), D1 dtor, D0 deleting dtor, getSize]`.
#[repr(C)]
pub struct HandlerVtblMac {
    pub offset_to_top: isize,
    pub rtti: AtomicPtr<c_void>,
    pub dtor_d1: unsafe extern "C" fn(*mut HandlerMac) -> *mut HandlerMac,
    pub dtor_d0: unsafe extern "C" fn(*mut HandlerMac),
    pub get_size: unsafe extern "C" fn(*const HandlerMac) -> u64,
}

#[repr(C)]
pub struct HandlerVtblStatic(pub HandlerVtblMac);
unsafe impl Sync for HandlerVtblStatic {}

static HANDLER_VTBL: HandlerVtblStatic = HandlerVtblStatic(HandlerVtblMac {
    offset_to_top: 0,
    rtti: AtomicPtr::new(core::ptr::null_mut()),
    dtor_d1: handler_dtor_d1,
    dtor_d0: handler_dtor_d0,
    get_size: handler_get_size,
});

fn handler_vptr() -> *const HandlerVtblMac {
    let base = &HANDLER_VTBL.0 as *const HandlerVtblMac as *const u8;
    unsafe { base.add(offset_of!(HandlerVtblMac, dtor_d1)) as *const HandlerVtblMac }
}

static LIVE_HANDLERS: AtomicU64 = AtomicU64::new(0);
static DESTROYED_HANDLERS: AtomicU64 = AtomicU64::new(0);

fn handler_layout() -> std::alloc::Layout {
    std::alloc::Layout::from_size_align(size_of::<HandlerMac>(), 16).unwrap()
}

fn new_plain_handler(fd: c_int, size: u32, worker: *mut c_void, path: *mut PaStrNode) -> *mut HandlerMac {
    unsafe {
        let p = std::alloc::alloc_zeroed(handler_layout()) as *mut HandlerMac;
        if p.is_null() {
            return p;
        }
        p.write(HandlerMac {
            vtbl: handler_vptr(),
            file: FileWrapperMac {
                fd: fd as isize,
                mode: 0,
                b0c: 1,
                owns: 0,
                b0e: 0,
                no_close: 0,
                size: size as u64,
            },
            worker,
            path,
            offset: 0,
            stored_size: size,
            orig_size: size,
            flags: 0,
            _p: [0; 3],
            path_hash: 0,
            _p2: 0,
        });
        LIVE_HANDLERS.fetch_add(1, Ordering::Relaxed);
        p
    }
}

unsafe fn close_handler_fd(this: *mut HandlerMac) {
    let fd = (*this).file.fd;
    if fd >= 0 {
        (*this).file.fd = -1;
        close(fd as c_int);
    }
}

unsafe extern "C" fn handler_dtor_d1(this: *mut HandlerMac) -> *mut HandlerMac {
    if !this.is_null() {
        let _ = catch_unwind(AssertUnwindSafe(|| close_handler_fd(this)));
    }
    this
}

unsafe extern "C" fn handler_dtor_d0(this: *mut HandlerMac) {
    if !this.is_null() {
        let _ = catch_unwind(AssertUnwindSafe(|| {
            close_handler_fd(this);
            std::alloc::dealloc(this as *mut u8, handler_layout());
            LIVE_HANDLERS.fetch_sub(1, Ordering::Relaxed);
            DESTROYED_HANDLERS.fetch_add(1, Ordering::Relaxed);
        }));
    }
}

unsafe extern "C" fn handler_get_size(this: *const HandlerMac) -> u64 {
    if this.is_null() {
        0
    } else {
        (*this).orig_size as u64
    }
}

// ---- verified loose files & manifest table --------------------------------------------------

/// The identity a loose file had when it was verified (see `loose_ident`). No descriptor is kept:
/// macOS allows 256 open files by default, and a big mod has more files than that.
fn ident_of(md: &std::fs::Metadata) -> FileIdent {
    FileIdent {
        dev: md.dev(),
        ino: md.ino(),
        size: md.len(),
        ctime: md.ctime(),
        ctime_nsec: md.ctime_nsec(),
    }
}

struct Entry {
    key_ptr: *const u8,
    key_len: usize,
    cpath: CString,
    size: u32,
    node: *mut PaStrNode,
    ident: FileIdent,
    is_dds: bool,
    broken: AtomicBool,
    seen_open: AtomicBool,
    seen_open_null: AtomicBool,
    seen_exists: AtomicBool,
    seen_size: AtomicBool,
    seen_fail: AtomicBool,
    seen_dds_gated: AtomicBool,
    seen_dds_retry: AtomicBool,
}

unsafe impl Send for Entry {}
unsafe impl Sync for Entry {}

impl Entry {
    fn key_bytes(&self) -> &[u8] {
        unsafe { core::slice::from_raw_parts(self.key_ptr, self.key_len) }
    }

    fn game_path(&self) -> &str {
        std::str::from_utf8(self.key_bytes()).unwrap_or("?")
    }
}

struct Table {
    map: HashMap<Box<[u8]>, usize>,
    entries: Vec<Entry>,
}

impl Table {
    fn new(entries: Vec<Entry>) -> Self {
        let mut map = HashMap::with_capacity(entries.len());
        for (i, e) in entries.iter().enumerate() {
            map.insert(e.key_bytes().to_vec().into_boxed_slice(), i);
        }
        Table { map, entries }
    }
    fn get(&self, key: &[u8]) -> Option<&Entry> {
        self.map.get(key).map(|&i| &self.entries[i])
    }
}

struct PathcRedirect {
    cpath: CString,
    display: String,
    size: u32,
    game_root_norm: Option<Box<[u8]>>,
    /// The game's working directory at init, normalised like a root. Relative `0.pathc` paths are
    /// resolved against the working directory at the time of the open; this one is used only when
    /// `getcwd` fails then (`path::is_base_meta_pathc_at_call`), because init runs before the
    /// game's `main()`, which may change directory.
    cwd_norm: Option<Box<[u8]>>,
    /// The staged 0.pathc stays open (one descriptor): the game opens it itself by path.
    _held: std::fs::File,
    seen: AtomicBool,
    /// Set once the first relative `0.pathc` path has been logged.
    relative_seen: AtomicBool,
}

unsafe impl Send for PathcRedirect {}
unsafe impl Sync for PathcRedirect {}

static TABLE: AtomicPtr<Table> = AtomicPtr::new(core::ptr::null_mut());
static PATHC_REDIRECT: AtomicPtr<PathcRedirect> = AtomicPtr::new(core::ptr::null_mut());
static PATHC_SERVED: AtomicBool = AtomicBool::new(false);
static SERVE: AtomicBool = AtomicBool::new(true);
static PAZ_VPTR: AtomicUsize = AtomicUsize::new(0);
static TRACE_OPENS_LEFT: AtomicU32 = AtomicU32::new(0);
static FILE_OPEN_OTHER_LOGS_LEFT: AtomicU32 = AtomicU32::new(16);

static ORIG_OPEN: AtomicUsize = AtomicUsize::new(0);
static ORIG_EXISTS: AtomicUsize = AtomicUsize::new(0);
static ORIG_SIZE: AtomicUsize = AtomicUsize::new(0);
static ORIG_FILE_OPEN: AtomicUsize = AtomicUsize::new(0);

static CNT_OPEN_SERVED: AtomicU64 = AtomicU64::new(0);
static CNT_OPEN_FALLBACK: AtomicU64 = AtomicU64::new(0);
static CNT_OPEN_OBSERVED: AtomicU64 = AtomicU64::new(0);
static CNT_EXISTS_HIT: AtomicU64 = AtomicU64::new(0);
static CNT_SIZE_HIT: AtomicU64 = AtomicU64::new(0);
static CNT_PATHC_REDIRECTED: AtomicU64 = AtomicU64::new(0);
static CNT_PATHC_OBSERVED: AtomicU64 = AtomicU64::new(0);
static CNT_DDS_GATED: AtomicU64 = AtomicU64::new(0);
static CNT_PANICS: AtomicU64 = AtomicU64::new(0);

// ---- vtable patching via mach_vm_protect ----------------------------------------------------

#[derive(Clone, Copy)]
struct Site {
    name: &'static str,
    slot: usize,
    addr: usize,
    original: usize,
    hook: usize,
}

unsafe fn swap_slot_mach(addr: usize, expected: usize, new: usize) -> Result<(), (bool, String)> {
    if (addr & 7) != 0 {
        return Err((false, format!("slot {addr:#x} is not 8-aligned")));
    }
    let ps = sysconf(_SC_PAGESIZE);
    let page_size = if ps > 0 { ps as usize } else { 0x4000 };
    let page = addr & !(page_size - 1);
    let mut kr = mach_vm_protect(
        mach_task_self_,
        page as u64,
        page_size as u64,
        0,
        VM_PROT_READ | VM_PROT_WRITE,
    );
    if kr != KERN_SUCCESS {
        kr = mach_vm_protect(
            mach_task_self_,
            page as u64,
            page_size as u64,
            0,
            VM_PROT_READ | VM_PROT_WRITE | VM_PROT_COPY,
        );
    }
    if kr != KERN_SUCCESS {
        return Err((false, format!("mach_vm_protect({page:#x}, RW) failed: kern_return={kr}")));
    }
    let r = AtomicUsize::from_ptr(addr as *mut usize).compare_exchange(
        expected,
        new,
        Ordering::SeqCst,
        Ordering::SeqCst,
    );
    let kr_restore = mach_vm_protect(mach_task_self_, page as u64, page_size as u64, 0, VM_PROT_READ);
    match r {
        Ok(_) if kr_restore == KERN_SUCCESS => Ok(()),
        Ok(_) => Err((true, format!("written, but restoring VM_PROT_READ at {page:#x} failed: {kr_restore}"))),
        Err(cur) => Err((false, format!("slot {addr:#x} holds {cur:#x}, expected {expected:#x}"))),
    }
}

struct PatchFailure {
    msg: String,
    left_patched: Vec<Site>,
}

unsafe fn apply_sites(sites: &[Site]) -> Result<(), PatchFailure> {
    for (i, s) in sites.iter().enumerate() {
        if let Err((written, msg)) = swap_slot_mach(s.addr, s.original, s.hook) {
            let n = if written { i + 1 } else { i };
            let mut left = Vec::new();
            for d in sites[..n].iter().rev() {
                if swap_slot_mach(d.addr, d.hook, d.original).is_err() {
                    left.push(*d);
                }
            }
            let rolled = n - left.len();
            return Err(PatchFailure {
                msg: format!(
                    "{} (slot {}): {msg} (rolled back {rolled}/{n} slot(s), {} still patched)",
                    s.name,
                    s.slot,
                    left.len()
                ),
                left_patched: left,
            });
        }
    }
    Ok(())
}

// ---- ARM64 AAPCS64 hooks (including x8 indirect-return trampolines) -------------------------

fn first(flag: &AtomicBool) -> bool {
    !flag.swap(true, Ordering::Relaxed)
}

/// Atomically decrements a bounded log/trace budget if still > 0.
/// Uses `compare_exchange_weak` so every Rust toolchain (pre- and post-1.97)
/// compiles without deprecation warnings.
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

fn quiet(f: impl FnOnce()) {
    if catch_unwind(AssertUnwindSafe(f)).is_err() {
        CNT_PANICS.fetch_add(1, Ordering::Relaxed);
    }
}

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
        while n < 4096 && *data.add(n) != 0 {
            n += 1;
        }
        n
    };
    if n == 0 || n >= 4096 {
        return None;
    }
    Some(core::slice::from_raw_parts(data, n))
}

unsafe fn find_entry(path: *const PaPath) -> Option<&'static Entry> {
    let t = TABLE.load(Ordering::Acquire);
    if t.is_null() {
        return None;
    }
    let raw = path_bytes(path)?;
    let mut buf = [0u8; MAX_KEY + 1];
    let key = lookup_form(raw, &mut buf)?;
    (*t).get(key)
}

fn dds_gated_off(e: &Entry) -> bool {
    if e.is_dds && !PATHC_SERVED.load(Ordering::Acquire) {
        CNT_DDS_GATED.fetch_add(1, Ordering::Relaxed);
        if first(&e.seen_dds_gated) {
            quiet(|| {
                logf!(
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

#[inline(never)]
unsafe fn call_orig_open(
    orig: usize,
    this: *mut c_void,
    path: *const PaPath,
    req_flags: usize,
    status: *mut u8,
    out_ptr: *mut *mut HandlerMac,
) {
    core::arch::asm!(
        "blr {orig}",
        orig = in(reg) orig,
        in("x0") this,
        in("x1") path,
        in("x2") req_flags,
        in("x3") status,
        in("x8") out_ptr,
        clobber_abi("C"),
    );
}

#[inline(never)]
unsafe fn call_orig_file_open(
    orig: usize,
    this: *mut c_void,
    path: *const c_char,
    size_hint: i64,
    mode: usize,
    out_ptr: *mut *mut c_void,
) {
    core::arch::asm!(
        "blr {orig}",
        orig = in(reg) orig,
        in("x0") this,
        in("x1") path,
        in("x2") size_hint,
        in("x3") mode,
        in("x8") out_ptr,
        clobber_abi("C"),
    );
}

/// Opens `e`'s verified loose file via POSIX `open(O_RDONLY | O_CLOEXEC | O_NOFOLLOW)` and
/// serves it only if `fstat` shows the identity it was verified with (device, inode, size and
/// change time), so a file replaced, truncated or edited since verification fails closed.
unsafe fn open_pinned(e: &Entry) -> Result<c_int, &'static str> {
    let fd = open(e.cpath.as_ptr(), O_RDONLY | O_CLOEXEC | O_NOFOLLOW);
    if fd < 0 {
        return Err("posix open < 0");
    }
    let stat_ok = {
        let probe = ManuallyDrop::new(std::fs::File::from_raw_fd(fd));
        probe
            .metadata()
            .is_ok_and(|md| md.is_file() && md.len() == e.size as u64 && ident_of(&md) == e.ident)
    };
    if !stat_ok {
        close(fd);
        return Err("file changed/replaced after verification");
    }
    Ok(fd)
}

/// ARM64 trampoline for `ResourceLoadWorker_Package::open` (slot 4):
/// moves hidden indirect-return register `x8` into `x4` and tail-calls `hook_open_inner`.
#[unsafe(naked)]
unsafe extern "C" fn hook_open_trampoline() {
    core::arch::naked_asm!(
        "mov x4, x8",
        "b {inner}",
        inner = sym hook_open_inner,
    );
}

unsafe extern "C" fn hook_open_inner(
    this: *mut c_void,
    path: *const PaPath,
    req_flags: usize,
    status: *mut u8,
    out_ptr: *mut *mut HandlerMac,
) {
    let orig = ORIG_OPEN.load(Ordering::Acquire);
    if orig == 0 {
        return;
    }
    let r = catch_unwind(AssertUnwindSafe(|| {
        if try_dec_budget(&TRACE_OPENS_LEFT) {
            if let Some(raw) = path_bytes(path) {
                logf!("trace: open \"{}\"", String::from_utf8_lossy(raw));
            }
        }
        let Some(e) = find_entry(path) else {
            call_orig_open(orig, this, path, req_flags, status, out_ptr);
            return;
        };
        if e.broken.load(Ordering::Relaxed) || out_ptr.is_null() {
            call_orig_open(orig, this, path, req_flags, status, out_ptr);
            return;
        }
        if !SERVE.load(Ordering::Relaxed) {
            call_orig_open(orig, this, path, req_flags, status, out_ptr);
            CNT_OPEN_OBSERVED.fetch_add(1, Ordering::Relaxed);
            let h = *out_ptr;
            if h.is_null() {
                if first(&e.seen_open_null) {
                    quiet(|| logf!("observe: open {} [this={:#x}] -> null", e.game_path(), this as usize));
                }
            } else if first(&e.seen_open) {
                let vptr = *(h as *const usize);
                let paz = PAZ_VPTR.load(Ordering::Relaxed);
                if paz != 0 && vptr == paz {
                    let gsz = (*h).orig_size;
                    quiet(|| {
                        logf!(
                            "observe: open {} [this={:#x}] -> game orig_size={} (ours={})",
                            e.game_path(),
                            this as usize,
                            gsz,
                            e.size
                        )
                    });
                } else {
                    quiet(|| {
                        logf!(
                            "observe: open {} [this={:#x}] -> handler vptr {vptr:#x} (ours={})",
                            e.game_path(),
                            this as usize,
                            e.size
                        )
                    });
                }
            }
            return;
        }
        if dds_gated_off(e) {
            call_orig_open(orig, this, path, req_flags, status, out_ptr);
            return;
        }
        // Serve mode: open our pinned loose file via POSIX open(O_RDONLY | O_CLOEXEC | O_NOFOLLOW)
        // and verify (st_dev, st_ino, st_size) via fstat so post-pin replacement/truncation fails closed.
        let fd = match open_pinned(e) {
            Ok(fd) => fd,
            Err(why) if e.is_dds && PATHC_SERVED.load(Ordering::Acquire) => {
                // The game already loaded the staged 0.pathc, so its header for this texture is
                // the modded one: retry once before forwarding, and warn if that fails too.
                match open_pinned(e) {
                    Ok(fd) => {
                        if first(&e.seen_dds_retry) {
                            quiet(|| {
                                logf!(
                                    "WARNING: texture {}: {why} after the staged 0.pathc was served; the retry opened it, serving it",
                                    e.game_path()
                                )
                            });
                        }
                        fd
                    }
                    Err(why2) => {
                        e.broken.store(true, Ordering::Relaxed);
                        CNT_OPEN_FALLBACK.fetch_add(1, Ordering::Relaxed);
                        if first(&e.seen_fail) {
                            quiet(|| {
                                logf!(
                                    "WARNING: texture {} can't be served after the staged 0.pathc was loaded ({why}; retry: {why2}); forwarding it to the game, which will read its own copy against the modded texture header, so this texture may look wrong until the game restarts",
                                    e.game_path()
                                )
                            });
                        }
                        call_orig_open(orig, this, path, req_flags, status, out_ptr);
                        return;
                    }
                }
            }
            Err(why) => {
                e.broken.store(true, Ordering::Relaxed);
                CNT_OPEN_FALLBACK.fetch_add(1, Ordering::Relaxed);
                if first(&e.seen_fail) {
                    quiet(|| logf!("serve: open {} FAILED ({why}); forwarding to game", e.game_path()));
                }
                call_orig_open(orig, this, path, req_flags, status, out_ptr);
                return;
            }
        };
        let h = new_plain_handler(fd, e.size, this, e.node);
        if h.is_null() {
            close(fd);
            CNT_OPEN_FALLBACK.fetch_add(1, Ordering::Relaxed);
            call_orig_open(orig, this, path, req_flags, status, out_ptr);
            return;
        }
        *out_ptr = h;
        CNT_OPEN_SERVED.fetch_add(1, Ordering::Relaxed);
        if first(&e.seen_open) {
            quiet(|| {
                logf!(
                    "serve: open {} [this={:#x}] -> loose file, {} bytes",
                    e.game_path(),
                    this as usize,
                    e.size
                )
            });
        }
    }));
    if r.is_err() {
        CNT_PANICS.fetch_add(1, Ordering::Relaxed);
        call_orig_open(orig, this, path, req_flags, status, out_ptr);
    }
}

unsafe extern "C" fn hook_exists(this: *mut c_void, path: *const PaPath) -> bool {
    let orig_addr = ORIG_EXISTS.load(Ordering::Acquire);
    if orig_addr == 0 {
        return false;
    }
    let orig: unsafe extern "C" fn(*mut c_void, *const PaPath) -> bool = core::mem::transmute(orig_addr);
    let r = catch_unwind(AssertUnwindSafe(|| {
        if let Some(e) = find_entry(path) {
            if !e.broken.load(Ordering::Relaxed) {
                let serve = SERVE.load(Ordering::Relaxed);
                if serve && dds_gated_off(e) {
                    return orig(this, path);
                }
                CNT_EXISTS_HIT.fetch_add(1, Ordering::Relaxed);
                if serve {
                    if first(&e.seen_exists) {
                        quiet(|| logf!("serve: exists {} -> true", e.game_path()));
                    }
                    return true;
                }
                let got = orig(this, path);
                if first(&e.seen_exists) {
                    quiet(|| logf!("observe: exists {} -> {got}", e.game_path()));
                }
                return got;
            }
        }
        orig(this, path)
    }));
    match r {
        Ok(v) => v,
        Err(_) => {
            CNT_PANICS.fetch_add(1, Ordering::Relaxed);
            orig(this, path)
        }
    }
}

unsafe extern "C" fn hook_size(this: *mut c_void, path: *const PaPath, out_size: *mut u64) -> bool {
    let orig_addr = ORIG_SIZE.load(Ordering::Acquire);
    if orig_addr == 0 {
        return false;
    }
    let orig: unsafe extern "C" fn(*mut c_void, *const PaPath, *mut u64) -> bool = core::mem::transmute(orig_addr);
    let r = catch_unwind(AssertUnwindSafe(|| {
        if let Some(e) = find_entry(path) {
            if !e.broken.load(Ordering::Relaxed) {
                let serve = SERVE.load(Ordering::Relaxed);
                if serve && dds_gated_off(e) {
                    return orig(this, path, out_size);
                }
                CNT_SIZE_HIT.fetch_add(1, Ordering::Relaxed);
                if serve && !out_size.is_null() {
                    *out_size = e.size as u64;
                    if first(&e.seen_size) {
                        quiet(|| logf!("serve: getFileSize {} -> {}", e.game_path(), e.size));
                    }
                    return true;
                }
                let got = orig(this, path, out_size);
                if first(&e.seen_size) {
                    let gsz = if got && !out_size.is_null() { *out_size } else { 0 };
                    quiet(|| logf!("observe: getFileSize {} -> {got} ({gsz}, ours={})", e.game_path(), e.size));
                }
                return got;
            }
        }
        orig(this, path, out_size)
    }));
    match r {
        Ok(v) => v,
        Err(_) => {
            CNT_PANICS.fetch_add(1, Ordering::Relaxed);
            orig(this, path, out_size)
        }
    }
}

/// ARM64 trampoline for `FileLoaderApple::openFile` (slot 2):
/// moves hidden indirect-return register `x8` into `x4` and tail-calls `hook_file_open_inner`.
#[unsafe(naked)]
unsafe extern "C" fn hook_file_open_trampoline() {
    core::arch::naked_asm!(
        "mov x4, x8",
        "b {inner}",
        inner = sym hook_file_open_inner,
    );
}

unsafe extern "C" fn hook_file_open_inner(
    this: *mut c_void,
    path: *const c_char,
    size_hint: i64,
    mode: usize,
    out_ptr: *mut *mut c_void,
) {
    let orig = ORIG_FILE_OPEN.load(Ordering::Acquire);
    if orig == 0 {
        return;
    }
    let r = catch_unwind(AssertUnwindSafe(|| {
        let redir_ptr = PATHC_REDIRECT.load(Ordering::Acquire);
        if redir_ptr.is_null() || path.is_null() {
            call_orig_file_open(orig, this, path, size_hint, mode, out_ptr);
            return;
        }
        let redir = &*redir_ptr;
        let raw = CStr::from_ptr(path).to_bytes();
        let is_base = is_base_meta_pathc_at_call(
            raw,
            redir.game_root_norm.as_deref(),
            redir.cwd_norm.as_deref(),
            live_cwd,
        );
        if is_relative_pathc(raw) && first(&redir.relative_seen) {
            // Which form the game uses on macOS hasn't been seen yet: log the first relative one
            // with both working directories, so a tester's runtime.log answers it.
            let mut buf = [0u8; 4096];
            let now = live_cwd(&mut buf)
                .map(|n| String::from_utf8_lossy(&buf[..n]).into_owned())
                .unwrap_or_else(|| "<getcwd failed>".to_string());
            let at_init = redir
                .cwd_norm
                .as_deref()
                .map(|c| String::from_utf8_lossy(c).into_owned())
                .unwrap_or_else(|| "<unknown>".to_string());
            quiet(|| {
                logf!(
                    "FileLoaderApple::openFile relative pathc \"{}\": cwd now \"{}\", at init \"{}\" (normalised); base meta/0.pathc: {}",
                    String::from_utf8_lossy(raw),
                    now,
                    at_init,
                    if is_base { "yes" } else { "no" }
                )
            });
        }
        if !is_base {
            if raw.windows(6).any(|w| w.eq_ignore_ascii_case(b".pathc"))
                && try_dec_budget(&FILE_OPEN_OTHER_LOGS_LEFT)
            {
                quiet(|| {
                    logf!(
                        "FileLoaderApple::openFile non-base pathc left untouched: \"{}\"",
                        String::from_utf8_lossy(raw)
                    )
                });
            }
            call_orig_file_open(orig, this, path, size_hint, mode, out_ptr);
            return;
        }
        if !SERVE.load(Ordering::Relaxed) {
            call_orig_file_open(orig, this, path, size_hint, mode, out_ptr);
            CNT_PATHC_OBSERVED.fetch_add(1, Ordering::Relaxed);
            if first(&redir.seen) {
                quiet(|| {
                    logf!(
                        "observe: FileLoaderApple::openFile \"{}\" (would redirect to {}, {} bytes)",
                        String::from_utf8_lossy(raw),
                        redir.display,
                        redir.size
                    )
                });
            }
            return;
        }
        // Redirect to staged cdumm/0.pathc with size_hint = -1 so FileLoaderApple stats the staged file.
        call_orig_file_open(orig, this, redir.cpath.as_ptr(), -1, mode, out_ptr);
        let ok = !out_ptr.is_null() && !(*out_ptr).is_null();
        if ok {
            PATHC_SERVED.store(true, Ordering::Release);
            CNT_PATHC_REDIRECTED.fetch_add(1, Ordering::Relaxed);
            if first(&redir.seen) {
                quiet(|| {
                    logf!(
                        "serve: FileLoaderApple::openFile \"{}\" -> {} ({} bytes)",
                        String::from_utf8_lossy(raw),
                        redir.display,
                        redir.size
                    )
                });
            }
        } else {
            quiet(|| {
                logf!(
                    "serve: FileLoaderApple::openFile redirect to {} returned null; falling back to vanilla",
                    redir.display
                )
            });
            call_orig_file_open(orig, this, path, size_hint, mode, out_ptr);
        }
    }));
    if r.is_err() {
        CNT_PANICS.fetch_add(1, Ordering::Relaxed);
        call_orig_file_open(orig, this, path, size_hint, mode, out_ptr);
    }
}

// ---- startup pipeline -----------------------------------------------------------------------

fn cpath_of(p: &Path) -> Result<CString, String> {
    CString::new(p.as_os_str().as_bytes()).map_err(|_| format!("path contains NUL: {}", p.display()))
}

/// Reads the exact bytes of an already-opened POSIX fd via `pread` up to `max_bytes + 1` so
/// verification reads the exact pinned inode with zero pathname TOCTOU.
fn read_all_from_fd(fd: c_int, max_bytes: usize) -> Result<Vec<u8>, String> {
    let mut out = Vec::new();
    let mut chunk = [0u8; 65536];
    let mut off: i64 = 0;
    loop {
        let n = unsafe { pread(fd, chunk.as_mut_ptr() as *mut c_void, chunk.len(), off) };
        if n < 0 {
            return Err(format!("pread(fd={fd}) failed at offset {off}"));
        }
        if n == 0 {
            break;
        }
        let nu = n as usize;
        if out.len().saturating_add(nu) > max_bytes {
            return Err(format!("file exceeds maximum verified size ({max_bytes} bytes)"));
        }
        out.extend_from_slice(&chunk[..nu]);
        off += n as i64;
    }
    Ok(out)
}

/// Streams an already-opened POSIX fd via `pread` in 64 KiB chunks into SHA-256 without
/// buffering the entire file in RAM (zero pathname TOCTOU, zero multi-GiB allocation).
fn stream_sha256_from_fd(fd: c_int, max_bytes: u64) -> Result<(u64, [u8; 32]), String> {
    let mut hasher = sha256::Sha256::new();
    let mut chunk = [0u8; 65536];
    let mut total: u64 = 0;
    loop {
        let n = unsafe { pread(fd, chunk.as_mut_ptr() as *mut c_void, chunk.len(), total as i64) };
        if n < 0 {
            return Err(format!("pread(fd={fd}) failed at offset {total}"));
        }
        if n == 0 {
            break;
        }
        let nu = n as u64;
        total = total.saturating_add(nu);
        if total > max_bytes {
            return Err(format!("file exceeds maximum verified size ({max_bytes} bytes)"));
        }
        hasher.update(&chunk[..n as usize]);
    }
    Ok((total, hasher.finish()))
}

/// `open(O_RDONLY | O_CLOEXEC | O_NOFOLLOW)`, naming the real reason on failure.
fn open_nofollow(cp: &CString, path: &Path, what: &str) -> Result<std::fs::File, String> {
    let fd = unsafe { open(cp.as_ptr(), O_RDONLY | O_CLOEXEC | O_NOFOLLOW) };
    if fd < 0 {
        let errno = std::io::Error::last_os_error().raw_os_error();
        return Err(format!("cannot open {what}{}: {}", path.display(), open_failure_reason(errno)));
    }
    Ok(unsafe { std::fs::File::from_raw_fd(fd) })
}

/// Verifies a loose file (regular file, size, sha256) and returns the identity it had, closing
/// it again: nothing stays open per file (see `loose_ident`).
fn pin_and_verify(path: &Path, expected_size: u32, expected_sha: Option<[u8; 32]>) -> Result<(FileIdent, CString), String> {
    let cp = cpath_of(path)?;
    let file = open_nofollow(&cp, path, "")?;
    let md = file.metadata().map_err(|e| format!("fstat({}) failed: {e}", path.display()))?;
    if !md.is_file() {
        return Err(format!("{} is not a regular file", path.display()));
    }
    if md.len() != expected_size as u64 {
        return Err(format!(
            "size mismatch on {}: disk={} manifest={}",
            path.display(),
            md.len(),
            expected_size
        ));
    }
    if let Some(want) = expected_sha {
        let (read_len, got) = stream_sha256_from_fd(file.as_raw_fd(), expected_size as u64)?;
        if read_len != expected_size as u64 {
            return Err(format!(
                "size changed during read on {}: read={} manifest={}",
                path.display(),
                read_len,
                expected_size
            ));
        }
        if got != want {
            return Err(format!("sha256 mismatch on {}", path.display()));
        }
    }
    // The identity must be the same after reading as before, or the bytes just hashed may not be
    // the bytes a later open serves.
    let md_after = file.metadata().map_err(|e| format!("fstat({}) failed: {e}", path.display()))?;
    let ident = ident_of(&md);
    if ident_of(&md_after) != ident {
        return Err(format!("{} changed while it was being verified", path.display()));
    }
    drop(file);
    Ok((ident, cp))
}

fn check_staged_pathc(m: &Manifest, cdumm_dir: &Path, packages_root: &Path) -> Result<Option<PathcRedirect>, String> {
    let Some(rel) = &m.header.pathc else {
        return Ok(None);
    };
    let want_sha = m.header.pathc_sha256.ok_or("manifest has pathc without pathc_sha256")?;
    let want_vanilla_sha = m
        .header
        .pathc_vanilla_sha256
        .ok_or("manifest has pathc without pathc_vanilla_sha256")?;

    let vanilla_path = packages_root.join("meta").join("0.pathc");
    let got_vanilla = sha256::file_digest(&vanilla_path)
        .map_err(|e| format!("cannot read vanilla {}: {e}", vanilla_path.display()))?;
    if got_vanilla != want_vanilla_sha {
        return Err(format!(
            "vanilla {} sha256 mismatch (game updated since manifest was built)",
            vanilla_path.display()
        ));
    }

    let staged_path = cdumm_dir.join(rel.replace('\\', "/"));
    let cp = cpath_of(&staged_path)?;
    let file = open_nofollow(&cp, &staged_path, "staged pathc ")?;
    let md = file
        .metadata()
        .map_err(|e| format!("fstat({}) failed: {e}", staged_path.display()))?;
    if !md.is_file() {
        return Err(format!("staged pathc {} is not a regular file", staged_path.display()));
    }
    // Cap staged 0.pathc at 128 MiB (vanilla is ~7.6 MiB) and read directly from the held fd.
    let data = read_all_from_fd(file.as_raw_fd(), 128 * 1024 * 1024)?;
    validate_pathc_bytes(&data).map_err(|e| format!("staged pathc invalid: {e}"))?;
    let got_sha = sha256::digest(&data);
    if got_sha != want_sha {
        return Err(format!("staged pathc {} sha256 mismatch", staged_path.display()));
    }
    Ok(Some(PathcRedirect {
        cpath: cp,
        display: staged_path.display().to_string(),
        size: data.len() as u32,
        game_root_norm: Some(normalize_game_root(packages_root).into_boxed_slice()),
        cwd_norm: std::env::current_dir().ok().map(|d| normalize_game_root(&d).into_boxed_slice()),
        _held: file,
        seen: AtomicBool::new(false),
        relative_seen: AtomicBool::new(false),
    }))
}

/// dyld index of the main executable, found by Mach-O type (see `macho::main_executable_index`).
unsafe fn main_image_index() -> Option<u32> {
    let n = _dyld_image_count();
    let images = (0..n).map(|i| {
        let h = _dyld_get_image_header(i);
        if h.is_null() {
            (0, 0)
        } else {
            // mach_header_64: magic at +0, filetype at +12.
            (
                core::ptr::read_unaligned(h as *const u32),
                core::ptr::read_unaligned(h.add(12) as *const u32),
            )
        }
    });
    macho::main_executable_index(images).map(|i| i as u32)
}

unsafe fn run_init() {
    // 1. Only run inside CrimsonDesert_Steam (skip any helper subprocess). Image 0 is our own
    //    dylib while this initializer runs, so find the main executable by type.
    let Some(main_idx) = main_image_index() else { return };
    let img_name_ptr = _dyld_get_image_name(main_idx);
    if img_name_ptr.is_null() {
        return;
    }
    let exe_str = CStr::from_ptr(img_name_ptr).to_string_lossy().into_owned();
    let exe_path = PathBuf::from(&exe_str);
    let exe_base = exe_path
        .file_name()
        .and_then(|s| s.to_str())
        .unwrap_or("")
        .to_ascii_lowercase();
    if !exe_base.contains("crimsondesert") {
        return;
    }

    // 2. Locate our own dylib -> cdumm/ -> packages/.
    let mut dl: DlInfo = core::mem::zeroed();
    if dladdr(on_dylib_load as *const c_void, &mut dl) == 0 || dl.dli_fname.is_null() {
        return;
    }
    let dylib_path = PathBuf::from(CStr::from_ptr(dl.dli_fname).to_string_lossy().into_owned());
    let Some(cdumm_dir) = dylib_path.parent().map(Path::to_path_buf) else { return };
    let Some(packages_root) = cdumm_dir.parent().map(Path::to_path_buf) else { return };
    let manifest_path = cdumm_dir.join("manifest.tsv");
    if !manifest_path.is_file() {
        return;
    }
    let _ = crate::log::init(&cdumm_dir.join("runtime.log"));
    logf!("{} (macOS ARM64) starting; exe={} dylib={}", crate::build_identity(), exe_path.display(), dylib_path.display());
    logf!("main executable is dyld image {} of {}", main_idx, _dyld_image_count());

    // 3. Parse manifest.tsv.
    let raw_manifest = match std::fs::read_to_string(&manifest_path) {
        Ok(s) => s,
        Err(e) => {
            logf!("REFUSED: cannot read {}: {e}", manifest_path.display());
            return;
        }
    };
    let manifest = match manifest::parse(&raw_manifest) {
        Ok(m) => m,
        Err(e) => {
            logf!("REFUSED: manifest parse failed: {e}");
            return;
        }
    };
    for (ln, why) in &manifest.rejected {
        logf!("manifest line {ln} dropped: {why}");
    }

    // 4. Build gate (exe_size + LC_UUID + packages/meta/0.paver).
    let exe_size = match std::fs::metadata(&exe_path) {
        Ok(md) => md.len(),
        Err(e) => {
            logf!("REFUSED: cannot stat {}: {e}", exe_path.display());
            return;
        }
    };
    let hdr_ptr = _dyld_get_image_header(main_idx);
    let slide = _dyld_get_image_vmaddr_slide(main_idx);
    let img = match MachoImage::from_live_memory(hdr_ptr, slide) {
        Ok(i) => i,
        Err(e) => {
            logf!("REFUSED: Mach-O header parse failed: {e}");
            return;
        }
    };
    let paver_path = packages_root.join("meta").join("0.paver");
    let paver = match std::fs::read(&paver_path) {
        Ok(b) if !b.is_empty() => b,
        Ok(_) => {
            logf!("REFUSED: {} is empty", paver_path.display());
            return;
        }
        Err(e) => {
            logf!("REFUSED: cannot read {}: {e}", paver_path.display());
            return;
        }
    };
    let running_id = MacBuildId { exe_size, uuid: img.hdr.uuid, paver };
    let known = match macho::check_macos_build(&manifest.header, &running_id) {
        Ok(k) => k,
        Err(e) => {
            logf!("REFUSED: build gate: {e}");
            return;
        }
    };
    logf!("build gate OK: {} (slide={:#x})", known.name, slide);

    // 5. Stage 0.pathc validation + fail-closed .dds drop policy.
    let mut pathc_redir = if manifest.dds_rejected > 0 {
        logf!(
            "WARNING: {} .dds manifest line(s) rejected; dropping all .dds entries and disabling 0.pathc redirect",
            manifest.dds_rejected
        );
        None
    } else {
        match check_staged_pathc(&manifest, &cdumm_dir, &packages_root) {
            Ok(r) => r,
            Err(e) => {
                logf!("REFUSED: staged 0.pathc invalid ({e})");
                return;
            }
        }
    };

    // 6. Verify every loose file and record its identity (nothing stays open per file).
    let files_dir = cdumm_dir.join("files");
    let mut entries = Vec::new();
    let mut dds_failed = false;
    for l in &manifest.lines {
        let is_dds = is_dds_path(&l.game_path);
        if is_dds && pathc_redir.is_none() {
            continue;
        }
        let disk = files_dir.join(l.rel_path.replace('\\', "/"));
        match pin_and_verify(&disk, l.size, l.sha256) {
            Ok((ident, cpath)) => {
                let mut key = l.game_path.as_bytes().to_vec();
                let key_len = key.len();
                key.push(0);
                // Leak key before capturing data pointer so PaStrNode provenance stays valid forever.
                let key_ptr = Box::into_raw(key.into_boxed_slice()) as *const u8;
                let node = Box::into_raw(Box::new(PaStrNode {
                    data: key_ptr,
                    len: key_len as i32,
                    _u0c: 0,
                    refcnt: i32::MIN,
                    _pad: 0,
                }));
                entries.push(Entry {
                    key_ptr,
                    key_len,
                    cpath,
                    size: l.size,
                    node,
                    ident,
                    is_dds,
                    broken: AtomicBool::new(false),
                    seen_open: AtomicBool::new(false),
                    seen_open_null: AtomicBool::new(false),
                    seen_exists: AtomicBool::new(false),
                    seen_size: AtomicBool::new(false),
                    seen_fail: AtomicBool::new(false),
                    seen_dds_gated: AtomicBool::new(false),
                    seen_dds_retry: AtomicBool::new(false),
                });
            }
            Err(e) => {
                logf!("manifest line {} ({}) dropped: {e}", l.line_no, l.game_path);
                if is_dds {
                    dds_failed = true;
                }
            }
        }
    }
    if dds_failed {
        logf!("WARNING: a .dds file failed verification; dropping all .dds entries and disabling 0.pathc redirect");
        entries.retain(|e| !e.is_dds);
        pathc_redir = None;
    }
    if entries.is_empty() && pathc_redir.is_none() {
        logf!("no verified entries to serve; exiting cleanly without patching");
        return;
    }

    // 7. Locate vtables + cross-check against KnownMacBuild (synchronously before main() starts).
    let loc = match locate_macos(&img) {
        Ok(l) => l,
        Err(e) => {
            logf!("REFUSED: Package locator failed: {e}");
            return;
        }
    };
    if let Err(e) = cross_check_macos(&loc, known) {
        logf!("REFUSED: Package cross-check failed: {e}");
        return;
    }
    let fl_loc = if pathc_redir.is_some() {
        match locate_file_loader_macos(&img) {
            Ok(fl) => match cross_check_file_loader_macos(&fl, known) {
                Ok(()) => Some(fl),
                Err(e) => {
                    logf!("REFUSED: FileLoaderApple cross-check failed: {e}");
                    return;
                }
            },
            Err(e) => {
                logf!("REFUSED: FileLoaderApple locator failed: {e}");
                return;
            }
        }
    } else {
        None
    };

    // 8. Install state and atomically patch vtables.
    if let Some(ref hp) = loc.handler_paz {
        let zti_va = img.live_text_base.wrapping_add(hp.zti_rva as u64) as *mut c_void;
        HANDLER_VTBL.0.rtti.store(zti_va, Ordering::Release);
        PAZ_VPTR.store(img.live_text_base.wrapping_add(hp.vtable_rva as u64) as usize, Ordering::Release);
    }
    SERVE.store(manifest.header.mode == Mode::Serve, Ordering::Release);
    TRACE_OPENS_LEFT.store(manifest.header.trace_opens, Ordering::Relaxed);
    TABLE.store(Box::into_raw(Box::new(Table::new(entries))), Ordering::Release);
    if let Some(redir) = pathc_redir {
        PATHC_REDIRECT.store(Box::into_raw(Box::new(redir)), Ordering::Release);
    }

    let pkg_vt = img.live_text_base.wrapping_add(loc.package.vtable_rva as u64) as usize;
    let s = loc.slots;
    ORIG_OPEN.store(loc.package.entries[s.open] as usize, Ordering::Release);
    ORIG_EXISTS.store(loc.package.entries[s.exists] as usize, Ordering::Release);
    ORIG_SIZE.store(loc.package.entries[s.size] as usize, Ordering::Release);

    let mut sites = vec![
        Site {
            name: "Package::open",
            slot: s.open,
            addr: pkg_vt + s.open * 8,
            original: loc.package.entries[s.open] as usize,
            hook: hook_open_trampoline as *const () as usize,
        },
        Site {
            name: "Package::exists",
            slot: s.exists,
            addr: pkg_vt + s.exists * 8,
            original: loc.package.entries[s.exists] as usize,
            hook: hook_exists as *const () as usize,
        },
        Site {
            name: "Package::getFileSize",
            slot: s.size,
            addr: pkg_vt + s.size * 8,
            original: loc.package.entries[s.size] as usize,
            hook: hook_size as *const () as usize,
        },
    ];
    if let Some(ref fl) = fl_loc {
        let fl_vt = img.live_text_base.wrapping_add(fl.class.vtable_rva as u64) as usize;
        ORIG_FILE_OPEN.store(fl.class.entries[fl.open_slot] as usize, Ordering::Release);
        sites.push(Site {
            name: "FileLoaderApple::openFile",
            slot: fl.open_slot,
            addr: fl_vt + fl.open_slot * 8,
            original: fl.class.entries[fl.open_slot] as usize,
            hook: hook_file_open_trampoline as *const () as usize,
        });
    }

    let mode_str = if manifest.header.mode == Mode::Serve { "serve" } else { "observe" };
    let delay_ms = manifest.header.delay_ms;
    if delay_ms > 0 {
        let _ = std::thread::Builder::new().name("cdumm-runtime-delayed".into()).spawn(move || {
            let r = catch_unwind(AssertUnwindSafe(move || {
                std::thread::sleep(std::time::Duration::from_millis(delay_ms as u64));
                finish_patch_and_watch(sites, mode_str);
            }));
            if r.is_err() {
                crate::log::line("macOS delayed init thread panicked");
            }
        });
        return;
    }

    match apply_sites(&sites) {
        Ok(()) => {
            logf!("PATCHED {} vtable slot(s) in {mode_str} mode", sites.len());
            spawn_watchdog(sites);
        }
        Err(pf) if pf.left_patched.is_empty() => {
            SERVE.store(false, Ordering::Release);
            logf!("REFUSED: vtable patch failed: {}", pf.msg);
        }
        Err(pf) => {
            SERVE.store(false, Ordering::Release);
            logf!("WARNING: vtable patch failed part-way (serving disabled): {}", pf.msg);
            spawn_watchdog(pf.left_patched);
        }
    }
}

unsafe fn finish_patch_and_watch(sites: Vec<Site>, mode_str: &'static str) {
    match apply_sites(&sites) {
        Ok(()) => {
            logf!("PATCHED {} vtable slot(s) in {mode_str} mode", sites.len());
            watchdog_loop(sites);
        }
        Err(pf) if pf.left_patched.is_empty() => {
            SERVE.store(false, Ordering::Release);
            logf!("REFUSED: vtable patch failed: {}", pf.msg);
        }
        Err(pf) => {
            SERVE.store(false, Ordering::Release);
            logf!("WARNING: vtable patch failed part-way (serving disabled): {}", pf.msg);
            watchdog_loop(pf.left_patched);
        }
    }
}

fn spawn_watchdog(sites: Vec<Site>) {
    let _ = std::thread::Builder::new().name("cdumm-runtime-watchdog".into()).spawn(move || {
        let r = catch_unwind(AssertUnwindSafe(move || unsafe { watchdog_loop(sites) }));
        if r.is_err() {
            crate::log::line("macOS watchdog thread panicked");
        }
    });
}

/// Watchdog loop: reports each rewritten vtable slot once and logs stats only when counters change.
unsafe fn watchdog_loop(sites: Vec<Site>) {
    let mut reported = vec![false; sites.len()];
    let mut last_snap = (u64::MAX, 0u64, 0u64, 0u64, 0u64, 0u64, 0u64, 0u64, 0u64, 0u64, 0u64);
    loop {
        std::thread::sleep(std::time::Duration::from_secs(10));
        for (i, site) in sites.iter().enumerate() {
            let cur = AtomicUsize::from_ptr(site.addr as *mut usize).load(Ordering::Acquire);
            if cur != site.hook && !reported[i] {
                reported[i] = true;
                logf!("WATCHDOG WARNING: {} slot {} changed to {:#x}", site.name, site.slot, cur);
            }
        }
        let snap = (
            CNT_OPEN_SERVED.load(Ordering::Relaxed),
            CNT_OPEN_FALLBACK.load(Ordering::Relaxed),
            CNT_OPEN_OBSERVED.load(Ordering::Relaxed),
            CNT_EXISTS_HIT.load(Ordering::Relaxed),
            CNT_SIZE_HIT.load(Ordering::Relaxed),
            CNT_PATHC_REDIRECTED.load(Ordering::Relaxed),
            CNT_PATHC_OBSERVED.load(Ordering::Relaxed),
            CNT_DDS_GATED.load(Ordering::Relaxed),
            LIVE_HANDLERS.load(Ordering::Relaxed),
            DESTROYED_HANDLERS.load(Ordering::Relaxed),
            CNT_PANICS.load(Ordering::Relaxed),
        );
        if snap != last_snap {
            last_snap = snap;
            logf!(
                "stats: open served={} fallback={} observed={} | exists={} size={} | pathc redir={} obs={} dds_gated={} | live_handlers={} destroyed={} panics={}",
                snap.0, snap.1, snap.2, snap.3, snap.4, snap.5, snap.6, snap.7, snap.8, snap.9, snap.10,
            );
        }
    }
}
