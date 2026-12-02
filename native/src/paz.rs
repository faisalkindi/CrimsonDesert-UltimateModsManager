//! PAMT index parser for Crimson Desert PAZ archives.
//!
//! Parses raw `.pamt` bytes to discover file entries, their locations in PAZ
//! archives, sizes, and compression info. Supports both legacy (absolute-u32
//! parent pointers) and 2.04+/2.06+ compact (backwards-varint parent offsets +
//! trailing extension table) formats. No file I/O — the caller provides the
//! bytes.
//!
//! Ported from `cdumm/archive/paz_parse.py`.

use std::collections::HashMap;

/// Maximum plausible PAZ archive count in a single PAMT header.
/// Matches `_MAX_SANE_PAZ_COUNT` in `cdumm/archive/paz_parse.py`.
pub const MAX_SANE_PAZ_COUNT: u32 = 4096;

/// Sentinel parent offset indicating a root node in the folder/filename tree.
const ROOT_PARENT: u32 = 0xFFFF_FFFF;

/// Minimum header size: magic(4) + paz_count(4) + hash+zero(8) +
/// folder_size(4) + node_size(4) + folder_count(4) + file_count(4) = 32 bytes.
const MIN_PAMT_SIZE: usize = 32;

/// Maximum path tree depth before aborting (prevents infinite loops on cycles).
const MAX_TREE_DEPTH: usize = 64;

// ---------------------------------------------------------------------------
// Public types
// ---------------------------------------------------------------------------

/// A single file entry in a PAZ archive.
#[derive(Debug, Clone)]
pub struct PazEntry {
    /// Full virtual path within the archive (e.g. `"data/config.xml"`).
    pub path: String,
    /// Which `.paz` file holds this entry (low u16 of `flags`; the
    /// chunk id is a u16 per the vendored RE, and directories can
    /// carry more than 255 PAZ files, so an 8-bit mask silently
    /// resolved entries to the wrong archive).
    pub paz_index: u32,
    /// Byte offset inside the `.paz` file.
    pub offset: u64,
    /// Compressed / stored size in the PAZ.
    pub comp_size: u32,
    /// Original decompressed size.
    pub orig_size: u32,
    /// Raw PAMT flags word.
    pub flags: u32,
}

impl PazEntry {
    /// Compression algorithm (0 = none, 2 = LZ4, 3 = custom, 4 = zlib).
    pub fn compression_type(&self) -> u32 {
        (self.flags >> 16) & 0x0F
    }

    /// Whether the stored data differs from the original (i.e. is compressed).
    pub fn is_compressed(&self) -> bool {
        self.comp_size != self.orig_size
    }

    /// Heuristic: entries whose path ends in `.xml`, `.css`, `.html`, `.thtml`,
    /// or `.js` are ChaCha20-encrypted on disk.
    pub fn is_encrypted(&self) -> bool {
        crate::crypto::is_encrypted_extension(&self.path)
    }
}

// ---------------------------------------------------------------------------
// Error type
// ---------------------------------------------------------------------------

/// Errors returned when PAMT data is too short or structurally invalid.
#[derive(Debug)]
pub enum PamtError {
    /// The buffer was shorter than expected at the given context.
    UnexpectedEof { context: &'static str, offset: usize },
    /// Structural corruption, bounds overflow, or invalid format detail.
    InvalidFormat(String),
}

impl std::fmt::Display for PamtError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            PamtError::UnexpectedEof { context, offset } => {
                write!(f, "Corrupt PAMT: unexpected EOF at offset {offset:#x} ({context})")
            }
            PamtError::InvalidFormat(msg) => write!(f, "Corrupt PAMT: {msg}"),
        }
    }
}

impl std::error::Error for PamtError {}

// ---------------------------------------------------------------------------
// Little-endian read helpers
// ---------------------------------------------------------------------------

/// Read a `u32` (little-endian) at `offset`, or return an error.
fn read_u32(data: &[u8], offset: usize, ctx: &'static str) -> Result<u32, PamtError> {
    let end = offset
        .checked_add(4)
        .ok_or(PamtError::UnexpectedEof {
            context: ctx,
            offset,
        })?;
    if end > data.len() {
        return Err(PamtError::UnexpectedEof {
            context: ctx,
            offset,
        });
    }
    Ok(u32::from_le_bytes([
        data[offset],
        data[offset + 1],
        data[offset + 2],
        data[offset + 3],
    ]))
}

// ---------------------------------------------------------------------------
// Name tree parsing & path reconstruction
// ---------------------------------------------------------------------------

/// Relative byte offset within a name-tree section -> `(parent_offset, name_fragment)`.
type NameTree = HashMap<usize, (u32, String)>;

