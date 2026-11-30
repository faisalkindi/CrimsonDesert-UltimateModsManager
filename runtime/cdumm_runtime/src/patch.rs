//! Writes vtable entries: VirtualProtect the 8 bytes, compare-and-swap the pointer (one aligned
//! 8-byte atomic store, so another thread reads either the old or the new pointer), restore the old
//! protection. All-or-nothing: a failure rolls back the entries already written.

use crate::win::*;
use core::ffi::c_void;
use core::sync::atomic::{AtomicUsize, Ordering};

#[derive(Clone, Copy, Debug)]
pub struct Site {
    pub name: &'static str,
    pub slot: usize,
    pub addr: usize,
    pub original: usize,
    pub hook: usize,
}

/// # Safety
/// `addr` must be an 8-aligned pointer-sized slot in this process.
pub unsafe fn swap_slot(addr: usize, expected: usize, new: usize) -> Result<(), String> {
    if addr % 8 != 0 {
        return Err(format!("slot {addr:#x} is not 8-aligned"));
    }
    let mut old: u32 = 0;
    if VirtualProtect(addr as *mut c_void, 8, PAGE_READWRITE, &mut old) == 0 {
        return Err(format!("VirtualProtect({addr:#x}) failed, error {}", GetLastError()));
    }
    let r = AtomicUsize::from_ptr(addr as *mut usize).compare_exchange(expected, new, Ordering::SeqCst, Ordering::SeqCst);
    let mut tmp: u32 = 0;
    let restored = VirtualProtect(addr as *mut c_void, 8, old, &mut tmp) != 0;
    match r {
        Ok(_) if restored => Ok(()),
        Ok(_) => Err(format!("written, but restoring protection {old:#x} at {addr:#x} failed (error {})", GetLastError())),
        Err(cur) => Err(format!("slot {addr:#x} holds {cur:#x}, expected {expected:#x}; not written")),
    }
}

/// Reads a slot (for the watchdog).
///
/// # Safety
/// `addr` must be a readable, 8-aligned pointer-sized slot.
pub unsafe fn read_slot(addr: usize) -> usize {
    AtomicUsize::from_ptr(addr as *mut usize).load(Ordering::Acquire)
}

/// # Safety
/// Every site must be a vtable slot in this process holding `original`.
pub unsafe fn apply(sites: &[Site]) -> Result<(), String> {
    for (i, s) in sites.iter().enumerate() {
        if let Err(e) = swap_slot(s.addr, s.original, s.hook) {
            for done in sites[..i].iter().rev() {
                let _ = swap_slot(done.addr, done.hook, done.original);
            }
            return Err(format!("{} (slot {}): {e}; rolled back {} earlier slot(s)", s.name, s.slot, i));
        }
    }
    Ok(())
}
