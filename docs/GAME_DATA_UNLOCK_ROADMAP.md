# Game-Data Unlock — Status & Roadmap

How to let CDUMM mod more of Crimson Desert's `.pabgb` data tables by field
name (the Format 3 flow). Contributor-facing: records the blocker, what's
been done, what's been *ruled out*, and the two paths that remain — so
nobody re-derives it.

**Last updated: 2026-12-02 (game 2.06 / build 26949954; original 1.13 investigation notes preserved below).**

---

## 1. Where we actually are

The original blocker (recovering read order and field widths from the Windows
executable via `tools/extract_field_order_win.py` + `tools/derive_table_layout.py`
and verifying every table against 100% exact record tiling) has been solved across
three generations of game-data framing:

| Game build / framing | Readable (100% exact tiling) | Writable (Format 3) |
|---|---|---|
| **Pre-2.04** (`KEY_FIRST`, `.pabgb` / `.staticinfobody`) | **55** tables decoded record-by-record | Dedicated writers + `_verified_fields` in `schemas/pabgb_type_overrides.json` (items, characters, buffs, dropsets, skills, stores, NPC dyers, dye color groups, strings, mounts, terrain, stages, regions, wanted) |
| **Game 2.04.08** (`NAME_FIRST`, `schemas/layouts/2.04.08.json`) | **137 / 137** tables | Read-only (unverified); archive installation on 2.04+ tracked in `#458` |
| **Game 2.06** (`KEY_ORDINAL`, `schemas/layouts/2.06.json`) | **135 / 135** base tables (+ 71 DLC copies; 2.06 removed `detectdetailinfo` and `frameeventattrgroupinfo`) | **135 / 135** pinned base tables in `schemas/layouts/writable/2.06.json` (and in `2.06.1.json` for game 2.06.1, plus their 71 dlc_01 copies for the runtime route's DLC mirror) via `cdumm.engine.format3_206` (**same-size top-level `set` writes only** — fixed-width scalars and same-byte-length strings; dedicated-writer ops like list edits, record growth, and nested paths remain pre-2.04 only; archive installation still tracked in `#458`) |
| **Game 2.07.02 / 2.07.03** (`KEY_ORDINAL`, `schemas/layouts/2.07.json` and `2.07.02.json`) | **136 / 136** base tables, their 71 pinned dlc_01 copies, and the **5** tables only dlc_01 has | the same tables, in `schemas/layouts/writable/2.07.02.json` (the DLC-only ones through the runtime plugin); see [FORMAT3_OPS.md](FORMAT3_OPS.md) |

### Historical baseline (2026-07-11, game build 1.13)

When this roadmap was first written on game 1.13 (134 `.pabgb` tables shipped):

| | tables |
|---|---|
| **Full decode + edit** (native writer and/or hand-RE'd `_ordered_fields`) | **13** |
| Schema exists, but in **memory order** → lands on the wrong bytes | 82 |
| No schema at all | 41 |

The 13: `iteminfo`, `characterinfo`, `dropsetinfo`, `equipslotinfo`,
`multichangeinfo`, `skill`, `storeinfo`, `stringinfo`, `fieldinfo`,
`stageinfo`, `regioninfo`, `vehicleinfo`, `wantedinfo`.

**`iteminfo` is done** (this is the part of the old roadmap that was most
stale — it used to say "43 of 113 fields on 1.12"):

- all 6508 records decode on 1.13, 0 opaque, byte-exact round-trip
- all 3151 equipment records decode (they were silently desynced — see
  `iteminfo_native_parser`, the SubItem-tag-17 + `_enchantDataList` fix)
- gear stats (armour/weapon) are readable **and** writable
- the semantic walker reaches 110 of 113 fields (was 11)

---

## 2. The blocker, stated precisely

`schemas/pabgb_complete_schema.json` lists each table's fields **sorted by
the field descriptor's memory address in the exe**, not by on-disk
serialization order. Walk it and you read the wrong bytes — `mercenaryinfo`
booleans decode to the ASCII of "mer**cenary**"; `relationinfo` reads the
high halves of floats.

Two things worth knowing, both established 2026-07-11:

**(a) The order was destroyed by the dump, not by the game.** All 347 types
in the schema are sorted by address `s`. The extractor sorted them. So this
is an *extraction* problem, not an RE-from-scratch problem.

**(b) There is no cheap rule to recover it.** Tested, on the 7 tables where
both the schema order and a verified file order are known: sorting by `s`
(address), by `fn` (function pointer), by `stream`, and the raw schema list
order — **none** reproduces file order on any table.

> Beware a tempting false positive here: sorting by `fn` *appears* to work
> if you sort a list that is already in file order — `fn` is near-constant,
> so a stable sort returns the input unchanged. It is a tautology. Sort the
> *schema* order and compare; it fails.

A rule that is right for 90% of fields is worse than no rule: it silently
writes the other 10% to the wrong bytes.

---

## 3. What the wider ecosystem has (researched 2026-07-11)

Every public tool was checked, with its licence. **None solves this.**

| project | licence | what it does with `.pabgb` |
|---|---|---|
| [LukeFZ/pycrimson](https://github.com/LukeFZ/pycrimson) | **MIT** | Raw bytes only — slices rows by offset, returns `dict[offset → bytes]`. Its own notes call pabgb *"raw table entries"*. **No field decode.** |
| [hzeemr/crimsonforge](https://github.com/hzeemr/crimsonforge) | **MIT** | Heuristic guesser: walks 4 bytes at a time guessing u32/f32/string. **No field names, no struct/array awareness.** Fine for viewing; unsafe to write with. |
| [NattKh/CrimsonDesertModdingTools](https://github.com/NattKh/CrimsonDesertModdingTools) | **NONE** (all rights reserved) | **Has real reader-order parsers** (`parsers/*.py`) — the thing we need. Cannot be used. |
| exodiaprivate-eng/dmm-parser | CDMTL | Explicitly prohibits use by a competing mod manager. **Do not read, do not port.** |

**The finding that matters:** LukeFZ — a serious reverse engineer — hit the
*exact same wall* and did not attempt field decode. That is independent
confirmation the schema genuinely is not in the shipped data files.

### Confirmed: the schema is not in the assets

The game's other formats (`prefab`, `paseq`, `pae`, `parg`, `pasg`,
`meshinfo`, `paa_metabin`, `palevel`) **are** reflection-serialised: each
carries a type table of `{type name → ORDERED property list}` — exactly the
shape we want.

Tested: harvested the type tables from a sample of those assets — parsed 36
of 60, yielding 44 distinct types (`SceneObject`, `Material`,
`SkinnedMeshComponent`, …). **0 of our 134 data-table types appear.** The
reflection assets carry scene/render types only. The data-table type
registry exists **only in the exe**.

---

## 4. The two paths that remain

**Path A — get `CrimsonDesertModdingTools` licensed (cheapest by far).**
It already contains reader-order parsers. With a permissive licence we can
auto-generate `_ordered_fields` for many tables at once and verify each
against game data — mechanical, not byte-by-byte.

Status: licence request is **open at issue #1 since April, zero replies**;
the repo hasn't been pushed to in 3 months.

*New leverage:* we are now in live contact with NattKh — we sent a
substantive PR to `CrimsonDesertCommunityItemMapping` (correcting 18 wrong
stat ids and adding the 51 missing ones). That is a far better moment to
ask than a cold issue was.

**Path C — read the game's own type registry (authoritative, version-proof).**
The registry that says which fields, in which order, is in the exe. Read it
and every table's order falls out — no trusting anyone's hand-work.

This path was investigated directly against the installed 1.13 exe
(`bin64/CrimsonDesert.exe`, 344 MB) on 2026-07-11. Findings, all read-only:

**Strongly positive — the metadata is NOT encrypted at rest:**
- Type-name strings are present: `ItemInfo` is referenced 215 times,
  `BuffInfo` 19, `DropSetInfo` etc. all present.
- **105 of 113 ItemInfo field-name strings are present as plain ASCII** in
  the exe. (The 8 absent are the synthetic `_unk_*` names CDUMM invented,
  not real game strings.) So the packer protects the *code*, not the
  reflection strings.
- The PE maps cleanly (image base `0x140000000`, normal section table), so
  VA→file-offset resolution works.

**Two shortcuts that were tried and DON'T work (recorded so they aren't
retried):**
- *Replaying the old schema's addresses.* `pabgb_complete_schema.json`
  carries an `s` (address) per field. On the current build those addresses
  are **stale** — they resolve to unrelated Havok class metadata
  (`hkClassEnum`, `declaredEnums`, `inertiaTensor`), not ItemInfo
  descriptors. The dump is from an older build; the addresses drifted. You
  cannot statically walk "at address `s`" on the live game.
- *Assuming it's Havok reflection.* The stale pointers landing in Havok data
  made this look plausible, but the counts refute it: `hkClassMember`
  appears **once**, `hkClass` five times — nowhere near enough to describe
  ~322 tables. The pabgb registry is Pearl Abyss's **own** system (matching
  pycrimson's custom `ReflectionType`/`ReflectionProperty`, not `hkClass`).

**So the reliable form of Path C is a live reader-order hook, not static
walking.** When the game loads a `.pabgb`, its per-type transfer function
reads the fields in serialization order. An injected ASI that hooks that
function and logs the call sequence observes the ground-truth order
directly — for every table, on whatever build is running, with no dependence
on a drifting static layout. This is aligned with how CD RE already has to
be done (the exe is packed; live-memory capture is the established method).

pycrimson (MIT) still helps: it documents the shape the transfer produces —
`ReflectionType{ name, properties[] }` /
`ReflectionProperty{ name, type_name, type, fixed_size, flags }` with an
ordered property list — so we know what a correct dump should look like.

Effort: real, multi-session (build the ASI, find the transfer/reader
dispatch signature, capture, verify). But it is the only path that is
**authoritative and survives patches**, and the metadata being unencrypted
means the packer is not a blocker.

**Path C′ — the unstripped macOS binary (newly found, likely the easiest
of all).** NattKh's `PABGB_DECODE_PROCESS.md` (in the **MPL-2.0** SAVE-EDITOR
repo — the *method* is licensed and citable, even though his tool code is
not) documents exactly how the field order was recovered, and the key
ingredient is not the Windows exe at all:

> "The Mac binary (`CrimsonDesert_Steam-*`) has unstripped symbols with
> error strings in Korean: `<Class>의 _<field>를 읽어들이는데 실패했다`
> (= 'Failed to read _<field> of <Class>'). These appear in the EXACT read
> order."

So on the **macOS** build, a per-class regex over the error strings yields
the field names *in serialization order* — no disassembly, no live process,
no packer. That is dramatically cheaper than Path C's ASI hook.

Tested whether the same shortcut works on the **Windows** exe we already
have (2026-07-11): the Korean error-string machinery is present (4362
"read", 5309 "fail" strings) and 105/113 ItemInfo field names are present —
but the names are **not** laid out in order (longest ordered, packed run =
2 fields). They're pointer-referenced from descriptor structs, so on Windows
the string table alone is not enough.

**Update (2026-08-10) — Windows works too, and it did not need IDA.**
`tools/extract_field_order_win.py` orders fields by the *code* that
references each string rather than by the string table, and reproduces
ItemInfo's verified order exactly on all **101** fields it shares with the
shipped schema. It is a scripted `capstone` sweep, not an interactive RE
session. Two things had to be right:

* each field's error string has exactly one rip-relative `lea` xref, and all
  of a class's xrefs sit inside one densely packed deserializer
  (CharacterInfo: 190 xrefs across 9.3 KB, no gap above 512 bytes);
* ordering must key on the **hot-path branch reaching the error block**, not
  the `lea`'s own address — conditionally read fields get their error block
  outlined to the end of the function, and the address sort silently drops
  them to the end of the table.

So the earlier conclusion was too pessimistic about Windows, but right about
one thing: this is not a regex. See `docs/EXTRACT_FIELD_ORDER.md`.

**The Mac binary still buys something the Windows route cannot.** The
Windows method only names fields that *have* an error string — 12 of
ItemInfo's 113 and 9 of CharacterInfo's 164 are never named — so it
corroborates an order and supplies order for unknown tables, but it cannot
be a table's complete `_ordered_fields` by itself. If the macOS build is
obtainable it remains the better artifact; it is no longer a prerequisite.

Concrete next step for this path: obtain the macOS build of Crimson Desert
(same game, Steam macOS depot), scan its per-class Korean error strings for
field order, feed the result through the §4a harness (it must reproduce all
7 known tables), then batch-add the tables that verify. This is the single
highest-leverage lead found so far.

The same doc independently confirms details CDUMM already implements — the
pabgh index format detection, and the "#1 gotcha" that hash-lookup fields
read a u32 from file but store a u16 in memory (CDUMM's `pabgh_rewrite`
already handles this). Good corroboration that our own RE is on the right
track.

**Path B — per-table hand-RE (works today, slow, linear).** The
`wantedinfo` method: pick a table, find one field whose value is
independently cross-checkable in-game, verify its offset, add it to
`_ordered_fields` + `verified_fields`, ship. Reliable, but one table at a
time — and hand-RE'd layouts break on the next patch.

---

## 4a. The prerequisite for ALL of them: a verification harness — BUILT

"Who's to say the rest works?" is the right question — and it is what sank
naive trust in the community stat mapping (18 of 24 entries wrong, all
flagged `verified`). The answer is not to trust any source, but to make
every source **prove itself against ground truth we already hold.**

**Status: shipped** — `cdumm.engine.schema_verify`, tests in
`tests/test_schema_verify.py`.

CDUMM has **7 tables with a hand-verified `_ordered_fields`** (ItemInfo,
VehicleInfo, FieldInfo, StageInfo, RegionInfo, CharacterInfo, WantedInfo).
`verify_order_source(candidate)` takes a `{table: [field, ...]}` mapping —
what Path A's parsers or a Path C dump would produce — and checks it two
ways per table:

1. **Order identity** — the candidate's order must equal the verified
   order exactly. This is the workhorse: it catches a scramble, a missing
   or extra field, or a single misplaced field.
2. **Fixture decode score** — where a committed fixture exists (ItemInfo,
   via `vanilla113`), the candidate order is used to *walk the 6508 real
   records*. This anchors our own ground truth to real bytes ("verified"
   = "decodes real data", not "asserted") and flags gross corruption.

The two are complementary and the tests prove it: ground truth passes 7/7;
a scrambled order is rejected by **both** gates (identity mismatch **and**
median fields decoded drops from 11 to 4); a single adjacent swap is caught
by identity (its honest blind spot — same-width swaps upstream of the
walker stall decode to the same byte count — is pinned as a test, so the
division of labour is explicit).

A source that fails either gate on any covered table is rejected. One that
passes all it covers is `trustworthy` on those — and even then each new
table stays gated to `verified_fields` before its fields become writable.

> The decode score sharpens automatically as the walker reaches deeper.
> On this branch it stalls at ~11 of 113 ItemInfo fields (pre-#276); once
> #276's walker fixes land (110/113) the byte check gets far more
> discriminating for free.

---

## 5. Adjacent opportunity (not the pabgb gap, but real)

pycrimson's **reflection parser is MIT and generic** — and CDUMM currently
has *zero* support for the reflection-serialised formats: `prefab` (47,343
assets), `paseq` (4,688), `palevel`, `meshinfo`, `paa_metabin`, `pae`.

That is an entire modding surface (scenes, sequences, levels, materials)
that is *self-describing* — no schema RE needed, the field names and order
are in the file. If we want breadth rather than depth, this is the cheapest
big win available, and the licence is clean (MIT, with attribution).

---

## 6. Rules

- **Never ship an unverified or partial table schema.** A wrong offset
  silently writes to the wrong bytes. The `verified_fields` gate exists to
  keep unproven fields un-writable — an unproven field is *refused*, not
  guessed.
- Hand-RE'd layouts rot on the next patch. Paths A and C are the durable
  fixes; Path B is a stopgap.
- Keep `schemas/NOTICE` and the `_meta` provenance in
  `pabgb_type_overrides.json` accurate for anything ported from NattKh
  (MPL-2.0), Potter420/crimson-rs (MIT), or LukeFZ/pycrimson (MIT).
- `exodiaprivate-eng/dmm-parser` is CDMTL-licensed and explicitly targets
  competing mod managers. Do not read it, do not port from it, do not
  derive parity from it. Everything in CDUMM is our own RE.

---

## 7. Next steps

- [x] **Verification harness (§4a) — DONE.** `cdumm.engine.schema_verify`
      + `tests/test_schema_verify.py`. Any order source now runs through
      `verify_order_source` before it is trusted. This was the answer to
      "who's to say the rest works."
- [x] **Path C′ on the WINDOWS exe — DONE, partially.**
      `tools/extract_field_order_win.py` recovers read order from the exe we
      already have, by xref position rather than string-table position, and
      reproduces ItemInfo's verified order on all 101 shared fields. Covers
      only fields that have an error string, so it corroborates an order
      rather than replacing one. §4a gained
      `verify_order_source_relative` to judge such a source honestly.
- [x] **Static width + layout derivation on Windows — DONE.**
      `tools/derive_table_layout.py` builds on `extract_field_order_win.py`
      to derive field widths, sub-readers, and count-prefixed list shapes
      from the Windows executable and prove them by 100% exact tiling. This
      unlocked 55 pre-2.04 tables, 137/137 game 2.04.08 tables
      (`schemas/layouts/2.04.08.json`), and 135/135 game 2.06 base tables
      (`schemas/layouts/2.06.json`), with all 135 pinned for same-size top-level
      `set` writes in `schemas/layouts/writable/2.06.json` (and in
      `2.06.1.json` for game 2.06.1).
- [ ] **Value verification & archive install on 2.04+ / 2.06 (#458).**
      Tiling proves record structure and field positions, not semantics;
      dedicated list/growth/nested writers and archive/overlay installation on
      game 2.04+ remain in progress under `#458`.
- [ ] **Settle the four disagreements the byte oracle cannot referee.**
      Where the Windows order disagrees with a verified one (CharacterInfo,
      StageInfo, RegionInfo, WantedInfo) `decode_score` scores both
      identically — it counts bytes consumed, so any width-preserving
      rearrangement is invisible to it. Splicing the extracted CharacterInfo
      order into the verified one leaves both at 14/14 fields on 100% of
      records. These need `value_agreement`, not more disassembly, and until
      then they are open questions rather than conflicts.
- [ ] **Path C (ASI reader-order hook)** stays the durable, version-proof
      fallback for whatever the Mac scan can't resolve. The reflection
      metadata is unencrypted in the exe (§4); the live hook observes
      ground-truth order and survives patches. (Static replay of the old
      schema addresses is out — they've drifted.)
- [ ] **Path A in parallel, as the cheap interim:** bump
      `CrimsonDesertModdingTools` issue #1 on the back of the
      community-mapping PR. If it gets licensed, its parsers go straight
      through the §4a harness — no blind trust. Good contact exists now.
- [ ] Adjacent: evaluate MIT-licensed reflection support for `prefab` /
      `paseq` / `palevel` — a whole new moddable surface with no schema
      problem (§5).
- [ ] Housekeeping: the semantic walker is still broken on CD 1.10 (64 of
      113 fields, never reaches `_cooltime`) — documented and pinned, not
      fixed.

> Provenance of §4/§4a: read-only inspection of the installed 1.13 exe on
> 2026-07-11 (string presence, PE section map, descriptor bytes at the
> schema's `s` addresses, Havok-fingerprint counts). No code was extracted
> from the exe; only its own metadata was measured to scope the work.