/// Read either legacy absolute-u32 parent pointers or 2.04+/2.06+ compact
/// backwards-varint parent distances.
///
/// Returns `(nodes, last_root_name)` where `nodes` maps relative byte offset
/// within `[start..end)` to `(parent_offset, name_fragment)`, and
/// `last_root_name` records the last root (`parent == 0xFFFF_FFFF`) encountered
/// in file order (matching Python `dict` insertion order in `paz_parse.py`).
fn read_name_tree(
    data: &[u8],
    start: usize,
    end: usize,
    compact: bool,
) -> Result<(NameTree, String), PamtError> {
    let mut nodes: NameTree = HashMap::new();
    let mut last_root = String::new();
    let mut pos = start;

    while pos < end {
        let rel = pos - start;
        let parent: u32 = if compact {
            let mut distance: u64 = 0;
            let mut terminated = false;
            for shift in (0..35).step_by(7) {
                if pos >= end {
                    return Err(PamtError::InvalidFormat(
                        "truncated parent varint".into(),
                    ));
                }
                let value = data[pos];
                pos += 1;
                distance |= ((value & 0x7F) as u64) << shift;
                if value & 0x80 == 0 {
                    terminated = true;
                    break;
                }
            }
            if !terminated {
                return Err(PamtError::InvalidFormat(
                    "oversized parent varint".into(),
                ));
            }
            if distance == 0 {
                ROOT_PARENT
            } else {
                let dist_usize = usize::try_from(distance).map_err(|_| {
                    PamtError::InvalidFormat("parent is not an earlier tree node".into())
                })?;
                let parent_rel = rel.checked_sub(dist_usize).ok_or_else(|| {
                    PamtError::InvalidFormat("parent is not an earlier tree node".into())
                })?;
                if !nodes.contains_key(&parent_rel) {
                    return Err(PamtError::InvalidFormat(
                        "parent is not an earlier tree node".into(),
                    ));
                }
                let parent_u32 = u32::try_from(parent_rel).map_err(|_| {
                    PamtError::InvalidFormat("parent offset exceeds u32 range".into())
                })?;
                if parent_u32 == ROOT_PARENT {
                    return Err(PamtError::InvalidFormat(
                        "parent offset collides with root sentinel".into(),
                    ));
                }
                parent_u32
            }
        } else {
            let next_pos = pos
                .checked_add(4)
                .ok_or_else(|| PamtError::InvalidFormat("truncated tree parent".into()))?;
            if next_pos > end {
                return Err(PamtError::InvalidFormat("truncated tree parent".into()));
            }
            let p = u32::from_le_bytes([
                data[pos],
                data[pos + 1],
                data[pos + 2],
                data[pos + 3],
            ]);
            pos = next_pos;
            p
        };

        if pos >= end {
            return Err(PamtError::InvalidFormat("truncated tree name".into()));
        }
        let length = data[pos] as usize;
        pos += 1;
        let name_end = pos
            .checked_add(length)
            .ok_or_else(|| PamtError::InvalidFormat("truncated tree name".into()))?;
        if name_end > end {
            return Err(PamtError::InvalidFormat("truncated tree name".into()));
        }
        let name = std::str::from_utf8(&data[pos..name_end])
            .map_err(|e| PamtError::InvalidFormat(format!("invalid UTF-8 in tree name: {e}")))?
            .to_owned();
        pos = name_end;

        if parent == ROOT_PARENT {
            last_root.clone_from(&name);
        }
        nodes.insert(rel, (parent, name));
    }

    Ok((nodes, last_root))
}

/// Walk parent pointers to reconstruct a full path from the name trie.
///
/// `nodes` maps relative-offset -> (parent_offset, name_fragment).
/// Root entries have `parent == 0xFFFF_FFFF`.
///
/// In compact mode, dangling references and cyclic/excessively deep trees
/// return an error. In legacy mode, incomplete name trees stop cleanly to
/// preserve historical behavior.
fn build_path(
    nodes: &NameTree,
    node_ref: u32,
    compact: bool,
) -> Result<String, PamtError> {
    let mut parts: Vec<&str> = Vec::new();
    let mut cur = node_ref;

    while cur != ROOT_PARENT && parts.len() < MAX_TREE_DEPTH {
        let key = usize::try_from(cur).map_err(|_| {
            PamtError::InvalidFormat("name tree reference exceeds usize".into())
        })?;
        match nodes.get(&key) {
            Some((parent, name)) => {
                parts.push(name.as_str());
                cur = *parent;
            }
            None => {
                if compact {
                    return Err(PamtError::InvalidFormat(
                        "invalid name tree reference".into(),
                    ));
                }
                break; // Preserve legacy handling of incomplete name trees.
            }
        }
    }

    if compact && cur != ROOT_PARENT {
        return Err(PamtError::InvalidFormat(
            "cyclic or excessively deep name tree".into(),
        ));
    }

    parts.reverse();
    Ok(parts.concat())
}

// ---------------------------------------------------------------------------
// Main parser
// ---------------------------------------------------------------------------

/// Parse raw PAMT bytes into a list of [`PazEntry`] values using the default
/// flattened root-folder prefix (matching `paz_parse.parse_pamt(..., full_paths=False)`).
///
/// The function performs no file I/O — the caller reads the `.pamt` file and
/// passes its contents here.
pub fn parse_pamt(data: &[u8]) -> Result<Vec<PazEntry>, PamtError> {
    parse_pamt_with_options(data, false)
}

