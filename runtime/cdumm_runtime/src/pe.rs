//! A PE image addressed by RVA: either the running game module (in memory) or the exe file mapped
//! section by section into a buffer (offline tests). Reads go only through ranges known to be readable.

pub const SCN_MEM_EXECUTE: u32 = 0x2000_0000;
pub const SCN_MEM_READ: u32 = 0x4000_0000;

#[derive(Clone, Debug)]
pub struct Section {
    pub name: [u8; 8],
    pub rva: u32,
    pub vsize: u32,
    pub raw_size: u32,
    pub raw_off: u32,
    pub chars: u32,
}

impl Section {
    /// End RVA of the section as mapped (virtual size; raw size when the virtual size is 0).
    pub fn end(&self) -> u32 {
        let len = if self.vsize != 0 { self.vsize } else { self.raw_size };
        self.rva.saturating_add(len)
    }
    pub fn is_exec(&self) -> bool {
        self.chars & SCN_MEM_EXECUTE != 0
    }
    pub fn is_data(&self) -> bool {
        self.chars & SCN_MEM_READ != 0 && self.chars & SCN_MEM_EXECUTE == 0
    }
}

#[derive(Clone, Debug)]
pub struct Headers {
    pub machine: u16,
    pub timestamp: u32,
    pub image_base: u64,
    pub size_of_image: u32,
    pub size_of_headers: u32,
    /// (rva, size) of the import directory, or (0, 0).
    pub import_dir: (u32, u32),
    /// (rva, size) of the exception directory (.pdata), or (0, 0).
    pub exception_dir: (u32, u32),
    pub sections: Vec<Section>,
}

fn rd_u16(b: &[u8], o: usize) -> Option<u16> {
    b.get(o..o + 2).map(|s| u16::from_le_bytes([s[0], s[1]]))
}
fn rd_u32(b: &[u8], o: usize) -> Option<u32> {
    b.get(o..o + 4).map(|s| u32::from_le_bytes([s[0], s[1], s[2], s[3]]))
}
fn rd_u64(b: &[u8], o: usize) -> Option<u64> {
    b.get(o..o + 8).map(|s| {
        let mut a = [0u8; 8];
        a.copy_from_slice(s);
        u64::from_le_bytes(a)
    })
}

/// Parse DOS/NT/optional/section headers of a PE32+ image from its first bytes.
pub fn parse_headers(b: &[u8]) -> Result<Headers, String> {
    if b.get(0..2) != Some(b"MZ") {
        return Err("no MZ signature".into());
    }
    let nt = rd_u32(b, 0x3c).ok_or("short DOS header")? as usize;
    if b.get(nt..nt + 4) != Some(b"PE\0\0") {
        return Err("no PE signature".into());
    }
    let fh = nt + 4;
    let machine = rd_u16(b, fh).ok_or("short file header")?;
    let nsec = rd_u16(b, fh + 2).ok_or("short file header")? as usize;
    let timestamp = rd_u32(b, fh + 4).ok_or("short file header")?;
    let opt_size = rd_u16(b, fh + 16).ok_or("short file header")? as usize;
    let opt = fh + 20;
    if rd_u16(b, opt) != Some(0x20b) {
        return Err("not a PE32+ image".into());
    }
    let image_base = rd_u64(b, opt + 24).ok_or("short optional header")?;
    let size_of_image = rd_u32(b, opt + 56).ok_or("short optional header")?;
    let size_of_headers = rd_u32(b, opt + 60).ok_or("short optional header")?;
    let ndirs = rd_u32(b, opt + 108).ok_or("short optional header")?;
    let import_dir = if ndirs > 1 {
        (rd_u32(b, opt + 112 + 8).unwrap_or(0), rd_u32(b, opt + 112 + 12).unwrap_or(0))
    } else {
        (0, 0)
    };
    let exception_dir = if ndirs > 3 {
        (rd_u32(b, opt + 112 + 24).unwrap_or(0), rd_u32(b, opt + 112 + 28).unwrap_or(0))
    } else {
        (0, 0)
    };
    let st = opt + opt_size;
    let mut sections = Vec::with_capacity(nsec);
    for i in 0..nsec {
        let s = st + i * 40;
        let raw = b.get(s..s + 40).ok_or("short section table")?;
        let mut name = [0u8; 8];
        name.copy_from_slice(&raw[0..8]);
        sections.push(Section {
            name,
            vsize: rd_u32(raw, 8).unwrap(),
            rva: rd_u32(raw, 12).unwrap(),
            raw_size: rd_u32(raw, 16).unwrap(),
            raw_off: rd_u32(raw, 20).unwrap(),
            chars: rd_u32(raw, 36).unwrap(),
        });
    }
    Ok(Headers { machine, timestamp, image_base, size_of_image, size_of_headers, import_dir, exception_dir, sections })
}

