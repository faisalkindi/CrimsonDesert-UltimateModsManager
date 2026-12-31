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

A signed 64-bit value below 0 may be written without its sign
(`18446744073709551615` for `-1`), as some tools export it, where a change
writes it. In `where`, and below -9007199254740992, it needs the minus sign, and
any other number too large for the value is refused. A value with a type
in front, such as `default_sub_item` in `iteminfo`, can be set to a type that
holds nothing: `{ "type_id": 18, "value": null }`.

### Texts

A record holds a text (an interaction's or an item's name, say) as a category,
an index, and the index once more as `default`. The words are in the game's
string tables, under that index. For new words, give the record an index no
string of the game has, and put the words in `default`:

```json
{ "op": "clone_record", "source_key": 1000350, "new_key": 3000000001,
  "new_name": "My_Pet_Bear", "patches": [
    { "path": "interaction_name.index", "new": 12884901892294967392 },
    { "path": "interaction_name.default", "new": "Pet the bear" } ] }
```

CDUMM writes the index into the record and adds the words to the string table of
the category, in every language. Only `default` works this way, and so do words
given for the whole text (`"interaction_name": "Pet the bear"`): a `text` member,
and a record given as bytes, are written as they are. The words count as English.
To give words for another language too, ship them as strings with the same index
and category (a `localizationstring_<lang>.paloc` target): that language shows
them, and the others show the words of the record. When the mod ships an English
string under the index, that one is used and not the record's words. Words under
an index the game already uses are refused, since other records may show them
too, unless they are the game's own. So are words in a table only a DLC has, and all new words in an in-place
install, which can't make a file longer. A record without a text has category 0,
index 0 and an empty `default`.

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
- The source may be a record only a DLC has (an item of the DLC, say). The copy
  goes into the base table, like any other new record, so groups, shops, drops
  and recipes can name it. It needs the DLC, because it still names what its
  source names; the Apply says so. Without the DLC the copy is refused, and so
  is what names it.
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

## Records given as bytes

Some exports carry a record as the bytes the game keeps it in: `_blob_b64` (a
whole record with its name and key) or, on `gimmickinfo`, `tail._b64` (every
field after `_prefabPath`; in a clone's patch
`{ "path": "tail", "new": { "kind": "Raw", "_b64": "..." } }`).

CDUMM reads the bytes under the current game's layout and compares them with the
game's own record. They stand for that difference, and only the difference is
written. In a list it is found element by element: the elements the mod adds,
takes out, moves or changes. All the others stay, with what other mods change in
them, and so do the ones only the DLC's copy of the record has. An element the
bytes add that the DLC's copy has already isn't put there twice: it takes the
values the bytes give it. Bytes can't take out an element only that copy has: use
`list_remove` with `"dlc": true` in `where`. The bytes of a record only the DLC has are compared
with the DLC's own record and written there. An element is the
game's when its bytes are the same, or when it is about the same thing (the same
item, for a drop). Otherwise the game's element goes and the mod's is a new one.

Several elements of a list can be about the same thing, as the levels of a skill
are. Then the place and the values together tell which is which: an element is the
one it differs from the least, when no other is as near or it stands in the same
place. If that isn't clear, the mod's is a new element, and a note names the mods
whose changes went with the old one.

A new element that comes for one of the game's stands where that one was, also
between elements other mods replaced. When the bytes take out several in a row and
put in more or fewer, the new ones go where those were. The elements two mods add
at the same place stand in the order of the mods.

Where two mods change the same value, the later one counts, as with changes given
by name. When the bytes take out an element other mods changed, put it in another
place, or put their own value in it, a note names each mod whose change is lost,
whichever operation made it (`list_set` too). That holds as well when the mod
makes the same change by name first. No note is written when both mods want the
same.

A later mod's change by name gets such a note when it undoes what an earlier mod's
bytes did: it replaces a value they gave, also one in an element or a part they
put in, takes out what they put in, puts back an element they took out, or puts
one they moved back or somewhere else. (`add` and `scale` build on the value, so
nothing is lost.) A change by name over another mod's change by name gets no such
note.