/// Parse raw PAMT bytes into a list of [`PazEntry`] values.
///
/// When `full_paths` is `false`, matches `paz_parse.parse_pamt(path)` by
/// prepending the root folder prefix. When `full_paths` is `true`, resolves
/// each file's folder record through the folder tree (matching
/// `paz_parse.parse_pamt(path, full_paths=True)`).
pub fn parse_pamt_with_options(
    data: &[u8],
    full_paths: bool,
) -> Result<Vec<PazEntry>, PamtError> {
    if data.len() < MIN_PAMT_SIZE {
        return Err(PamtError::InvalidFormat(format!(
            "truncated (file is {} bytes, need at least {MIN_PAMT_SIZE})",
            data.len()
        )));
    }

    // ── Header ────────────────────────────────────────────────────────
    // [0:4]  magic (varies, skip)
    // [4:8]  paz_count (u32 LE)
    // [8:16] hash + zero (skip 8 bytes)
    let paz_count = read_u32(data, 4, "header paz_count")?;
    if paz_count > MAX_SANE_PAZ_COUNT {
        return Err(PamtError::InvalidFormat(format!(
            "paz_count {paz_count} is implausibly large (max {MAX_SANE_PAZ_COUNT})"
        )));
    }
    let mut off: usize = 16;

    // ── PAZ table ─────────────────────────────────────────────────────
    // Each entry: hash(4) + size(4), with separator(4) between entries.
    if paz_count > 0 {
        let paz_count_usize = paz_count as usize;
        let paz_table_bytes = paz_count_usize
            .checked_mul(12)
            .and_then(|v| v.checked_sub(4))
            .ok_or_else(|| PamtError::InvalidFormat("PAZ table size overflow".into()))?;
        off = off
            .checked_add(paz_table_bytes)
            .ok_or_else(|| PamtError::InvalidFormat("PAZ table offset overflow".into()))?;
        if off > data.len() {
            return Err(PamtError::InvalidFormat(format!(
                "PAZ table exceeds file size ({off} > {})",
                data.len()
            )));
        }
    }

    // ── Folder section ────────────────────────────────────────────────
    let folder_size = read_u32(data, off, "folder_size")? as usize;
    off += 4;
    let folder_end = off
        .checked_add(folder_size)
        .ok_or_else(|| PamtError::InvalidFormat("folder section size overflow".into()))?;
    if folder_end > data.len() {
        return Err(PamtError::InvalidFormat(format!(
            "folder section extends past end of file ({folder_end} > {})",
            data.len()
        )));
    }
    let mut compact = folder_size > 0 && data[off] == 0;
    let (folders, folder_prefix) = read_name_tree(data, off, folder_end, compact)?;
    off = folder_end;

    // ── Node section (filename trie) ──────────────────────────────────
    let node_size = read_u32(data, off, "node_size")? as usize;
    off += 4;
    let node_start = off;
    let node_end = node_start
        .checked_add(node_size)
        .ok_or_else(|| PamtError::InvalidFormat("node section size overflow".into()))?;
    if node_end > data.len() {
        return Err(PamtError::InvalidFormat(format!(
            "node section extends past end of file ({node_end} > {})",
            data.len()
        )));
    }
    if folder_size == 0 && node_size > 0 {
        compact = data[node_start] == 0;
    }
    let (nodes, _) = read_name_tree(data, node_start, node_end, compact)?;
    off = node_end;

    // ── Folder record section ─────────────────────────────────────────
    // folder_count(4) + records (16 bytes each).
    let folder_count = read_u32(data, off, "folder_count")? as usize;
    off += 4;
    let folder_records_start = off;
    let folder_records_bytes = folder_count
        .checked_mul(16)
        .ok_or_else(|| PamtError::InvalidFormat("folder records size overflow".into()))?;
    off = off
        .checked_add(folder_records_bytes)
        .ok_or_else(|| PamtError::InvalidFormat("folder records offset overflow".into()))?;
    if off > data.len() {
        return Err(PamtError::InvalidFormat(format!(
            "folder records exceed file size ({off} > {})",
            data.len()
        )));
    }

    // 2.04+/2.06+ emits only its empty extension table for an empty archive:
    // the zero file-count field is omitted. Legacy empty indexes keep that field.
    if paz_count == 0
        && folder_size == 0
        && node_size == 0
        && folder_count == 0
        && data[off..] == [1u8, 0, 0, 0, 0]
    {
        return Ok(Vec::new());
    }

    let file_count_end = off
        .checked_add(4)
        .ok_or_else(|| PamtError::InvalidFormat("folder records offset overflow".into()))?;
    if file_count_end > data.len() {
        return Err(PamtError::InvalidFormat(format!(
            "folder records exceed file size ({file_count_end} > {})",
            data.len()
        )));
    }

    // ── File record section ───────────────────────────────────────────
    // file_count(4) + records (20 bytes each):
    //   node_ref(4) + paz_offset(4) + comp_size(4) + orig_size(4) + flags(4)
    let file_count = read_u32(data, off, "file_count")? as usize;
    off += 4;
    let records_bytes = file_count
        .checked_mul(20)
        .ok_or_else(|| PamtError::InvalidFormat("file records size overflow".into()))?;
    let records_end = off
        .checked_add(records_bytes)
        .ok_or_else(|| PamtError::InvalidFormat("file records offset overflow".into()))?;
    if records_end > data.len() {
        return Err(PamtError::InvalidFormat(format!(
            "file records exceed file size ({records_end} > {})",
            data.len()
        )));
    }

    // Optional full-path folder mapping (file_index -> folder_paths index).
    let mut folder_paths: Vec<String> = Vec::new();
    let mut file_folder_idx: Vec<Option<usize>> = Vec::new();
    if full_paths {
        folder_paths.reserve(folder_count);
        file_folder_idx.resize(file_count, None);
        for rec_idx in 0..folder_count {
            let pos = folder_records_start + rec_idx * 16;
            let folder_ref = read_u32(data, pos + 4, "folder_record folder_ref")?;
            let first = read_u32(data, pos + 8, "folder_record first")? as usize;
            let count = read_u32(data, pos + 12, "folder_record count")? as usize;
            let range_end = first
                .checked_add(count)
                .ok_or_else(|| PamtError::InvalidFormat("folder file range overflow".into()))?;
            if range_end > file_count {
                return Err(PamtError::InvalidFormat(format!(
                    "folder file range exceeds file count ({range_end} > {file_count})"
                )));
            }
            let folder_path = build_path(&folders, folder_ref, compact)?
                .trim_matches('/')
                .to_owned();
            let path_slot = folder_paths.len();
            folder_paths.push(folder_path);
            for slot in &mut file_folder_idx[first..range_end] {
                *slot = Some(path_slot);
            }
        }
    }

    // ── Compact trailing extension table ──────────────────────────────
    let extensions: Vec<&str> = if compact {
        let ext_len_end = records_end
            .checked_add(4)
            .ok_or_else(|| PamtError::InvalidFormat("extension size offset overflow".into()))?;
        if ext_len_end > data.len() {
            return Err(PamtError::InvalidFormat(format!(
                "extension size exceeds file size ({ext_len_end} > {})",
                data.len()
            )));
        }
        let extension_size = read_u32(data, records_end, "extension_size")? as usize;
        let extension_end = ext_len_end
            .checked_add(extension_size)
            .ok_or_else(|| PamtError::InvalidFormat("extension table size overflow".into()))?;
        if extension_end != data.len() {
            return Err(PamtError::InvalidFormat(
                "extension table does not tile the file".into(),
            ));
        }
        let extension_data = &data[ext_len_end..extension_end];
        if !extension_data.ends_with(&[0]) {
            return Err(PamtError::InvalidFormat(
                "unterminated extension table".into(),
            ));
        }
        let ext_str = std::str::from_utf8(&extension_data[..extension_data.len() - 1])
            .map_err(|e| PamtError::InvalidFormat(format!("invalid UTF-8 in extension table: {e}")))?;
        ext_str.split('\0').collect()
    } else {
        Vec::new()
    };

    // ── Decode file entries ───────────────────────────────────────────
    let mut entries: Vec<PazEntry> = Vec::with_capacity(file_count);
    let (record_chunks, _) = data[off..records_end].as_chunks::<20>();

    for (entry_idx, rec) in record_chunks.iter().enumerate() {
        let node_ref = u32::from_le_bytes([rec[0], rec[1], rec[2], rec[3]]);
        let paz_offset = u32::from_le_bytes([rec[4], rec[5], rec[6], rec[7]]);
        let comp_size = u32::from_le_bytes([rec[8], rec[9], rec[10], rec[11]]);
        let orig_size = u32::from_le_bytes([rec[12], rec[13], rec[14], rec[15]]);
        let flags = u32::from_le_bytes([rec[16], rec[17], rec[18], rec[19]]);

        let paz_index = flags & 0xFFFF;

        let mut node_path = build_path(&nodes, node_ref, compact)?;
        if compact {
            let extension_id = (flags >> 24) as usize;
            let ext = extensions.get(extension_id).ok_or_else(|| {
                PamtError::InvalidFormat(format!("invalid extension index {extension_id}"))
            })?;
            node_path.push_str(ext);
        }

        let prefix: &str = if full_paths {
            file_folder_idx[entry_idx]
                .map(|idx| folder_paths[idx].as_str())
                .unwrap_or("")
        } else {
            folder_prefix.as_str()
        };

        let full_path = if prefix.is_empty() {
            node_path
        } else {
            format!("{prefix}/{node_path}")
        };

        entries.push(PazEntry {
            path: full_path,
            paz_index,
            offset: paz_offset as u64,
            comp_size,
            orig_size,
            flags,
        });
    }

    Ok(entries)
}

