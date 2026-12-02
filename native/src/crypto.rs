//! ChaCha20 encryption/decryption with deterministic key derivation
//! for Crimson Desert PAZ archives.
//!
//! Keys are derived from the filename alone — no key database needed.
//! The derivation uses hashlittle (Bob Jenkins lookup3) seeded with
//! `HASH_SEED` to produce a 32-byte key and 16-byte IV from the
//! lowercased basename.
//!
//! Encrypted file extensions: `.xml`, `.css`, `.html`, `.thtml`, `.js`

use chacha20::cipher::{KeyIvInit, StreamCipher, StreamCipherSeek};
use chacha20::ChaCha20;

use crate::hashlittle::{hashlittle, HASH_SEED};

// ── Key derivation constants ────────────────────────────────────────

/// XOR mask applied to the seed to produce the key base word.
const IV_XOR: u32 = 0x6061_6263;

/// Per-word XOR deltas applied to key_base to produce 8 key words (32 bytes).
const XOR_DELTAS: [u32; 8] = [
    0x0000_0000,
    0x0A0A_0A0A,
    0x0C0C_0C0C,
    0x0606_0606,
    0x0E0E_0E0E,
    0x0A0A_0A0A,
    0x0606_0606,
    0x0202_0202,
];

/// File extensions that the game encrypts with ChaCha20.
pub const ENCRYPTED_EXTENSIONS: &[&str] = &[".xml", ".css", ".html", ".thtml", ".js"];

// ── Key derivation ──────────────────────────────────────────────────

/// Derive a 32-byte ChaCha20 key and 16-byte IV from a PAZ filename.
///
/// The filename is lowercased and only the basename (after the last
/// path separator) is used. The hash seed is the standard `HASH_SEED`
/// constant shared with PAMT/PAPGT integrity checks.
///
/// Returns `(key, iv)` where key is 32 bytes and iv is 16 bytes.
pub fn derive_key_iv(filename: &str) -> ([u8; 32], [u8; 16]) {
    // Extract basename: find the last occurrence of either separator
    let last_fwd = filename.rfind('/');
    let last_bck = filename.rfind('\\');
    let last_sep = match (last_fwd, last_bck) {
        (Some(a), Some(b)) => Some(a.max(b)),
        (Some(a), None) => Some(a),
        (None, Some(b)) => Some(b),
        (None, None) => None,
    };
    let basename = match last_sep {
        Some(pos) => &filename[pos + 1..],
        None => filename,
    };
    let lower = basename.to_ascii_lowercase();

    // Hash the lowercased basename
    let seed = hashlittle(lower.as_bytes(), HASH_SEED);

    // IV: seed repeated 4 times as little-endian u32 → 16 bytes
    let seed_le = seed.to_le_bytes();
    let mut iv = [0u8; 16];
    iv[0..4].copy_from_slice(&seed_le);
    iv[4..8].copy_from_slice(&seed_le);
    iv[8..12].copy_from_slice(&seed_le);
    iv[12..16].copy_from_slice(&seed_le);

    // Key: (seed ^ IV_XOR) XORed with each delta → 8 words → 32 bytes
    let key_base = seed ^ IV_XOR;
    let mut key = [0u8; 32];
    for (i, delta) in XOR_DELTAS.iter().enumerate() {
        let word = key_base ^ delta;
        key[i * 4..i * 4 + 4].copy_from_slice(&word.to_le_bytes());
    }

    (key, iv)
}

// ── ChaCha20 encrypt/decrypt ────────────────────────────────────────

/// ChaCha20 quarter-round operating in-place on the 16-word state.
#[inline]
fn quarter_round(s: &mut [u32; 16], a: usize, b: usize, c: usize, d: usize) {
    s[a] = s[a].wrapping_add(s[b]);
    s[d] ^= s[a];
    s[d] = s[d].rotate_left(16);

    s[c] = s[c].wrapping_add(s[d]);
    s[b] ^= s[c];
    s[b] = s[b].rotate_left(12);

    s[a] = s[a].wrapping_add(s[b]);
    s[d] ^= s[a];
    s[d] = s[d].rotate_left(8);

    s[c] = s[c].wrapping_add(s[d]);
    s[b] ^= s[c];
    s[b] = s[b].rotate_left(7);
}

