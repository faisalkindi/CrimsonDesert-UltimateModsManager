//! Writes vtable entries: VirtualProtect the 8 bytes, compare-and-swap the pointer (one aligned
//! 8-byte atomic store, so another thread reads either the old or the new pointer), restore the old
//! protection. All-or-nothing where the OS lets us: a failure rolls back every entry that holds our
//! hook, including the failing one when its write landed, and the error names any slot a rollback
//! could not put back, so the caller knows which hooks are still live.

use crate::win::*;
use core::ffi::c_void;
use core::sync::atomic::{AtomicUsize, Ordering};

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Site {
    pub name: &'static str,
    pub slot: usize,
    pub addr: usize,
    pub original: usize,
    pub hook: usize,
}

/// Why one slot write failed, and whether the new pointer landed anyway.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct SwapError {
    /// The slot now holds the new value (the compare-and-swap succeeded).
    pub written: bool,
    pub msg: String,
}

/// A failed `apply`: what went wrong, and the sites that still hold our hook afterwards.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct PatchError {
    pub msg: String,
    pub left_patched: Vec<Site>,
}

impl core::fmt::Display for PatchError {
    fn fmt(&self, f: &mut core::fmt::Formatter<'_>) -> core::fmt::Result {
        f.write_str(&self.msg)
    }
}

/// # Safety
/// `addr` must be an 8-aligned pointer-sized slot in this process.
pub unsafe fn swap_slot(addr: usize, expected: usize, new: usize) -> Result<(), SwapError> {
    if (addr & 7) != 0 {
        return Err(SwapError { written: false, msg: format!("slot {addr:#x} is not 8-aligned") });
    }
    let mut old: u32 = 0;
    if VirtualProtect(addr as *mut c_void, 8, PAGE_READWRITE, &mut old) == 0 {
        return Err(SwapError { written: false, msg: format!("VirtualProtect({addr:#x}) failed, error {}", GetLastError()) });
    }
    let r = AtomicUsize::from_ptr(addr as *mut usize).compare_exchange(expected, new, Ordering::SeqCst, Ordering::SeqCst);
    let mut tmp: u32 = 0;
    let restored = VirtualProtect(addr as *mut c_void, 8, old, &mut tmp) != 0;
    let err = GetLastError();
    match r {
        Ok(_) if restored => Ok(()),
        Ok(_) => Err(SwapError {
            written: true,
            msg: format!("written, but restoring protection {old:#x} at {addr:#x} failed (error {err})"),
        }),
        Err(cur) => Err(SwapError { written: false, msg: format!("slot {addr:#x} holds {cur:#x}, expected {expected:#x}; not written") }),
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
pub unsafe fn apply(sites: &[Site]) -> Result<(), PatchError> {
    apply_with(sites, |addr, expected, new| unsafe { swap_slot(addr, expected, new) })
}

/// `apply` with the slot writer passed in (tests inject failures with it).
pub fn apply_with(sites: &[Site], mut swap: impl FnMut(usize, usize, usize) -> Result<(), SwapError>) -> Result<(), PatchError> {
    for (i, s) in sites.iter().enumerate() {
        let e = match swap(s.addr, s.original, s.hook) {
            Ok(()) => continue,
            Err(e) => e,
        };
        // Undo every site that holds our hook: the earlier ones, and this one if its write landed.
        let n = if e.written { i + 1 } else { i };
        let mut rolled = 0usize;
        let mut notes: Vec<String> = Vec::new();
        let mut left: Vec<Site> = Vec::new();
        for d in sites[..n].iter().rev() {
            match swap(d.addr, d.hook, d.original) {
                Ok(()) => rolled += 1,
                Err(re) if re.written => {
                    // The original pointer is back; only the page protection stayed writable.
                    rolled += 1;
                    notes.push(format!("{} (slot {}) rolled back, but {}", d.name, d.slot, re.msg));
                }
                Err(re) => {
                    notes.push(format!("{} (slot {}) NOT rolled back: {}", d.name, d.slot, re.msg));
                    left.push(*d);
                }
            }
        }
        left.reverse();
        let mut msg = format!("{} (slot {}): {}; rolled back {rolled} of {n} slot(s) that held our hook", s.name, s.slot, e.msg);
        if left.is_empty() {
            msg.push_str("; every slot holds the game's original");
        } else {
            let names: Vec<String> = left.iter().map(|l| format!("{} (slot {})", l.name, l.slot)).collect();
            msg.push_str(&format!("; STILL PATCHED: {}", names.join(", ")));
        }
        for note in notes {
            msg.push_str("; ");
            msg.push_str(&note);
        }
        return Err(PatchError { msg, left_patched: left });
    }
    Ok(())
}
