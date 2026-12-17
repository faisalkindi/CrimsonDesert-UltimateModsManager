//! Build gate (fail closed): the running game must be a build compiled into this plugin, and the
//! manifest must have been written for exactly that build.

use crate::locate::Slots;
use crate::manifest::Header;
use crate::sha256::hex;

#[derive(Clone, Debug, PartialEq, Eq)]
pub struct BuildId {
    pub exe_size: u64,
    pub pe_timestamp: u32,
    pub size_of_image: u32,
    pub paver: Vec<u8>,
}

#[derive(Debug)]
pub struct KnownBuild {
    pub name: &'static str,
    pub exe_size: u64,
    pub pe_timestamp: u32,
    pub size_of_image: u32,
    pub paver: &'static [u8],
    /// Expected results of the runtime locator on this build (cross-check; disagreement = refuse).
    pub package_vtable_rva: u32,
    pub slot_count: usize,
    pub slots: Slots,
    /// Expected `pa::FileLoaderWindows` vtable (used only when the manifest lists a staged `0.pathc`).
    pub file_loader_vtable_rva: u32,
    pub file_loader_slot_count: usize,
    pub file_loader_open_slot: usize,
}

/// Known builds read from D:\Projects\cd-game-copies\{2.06, 2.06.1, 2.07, 2.07.01, 2.07.02, 2.07.03}.
pub static KNOWN_BUILDS: &[KnownBuild] = &[
    // 2.06 (Steam build 26949954, exe 327,148,952 B, FileVersion 1.0.0.3840).
    KnownBuild {
        name: "2.06",
        exe_size: 327_148_952,
        pe_timestamp: 0x6B07_E5E9,
        size_of_image: 0x13D0_5000,
        paver: &[
            0x02, 0x00, 0x06, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x06, 0x00, 0x00, 0x00, 0x64, 0x6c, 0x63,
            0x5f, 0x30, 0x31, 0x0b, 0x00, 0x00, 0x00, 0x40, 0x98, 0xbd, 0xe1,
        ],
        package_vtable_rva: 0x05CC_A718,
        slot_count: 15,
        slots: Slots { open: 3, exists: 11, size: 12, load_async: 14 },
        file_loader_vtable_rva: 0x05CC_0978,
        file_loader_slot_count: 6,
        file_loader_open_slot: 1,
    },
    // 2.06.1 (Steam build 27031466, exe 333,369,752 B, FileVersion 1.0.0.3850).
    KnownBuild {
        name: "2.06.1",
        exe_size: 333_369_752,
        pe_timestamp: 0x6B0D_18E9,
        size_of_image: 0x142F_3000,
        paver: &[
            0x02, 0x00, 0x06, 0x00, 0x01, 0x00, 0x01, 0x00, 0x00, 0x00, 0x06, 0x00, 0x00, 0x00, 0x64, 0x6c, 0x63,
            0x5f, 0x30, 0x31, 0x0c, 0x00, 0x00, 0x00, 0x75, 0x3f, 0xe9, 0x79,
        ],
        package_vtable_rva: 0x05CC_A6E8,
        slot_count: 15,
        slots: Slots { open: 3, exists: 11, size: 12, load_async: 14 },
        file_loader_vtable_rva: 0x05CC_0898,
        file_loader_slot_count: 6,
        file_loader_open_slot: 1,
    },
    // 2.07 (Steam build 27279318, exe 325,690,264 B, FileVersion 1.0.0.3999). Built without RTTI:
    // both vtables are found from their anchor strings (locate.rs).
    KnownBuild {
        name: "2.07",
        exe_size: 325_690_264,
        pe_timestamp: 0x6B19_6C20,
        size_of_image: 0x13BA_7000,
        paver: &[
            0x02, 0x00, 0x07, 0x00, 0x00, 0x00, 0x01, 0x00, 0x00, 0x00, 0x06, 0x00, 0x00, 0x00, 0x64, 0x6c, 0x63,
            0x5f, 0x30, 0x31, 0x0d, 0x00, 0x00, 0x00, 0x92, 0xa9, 0x75, 0xa0,
        ],
        package_vtable_rva: 0x05D0_C6E0,
        slot_count: 15,
        slots: Slots { open: 3, exists: 11, size: 12, load_async: 14 },
        file_loader_vtable_rva: 0x05D0_2EA8,
        file_loader_slot_count: 6,
        file_loader_open_slot: 1,
    },
    // 2.07.01 (Steam build 27311695, exe 318,307,736 B, FileVersion 1.0.0.4014). No RTTI, as on
    // 2.07; the anchor locator finds both vtables at the 2.07 addresses with the 2.07 slots.
    KnownBuild {
        name: "2.07.01",
        exe_size: 318_307_736,
        pe_timestamp: 0x6B1B_65C1,
        size_of_image: 0x1349_D000,
        paver: &[
            0x02, 0x00, 0x07, 0x00, 0x01, 0x00, 0x01, 0x00, 0x00, 0x00, 0x06, 0x00, 0x00, 0x00, 0x64, 0x6c, 0x63,
            0x5f, 0x30, 0x31, 0x0e, 0x00, 0x00, 0x00, 0x7b, 0xf9, 0x5c, 0xa3,
        ],
        package_vtable_rva: 0x05D0_C6E0,
        slot_count: 15,
        slots: Slots { open: 3, exists: 11, size: 12, load_async: 14 },
        file_loader_vtable_rva: 0x05D0_2EA8,
        file_loader_slot_count: 6,
        file_loader_open_slot: 1,
    },
    // 2.07.02 (Steam build 27464221, exe 324,255,640 B, FileVersion 1.0.0.4084). No RTTI, as on
    // 2.07; the anchor locator finds both vtables with the 2.07 slots, moved (Package 0x5D10548,
    // FileLoaderWindows 0x5D06B28).
    KnownBuild {
        name: "2.07.02",
        exe_size: 324_255_640,
        pe_timestamp: 0x6B22_B315,
        size_of_image: 0x13A4_9000,
        paver: &[
            0x02, 0x00, 0x07, 0x00, 0x02, 0x00, 0x01, 0x00, 0x00, 0x00, 0x06, 0x00, 0x00, 0x00, 0x64, 0x6c, 0x63,
            0x5f, 0x30, 0x31, 0x0f, 0x00, 0x00, 0x00, 0x67, 0xf1, 0x9c, 0x01,
        ],
        package_vtable_rva: 0x05D1_0548,
        slot_count: 15,
        slots: Slots { open: 3, exists: 11, size: 12, load_async: 14 },
        file_loader_vtable_rva: 0x05D0_6B28,
        file_loader_slot_count: 6,
        file_loader_open_slot: 1,
    },
    // 2.07.03 (Steam build 27471360, exe 326,183,832 B, FileVersion 1.0.0.4090), out the same day
    // as 2.07.02. No RTTI; both vtables are where 2.07.02 has them, with the same slots.
    KnownBuild {
        name: "2.07.03",
        exe_size: 326_183_832,
        pe_timestamp: 0x6B23_86B5,
        size_of_image: 0x13C1_F000,
        paver: &[
            0x02, 0x00, 0x07, 0x00, 0x03, 0x00, 0x01, 0x00, 0x00, 0x00, 0x06, 0x00, 0x00, 0x00, 0x64, 0x6c, 0x63,
            0x5f, 0x30, 0x31, 0x10, 0x00, 0x00, 0x00, 0x48, 0xa5, 0xb8, 0xb0,
        ],
        package_vtable_rva: 0x05D1_0548,
        slot_count: 15,
        slots: Slots { open: 3, exists: 11, size: 12, load_async: 14 },
        file_loader_vtable_rva: 0x05D0_6B28,
        file_loader_slot_count: 6,
        file_loader_open_slot: 1,
    },
];