/// Compute a single 64-byte ChaCha20 keystream block for arbitrary state words
/// `(w12, w13, w14, w15)`.
///
/// Used when the low 32-bit block counter reaches `u32::MAX`, where the
/// `chacha20` crate's IETF `StreamCipherCore::remaining_blocks()` reports `0`
/// and refuses to encrypt that block.
fn chacha20_block(key: &[u8; 32], w12: u32, w13: u32, w14: u32, w15: u32) -> [u8; 64] {
    let mut state = [0u32; 16];
    state[0] = 0x6170_7865;
    state[1] = 0x3320_646e;
    state[2] = 0x7962_2d32;
    state[3] = 0x6b20_6574;
    let (key_chunks, _) = key.as_chunks::<4>();
    for (slot, chunk) in state[4..12].iter_mut().zip(key_chunks) {
        *slot = u32::from_le_bytes(*chunk);
    }
    state[12] = w12;
    state[13] = w13;
    state[14] = w14;
    state[15] = w15;

    let mut working = state;
    for _ in 0..10 {
        // Column rounds
        quarter_round(&mut working, 0, 4, 8, 12);
        quarter_round(&mut working, 1, 5, 9, 13);
        quarter_round(&mut working, 2, 6, 10, 14);
        quarter_round(&mut working, 3, 7, 11, 15);
        // Diagonal rounds
        quarter_round(&mut working, 0, 5, 10, 15);
        quarter_round(&mut working, 1, 6, 11, 12);
        quarter_round(&mut working, 2, 7, 8, 13);
        quarter_round(&mut working, 3, 4, 9, 14);
    }

    let mut out = [0u8; 64];
    for (i, (w, s)) in working.iter().zip(state.iter()).enumerate() {
        let word = w.wrapping_add(*s);
        out[i * 4..i * 4 + 4].copy_from_slice(&word.to_le_bytes());
    }
    out
}

/// Apply ChaCha20 keystream to `data` in-place (symmetric: encrypt = decrypt).
///
/// Matches Python `cryptography`'s `algorithms.ChaCha20(key, iv)` (OpenSSL
/// `EVP_chacha20`), where `iv[0..8]` is a 64-bit little-endian wrapping block
/// counter (`w12` low 32 bits, `w13` high 32 bits) and `iv[8..16]` is the
/// remaining 8-byte nonce (`w14`, `w15`).
///
/// For all blocks with `w12 < u32::MAX`, this delegates in large chunks to the
/// SIMD-accelerated `chacha20::ChaCha20` implementation. When `w12` reaches
/// `u32::MAX`, that single block is generated directly and the 64-bit counter
/// wraps cleanly without panicking.
fn chacha20_apply(data: &mut [u8], key: &[u8; 32], iv: &[u8; 16]) {
    if data.is_empty() {
        return;
    }

    let w12 = u32::from_le_bytes([iv[0], iv[1], iv[2], iv[3]]);
    let w13 = u32::from_le_bytes([iv[4], iv[5], iv[6], iv[7]]);
    let w14 = u32::from_le_bytes([iv[8], iv[9], iv[10], iv[11]]);
    let w15 = u32::from_le_bytes([iv[12], iv[13], iv[14], iv[15]]);

    let mut ctr64: u64 = ((w13 as u64) << 32) | (w12 as u64);
    let mut pos: usize = 0;

    while pos < data.len() {
        let lo = ctr64 as u32;
        let hi = (ctr64 >> 32) as u32;

        if lo == u32::MAX {
            let block = chacha20_block(key, lo, hi, w14, w15);
            let take = (data.len() - pos).min(64);
            for i in 0..take {
                data[pos + i] ^= block[i];
            }
            pos += take;
            ctr64 = ctr64.wrapping_add(1);
            continue;
        }

        // `ChaCha20` reports `remaining_blocks() == u32::MAX - lo`, so up to
        // `(u32::MAX - lo) * 64` bytes can be processed in one SIMD pass.
        let avail_blocks = (u32::MAX - lo) as u64;
        let max_bytes = usize::try_from(avail_blocks.saturating_mul(64)).unwrap_or(usize::MAX);
        let chunk_len = (data.len() - pos).min(max_bytes);

        let mut nonce = [0u8; 12];
        nonce[0..4].copy_from_slice(&hi.to_le_bytes());
        nonce[4..12].copy_from_slice(&iv[8..16]);

        let mut cipher = ChaCha20::new(key.into(), (&nonce).into());
        cipher.seek((lo as u64) * 64);
        cipher.apply_keystream(&mut data[pos..pos + chunk_len]);

        pos += chunk_len;
        let blocks_consumed = chunk_len.div_ceil(64) as u64;
        ctr64 = ctr64.wrapping_add(blocks_consumed);
    }
}

