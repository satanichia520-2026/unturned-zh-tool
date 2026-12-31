"""Read-only Unturned asset catalog indexer, Blueprint crafting tree, attributes, and reverse references."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, replace
import html
import os
from pathlib import Path
import re
from typing import Any, Callable

from . import _SKIP_DIRS, OperationCancelled, parallel_map_ordered
from .dat import read_dat
_IGNORE_DAT_NAMES = {
    "english.dat",
    "schinese.dat",
    "masterbundle.dat",
    "level.dat",
    "nodes.dat",
    "objects.dat",
    "buildables.dat",
    "visibility.dat",
    "bounds.dat",
    "flags.dat",
    "flags_data.dat",
    "lighting.dat",
    "paths.dat",
    "roads.dat",
    "camera.dat",
    "height.dat",
    "materials.dat",
    "spawns.dat",
    "details.dat",
    "heights.dat",
    "resources.dat",
    "trees.dat",
    "animals.dat",
    "fauna.dat",
    "items.dat",
    "jars.dat",
    "players.dat",
    "vehicles.dat",
    "zombies.dat",
}

RARITY_ORDER = ("Common", "Uncommon", "Rare", "Epic", "Legendary", "Mythical")
RARITY_LABELS: dict[str, str] = {
    "Common": "普通 (Common)",
    "Uncommon": "罕见 (Uncommon)",
    "Rare": "稀有 (Rare)",
    "Epic": "史诗 (Epic)",
    "Legendary": "传说 (Legendary)",
    "Mythical": "神话 (Mythical)",
}
RARITY_COLORS: dict[str, str] = {
    "Common": "#94a3b8",
    "Uncommon": "#22c55e",
    "Rare": "#3b82f6",
    "Epic": "#a855f7",
    "Legendary": "#ec4899",
    "Mythical": "#ef4444",
}

_TYPE_TO_CATEGORY: dict[str, tuple[str, str, str]] = {
    # type_lower -> (group_code, sub_code, zh_label)
    "gun": ("items", "guns", "枪械"),
    "melee": ("items", "melee", "近战"),
    "throwable": ("items", "melee", "投掷物"),
    "magazine": ("items", "attachments", "弹匣"),
    "sight": ("items", "attachments", "瞄具"),
    "barrel": ("items", "attachments", "枪口"),
    "grip": ("items", "attachments", "握把"),
    "tactical": ("items", "attachments", "战术配件"),
    "optic": ("items", "attachments", "光学镜"),
    "food": ("items", "consumables", "食物"),
    "water": ("items", "consumables", "饮品"),
    "medical": ("items", "consumables", "医疗"),
    "hat": ("items", "clothing", "帽子"),
    "mask": ("items", "clothing", "面具"),
    "glasses": ("items", "clothing", "眼镜"),
    "shirt": ("items", "clothing", "上衣"),
    "pants": ("items", "clothing", "裤子"),
    "vest": ("items", "clothing", "背心"),
    "backpack": ("items", "clothing", "背包"),
    "structure": ("items", "building", "建筑"),
    "barricade": ("items", "building", "路障/家具"),
    "storage": ("items", "building", "储物"),
    "sentry": ("items", "building", "炮塔"),
    "generator": ("items", "building", "发电机"),
    "trap": ("items", "building", "陷阱"),
    "farm": ("items", "building", "农作物"),
    "oil_pump": ("items", "building", "抽油机"),
    "tank": ("items", "building", "储罐"),
    "beacon": ("items", "building", "信标"),
    "charge": ("items", "building", "炸药"),
    "library": ("items", "building", "架子"),
    "supply": ("items", "tools", "材料/补给"),
    "tool": ("items", "tools", "工具"),
    "fuel": ("items", "tools", "燃料"),
    "map": ("items", "tools", "地图/GPS"),
    "compass": ("items", "tools", "指南针"),
    "filter": ("items", "tools", "滤芯"),
    "fisher": ("items", "tools", "鱼竿"),
    "grower": ("items", "tools", "肥料"),
    "refill": ("items", "tools", "水壶"),
    "tire": ("items", "tools", "轮胎"),
    "vehicle_repair_tool": ("items", "tools", "修车工具"),
    "arrest_start": ("items", "tools", "手铐"),
    "arrest_end": ("items", "tools", "钥匙"),
    "detonator": ("items", "tools", "引爆器"),
    "cloud": ("items", "tools", "降落伞"),
    "box": ("items", "tools", "礼盒"),
    "key": ("items", "tools", "钥匙"),
    "vehicle": ("vehicles", "vehicles", "载具"),
    "large": ("objects", "objects", "大型物体"),
    "medium": ("objects", "objects", "中型物体"),
    "small": ("objects", "objects", "小型物体"),
    "decal": ("objects", "objects", "贴花"),
    "resource": ("nature", "nature", "自然资源"),
    "animal": ("nature", "nature", "动物"),
    "npc": ("npc", "npc", "NPC"),
    "vendor": ("npc", "vendor", "商人"),
    "dialogue": ("npc", "dialogue", "对话"),
    "quest": ("npc", "quest", "任务"),
    "spawn": ("npc", "spawn", "刷新表"),
    "effect": ("other", "effect", "特效"),
}

CATEGORY_TREE_SCHEMA: tuple[tuple[str, str, tuple[tuple[str, str], ...]], ...] = (
    (
        "items",
        "物品 (Items)",
        (
            ("guns", "枪械"),
            ("melee", "近战与投掷"),
            ("attachments", "弹匣与配件"),
            ("consumables", "食物与医疗"),
            ("clothing", "服装与背包"),
            ("building", "建筑与路障"),
            ("tools", "工具与材料"),
        ),
    ),
    ("vehicles", "载具 (Vehicles)", ()),
    ("objects", "场景物体 (Objects)", ()),
    ("nature", "资源与动物", ()),
    (
        "npc",
        "NPC / 任务 / 刷新表",
        (
            ("npc", "NPC"),
            ("vendor", "商人"),
            ("quest", "任务"),
            ("dialogue", "对话"),
            ("spawn", "刷新表"),
        ),
    ),
    ("other", "其他资产", ()),
)

_ITEM_GROUPS = {"items"}
VISUAL_GROUP_CODES = frozenset({"items", "vehicles", "objects", "nature"})


_CATEGORY_TAG_LABELS: dict[str, tuple[str, bool, bool]] = {
    # guid_lower -> (display_label, is_repair, is_salvage)
    "d739926736374e5ba34b4ac6ffbb5c8f": ("弹药", False, False),
    "ebe755533bdd42d1871c3ac66b89530f": ("服装", False, False),
    "31a59b5fec3f4ec5b2887b1ce4acb029": ("路障", False, False),
    "b0c6cc0a8b4346be89aef697ecdb8e46": ("家具", False, False),
    "cdb2df24b76d4c6e9d8411c940d8337f": ("装备", False, False),
    "732ee6ffeb18418985cf4f9fde33dd11": ("修理", True, False),
    "7ed29f9101ae4523a3b2e389414b7bd9": ("拆解", False, True),
    "71d9e182c18b4aad8e87778e4f621995": ("建筑", False, False),
    "d089feb7e43f40c5a7dfcefc36998cfb": ("补给", False, False),
    "ad1804b6945145f3b308738b0b8ea447": ("工具", False, False),
    "bfac6026305f4737a95fd275ebff65a6": ("实用设施", False, False),
}


@dataclass(frozen=True, slots=True)
class BlueprintItemRef:
    item_id: int | None
    item_guid: str | None
    amount: int = 1


@dataclass(frozen=True, slots=True)
class BlueprintSpec:
    index: int
    bp_type: str
    supplies: tuple[BlueprintItemRef, ...]
    outputs: tuple[BlueprintItemRef, ...]
    tool_id: int | None = None
    tool_guid: str | None = None
    tool_critical: bool = False
    extra_tools: tuple[BlueprintItemRef, ...] = ()
    skill: str = ""
    skill_level: int = 0
    map_name: str = ""
    is_repair: bool = False
    is_salvage: bool = False
    bp_name: str = ""
    requires_heat: bool = False


@dataclass(frozen=True, slots=True)
class AssetRecord:
    key: str
    source_dat: Path
    folder: Path
    relative_path: Path
    asset_id: int | None
    guid: str
    asset_type: str
    group_code: str
    sub_code: str
    type_label: str
    rarity: str
    origin: str  # "mod" | "vanilla"
    english_name: str
    chinese_name: str
    english_desc: str
    chinese_desc: str
    size_x: int
    size_y: int
    fields: tuple[tuple[str, str], ...]
    blueprints: tuple[BlueprintSpec, ...]
    english_dat: Path | None = None
    schinese_dat: Path | None = None
    source_label: str = ""

    @property
    def display_name(self) -> str:
        return self.chinese_name or self.english_name or self.folder.name

    @property
    def is_item(self) -> bool:
        return self.group_code in _ITEM_GROUPS

    @property
    def is_visual(self) -> bool:
        """True when this asset belongs to a 3D-renderable visual group (items, vehicles, objects, nature)."""
        return self.group_code in VISUAL_GROUP_CODES

    @property
    def rarity_color(self) -> str:
        return RARITY_COLORS.get(self.rarity, "#64748b")

    def field_map(self) -> dict[str, str]:
        return {k.casefold(): v for k, v in self.fields}


@dataclass(frozen=True, slots=True)
class AssetReference:
    source_key: str
    source_name: str
    source_type: str
    ref_kind: str  # "spawn" | "vendor_buy" | "vendor_sell" | "quest_cond" | "quest_reward"
    detail: str


@dataclass(frozen=True, slots=True)
class CraftingTreeNode:
    asset_key: str | None
    item_id: int | None
    item_guid: str | None
    label: str
    amount: int
    blueprint: BlueprintSpec | None
    children: tuple["CraftingTreeNode", ...] = ()
    is_cycle: bool = False


def _parse_int(value: str | None) -> int | None:
    if not value:
        return None
    token = value.strip().split()[0]
    try:
        return int(token)
    except ValueError:
        return None


def _parse_id_or_guid(value: str | None) -> tuple[int | None, str | None]:
    if not value:
        return None, None
    tok = value.strip().split()[0].strip('"{}').replace("-", "")
    if tok.isdigit():
        return int(tok), None
    if len(tok) == 32 and all(c in "0123456789abcdefABCDEF" for c in tok):
        return None, tok.lower()
    return None, None


_ITEM_AMOUNT_EXPR_RE = re.compile(r'^\s*"?([^\s"]+)(?:\s+[xX×]\s*(\d+))?"?\s*$')


def _strip_dat_comment(line: str) -> str:
    """Strip // trailing comment outside double quotes."""
    in_quotes = False
    escaped = False
    for idx, ch in enumerate(line):
        if in_quotes:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_quotes = False
        else:
            if ch == '"':
                in_quotes = True
            elif ch == "/" and idx + 1 < len(line) and line[idx + 1] == "/":
                return line[:idx]
    return line


