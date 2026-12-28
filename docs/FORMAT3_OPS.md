# Format 3 (`.field.json`) operations — mod author reference

CDUMM applies Format 3 mods by name (entry + field), not raw byte offsets.
A mod declares a `target` (the `.pabgb` table it edits) and a list of
`intents`. This document covers every operation CDUMM supports and its
exact JSON shape.

Every reshaping operation is **safe by construction**: it is append-only or
a full rebuild, and CDUMM re-decodes the result and verifies it before
committing. If an operation can't be applied safely it is **skipped with a
reason** (shown after apply) — it never corrupts the table.

Fields you edit must be **verified** for that table (CDUMM proves a field's
byte offset against real record data before allowing writes). Unverified
fields render as `(unverified)` in the Game Data tab and are refused.

> **Game 2.06+ (`KEY_ORDINAL`):** On game 2.06 and later (where `.pabgh`
> holds record names and sizes and each `.pabgb` / `.staticinfobody` record
> opens with `[key][u32 ordinal]`), Format 3 intents on the tables pinned in
> `schemas/layouts/writable/` (`2.06.json`, `2.06.1.json`, `2.07.json`,
> `2.07.01.json`, `2.07.02.json`, each checked against every table's exact
> SHA-256 and class-spec hash) go through `cdumm.engine.format3_207` and the
> record codec `table_codec_206`. From 3.17.30 that covers `set` at any depth,
> `add`, `scale`, the list ops, `clone_record`, `new_record` and
> `delete_record`, and values that change a record's size. A table is written
> only when every record decodes to exactly its span and the rebuilt table
> verifies; a table that changed size can only be served by the runtime plugin
> route, because the in-place route keeps every file's size. The dedicated
> pre-2.04 writers still refuse 2.06+ bytes.

---

## `set` — change a field

The default. Change one field on one record, located by `entry` name (and
optionally numeric `key`).

```json
{ "entry": "Hwando", "key": 1000080, "field": "_itemTier", "new": 5 }
```

`op` may be omitted — `set` is implied.

### Conditions

A condition's checks are set as a tree, at
`cond_data_list[n].cond_a.tree` or `.cond_b.tree` in `interactioninfo` and at
`faction_state_data.player_condition_info.tree` in `questinfo`. `.left`,
`.right` and `.child` after it name one part of the tree.

```json
{ "entry": "Gimmick_PickUp_Thief", "key": 1000034,
  "field": "cond_data_list[3].cond_a.tree",
  "new": { "case": "BinaryOpA",
    "left": { "case": "ConditionData", "data": {
      "base": { "tag": 11 },
      "option_block": { "option_present": 0, "option_data": null },
      "variant": { "type": "ConditionData_CheckEquipItem",
                   "body": { "f0": 1000806, "f1": 65535 } } } },
    "right": { "case": "ConditionData", "data": { "...": "..." } } } }
```

- `BinaryOpA` is "or", `BinaryOpB` is "and", `UnaryOp` (with a `child`) is
  "not".
- The checks CDUMM can write are `CheckEquipItem` (11), `CheckTribe` (14),
  `CheckKnowledge` (36), `CompleteQuest` (70), `CompleteMission` (72),
  `CheckMaritalState` (486) and `IsMarriageable` (487). Any other is refused.
- The new tree must keep at least one check the game has at that place, with
  the same values. If it keeps none, the mod was made for another entry or
  another game version, and the change is refused.
- Each mod changes the game's own condition. When two mods change the same
  part of one, or one changes the whole and the other a part, the mod with
  the higher priority is used and the other's changes to that condition are
  left out; Apply says so. Changes to separate parts (`.left` and `.right`)
  are both used.
- Checks of the game that the new condition no longer has are listed in a
  note after Apply.
- In these places a condition can't be removed (`cond_a` set to null or 0),
  and entries of the game's `cond_data_list` can't be removed or replaced as
  a whole: the mod doesn't say which condition it means.

---

## `match` — batch edit

Apply one change to **every record that meets all the conditions**, instead
of naming a single record.

```json
{ "target": "iteminfo.pabgb",
  "intents": [
    { "match": { "max_stack_count": { "$gt": 1, "$lte": 99 } },
      "field": "max_stack_count", "new": 999 } ] }
```

A condition is a field and what it has to hold:

| Written | Holds when the field |
|---|---|
| `"max_stack_count": 1` | is 1 |
| `"max_stack_count": [1, 5]` | is one of these (for a list field: is this list) |
| `"max_stack_count": {"$gt": 1, "$lte": 99}` | meets every test in the object |