/// Decrypt data in-place using a key derived from the filename.
pub fn decrypt_in_place(data: &mut [u8], filename: &str) {
    let (key, iv) = derive_key_iv(filename);
    chacha20_apply(data, &key, &iv);
}

/// Encrypt data in-place using a key derived from the filename.
/// (ChaCha20 is symmetric — this is identical to decrypt.)
#[cfg(test)]
pub fn encrypt_in_place(data: &mut [u8], filename: &str) {
    decrypt_in_place(data, filename);
}

/// Decrypt data, returning a new buffer.
#[cfg(test)]
pub fn decrypt(data: &[u8], filename: &str) -> Vec<u8> {
    let mut buf = data.to_vec();
    decrypt_in_place(&mut buf, filename);
    buf
}

/// Encrypt data, returning a new buffer.
#[cfg(test)]
pub fn encrypt(data: &[u8], filename: &str) -> Vec<u8> {
    decrypt(data, filename)
}

/// Returns true if the given filename has an extension that the game
/// encrypts with ChaCha20.
pub fn is_encrypted_extension(filename: &str) -> bool {
    let lower = filename.to_ascii_lowercase();
    ENCRYPTED_EXTENSIONS
        .iter()
        .any(|ext| lower.ends_with(ext))
}

// ── Tests ───────────────────────────────────────────────────────────

#[cfg(test)]
mod tests {
    use super::*;

    // ── derive_key_iv tests ──

    #[test]
    fn test_derive_seed_known_vector() {
        // From the plan: rendererconfigurationmaterial.xml → seed 0xaf3dcef3
        let seed = hashlittle(b"rendererconfigurationmaterial.xml", HASH_SEED);
        assert_eq!(seed, 0xaf3dcef3);
    }

    #[test]
    fn test_derive_key_known_vector() {
        // Filename: rendererconfigurationmaterial.xml
        // Expected key (hex): 90ac5ccf9aa656c59ca050c396aa5ac99ea252c19aa656c596aa5ac992ae5ecd
        let (key, _iv) = derive_key_iv("rendererconfigurationmaterial.xml");
        let expected_key = hex_to_bytes(
            "90ac5ccf9aa656c59ca050c396aa5ac99ea252c19aa656c596aa5ac992ae5ecd",
        );
        assert_eq!(key.as_slice(), expected_key.as_slice());
    }

    #[test]
    fn test_derive_iv_known_vector() {
        // seed = 0xaf3dcef3, IV = seed repeated 4 times as LE u32
        let (_, iv) = derive_key_iv("rendererconfigurationmaterial.xml");
        let seed_le = 0xaf3dcef3_u32.to_le_bytes();
        let mut expected = [0u8; 16];
        expected[0..4].copy_from_slice(&seed_le);
        expected[4..8].copy_from_slice(&seed_le);
        expected[8..12].copy_from_slice(&seed_le);
        expected[12..16].copy_from_slice(&seed_le);
        assert_eq!(iv, expected);
    }

