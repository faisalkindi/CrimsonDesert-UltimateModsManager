"""Whose are the parked mod, its state and the temp folders while several imports are open,
queued or running?

Each case ends every import in every order that matters. Afterwards an installed mod is there
as it was, or its new version is in its place; no card is called "(updating)", and an unrelated
import that follows changes nothing. Real queue, pre-checks, launch, finished handler, database
and mod manager; Qt's boxes, timers and processes are the stand-ins of the upstream tests.
test_real_imports.py has the same with real worker processes.
"""
import json
import sqlite3
import tempfile
import zipfile
from pathlib import Path

import pytest
from PySide6 import QtCore

from cdumm import fork_window
from tests.fork.test_parked_update import (  # noqa: F401 - e and env are the fixtures
    GAME_FILE,
    _assert_fresh,
    _assert_replaced,
    _assert_untouched,
    _install,
    _json,
    _names,
    _row,
    _timers,
    e,
    env,
    up,
)

ENDS = ["succeeds", "error line", "failed to start"]


class _Proc(up._FakeProc):
    """The worker process. The files named in ``refused`` are never started."""
    refused, path = frozenset(), Path()

    def start(self, exe, args):
        if "import" in args:
            self.path = Path(args[args.index("import") + 1])
        up._FakeProc.start_fails = int(self.path.name in self.refused)
        super().start(exe, args)


@pytest.fixture(autouse=True)
def processes(e):  # noqa: F811
    e.monkeypatch.setattr(QtCore, "QProcess", _Proc)
    e.monkeypatch.setattr(_Proc, "refused", frozenset())


def _pack(e, *folders, name="Big Pack", **files):  # noqa: F811
    """A pack with game files in each folder. ``files``: other content for a folder ('Cat_A')."""
    source = e.drops / f"{name}.zip"
    with zipfile.ZipFile(source, "w") as zf:
        for i, folder in enumerate(folders):
            content = files.get(folder.replace(" ", "_")) or {f"{36 + i:04}/0.paz": "PAZ"}
            for member, data in content.items():
                zf.writestr(f"{folder}/{member}", data)
    return source


def _options(name, n=0):
    """A JSON patch that opens the option picker."""
    data = up._patch(name, "2", 0, "01", label="[A] on", game_file=GAME_FILE.format(f"options{n}"))
    data["patches"][0]["changes"].append(
        {"offset": 4, "original": "00", "patched": "02", "label": "[B] more"})
    return json.dumps(data)


def _proc(name):
    return next(p for p in up._FakeProc.instances if p.path.name == name)


def _end(e, name, how):  # noqa: F811
    """The worker of ``name`` ends. Returns its new card, None if there is none."""
    if how == "succeeds":
        return up._finish_with_new_row(e, _proc(name), name, "2")
    if how != "failed to start":
        _proc(name).worker_fails(how)
    return None


def _timers_once():
    """What is due now. An import that has to wait for a worker sets the same timer again."""
    due, up._RecordingTimer.pending[:] = list(up._RecordingTimer.pending), []
    for action in due:
        action()


def _temps():
    return sorted(p.name for p in Path(tempfile.gettempdir()).glob("cdumm_*"))


def _assert_in_place_of(e, mod, new_id):  # noqa: F811
    """``new_id`` took the place of ``mod``. Its name is its own."""
    assert _row(e, mod.id) is None and not any(file.exists() for file in mod.files)
    assert _row(e, new_id)[1:] == mod.state and up._labels(e.db, new_id) == mod.labels


def _assert_settled(e, shown=()):  # noqa: F811
    """Nothing waits any more: an unrelated import changes no card and takes nothing over."""
    _timers()
    assert sorted(line.split(":")[0] for line in e.win.shown) == sorted(shown)
    assert "updating" not in str(_names(e))
    assert up._left_on_window(e.win, up._FAILED_SLOTS) == {}
    before = up._rows(e.db)
    e.win._queue_import(_json(e, "Plain Mod"))
    plain = up._FakeProc.instances[-1]
    up._assert_clean_launch(plain._cdumm_ctx)
    _assert_fresh(e, up._finish_with_new_row(e, plain, "Plain Mod"), "Plain Mod")
    _timers()
    assert up._rows(e.db)[:-1] == before
    assert _temps() == [] and up._left_on_window(e.win, up._WORKER_SLOTS) == {}


# ------------------------------------------------------------------ two ticked folders
@pytest.mark.parametrize("installed", ["Cool Mod", "Big Pack", "both"])
@pytest.mark.parametrize("order", [("Cool Mod", "Cat A"), ("Cat A", "Cool Mod")],
                         ids=["extra pick ends first", "first pick ends first"])
