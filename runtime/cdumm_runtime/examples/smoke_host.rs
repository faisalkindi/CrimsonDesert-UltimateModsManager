//! Offline smoke host: loads a CdummRuntime build with LoadLibraryW, waits, and prints the log the
//! plugin wrote next to this exe (`<exe dir>\cdumm\runtime.log`). Copy this exe into a fake
//! `<game>\bin64\` folder to exercise DllMain, the init thread and the build gate without the game.
//! Usage: smoke_host <path to plugin .asi/.dll> [wait ms]

#[link(name = "kernel32")]
extern "system" {
    fn LoadLibraryW(name: *const u16) -> *mut core::ffi::c_void;
    fn GetLastError() -> u32;
}

fn main() {
    let mut args = std::env::args().skip(1);
    let dll = args.next().expect("usage: smoke_host <plugin> [wait ms]");
    let wait: u64 = args.next().and_then(|s| s.parse().ok()).unwrap_or(3000);
    let w: Vec<u16> = dll.encode_utf16().chain(std::iter::once(0)).collect();
    let h = unsafe { LoadLibraryW(w.as_ptr()) };
    if h.is_null() {
        eprintln!("LoadLibraryW failed: {}", unsafe { GetLastError() });
        std::process::exit(2);
    }
    std::thread::sleep(std::time::Duration::from_millis(wait));
    let exe = std::env::current_exe().unwrap();
    let log = exe.parent().unwrap().join("cdumm").join("runtime.log");
    match std::fs::read_to_string(&log) {
        Ok(t) => print!("{t}"),
        Err(e) => eprintln!("no log at {}: {e}", log.display()),
    }
}