    #[test]
    fn test_derive_key_iv_manual_computation() {
        // Manually verify the key derivation math for the known vector.
        // seed = 0xaf3dcef3
        // key_base = seed ^ IV_XOR = 0xaf3dcef3 ^ 0x60616263 = 0xcf5cac90
        // word[0] = key_base ^ 0x00000000 = 0xcf5cac90
        // word[1] = key_base ^ 0x0A0A0A0A = 0xc556a69a
        // ...etc
        let seed: u32 = 0xaf3dcef3;
        let key_base = seed ^ IV_XOR;
        assert_eq!(key_base, 0xcf5cac90);

        let expected_words: Vec<u32> = XOR_DELTAS
            .iter()
            .map(|d| key_base ^ d)
            .collect();

        // Verify first and last words
        assert_eq!(expected_words[0], 0xcf5cac90);
        assert_eq!(expected_words[7], 0xcd5eae92);

        // Now verify they match the key bytes (little-endian)
        let (key, _) = derive_key_iv("rendererconfigurationmaterial.xml");
        for (i, word) in expected_words.iter().enumerate() {
            let got = u32::from_le_bytes([
                key[i * 4],
                key[i * 4 + 1],
                key[i * 4 + 2],
                key[i * 4 + 3],
            ]);
            assert_eq!(got, *word, "key word {} mismatch", i);
        }
    }

    // ── Basename and case handling ──

    #[test]
    fn test_derive_strips_path_forward_slash() {
        let (k1, iv1) = derive_key_iv("rendererconfigurationmaterial.xml");
        let (k2, iv2) = derive_key_iv("some/path/rendererconfigurationmaterial.xml");
        assert_eq!(k1, k2);
        assert_eq!(iv1, iv2);
    }

    #[test]
    fn test_derive_strips_path_backslash() {
        let (k1, iv1) = derive_key_iv("rendererconfigurationmaterial.xml");
        let (k2, iv2) = derive_key_iv("some\\path\\rendererconfigurationmaterial.xml");
        assert_eq!(k1, k2);
        assert_eq!(iv1, iv2);
    }

    #[test]
    fn test_derive_case_insensitive() {
        let (k1, iv1) = derive_key_iv("RENDERERCONFIGURATIONMATERIAL.XML");
        let (k2, iv2) = derive_key_iv("rendererconfigurationmaterial.xml");
        assert_eq!(k1, k2);
        assert_eq!(iv1, iv2);
    }

    #[test]
    fn test_derive_mixed_case() {
        let (k1, _) = derive_key_iv("RendererConfigurationMaterial.Xml");
        let (k2, _) = derive_key_iv("rendererconfigurationmaterial.xml");
        assert_eq!(k1, k2);
    }

    // ── ChaCha20 round-trip ──

    #[test]
    fn test_encrypt_decrypt_roundtrip() {
        let plaintext = b"Hello, Crimson Desert PAZ!";
        let filename = "test_file.xml";

        let ciphertext = encrypt(plaintext, filename);
        assert_ne!(ciphertext, plaintext.to_vec(), "ciphertext should differ from plaintext");

        let decrypted = decrypt(&ciphertext, filename);
        assert_eq!(decrypted, plaintext.to_vec());
    }

    #[test]
    fn test_encrypt_decrypt_roundtrip_in_place() {
        let plaintext = b"In-place round-trip test data for PAZ archives.";
        let filename = "data.xml";

        let mut buf = plaintext.to_vec();
        encrypt_in_place(&mut buf, filename);
        assert_ne!(buf, plaintext.to_vec());

        decrypt_in_place(&mut buf, filename);
        assert_eq!(buf, plaintext.to_vec());
    }

    #[test]
    fn test_encrypt_equals_decrypt() {
        // ChaCha20 is symmetric: encrypt and decrypt produce the same output
        let data = b"symmetric test";
        let filename = "sym.xml";

        let enc = encrypt(data, filename);
        let dec = decrypt(data, filename);
        assert_eq!(enc, dec);
    }

    #[test]
    fn test_empty_data() {
        let data: &[u8] = b"";
        let filename = "empty.xml";
        let enc = encrypt(data, filename);
        assert_eq!(enc, Vec::<u8>::new());
    }

