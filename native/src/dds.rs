//! DDS texture handling for PAZ archives.
//!
//! Compression type 0x01 in PAMT = DDS split format:
//! 128-byte raw DDS header + LZ4 compressed body (mip0).
//!
//! Exception: DX10 multi-mip textures are stored raw (no inner LZ4).

use crate::lz4_util;

const DDS_HEADER_SIZE: usize = 128;
const DDS_DX10_HEADER_SIZE: usize = 148;
const DDS_MAGIC: &[u8; 4] = b"DDS ";

/// Block compression sizes by FourCC.
fn bc_block_bytes(fourcc: &[u8; 4]) -> Option<u32> {
    match fourcc {
        b"DXT1" | b"ATI1" | b"BC4U" | b"BC4S" => Some(8),
        b"DXT2" | b"DXT3" | b"DXT4" | b"DXT5" | b"ATI2" | b"BC5U" | b"BC5S" => Some(16),
        _ => None,
    }
}

/// Block bytes for DXGI format codes.
fn bc_block_bytes_dxgi(dxgi: u32) -> Option<u32> {
    match dxgi {
        70 | 71 | 72 | 79 | 80 | 81 => Some(8),
        73..=78 | 82..=84 | 94..=99 => Some(16),
        _ => None,
    }
}

/// "last4" format identifier at DDS header byte 124.
fn dds_last4(fourcc: &[u8; 4], dxgi: Option<u32>) -> Option<u32> {
    let by_fourcc = match fourcc {
        b"DXT1" => Some(12),
        b"DXT2" | b"DXT3" | b"DXT4" | b"DXT5" => Some(15),
        b"ATI1" | b"ATI2" | b"BC4U" | b"BC4S" | b"BC5U" | b"BC5S" => Some(4),
        _ => None,
    };
    if by_fourcc.is_some() {
        return by_fourcc;
    }
    match dxgi? {
        70..=72 => Some(12), // BC1
        73..=78 => Some(15), // BC2 / BC3
        79..=84 => Some(4),  // BC4 / BC5
        94..=96 => Some(4),  // BC6H
        97..=99 => Some(15), // BC7
        _ => None,
    }
}

/// Check if a DDS file is DX10 multi-mip (raw passthrough, no inner LZ4).
pub fn is_dx10_multimip(data: &[u8]) -> bool {
    if data.len() < DDS_DX10_HEADER_SIZE {
        return false;
    }
    let fourcc = &data[84..88];
    if fourcc != b"DX10" {
        return false;
    }
    let mip_count = u32::from_le_bytes([data[28], data[29], data[30], data[31]]).max(1);
    mip_count > 1
}

