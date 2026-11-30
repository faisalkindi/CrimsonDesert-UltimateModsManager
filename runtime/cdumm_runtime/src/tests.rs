//! Offline tests. Nothing here starts the game or touches a game install: the locator test reads
//! the 2.06 copy at D:\Projects\cd-game-copies\2.06 (read-only) and is skipped when it is absent;
//! the hook harness uses temp files and fake game objects.

use crate::gate::{self, BuildId, KNOWN_BUILDS};
use crate::handler::*;
use crate::hooks::{self, Entry, Table};
use crate::locate::{self, Slots};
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

    // The three classes (RE-NOTES section 1 table).
    assert_eq!(loc.package.td_rva, 0x716c320);
    assert_eq!(loc.package.col_rva, 0x6415820);
    assert_eq!(loc.package.vtable_rva, 0x5cca718);
    assert_eq!(loc.package.entries.len(), 15);
    assert_eq!(loc.base.td_rva, 0x716c260);
    assert_eq!(loc.base.col_rva, 0x64157f8);
    assert_eq!(loc.base.vtable_rva, 0x5ccaa40);
    assert_eq!(loc.base.entries.len(), 15);
    assert_eq!(loc.map.td_rva, 0x71692c0);
    assert_eq!(loc.map.col_rva, 0x6410778);
    assert_eq!(loc.map.vtable_rva, 0x5cbae10);
    assert_eq!(loc.map.entries.len(), 12);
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
        assert_eq!(loc.package.entries[i], loc.base.entries[i], "slot {i}");
    }
    assert_ne!(loc.package.entries[3], loc.base.entries[3]);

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
    // Without sha256 verification the bad-hash file is accepted (size still matches).
    let (table, _) = crate::init::build_table(&m, &files, false);
    assert_eq!(table.len(), 3);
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

unsafe extern "system" fn fake_open(_t: *mut c_void, out: *mut *mut Handler, _p: *const PaPath, _f: usize, st: *mut u8) -> *mut *mut Handler {
    FAKE_OPEN.fetch_add(1, Ordering::SeqCst);
    *out = core::ptr::null_mut();
    if !st.is_null() {
        *st = 3;
    }
    out
}
unsafe extern "system" fn fake_exists(_t: *mut c_void, _p: *const PaPath) -> bool {
    FAKE_EXISTS.fetch_add(1, Ordering::SeqCst);
    false
}
unsafe extern "system" fn fake_size(_t: *mut c_void, _p: *const PaPath, out: *mut u64) -> bool {
    FAKE_SIZE.fetch_add(1, Ordering::SeqCst);
    *out = u64::MAX;
    false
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
    hooks::install_table(table);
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
            let wpath = wide(&_file);
            // While the handler lives, an exclusive open of the file fails (our handle is open)...
            let x = CreateFileW(wpath.as_ptr(), GENERIC_READ, 0, core::ptr::null_mut(), OPEN_EXISTING, 0, core::ptr::null_mut());
            assert_eq!(x, INVALID_HANDLE_VALUE);
            assert_eq!(dtor(out, 1), out);
            assert_eq!(LIVE_HANDLERS.load(Ordering::SeqCst), live - 1);
            // ...and after our dtor it succeeds: the dtor closed the handle.
            let x = CreateFileW(wpath.as_ptr(), GENERIC_READ, 0, core::ptr::null_mut(), OPEN_EXISTING, 0, core::ptr::null_mut());
            assert_ne!(x, INVALID_HANDLE_VALUE);
            CloseHandle(x);
        }
        drop(p);
    }
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn h_paths_not_in_the_manifest_go_to_the_original() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let (dir, _file) = setup_hooks(b"abc");
    let this = 0x5000usize as *mut c_void;
    let p = fake_path("gamedata/binarystaticinfo__/bin/iteminfo.staticinfobody", true);
    unsafe {
        let (o, e, s) = (FAKE_OPEN.load(Ordering::SeqCst), FAKE_EXISTS.load(Ordering::SeqCst), FAKE_SIZE.load(Ordering::SeqCst));
        let mut out: *mut Handler = 0x1usize as *mut Handler;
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
    let _ = std::fs::remove_dir_all(&dir);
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
        assert_eq!((FAKE_EXISTS.load(Ordering::SeqCst), FAKE_SIZE.load(Ordering::SeqCst)), (e, s));
        // The game's node was only read: its cached length is still -1.
        assert_eq!(p.node.len, -1);
    }
    let _ = std::fs::remove_dir_all(&dir);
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
    let _ = std::fs::remove_dir_all(&dir);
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
    let _ = std::fs::remove_dir_all(&dir);
}

#[test]
fn h_open_falls_back_when_the_file_changed_or_vanished() {
    let _g = HOOK_LOCK.lock().unwrap_or_else(|e| e.into_inner());
    let (dir, file) = setup_hooks(b"abcdef");
    let this = 0x5000usize as *mut c_void;
    let p = fake_path(KEY, true);
    unsafe {
        std::fs::write(&file, b"abc").unwrap(); // size no longer matches the manifest
        let o = FAKE_OPEN.load(Ordering::SeqCst);
        let mut out: *mut Handler = core::ptr::null_mut();
        let mut status = 0u8;
        hooks::hook_open(this, &mut out, &*p.path, 0, &mut status);
        assert!(out.is_null());
        assert_eq!(FAKE_OPEN.load(Ordering::SeqCst), o + 1);
        std::fs::remove_file(&file).unwrap(); // gone
        hooks::hook_open(this, &mut out, &*p.path, 0, &mut status);
        assert!(out.is_null());
        assert_eq!(FAKE_OPEN.load(Ordering::SeqCst), o + 2);
    }
    let _ = std::fs::remove_dir_all(&dir);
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
    let _ = std::fs::remove_dir_all(&dir);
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
    let t = Table::new(vec![Entry::new("gamedata/a.bin", Path::new("C:\\x\\a.bin"), 3)]);
    assert!(t.get(b"gamedata/a.bin").is_some());
    assert!(t.get(b"gamedata/a.bi").is_none());
    assert!(t.get(b"gamedata/a.bin\0").is_none());
    let e = t.get(b"gamedata/a.bin").unwrap();
    assert_eq!(e.wpath.last(), Some(&0));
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
        assert!(e.contains("getFileSize") && e.contains("rolled back 2"), "{e}");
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
        for s in hdr.sections.iter().filter(|s| s.chars & pe::SCN_MEM_READ != 0) {
            assert!(img.is_readable(s.rva, 1), "{:?}", s.name);
        }
        let e = locate::locate(&img).unwrap_err();
        assert!(e.contains("not found"), "{e}");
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
    let _ = std::fs::remove_dir_all(&dir);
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