    #[test]
    fn test_large_data() {
        // Test with data larger than one ChaCha20 block (64 bytes)
        let plaintext: Vec<u8> = (0..256).map(|i| (i & 0xFF) as u8).collect();
        let filename = "large_test.xml";

        let ciphertext = encrypt(&plaintext, filename);
        assert_eq!(ciphertext.len(), 256);
        assert_ne!(ciphertext, plaintext);

        let roundtrip = decrypt(&ciphertext, filename);
        assert_eq!(roundtrip, plaintext);
    }

    #[test]
    fn test_different_filenames_different_ciphertext() {
        let data = b"same data, different keys";
        let ct1 = encrypt(data, "file_a.xml");
        let ct2 = encrypt(data, "file_b.xml");
        assert_ne!(ct1, ct2, "different filenames should produce different ciphertext");
    }

    #[test]
    fn test_wrong_filename_does_not_decrypt() {
        let plaintext = b"secret data";
        let ciphertext = encrypt(plaintext, "correct.xml");
        let bad_decrypt = decrypt(&ciphertext, "wrong.xml");
        assert_ne!(bad_decrypt, plaintext.to_vec());
    }

    // ── is_encrypted_extension ──

    #[test]
    fn test_is_encrypted_xml() {
        assert!(is_encrypted_extension("data.xml"));
        assert!(is_encrypted_extension("path/to/file.XML"));
        assert!(is_encrypted_extension("CONFIG.Xml"));
    }

    #[test]
    fn test_is_encrypted_css() {
        assert!(is_encrypted_extension("style.css"));
        assert!(is_encrypted_extension("STYLE.CSS"));
    }

    #[test]
    fn test_is_encrypted_html() {
        assert!(is_encrypted_extension("page.html"));
        assert!(is_encrypted_extension("PAGE.HTML"));
    }

    #[test]
    fn test_is_encrypted_thtml() {
        assert!(is_encrypted_extension("template.thtml"));
        assert!(is_encrypted_extension("TEMPLATE.THTML"));
    }

    #[test]
    fn test_is_encrypted_js() {
        assert!(is_encrypted_extension("init.js"));
        assert!(is_encrypted_extension("ui/xml/scripts/MAIN.JS"));
    }

    #[test]
    fn test_chacha20_block_matches_crate() {
        let key: [u8; 32] = std::array::from_fn(|i| i as u8);
        let nonce = [1u8, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12];
        let w13 = u32::from_le_bytes([1, 2, 3, 4]);
        let w14 = u32::from_le_bytes([5, 6, 7, 8]);
        let w15 = u32::from_le_bytes([9, 10, 11, 12]);

        for ctr in [0u32, 1, 42, 0xaf3d_cef3] {
            let mut expected = [0u8; 64];
            let mut cipher = ChaCha20::new((&key).into(), (&nonce).into());
            cipher.seek((ctr as u64) * 64);
            cipher.apply_keystream(&mut expected);

            let got = chacha20_block(&key, ctr, w13, w14, w15);
            assert_eq!(got, expected, "block mismatch at counter {ctr:#x}");
        }
    }

    #[test]
    fn test_chacha20_counter_wrap_near_u32_max() {
        // Golden vector verified against Python cryptography ChaCha20:
        // counter starts at 0xFFFF_FFFE, crosses 0xFFFF_FFFF, and carries into w13.
        let key: [u8; 32] = std::array::from_fn(|i| i as u8);
        let mut iv = [0u8; 16];
        iv[0..4].copy_from_slice(&0xFFFF_FFFE_u32.to_le_bytes());
        iv[4..8].copy_from_slice(&0x1234_5678_u32.to_le_bytes());
        iv[8..12].copy_from_slice(&0x9ABC_DEF0_u32.to_le_bytes());
        iv[12..16].copy_from_slice(&0x1357_9BDF_u32.to_le_bytes());

        let plaintext: Vec<u8> = (0..200).map(|i| (i & 0xFF) as u8).collect();
        let mut buf = plaintext.clone();
        chacha20_apply(&mut buf, &key, &iv);

        assert_eq!(&buf[0..16], &hex_to_bytes("9cffb71ac53c64217f46ffe9d1f987ed")[..]);
        assert_eq!(&buf[64..80], &hex_to_bytes("bf3a090f4d950aa2198929bdb982523c")[..]);
        assert_eq!(&buf[128..144], &hex_to_bytes("ec035b4de2ae51f7e4a53a80a5008b0d")[..]);
        assert_eq!(&buf[192..200], &hex_to_bytes("1bd3eccaf8f7b91d")[..]);

        // Symmetric round-trip
        chacha20_apply(&mut buf, &key, &iv);
        assert_eq!(buf, plaintext);
    }