/// Fix a DDS header to match game engine expectations.
///
/// Sets flag 0x20000, depth >= 1, mip chain sizes in reserved1,
/// and format-specific "last4" identifier at byte 124.
///
/// For DX10 headers (`fourcc == b"DX10"`), requires the full 148-byte
/// extended header so `dxgiFormat` at bytes 128..132 can be inspected.
/// Returns `Err` if a DX10 header is truncated or mip dimension math overflows.
pub fn fix_dds_header(header: &mut [u8], compressed_body_size: u32) -> Result<(), String> {
    if header.len() < DDS_HEADER_SIZE || &header[..4] != DDS_MAGIC {
        return Ok(());
    }

    // Read dimensions and format before mutating header fields so errors leave
    // the header clean.
    let height = u32::from_le_bytes([header[12], header[13], header[14], header[15]]);
    let width = u32::from_le_bytes([header[16], header[17], header[18], header[19]]);
    let mips = u32::from_le_bytes([header[28], header[29], header[30], header[31]]).max(1);
    let fourcc: [u8; 4] = [header[84], header[85], header[86], header[87]];

    let dxgi = if &fourcc == b"DX10" {
        if header.len() < DDS_DX10_HEADER_SIZE {
            return Err(format!(
                "DX10 DDS header too small ({} bytes, need at least {DDS_DX10_HEADER_SIZE})",
                header.len()
            ));
        }
        Some(u32::from_le_bytes([
            header[128],
            header[129],
            header[130],
            header[131],
        ]))
    } else {
        None
    };

    // Get block size and compute mip chain with checked arithmetic.
    let block_bytes = bc_block_bytes(&fourcc).or_else(|| dxgi.and_then(bc_block_bytes_dxgi));

    let mut mip_sizes = [0u32; 4];
    if let Some(bb) = block_bytes {
        let (mut cw, mut ch) = (width.max(1), height.max(1));
        let mip_slots = (mips as u64).min(4) as usize;
        for slot in mip_sizes.iter_mut().take(mip_slots) {
            let bw = cw.div_ceil(4).max(1);
            let bh = ch.div_ceil(4).max(1);
            *slot = bw
                .checked_mul(bh)
                .and_then(|blocks| blocks.checked_mul(bb))
                .ok_or_else(|| {
                    format!(
                        "DDS mip size overflow for dimensions {width}x{height} (block_bytes={bb})"
                    )
                })?;
            cw = (cw / 2).max(1);
            ch = (ch / 2).max(1);
        }
    }

    // Fix flags: ensure 0x20000 is set
    let flags = u32::from_le_bytes([header[8], header[9], header[10], header[11]]);
    let flags = flags | 0x20000;
    header[8..12].copy_from_slice(&flags.to_le_bytes());

    // Fix depth: must be >= 1
    let depth = u32::from_le_bytes([header[24], header[25], header[26], header[27]]);
    if depth == 0 {
        header[24..28].copy_from_slice(&1u32.to_le_bytes());
    }

    if block_bytes.is_some() {
        // Reserved1: [comp_body_size, decomp_mip0, mip1_size, mip2_size]
        header[32..36].copy_from_slice(&compressed_body_size.to_le_bytes());
        header[36..40].copy_from_slice(&mip_sizes[0].to_le_bytes());
        header[40..44].copy_from_slice(&mip_sizes[1].to_le_bytes());
        header[44..48].copy_from_slice(&mip_sizes[2].to_le_bytes());
        // Zero remaining reserved1 (offsets 48-75)
        for off in (48..76).step_by(4) {
            header[off..off + 4].copy_from_slice(&0u32.to_le_bytes());
        }
    }

    // Fix "last4" at byte 124
    if let Some(l4) = dds_last4(&fourcc, dxgi) {
        header[124..128].copy_from_slice(&l4.to_le_bytes());
    }

    Ok(())
}

/// Compress a DDS file for overlay PAZ (type 0x01).
///
/// Returns `(payload, comp_size, decomp_size)`.
/// - DX10 multi-mip: raw passthrough
/// - Standard DDS (128-byte header) / single-mip DX10 DDS (148-byte header):
///   fixed header + LZ4 compressed body, padded to `decomp_size` when smaller.
///   If LZ4 expands an incompressible body past `decomp_size`, `comp_size`
///   equals `payload.len()` so the stream is never silently truncated.
pub fn compress_dds(content: &[u8]) -> Result<(Vec<u8>, u32, u32), String> {
    let full_size = content.len();
    let full_size_u32 = u32::try_from(full_size)
        .map_err(|_| format!("DDS size ({full_size}) exceeds u32::MAX"))?;

    if is_dx10_multimip(content) {
        // Raw passthrough
        return Ok((content.to_vec(), full_size_u32, full_size_u32));
    }

    let is_dds_magic = full_size >= 4 && &content[..4] == DDS_MAGIC;
    let is_dx10 = is_dds_magic && full_size >= 88 && &content[84..88] == b"DX10";
    let header_size = if is_dx10 {
        if full_size < DDS_DX10_HEADER_SIZE {
            return Err(format!(
                "DX10 DDS data too small ({full_size} bytes, need at least {DDS_DX10_HEADER_SIZE})"
            ));
        }
        DDS_DX10_HEADER_SIZE
    } else {
        DDS_HEADER_SIZE
    };

    if full_size <= header_size {
        // Too small to split — store raw
        return Ok((content.to_vec(), full_size_u32, full_size_u32));
    }

    let mut header = content[..header_size].to_vec();
    let body = &content[header_size..];

    let compressed_body = lz4_util::compress(body);
    let compressed_body_len = u32::try_from(compressed_body.len())
        .map_err(|_| "compressed DDS body exceeds u32::MAX".to_string())?;

    if is_dds_magic {
        fix_dds_header(&mut header, compressed_body_len)?;
    }

    let payload_min_len = header
        .len()
        .checked_add(compressed_body.len())
        .ok_or_else(|| "DDS compressed payload size overflow".to_string())?;
    let target_len = full_size.max(payload_min_len);
    let comp_size_u32 = u32::try_from(target_len)
        .map_err(|_| format!("DDS compressed payload ({target_len}) exceeds u32::MAX"))?;

    let mut payload = Vec::with_capacity(target_len);
    payload.extend_from_slice(&header);
    payload.extend_from_slice(&compressed_body);

    // Pad to full decompressed size when compressed payload fits within it.
    if payload.len() < full_size {
        payload.resize(full_size, 0);
    }

    Ok((payload, comp_size_u32, full_size_u32))
}

