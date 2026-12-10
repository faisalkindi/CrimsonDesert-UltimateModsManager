//! Finds the loader classes at runtime: RTTI type descriptor by name -> complete object locator ->
//! vtable, then names the four Package-worker slots by what their code does (RE-NOTES section 5),
//! never by index alone.
//!
//! Game 2.07 ships without RTTI: no type descriptors, no locators, and its vtables sit back to back.
//! When a class's RTTI name is absent, the class is found from an anchor instead: the one function
//! that loads a string only that class uses, the one vtable slot that holds that function, and the
//! vtable's bounds, which are the nearest addresses around that slot that something references
//! (a constructor's `lea reg, [rip+vtable]`, or a static object's vtable pointer in data).

use crate::pe::Image;

pub const TD_PACKAGE: &str = ".?AVResourceLoadWorker_Package@pa@@";
pub const TD_BASE: &str = ".?AVBaseResourceLoadWorker@pa@@";
pub const TD_MAP: &str = ".?AVBasePackageResourceMap@pa@@";
pub const TD_HANDLER_PAZ: &str = ".?AVResourceHandler_Paz@pa@@";
pub const TD_FILE_LOADER_WIN: &str = ".?AVFileLoaderWindows@pa@@";
pub const LOAD_ASYNC_STRING: &str = "ResourceLoadWorker_Package::loadResourceFileAsync()";
pub const READ_FILE_ERR_STRING: &str = "Failed to ReadFile error: %s";

/// `sub rsp,38h; mov rcx,[rcx+20h]; xor r9d,r9d; xor r8d,r8d; mov qword [rsp+20h],0; call rel32;
/// add rsp,38h; ret` (None = wildcard: the call target).
pub const EXISTS_SHAPE: [Option<u8>; 33] = [
    Some(0x48), Some(0x83), Some(0xEC), Some(0x38), // sub rsp,38h
    Some(0x48), Some(0x8B), Some(0x49), Some(0x20), // mov rcx,[rcx+20h]
    Some(0x45), Some(0x33), Some(0xC9), // xor r9d,r9d
    Some(0x45), Some(0x33), Some(0xC0), // xor r8d,r8d
    Some(0x48), Some(0xC7), Some(0x44), Some(0x24), Some(0x20), Some(0), Some(0), Some(0), Some(0), // mov qword [rsp+20h],0
    Some(0xE8), None, None, None, None, // call find
    Some(0x48), Some(0x83), Some(0xC4), Some(0x38), // add rsp,38h
    Some(0xC3), // ret
];