@pytest.mark.parametrize("first", ENDS)
@pytest.mark.parametrize("extra", ENDS)
def test_two_picks(e, installed, order, extra, first):  # noqa: F811
    """Cat A is the first pick, Cool Mod the extra one, which updates a mod of its own if that
    is installed. The pack's old card belongs to those that update nothing of their own."""
    pack = _install(e, "Big Pack", 1, 0) if installed != "Cool Mod" else None
    cool = _install(e, "Cool Mod", 2, 1) if installed != "Big Pack" else None
    how = {"Cool Mod": extra, "Cat A": first}
    failed = [name for name in how if how[name] != "succeeds"]
    e.monkeypatch.setattr(_Proc, "refused",
                          frozenset(n for n in how if how[n] == "failed to start"))
    e.win._queue_import(_pack(e, "Cat A", "Cool Mod"))
    assert up._YesBox.titles == ["Update Mod?"] * (2 if installed == "both" else 1)
    new = {name: _end(e, name, how[name]) for name in order}

    heirs = [(cool, new["Cool Mod"])] if cool else []
    if pack:
        heirs.append((pack, next((new[name] for name in order
                                  if new[name] and not (cool and name == "Cool Mod")), None)))
    for mod, heir in heirs:
        if heir:
            _assert_in_place_of(e, mod, heir)
        else:
            _assert_untouched(e, mod)
    for name, new_id in new.items():
        if new_id:
            assert _row(e, new_id)[0] == name       # the names cards had before
            if new_id not in [heir for _, heir in heirs]:
                assert _row(e, new_id)[3] is None and up._labels(e.db, new_id) is None
    _assert_settled(e, failed)
    for mod, heir in heirs:
        if not heir:
            _assert_untouched(e, mod)


@pytest.mark.parametrize("queue_first", [True, False], ids=["queue goes on at once", "later"])
@pytest.mark.parametrize("order", [("Cat B", "Cat A"), ("Cat A", "Cat B")],
                         ids=["extra pick ends first", "first pick ends first"])
@pytest.mark.parametrize("works", [True, False], ids=["third works", "none works"])
def test_waiting_folder_takes_the_pack_over(e, works, order, queue_first):  # noqa: F811
    """Three folders of an installed pack: two workers run and fail, the third folder waits in
    the queue. The old card waits for it."""
    pack = _install(e, "Big Pack", 1, 0)
    e.win._queue_import(_pack(e, "Cat A", "Cat B", "Cat C"))
    assert [p.path.name for p in up._FakeProc.instances] == ["Cat B", "Cat A"]
    assert [p.name for p in e.win._import_queue] == ["Cat C"]
    for name in order:
        _end(e, name, "error line")
        if queue_first:
            _timers()
        assert _row(e, pack.id)[0] == "Big Pack (updating)"
        assert (up._FakeProc.instances[0].path.parent / "Cat C").is_dir()
    _timers()
    new = _end(e, "Cat C", "succeeds" if works else "error line")
    if works:
        _assert_in_place_of(e, pack, new)
    else:
        _assert_untouched(e, pack)
    _assert_settled(e, ["Cat A", "Cat B"] + ["Cat C"] * (not works))


@pytest.mark.parametrize("works", ["Cat C", "Cat D"])
def test_two_waiting_folders(e, works):  # noqa: F811
    """A batch worker replaces nothing, so they are imported one by one until one of them has
    the pack's place."""
    pack = _install(e, "Big Pack", 1, 0)
    e.win._queue_import(_pack(e, "Cat A", "Cat B", "Cat C", "Cat D"))
    for name in ("Cat A", "Cat B"):
        _end(e, name, "error line")
    for name in ("Cat C", "Cat D"):
        _timers_once()
        assert up._FakeProc.instances[-1].path.name == name
        new = _end(e, name, "succeeds" if name == works else "error line")
        if new:
            _assert_in_place_of(e, pack, new)
    _assert_settled(e, sorted({"Cat A", "Cat B", "Cat C", "Cat D"} - {works}))


@pytest.mark.parametrize("answer", ["yes", "no"])
@pytest.mark.parametrize("ends", ["succeeds", "error line"])
def test_waiting_folder_with_an_update_of_its_own(e, ends, answer):  # noqa: F811
    """The last folder that could have replaced the pack updates Cool Mod instead, or nothing:
    the pack gets its name back."""
    pack, cool = _install(e, "Big Pack", 1, 0), _install(e, "Cool Mod", 2, 1)

    class Box(up._YesBox):
        def __init__(self, title, body, parent=None):
            super().__init__(title, body, parent)
            self.no = answer == "no" and "Cool Mod" in body

        def exec(self):
            return not self.no

    e.monkeypatch.setattr(up.fw, "MessageBox", Box)
    e.win._queue_import(_pack(e, "Cat A", "Cat B", "Cool Mod"))
    _end(e, "Cat B", "error line")
    _end(e, "Cat A", "error line")
    assert _row(e, pack.id)[0] == "Big Pack (updating)"
    _timers()
    assert up._YesBox.titles == ["Update Mod?"] * 2
    _assert_untouched(e, pack)
    new = None
    if answer == "yes":
        assert _row(e, cool.id)[0] == "Cool Mod (updating)"
        new = _end(e, "Cool Mod", ends)
    if new:
        _assert_replaced(e, cool, new)
    else:
        _assert_untouched(e, cool)
    _assert_untouched(e, pack)
    _assert_settled(e, ["Cat A", "Cat B"] + ["Cool Mod"] * (answer == "yes" and not new))