def _unquote_dat_value(raw: str) -> str:
    s = raw.strip()
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return s[1:-1].replace(r'\"', '"').replace(r"\\", "\\")
    return s


def _split_dat_key_value(line: str) -> tuple[str, str]:
    s = line.strip()
    if not s:
        return "", ""
    if s[0] == '"':
        buf: list[str] = []
        escaped = False
        end_idx = len(s)
        for i in range(1, len(s)):
            ch = s[i]
            if escaped:
                buf.append(ch)
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                end_idx = i + 1
                break
            else:
                buf.append(ch)
        return "".join(buf), s[end_idx:].strip()
    parts = s.split(None, 1)
    return parts[0], (parts[1].strip() if len(parts) > 1 else "")


def _parse_dat_tree(content: str) -> tuple[dict[str, Any], list[tuple[str, str]]]:
    """Parse Unturned .dat supporting both flat key/value lines and nested { } / [ ] blocks.

    Returns (top_level_casefolded_map, top_level_scalar_fields).
    """
    lines = [_strip_dat_comment(ln).strip() for ln in content.splitlines()]
    lines = [ln for ln in lines if ln]
    n = len(lines)

    def _parse_dict(idx: int, stop_brace: bool) -> tuple[dict[str, Any], list[tuple[str, str]], int]:
        out: dict[str, Any] = {}
        scalars: list[tuple[str, str]] = []
        while idx < n:
            ln = lines[idx]
            if stop_brace and ln == "}":
                return out, scalars, idx + 1
            if ln in ("{", "}", "[", "]"):
                idx += 1
                continue
            key, rest = _split_dat_key_value(ln)
            idx += 1
            if not key:
                continue
            folded = key.casefold()
            if rest == "{":
                val, _sc, idx = _parse_dict(idx, True)
                out.setdefault(folded, val)
            elif rest == "[":
                val, idx = _parse_list(idx)
                out.setdefault(folded, val)
            elif not rest and idx < n and lines[idx] == "{":
                val, _sc, idx = _parse_dict(idx + 1, True)
                out.setdefault(folded, val)
            elif not rest and idx < n and lines[idx] == "[":
                val, idx = _parse_list(idx + 1)
                out.setdefault(folded, val)
            else:
                uval = _unquote_dat_value(rest)
                out.setdefault(folded, uval)
                scalars.append((key, uval))
        return out, scalars, idx

    def _parse_list(idx: int) -> tuple[list[Any], int]:
        items: list[Any] = []
        while idx < n:
            ln = lines[idx]
            if ln == "]":
                return items, idx + 1
            if ln == "{":
                val, _sc, idx = _parse_dict(idx + 1, True)
                items.append(val)
            elif ln == "[":
                val, idx = _parse_list(idx + 1)
                items.append(val)
            elif ln == "}":
                idx += 1
            else:
                items.append(_unquote_dat_value(ln))
                idx += 1
        return items, idx

    top_map, top_scalars, _ = _parse_dict(0, False)
    return top_map, top_scalars


