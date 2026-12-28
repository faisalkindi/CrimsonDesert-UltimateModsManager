"""The members of game 2.07 tables whose value is a record key of
another (or the same) table: ``format3_207.REFS``.

Every entry holds on every record of game 2.07.03, in the base table
and in every DLC copy: each non-zero value there is a key of the
target table (its base table or a DLC copy of it). Re-proven by
tests/test_format3_207_refs_game.py. Generated from the proof run;
an entry with ``tag`` holds only when the value's VARIANT parent has
that tag, one with ``sibling_tag`` only when the sibling VARIANT has.
The generator narrows a catalog member to the target listed here; the
engine reads the catalog, and this list itself for a table the catalog
doesn't hold yet.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Ref:
    """A member whose value is a record key of ``target`` (a base
    stem)."""
    target: str
    #: the u32 at this byte offset of a bytes value (or of an 8-byte
    #: whole number)
    view: int | None = None
    #: only when the VARIANT parent has this tag
    tag: int | None = None
    #: only when the sibling VARIANT ``(name, tag)`` has this tag
    sibling_tag: tuple[str, int] | None = None
    #: what game 2.07.03's own tables show (one line)
    proof: str = ""


#: base stem -> layout path (codec member names, every list index as
#: ``[]``) -> the Ref, or a tuple of Refs when one member names
#: different tables by its tag or holds two keys (two views)
REFS: dict[str, dict[str, Ref | tuple[Ref, ...]]] = {
    "actionpointinfo": {
        '_actionPoint.m4':
            Ref('characterinfo', proof='base 1,986/1,986 (61 keys)'),
    },
    "actionrestrictionorderinfo": {
        '_skillInfo':
            Ref('skill', proof='base 4/4 (4 keys)'),
    },
    "aidialogstringinfo": {
        '_aiDialogTextList[].m0':
            Ref('dialogvoiceinfo', proof='base 6,887/6,887; dlc_01 11,221/11,221 (347 keys)'),
        '_aiDialogTextList[].m1[].m0.m0':
            Ref('dialogvoiceinfo', proof='base 20,484/20,484; dlc_01 27,452/27,452 (347 keys)'),
        '_aiDialogTextList[].m1[].m0.m1[]':
            Ref('stringinfo', proof='base 1,314/1,314; dlc_01 1,494/1,494 (92 keys)'),
        '_aiDialogTextList[].m1[].m0.m3':
            Ref('localstringinfo', proof='base 22,298/22,298; dlc_01 28,174/28,174 (28,022 keys)'),
        '_aiDialogTypeInfo':
            Ref('aidialogtypeinfo', proof='base 929/929; dlc_01 1,285/1,285 (165 keys)'),
        '_characterGroupInfoList[]':
            Ref('charactergroupinfo', proof='base 828/828; dlc_01 821/821 (99 keys)'),
        '_characterThreatData.value.m0[].m0[]':
            Ref('localstringinfo', view=0, proof='base 1,341/1,341 (1,340 keys)'),
    },
    "allygroupinfo": {
        '_addOnAllyGroupList[]':
            Ref('allygroupinfo', proof='base 257/257 (24 keys)'),
        '_interestingOrderList[]':
            Ref('allygroupinfo', proof='base 835/835 (24 keys)'),
        '_relationTypeList.m0[]':
            Ref('allygroupinfo', proof='base 429/429 (52 keys)'),
        '_relationTypeList.m1[]':
            Ref('allygroupinfo', proof='base 422/422 (38 keys)'),
        '_relationTypeList.m3[]':
            Ref('allygroupinfo', proof='base 17/17 (7 keys)'),
        '_relationTypeList.m4[]':
            Ref('allygroupinfo', proof='base 73/73 (14 keys)'),
        '_relationTypeList.m5[]':
            Ref('allygroupinfo', proof='base 452/452 (35 keys)'),
        '_relationTypeList.m6[]':
            Ref('allygroupinfo', proof='base 468/468 (49 keys)'),
    },
    "board": {
        '_boardDataGroupList[].m0.m6[].m1':
            Ref('iteminfo', proof='base 447/447; dlc_01 418/418 (198 keys)'),
    },
    "buffinfo": {
        '_buffDataList[].m1.value.pre.m2':
            Ref('patterndescriptioninfo', view=0, proof='base 1,610/1,610; dlc_01 1,622/1,622 (215 keys)'),
        '_buffDataList[].m1.value.pre.m5[]':
            Ref('equiptypeinfo', proof='base 16/16 (9 keys)'),
        '_buffDataList[].m1.value.value.v.m0.value[]':
            Ref('actionrestrictionorderinfo', view=4, proof='base 7/7; dlc_01 7/7 (4 keys)'),
        '_buffDataList[].m1.value.value.v.m0[]':
            Ref('skill', proof='base 190/190; dlc_01 298/298 (85 keys)'),
        '_elementalStatusInfo':
            Ref('statusinfo', proof='base 8/8; dlc_01 8/8 (3 keys)'),
    },
    "characterappearanceindexinfo": {
        '_appearanceName':
            Ref('stringinfo', proof='base 8,415/8,415; dlc_01 8,683/8,683 (5,337 keys)'),
        '_characterEditName':
            Ref('stringinfo', proof='base 8,415/8,415; dlc_01 8,683/8,683 (957 keys)'),
        '_characterInfo':
            Ref('characterinfo', proof='base 8,415/8,415; dlc_01 8,683/8,683 (7,607 keys)'),
    },
    "charactergroupinfo": {
        '_characterInfoList[]':
            Ref('characterinfo', proof='base 59,673/59,673; dlc_01 60,256/60,256 (7,456 keys)'),
        '_groupAllyGroupList[]':
            Ref('allygroupinfo', proof='base 128/128; dlc_01 129/129 (13 keys)'),
        '_groupFactionList[]':
            Ref('faction', proof='base 239/239; dlc_01 139/139 (60 keys)'),
        '_groupJobInfoList[]':
            Ref('jobinfo', proof='base 591/591; dlc_01 517/517 (106 keys)'),
        '_groupName':
            Ref('stringinfo', proof='base 518/518; dlc_01 417/417 (518 keys)'),
        '_groupRegionInfoList[]':
            Ref('regioninfo', proof='base 278/278; dlc_01 246/246 (28 keys)'),
        '_groupTribeList[]':
            Ref('tribeinfo', proof='base 1,149/1,149; dlc_01 785/785 (124 keys)'),
        '_groupWeaponTypeList[]':
            Ref('stringinfo', proof='base 2,696/2,696; dlc_01 1,452/1,452 (44 keys)'),
    },
    "characterinfo": {
        '_Mercenary.v.value.m0':
            Ref('allygroupinfo', proof='base 767/767; dlc_01 896/896 (14 keys)'),
        '_Mercenary.v.value.m2[]':
            Ref('skill', view=0, proof='base 1,779/1,779; dlc_01 1,934/1,934 (24 keys)'),
        '_Origin.v.m0':
            Ref('allygroupinfo', proof='base 7,315/7,315; dlc_01 7,600/7,600 (22 keys)'),
        '_Origin.v.m2[]':
            Ref('skill', view=0, proof='base 4,369/4,369; dlc_01 4,574/4,574 (162 keys)'),
        '_additionalPartsDataList.v.value[].m1[]':
            Ref('stringinfo', proof='base 624/624; dlc_01 624/624 (11 keys)'),
        '_appearanceName.v':
            Ref('stringinfo', proof='base 7,315/7,315; dlc_01 7,600/7,600 (4,692 keys)'),
        '_bulletItem.v':
            Ref('iteminfo', view=4, proof='base 185/185; dlc_01 191/191 (26 keys)'),
        '_callVehicleGimmickInfo':
            Ref('gimmickinfo', proof='base 3/3; dlc_01 3/3 (3 keys)'),
        '_characterFriendlyItemDataList.v.v[].m0':
            Ref('iteminfo', view=0, proof='base 16,848/16,848; dlc_01 17,482/17,482 (162 keys)'),
        '_characterFriendlyKnowledgeDataList.v.m0[]':
            Ref('knowledgeinfo', view=0, proof='base 11,834/11,834; dlc_01 12,760/12,760 (219 keys)'),
        '_characterFriendlyKnowledgeDataList.v.m1[]':
            Ref('knowledgeinfo', view=0, proof='base 3,439/3,439; dlc_01 3,602/3,602 (100 keys)'),
        '_characterGroupInfoList.v[]':
            Ref('charactergroupinfo', proof='base 59,673/59,673; dlc_01 61,725/61,725 (529 keys)'),
        '_characterInteractionOverrideDataList.v.value[].m0.value.m5[].m0.v.value.m0.value.m0.value.value.m0':
            Ref('knowledgeinfo', proof='base 58/58; dlc_01 58/58 (58 keys)'),
        '_characterInteractionOverrideDataList.v.value[].m0.value.m5[].m0.v.value.m0.value.m0.value.value.value.m0':
            Ref('knowledgeinfo', proof='base 58/58; dlc_01 58/58 (58 keys)'),
        '_characterLevelDataList.v.v[].m1[]':
            Ref('skill', proof='base 1,874/1,874; dlc_01 2,837/2,837 (66 keys)'),
        '_characterLevelDataList.v.v[].m2[]':
            Ref('skill', proof='base 4,591/4,591; dlc_01 5,581/5,581 (58 keys)'),
        '_characterRegionInfoList.v[]':
            Ref('regioninfo', proof='base 11,163/11,163; dlc_01 11,522/11,522 (55 keys)'),
        '_characterRewardDataList.v.v[]':
            Ref('dropsetinfo', view=0, proof='base 20,479/20,479; dlc_01 21,268/21,268 (771 keys)'),
        '_characterTribeAndGenderString':
            Ref('stringinfo', proof='base 7,315/7,315; dlc_01 7,600/7,600 (307 keys)'),
        '_characterWeaponType.v':
            Ref('stringinfo', proof='base 7,315/7,315; dlc_01 7,600/7,600 (75 keys)'),
        '_convertItemInfo':
            Ref('iteminfo', proof='base 175/175; dlc_01 223/223 (202 keys)'),
        '_detectReactionInfo':
            Ref('detectreactioninfo', proof='base 7,315/7,315; dlc_01 7,600/7,600 (19 keys)'),
        '_dialogVoiceInfo':
            Ref('dialogvoiceinfo', proof='base 6,565/6,565; dlc_01 6,706/6,706 (456 keys)'),
        '_dockingChildDataList.v.v.value[].m0':
            Ref('gimmickinfo', proof='base 1,446/1,446; dlc_01 2,052/2,052 (736 keys)'),
        '_dockingChildDataList.v.v.value[].m1':
            Ref('characterinfo', proof='base 21/21; dlc_01 43/43 (11 keys)'),
        '_dockingChildDataList.v.v.value[].m2':
            Ref('iteminfo', proof='base 197/197; dlc_01 199/199 (67 keys)'),
        '_elementalMaterialInfoList.v[]':
            Ref('elementalmaterialinfo', view=4, proof='base 21,945/21,945; dlc_01 22,800/22,800 (18 keys)'),
        '_equipItemInfoList.v[]': (
            Ref('iteminfo', view=0, proof='base 15,595/15,595; dlc_01 15,964/15,964 (2,348 keys)'),
            Ref('dropsetinfo', view=4, proof='base 218/218; dlc_01 219/219 (4 keys)'),
        ),
        '_factionInfo':
            Ref('faction', proof='base 2,303/2,303; dlc_01 2,361/2,361 (106 keys)'),
        '_farmBreedingResultList.v.value[]':
            Ref('characterinfo', proof='base 129/129; dlc_01 168/168 (164 keys)'),
        '_farmBreedingTargetList.v.value[]':
            Ref('characterinfo', proof='base 155/155; dlc_01 194/194 (178 keys)'),
        '_farmDropInfoList.v.value[]':
            Ref('dropsetinfo', proof='base 16/16; dlc_01 19/19 (8 keys)'),
        '_grownTargetKeyList.v.v.value[]':
            Ref('characterinfo', proof='base 30/30; dlc_01 30/30 (14 keys)'),
        '_interactionCategoryGroupInfo':
            Ref('categorygroupinfo', proof='base 6,798/6,798; dlc_01 6,985/6,985 (11 keys)'),
        '_interactionInfoList.v[]':
            Ref('interactioninfo', proof='base 125,054/125,054; dlc_01 127,838/127,838 (147 keys)'),
        '_interactionInfoListWithRecursiveChild.v[]':
            Ref('interactioninfo', proof='base 133,740/133,740; dlc_01 296,216/296,216 (182 keys)'),
        '_jobInfo':
            Ref('jobinfo', proof='base 7,315/7,315; dlc_01 7,600/7,600 (196 keys)'),
        '_knowledgeInfo':
            Ref('knowledgeinfo', proof='base 4,006/4,006; dlc_01 4,239/4,239 (1,410 keys)'),
        '_mercenaryDropInfoList.v.value[]':
            Ref('dropsetinfo', proof='base 143/143; dlc_01 169/169 (3 keys)'),
        '_mercenaryInfo.v':
            Ref('mercenaryinfo', proof='base 879/879; dlc_01 1,254/1,254 (20 keys)'),
        '_npcInfo.v':
            Ref('npcinfo', proof='base 552/552; dlc_01 582/582 (582 keys)'),
        '_personalityInfo.v':
            Ref('personalityinfo', proof='base 13/13; dlc_01 13/13 (13 keys)'),
        '_shipStationDataList.v.v.value[].m2': (
            Ref('stringinfo', view=20, proof='dlc_01 309/309 (7 keys)'),
            Ref('stringinfo', view=24, proof='dlc_01 309/309 (7 keys)'),
            Ref('stringinfo', view=28, proof='dlc_01 309/309 (7 keys)'),
        ),
        '_skeletonName':
            Ref('stringinfo', proof='base 7,315/7,315; dlc_01 7,600/7,600 (104 keys)'),
        '_skillInfoBySpawnList.v.value[]':
            Ref('skill', view=0, proof='base 195/195; dlc_01 195/195 (12 keys)'),
        '_stageInfoForNpcShopList.v.value[]':
            Ref('stageinfo', proof='base 523/523; dlc_01 542/542 (542 keys)'),
        '_statusGroupInfo.v':
            Ref('statusgroupinfo', proof='base 7,315/7,315; dlc_01 7,600/7,600 (7 keys)'),
        '_tribeEffectHash.v':
            Ref('tribeinfo', proof='base 7,315/7,315; dlc_01 7,600/7,600 (253 keys)'),
        '_tribeInfoWrapper':
            Ref('tribeinfo', proof='base 7,315/7,315; dlc_01 7,600/7,600 (253 keys)'),
        '_uiMapTextureInfo':
            Ref('uimaptextureinfo', proof='base 734/734; dlc_01 796/796 (79 keys)'),
        '_vehicleInfo.v':
            Ref('vehicleinfo', proof='base 432/432; dlc_01 515/515 (41 keys)'),
    },
    "conditioninfo": {
        '_gameCondition.v.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m1.value.value.value':
            Ref('iteminfo', view=0, proof='base 1/1; dlc_01 3/3 (at least 2 keys)'),
        '_gameCondition.v.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m1.value.value.value':
            Ref('iteminfo', view=0, proof='base 1/1; dlc_01 4/4 (at least 3 keys)'),
        '_gameCondition.v.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m1.value.value.value':
            Ref('characterinfo', view=0, proof='base 1/1; dlc_01 4/4 (at least 3 keys)'),
        '_gameCondition.v.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m1.value.value.value':
            Ref('characterinfo', view=0, proof='base 1/1; dlc_01 4/4 (at least 3 keys)'),
        '_gameCondition.v.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m1.value.value.value':
            Ref('characterinfo', view=0, proof='base 1/1; dlc_01 4/4 (at least 3 keys)'),
        '_gameCondition.v.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m1.value.value.value':
            Ref('characterinfo', view=0, proof='base 1/1; dlc_01 4/4 (at least 3 keys)'),
        '_gameCondition.v.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m1.value.value.value':
            Ref('multichangeinfo', view=0, proof='base 1/1; dlc_01 7/7 (at least 6 keys)'),
        '_gameCondition.v.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m1.value.value.value':
            Ref('iteminfo', view=0, proof='base 1/1; dlc_01 8/8 (at least 7 keys)'),
        '_gameCondition.v.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m1.value.value.value':
            Ref('iteminfo', view=0, proof='base 1/1; dlc_01 8/8 (at least 7 keys)'),
        '_gameCondition.v.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.m1.value.value.value':
            Ref('iteminfo', view=0, proof='base 1/1; dlc_01 12/12 (at least 11 keys)'),
        '_gameCondition.v.value.m0.value.m1.value.m0.value.m1.value.value.m0':
            Ref('multichangeinfo', proof='base 8/8; dlc_01 8/8 (3 keys)'),
    },
    "contentsphaseinfo": {
        '_enableButtonUIComponentName':
            Ref('stringinfo', proof='base 11/11 (5 keys)'),
    },
    "crafttoolgroupinfo": {
        '_craftToolInfoList[]':
            Ref('crafttoolinfo', proof='base 19/19 (19 keys)'),
        '_materialInventoryInfoList[]':
            Ref('inventory', proof='base 45/45 (6 keys)'),
    },
    "crafttoolinfo": {
        '_craftToolGroupInfo':
            Ref('crafttoolgroupinfo', proof='base 19/19 (12 keys)'),
    },
    "dropsetinfo": {
        '_list[].m0.v.value.v.m0': (
            Ref('iteminfo', sibling_tag=("m1", 0), proof='base 17,288/17,288; dlc_01 18,790/18,790 (3,326 keys)'),
            Ref('characterinfo', sibling_tag=("m1", 1), proof='base 98/98; dlc_01 355/355 (342 keys)'),
            Ref('characterinfo', sibling_tag=("m1", 3), proof='base 15/15; dlc_01 15/15 (14 keys)'),
            Ref('knowledgeinfo', sibling_tag=("m1", 4), proof='base 1,681/1,681; dlc_01 1,712/1,712 (1,529 keys)'),
            Ref('sublevelinfo', sibling_tag=("m1", 6), proof='base 168/168; dlc_01 169/169 (8 keys)'),
            Ref('characterinfo', sibling_tag=("m1", 7), proof='base 112/112; dlc_01 112/112 (112 keys)'),
        ),
        '_list[].m0.v.value.v.m1.pre.m1.v.value.m0.value.m0.value.value.m0[]':
            Ref('regioninfo', proof='dlc_01 36/36 (36 keys)'),
        '_list[].m0.v.value.v.m1.value': (
            Ref('iteminfo', tag=0, proof='base 17,288/17,288; dlc_01 18,790/18,790 (3,326 keys)'),
            Ref('characterinfo', tag=1, proof='base 98/98; dlc_01 355/355 (342 keys)'),
            Ref('characterinfo', tag=3, proof='base 15/15; dlc_01 15/15 (14 keys)'),
            Ref('knowledgeinfo', tag=4, proof='base 1,681/1,681; dlc_01 1,712/1,712 (1,529 keys)'),
            Ref('sublevelinfo', tag=6, proof='base 168/168; dlc_01 169/169 (8 keys)'),
        ),
        '_list[].m0.v.value.v.m1.value.m2':
            Ref('characterinfo', proof='base 116/116; dlc_01 126/126 (117 keys)'),
    },
    "dyecolorgroupinfo": {
        '_iconPath':
            Ref('stringinfo', proof='base 10/10 (8 keys)'),
    },
    "effectinfo": {
        '_effectDataList[].m0.v.m1':
            Ref('equiptypeinfo', proof='base 26/26 (11 keys)'),
        '_effectDataList[].m0.v.m9[].m1.v.m2':
            Ref('stringinfo', view=0, proof='base 540/540; dlc_01 403/403 (148 keys)'),
    },
    "elementalmaterialinfo": {
        '_elementalMaterialStatDataList[]':
            Ref('elementalmaterialinfo', view=4, proof='base 43/43 (6 keys)'),
        '_elementalMaterialStateDataList[].m1[].m8': (
            Ref('skill', view=0, proof='base 11/11 (8 keys)'),
            Ref('skill', view=36, proof='base 40/40 (14 keys)'),
            Ref('skill', view=8, proof='base 5/5 (5 keys)'),
        ),
        '_parentMaterialKeyListDeprecatedXXX[]':
            Ref('elementalmaterialinfo', view=4, proof='base 43/43 (6 keys)'),
    },
    "entitlementinfo": {
        '_iconPath':
            Ref('stringinfo', proof='base 34/34; dlc_01 37/37 (7 keys)'),
        '_resultDropInfoList[]':
            Ref('dropsetinfo', proof='base 45/45; dlc_01 48/48 (23 keys)'),
    },
    "equipslotinfo": {
        '_list[].m0.m0[]':
            Ref('equiptypeinfo', proof='base 638/638 (111 keys)'),
        '_uiComponentName':
            Ref('stringinfo', proof='base 22/22 (7 keys)'),
    },
    "faction": {
        '_contributionSubLevelInfo':
            Ref('sublevelinfo', view=0, proof='base 6/6; dlc_01 4/4 (6 keys)'),
        '_factionEventDataList.m0[].m7[]':
            Ref('faction', proof='base 9/9; dlc_01 8/8 (9 keys)'),
        '_factionEventDataList.m1[].m2':
            Ref('faction', view=16, proof='base 3/3; dlc_01 2/2 (3 keys)'),
        '_factionEventDataList.m3[].m2': (
            Ref('questinfo', view=0, proof='base 311/311; dlc_01 261/261 (113 keys)'),
            Ref('faction', view=16, proof='base 301/301; dlc_01 261/261 (17 keys)'),
        ),
        '_factionEventDataList.m3[].m7[]':
            Ref('faction', proof='base 668/668; dlc_01 666/666 (15 keys)'),
        '_factionEventDataList.m3[].m8':
            Ref('skill', view=0, proof='base 195/195; dlc_01 171/171 (5 keys)'),
        '_factionEventDataList.m4[].m2': (
            Ref('questinfo', view=0, proof='base 248/248; dlc_01 196/196 (125 keys)'),
            Ref('faction', view=16, proof='base 238/238; dlc_01 194/194 (24 keys)'),
        ),
        '_factionEventDataList.m4[].m7[]':
            Ref('faction', proof='base 364/364; dlc_01 340/340 (20 keys)'),
        '_factionEventDataList.m4[].m8':
            Ref('skill', view=0, proof='base 110/110; dlc_01 96/96 (7 keys)'),
        '_factionEventDataList.m5[].m2': (
            Ref('faction', view=16, proof='base 255/255; dlc_01 203/203 (32 keys)'),
            Ref('missioninfo', view=8, proof='base 262/262; dlc_01 206/206 (214 keys)'),
        ),
        '_factionEventDataList.m5[].m6':
            Ref('stageinfo', proof='base 12/12; dlc_01 10/10 (10 keys)'),
        '_factionEventDataList.m5[].m7[]':
            Ref('faction', proof='base 42/42; dlc_01 6/6 (9 keys)'),
        '_factionEventDataList.m5[].m8':
            Ref('skill', view=0, proof='base 211/211; dlc_01 187/187 (7 keys)'),
        '_factionEventDataList.m6[].m2': (
            Ref('faction', view=16, proof='base 463/463; dlc_01 335/335 (61 keys)'),
            Ref('missioninfo', view=8, proof='base 471/471; dlc_01 335/335 (302 keys)'),
        ),
        '_factionEventDataList.m6[].m6':
            Ref('stageinfo', proof='base 168/168; dlc_01 116/116 (178 keys)'),
        '_factionEventDataList.m6[].m7[]':
            Ref('faction', proof='base 412/412; dlc_01 387/387 (22 keys)'),
        '_factionGroupInfo':
            Ref('factiongroup', proof='base 128/128; dlc_01 84/84 (8 keys)'),
        '_factionRelationGroupInfo':
            Ref('factionrelationgroup', proof='base 135/135; dlc_01 91/91 (5 keys)'),
        '_flagComponentName':
            Ref('stringinfo', proof='base 135/135; dlc_01 91/91 (118 keys)'),
        '_knowledgeInfo':
            Ref('knowledgeinfo', proof='base 135/135; dlc_01 91/91 (145 keys)'),
        '_stealthOptionList[].m1.v.value.m0.value.m0.value.m1.value.value.value.m0':
            Ref('iteminfo', proof='base 3/3 (at least 2 keys)'),
    },
    "factiongroup": {
        '_factionInfoList[]':
            Ref('faction', proof='base 128/128; dlc_01 63/63 (139 keys)'),
        '_knowledgeInfo':
            Ref('knowledgeinfo', proof='base 7/7; dlc_01 3/3 (8 keys)'),
    },
    "factionmanagement": {
        '_customerDataList[].m12[]':
            Ref('characterinfo', proof='dlc_01 168/168 (47 keys)'),
        '_gameAdviceInfoList[]':
            Ref('gameadviceinfo', proof='dlc_01 90/90 (5 keys)'),
        '_gimmickStructure':
            Ref('gimmickinfo', proof='dlc_01 20/20 (20 keys)'),
        '_levelDataList[].m0[]':
            Ref('iteminfo', proof='dlc_01 142/142 (120 keys)'),
        '_levelDataList[].m1[].m0[]':
            Ref('dropsetinfo', proof='dlc_01 108/108 (69 keys)'),
        '_managementBaseBuffData.m3[]':
            Ref('managementbuffinfo', proof='dlc_01 18/18 (18 keys)'),
        '_managementGimmickDataList[].m0':
            Ref('gimmickinfo', proof='dlc_01 193/193 (34 keys)'),
        '_managementGimmickTagNameList[].m1':
            Ref('localstringinfo', proof='dlc_01 109/109 (22 keys)'),
        '_managementHouseInfo':
            Ref('houseinfo', proof='dlc_01 18/18 (18 keys)'),
        '_managementNameString':
            Ref('localstringinfo', proof='dlc_01 18/18 (4 keys)'),
        '_needsDataList[].m4':
            Ref('gimmickinfo', proof='dlc_01 443/443 (1 keys)'),
        '_needsDataList[].m5':
            Ref('iteminfo', proof='dlc_01 898/898 (180 keys)'),
        '_scoreDataList[].m3':
            Ref('localstringinfo', proof='dlc_01 90/90 (5 keys)'),
        '_scoreDataList[].m4':
            Ref('factionmanagement', proof='dlc_01 90/90 (18 keys)'),
        '_workerDataList[].m12[]':
            Ref('characterinfo', proof='dlc_01 38/38 (1 keys)'),
        '_workerDataList[].m8':
            Ref('statusinfo', proof='dlc_01 38/38 (7 keys)'),
        '_zoneList[]':
            Ref('factionnode', proof='dlc_01 20/20 (20 keys)'),
    },
    "factionnode": {
        '_factionBlockadingDataList[].m0.m0.v.value.m0.value.m0.value.value.m0':
            Ref('questinfo', proof='base 282/282; dlc_01 216/216 (208 keys)'),
        '_factionBlockadingDataList[].m0.m1':
            Ref('faction', proof='base 687/687; dlc_01 423/423 (49 keys)'),
        '_factionBlockadingDataList[].m0.m8[]':
            Ref('faction', proof='base 289/289; dlc_01 266/266 (13 keys)'),
        '_factionBlockadingDataList[].m0.m9':
            Ref('questinfo', proof='base 713/713; dlc_01 452/452 (289 keys)'),
        '_factionConquerDataList[].m1':
            Ref('faction', proof='base 121/121; dlc_01 45/45 (59 keys)'),
        '_factionEventDataList.m3[].m7[]':
            Ref('faction', proof='base 102/102; dlc_01 102/102 (13 keys)'),
        '_factionEventDataList.m4[].m7[]':
            Ref('faction', proof='base 48/48; dlc_01 48/48 (13 keys)'),
        '_factionEventDataList.m6[].m7[]':
            Ref('faction', proof='base 53/53; dlc_01 53/53 (13 keys)'),
        '_factionScheduleInfoList[].m10.m0':
            Ref('dropsetinfo', view=0, proof='base 246/246; dlc_01 126/126 (270 keys)'),
        '_factionScheduleInfoList[].m11': (
            Ref('faction', view=0, proof='base 234/234; dlc_01 67/67 (16 keys)'),
            Ref('skill', view=4, proof='base 149/149; dlc_01 61/61 (14 keys)'),
        ),
        '_factionScheduleInfoList[].m12[].m0.v.value.m0.value.m0.value.m1.value.value.m0':
            Ref('multichangeinfo', proof='base 4/4; dlc_01 18/18 (at least 3 keys)'),
        '_factionScheduleInfoList[].m12[].m0.v.value.m0.value.m0.value.m1.value.value.value.m0':
            Ref('faction', proof='base 20/20; dlc_01 7/7 (at least 22 keys)'),
        '_knowledgeInfo':
            Ref('knowledgeinfo', proof='base 1,120/1,120; dlc_01 761/761 (1,260 keys)'),
        '_religionEffectRegionInfoList[]':
            Ref('regioninfo', proof='base 10/10 (3 keys)'),
        '_religionSubLevelInfo':
            Ref('sublevelinfo', proof='base 10/10 (3 keys)'),
        '_researchDataList[].m1.m3':
            Ref('stringinfo', proof='base 44/44 (44 keys)'),
        '_royalSupplyInfo':
            Ref('royalsupply', proof='base 4/4 (4 keys)'),
        '_skillTreeInfo':
            Ref('skilltreeinfo', proof='base 6/6 (6 keys)'),
        '_storeInfo':
            Ref('storeinfo', proof='base 36/36; dlc_01 12/12 (33 keys)'),
    },
    "factionnodespawninfo": {
        '_factionNodeInfo':
            Ref('factionnode', proof='base 1,120/1,120; dlc_01 142/142 (1,262 keys)'),
    },
    "factionoperationgroupinfo": {
        '_iconPathStringInfo':
            Ref('stringinfo', proof='base 9/9 (9 keys)'),
    },
    "factionreblockadinginfo": {
        '_factionNodeList[]':
            Ref('factionnode', proof='base 125/125 (125 keys)'),
    },
    "factionspawndatainfo": {
        '_gimmickSpawnDataList[].m1':
            Ref('charactergroupinfo', proof='base 103/103; dlc_01 2/2 (35 keys)'),
        '_patrolSpawnData.value.m1[].m2[].m1[]':
            Ref('characterinfo', view=0, proof='base 69/69; dlc_01 321/321 (58 keys)'),
        '_scheduleSpawnInfo.value[].m1':
            Ref('charactergroupinfo', proof='base 190/190; dlc_01 5/5 (66 keys)'),
        '_sequencerSpawnInfo.value[]':
            Ref('sequencerspawninfo', proof='base 388/388; dlc_01 16/16 (10 keys)'),
    },
    "fieldreviveinfo": {
        '_exceptLevelGimmickSceneObjectInfoList[]':
            Ref('levelgimmicksceneobjectinfo', proof='dlc_01 3/3 (3 keys)'),
        '_regionInfoList[]':
            Ref('regioninfo', proof='dlc_01 13/13 (13 keys)'),
    },
    "gameadvicegroupinfo": {
        '_gameAdviceGroupIconPath':
            Ref('stringinfo', proof='base 8/8; dlc_01 8/8 (8 keys)'),
        '_gameAdviceInfoList[]':
            Ref('gameadviceinfo', proof='base 482/482; dlc_01 540/540 (540 keys)'),
    },
    "gameadviceinfo": {
        '_gameAdviceGroupInfo':
            Ref('gameadvicegroupinfo', proof='base 482/482; dlc_01 491/491 (8 keys)'),
    },
    "gameeventhandler": {
        '_gameEventHandlerData.value.v.value':
            Ref('gameadviceinfo', view=4, proof='base 355/355; dlc_01 348/348 (234 keys)'),
    },
    "gameplaytrigger": {
        '_factionManagementInfo':
            Ref('factionmanagement', proof='dlc_01 20/20 (20 keys)'),
        '_functionDataList[].m0.m3[].m0.m0':
            Ref('stringinfo', view=0, proof='dlc_01 6/6 (6 keys)'),
        '_functionDataList[].m0.m5.m0':
            Ref('skill', view=0, proof='base 3/3; dlc_01 7/7 (6 keys)'),
        '_playerConditionInfo':
            Ref('conditioninfo', proof='base 94/94; dlc_01 126/126 (112 keys)'),
        '_targetDataList[].m0.value': (
            Ref('gimmickinfo', tag=0, proof='base 6/6; dlc_01 6/6 (4 keys)'),
            Ref('iteminfo', tag=2, proof='base 36/36; dlc_01 36/36 (36 keys)'),
        ),
        '_uiMapTextureInfo':
            Ref('uimaptextureinfo', proof='base 12/12; dlc_01 13/13 (13 keys)'),
    },
    "gameversiondatainfo": {
        '_restoreItemDataByGameVersion[].m0':
            Ref('iteminfo', proof='base 7/7; dlc_01 1/1 (8 keys)'),
    },
    "gimmickgateconnection": {
        '_destGateInfo':
            Ref('gimmickgateinfo', proof='base 242/242 (209 keys)'),
    },
    "gimmickgroupinfo": {
        '_combinationLinkDataList[].m0':
            Ref('gimmickgroupinfo', proof='base 190/190; dlc_01 190/190 (35 keys)'),
        '_combinationLinkDataList[].m4':
            Ref('gimmickgroupinfo', proof='base 190/190; dlc_01 190/190 (45 keys)'),
        '_elementalMaterialInfoList[]':
            Ref('elementalmaterialinfo', view=4, proof='base 2,007/2,007; dlc_01 2,256/2,256 (15 keys)'),
        '_gimmickAliasDataList[].m0':
            Ref('knowledgeinfo', view=8, proof='base 784/784; dlc_01 831/831 (808 keys)'),
        '_gimmickInfoList[]':
            Ref('gimmickinfo', proof='base 14,227/14,227; dlc_01 15,487/15,487 (15,622 keys)'),
        '_mainGimmickGroupInfoOfCombination':
            Ref('gimmickgroupinfo', proof='base 74/74; dlc_01 77/77 (51 keys)'),
        '_sequencerLevelAllowGimmickEventKeyList[]':
            Ref('gimmickeventtableinfo', proof='base 149/149; dlc_01 148/148 (15 keys)'),
        '_unlockableIDataList[].m1[]':
            Ref('iteminfo', proof='base 17/17; dlc_01 17/17 (14 keys)'),
        '_unlockableIDataList[].m2[]':
            Ref('missioninfo', proof='base 30/30; dlc_01 31/31 (28 keys)'),
    },
    "gimmickinfo": {
        '_allyGroupInfo':
            Ref('allygroupinfo', proof='base 14,227/14,227; dlc_01 15,487/15,487 (7 keys)'),
        '_breakableObjectInfo':
            Ref('breakableobjectinfo', proof='base 14,227/14,227; dlc_01 15,487/15,487 (8 keys)'),
        '_buyableDropItem.value.v.m0':
            Ref('iteminfo', proof='base 254/254; dlc_01 255/255 (127 keys)'),
        '_buyableDropItem.value.v.m1.value':
            Ref('iteminfo', proof='base 254/254; dlc_01 255/255 (127 keys)'),
        '_convertItemInfo':
            Ref('iteminfo', proof='base 1,187/1,187; dlc_01 1,780/1,780 (1,781 keys)'),
        '_craftTitleLocalString.v':
            Ref('localstringinfo', proof='base 14/14; dlc_01 18/18 (7 keys)'),
        '_dropInfoDataList.value[].m0.value.v.m0': (
            Ref('iteminfo', sibling_tag=("m1", 0), proof='base 3,142/3,142; dlc_01 4,637/4,637 (783 keys)'),
            Ref('knowledgeinfo', sibling_tag=("m1", 4), proof='base 3,350/3,350; dlc_01 3,600/3,600 (710 keys)'),
        ),
        '_dropInfoDataList.value[].m0.value.v.m1.pre.m0.v.value.m0.value.m0.value.m0.value.m0.value.m0.value.value.m0[]':
            Ref('regioninfo', proof='dlc_01 9/9 (3 keys)'),
        '_dropInfoDataList.value[].m0.value.v.m1.pre.m0.v.value.m0.value.m0.value.m0.value.m0.value.m1.value.value.m0[]':
            Ref('regioninfo', proof='dlc_01 9/9 (3 keys)'),
        '_dropInfoDataList.value[].m0.value.v.m1.pre.m0.v.value.m0.value.m0.value.m0.value.m1.value.value.m0[]':
            Ref('regioninfo', proof='dlc_01 13/13 (4 keys)'),
        '_dropInfoDataList.value[].m0.value.v.m1.pre.m0.v.value.m0.value.m0.value.m0.value.value.m0[]':
            Ref('regioninfo', proof='dlc_01 13/13 (4 keys)'),
        '_dropInfoDataList.value[].m0.value.v.m1.pre.m0.v.value.m0.value.m0.value.m1.value.value.m0[]':
            Ref('regioninfo', proof='dlc_01 26/26 (8 keys)'),
        '_dropInfoDataList.value[].m0.value.v.m1.pre.m0.v.value.m0.value.m0.value.value.m0[]':
            Ref('regioninfo', proof='dlc_01 50/50 (15 keys)'),
        '_dropInfoDataList.value[].m0.value.v.m1.value': (
            Ref('iteminfo', tag=0, proof='base 3,142/3,142; dlc_01 4,637/4,637 (783 keys)'),
            Ref('knowledgeinfo', tag=4, proof='base 3,350/3,350; dlc_01 3,600/3,600 (710 keys)'),
        ),
        '_dropSetInfoList.value[]':
            Ref('dropsetinfo', view=0, proof='base 376/376; dlc_01 383/383 (58 keys)'),
        '_elementalMaterialInfoList.v[]':
            Ref('elementalmaterialinfo', view=4, proof='base 42,681/42,681; dlc_01 46,461/46,461 (24 keys)'),
        '_eventKeyGuideList.value[].m0.m0':
            Ref('gimmickeventtableinfo', proof='base 9/9; dlc_01 9/9 (3 keys)'),
        '_eventKeyGuideList.value[].m0.m1':
            Ref('localstringinfo', proof='base 9/9; dlc_01 9/9 (3 keys)'),
        '_gimmickAttachTargetDataList.value[].m0':
            Ref('gimmickinfo', view=0, proof='base 250/250; dlc_01 281/281 (195 keys)'),
        '_gimmickGroupInfo':
            Ref('gimmickgroupinfo', proof='base 14,227/14,227; dlc_01 15,487/15,487 (1,674 keys)'),
        '_gimmickInteractionOverrideDataList.value[].m0.value.m0':
            Ref('interactioninfo', proof='base 20,472/20,472; dlc_01 22,059/22,059 (207 keys)'),
        '_housingObjectInfo':
            Ref('housingobjectinfo', proof='base 707/707; dlc_01 1,169/1,169 (1,169 keys)'),
        '_inspectDataList.value[].m5':
            Ref('characterinfo', proof='base 90/90; dlc_01 100/100 (3 keys)'),
        '_inspectDataList.value[].m8':
            Ref('knowledgeinfo', proof='base 84/84; dlc_01 97/97 (96 keys)'),
        '_knowledgeInfo.v':
            Ref('knowledgeinfo', proof='base 72/72; dlc_01 77/77 (77 keys)'),
        '_sealData.value.m2':
            Ref('stringinfo', proof='base 287/287; dlc_01 358/358 (327 keys)'),
        '_summonCharacterDataList.value[].m0.m2':
            Ref('characterinfo', proof='base 13/13; dlc_01 15/15 (9 keys)'),
        '_summonCharacterDataList.value[].m0.m3':
            Ref('charactergroupinfo', proof='base 8/8; dlc_01 8/8 (7 keys)'),
        '_summonGimmickDataList.value[].m0.m0':
            Ref('gimmickinfo', proof='base 112/112; dlc_01 166/166 (44 keys)'),
        '_summonRandomDataList.value[].m0.m1[].m0':
            Ref('iteminfo', view=0, proof='base 34/34; dlc_01 34/34 (21 keys)'),
        '_triggerCheckTargetDataList.value[].m0.m1.value': (
            Ref('gimmickinfo', tag=2, proof='base 8/8; dlc_01 9/9 (7 keys)'),
            Ref('charactergroupinfo', tag=9, proof='base 24/24; dlc_01 25/25 (4 keys)'),
        ),
        '_uiMapTextureInfo':
            Ref('uimaptextureinfo', proof='base 28/28; dlc_01 28/28 (14 keys)'),
    },
    "globalgameevent": {
        '_conditionOptionDataList[].m0.v.value.m0.value.m0.value.m0.value.m0.value.m1.value.value.value.m0':
            Ref('characterinfo', proof='base 3/3; dlc_01 10/10 (6 keys)'),
        '_executeData.value.value.m3[]':
            Ref('characterinfo', proof='dlc_01 211/211 (32 keys)'),
        '_executeData.value.value.m4.m0':
            Ref('stringinfo', view=0, proof='base 79/79 (41 keys)'),
        '_globalGameEventGroupInfo':
            Ref('globalgameeventgroup', proof='base 194/194; dlc_01 322/322 (32 keys)'),
    },
    "globalgameeventgroup": {
        '_globalGameEventInfoList[]':
            Ref('globalgameevent', proof='base 194/194; dlc_01 322/322 (408 keys)'),
    },
    "globalstagesequencerinfo": {
        '_contentsPhaseInfo':
            Ref('contentsphaseinfo', proof='base 2/2; dlc_01 8/8 (7 keys)'),
        '_sequencerDescList[].m0.v.m4.v.value.m3.v[].m0.v.m1[].m0.v.m2':
            Ref('characterinfo', proof='dlc_01 352/352 (88 keys)'),
    },
    "housingobjectgroupinfo": {
        '_childHousingObjectGroupInfoList[]':
            Ref('housingobjectgroupinfo', proof='base 27/27 (27 keys)'),
        '_housingObjectInfoList[]':
            Ref('housingobjectinfo', proof='base 717/717; dlc_01 663/663 (1,126 keys)'),
        '_iconPath':
            Ref('stringinfo', proof='base 32/32; dlc_01 18/18 (32 keys)'),
        '_parentHousingObjectGroupInfo':
            Ref('housingobjectgroupinfo', proof='base 27/27; dlc_01 18/18 (5 keys)'),
    },
    "housingobjectinfo": {
        '_gimmickInfo':
            Ref('gimmickinfo', proof='base 707/707; dlc_01 1,158/1,158 (1,169 keys)'),
        '_housingObjectGroupInfo':
            Ref('housingobjectgroupinfo', proof='base 717/717; dlc_01 1,115/1,115 (27 keys)'),
        '_unlockKnowledgeInfo':
            Ref('knowledgeinfo', proof='base 78/78; dlc_01 493/493 (136 keys)'),
    },
    "interactioninfo": {
        '_categoryInfo':
            Ref('categoryinfo', proof='base 476/476; dlc_01 521/521 (14 keys)'),
        '_childInteractionInfoList[]':
            Ref('interactioninfo', proof='base 4/4; dlc_01 68/68 (70 keys)'),
        '_interactionConditionDataList[].m1.m3':
            Ref('localstringinfo', proof='base 161/161; dlc_01 198/198 (24 keys)'),
        '_interactionPivotList[].m28':
            Ref('dropsetinfo', proof='base 14/14; dlc_01 55/55 (7 keys)'),
        '_interactionTag[]':
            Ref('stringinfo', proof='base 511/511; dlc_01 669/669 (55 keys)'),
        '_targetInteractionInfoList[]':
            Ref('interactioninfo', proof='base 13/13; dlc_01 13/13 (13 keys)'),
    },
    "inventory": {
        '_collectionItemList[]':
            Ref('iteminfo', view=0, proof='base 1,007/1,007; dlc_01 1,271/1,271 (1,271 keys)'),
        '_inventoryMoveDataList[].m0.m2':
            Ref('inventory', proof='base 48/48; dlc_01 43/43 (16 keys)'),
        '_inventoryMoveDataList[].m0.m3':
            Ref('inventory', proof='base 9/9; dlc_01 9/9 (5 keys)'),
        '_inventoryMoveDataList[].m0.m4':
            Ref('localstringinfo', proof='base 48/48; dlc_01 43/43 (10 keys)'),
        '_inventoryMoveDataList[].m0.m6':
            Ref('localstringinfo', proof='base 46/46; dlc_01 41/41 (8 keys)'),
        '_inventoryMoveDataList[].m0.m7[]': (
            Ref('iteminfo', view=0, proof='base 320/320; dlc_01 597/597 (138 keys)'),
            Ref('iteminfo', view=4, proof='base 320/320; dlc_01 597/597 (138 keys)'),
        ),
        '_keyGuideLocalStringInfo':
            Ref('localstringinfo', proof='base 12/12; dlc_01 9/9 (8 keys)'),
    },
    "itemgroupinfo": {
        '_itemGroupInfoList[]':
            Ref('itemgroupinfo', proof='base 3,343/3,343; dlc_01 3,562/3,562 (1,707 keys)'),
        '_itemInfoList[]':
            Ref('iteminfo', proof='base 55,769/55,769; dlc_01 63,912/63,912 (8,369 keys)'),
    },
    "iteminfo": {
        '_categoryInfo':
            Ref('categoryinfo', proof='base 7,073/7,073; dlc_01 8,208/8,208 (101 keys)'),
        '_changeCharacterDockingChildDataList.value[].m0':
            Ref('gimmickinfo', proof='base 30/30; dlc_01 321/321 (124 keys)'),
        '_convertItemInfoByDropNPC':
            Ref('iteminfo', proof='base 458/458; dlc_01 460/460 (33 keys)'),
        '_destroyEffectInfo':
            Ref('effectinfo', proof='base 733/733; dlc_01 771/771 (7 keys)'),
        '_dockingChildData.value.m0':
            Ref('gimmickinfo', proof='base 452/452; dlc_01 542/542 (206 keys)'),
        '_dropDefaultData.value.m1[]':
            Ref('iteminfo', proof='base 538/538; dlc_01 621/621 (89 keys)'),
        '_enchantDataList.value[].m0.m2[]': (
            Ref('iteminfo', view=0, proof='base 26,305/26,305; dlc_01 28,765/28,765 (11 keys)'),
            Ref('iteminfo', view=16, proof='base 26,305/26,305; dlc_01 28,765/28,765 (11 keys)'),
        ),
        '_enchantDataList.value[].m0.m3[]':
            Ref('buffinfo', view=0, proof='base 3,541/3,541; dlc_01 4,551/4,551 (116 keys)'),
        '_equipPassiveSkillList.value[]':
            Ref('skill', view=0, proof='base 592/592; dlc_01 632/632 (106 keys)'),
        '_equipTypeInfo':
            Ref('equiptypeinfo', proof='base 3,258/3,258; dlc_01 3,506/3,506 (100 keys)'),
        '_gimmickInfo':
            Ref('gimmickinfo', proof='base 7,007/7,007; dlc_01 8,137/8,137 (1,884 keys)'),
        '_inspectDataList.value[].m5':
            Ref('characterinfo', proof='base 1,546/1,546; dlc_01 1,862/1,862 (196 keys)'),
        '_inspectDataList.value[].m8':
            Ref('knowledgeinfo', proof='base 1,347/1,347; dlc_01 1,618/1,618 (1,278 keys)'),
        '_itemEffectInfo':
            Ref('effectinfo', proof='base 81/81; dlc_01 81/81 (15 keys)'),
        '_itemGroupInfoList[]':
            Ref('itemgroupinfo', proof='base 55,769/55,769; dlc_01 62,881/62,881 (1,765 keys)'),
        '_itemIconList[].m0.m0':
            Ref('stringinfo', proof='base 7,239/7,239; dlc_01 8,394/8,394 (6,086 keys)'),
        '_itemUseInfoList.value[]':
            Ref('itemuseinfo', proof='base 10,200/10,200; dlc_01 11,452/11,452 (11,652 keys)'),
        '_knowledgeInfo':
            Ref('knowledgeinfo', proof='base 1,119/1,119; dlc_01 1,233/1,233 (872 keys)'),
        '_lookDetailGameAdviceInfoWrapper':
            Ref('gameadviceinfo', proof='base 152/152; dlc_01 172/172 (167 keys)'),
        '_lookDetailMissionInfo':
            Ref('missioninfo', proof='base 141/141; dlc_01 161/161 (159 keys)'),
        '_materialKey':
            Ref('materialmatchinfo', proof='base 5,864/5,864; dlc_01 6,808/6,808 (34 keys)'),
        '_materialMatchInfo':
            Ref('materialmatchinfo', proof='base 5,864/5,864; dlc_01 6,808/6,808 (34 keys)'),
        '_moneyTypeDefine.value.m1[].m4':
            Ref('stringinfo', proof='base 20/20; dlc_01 21/21 (21 keys)'),
        '_multiChangeInfoList.value[]':
            Ref('multichangeinfo', proof='base 18,483/18,483; dlc_01 20,010/20,010 (20,011 keys)'),
        '_packedItemInfo':
            Ref('iteminfo', proof='base 59/59; dlc_01 68/68 (68 keys)'),
        '_patternDescriptionDataList.value[].m0':
            Ref('patterndescriptioninfo', proof='base 158/158; dlc_01 167/167 (69 keys)'),
        '_prefabDataList[].m1[]':
            Ref('stringinfo', proof='base 13,234/13,234; dlc_01 14,515/14,515 (5,059 keys)'),
        '_prefabDataList[].m4[]':
            Ref('stringinfo', proof='base 10,907/10,907; dlc_01 11,802/11,802 (81 keys)'),
        '_priceList[]': (
            Ref('iteminfo', view=0, proof='base 11,394/11,394; dlc_01 13,333/13,333 (16 keys)'),
            Ref('iteminfo', view=16, proof='base 11,394/11,394; dlc_01 13,333/13,333 (16 keys)'),
        ),
        '_reserveSlotTargetDataList.value[]':
            Ref('reserveslot', proof='base 2,087/2,087; dlc_01 2,317/2,317 (14 keys)'),
        '_sealableCharacterInfoList.value[].m0.value':
            Ref('characterinfo', proof='base 35/35; dlc_01 35/35 (7 keys)'),
        '_sealableItemInfoList.value[].m0.pre.m0':
            Ref('iteminfo', proof='base 20/20; dlc_01 20/20 (4 keys)'),
        '_sealableItemInfoList.value[].m0.value':
            Ref('iteminfo', proof='base 644/644; dlc_01 644/644 (124 keys)'),
        '_sealableMoneyInfoList.value[]':
            Ref('iteminfo', proof='base 20/20; dlc_01 20/20 (4 keys)'),
        '_unpackedItemInfo':
            Ref('iteminfo', proof='base 59/59; dlc_01 68/68 (68 keys)'),
    },
    "itemuseinfo": {
        '_itemUseInfoData.value.m0':
            Ref('localstringinfo', view=8, proof='base 3,841/3,841; dlc_01 4,535/4,535 (19 keys)'),
        '_itemUseInfoData.value.m1[].m0.v.value.m0.value.m0.value.m0.value.m0.value.m0.value.m0.value.value.m0':
            Ref('multichangeinfo', proof='base 580/580; dlc_01 679/679 (4 keys)'),
        '_itemUseInfoData.value.m1[].m0.v.value.m0.value.m0.value.m0.value.m0.value.m0.value.m1.value.value.m0':
            Ref('multichangeinfo', proof='base 581/581; dlc_01 681/681 (6 keys)'),
        '_itemUseInfoData.value.m1[].m0.v.value.m0.value.m0.value.m0.value.m0.value.m0.value.value.m0':
            Ref('itemuseinfo', proof='base 5/5; dlc_01 9/9 (6 keys)'),
        '_itemUseInfoData.value.m1[].m0.v.value.m0.value.m0.value.m0.value.m0.value.m1.value.value.m0':
            Ref('multichangeinfo', proof='base 586/586; dlc_01 690/690 (12 keys)'),
        '_itemUseInfoData.value.m1[].m0.v.value.m0.value.m0.value.m0.value.m1.value.value.m0':
            Ref('itemuseinfo', proof='base 17/17; dlc_01 22/22 (19 keys)'),
        '_itemUseInfoData.value.m1[].m0.v.value.m0.value.m0.value.m0.value.value.m0':
            Ref('multichangeinfo', proof='base 582/582; dlc_01 683/683 (at least 5 keys)'),
        '_itemUseInfoData.value.m1[].m2':
            Ref('localstringinfo', proof='base 7,905/7,905; dlc_01 9,349/9,349 (10 keys)'),
        '_itemUseInfoData.value.m2.value':
            Ref('dropsetinfo', proof='base 167/167; dlc_01 197/197 (152 keys)'),
        '_itemUseInfoData.value.m3.value.value.v.m0':
            Ref('knowledgeinfo', proof='base 142/142; dlc_01 146/146 (146 keys)'),
        '_itemUseInfoData.value.m3.value.value.v.m1.value':
            Ref('knowledgeinfo', proof='base 142/142; dlc_01 146/146 (146 keys)'),
    },
    "knowledgegroupinfo": {
        '_childKnowledgeGroupInfoList[]':
            Ref('knowledgegroupinfo', proof='base 600/600; dlc_01 595/595 (647 keys)'),
        '_knowledgeInfoList[]':
            Ref('knowledgeinfo', proof='base 6,839/6,839; dlc_01 6,928/6,928 (7,639 keys)'),
        '_parentKnowledgeGroupInfo':
            Ref('knowledgegroupinfo', proof='base 600/600; dlc_01 589/589 (120 keys)'),
    },
    "knowledgeinfo": {
        '_characterInfoList[]':
            Ref('characterinfo', proof='base 4,006/4,006; dlc_01 4,203/4,203 (4,240 keys)'),
        '_factionInfo':
            Ref('faction', proof='base 134/134; dlc_01 145/145 (145 keys)'),
        '_factionNodeInfo':
            Ref('factionnode', proof='base 1,120/1,120; dlc_01 1,260/1,260 (1,260 keys)'),
        '_gimmickInfoList[]':
            Ref('gimmickinfo', proof='base 499/499; dlc_01 539/539 (539 keys)'),
        '_itemInfo':
            Ref('iteminfo', proof='base 799/799; dlc_01 872/872 (880 keys)'),
        '_knowledgeLevelDataList[].m7[].m1[]':
            Ref('iteminfo', view=0, proof='base 314/314; dlc_01 314/314 (4 keys)'),
        '_knowledgeLevelDataList[].m7[].m2[]':
            Ref('knowledgeinfo', view=0, proof='base 95/95; dlc_01 95/95 (58 keys)'),
        '_knowledgeLevelDataList[].m7[].m3[]':
            Ref('knowledgeinfo', view=0, proof='base 258/258; dlc_01 331/331 (171 keys)'),
        '_knowledgeLevelDataList[].m7[].m9':
            Ref('localstringinfo', proof='base 43/43; dlc_01 43/43 (14 keys)'),
        '_knowledgeLevelDataList[].m8[]':
            Ref('knowledgeinfo', view=0, proof='base 258/258; dlc_01 331/331 (228 keys)'),
        '_learnApplySkillInfo':
            Ref('skill', proof='base 24/24; dlc_01 56/56 (54 keys)'),
        '_learningStageInfo':
            Ref('stageinfo', proof='base 34/34; dlc_01 34/34 (34 keys)'),
        '_regionInfoList[]':
            Ref('regioninfo', proof='base 1,074/1,074; dlc_01 1,222/1,222 (1,132 keys)'),
        '_skillInfo':
            Ref('skill', proof='base 489/489; dlc_01 522/522 (522 keys)'),
        '_stageInfoList[]':
            Ref('stageinfo', proof='base 35/35; dlc_01 37/37 (37 keys)'),
    },
    "levelgimmicksceneobjectinfo": {
        '_conditionOptionDataList[].m2':
            Ref('localstringinfo', proof='dlc_01 36/36 (11 keys)'),
        '_contentsPhaseInfoForMovePoint':
            Ref('contentsphaseinfo', proof='base 4/4; dlc_01 5/5 (8 keys)'),
    },
    "levelinfo": {
        '_defaultLevelDataName':
            Ref('stringinfo', proof='base 333/333; dlc_01 352/352 (7 keys)'),
        '_levelDataList[].m0':
            Ref('stringinfo', proof='base 948/948; dlc_01 996/996 (36 keys)'),
        '_levelDataList[].m1.v.value.m0.value.m0.value.m0.value.m1.value.value.m0':
            Ref('stageinfo', proof='base 23/23; dlc_01 37/37 (at least 16 keys)'),
        '_levelDataList[].m1.v.value.m0.value.m0.value.m0.value.value.m1.value.value.m0':
            Ref('stageinfo', proof='base 18/18; dlc_01 18/18 (at least 14 keys)'),
        '_levelDataList[].m1.v.value.m0.value.m0.value.m0.value.value.value.m0':
            Ref('multichangeinfo', proof='base 32/32; dlc_01 41/41 (7 keys)'),
        '_levelDataList[].m1.v.value.m0.value.m0.value.value.m2':
            Ref('multichangeinfo', proof='base 6/6; dlc_01 79/79 (19 keys)'),
        '_levelDataList[].m3[]':
            Ref('stringinfo', proof='base 1,038/1,038; dlc_01 1,124/1,124 (918 keys)'),
    },
    "managementbuffinfo": {
        '_buffWrapper.value.pre.m1':
            Ref('managementneedssynergyinfo', proof='dlc_01 76/76 (24 keys)'),
        '_buffWrapper.value.value[].m0':
            Ref('buffinfo', proof='dlc_01 16/16 (2 keys)'),
        '_buffWrapper.value.value[].m0[]':
            Ref('characterinfo', proof='dlc_01 40/40 (40 keys)'),
    },
    "managementneedssynergyinfo": {
        '_bonusDataList[].m1[]':
            Ref('managementbuffinfo', proof='dlc_01 107/107 (107 keys)'),
    },
    "materialblooddecalinfo": {
        '_bloodDecalVariationData[].m1':
            Ref('stringinfo', view=0, proof='base 29/29 (12 keys)'),
    },
    "materialmatchinfo": {
        '_effectArmorKeyHash':
            Ref('materialmatchinfo', proof='base 106/106; dlc_01 36/36 (19 keys)'),
        '_effectWeaponKeyHash':
            Ref('materialmatchinfo', proof='base 56/56; dlc_01 24/24 (18 keys)'),
        '_soundArmorKeyHash':
            Ref('materialmatchinfo', proof='base 117/117; dlc_01 46/46 (41 keys)'),
        '_soundWeaponKeyHash':
            Ref('materialmatchinfo', proof='base 117/117; dlc_01 46/46 (44 keys)'),
    },
    "materialrelationinfo": {
        '_materialRelationMatchUpDataList[]':
            Ref('materialmatchinfo', view=0, proof='base 9/9 (9 keys)'),
    },
    "mercenaryinfo": {
        '_parentMercenaryGroupInfo':
            Ref('mercenarygroupinfo', proof='base 21/21 (12 keys)'),
    },
    "minigamedatainfo": {
        '_completeMissionInfo':
            Ref('missioninfo', proof='dlc_01 10/10 (10 keys)'),
        '_defaultRewardDropSetInfo':
            Ref('dropsetinfo', proof='base 3/3; dlc_01 12/12 (13 keys)'),
        '_gameAdviceInfoList[]':
            Ref('gameadviceinfo', proof='base 13/13; dlc_01 10/10 (17 keys)'),
        '_gameEventHandlerInfo':
            Ref('gameeventhandler', proof='base 9/9; dlc_01 6/6 (8 keys)'),
        '_spawnDataList[].m0.v[].m0.v.m0.v.value.m0.value.m0.value.m0.value.m1.value.value.m0[]':
            Ref('regioninfo', proof='base 12/12 (3 keys)'),
        '_spawnDataList[].m0.v[].m0.v.m2':
            Ref('characterinfo', proof='base 138/138; dlc_01 104/104 (97 keys)'),
        '_spawnDataList[].m0.v[].m0.v.m4':
            Ref('characterinfo', proof='base 13/13 (13 keys)'),
        '_spawnDataList[].m0.v[].m0.v.m9.v.value.m0[]':
            Ref('skill', view=0, proof='base 278/278; dlc_01 228/228 (12 keys)'),
    },
    "missioninfo": {
        '_branchMissionList[]':
            Ref('missioninfo', view=0, proof='base 6,670/6,670; dlc_01 6,712/6,712 (6,981 keys)'),
        '_challengeEventList[].m0.m1[]':
            Ref('stageinfo', proof='base 47/47; dlc_01 48/48 (48 keys)'),
        '_challengeEventList[].m0.m2':
            Ref('iteminfo', proof='base 139/139; dlc_01 151/151 (107 keys)'),
        '_challengeEventList[].m0.m4':
            Ref('knowledgeinfo', proof='base 27/27; dlc_01 27/27 (27 keys)'),
        '_displaySubMission':
            Ref('missioninfo', proof='base 117/117; dlc_01 127/127 (63 keys)'),
        '_executeStageList[]':
            Ref('stageinfo', view=0, proof='base 3,464/3,464; dlc_01 3,769/3,769 (3,604 keys)'),
        '_parentMissionInfo':
            Ref('missioninfo', proof='base 4,494/4,494; dlc_01 4,943/4,943 (2,502 keys)'),
        '_parentQuest':
            Ref('questinfo', proof='base 6,872/6,872; dlc_01 6,943/6,943 (548 keys)'),
        '_resultDataList[].m0.m1[]':
            Ref('stringinfo', proof='base 1,260/1,260; dlc_01 1,697/1,697 (44 keys)'),
        '_resultDataList[].m0.m2':
            Ref('dropsetinfo', proof='base 3,476/3,476; dlc_01 3,792/3,792 (2,092 keys)'),
        '_resultDataList[].m0.m3':
            Ref('iteminfo', proof='base 188/188; dlc_01 209/209 (145 keys)'),
        '_resultDataList[].m0.m8':
            Ref('missioninfo', proof='base 102/102; dlc_01 117/117 (115 keys)'),
        '_sameNameSubMissionList[]':
            Ref('missioninfo', proof='base 117/117; dlc_01 127/127 (127 keys)'),
        '_subMissionList[]':
            Ref('missioninfo', proof='base 4,494/4,494; dlc_01 4,268/4,268 (4,943 keys)'),
        '_uiDesc.m0':
            Ref('localstringinfo', view=12, proof='base 1,486/1,486; dlc_01 1,652/1,652 (434 keys)'),
        '_uiDesc.m1[]':
            Ref('stageinfo', proof='base 1,337/1,337; dlc_01 1,474/1,474 (1,268 keys)'),
        '_uiDesc.m3':
            Ref('characterinfo', view=4, proof='base 44/44; dlc_01 58/58 (30 keys)'),
    },
    "multichangeinfo": {
        '_craftToolInfo':
            Ref('crafttoolinfo', proof='base 19,237/19,237; dlc_01 20,419/20,419 (13 keys)'),
        '_enchantRecipeDesc':
            Ref('localstringinfo', proof='base 18,405/18,405; dlc_01 19,457/19,457 (795 keys)'),
        '_fixedMaterialDataList[]':
            Ref('iteminfo', view=0, proof='base 54,666/54,666; dlc_01 59,148/59,148 (1,519 keys)'),
        '_groupStringInfo':
            Ref('localstringinfo', proof='base 19,237/19,237; dlc_01 20,425/20,425 (38 keys)'),
        '_needKnowledgeInfo':
            Ref('knowledgeinfo', proof='base 1,578/1,578; dlc_01 1,362/1,362 (920 keys)'),
        '_resultDropInfoList[]':
            Ref('dropsetinfo', proof='base 19,237/19,237; dlc_01 20,425/20,425 (13,308 keys)'),
        '_subGroupStringInfo':
            Ref('localstringinfo', proof='base 368/368; dlc_01 408/408 (102 keys)'),
    },
    "npcactivitygroupinfo": {
        '_npcActivityInfoList[]':
            Ref('npcactivityinfo', proof='base 211/211; dlc_01 4/4 (212 keys)'),
        '_selfConditionInfo':
            Ref('conditioninfo', proof='base 55/55; dlc_01 1/1 (27 keys)'),
    },
    "npcactivityinfo": {
        '_personalityInfo':
            Ref('personalityinfo', proof='base 10/10; dlc_01 10/10 (10 keys)'),
    },
    "npcfriendlyinfo": {
        '_fromCharacterInfo':
            Ref('characterinfo', proof='dlc_01 153/153 (40 keys)'),
        '_toCharacterInfo':
            Ref('characterinfo', proof='dlc_01 153/153 (125 keys)'),
    },
    "npcinfo": {
        '_contributionSubLevelInfo':
            Ref('sublevelinfo', proof='base 9/9 (5 keys)'),
        '_couponItemInfo':
            Ref('iteminfo', proof='base 8/8; dlc_01 2/2 (7 keys)'),
        '_dyeColorGroupDataList[]':
            Ref('dyecolorgroupinfo', view=0, proof='base 20/20; dlc_01 30/30 (10 keys)'),
        '_storeInfo':
            Ref('storeinfo', proof='base 532/532; dlc_01 357/357 (461 keys)'),
    },
    "npcnameinfo": {
        '_npcLastNameData.m0[]':
            Ref('jobinfo', proof='dlc_01 6/6 (2 keys)'),
        '_regionInfoList[]':
            Ref('regioninfo', proof='dlc_01 5/5 (5 keys)'),
        '_tribeInfo':
            Ref('tribeinfo', proof='dlc_01 10/10 (7 keys)'),
        '_useJobInfoList[]':
            Ref('jobinfo', proof='dlc_01 1/1 (1 keys)'),
    },
    "patterndescriptioninfo": {
        '_iconName':
            Ref('stringinfo', proof='base 360/360; dlc_01 326/326 (63 keys)'),
    },
    "platformachievementinfo": {
        '_questkey':
            Ref('questinfo', proof='base 28/28; dlc_01 7/7 (35 keys)'),
    },
    "questgaugeinfo": {
        '_excludeStageInfoList[]':
            Ref('stageinfo', proof='base 6/6 (6 keys)'),
        '_factionInfoList[]':
            Ref('faction', proof='base 751/751; dlc_01 14/14 (32 keys)'),
        '_factionNodeInfoList[]':
            Ref('factionnode', proof='base 596/596; dlc_01 14/14 (414 keys)'),
        '_parentQuest':
            Ref('questinfo', proof='base 511/511; dlc_01 14/14 (265 keys)'),
        '_questInfoList[]':
            Ref('questinfo', proof='base 9/9 (9 keys)'),
        '_targetMissionInfoList[]':
            Ref('missioninfo', proof='base 83/83; dlc_01 1/1 (84 keys)'),
    },
    "questgroupinfo": {
        '_questList[]':
            Ref('questinfo', proof='base 579/579; dlc_01 553/553 (595 keys)'),
    },
    "questinfo": {
        '_branchDataList[]':
            Ref('questinfo', view=0, proof='base 666/666; dlc_01 389/389 (676 keys)'),
        '_executorQuestList[]':
            Ref('questinfo', proof='base 666/666; dlc_01 414/414 (103 keys)'),
        '_factionInfo':
            Ref('faction', proof='base 388/388; dlc_01 429/429 (74 keys)'),
        '_factionReblockadingInfo':
            Ref('factionreblockadinginfo', proof='base 126/126; dlc_01 126/126 (108 keys)'),
        '_factionStateData.m1.v.value.m0.value.m0.value.m0.value.m0.value.value.m0':
            Ref('questinfo', proof='base 21/21; dlc_01 22/22 (11 keys)'),
        '_questDialogFilterDataList[].m0.m1[].m0.pre.m0[]':
            Ref('regioninfo', proof='base 8,677/8,677; dlc_01 9,603/9,603 (193 keys)'),
        '_questDialogFilterDataList[].m0.m1[].m0.value': (
            Ref('dialogvoiceinfo', tag=2, proof='base 7,367/7,367; dlc_01 7,693/7,693 (288 keys)'),
            Ref('charactergroupinfo', tag=3, proof='base 5,907/5,907; dlc_01 6,196/6,196 (38 keys)'),
            Ref('missioninfo', tag=9, proof='base 562/562; dlc_01 595/595 (586 keys)'),
        ),
        '_questDialogFilterDataList[].m0.m2[].m0.pre.m2[]':
            Ref('iteminfo', view=0, proof='base 159/159; dlc_01 165/165 (107 keys)'),
        '_questDialogFilterDataList[].m0.m3[].m0[].m0.m5[]':
            Ref('characterinfo', view=0, proof='base 304/304; dlc_01 307/307 (169 keys)'),
        '_questDialogFilterDataList[].m0.m3[].m0[].m0.m6[].m0': (
            Ref('localstringinfo', view=0, proof='base 8,153/8,153; dlc_01 8,527/8,527 (8,433 keys)'),
            Ref('characterinfo', view=12, proof='base 320/320; dlc_01 323/323 (169 keys)'),
        ),
        '_questDialogFilterDataList[].m0.m4[].m0.m5[]':
            Ref('characterinfo', view=0, proof='base 527/527; dlc_01 583/583 (226 keys)'),
        '_questDialogFilterDataList[].m0.m4[].m0.m6[].m0': (
            Ref('localstringinfo', view=0, proof='base 13,255/13,255; dlc_01 13,744/13,744 (13,670 keys)'),
            Ref('characterinfo', view=12, proof='base 1,709/1,709; dlc_01 1,803/1,803 (226 keys)'),
        ),
        '_questDialogFilterDataList[].m0.m5[].m0.m0':
            Ref('knowledgeinfo', view=4, proof='base 12/12; dlc_01 12/12 (6 keys)'),
        '_questDialogFilterDataList[].m0.m5[].m0.m6[].m0':
            Ref('localstringinfo', view=0, proof='base 40/40; dlc_01 40/40 (25 keys)'),
        '_questDialogFilterDataList[].m0.m6[].m1.m4[].m1': (
            Ref('localstringinfo', view=0, proof='base 20/20; dlc_01 76/76 (76 keys)'),
            Ref('stringinfo', view=4, proof='base 20/20; dlc_01 76/76 (68 keys)'),
        ),
        '_questDialogFilterDataList[].m0.m6[].m1.m4[].m3':
            Ref('knowledgeinfo', proof='base 10/10; dlc_01 10/10 (10 keys)'),
        '_questDialogFilterDataList[].m0.m6[].m1.m5[]':
            Ref('characterinfo', view=0, proof='base 5/5; dlc_01 25/25 (5 keys)'),
        '_questDialogFilterDataList[].m0.m6[].m1.m6[].m0': (
            Ref('localstringinfo', view=0, proof='base 29/29; dlc_01 64/64 (64 keys)'),
            Ref('characterinfo', view=12, proof='base 6/6; dlc_01 41/41 (5 keys)'),
        ),
        '_questDialogFilterDataList[].m0.m7[].m0':
            Ref('stringinfo', proof='base 17/17; dlc_01 73/73 (69 keys)'),
        '_questDialogFilterDataList[].m0.m7[].m1.m5[]':
            Ref('characterinfo', view=0, proof='base 6/6; dlc_01 62/62 (5 keys)'),
        '_questDialogFilterDataList[].m0.m7[].m1.m6[].m0': (
            Ref('localstringinfo', view=0, proof='base 43/43; dlc_01 111/111 (90 keys)'),
            Ref('characterinfo', view=12, proof='base 16/16; dlc_01 84/84 (5 keys)'),
        ),
        '_questDialogFilterDataList[].m0.m8':
            Ref('localstringinfo', view=0, proof='base 8,279/8,279; dlc_01 8,666/8,666 (8 keys)'),
        '_questGroupInfo':
            Ref('questgroupinfo', proof='base 579/579; dlc_01 323/323 (42 keys)'),
        '_stageList[]':
            Ref('stageinfo', proof='base 50,933/50,933; dlc_01 10,466/10,466 (52,330 keys)'),
    },
    "quickslotinfo": {
        '_slotList[].m2':
            Ref('stringinfo', proof='base 40/40 (4 keys)'),
    },
    "quicktimeeventinfo": {
        '_quickTimeEventDataList[].m0.v.m2':
            Ref('stringinfo', view=0, proof='base 89/89 (43 keys)'),
    },
    "regioninfo": {
        '_childRegionInfoList[]':
            Ref('regioninfo', proof='base 1,010/1,010; dlc_01 815/815 (1,167 keys)'),
        '_domainFactionList[]': (
            Ref('faction', view=4, proof='base 9/9; dlc_01 2/2 (8 keys)'),
            Ref('stageinfo', view=8, proof='base 9/9; dlc_01 2/2 (9 keys)'),
        ),
        '_knowledgeInfo':
            Ref('knowledgeinfo', proof='base 985/985; dlc_01 577/577 (1,133 keys)'),
        '_parentRegionInfo':
            Ref('regioninfo', proof='base 859/859; dlc_01 448/448 (39 keys)'),
        '_regionEnterknowledgeInfoList[]':
            Ref('knowledgeinfo', view=0, proof='base 1,074/1,074; dlc_01 627/627 (1,172 keys)'),
        '_tagList[]':
            Ref('stringinfo', proof='base 361/361; dlc_01 152/152 (17 keys)'),
    },
    "reserveslot": {
        '_autoUseItemInfo':
            Ref('iteminfo', proof='base 3/3 (3 keys)'),
        '_convertItemInfo':
            Ref('iteminfo', proof='base 3/3 (3 keys)'),
        '_enableReserveSlotList[]':
            Ref('reserveslot', proof='base 4/4 (4 keys)'),
        '_enableSpecialNameHashList[]':
            Ref('stringinfo', view=0, proof='base 5/5 (5 keys)'),
    },
    "royalsupply": {
        '_stageInfo':
            Ref('stageinfo', proof='base 4/4 (4 keys)'),
    },
    "sequencerspawninfo": {
        '_sequencerSpawnDataList[].m2.v.m3.v.value.v.m2[]':
            Ref('stringinfo', proof='base 111/111; dlc_01 87/87 (6 keys)'),
        '_sequencerSpawnDataList[].m2.v.m4.v.value.m3.v[].m0.v.m1[].m0.v.m1':
            Ref('characterinfo', proof='base 1,537/1,537; dlc_01 1,495/1,495 (111 keys)'),
        '_sequencerSpawnDataList[].m2.v.m4.v.value.m3.v[].m0.v.m1[].m0.v.m2':
            Ref('characterinfo', proof='base 897/897; dlc_01 855/855 (312 keys)'),
    },
    "skill": {
        '_buffLevelList[].m0[].m0.value.pre.m18[]':
            Ref('equiptypeinfo', proof='base 111/111; dlc_01 82/82 (13 keys)'),
        '_buffLevelList[].m0[].m0.value.pre.m8':
            Ref('patterndescriptioninfo', proof='base 798/798; dlc_01 766/766 (207 keys)'),
        '_buffLevelList[].m0[].m0.value.value.m0.m2':
            Ref('characterinfo', proof='base 9/9; dlc_01 9/9 (7 keys)'),
        '_buffLevelList[].m0[].m0.value.value[]':
            Ref('actionrestrictionorderinfo', proof='base 7/7; dlc_01 3/3 (6 keys)'),
        '_iconPath':
            Ref('stringinfo', proof='base 2,164/2,164; dlc_01 1,706/1,706 (323 keys)'),
        '_learnKnowledgeInfo':
            Ref('knowledgeinfo', proof='base 491/491; dlc_01 524/524 (522 keys)'),
        '_skillGroupInfoList[]':
            Ref('skillgroupinfo', proof='base 382/382; dlc_01 382/382 (27 keys)'),
        '_usableCharacterInfoList[]':
            Ref('characterinfo', proof='base 24/24; dlc_01 42/42 (3 keys)'),
    },
    "skillgroupinfo": {
        '_skillInfoList[]':
            Ref('skill', proof='base 382/382 (262 keys)'),
    },
    "skilltreegroupinfo": {
        '_characterInfo':
            Ref('characterinfo', proof='base 17/17 (4 keys)'),
        '_skillTreeInfoList[]':
            Ref('skilltreeinfo', proof='base 25/25 (25 keys)'),
    },
    "skilltreeinfo": {
        '_characterInfo':
            Ref('characterinfo', proof='base 24/24; dlc_01 3/3 (4 keys)'),
        '_filterTypeDataList[].m0': (
            Ref('localstringinfo', view=4, proof='base 14/14; dlc_01 14/14 (8 keys)'),
            Ref('stringinfo', view=8, proof='base 14/14; dlc_01 14/14 (9 keys)'),
        ),
        '_firstFocusSkillInfo':
            Ref('skill', proof='base 3/3; dlc_01 3/3 (3 keys)'),
        '_skillNodeList[].m0.m1':
            Ref('skill', proof='base 195/195; dlc_01 145/145 (165 keys)'),
    },
    "spawningpoolautospawninfo": {
        '_meshNameList[]':
            Ref('stringinfo', proof='base 613/613; dlc_01 195/195 (567 keys)'),
        '_spawnList[].m0.v.m0[].m0.v.m1[]':
            Ref('characterinfo', view=0, proof='base 302/302; dlc_01 155/155 (99 keys)'),
        '_spawnList[].m0.v.m0[].m0.v.m5':
            Ref('gimmickinfo', proof='base 101/101; dlc_01 22/22 (92 keys)'),
        '_spawnList[].m0.v.m0[].m0.v.m7':
            Ref('stringinfo', proof='base 411/411; dlc_01 177/177 (393 keys)'),
        '_spawnList[].m0.v.m1[]':
            Ref('regioninfo', proof='base 43/43; dlc_01 50/50 (25 keys)'),
        '_spawnList[].m0.v.m2[]':
            Ref('regioninfo', proof='base 113/113; dlc_01 27/27 (20 keys)'),
    },
    "specialmode": {
        '_activeConditionInfo':
            Ref('conditioninfo', proof='base 12/12; dlc_01 2/2 (9 keys)'),
        '_contentsPhaseInfo':
            Ref('contentsphaseinfo', proof='base 11/11 (11 keys)'),
        '_optionList.m13[].m3[]':
            Ref('interactioninfo', proof='base 18/18 (9 keys)'),
        '_optionList.m7[].m2': (
            Ref('gimmickeventtableinfo', view=4, proof='base 18/18; dlc_01 4/4 (9 keys)'),
            Ref('gimmickeventtableinfo', view=8, proof='base 18/18; dlc_01 4/4 (9 keys)'),
        ),
        '_passiveSkill':
            Ref('skill', proof='base 4/4 (4 keys)'),
    },
    "stageinfo": {
        '_hierarchyDesc.value.v.m0':
            Ref('stageinfo', proof='base 2,388/2,388; dlc_01 2,500/2,500 (998 keys)'),
        '_hierarchyDesc.value.v.m1':
            Ref('missioninfo', proof='base 908/908; dlc_01 1,017/1,017 (1,016 keys)'),
        '_hierarchyDesc.value.v.m2[]':
            Ref('stageinfo', proof='base 2,388/2,388; dlc_01 2,500/2,500 (2,500 keys)'),
        '_hierarchyDesc.value.v.m3[]':
            Ref('missioninfo', proof='base 3,464/3,464; dlc_01 3,769/3,769 (2,228 keys)'),
        '_parentQuest':
            Ref('questinfo', proof='base 53,321/53,321; dlc_01 13,587/13,587 (1,127 keys)'),
        '_rewardDropSetInfoList.value[]':
            Ref('dropsetinfo', proof='base 10/10; dlc_01 10/10 (7 keys)'),
        '_sequencerDesc.m3.value.v.m0[]':
            Ref('regioninfo', proof='base 186/186; dlc_01 262/262 (82 keys)'),
        '_sequencerDesc.m3.value.v.m1[]':
            Ref('regioninfo', proof='base 1,069/1,069; dlc_01 1,093/1,093 (100 keys)'),
        '_sequencerDesc.m3.value.v.m2[]':
            Ref('stringinfo', proof='base 3/3; dlc_01 3/3 (3 keys)'),
        '_sequencerDesc.m4.value.m3.v[].m0.v.m1[].m0.v.m1':
            Ref('characterinfo', proof='base 2,167/2,167; dlc_01 2,252/2,252 (145 keys)'),
        '_sequencerDesc.m4.value.m3.v[].m0.v.m1[].m0.v.m2':
            Ref('characterinfo', proof='base 661/661; dlc_01 713/713 (636 keys)'),
        '_sequencerDesc.m4.value.m3.v[].m0.v.m1[].m0.v.m3':
            Ref('charactergroupinfo', proof='base 1,506/1,506; dlc_01 1,539/1,539 (99 keys)'),
        '_sequencerDesc.m4.value.m3.v[].m0.v.m4.v[].m1':
            Ref('iteminfo', proof='base 30/30; dlc_01 30/30 (4 keys)'),
        '_sequencerDesc.m4.value.m3.v[].m0.v.m4.v[].m2':
            Ref('iteminfo', proof='base 30/30; dlc_01 30/30 (30 keys)'),
        '_sequencerStage.value.m1':
            Ref('characterinfo', proof='base 65/65; dlc_01 65/65 (63 keys)'),
        '_sequencerStage.value.m8.v.value.m2[]':
            Ref('stageinfo', proof='base 72/72; dlc_01 74/74 (74 keys)'),
        '_sequencerStage.value.m9':
            Ref('characterinfo', proof='base 523/523; dlc_01 542/542 (518 keys)'),
    },
    "statusgroupinfo": {
        '_elementalStatusInfoList[]':
            Ref('statusinfo', proof='base 20/20; dlc_01 20/20 (3 keys)'),
        '_regenerateStatusInfoList[]':
            Ref('statusinfo', proof='base 99/99; dlc_01 99/99 (20 keys)'),
        '_statusInfoList[]':
            Ref('statusinfo', proof='base 266/266; dlc_01 266/266 (63 keys)'),
    },
    "statusinfo": {
        '_activeKnowledgeInfo':
            Ref('knowledgeinfo', proof='base 79/79; dlc_01 9/9 (76 keys)'),
        '_maxResistanceStatusInfo':
            Ref('statusinfo', proof='base 3/3 (3 keys)'),
    },
    "storeinfo": {
        '_exchangeItemInfoForBuy':
            Ref('iteminfo', proof='base 441/441; dlc_01 315/315 (11 keys)'),
        '_exchangeItemInfoListForSell[]':
            Ref('iteminfo', proof='base 447/447; dlc_01 321/321 (15 keys)'),
        '_stockDataList[].m12.v.value.v.m0': (
            Ref('iteminfo', sibling_tag=("m1", 0), proof='base 5,713/5,713; dlc_01 4,351/4,351 (1,929 keys)'),
            Ref('characterinfo', sibling_tag=("m1", 1), proof='base 47/47; dlc_01 51/51 (47 keys)'),
            Ref('characterinfo', sibling_tag=("m1", 3), proof='base 1,399/1,399; dlc_01 165/165 (229 keys)'),
        ),
        '_stockDataList[].m12.v.value.v.m1.value': (
            Ref('iteminfo', tag=0, proof='base 5,713/5,713; dlc_01 4,351/4,351 (1,929 keys)'),
            Ref('characterinfo', tag=1, proof='base 47/47; dlc_01 51/51 (47 keys)'),
            Ref('characterinfo', tag=3, proof='base 1,399/1,399; dlc_01 165/165 (229 keys)'),
        ),
        '_stockDataList[].m15.value.m0.v.value.m0.value.m0.value.m0.value.value.m2':
            Ref('tribeinfo', proof='base 15/15; dlc_01 19/19 (4 keys)'),
        '_stockDataList[].m15.value.m0.v.value.m0.value.m0.value.m1.value.value.m2':
            Ref('tribeinfo', proof='base 7/7; dlc_01 7/7 (3 keys)'),
    },
    "sublevelinfo": {
        '_buffInfo':
            Ref('buffinfo', proof='base 30/30; dlc_01 12/12 (28 keys)'),
        '_factionInfoForContribution':
            Ref('faction', proof='base 6/6; dlc_01 6/6 (6 keys)'),
        '_globalStageSequencerInfo':
            Ref('globalstagesequencerinfo', proof='base 3/3 (3 keys)'),
        '_knowledgeInfo':
            Ref('knowledgeinfo', proof='base 33/33; dlc_01 15/15 (29 keys)'),
        '_subLevelExpDataList[].m1[]':
            Ref('iteminfo', view=0, proof='base 47/47 (4 keys)'),
    },
    "terrainregionautospawninfo": {
        '_notSpawnRegionInfoList[]':
            Ref('regioninfo', proof='base 33/33; dlc_01 119/119 (27 keys)'),
        '_notSpawnRegionTagList[]':
            Ref('stringinfo', proof='base 103/103; dlc_01 141/141 (10 keys)'),
        '_regionInfoList[]':
            Ref('regioninfo', proof='base 101/101; dlc_01 117/117 (65 keys)'),
        '_spawnList[].m0.v.m0[].m0.v.m1[]': (
            Ref('characterinfo', view=0, proof='base 639/639; dlc_01 858/858 (237 keys)'),
            Ref('charactergroupinfo', view=4, proof='base 253/253; dlc_01 234/234 (62 keys)'),
        ),
        '_spawnList[].m0.v.m0[].m0.v.m7':
            Ref('stringinfo', proof='base 835/835; dlc_01 976/976 (1,127 keys)'),
        '_spawnRegionTagList[]':
            Ref('stringinfo', proof='base 8/8; dlc_01 8/8 (5 keys)'),
    },
    "tribeinfo": {
        '_baseMaterialKey':
            Ref('materialmatchinfo', proof='base 341/341 (75 keys)'),
        '_footMaterialKey':
            Ref('materialmatchinfo', proof='base 341/341 (10 keys)'),
        '_parentTribeInfo':
            Ref('tribeinfo', proof='base 265/265 (42 keys)'),
        '_weaponMaterialKey':
            Ref('materialmatchinfo', proof='base 341/341 (9 keys)'),
    },
    "triggerregioninfo": {
        '_presetList[].m0.v.m2[]':
            Ref('skill', view=8, proof='base 11/11 (11 keys)'),
        '_presetList[].m0.v.m3[]':
            Ref('skill', view=8, proof='base 9/9 (3 keys)'),
        '_presetList[].m0.v.m4[]':
            Ref('skill', view=8, proof='base 8/8 (8 keys)'),
        '_presetList[].m0.v.m5[]':
            Ref('skill', view=8, proof='base 10/10 (4 keys)'),
    },
    "uifiltergroupinfo": {
        '_uiFilterDataList[].m0.m0[]':
            Ref('stageinfo', view=4, proof='base 546/546; dlc_01 301/301 (562 keys)'),
        '_uiFilterDataList[].m0.m1':
            Ref('stringinfo', proof='base 187/187; dlc_01 145/145 (201 keys)'),
        '_uiFilterDataList[].m0.m3.index':
            Ref('stringinfo', view=4, proof='base 182/182; dlc_01 145/145 (196 keys)'),
    },
    "uimaptextureinfo": {
        '_gameplayTriggerInfo':
            Ref('gameplaytrigger', proof='base 12/12; dlc_01 13/13 (13 keys)'),
        '_knowledgeInfo':
            Ref('knowledgeinfo', proof='base 1,501/1,501; dlc_01 1,725/1,725 (1,434 keys)'),
        '_uiFilterDataKey':
            Ref('stringinfo', proof='base 2,003/2,003; dlc_01 1,985/1,985 (70 keys)'),
        '_uiTemplateName':
            Ref('stringinfo', proof='base 2,003/2,003; dlc_01 1,985/1,985 (501 keys)'),
    },
    "uitalktreeinfo": {
        '_npcActivityInfo':
            Ref('npcactivityinfo', proof='base 140/140 (10 keys)'),
    },
    "validscheduleaction": {
        '_convertingData.m4[]':
            Ref('equiptypeinfo', proof='base 27/27 (27 keys)'),
    },
    "vehicleinfo": {
        '_uiMapTextureInfo':
            Ref('uimaptextureinfo', proof='base 30/30; dlc_01 36/36 (30 keys)'),
        '_vehicleSeatDataList':
            Ref('stringinfo', view=4, proof='base 34/34; dlc_01 40/40 (4 keys)'),
    },
}