/// A view of an image by RVA.
pub struct Image<'a> {
    pub mem: &'a [u8],
    /// The value absolute pointers inside the image are relative to: the load address in memory,
    /// or the preferred ImageBase for an unrelocated copy read from disk.
    pub base_va: u64,
    pub hdr: Headers,
    /// Sorted, non-overlapping RVA ranges that may be read.
    pub readable: Vec<(u32, u32)>,
}

impl<'a> Image<'a> {
    /// `mem` must start at the image base and cover SizeOfImage bytes (or less; reads are clipped).
    pub fn new(mem: &'a [u8], base_va: u64, hdr: Headers, readable: Option<Vec<(u32, u32)>>) -> Self {
        let full = vec![(0u32, mem.len().min(u32::MAX as usize) as u32)];
        let mut readable = readable.unwrap_or(full);
        readable.sort();
        Image { mem, base_va, hdr, readable }
    }

    pub fn is_readable(&self, rva: u32, len: u32) -> bool {
        let end = match rva.checked_add(len) {
            Some(e) => e,
            None => return false,
        };
        if end as usize > self.mem.len() {
            return false;
        }
        self.readable.iter().any(|&(a, b)| a <= rva && end <= b)
    }

    pub fn bytes(&self, rva: u32, len: u32) -> Option<&'a [u8]> {
        if self.is_readable(rva, len) {
            Some(&self.mem[rva as usize..(rva + len) as usize])
        } else {
            None
        }
    }

    pub fn u32_at(&self, rva: u32) -> Option<u32> {
        self.bytes(rva, 4).map(|s| u32::from_le_bytes([s[0], s[1], s[2], s[3]]))
    }

    pub fn u64_at(&self, rva: u32) -> Option<u64> {
        self.bytes(rva, 8).map(|s| {
            let mut a = [0u8; 8];
            a.copy_from_slice(s);
            u64::from_le_bytes(a)
        })
    }

    pub fn section_of(&self, rva: u32) -> Option<&Section> {
        self.hdr.sections.iter().find(|s| s.rva <= rva && rva < s.end())
    }

    pub fn is_exec(&self, rva: u32) -> bool {
        self.section_of(rva).map(|s| s.is_exec()).unwrap_or(false)
    }

    /// Converts an absolute pointer found in the image to an RVA inside it.
    pub fn va_to_rva(&self, va: u64) -> Option<u32> {
        let r = va.checked_sub(self.base_va)?;
        if r < self.mem.len() as u64 {
            Some(r as u32)
        } else {
            None
        }
    }

    /// Readable ranges of the readable, non-executable sections (where RTTI, vtables and strings live).
    pub fn data_ranges(&self) -> Vec<(u32, u32)> {
        let mut out = Vec::new();
        for s in self.hdr.sections.iter().filter(|s| s.is_data()) {
            let (sa, sb) = (s.rva, s.end().min(self.mem.len() as u32));
            for &(a, b) in &self.readable {
                let lo = a.max(sa);
                let hi = b.min(sb);
                if lo < hi {
                    out.push((lo, hi));
                }
            }
        }
        out
    }

    /// Readable ranges of the executable sections.
    pub fn code_ranges(&self) -> Vec<(u32, u32)> {
        let mut out = Vec::new();
        for s in self.hdr.sections.iter().filter(|s| s.is_exec()) {
            let (sa, sb) = (s.rva, s.end().min(self.mem.len() as u32));
            for &(a, b) in &self.readable {
                let lo = a.max(sa);
                let hi = b.min(sb);
                if lo < hi {
                    out.push((lo, hi));
                }
            }
        }
        out
    }

    /// Reads a NUL-terminated ASCII string at `rva` (up to `max_len` bytes).
    pub fn cstr_at(&self, rva: u32, max_len: u32) -> Option<&'a [u8]> {
        for len in 0..max_len {
            let b = self.bytes(rva.checked_add(len)?, 1)?[0];
            if b == 0 {
                return self.bytes(rva, len);
            }
        }
        None
    }

    /// IAT slot RVA for `func_name` imported from `dll_name` (case-insensitive DLL match).
    /// Walks OriginalFirstThunk (Import Lookup Table), which stays intact in memory after binding.
    pub fn find_import_iat(&self, dll_name: &str, func_name: &str) -> Option<u32> {
        let (dir, size) = self.hdr.import_dir;
        if dir == 0 || size < 20 {
            return None;
        }
        let max_desc = (size / 20).min(256);
        for d in 0..max_desc {
            let base = dir.checked_add(d * 20)?;
            let oft = self.u32_at(base)?;
            let name_rva = self.u32_at(base.checked_add(12)?)?;
            let ft = self.u32_at(base.checked_add(16)?)?;
            if oft == 0 && name_rva == 0 && ft == 0 {
                break;
            }
            if ft == 0 || name_rva == 0 {
                continue;
            }
            let dll = self.cstr_at(name_rva, 256)?;
            if !dll.eq_ignore_ascii_case(dll_name.as_bytes()) {
                continue;
            }
            let lookup = if oft != 0 { oft } else { ft };
            for i in 0..4096u32 {
                let thunk = self.u64_at(lookup.checked_add(i * 8)?)?;
                if thunk == 0 {
                    break;
                }
                // Ordinal import (bit 63 set): skip.
                if thunk & (1u64 << 63) != 0 {
                    continue;
                }
                let ibn_rva = (thunk & 0x7FFF_FFFF) as u32;
                // IMAGE_IMPORT_BY_NAME: u16 hint followed by NUL-terminated ASCII name.
                let Some(name) = self.cstr_at(ibn_rva.checked_add(2)?, 256) else { continue };
                if name == func_name.as_bytes() {
                    return ft.checked_add(i * 8);
                }
            }
        }
        None
    }

    /// Function bounds from the exception directory (.pdata), for a function starting exactly at `rva`.
    pub fn func_bounds(&self, rva: u32) -> Option<(u32, u32)> {
        let (dir, size) = self.hdr.exception_dir;
        if dir == 0 || size < 12 {
            return None;
        }
        let n = size / 12;
        let (mut lo, mut hi) = (0u32, n);
        while lo < hi {
            let mid = lo + (hi - lo) / 2;
            let e = dir.checked_add(mid.checked_mul(12)?)?;
            let begin = self.u32_at(e)?;
            if begin == rva {
                let end = self.u32_at(e.checked_add(4)?)?;
                return if end > begin { Some((begin, end)) } else { None };
            }
            if begin < rva {
                lo = mid + 1;
            } else {
                hi = mid;
            }
        }
        None
    }

    /// Function bounds from the exception directory (.pdata), for the function that contains `rva`.
    pub fn func_containing(&self, rva: u32) -> Option<(u32, u32)> {
        let (dir, size) = self.hdr.exception_dir;
        if dir == 0 || size < 12 {
            return None;
        }
        let n = size / 12;
        // The first entry whose begin is past `rva`; the one before it is the candidate.
        let (mut lo, mut hi) = (0u32, n);
        while lo < hi {
            let mid = lo + (hi - lo) / 2;
            let begin = self.u32_at(dir.checked_add(mid.checked_mul(12)?)?)?;
            if begin <= rva {
                lo = mid + 1;
            } else {
                hi = mid;
            }
        }
        let e = dir.checked_add(lo.checked_sub(1)?.checked_mul(12)?)?;
        let (begin, end) = (self.u32_at(e)?, self.u32_at(e.checked_add(4)?)?);
        (begin <= rva && rva < end).then_some((begin, end))
    }

    /// All RVAs in `ranges` where `needle` occurs (at most `limit`).
    pub fn find_bytes(&self, ranges: &[(u32, u32)], needle: &[u8], limit: usize) -> Vec<u32> {
        let mut out = Vec::new();
        if needle.is_empty() {
            return out;
        }
        for &(a, b) in ranges {
            let hay = &self.mem[a as usize..b as usize];
            let mut i = 0usize;
            while i + needle.len() <= hay.len() {
                match hay[i..hay.len() - needle.len() + 1].iter().position(|&c| c == needle[0]) {
                    None => break,
                    Some(p) => {
                        let at = i + p;
                        if &hay[at..at + needle.len()] == needle {
                            out.push(a + at as u32);
                            if out.len() >= limit {
                                return out;
                            }
                        }
                        i = at + 1;
                    }
                }
            }
        }
        out
    }

    /// All 4-aligned RVAs in `ranges` holding the dword `v`.
    pub fn find_u32_aligned(&self, ranges: &[(u32, u32)], v: u32, limit: usize) -> Vec<u32> {
        let mut out = Vec::new();
        let pat = v.to_le_bytes();
        for &(a, b) in ranges {
            let Some(a4) = a.checked_add(3).map(|x| x & !3) else {
                continue;
            };
            if a4 >= b {
                continue;
            }
            let hay = &self.mem[a4 as usize..b as usize];
            for (k, c) in hay.as_chunks::<4>().0.iter().enumerate() {
                if *c == pat {
                    out.push(a4 + (k * 4) as u32);
                    if out.len() >= limit {
                        return out;
                    }
                }
            }
        }
        out
    }

    /// All 8-aligned RVAs in `ranges` holding the qword `v`.
    pub fn find_u64_aligned(&self, ranges: &[(u32, u32)], v: u64, limit: usize) -> Vec<u32> {
        let mut out = Vec::new();
        let pat = v.to_le_bytes();
        for &(a, b) in ranges {
            let Some(a8) = a.checked_add(7).map(|x| x & !7) else {
                continue;
            };
            if a8 >= b {
                continue;
            }
            let hay = &self.mem[a8 as usize..b as usize];
            for (k, c) in hay.as_chunks::<8>().0.iter().enumerate() {
                if *c == pat {
                    out.push(a8 + (k * 8) as u32);
                    if out.len() >= limit {
                        return out;
                    }
                }
            }
        }
        out
    }
}

