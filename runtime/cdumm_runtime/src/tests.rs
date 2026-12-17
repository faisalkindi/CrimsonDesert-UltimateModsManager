//! Offline tests. Nothing here starts the game or touches a game install: the locator test reads
//! the 2.06 copy at D:\Projects\cd-game-copies\2.06 (read-only) and is skipped when it is absent;
//! the hook harness uses temp files and fake game objects.

use crate::gate::{self, BuildId, KNOWN_BUILDS};
use crate::handler::*;
use crate::hooks::{self, Entry, Table};
use crate::locate::{self, Slots};
use crate::loose::{self, Pin};
use crate::manifest::{self, Mode};
use crate::path::*;
use crate::pe::{self, Image};
use crate::sha256;
use crate::win::*;
use core::ffi::c_void;
use core::sync::atomic::{AtomicUsize, Ordering};
use std::path::{Path, PathBuf};
use std::sync::{Mutex, OnceLock};

const COPY_ROOT: &str = r"D:\Projects\cd-game-copies\2.06";

fn copy_exe() -> Option<PathBuf> {
    let p = Path::new(COPY_ROOT).join("bin64").join("CrimsonDesert.exe");
    if p.is_file() {
        Some(p)
    } else {
        eprintln!("SKIP: {} not present", p.display());
        None
    }
}

/// The 2.06 exe laid out by RVA, loaded once for all tests.
fn copy_image() -> Option<&'static (Vec<u8>, pe::Headers)> {
    static IMG: OnceLock<Option<(Vec<u8>, pe::Headers)>> = OnceLock::new();
    IMG.get_or_init(|| copy_exe().map(|p| pe::load_file_as_image(&p).expect("load 2.06 exe"))).as_ref()
}

// ---- (a) locator against the 2.06 exe copy ---------------------------------------------------

#[test]
fn a_locator_finds_classes_vtables_and_slots_on_206() {
    let Some((mem, hdr)) = copy_image() else { return };
    let img = Image::new(mem, hdr.image_base, hdr.clone(), None);
    let loc = locate::locate(&img).expect("locate");
    let (base, map) = (loc.base.as_ref().expect("Base by RTTI"), loc.map.as_ref().expect("map by RTTI"));

    // The three classes (RE-NOTES section 1 table).
    assert_eq!(loc.package.td_rva, 0x716c320);
    assert_eq!(loc.package.col_rva, 0x6415820);
    assert_eq!(loc.package.vtable_rva, 0x5cca718);
    assert_eq!(loc.package.entries.len(), 15);
    assert_eq!(base.td_rva, 0x716c260);
    assert_eq!(base.col_rva, 0x64157f8);
    assert_eq!(base.vtable_rva, 0x5ccaa40);
    assert_eq!(base.entries.len(), 15);
    assert_eq!(map.td_rva, 0x71692c0);
    assert_eq!(map.col_rva, 0x6410778);
    assert_eq!(map.vtable_rva, 0x5cbae10);
    assert_eq!(map.entries.len(), 12);
    let paz = loc.handler_paz.as_ref().expect("ResourceHandler_Paz");
    assert_eq!(paz.vtable_rva, 0x5cca798);
    assert_eq!(paz.entries.len(), 2);

    // The four slots, by behaviour, and the functions behind them (RE-NOTES section 1 table).
    assert_eq!(loc.slots, Slots { open: 3, exists: 11, size: 12, load_async: 14 });
    assert_eq!(loc.slot_rva(3), 0x1654340);
    assert_eq!(loc.slot_rva(11), 0x16540c0);
    assert_eq!(loc.slot_rva(12), 0x1653460);
    assert_eq!(loc.slot_rva(14), 0x1654d00);
    // getFileSize is the inherited Base entry; slots 8/9/12 are shared.
    for i in [8, 9, 12] {
        assert_eq!(loc.package.entries[i], base.entries[i], "slot {i}");
    }
    assert_ne!(loc.package.entries[3], base.entries[3]);

    // And the known-build table agrees with the locator on this exe.
    let known = &KNOWN_BUILDS[0];
    crate::init::cross_check(&loc, known).expect("cross-check");
    let mut wrong = loc.clone();
    wrong.slots.open = 2;
    assert!(crate::init::cross_check(&wrong, known).is_err());
    let mut wrong = loc.clone();
    wrong.package.vtable_rva += 8;
    assert!(crate::init::cross_check(&wrong, known).is_err());
}

#[test]
fn a_locator_refuses_when_a_slot_shape_is_gone() {
    let Some((mem, hdr)) = copy_image() else { return };
    // Corrupt the exists slot's code in a private copy: the locator must refuse, not guess.
    let mut m = mem.clone();
    m[0x16540c0] = 0x90;
    let img = Image::new(&m, hdr.image_base, hdr.clone(), None);
    let err = locate::locate(&img).unwrap_err();
    assert!(err.contains("exists"), "{err}");
    // Hide the loadAsync string's code reference: refuse.
    let mut m = mem.clone();
    m[0x1654e4d + 1] = 0x8B; // lea -> mov
    let img = Image::new(&m, hdr.image_base, hdr.clone(), None);
    let err = locate::locate(&img).unwrap_err();
    assert!(err.contains("loadAsync"), "{err}");
}

#[test]
fn a_locator_only_reads_readable_ranges() {
    let Some((mem, hdr)) = copy_image() else { return };
    // With the data section that holds the vtables unreadable, the locator fails cleanly.
    let sec = hdr.sections.iter().find(|s| s.rva <= 0x5cca718 && 0x5cca718 < s.end()).unwrap().clone();
    let ranges = vec![(0, sec.rva), (sec.end(), hdr.size_of_image)];
    let img = Image::new(mem, hdr.image_base, hdr.clone(), Some(ranges));
    assert!(locate::locate(&img).is_err());
}

// ---- (b) build gate and manifest --------------------------------------------------------------

const PAVER_206: &str = "0200060000000100000006000000646c635f30310b0000004098bde1";

fn header_206() -> String {
    format!(
        "cdumm-runtime-manifest\tv=1\texe_size=327148952\tpe_timestamp=0x6B07E5E9\tsize_of_image=0x13D05000\tpaver={PAVER_206}"
    )
}

fn running_206() -> BuildId {
    KNOWN_BUILDS[0].id()
}

#[test]
fn b_known_build_table_matches_the_206_copy() {
    let Some(exe) = copy_exe() else { return };
    let raw = std::fs::read(&exe).unwrap();
    let hdr = pe::parse_headers(&raw[..0x1000]).unwrap();
    let id = crate::init::read_build_id(&exe, &hdr, &Path::new(COPY_ROOT).join("meta").join("0.paver")).unwrap();
    let k = gate::known_build(&id).expect("2.06 copy is a known build");
    assert_eq!(k.name, "2.06");
    assert_eq!(sha256::hex(&id.paver), PAVER_206);
}

#[test]
fn b_good_header_passes_the_gate() {
    let m = manifest::parse(&format!("{}\n", header_206())).unwrap();
    assert_eq!(m.header.mode, Mode::Serve);
    assert_eq!(m.header.delay_ms, 0);
    assert_eq!(gate::check(&m.header, &running_206()).unwrap().name, "2.06");
    // Optional keys, CRLF, BOM, key order.
    let t = format!(
        "\u{feff}cdumm-runtime-manifest\tpaver={PAVER_206}\tmode=observe\tdelay_ms=1500\ttrace_opens=200\tv=1\tsize_of_image=0x13d05000\tpe_timestamp=0x6b07e5e9\texe_size=327148952\r\n"
    );
    let m = manifest::parse(&t).unwrap();
    assert_eq!(m.header.mode, Mode::Observe);
    assert_eq!(m.header.delay_ms, 1500);
    assert_eq!(m.header.trace_opens, 200);
    assert!(gate::check(&m.header, &running_206()).is_ok());
}

#[test]
fn b_bad_headers_are_refused() {
    let good = header_206();
    let bad = [
        "".to_string(),
        "cdumm-runtime-manifest".to_string(),
        good.replace("cdumm-runtime-manifest", "manifest"),
        good.replace("v=1", "v=2"),
        good.replace("\tv=1", ""),
        good.replace("\texe_size=327148952", ""),
        good.replace("\tpaver=", "\tpaver=zz"),
        good.replace("pe_timestamp=0x6B07E5E9", "pe_timestamp=6B07E5E9"),
        good.replace("size_of_image=0x13D05000", "size_of_image=0x"),
        good.replace("exe_size=327148952", "exe_size=+327148952"),
        format!("{good}\tv=1"),
        format!("{good}\tcolour=blue"),
        format!("{good}\tmode=fast"),
        format!("{good}\tdelay_ms=600001"),
        format!("{good}\ttrace_opens=10001"),
        format!("{good}\ttrace_opens=5\ttrace_opens=5"),
        format!("{good}\tnokey"),
        good.replace('\t', " "),
    ];
    for b in &bad {
        assert!(manifest::parse(b).is_err(), "should refuse header {b:?}");
    }
}

#[test]
fn b_gate_refuses_other_builds() {
    let m = manifest::parse(&header_206()).unwrap();
    // Running build unknown (another timestamp): refused even though the manifest is fine.
    let mut other = running_206();
    other.pe_timestamp ^= 1;
    let e = gate::check(&m.header, &other).unwrap_err();
    assert!(e.contains("unknown game build"), "{e}");
    let mut other = running_206();
    other.exe_size += 1;
    assert!(gate::check(&m.header, &other).unwrap_err().contains("unknown"));
    let mut other = running_206();
    other.paver[2] = 7;
    assert!(gate::check(&m.header, &other).unwrap_err().contains("unknown"));
    let mut other = running_206();
    other.size_of_image += 0x1000;
    assert!(gate::check(&m.header, &other).unwrap_err().contains("unknown"));
    // Known running build, but the manifest names another one: refused, saying which field.
    for (from, to, field) in [
        ("exe_size=327148952", "exe_size=327148953", "exe_size"),
        ("pe_timestamp=0x6B07E5E9", "pe_timestamp=0x6B07E5EA", "pe_timestamp"),
        ("size_of_image=0x13D05000", "size_of_image=0x13D06000", "size_of_image"),
        (PAVER_206, "0200050000000100000006000000646c635f30310b0000004098bde1", "paver"),
    ] {
        let m = manifest::parse(&header_206().replace(from, to)).unwrap();
        let e = gate::check(&m.header, &running_206()).unwrap_err();
        assert!(e.contains("another game build") && e.contains(field), "{e}");
    }
}

#[test]
fn b_entry_lines_are_validated() {
    let sha = "a".repeat(64);
    let t = [
        header_206(),
        "# comment".into(),
        "".into(),
        format!("gamedata/binarystaticinfo__/bin/vehicleinfo.staticinfobody\tvehicleinfo.staticinfobody\t1234\t{sha}"),
        "gamedata/a.bin\tsub/dir\\a.bin\t4294967295\t-".into(),
        "gamedata/b.bin\tb.bin\t4294967296\t-".into(),
        "gamedata/c.bin\tc.bin\t0\t-".into(),
        "GameData/d.bin\td.bin\t1\t-".into(),
        "/gamedata/e.bin\te.bin\t1\t-".into(),
        "gamedata/../f.bin\tf.bin\t1\t-".into(),
        "meta/0.papgt\tp.bin\t1\t-".into(),
        "ui/texture/x.dds\tx.dds\t1\t-".into(),
        "gamedata/g.bin\t..\\g.bin\t1\t-".into(),
        "gamedata/h.bin\tC:\\h.bin\t1\t-".into(),
        "gamedata/i.bin\ti.bin\t1".into(),
        "gamedata/j.bin\tj.bin\t1\tabc".into(),
        "gamedata/dup.bin\tdup1.bin\t1\t-".into(),
        "gamedata/dup.bin\tdup2.bin\t1\t-".into(),
        "gamedata/k.bin\tk.bin\t-1\t-".into(),
    ]
    .join("\r\n");
    let m = manifest::parse(&t).unwrap();
    let ok: Vec<&str> = m.lines.iter().map(|l| l.game_path.as_str()).collect();
    assert_eq!(ok, ["gamedata/binarystaticinfo__/bin/vehicleinfo.staticinfobody", "gamedata/a.bin"]);
    assert_eq!(m.lines[0].size, 1234);
    assert_eq!(m.lines[0].sha256, Some([0xaa; 32]));
    assert_eq!(m.lines[0].line_no, 4);
    assert_eq!(m.lines[1].rel_path, "sub\\dir\\a.bin");
    assert_eq!(m.lines[1].size, u32::MAX);
    assert_eq!(m.lines[1].sha256, None);
    // Every other entry line is dropped with a reason (b..k, both dups).
    assert_eq!(m.rejected.len(), 14, "{:#?}", m.rejected);
    let why = |n: usize| m.rejected.iter().find(|(l, _)| *l == n).map(|(_, e)| e.clone()).unwrap();
    assert!(why(6).contains("4 GiB"));
    assert!(why(7).contains("size 0"));
    assert!(why(8).contains("not normalised"));
    assert!(why(9).contains("leading '/'"));
    assert!(why(11).contains("meta/"));
    assert!(why(12).contains(".dds"));
    assert!(why(17).contains("appears 2 times") && why(18).contains("appears 2 times"));
}