@pytest.mark.parametrize("waits", [False, True], ids=["running", "waiting"])
@pytest.mark.parametrize("ends", ["succeeds", "error line"])
def test_cancelled_first_pick(e, ends, waits):  # noqa: F811
    """Inside Cat A there is a second choice, and it is cancelled. The other folders go on:
    their files stay until the last of them is through, and one of them may replace the pack."""
    pack = _install(e, "Big Pack", 1, 0)

    class Folders(up._TickAllFolders):
        def __init__(self, folders, parent=None):
            super().__init__(folders)
            self.cancelled = folders[0].parent.name == "Cat A"

        def exec(self):
            return not self.cancelled

    e.monkeypatch.setattr(up.pp, "FolderVariantDialog", Folders)
    e.win._queue_import(_pack(e, "Cat A", "Cat B", *["Cat C"] * waits, Cat_A={
        "V1/0036/0.paz": "PAZ", "V2/0036/0.paz": "PAZ"}))
    folder = _proc("Cat B").path
    assert _row(e, pack.id)[0] == "Big Pack (updating)"
    if waits:
        _end(e, "Cat B", "error line")
        folder = folder.parent / "Cat C"
        assert folder.is_dir() and _row(e, pack.id)[0] == "Big Pack (updating)"
        _timers()
    assert (folder / f"{38 if waits else 37:04}" / "0.paz").is_file()
    new = _end(e, folder.name, ends)
    if new:
        _assert_in_place_of(e, pack, new)
    else:
        _assert_untouched(e, pack)
    _assert_settled(e, ["Cat B"] * waits + [folder.name] * (not new))


GEARS = {f"Gear_{i}.json": json.dumps(up._patch(f"Gear {i}", "2", 16, f"0{i}")) for i in (1, 2)}
RINGS = {f"Ring_{i}.json": json.dumps(up._patch(f"Ring {i}", "2", 64, f"0{i}")) for i in (1, 2)}


@pytest.mark.parametrize("ends", ["succeeds", "error line"])
def test_first_pick_imported_in_the_window(e, ends):  # noqa: F811
    """Cat A is a pack of alternatives, which needs no worker. It is in while Cat B's worker
    still reads its own folder, and it is the new version of the pack."""
    pack = _install(e, "Big Pack", 1, 1)
    e.win._queue_import(_pack(e, "Cat A", "Cat B", "Cat C", Cat_A=GEARS, Cat_C=RINGS))
    folder = _proc("Cat B").path
    assert (folder / "0037" / "0.paz").is_file(), "deleted under the running worker"
    assert (folder.parent / "Cat C").is_dir(), "deleted under the waiting file"
    new, = [mid for mid, in e.db.connection.execute("SELECT id FROM mods")]
    _assert_in_place_of(e, pack, new)
    if other := _end(e, "Cat B", ends):
        _assert_fresh(e, other, "Cat B")    # the pack's place and state are taken
        assert _names(e) == ["Cat A", "Cat B"]
    _timers()       # Cat C is one more pack of alternatives
    assert _row(e, new) == ("Cat A", *pack.state) and "Cat C" in _names(e)
    _assert_settled(e, ["Cat B"] * (ends != "succeeds"))


@pytest.mark.parametrize("first", ["succeeds", "error line"])
def test_extra_pick_imported_in_the_window(e, first):  # noqa: F811
    """The extra pick needs no worker and is in before the first pick starts. The pack's card
    waits for the first pick, whose card carries the pack's name."""
    pack = _install(e, "Big Pack", 1, 1)
    e.win._queue_import(_pack(e, "Cat A", "Cat B", Cat_B=RINGS))
    assert _names(e) == ["Big Pack (updating)", "Cat B"]
    new = _end(e, "Cat A", first)
    if new:
        _assert_replaced(e, pack, new)
    else:
        _assert_untouched(e, pack)
    assert "Cat B" in _names(e)
    _assert_settled(e, ["Cat A"] * (not new))


@pytest.mark.parametrize("works", ["Cat A", "Cat B", "Cat C"])
def test_plugins_of_a_pack(e, works):  # noqa: F811
    """helper.asi beside the folders is installed with the one that works. Cat C, which waits,
    has a choice and a plugin of its own."""
    e.monkeypatch.setattr(up.pp, "FolderVariantDialog", type("Folders", (up._TickAllFolders,), {
        "__init__": lambda self, folders, parent=None: setattr(
            self, "selected_paths", folders[:1] if folders[0].name == "V1" else folders)}))
    source = _pack(e, "Cat A", "Cat B", "Cat C", Cat_C={
        "V1/x.paz": "PAZ", "V2/x.paz": "PAZ", "own.asi": "MZ"})
    with zipfile.ZipFile(source, "a") as zf:
        zf.writestr("helper.asi", "MZ")
    e.win._queue_import(source)
    ends = {name: "succeeds" if name == works else "error line" for name in (
        "Cat A", "Cat B", "Cat C")}
    _end(e, "Cat B", ends["Cat B"])
    _timers()       # Cat C starts while Cat A's worker still runs
    _end(e, "Cat A", ends["Cat A"])
    _end(e, "V1", ends["Cat C"])
    installed = {path.name for path in (e.win._game_dir / "bin64").glob("*.asi")}
    assert installed == {"helper.asi", "own.asi"}
    _assert_settled(e, [n.replace("Cat C", "V1") for n in ends if n != works])


# ------------------------------------------------------------------ temp folders
@pytest.mark.parametrize("order", [("Cool Mod.json", "Ring.json"), ("Ring.json", "Cool Mod.json")],
                         ids=["extra pick ends first", "first pick ends first"])