/// Reads an exe from disk and lays its sections out by RVA, the way the loader would (no relocation).
pub fn load_file_as_image(path: &std::path::Path) -> Result<(Vec<u8>, Headers), String> {
    let raw = std::fs::read(path).map_err(|e| format!("read {}: {e}", path.display()))?;
    let hdr = parse_headers(&raw)?;
    let mut mem = vec![0u8; hdr.size_of_image as usize];
    let h = (hdr.size_of_headers as usize).min(raw.len()).min(mem.len());
    mem[..h].copy_from_slice(&raw[..h]);
    for s in &hdr.sections {
        let n = if s.vsize != 0 { s.vsize.min(s.raw_size) } else { s.raw_size } as usize;
        let (ro, va) = (s.raw_off as usize, s.rva as usize);
        if ro >= raw.len() || va >= mem.len() {
            continue;
        }
        let n = n.min(raw.len() - ro).min(mem.len() - va);
        mem[va..va + n].copy_from_slice(&raw[ro..ro + n]);
    }
    Ok((mem, hdr))
}

/// Readable committed ranges of a module mapped in this process, by RVA (VirtualQuery walk).
///
/// # Safety
/// `base` must be the base of a module mapped in this process, `size` its SizeOfImage.
pub unsafe fn readable_ranges_in_memory(base: *const u8, size: u32) -> Vec<(u32, u32)> {
    use crate::win::*;
    let mut out: Vec<(u32, u32)> = Vec::new();
    let mut off: usize = 0;
    let size = size as usize;
    while off < size {
        let mut mbi: MEMORY_BASIC_INFORMATION = core::mem::zeroed();
        let got = VirtualQuery(
            base.add(off) as *const _,
            &mut mbi,
            core::mem::size_of::<MEMORY_BASIC_INFORMATION>(),
        );
        if got == 0 {
            break;
        }
        let region_start = mbi.BaseAddress as usize;
        let region_end = region_start.saturating_add(mbi.RegionSize);
        let lo = off;
        let hi = (region_end - base as usize).min(size);
        if hi <= lo {
            break;
        }
        let prot = mbi.Protect & 0xff;
        let readable = mbi.State == MEM_COMMIT
            && mbi.Protect & PAGE_GUARD == 0
            && matches!(
                prot,
                PAGE_READONLY
                    | PAGE_READWRITE
                    | PAGE_WRITECOPY
                    | PAGE_EXECUTE_READ
                    | PAGE_EXECUTE_READWRITE
                    | PAGE_EXECUTE_WRITECOPY
            );
        if readable {
            match out.last_mut() {
                Some(last) if last.1 as usize == lo => last.1 = hi as u32,
                _ => out.push((lo as u32, hi as u32)),
            }
        }
        off = hi;
    }
    out
}
