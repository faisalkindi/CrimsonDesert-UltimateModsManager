"""XML patches for the game's part descriptors, as new item mods ship them.

* ``<insert into="ShrinkTag" match-Name="Vest">`` goes into that one
  element, not into every ``ShrinkTag``, with every element it holds.
* A game file that opens with a comment holding tags and ``>`` and has
  several roots can still be patched.
"""
from __future__ import annotations

import pytest
from lxml import etree

from cdumm.engine import xml_patch_handler as X


def _patched(tmp_path, xml: bytes, patch: str) -> bytes:
    p = tmp_path / "a.xml.patch"
    p.write_text(f"<xml-patch>{patch}</xml-patch>", encoding="utf-8")
    loaded, err = X.load_patch_file(p)
    assert err is None
    out, log = X.apply_patches(xml, [("m", loaded)])
    assert out is not None, log
    return out


@pytest.mark.parametrize("pick", ['match-Name="Vest"', 'key="Vest"'])
def test_an_insert_goes_into_the_element_it_names(tmp_path, pick):
    xml = (b'<R><Tag Name="Foot"><S>a</S></Tag>'
           b'<Tag Name="Vest"><S>b</S></Tag></R>')
    out = _patched(tmp_path, xml, f'<insert into="Tag" {pick}><S>n</S></insert>')
    assert out == (b'<R><Tag Name="Foot"><S>a</S></Tag>'
                   b'<Tag Name="Vest"><S>b</S><S>n</S></Tag></R>')


def test_a_leading_comment_with_tags_in_it_doesnt_stop_a_patch(tmp_path):
    xml = (b"\xef\xbb\xbf<!-- a > b, for example\n<Foot X=\"1\">\n-->\n"
           b"<One>\n<A/>\n</>\n\n<Two>\n</>\n")
    out = _patched(tmp_path, xml, '<insert into="Two"><N/></insert>')
    assert out.startswith(xml[:xml.index(b"<One>")])
    assert b"<A/>\n</One>\n\n<Two>" in out and out.count(b"<N/>") == 1
    assert b"<N/>" in out[out.index(b"<Two>"):]


@pytest.mark.parametrize("op, want", [
    ("insert into", "<S>a</S><S>b</S><N>1</N><N>2</N><!--c--><N>3</N>"),
    ("insert-before target", "<S>a</S><N>1</N><N>2</N><!--c--><N>3</N><S>b</S>"),
    ("insert-after target", "<S>a</S><N>1</N><N>2</N><!--c--><N>3</N><S>b</S>"),
    ("replace target", "<S>a</S><N>1</N><N>2</N><!--c--><N>3</N>"),
])
def test_every_element_of_an_operation_arrives_in_order(tmp_path, op, want):
    """Only the first one used to."""
    tag, attr = op.split()
    where = {"insert into": "//Tag", "insert-before target": "//S[2]",
             "insert-after target": "//S[1]", "replace target": "//S[2]"}[op]
    out = _patched(tmp_path, b"<R><Tag><S>a</S><S>b</S></Tag></R>",
                   f'<{tag} {attr}="{where}"><N>1</N><N>2</N><!--c--><N>3</N>'
                   f'</{tag}>')
    assert out.decode() == f"<R><Tag>{want}</Tag></R>"


def test_several_elements_go_into_every_match(tmp_path):
    out = _patched(tmp_path, b"<R><T/><T/></R>",
                   '<insert into="//T"><A/><B/></insert>')
    assert out == b"<R><T><A/><B/></T><T><A/><B/></T></R>"


def test_the_root_is_only_replaced_by_one_element(tmp_path):
    xml = b"<R><T/></R>"
    assert _patched(tmp_path, xml, '<replace target="/R"><A/><B/></replace>') \
        == xml
    assert _patched(tmp_path, xml, '<replace target="/R"><A><B/></A></replace>') \
        == b"<A><B/></A>"


def test_an_item_mods_two_new_tags_land_only_where_it_names_them(tmp_path):
    """Two new shoes with a tag each, as an item mod patches the rules for
    which part hides which. A tag that ended up in every list made its own
    shoe invisible, and the second tag was lost, so the foot showed through
    the other shoe."""
    names = ["Trousers", "Skin", "Shoe", "Shoe_Belt", "Coat"]
    xml = "<R><Depth><Shoe V=\"1\"/></Depth>" + "".join(
        f'<Tag Name="{n}"><Hide>Skin</Hide></Tag>' for n in names) + "</R>"
    two = '<Hide>NewA</Hide><Hide>NewB</Hide>'
    new = "".join(f'<Tag Name="{n}"><Hide>Trousers</Hide><Hide>Skin</Hide>'
                  f'</Tag>' for n in ("NewA", "NewB"))
    out = etree.fromstring(_patched(
        tmp_path, xml.encode(),
        '<insert into="Depth"><NewA V="2"/><NewB V="2"/></insert>'
        f'<insert-after find="Tag" match-Name="Shoe">{new}</insert-after>'
        f'<insert into="Tag" match-Name="Shoe_Belt">{two}</insert>'
        f'<insert into="Tag" match-Name="Coat">{two}</insert>'))
    assert [e.tag for e in out.find("Depth")] == ["Shoe", "NewA", "NewB"]
    assert {t.get("Name"): [h.text for h in t] for t in out.findall("Tag")} \
        == {"Trousers": ["Skin"], "Skin": ["Skin"], "Shoe": ["Skin"],
            "NewA": ["Trousers", "Skin"], "NewB": ["Trousers", "Skin"],
            "Shoe_Belt": ["Skin", "NewA", "NewB"],
            "Coat": ["Skin", "NewA", "NewB"]}
    assert [t.get("Name") for t in out.findall("Tag")] == [
        "Trousers", "Skin", "Shoe", "NewA", "NewB", "Shoe_Belt", "Coat"]
