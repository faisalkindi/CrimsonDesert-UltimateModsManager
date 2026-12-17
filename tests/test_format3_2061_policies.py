"""Multi-build 2.06+ write policy tests including game 2.06.1 (Steam build 27031466)."""
from __future__ import annotations

import hashlib
import json
import zlib
from pathlib import Path

from cdumm.engine import format3_206 as F
from cdumm.engine.format3_handler import Format3Intent

_SCHEMAS = Path(__file__).resolve().parents[1] / "schemas" / "layouts"
_WRITABLE = _SCHEMAS / "writable"
_FX_206 = Path(__file__).resolve().parent / "fixtures" / "vanilla_b26949954"


def _load_206(stem: str) -> tuple[bytes, bytes]:
    return (
        zlib.decompress((_FX_206 / f"{stem}.pabgb.zlib").read_bytes()),
        zlib.decompress((_FX_206 / f"{stem}.pabgh.zlib").read_bytes()),
    )


def test_policy_sort_key_orders_semantic_versions_newest_first():
    names = ["2.06.json", "2.06.1.json", "2.06.10.json", "2.06.2.json"]
    ordered = sorted(names, key=F._policy_sort_key, reverse=True)
    assert ordered == ["2.06.10.json", "2.06.2.json", "2.06.1.json", "2.06.json"]


def test_load_policies_loads_both_2061_and_206_newest_first():
    # 2.07.02, 2.07.01 and 2.07 (the 2.07 layout) come first:
    # test_format3_20702_policy.py, test_format3_20701_policy.py and
    # test_format3_207_policies.py.
    policies = [p for p in F.load_policies() if p.game.startswith("2.06")]
    assert [p.game for p in policies][:2] == ["2.06.1", "2.06"]
    assert [p.steam_build for p in policies][:2] == [27031466, 26949954]
    assert all(p.layouts == "2.06" for p in policies)


def test_2061_policy_counts_and_layout_field_hashes():
    raw_206 = json.loads((_WRITABLE / "2.06.json").read_text(encoding="utf-8"))
    raw_2061 = json.loads((_WRITABLE / "2.06.1.json").read_text(encoding="utf-8"))
    layout_206 = json.loads((_SCHEMAS / "2.06.json").read_text(encoding="utf-8"))

    assert raw_2061["format"] == F.POLICY_FORMAT
    assert raw_2061["game"] == "2.06.1"
    assert raw_2061["steam_build"] == 27031466
    assert raw_2061["paver"] == {
        "version": "2.6.1.1",
        "hex": "0200060001000100000006000000646c635f30310c000000753fe979",
    }
    assert len(raw_2061["tables"]) == 135
    assert sum(t["records"] for t in raw_2061["tables"].values()) == 311441
    assert sum(t["settable_fields"] for t in raw_2061["tables"].values()) == 1375
    assert set(raw_2061["excluded"]) == {"detectdetailinfo", "frameeventattrgroupinfo"}

    changed = set()
    for stem, pin in raw_2061["tables"].items():
        cls_spec = layout_206["classes"][pin["class"]]
        want_lay_sha = hashlib.sha256(
            json.dumps(cls_spec, separators=(",", ":")).encode()
        ).hexdigest()
        assert pin["layout_fields_sha256"] == want_lay_sha, stem
        old = raw_206["tables"][stem]
        if (pin["pabgb_sha256"], pin["pabgh_sha256"]) != (
            old["pabgb_sha256"], old["pabgh_sha256"]
        ):
            changed.add(stem)
    assert changed == {"characterinfo", "gimmickgroupinfo", "iteminfo", "stringinfo"}


def test_multi_policy_matches_either_build_and_refuses_unknown(monkeypatch):
    """When two builds pin different bytes of the same table, writes succeed
    against whichever build matches and refuse unknown bytes naming both builds."""
    body_a, header_a = _load_206("wantedinfo")
    # Build a valid second-build table by applying a real 2.06 write to wantedinfo.
    intent = Format3Intent(entry="", key=518, field="increase_price", op="set", new=4321)
    changes_a, refused_a = F.intents_to_changes_206(
        "wantedinfo.pabgb", body_a, header_a, [intent]
    )
    assert len(changes_a) == 1 and not refused_a

    buf = bytearray(body_a)
    off = changes_a[0]["offset"]
    new_b = bytes.fromhex(changes_a[0]["patched"])
    buf[off:off + len(new_b)] = new_b
    body_b = bytes(buf)
    assert body_b != body_a

    raw_a = json.loads((_WRITABLE / "2.06.json").read_text(encoding="utf-8"))
    raw_b = json.loads((_WRITABLE / "2.06.1.json").read_text(encoding="utf-8"))
    raw_b["tables"]["wantedinfo"]["pabgb_sha256"] = hashlib.sha256(body_b).hexdigest()
    raw_b["tables"]["wantedinfo"]["pabgb_size"] = len(body_b)
    pol_a = F.policy_from_dict(raw_a)
    pol_b = F.policy_from_dict(raw_b)
    monkeypatch.setattr(F, "load_policies", lambda: [pol_b, pol_a])

    # Build A (older policy) still matches and writes cleanly.
    ch1, ref1 = F.intents_to_changes_206(
        "wantedinfo.pabgb", body_a, header_a,
        [Format3Intent(entry="", key=518, field="increase_price", op="set", new=9999)],
    )
    assert len(ch1) == 1 and not ref1

    # Build B (newer policy) matches and writes cleanly.
    ch2, ref2 = F.intents_to_changes_206(
        "wantedinfo.pabgb", body_b, header_a,
        [Format3Intent(entry="", key=518, field="increase_price", op="set", new=8888)],
    )
    assert len(ch2) == 1 and not ref2

    # Unrecognized bytes refuse and name both checked Steam builds.
    body_unknown = body_a[:-1] + bytes([body_a[-1] ^ 0xFF])
    ch3, ref3 = F.intents_to_changes_206(
        "wantedinfo.pabgb", body_unknown, header_a,
        [Format3Intent(entry="", key=518, field="increase_price", op="set", new=7777)],
    )
    assert not ch3 and len(ref3) == 1
    why = ref3[0][1]
    assert "checked on" in why
    assert "Steam build 27031466" in why
    assert "Steam build 26949954" in why