| Test | |
|---|---|
| `$eq`, `$ne` | equal, not equal |
| `$in`, `$nin` | one of the values, none of them (for a list field: one of these lists, so `[[164], [66]]`; for an element of it, use `$contains` or `$ncontains`) |
| `$gt`, `$gte`, `$lt`, `$lte` | more than, at least, less than, at most (numbers) |
| `$contains`, `$ncontains` | a text with these letters in it, or a list with this element; or without |
| `$and`, `$or` | a list of tests, or, in place of a field, of whole conditions |

- A field can be any name a `set` takes, with its path:
  `"child_interaction_info_list[0]"` in `interactioninfo`,
  `"list[0].raw_40"` in `dropsetinfo`. `list[]` is any element of a list.
  `key` and `string_key` (also `_key`, `_name`) are the record's own.
- An `interactioninfo` or `questinfo` condition (`.tree`, see above) can't be
  matched, only set.
- A record without the optional part a path goes through, or with a shorter
  list than the position asked for, doesn't match, also not `$ne`. Nor does
  one that holds another kind of value there, without a member of that name.
- A test, a value (such as `null`), or a field CDUMM can't read is a refusal
  that names it. It never
  counts as "no record matched", unless the other conditions already rule
  every record out.
- Of some numbers the game's layout says only how many bytes they have, not
  whether they are whole numbers or floating-point ones. Write `1.0` for a
  floating-point one. A plain `1` where the game holds 1.0 is refused, because
  CDUMM can't tell which of the two you mean. The same goes for a number in a
  list.
- Nor does the layout say of some numbers whether they can be negative.
  Write the number you mean, `-5`: `-5` equals what the game holds for -5.
  For `$gt`, `$gte`, `$lt` and `$lte` CDUMM goes by the values the table
  holds in that field. Where those don't tell, a size test is refused when
  its answer depends on it. Mission keys such as 4294964237 are large
  numbers, not negative ones.
- A `match` that picks no record does nothing, and the Apply says so.
- Every condition is read from **the game's own values**, before any mod's
  change. So the changes of one mod to one list, each with the same `match`,
  all see the list the author saw.
- When a mod makes several changes to one list with a `match` on that
  list's contents and one of them can't be made, none of them is: a list is
  never left half moved.
- **With the DLC**, the game reads the DLC's own copy of the tables, whose
  records can hold other values. The conditions are read again there: a
  change goes to the records the DLC's copy matches, the ones only the DLC
  has among them, and a match on nested values may pick a record in one of
  the two and not in the other. CDUMM refuses a change the DLC's copy
  can't take, rather than have it work in one table only.
- Each match becomes one ordinary change per record, so it composes with
  everything else.

### Every element of a list: `[*]`

`[*]` in a `field` changes every element of a list, in one record or in all
the ones a `match` picks. With `where`, only the elements that hold these
values:

```json
{ "target": "dropsetinfo.pabgb",
  "intents": [
    { "match": { "list[0].raw_40": { "$gte": 5 } },
      "field": "list[*].raw_40", "op": "scale", "factor": 2 },
    { "entry": "DropSet_Faction_Graymane", "key": 175001,
      "field": "list[*].raw_40", "op": "scale", "factor": 5,
      "where": { "raw_at_120": 103 } } ] }
```

- The elements are the game's own and the ones the mod itself added before.
  What another mod adds stays as that mod gives it, and Apply says so.
- `where` is read from the list as the mod sees it: the game's values with
  the mod's own changes, not with another mod's.
- **With the DLC**, `[*]` is every element of each table's own list, so it
  also reaches the elements only the DLC's copy has.
- When `where` picks no element, the change does nothing, and Apply says so.

---

## `clone_record` — copy a record (make a variant)

Deep-copy an existing record to a **new key** (and optional new name), then
patch a few fields on the copy. This is the standard way to make an item or
gear variant.

```json
{
  "op": "clone_record",
  "source_key": 1000080,
  "new_key": 1000090,
  "new_name": "Hwando+",
  "patches": [ { "field": "_itemTier", "new": 5 } ]
}
```

- `new_key` must be unused and fit the table's key width; a collision is
  refused.
- The copy is byte-identical to the source except your patches.
- Patches target **verified scalar fields** (same rule as `set`), and on
  `iteminfo` also **`gear_stat[...]`** — so you can clone a weapon or piece
  of armour and change its damage/defense on the copy:

```json
{
  "op": "clone_record",
  "source_key": 50003,
  "new_key": 50003001,
  "new_name": "Sharpened Blade",
  "patches": [ { "field": "gear_stat[1000000]", "new": 999999 } ]
}
```

  A `gear_stat[...]` edit is a byte-exact same-width overwrite of the stat
  in the copy; editing a stat the item doesn't carry is a clean no-op.