    #[test]
    fn test_chacha20_counter_wrap_at_u64_max() {
        // Golden vector verified against Python cryptography ChaCha20:
        // seed == 0xFFFF_FFFF gives IV = [0xFFFF_FFFF; 4], so (w12, w13) = u64::MAX
        // wraps to 0 on block 1.
        let key: [u8; 32] = std::array::from_fn(|i| i as u8);
        let iv = [0xFFu8; 16];

        let plaintext: Vec<u8> = (0..200).map(|i| (i & 0xFF) as u8).collect();
        let mut buf = plaintext.clone();
        chacha20_apply(&mut buf, &key, &iv);

        assert_eq!(&buf[0..16], &hex_to_bytes("3a7561c5b6af17ed12f11b4d90819ab6")[..]);
        assert_eq!(&buf[64..80], &hex_to_bytes("95c4aca6d96d881ae2996428fe6250b7")[..]);
        assert_eq!(&buf[128..144], &hex_to_bytes("d002d7c0268034ab1baa7889a74978f2")[..]);
        assert_eq!(&buf[192..200], &hex_to_bytes("ed52f2a84c16e83d")[..]);

        chacha20_apply(&mut buf, &key, &iv);
        assert_eq!(buf, plaintext);
    }

    #[test]
    fn test_chacha20_counter_exact_u32_max_partial_and_multi_block() {
        let key: [u8; 32] = std::array::from_fn(|i| i as u8);
        let mut iv = [0u8; 16];
        iv[0..4].copy_from_slice(&0xFFFF_FFFF_u32.to_le_bytes());
        iv[4..8].copy_from_slice(&1u32.to_le_bytes());
        iv[8..12].copy_from_slice(&2u32.to_le_bytes());
        iv[12..16].copy_from_slice(&3u32.to_le_bytes());

        // Partial single block at u32::MAX (10 bytes)
        let mut short: Vec<u8> = (0..10).collect();
        chacha20_apply(&mut short, &key, &iv);
        assert_eq!(&short[..], &hex_to_bytes("6f624b5fc50cfaaf5eca")[..]);

        // Exact 64 bytes + 1 byte past wrap + full 200 bytes
        let plaintext: Vec<u8> = (0..200).map(|i| (i & 0xFF) as u8).collect();
        let mut buf = plaintext.clone();
        chacha20_apply(&mut buf, &key, &iv);
        assert_eq!(&buf[0..16], &hex_to_bytes("6f624b5fc50cfaaf5eca568ab23209c2")[..]);
        assert_eq!(&buf[64..80], &hex_to_bytes("1860658cadeeae14798e2e81368624a5")[..]);
        assert_eq!(&buf[128..144], &hex_to_bytes("2704b01f66d2d64d5297820b64cf1645")[..]);
        assert_eq!(&buf[192..200], &hex_to_bytes("6061753391cfd4dc")[..]);

        chacha20_apply(&mut buf, &key, &iv);
        assert_eq!(buf, plaintext);
    }

    #[test]
    fn test_not_encrypted() {
        assert!(!is_encrypted_extension("image.png"));
        assert!(!is_encrypted_extension("model.pac"));
        assert!(!is_encrypted_extension("archive.paz"));
        assert!(!is_encrypted_extension("data.bin"));
        assert!(!is_encrypted_extension("noext"));
    }

    // ── Helper ──

    /// Convert a hex string to bytes (test utility).
    fn hex_to_bytes(hex: &str) -> Vec<u8> {
        (0..hex.len())
            .step_by(2)
            .map(|i| u8::from_str_radix(&hex[i..i + 2], 16).unwrap())
            .collect()
    }
}