#[test]
fn b_table_build_checks_size_and_sha256() {
    let dir = temp_dir("table");
    let files = dir.join("files");
    std::fs::create_dir_all(files.join("sub")).unwrap();
    std::fs::write(files.join("ok.bin"), b"hello").unwrap();
    std::fs::write(files.join("sub").join("short.bin"), b"hell").unwrap();
    std::fs::write(files.join("badsha.bin"), b"hello").unwrap();
    let good = sha256::hex(&sha256::digest(b"hello"));
    let t = [
        header_206(),
        format!("gamedata/ok.bin\tok.bin\t5\t{good}"),
        "gamedata/short.bin\tsub/short.bin\t5\t-".into(),
        format!("gamedata/badsha.bin\tbadsha.bin\t5\t{}", "0".repeat(64)),
        "gamedata/missing.bin\tmissing.bin\t5\t-".into(),
        "gamedata/nosha.bin\tok.bin\t5\t-".into(),
    ]
    .join("\n");
    let m = manifest::parse(&t).unwrap();
    let (table, drops) = crate::init::build_table(&m, &files, true);
    assert_eq!(table.len(), 2, "{drops:#?}");
    assert!(table.get(b"gamedata/ok.bin").is_some());
    assert!(table.get(b"gamedata/nosha.bin").is_some());
    assert_eq!(drops.len(), 3, "{drops:#?}");
    assert!(drops.iter().any(|d| d.contains("short.bin") && d.contains("4 bytes")));
    assert!(drops.iter().any(|d| d.contains("sha256 of")));
    assert!(drops.iter().any(|d| d.contains("missing")));
    // The kept files are pinned: no writer while the table lives.
    let e = std::fs::write(files.join("ok.bin"), b"HELLO").unwrap_err();
    assert_eq!(e.raw_os_error(), Some(32), "sharing violation");
    drop(table);
    // Without sha256 verification the bad-hash file is accepted (size still matches).
    let (table, _) = crate::init::build_table(&m, &files, false);
    assert_eq!(table.len(), 3);
    drop(table);
    // Dropping the table unpins: the file can be written again.
    std::fs::write(files.join("ok.bin"), b"HELLO").unwrap();
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn b_hashing_runs_apart_from_the_size_check() {
    let dir = temp_dir("hash");
    let files = dir.join("files");
    std::fs::create_dir_all(&files).unwrap();
    std::fs::write(files.join("a.bin"), b"hello").unwrap();
    std::fs::write(files.join("b.bin"), b"world").unwrap();
    let t = [
        header_206(),
        format!("gamedata/a.bin\ta.bin\t5\t{}", sha256::hex(&sha256::digest(b"hello"))),
        format!("gamedata/b.bin\tb.bin\t5\t{}", sha256::hex(&sha256::digest(b"WORLD"))),
        "gamedata/c.bin\tb.bin\t5\t-".into(),
    ]
    .join("\n");
    let m = manifest::parse(&t).unwrap();
    // The size check (what runs before the locator) reads no bytes and keeps all three.
    let (checked, drops) = crate::init::check_files(&m, &files);
    assert!(drops.is_empty(), "{drops:?}");
    assert_eq!(checked.len(), 3);
    // Hashing on another thread, as init does, drops the mismatch and counts only hashed files.
    let (ok, drops, stats) = std::thread::spawn(move || crate::init::verify_hashes(checked)).join().unwrap();
    let kept: Vec<&str> = ok.iter().map(|c| c.game_path.as_str()).collect();
    assert_eq!(kept, ["gamedata/a.bin", "gamedata/c.bin"]);
    assert_eq!(drops.len(), 1);
    assert!(drops[0].contains("line 3") && drops[0].contains("sha256 of"), "{drops:?}");
    assert_eq!((stats.files, stats.bytes), (2, 10));
    let table = crate::init::into_table(ok);
    assert!(table.get(b"gamedata/a.bin").is_some() && table.get(b"gamedata/b.bin").is_none());
    drop(table);
    let _ = std::fs::remove_dir_all(&dir);
}

// ---- (c) path normalisation ------------------------------------------------------------------

#[test]
fn c_normaliser_matches_the_game() {
    let cases: &[(&[u8], &[u8])] = &[
        (b"gamedata/binarystaticinfo__/bin/vehicleinfo.staticinfobody", b"gamedata/binarystaticinfo__/bin/vehicleinfo.staticinfobody"),
        (b"GameData\\BinaryStaticInfo__\\Bin\\VehicleInfo.StaticInfoBody", b"gamedata/binarystaticinfo__/bin/vehicleinfo.staticinfobody"),
        (b"a//b///c", b"a/b/c"),
        (b"a\\\\b", b"a/b"),
        (b"a\\/b", b"a/b"),
        (b"//lead", b"/lead"),
        (b"/lead", b"/lead"),
        (b"trail/", b"trail/"),
        (b"AZaz09_-.[]@`{", b"azaz09_-.[]@`{"),
        // Bytes >= 0x80 are signed-negative in the game's compare and pass through unchanged.
        (b"x\xc3\x84Y\xff", b"x\xc3\x84y\xff"),
        // The game stops at a NUL.
        (b"ab\0CD", b"ab"),
        (b"", b""),
    ];
    for (i, o) in cases {
        assert_eq!(game_normalize(i), *o, "{:?}", String::from_utf8_lossy(i));
    }
}

#[test]
fn c_lookup_form_strips_one_slash_and_normalises_without_allocating() {
    let mut buf = [0u8; MAX_KEY + 1];
    assert_eq!(lookup_form(b"gamedata/x.bin", &mut buf), Some(&b"gamedata/x.bin"[..]));
    assert_eq!(lookup_form(b"/gamedata/x.bin", &mut buf), Some(&b"gamedata/x.bin"[..]));
    assert_eq!(lookup_form(b"//gamedata//x.bin", &mut buf), Some(&b"gamedata/x.bin"[..]));
    assert_eq!(lookup_form(b"\\GameData\\X.bin", &mut buf), Some(&b"gamedata/x.bin"[..]));
    assert_eq!(lookup_form(b"/", &mut buf), None);
    assert_eq!(lookup_form(b"", &mut buf), None);
    let long = vec![b'a'; MAX_KEY + 1];
    assert_eq!(lookup_form(&long, &mut buf), None);
    // The lookup form of any raw path is a fixed point of the game's normaliser.
    for raw in [&b"/A//B\\c"[..], b"x/Y", b"\\\\q"] {
        let k = lookup_form(raw, &mut buf).unwrap().to_vec();
        assert_eq!(game_normalize(&k), k);
    }
}

#[test]
fn c_manifest_keys_must_be_game_normal() {
    assert!(validate_key(b"gamedata/binarystaticinfo__/bin/vehicleinfo.staticinfobody").is_ok());
    assert!(validate_key(b"character/x.pac").is_ok());
    for bad in [
        &b""[..], b"Gamedata/x", b"gamedata\\x", b"gamedata//x", b"/gamedata/x", b"gamedata/x/", b"gamedata/../x",
        b"./x", b"meta/0.pathc", b"ui/a.dds", b"a\tb", b"a\x7fb",
    ] {
        assert!(validate_key(bad).is_err(), "{:?}", String::from_utf8_lossy(bad));
    }
    assert!(validate_key(&vec![b'a'; MAX_KEY + 1]).is_err());
}

// ---- (d) handler layout ------------------------------------------------------------------------

#[test]
fn d_plain_handler_has_the_documented_byte_layout() {
    let h = 0x1122_3344_5566_7788usize as HANDLE;
    let worker = 0x0bad_f00d_0000_1000usize as *mut c_void;
    let node = 0x0000_7fff_1234_5670usize as *mut PaStrNode;
    let size: u32 = 0x00a1_b2c3;
    let hd = plain_handler(h, size, worker, node);
    let b = handler_bytes(&hd);
    let q = |o: usize| u64::from_le_bytes(b[o..o + 8].try_into().unwrap());
    let d = |o: usize| u32::from_le_bytes(b[o..o + 4].try_into().unwrap());
    assert_eq!(q(0x00), handler_vptr() as u64, "+0x00 vptr");
    assert_eq!(q(0x08), 0x1122_3344_5566_7788, "+0x08 file.h");
    assert_eq!(d(0x10), 0, "+0x10 file.mode");
    assert_eq!(b[0x14], 0, "+0x14 file.b0c");
    assert_eq!(b[0x15], 0, "+0x15 file.owns: the game never closes our handle");
    assert_eq!(b[0x16], 0, "+0x16 file.b0e");
    assert_eq!(b[0x17], 0, "+0x17 file.noClose");
    assert_eq!(q(0x18), size as u64, "+0x18 file.size (range check)");
    assert_eq!(q(0x20), worker as u64, "+0x20 worker");
    assert_eq!(q(0x28), node as u64, "+0x28 path node");
    assert_eq!(d(0x30), 0, "+0x30 offset");
    assert_eq!(d(0x34), size, "+0x34 stored size");
    assert_eq!(d(0x38), size, "+0x38 original size");
    assert_eq!(b[0x3c], 0, "+0x3c flags: no compression, no crypto");
    assert_eq!(&b[0x3d..0x48], &[0u8; 11], "+0x3d..0x48 padding and path hash");
    // The vtable: RTTI locator slot just before the vptr, then dtor and getSize.
    let vt = handler_vptr() as *const usize;
    unsafe {
        assert_eq!(*vt.sub(1), HANDLER_VTBL.0.col.load(Ordering::Relaxed) as usize);
        assert_eq!(*vt, HANDLER_VTBL.0.dtor as usize);
        assert_eq!(*vt.add(1), HANDLER_VTBL.0.get_size as usize);
    }
}

// ---- hook harness: fake game objects, no game ---------------------------------------------------

static HOOK_LOCK: Mutex<()> = Mutex::new(());
static FAKE_OPEN: AtomicUsize = AtomicUsize::new(0);
static FAKE_EXISTS: AtomicUsize = AtomicUsize::new(0);
static FAKE_SIZE: AtomicUsize = AtomicUsize::new(0);
static FAKE_ASYNC_ARGS: Mutex<Vec<usize>> = Mutex::new(Vec::new());
/// What the fake originals answer: open returns this handler (0 = "not found"), getFileSize this
/// size (u64::MAX = "not found"), exists this. Tests that change them put the defaults back.
static FAKE_OPEN_HANDLER: AtomicUsize = AtomicUsize::new(0);
static FAKE_SIZE_ANSWER: core::sync::atomic::AtomicU64 = core::sync::atomic::AtomicU64::new(u64::MAX);
static FAKE_EXISTS_ANSWER: core::sync::atomic::AtomicBool = core::sync::atomic::AtomicBool::new(false);

unsafe extern "system" fn fake_open(_t: *mut c_void, out: *mut *mut Handler, _p: *const PaPath, _f: usize, st: *mut u8) -> *mut *mut Handler {
    FAKE_OPEN.fetch_add(1, Ordering::SeqCst);
    let h = FAKE_OPEN_HANDLER.load(Ordering::SeqCst) as *mut Handler;
    *out = h;
    if h.is_null() && !st.is_null() {
        *st = 3;
    }
    out
}
unsafe extern "system" fn fake_exists(_t: *mut c_void, _p: *const PaPath) -> bool {
    FAKE_EXISTS.fetch_add(1, Ordering::SeqCst);
    FAKE_EXISTS_ANSWER.load(Ordering::SeqCst)
}
unsafe extern "system" fn fake_size(_t: *mut c_void, _p: *const PaPath, out: *mut u64) -> bool {
    FAKE_SIZE.fetch_add(1, Ordering::SeqCst);
    let a = FAKE_SIZE_ANSWER.load(Ordering::SeqCst);
    *out = a;
    a != u64::MAX
}
#[allow(clippy::too_many_arguments)]
unsafe extern "system" fn fake_async(
    this: *mut c_void, ret: *mut c_void, path: *const PaPath, a3: usize, a4: usize, a5: usize, a6: usize, a7: usize,
    a8: usize, a9: usize, a10: usize, a11: usize, a12: usize, a13: usize, a14: usize, a15: usize,
) -> *mut c_void {
    *FAKE_ASYNC_ARGS.lock().unwrap() =
        vec![this as usize, ret as usize, path as usize, a3, a4, a5, a6, a7, a8, a9, a10, a11, a12, a13, a14, a15];
    ret
}

fn temp_dir(tag: &str) -> PathBuf {
    static N: AtomicUsize = AtomicUsize::new(0);
    let d = std::env::temp_dir().join(format!(
        "cdumm_runtime_test_{}_{}_{}",
        std::process::id(),
        tag,
        N.fetch_add(1, Ordering::SeqCst)
    ));
    std::fs::create_dir_all(&d).unwrap();
    d
}

/// A game-style path object: `PaPath -> PaStrNode -> bytes`, with the cached length or -1.
struct FakePath {
    _bytes: Vec<u8>,
    node: Box<PaStrNode>,
    path: Box<PaPath>,
}
fn fake_path(s: &str, cache_len: bool) -> FakePath {
    let mut bytes = s.as_bytes().to_vec();
    bytes.push(0);
    let mut node = Box::new(PaStrNode {
        data: bytes.as_ptr(),
        len: if cache_len { s.len() as i32 } else { -1 },
        _u0c: 0,
        refcnt: 1,
        _pad: 0,
    });
    let path = Box::new(PaPath { node: &mut *node });
    FakePath { _bytes: bytes, node, path }
}

unsafe fn read_all_overlapped(h: HANDLE, len: u32) -> Vec<u8> {
    let mut buf = vec![0u8; len as usize];
    let ev = CreateEventW(core::ptr::null_mut(), 1, 0, core::ptr::null());
    let mut ov = OVERLAPPED { Internal: 0, InternalHigh: 0, Offset: 0, OffsetHigh: 0, hEvent: ev };
    let mut got = 0u32;
    let ok = ReadFile(h, buf.as_mut_ptr() as *mut _, len, core::ptr::null_mut(), &mut ov);
    if ok == 0 {
        assert_eq!(GetLastError(), ERROR_IO_PENDING);
    }
    assert_ne!(GetOverlappedResult(h, &mut ov, &mut got, 1), 0);
    CloseHandle(ev);
    assert_eq!(got, len);
    buf
}

fn setup_hooks(content: &[u8]) -> (PathBuf, PathBuf) {
    let dir = temp_dir("hooks");
    let files = dir.join("files");
    std::fs::create_dir_all(&files).unwrap();
    std::fs::write(files.join("vehicleinfo.staticinfobody"), content).unwrap();
    let t = format!(
        "{}\ngamedata/binarystaticinfo__/bin/vehicleinfo.staticinfobody\tvehicleinfo.staticinfobody\t{}\t{}\n",
        header_206(),
        content.len(),
        sha256::hex(&sha256::digest(content))
    );
    let m = manifest::parse(&t).unwrap();
    let (table, drops) = crate::init::build_table(&m, &files, true);
    assert!(drops.is_empty(), "{drops:?}");
    swap_table(Some(table));
    hooks::ORIG_OPEN.store(fake_open as *const () as usize, Ordering::SeqCst);
    hooks::ORIG_EXISTS.store(fake_exists as *const () as usize, Ordering::SeqCst);
    hooks::ORIG_SIZE.store(fake_size as *const () as usize, Ordering::SeqCst);
    hooks::ORIG_ASYNC.store(fake_async as *const () as usize, Ordering::SeqCst);
    hooks::SERVE.store(true, Ordering::SeqCst);
    (dir, files.join("vehicleinfo.staticinfobody"))
}

const KEY: &str = "gamedata/binarystaticinfo__/bin/vehicleinfo.staticinfobody";

#[test]
fn h_open_serves_a_manifest_path_with_a_plain_handler() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let content: Vec<u8> = (0..200_003u32).map(|i| (i * 7 + 3) as u8).collect();
    let (dir, _file) = setup_hooks(&content);
    let this = 0x5000usize as *mut c_void;
    for (s, cache) in [(KEY.to_string(), true), (format!("/{KEY}"), false), (KEY.to_uppercase().replace('/', "\\"), false)] {
        let p = fake_path(&s, cache);
        let before = FAKE_OPEN.load(Ordering::SeqCst);
        let mut out: *mut Handler = core::ptr::null_mut();
        let mut status: u8 = 0xEE;
        unsafe {
            let r = hooks::hook_open(this, &mut out, &*p.path, 0, &mut status);
            assert_eq!(r, &mut out as *mut _, "returns out");
            assert_eq!(FAKE_OPEN.load(Ordering::SeqCst), before, "original not called for {s}");
            assert_eq!(status, 0xEE, "status untouched on success");
            assert!(!out.is_null());
            let h = &*out;
            assert_eq!(h.vtbl, handler_vptr());
            assert_eq!(h.worker, this);
            assert_eq!((h.offset, h.stored_size, h.orig_size, h.flags), (0, content.len() as u32, content.len() as u32, 0));
            assert_eq!(h.file.size, content.len() as u64);
            assert_eq!((h.file.owns, h.file.no_close), (0, 0));
            // The handler's path node is our immortal copy of the key.
            let n = &*h.path;
            assert!(n.refcnt < 0);
            assert_eq!(core::slice::from_raw_parts(n.data, n.len as usize), KEY.as_bytes());
            assert_eq!(*n.data.add(n.len as usize), 0);
            // The game reads [offset, offset+size) from file.h with an overlapped ReadFile.
            assert_eq!(read_all_overlapped(h.file.h, h.orig_size), content);
            // Virtuals through the vtable, as the game calls them.
            let vt = h.vtbl as *const usize;
            let get_size: GetSizeFn = core::mem::transmute(*vt.add(1));
            let dtor: DtorFn = core::mem::transmute(*vt);
            assert_eq!(get_size(out), content.len() as u64);
            let live = LIVE_HANDLERS.load(Ordering::SeqCst);
            let fh = h.file.h;
            // While the handler lives, its handle names our loose file...
            assert!(handle_names(fh, &_file), "handler handle is the loose file");
            assert_eq!(dtor(out, 1), out);
            assert_eq!(LIVE_HANDLERS.load(Ordering::SeqCst), live - 1);
            // ...and after our dtor it is closed: the value is invalid, or (if another thread got
            // the same value meanwhile) names something else.
            assert!(!handle_names(fh, &_file), "the dtor closed the handle");
        }
        drop(p);
    }
    teardown(&dir);
}

#[test]
fn h_paths_not_in_the_manifest_go_to_the_original() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let (dir, _file) = setup_hooks(b"abc");
    let this = 0x5000usize as *mut c_void;
    let p = fake_path("gamedata/binarystaticinfo__/bin/iteminfo.staticinfobody", true);
    unsafe {
        let (o, e, s) = (FAKE_OPEN.load(Ordering::SeqCst), FAKE_EXISTS.load(Ordering::SeqCst), FAKE_SIZE.load(Ordering::SeqCst));
        let mut out: *mut Handler = std::ptr::dangling_mut::<Handler>();
        let mut status = 0u8;
        hooks::hook_open(this, &mut out, &*p.path, 0, &mut status);
        assert!(out.is_null());
        assert_eq!(status, 3);
        assert!(!hooks::hook_exists(this, &*p.path));
        let mut sz = 0u64;
        assert!(!hooks::hook_size(this, &*p.path, &mut sz));
        assert_eq!(sz, u64::MAX);
        assert_eq!(FAKE_OPEN.load(Ordering::SeqCst), o + 1);
        assert_eq!(FAKE_EXISTS.load(Ordering::SeqCst), e + 1);
        assert_eq!(FAKE_SIZE.load(Ordering::SeqCst), s + 1);
        // Null and odd inputs are not ours either.
        let null_path = PaPath { node: core::ptr::null_mut() };
        assert!(!hooks::hook_exists(this, &null_path));
        assert!(!hooks::hook_exists(this, core::ptr::null()));
        let empty = fake_path("", true);
        assert!(!hooks::hook_exists(this, &*empty.path));
        assert_eq!(FAKE_EXISTS.load(Ordering::SeqCst), e + 4);
        // A prefix or a longer path of the key is a miss.
        let pre = fake_path(&KEY[..KEY.len() - 1], true);
        assert!(!hooks::hook_exists(this, &*pre.path));
    }
    teardown(&dir);
}

#[test]
fn h_exists_and_size_answer_for_manifest_paths() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let (dir, _file) = setup_hooks(&[9u8; 4321]);
    let this = 0x5000usize as *mut c_void;
    let p = fake_path(&format!("/{KEY}"), false);
    unsafe {
        let (e, s) = (FAKE_EXISTS.load(Ordering::SeqCst), FAKE_SIZE.load(Ordering::SeqCst));
        assert!(hooks::hook_exists(this, &*p.path));
        let mut sz = 0u64;
        assert!(hooks::hook_size(this, &*p.path, &mut sz));
        assert_eq!(sz, 4321);
        // The first hit per entry asks the game once, for the log line; our answer stands.
        assert_eq!((FAKE_EXISTS.load(Ordering::SeqCst), FAKE_SIZE.load(Ordering::SeqCst)), (e + 1, s + 1));
        // Later hits never call the game.
        for _ in 0..3 {
            assert!(hooks::hook_exists(this, &*p.path));
            let mut sz = 0u64;
            assert!(hooks::hook_size(this, &*p.path, &mut sz));
            assert_eq!(sz, 4321);
        }
        assert_eq!((FAKE_EXISTS.load(Ordering::SeqCst), FAKE_SIZE.load(Ordering::SeqCst)), (e + 1, s + 1));
        // The game's node was only read: its cached length is still -1.
        assert_eq!(p.node.len, -1);
    }
    teardown(&dir);
}

#[test]
fn h_observe_mode_forwards_everything() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let (dir, _file) = setup_hooks(b"abc");
    hooks::SERVE.store(false, Ordering::SeqCst);
    let this = 0x5000usize as *mut c_void;
    let p = fake_path(KEY, true);
    unsafe {
        let (o, e, s) = (FAKE_OPEN.load(Ordering::SeqCst), FAKE_EXISTS.load(Ordering::SeqCst), FAKE_SIZE.load(Ordering::SeqCst));
        let mut out: *mut Handler = core::ptr::null_mut();
        let mut status = 0u8;
        hooks::hook_open(this, &mut out, &*p.path, 0, &mut status);
        assert!(out.is_null());
        assert!(!hooks::hook_exists(this, &*p.path));
        let mut sz = 0u64;
        assert!(!hooks::hook_size(this, &*p.path, &mut sz));
        assert_eq!(
            (FAKE_OPEN.load(Ordering::SeqCst), FAKE_EXISTS.load(Ordering::SeqCst), FAKE_SIZE.load(Ordering::SeqCst)),
            (o + 1, e + 1, s + 1)
        );
    }
    hooks::SERVE.store(true, Ordering::SeqCst);
    teardown(&dir);
}

#[test]
fn h_slot14_always_forwards_all_arguments() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let (dir, _file) = setup_hooks(b"abc");
    for key in [KEY, "gamedata/not/in/manifest.bin"] {
        let p = fake_path(key, true);
        let pp: *const PaPath = &*p.path;
        let want: Vec<usize> = vec![
            0x1111, 0x2222, pp as usize, 0x3333_0000_0000_3333, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 0xffff_ffff_ffff_fff5,
        ];
        let r = unsafe {
            hooks::hook_load_async(
                want[0] as *mut c_void, want[1] as *mut c_void, pp, want[3], want[4], want[5], want[6], want[7],
                want[8], want[9], want[10], want[11], want[12], want[13], want[14], want[15],
            )
        };
        assert_eq!(r as usize, 0x2222);
        assert_eq!(*FAKE_ASYNC_ARGS.lock().unwrap(), want);
    }
    teardown(&dir);
}

#[test]
fn h_a_served_file_is_frozen_while_pinned() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let (dir, file) = setup_hooks(b"abcdef");
    // The pin shares reads only: no writer, no delete, no rename while the plugin runs.
    let sharing_violation = |r: std::io::Result<()>| r.unwrap_err().raw_os_error() == Some(32);
    assert!(sharing_violation(std::fs::write(&file, b"abc")), "write refused");
    assert!(sharing_violation(std::fs::remove_file(&file)), "delete refused");
    assert!(sharing_violation(std::fs::rename(&file, dir.join("moved.bin"))), "rename refused");
    // Readers are fine, including the open hook's own call.
    assert_eq!(std::fs::read(&file).unwrap(), b"abcdef");
    let p = fake_path(KEY, true);
    unsafe {
        let mut out: *mut Handler = core::ptr::null_mut();
        let mut status = 0u8;
        hooks::hook_open(0x5000usize as *mut c_void, &mut out, &*p.path, 0, &mut status);
        assert!(!out.is_null());
        let dtor: DtorFn = core::mem::transmute(*((*out).vtbl as *const usize));
        dtor(out, 1);
    }
    teardown(&dir);
}

#[test]
fn h_after_a_failed_open_all_three_hooks_send_the_path_to_the_game() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let (dir, _file) = setup_hooks(b"abcdef");
    // An entry without a pin whose file then vanishes: the only way an open can fail once the
    // startup check passed (in the game the pin rules this out; handle exhaustion remains).
    let gone = dir.join("files").join("gone.bin");
    std::fs::write(&gone, b"xyz").unwrap();
    let e = Entry::new(KEY, loose::extended_path(&gone), 3, Pin::none());
    swap_table(Some(Table::new(vec![e])));
    std::fs::remove_file(&gone).unwrap();
    let this = 0x5000usize as *mut c_void;
    let p = fake_path(KEY, true);
    unsafe {
        let (o, x, s) = (FAKE_OPEN.load(Ordering::SeqCst), FAKE_EXISTS.load(Ordering::SeqCst), FAKE_SIZE.load(Ordering::SeqCst));
        // Before the failure: ours (the first hits ask the game once each, for the log).
        assert!(hooks::hook_exists(this, &*p.path));
        let mut sz = 0u64;
        assert!(hooks::hook_size(this, &*p.path, &mut sz));
        assert_eq!(sz, 3);
        // The open fails, falls back to the game, and marks the entry broken.
        let mut out: *mut Handler = core::ptr::null_mut();
        let mut status = 0u8;
        hooks::hook_open(this, &mut out, &*p.path, 0, &mut status);
        assert!(out.is_null());
        assert_eq!(status, 3, "the game's answer");
        assert_eq!(FAKE_OPEN.load(Ordering::SeqCst), o + 1);
        let t = &*hooks::TABLE.load(Ordering::SeqCst);
        assert!(t.get(KEY.as_bytes()).unwrap().broken.load(Ordering::SeqCst));
        // From now on exists, getFileSize and open all give the game's answer.
        let (x1, s1) = (FAKE_EXISTS.load(Ordering::SeqCst), FAKE_SIZE.load(Ordering::SeqCst));
        assert_eq!((x1, s1), (x + 1, s + 1));
        assert!(!hooks::hook_exists(this, &*p.path));
        let mut sz = 0u64;
        assert!(!hooks::hook_size(this, &*p.path, &mut sz));
        assert_eq!(sz, u64::MAX);
        hooks::hook_open(this, &mut out, &*p.path, 0, &mut status);
        assert!(out.is_null());
        assert_eq!(
            (FAKE_OPEN.load(Ordering::SeqCst), FAKE_EXISTS.load(Ordering::SeqCst), FAKE_SIZE.load(Ordering::SeqCst)),
            (o + 2, x1 + 1, s1 + 1)
        );
    }
    teardown(&dir);
}

#[test]
fn h_hooks_are_safe_from_many_threads() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let content = vec![0x5au8; 65_536];
    let (dir, _file) = setup_hooks(&content);
    let threads: Vec<_> = (0..8)
        .map(|t| {
            std::thread::spawn(move || {
                for i in 0..200 {
                    let key = if (i + t) % 2 == 0 { KEY.to_string() } else { format!("gamedata/miss/{i}.bin") };
                    let p = fake_path(&key, i % 3 == 0);
                    unsafe {
                        let mut out: *mut Handler = core::ptr::null_mut();
                        let mut st = 0u8;
                        hooks::hook_open(0x5000usize as *mut c_void, &mut out, &*p.path, 0, &mut st);
                        if !out.is_null() {
                            let vt = (*out).vtbl as *const usize;
                            let dtor: DtorFn = core::mem::transmute(*vt);
                            dtor(out, 1);
                        }
                        let _ = hooks::hook_exists(0x5000usize as *mut c_void, &*p.path);
                    }
                }
            })
        })
        .collect();
    for t in threads {
        t.join().unwrap();
    }
    teardown(&dir);
}

// ---- misc ----------------------------------------------------------------------------------------

#[test]
fn sha256_known_vectors() {
    assert_eq!(sha256::hex(&sha256::digest(b"")), "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855");
    assert_eq!(sha256::hex(&sha256::digest(b"abc")), "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad");
    assert_eq!(
        sha256::hex(&sha256::digest(b"abcdbcdecdefdefgefghfghighijhijkijkljklmklmnlmnomnopnopq")),
        "248d6a61d20638b8e5c026930c3e6039a33ce45964ff2167f6ecedd419db06c1"
    );
    let million = vec![b'a'; 1_000_000];
    assert_eq!(sha256::hex(&sha256::digest(&million)), "cdc76e5c9914fb9281a1c7e284d73e67f1809a48a497200e046d39ccc7112cd0");
    // Streaming in odd chunks gives the same digest.
    let mut s = sha256::Sha256::new();
    for c in million.chunks(997) {
        s.update(c);
    }
    assert_eq!(s.finish(), sha256::digest(&million));
}

#[test]
fn table_lookup_is_exact() {
    let t = Table::new(vec![Entry::new("gamedata/a.bin", loose::extended_path(Path::new("C:\\x\\a.bin")), 3, Pin::none())]);
    assert!(t.get(b"gamedata/a.bin").is_some());
    assert!(t.get(b"gamedata/a.bi").is_none());
    assert!(t.get(b"gamedata/a.bin\0").is_none());
    let e = t.get(b"gamedata/a.bin").unwrap();
    assert_eq!(e.wpath.last(), Some(&0));
    assert_eq!(loose::display(&e.wpath), r"\\?\C:\x\a.bin");
    unsafe {
        assert_eq!((*e.node).refcnt, i32::MIN);
        assert_eq!((*e.node).len, 14);
    }
}


// ---- patching: the 2.06 Package vtable copied into a read-only page of our own ----------------------

unsafe fn protection_of(addr: usize) -> u32 {
    let mut mbi: MEMORY_BASIC_INFORMATION = core::mem::zeroed();
    VirtualQuery(addr as *const _, &mut mbi, core::mem::size_of::<MEMORY_BASIC_INFORMATION>());
    mbi.Protect
}

