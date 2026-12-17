//! Cross-platform Mach-O 64-bit ARM64 parser, Itanium C++ RTTI/vtable locator, ARM64 behavioural
//! slot verifier, and macOS build gate.
//!
//! Compiled on ALL platforms (not gated to `target_os = "macos"`) so offline tests on Windows/Linux
//! can verify the exact locator and build gate directly against a real macOS `CrimsonDesert_Steam`
//! binary copy.

use crate::manifest::Header;
use crate::sha256::hex;

pub const MH_MAGIC_64: u32 = 0xFEED_FACF;
pub const CPU_TYPE_ARM64: u32 = 0x0100_000C;
pub const CPU_SUBTYPE_ARM64_ALL: u32 = 0;

pub const LC_SEGMENT_64: u32 = 0x19;
pub const LC_UUID: u32 = 0x1B;

/// `mach_header_64.filetype` of a main executable.
pub const MH_EXECUTE: u32 = 0x2;

/// Index of the main executable among dyld's loaded images, from each image's
/// `(magic, filetype)`.
///
/// Image 0 is not the game while an inserted library's initializer runs: dyld lists the
/// `DYLD_INSERT_LIBRARIES` images first then (measured on macOS 15.8 with the 2.06.1 game:
/// image 0 was the inserted dylib itself). So the main executable is found by type, not
/// position. Exactly one 64-bit `MH_EXECUTE` image is required; none or several is `None`.
pub fn main_executable_index(images: impl IntoIterator<Item = (u32, u32)>) -> Option<usize> {
    let mut found = None;
    for (i, (magic, filetype)) in images.into_iter().enumerate() {
        if magic == MH_MAGIC_64 && filetype == MH_EXECUTE {
            if found.is_some() {
                return None;
            }
            found = Some(i);
        }
    }
    found
}

pub const ZTS_PACKAGE: &str = "N2pa26ResourceLoadWorker_PackageE";
pub const ZTS_BASE: &str = "N2pa22BaseResourceLoadWorkerE";
pub const ZTS_HANDLER_PAZ: &str = "N2pa19ResourceHandler_PazE";
pub const ZTS_FILE_LOADER_APPLE: &str = "N2pa15FileLoaderAppleE";
pub const LOAD_ASYNC_STRING: &str = "ResourceLoadWorker_Package::loadResourceFileAsync()";

/// `ldr x0, [x0, #0x18]; ldr x8, [x0]; ldr x3, [x8, #0x30]; br x3`
const SIZE_SHAPE_ARM64: [u32; 4] = [0xF940_0C00, 0xF940_0008, 0xF940_1903, 0xD61F_0060];
/// `ldr x0, [x0, #0x20]`
const EXISTS_LDR_X0_20: u32 = 0xF940_1000;
/// `mov w0, #0x48` (Handler allocation size in `ResourceLoadWorker_Package::open`)
const MOV_W0_0X48: u32 = 0x5280_0900;
/// `mov w1, #0` (O_RDONLY in `FileLoaderApple::openFile`)
const MOV_W1_0: u32 = 0x5280_0001;
/// `cmn w0, #1` (`fd == -1` check right after `open`)
const CMN_W0_1: u32 = 0x3100_041F;
/// `strb w8, [x21, #0xc]` (`b0c = 1` in `FileLoaderApple::openFile`)
const STRB_W8_X21_0C: u32 = 0x3900_32A8;

#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub struct MacSlots {
    pub open: usize,
    pub exists: usize,
    pub size: usize,
    pub load_async: usize,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MacBuildId {
    pub exe_size: u64,
    pub uuid: [u8; 16],
    pub paver: Vec<u8>,
}

#[derive(Debug)]
pub struct KnownMacBuild {
    pub name: &'static str,
    pub exe_size: u64,
    pub uuid: [u8; 16],
    pub paver: &'static [u8],
    pub package_vtable_rva: u32,
    pub slot_count: usize,
    pub slots: MacSlots,
    pub file_loader_vtable_rva: u32,
    pub file_loader_slot_count: usize,
    pub file_loader_open_slot: usize,
}

