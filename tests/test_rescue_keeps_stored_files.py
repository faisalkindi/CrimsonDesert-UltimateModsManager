"""The startup scan unpacks a mod's archive over ``sources/<id>`` when that
folder lacks the full set of options. It used to delete the folder first,
so an archive that couldn't be unpacked cost the mod its stored files, and
the options button went with them."""
from __future__ import annotations

import zipfile
from pathlib import Path

import pytest

from cdumm.engine.configurable_scanner import scan_configurable_mods
from cdumm.storage.database import Database

VARIANTS = {f"{v}/0009/{n}": f"{v} {n}".encode()
            for v in ("VariantA", "VariantB") for n in ("0.paz", "0.pamt")}


def _zip(path: Path) -> None:
    with zipfile.ZipFile(path, "w") as zf:
        for name, data in VARIANTS.items():
            zf.writestr(name, data)


def _seven_zip(path: Path) -> None:
    import py7zr
    with py7zr.SevenZipFile(path, "w", filters=[
            {"id": py7zr.FILTER_COPY}]) as zf:
        for name, data in VARIANTS.items():
            zf.writestr(data, name)


def _damage(path: Path) -> None:
    """Change one byte of a file in the archive: it still opens and
    lists, but doesn't unpack."""
    data = bytearray(path.read_bytes())
    data[data.index(b"VariantB 0.pamt")] ^= 0xFF
    path.write_bytes(data)


@pytest.fixture
def mod(tmp_path):
    """Mod 2, with its options button on and the picked option's files in
    sources/2."""
    db = Database(tmp_path / "cdumm.db")
    db.initialize()
    sources = tmp_path / "CDMods" / "sources"
    stored = sources / "2" / "0009" / "0.paz"
    stored.parent.mkdir(parents=True)
    stored.write_bytes(b"picked option")

    def add(archive: Path):
        db.connection.execute(
            "INSERT INTO mods (id, name, mod_type, enabled, priority, "
            "configurable, source_path) VALUES (2, 'Pack', 'paz', 1, 1, 1, ?)",
            (str(archive),))
        db.connection.commit()
        return db, sources, stored
    yield add
    db.close()


def _row(db):
    return db.connection.execute(
        "SELECT configurable, source_path FROM mods WHERE id = 2").fetchone()


@pytest.mark.parametrize("make, suffix", [(_zip, ".zip"), (_seven_zip, ".7z")])
def test_a_damaged_archive_leaves_the_stored_files_and_the_button(
        mod, tmp_path, make, suffix):
    archive = tmp_path / f"Pack{suffix}"
    make(archive)
    _damage(archive)
    db, sources, stored = mod(archive)

    stats = scan_configurable_mods(db, sources)

    assert stats["errors"] == 1
    assert stored.read_bytes() == b"picked option"
    assert [p.name for p in sources.iterdir()] == ["2"]
    assert _row(db) == (1, str(archive))


@pytest.mark.parametrize("make, suffix", [(_zip, ".zip"), (_seven_zip, ".7z")])
def test_a_good_archive_still_takes_the_folders_place(
        mod, tmp_path, make, suffix):
    archive = tmp_path / f"Pack{suffix}"
    make(archive)
    db, sources, stored = mod(archive)

    scan_configurable_mods(db, sources)

    now = {p.relative_to(sources / "2").as_posix(): p.read_bytes()
           for p in (sources / "2").rglob("*") if p.is_file()}
    assert now == VARIANTS
    assert not stored.exists()
    assert [p.name for p in sources.iterdir()] == ["2"]
    assert _row(db) == (1, str(sources / "2"))