#[test]
fn p_patch_writes_the_four_slots_and_restores_protection() {
    let Some((mem, hdr)) = copy_image() else { return };
    let img = Image::new(mem, hdr.image_base, hdr.clone(), None);
    let loc = locate::locate(&img).unwrap();
    unsafe {
        let page = VirtualAlloc(core::ptr::null_mut(), 0x1000, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE) as usize;
        assert_ne!(page, 0);
        let vt = page + 0x100;
        for (i, e) in loc.package.entries.iter().enumerate() {
            *((vt + i * 8) as *mut u64) = *e;
        }
        let mut old = 0u32;
        assert_ne!(VirtualProtect(page as *mut _, 0x1000, PAGE_READONLY, &mut old), 0);
        // A fake image base that puts the vtable RVA on our page.
        let base = vt - loc.package.vtable_rva as usize;
        let sites = crate::init::sites_for(&loc, base);
        assert_eq!(sites.map(|s| s.slot), [3, 11, 12, 14]);
        assert_eq!(sites.map(|s| s.addr - vt), [0x18, 0x58, 0x60, 0x70]);

        // Rollback: if a later slot doesn't hold what the locator read, nothing stays written.
        let mut bad = sites;
        bad[2].original ^= 1;
        let e = crate::patch::apply(&bad).unwrap_err();
        assert!(e.left_patched.is_empty(), "{e}");
        let e = e.msg;
        assert!(e.contains("getFileSize") && e.contains("rolled back 2 of 2"), "{e}");
        for (i, e) in loc.package.entries.iter().enumerate() {
            assert_eq!(*((vt + i * 8) as *const u64), *e, "slot {i} after rollback");
        }
        assert_eq!(protection_of(vt), PAGE_READONLY);

        crate::patch::apply(&sites).unwrap();
        for (i, e) in loc.package.entries.iter().enumerate() {
            let now = *((vt + i * 8) as *const u64) as usize;
            match sites.iter().find(|s| s.slot == i) {
                Some(s) => assert_eq!(now, s.hook, "slot {i} patched"),
                None => assert_eq!(now as u64, *e, "slot {i} untouched"),
            }
        }
        assert_eq!(protection_of(vt), PAGE_READONLY, "protection restored");
        // Patching twice is refused (slots no longer hold the originals).
        assert!(crate::patch::apply(&sites).is_err());
        VirtualFree(page as *mut _, 0, MEM_RELEASE);
    }
}

#[test]
fn p_in_memory_headers_and_readable_ranges_of_our_own_exe() {
    unsafe {
        let base = GetModuleHandleW(core::ptr::null()) as *const u8;
        let hdr = crate::init::running_headers(base).unwrap();
        assert_eq!(hdr.machine, 0x8664);
        let ranges = pe::readable_ranges_in_memory(base, hdr.size_of_image);
        assert!(!ranges.is_empty());
        assert_eq!(ranges[0].0, 0);
        let mem = core::slice::from_raw_parts(base, hdr.size_of_image as usize);
        let img = Image::new(mem, base as u64, hdr.clone(), Some(ranges));
        // Every section of the running test exe is readable, and the locator fails cleanly (no game classes here).
        // With no RTTI name the anchor route runs, and refuses: this exe holds the plugin's own copy of the
        // anchor string, loaded by more than one function.
        for s in hdr.sections.iter().filter(|s| s.chars & pe::SCN_MEM_READ != 0) {
            assert!(img.is_readable(s.rva, 1), "{:?}", s.name);
        }
        let e = locate::locate(&img).unwrap_err();
        assert!(e.contains("not found") || e.contains("(want 1)"), "{e}");
    }
}

#[test]
fn h_trace_opens_spends_its_budget_and_changes_nothing() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let (dir, _file) = setup_hooks(b"abc");
    hooks::TRACE_OPENS_LEFT.store(2, Ordering::SeqCst);
    let p = fake_path("gamedata/miss.bin", true);
    let hit = fake_path(KEY, false);
    unsafe {
        let o = FAKE_OPEN.load(Ordering::SeqCst);
        for _ in 0..3 {
            let mut out: *mut Handler = core::ptr::null_mut();
            let mut st = 0u8;
            hooks::hook_open(0x5000usize as *mut c_void, &mut out, &*p.path, 0, &mut st);
            assert!(out.is_null());
        }
        assert_eq!(FAKE_OPEN.load(Ordering::SeqCst), o + 3);
        assert_eq!(hooks::TRACE_OPENS_LEFT.load(Ordering::SeqCst), 0);
        hooks::TRACE_OPENS_LEFT.store(1, Ordering::SeqCst);
        let mut out: *mut Handler = core::ptr::null_mut();
        let mut st = 0u8;
        hooks::hook_open(0x5000usize as *mut c_void, &mut out, &*hit.path, 0, &mut st);
        assert!(!out.is_null(), "a traced manifest path is still served");
        let dtor: DtorFn = core::mem::transmute(*((*out).vtbl as *const usize));
        dtor(out, 1);
        assert_eq!(hooks::TRACE_OPENS_LEFT.load(Ordering::SeqCst), 0);
    }
    teardown(&dir);
}

#[link(name = "kernel32")]
extern "system" {
    fn LoadLibraryExW(name: *const u16, file: HANDLE, flags: u32) -> HMODULE;
    fn FreeLibrary(m: HMODULE) -> BOOL;
}
const LOAD_LIBRARY_AS_IMAGE_RESOURCE: u32 = 0x20;

#[test]
fn a_locator_on_the_206_exe_mapped_by_the_os_loader() {
    // The OS maps the copy as an image (SEC_IMAGE, read-only): nothing in it runs, nothing is
    // relocated. This exercises the in-memory path: header read, VirtualQuery ranges, locator.
    let Some(exe) = copy_exe() else { return };
    let w = wide(&exe);
    unsafe {
        let m = LoadLibraryExW(w.as_ptr(), core::ptr::null_mut(), LOAD_LIBRARY_AS_IMAGE_RESOURCE);
        assert!(!m.is_null(), "LoadLibraryExW error {}", GetLastError());
        let base = (m as usize & !0xffff) as *const u8;
        let hdr = crate::init::running_headers(base).unwrap();
        assert_eq!((hdr.timestamp, hdr.size_of_image), (0x6B07E5E9, 0x13D05000));
        let ranges = pe::readable_ranges_in_memory(base, hdr.size_of_image);
        let mem = core::slice::from_raw_parts(base, hdr.size_of_image as usize);
        // Unrelocated mapping: absolute pointers are relative to the preferred ImageBase.
        let img = Image::new(mem, hdr.image_base, hdr.clone(), Some(ranges));
        let loc = locate::locate(&img).expect("locate in the mapped image");
        assert_eq!(loc.package.vtable_rva, 0x5cca718);
        assert_eq!(loc.slots, Slots { open: 3, exists: 11, size: 12, load_async: 14 });
        crate::init::cross_check(&loc, &KNOWN_BUILDS[0]).unwrap();
        FreeLibrary(m);
    }
}

// ---- review follow-up: long paths, pinning, observe logs, rollback, module pin -----------------

#[link(name = "kernel32")]
extern "system" {
    fn GetFinalPathNameByHandleW(h: HANDLE, buf: *mut u16, len: u32, flags: u32) -> u32;
}

/// Replaces the installed table and drops the old one (tests only: every handler a test makes is
/// destroyed before it ends, and dropping closes the old table's pins so temp dirs can go).
fn swap_table(t: Option<Table>) {
    let p = t.map_or(core::ptr::null_mut(), |t| Box::into_raw(Box::new(t)));
    let old = hooks::TABLE.swap(p, Ordering::AcqRel);
    if !old.is_null() {
        unsafe { drop(Box::from_raw(old)) };
    }
}

fn teardown(dir: &Path) {
    swap_table(None);
    let _ = std::fs::remove_dir_all(dir);
}

/// Whether `h` is an open handle to `path`.
unsafe fn handle_names(h: HANDLE, path: &Path) -> bool {
    let mut buf = vec![0u16; 4096];
    let n = GetFinalPathNameByHandleW(h, buf.as_mut_ptr(), buf.len() as u32, 0) as usize;
    if n == 0 || n >= buf.len() {
        return false;
    }
    let got = String::from_utf16_lossy(&buf[..n]).to_lowercase();
    let want = std::fs::canonicalize(path).unwrap().display().to_string().to_lowercase();
    got == want
}