/// Known macOS Apple Silicon builds measured from `CrimsonDesert_Steam`.
pub static KNOWN_MACOS_BUILDS: &[KnownMacBuild] = &[
    // 2.06.1 macOS (CFBundleShortVersionString 1.0.35 / CFBundleVersion 496, 164,892,656 B).
    KnownMacBuild {
        name: "2.06.1-macos",
        exe_size: 164_892_656,
        uuid: [
            0x3c, 0x7e, 0x95, 0xb5, 0xf3, 0x76, 0x38, 0x10,
            0xa9, 0x03, 0x76, 0x41, 0xda, 0x55, 0x02, 0xc0,
        ],
        paver: &[
            0x02, 0x00, 0x06, 0x00, 0x01, 0x00, 0x01, 0x00, 0x00, 0x00, 0x06, 0x00, 0x00, 0x00,
            0x64, 0x6c, 0x63, 0x5f, 0x30, 0x31, 0x0c, 0x00, 0x00, 0x00, 0x75, 0x3f, 0xe9, 0x79,
        ],
        package_vtable_rva: 0x081B_6F08,
        slot_count: 16,
        slots: MacSlots { open: 4, exists: 12, size: 13, load_async: 15 },
        file_loader_vtable_rva: 0x0845_EF28,
        file_loader_slot_count: 7,
        file_loader_open_slot: 2,
    },
    // 2.07 macOS (CFBundleShortVersionString 1.0.35 / CFBundleVersion 524, 165,851,184 B). Same
    // slot numbers as 2.06.1; this build still ships Itanium RTTI, so locate_macos needs no change.
    KnownMacBuild {
        name: "2.07-macos",
        exe_size: 165_851_184,
        uuid: [
            0xc3, 0x0c, 0x1f, 0xc9, 0x75, 0x34, 0x38, 0x4d,
            0x90, 0xeb, 0xc0, 0xb0, 0x8c, 0xd9, 0x1f, 0x9a,
        ],
        paver: &[
            0x02, 0x00, 0x07, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x06, 0x00, 0x00, 0x00,
            0x64, 0x6c, 0x63, 0x5f, 0x30, 0x31, 0x0d, 0x00, 0x00, 0x00, 0x92, 0xa9, 0x75, 0xa0,
        ],
        package_vtable_rva: 0x0826_8768,
        slot_count: 16,
        slots: MacSlots { open: 4, exists: 12, size: 13, load_async: 15 },
        file_loader_vtable_rva: 0x0851_CCF8,
        file_loader_slot_count: 7,
        file_loader_open_slot: 2,
    },
    // 2.07.01 macOS (CFBundleShortVersionString 1.0.35 / CFBundleVersion 528, 165,851,184 B, the
    // 2.07 size). The locator finds both classes at the 2.07 addresses with the 2.07 slots.
    KnownMacBuild {
        name: "2.07.01-macos",
        exe_size: 165_851_184,
        uuid: [
            0xe0, 0xea, 0x7b, 0x68, 0x8e, 0x93, 0x36, 0x8d,
            0xa3, 0x6e, 0x2e, 0x9f, 0xba, 0x16, 0xb3, 0x67,
        ],
        paver: &[
            0x02, 0x00, 0x07, 0x00, 0x01, 0x00, 0x01, 0x00, 0x00, 0x00, 0x06, 0x00, 0x00, 0x00,
            0x64, 0x6c, 0x63, 0x5f, 0x30, 0x31, 0x0e, 0x00, 0x00, 0x00, 0x7b, 0xf9, 0x5c, 0xa3,
        ],
        package_vtable_rva: 0x0826_8768,
        slot_count: 16,
        slots: MacSlots { open: 4, exists: 12, size: 13, load_async: 15 },
        file_loader_vtable_rva: 0x0851_CCF8,
        file_loader_slot_count: 7,
        file_loader_open_slot: 2,
    },
    // 2.07.03 macOS (CFBundleShortVersionString 1.0.35 / CFBundleVersion 536, 165,869,984 B). Same
    // slots as 2.07; both classes moved (Package 0x826D248, FileLoaderApple 0x85217D8). There is
    // no 2.07.02 Mac pin: the Mac copy read here is already 2.07.03.
    KnownMacBuild {
        name: "2.07.03-macos",
        exe_size: 165_869_984,
        uuid: [
            0xb6, 0x3d, 0xe7, 0x4a, 0x9a, 0x07, 0x3f, 0x2a,
            0xb1, 0xe1, 0xbb, 0x94, 0xba, 0x40, 0x1a, 0x43,
        ],
        paver: &[
            0x02, 0x00, 0x07, 0x00, 0x03, 0x00, 0x01, 0x00, 0x00, 0x00, 0x06, 0x00, 0x00, 0x00,
            0x64, 0x6c, 0x63, 0x5f, 0x30, 0x31, 0x10, 0x00, 0x00, 0x00, 0x48, 0xa5, 0xb8, 0xb0,
        ],
        package_vtable_rva: 0x0826_D248,
        slot_count: 16,
        slots: MacSlots { open: 4, exists: 12, size: 13, load_async: 15 },
        file_loader_vtable_rva: 0x0852_17D8,
        file_loader_slot_count: 7,
        file_loader_open_slot: 2,
    },
];