def _parse_nested_item_ref(
    entry: Any,
    owner_id: int | None,
    owner_guid: str,
) -> tuple[BlueprintItemRef | None, bool, bool]:
    """Parse one InputItems/OutputItems entry -> (ref, is_tool_not_deleted, is_critical)."""
    if isinstance(entry, dict):
        raw_id = str(entry.get("id", "")).strip()
        amt = _parse_int(str(entry.get("amount", ""))) or 1
        delete_flag = str(entry.get("delete", "true")).strip().lower()
        is_tool = delete_flag == "false"
        is_critical = str(entry.get("critical", "false")).strip().lower() == "true"
        if raw_id.lower() == "this":
            if owner_id is not None or owner_guid:
                return BlueprintItemRef(owner_id, owner_guid or None, max(1, amt)), is_tool, is_critical
            return None, is_tool, is_critical
        iid, iguid = _parse_id_or_guid(raw_id)
        if iid is not None or iguid is not None:
            return BlueprintItemRef(iid, iguid, max(1, amt)), is_tool, is_critical
        return None, is_tool, is_critical

    if isinstance(entry, str):
        text = entry.strip()
        if not text:
            return None, False, False
        m = _ITEM_AMOUNT_EXPR_RE.match(text)
        token = m.group(1) if m else text.split()[0]
        amt = int(m.group(2)) if (m and m.group(2)) else 1
        if token.lower() == "this":
            if owner_id is not None or owner_guid:
                return BlueprintItemRef(owner_id, owner_guid or None, max(1, amt)), False, False
            return None, False, False
        iid, iguid = _parse_id_or_guid(token)
        if iid is not None or iguid is not None:
            return BlueprintItemRef(iid, iguid, max(1, amt)), False, False
    return None, False, False


def _parse_nested_blueprints(
    raw_list: list[Any],
    owner_id: int | None,
    owner_guid: str,
) -> tuple[BlueprintSpec, ...]:
    """Parse Unturned v3.25+ nested ``Blueprints [ { ... } ]`` list."""
    specs: list[BlueprintSpec] = []
    for i, node in enumerate(raw_list):
        if not isinstance(node, dict):
            continue

        bp_name = str(node.get("name", "")).strip()
        operation = str(node.get("operation", "")).strip()
        cat_tag = str(node.get("categorytag", "")).strip().strip('"{}').replace("-", "").lower()

        is_repair = operation.casefold() == "repairtargetitem"
        is_fill = operation.casefold() == "filltargetitem"
        is_salvage = False
        bp_type = str(node.get("type", "")).strip()
        if cat_tag in _CATEGORY_TAG_LABELS:
            cat_label, cat_repair, cat_salvage = _CATEGORY_TAG_LABELS[cat_tag]
            if not bp_type:
                bp_type = cat_label
            if cat_repair:
                is_repair = True
            if cat_salvage:
                is_salvage = True
        if is_repair and not bp_type:
            bp_type = "修理"
        elif is_fill and not bp_type:
            bp_type = "填充"
        elif not bp_type:
            bp_type = bp_name or "合成"

        # Parse InputItems (string | dict | list)
        raw_inputs = node.get("inputitems")
        in_entries = raw_inputs if isinstance(raw_inputs, list) else ([raw_inputs] if raw_inputs is not None else [])
        supplies: list[BlueprintItemRef] = []
        tools: list[tuple[BlueprintItemRef, bool]] = []
        for entry in in_entries:
            ref, is_tool, is_crit = _parse_nested_item_ref(entry, owner_id, owner_guid)
            if ref is None:
                continue
            if is_tool:
                tools.append((ref, is_crit))
            else:
                supplies.append(ref)

        # Parse OutputItems (string | dict | list; defaults to `this` unless repair/fill)
        raw_outputs = node.get("outputitems")
        out_entries = raw_outputs if isinstance(raw_outputs, list) else ([raw_outputs] if raw_outputs is not None else [])
        outputs: list[BlueprintItemRef] = []
        for entry in out_entries:
            ref, _t, _c = _parse_nested_item_ref(entry, owner_id, owner_guid)
            if ref is not None:
                outputs.append(ref)
        if not outputs and not is_repair and not is_fill and (owner_id is not None or owner_guid):
            outputs.append(BlueprintItemRef(owner_id, owner_guid or None, 1))

        # Salvage heuristic if CategoryTag wasn't explicitly Salvage
        if (
            not is_repair
            and not is_fill
            and not is_salvage
            and len(supplies) == 1
            and outputs
            and (
                (owner_id is not None and supplies[0].item_id == owner_id)
                or (owner_guid and supplies[0].item_guid == owner_guid)
            )
            and not all(
                (owner_id is not None and o.item_id == owner_id) or (owner_guid and o.item_guid == owner_guid)
                for o in outputs
            )
        ):
            is_salvage = True

        primary_tool = tools[0][0] if tools else None
        primary_tool_crit = tools[0][1] if tools else False
        extra_tools = tuple(t[0] for t in tools[1:])

        skill = str(node.get("skill", "")).strip()
        skill_level = _parse_int(str(node.get("skill_level") or node.get("skilllevel") or node.get("level") or "")) or 0
        map_name = str(node.get("map", "")).strip()
        req_heat = "requiresheat" in node and str(node.get("requiresheat", "true")).strip().lower() != "false"

        if not supplies and not outputs and not is_repair and not is_fill:
            continue

        specs.append(
            BlueprintSpec(
                index=i,
                bp_type=bp_type,
                supplies=tuple(supplies),
                outputs=tuple(outputs),
                tool_id=primary_tool.item_id if primary_tool else None,
                tool_guid=primary_tool.item_guid if primary_tool else None,
                tool_critical=primary_tool_crit,
                extra_tools=extra_tools,
                skill=skill,
                skill_level=skill_level,
                map_name=map_name,
                is_repair=is_repair,
                is_salvage=is_salvage,
                bp_name=bp_name,
                requires_heat=req_heat,
            )
        )
    return tuple(specs)