#[test]
fn loose_paths_are_extended_length() {
    let s = |p: &str| loose::display(&loose::extended_path(Path::new(p)));
    assert_eq!(s(r"C:\a\b"), r"\\?\C:\a\b");
    assert_eq!(s("C:/a/./b/../c"), r"\\?\C:\a\c");
    assert_eq!(s(r"\\srv\share\x\y"), r"\\?\UNC\srv\share\x\y");
    assert_eq!(s(r"\\?\C:\x\..\y"), r"\\?\C:\x\..\y", "verbatim paths are kept as they are");
    let rel = s(r"rel\f.bin");
    assert!(rel.starts_with(r"\\?\") && rel.ends_with(r"\rel\f.bin"), "{rel}");
    let w = loose::extended_path(Path::new(r"C:\a"));
    assert_eq!(w.last(), Some(&0));
    assert_eq!(loose::to_path(&w), Path::new(r"\\?\C:\a"));
}

#[test]
fn h_a_loose_file_past_max_path_is_served() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let (dir, _short) = setup_hooks(b"x"); // installs the fake originals
    let files = dir.join("files");
    let rel: Vec<String> = (0..8).map(|i| format!("segment_with_a_long_name_0123456789_{i}")).collect();
    let rel = format!("{}\\vehicleinfo.staticinfobody", rel.join("\\"));
    let file = files.join(&rel);
    std::fs::create_dir_all(file.parent().unwrap()).unwrap();
    let content: Vec<u8> = (0..7777u32).map(|i| (i % 251) as u8).collect();
    std::fs::write(&file, &content).unwrap();
    let plain = wide(&file);
    assert!(plain.len() > 300, "path is {} chars", plain.len() - 1);
    unsafe {
        // Control: the plain path, as the old hook passed it. Whether it opens depends on the
        // process being long-path aware (the game is not); this test exe's answer is printed.
        let h = CreateFileW(plain.as_ptr(), GENERIC_READ, FILE_SHARE_READ, core::ptr::null_mut(), OPEN_EXISTING, 0, core::ptr::null_mut());
        let err = GetLastError();
        if h == INVALID_HANDLE_VALUE {
            eprintln!("control: plain CreateFileW on a {}-char path fails here (error {err}), as in the game", plain.len() - 1);
        } else {
            eprintln!("control: plain CreateFileW on a {}-char path opens here (this process is long-path aware)", plain.len() - 1);
            CloseHandle(h);
        }
    }
    let t = format!(
        "{}\n{KEY}\t{rel}\t{}\t{}\n",
        header_206(),
        content.len(),
        sha256::hex(&sha256::digest(&content))
    );
    let m = manifest::parse(&t).unwrap();
    let (table, drops) = crate::init::build_table(&m, &files, true);
    assert!(drops.is_empty(), "{drops:?}");
    assert_eq!(table.len(), 1);
    assert!(loose::display(&table.entries[0].wpath).starts_with(r"\\?\"));
    swap_table(Some(table));
    let p = fake_path(KEY, true);
    unsafe {
        let o = FAKE_OPEN.load(Ordering::SeqCst);
        let mut out: *mut Handler = core::ptr::null_mut();
        let mut status = 0u8;
        hooks::hook_open(0x5000usize as *mut c_void, &mut out, &*p.path, 0, &mut status);
        assert!(!out.is_null(), "served, not fallen back");
        assert_eq!(FAKE_OPEN.load(Ordering::SeqCst), o);
        assert_eq!(read_all_overlapped((*out).file.h, (*out).orig_size), content);
        let dtor: DtorFn = core::mem::transmute(*((*out).vtbl as *const usize));
        dtor(out, 1);
    }
    teardown(&dir);
}

#[test]
fn h_hooks_log_the_games_own_answers() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let logdir = temp_dir("log");
    let logfile = logdir.join("runtime.log");
    crate::log::init(&logfile).unwrap();
    let this = 0x5000usize as *mut c_void;

    // Observe: everything forwarded; the first hit of each kind logs what the game answered.
    let (dir, _f) = setup_hooks(&[7u8; 4321]);
    hooks::SERVE.store(false, Ordering::SeqCst);
    static FAKE_PAZ_VTBL: [usize; 2] = [0, 0];
    let paz_vptr = FAKE_PAZ_VTBL.as_ptr() as usize;
    let mut game = plain_handler(INVALID_HANDLE_VALUE, 4000, this, core::ptr::null_mut());
    game.vtbl = paz_vptr as *const HandlerVtbl;
    game.stored_size = 1500;
    game.flags = 0x01;
    hooks::PAZ_VPTR.store(paz_vptr, Ordering::SeqCst);
    FAKE_OPEN_HANDLER.store(&mut game as *mut Handler as usize, Ordering::SeqCst);
    FAKE_SIZE_ANSWER.store(4000, Ordering::SeqCst);
    FAKE_EXISTS_ANSWER.store(true, Ordering::SeqCst);
    let p = fake_path(KEY, true);
    unsafe {
        assert!(hooks::hook_exists(this, &*p.path));
        let mut sz = 0u64;
        assert!(hooks::hook_size(this, &*p.path, &mut sz));
        assert_eq!(sz, 4000, "the game's answer");
        let mut out: *mut Handler = core::ptr::null_mut();
        let mut st = 0u8;
        hooks::hook_open(this, &mut out, &*p.path, 0, &mut st);
        assert_eq!(out, &mut game as *mut Handler, "the game's handler, untouched");
    }
    FAKE_OPEN_HANDLER.store(0, Ordering::SeqCst);
    hooks::PAZ_VPTR.store(0, Ordering::SeqCst);
    hooks::SERVE.store(true, Ordering::SeqCst);
    teardown(&dir);

    // Serve: our answers, plus the game's own once per entry for the log.
    let (dir, _f) = setup_hooks(&[7u8; 4321]);
    FAKE_SIZE_ANSWER.store(4321, Ordering::SeqCst);
    unsafe {
        assert!(hooks::hook_exists(this, &*p.path));
        let mut sz = 0u64;
        assert!(hooks::hook_size(this, &*p.path, &mut sz));
        assert_eq!(sz, 4321);
    }
    FAKE_SIZE_ANSWER.store(u64::MAX, Ordering::SeqCst);
    FAKE_EXISTS_ANSWER.store(false, Ordering::SeqCst);
    teardown(&dir);

    crate::log::close();
    let log = std::fs::read_to_string(&logfile).unwrap();
    let _ = std::fs::remove_dir_all(&logdir);
    for want in [
        format!("observe: exists {KEY}: the game says true"),
        format!("observe: getFileSize {KEY}: the game says 4000, manifest file 4321 bytes (DIFFERENT size)"),
        format!("observe: open {KEY} forwarded: the game's handler says offset 0x0, stored 1500 bytes, decoded 4000 bytes, flags 0x01; manifest file 4321 bytes (DIFFERENT size)"),
        format!("serve: exists {KEY} = true (the game's own answer: true)"),
        format!("serve: getFileSize {KEY} = 4321 (the game's own: 4321; same size)"),
    ] {
        assert!(log.contains(&want), "missing log line {want:?} in:\n{log}");
    }
}

fn fake_sites() -> Vec<crate::patch::Site> {
    (0..4)
        .map(|i| crate::patch::Site { name: ["open", "exists", "getFileSize", "loadAsync"][i], slot: i, addr: i, original: 100 + i, hook: 200 + i })
        .collect()
}

#[test]
fn p_a_failed_patch_rolls_back_every_written_slot_and_names_leftovers() {
    use crate::patch::{apply_with, SwapError};
    let sites = fake_sites();
    // fail(addr, forward) -> None (works), Some(true) (written, protection not restored),
    // Some(false) (not written).
    let run = |fail: &dyn Fn(usize, bool) -> Option<bool>| {
        let mut mem: Vec<usize> = (0..4).map(|i| 100 + i).collect();
        let r = apply_with(&sites, |addr, expected, new| {
            let forward = new >= 200;
            if mem[addr] != expected {
                return Err(SwapError { written: false, msg: "mismatch".into() });
            }
            match fail(addr, forward) {
                Some(false) => Err(SwapError { written: false, msg: "VirtualProtect failed".into() }),
                Some(true) => {
                    mem[addr] = new;
                    Err(SwapError { written: true, msg: "restoring protection failed".into() })
                }
                None => {
                    mem[addr] = new;
                    Ok(())
                }
            }
        });
        (r, mem)
    };

    // All good.
    let (r, mem) = run(&|_, _| None);
    assert!(r.is_ok());
    assert_eq!(mem, [200, 201, 202, 203]);

    // Slot 2's write lands but its protection can't be restored: slot 2 is rolled back too.
    let (r, mem) = run(&|a, f| (a == 2 && f).then_some(true));
    let e = r.unwrap_err();
    assert_eq!(mem, [100, 101, 102, 103], "every slot back to the game's");
    assert!(e.left_patched.is_empty());
    assert!(e.msg.contains("rolled back 3 of 3") && e.msg.contains("every slot holds the game's original"), "{}", e.msg);

    // ...and the rollback of slot 1 fails: slot 1 is reported as still patched.
    let (r, mem) = run(&|a, f| match (a, f) {
        (2, true) => Some(true),
        (1, false) => Some(false),
        _ => None,
    });
    let e = r.unwrap_err();
    assert_eq!(mem, [100, 201, 102, 103]);
    assert_eq!(e.left_patched.iter().map(|s| s.slot).collect::<Vec<_>>(), [1]);
    assert!(e.msg.contains("rolled back 2 of 3") && e.msg.contains("STILL PATCHED: exists (slot 1)"), "{}", e.msg);

    // A rollback whose own protection restore fails still counts: the pointer is back.
    let (r, mem) = run(&|a, f| match (a, f) {
        (3, true) => Some(false),
        (0, false) => Some(true),
        _ => None,
    });
    let e = r.unwrap_err();
    assert_eq!(mem, [100, 101, 102, 103]);
    assert!(e.left_patched.is_empty());
    assert!(e.msg.contains("rolled back 3 of 3") && e.msg.contains("open (slot 0) rolled back, but"), "{}", e.msg);

    // The first write fails unwritten: nothing to roll back.
    let (r, mem) = run(&|a, f| (a == 0 && f).then_some(false));
    let e = r.unwrap_err();
    assert_eq!(mem, [100, 101, 102, 103]);
    assert!(e.left_patched.is_empty() && e.msg.contains("rolled back 0 of 0"), "{}", e.msg);
}

#[test]
fn pin_this_module_pins_the_module_holding_the_code() {
    // In the test exe the code lives in the exe itself, so pinning it is harmless.
    let m = pin_this_module().expect("GetModuleHandleExW");
    assert_eq!(m, unsafe { GetModuleHandleW(core::ptr::null()) });
}

// ---- texture support: pa::FileLoaderWindows + staged 0.pathc redirect --------------------------

#[test]
fn t_file_loader_locator_finds_vtable_and_open_slot_on_206() {
    let Some((mem, hdr)) = copy_image() else { return };
    let img = Image::new(mem, hdr.image_base, hdr.clone(), None);
    let fl = locate::locate_file_loader(&img).expect("locate_file_loader");

    assert_eq!(fl.class.td_rva, 0x716_aa98);
    assert_eq!(fl.class.col_rva, 0x641_2708);
    assert_eq!(fl.class.vtable_rva, 0x5cc_0978);
    assert_eq!(fl.class.entries.len(), 6);
    assert_eq!(fl.open_slot, 1);
    assert_eq!(fl.open_rva(), 0x15d_14a0);
    assert_eq!(fl.read_slot, 3);
    assert_eq!(fl.class.entry_rvas[fl.read_slot], 0x15d_1810);

    let known = &KNOWN_BUILDS[0];
    crate::init::cross_check_file_loader(&fl, known).expect("cross_check_file_loader");

    let mut bad = fl.clone();
    bad.open_slot = 2;
    assert!(crate::init::cross_check_file_loader(&bad, known).is_err());

    let mut bad = fl.clone();
    bad.class.vtable_rva += 8;
    assert!(crate::init::cross_check_file_loader(&bad, known).is_err());

    let mut bad = fl.clone();
    bad.class.entries.pop();
    assert!(crate::init::cross_check_file_loader(&bad, known).is_err());
}

#[test]
fn t_file_loader_locator_on_os_mapped_206_exe() {
    let Some(exe) = copy_exe() else { return };
    let w = loose::extended_path(&exe);
    const LOAD_LIBRARY_AS_IMAGE_RESOURCE: u32 = 0x20;
    #[link(name = "kernel32")]
    extern "system" {
        fn LoadLibraryExW(lp: *const u16, hfile: HANDLE, flags: u32) -> HMODULE;
        fn FreeLibrary(h: HMODULE) -> i32;
    }
    let hmod = unsafe { LoadLibraryExW(w.as_ptr(), core::ptr::null_mut(), LOAD_LIBRARY_AS_IMAGE_RESOURCE) };
    assert!(!hmod.is_null(), "LoadLibraryExW failed: {}", unsafe { GetLastError() });
    let base = (hmod as usize & !3usize) as *const u8;
    let res = unsafe {
        let hdr = crate::init::running_headers(base).expect("running_headers");
        let ranges = pe::readable_ranges_in_memory(base, hdr.size_of_image);
        let mem = core::slice::from_raw_parts(base, hdr.size_of_image as usize);
        let img = Image::new(mem, hdr.image_base, hdr, Some(ranges));
        locate::locate_file_loader(&img)
    };
    unsafe { FreeLibrary(hmod) };
    let fl = res.expect("locate_file_loader on OS-mapped 2.06 exe");
    assert_eq!(fl.class.vtable_rva, 0x5cc_0978);
    assert_eq!(fl.class.entries.len(), 6);
    assert_eq!(fl.open_slot, 1);
    assert_eq!(fl.open_rva(), 0x15d_14a0);
}

#[test]
fn t_file_loader_locator_refuses_when_open_or_read_behaviour_is_gone() {
    let Some((mem, hdr)) = copy_image() else { return };

    // Corrupt CreateFile2 indirect call (0x15d15b0: FF 15 -> 90 90): must refuse.
    let mut m = mem.clone();
    m[0x15d_15b0] = 0x90;
    let img = Image::new(&m, hdr.image_base, hdr.clone(), None);
    let err = locate::locate_file_loader(&img).unwrap_err();
    assert!(err.contains("FileLoaderWindows::open"), "{err}");

    // Corrupt GetFileSizeEx indirect call (0x15d16de: FF 15 -> 90 90): must refuse.
    let mut m = mem.clone();
    m[0x15d_16de] = 0x90;
    let img = Image::new(&m, hdr.image_base, hdr.clone(), None);
    let err = locate::locate_file_loader(&img).unwrap_err();
    assert!(err.contains("FileLoaderWindows::open"), "{err}");

    // Hide the ReadFile error string reference in slot 3 (0x15d1903: 48 8D -> 48 8B): must refuse.
    let mut m = mem.clone();
    m[0x15d_1903 + 1] = 0x8B;
    let img = Image::new(&m, hdr.image_base, hdr.clone(), None);
    let err = locate::locate_file_loader(&img).unwrap_err();
    assert!(err.contains("FileLoaderWindows::read"), "{err}");
}

#[test]
fn t_manifest_pathc_header_and_dds_entries() {
    let sha = "b".repeat(64);
    let vsha = "c".repeat(64);
    let good = format!(
        "{}\tpathc=0.pathc\tpathc_sha256={sha}\tpathc_vanilla_sha256={vsha}\nui/texture/icon/a.dds\ta.dds\t512\t-\ngamedata/x.bin\tx.bin\t16\t-\n",
        header_206()
    );
    let m = manifest::parse(&good).expect("manifest with pathc");
    assert_eq!(m.header.pathc.as_deref(), Some("0.pathc"));
    assert_eq!(m.header.pathc_sha256, Some([0xbb; 32]));
    assert_eq!(m.header.pathc_vanilla_sha256, Some([0xcc; 32]));
    assert!(m.rejected.is_empty(), "{:?}", m.rejected);
    assert_eq!(m.dds_rejected, 0);
    assert_eq!(m.lines.len(), 2);
    assert_eq!(m.lines[0].game_path, "ui/texture/icon/a.dds");

    // Without pathc= in header, .dds is still rejected and counted in dds_rejected.
    let no_pathc = format!("{}\nui/texture/icon/a.dds\ta.dds\t512\t-\n", header_206());
    let m2 = manifest::parse(&no_pathc).unwrap();
    assert!(m2.lines.is_empty());
    assert_eq!(m2.rejected.len(), 1);
    assert_eq!(m2.dds_rejected, 1);
    assert!(m2.rejected[0].1.contains(".dds"));

    // Duplicate .dds lines are counted in dds_rejected.
    let dup_dds = format!(
        "{}\tpathc=0.pathc\tpathc_sha256={sha}\tpathc_vanilla_sha256={vsha}\nui/a.dds\ta.dds\t512\t-\nui/a.dds\tb.dds\t512\t-\n",
        header_206()
    );
    let m3 = manifest::parse(&dup_dds).unwrap();
    assert!(m3.lines.is_empty());
    assert_eq!(m3.dds_rejected, 2);

    // Bad pathc / missing required pathc_sha256 or pathc_vanilla_sha256 headers are refused.
    let base = header_206();
    for bad in [
        format!("{base}\tpathc=0.pathc"),
        format!("{base}\tpathc=0.pathc\tpathc_sha256={sha}"),
        format!("{base}\tpathc=0.pathc\tpathc_vanilla_sha256={vsha}"),
        format!("{base}\tpathc=../0.pathc\tpathc_sha256={sha}\tpathc_vanilla_sha256={vsha}"),
        format!("{base}\tpathc=C:\\0.pathc\tpathc_sha256={sha}\tpathc_vanilla_sha256={vsha}"),
        format!("{base}\tpathc=\tpathc_sha256={sha}\tpathc_vanilla_sha256={vsha}"),
        format!("{base}\tpathc=0.pathc\tpathc=1.pathc\tpathc_sha256={sha}\tpathc_vanilla_sha256={vsha}"),
        format!("{base}\tpathc_sha256={sha}"),
        format!("{base}\tpathc_vanilla_sha256={vsha}"),
        format!("{base}\tpathc=0.pathc\tpathc_sha256=abc\tpathc_vanilla_sha256={vsha}"),
        format!("{base}\tpathc=0.pathc\tpathc_sha256={sha}\tpathc_vanilla_sha256=xyz"),
    ] {
        assert!(manifest::parse(&bad).is_err(), "should refuse {bad:?}");
    }
}

#[test]
fn t_is_base_meta_pathc_matches_only_base_and_never_dlc() {
    let root = crate::path::normalize_game_root(Path::new(r"D:\Games\DLC\Crimson Desert"));
    assert_eq!(root, b"d:/games/dlc/crimson desert");

    // Windows: only the absolute <root>/meta/0.pathc the game passes (live 2.06.1 log form).
    for yes in [
        &br"D:\Games\DLC\Crimson Desert\meta\0.pathc"[..],
        b"d:/games/dlc/crimson desert/meta/0.pathc",
        b"D:/Games/DLC/Crimson Desert/META//0.PATHC",
        br"D:\Games\DLC\Crimson Desert\bin64\..\meta\0.pathc",
        br"D:\Games\DLC\Crimson Desert\.\meta\0.pathc",
        br"\\?\D:\Games\DLC\Crimson Desert\meta\0.pathc",
    ] {
        assert!(
            is_base_meta_pathc_os(yes, Some(&root), None, false),
            "expected match for {:?}",
            String::from_utf8_lossy(yes)
        );
    }
    for no in [
        &b""[..],
        // Relative and root-less forms: never seen from the game on Windows.
        b"meta/0.pathc",
        b"/meta/0.pathc",
        b"./meta/0.pathc",
        b"../meta/0.pathc",
        b"../../meta/0.pathc",
        br"meta\0.pathc",
        b"0.pathc",
        // macOS-only form.
        b"packages/meta/0.pathc",
        br"D:\Games\DLC\Crimson Desert\packages\meta\0.pathc",
        // '..' climbing above the drive root is refused, not dropped.
        br"D:\..\Games\DLC\Crimson Desert\meta\0.pathc",
        br"D:\Games\..\..\Games\DLC\Crimson Desert\meta\0.pathc",
        // DLC, staged, other files and other roots.
        b"dlc/dlc_01/meta/0.pathc",
        b"/dlc/dlc_01/meta/0.pathc",
        b"../dlc/dlc_01/meta/0.pathc",
        br"D:\Games\DLC\Crimson Desert\dlc\dlc_01\meta\0.pathc",
        b"D:/Games/DLC/Crimson Desert/DLC/dlc_01/META/0.PATHC",
        br"D:\Games\DLC\Crimson Desert\bin64\..\dlc\dlc_01\meta\0.pathc",
        br"E:\Other\meta\0.pathc",
        br"D:\Games\DLC\Crimson Desert Old\meta\0.pathc",
        br"D:\Games\DLC\Crimson Desert\meta\0.papgt",
        br"D:\Games\DLC\Crimson Desert\meta\0.pathc.bak",
        br"D:\Games\DLC\Crimson Desert\bin64\cdumm\0.pathc",
    ] {
        assert!(
            !is_base_meta_pathc_os(no, Some(&root), None, false),
            "expected NO match for {:?}",
            String::from_utf8_lossy(no)
        );
    }
    // Without a known root nothing matches on Windows.
    assert!(!is_base_meta_pathc_os(br"D:\Games\DLC\Crimson Desert\meta\0.pathc", None, None, false));
    // The running platform's entry point uses the Windows rules on a Windows build.
    assert_eq!(
        is_base_meta_pathc(b"meta/0.pathc", Some(&root), None),
        cfg!(target_os = "macos")
    );
}

fn synth_valid_pathc_bytes() -> Vec<u8> {
    let mut out = Vec::new();
    // 1 DDS record (148 B), 2 hashes (8 B), 2 map entries (40 B), 2 collision entries (48 B),
    // collision blob "a\0b\0" (4 B) = 28 + 148 + 8 + 40 + 48 + 4 = 276 B.
    for w in [0u32, 0, 148, 1, 2, 2, 4] {
        out.extend_from_slice(&w.to_le_bytes());
    }
    out.extend_from_slice(b"DDS ");
    out.resize(28 + 148, 0);
    // Strictly sorted hashes: 0x1000, 0x2000
    out.extend_from_slice(&0x0000_1000u32.to_le_bytes());
    out.extend_from_slice(&0x0000_2000u32.to_le_bytes());
    // Map entry 0: normal selector dds_index = 0
    for w in [0u32, 0, 0, 0, 0] {
        out.extend_from_slice(&w.to_le_bytes());
    }
    // Map entry 1: collision bucket [0, 2) -> (2 << 24) | (0 << 16) | 0xFFFF
    for w in [0x0200_FFFFu32, 0, 0, 0, 0] {
        out.extend_from_slice(&w.to_le_bytes());
    }
    // Collision entries 0 & 1 pointing to offsets 0 ("a\0") and 2 ("b\0"), dds_index = 0
    for off in [0u32, 2u32] {
        for w in [off, 0u32, 0, 0, 0, 0] {
            out.extend_from_slice(&w.to_le_bytes());
        }
    }
    out.extend_from_slice(b"a\0b\0");
    assert_eq!(out.len(), 276);
    out
}

#[test]
fn t_check_pathc_validates_structure_pins_and_allows_file_share_read() {
    let dir = temp_dir("pathc_check");
    let raw = synth_valid_pathc_bytes();
    let p = dir.join("0.pathc");
    std::fs::write(&p, &raw).unwrap();
    let sha = sha256::hex(&sha256::digest(&raw));
    let vsha = "d".repeat(64);

    let m = manifest::parse(&format!(
        "{}\tpathc=0.pathc\tpathc_sha256={sha}\tpathc_vanilla_sha256={vsha}\n",
        header_206()
    ))
    .unwrap();
    let cp = crate::init::check_pathc(&m, &dir).expect("check_pathc").expect("Some");
    assert_eq!(cp.size, 276);
    assert!(cp.cpath.ends_with(b"\0"));
    assert!(cp.pin.is_held());

    // While pinned: writes are blocked (error 32), but CreateFileW with GENERIC_READ +
    // FILE_SHARE_READ (same access/share as FileLoaderWindows::open's CreateFile2) succeeds.
    let e = std::fs::write(&p, b"overwrite").unwrap_err();
    assert_eq!(e.raw_os_error(), Some(32));
    unsafe {
        let h = loose::open_loose(&cp.wpath, FILE_SHARE_READ);
        assert!(h != INVALID_HANDLE_VALUE && !h.is_null(), "open with FILE_SHARE_READ failed: {}", GetLastError());
        CloseHandle(h);
    }
    drop(cp);

    // Truncated PATHC is refused.
    std::fs::write(&p, &raw[..275]).unwrap();
    let err = crate::init::check_pathc(&m, &dir).err().expect("truncated must fail");
    assert!(err.contains("sum to 276"), "{err}");

    // Record size 128 is now refused (only 148 accepted).
    let mut r128 = Vec::new();
    for w in [0u32, 0, 128, 1, 0, 0, 0] {
        r128.extend_from_slice(&w.to_le_bytes());
    }
    r128.extend_from_slice(b"DDS ");
    r128.resize(28 + 128, 0);
    assert!(crate::init::validate_pathc_bytes(&r128).is_err());

    // The first two header u32s must be 0, as in every vanilla 0.pathc.
    assert!(crate::init::validate_pathc_bytes(&raw).is_ok());
    for word in [0usize, 4] {
        let mut bad = raw.clone();
        bad[word..word + 4].copy_from_slice(&1u32.to_le_bytes());
        let err = crate::init::validate_pathc_bytes(&bad).unwrap_err();
        assert!(err.contains("header words 0 and 1"), "{err}");
    }
    // ...and the real vanilla files pass, when the copies are present.
    for p in [
        Path::new(COPY_ROOT).join(r"meta\0.pathc"),
        Path::new(COPY_ROOT_2061).join(r"meta\0.pathc"),
        Path::new(COPY_ROOT_MACOS_2061).join(r"packages\meta\0.pathc"),
    ] {
        if let Ok(v) = std::fs::read(&p) {
            assert!(crate::init::validate_pathc_bytes(&v).is_ok(), "{}", p.display());
        }
    }

    // Structural corruption checks:
    // (a) Bad DDS magic
    let mut bad = raw.clone();
    bad[28..32].copy_from_slice(b"NOPE");
    assert!(crate::init::validate_pathc_bytes(&bad).unwrap_err().contains("DDS "));

    // (b) Unsorted / duplicate key_hashes
    let mut bad = raw.clone();
    bad[28 + 148 + 4..28 + 148 + 8].copy_from_slice(&0x0000_1000u32.to_le_bytes());
    assert!(crate::init::validate_pathc_bytes(&bad).unwrap_err().contains("not strictly sorted"));

    // (c) Out-of-bounds dds_index in map_entry
    let maps_off = 28 + 148 + 8;
    let mut bad = raw.clone();
    bad[maps_off..maps_off + 4].copy_from_slice(&1u32.to_le_bytes()); // dds_record_count == 1 -> OOB
    assert!(crate::init::validate_pathc_bytes(&bad).unwrap_err().contains("dds_index"));

    // (d) Out-of-bounds collision range [0, 3) when collision_path_count == 2
    let mut bad = raw.clone();
    bad[maps_off + 20..maps_off + 24].copy_from_slice(&0x0300_FFFFu32.to_le_bytes());
    assert!(crate::init::validate_pathc_bytes(&bad).unwrap_err().contains("collision range"));

    // (e) Out-of-bounds dds_index in collision entry
    let colls_off = maps_off + 40;
    let mut bad = raw.clone();
    bad[colls_off + 4..colls_off + 8].copy_from_slice(&5u32.to_le_bytes());
    assert!(crate::init::validate_pathc_bytes(&bad).unwrap_err().contains("collision entry 0"));

    // (f) Unterminated collision string in blob
    let mut bad = raw.clone();
    let last = bad.len() - 1;
    bad[last] = b'x'; // remove NUL terminator of "b\0"
    assert!(crate::init::validate_pathc_bytes(&bad).unwrap_err().contains("NUL-terminated"));

    // Missing file is refused.
    std::fs::remove_file(&p).unwrap();
    assert!(crate::init::check_pathc(&m, &dir).is_err());

    let _ = std::fs::remove_dir_all(&dir);
}

static FAKE_FILE_OPEN_LOG: Mutex<Vec<(String, i64, u32)>> = Mutex::new(Vec::new());
static FAKE_FILE_OPEN_FAIL: core::sync::atomic::AtomicBool = core::sync::atomic::AtomicBool::new(false);

unsafe extern "system" fn fake_file_open(
    _this: *mut c_void,
    out: *mut c_void,
    path: *const u8,
    size_hint: i64,
    mode: u32,
) -> *mut c_void {
    let s = if path.is_null() {
        "<null>".to_string()
    } else {
        let mut n = 0usize;
        while *path.add(n) != 0 && n < 4096 {
            n += 1;
        }
        String::from_utf8_lossy(core::slice::from_raw_parts(path, n)).into_owned()
    };
    FAKE_FILE_OPEN_LOG.lock().unwrap_or_else(|e| e.into_inner()).push((s, size_hint, mode));
    if !out.is_null() {
        let slot = out as *mut *mut c_void;
        *slot = if FAKE_FILE_OPEN_FAIL.load(Ordering::SeqCst) {
            core::ptr::null_mut()
        } else {
            0xBEEFusize as *mut c_void
        };
    }
    out
}

#[test]
fn t_file_open_hook_redirects_only_base_meta_pathc_and_gates_dds_until_served() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    FAKE_FILE_OPEN_LOG.lock().unwrap_or_else(|e| e.into_inner()).clear();
    FAKE_FILE_OPEN_FAIL.store(false, Ordering::SeqCst);
    hooks::ORIG_FILE_OPEN.store(fake_file_open as *const () as usize, Ordering::SeqCst);
    hooks::ORIG_OPEN.store(0, Ordering::SeqCst);
    hooks::ORIG_EXISTS.store(0, Ordering::SeqCst);
    hooks::ORIG_SIZE.store(0, Ordering::SeqCst);
    hooks::SERVE.store(true, Ordering::SeqCst);
    hooks::install_pathc_redirect(None);

    let dir = temp_dir("dds_gate");
    let dds_file = dir.join("hero.dds");
    let xml_file = dir.join("cfg.xml");
    std::fs::write(&dds_file, b"DDS_BYTES_HERE__").unwrap();
    std::fs::write(&xml_file, b"<ok/>").unwrap();
    hooks::install_table(hooks::Table::new(vec![
        hooks::Entry::new("ui/hero.dds", loose::extended_path(&dds_file), 16, Pin::none()),
        hooks::Entry::new("ui/cfg.xml", loose::extended_path(&xml_file), 5, Pin::none()),
    ]));

    let this = 0x7000usize as *mut c_void;
    let mut out_wrapper: *mut c_void = core::ptr::null_mut();
    let out = (&mut out_wrapper as *mut *mut c_void) as *mut c_void;

    // Install staged pathc redirect (game root contains a folder named "DLC" to verify root-relative check!).
    let staged = b"\\\\?\\D:\\Games\\DLC\\CD\\bin64\\cdumm\\0.pathc\0".to_vec();
    let root_norm = crate::path::normalize_game_root(Path::new(r"D:\Games\DLC\CD"));
    hooks::install_pathc_redirect(Some(hooks::PathcRedirect::new(
        staged,
        r"\\?\D:\Games\DLC\CD\bin64\cdumm\0.pathc".into(),
        7_583_989,
        Some(root_norm),
        Pin::none(),
    )));
    assert!(!hooks::PATHC_SERVED.load(Ordering::SeqCst));

    // BEFORE 0.pathc redirect fires: non-.dds (cfg.xml) is served, but .dds (hero.dds) is GATED OFF
    // on exists, getFileSize, AND open!
    let fp_dds = fake_path("ui/hero.dds", true);
    let fp_xml = fake_path("ui/cfg.xml", true);
    let path_dds: *const PaPath = &*fp_dds.path;
    let path_xml: *const PaPath = &*fp_xml.path;
    unsafe {
        assert!(hooks::hook_exists(this, path_xml));
        assert!(!hooks::hook_exists(this, path_dds), "exists must forward .dds before 0.pathc is served");
        let mut sz = 999u64;
        assert!(!hooks::hook_size(this, path_dds, &mut sz), "getFileSize must forward .dds before 0.pathc is served");
        let mut hd: *mut Handler = core::ptr::null_mut();
        let mut st = 0u8;
        hooks::hook_open(this, &mut hd, path_dds, 0, &mut st);
        assert!(hd.is_null(), "open must forward .dds before 0.pathc is served");
    }

    // If redirected FileLoaderWindows::open FAILS (*out == null), PATHC_SERVED stays false
    // AND hook_file_open falls back to calling the original with the vanilla path/size_hint!
    FAKE_FILE_OPEN_FAIL.store(true, Ordering::SeqCst);
    unsafe {
        hooks::hook_file_open(this, out, c"D:\\Games\\DLC\\CD\\meta\\0.pathc".as_ptr() as *const u8, 1234, 7);
    }
    assert!(!hooks::PATHC_SERVED.load(Ordering::SeqCst));
    unsafe {
        assert!(!hooks::hook_exists(this, path_dds));
    }

    // Now let FileLoaderWindows::open SUCCEED (*out != null) -> PATHC_SERVED flips true!
    FAKE_FILE_OPEN_FAIL.store(false, Ordering::SeqCst);
    let c_before = hooks::COUNTERS.pathc_redirected.load(Ordering::SeqCst);
    let o_before = hooks::COUNTERS.pathc_observed.load(Ordering::SeqCst);
    unsafe {
        // Base meta/0.pathc under D:\Games\DLC\CD -> redirected, size_hint forced to -1, mode preserved.
        hooks::hook_file_open(this, out, c"D:\\Games\\DLC\\CD\\meta\\0.pathc".as_ptr() as *const u8, 1234, 7);
        // DLC meta/0.pathc -> untouched.
        hooks::hook_file_open(this, out, c"D:\\Games\\DLC\\CD\\dlc\\dlc_01\\meta\\0.pathc".as_ptr() as *const u8, 5678, 3);
        // Ordinary .paz -> untouched.
        hooks::hook_file_open(this, out, c"D:\\Games\\DLC\\CD\\0000\\0.paz".as_ptr() as *const u8, -1, 1);
        // Null path -> untouched, no panic.
        hooks::hook_file_open(this, out, core::ptr::null(), -1, 0);
    }
    assert_eq!(hooks::COUNTERS.pathc_redirected.load(Ordering::SeqCst), c_before + 1);
    assert!(hooks::PATHC_SERVED.load(Ordering::SeqCst));

    // AFTER 0.pathc redirect succeeded: .dds is now served on exists, getFileSize, AND open!
    unsafe {
        assert!(hooks::hook_exists(this, path_dds));
        let mut sz = 0u64;
        assert!(hooks::hook_size(this, path_dds, &mut sz));
        assert_eq!(sz, 16);
        let mut hd: *mut Handler = core::ptr::null_mut();
        let mut st = 0u8;
        hooks::hook_open(this, &mut hd, path_dds, 0, &mut st);
        assert!(!hd.is_null(), "open must serve .dds once 0.pathc was served");
        // Release our plain handler cleanly.
        let vtbl = *(hd as *const *const usize);
        let dtor: unsafe extern "system" fn(*mut Handler, usize) = core::mem::transmute(*vtbl);
        dtor(hd, 1);
    }

    // Observe mode: logs and forwards original path untouched.
    hooks::SERVE.store(false, Ordering::SeqCst);
    unsafe {
        // A relative form is never matched on Windows (only the absolute <root>/meta/0.pathc).
        hooks::hook_file_open(this, out, c"../meta/0.pathc".as_ptr() as *const u8, 41, 0);
        hooks::hook_file_open(this, out, c"D:\\Games\\DLC\\CD\\bin64\\..\\meta\\0.pathc".as_ptr() as *const u8, 42, 0);
    }
    assert_eq!(hooks::COUNTERS.pathc_observed.load(Ordering::SeqCst), o_before + 1);

    let calls = FAKE_FILE_OPEN_LOG.lock().unwrap_or_else(|e| e.into_inner()).clone();
    assert_eq!(calls.len(), 8);
    assert_eq!(calls[0], (r"\\?\D:\Games\DLC\CD\bin64\cdumm\0.pathc".into(), -1, 7));
    assert_eq!(calls[1], (r"D:\Games\DLC\CD\meta\0.pathc".into(), 1234, 7));
    assert_eq!(calls[2], (r"\\?\D:\Games\DLC\CD\bin64\cdumm\0.pathc".into(), -1, 7));
    assert_eq!(calls[3], (r"D:\Games\DLC\CD\dlc\dlc_01\meta\0.pathc".into(), 5678, 3));
    assert_eq!(calls[4], (r"D:\Games\DLC\CD\0000\0.paz".into(), -1, 1));
    assert_eq!(calls[5], ("<null>".into(), -1, 0));
    assert_eq!(calls[6], ("../meta/0.pathc".into(), 41, 0));
    assert_eq!(calls[7], (r"D:\Games\DLC\CD\bin64\..\meta\0.pathc".into(), 42, 0));

    // Also verify lookup_form strips at embedded NUL on both fast and slow paths.
    let mut kbuf = [0u8; crate::path::MAX_KEY + 1];
    assert_eq!(crate::path::lookup_form(b"/foo/bar\0trailing", &mut kbuf), Some(&b"foo/bar"[..]));
    assert_eq!(crate::path::lookup_form(b"/Foo\\Bar\0trailing", &mut kbuf), Some(&b"foo/bar"[..]));

    hooks::SERVE.store(true, Ordering::SeqCst);
    hooks::install_pathc_redirect(None);
    hooks::install_table(hooks::Table::new(vec![]));
    hooks::ORIG_FILE_OPEN.store(0, Ordering::SeqCst);
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn t_dds_open_failure_after_pathc_served_retries_once_then_warns() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let logdir = temp_dir("dds_retry_log");
    let logfile = logdir.join("runtime.log");
    crate::log::init(&logfile).unwrap();
    hooks::ORIG_OPEN.store(fake_open as *const () as usize, Ordering::SeqCst);
    FAKE_OPEN_HANDLER.store(0, Ordering::SeqCst);
    hooks::SERVE.store(true, Ordering::SeqCst);
    hooks::install_pathc_redirect(None);

    let dir = temp_dir("dds_retry");
    let dds_file = dir.join("hero.dds");
    let xml_file = dir.join("cfg.xml");
    std::fs::write(&dds_file, b"DDS_BYTES_HERE__").unwrap();
    std::fs::write(&xml_file, b"<ok/>").unwrap();
    hooks::install_table(hooks::Table::new(vec![
        hooks::Entry::new("ui/hero.dds", loose::extended_path(&dds_file), 16, Pin::none()),
        hooks::Entry::new("ui/cfg.xml", loose::extended_path(&xml_file), 5, Pin::none()),
    ]));
    hooks::PATHC_SERVED.store(true, Ordering::SeqCst);

    let this = 0x7100usize as *mut c_void;
    let fp_dds = fake_path("ui/hero.dds", true);
    let fp_xml = fake_path("ui/cfg.xml", true);
    let release = |hd: *mut Handler| unsafe {
        let vtbl = *(hd as *const *const usize);
        let dtor: unsafe extern "system" fn(*mut Handler, usize) = core::mem::transmute(*vtbl);
        dtor(hd, 1);
    };
    unsafe {
        // One failure after the staged 0.pathc was served: the retry serves the texture.
        hooks::TEST_FAIL_NEXT_OPENS.store(1, Ordering::SeqCst);
        let mut hd: *mut Handler = core::ptr::null_mut();
        let mut st = 0u8;
        hooks::hook_open(this, &mut hd, &*fp_dds.path, 0, &mut st);
        assert!(!hd.is_null(), "the retry must serve the texture");
        release(hd);
        assert!(hooks::hook_exists(this, &*fp_dds.path), "a retried texture stays served");

        // Two failures: forwarded to the game, marked broken, with the distinct warning.
        hooks::TEST_FAIL_NEXT_OPENS.store(2, Ordering::SeqCst);
        let mut hd: *mut Handler = core::ptr::null_mut();
        hooks::hook_open(this, &mut hd, &*fp_dds.path, 0, &mut st);
        assert!(hd.is_null(), "a texture that fails twice goes to the game");
        assert_eq!(hooks::TEST_FAIL_NEXT_OPENS.load(Ordering::SeqCst), 0);
        assert!(!hooks::hook_exists(this, &*fp_dds.path), "and stays broken");

        // A non-texture entry gets no retry: one failure marks it broken.
        hooks::TEST_FAIL_NEXT_OPENS.store(2, Ordering::SeqCst);
        let mut hd: *mut Handler = core::ptr::null_mut();
        hooks::hook_open(this, &mut hd, &*fp_xml.path, 0, &mut st);
        assert!(hd.is_null());
        assert_eq!(hooks::TEST_FAIL_NEXT_OPENS.load(Ordering::SeqCst), 1);
    }
    hooks::TEST_FAIL_NEXT_OPENS.store(0, Ordering::SeqCst);
    hooks::PATHC_SERVED.store(false, Ordering::SeqCst);
    hooks::ORIG_OPEN.store(0, Ordering::SeqCst);
    teardown(&dir);
    crate::log::close();
    let log = std::fs::read_to_string(&logfile).unwrap();
    let _ = std::fs::remove_dir_all(&logdir);
    assert!(
        log.contains("WARNING: texture ui/hero.dds: injected test failure after the staged 0.pathc was served; the retry opened it"),
        "missing retry log:\n{log}"
    );
    assert!(
        log.contains("WARNING: texture ui/hero.dds can't be served after the staged 0.pathc was loaded (injected test failure; retry: injected test failure)"),
        "missing broken-texture warning:\n{log}"
    );
    assert!(!log.contains("WARNING: texture ui/cfg.xml"), "{log}");
    assert!(log.contains("open ui/cfg.xml: injected test failure; from now on"), "{log}");
}

#[test]
fn t_dds_drop_policy_refuses_pathc_and_strips_remaining_dds_when_any_dds_drops() {
    let make_checked = |gp: &str| crate::init::Checked {
        line_no: 1,
        game_path: gp.into(),
        wpath: vec![0],
        size: 16,
        sha256: None,
        pin: Pin::none(),
    };

    // 0 .dds dropped -> keep all entries and keep pathc redirect.
    let entries = vec![make_checked("ui/a.dds"), make_checked("ui/cfg.xml")];
    let (kept, allow_pathc, stripped) = crate::init::apply_dds_drop_policy(entries, 0, true);
    assert!(allow_pathc);
    assert_eq!(stripped, 0);
    assert_eq!(kept.len(), 2);

    // 1 .dds dropped -> refuse pathc redirect AND strip all remaining .dds, keeping non-.dds!
    let entries = vec![make_checked("ui/a.dds"), make_checked("ui/b.dds"), make_checked("ui/cfg.xml")];
    let (kept, allow_pathc, stripped) = crate::init::apply_dds_drop_policy(entries, 1, true);
    assert!(!allow_pathc);
    assert_eq!(stripped, 2);
    assert_eq!(kept.len(), 1);
    assert_eq!(kept[0].game_path, "ui/cfg.xml");
}

#[test]
fn t_patch_five_slots_and_rollback_on_file_loader_mismatch() {
    let Some((mem, hdr)) = copy_image() else { return };
    let img = Image::new(mem, hdr.image_base, hdr.clone(), None);
    let loc = locate::locate(&img).expect("locate");
    let fl = locate::locate_file_loader(&img).expect("locate_file_loader");

    // Copy both vtables into one read-only page: [0..15] = Package, [16..22] = FileLoaderWindows.
    let page = unsafe { VirtualAlloc(core::ptr::null_mut(), 4096, MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE) };
    assert!(!page.is_null());
    let qwords = page as *mut usize;
    unsafe {
        for (i, &e) in loc.package.entries.iter().enumerate() {
            *qwords.add(i) = e as usize;
        }
        for (i, &e) in fl.class.entries.iter().enumerate() {
            *qwords.add(16 + i) = e as usize;
        }
        let mut old = 0u32;
        assert_ne!(VirtualProtect(page, 4096, PAGE_READONLY, &mut old), 0);
    }

    let make_sites = || {
        let mut s: Vec<crate::patch::Site> = [
            ("open", loc.slots.open, hooks::hook_open as *const () as usize),
            ("exists", loc.slots.exists, hooks::hook_exists as *const () as usize),
            ("getFileSize", loc.slots.size, hooks::hook_size as *const () as usize),
            ("loadAsync", loc.slots.load_async, hooks::hook_load_async as *const () as usize),
        ]
        .into_iter()
        .map(|(name, slot, hook)| crate::patch::Site {
            name,
            slot,
            addr: page as usize + slot * 8,
            original: loc.package.entries[slot] as usize,
            hook,
        })
        .collect();
        s.push(crate::patch::Site {
            name: "FileLoaderWindows::open",
            slot: fl.open_slot,
            addr: page as usize + (16 + fl.open_slot) * 8,
            original: fl.class.entries[fl.open_slot] as usize,
            hook: hooks::hook_file_open as *const () as usize,
        });
        s
    };

    // A mismatched 5th slot (FileLoaderWindows::open) rolls back all 4 Package slots.
    let mut bad_sites = make_sites();
    bad_sites[4].original ^= 1;
    let err = unsafe { crate::patch::apply(&bad_sites) }.unwrap_err();
    assert!(err.left_patched.is_empty(), "{err}");
    assert!(err.msg.contains("rolled back 4 of 4"), "{err}");
    for s in &bad_sites[..4] {
        assert_eq!(unsafe { crate::patch::read_slot(s.addr) }, s.original);
    }

    // All 5 slots match -> all 5 patched and page protection is back to PAGE_READONLY.
    let sites = make_sites();
    unsafe { crate::patch::apply(&sites) }.expect("5-slot patch");
    for s in &sites {
        assert_eq!(unsafe { crate::patch::read_slot(s.addr) }, s.hook);
    }
    let mut mbi: MEMORY_BASIC_INFORMATION = unsafe { core::mem::zeroed() };
    unsafe { VirtualQuery(page, &mut mbi, core::mem::size_of::<MEMORY_BASIC_INFORMATION>()) };
    assert_eq!(mbi.Protect & 0xff, PAGE_READONLY);

    unsafe { VirtualFree(page, 0, MEM_RELEASE) };
}

#[test]
fn t_validate_pathc_bytes_accepts_real_206_pathc_files() {
    for rel in [r"meta\0.pathc", r"dlc\dlc_01\meta\0.pathc"] {
        let p = Path::new(COPY_ROOT).join(rel);
        if !p.is_file() {
            eprintln!("SKIP: {} not present", p.display());
            return;
        }
        let raw = std::fs::read(&p).unwrap();
        crate::init::validate_pathc_bytes(&raw).unwrap_or_else(|e| panic!("{rel}: {e}"));
    }
}

// ---- (u) game 2.06.1 build gate, locators, and 0.pathc ----------------------------------------

const COPY_ROOT_2061: &str = r"D:\Projects\cd-game-copies\2.06.1";
const PAVER_2061: &str = "0200060001000100000006000000646c635f30310c000000753fe979";

#[test]
fn u_known_build_and_locators_match_2061_copy() {
    let exe = Path::new(COPY_ROOT_2061).join("bin64").join("CrimsonDesert.exe");
    if !exe.is_file() {
        eprintln!("SKIP: {} not present", exe.display());
        return;
    }
    let raw = std::fs::read(&exe).unwrap();
    let hdr = pe::parse_headers(&raw[..0x1000]).unwrap();
    let id = crate::init::read_build_id(&exe, &hdr, &Path::new(COPY_ROOT_2061).join("meta").join("0.paver")).unwrap();
    let k = gate::known_build(&id).expect("2.06.1 copy is a known build");
    assert_eq!(k.name, "2.06.1");
    assert_eq!(sha256::hex(&id.paver), PAVER_2061);

    // Build gate accepts a matching 2.06.1 manifest and refuses a 2.06 manifest on 2.06.1.
    let m_2061 = manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=333369752\tpe_timestamp=0x6B0D18E9\tsize_of_image=0x142F3000\tpaver={PAVER_2061}\n"
    ))
    .unwrap();
    assert_eq!(gate::check(&m_2061.header, &id).unwrap().name, "2.06.1");
    let m_206 = manifest::parse(&format!("{}\n", header_206())).unwrap();
    assert!(gate::check(&m_206.header, &id).is_err());

    // RVA-laid-out Package + FileLoaderWindows locators match KNOWN_BUILDS["2.06.1"].
    let (mem, hdr) = pe::load_file_as_image(&exe).unwrap();
    let img = Image::new(&mem, hdr.image_base, hdr.clone(), None);
    let loc = locate::locate(&img).expect("2.06.1 Package locator");
    assert_eq!(loc.package.vtable_rva, k.package_vtable_rva);
    assert_eq!(loc.package.entries.len(), k.slot_count);
    assert_eq!(loc.slots, k.slots);
    let fl = locate::locate_file_loader(&img).expect("2.06.1 FileLoaderWindows locator");
    assert_eq!(fl.class.vtable_rva, k.file_loader_vtable_rva);
    assert_eq!(fl.class.entries.len(), k.file_loader_slot_count);
    assert_eq!(fl.open_slot, k.file_loader_open_slot);

    // OS-loader mapped (LOAD_LIBRARY_AS_IMAGE_RESOURCE) locators match too.
    const LOAD_LIBRARY_AS_IMAGE_RESOURCE: u32 = 0x20;
    #[link(name = "kernel32")]
    extern "system" {
        fn LoadLibraryExW(lp: *const u16, hfile: HANDLE, flags: u32) -> HMODULE;
        fn FreeLibrary(h: HMODULE) -> i32;
    }
    let wide = loose::extended_path(&exe);
    let hmod = unsafe { LoadLibraryExW(wide.as_ptr(), core::ptr::null_mut(), LOAD_LIBRARY_AS_IMAGE_RESOURCE) };
    assert!(!hmod.is_null(), "LoadLibraryExW failed: {}", unsafe { GetLastError() });
    let base = (hmod as usize & !3usize) as *const u8;
    let (mloc, mfl) = unsafe {
        let mapped_hdr = crate::init::running_headers(base).expect("running_headers");
        let ranges = pe::readable_ranges_in_memory(base, mapped_hdr.size_of_image);
        let slice = core::slice::from_raw_parts(base, mapped_hdr.size_of_image as usize);
        let mapped_img = Image::new(slice, mapped_hdr.image_base, mapped_hdr, Some(ranges));
        (
            locate::locate(&mapped_img).expect("2.06.1 mapped Package locator"),
            locate::locate_file_loader(&mapped_img).expect("2.06.1 mapped FileLoaderWindows locator"),
        )
    };
    unsafe { FreeLibrary(hmod) };
    assert_eq!(mloc.package.vtable_rva, k.package_vtable_rva);
    assert_eq!(mloc.slots, k.slots);
    assert_eq!(mfl.class.vtable_rva, k.file_loader_vtable_rva);
    assert_eq!(mfl.open_slot, k.file_loader_open_slot);

    // Both 2.06.1 0.pathc files pass full structural validation.
    for rel in [r"meta\0.pathc", r"dlc\dlc_01\meta\0.pathc"] {
        let p = Path::new(COPY_ROOT_2061).join(rel);
        let raw_pc = std::fs::read(&p).unwrap();
        crate::init::validate_pathc_bytes(&raw_pc).unwrap_or_else(|e| panic!("2.06.1 {rel}: {e}"));
    }
}