After a whole list given by name, an element of it is still the game's when it is
about the same thing (told as above), whatever values the list gives it. A later
mod's bytes that take it out, replace it or change it act on it there. An index of
a later mod doesn't find an element the list changed; use `where`. A change to an
element that an earlier mod's bytes took out is refused, and so are bytes that
change a value in a part that an earlier change emptied and another one filled
again: its other values aren't the game's any more.

When the bytes of two mods each put another element in the place of the same one,
the later mod's takes that place and a note names the other mod. If it isn't clear
which new element stands for which, the list keeps those of both, and a note says
so. The later mod's may then stand before or after the earlier one's.

An element two mods add with the same bytes goes in once. Two elements that stand
for two different ones of the game's stay two, however alike the mods make them,
and one that is only added is never taken for one that stands for the game's
(except within one mod, when its bytes and a `list_append` give the same element).

One mod may give the same value by name and in its bytes, under any name the
field has. That is one change, also when the value says which element it is (a
drop's item, a number in a plain list). If the two differ, neither is written.
The same goes, whichever of the two comes first, for an element the bytes change or
put in another place and a `list_remove` by its place in the game's list takes
out. An element the mod adds by name for the one it takes out is then refused too,
for the list would have both. (Bytes that only move an element, and after them a
`list_remove` that takes it out of its new place, are done one after the other.) When both take it out, or a whole list given by
name is the one the bytes make, that is one change too, and the rest of the bytes
is written with it. A whole list that differs from the one in the bytes, in its
elements or their order, is refused together with the bytes. If the bytes leave
that list as the game has it, they say nothing about it and the named list counts.

Bytes that change what an element is about, or move it, put it in anew as a whole,
with all the lists in it. A change by name that came first and took an element out
of such a list would be undone by that. When the bytes lack that element there
too, it is one change. When they still have it, as the game has it or with other
values, neither is written: leave it out of the bytes too, or give the
`list_remove` after them. A list in there that the mod emptied or changed by name
is held against the one in the bytes in the same way. One case is refused although
both agree: a list emptied with `set` `[]` in an element the bytes move, when they
have it empty too. Take its elements out with `list_remove` instead, or leave the
`set` out.

When several elements next to each other are exactly alike and a mod takes one of
them out both by name and in its bytes, two can go, because the bytes don't show
which one it was. Give such a removal only once.

A mod's changes are made in order. A value given by name in something the bytes
take away after it (an element, or a part of the record that can be missing) is
refused with the bytes. So is a change by name that empties such a part when the
bytes change a value in it; a value the mod then gives in it by name is written to
the part as the game has it. When the bytes come first, an index or a `where` looks at
the mod's own list as they left it, whatever other mods took out or put in: a
value given to an element they put in counts, and a `where` for one they took out
finds nothing and is refused alone.

A shop's rows go through the same rules as rows given one by one. A row the shop
has takes the prices, the amount and the threshold that differ from the game's,
and loses its unlock when the mod's row has none. Any other change to such a row,
a new unlock too, is refused. A row the bytes leave out goes, and the others are
added. The place and the save slot of a row stay the shop's own, and a note says
so when the bytes give others. An item the shop has by then on the same side
isn't added twice: the row that is there stays, with its prices, and a note says
so. When another mod took a row out of the shop before, bytes that leave it out
too only get a note, and bytes that change it are refused.

`_buyableStockCount`, `_sellableStockCount` and `_hasRestoreItem` in the bytes act
as when they are given by name. When a change of the Apply adds, takes out or
replaces rows, changes one with `list_set` or in bytes, or changes the side a row
is on, CDUMM counts them itself, in the base table and in the DLC's copy, and a
note says that the value isn't used (none when it is right for the rows of the
same bytes). Otherwise the value is written as given, also when a `set` changes
one row's price by its path.

The bytes are refused when they are another record's, or when they don't fit the
layout of this game version. Then the mod was made for another version and needs
an update by its author.

