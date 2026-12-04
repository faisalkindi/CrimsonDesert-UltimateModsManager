//! Identity of a verified loose file, and why opening one failed (macOS).
//!
//! The macOS plugin used to keep every served file open after verifying it, as a pin. macOS gives
//! a process 256 open files by default (`RLIMIT_NOFILE`), so with a big mod the plugin ran out
//! after about 250 files, dropped the rest as "missing or symlink", and left the game itself no
//! file descriptors to open its own files with (a Mac tester's 1,647-texture mod, 2026-12-04).
//!
//! Instead, the plugin records a [`FileIdent`] when it verifies a file, closes it, and when the
//! game asks for it, reopens it and serves it only if the identity is unchanged. `st_ctime`
//! changes on every write, rename, replace, `chmod` or link-count change and can't be set back by
//! a program, so this catches in-place edits too, which a held descriptor never did. Device and
//! inode catch a file replaced by another one.
//!
//! Compiled for macOS and for the tests (which run on Windows); nothing here calls the OS.

/// What must be unchanged between verifying a loose file and serving it.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct FileIdent {
    pub dev: u64,
    pub ino: u64,
    pub size: u64,
    pub ctime: i64,
    pub ctime_nsec: i64,
}

/// macOS errno values that [`open_failure_reason`] names.
pub const ENOENT: i32 = 2;
pub const EACCES: i32 = 13;
pub const ENFILE: i32 = 23;
pub const EMFILE: i32 = 24;
pub const ELOOP: i32 = 62;

/// Why `open(O_NOFOLLOW)` on a loose file failed, for `runtime.log`. The old message said
/// "missing or symlink" for every failure, including running out of file descriptors.
pub fn open_failure_reason(errno: Option<i32>) -> String {
    match errno {
        Some(ENOENT) => "missing".into(),
        Some(ELOOP) => "a symlink (served files must be regular files)".into(),
        Some(e @ (EMFILE | ENFILE)) => format!("too many open files (os error {e})"),
        Some(EACCES) => "permission denied".into(),
        Some(e) => format!("os error {e}"),
        None => "unknown error".into(),
    }
}