#[test]
fn u_ignored_helper_exe_and_observe_logs_non_null_after_null() {
    assert!(crate::init::is_ignored_helper_exe(Path::new(r"E:\Game\bin64\crashpad_handler.exe")));
    assert!(crate::init::is_ignored_helper_exe(Path::new(r"E:\Game\bin64\CRASHPAD_HANDLER.EXE")));
    assert!(!crate::init::is_ignored_helper_exe(Path::new(r"E:\Game\bin64\CrimsonDesert.exe")));
    assert!(!crate::init::is_ignored_helper_exe(Path::new(r"C:\tmp\bin64\smoke_host.exe")));

    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let logdir = temp_dir("obs_two_workers");
    let logfile = logdir.join("runtime.log");
    crate::log::init(&logfile).unwrap();

    let (dir, _f) = setup_hooks(&[7u8; 4000]);
    hooks::SERVE.store(false, Ordering::SeqCst);
    static FAKE_PAZ_VTBL2: [usize; 2] = [0, 0];
    let paz_vptr = FAKE_PAZ_VTBL2.as_ptr() as usize;
    let dlc_worker = 0x5100usize as *mut c_void;
    let base_worker = 0x5200usize as *mut c_void;
    let mut game = plain_handler(INVALID_HANDLE_VALUE, 4000, base_worker, core::ptr::null_mut());
    game.vtbl = paz_vptr as *const HandlerVtbl;
    game.stored_size = 1500;
    game.flags = 0x01;
    hooks::PAZ_VPTR.store(paz_vptr, Ordering::SeqCst);
    let p = fake_path(KEY, true);

    unsafe {
        // Call 1 (DLC worker): returns null handler.
        FAKE_OPEN_HANDLER.store(0, Ordering::SeqCst);
        let mut out1: *mut Handler = core::ptr::null_mut();
        let mut st = 0u8;
        hooks::hook_open(dlc_worker, &mut out1, &*p.path, 0, &mut st);
        assert!(out1.is_null());

        // Call 2 (Base worker): returns the real handler — must STILL be logged!
        FAKE_OPEN_HANDLER.store(&mut game as *mut Handler as usize, Ordering::SeqCst);
        let mut out2: *mut Handler = core::ptr::null_mut();
        hooks::hook_open(base_worker, &mut out2, &*p.path, 0, &mut st);
        assert_eq!(out2, &mut game as *mut Handler);
    }
    FAKE_OPEN_HANDLER.store(0, Ordering::SeqCst);
    hooks::PAZ_VPTR.store(0, Ordering::SeqCst);
    hooks::SERVE.store(true, Ordering::SeqCst);
    teardown(&dir);

    crate::log::close();
    let log = std::fs::read_to_string(&logfile).unwrap();
    let _ = std::fs::remove_dir_all(&logdir);
    assert!(log.contains("null handler) [this=0x5100]"), "missing null-worker log:\n{log}");
    assert!(
        log.contains("decoded 4000 bytes, flags 0x01; manifest file 4000 bytes (same size) [this=0x5200]"),
        "missing base-worker handler log:\n{log}"
    );
}

// ---- (v) macOS 2.06.1 ARM64 Mach-O locator, build gate, manifest, and 0.pathc -----------------

const COPY_ROOT_MACOS_2061: &str = r"D:\Projects\cd-game-copies\2.06.1-macos";
const MACOS_2061_UUID_HEX: &str = "3c7e95b5f3763810a9037641da5502c0";

#[test]
fn v_macos_manifest_header_and_pathc_root_matching() {
    // Valid macOS manifest header parses cleanly with macho_uuid set and pe_timestamp/size_of_image = 0.
    let m = manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=164892656\tmacho_uuid={MACOS_2061_UUID_HEX}\tpaver={PAVER_2061}\n\
         gamedata/vehicleinfo.staticinfobody\tgamedata/vehicleinfo.staticinfobody\t7366\t-\n"
    ))
    .unwrap();
    assert_eq!(m.header.exe_size, 164_892_656);
    assert_eq!(m.header.pe_timestamp, 0);
    assert_eq!(m.header.size_of_image, 0);
    assert_eq!(sha256::hex(&m.header.macho_uuid.unwrap()), MACOS_2061_UUID_HEX);
    assert_eq!(m.lines.len(), 1);

    // Mixing macho_uuid with pe_timestamp or size_of_image is refused.
    assert!(manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=164892656\tpe_timestamp=0x1\tmacho_uuid={MACOS_2061_UUID_HEX}\tpaver={PAVER_2061}\n"
    ))
    .is_err());
    // Wrong-length macho_uuid is refused.
    assert!(manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=164892656\tmacho_uuid=3c7e95\tpaver={PAVER_2061}\n"
    ))
    .is_err());

    // macOS packages/ pathc matching (macOS rules, testable on any host): the absolute base
    // meta/0.pathc under the packages root, uncanonicalized forms from inside the .app bundle,
    // and relative paths resolved against the game's working directory. DLC, staged
    // cdumm/0.pathc and '..' that climbs above the start of the path never match.
    let mac = |p: &[u8], root: &[u8], cwd: Option<&[u8]>| crate::path::is_base_meta_pathc_os(p, Some(root), cwd, true);
    let root = crate::path::normalize_game_root(Path::new("/Users/test/Crimson Desert/packages"));
    let cwd = crate::path::normalize_game_root(Path::new(
        "/Users/test/Crimson Desert/CrimsonDesert_Steam.app/Contents/MacOS",
    ));
    assert!(mac(b"/Users/test/Crimson Desert/packages/meta/0.pathc", &root, None));
    assert!(mac(
        b"/Users/test/Crimson Desert/CrimsonDesert_Steam.app/Contents/MacOS/../../../packages/meta/0.pathc",
        &root,
        None,
    ));
    let bundle_root = crate::path::normalize_game_root(Path::new(
        "/Users/test/Crimson Desert/CrimsonDesert_Steam.app/packages",
    ));
    assert!(mac(
        b"/Users/test/Crimson Desert/CrimsonDesert_Steam.app/Contents/MacOS/../../packages/meta/0.pathc",
        &bundle_root,
        None,
    ));
    // Relative, resolved against the working directory.
    assert!(mac(b"../../../packages/meta/0.pathc", &root, Some(&cwd)));
    assert!(mac(b"../../packages/meta/0.pathc", &bundle_root, Some(&cwd)));
    assert!(!mac(b"../../packages/meta/0.pathc", &root, Some(&cwd)));
    assert!(!mac(b"../../../packages/dlc/dlc_01/meta/0.pathc", &root, Some(&cwd)));
    assert!(!mac(b"../../../packages/cdumm/0.pathc", &root, Some(&cwd)));
    assert!(!mac(b"../../../../../../../../packages/meta/0.pathc", &root, Some(&cwd)));
    // Relative without a working directory: the exact short forms only, no climbing.
    assert!(mac(b"packages/meta/0.pathc", &root, None));
    assert!(mac(b"meta/0.pathc", &root, None));
    assert!(!mac(b"../../../packages/meta/0.pathc", &root, None));
    assert!(!mac(b"../meta/0.pathc", &root, None));
    assert!(!mac(b"../dlc/dlc_01/meta/0.pathc", &root, None));
    // Root-less absolute forms are the filesystem root, not the game.
    assert!(!mac(b"/meta/0.pathc", &root, None));
    assert!(!mac(b"/packages/meta/0.pathc", &root, None));
    assert!(!mac(b"/Users/test/Crimson Desert/packages/dlc/dlc_01/meta/0.pathc", &root, None));
    assert!(!mac(
        b"/Users/test/Crimson Desert/CrimsonDesert_Steam.app/Contents/MacOS/../../../packages/dlc/dlc_01/meta/0.pathc",
        &root,
        None,
    ));
    assert!(!mac(b"/Users/test/Crimson Desert/packages/cdumm/0.pathc", &root, None));
    assert!(!mac(b"/../Users/test/Crimson Desert/packages/meta/0.pathc", &root, None));
}