impl KnownMacBuild {
    pub fn id(&self) -> MacBuildId {
        MacBuildId {
            exe_size: self.exe_size,
            uuid: self.uuid,
            paver: self.paver.to_vec(),
        }
    }
}

pub fn describe_mac(id: &MacBuildId) -> String {
    format!(
        "exe_size={} macho_uuid={} paver={}",
        id.exe_size,
        hex(&id.uuid),
        hex(&id.paver)
    )
}

pub fn known_macos_build(running: &MacBuildId) -> Option<&'static KnownMacBuild> {
    KNOWN_MACOS_BUILDS.iter().find(|k| k.id() == *running)
}

pub fn check_macos_build(header: &Header, running: &MacBuildId) -> Result<&'static KnownMacBuild, String> {
    let known = known_macos_build(running).ok_or_else(|| {
        let names = KNOWN_MACOS_BUILDS.iter().map(|k| k.name).collect::<Vec<_>>().join(", ");
        format!("unknown macOS game build ({}); this plugin knows only {names}", describe_mac(running))
    })?;
    let Some(hdr_uuid) = header.macho_uuid else {
        return Err("manifest header has no macho_uuid (written for Windows?)".into());
    };
    let wrote = MacBuildId {
        exe_size: header.exe_size,
        uuid: hdr_uuid,
        paver: header.paver.clone(),
    };
    if wrote != *running {
        let mut diffs = Vec::new();
        if wrote.exe_size != running.exe_size {
            diffs.push(format!("exe_size manifest={} game={}", wrote.exe_size, running.exe_size));
        }
        if wrote.uuid != running.uuid {
            diffs.push(format!("macho_uuid manifest={} game={}", hex(&wrote.uuid), hex(&running.uuid)));
        }
        if wrote.paver != running.paver {
            diffs.push(format!("paver manifest={} game={}", hex(&wrote.paver), hex(&running.paver)));
        }
        return Err(format!("manifest was written for another game build: {}", diffs.join("; ")));
    }
    Ok(known)
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Segment64 {
    pub name: String,
    pub vmaddr: u64,
    pub vmsize: u64,
    pub fileoff: u64,
    pub filesize: u64,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MachoHeaders {
    pub uuid: [u8; 16],
    pub text: Segment64,
    pub data_const: Segment64,
}

fn u32_le(b: &[u8], off: usize) -> Option<u32> {
    Some(u32::from_le_bytes(b.get(off..off + 4)?.try_into().ok()?))
}

fn u64_le(b: &[u8], off: usize) -> Option<u64> {
    Some(u64::from_le_bytes(b.get(off..off + 8)?.try_into().ok()?))
}

/// Parses a 64-bit plain ARM64 Mach-O header and extracts `LC_UUID`, `__TEXT`, and `__DATA_CONST`.
pub fn parse_macho_headers(bytes: &[u8]) -> Result<MachoHeaders, String> {
    if bytes.len() < 32 {
        return Err("Mach-O header too short".into());
    }
    let magic = u32_le(bytes, 0).unwrap();
    if magic != MH_MAGIC_64 {
        return Err(format!("not a 64-bit Mach-O (magic={magic:#x})"));
    }
    let cputype = u32_le(bytes, 4).unwrap();
    let cpusubtype = u32_le(bytes, 8).unwrap() & 0x00FF_FFFF;
    if cputype != CPU_TYPE_ARM64 {
        return Err(format!("expected ARM64 Mach-O (cputype={cputype:#x})"));
    }
    if cpusubtype != CPU_SUBTYPE_ARM64_ALL {
        return Err(format!("unsupported ARM64 subtype {cpusubtype:#x} (PAC/ARM64e refused)"));
    }
    let ncmds = u32_le(bytes, 16).unwrap() as usize;
    let sizeofcmds = u32_le(bytes, 20).unwrap() as usize;
    if 32 + sizeofcmds > bytes.len() {
        return Err("Mach-O load commands extend past buffer".into());
    }

    let mut uuid: Option<[u8; 16]> = None;
    let mut text: Option<Segment64> = None;
    let mut data_const: Option<Segment64> = None;
    let mut off = 32usize;
    for _ in 0..ncmds {
        let cmd = u32_le(bytes, off).ok_or("truncated load command")?;
        let cmdsize = u32_le(bytes, off + 4).ok_or("truncated cmdsize")? as usize;
        if cmdsize < 8 || off + cmdsize > 32 + sizeofcmds {
            return Err("invalid load command size".into());
        }
        if cmd == LC_UUID && cmdsize >= 24 {
            let mut u = [0u8; 16];
            u.copy_from_slice(&bytes[off + 8..off + 24]);
            uuid = Some(u);
        } else if cmd == LC_SEGMENT_64 && cmdsize >= 72 {
            let raw_name = &bytes[off + 8..off + 24];
            let end = raw_name.iter().position(|&b| b == 0).unwrap_or(raw_name.len());
            let name = String::from_utf8_lossy(&raw_name[..end]).into_owned();
            let seg = Segment64 {
                name: name.clone(),
                vmaddr: u64_le(bytes, off + 24).unwrap(),
                vmsize: u64_le(bytes, off + 32).unwrap(),
                fileoff: u64_le(bytes, off + 40).unwrap(),
                filesize: u64_le(bytes, off + 48).unwrap(),
            };
            if name == "__TEXT" {
                text = Some(seg);
            } else if name == "__DATA_CONST" {
                data_const = Some(seg);
            }
        }
        off += cmdsize;
    }

    Ok(MachoHeaders {
        uuid: uuid.ok_or("Mach-O has no LC_UUID")?,
        text: text.ok_or("Mach-O has no __TEXT segment")?,
        data_const: data_const.ok_or("Mach-O has no __DATA_CONST segment")?,
    })
}

/// View over `__TEXT` and `__DATA_CONST` of a Mach-O image, either on-disk (chained fixups) or
/// live in memory (already rebased by dyld with `slide`).
pub struct MachoImage<'a> {
    pub hdr: MachoHeaders,
    pub text: &'a [u8],
    pub data_const: &'a [u8],
    /// Live virtual address of `__TEXT` (`link_text_vmaddr + slide`).
    pub live_text_base: u64,
    /// True when pointers in `__DATA_CONST` are on-disk `DYLD_CHAINED_PTR_64_OFFSET` entries.
    pub chained_on_disk: bool,
}