Bytes made for an older version are **not** always noticed. When the layout of the
table and the types in the record didn't change since, they read like any others,
and what the game itself changed in the record since then looks like a change the
mod makes. It is then written too, and puts the older version's values back. CDUMM
can't see this in the bytes, so the Apply's note for every record given as bytes
says that it may be so. Give fields by name where you can: they keep working
longer and change nothing else.

`match` can compare `tail._b64` too: it holds when the game's own bytes are the
same.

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
  folder and `.pac`; when one of the two is right, CDUMM puts the other
  right), in `skill` it is the `skill_group_key`, and in tables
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

`list_merge` into a list of plain values (`item_info_list` in
`itemgroupinfo`) adds the ones the list doesn't hold, as `list_union` does. In a
list of numbers whose parts have names, such as `dye_color_group_data_list` in
`npcinfo` (`dye_color_group_key` and `dye_target_key`), it needs a `merge_key`
and changes the element that has the same one, as in a list of objects.

A change to a shop whose `entry` names no record at all goes to the shop its
`key` and the row's `lookup_a` both name, and the Apply says so. An `entry`
that is another record's name is refused.

A new shop row, or drop, for an item only the DLC adds goes into the DLC's copy
of the table. Where that copy doesn't have the shop, it gets it: the finished
shop of the base game with the new row on top, because the game puts the
records of a DLC copy in place of the base ones.

- `array_append`, `list_append`, `list_extend`, `list_union`, `list_merge` and
  `list_insert` add such a row or drop. In a list that mixes them with items of
  the base game, only the ones the DLC has go into its copy alone. The others go
  into both tables, so they are there too when the DLC is installed but the game
  doesn't load it. Where the DLC's files aren't installed, CDUMM doesn't know
  its items, and refuses the whole change.
- A `set` of a shop's whole `stock_data_list` works the same way for a shop the
  DLC's copy doesn't have. When the copy has the shop, it takes the whole list,
  the base game's shop keeps its rows, and the Apply says so.
- A `set` of a whole drop list can't add a drop for an item only the DLC has.
  It is refused. Such a drop inside a record given as bytes isn't told apart: it
  goes into the base game's list like the others.
- After such a row or drop, the base game's list is shorter than the mod's. An
  index at or past its place is refused. Pick the element with `where` instead.
- An in-place install never writes a DLC copy. A row or drop the copy would have
  to get a shop or drop set for isn't added there, and the Apply names it. The
  base game's items in the same list are added. A
  change to a record the copy has already, for the copy only, can't be made in
  place: the whole mod is left out by name, and the other mods install.

A new shop row can be locked until the player has a knowledge: `sub_data` with
`flag` 1, a single `ConditionData_CheckKnowledge` in `lookup_a.tree`, and a
`lookup_b` and `lookup_c` that a row of the game with such a lock has. Without a
`flag` it is read as 1. Other unlocks are refused. `sub_data` null, or a `flag`
of 0, is no unlock.

A mod can also give a row the shop already has whole (a `set` of the whole list,
or a `list_set` with a `value`). That row takes the mod's prices, amount,
threshold and unlock, and `sub_data` null takes its unlock away. If CDUMM can't
write the unlock, the row keeps its own and the Apply says why.

A new shop row (`storeinfo`, `stock_data_list`) may have `is_restore_item` 1.
The game allows one such row per item in all of its shops together and refuses
to load them when an item has two. So where the item has one already (the
game's own, or one another mod added first), the row is written as a normal
one (0) and the Apply says so. For a row that goes into the DLC's copy, the
shops of both tables count, because the game loads them together. The mark of
a row the shop already has can only be cleared, by a `set` of that row's
`is_restore_item` to 0. A mod that gives such a row whole (a `set` of the
whole list, or a `list_set` with a `value`) leaves the mark as it was, and the
Apply says so if the mod gave the other one.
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

## Items, equipment and drops

DMM's names for these tables work where the game's own data or program shows
what they mean. Some take only the values the game itself uses there; the
refusal then lists them.

- **`iteminfo`**: `push_inventory_type_0_116` and `_2_116`,
  `use_cool_time` (0 or 1), an enchant level's `equip_passive_buffs` (an
  empty list only) and `unk_u32_112` (0 only), and the members of `item_icon_list`, `pattern_description_data_list` and
  `sharpness_data`. A new element of `prefab_data_list` may leave out
  `docking_prefab_switch_name`, which is the same on every item of the game:
  CDUMM writes it and says so.
  An item without `sharpness_data` gets one only with all of its values in one
  change: `max_sharpness`, `craft_tool_info` and the four lists of `stat_data`.
  In the same way `use_cool_time` is taken on an item without
  `docking_child_data` only as part of the whole block.
  `is_important_item` (1 or 0) is a number in the game, `lost_item_recovery_type`:
  1 is written as 0, and 0 as 2, or as the number above 0 the item holds. A
  `match` and an `old` value on the name read it the same way. A set or a
  copy may give both names when they agree; a record given whole gives one.