/// `mov rcx,[rcx+18h]; mov rax,[rcx]; rex.w jmp [rax+28h]` (forward to the map's getFileSize).
pub const SIZE_SHAPE: [u8; 11] = [0x48, 0x8B, 0x49, 0x18, 0x48, 0x8B, 0x01, 0x48, 0xFF, 0x60, 0x28];

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct ClassInfo {
    pub name: &'static str,
    pub td_rva: u32,
    pub col_rva: u32,
    pub vtable_rva: u32,
    /// The vtable entries as stored (absolute pointers).
    pub entries: Vec<u64>,
    /// The same entries as RVAs.
    pub entry_rvas: Vec<u32>,
}

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct Slots {
    pub open: usize,
    pub exists: usize,
    pub size: usize,
    pub load_async: usize,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Located {
    pub package: ClassInfo,
    /// `BaseResourceLoadWorker` and `BasePackageResourceMap`, by RTTI. None on a build without RTTI,
    /// where nothing names them; they are only logged, and Base's one other use (getFileSize is
    /// the slot Package inherits) is then checked without it.
    pub base: Option<ClassInfo>,
    pub map: Option<ClassInfo>,
    /// Used only to give our handler vtable the same RTTI locator as the game's Paz handler.
    pub handler_paz: Option<ClassInfo>,
    pub slots: Slots,
}

impl Located {
    pub fn slot_rva(&self, idx: usize) -> u32 {
        self.package.entry_rvas[idx]
    }
}

fn find_td(img: &Image, mangled: &str) -> Result<u32, String> {
    let mut needle = mangled.as_bytes().to_vec();
    needle.push(0);
    let data = img.data_ranges();
    let hits = img.find_bytes(&data, &needle, 4);
    match hits.as_slice() {
        [] => Err(format!("RTTI name {mangled} not found")),
        [h] if *h >= 0x10 => Ok(h - 0x10),
        [_] => Err(format!("RTTI name {mangled} at an impossible place")),
        _ => Err(format!("RTTI name {mangled} found {} times", hits.len())),
    }
}

fn find_col(img: &Image, td_rva: u32, name: &str) -> Result<u32, String> {
    let data = img.data_ranges();
    let mut cols = Vec::new();
    for hit in img.find_u32_aligned(&data, td_rva, 64) {
        // The TD rva sits at COL+0x0c. COL = {sig=1, offset, cdOffset, td, chd, self}.
        let Some(col) = hit.checked_sub(0x0c) else { continue };
        let (Some(sig), Some(off), Some(self_rva)) = (img.u32_at(col), img.u32_at(col + 4), img.u32_at(col + 0x14))
        else {
            continue;
        };
        if sig == 1 && off == 0 && self_rva == col {
            cols.push(col);
        }
    }
    match cols.as_slice() {
        [c] => Ok(*c),
        [] => Err(format!("{name}: no complete object locator at offset 0")),
        _ => Err(format!("{name}: {} complete object locators at offset 0", cols.len())),
    }
}

fn find_vtable(img: &Image, col_rva: u32, name: &str) -> Result<u32, String> {
    let data = img.data_ranges();
    let hits = img.find_u64_aligned(&data, img.base_va + col_rva as u64, 8);
    match hits.as_slice() {
        [h] => Ok(h + 8),
        [] => Err(format!("{name}: no vtable references its locator")),
        _ => Err(format!("{name}: {} vtables reference its locator", hits.len())),
    }
}

fn read_vtable(img: &Image, vt: u32) -> (Vec<u64>, Vec<u32>) {
    let (mut entries, mut rvas) = (Vec::new(), Vec::new());
    for i in 0..64u32 {
        let Some(p) = img.u64_at(vt + i * 8) else { break };
        let Some(r) = img.va_to_rva(p) else { break };
        if !img.is_exec(r) {
            break;
        }
        entries.push(p);
        rvas.push(r);
    }
    (entries, rvas)
}

pub fn find_class(img: &Image, mangled: &'static str) -> Result<ClassInfo, String> {
    let td_rva = find_td(img, mangled)?;
    let col_rva = find_col(img, td_rva, mangled)?;
    let vtable_rva = find_vtable(img, col_rva, mangled)?;
    let (entries, entry_rvas) = read_vtable(img, vtable_rva);
    if entries.is_empty() {
        return Err(format!("{mangled}: vtable at {vtable_rva:#x} has no code entries"));
    }
    Ok(ClassInfo { name: mangled, td_rva, col_rva, vtable_rva, entries, entry_rvas })
}

/// True when the image holds the RTTI type name `mangled` (a build with RTTI).
pub fn has_rtti_name(img: &Image, mangled: &str) -> bool {
    let mut needle = mangled.as_bytes().to_vec();
    needle.push(0);
    !img.find_bytes(&img.data_ranges(), &needle, 1).is_empty()
}

/// Decodes `lea reg, [rip+disp32]` (REX.W 48/4C, 8D, ModRM mod=00 rm=101) at `code[p..]`, where
/// `code` starts at `base_rva`: the RVA it loads.
fn lea_rip_target(code: &[u8], p: usize, base_rva: u32) -> Option<u32> {
    if p + 7 > code.len() || !(code[p] == 0x48 || code[p] == 0x4C) {
        return None;
    }
    if code[p + 1] != 0x8D || code[p + 2] & 0xC7 != 0x05 {
        return None;
    }
    let disp = i32::from_le_bytes([code[p + 3], code[p + 4], code[p + 5], code[p + 6]]) as i64;
    u32::try_from(base_rva as i64 + p as i64 + 7 + disp).ok()
}

/// Every 8-aligned address in `[lo, hi)` that the image references: a rip-relative `lea` anywhere
/// in code, or an aligned absolute pointer anywhere in data.
fn referenced_in(img: &Image, lo: u32, hi: u32) -> std::collections::BTreeSet<u32> {
    let mut out = std::collections::BTreeSet::new();
    for (a, b) in img.code_ranges() {
        let code = &img.mem[a as usize..b as usize];
        for p in 0..code.len().saturating_sub(6) {
            if code[p + 1] != 0x8D {
                continue;
            }
            if let Some(t) = lea_rip_target(code, p, a) {
                if t >= lo && t < hi && t.is_multiple_of(8) {
                    out.insert(t);
                }
            }
        }
    }
    let (vlo, vhi) = (img.base_va + lo as u64, img.base_va + hi as u64);
    for (a, b) in img.data_ranges() {
        let a8 = (a + 7) & !7;
        if a8 >= b {
            continue;
        }
        for (k, c) in img.mem[a8 as usize..b as usize].as_chunks::<8>().0.iter().enumerate() {
            let v = u64::from_le_bytes(*c);
            if v >= vlo && v < vhi {
                let t = (v - img.base_va) as u32;
                if t.is_multiple_of(8) && a8 + (k * 8) as u32 != t {
                    out.insert(t);
                }
            }
        }
    }
    out
}

/// How far from the anchor slot the vtable's bounds are looked for (64 slots either way).
const ANCHOR_WINDOW: u32 = 64 * 8;

/// Finds a class on a build without RTTI from `anchor`, a string that exactly one of its virtual
/// functions loads: that function, the one vtable slot that holds it, and the vtable around it.
pub fn find_class_by_anchor(img: &Image, name: &'static str, anchor: &str) -> Result<ClassInfo, String> {
    let mut needle = anchor.as_bytes().to_vec();
    needle.push(0);
    let strs = img.find_bytes(&img.data_ranges(), &needle, 8);
    if strs.is_empty() {
        return Err(format!("{name}: string \"{anchor}\" not found"));
    }
    // The functions that load the string.
    let mut funcs: Vec<u32> = Vec::new();
    for (a, b) in img.code_ranges() {
        let code = &img.mem[a as usize..b as usize];
        for p in 0..code.len().saturating_sub(6) {
            if code[p + 1] != 0x8D {
                continue;
            }
            let Some(t) = lea_rip_target(code, p, a) else { continue };
            if !strs.contains(&t) {
                continue;
            }
            let at = a + p as u32;
            let (f, _) = img
                .func_containing(at)
                .ok_or_else(|| format!("{name}: the code at {at:#x} that loads \"{anchor}\" has no .pdata entry"))?;
            if !funcs.contains(&f) {
                funcs.push(f);
            }
        }
    }
    let func = match funcs.as_slice() {
        [f] => *f,
        _ => return Err(format!("{name}: {} functions load \"{anchor}\" (want 1)", funcs.len())),
    };
    // The one vtable slot that holds that function.
    let holders = img.find_u64_aligned(&img.data_ranges(), img.base_va + func as u64, 8);
    let slot = match holders.as_slice() {
        [h] => *h,
        _ => {
            return Err(format!(
                "{name}: the function at {func:#x} that loads \"{anchor}\" is stored in {} places (want 1)",
                holders.len()
            ));
        }
    };
    // The vtable runs from the nearest referenced address at or before the slot to the next one
    // after it, and holds only code pointers.
    let refs = referenced_in(img, slot.saturating_sub(ANCHOR_WINDOW), slot + ANCHOR_WINDOW + 8);
    let start = *refs
        .range(..=slot)
        .next_back()
        .ok_or_else(|| format!("{name}: nothing references a vtable start before the slot at {slot:#x}"))?;
    let end = refs.range(slot + 1..).next().copied().unwrap_or(slot + ANCHOR_WINDOW + 8);
    let (mut entries, mut entry_rvas) = (Vec::new(), Vec::new());
    let mut at = start;
    while at < end && entries.len() < 64 {
        let Some(p) = img.u64_at(at) else { break };
        let Some(r) = img.va_to_rva(p).filter(|&r| img.is_exec(r)) else { break };
        entries.push(p);
        entry_rvas.push(r);
        at += 8;
    }
    if (at as u64) <= slot as u64 {
        return Err(format!(
            "{name}: the vtable from {start:#x} stops at {at:#x}, before the slot at {slot:#x} that holds its anchor"
        ));
    }
    Ok(ClassInfo { name, td_rva: 0, col_rva: 0, vtable_rva: start, entries, entry_rvas })
}

fn matches_shape(bytes: &[u8], shape: &[Option<u8>]) -> bool {
    bytes.len() >= shape.len() && shape.iter().zip(bytes).all(|(s, b)| s.is_none_or(|v| v == *b))
}

/// The bytes of a slot's function: .pdata bounds when present, else a short window.
fn func_bytes<'a>(img: &Image<'a>, rva: u32, window: u32) -> Option<&'a [u8]> {
    if let Some((a, b)) = img.func_bounds(rva) {
        return img.bytes(a, b - a);
    }
    let sec_end = img.section_of(rva)?.end();
    let len = window.min(sec_end.saturating_sub(rva));
    img.bytes(rva, len)
}

