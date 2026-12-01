//! The game-side objects the hooks touch (RE-NOTES 2.1/2.2, 7.2), and our own resource handler.
//!
//! Our handler has the byte layout of the game's `pa::ResourceHandler_Paz` (0x48 bytes) describing a
//! plain entry: offset 0, stored = original size = file size, flags 0 (no compression, no crypto),
//! and our own file HANDLE. The game's submit/read code (worker slot 13 -> FileLoader read) then reads
//! `[0, size)` from that handle itself. Only its two virtuals are ours: the deleting destructor (closes
//! our handle, frees our memory) and getSize.

use crate::win::{CloseHandle, HANDLE, INVALID_HANDLE_VALUE};
use core::ffi::c_void;
use core::mem::{offset_of, size_of};
use core::sync::atomic::{AtomicPtr, AtomicU64, Ordering};

/// The game's refcounted narrow string node. A negative refcount means immortal: the game's
/// RefPtr code skips refcounting it (`test eax,eax; js`).
#[repr(C)]
pub struct PaStrNode {
    pub data: *const u8,
    pub len: i32,
    pub _u0c: i32,
    pub refcnt: i32,
    pub _pad: i32,
}

/// What the worker slots receive: a pointer to a PaStrNode pointer.
#[repr(C)]
pub struct PaPath {
    pub node: *mut PaStrNode,
}

/// The game's file object (copied into every handler at +0x08).
#[repr(C)]
#[derive(Clone, Copy)]
pub struct FileWrapper {
    pub h: HANDLE,
    pub mode: u32,
    pub b0c: u8,
    /// 1 = the game's close (0x15d0980) would CloseHandle. Ours is 0: we close it ourselves.
    pub owns: u8,
    pub b0e: u8,
    /// Non-zero = the game's close never CloseHandles.
    pub no_close: u8,
    /// Reads are range-checked against this (0x15cfeb0).
    pub size: u64,
}

#[repr(C)]
pub struct Handler {
    pub vtbl: *const HandlerVtbl,
    pub file: FileWrapper,
    pub worker: *mut c_void,
    pub path: *mut PaStrNode,
    pub offset: u32,
    pub stored_size: u32,
    pub orig_size: u32,
    /// Low nibble compression type, high nibble crypto type. 0 = plain.
    pub flags: u8,
    pub _p: [u8; 3],
    pub path_hash: u32,
    pub _p2: u32,
}

const _: () = {
    assert!(size_of::<PaStrNode>() == 0x18);
    assert!(offset_of!(PaStrNode, len) == 0x08);
    assert!(offset_of!(PaStrNode, refcnt) == 0x10);
    assert!(size_of::<FileWrapper>() == 0x18);
    assert!(offset_of!(FileWrapper, mode) == 0x08);
    assert!(offset_of!(FileWrapper, b0c) == 0x0c);
    assert!(offset_of!(FileWrapper, owns) == 0x0d);
    assert!(offset_of!(FileWrapper, b0e) == 0x0e);
    assert!(offset_of!(FileWrapper, no_close) == 0x0f);
    assert!(offset_of!(FileWrapper, size) == 0x10);
    assert!(size_of::<Handler>() == 0x48);
    assert!(offset_of!(Handler, file) == 0x08);
    assert!(offset_of!(Handler, worker) == 0x20);
    assert!(offset_of!(Handler, path) == 0x28);
    assert!(offset_of!(Handler, offset) == 0x30);
    assert!(offset_of!(Handler, stored_size) == 0x34);
    assert!(offset_of!(Handler, orig_size) == 0x38);
    assert!(offset_of!(Handler, flags) == 0x3c);
    assert!(offset_of!(Handler, path_hash) == 0x40);
};

pub type DtorFn = unsafe extern "system" fn(*mut Handler, u32) -> *mut Handler;
pub type GetSizeFn = unsafe extern "system" fn(*const Handler) -> u64;