@pytest.mark.parametrize("ends", ["succeeds", "error line"])
def test_two_option_pickers(e, order, ends):  # noqa: F811
    """Each worker reads the file its own option picker wrote, until it ends."""
    e.win._queue_import(_pack(
        e, "Cat A", "Cool Mod", Cat_A={"Ring.json": _options("Ring")},
        Cool_Mod={"Cool Mod.json": _options("Cool Mod", 1)}))
    files = {p.path.name: p.path for p in up._FakeProc.instances}
    assert set(files) == set(order)
    for i, name in enumerate(order):
        assert all(files[n].is_file() for n in order[i:]), name
        _end(e, name, ends)
        assert not files[name].parent.exists()
    _assert_settled(e, order if ends != "succeeds" else ())


@pytest.mark.parametrize("ends", ["succeeds", "error line"])
def test_folders_in_a_batch(e, ends):  # noqa: F811
    """Four folders: Cat C and Cat D wait and are then imported by one batch worker."""
    e.monkeypatch.setattr(type(e.win), "_launch_batch_import",
                          up.fw.CdummWindow._launch_batch_import, raising=False)
    e.win._queue_import(_pack(e, "Cat A", "Cat B", "Cat C", "Cat D"))
    root = _proc("Cat A").path.parent
    _end(e, "Cat B", ends)
    _timers()
    batch = up._FakeProc.instances[-1]
    assert "import_batch" in batch.args and e.win._import_queue == []
    _end(e, "Cat A", "succeeds")
    assert (root / "Cat C").is_dir() and (root / "Cat D").is_dir()
    ids = []
    for name in ("Cat C", "Cat D"):
        ids.append(e.db.connection.execute(
            "INSERT INTO mods (name, mod_type, enabled, priority) VALUES (?, 'paz', 1, ?)",
            (name, e.mm.get_next_priority())).lastrowid)
    e.db.connection.commit()
    batch._out = b"".join(json.dumps(
        {"type": "batch_item", "index": i, "name": name, "mod_id": ids[i]}).encode() + b"\n"
        for i, name in enumerate(("Cat C", "Cat D")))
    batch.readyReadStandardOutput.emit()
    batch.finished.emit(0, up._FakeProc.NormalExit)
    assert not root.exists()


def test_cancelled_import_leaves_no_folder(e):  # noqa: F811
    """Nobody is left in the unpacked pack once its option picker is cancelled."""
    e.monkeypatch.setattr(up.pp, "FolderVariantDialog", up._PickFirstFolder)
    e.monkeypatch.setattr(up.pp, "TogglePickerDialog", up._CancelPicker)
    e.win._queue_import(_pack(e, "Cat A", "Cat B", Cat_A={"Ring.json": _options("Ring")}))
    _timers()
    assert up._FakeProc.instances == [] and _temps() == []


@pytest.mark.parametrize("ends", ["succeeds", "error line"])
def test_one_preset_of_an_archive(e, ends):  # noqa: F811
    """The worker gets a copy of the picked file. It and the unpacked archive go with it."""
    e.monkeypatch.setattr(up.pp, "PresetPickerDialog", up._ConfirmWhileAnotherDropStarts)
    source = e.drops / "Presets.zip"
    with zipfile.ZipFile(source, "w") as zf:
        for name in ("Fast", "Slow"):
            zf.writestr(f"{name}.json", json.dumps(up._patch(name, "1", 0, "01")))
    e.win._queue_import(source)
    assert _proc("Fast.json").path.is_file()
    if _end(e, "Fast.json", ends):
        assert _temps() == []
    _assert_settled(e, ["Fast.json"] * (ends != "succeeds"))


@pytest.mark.parametrize("ends", ["succeeds", "error line"])
@pytest.mark.parametrize("files", [1, 2], ids=["alone", "in a batch"])
def test_json_beside_the_variants(e, files, ends):  # noqa: F811
    """A JSON patch beside the variant folders is copied and waits for its own import."""
    e.monkeypatch.setattr(type(e.win), "_launch_batch_import",
                          up.fw.CdummWindow._launch_batch_import, raising=False)
    e.monkeypatch.setattr(up.pp, "FolderVariantDialog", up._PickFirstFolder)
    source = e.drops / "Speed Pack.zip"
    with zipfile.ZipFile(source, "w") as zf:
        for folder in ("Variant A", "Variant B"):
            zf.writestr(f"Speed/{folder}/0036/0.paz", b"PAZ")
        for i in range(files):
            zf.writestr(f"Speed/Walk {i}.json", json.dumps(up._patch(f"Walk {i}", "1", i, "01")))
    e.win._queue_import(source)
    copies = list(e.win._import_queue)
    assert len(copies) == files and all(copy.is_file() for copy in copies)
    _end(e, "Variant A", "succeeds")
    assert all(copy.is_file() for copy in copies)
    _timers()
    worker = up._FakeProc.instances[-1]
    assert ("import_batch" in worker.args) == (files == 2)
    assert all(copy.is_file() for copy in copies)
    if files == 2:
        worker.finished.emit(int(ends != "succeeds"), up._FakeProc.NormalExit)
        assert _temps() == []
    else:
        _end(e, "Walk 0.json", ends)
    _assert_settled(e, ["Walk 0.json"] * (files == 1 and ends != "succeeds"))