impl<'a> MachoImage<'a> {
    /// Constructs a view over a whole Mach-O file read from disk (for offline testing).
    pub fn from_file_bytes(file: &'a [u8]) -> Result<Self, String> {
        let hdr = parse_macho_headers(file)?;
        let t0 = hdr.text.fileoff as usize;
        let t1 = t0.checked_add(hdr.text.filesize as usize).ok_or("__TEXT overflow")?;
        let d0 = hdr.data_const.fileoff as usize;
        let d1 = d0.checked_add(hdr.data_const.filesize as usize).ok_or("__DATA_CONST overflow")?;
        let text = file.get(t0..t1).ok_or("__TEXT out of file bounds")?;
        let data_const = file.get(d0..d1).ok_or("__DATA_CONST out of file bounds")?;
        Ok(MachoImage {
            live_text_base: hdr.text.vmaddr,
            hdr,
            text,
            data_const,
            chained_on_disk: true,
        })
    }

    /// Constructs a view over the running process's main Mach-O image in memory.
    ///
    /// # Safety
    /// `header_ptr` and `slide` must be `_dyld_get_image_header(i)` and
    /// `_dyld_get_image_vmaddr_slide(i)` for the main executable's index `i`
    /// (see [`main_executable_index`]; it is not image 0 inside an inserted library).
    #[cfg(target_os = "macos")]
    pub unsafe fn from_live_memory(header_ptr: *const u8, slide: isize) -> Result<Self, String> {
        if header_ptr.is_null() {
            return Err("Mach-O header pointer is null".into());
        }
        // Read the 32-byte mach_header_64 first so we never over-read past the load commands.
        let head32 = core::slice::from_raw_parts(header_ptr, 32);
        let magic = u32_le(head32, 0).unwrap_or(0);
        if magic != MH_MAGIC_64 {
            return Err(format!("not a 64-bit Mach-O (magic={magic:#x})"));
        }
        let sizeofcmds = u32_le(head32, 20).unwrap_or(0) as usize;
        if sizeofcmds > 0x4_0000 {
            return Err(format!("Mach-O sizeofcmds {sizeofcmds:#x} exceeds 256 KiB limit"));
        }
        let probe = core::slice::from_raw_parts(header_ptr, 32 + sizeofcmds);
        let hdr = parse_macho_headers(probe)?;
        if hdr.text.filesize > hdr.text.vmsize || hdr.data_const.filesize > hdr.data_const.vmsize {
            return Err("Mach-O segment filesize exceeds vmsize".into());
        }
        let dc_off = hdr
            .data_const
            .vmaddr
            .checked_sub(hdr.text.vmaddr)
            .ok_or_else(|| "Mach-O __DATA_CONST vmaddr precedes __TEXT vmaddr".to_string())?;
        if u32::try_from(dc_off).is_err() {
            return Err(format!("Mach-O __DATA_CONST RVA {dc_off:#x} exceeds u32"));
        }
        let live_text = hdr.text.vmaddr.wrapping_add(slide as u64);
        let live_dc = hdr.data_const.vmaddr.wrapping_add(slide as u64);
        let text = core::slice::from_raw_parts(live_text as *const u8, hdr.text.filesize as usize);
        let data_const = core::slice::from_raw_parts(live_dc as *const u8, hdr.data_const.filesize as usize);
        Ok(MachoImage {
            hdr,
            text,
            data_const,
            live_text_base: live_text,
            chained_on_disk: false,
        })
    }