/// True when the function at `rva` holds a rip-relative `lea reg, [rip+X]` with X in `targets`.
fn has_lea_to(img: &Image, rva: u32, targets: &[u32]) -> Result<bool, String> {
    let (a, b) = img.func_bounds(rva).ok_or_else(|| format!("no .pdata bounds for {rva:#x}"))?;
    let code = img.bytes(a, b - a).ok_or_else(|| format!("code at {a:#x} unreadable"))?;
    for p in 0..code.len().saturating_sub(7) {
        if (code[p] == 0x48 || code[p] == 0x4C) && code[p + 1] == 0x8D && code[p + 2] & 0xC7 == 0x05 {
            let disp = i32::from_le_bytes([code[p + 3], code[p + 4], code[p + 5], code[p + 6]]) as i64;
            if let Ok(t) = u32::try_from(a as i64 + p as i64 + 7 + disp) {
                if targets.contains(&t) {
                    return Ok(true);
                }
            }
        }
    }
    Ok(false)
}

/// Vtable slots that the function at `rva` calls directly (`E8 rel32`), with the first call offset.
fn direct_calls_to_slots(img: &Image, rva: u32, slot_rvas: &[u32], skip: usize) -> Result<Vec<(usize, u32)>, String> {
    let (a, b) = img.func_bounds(rva).ok_or_else(|| format!("no .pdata bounds for {rva:#x}"))?;
    let code = img.bytes(a, b - a).ok_or_else(|| format!("code at {a:#x} unreadable"))?;
    let mut out: Vec<(usize, u32)> = Vec::new();
    for p in 0..code.len().saturating_sub(5) {
        if code[p] != 0xE8 {
            continue;
        }
        let rel = i32::from_le_bytes([code[p + 1], code[p + 2], code[p + 3], code[p + 4]]) as i64;
        let Ok(t) = u32::try_from(a as i64 + p as i64 + 5 + rel) else {
            continue;
        };
        for (j, &s) in slot_rvas.iter().enumerate() {
            if j != skip && s == t && !out.iter().any(|&(k, _)| k == j) {
                out.push((j, a + p as u32));
            }
        }
    }
    Ok(out)
}