#[test]
fn t_macos_relative_pathc_uses_the_cwd_at_the_time_of_the_open() {
    use crate::path::{is_base_meta_pathc_at_call_os, is_relative_pathc, normalize_game_root, normalize_root_into};
    use std::cell::Cell;

    // The plugin starts before the game's main(): a GUI launch starts in "/", and main() may
    // chdir into Contents/MacOS before the game opens "../../../packages/meta/0.pathc".
    let root = normalize_game_root(Path::new("/Users/test/Crimson Desert/packages"));
    let macos_dir = b"/Users/test/Crimson Desert/CrimsonDesert_Steam.app/Contents/MacOS";
    let macos_norm = normalize_game_root(Path::new(std::str::from_utf8(macos_dir).unwrap()));
    let init_root_dir: &[u8] = &normalize_game_root(Path::new("/")); // "/" normalises to ""
    assert!(init_root_dir.is_empty());
    let cwd_is = |dir: &'static [u8]| {
        move |buf: &mut [u8; 4096]| {
            buf[..dir.len()].copy_from_slice(dir);
            Some(dir.len())
        }
    };
    let rel = b"../../../packages/meta/0.pathc";
    let at = |raw: &[u8], init: Option<&[u8]>, live: &dyn Fn(&mut [u8; 4096]) -> Option<usize>| {
        is_base_meta_pathc_at_call_os(raw, Some(root.as_slice()), init, |b| live(b), true)
    };

    // Init cwd "/", cwd at the open Contents/MacOS: matches (it didn't with the init cwd alone).
    assert!(at(rel, Some(init_root_dir), &cwd_is(macos_dir)));
    assert!(!crate::path::is_base_meta_pathc_os(rel, Some(&root), Some(init_root_dir), true));
    // The cwd at the open decides, even when the init one would have matched.
    assert!(!at(rel, Some(macos_norm.as_slice()), &cwd_is(b"/")));
    assert!(!at(rel, Some(macos_norm.as_slice()), &cwd_is(b"/Users/test")));
    // getcwd failing: the init cwd is the fallback.
    assert!(at(rel, Some(macos_norm.as_slice()), &|_| None));
    assert!(!at(rel, Some(init_root_dir), &|_| None));
    // Neither known: the exact short forms only.
    assert!(at(b"packages/meta/0.pathc", None, &|_| None));
    assert!(!at(rel, None, &|_| None));
    // A working directory longer than the buffer is refused, never replaced by the init one.
    assert!(!at(rel, Some(macos_norm.as_slice()), &|_| Some(5000)));
    // In "/", "meta/0.pathc" is /meta/0.pathc, not the game's.
    assert!(!at(b"meta/0.pathc", None, &cwd_is(b"/")));
    // DLC and staged forms stay refused with the live cwd.
    assert!(!at(b"../../../packages/dlc/dlc_01/meta/0.pathc", None, &cwd_is(macos_dir)));
    assert!(!at(b"../../../packages/cdumm/0.pathc", None, &cwd_is(macos_dir)));
    // Mixed case and a trailing slash in the live cwd normalise like the game root.
    assert!(at(rel, None, &cwd_is(b"/USERS/test//Crimson Desert/CrimsonDesert_Steam.app/Contents/MacOS/")));

    // getcwd is called only for a relative 0.pathc path, and never on Windows.
    let calls = Cell::new(0u32);
    let counting = |buf: &mut [u8; 4096]| {
        calls.set(calls.get() + 1);
        buf[..macos_dir.len()].copy_from_slice(macos_dir);
        Some(macos_dir.len())
    };
    assert!(is_base_meta_pathc_at_call_os(
        b"/Users/test/Crimson Desert/packages/meta/0.pathc", Some(root.as_slice()), None, counting, true
    ));
    assert!(!is_base_meta_pathc_at_call_os(b"character/a.dds", Some(root.as_slice()), None, counting, true));
    assert!(!is_base_meta_pathc_at_call_os(rel, Some(root.as_slice()), None, counting, false));
    assert_eq!(calls.get(), 0);
    assert!(is_base_meta_pathc_at_call_os(rel, Some(root.as_slice()), None, counting, true));
    assert_eq!(calls.get(), 1);

    // The helpers.
    for (p, want) in [
        (&b"meta/0.pathc"[..], true),
        (b"0.PATHC", true),
        (b"..\\..\\packages\\meta\\0.pathc", true),
        (b"/abs/meta/0.pathc", false),
        (b"\\abs\\meta\\0.pathc", false),
        (b"c:/x/meta/0.pathc", false),
        (b"meta/10.pathc", false),
        (b"meta/0.pathc.bak", false),
        (b"", false),
    ] {
        assert_eq!(is_relative_pathc(p), want, "{}", String::from_utf8_lossy(p));
    }
    for s in ["/", "/Users/Test/Crimson Desert/", "/a//B/", "\\\\?\\D:\\Games\\X", "rel/Dir"] {
        let mut out = [0u8; 4096];
        let n = normalize_root_into(s.as_bytes(), &mut out).unwrap();
        assert_eq!(&out[..n], &normalize_game_root(Path::new(s))[..], "{s}");
    }
    assert!(normalize_root_into(&[b'a'; 5000], &mut [0u8; 4096]).is_none());
}

#[test]
fn v_macos_2061_macho_locator_and_build_gate_match_real_binary() {
    use crate::macho;

    let bin = Path::new(COPY_ROOT_MACOS_2061)
        .join("Contents")
        .join("MacOS")
        .join("CrimsonDesert_Steam");
    if !bin.is_file() {
        eprintln!("SKIP: {} not present", bin.display());
        return;
    }
    let raw = std::fs::read(&bin).unwrap();
    let img = macho::MachoImage::from_file_bytes(&raw).expect("parse macOS Mach-O");
    let paver = std::fs::read(
        Path::new(COPY_ROOT_MACOS_2061).join("packages").join("meta").join("0.paver"),
    )
    .unwrap();
    let running = macho::MacBuildId {
        exe_size: raw.len() as u64,
        uuid: img.hdr.uuid,
        paver,
    };
    let k = macho::known_macos_build(&running).expect("2.06.1-macos is a known build");
    assert_eq!(k.name, "2.06.1-macos");
    assert_eq!(sha256::hex(&running.uuid), MACOS_2061_UUID_HEX);

    // Matching macOS manifest passes build gate; Windows manifest fails build gate.
    let m_mac = manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=164892656\tmacho_uuid={MACOS_2061_UUID_HEX}\tpaver={PAVER_2061}\n"
    ))
    .unwrap();
    assert_eq!(macho::check_macos_build(&m_mac.header, &running).unwrap().name, "2.06.1-macos");
    let m_win = manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=333369752\tpe_timestamp=0x6B0D18E9\tsize_of_image=0x142F3000\tpaver={PAVER_2061}\n"
    ))
    .unwrap();
    assert!(macho::check_macos_build(&m_win.header, &running).is_err());

    // Live RTTI + ARM64 behavioural slot locator matches KNOWN_MACOS_BUILDS["2.06.1-macos"].
    let loc = macho::locate_macos(&img).expect("macOS Package locator");
    macho::cross_check_macos(&loc, k).expect("macOS Package cross-check");
    assert!(loc.handler_paz.is_some(), "ResourceHandler_Paz _ZTI must resolve");

    let fl = macho::locate_file_loader_macos(&img).expect("macOS FileLoaderApple locator");
    macho::cross_check_file_loader_macos(&fl, k).expect("macOS FileLoaderApple cross-check");

    // macOS 0.pathc passes full structural validation.
    let pathc_raw = std::fs::read(
        Path::new(COPY_ROOT_MACOS_2061).join("packages").join("meta").join("0.pathc"),
    )
    .unwrap();
    crate::pathc::validate_pathc_bytes(&pathc_raw).expect("macOS 2.06.1 0.pathc valid");
}

const COPY_ROOT_MACOS_207: &str = r"D:\Projects\cd-game-copies\2.07-macos";
const MACOS_207_UUID_HEX: &str = "c30c1fc97534384d90ebc0b08cd91f9a";

#[test]
fn v_macos_207_macho_locator_and_build_gate_match_real_binary() {
    // The 2.07 Mac binary keeps Itanium RTTI (unlike 2.07 Windows), so the same RTTI + ARM64
    // locator finds both classes; the pin records where.
    use crate::macho;

    let root = Path::new(COPY_ROOT_MACOS_207);
    let bin = root.join("Contents").join("MacOS").join("CrimsonDesert_Steam");
    if !bin.is_file() {
        eprintln!("SKIP: {} not present", bin.display());
        return;
    }
    let raw = std::fs::read(&bin).unwrap();
    let img = macho::MachoImage::from_file_bytes(&raw).expect("parse macOS Mach-O");
    let paver = std::fs::read(root.join("packages").join("meta").join("0.paver")).unwrap();
    assert_eq!(sha256::hex(&paver), PAVER_207, "Mac 2.07 0.paver is the Windows 2.07 one");
    let running = macho::MacBuildId { exe_size: raw.len() as u64, uuid: img.hdr.uuid, paver };
    let k = macho::known_macos_build(&running).expect("2.07-macos is a known build");
    assert_eq!(k.name, "2.07-macos");
    assert_eq!(sha256::hex(&running.uuid), MACOS_207_UUID_HEX);

    let m_mac = manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=165851184\tmacho_uuid={MACOS_207_UUID_HEX}\tpaver={PAVER_207}\n"
    ))
    .unwrap();
    assert_eq!(macho::check_macos_build(&m_mac.header, &running).unwrap().name, "2.07-macos");
    // A manifest written for 2.06.1-macos is refused on 2.07.
    let m_old = manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=164892656\tmacho_uuid={MACOS_2061_UUID_HEX}\tpaver={PAVER_2061}\n"
    ))
    .unwrap();
    assert!(macho::check_macos_build(&m_old.header, &running).is_err());

    let loc = macho::locate_macos(&img).expect("macOS Package locator");
    macho::cross_check_macos(&loc, k).expect("macOS Package cross-check");
    assert!(loc.handler_paz.is_some(), "ResourceHandler_Paz _ZTI must resolve");
    let fl = macho::locate_file_loader_macos(&img).expect("macOS FileLoaderApple locator");
    macho::cross_check_file_loader_macos(&fl, k).expect("macOS FileLoaderApple cross-check");

    let pathc_raw = std::fs::read(root.join("packages").join("meta").join("0.pathc")).unwrap();
    crate::pathc::validate_pathc_bytes(&pathc_raw).expect("macOS 2.07 0.pathc valid");
}

#[test]
fn t_build_identity_names_version_and_injected_commit() {
    let want = match option_env!("CDUMM_RUNTIME_GIT_COMMIT") {
        Some(c) if !c.is_empty() => c,
        _ => "unknown",
    };
    assert_eq!(crate::BUILD_COMMIT, want);
    assert_eq!(
        crate::build_identity(),
        format!("CdummRuntime {} (git {want})", env!("CARGO_PKG_VERSION"))
    );
}

#[test]
fn t_readme_manifest_examples_parse() {
    // The README's two header examples, with a real paver in place of "...", must parse.
    let readme = include_str!("../README.md");
    let mut seen = 0;
    for line in readme.lines().filter(|l| l.starts_with("cdumm-runtime-manifest\t")) {
        let header = line.replace("paver=...", &format!("paver={PAVER_2061}"));
        manifest::parse(&format!("{header}\n")).unwrap_or_else(|e| panic!("README example {line:?}: {e}"));
        seen += 1;
    }
    assert_eq!(seen, 2, "expected the Windows and the macOS example");
}

#[test]
fn v_macos_open_failure_names_the_real_reason() {
    // A Mac tester's log blamed 1,399 present files on "missing or symlink"; the real reason
    // was running out of file descriptors (EMFILE). Each errno now gets its own wording.
    use crate::loose_ident::{open_failure_reason, EACCES, ELOOP, EMFILE, ENFILE, ENOENT};
    assert_eq!(open_failure_reason(Some(ENOENT)), "missing");
    assert!(open_failure_reason(Some(ELOOP)).starts_with("a symlink"));
    assert_eq!(open_failure_reason(Some(EMFILE)), "too many open files (os error 24)");
    assert_eq!(open_failure_reason(Some(ENFILE)), "too many open files (os error 23)");
    assert_eq!(open_failure_reason(Some(EACCES)), "permission denied");
    assert_eq!(open_failure_reason(Some(5)), "os error 5");
    assert_eq!(open_failure_reason(None), "unknown error");
    for e in [ENOENT, EACCES, ENFILE, EMFILE] {
        assert!(!open_failure_reason(Some(e)).contains("symlink"), "errno {e}");
    }
}

#[test]
fn v_macos_file_ident_catches_replace_resize_and_in_place_edits() {
    // The plugin no longer holds every served file open (macOS allows 256 by default); a file
    // is served only if its identity is unchanged since verification.
    use crate::loose_ident::FileIdent;
    let v = FileIdent { dev: 1, ino: 42, size: 7366, ctime: 1_796_342_895, ctime_nsec: 123 };
    assert_eq!(v, v);
    for changed in [
        FileIdent { ino: 43, ..v },              // replaced by another file
        FileIdent { dev: 2, ..v },               // another volume
        FileIdent { size: 7365, ..v },           // truncated
        FileIdent { ctime_nsec: 124, ..v },      // edited in place (same inode and size)
        FileIdent { ctime: 1_796_342_896, ..v }, // renamed over / chmod
    ] {
        assert_ne!(changed, v);
    }
}

#[test]
fn v_macos_main_executable_is_found_by_type_not_position() {
    use crate::macho::{main_executable_index, MH_EXECUTE, MH_MAGIC_64};
    const MH_DYLIB: u32 = 0x6;
    let exe = (MH_MAGIC_64, MH_EXECUTE);
    let dylib = (MH_MAGIC_64, MH_DYLIB);
    // What dyld showed inside an inserted library's initializer on macOS 15.8 with the
    // 2.06.1 game: image 0 is the inserted dylib, the game comes after it.
    assert_eq!(main_executable_index([dylib, exe, dylib, dylib]), Some(1));
    assert_eq!(main_executable_index([exe, dylib]), Some(0));
    // No executable, two executables, or a non-64-bit header: refuse rather than guess.
    assert_eq!(main_executable_index([dylib, dylib]), None);
    assert_eq!(main_executable_index([exe, dylib, exe]), None);
    assert_eq!(main_executable_index([(0xFEED_FACE, MH_EXECUTE), dylib]), None);
    assert_eq!(main_executable_index([(0, 0), dylib]), None);
    assert_eq!(main_executable_index(std::iter::empty()), None);
}

// ---- (g) the patch doesn't wait for hashing (#519 QC G007) -------------------------------------

/// The unchecked table needs no file I/O. `verify_all` (the verifier thread's loop) checks each
/// file once: pin, size, sha256. A failure marks the entry broken; a pass leaves the file pinned.
#[test]
fn g_unverified_table_is_checked_by_verify_all() {
    let dir = temp_dir("unverified");
    let files = dir.join("files");
    std::fs::create_dir_all(&files).unwrap();
    std::fs::write(files.join("ok.bin"), b"hello").unwrap();
    std::fs::write(files.join("badsha.bin"), b"hello").unwrap();
    std::fs::write(files.join("short.bin"), b"hell").unwrap();
    let good = sha256::hex(&sha256::digest(b"hello"));
    let t = [
        header_206(),
        format!("gamedata/ok.bin\tok.bin\t5\t{good}"),
        format!("gamedata/badsha.bin\tbadsha.bin\t5\t{}", "0".repeat(64)),
        "gamedata/short.bin\tshort.bin\t5\t-".into(),
        "gamedata/missing.bin\tmissing.bin\t5\t-".into(),
    ]
    .join("\n");
    let m = manifest::parse(&t).unwrap();
    let (table, stripped) = crate::init::unverified_table(&m, &files, false);
    assert_eq!((table.len(), stripped), (4, 0));
    // Nothing checked yet, so nothing pinned: the file can still be written.
    assert!(table.entries.iter().all(|e| e.check_result().is_none()));
    std::fs::write(files.join("ok.bin"), b"hello").unwrap();

    let s = crate::init::verify_all(&table);
    assert_eq!(s, crate::init::VerifySummary { passed: 1, failed: 3, skipped: 0, hashed_bytes: 5 });
    let get = |k: &str| table.get(k.as_bytes()).unwrap();
    assert_eq!(get("gamedata/ok.bin").check_result(), Some(Ok(())));
    let why = |k: &str| get(k).check_result().unwrap().unwrap_err().to_string();
    assert!(why("gamedata/badsha.bin").contains("sha256 of"), "{}", why("gamedata/badsha.bin"));
    assert!(why("gamedata/short.bin").contains("4 bytes"), "{}", why("gamedata/short.bin"));
    assert!(why("gamedata/missing.bin").contains("missing"), "{}", why("gamedata/missing.bin"));
    assert!(get("gamedata/badsha.bin").broken.load(Ordering::SeqCst));
    assert!(!get("gamedata/ok.bin").broken.load(Ordering::SeqCst));
    // The file that passed is pinned now; the ones that failed are not.
    let e = std::fs::write(files.join("ok.bin"), b"HELLO").unwrap_err();
    assert_eq!(e.raw_os_error(), Some(32), "sharing violation");
    std::fs::write(files.join("badsha.bin"), b"hello").unwrap();
    // A second pass checks nothing again.
    assert_eq!(crate::init::verify_all(&table), s);
    for e in &table.entries {
        assert_eq!(hooks::test_checks_of(&e.wpath), 1, "{} checked more than once", e.game_path());
    }
    drop(table);
    let _ = std::fs::remove_dir_all(&dir);
}

/// Callers racing on one entry all get the one result.
#[test]
fn g_verify_runs_once_across_threads() {
    let dir = temp_dir("verify_race");
    let f = dir.join("big.bin");
    std::fs::write(&f, vec![7u8; 4 << 20]).unwrap();
    let want = sha256::digest(&vec![7u8; 4 << 20]);
    let e = std::sync::Arc::new(Entry::unverified("gamedata/big.bin", loose::extended_path(&f), 4 << 20, 1, Some(want)));
    let hs: Vec<_> = (0..8)
        .map(|_| {
            let e = e.clone();
            std::thread::spawn(move || e.verify())
        })
        .collect();
    assert!(hs.into_iter().all(|h| h.join().unwrap()));
    assert_eq!(e.check_result(), Some(Ok(())));
    assert_eq!(hooks::test_checks_of(&e.wpath), 1, "eight callers, one check");
    drop(e);
    let _ = std::fs::remove_dir_all(&dir);
}

/// A hook that meets an entry the verifier hasn't reached checks it itself: a good file is
/// served, a bad one goes to the game on exists, getFileSize and open alike.
#[test]
fn g_hooks_check_an_unverified_entry_before_serving_it() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    hooks::ORIG_OPEN.store(0, Ordering::SeqCst);
    hooks::ORIG_EXISTS.store(0, Ordering::SeqCst);
    hooks::ORIG_SIZE.store(0, Ordering::SeqCst);
    hooks::SERVE.store(true, Ordering::SeqCst);
    hooks::install_pathc_redirect(None);
    let dir = temp_dir("lazy_verify");
    // One good and one bad file per hook, so each hook's own check is the first one to run.
    let mut entries = Vec::new();
    for hook in ["exists", "size", "open"] {
        for (kind, sha) in [("good", Some(sha256::digest(b"hello"))), ("bad", Some([0u8; 32]))] {
            let f = dir.join(format!("{kind}_{hook}.bin"));
            std::fs::write(&f, b"hello").unwrap();
            entries.push(Entry::unverified(&format!("gamedata/{kind}_{hook}.bin"), loose::extended_path(&f), 5, 1, sha));
        }
    }
    let table = hooks::install_table(Table::new(entries));
    let unchecked = |k: &str| table.get(k.as_bytes()).unwrap().check_result().is_none();
    assert!(table.entries.iter().all(|e| e.check_result().is_none()));
    let this = 0x7200usize as *mut c_void;
    let fp = |k: &str| fake_path(k, true);
    let (ge, be) = (fp("gamedata/good_exists.bin"), fp("gamedata/bad_exists.bin"));
    let (gs, bs) = (fp("gamedata/good_size.bin"), fp("gamedata/bad_size.bin"));
    let (go, bo) = (fp("gamedata/good_open.bin"), fp("gamedata/bad_open.bin"));
    unsafe {
        assert!(hooks::hook_exists(this, &*ge.path));
        assert!(!hooks::hook_exists(this, &*be.path), "a file that fails its check goes to the game");
        assert!(unchecked("gamedata/good_size.bin") && unchecked("gamedata/good_open.bin"));

        let mut sz = 0u64;
        assert!(hooks::hook_size(this, &*gs.path, &mut sz));
        assert_eq!(sz, 5);
        let mut sz = 7u64;
        assert!(!hooks::hook_size(this, &*bs.path, &mut sz));
        assert_eq!(sz, u64::MAX, "the game's (fake) answer, not ours");
        assert!(unchecked("gamedata/good_open.bin") && unchecked("gamedata/bad_open.bin"));

        let mut st = 0u8;
        let mut hd: *mut Handler = core::ptr::null_mut();
        hooks::hook_open(this, &mut hd, &*bo.path, 0, &mut st);
        assert!(hd.is_null());
        hooks::hook_open(this, &mut hd, &*go.path, 0, &mut st);
        assert!(!hd.is_null(), "the good file is served");
        let vtbl = *(hd as *const *const usize);
        let dtor: unsafe extern "system" fn(*mut Handler, usize) = core::mem::transmute(*vtbl);
        dtor(hd, 1);
    }
    for e in &table.entries {
        let good = e.game_path().contains("good_");
        assert_eq!(e.check_result().map(|r| r.is_ok()), Some(good), "{}", e.game_path());
        assert_eq!(e.broken.load(Ordering::SeqCst), !good, "{}", e.game_path());
        assert_eq!(hooks::test_checks_of(&e.wpath), 1, "{}", e.game_path());
    }
    teardown(&dir);
}