    #[inline]
    pub fn data_const_rva(&self) -> u32 {
        self.hdr.data_const.vmaddr.saturating_sub(self.hdr.text.vmaddr) as u32
    }

    #[inline]
    fn decode_ptr(&self, raw: u64) -> Option<u32> {
        if self.chained_on_disk {
            // DYLD_CHAINED_PTR_64_OFFSET: bit 63 = bind (0 = rebase), low 36 bits = target offset from __TEXT.
            if (raw >> 63) & 1 != 0 {
                return None;
            }
            let rva = raw & ((1u64 << 36) - 1);
            u32::try_from(rva).ok()
        } else {
            let rva = raw.checked_sub(self.live_text_base)?;
            u32::try_from(rva).ok()
        }
    }

    #[inline]
    pub fn is_text_rva(&self, rva: u32) -> bool {
        rva > 0 && (rva as usize) < self.text.len()
    }

    #[inline]
    pub fn text_u32(&self, rva: u32) -> Option<u32> {
        u32_le(self.text, rva as usize)
    }

    #[inline]
    pub fn data_const_u64_at_rva(&self, rva: u32) -> Option<u64> {
        let off = rva.checked_sub(self.data_const_rva())? as usize;
        u64_le(self.data_const, off)
    }

    fn find_bytes_in_text(&self, needle: &[u8]) -> Vec<u32> {
        let mut out = Vec::new();
        if needle.is_empty() || needle.len() > self.text.len() {
            return out;
        }
        let first = needle[0];
        let mut i = 0usize;
        let last = self.text.len() - needle.len();
        while i <= last {
            if self.text[i] == first && &self.text[i..i + needle.len()] == needle {
                out.push(i as u32);
                if out.len() >= 8 {
                    break;
                }
            }
            i += 1;
        }
        out
    }

