//! CdummRuntime.asi: serves CDUMM's loose files to Crimson Desert 2.06's package loader.
//!
//! Loaded by Ultimate ASI Loader. DllMain only starts a thread; that thread checks the game build
//! against the manifest (fail closed), finds `pa::ResourceLoadWorker_Package`'s vtable through RTTI,
//! names its slots by behaviour, and overrides open/exists/getFileSize (and logs slot 14).
//! See runtime/cdumm_runtime/README.md and the RE notes it points to.

pub mod gate;
pub mod handler;
pub mod hooks;
pub mod init;
pub mod locate;
pub mod log;
pub mod loose;
pub mod manifest;
pub mod patch;
pub mod path;
pub mod pe;
pub mod sha256;
pub mod win;

#[cfg(test)]
mod tests;

#[cfg(not(test))]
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