- In `npcfriendlyinfo` the key is made of the record's two characters:
  `_fromCharacterInfo` x 4294967296 + `_toCharacterInfo`. A copy needs the
  key of its own pair, and an existing record's characters can't be changed;
  anything else is refused with the key to use.

---

## `new_record` — build from a template

Create a record based on an existing one. Provide a `source_key` (or
`template_key`) to copy from, plus `new_key`, an optional `new_name`, and
`patches`. This routes through the same engine as `clone_record`.

```json
{
  "op": "new_record",
  "template_key": 1000080,
  "new_key": 1000091,
  "new_name": "Custom Blade",
  "patches": [ { "field": "_itemTier", "new": 3 } ]
}
```

### A record given whole

Without a `source_key`, the record is built from its fields alone. `template`
is then an object that gives all of them. Its `key` is the new record's own
key and `string_key` its name:

```json
{
  "op": "new_record",
  "new_key": 199590101,
  "template": {
    "key": 199590101,
    "string_key": "My_New_Drops",
    "is_blocked": 0,
    "is_equal_percent": 0,
    "drop_roll_type": 0,
    "nee_slot_count": 0,
    "drop_tag_name_hash": 0,
    "drop_roll_count": 0,
    "need_weight": 0,
    "total_drop_rate": 1000000,
    "roll_dice_skip_rate": 0,
    "drop_condition_string": 3938836851,
    "original_string": "",
    "list": [
      {
        "dispatch_tag": 0, "variant": { "lookup": 1000050, "tag": 0 },
        "raw_at_120": 1000050, "lookup_4": null, "lookup_6": null,
        "lookup_8": null, "raw_12": 0, "raw_16": 1000000, "raw_32": 0,
        "raw_40": 1, "raw_48": 2, "raw_56": 65535
      }
    ]
  }
}
```

CDUMM guesses nothing here. It refuses the record and says why when:

- **a field, or a part of one, is missing** or has a name CDUMM can't place.
  Names are the layout's (`_isBlocked`) or DMM's (`is_blocked`). Where the
  game itself misspells a word, both spellings work: `complete_description` is
  its `_complteDescription`, `need_slot_count` its `_neeSlotCount`. Only a field
  that has one value on every record of the game's table may be left out:
  that value is written, and the Apply says so. Other mods' changes don't
  count: a field varies even if a mod deletes the record that differs.
- **the name is missing** in a table where every record has one of its own.
  It goes in `string_key`.
- **a value isn't of the field's type.** Where the game holds floating-point
  numbers, write `2.0`, not `2`. Where the game's data doesn't show which kind
  a number is, no value but the ones it holds is taken. A number too large for
  its field, an infinity or a NaN is refused too.
- **the key or the name breaks a rule** that all of the game's records follow.
  In `stringinfo` the key is the hash of `buffer`, in `partprefabdyeslotinfo`
  the hash of `mesh_file_name` (and the name is the mesh file's, without the
  folder and `.pac`), in `skill` it is the `skill_group_key`, and in tables
  such as `tribeinfo` the hash of the lower-case name.
- **the key is taken**, in the table or in a DLC copy of it.
- **it holds a condition** (`lookup_4` and the like, other than `null`).
  CDUMM can't write those yet. Copy a record that has the condition instead.
- **it breaks what the table's records have in common**: a drop set's
  `total_drop_rate` is the sum of its drops' rates, a shop's rows each have a
  save slot (`raw_e`) of their own, and a text with `index` 0 is empty
  (`{ "category": 0, "index": 0, "default": "" }`), as any other text is its
  own `index`.

Some tables take no such record at all, because they have too few records or
keys CDUMM doesn't understand (`gamestartinfo`, `keymap`, `aieventtableinfo`,
...). There, and wherever one of the game's records is close to what you
want, use `source_key` with `patches`: it is shorter and keeps working when a
field is added to the table.

---

## `delete_record` — remove a record

Remove a record by key. CDUMM rebuilds the table body from the survivors and
reindexes the companion `.pabgh`.

```json
{ "op": "delete_record", "key": 1000090 }
```

> Byte-safety only: CDUMM guarantees the table stays well-formed, **not**
> that the game is happy with a record other tables still reference. Delete
> records you added, or ones nothing else points at.

---

## `array_append` — add one element to a list

Append a single element to a list field without rewriting the whole list.

```json
{
  "op": "array_append",
  "entry": "DropSet_Faction_Graymane",
  "key": 175001,
  "field": "drops",
  "new": { "flag": 1, "item_key": 1000080, "rates": 5000 }
}
```

A drop's two amounts are `min_value` and `max_value`, in the game's own
meaning and order, here and in a `set` of `drops`. The older keys
`max_amt` and `min_amt` still work and write what they always did, but
their names are the wrong way round: `max_amt` sets the minimum and
`min_amt` the maximum. A drop that mixes the two pairs is refused, and the
log says why. An amount you leave out is written as 0.