/// Decompress a DDS type 0x01 entry from PAZ.
///
/// Returns the decompressed DDS file (header + body).
pub fn decompress_dds(raw: &[u8], orig_size: u32) -> Result<Vec<u8>, String> {
    if raw.len() < DDS_HEADER_SIZE {
        return Err("DDS data too small for header".into());
    }

    let is_dx10 = &raw[..4] == DDS_MAGIC && &raw[84..88] == b"DX10";
    let header_size = if is_dx10 {
        if raw.len() < DDS_DX10_HEADER_SIZE {
            return Err(format!(
                "DX10 DDS data too small ({} bytes, need at least {DDS_DX10_HEADER_SIZE})",
                raw.len()
            ));
        }
        DDS_DX10_HEADER_SIZE
    } else {
        DDS_HEADER_SIZE
    };

    let orig_size_usize = orig_size as usize;
    if orig_size_usize < header_size {
        return Err(format!(
            "DDS orig_size ({orig_size}) smaller than header ({header_size})"
        ));
    }

    let header = &raw[..header_size];
    let compressed_body = &raw[header_size..];
    let body_orig_size = orig_size_usize - header_size;

    // Check if inner LZ4 compressed size is stored at header offset 32
    let inner_comp_size =
        u32::from_le_bytes([header[32], header[33], header[34], header[35]]) as usize;

    let lz4_input = if inner_comp_size > 0 && inner_comp_size <= compressed_body.len() {
        &compressed_body[..inner_comp_size]
    } else {
        compressed_body
    };

    match lz4_util::decompress(lz4_input, body_orig_size) {
        Ok(body) => {
            let mut result = Vec::with_capacity(header_size + body.len());
            result.extend_from_slice(header);
            result.extend_from_slice(&body);
            Ok(result)
        }
        Err(_) if lz4_input.len() != compressed_body.len() => {
            // Retry with full body (vanilla entries without header field)
            let body = lz4_util::decompress(compressed_body, body_orig_size)?;
            let mut result = Vec::with_capacity(header_size + body.len());
            result.extend_from_slice(header);
            result.extend_from_slice(&body);
            Ok(result)
        }
        Err(e) => Err(e),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn make_dds_header(fourcc: &[u8; 4], width: u32, height: u32, mips: u32) -> Vec<u8> {
        let mut h = vec![0u8; 128];
        h[0..4].copy_from_slice(b"DDS ");
        h[8..12].copy_from_slice(&0u32.to_le_bytes()); // flags
        h[12..16].copy_from_slice(&height.to_le_bytes());
        h[16..20].copy_from_slice(&width.to_le_bytes());
        h[24..28].copy_from_slice(&0u32.to_le_bytes()); // depth = 0
        h[28..32].copy_from_slice(&mips.to_le_bytes());
        h[84..88].copy_from_slice(fourcc);
        h
    }

    #[test]
    fn test_fix_dds_header_flags_and_depth() {
        let mut h = make_dds_header(b"DXT1", 256, 256, 1);
        fix_dds_header(&mut h, 1000).unwrap();
        let flags = u32::from_le_bytes([h[8], h[9], h[10], h[11]]);
        assert!(flags & 0x20000 != 0);
        let depth = u32::from_le_bytes([h[24], h[25], h[26], h[27]]);
        assert!(depth >= 1);
    }

    #[test]
    fn test_fix_dds_header_mip_sizes() {
        let mut h = make_dds_header(b"DXT1", 256, 256, 4);
        fix_dds_header(&mut h, 5000).unwrap();
        let comp = u32::from_le_bytes([h[32], h[33], h[34], h[35]]);
        assert_eq!(comp, 5000);
        let mip0 = u32::from_le_bytes([h[36], h[37], h[38], h[39]]);
        // DXT1: 8 bytes per 4x4 block, 256x256 = 64*64 blocks = 4096 * 8 = 32768
        assert_eq!(mip0, 32768);
    }

    #[test]
    fn test_fix_dds_header_last4() {
        let mut h = make_dds_header(b"DXT5", 64, 64, 1);
        fix_dds_header(&mut h, 100).unwrap();
        let last4 = u32::from_le_bytes([h[124], h[125], h[126], h[127]]);
        assert_eq!(last4, 15);
    }

    #[test]
    fn test_is_dx10_multimip() {
        let mut data = vec![0u8; 200];
        data[84..88].copy_from_slice(b"DX10");
        data[28..32].copy_from_slice(&3u32.to_le_bytes()); // 3 mips
        assert!(is_dx10_multimip(&data));

        // Single mip = not multimip
        data[28..32].copy_from_slice(&1u32.to_le_bytes());
        assert!(!is_dx10_multimip(&data));

        // Non-DX10
        data[84..88].copy_from_slice(b"DXT1");
        assert!(!is_dx10_multimip(&data));
    }

    #[test]
    fn test_compress_dds_roundtrip() {
        let header = make_dds_header(b"DXT1", 64, 64, 1);
        let body = vec![0xABu8; 2048]; // mip0 body
        let mut dds = Vec::new();
        dds.extend_from_slice(&header);
        dds.extend_from_slice(&body);

        let (payload, comp_size, decomp_size) = compress_dds(&dds).unwrap();
        assert_eq!(comp_size, dds.len() as u32);
        assert_eq!(decomp_size, dds.len() as u32);
        assert_eq!(payload.len(), comp_size as usize);

        // Header should be preserved (first 128 bytes after fix)
        assert_eq!(&payload[..4], b"DDS ");

        // Decompress should recover original body
        let recovered = decompress_dds(&payload, decomp_size).unwrap();
        assert_eq!(recovered[DDS_HEADER_SIZE..], body[..]);
    }

    #[test]
    fn test_compress_dds_dx10_multimip_passthrough() {
        let mut data = vec![0u8; 300];
        data[0..4].copy_from_slice(b"DDS ");
        data[84..88].copy_from_slice(b"DX10");
        data[28..32].copy_from_slice(&4u32.to_le_bytes()); // multi-mip
        let (payload, cs, ds) = compress_dds(&data).unwrap();
        assert_eq!(payload, data); // raw passthrough
        assert_eq!(cs, ds);
    }

    #[test]
    fn test_compress_dds_incompressible_body_no_truncation() {
        // High-entropy incompressible body so LZ4 block output expands past raw length.
        let header = make_dds_header(b"DXT5", 64, 64, 1);
        let mut state: u64 = 0x9E37_79B9_7F4A_7C15;
        let body: Vec<u8> = (0..4096)
            .map(|_| {
                state ^= state << 13;
                state ^= state >> 7;
                state ^= state << 17;
                (state & 0xFF) as u8
            })
            .collect();
        assert!(
            lz4_util::compress(&body).len() > body.len(),
            "test fixture must expand under LZ4"
        );

        let mut dds = Vec::with_capacity(header.len() + body.len());
        dds.extend_from_slice(&header);
        dds.extend_from_slice(&body);

        let (payload, comp_size, decomp_size) = compress_dds(&dds).unwrap();
        assert_eq!(decomp_size, dds.len() as u32);
        assert_eq!(
            comp_size as usize,
            payload.len(),
            "comp_size must match full payload length without truncation"
        );
        assert!(payload.len() > dds.len());

        // Reading exactly `comp_size` bytes must decompress back to the exact original body.
        let recovered = decompress_dds(&payload[..comp_size as usize], decomp_size).unwrap();
        assert_eq!(recovered.len(), dds.len());
        assert_eq!(&recovered[DDS_HEADER_SIZE..], body.as_slice());
    }

    #[test]
    fn test_compress_dds_single_mip_dx10_fixes_header_and_roundtrips() {
        // Single-mip DX10 BC7 (DXGI format 98): 148-byte header + mip0 pixel data.
        let mut dds = vec![0u8; DDS_DX10_HEADER_SIZE + 4096];
        dds[0..4].copy_from_slice(b"DDS ");
        dds[12..16].copy_from_slice(&64u32.to_le_bytes()); // height
        dds[16..20].copy_from_slice(&64u32.to_le_bytes()); // width
        dds[28..32].copy_from_slice(&1u32.to_le_bytes()); // single mip
        dds[84..88].copy_from_slice(b"DX10");
        dds[128..132].copy_from_slice(&98u32.to_le_bytes()); // DXGI_FORMAT_BC7_UNORM
        dds[132..136].copy_from_slice(&3u32.to_le_bytes()); // D3D10_RESOURCE_DIMENSION_TEXTURE2D
        dds[140..144].copy_from_slice(&1u32.to_le_bytes()); // arraySize = 1
        let body = vec![0x5Au8; 4096];
        dds[DDS_DX10_HEADER_SIZE..].copy_from_slice(&body);

        let (payload, comp_size, decomp_size) = compress_dds(&dds).unwrap();
        assert_eq!(comp_size as usize, payload.len());
        assert_eq!(decomp_size, dds.len() as u32);

        // Flags, depth, mip0 size, last4, and DX10 extended header must all be fixed/preserved.
        let flags = u32::from_le_bytes([payload[8], payload[9], payload[10], payload[11]]);
        assert_ne!(flags & 0x20000, 0);
        let depth = u32::from_le_bytes([payload[24], payload[25], payload[26], payload[27]]);
        assert_eq!(depth, 1);
        let mip0 = u32::from_le_bytes([payload[36], payload[37], payload[38], payload[39]]);
        // 64x64 BC7 = 16*16 blocks * 16 bytes = 4096
        assert_eq!(mip0, 4096);
        let last4 = u32::from_le_bytes([payload[124], payload[125], payload[126], payload[127]]);
        assert_eq!(last4, 15);
        // DX10 extended header bytes 128..148 must remain intact (not compressed into body).
        assert_eq!(&payload[128..148], &dds[128..148]);

        let recovered = decompress_dds(&payload[..comp_size as usize], decomp_size).unwrap();
        assert_eq!(&recovered[128..148], &dds[128..148]);
        assert_eq!(&recovered[DDS_DX10_HEADER_SIZE..], body.as_slice());
    }

    #[test]
    fn test_fix_dds_header_dx10_truncated_returns_error() {
        let mut h = make_dds_header(b"DX10", 64, 64, 1);
        assert!(fix_dds_header(&mut h, 100).is_err());
    }

    #[test]
    fn test_fix_dds_header_dimension_overflow_returns_error() {
        // 65536x65536 DXT5 -> 16384 * 16384 * 16 = 2^32 (overflows u32).
        let mut h1 = make_dds_header(b"DXT5", 65536, 65536, 1);
        assert!(fix_dds_header(&mut h1, 100).is_err());

        // u32::MAX width previously panicked on `cw + 3` and overflowed block math.
        let mut h2 = make_dds_header(b"DXT1", u32::MAX, 16, 1);
        assert!(fix_dds_header(&mut h2, 100).is_err());

        // compress_dds must propagate the overflow error instead of panicking.
        let mut oversized = h1;
        oversized.extend_from_slice(&[0u8; 64]);
        assert!(compress_dds(&oversized).is_err());
    }
}