/// Our handler's vtable, laid out like an MSVC vtable: the RTTI locator pointer sits just before
/// the first entry. The handler's vptr points at `dtor`.
#[repr(C)]
pub struct HandlerVtbl {
    /// The game's ResourceHandler_Paz complete object locator (set at init), so RTTI on our
    /// handler gives the class whose layout it has. Null until then.
    pub col: AtomicPtr<c_void>,
    pub dtor: DtorFn,
    pub get_size: GetSizeFn,
}

#[repr(C)]
pub struct HandlerVtblStatic(pub HandlerVtbl);
unsafe impl Sync for HandlerVtblStatic {}

pub static HANDLER_VTBL: HandlerVtblStatic = HandlerVtblStatic(HandlerVtbl {
    col: AtomicPtr::new(core::ptr::null_mut()),
    dtor: handler_dtor,
    get_size: handler_get_size,
});

/// The vptr value our handlers carry (address of the first virtual, `dtor`).
pub fn handler_vptr() -> *const HandlerVtbl {
    let base = &HANDLER_VTBL.0 as *const HandlerVtbl as *const u8;
    unsafe { base.add(offset_of!(HandlerVtbl, dtor)) as *const HandlerVtbl }
}

/// Live handler count (created minus destroyed), for the log.
pub static LIVE_HANDLERS: AtomicU64 = AtomicU64::new(0);
pub static DESTROYED_HANDLERS: AtomicU64 = AtomicU64::new(0);

const HANDLER_ALIGN: usize = 16;

fn handler_layout() -> std::alloc::Layout {
    // 0x48 bytes, 16-aligned, the same request the game's own open makes.
    std::alloc::Layout::from_size_align(size_of::<Handler>(), HANDLER_ALIGN).unwrap()
}

/// The field values of a plain-file handler (pure; used by `new_plain` and the layout test).
pub fn plain_handler(h: HANDLE, size: u32, worker: *mut c_void, path: *mut PaStrNode) -> Handler {
    Handler {
        vtbl: handler_vptr(),
        file: FileWrapper { h, mode: 0, b0c: 0, owns: 0, b0e: 0, no_close: 0, size: size as u64 },
        worker,
        path,
        offset: 0,
        stored_size: size,
        orig_size: size,
        flags: 0,
        _p: [0; 3],
        path_hash: 0,
        _p2: 0,
    }
}

/// Allocates a zeroed handler on our heap and fills it. Null if allocation fails.
pub fn new_plain(h: HANDLE, size: u32, worker: *mut c_void, path: *mut PaStrNode) -> *mut Handler {
    unsafe {
        let p = std::alloc::alloc_zeroed(handler_layout()) as *mut Handler;
        if p.is_null() {
            return p;
        }
        p.write(plain_handler(h, size, worker, path));
        LIVE_HANDLERS.fetch_add(1, Ordering::Relaxed);
        p
    }
}

/// vtbl[0]: deleting destructor `(this, flags)`; bit 0 = free the memory. Returns `this`.
unsafe extern "system" fn handler_dtor(this: *mut Handler, flags: u32) -> *mut Handler {
    if this.is_null() {
        return this;
    }
    let h = (*this).file.h;
    if !h.is_null() && h != INVALID_HANDLE_VALUE {
        CloseHandle(h);
    }
    (*this).file.h = INVALID_HANDLE_VALUE;
    (*this).file.size = 0;
    if flags & 1 != 0 {
        LIVE_HANDLERS.fetch_sub(1, Ordering::Relaxed);
        DESTROYED_HANDLERS.fetch_add(1, Ordering::Relaxed);
        std::alloc::dealloc(this as *mut u8, handler_layout());
    }
    this
}

/// vtbl[1]: getSize (the Paz handler returns the 32-bit original size at +0x38).
unsafe extern "system" fn handler_get_size(this: *const Handler) -> u64 {
    if this.is_null() {
        0
    } else {
        (*this).orig_size as u64
    }
}

/// Raw bytes of a handler, for layout tests and logs.
pub fn handler_bytes(h: &Handler) -> [u8; 0x48] {
    let mut out = [0u8; 0x48];
    unsafe { core::ptr::copy_nonoverlapping(h as *const Handler as *const u8, out.as_mut_ptr(), 0x48) };
    out
}
