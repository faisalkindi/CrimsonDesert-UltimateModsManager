//! CdummRuntime (.asi on Windows x64, .dylib on macOS ARM64): serves CDUMM's loose files to
//! Crimson Desert 2.06+'s package loader without modifying any signed game archive.

/// The git commit this plugin was built from, injected at build time through the
/// `CDUMM_RUNTIME_GIT_COMMIT` environment variable (`build-asi.ps1`, `scripts/build-macos.sh`),
/// or `"unknown"` for a build made without it.
pub const BUILD_COMMIT: &str = match option_env!("CDUMM_RUNTIME_GIT_COMMIT") {
    Some(c) if !c.is_empty() => c,
    _ => "unknown",
};

/// One line naming this build, logged first at every start so a `runtime.log` can be tied to the
/// source it came from: `CdummRuntime 0.1.0 (git 1a2b3c4d5e6f)`.
pub fn build_identity() -> String {
    format!("CdummRuntime {} (git {})", env!("CARGO_PKG_VERSION"), BUILD_COMMIT)
}

pub mod log;
#[cfg(any(test, target_os = "macos"))]
pub mod loose_ident;
#[cfg(any(test, target_os = "macos"))]
pub mod macho;
pub mod manifest;
pub mod path;
pub mod pathc;
pub mod sha256;

#[cfg(windows)]
pub mod gate;
#[cfg(windows)]
pub mod handler;
#[cfg(windows)]
pub mod hooks;
#[cfg(windows)]
pub mod init;
#[cfg(windows)]
pub mod locate;
#[cfg(windows)]
pub mod loose;
#[cfg(windows)]
pub mod patch;
#[cfg(windows)]
pub mod pe;
#[cfg(windows)]
pub mod win;

#[cfg(target_os = "macos")]
pub mod macos;

#[cfg(all(test, windows))]
mod tests;

#[cfg(all(not(test), windows))]
mod entry {
    use crate::win::*;
    use core::ffi::c_void;

    unsafe extern "system" fn init_thread(param: *mut c_void) -> u32 {
        let r = std::panic::catch_unwind(|| unsafe { crate::init::run(param) });
        if r.is_err() {
            crate::log::line("init thread panicked; nothing (more) patched by it");
        }
        0
    }

    /// Does nothing heavy: no file I/O, no scanning, no patching under the loader lock.
    #[no_mangle]
    pub unsafe extern "system" fn DllMain(module: HMODULE, reason: u32, _reserved: *mut c_void) -> BOOL {
        if reason == DLL_PROCESS_ATTACH {
            DisableThreadLibraryCalls(module);
            let h = CreateThread(core::ptr::null_mut(), 0, init_thread, module, 0, core::ptr::null_mut());
            if !h.is_null() {
                CloseHandle(h);
            }
        }
        1
    }
}