def test_refused_archive_leaves_no_folder(e):  # noqa: F811
    from cdumm import fork_policy
    if not fork_policy.enabled():
        pytest.skip("nothing is refused with the policy off")

    def refuse(*args):
        raise fork_policy.PolicyRefusal("refused")

    e.monkeypatch.setattr(fork_policy, "unpack_rar", refuse)
    e.monkeypatch.setattr(up.fw, "_archive_likely_needs_dialog", lambda path: False)
    source = e.drops / "Pack.rar"
    source.write_bytes(b"sample")
    e.win._queue_import(source)
    _timers()
    assert e.win.shown == ["Pack.rar: refused"] and _temps() == []


def test_folder_of_a_failed_import_goes_after_its_diagnostic(e):  # noqa: F811
    """The diagnostic reads the failed folder. Nothing else needs it after that."""
    e.monkeypatch.setattr(up.pp, "FolderVariantDialog", up._PickFirstFolder)
    e.monkeypatch.setattr(type(e.win), "_run_diagnostic_then_show",
                          up.fw.CdummWindow._run_diagnostic_then_show)
    e.win._show_import_errors_with_diagnostic = lambda errors, report: e.win.shown.extend(errors)
    e.win._queue_import(_pack(e, "Cat A", "Cat B"))
    folder = _proc("Cat A").path
    _end(e, "Cat A", "error line")
    _timers()
    diagnostic = up._FakeProc.instances[-1]
    assert "diagnose" in diagnostic.args and str(folder) in diagnostic.args and folder.is_dir()
    diagnostic.finished.emit(0, up._FakeProc.NormalExit)
    _timers()
    assert [line.split(":")[0] for line in e.win.shown] == ["Cat A"] and _temps() == []


@pytest.mark.parametrize("kind", ["installed already", "plugins"])
def test_folders_of_a_batch_without_a_worker(e, kind):  # noqa: F811
    """The two folders that wait turn out to need no worker, and they are the last ones."""
    e.monkeypatch.setattr(type(e.win), "_launch_batch_import",
                          up.fw.CdummWindow._launch_batch_import, raising=False)
    for name in ("_store_asi_version", "_warn_asi_build_specific"):
        e.monkeypatch.setattr(type(e.win), name, lambda *args: None, raising=False)
    content = {"plugins": lambda c: {f"{c}.asi": "MZ", "read me.json": "{}"},
               "installed already": lambda c: {
                   "0036/0.paz": "PAZ", "modinfo.json": json.dumps(
                       {"name": f"Cat {c}", "version": "1"})}}[kind]
    if kind == "installed already":
        for i, name in enumerate(("Cat C", "Cat D")):
            _install(e, name, i + 1, 1)
    e.win._queue_import(_pack(e, "Cat A", "Cat B", "Cat C", "Cat D",
                              Cat_C=content("C"), Cat_D=content("D")))
    assert [p.name for p in e.win._import_queue] == ["Cat C", "Cat D"]
    _end(e, "Cat A", "succeeds")
    _end(e, "Cat B", "succeeds")
    assert _temps() != []
    _timers()
    assert e.win._import_queue == [] and len(up._FakeProc.instances) == 2
    assert _temps() == []


# ------------------------------------------------------------------ inside a question
class _CancelAndQueue(up._CancelPicker):
    """The preset picker of Red Pack is cancelled; behind it another file waits."""
    queue = None

    def exec(self):
        self.queue()
        return False


def _run_queue_inside(e, blue):  # noqa: F811
    """While a question is open, the queue starts Red Pack on top of it. That is cancelled,
    and its exit starts ``blue``, which goes to its worker."""
    red = e.drops / "Red Pack"
    red.mkdir()
    for name in ("one", "two"):
        (red / f"{name}.json").write_text(json.dumps(up._patch(name, "2", 0, "01")))
    e.monkeypatch.setattr(up.pp, "PresetPickerDialog", _CancelAndQueue)
    e.monkeypatch.setattr(_CancelAndQueue, "queue", staticmethod(
        lambda: e.win._import_queue.append(blue)))
    e.win._queue_import(red)


@pytest.mark.parametrize("blue_ends", ["in the question", "before", "after"])
@pytest.mark.parametrize("tea_ends", ["succeeds", "error line", "failed to start", "cancelled"])
def test_queue_runs_on_inside_a_question(e, tea_ends, blue_ends):  # noqa: F811
    """Green Tea's update has its option picker open while the queue goes on. The strangers
    get none of its context, and it has all of it when the player answers."""
    tea = _install(e, "Green Tea", 1, 1)
    blue, new, inside = _json(e, "Blue Pack"), {}, []

    def finish_blue():
        prio = e.mm.get_next_priority()
        new["blue"] = _end(e, "Blue Pack.json", "succeeds")
        inside.append(_row(e, new["blue"]) == ("Blue Pack.json", 1, prio, None))

    def during():
        _run_queue_inside(e, blue)
        if blue_ends == "in the question":
            finish_blue()
        inside.append((e.win._pending_update_remove_mid, e.win._pending_update_old_name))

    class Options(up._ConfirmWhileAnotherDropStarts):
        def exec(self):
            return super().exec() and tea_ends != "cancelled"

    e.monkeypatch.setattr(up._ConfirmWhileAnotherDropStarts, "during", staticmethod(during))
    e.monkeypatch.setattr(up.pp, "TogglePickerDialog", Options)
    if tea_ends == "failed to start":
        e.monkeypatch.setattr(_Proc, "refused", frozenset({"Green Tea.json"}))
    e.win._queue_import(_json(e, "Green Tea", labelled=True))
    assert inside == [True] * (blue_ends == "in the question") + [(tea.id, "Green Tea")]
    up._assert_clean_launch(_proc("Blue Pack.json")._cdumm_ctx)
    if blue_ends == "before":
        finish_blue()
        if tea_ends in ("succeeds", "error line"):
            assert _row(e, tea.id)[0] == "Green Tea (updating)"
    if tea_ends == "succeeds":
        new["tea"] = up._finish_with_new_row(e, _proc("Green Tea.json"), "Green Tea", "2")
        _assert_replaced(e, tea, new["tea"])
    else:
        if tea_ends == "error line":
            _end(e, "Green Tea.json", tea_ends)
        _assert_untouched(e, tea)
    if blue_ends == "after":
        finish_blue()
    assert set(inside) == {True, (tea.id, "Green Tea")}
    _assert_settled(e, ["Green Tea.json"] * (tea_ends in ("error line", "failed to start")))
    if tea_ends == "succeeds":
        assert _row(e, new["tea"]) == ("Green Tea", *tea.state)
    else:
        _assert_untouched(e, tea)