Supported today for list fields whose format CDUMM can round-trip
byte-exact, so existing elements are never disturbed:

| Table          | Field |
|----------------|-------|
| `dropsetinfo`  | `drops` |
| `iteminfo`     | any **nested list path** (e.g. `drop_default_data.add_socket_material_item_list`) |

On `iteminfo`, an `array_append` is expanded to a `set` of
`current_list + [element]` and applied through the byte-exact whole-table
writer, so exactly one record grows and its `.pabgh` index is rebuilt —
nothing else moves. The path must point at a list; a bare scalar field is
refused with a note. `array_append` also composes with `match`, so you can
append one element to **every** record matching a selector (e.g. add a
socket-material entry to every item with `drop_default_data.use_socket == 1`)
in a single intent.

Example — add one socket-material entry to a specific item:

```json
{
  "op": "array_append",
  "entry": "Some_Helm",
  "key": 14510,
  "field": "drop_default_data.add_socket_material_item_list",
  "new": { "item": 1000080, "value": 5000 }
}
```

A new shop row (`storeinfo`, `stock_data_list`) may have `is_restore_item` 1.
The game allows one such row per item in all of its shops together and refuses
to load them when an item has two. So where the item has one already (the
game's own, or one another mod added first), the row is written as a normal
one (0) and the Apply says so. The mark of a row the shop already has can only
be cleared, by a `set` of that row's `is_restore_item` to 0. A mod that gives
such a row whole (a `set` of the whole list, or a `list_set` with a `value`)
leaves the mark as it was, and the Apply says so if the mod gave the other one.
When an Apply changes a shop's rows, CDUMM works out its `has_restore_item`
itself, like the two row counts: 1 if a row has the mark, else 0.
A copy (`clone_record`) of a shop that has restore rows is refused for the same
reason.

For any list field CDUMM can't yet round-trip byte-exact, `array_append`
is skipped with a note to use a `set` intent whose value is the **full new
list** (the current items plus your addition).

---

## Rows of `partprefabtable.pappt` — add character parts

A mod that adds an outfit also names its new prefabs in
`character/bin__/partprefabtable.pappt`. That is an archive file, not a data
table, and CDUMM adds rows to its main list, `primary`:

```json
{
  "file": "partprefabtable.pappt",
  "intents": [{
    "op": "list_append",
    "field": "primary",
    "new": {
      "key_a": "my_boot_0001",
      "key_b": "1_pc/02_phw/armor/12_foot",
      "key_c": "",
      "bool_flag": 1,
      "asset_id": "",
      "flag": 0,
      "children": [ { "sub_key": "Foot", "sub_flag": 1 } ]
    }
  }]
}
```

- `list_append`, `array_append` and `append` take one row, `list_extend` a
  list of rows, `list_union` either. The row's seven members, and a child's
  two, must all be there and no others.
- Texts are plain ASCII of at most 254 characters. `key_a` and `key_b` can't
  be empty. `bool_flag` is 1, `flag` and `sub_flag` are 0 or 1: the game's
  own rows hold nothing else. Children are at most 255 different parts.
- `key_a` names the row. One that is there already with the same values is
  nothing to do; with other values it is refused, because CDUMM changes no
  row of the game. When two mods add one `key_a` with other values, the row
  of the mod with the higher priority is used, and the Apply names both.
- New rows go at the end of the list. The game's own rows lie in the order
  of two walks through their folders, and its data doesn't show which of
  the two a new row would belong to, so none of the game's rows is moved.
- When a mod installs the whole file, the rows are added to that copy. If
  it can't be read, the rows are refused and the message names that mod.
- The file grows, so this needs the runtime plugin route. An in-place
  install leaves the rows out and says so; the mod's other changes still
  install. Changing or
  removing rows, the file's second list and the DLC's own
  `partprefabtable_dlc_01.pappt` aren't supported.
- Mods made for earlier versions of the game name a part `CD_Hand`; the game
  now says `Hand`. At Apply CDUMM puts such a name right in the row and in
  the mod's `.prefab`, when the game has the name without `CD_` and not the
  one with it, and says so (an in-place install leaves the names as they
  are). Use today's names in a new mod: they must be the
  same in the row and in the prefab.

---

## Multiple targets

A single mod file may edit several tables via a `targets` array; each entry
has its own `target` + `intents` and follows all the rules above.

## What happens on apply

CDUMM reports, per mod, how many intents applied and how many were skipped
and why (in the post-apply message and the log). A skipped intent is never a
partial write — it's all-or-nothing per operation.