fn header_206_with_pathc() -> String {
    format!("{}\tpathc=0.pathc\tpathc_sha256={}\tpathc_vanilla_sha256={}", header_206(), "a".repeat(64), "b".repeat(64))
}

/// A texture that fails its check before the game opens `0.pathc` stops the redirect, so every
/// texture stays vanilla, as the startup drop policy did when everything was hashed first.
#[test]
fn g_dds_failing_before_the_pathc_open_keeps_every_texture_vanilla() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    FAKE_FILE_OPEN_LOG.lock().unwrap_or_else(|e| e.into_inner()).clear();
    FAKE_FILE_OPEN_FAIL.store(false, Ordering::SeqCst);
    hooks::ORIG_FILE_OPEN.store(fake_file_open as *const () as usize, Ordering::SeqCst);
    hooks::ORIG_OPEN.store(0, Ordering::SeqCst);
    hooks::ORIG_EXISTS.store(0, Ordering::SeqCst);
    hooks::ORIG_SIZE.store(0, Ordering::SeqCst);
    hooks::SERVE.store(true, Ordering::SeqCst);
    hooks::install_pathc_redirect(None);

    let dir = temp_dir("dds_fail_early");
    let files = dir.join("files");
    std::fs::create_dir_all(&files).unwrap();
    std::fs::write(files.join("good.dds"), b"DDS_GOOD_BYTES__").unwrap();
    std::fs::write(files.join("bad.dds"), b"DDS_BAD_BYTES___").unwrap();
    std::fs::write(files.join("x.bin"), b"hello").unwrap();
    let t = [
        header_206_with_pathc(),
        format!("ui/good.dds\tgood.dds\t16\t{}", sha256::hex(&sha256::digest(b"DDS_GOOD_BYTES__"))),
        format!("ui/bad.dds\tbad.dds\t16\t{}", "0".repeat(64)),
        "gamedata/x.bin\tx.bin\t5\t-".into(),
    ]
    .join("\n");
    let m = manifest::parse(&t).unwrap();
    // With the parse-time drop policy on, .dds lines are left out.
    let (t_nodds, stripped) = crate::init::unverified_table(&m, &files, true);
    assert_eq!((t_nodds.len(), stripped), (1, 2));
    drop(t_nodds);
    let (table, _) = crate::init::unverified_table(&m, &files, false);
    let table = hooks::install_table(table);
    let root_norm = crate::path::normalize_game_root(Path::new(r"D:\Games\CD"));
    hooks::install_pathc_redirect(Some(hooks::PathcRedirect::new(
        b"\\\\?\\D:\\Games\\CD\\bin64\\cdumm\\0.pathc\0".to_vec(),
        r"\\?\D:\Games\CD\bin64\cdumm\0.pathc".into(),
        7_583_989,
        Some(root_norm),
        Pin::none(),
    )));

    // The verifier reaches the textures before the game opens 0.pathc.
    let s = crate::init::verify_all(table);
    assert_eq!((s.passed, s.failed), (2, 1));
    assert!(hooks::DDS_CHECK_FAILED.load(Ordering::SeqCst));
    let this = 0x7300usize as *mut c_void;
    let mut out_wrapper: *mut c_void = core::ptr::null_mut();
    let out = (&mut out_wrapper as *mut *mut c_void) as *mut c_void;
    unsafe {
        hooks::hook_file_open(this, out, c"D:\\Games\\CD\\meta\\0.pathc".as_ptr() as *const u8, 1234, 7);
    }
    assert!(!hooks::PATHC_SERVED.load(Ordering::SeqCst), "the redirect must not happen");
    let calls = FAKE_FILE_OPEN_LOG.lock().unwrap_or_else(|e| e.into_inner()).clone();
    assert_eq!(calls, vec![(r"D:\Games\CD\meta\0.pathc".to_string(), 1234, 7)]);
    let fp_good = fake_path("ui/good.dds", true);
    let fp_x = fake_path("gamedata/x.bin", true);
    unsafe {
        assert!(!hooks::hook_exists(this, &*fp_good.path), "the good texture stays vanilla too");
        assert!(hooks::hook_exists(this, &*fp_x.path), "non-texture files are still served");
    }

    hooks::install_pathc_redirect(None);
    hooks::install_table(Table::new(vec![]));
    hooks::ORIG_FILE_OPEN.store(0, Ordering::SeqCst);
    let _ = std::fs::remove_dir_all(&dir);
}

/// A texture that fails its check after the game loaded the staged `0.pathc` goes to the game,
/// with a warning naming it.
#[test]
fn g_dds_failing_after_the_pathc_open_warns_and_goes_to_the_game() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let logdir = temp_dir("dds_late_log");
    let logfile = logdir.join("runtime.log");
    crate::log::init(&logfile).unwrap();
    hooks::ORIG_OPEN.store(0, Ordering::SeqCst);
    hooks::ORIG_EXISTS.store(0, Ordering::SeqCst);
    hooks::ORIG_SIZE.store(0, Ordering::SeqCst);
    hooks::SERVE.store(true, Ordering::SeqCst);
    hooks::install_pathc_redirect(None);
    let dir = temp_dir("dds_late");
    let bad = dir.join("bad.dds");
    std::fs::write(&bad, b"DDS_BAD_BYTES___").unwrap();
    hooks::install_table(Table::new(vec![Entry::unverified(
        "ui/bad.dds",
        loose::extended_path(&bad),
        16,
        7,
        Some([0u8; 32]),
    )]));
    hooks::PATHC_SERVED.store(true, Ordering::SeqCst);
    let this = 0x7400usize as *mut c_void;
    let fp = fake_path("ui/bad.dds", true);
    unsafe {
        assert!(!hooks::hook_exists(this, &*fp.path));
        let mut st = 0u8;
        let mut hd: *mut Handler = core::ptr::null_mut();
        hooks::hook_open(this, &mut hd, &*fp.path, 0, &mut st);
        assert!(hd.is_null());
    }
    hooks::PATHC_SERVED.store(false, Ordering::SeqCst);
    teardown(&dir);
    crate::log::close();
    let log = std::fs::read_to_string(&logfile).unwrap();
    let _ = std::fs::remove_dir_all(&logdir);
    assert!(
        log.contains("WARNING: texture ui/bad.dds (manifest line 7) failed its check after the staged 0.pathc was loaded"),
        "{log}"
    );
    assert_eq!(log.matches("WARNING: texture ui/bad.dds").count(), 1, "logged once:\n{log}");
}

/// The body of `fn <name>` in init.rs (CRLF-safe; up to the first line that is just `}`).
fn init_fn_body(name: &str) -> String {
    let src = include_str!("init.rs").replace("\r\n", "\n");
    let start = src.find(name).unwrap_or_else(|| panic!("{name} not in init.rs"));
    let body = &src[start..];
    body[..body.find("\n}\n").unwrap()].to_string()
}

/// Calls that open, pin or hash a served file. None may run before the patch.
const FILE_CHECKS: [&str; 11] = [
    "verify_hashes(",
    "check_files(",
    "build_table(",
    ".join()",
    "verify_all(",
    "file_digest(",
    ".verify(",
    "verify_quiet(",
    "check_loose(",
    "probe(",
    "into_table(",
];

/// init::run patches before any served file is opened or hashed: what it does first is
/// pre_patch_table, and that (with dds_size_drops) reads file metadata only. The verifier starts
/// after the patch.
#[test]
fn g_init_patches_before_checking_the_served_files() {
    let run = init_fn_body("pub unsafe fn run(");
    let pre = run.find("pre_patch_table(&m, &paths.files, checked_pathc.is_some())").expect("pre_patch_table in run");
    let refused = run.find("pre.refused_redirect").expect("run acts on the redirect refusal");
    let patch = run.find("patch::apply(&sites)").expect("patch::apply in run");
    let verifier = run.find("start_verifier(table)").expect("start_verifier in run");
    assert!(pre < refused && refused < patch && patch < verifier);
    let pre_fn = init_fn_body("pub fn pre_patch_table(");
    assert!(pre_fn.contains("dds_size_drops(m, files_dir)"));
    let size_fn = init_fn_body("pub fn dds_size_drops(");
    assert!(size_fn.contains("std::fs::metadata("));
    for (name, body) in [("run", &run), ("pre_patch_table", &pre_fn), ("dds_size_drops", &size_fn), ("unverified_table", &init_fn_body("pub fn unverified_table("))] {
        for call in FILE_CHECKS {
            assert!(!body.contains(call), "{name}() calls {call}");
        }
    }
}

/// dds_size_drops finds a texture whose file is missing, not a file, or the wrong size, from its
/// metadata alone. Nothing is opened, so nothing is pinned.
#[test]
fn g_dds_size_drops_finds_missing_and_resized_textures() {
    let dir = temp_dir("dds_size_drops");
    let files = dir.join("files");
    std::fs::create_dir_all(files.join("sub.dds")).unwrap();
    std::fs::write(files.join("ok.dds"), b"DDS_GOOD_BYTES__").unwrap();
    std::fs::write(files.join("short.dds"), b"DDS_SHORT").unwrap();
    std::fs::write(files.join("x.bin"), b"hi").unwrap();
    let t = [
        header_206_with_pathc(),
        "ui/ok.dds\tok.dds\t16\t-".into(),
        "ui/short.dds\tshort.dds\t16\t-".into(),
        "ui/gone.dds\tgone.dds\t16\t-".into(),
        "ui/dir.dds\tsub.dds\t16\t-".into(),
        // Not a texture: never looked at here (the verifier checks it after the patch).
        "gamedata/missing.bin\tmissing.bin\t5\t-".into(),
    ]
    .join("\n");
    let m = manifest::parse(&t).unwrap();
    let drops = crate::init::dds_size_drops(&m, &files);
    assert_eq!(drops.len(), 3, "{drops:#?}");
    assert!(drops.iter().any(|d| d.contains("line 3") && d.contains("9 bytes")), "{drops:#?}");
    assert!(drops.iter().any(|d| d.contains("line 4") && d.contains("missing")), "{drops:#?}");
    assert!(drops.iter().any(|d| d.contains("line 5") && d.contains("not a file")), "{drops:#?}");
    let _ = std::fs::remove_dir_all(&dir);
}

/// What run() does before the patch: a missing texture refuses the redirect and leaves every
/// texture out of the table; with all textures in place the table holds every line, unchecked.
#[test]
fn g_pre_patch_table_keeps_every_texture_vanilla_when_one_is_missing() {
    let dir = temp_dir("pre_patch");
    let files = dir.join("files");
    std::fs::create_dir_all(&files).unwrap();
    std::fs::write(files.join("a.dds"), b"DDS_GOOD_BYTES__").unwrap();
    std::fs::write(files.join("b.dds"), b"DDS_GOOD_BYTES__").unwrap();
    std::fs::write(files.join("x.bin"), b"hello").unwrap();
    let lines = |b: &str| {
        [
            header_206_with_pathc(),
            "ui/a.dds\ta.dds\t16\t-".into(),
            format!("ui/b.dds\t{b}\t16\t-"),
            "gamedata/x.bin\tx.bin\t5\t-".into(),
            "meta/0.papgt\tx.bin\t5\t-".into(), // rejected by the parse
        ]
        .join("\n")
    };
    let m = manifest::parse(&lines("b.dds")).unwrap();
    let p = crate::init::pre_patch_table(&m, &files, true);
    assert!(p.refused_redirect.is_none());
    assert_eq!((p.table.len(), p.dropped, p.drops.len()), (3, 1, 1));
    assert!(p.table.entries.iter().all(|e| e.check_result().is_none()));

    let m = manifest::parse(&lines("gone.dds")).unwrap();
    let p = crate::init::pre_patch_table(&m, &files, true);
    let why = p.refused_redirect.expect("the redirect is refused");
    assert!(why.contains("1 .dds manifest line(s) dropped") && why.contains("1 remaining .dds entry"), "{why}");
    let keys: Vec<&str> = p.table.entries.iter().map(|e| e.game_path()).collect();
    assert_eq!(keys, ["gamedata/x.bin"]);
    assert_eq!(p.dropped, 3, "the parse rejection and both textures");
    assert!(p.drops.iter().any(|d| d.contains("line 3") && d.contains("missing")), "{:#?}", p.drops);
    // Nothing was opened: the textures can still be written.
    std::fs::write(files.join("a.dds"), b"DDS_GOOD_BYTES__").unwrap();
    let _ = std::fs::remove_dir_all(&dir);
}

fn skip_test_table(tag: &str) -> (PathBuf, &'static Table, PathBuf) {
    let dir = temp_dir(tag);
    let bad = dir.join("bad.dds");
    let big = dir.join("big.dds");
    let body = vec![0x5Au8; 8 << 20];
    std::fs::write(&bad, b"DDS_BAD_BYTES___").unwrap();
    std::fs::write(&big, &body).unwrap();
    // A slow non-texture entry, hashed after the textures.
    let slow = vec![0x33u8; 96 << 20];
    std::fs::write(dir.join("slow.bin"), &slow).unwrap();
    let table = hooks::install_table(Table::new(vec![
        Entry::unverified("ui/bad.dds", loose::extended_path(&bad), 16, 1, Some([0u8; 32])),
        Entry::unverified("ui/big.dds", loose::extended_path(&big), body.len() as u32, 2, Some(sha256::digest(&body))),
        Entry::unverified("gamedata/slow.bin", loose::extended_path(&dir.join("slow.bin")), slow.len() as u32, 3, Some(sha256::digest(&slow))),
    ]));
    (dir, table, big)
}

/// After a texture fails its check and the redirect is refused, no texture can be served this
/// session, so the verifier leaves the rest unhashed and unpinned.
#[test]
fn g_verifier_skips_textures_once_the_redirect_is_refused() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    hooks::SERVE.store(true, Ordering::SeqCst);
    hooks::install_pathc_redirect(None);
    let (dir, table, big) = skip_test_table("dds_skip");
    let s = crate::init::verify_all(table);
    assert_eq!((s.passed, s.failed, s.skipped), (1, 1, 1));
    let big_e = table.get(b"ui/big.dds").unwrap();
    assert_eq!(big_e.check_result(), None);
    assert_eq!(hooks::test_checks_of(&big_e.wpath), 0);
    // Not pinned: the file can still be written.
    std::fs::write(&big, vec![0x5Au8; 8 << 20]).unwrap();
    hooks::install_table(Table::new(vec![]));
    let _ = std::fs::remove_dir_all(&dir);
}

/// If the game's 0.pathc open was in flight when the texture failed, the redirect went ahead:
/// the verifier then checks the textures it skipped, rather than leave them to the game's threads.
#[test]
fn g_verifier_checks_skipped_textures_when_the_redirect_went_ahead() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    hooks::SERVE.store(true, Ordering::SeqCst);
    hooks::install_pathc_redirect(None);
    let (dir, table, _big) = skip_test_table("dds_skip_race");
    let h = std::thread::spawn(move || crate::init::verify_all(table));
    // The texture fails (and big.dds is skipped) while slow.bin is still being hashed...
    while !hooks::DDS_CHECK_FAILED.load(Ordering::SeqCst) {
        std::hint::spin_loop();
    }
    // ...and the game's open of the staged 0.pathc, already under way, succeeds.
    hooks::PATHC_SERVED.store(true, Ordering::SeqCst);
    let s = h.join().unwrap();
    assert_eq!((s.passed, s.failed, s.skipped), (2, 1, 0));
    assert_eq!(table.get(b"ui/big.dds").unwrap().check_result(), Some(Ok(())));
    hooks::PATHC_SERVED.store(false, Ordering::SeqCst);
    hooks::DDS_CHECK_FAILED.store(false, Ordering::SeqCst);
    teardown(&dir);
}

/// Observe mode has no redirect to refuse, so the verifier skips nothing.
#[test]
fn g_verifier_skips_nothing_in_observe_mode() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    hooks::install_pathc_redirect(None);
    hooks::SERVE.store(false, Ordering::SeqCst);
    let (dir, table, _big) = skip_test_table("dds_skip_observe");
    let s = crate::init::verify_all(table);
    hooks::SERVE.store(true, Ordering::SeqCst);
    assert_eq!((s.passed, s.failed, s.skipped), (2, 1, 0));
    hooks::DDS_CHECK_FAILED.store(false, Ordering::SeqCst);
    teardown(&dir);
}

// ---- (w) game 2.07 (no RTTI) build gate, locators, and 0.pathc ---------------------------------

const COPY_ROOT_207: &str = r"D:\Projects\cd-game-copies\2.07";
const PAVER_207: &str = "0200070000000100000006000000646c635f30310d00000092a975a0";

#[test]
fn w_known_build_and_locators_match_207_copy() {
    let exe = Path::new(COPY_ROOT_207).join("bin64").join("CrimsonDesert.exe");
    if !exe.is_file() {
        eprintln!("SKIP: {} not present", exe.display());
        return;
    }
    let raw = std::fs::read(&exe).unwrap();
    let hdr = pe::parse_headers(&raw[..0x1000]).unwrap();
    let id = crate::init::read_build_id(&exe, &hdr, &Path::new(COPY_ROOT_207).join("meta").join("0.paver")).unwrap();
    let k = gate::known_build(&id).expect("2.07 copy is a known build");
    assert_eq!(k.name, "2.07");
    assert_eq!(sha256::hex(&id.paver), PAVER_207);

    // Build gate accepts a matching 2.07 manifest and refuses a 2.06.1 manifest on 2.07.
    let m_207 = manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=325690264\tpe_timestamp=0x6B196C20\tsize_of_image=0x13BA7000\tpaver={PAVER_207}\n"
    ))
    .unwrap();
    assert_eq!(gate::check(&m_207.header, &id).unwrap().name, "2.07");
    let m_2061 = manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=333369752\tpe_timestamp=0x6B0D18E9\tsize_of_image=0x142F3000\tpaver={PAVER_2061}\n"
    ))
    .unwrap();
    assert!(gate::check(&m_2061.header, &id).is_err());

    // 2.07 has no RTTI for either class, so both are found from their anchor strings.
    let (mem, hdr) = pe::load_file_as_image(&exe).unwrap();
    let img = Image::new(&mem, hdr.image_base, hdr.clone(), None);
    assert!(!locate::has_rtti_name(&img, locate::TD_PACKAGE));
    assert!(!locate::has_rtti_name(&img, locate::TD_FILE_LOADER_WIN));
    let loc = locate::locate(&img).expect("2.07 Package locator");
    assert_eq!(loc.package.vtable_rva, k.package_vtable_rva);
    assert_eq!(loc.package.entries.len(), k.slot_count);
    assert_eq!(loc.slots, k.slots);
    assert!(loc.base.is_none() && loc.map.is_none() && loc.handler_paz.is_none());
    assert!(crate::init::cross_check(&loc, k).is_ok());
    let fl = locate::locate_file_loader(&img).expect("2.07 FileLoaderWindows locator");
    assert_eq!(fl.class.vtable_rva, k.file_loader_vtable_rva);
    assert_eq!(fl.class.entries.len(), k.file_loader_slot_count);
    assert_eq!(fl.open_slot, k.file_loader_open_slot);
    assert_eq!(fl.read_slot, 3);
    assert!(crate::init::cross_check_file_loader(&fl, k).is_ok());

    // OS-loader mapped (LOAD_LIBRARY_AS_IMAGE_RESOURCE) locators match too.
    const LOAD_LIBRARY_AS_IMAGE_RESOURCE: u32 = 0x20;
    #[link(name = "kernel32")]
    extern "system" {
        fn LoadLibraryExW(lp: *const u16, hfile: HANDLE, flags: u32) -> HMODULE;
        fn FreeLibrary(h: HMODULE) -> i32;
    }
    let wide = loose::extended_path(&exe);
    let hmod = unsafe { LoadLibraryExW(wide.as_ptr(), core::ptr::null_mut(), LOAD_LIBRARY_AS_IMAGE_RESOURCE) };
    assert!(!hmod.is_null(), "LoadLibraryExW failed: {}", unsafe { GetLastError() });
    let base = (hmod as usize & !3usize) as *const u8;
    let (mloc, mfl) = unsafe {
        let mapped_hdr = crate::init::running_headers(base).expect("running_headers");
        let ranges = pe::readable_ranges_in_memory(base, mapped_hdr.size_of_image);
        let slice = core::slice::from_raw_parts(base, mapped_hdr.size_of_image as usize);
        let mapped_img = Image::new(slice, mapped_hdr.image_base, mapped_hdr, Some(ranges));
        (
            locate::locate(&mapped_img).expect("2.07 mapped Package locator"),
            locate::locate_file_loader(&mapped_img).expect("2.07 mapped FileLoaderWindows locator"),
        )
    };
    unsafe { FreeLibrary(hmod) };
    assert_eq!(mloc.package.vtable_rva, k.package_vtable_rva);
    assert_eq!(mloc.package.entries, loc.package.entries);
    assert_eq!(mloc.slots, k.slots);
    assert_eq!(mfl.class.vtable_rva, k.file_loader_vtable_rva);
    assert_eq!(mfl.open_slot, k.file_loader_open_slot);

    // Both 2.07 0.pathc files pass full structural validation.
    for rel in [r"meta\0.pathc", r"dlc\dlc_01\meta\0.pathc"] {
        let raw_pc = std::fs::read(Path::new(COPY_ROOT_207).join(rel)).unwrap();
        crate::init::validate_pathc_bytes(&raw_pc).unwrap_or_else(|e| panic!("2.07 {rel}: {e}"));
    }
}