@pytest.mark.parametrize("first", ["succeeds", "cancelled"])
def test_folder_that_starts_behind_a_cancelled_pack(e, first):  # noqa: F811
    """Red Pack was dropped with Big Pack, so the queue takes it before the second folder of
    Big Pack: both run inside Big Pack's own picker. Red Pack is cancelled."""
    pack = _install(e, "Big Pack", 1, 1)

    class Folders(up._TickAllFolders):
        def __init__(self, folders, parent=None):
            super().__init__(folders)
            self.cancelled = folders[0].name == "Red 1" or (
                first == "cancelled" and folders[0].parent.name == "Cat A")
            if folders[0].name == "Bright":
                self.selected_paths = folders[:1]

        def exec(self):
            return not self.cancelled

    e.monkeypatch.setattr(up.pp, "FolderVariantDialog", Folders)
    e.win._import_queue.append(_pack(e, "Red 1", "Red 2", name="Red Pack"))
    e.monkeypatch.setattr(up.fw, "_archive_likely_needs_dialog", lambda path: True)
    choice = {"Bright/x.paz": "PAZ", "Dark/x.paz": "PAZ"}
    e.win._import_with_prechecks(_pack(e, "Cat A", "Cat B", Cat_A=choice, Cat_B=choice))
    workers = [p.path.parent.name for p in up._FakeProc.instances]
    assert workers == ["Cat B", "Cat A"][:1 + (first == "succeeds")]
    new = up._finish_with_new_row(e, up._FakeProc.instances[0], "Bright", "2")
    _assert_in_place_of(e, pack, new)
    if first == "succeeds":
        up._finish_with_new_row(e, up._FakeProc.instances[1], "worker's name", "2")
    assert _names(e) == ["Cat B", "Bright"][:1 + (first == "succeeds")]
    _assert_settled(e)


@pytest.mark.parametrize("other", ["succeeds", "error line"])
@pytest.mark.parametrize("answer", ["declined", "succeeds", "error line"])
def test_import_inside_the_consent_question(e, answer, other):  # noqa: F811
    """Cool Mod's update wants to run a script. While the player is asked, a download arrives
    and is imported. It must not settle the update."""
    cool, inside = _install(e, "Cool Mod", 1, 1), []
    e.win._queue_import(_json(e, "Cool Mod"))
    worker = _proc("Cool Mod.json")

    class Box(up._YesBox):
        def exec(self):
            e.win._queue_import(_json(e, "Blue Pack"))
            _end(e, "Blue Pack.json", other)
            inside.append(_row(e, cool.id))
            return answer != "declined"

    e.monkeypatch.setattr(up.fw, "MessageBox", Box)
    worker.worker_fails("script")
    assert inside == [("Cool Mod (updating)", *cool.state)]
    if answer != "declined":
        _timers()
        again = up._FakeProc.instances[-1]
        assert "--allow-scripts" in again.args
        if answer == "succeeds":
            _assert_replaced(e, cool, up._finish_with_new_row(e, again, "Cool Mod", "2"))
        else:
            again.worker_fails(answer)
    if answer != "succeeds":
        _assert_untouched(e, cool)
    e.monkeypatch.setattr(up.fw, "MessageBox", up._YesBox)
    _assert_settled(e, ["Cool Mod.json"] * (answer != "succeeds")
                    + ["Blue Pack.json"] * (other != "succeeds"))