def _parse_blueprints(
    kv: dict[str, str],
    owner_id: int | None,
    owner_guid: str,
    *,
    nested_blueprints: list[Any] | None = None,
) -> tuple[BlueprintSpec, ...]:
    if isinstance(nested_blueprints, list) and nested_blueprints:
        return _parse_nested_blueprints(nested_blueprints, owner_id, owner_guid)

    bp_count = _parse_int(kv.get("blueprints"))
    if not bp_count or bp_count <= 0:
        return ()

    specs: list[BlueprintSpec] = []
    for i in range(min(bp_count, 64)):
        p = f"blueprint_{i}_"
        bp_type = kv.get(p + "type", "Tool").strip() or "Tool"
        is_repair = bp_type.casefold() == "repair"

        # Parse supplies
        sup_count = _parse_int(kv.get(p + "supplies"))
        supplies: list[BlueprintItemRef] = []
        if sup_count is not None and sup_count > 0:
            for s in range(min(sup_count, 32)):
                sid, sguid = _parse_id_or_guid(kv.get(f"{p}supply_{s}_id"))
                amt = _parse_int(kv.get(f"{p}supply_{s}_amount")) or 1
                if sid is not None or sguid is not None:
                    supplies.append(BlueprintItemRef(sid, sguid, max(1, amt)))
        else:
            # Some blueprints omit Blueprint_i_Supplies and only specify Blueprint_i_Supply_0_ID
            for s in range(16):
                raw_sup = kv.get(f"{p}supply_{s}_id")
                if raw_sup is None:
                    break
                sid, sguid = _parse_id_or_guid(raw_sup)
                amt = _parse_int(kv.get(f"{p}supply_{s}_amount")) or 1
                if sid is not None or sguid is not None:
                    supplies.append(BlueprintItemRef(sid, sguid, max(1, amt)))

        # Parse outputs (Output_k_ID or Product/Products or default to owner item)
        outputs: list[BlueprintItemRef] = []
        out_count = _parse_int(kv.get(p + "outputs"))
        if out_count is not None and out_count > 0:
            for o in range(min(out_count, 16)):
                oid, oguid = _parse_id_or_guid(kv.get(f"{p}output_{o}_id"))
                oamt = _parse_int(kv.get(f"{p}output_{o}_amount")) or 1
                if oid is not None or oguid is not None:
                    outputs.append(BlueprintItemRef(oid, oguid, max(1, oamt)))
        elif (p + "product") in kv:
            pid, pguid = _parse_id_or_guid(kv.get(p + "product"))
            pamt = _parse_int(kv.get(p + "products")) or 1
            if pid is not None or pguid is not None:
                outputs.append(BlueprintItemRef(pid, pguid, max(1, pamt)))
        elif not is_repair and (owner_id is not None or owner_guid):
            pamt = _parse_int(kv.get(p + "products")) or 1
            outputs.append(BlueprintItemRef(owner_id, owner_guid or None, max(1, pamt)))

        tool_id, tool_guid = _parse_id_or_guid(kv.get(p + "tool"))
        tool_critical = (p + "tool_critical") in kv and kv.get(p + "tool_critical", "true").strip().lower() != "false"
        skill = kv.get(p + "skill", "").strip()
        skill_level = _parse_int(kv.get(p + "level")) or 0
        map_name = kv.get(p + "map", "").strip()

        # Salvage heuristic: single supply is owner item itself and output is another item
        is_salvage = False
        if (
            not is_repair
            and len(supplies) == 1
            and outputs
            and (
                (owner_id is not None and supplies[0].item_id == owner_id)
                or (owner_guid and supplies[0].item_guid == owner_guid)
            )
            and not all(
                (owner_id is not None and o.item_id == owner_id) or (owner_guid and o.item_guid == owner_guid)
                for o in outputs
            )
        ):
            is_salvage = True

        specs.append(
            BlueprintSpec(
                index=i,
                bp_type=bp_type,
                supplies=tuple(supplies),
                outputs=tuple(outputs),
                tool_id=tool_id,
                tool_guid=tool_guid,
                tool_critical=tool_critical,
                skill=skill,
                skill_level=skill_level,
                map_name=map_name,
                is_repair=is_repair,
                is_salvage=is_salvage,
            )
        )
    return tuple(specs)


def _normalize_rarity(raw: str) -> str:
    low = raw.strip().casefold()
    for name in RARITY_ORDER:
        if name.casefold() == low:
            return name
    return ""


def _classify_asset_type(raw_type: str) -> tuple[str, str, str]:
    low = raw_type.strip().casefold()
    if low in _TYPE_TO_CATEGORY:
        return _TYPE_TO_CATEGORY[low]
    return ("other", "other", raw_type.strip() or "未知类型")


_UNSET_LOC = object()


def _extract_localization(
    folder: Path,
    *,
    en_path_hint: Path | None | object = _UNSET_LOC,
    zh_path_hint: Path | None | object = _UNSET_LOC,
) -> tuple[str, str, str, str, Path | None, Path | None]:
    if en_path_hint is _UNSET_LOC:
        en_path: Path | None = folder / "English.dat"
        has_en = en_path.is_file()
    else:
        en_path = en_path_hint  # type: ignore[assignment]
        has_en = en_path is not None

    if zh_path_hint is _UNSET_LOC:
        zh_path: Path | None = folder / "Schinese.dat"
        has_zh = zh_path.is_file()
    else:
        zh_path = zh_path_hint  # type: ignore[assignment]
        has_zh = zh_path is not None

    en_name = en_desc = zh_name = zh_desc = ""

    if has_en and en_path is not None:
        try:
            en_doc = read_dat(en_path)
            en_map = en_doc.by_key()
            en_name = en_map["name"].value.strip() if "name" in en_map else (
                en_map["character"].value.strip() if "character" in en_map else ""
            )
            en_desc = en_map["description"].value.strip() if "description" in en_map else ""
        except (OSError, ValueError):
            pass

    if has_zh and zh_path is not None:
        try:
            zh_doc = read_dat(zh_path)
            zh_map = zh_doc.by_key()
            zh_name = zh_map["name"].value.strip() if "name" in zh_map else (
                zh_map["character"].value.strip() if "character" in zh_map else ""
            )
            zh_desc = zh_map["description"].value.strip() if "description" in zh_map else ""
            # Treat placeholder identical to English as untranslated for display preference
            if zh_name and en_name and zh_name == en_name:
                zh_name = ""
            if zh_desc and en_desc and zh_desc == en_desc:
                zh_desc = ""
        except (OSError, ValueError):
            pass

    return en_name, zh_name, en_desc, zh_desc, (en_path if has_en else None), (zh_path if has_zh else None)


def _find_asset_dat_files(
    root: Path,
    *,
    cancel_check: Callable[[], bool] | None = None,
) -> list[tuple[Path, Path | None, Path | None]]:
    """Single-pass os.scandir collecting (asset_dat, sibling_english_dat, sibling_schinese_dat)."""
    base = Path(root)
    if not base.is_dir():
        return []
    found: list[tuple[Path, Path | None, Path | None]] = []
    stack: list[str] = [str(base)]
    visited = 0

    while stack:
        if cancel_check is not None and (visited & 31) == 0 and cancel_check():
            raise OperationCancelled("已取消资产扫描")
        cur = stack.pop()
        visited += 1
        dats: list[Path] = []
        en_path: Path | None = None
        zh_path: Path | None = None
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    name = entry.name
                    nl = name.lower()
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if nl not in _SKIP_DIRS:
                                stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False) and nl.endswith(".dat"):
                            if nl == "english.dat":
                                en_path = Path(entry.path)
                            elif nl == "schinese.dat":
                                zh_path = Path(entry.path)
                            elif nl not in _IGNORE_DAT_NAMES:
                                dats.append(Path(entry.path))
                    except OSError:
                        continue
        except OSError:
            continue
        for dp in dats:
            found.append((dp, en_path, zh_path))
    found.sort(key=lambda item: str(item[0]).lower())
    return found