pub fn identify_slots(img: &Image, pkg: &ClassInfo, base: Option<&ClassInfo>) -> Result<Slots, String> {
    let n = pkg.entry_rvas.len();
    // loadAsync: the slot whose code loads the address of its own name string.
    let mut sneedle = LOAD_ASYNC_STRING.as_bytes().to_vec();
    sneedle.push(0);
    let strs = img.find_bytes(&img.data_ranges(), &sneedle, 8);
    if strs.is_empty() {
        return Err(format!("string \"{LOAD_ASYNC_STRING}\" not found"));
    }
    let mut la = Vec::new();
    for i in 0..n {
        if img.func_bounds(pkg.entry_rvas[i]).is_some() && has_lea_to(img, pkg.entry_rvas[i], &strs)? {
            la.push(i);
        }
    }
    let load_async = match la.as_slice() {
        [i] => *i,
        _ => return Err(format!("loadAsync: {} slots reference its name string (want 1)", la.len())),
    };
    // open: the one other vtable slot that loadAsync calls directly.
    let calls = direct_calls_to_slots(img, pkg.entry_rvas[load_async], &pkg.entry_rvas, load_async)?;
    let open = match calls.as_slice() {
        [(j, _)] => *j,
        _ => return Err(format!("open: loadAsync calls {} vtable slots directly (want 1)", calls.len())),
    };
    // exists: the short slot shaped like `PackFileResourceMap::find(map, path, 0, 0, 0)`.
    let mut ex = Vec::new();
    for i in 0..n {
        if let Some(code) = func_bytes(img, pkg.entry_rvas[i], 0x40) {
            if matches_shape(code, &EXISTS_SHAPE) {
                ex.push(i);
            }
        }
    }
    let exists = match ex.as_slice() {
        [i] => *i,
        _ => return Err(format!("exists: {} slots have its shape (want 1)", ex.len())),
    };
    // getFileSize: inherited from Base (same pointer in both vtables), forwards to map->vtbl[5].
    // Without RTTI, Base has no name: inherited then means the pointer is also stored at some
    // other aligned data address. That is weaker than "same index of another vtable": any
    // function-pointer table counts. It still fails closed: two inherited slots with the
    // getFileSize shape is an error, and KNOWN_BUILDS pins the slot. On 2.06.1 and 2.07 Base
    // and its two other subclasses hold this pointer at index 12.
    let inherited = |i: usize| -> bool {
        match base {
            Some(b) => b.entries.get(i) == Some(&pkg.entries[i]),
            None => img
                .find_u64_aligned(&img.data_ranges(), pkg.entries[i], 64)
                .iter()
                .any(|&h| h != pkg.vtable_rva + (i * 8) as u32),
        }
    };
    let mut sz = Vec::new();
    for i in 0..n.min(base.map_or(n, |b| b.entries.len())) {
        if !inherited(i) {
            continue;
        }
        if let Some(code) = img.bytes(pkg.entry_rvas[i], SIZE_SHAPE.len() as u32) {
            if code == SIZE_SHAPE {
                sz.push(i);
            }
        }
    }
    let size = match sz.as_slice() {
        [i] => *i,
        _ => return Err(format!("getFileSize: {} inherited slots have its shape (want 1)", sz.len())),
    };
    let s = Slots { open, exists, size, load_async };
    let all = [open, exists, size, load_async];
    for (k, a) in all.iter().enumerate() {
        if all[k + 1..].contains(a) {
            return Err(format!("slots are not distinct: {s:?}"));
        }
    }
    Ok(s)
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct FileLoaderLocated {
    pub class: ClassInfo,
    pub open_slot: usize,
    pub read_slot: usize,
}

impl FileLoaderLocated {
    pub fn open_rva(&self) -> u32 {
        self.class.entry_rvas[self.open_slot]
    }
}

/// True when the function at `rva` holds a rip-relative indirect call `call qword ptr [rip+X]`
/// (`FF 15 rel32`) targeting `target_rva` (an IAT slot).
fn has_indirect_call_to(img: &Image, rva: u32, target_rva: u32) -> Result<bool, String> {
    let (a, b) = img.func_bounds(rva).ok_or_else(|| format!("no .pdata bounds for {rva:#x}"))?;
    let code = img.bytes(a, b - a).ok_or_else(|| format!("code at {a:#x} unreadable"))?;
    for p in 0..code.len().saturating_sub(6) {
        if code[p] == 0xFF && code[p + 1] == 0x15 {
            let disp = i32::from_le_bytes([code[p + 2], code[p + 3], code[p + 4], code[p + 5]]) as i64;
            if let Ok(t) = u32::try_from(a as i64 + p as i64 + 6 + disp) {
                if t == target_rva {
                    return Ok(true);
                }
            }
        }
    }
    Ok(false)
}

/// Finds `pa::FileLoaderWindows` by RTTI and identifies its `open` slot by behaviour:
/// the unique slot whose code calls both `CreateFile2` and `GetFileSizeEx` via the IAT,
/// cross-checked against the unique distinct slot referencing `"Failed to ReadFile error: %s"`.
pub fn locate_file_loader(img: &Image) -> Result<FileLoaderLocated, String> {
    let class = if has_rtti_name(img, TD_FILE_LOADER_WIN) {
        find_class(img, TD_FILE_LOADER_WIN)?
    } else {
        find_class_by_anchor(img, TD_FILE_LOADER_WIN, READ_FILE_ERR_STRING)?
    };
    let create_file2 = img
        .find_import_iat("KERNEL32.dll", "CreateFile2")
        .ok_or_else(|| "IAT entry KERNEL32.dll!CreateFile2 not found".to_string())?;
    let get_file_size = img
        .find_import_iat("KERNEL32.dll", "GetFileSizeEx")
        .ok_or_else(|| "IAT entry KERNEL32.dll!GetFileSizeEx not found".to_string())?;

    let mut open_hits = Vec::new();
    for (i, &rva) in class.entry_rvas.iter().enumerate() {
        if img.func_bounds(rva).is_some()
            && has_indirect_call_to(img, rva, create_file2)?
            && has_indirect_call_to(img, rva, get_file_size)?
        {
            open_hits.push(i);
        }
    }
    let open_slot = match open_hits.as_slice() {
        [i] => *i,
        _ => {
            return Err(format!(
                "FileLoaderWindows::open: {} slots call CreateFile2 + GetFileSizeEx (want 1)",
                open_hits.len()
            ));
        }
    };

    let mut rneedle = READ_FILE_ERR_STRING.as_bytes().to_vec();
    rneedle.push(0);
    let rstrs = img.find_bytes(&img.data_ranges(), &rneedle, 8);
    if rstrs.is_empty() {
        return Err(format!("string \"{READ_FILE_ERR_STRING}\" not found"));
    }
    let mut read_hits = Vec::new();
    for (i, &rva) in class.entry_rvas.iter().enumerate() {
        if img.func_bounds(rva).is_some() && has_lea_to(img, rva, &rstrs)? {
            read_hits.push(i);
        }
    }
    let read_slot = match read_hits.as_slice() {
        [i] if *i != open_slot => *i,
        [i] => return Err(format!("FileLoaderWindows: open and read resolved to the same slot {i}")),
        _ => {
            return Err(format!(
                "FileLoaderWindows::read: {} slots reference \"{READ_FILE_ERR_STRING}\" (want 1)",
                read_hits.len()
            ));
        }
    };

    Ok(FileLoaderLocated { class, open_slot, read_slot })
}

pub fn locate(img: &Image) -> Result<Located, String> {
    if !has_rtti_name(img, TD_PACKAGE) {
        let package = find_class_by_anchor(img, TD_PACKAGE, LOAD_ASYNC_STRING)?;
        let slots = identify_slots(img, &package, None)?;
        return Ok(Located { package, base: None, map: None, handler_paz: None, slots });
    }
    let package = find_class(img, TD_PACKAGE)?;
    let base = find_class(img, TD_BASE)?;
    let map = find_class(img, TD_MAP)?;
    let handler_paz = find_class(img, TD_HANDLER_PAZ).ok();
    let slots = identify_slots(img, &package, Some(&base))?;
    Ok(Located { package, base: Some(base), map: Some(map), handler_paz, slots })
}