@pytest.mark.parametrize("ends", ["succeeds", "error line"])
@pytest.mark.parametrize("first", ["succeeds", "error line"])
@pytest.mark.parametrize("when", ["in the question", "before the second start"])
def test_ticked_folder_that_asks_for_consent(e, when, first, ends):  # noqa: F811
    """Cat B's worker is started again after the player agreed to its script. Cat A's ends
    meanwhile. Cat B's folder is still there, and the pack waits for it if Cat A failed."""
    pack, new = _install(e, "Big Pack", 1, 0), {}
    e.win._queue_import(_pack(e, "Cat A", "Cat B"))

    class Box(up._YesBox):
        def exec(self):
            if when == "in the question":
                new["Cat A"] = _end(e, "Cat A", first)
            return True

    e.monkeypatch.setattr(up.fw, "MessageBox", Box)
    _proc("Cat B").worker_fails("script")
    if not new:
        new["Cat A"] = _end(e, "Cat A", first)
    if first == "succeeds":
        _assert_in_place_of(e, pack, new["Cat A"])
    else:
        assert _row(e, pack.id)[0] == "Big Pack (updating)"
    _timers()
    again = up._FakeProc.instances[-1]
    assert "--allow-scripts" in again.args and (again.path / "0037" / "0.paz").is_file()
    if ends == "succeeds":
        new["Cat B"] = up._finish_with_new_row(e, again, "Cat B", "2")
    else:
        again.worker_fails(ends)
    heir = new["Cat A"] or new.get("Cat B")
    if heir:
        _assert_in_place_of(e, pack, heir)
    else:
        _assert_untouched(e, pack)
    if first == ends == "succeeds":
        assert _row(e, new["Cat B"])[3] is None and up._labels(e.db, new["Cat B"]) is None
    e.monkeypatch.setattr(up.fw, "MessageBox", up._YesBox)
    _assert_settled(e, ["Cat A"] * (first != "succeeds") + ["Cat B"] * (ends != "succeeds"))


@pytest.mark.parametrize("ends", ["succeeds", "error line"])
def test_folder_named_like_its_pack(e, ends):  # noqa: F811
    """The folder Big Pack in Big Pack.zip is no second update of the card this drop updates."""
    pack = _install(e, "Big Pack", 1, 1)
    e.win._queue_import(_pack(e, "Addon", "Big Pack"))
    assert up._YesBox.titles == ["Update Mod?"]
    assert _names(e) == ["Big Pack (updating)"]
    _end(e, "Addon", "error line")
    new = _end(e, "Big Pack", ends)
    if new:
        _assert_replaced(e, pack, new)
    else:
        _assert_untouched(e, pack)
    _assert_settled(e, ["Addon"] + ["Big Pack"] * (not new))


# ------------------------------------------------------------------ what can break off
@pytest.mark.parametrize("where", ["worker", "window"])
def test_old_version_that_cannot_be_removed(e, where):  # noqa: F811
    """The new version is in, but deleting the old card fails: it stays, under its own name."""
    pack = _install(e, "Big Pack", 1, 1)

    def refuse(mid):
        raise PermissionError("in use")

    with e.monkeypatch.context() as patch:
        patch.setattr(e.mm, "remove_mod", refuse)
        if where == "worker":
            e.monkeypatch.setattr(up.pp, "FolderVariantDialog", up._PickFirstFolder)
            e.win._queue_import(_pack(e, "Cat A", "Cat B"))
            _end(e, "Cat A", "succeeds")
        else:
            e.win._queue_import(_pack(e, "Cat A", "Cat B", Cat_A=GEARS, Cat_B=GEARS))
            assert up._FakeProc.instances == []
    _assert_untouched(e, pack)
    assert len(_names(e)) == 2
    _assert_settled(e)


def test_finished_handler_that_breaks_off(e):  # noqa: F811
    """An error in the window after the worker's end must not leave the mod parked."""
    cool = _install(e, "Cool Mod", 1, 1)
    e.win._queue_import(_json(e, "Cool Mod"))
    with e.monkeypatch.context() as patch:
        def broken():
            raise RuntimeError("no more memory")
        patch.setattr(e.win, "_sync_db", broken, raising=False)
        with pytest.raises(RuntimeError):
            _end(e, "Cool Mod.json", "succeeds")
    _assert_untouched(e, cool)
    _assert_settled(e)


@pytest.fixture
def writer(e):  # noqa: F811
    """Another worker's connection. One that imports a big folder keeps the library locked
    until its last file is through; a write in the window waits 5 seconds and gives up."""
    e.db.connection.execute("PRAGMA busy_timeout=50")
    other = sqlite3.connect(str(e.db.db_path), isolation_level=None)
    yield other
    other.close()


def test_the_look_at_the_lock_changes_nothing(e, writer):  # noqa: F811
    """Later writes wait for the library as long as they did before."""
    for locked in (False, True):
        if locked:
            writer.execute("BEGIN IMMEDIATE")
        assert fork_window.is_locked(e.db) is locked
        assert e.db.connection.execute("PRAGMA busy_timeout").fetchone() == (50,)
        assert not e.db.connection.in_transaction


@pytest.mark.parametrize("first", ["succeeds", "error line"])
@pytest.mark.parametrize("extra", ["succeeds", "error line"])
def test_end_while_another_worker_writes(e, writer, extra, first):  # noqa: F811
    """Cool Mod's worker ends while Cat A's still writes. It is settled when that is done."""
    cool = _install(e, "Cool Mod", 1, 1)
    e.win._queue_import(_pack(e, "Cat A", "Cool Mod"))
    if extra == "succeeds":     # the worker wrote its card before the other one began
        new = e.db.connection.execute(
            "INSERT INTO mods (name, mod_type, enabled, priority, version) "
            "VALUES ('Cool Mod', 'paz', 0, ?, '2')", (e.mm.get_next_priority(),)).lastrowid
        e.db.connection.commit()
    writer.execute("BEGIN IMMEDIATE")
    if extra == "succeeds":
        _proc("Cool Mod").worker_done({"type": "done", "name": "Cool Mod", "mod_id": new})
    else:
        _end(e, "Cool Mod", extra)
    _timers_once()
    writer.execute("ROLLBACK")
    _end(e, "Cat A", first)
    _timers()
    if extra == "succeeds":
        _assert_replaced(e, cool, new)
    else:
        _assert_untouched(e, cool)
    assert ("Cat A" in _names(e)) == (first == "succeeds")
    _assert_settled(e, ["Cool Mod"] * (extra != "succeeds") + ["Cat A"] * (first != "succeeds"))