impl KnownBuild {
    pub fn id(&self) -> BuildId {
        BuildId {
            exe_size: self.exe_size,
            pe_timestamp: self.pe_timestamp,
            size_of_image: self.size_of_image,
            paver: self.paver.to_vec(),
        }
    }
}

pub fn describe(id: &BuildId) -> String {
    format!(
        "exe_size={} pe_timestamp={:#010x} size_of_image={:#x} paver={}",
        id.exe_size,
        id.pe_timestamp,
        id.size_of_image,
        hex(&id.paver)
    )
}

pub fn known_build(running: &BuildId) -> Option<&'static KnownBuild> {
    KNOWN_BUILDS.iter().find(|k| k.id() == *running)
}

/// Ok(known build) when the running game is a known build and the manifest header names it exactly.
pub fn check(header: &Header, running: &BuildId) -> Result<&'static KnownBuild, String> {
    let known = known_build(running)
        .ok_or_else(|| format!("unknown game build ({}); this plugin knows only {}", describe(running), names()))?;
    let wrote = BuildId {
        exe_size: header.exe_size,
        pe_timestamp: header.pe_timestamp,
        size_of_image: header.size_of_image,
        paver: header.paver.clone(),
    };
    if wrote != *running {
        let mut diffs = Vec::new();
        if wrote.exe_size != running.exe_size {
            diffs.push(format!("exe_size manifest={} game={}", wrote.exe_size, running.exe_size));
        }
        if wrote.pe_timestamp != running.pe_timestamp {
            diffs.push(format!("pe_timestamp manifest={:#x} game={:#x}", wrote.pe_timestamp, running.pe_timestamp));
        }
        if wrote.size_of_image != running.size_of_image {
            diffs.push(format!("size_of_image manifest={:#x} game={:#x}", wrote.size_of_image, running.size_of_image));
        }
        if wrote.paver != running.paver {
            diffs.push(format!("paver manifest={} game={}", hex(&wrote.paver), hex(&running.paver)));
        }
        return Err(format!("manifest was written for another game build: {}", diffs.join("; ")));
    }
    Ok(known)
}

fn names() -> String {
    KNOWN_BUILDS.iter().map(|k| k.name).collect::<Vec<_>>().join(", ")
}