// ---------------------------------------------------------------------------
// Tests
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;

    /// Helper: write a u32 LE into a byte vec.
    fn push_u32(buf: &mut Vec<u8>, val: u32) {
        buf.extend_from_slice(&val.to_le_bytes());
    }

    /// Helper: write a name entry (parent_offset(4) + name_len(1) + name(N)).
    fn push_name_entry(buf: &mut Vec<u8>, parent: u32, name: &str) {
        push_u32(buf, parent);
        buf.push(name.len() as u8);
        buf.extend_from_slice(name.as_bytes());
    }

    /// Build a minimal but valid PAMT buffer with the given entries.
    ///
    /// Creates one PAZ table entry, one root folder "data", a set of node
    /// entries to form the filename trie, one folder record, and the
    /// requested file records.
    struct PamtBuilder {
        folder_name: String,
        /// (parent_offset_within_node_section, name_fragment)
        node_entries: Vec<(u32, String)>,
        /// (node_ref, paz_offset, comp_size, orig_size, flags)
        file_records: Vec<(u32, u32, u32, u32, u32)>,
    }

    impl PamtBuilder {
        fn new(folder: &str) -> Self {
            Self {
                folder_name: folder.to_string(),
                node_entries: Vec::new(),
                file_records: Vec::new(),
            }
        }

        /// Push a node entry and return its relative offset (for referencing
        /// as a parent or from a file record).
        fn add_node(&mut self, parent: u32, name: &str) -> u32 {
            // Each prior entry takes 4 (parent) + 1 (len) + N (name) bytes.
            let rel: usize = self
                .node_entries
                .iter()
                .map(|(_, n)| 4 + 1 + n.len())
                .sum();
            self.node_entries.push((parent, name.to_string()));
            rel as u32
        }

        fn add_file(&mut self, node_ref: u32, offset: u32, comp: u32, orig: u32, flags: u32) {
            self.file_records.push((node_ref, offset, comp, orig, flags));
        }

        fn build(&self) -> Vec<u8> {
            let mut buf = Vec::new();

            // Header
            push_u32(&mut buf, 0xDEADBEEF); // magic
            push_u32(&mut buf, 1);           // paz_count = 1
            push_u32(&mut buf, 0);           // hash
            push_u32(&mut buf, 0);           // zero

            // PAZ table (1 entry, no separator after last)
            push_u32(&mut buf, 0xAAAAAAAA); // hash
            push_u32(&mut buf, 0x1000);     // size

            // Folder section
            let mut folder_buf = Vec::new();
            push_name_entry(&mut folder_buf, 0xFFFF_FFFF, &self.folder_name);
            push_u32(&mut buf, folder_buf.len() as u32);
            buf.extend_from_slice(&folder_buf);

            // Node section
            let mut node_buf = Vec::new();
            for (parent, name) in &self.node_entries {
                push_name_entry(&mut node_buf, *parent, name);
            }
            push_u32(&mut buf, node_buf.len() as u32);
            buf.extend_from_slice(&node_buf);

            // Folder record section (1 dummy record)
            push_u32(&mut buf, 1); // folder_count
            buf.extend_from_slice(&[0u8; 16]); // one 16-byte record

            // File record section
            push_u32(&mut buf, self.file_records.len() as u32);
            for &(node_ref, offset, comp, orig, flags) in &self.file_records {
                push_u32(&mut buf, node_ref);
                push_u32(&mut buf, offset);
                push_u32(&mut buf, comp);
                push_u32(&mut buf, orig);
                push_u32(&mut buf, flags);
            }

            buf
        }
    }

    // ----- build_path tests -----------------------------------------------

    #[test]
    fn build_path_single_root_node() {
        let mut nodes = HashMap::new();
        nodes.insert(0usize, (0xFFFF_FFFF, "readme.txt".to_string()));
        assert_eq!(build_path(&nodes, 0, false).unwrap(), "readme.txt");
    }

    #[test]
    fn build_path_chain() {
        // 0 -> root "textures/"
        // 14 -> parent 0, "skin/"
        // 23 -> parent 14, "head.dds"
        let mut nodes = HashMap::new();
        nodes.insert(0, (0xFFFF_FFFF, "textures/".to_string()));
        // "textures/" = 4+1+9 = 14 bytes, but we control offsets manually.
        nodes.insert(14, (0, "skin/".to_string()));
        nodes.insert(23, (14, "head.dds".to_string()));
        assert_eq!(build_path(&nodes, 23, false).unwrap(), "textures/skin/head.dds");
    }

    #[test]
    fn build_path_missing_ref() {
        let nodes: HashMap<usize, (u32, String)> = HashMap::new();
        // Legacy mode: referencing a node that does not exist gives an empty path.
        assert_eq!(build_path(&nodes, 42, false).unwrap(), "");
        // Compact mode: dangling reference is rejected as corrupt.
        assert!(build_path(&nodes, 42, true).is_err());
    }

    #[test]
    fn build_path_depth_limit() {
        // Create a chain longer than 64 to verify the safety cap.
        let mut nodes = HashMap::new();
        for i in 0..100usize {
            let parent = if i == 0 { 0xFFFF_FFFF } else { (i - 1) as u32 };
            nodes.insert(i, (parent, "x".to_string()));
        }
        let path = build_path(&nodes, 99, false).unwrap();
        // Legacy mode: capped at 64 components.
        assert_eq!(path.len(), 64);
        // Compact mode: cyclic/excessively deep tree is rejected.
        assert!(build_path(&nodes, 99, true).is_err());
    }

    #[test]
    fn build_path_compact_cycle_rejected() {
        let mut nodes = HashMap::new();
        nodes.insert(0usize, (1u32, "a".to_string()));
        nodes.insert(1usize, (0u32, "b".to_string()));
        assert!(build_path(&nodes, 0, true).is_err());
    }

    // ----- PazEntry method tests ------------------------------------------

    #[test]
    fn compression_type_extraction() {
        let e = PazEntry {
            path: "test.bin".into(),
            paz_index: 0,
            offset: 0,
            comp_size: 100,
            orig_size: 200,
            flags: 0x0002_0000, // compression_type = 2 (LZ4)
        };
        assert_eq!(e.compression_type(), 2);
    }

    #[test]
    fn is_compressed_true_when_sizes_differ() {
        let e = PazEntry {
            path: "a.bin".into(),
            paz_index: 0,
            offset: 0,
            comp_size: 50,
            orig_size: 100,
            flags: 0,
        };
        assert!(e.is_compressed());
    }

    #[test]
    fn is_compressed_false_when_sizes_equal() {
        let e = PazEntry {
            path: "a.bin".into(),
            paz_index: 0,
            offset: 0,
            comp_size: 100,
            orig_size: 100,
            flags: 0,
        };
        assert!(!e.is_compressed());
    }

    #[test]
    fn is_encrypted_for_known_extensions() {
        for ext in &[".xml", ".XML", ".Xml", ".css", ".html", ".thtml", ".js", ".JS"] {
            let e = PazEntry {
                path: format!("data/file{ext}"),
                paz_index: 0,
                offset: 0,
                comp_size: 0,
                orig_size: 0,
                flags: 0,
            };
            assert!(e.is_encrypted(), "expected encrypted for {ext}");
        }
    }

    #[test]
    fn is_not_encrypted_for_other_extensions() {
        for ext in &[".dds", ".bin", ".pac", ".paac"] {
            let e = PazEntry {
                path: format!("data/file{ext}"),
                paz_index: 0,
                offset: 0,
                comp_size: 0,
                orig_size: 0,
                flags: 0,
            };
            assert!(!e.is_encrypted(), "expected NOT encrypted for {ext}");
        }
    }

    // ----- parse_pamt tests -----------------------------------------------

    #[test]
    fn parse_minimal_pamt() {
        let mut b = PamtBuilder::new("data");
        let n = b.add_node(0xFFFF_FFFF, "test.bin");
        b.add_file(n, 0x100, 50, 100, 0x0002_0000);

        let entries = parse_pamt(&b.build()).unwrap();
        assert_eq!(entries.len(), 1);

        let e = &entries[0];
        assert_eq!(e.path, "data/test.bin");
        assert_eq!(e.paz_index, 0);
        assert_eq!(e.offset, 0x100);
        assert_eq!(e.comp_size, 50);
        assert_eq!(e.orig_size, 100);
        assert_eq!(e.compression_type(), 2);
        assert!(e.is_compressed());
    }

    #[test]
    fn parse_multiple_files() {
        let mut b = PamtBuilder::new("art");
        let dir = b.add_node(0xFFFF_FFFF, "tex/");
        let n1 = b.add_node(dir, "a.dds");
        let n2 = b.add_node(dir, "b.dds");
        b.add_file(n1, 0, 1000, 1000, 0x0000_0000);
        b.add_file(n2, 1000, 500, 800, 0x0002_0001);

        let entries = parse_pamt(&b.build()).unwrap();
        assert_eq!(entries.len(), 2);

        assert_eq!(entries[0].path, "art/tex/a.dds");
        assert!(!entries[0].is_compressed());
        assert_eq!(entries[0].paz_index, 0);

        assert_eq!(entries[1].path, "art/tex/b.dds");
        assert!(entries[1].is_compressed());
        assert_eq!(entries[1].paz_index, 1);
    }

    #[test]
    fn parse_empty_folder_prefix() {
        // Folder section with an empty name on the root entry.
        let mut buf = Vec::new();

        // Header
        push_u32(&mut buf, 0); // magic
        push_u32(&mut buf, 1); // paz_count
        push_u32(&mut buf, 0); // hash
        push_u32(&mut buf, 0); // zero

        // PAZ table (1 entry)
        push_u32(&mut buf, 0);
        push_u32(&mut buf, 0);

        // Folder section: root entry with empty name
        let mut folder_buf = Vec::new();
        push_name_entry(&mut folder_buf, 0xFFFF_FFFF, "");
        push_u32(&mut buf, folder_buf.len() as u32);
        buf.extend_from_slice(&folder_buf);

        // Node section: one node
        let mut node_buf = Vec::new();
        push_name_entry(&mut node_buf, 0xFFFF_FFFF, "plain.txt");
        push_u32(&mut buf, node_buf.len() as u32);
        buf.extend_from_slice(&node_buf);

        // Folder records: 0
        push_u32(&mut buf, 0);

        // File records
        push_u32(&mut buf, 1);
        push_u32(&mut buf, 0);    // node_ref
        push_u32(&mut buf, 0);    // offset
        push_u32(&mut buf, 10);   // comp_size
        push_u32(&mut buf, 10);   // orig_size
        push_u32(&mut buf, 0);    // flags

        let entries = parse_pamt(&buf).unwrap();
        assert_eq!(entries.len(), 1);
        // No folder prefix -> path is just the node path.
        assert_eq!(entries[0].path, "plain.txt");
    }

    #[test]
    fn parse_paz_index_from_flags() {
        let mut b = PamtBuilder::new("d");
        let n = b.add_node(0xFFFF_FFFF, "f.bin");
        // paz_index = 3 (low u16), compression_type = 4 (bits 16-19)
        b.add_file(n, 0, 10, 20, 0x0004_0003);

        let entries = parse_pamt(&b.build()).unwrap();
        assert_eq!(entries[0].paz_index, 3);
        assert_eq!(entries[0].compression_type(), 4);
    }

    #[test]
    fn parse_paz_index_above_255() {
        // The chunk id is a u16; an 8-bit mask wrapped index 300 to
        // 44 and resolved entries to the wrong PAZ in directories
        // with more than 255 archives.
        let mut b = PamtBuilder::new("d");
        let n = b.add_node(0xFFFF_FFFF, "f.bin");
        b.add_file(n, 0, 10, 20, 300);

        let entries = parse_pamt(&b.build()).unwrap();
        assert_eq!(entries[0].paz_index, 300);
    }

    #[test]
    fn parse_multiple_paz_table_entries() {
        // 3 PAZ table entries = separators between first two pairs.
        let mut buf = Vec::new();

        // Header
        push_u32(&mut buf, 0xCAFE);
        push_u32(&mut buf, 3); // paz_count
        push_u32(&mut buf, 0);
        push_u32(&mut buf, 0);

        // PAZ table: 3 entries with separators between them
        for i in 0u32..3 {
            push_u32(&mut buf, i);    // hash
            push_u32(&mut buf, 0x100); // size
            if i < 2 {
                push_u32(&mut buf, 0); // separator
            }
        }

        // Empty folder section
        let mut folder_buf = Vec::new();
        push_name_entry(&mut folder_buf, 0xFFFF_FFFF, "root");
        push_u32(&mut buf, folder_buf.len() as u32);
        buf.extend_from_slice(&folder_buf);

        // One node
        let mut node_buf = Vec::new();
        push_name_entry(&mut node_buf, 0xFFFF_FFFF, "x.dat");
        push_u32(&mut buf, node_buf.len() as u32);
        buf.extend_from_slice(&node_buf);

        // 0 folder records
        push_u32(&mut buf, 0);

        // 1 file record
        push_u32(&mut buf, 1);
        push_u32(&mut buf, 0);
        push_u32(&mut buf, 0);
        push_u32(&mut buf, 5);
        push_u32(&mut buf, 5);
        push_u32(&mut buf, 0);

        let entries = parse_pamt(&buf).unwrap();
        assert_eq!(entries.len(), 1);
        assert_eq!(entries[0].path, "root/x.dat");
    }

    #[test]
    fn parse_truncated_header_returns_error() {
        let buf = vec![0u8; 6]; // too short for header
        assert!(parse_pamt(&buf).is_err());
    }

    #[test]
    fn parse_zero_files() {
        let b = PamtBuilder::new("empty");
        // No nodes, no file records added.
        let entries = parse_pamt(&b.build()).unwrap();
        assert!(entries.is_empty());
    }

    #[test]
    fn encrypted_xml_in_subfolder() {
        let mut b = PamtBuilder::new("config");
        let dir = b.add_node(0xFFFF_FFFF, "ui/");
        let n = b.add_node(dir, "settings.xml");
        b.add_file(n, 0, 30, 30, 0);

        let entries = parse_pamt(&b.build()).unwrap();
        assert!(entries[0].is_encrypted());
    }

    #[test]
    fn offset_stored_as_u64() {
        let mut b = PamtBuilder::new("d");
        let n = b.add_node(0xFFFF_FFFF, "big.bin");
        // Large offset that fits in u32 but is stored as u64 in PazEntry.
        b.add_file(n, 0xFFFF_FFF0, 1, 1, 0);

        let entries = parse_pamt(&b.build()).unwrap();
        assert_eq!(entries[0].offset, 0xFFFF_FFF0u64);
    }

    // ----- 2.04+/2.06+ compact PAMT & safety tests ------------------------

    /// Build the exact synthetic 2.04+ compact PAMT used in
    /// `tests/test_game204_archive_indexes.py::_compact_pamt`.
    fn build_compact_pamt(nested: bool) -> Vec<u8> {
        let mut folder = Vec::new();
        folder.extend_from_slice(b"\x00\x08gamedata");
        let mut folder_records = Vec::new();
        if nested {
            folder.extend_from_slice(b"\x0a\x09/binary__");
            push_u32(&mut folder_records, 0);
            push_u32(&mut folder_records, 10);
            push_u32(&mut folder_records, 0);
            push_u32(&mut folder_records, 2);
        }

        // Second node points backwards by byte distance 11 to offset 0.
        let mut nodes = Vec::new();
        nodes.extend_from_slice(b"\x00\x09inventory");
        nodes.extend_from_slice(b"\x0b\x06_extra");

        let extensions = b"\x00.staticinfobody\x00.staticinfoheader\x00";

        let mut buf = Vec::new();
        // Header
        push_u32(&mut buf, 0);
        push_u32(&mut buf, 1);
        push_u32(&mut buf, 0x610E_0232);
        push_u32(&mut buf, 0);
        // PAZ table (1 entry)
        push_u32(&mut buf, 0);
        push_u32(&mut buf, 100);
        // Folder section
        push_u32(&mut buf, folder.len() as u32);
        buf.extend_from_slice(&folder);
        // Node section
        push_u32(&mut buf, nodes.len() as u32);
        buf.extend_from_slice(&nodes);
        // Folder records
        push_u32(&mut buf, u32::from(nested));
        buf.extend_from_slice(&folder_records);
        // File records (2 entries)
        push_u32(&mut buf, 2);
        // Entry 0: node_ref=0, offset=16, comp=20, orig=40, ext=1, comp_type=2
        push_u32(&mut buf, 0);
        push_u32(&mut buf, 16);
        push_u32(&mut buf, 20);
        push_u32(&mut buf, 40);
        push_u32(&mut buf, 0x0102_0000);
        // Entry 1: node_ref=11, offset=48, comp=10, orig=10, ext=2, comp_type=0
        push_u32(&mut buf, 11);
        push_u32(&mut buf, 48);
        push_u32(&mut buf, 10);
        push_u32(&mut buf, 10);
        push_u32(&mut buf, 0x0200_0000);
        // Trailing extension table
        push_u32(&mut buf, extensions.len() as u32);
        buf.extend_from_slice(extensions);
        buf
    }

    #[test]
    fn parse_compact_pamt_relative_names_and_extensions() {
        let data = build_compact_pamt(false);
        let entries = parse_pamt(&data).unwrap();
        assert_eq!(entries.len(), 2);
        assert_eq!(entries[0].path, "gamedata/inventory.staticinfobody");
        assert_eq!(entries[0].offset, 16);
        assert_eq!(entries[0].compression_type(), 2);
        assert_eq!(entries[1].path, "gamedata/inventory_extra.staticinfoheader");
        assert_eq!(entries[1].offset, 48);
        assert_eq!(entries[1].compression_type(), 0);
    }

    #[test]
    fn parse_compact_pamt_full_paths_vs_flattened() {
        let data = build_compact_pamt(true);

        // Default (flattened) matches Python `parse_pamt(path)`
        let flat = parse_pamt(&data).unwrap();
        assert_eq!(flat[0].path, "gamedata/inventory.staticinfobody");
        assert_eq!(flat[1].path, "gamedata/inventory_extra.staticinfoheader");

        // `full_paths = true` matches Python `parse_pamt(path, full_paths=True)`
        let full = parse_pamt_with_options(&data, true).unwrap();
        assert_eq!(full[0].path, "gamedata/binary__/inventory.staticinfobody");
        assert_eq!(
            full[1].path,
            "gamedata/binary__/inventory_extra.staticinfoheader"
        );
    }

    #[test]
    fn parse_multi_root_folder_full_paths() {
        // Build a PAMT with two distinct root folders ("data/config" and "ui/hud")
        // via overlay builder, and verify `full_paths = true` resolves each file
        // under its true folder while default matches Python flattened behavior.
        let overlay = crate::overlay::build_overlay(vec![
            crate::overlay::OverlayInput {
                dir_path: "data/config".into(),
                filename: "settings.bin".into(),
                content: vec![1, 2, 3, 4],
                compression_type: 0,
            },
            crate::overlay::OverlayInput {
                dir_path: "ui/hud".into(),
                filename: "init.js".into(),
                content: b"console.log(1);".to_vec(),
                compression_type: 0,
            },
        ])
        .unwrap();

        let full = parse_pamt_with_options(&overlay.pamt_bytes, true).unwrap();
        assert_eq!(full.len(), 2);
        assert_eq!(full[0].path, "data/config/settings.bin");
        assert!(!full[0].is_encrypted());
        assert_eq!(full[1].path, "ui/hud/init.js");
        assert!(full[1].is_encrypted());
    }

    #[test]
    fn parse_compact_empty_pamt_omits_file_count() {
        let mut buf = Vec::new();
        for w in [0u32, 0, 0x610E_0232, 0, 0, 0, 0, 1] {
            push_u32(&mut buf, w);
        }
        buf.push(0);
        assert!(parse_pamt(&buf).unwrap().is_empty());
    }

    #[test]
    fn parse_compact_pamt_with_empty_folder_section() {
        // folder_size == 0 -> compact mode detected from node section's leading 0 byte.
        let mut data = build_compact_pamt(false);
        let folder_size = read_u32(&data, 24, "folder_size").unwrap() as usize;
        data.drain(28..28 + folder_size);
        data[24..28].copy_from_slice(&0u32.to_le_bytes());

        let entries = parse_pamt(&data).unwrap();
        assert_eq!(entries.len(), 2);
        assert_eq!(entries[0].path, "inventory.staticinfobody");
        assert_eq!(entries[1].path, "inventory_extra.staticinfoheader");
    }

    #[test]
    fn parse_compact_pamt_multibyte_backwards_varint() {
        // Distance 142 encoded as 2-byte LEB128 varint: 0x8E, 0x01.
        let mut data = build_compact_pamt(false);
        let folder_size = read_u32(&data, 24, "folder_size").unwrap() as usize;
        let size_pos = 28 + folder_size;
        let start = size_pos + 4;
        let old_size = read_u32(&data, size_pos, "node_size").unwrap() as usize;

        let mut nodes = Vec::new();
        nodes.push(0u8); // root distance = 0
        nodes.push(140u8); // name len = 140
        nodes.extend(std::iter::repeat_n(b'a', 140));
        // rel = 142, distance = 142 -> 0x8E, 0x01
        nodes.extend_from_slice(&[0x8E, 0x01, 0x01, b'b']);

        data.splice(start..start + old_size, nodes.iter().copied());
        data[size_pos..size_pos + 4].copy_from_slice(&(nodes.len() as u32).to_le_bytes());
        let records_start = start + nodes.len() + 8; // folder_count(4) + file_count(4)
        data[records_start + 20..records_start + 24].copy_from_slice(&142u32.to_le_bytes());

        let entries = parse_pamt(&data).unwrap();
        let expected = format!("gamedata/{}b.staticinfoheader", "a".repeat(140));
        assert_eq!(entries[1].path, expected);
    }

    #[test]
    fn parse_compact_pamt_rejects_bad_parent_distance() {
        let mut data = build_compact_pamt(false);
        let needle = b"\x0b\x06_extra";
        let pos = data.windows(needle.len()).position(|w| w == needle).unwrap();
        data[pos] = 12; // points before node 0 / not an earlier node
        assert!(parse_pamt(&data).is_err());
    }

    #[test]
    fn parse_compact_pamt_rejects_oversized_and_truncated_varint() {
        // Oversized varint: 5 continuation bytes with high bit set.
        let oversized = [0x81u8, 0x81, 0x81, 0x81, 0x81, 0x00, 0x01, b'a'];
        assert!(read_name_tree(&oversized, 0, oversized.len(), true).is_err());

        // Truncated varint: continuation bit set at end of section.
        let truncated = [0x81u8];
        assert!(read_name_tree(&truncated, 0, truncated.len(), true).is_err());
    }

    #[test]
    fn parse_compact_pamt_rejects_invalid_extension_index_and_tiling() {
        // Out-of-bounds extension index (0xFF)
        let mut bad_ext = build_compact_pamt(false);
        let rec0 = [0u32, 16, 20, 40, 0x0102_0000];
        let rec0_bytes: Vec<u8> = rec0.iter().flat_map(|v| v.to_le_bytes()).collect();
        let pos = bad_ext
            .windows(rec0_bytes.len())
            .position(|w| w == rec0_bytes.as_slice())
            .unwrap();
        bad_ext[pos + 16..pos + 20].copy_from_slice(&0xFF02_0000_u32.to_le_bytes());
        assert!(parse_pamt(&bad_ext).is_err());

        // Trailing garbage breaks extension table tiling
        let mut extra_tail = build_compact_pamt(false);
        extra_tail.push(0x00);
        assert!(parse_pamt(&extra_tail).is_err());

        // Truncated extension table (missing trailing NUL / short)
        let mut short_tail = build_compact_pamt(false);
        short_tail.pop();
        assert!(parse_pamt(&short_tail).is_err());

        // Unterminated extension table (same length, last byte != 0)
        let mut non_nul = build_compact_pamt(false);
        *non_nul.last_mut().unwrap() = b'x';
        assert!(parse_pamt(&non_nul).is_err());
    }

    #[test]
    fn parse_compact_full_paths_rejects_oob_folder_range() {
        let mut data = build_compact_pamt(true);
        let rec: Vec<u8> = [0u32, 10, 0, 2]
            .iter()
            .flat_map(|v| v.to_le_bytes())
            .collect();
        let pos = data
            .windows(rec.len())
            .position(|w| w == rec.as_slice())
            .unwrap();
        data[pos + 12..pos + 16].copy_from_slice(&3u32.to_le_bytes());
        assert!(parse_pamt_with_options(&data, true).is_err());
    }

    #[test]
    fn parse_pamt_rejects_dos_and_overflow_counts() {
        // Huge paz_count (> MAX_SANE_PAZ_COUNT)
        let mut huge_paz = vec![0u8; 64];
        huge_paz[4..8].copy_from_slice(&(MAX_SANE_PAZ_COUNT + 1).to_le_bytes());
        assert!(parse_pamt(&huge_paz).is_err());

        let mut u32max_paz = vec![0u8; 64];
        u32max_paz[4..8].copy_from_slice(&u32::MAX.to_le_bytes());
        assert!(parse_pamt(&u32max_paz).is_err());

        // Huge folder_size = u32::MAX
        let mut huge_folder = vec![0u8; 64];
        huge_folder[16..20].copy_from_slice(&u32::MAX.to_le_bytes());
        assert!(parse_pamt(&huge_folder).is_err());

        // Huge node_size = u32::MAX
        let mut huge_node = vec![0u8; 64];
        huge_node[20..24].copy_from_slice(&u32::MAX.to_le_bytes());
        assert!(parse_pamt(&huge_node).is_err());

        // Huge folder_count = u32::MAX
        let mut huge_fcount = vec![0u8; 64];
        huge_fcount[24..28].copy_from_slice(&u32::MAX.to_le_bytes());
        assert!(parse_pamt(&huge_fcount).is_err());

        // Huge file_count = u32::MAX (must not OOM or panic)
        let mut huge_files = vec![0u8; 64];
        huge_files[28..32].copy_from_slice(&u32::MAX.to_le_bytes());
        assert!(parse_pamt(&huge_files).is_err());
    }
}