    fn find_ptrs_in_data_const(&self, target_rva: u32) -> Vec<u32> {
        let mut out = Vec::new();
        let dc_rva = self.data_const_rva();
        let mut off = 0usize;
        while off + 8 <= self.data_const.len() {
            let raw = u64::from_le_bytes(self.data_const[off..off + 8].try_into().unwrap());
            if self.decode_ptr(raw) == Some(target_rva) {
                out.push(dc_rva + off as u32);
            }
            off += 8;
        }
        out
    }
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MacClassInfo {
    pub name: &'static str,
    pub zts_rva: u32,
    pub zti_rva: u32,
    pub vtable_rva: u32,
    pub entries: Vec<u64>,
    pub entry_rvas: Vec<u32>,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MacLocated {
    pub package: MacClassInfo,
    pub base: MacClassInfo,
    pub handler_paz: Option<MacClassInfo>,
    pub slots: MacSlots,
}

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct MacFileLoaderLocated {
    pub class: MacClassInfo,
    pub open_slot: usize,
}

pub fn find_class_macos(img: &MachoImage, zts: &'static str) -> Result<MacClassInfo, String> {
    let mut needle = zts.as_bytes().to_vec();
    needle.push(0);
    let hits = img.find_bytes_in_text(&needle);
    let zts_rva = match hits.as_slice() {
        [h] => *h,
        [] => return Err(format!("Itanium RTTI _ZTS {zts} not found")),
        _ => return Err(format!("Itanium RTTI _ZTS {zts} found {} times", hits.len())),
    };
    let zti_name_refs = img.find_ptrs_in_data_const(zts_rva);
    let zti_rva = match zti_name_refs.as_slice() {
        [r] if *r >= 8 => *r - 8,
        [] => return Err(format!("{zts}: no _ZTI references _ZTS at {zts_rva:#x}")),
        _ => return Err(format!("{zts}: {} _ZTI candidates reference _ZTS", zti_name_refs.len())),
    };
    let mut primary_vtables = Vec::new();
    for vref in img.find_ptrs_in_data_const(zti_rva) {
        let Some(off_to_top) = vref.checked_sub(8).and_then(|o| img.data_const_u64_at_rva(o)) else {
            continue;
        };
        if off_to_top != 0 {
            continue;
        }
        let Some(vt_rva) = vref.checked_add(8) else {
            continue;
        };
        if let Some(first_raw) = img.data_const_u64_at_rva(vt_rva) {
            if let Some(first_rva) = img.decode_ptr(first_raw) {
                if img.is_text_rva(first_rva) {
                    primary_vtables.push(vt_rva);
                }
            }
        }
    }
    let vtable_rva = match primary_vtables.as_slice() {
        [v] => *v,
        [] => return Err(format!("{zts}: no primary vtable references _ZTI at {zti_rva:#x}")),
        _ => return Err(format!("{zts}: {} primary vtables reference _ZTI", primary_vtables.len())),
    };

    let mut entries = Vec::new();
    let mut entry_rvas = Vec::new();
    for i in 0..64u32 {
        let Some(slot_rva) = vtable_rva.checked_add(i * 8) else {
            break;
        };
        let Some(raw) = img.data_const_u64_at_rva(slot_rva) else {
            break;
        };
        let Some(rva) = img.decode_ptr(raw) else {
            break;
        };
        if !img.is_text_rva(rva) {
            break;
        }
        entries.push(img.live_text_base.wrapping_add(rva as u64));
        entry_rvas.push(rva);
    }
    if entries.is_empty() {
        return Err(format!("{zts}: primary vtable at {vtable_rva:#x} has no code entries"));
    }
    Ok(MacClassInfo { name: zts, zts_rva, zti_rva, vtable_rva, entries, entry_rvas })
}

/// Decodes the target RVA of an ARM64 PC-relative intra-function branch (`b`, `b.cond`, `cbz`,
/// `cbnz`, `tbz`, `tbnz`), or `None` if `w` is not one of those instructions.
fn arm64_branch_target(pc: u32, w: u32) -> Option<u32> {
    let offset_insns: i64 = if (w & 0xFC00_0000) == 0x1400_0000 {
        // B imm26
        let mut v = (w & 0x03FF_FFFF) as i64;
        if (v & (1 << 25)) != 0 {
            v |= !((1i64 << 26) - 1);
        }
        v
    } else if (w & 0xFF00_0010) == 0x5400_0000 || (w & 0x7E00_0000) == 0x3400_0000 {
        // B.cond / CBZ / CBNZ imm19
        let mut v = ((w >> 5) & 0x7_FFFF) as i64;
        if (v & (1 << 18)) != 0 {
            v |= !((1i64 << 19) - 1);
        }
        v
    } else if (w & 0x7E00_0000) == 0x3600_0000 {
        // TBZ / TBNZ imm14
        let mut v = ((w >> 5) & 0x3FFF) as i64;
        if (v & (1 << 13)) != 0 {
            v |= !((1i64 << 14) - 1);
        }
        v
    } else {
        return None;
    };
    let tgt = pc as i64 + (offset_insns << 2);
    u32::try_from(tgt).ok()
}

/// True when the ARM64 function starting at `fn_rva` (following intra-function forward branches
/// into cold blocks past a hot-path `ret`, bounded to `max_insns`) computes an address in
/// `targets` via `adrp Xd, page` followed by `add Xd, Xd, #imm12`.
fn has_adrp_add_to(img: &MachoImage, fn_rva: u32, max_insns: usize, targets: &[u32]) -> bool {
    let mut page_of_reg = [None::<i64>; 32];
    let limit = fn_rva.saturating_add((max_insns as u32).saturating_mul(4));
    let mut max_reach = fn_rva;
    for i in 0..max_insns {
        let Some(pc) = fn_rva.checked_add((i as u32).saturating_mul(4)) else { break };
        let Some(w) = img.text_u32(pc) else { break };
        if let Some(tgt) = arm64_branch_target(pc, w) {
            if tgt > pc && tgt < limit {
                max_reach = max_reach.max(tgt);
            }
        }
        // ADRP: op=1 (bit 31), bits 28..24 = 10000 -> (w & 0x9F00_0000) == 0x9000_0000
        if (w & 0x9F00_0000) == 0x9000_0000 {
            let rd = (w & 0x1F) as usize;
            let immlo = ((w >> 29) & 0x3) as i64;
            let immhi = ((w >> 5) & 0x7_FFFF) as i64;
            let mut imm = (immhi << 2) | immlo;
            if (imm & (1 << 20)) != 0 {
                imm |= !((1i64 << 21) - 1);
            }
            let page = ((pc as i64) & !0xFFF) + (imm << 12);
            page_of_reg[rd] = Some(page);
            continue;
        }
        // ADD (immediate, 64-bit, shift=0): (w & 0xFFC0_0000) == 0x9100_0000
        if (w & 0xFFC0_0000) == 0x9100_0000 {
            let rd = (w & 0x1F) as usize;
            let rn = ((w >> 5) & 0x1F) as usize;
            let imm12 = ((w >> 10) & 0xFFF) as i64;
            if let Some(pg) = page_of_reg[rn] {
                if let Ok(target) = u32::try_from(pg + imm12) {
                    if targets.contains(&target) {
                        return true;
                    }
                }
            }
            page_of_reg[rd] = None;
            continue;
        }
        // Stop at an unconditional `ret` or backward `b` once past all known forward branch targets.
        let is_ret = w == 0xD65F_03C0;
        let is_back_b = (w & 0xFC00_0000) == 0x1400_0000
            && arm64_branch_target(pc, w).is_some_and(|t| t <= pc);
        if (is_ret || is_back_b) && pc >= max_reach && i > 4 {
            break;
        }
    }
    false
}

/// Direct `bl <imm26>` calls inside `fn_rva` (first `max_insns`) that target another slot in `slot_rvas`.
fn direct_bl_to_slots(img: &MachoImage, fn_rva: u32, max_insns: usize, slot_rvas: &[u32], skip: usize) -> Vec<usize> {
    let mut out = Vec::new();
    for i in 0..max_insns {
        let Some(pc) = fn_rva.checked_add((i as u32).saturating_mul(4)) else { break };
        let Some(w) = img.text_u32(pc) else { break };
        if (w & 0xFC00_0000) == 0x9400_0000 {
            let mut imm26 = (w & 0x03FF_FFFF) as i64;
            if (imm26 & (1 << 25)) != 0 {
                imm26 |= !((1i64 << 26) - 1);
            }
            if let Ok(tgt) = u32::try_from(pc as i64 + (imm26 << 2)) {
                if tgt > 0 {
                    for (j, &s) in slot_rvas.iter().enumerate() {
                        if j != skip && s == tgt && !out.contains(&j) {
                            out.push(j);
                        }
                    }
                }
            }
        }
        if w == 0xD65F_03C0 && i > 4 {
            break;
        }
    }
    out
}

fn contains_word(img: &MachoImage, fn_rva: u32, max_insns: usize, want: u32) -> bool {
    for i in 0..max_insns {
        let Some(pc) = fn_rva.checked_add((i as u32).saturating_mul(4)) else { break };
        let Some(w) = img.text_u32(pc) else { break };
        if w == want {
            return true;
        }
        if w == 0xD65F_03C0 && i > 4 {
            break;
        }
    }
    false
}

pub fn locate_macos(img: &MachoImage) -> Result<MacLocated, String> {
    let package = find_class_macos(img, ZTS_PACKAGE)?;
    let base = find_class_macos(img, ZTS_BASE)?;
    let handler_paz = find_class_macos(img, ZTS_HANDLER_PAZ).ok();

    let n = package.entry_rvas.len();

    // 1. load_async: unique slot referencing "ResourceLoadWorker_Package::loadResourceFileAsync()".
    let mut sneedle = LOAD_ASYNC_STRING.as_bytes().to_vec();
    sneedle.push(0);
    let strs = img.find_bytes_in_text(&sneedle);
    if strs.is_empty() {
        return Err(format!("string \"{LOAD_ASYNC_STRING}\" not found in __TEXT"));
    }
    let la: Vec<usize> = (0..n)
        .filter(|&i| has_adrp_add_to(img, package.entry_rvas[i], 512, &strs))
        .collect();
    let load_async = match la.as_slice() {
        [i] => *i,
        _ => return Err(format!("loadAsync: {} slots reference its name string (want 1)", la.len())),
    };

    // 2. open: unique other vtable slot called directly via `bl` from loadAsync AND allocates 0x48 bytes.
    let calls = direct_bl_to_slots(img, package.entry_rvas[load_async], 256, &package.entry_rvas, load_async);
    let open_hits: Vec<usize> = calls
        .into_iter()
        .filter(|&j| contains_word(img, package.entry_rvas[j], 128, MOV_W0_0X48))
        .collect();
    let open = match open_hits.as_slice() {
        [j] => *j,
        _ => return Err(format!("open: {} direct bl targets from loadAsync allocate 0x48 B (want 1)", open_hits.len())),
    };

    // 3. exists: `ldr x0, [x0, #0x20]; b <target>` tail-call forwarding to PackFileResourceMap::find.
    let mut ex = Vec::new();
    for i in 0..n {
        let rva = package.entry_rvas[i];
        let (Some(w0), Some(w1)) = (img.text_u32(rva), rva.checked_add(4).and_then(|a| img.text_u32(a))) else {
            continue;
        };
        if w0 == EXISTS_LDR_X0_20 && (w1 & 0xFC00_0000) == 0x1400_0000 {
            ex.push(i);
        }
    }
    let exists = match ex.as_slice() {
        [i] => *i,
        _ => return Err(format!("exists: {} slots match ARM64 shape (want 1)", ex.len())),
    };

    // 4. getFileSize: inherited from BaseResourceLoadWorker + exact 4-insn forwarding shape.
    // Read base's slot directly at `base.vtable_rva + i * 8` because BaseResourceLoadWorker is
    // abstract and has `__cxa_pure_virtual` external bind pointers in earlier slots (e.g. 2, 3).
    let mut sz = Vec::new();
    for i in 0..n {
        let Some(base_slot) = base.vtable_rva.checked_add((i as u32) * 8) else {
            continue;
        };
        let Some(base_raw) = img.data_const_u64_at_rva(base_slot) else {
            continue;
        };
        if img.decode_ptr(base_raw) != Some(package.entry_rvas[i]) {
            continue;
        }
        let rva = package.entry_rvas[i];
        let words = [
            img.text_u32(rva),
            rva.checked_add(4).and_then(|a| img.text_u32(a)),
            rva.checked_add(8).and_then(|a| img.text_u32(a)),
            rva.checked_add(12).and_then(|a| img.text_u32(a)),
        ];
        if words == SIZE_SHAPE_ARM64.map(Some) {
            sz.push(i);
        }
    }
    let size = match sz.as_slice() {
        [i] => *i,
        _ => return Err(format!("getFileSize: {} inherited slots match ARM64 shape (want 1)", sz.len())),
    };

    let slots = MacSlots { open, exists, size, load_async };
    let all = [open, exists, size, load_async];
    for (k, a) in all.iter().enumerate() {
        if all[k + 1..].contains(a) {
            return Err(format!("macOS slots are not distinct: {slots:?}"));
        }
    }
    Ok(MacLocated { package, base, handler_paz, slots })
}

pub fn locate_file_loader_macos(img: &MachoImage) -> Result<MacFileLoaderLocated, String> {
    let class = find_class_macos(img, ZTS_FILE_LOADER_APPLE)?;
    let mut open_hits = Vec::new();
    for (i, &rva) in class.entry_rvas.iter().enumerate() {
        let mut saw_open_seq = false;
        let mut saw_b0c = false;
        for k in 0..80u32 {
            let Some(pc) = rva.checked_add(k * 4) else { break };
            let Some(w) = img.text_u32(pc) else { break };
            if w == MOV_W1_0 {
                let w1 = pc.checked_add(4).and_then(|a| img.text_u32(a)).unwrap_or(0);
                let w2 = pc.checked_add(8).and_then(|a| img.text_u32(a)).unwrap_or(0);
                if (w1 & 0xFC00_0000) == 0x9400_0000 && w2 == CMN_W0_1 {
                    saw_open_seq = true;
                }
            }
            if w == STRB_W8_X21_0C {
                saw_b0c = true;
            }
            if w == 0xD65F_03C0 && k > 4 {
                break;
            }
        }
        if saw_open_seq && saw_b0c {
            open_hits.push(i);
        }
    }
    let open_slot = match open_hits.as_slice() {
        [i] => *i,
        _ => {
            return Err(format!(
                "FileLoaderApple::openFile: {} slots match POSIX open + b0c shape (want 1)",
                open_hits.len()
            ));
        }
    };
    Ok(MacFileLoaderLocated { class, open_slot })
}

pub fn cross_check_macos(loc: &MacLocated, known: &KnownMacBuild) -> Result<(), String> {
    if loc.package.entries.len() != known.slot_count {
        return Err(format!(
            "Package vtable has {} slots, {} expects {}",
            loc.package.entries.len(),
            known.name,
            known.slot_count
        ));
    }
    if loc.package.vtable_rva != known.package_vtable_rva {
        return Err(format!(
            "Package vtable at {:#x}, {} expects {:#x}",
            loc.package.vtable_rva, known.name, known.package_vtable_rva
        ));
    }
    if loc.slots != known.slots {
        return Err(format!(
            "macOS slots {:?} disagree with {}'s {:?}",
            loc.slots, known.name, known.slots
        ));
    }
    Ok(())
}

pub fn cross_check_file_loader_macos(fl: &MacFileLoaderLocated, known: &KnownMacBuild) -> Result<(), String> {
    if fl.class.entries.len() != known.file_loader_slot_count {
        return Err(format!(
            "FileLoaderApple vtable has {} slots, {} expects {}",
            fl.class.entries.len(),
            known.name,
            known.file_loader_slot_count
        ));
    }
    if fl.class.vtable_rva != known.file_loader_vtable_rva {
        return Err(format!(
            "FileLoaderApple vtable at {:#x}, {} expects {:#x}",
            fl.class.vtable_rva, known.name, known.file_loader_vtable_rva
        ));
    }
    if fl.open_slot != known.file_loader_open_slot {
        return Err(format!(
            "FileLoaderApple open slot ({}) disagrees with {}'s ({})",
            fl.open_slot, known.name, known.file_loader_open_slot
        ));
    }
    Ok(())
}