def _parse_asset_file(
    dat_path: Path,
    root: Path,
    origin: str,
    *,
    source_label: str = "",
    key_prefix: str = "",
    en_path_hint: Path | None | object = _UNSET_LOC,
    zh_path_hint: Path | None | object = _UNSET_LOC,
) -> AssetRecord | None:
    try:
        raw_bytes = dat_path.read_bytes()
        content = raw_bytes.decode("utf-8-sig", errors="replace")
    except OSError:
        return None
    if not content.strip():
        return None

    top_map, fields = _parse_dat_tree(content)
    if not top_map and not fields:
        return None

    kv: dict[str, str] = {k: v for k, v in top_map.items() if isinstance(v, str)}
    nested_bps = top_map.get("blueprints") if isinstance(top_map.get("blueprints"), list) else None

    raw_type = kv.get("type", "").strip()
    asset_id = _parse_int(kv.get("id"))
    guid = kv.get("guid", "").strip().strip('"{}').replace("-", "").lower()
    if not raw_type and asset_id is None and not guid:
        return None

    group_code, sub_code, type_label = _classify_asset_type(raw_type)
    rarity = _normalize_rarity(kv.get("rarity", ""))
    size_x = _parse_int(kv.get("size_x")) or 0
    size_y = _parse_int(kv.get("size_y")) or 0
    blueprints = _parse_blueprints(kv, asset_id, guid, nested_blueprints=nested_bps)

    folder = dat_path.parent
    en_name, zh_name, en_desc, zh_desc, en_dat, zh_dat = _extract_localization(
        folder,
        en_path_hint=en_path_hint,
        zh_path_hint=zh_path_hint,
    )

    try:
        rel = dat_path.relative_to(root)
    except ValueError:
        rel = Path(dat_path.name)

    prefix = key_prefix or origin
    key = f"{prefix}:{rel.as_posix().lower()}"
    return AssetRecord(
        key=key,
        source_dat=dat_path,
        folder=folder,
        relative_path=rel,
        asset_id=asset_id,
        guid=guid,
        asset_type=raw_type or "Unknown",
        group_code=group_code,
        sub_code=sub_code,
        type_label=type_label,
        rarity=rarity,
        origin=origin,
        english_name=en_name or folder.name,
        chinese_name=zh_name,
        english_desc=en_desc,
        chinese_desc=zh_desc,
        size_x=size_x,
        size_y=size_y,
        fields=tuple(fields),
        blueprints=blueprints,
        english_dat=en_dat,
        schinese_dat=zh_dat,
        source_label=source_label or ("原版" if origin == "vanilla" else root.name),
    )