/// The anchor route (used when RTTI is absent) gives exactly what RTTI gives on the builds that
/// still have RTTI: same vtables, same entries, same slots.
#[test]
fn w_anchor_route_matches_rtti_on_206_and_2061() {
    for root in [COPY_ROOT, COPY_ROOT_2061] {
        let exe = Path::new(root).join("bin64").join("CrimsonDesert.exe");
        if !exe.is_file() {
            eprintln!("SKIP: {} not present", exe.display());
            continue;
        }
        let (mem, hdr) = pe::load_file_as_image(&exe).unwrap();
        let img = Image::new(&mem, hdr.image_base, hdr.clone(), None);
        let by_rtti = locate::locate(&img).expect("RTTI Package locator");
        assert!(by_rtti.base.is_some(), "{root} has RTTI");
        let pkg = locate::find_class_by_anchor(&img, locate::TD_PACKAGE, locate::LOAD_ASYNC_STRING).unwrap();
        assert_eq!(pkg.vtable_rva, by_rtti.package.vtable_rva, "{root}");
        assert_eq!(pkg.entries, by_rtti.package.entries, "{root}");
        assert_eq!(locate::identify_slots(&img, &pkg, None).unwrap(), by_rtti.slots, "{root}");

        let fl_rtti = locate::locate_file_loader(&img).expect("RTTI FileLoaderWindows locator");
        let fl = locate::find_class_by_anchor(&img, locate::TD_FILE_LOADER_WIN, locate::READ_FILE_ERR_STRING).unwrap();
        assert_eq!(fl.vtable_rva, fl_rtti.class.vtable_rva, "{root}");
        assert_eq!(fl.entries, fl_rtti.class.entries, "{root}");
    }
}

// ---- (x) game 2.07.01 build gate and locators (Windows and macOS) ------------------------------

const COPY_ROOT_20701: &str = r"D:\Projects\cd-game-copies\2.07.01";
const COPY_ROOT_MACOS_20701: &str = r"D:\Projects\cd-game-copies\2.07.01-macos";
const PAVER_20701: &str = "0200070001000100000006000000646c635f30310e0000007bf95ca3";
const MACOS_20701_UUID_HEX: &str = "e0ea7b688e93368da36e2e9fba16b367";

#[test]
fn x_known_build_and_locators_match_20701_copy() {
    let exe = Path::new(COPY_ROOT_20701).join("bin64").join("CrimsonDesert.exe");
    if !exe.is_file() {
        eprintln!("SKIP: {} not present", exe.display());
        return;
    }
    let raw = std::fs::read(&exe).unwrap();
    let hdr = pe::parse_headers(&raw[..0x1000]).unwrap();
    let id =
        crate::init::read_build_id(&exe, &hdr, &Path::new(COPY_ROOT_20701).join("meta").join("0.paver")).unwrap();
    let k = gate::known_build(&id).expect("2.07.01 copy is a known build");
    assert_eq!(k.name, "2.07.01");
    assert_eq!(sha256::hex(&id.paver), PAVER_20701);

    // The gate accepts a 2.07.01 manifest and refuses one written for 2.07.
    let m_20701 = manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=318307736\tpe_timestamp=0x6B1B65C1\tsize_of_image=0x1349D000\tpaver={PAVER_20701}\n"
    ))
    .unwrap();
    assert_eq!(gate::check(&m_20701.header, &id).unwrap().name, "2.07.01");
    let m_207 = manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=325690264\tpe_timestamp=0x6B196C20\tsize_of_image=0x13BA7000\tpaver={PAVER_207}\n"
    ))
    .unwrap();
    assert!(gate::check(&m_207.header, &id).is_err());

    // Still no RTTI; the anchor route finds both classes where 2.07 has them.
    let (mem, hdr) = pe::load_file_as_image(&exe).unwrap();
    let img = Image::new(&mem, hdr.image_base, hdr.clone(), None);
    assert!(!locate::has_rtti_name(&img, locate::TD_PACKAGE));
    assert!(!locate::has_rtti_name(&img, locate::TD_FILE_LOADER_WIN));
    let loc = locate::locate(&img).expect("2.07.01 Package locator");
    assert_eq!(loc.package.vtable_rva, k.package_vtable_rva);
    assert_eq!(loc.package.entries.len(), k.slot_count);
    assert_eq!(loc.slots, k.slots);
    assert!(crate::init::cross_check(&loc, k).is_ok());
    let fl = locate::locate_file_loader(&img).expect("2.07.01 FileLoaderWindows locator");
    assert_eq!(fl.class.vtable_rva, k.file_loader_vtable_rva);
    assert_eq!(fl.class.entries.len(), k.file_loader_slot_count);
    assert_eq!(fl.open_slot, k.file_loader_open_slot);
    assert_eq!(fl.read_slot, 3);
    assert!(crate::init::cross_check_file_loader(&fl, k).is_ok());

    // OS-loader mapped (LOAD_LIBRARY_AS_IMAGE_RESOURCE) locators match too.
    const LOAD_LIBRARY_AS_IMAGE_RESOURCE: u32 = 0x20;
    #[link(name = "kernel32")]
    extern "system" {
        fn LoadLibraryExW(lp: *const u16, hfile: HANDLE, flags: u32) -> HMODULE;
        fn FreeLibrary(h: HMODULE) -> i32;
    }
    let wide = loose::extended_path(&exe);
    let hmod = unsafe { LoadLibraryExW(wide.as_ptr(), core::ptr::null_mut(), LOAD_LIBRARY_AS_IMAGE_RESOURCE) };
    assert!(!hmod.is_null(), "LoadLibraryExW failed: {}", unsafe { GetLastError() });
    let base = (hmod as usize & !3usize) as *const u8;
    let (mloc, mfl) = unsafe {
        let mapped_hdr = crate::init::running_headers(base).expect("running_headers");
        let ranges = pe::readable_ranges_in_memory(base, mapped_hdr.size_of_image);
        let slice = core::slice::from_raw_parts(base, mapped_hdr.size_of_image as usize);
        let mapped_img = Image::new(slice, mapped_hdr.image_base, mapped_hdr, Some(ranges));
        (
            locate::locate(&mapped_img).expect("2.07.01 mapped Package locator"),
            locate::locate_file_loader(&mapped_img).expect("2.07.01 mapped FileLoaderWindows locator"),
        )
    };
    unsafe { FreeLibrary(hmod) };
    assert_eq!(mloc.package.vtable_rva, k.package_vtable_rva);
    assert_eq!(mloc.package.entries, loc.package.entries);
    assert_eq!(mloc.slots, k.slots);
    assert_eq!(mfl.class.vtable_rva, k.file_loader_vtable_rva);
    assert_eq!(mfl.open_slot, k.file_loader_open_slot);

    for rel in [r"meta\0.pathc", r"dlc\dlc_01\meta\0.pathc"] {
        let raw_pc = std::fs::read(Path::new(COPY_ROOT_20701).join(rel)).unwrap();
        crate::init::validate_pathc_bytes(&raw_pc).unwrap_or_else(|e| panic!("2.07.01 {rel}: {e}"));
    }
}

#[test]
fn x_macos_20701_macho_locator_and_build_gate_match_real_binary() {
    use crate::macho;

    let root = Path::new(COPY_ROOT_MACOS_20701);
    let bin = root.join("Contents").join("MacOS").join("CrimsonDesert_Steam");
    if !bin.is_file() {
        eprintln!("SKIP: {} not present", bin.display());
        return;
    }
    let raw = std::fs::read(&bin).unwrap();
    let img = macho::MachoImage::from_file_bytes(&raw).expect("parse macOS Mach-O");
    let paver = std::fs::read(root.join("packages").join("meta").join("0.paver")).unwrap();
    assert_eq!(sha256::hex(&paver), PAVER_20701, "Mac 2.07.01 0.paver is the Windows 2.07.01 one");
    let running = macho::MacBuildId { exe_size: raw.len() as u64, uuid: img.hdr.uuid, paver };
    let k = macho::known_macos_build(&running).expect("2.07.01-macos is a known build");
    assert_eq!(k.name, "2.07.01-macos");
    assert_eq!(sha256::hex(&running.uuid), MACOS_20701_UUID_HEX);

    let m_mac = manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=165851184\tmacho_uuid={MACOS_20701_UUID_HEX}\tpaver={PAVER_20701}\n"
    ))
    .unwrap();
    assert_eq!(macho::check_macos_build(&m_mac.header, &running).unwrap().name, "2.07.01-macos");
    // 2.07.01 kept the 2.07 binary size, so a 2.07 manifest differs only in UUID and paver.
    let m_207 = manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=165851184\tmacho_uuid={MACOS_207_UUID_HEX}\tpaver={PAVER_207}\n"
    ))
    .unwrap();
    assert!(macho::check_macos_build(&m_207.header, &running).is_err());

    let loc = macho::locate_macos(&img).expect("macOS Package locator");
    macho::cross_check_macos(&loc, k).expect("macOS Package cross-check");
    assert!(loc.handler_paz.is_some(), "ResourceHandler_Paz _ZTI must resolve");
    let fl = macho::locate_file_loader_macos(&img).expect("macOS FileLoaderApple locator");
    macho::cross_check_file_loader_macos(&fl, k).expect("macOS FileLoaderApple cross-check");

    let pathc_raw = std::fs::read(root.join("packages").join("meta").join("0.pathc")).unwrap();
    crate::pathc::validate_pathc_bytes(&pathc_raw).expect("macOS 2.07.01 0.pathc valid");
}

// ---- (y) game 2.07.02 build gate and locators (Windows) ----------------------------------------

const COPY_ROOT_20702: &str = r"D:\Projects\cd-game-copies\2.07.02";
const PAVER_20702: &str = "0200070002000100000006000000646c635f30310f00000067f19c01";

#[test]
fn y_known_build_and_locators_match_20702_copy() {
    let exe = Path::new(COPY_ROOT_20702).join("bin64").join("CrimsonDesert.exe");
    if !exe.is_file() {
        eprintln!("SKIP: {} not present", exe.display());
        return;
    }
    let raw = std::fs::read(&exe).unwrap();
    let hdr = pe::parse_headers(&raw[..0x1000]).unwrap();
    let id =
        crate::init::read_build_id(&exe, &hdr, &Path::new(COPY_ROOT_20702).join("meta").join("0.paver")).unwrap();
    let k = gate::known_build(&id).expect("2.07.02 copy is a known build");
    assert_eq!(k.name, "2.07.02");
    assert_eq!(sha256::hex(&id.paver), PAVER_20702);

    // The gate accepts a 2.07.02 manifest and refuses one written for 2.07.01.
    let m_20702 = manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=324255640\tpe_timestamp=0x6B22B315\tsize_of_image=0x13A49000\tpaver={PAVER_20702}\n"
    ))
    .unwrap();
    assert_eq!(gate::check(&m_20702.header, &id).unwrap().name, "2.07.02");
    let m_20701 = manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=318307736\tpe_timestamp=0x6B1B65C1\tsize_of_image=0x1349D000\tpaver={PAVER_20701}\n"
    ))
    .unwrap();
    assert!(gate::check(&m_20701.header, &id).is_err());

    // Still no RTTI; the anchor route finds both classes, moved from their 2.07.01 addresses.
    let (mem, hdr) = pe::load_file_as_image(&exe).unwrap();
    let img = Image::new(&mem, hdr.image_base, hdr.clone(), None);
    assert!(!locate::has_rtti_name(&img, locate::TD_PACKAGE));
    assert!(!locate::has_rtti_name(&img, locate::TD_FILE_LOADER_WIN));
    let loc = locate::locate(&img).expect("2.07.02 Package locator");
    let fl = locate::locate_file_loader(&img).expect("2.07.02 FileLoaderWindows locator");
    assert_eq!(loc.package.vtable_rva, k.package_vtable_rva);
    assert_eq!(loc.package.entries.len(), k.slot_count);
    assert_eq!(loc.slots, k.slots);
    assert!(crate::init::cross_check(&loc, k).is_ok());
    assert_eq!(fl.class.vtable_rva, k.file_loader_vtable_rva);
    assert_eq!(fl.class.entries.len(), k.file_loader_slot_count);
    assert_eq!(fl.open_slot, k.file_loader_open_slot);
    assert_eq!(fl.read_slot, 3);
    assert!(crate::init::cross_check_file_loader(&fl, k).is_ok());

    // OS-loader mapped (LOAD_LIBRARY_AS_IMAGE_RESOURCE) locators match too.
    const LOAD_LIBRARY_AS_IMAGE_RESOURCE: u32 = 0x20;
    #[link(name = "kernel32")]
    extern "system" {
        fn LoadLibraryExW(lp: *const u16, hfile: HANDLE, flags: u32) -> HMODULE;
        fn FreeLibrary(h: HMODULE) -> i32;
    }
    let wide = loose::extended_path(&exe);
    let hmod = unsafe { LoadLibraryExW(wide.as_ptr(), core::ptr::null_mut(), LOAD_LIBRARY_AS_IMAGE_RESOURCE) };
    assert!(!hmod.is_null(), "LoadLibraryExW failed: {}", unsafe { GetLastError() });
    let base = (hmod as usize & !3usize) as *const u8;
    let (mloc, mfl) = unsafe {
        let mapped_hdr = crate::init::running_headers(base).expect("running_headers");
        let ranges = pe::readable_ranges_in_memory(base, mapped_hdr.size_of_image);
        let slice = core::slice::from_raw_parts(base, mapped_hdr.size_of_image as usize);
        let mapped_img = Image::new(slice, mapped_hdr.image_base, mapped_hdr, Some(ranges));
        (
            locate::locate(&mapped_img).expect("2.07.02 mapped Package locator"),
            locate::locate_file_loader(&mapped_img).expect("2.07.02 mapped FileLoaderWindows locator"),
        )
    };
    unsafe { FreeLibrary(hmod) };
    assert_eq!(mloc.package.vtable_rva, k.package_vtable_rva);
    assert_eq!(mloc.package.entries, loc.package.entries);
    assert_eq!(mloc.slots, k.slots);
    assert_eq!(mfl.class.vtable_rva, k.file_loader_vtable_rva);
    assert_eq!(mfl.open_slot, k.file_loader_open_slot);

    for rel in [r"meta\0.pathc", r"dlc\dlc_01\meta\0.pathc"] {
        let raw_pc = std::fs::read(Path::new(COPY_ROOT_20702).join(rel)).unwrap();
        crate::init::validate_pathc_bytes(&raw_pc).unwrap_or_else(|e| panic!("2.07.02 {rel}: {e}"));
    }
}

// ---- (z) game 2.07.03 build gate and locators (Windows and macOS) -----------------------------------

const COPY_ROOT_20703: &str = r"D:\Projects\cd-game-copies\2.07.03";
const COPY_ROOT_MACOS_20703: &str = r"D:\Projects\cd-game-copies\2.07.03-macos";
const PAVER_20703: &str = "0200070003000100000006000000646c635f30311000000048a5b8b0";
const MACOS_20703_UUID_HEX: &str = "b63de74a9a073f2ab1e1bb94ba401a43";

#[test]
fn z_known_build_and_locators_match_20703_copy() {
    let exe = Path::new(COPY_ROOT_20703).join("bin64").join("CrimsonDesert.exe");
    if !exe.is_file() {
        eprintln!("SKIP: {} not present", exe.display());
        return;
    }
    let raw = std::fs::read(&exe).unwrap();
    let hdr = pe::parse_headers(&raw[..0x1000]).unwrap();
    let id =
        crate::init::read_build_id(&exe, &hdr, &Path::new(COPY_ROOT_20703).join("meta").join("0.paver")).unwrap();
    let k = gate::known_build(&id).expect("2.07.03 copy is a known build");
    assert_eq!(k.name, "2.07.03");
    assert_eq!(sha256::hex(&id.paver), PAVER_20703);

    // The gate accepts a 2.07.03 manifest and refuses one written for 2.07.02, whose vtables are the same.
    let m_20703 = manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=326183832\tpe_timestamp=0x6B2386B5\tsize_of_image=0x13C1F000\tpaver={PAVER_20703}\n"
    ))
    .unwrap();
    assert_eq!(gate::check(&m_20703.header, &id).unwrap().name, "2.07.03");
    let m_20702 = manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=324255640\tpe_timestamp=0x6B22B315\tsize_of_image=0x13A49000\tpaver={PAVER_20702}\n"
    ))
    .unwrap();
    assert!(gate::check(&m_20702.header, &id).is_err());

    // Still no RTTI; the anchor route finds both classes at their 2.07.02 addresses.
    let (mem, hdr) = pe::load_file_as_image(&exe).unwrap();
    let img = Image::new(&mem, hdr.image_base, hdr.clone(), None);
    assert!(!locate::has_rtti_name(&img, locate::TD_PACKAGE));
    assert!(!locate::has_rtti_name(&img, locate::TD_FILE_LOADER_WIN));
    let loc = locate::locate(&img).expect("2.07.03 Package locator");
    let fl = locate::locate_file_loader(&img).expect("2.07.03 FileLoaderWindows locator");
    assert_eq!(loc.package.vtable_rva, k.package_vtable_rva);
    assert_eq!(loc.package.entries.len(), k.slot_count);
    assert_eq!(loc.slots, k.slots);
    assert!(crate::init::cross_check(&loc, k).is_ok());
    assert_eq!(fl.class.vtable_rva, k.file_loader_vtable_rva);
    assert_eq!(fl.class.entries.len(), k.file_loader_slot_count);
    assert_eq!(fl.open_slot, k.file_loader_open_slot);
    assert_eq!(fl.read_slot, 3);
    assert!(crate::init::cross_check_file_loader(&fl, k).is_ok());

    // OS-loader mapped (LOAD_LIBRARY_AS_IMAGE_RESOURCE) locators match too.
    const LOAD_LIBRARY_AS_IMAGE_RESOURCE: u32 = 0x20;
    #[link(name = "kernel32")]
    extern "system" {
        fn LoadLibraryExW(lp: *const u16, hfile: HANDLE, flags: u32) -> HMODULE;
        fn FreeLibrary(h: HMODULE) -> i32;
    }
    let wide = loose::extended_path(&exe);
    let hmod = unsafe { LoadLibraryExW(wide.as_ptr(), core::ptr::null_mut(), LOAD_LIBRARY_AS_IMAGE_RESOURCE) };
    assert!(!hmod.is_null(), "LoadLibraryExW failed: {}", unsafe { GetLastError() });
    let base = (hmod as usize & !3usize) as *const u8;
    let (mloc, mfl) = unsafe {
        let mapped_hdr = crate::init::running_headers(base).expect("running_headers");
        let ranges = pe::readable_ranges_in_memory(base, mapped_hdr.size_of_image);
        let slice = core::slice::from_raw_parts(base, mapped_hdr.size_of_image as usize);
        let mapped_img = Image::new(slice, mapped_hdr.image_base, mapped_hdr, Some(ranges));
        (
            locate::locate(&mapped_img).expect("2.07.03 mapped Package locator"),
            locate::locate_file_loader(&mapped_img).expect("2.07.03 mapped FileLoaderWindows locator"),
        )
    };
    unsafe { FreeLibrary(hmod) };
    assert_eq!(mloc.package.vtable_rva, k.package_vtable_rva);
    assert_eq!(mloc.package.entries, loc.package.entries);
    assert_eq!(mloc.slots, k.slots);
    assert_eq!(mfl.class.vtable_rva, k.file_loader_vtable_rva);
    assert_eq!(mfl.open_slot, k.file_loader_open_slot);

    for rel in [r"meta\0.pathc", r"dlc\dlc_01\meta\0.pathc"] {
        let raw_pc = std::fs::read(Path::new(COPY_ROOT_20703).join(rel)).unwrap();
        crate::init::validate_pathc_bytes(&raw_pc).unwrap_or_else(|e| panic!("2.07.03 {rel}: {e}"));
    }
}

#[test]
fn z_macos_20703_macho_locator_and_build_gate_match_real_binary() {
    use crate::macho;

    let root = Path::new(COPY_ROOT_MACOS_20703);
    let bin = root.join("Contents").join("MacOS").join("CrimsonDesert_Steam");
    if !bin.is_file() {
        eprintln!("SKIP: {} not present", bin.display());
        return;
    }
    let raw = std::fs::read(&bin).unwrap();
    let img = macho::MachoImage::from_file_bytes(&raw).expect("parse macOS Mach-O");
    let paver = std::fs::read(root.join("packages").join("meta").join("0.paver")).unwrap();
    assert_eq!(sha256::hex(&paver), PAVER_20703, "Mac 2.07.03 0.paver is the Windows 2.07.03 one");
    let running = macho::MacBuildId { exe_size: raw.len() as u64, uuid: img.hdr.uuid, paver };
    let k = macho::known_macos_build(&running).expect("2.07.03-macos is a known build");
    assert_eq!(k.name, "2.07.03-macos");
    assert_eq!(sha256::hex(&running.uuid), MACOS_20703_UUID_HEX);

    let m_mac = manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=165869984\tmacho_uuid={MACOS_20703_UUID_HEX}\tpaver={PAVER_20703}\n"
    ))
    .unwrap();
    assert_eq!(macho::check_macos_build(&m_mac.header, &running).unwrap().name, "2.07.03-macos");
    // A manifest written for 2.07.01, the last Mac build pinned before this one, is refused.
    let m_20701 = manifest::parse(&format!(
        "cdumm-runtime-manifest\tv=1\texe_size=165851184\tmacho_uuid={MACOS_20701_UUID_HEX}\tpaver={PAVER_20701}\n"
    ))
    .unwrap();
    assert!(macho::check_macos_build(&m_20701.header, &running).is_err());

    let loc = macho::locate_macos(&img).expect("macOS Package locator");
    macho::cross_check_macos(&loc, k).expect("macOS Package cross-check");
    assert!(loc.handler_paz.is_some(), "ResourceHandler_Paz _ZTI must resolve");
    let fl = macho::locate_file_loader_macos(&img).expect("macOS FileLoaderApple locator");
    macho::cross_check_file_loader_macos(&fl, k).expect("macOS FileLoaderApple cross-check");

    let pathc_raw = std::fs::read(root.join("packages").join("meta").join("0.pathc")).unwrap();
    crate::pathc::validate_pathc_bytes(&pathc_raw).expect("macOS 2.07.03 0.pathc valid");
}
