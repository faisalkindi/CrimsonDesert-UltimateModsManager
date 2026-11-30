//! Plain-text log at bin64\cdumm\runtime.log (rewritten every launch) plus OutputDebugString.
//! Before `init` (and in tests) lines go to OutputDebugString only.

use std::io::Write;
use std::sync::Mutex;

static LOG: Mutex<Option<std::fs::File>> = Mutex::new(None);

pub fn init(path: &std::path::Path) -> std::io::Result<()> {
    if let Some(dir) = path.parent() {
        std::fs::create_dir_all(dir)?;
    }
    let f = std::fs::File::create(path)?;
    *LOG.lock().unwrap_or_else(|e| e.into_inner()) = Some(f);
    Ok(())
}

/// Back to OutputDebugString only (tests close the file they opened).
#[cfg(test)]
pub fn close() {
    *LOG.lock().unwrap_or_else(|e| e.into_inner()) = None;
}

#[cfg(windows)]
fn stamp() -> String {
    let mut st = crate::win::SYSTEMTIME::default();
    unsafe { crate::win::GetLocalTime(&mut st) };
    let tid = unsafe { crate::win::GetCurrentThreadId() };
    format!(
        "{:04}-{:02}-{:02} {:02}:{:02}:{:02}.{:03} [{tid}]",
        st.wYear, st.wMonth, st.wDay, st.wHour, st.wMinute, st.wSecond, st.wMilliseconds
    )
}

#[cfg(not(windows))]
fn stamp() -> String {
    let dur = std::time::SystemTime::now()
        .duration_since(std::time::UNIX_EPOCH)
        .unwrap_or_default();
    let tid = std::thread::current().id();
    format!("{}.{:03} [{tid:?}]", dur.as_secs(), dur.subsec_millis())
}

pub fn line(msg: &str) {
    #[cfg(windows)]
    let text = format!("{} {}\r\n", stamp(), msg);
    #[cfg(not(windows))]
    let text = format!("{} {}\n", stamp(), msg);
    #[cfg(windows)]
    {
        let mut dbg = format!("[CdummRuntime] {msg}\n").into_bytes();
        dbg.retain(|&b| b != 0);
        dbg.push(0);
        unsafe { crate::win::OutputDebugStringA(dbg.as_ptr()) };
    }
    let mut g = LOG.lock().unwrap_or_else(|e| e.into_inner());
    if let Some(f) = g.as_mut() {
        let _ = f.write_all(text.as_bytes());
        let _ = f.flush();
    }
}

#[macro_export]
macro_rules! logf {
    ($($t:tt)*) => { $crate::log::line(&format!($($t)*)) };
}
