# Maps of older table versions

A byte patch names offsets and the bytes the author saw there. When all of
them match the installed table, the mod may still have been made for an
earlier game version, because most bytes sit at the same offsets in both. A
change or two would then land on another value. CDUMM refuses such a mod
(`R-UNHELD`) unless it can rule every earlier version out.

`schemas/older/<policy>.zip` lets it do that with no copy of the older
tables. For each table, and each earlier version of it that a write policy
pins, it says at which offsets the bytes differ from the current table's. If
one change's original covers a byte that differs, the earlier version can't
hold that original there, so the mod wasn't made for it.

- The file holds offsets, lengths and SHA-256 digests, no game data. The
  format is described in `src/cdumm/engine/older_tables.py`.
- A map counts only when the installed table has exactly the SHA-256 it was
  made against. With another build, a changed table or a damaged file,
  nothing is ruled out and the mod is refused.
- Only changes placed by a plain `offset` count. One placed by `entry` or
  `record_key` follows its record, which may sit elsewhere in the earlier
  version.
- The maps are exact, and the Windows and macOS tables are the same bytes.

## For a new game version

1. Add the version's write policy to `schemas/layouts/writable/`.
2. If no table changed, stop here: the current file still fits.
3. Otherwise run the generator with an unmodified copy of every game version
   the policies pin. It reads the copies only, and stops at a table whose
   SHA-256 no policy pins.

   ```
   python tools/derive_older_table_maps.py <copy> <copy> ... --out schemas/older/<newest policy>.zip
   ```

4. Delete the previous file and commit the new one. The same copies and the
   same `bsdiff4` release give the same file.

`--check <file>` compares a file with the copies, byte for byte.
`tests/test_older_tables.py` fails when a pinned version has no map.
`tests/test_older_tables_game.py` compares the maps with real tables when
`CDUMM_GAME_DIR` and `CDUMM_SOURCE_BANK` are set.
