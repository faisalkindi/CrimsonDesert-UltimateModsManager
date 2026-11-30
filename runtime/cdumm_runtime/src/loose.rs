//! Loose files: the path form the plugin opens them by, the one CreateFileW call the open hook
//! makes, and the read-only "pin" handle that freezes each served file while the game runs.
//!
//! * The game exe is not long-path aware (its manifest has no `longPathAware`), so a plain path of
//!   260 characters or more fails in CreateFileW. std::fs adds `\\?\` by itself, so a check made
//!   with std could pass while the hook's open fails. Every loose path is therefore stored in its
//!   extended-length form (`\\?\C:\...` or `\\?\UNC\server\share\...`), and the startup check makes
//!   the hook's own call (`open_loose`) on that exact string.
//! * The pin is opened at startup with `FILE_SHARE_READ` only and never closed: nobody can write,
//!   delete or rename a served file while the game runs, so the size and sha256 checked at startup
//!   stay true and the hook's open has nothing left that can change under it.

use crate::win::*;
use std::os::windows::ffi::OsStrExt;
use std::path::Path;

/// The share mode of the hook's per-open handle.
pub const OPEN_SHARE: u32 = FILE_SHARE_READ | FILE_SHARE_DELETE;
/// The share mode of the pin: readers only.
pub const PIN_SHARE: u32 = FILE_SHARE_READ;

fn starts_with(w: &[u16], prefix: &str) -> bool {
    let p: Vec<u16> = prefix.encode_utf16().collect();
    w.len() >= p.len() && w[..p.len()] == p[..]
}

/// The extended-length, NUL-terminated UTF-16 form of `p`: made absolute and normalised first
/// (GetFullPathNameW: `/` to `\`, `.` and `..` resolved), then prefixed. A path that is already a
/// `\\?\`, `\\.\` or `\??\` path is kept as it is.
pub fn extended_path(p: &Path) -> Vec<u16> {
    let abs = std::path::absolute(p).unwrap_or_else(|_| p.to_path_buf());
    let w: Vec<u16> = abs.as_os_str().encode_wide().collect();
    let bs = b'\\' as u16;
    let mut out: Vec<u16> = Vec::with_capacity(w.len() + 9);
    if starts_with(&w, r"\\?\") || starts_with(&w, r"\\.\") || starts_with(&w, r"\??\") {
        out.extend_from_slice(&w);
    } else if starts_with(&w, r"\\") {
        out.extend(r"\\?\UNC\".encode_utf16());
        out.extend_from_slice(&w[2..]);
    } else if w.len() >= 3 && w[1] == b':' as u16 && w[2] == bs {
        out.extend(r"\\?\".encode_utf16());
        out.extend_from_slice(&w);
    } else {
        // Not a form GetFullPathNameW returns; leave it alone rather than guess.
        out.extend_from_slice(&w);
    }
    out.push(0);
    out
}

/// The extended path as text, for log lines and for std::fs (which takes `\\?\` paths verbatim).
pub fn display(wpath: &[u16]) -> String {
    let n = wpath.iter().position(|&c| c == 0).unwrap_or(wpath.len());
    String::from_utf16_lossy(&wpath[..n])
}

/// `wpath` (NUL-terminated) as a std path.
pub fn to_path(wpath: &[u16]) -> std::path::PathBuf {
    use std::os::windows::ffi::OsStringExt;
    let n = wpath.iter().position(|&c| c == 0).unwrap_or(wpath.len());
    std::ffi::OsString::from_wide(&wpath[..n]).into()
}

/// The open hook's CreateFileW call, the only way the plugin opens a loose file for the game.
///
/// # Safety
/// `wpath` must be NUL-terminated.
pub unsafe fn open_loose(wpath: &[u16], share: u32) -> HANDLE {
    CreateFileW(
        wpath.as_ptr(),
        GENERIC_READ,
        share,
        core::ptr::null_mut(),
        OPEN_EXISTING,
        FILE_FLAG_OVERLAPPED,
        core::ptr::null_mut(),
    )
}

/// A handle closed on drop; `Pin::none()` holds nothing.
pub struct Pin(HANDLE);

unsafe impl Send for Pin {}
unsafe impl Sync for Pin {}

impl Pin {
    pub fn none() -> Pin {
        Pin(INVALID_HANDLE_VALUE)
    }
    pub fn is_held(&self) -> bool {
        !self.0.is_null() && self.0 != INVALID_HANDLE_VALUE
    }
}

impl Drop for Pin {
    fn drop(&mut self) {
        if self.is_held() {
            unsafe { CloseHandle(self.0) };
        }
    }
}

/// Startup check of one loose file, by the same path string and the same call the hook uses:
/// pins the file (share READ only), reads its size from the pin, then makes the hook's own open
/// with the pin in place and closes it. Returns the pin and the size.
pub fn probe(wpath: &[u16]) -> Result<(Pin, u64), String> {
    unsafe {
        let h = open_loose(wpath, PIN_SHARE);
        if h == INVALID_HANDLE_VALUE || h.is_null() {
            return Err(format!("can't open {} (error {})", display(wpath), GetLastError()));
        }
        let pin = Pin(h);
        let mut sz: i64 = 0;
        if GetFileSizeEx(h, &mut sz) == 0 {
            return Err(format!("can't read the size of {} (error {})", display(wpath), GetLastError()));
        }
        let t = open_loose(wpath, OPEN_SHARE);
        if t == INVALID_HANDLE_VALUE || t.is_null() {
            return Err(format!("the open hook's CreateFileW fails on {} (error {})", display(wpath), GetLastError()));
        }
        CloseHandle(t);
        Ok((pin, sz as u64))
    }
}