def test_cancelled_update_while_another_worker_writes(e, writer):  # noqa: F811
    """The name comes back as soon as the library is free. Until then the mod can't be
    updated a second time."""
    cool = _install(e, "Cool Mod", 1, 1)
    e.monkeypatch.setattr(up.pp, "TogglePickerDialog", type("Cancel", (up._CancelPicker,), {
        "exec": lambda self: bool(writer.execute("BEGIN IMMEDIATE")) and False}))
    e.win._queue_import(_json(e, "Cool Mod", labelled=True))
    assert _row(e, cool.id)[0] == "Cool Mod (updating)"
    _timers_once()
    e.win._queue_import(_json(e, "Cool Mod", version="3"))
    assert up._FakeProc.instances == []
    _timers_once()
    writer.execute("ROLLBACK")
    _timers()
    _assert_untouched(e, cool)
    _assert_settled(e)


def test_other_worker_starts_to_write_at_the_same_moment(e, writer):  # noqa: F811
    """The library was free a moment ago. The name still comes back."""
    cool, rename = _install(e, "Cool Mod", 1, 1), e.mm.rename_mod

    def late(mid, name):
        writer.execute("BEGIN IMMEDIATE")
        rename(mid, name)

    e.win._queue_import(_json(e, "Cool Mod"))
    with e.monkeypatch.context() as patch:
        patch.setattr(e.mm, "rename_mod", late)
        _end(e, "Cool Mod.json", "error line")
    assert _row(e, cool.id)[0] == "Cool Mod (updating)"
    _timers_once()
    writer.execute("ROLLBACK")
    _assert_settled(e, ["Cool Mod.json"])
    _assert_untouched(e, cool)


def test_worker_that_reports_nothing(e):  # noqa: F811
    """Without the companion's checks an exit without a word counts as a success."""
    told = []
    e.monkeypatch.setattr(up._InfoBar, "success", staticmethod(lambda **kw: told.append(kw)))
    e.win._queue_import(_json(e, "Blue Sky"))
    _proc("Blue Sky.json").finished.emit(0, up._FakeProc.NormalExit)
    assert [bar["content"] for bar in told] == [
        up.fw.tr("main.import_success", name="Blue Sky")]


def test_results_of_two_ends_that_wait(e, writer):  # noqa: F811
    """Cool Mod's worker wants to run a script, Cat A's doesn't start, and both ends wait for
    the library. Only Cool Mod's is asked about."""
    cool = _install(e, "Cool Mod", 1, 1)

    def during():
        writer.execute("BEGIN IMMEDIATE")
        _proc("Cool Mod").worker_fails("script")

    e.monkeypatch.setattr(up._ConfirmWhileAnotherDropStarts, "during", staticmethod(during))
    e.monkeypatch.setattr(_Proc, "refused", frozenset({"Ring.json"}))
    e.win._queue_import(_pack(e, "Cat A", "Cool Mod", Cat_A={"Ring.json": _options("Ring")}))
    assert up._YesBox.titles == ["Update Mod?"]
    writer.execute("ROLLBACK")
    _timers()
    assert up._YesBox.titles == ["Update Mod?", up.fw.tr("import.script_consent_title")]
    again = up._FakeProc.instances[-1]
    assert again.path.name == "Cool Mod" and "--allow-scripts" in again.args
    _assert_replaced(e, cool, up._finish_with_new_row(e, again, "Cool Mod", "2"))
    _assert_settled(e, ["Ring.json"])


def test_new_card_of_an_end_that_waits(e, writer):  # noqa: F811
    """Cool Mod's new version is in the list, but its place and state aren't handed over yet.
    A third version that is dropped now can't replace it."""
    cool = _install(e, "Cool Mod", 1, 1)
    swap = up._start_import_of_another_mod(e)   # and its end lets the queue go on
    e.win._active_worker = None
    e.win._queue_import(_json(e, "Cool Mod"))
    new = e.db.connection.execute(
        "INSERT INTO mods (name, mod_type, enabled, priority, version) "
        "VALUES ('Cool Mod', 'paz', 0, 9, '2')").lastrowid
    e.db.connection.commit()
    writer.execute("BEGIN IMMEDIATE")
    _proc("Cool Mod.json").worker_done({"type": "done", "name": "Cool Mod", "mod_id": new})
    e.win._active_worker = None
    before = len(up._FakeProc.instances)
    e.win._queue_import(_json(e, "Cool Mod", version="3"))
    assert len(up._FakeProc.instances) == before and up._YesBox.titles == ["Update Mod?"]
    writer.execute("ROLLBACK")
    _timers()
    _assert_replaced(e, cool, new)
    up._finish_with_new_row(e, swap, "Lantern Glow", "2.0")
    _assert_settled(e)