- **`buffinfo`**: where `data.variant.body.f00` and `f01` lie depends on the
  buff's kind. Kind 12 (a status) and 104 are known, any other is refused.
- **`partprefabdyeslotinfo`**: a new record or copy that gives no name, or
  another one, gets the name its `mesh_file_name` makes, as the game's records
  do. It keeps its own name when another record already has that one (the
  same file name in another folder). One with the right name and a wrong key
  gets the key of its `mesh_file_name`. The Apply says so. When both are
  wrong the record is refused. In a table a mod ships whole, a record under
  a wrong key is left out.
- **`equipslotinfo`**, `entries`: a new slot gives every member, and its
  `slot_index` is its place in the list, so the next free number. When two
  mods add a slot with one number to a record, the mod with the higher
  priority keeps it. The other's change is left out as a whole (a whole list
  or a record given as bytes with everything in it), with a message that names
  both.
  In a list set whole, a slot the game has at that place (same `slot_index`,
  `name_hash` and `slot_name_hash_116`) keeps the one value these names don't
  have.
  A slot's `etl_hashes` may be given alone, with the whole slot, by `list_set`
  or `list_merge`, or in the patches of a copied record. When the list leaves
  out a weapon type the game has there, the type is removed only when the mod
  names it elsewhere. A type the mod names nowhere is newer than the mod: it
  stays, and the Apply says so.
- **`inventory`**: an element of `pushable_item_type_list` or
  `excluded_item_type_list` is `{ "item_group": 0, "item_type": 5 }`.
  `item_group` is 0 or a key of `itemgroupinfo`.
- **`itemuseinfo`**: `base.group_id` can be 0 (no group) or a group the game's
  own item uses are in: 41248863, 1833778307, 1963713749, 2168897676,
  2241146584, 2298217877 and 2834073798.
- **`effectinfo`**: `lookups_c` (six keys of `stringinfo`) can't be written
  yet, with a right number either. When a number there is no text of the game,
  the refusal says so. New items that name a refused effect in
  `item_effect_info` are still added, without the look.
- **`dropsetinfo`**: an enchant level (`raw_56`) above 0 is written as given.
  In a set with more than one drop, or with a roll count, the game's own
  drops all hold 65535, so the Apply says that the level needs a look in the
  game. 0 or no level there becomes 65535.
  A new set copied from one that gives a knowledge becomes an item's set when
  `raw_at_120` and `variant.lookup` of the drop are both set to one item.

---

## Characters, missions, skills and the world

- **`characterinfo`**: `character_level_data_list[n].experience`; of
  `equip_item_info_list[n]` the item (`equip_item_info`) and the rates `p0` and
  `p1`, which take only 0 (never dropped) and only both together. An equipment
  that is a drop set takes no item. Of `character_reward_data_list[n]`:
  `drop_set_info` (a drop set that exists), `reward_tag_type_flag` and
  `repeat_count`. There are two lists of knowledge, `knowledge_list_0` and `_1`;
  `knowledge_list_2` takes only the empty list the game has there. `lookup_22`
  (the appearance, `appearance_name`) and `lookup_25` (the skeleton variation,
  `skeleton_variation_name`) name a text of the game; a text only an older
  version had is refused, and the mod needs an update. Without the DLC a text
  of the DLC is refused too, and the message says that it may be one. A level
  is the same level (by its number) in the DLC's copy.