class AssetCatalog:
    """Indexed collection of Unturned mod + optional vanilla assets with crafting & reference graphs."""

    def __init__(self, records: list[AssetRecord]) -> None:
        self._records_list: list[AssetRecord] = list(records)
        self.records: tuple[AssetRecord, ...] = tuple(self._records_list)
        self._index_by_key: dict[str, int] = {r.key: idx for idx, r in enumerate(self._records_list)}
        self.by_key: dict[str, AssetRecord] = {r.key: r for r in self._records_list}
        self._keys_by_folder: dict[str, list[str]] = defaultdict(list)
        for rec in self._records_list:
            self._keys_by_folder[self._norm_folder_key(rec.folder)].append(rec.key)
        self.by_guid: dict[str, AssetRecord] = {}
        self.by_item_id: dict[int, AssetRecord] = {}
        self.by_any_id: dict[int, AssetRecord] = {}
        self.craft_producers: dict[str, list[tuple[AssetRecord, BlueprintSpec]]] = defaultdict(list)
        self.used_in_blueprints: dict[str, list[tuple[AssetRecord, BlueprintSpec]]] = defaultdict(list)
        self.references_to: dict[str, list[AssetReference]] = defaultdict(list)

        # Index mod records first so mod overrides vanilla on identical ID/GUID
        ordered = sorted(records, key=lambda r: 0 if r.origin == "mod" else 1)
        for rec in ordered:
            if rec.guid and rec.guid not in self.by_guid:
                self.by_guid[rec.guid] = rec
            if rec.asset_id is not None:
                if rec.is_item and rec.asset_id not in self.by_item_id:
                    self.by_item_id[rec.asset_id] = rec
                if rec.asset_id not in self.by_any_id:
                    self.by_any_id[rec.asset_id] = rec

        self._build_graphs()

    @staticmethod
    def _norm_folder_key(folder: Path) -> str:
        return os.path.normcase(os.path.normpath(os.path.abspath(str(folder))))

    def refresh_folder_localization(self, folder: Path) -> list[AssetRecord]:
        """Re-read English.dat / Schinese.dat for assets in ``folder`` and update catalog records in place."""
        fkey = self._norm_folder_key(folder)
        keys = self._keys_by_folder.get(fkey)
        if not keys:
            try:
                fkey = os.path.normcase(str(Path(folder).resolve()))
            except OSError:
                return []
            keys = self._keys_by_folder.get(fkey)
            if not keys:
                return []

        en_name, zh_name, en_desc, zh_desc, en_dat, zh_dat = _extract_localization(Path(folder))
        updated_records: list[AssetRecord] = []
        changed_any = False

        for key in keys:
            old = self.by_key.get(key)
            if old is None:
                continue
            new_en_name = en_name or old.folder.name
            if (
                old.english_name == new_en_name
                and old.chinese_name == zh_name
                and old.english_desc == en_desc
                and old.chinese_desc == zh_desc
                and old.english_dat == en_dat
                and old.schinese_dat == zh_dat
            ):
                continue

            updated = replace(
                old,
                english_name=new_en_name,
                chinese_name=zh_name,
                english_desc=en_desc,
                chinese_desc=zh_desc,
                english_dat=en_dat,
                schinese_dat=zh_dat,
            )
            idx = self._index_by_key.get(key)
            if idx is not None:
                self._records_list[idx] = updated
            self.by_key[key] = updated
            if updated.guid and self.by_guid.get(updated.guid) is old:
                self.by_guid[updated.guid] = updated
            if updated.asset_id is not None:
                if self.by_item_id.get(updated.asset_id) is old:
                    self.by_item_id[updated.asset_id] = updated
                if self.by_any_id.get(updated.asset_id) is old:
                    self.by_any_id[updated.asset_id] = updated

            # Update cached record references in blueprint producer / reverse-usage / reference tables
            for prod_list in self.craft_producers.values():
                for i, (owner, bp) in enumerate(prod_list):
                    if owner.key == key:
                        prod_list[i] = (updated, bp)
            for used_list in self.used_in_blueprints.values():
                for i, (owner, bp) in enumerate(used_list):
                    if owner.key == key:
                        used_list[i] = (updated, bp)
            if updated.display_name != old.display_name:
                for ref_list in self.references_to.values():
                    for i, ref in enumerate(ref_list):
                        if ref.source_key == key:
                            ref_list[i] = replace(ref, source_name=updated.display_name)

            updated_records.append(updated)
            changed_any = True

        if changed_any:
            self.records = tuple(self._records_list)
        return updated_records

    def refresh_record_localization(self, asset_key: str) -> AssetRecord | None:
        """Refresh localization from disk for one asset key and return the latest AssetRecord."""
        rec = self.by_key.get(asset_key)
        if rec is None:
            return None
        self.refresh_folder_localization(rec.folder)
        return self.by_key.get(asset_key)

    def resolve_item(self, item_id: int | None, item_guid: str | None = None) -> AssetRecord | None:
        if item_guid:
            found = self.by_guid.get(item_guid.lower())
            if found is not None:
                return found
        if item_id is not None:
            return self.by_item_id.get(item_id) or self.by_any_id.get(item_id)
        return None

    def item_label(self, item_id: int | None, item_guid: str | None = None) -> str:
        rec = self.resolve_item(item_id, item_guid)
        if rec is not None:
            id_part = f"#{rec.asset_id}" if rec.asset_id is not None else ""
            origin_tag = " [原版]" if rec.origin == "vanilla" else ""
            return f"{rec.display_name} {id_part}{origin_tag}".strip()
        if item_id is not None:
            return f"未知物品 #{item_id}"
        if item_guid:
            return f"GUID:{item_guid[:8]}"
        return "未知物品"

    def _build_graphs(self) -> None:
        for rec in self.records:
            # 1. Blueprint producer & reverse-usage index
            for bp in rec.blueprints:
                if not bp.is_repair and not bp.is_salvage:
                    resolved_outs = [self.resolve_item(out.item_id, out.item_guid) for out in bp.outputs]
                    owner_in_outputs = any(prod is not None and prod.key == rec.key for prod in resolved_outs)
                    for prod in resolved_outs:
                        if prod is None:
                            continue
                        # Skip leftover/change refunds (e.g. Stacked Logs -> Wall + 9 Logs) so raw logs stay leaf materials
                        if owner_in_outputs and prod.key != rec.key:
                            continue
                        self.craft_producers[prod.key].append((rec, bp))

                seen_used: set[str] = set()
                for sup in bp.supplies:
                    target = self.resolve_item(sup.item_id, sup.item_guid)
                    if target is not None and target.key != rec.key and target.key not in seen_used:
                        seen_used.add(target.key)
                        self.used_in_blueprints[target.key].append((rec, bp))
                if bp.tool_id is not None or bp.tool_guid:
                    tool = self.resolve_item(bp.tool_id, bp.tool_guid)
                    if tool is not None and tool.key != rec.key and tool.key not in seen_used:
                        seen_used.add(tool.key)
                        self.used_in_blueprints[tool.key].append((rec, bp))
                for etool in bp.extra_tools:
                    tool = self.resolve_item(etool.item_id, etool.item_guid)
                    if tool is not None and tool.key != rec.key and tool.key not in seen_used:
                        seen_used.add(tool.key)
                        self.used_in_blueprints[tool.key].append((rec, bp))

            # 2. Spawn / Vendor / Quest reverse references
            kv = rec.field_map()
            tlow = rec.asset_type.casefold()
            if tlow == "spawn":
                tables = _parse_int(kv.get("tables")) or 0
                for idx in range(min(tables, 128)):
                    aid = _parse_int(kv.get(f"table_{idx}_asset_id"))
                    weight = kv.get(f"table_{idx}_weight", "")
                    if aid is not None:
                        target = self.resolve_item(aid)
                        if target is not None:
                            self.references_to[target.key].append(
                                AssetReference(
                                    rec.key,
                                    rec.display_name,
                                    "刷新表",
                                    "spawn",
                                    f"权重 {weight}" if weight else "刷新项",
                                )
                            )
            elif tlow == "vendor":
                for prefix, kind, label in (("buying", "vendor_buy", "收购"), ("selling", "vendor_sell", "出售")):
                    cnt = _parse_int(kv.get(prefix)) or 0
                    for idx in range(min(cnt, 128)):
                        iid, iguid = _parse_id_or_guid(kv.get(f"{prefix}_{idx}_id"))
                        cost = kv.get(f"{prefix}_{idx}_cost", "")
                        target = self.resolve_item(iid, iguid)
                        if target is not None:
                            self.references_to[target.key].append(
                                AssetReference(
                                    rec.key,
                                    rec.display_name,
                                    "NPC 商店",
                                    kind,
                                    f"{label}（价格 {cost}）" if cost else label,
                                )
                            )
            elif tlow == "quest":
                for prefix, kind, label in (("conditions", "quest_cond", "任务需求"), ("rewards", "quest_reward", "任务奖励")):
                    cnt = _parse_int(kv.get(prefix)) or 0
                    singular = "condition" if prefix == "conditions" else "reward"
                    for idx in range(min(cnt, 64)):
                        rtype = kv.get(f"{singular}_{idx}_type", "").casefold()
                        if "item" not in rtype:
                            continue
                        iid, iguid = _parse_id_or_guid(kv.get(f"{singular}_{idx}_id"))
                        amt = kv.get(f"{singular}_{idx}_amount", "")
                        target = self.resolve_item(iid, iguid)
                        if target is not None:
                            self.references_to[target.key].append(
                                AssetReference(
                                    rec.key,
                                    rec.display_name,
                                    "任务",
                                    kind,
                                    f"{label}" + (f" ×{amt}" if amt else ""),
                                )
                            )

    def build_crafting_tree(self, asset_key: str, *, max_depth: int = 5) -> CraftingTreeNode | None:
        root_rec = self.by_key.get(asset_key)
        if root_rec is None:
            return None

        def _expand(
            rec: AssetRecord | None,
            item_id: int | None,
            item_guid: str | None,
            amount: int,
            depth: int,
            ancestors: set[str],
        ) -> CraftingTreeNode:
            key = rec.key if rec is not None else None
            label = self.item_label(item_id, item_guid)
            if key is not None and key in ancestors:
                return CraftingTreeNode(key, item_id, item_guid, label, amount, None, (), is_cycle=True)

            if rec is None or depth >= max_depth:
                return CraftingTreeNode(key, item_id, item_guid, label, amount, None, ())

            producers = self.craft_producers.get(rec.key, [])
            # Prefer a crafting blueprint belonging to this item itself, with non-empty supplies
            chosen: BlueprintSpec | None = None
            for owner, bp in producers:
                if owner.key == rec.key and bp.supplies:
                    chosen = bp
                    break
            if chosen is None:
                for _owner, bp in producers:
                    if bp.supplies:
                        chosen = bp
                        break
            if chosen is None:
                return CraftingTreeNode(key, item_id, item_guid, label, amount, None, ())

            # Compute how many crafts are needed for `amount`
            out_amt = 1
            for out in chosen.outputs:
                if (rec.asset_id is not None and out.item_id == rec.asset_id) or (rec.guid and out.item_guid == rec.guid):
                    out_amt = max(1, out.amount)
                    break
            batches = max(1, (amount + out_amt - 1) // out_amt)

            next_anc = ancestors | ({key} if key is not None else set())
            children: list[CraftingTreeNode] = []
            for sup in chosen.supplies:
                sub_rec = self.resolve_item(sup.item_id, sup.item_guid)
                eff_id = sub_rec.asset_id if (sub_rec is not None and sub_rec.asset_id is not None) else sup.item_id
                eff_guid = sub_rec.guid if (sub_rec is not None and sub_rec.guid) else sup.item_guid
                children.append(
                    _expand(sub_rec, eff_id, eff_guid, sup.amount * batches, depth + 1, next_anc)
                )
            return CraftingTreeNode(key, item_id, item_guid, label, amount, chosen, tuple(children))

        return _expand(root_rec, root_rec.asset_id, root_rec.guid or None, 1, 0, set())

    def aggregate_base_materials(self, root: CraftingTreeNode | None) -> list[tuple[AssetRecord | None, int | None, str, int]]:
        """Sum all leaf base materials needed to craft 1 unit of root."""
        if root is None or not root.children:
            return []
        totals: dict[tuple[str | None, int | None], int] = defaultdict(int)
        labels: dict[tuple[str | None, int | None], str] = {}

        def _walk(node: CraftingTreeNode) -> None:
            if not node.children or node.is_cycle:
                k = (node.asset_key, node.item_id)
                totals[k] += node.amount
                labels[k] = node.label
                return
            for child in node.children:
                _walk(child)

        for ch in root.children:
            _walk(ch)

        result: list[tuple[AssetRecord | None, int | None, str, int]] = []
        for (akey, iid), amt in sorted(totals.items(), key=lambda item: (-item[1], labels[item[0]])):
            rec = self.by_key.get(akey) if akey else None
            result.append((rec, iid, labels[(akey, iid)], amt))
        return result


def friendly_root_label(root: Path) -> str:
    """Derive a concise human-readable mod/map label for a scanned directory."""
    name = root.name
    if name.lower() == "bundles" and root.parent != root:
        return root.parent.name
    if name.isdigit():
        try:
            subdirs = [p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith(".")]
            if len(subdirs) == 1:
                return f"{subdirs[0]} ({name})"
        except OSError:
            pass
    return name or str(root)


def scan_asset_catalog(
    primary_root: Path | Sequence[Path],
    *,
    vanilla_root: Path | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> AssetCatalog:
    """Scan one or more mod/map folders (plus optional Unturned vanilla Bundles) into an indexed AssetCatalog."""
    raw_roots = [Path(primary_root)] if isinstance(primary_root, (str, Path)) else [Path(p) for p in primary_root]
    primary_roots: list[Path] = []
    seen_roots: set[Path] = set()
    for p in raw_roots:
        if not p.is_dir():
            raise ValueError(f"文件夹不存在：{p}")
        res = p.resolve()
        if res not in seen_roots:
            seen_roots.add(res)
            primary_roots.append(p)
    if not primary_roots:
        raise ValueError("请至少选择一个模组或地图文件夹。")

    if progress_cb is not None:
        progress_cb(0, 0, f"正在遍历 {len(primary_roots)} 个模组/地图资产目录…")

    mod_batches: list[tuple[int, Path, str, list[tuple[Path, Path | None, Path | None]]]] = []
    seen_files: set[str] = set()
    total_mod_files = 0
    for idx, root in enumerate(primary_roots):
        label = friendly_root_label(root)
        files = _find_asset_dat_files(root, cancel_check=cancel_check)
        deduped: list[tuple[Path, Path | None, Path | None]] = []
        for item in files:
            norm = os.path.normcase(os.path.normpath(os.path.abspath(str(item[0]))))
            if norm not in seen_files:
                seen_files.add(norm)
                deduped.append(item)
        mod_batches.append((idx, root, label, deduped))
        total_mod_files += len(deduped)

    vanilla_files: list[tuple[Path, Path | None, Path | None]] = []
    vanilla_base: Path | None = None
    if vanilla_root is not None:
        vr = Path(vanilla_root)
        bundles = vr / "Bundles" if (vr / "Bundles").is_dir() else vr
        if bundles.is_dir():
            bundles_res = bundles.resolve()
            if bundles_res not in seen_roots:
                if progress_cb is not None:
                    progress_cb(0, 0, "正在遍历游戏本体原版资产…")
                vanilla_base = bundles
                for item in _find_asset_dat_files(bundles, cancel_check=cancel_check):
                    norm = os.path.normcase(os.path.normpath(os.path.abspath(str(item[0]))))
                    if norm not in seen_files:
                        seen_files.add(norm)
                        vanilla_files.append(item)

    total = total_mod_files + len(vanilla_files)

    # Build flat parse work list so small-file I/O can run concurrently across worker threads
    work_items: list[tuple[Path, Path | None, Path | None, Path, str, str, str]] = []
    multi_mod = len(mod_batches) > 1
    for idx, root_res, label, files in mod_batches:
        key_prefix = f"mod{idx}" if multi_mod else "mod"
        for dp, en_p, zh_p in files:
            work_items.append((dp, en_p, zh_p, root_res, "mod", label, key_prefix))
    if vanilla_base is not None:
        for dp, en_p, zh_p in vanilla_files:
            work_items.append((dp, en_p, zh_p, vanilla_base, "vanilla", "原版", "vanilla"))

    def _parse_work_item(
        item: tuple[Path, Path | None, Path | None, Path, str, str, str],
    ) -> AssetRecord | None:
        dp, en_p, zh_p, base_r, origin, label, kp = item
        return _parse_asset_file(
            dp,
            base_r,
            origin,
            source_label=label,
            key_prefix=kp,
            en_path_hint=en_p,
            zh_path_hint=zh_p,
        )

    parsed_maybe = parallel_map_ordered(
        work_items,
        _parse_work_item,
        threshold=64,
        chunk_size=40,
        progress_cb=progress_cb,
        progress_message=lambda done, tot: f"正在解析资产数据：{done} / {tot}",
        cancel_check=cancel_check,
        cancel_message="已取消资产扫描",
        sequential_progress_step=40,
    )
    records: list[AssetRecord] = [rec for rec in parsed_maybe if rec is not None]

    if progress_cb is not None:
        progress_cb(total, total, "正在构建合成配方树与关联索引…")

    records.sort(
        key=lambda r: (
            0 if r.origin == "mod" else 1,
            r.asset_id if r.asset_id is not None else 9999999,
            r.display_name.casefold(),
        )
    )
    return AssetCatalog(records)


# --- Structured Chinese attribute grouping ---
_COMMON_LABELS: dict[str, str] = {
    "id": "资产 ID",
    "guid": "GUID",
    "type": "类型",
    "rarity": "稀有度",
    "useable": "使用方式",
    "slot": "装备槽位",
    "size_x": "占用宽度 (格)",
    "size_y": "占用高度 (格)",
    "size_z": "缩放深度",
    "amount": "堆叠/数量",
    "count_max": "最大弹药/容量",
    "quality_min": "最小耐久 (%)",
    "quality_max": "最大耐久 (%)",
    "width": "储物宽 (格)",
    "height": "储物高 (格)",
    "armor": "护甲伤害倍率",
    "armor_explosion": "防爆倍率",
    "proof_water": "防水",
    "proof_fire": "防火",
    "proof_radiation": "防辐射",
    "range": "射程 (m)",
    "firerate": "射速间隔 (ticks)",
    "action": "射击动作",
    "caliber": "口径 ID",
    "magazine": "默认弹匣",
    "sight": "默认瞄具",
    "barrel": "默认枪口",
    "grip": "默认握把",
    "tactical": "默认战术配件",
    "ammo_min": "生成最少弹药",
    "ammo_max": "生成最多弹药",
    "player_damage": "对玩家伤害",
    "player_skull_multiplier": "爆头倍率",
    "player_spine_multiplier": "躯干倍率",
    "player_arm_multiplier": "手臂倍率",
    "player_leg_multiplier": "腿部倍率",
    "zombie_damage": "对僵尸伤害",
    "animal_damage": "对动物伤害",
    "barricade_damage": "对路障伤害",
    "structure_damage": "对建筑伤害",
    "vehicle_damage": "对载具伤害",
    "resource_damage": "对资源伤害",
    "object_damage": "对物体伤害",
    "strength": "重击倍率",
    "stamina": "体力消耗/回复",
    "health": "生命值 / 耐久度",
    "food": "饱食度回复",
    "water": "水分回复",
    "virus": "感染/免疫变化",
    "energy": "体力回复",
    "bleeding": "止血",
    "broken": "治疗骨折",
    "fuel": "油箱容量",
    "speed_min": "倒车极速",
    "speed_max": "前进极速",
    "steer_min": "低速转向",
    "steer_max": "高速转向",
    "brake": "刹车力度",
    "trunk_storage_x": "后备箱宽 (格)",
    "trunk_storage_y": "后备箱高 (格)",
    "explosion": "爆炸特效 ID",
    "invulnerable": "免受低口径伤害",
    "unobtainable": "不可常规获取",
    "pro": "装饰品 (Pro)",
}

_LINKABLE_KEYS = {"magazine", "sight", "barrel", "grip", "tactical"}

_GROUP_KEYS: list[tuple[str, tuple[str, ...]]] = [
    ("基础信息", ("id", "guid", "type", "rarity", "useable", "slot", "size_x", "size_y", "amount", "count_max", "quality_min", "quality_max")),
    ("战斗与伤害", ("range", "firerate", "action", "caliber", "ammo_min", "ammo_max", "player_damage", "player_skull_multiplier", "player_spine_multiplier", "player_arm_multiplier", "player_leg_multiplier", "zombie_damage", "animal_damage", "barricade_damage", "structure_damage", "vehicle_damage", "resource_damage", "object_damage", "strength")),
    ("默认配件", ("magazine", "sight", "barrel", "grip", "tactical")),
    ("生存与消耗", ("health", "food", "water", "virus", "energy", "stamina", "bleeding", "broken")),
    ("装备与储物", ("width", "height", "armor", "armor_explosion", "proof_water", "proof_fire", "proof_radiation")),
    ("载具与建筑", ("speed_max", "speed_min", "fuel", "steer_min", "steer_max", "brake", "trunk_storage_x", "trunk_storage_y", "invulnerable")),
]


def structured_attributes(record: AssetRecord) -> list[tuple[str, list[tuple[str, str, int | None]]]]:
    """Group key attributes with Chinese labels and optional linked item IDs."""
    kv = record.field_map()
    used: set[str] = set()
    groups: list[tuple[str, list[tuple[str, str, int | None]]]] = []

    for title, keys in _GROUP_KEYS:
        rows: list[tuple[str, str, int | None]] = []
        for k in keys:
            if k in kv:
                used.add(k)
                val = kv[k] or "是"
                linked = _parse_int(kv[k]) if k in _LINKABLE_KEYS else None
                rows.append((_COMMON_LABELS.get(k, k), val, linked))
        if rows:
            groups.append((title, rows))

    # Fire modes shortcut for guns
    fire_modes = [label for key, label in (("safety", "保险"), ("semi", "单发"), ("burst", "连发"), ("auto", "全自动")) if key in kv]
    if fire_modes:
        used.update({"safety", "semi", "burst", "auto"})
        groups.insert(1 if groups else 0, ("开火模式", [("支持模式", " / ".join(fire_modes), None)]))

    # Remaining non-blueprint, non-action fields
    others: list[tuple[str, str, int | None]] = []
    for raw_k, raw_v in record.fields:
        low = raw_k.casefold()
        if low in used or low.startswith("blueprint_") or low == "blueprints" or low.startswith("action_"):
            continue
        others.append((_COMMON_LABELS.get(low, raw_k), raw_v or "是", None))
    if others:
        groups.append(("其他参数", others[:80]))
    return groups


# --- Unturned rich-text (<color=...>, <br>) safe HTML renderer ---
_NAMED_COLORS = {
    "common": "#cbd5e1",
    "uncommon": "#22c55e",
    "rare": "#3b82f6",
    "epic": "#a855f7",
    "legendary": "#ec4899",
    "mythical": "#ef4444",
    "red": "#ef4444",
    "green": "#22c55e",
    "blue": "#3b82f6",
    "yellow": "#eab308",
    "orange": "#f97316",
    "cyan": "#06b6d4",
    "white": "#f8fafc",
    "black": "#0f172a",
}
_COLOR_OPEN_RE = re.compile(r"&lt;color=([#a-zA-Z0-9]+)&gt;", re.IGNORECASE)
_COLOR_CLOSE_RE = re.compile(r"&lt;/color&gt;", re.IGNORECASE)
_BR_ESCAPED_RE = re.compile(r"&lt;br\s*/?&gt;", re.IGNORECASE)


def _hex_to_rgb(color_hex: str) -> tuple[int, int, int] | None:
    raw = color_hex.strip().lstrip("#")
    if len(raw) == 3:
        raw = "".join(ch * 2 for ch in raw)
    elif len(raw) == 8:
        raw = raw[:6]
    if len(raw) != 6:
        return None
    try:
        return int(raw[0:2], 16), int(raw[2:4], 16), int(raw[4:6], 16)
    except ValueError:
        return None


def _rel_luminance(r: int, g: int, b: int) -> float:
    def _lin(c: int) -> float:
        s = c / 255.0
        return s / 12.92 if s <= 0.03928 else ((s + 0.055) / 1.055) ** 2.4

    return 0.2126 * _lin(r) + 0.7152 * _lin(g) + 0.0722 * _lin(b)


def _contrast_ratio(l1: float, l2: float) -> float:
    hi, lo = (l1, l2) if l1 >= l2 else (l2, l1)
    return (hi + 0.05) / (lo + 0.05)


def ensure_readable_hex_color(color_hex: str, *, dark_mode: bool, min_ratio: float = 4.6) -> str:
    """Adjust a game rich-text hex color toward white/black until readable on the active card background."""
    rgb = _hex_to_rgb(color_hex)
    if rgb is None:
        return "#60a5fa" if dark_mode else "#1d4ed8"
    bg_lum = _rel_luminance(43, 43, 48) if dark_mode else _rel_luminance(255, 255, 255)
    r, g, b = rgb
    if _contrast_ratio(_rel_luminance(r, g, b), bg_lum) >= min_ratio:
        return f"#{r:02x}{g:02x}{b:02x}"
    target = 248 if dark_mode else 18
    for step in range(1, 21):
        t = step / 20.0
        nr = int(round(r + (target - r) * t))
        ng = int(round(g + (target - g) * t))
        nb = int(round(b + (target - b) * t))
        if _contrast_ratio(_rel_luminance(nr, ng, nb), bg_lum) >= min_ratio:
            return f"#{nr:02x}{ng:02x}{nb:02x}"
    return "#f3f4f6" if dark_mode else "#0f172a"


def unturned_richtext_to_html(text: str, *, dark_mode: bool = False) -> str:
    """Safely convert Unturned <color=...> and <br> tags to QLabel-compatible HTML with theme-safe contrast."""
    if not text:
        return ""
    escaped = html.escape(text)
    escaped = _BR_ESCAPED_RE.sub("<br>", escaped)

    def _repl_color(match: re.Match[str]) -> str:
        raw = match.group(1).strip()
        base = raw if raw.startswith("#") and len(raw) in (4, 7, 9) else _NAMED_COLORS.get(raw.lower(), "#3b82f6")
        safe = ensure_readable_hex_color(base, dark_mode=dark_mode, min_ratio=4.6)
        return f'<span style="color:{safe}; font-weight:600;">'

    escaped = _COLOR_OPEN_RE.sub(_repl_color, escaped)
    escaped = _COLOR_CLOSE_RE.sub("</span>", escaped)
    return escaped
