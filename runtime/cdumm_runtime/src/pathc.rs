//! Pure structural validation for staged `0.pathc` files (shared between Windows and macOS).

/// Validates a 28-byte `PathcHeader` against `file_size`. Accepts only `dds_record_size == 148`,
/// and only 0 in the first two u32s, whose meaning is unknown: every vanilla `meta/0.pathc`
/// measured (Windows 2.06 and 2.06.1, macOS 2.06.1) has 0 there.
pub fn validate_pathc_header(header_28: &[u8], file_size: u64) -> Result<(), String> {
    if header_28.len() < 28 {
        return Err(format!("header too short ({} bytes, need 28)", header_28.len()));
    }
    if file_size > u32::MAX as u64 {
        return Err(format!("file size {file_size} >= 4 GiB"));
    }
    let u32_at = |o: usize| u32::from_le_bytes([header_28[o], header_28[o + 1], header_28[o + 2], header_28[o + 3]]);
    let (unknown0, unknown1) = (u32_at(0), u32_at(4));
    if (unknown0, unknown1) != (0, 0) {
        return Err(format!(
            "header words 0 and 1 are {unknown0:#x} and {unknown1:#x}; every vanilla 0.pathc has 0 there"
        ));
    }
    let dds_record_size = u32_at(8) as u64;
    let dds_record_count = u32_at(12) as u64;
    let hash_count = u32_at(16) as u64;
    let collision_path_count = u32_at(20) as u64;
    let collision_blob_size = u32_at(24) as u64;
    if dds_record_size != 148 {
        return Err(format!("unexpected dds_record_size {dds_record_size} (want 148)"));
    }
    if dds_record_count >= 0xFFFF {
        return Err(format!("dds_record_count {dds_record_count} collides with 0xFFFF sentinel"));
    }
    let expected = 28u64
        .checked_add(dds_record_size.checked_mul(dds_record_count).ok_or("dds table overflow")?)
        .and_then(|v| v.checked_add(hash_count.checked_mul(4).ok_or("hash table overflow").ok()?))
        .and_then(|v| v.checked_add(hash_count.checked_mul(20).ok_or("map table overflow").ok()?))
        .and_then(|v| v.checked_add(collision_path_count.checked_mul(24).ok_or("collision table overflow").ok()?))
        .and_then(|v| v.checked_add(collision_blob_size))
        .ok_or_else(|| "PATHC section size overflow".to_string())?;
    if expected != file_size {
        return Err(format!("PATHC section sizes sum to {expected} bytes, file is {file_size} bytes"));
    }
    Ok(())
}

/// Validates an entire staged `0.pathc` file structurally because the game's
/// `TextureHeaderCollection::find` trusts every index and collision range with no bounds checks:
/// - 28-byte header section sizes match `data.len()` and `dds_record_size == 148`;
/// - every 148-byte DDS template opens with `"DDS "`;
/// - `key_hashes` are strictly sorted ascending (required for binary search);
/// - every `map_entry` points to an in-bounds `dds_index < dds_record_count`, or if
///   `(selector & 0xFFFF) == 0xFFFF`, has `coll_start < coll_end <= collision_path_count`;
/// - every `collision_entry` has `dds_index < dds_record_count` and a NUL-terminated string
///   starting at `path_offset < collision_blob_size`.
pub fn validate_pathc_bytes(data: &[u8]) -> Result<(), String> {
    if data.len() < 28 {
        return Err(format!("file too short ({} bytes, need >= 28)", data.len()));
    }
    validate_pathc_header(&data[..28], data.len() as u64)?;
    let u32_at = |o: usize| u32::from_le_bytes([data[o], data[o + 1], data[o + 2], data[o + 3]]);
    let dds_record_size = u32_at(8) as usize;
    let dds_record_count = u32_at(12) as usize;
    let hash_count = u32_at(16) as usize;
    let coll_count = u32_at(20) as usize;
    let blob_size = u32_at(24) as usize;

    let dds_off = 28usize;
    let hashes_off = dds_off + dds_record_size * dds_record_count;
    let maps_off = hashes_off + 4 * hash_count;
    let colls_off = maps_off + 20 * hash_count;
    let blob_off = colls_off + 24 * coll_count;

    // 1. Every DDS template begins with "DDS ".
    for i in 0..dds_record_count {
        let off = dds_off + i * dds_record_size;
        if &data[off..off + 4] != b"DDS " {
            return Err(format!("DDS template {i} does not start with \"DDS \""));
        }
    }

    // 2. Hash table is strictly ascending (binary search requires sorted unique keys).
    let mut prev_h = 0u32;
    for i in 0..hash_count {
        let h = u32_at(hashes_off + i * 4);
        if i > 0 && h <= prev_h {
            return Err(format!(
                "key_hashes not strictly sorted at index {i}: {h:#010x} <= {prev_h:#010x}"
            ));
        }
        prev_h = h;
    }

    // 3. Every map entry selector is in bounds.
    for i in 0..hash_count {
        let sel = u32_at(maps_off + i * 20);
        let lo = (sel & 0xFFFF) as usize;
        if lo == 0xFFFF {
            let start = ((sel >> 16) & 0xFF) as usize;
            let end = ((sel >> 24) & 0xFF) as usize;
            if start >= end || end > coll_count {
                return Err(format!(
                    "map entry {i} has out-of-bounds collision range [{start}, {end}) (collision_path_count={coll_count})"
                ));
            }
        } else if lo >= dds_record_count {
            return Err(format!(
                "map entry {i} has dds_index {lo} >= dds_record_count {dds_record_count}"
            ));
        }
    }

    // 4. Every collision entry has an in-bounds dds_index and NUL-terminated path inside the blob.
    let blob = &data[blob_off..blob_off + blob_size];
    for j in 0..coll_count {
        let off = colls_off + j * 24;
        let path_off = u32_at(off) as usize;
        let dds_idx = (u32_at(off + 4) & 0xFFFF) as usize;
        if dds_idx >= dds_record_count {
            return Err(format!(
                "collision entry {j} has dds_index {dds_idx} >= dds_record_count {dds_record_count}"
            ));
        }
        if path_off >= blob_size {
            return Err(format!(
                "collision entry {j} has path_offset {path_off} >= collision_blob_size {blob_size}"
            ));
        }
        if !blob[path_off..].contains(&0u8) {
            return Err(format!(
                "collision entry {j} path at offset {path_off} is not NUL-terminated within collision_blob"
            ));
        }
    }
    Ok(())
}