- **`sublevelinfo`**: `exp_a`, `exp_b`, `exp_c`.
- **`missioninfo`**: `execute_stage_list[n].raw_b` is the wait of the mission's
  branch `n`, on a mission without stages of its own. A `match` on it needs the
  mission's `key` too, or `branch_mission_list[n].raw_b` as the name.
  `ui_desc.flag_a` is the kind of its mark on the map, 0 to 4.
- **`vehicleinfo`**: `vehicle_seat_data_00` to `_15`, each a value a seat of the
  game has. A number too long for a tool may be given in quotes.
- **`interactioninfo`**, `interaction_pivot_list[n]`: `pivot_key_name_116`,
  `tag_a`, `vec_a`, `vec_c`, `vec_e` (three numbers), `raw_a`, `raw_b`,
  `raw_e_3`; `target_goto_offset_radius`, `raw_f`, `raw_f_1`, `raw_g` and
  `raw_g_1` take only 0.
- **`aidialogstringinfo`**, `dialog_map`: voices (`outer_key`) with their lines
  (`localized_entries`). A line gives all of its values, and its `inner_key` is
  the voice it is listed under. A dialog lists a voice once: more lines for one
  that is there go into its `localized_entries`. The `text` of a line is empty,
  since the words come from the string table.
- **`skill`**: `buff_level_list[level][buff]` holds what every buff has under
  `base.` and what its kind has under `variant.body.`. The kinds CDUMM knows
  are 3, 5 and 12 (a status), 10 (a summon) and 79 (another buff's level). A
  `match` on a name under `variant.body.` needs the skill's `key` as well,
  since the names mean something else per kind and most kinds aren't known. A
  change goes to the same level of the DLC's copy, also where that has more
  buffs.
  A whole new buff can be of kind 79 (`ChangeBuffLevelBuffData`) only and gives
  every value.
  A change of `_buff_data_raw` is placed by what the game's own record holds,
  whatever an earlier mod changed there. `old` has to show which buff it
  means: it holds the start of the list of levels (how many there are, and how
  many buffs the first has), or everything from inside the first buff to the
  end of the list. A shorter `old` is enough when its bytes are in the record
  only once, or when the skill has one level. When two places would do (the
  same buff on two levels, two equal costs), the change is refused, since where
  it goes isn't known. A change made for a cost the game itself changed since is
  refused too, and the mod needs an update. One change that can't be placed
  refuses the whole region.

A number that has to be the key of another table (a status, an equip type, an
item group) is refused when that table, with the records this Apply adds,
doesn't have it, and the import says so. The order of the targets doesn't
matter, and when the add of that record is refused, the change that names it is
left out with it. 0 is taken only for `item_group`, `tail_pad_u32`,
`equip_item_info` and `outer_key`, where the game holds it for none.

---

## A file without a target

Always give the `target`. A file that has `intents` and neither `target` nor
`targets` is only read when all of this is true:

- exactly one table of the game has all of its fields;
- every change gives the `entry` name of its record. That name is what keeps a
  change out of a wrong table, so a change by `key` alone, one with `match`, and
  a `clone_record`, `delete_record` or `new_record` aren't enough. The records
  of `stringinfo`, `localstringinfo` and `characterappearanceindexinfo` have no
  names, so those tables always need the `target`;
- it is imported alone, or with other files without a target. Beside anything
  else to install it is left out.

CDUMM says which table it took, or why it didn't use the file and what to add.

## Multiple targets

A single mod file may edit several tables via a `targets` array; each entry
has its own `target` + `intents` and follows all the rules above.

A DLC has its own copy of some tables (`itemgroupinfo.dlc_01.pabgb`). Give a
change for the table itself (`itemgroupinfo.pabgb`): CDUMM makes it in both
copies. The same change given again for the DLC's copy is fine and does
nothing more; one given only for the DLC's copy is refused.

## What happens on apply

CDUMM reports, per mod, how many intents applied and how many were skipped
and why (in the post-apply message and the log). A skipped intent is never a
partial write — it's all-or-nothing per operation.
