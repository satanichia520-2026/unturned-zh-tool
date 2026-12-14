"""Read-only Unturned asset catalog indexer, Blueprint crafting tree, attributes, and reverse references."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass
import html
import os
from pathlib import Path
import re
from typing import Callable

from . import OperationCancelled
from .dat import read_dat

_SKIP_DIRS = {".git", "__pycache__", ".venv", "node_modules"}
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
    skill: str = ""
    skill_level: int = 0
    map_name: str = ""
    is_repair: bool = False
    is_salvage: bool = False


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

    @property
    def display_name(self) -> str:
        return self.chinese_name or self.english_name or self.folder.name

    @property
    def is_item(self) -> bool:
        return self.group_code in _ITEM_GROUPS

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
    tok = value.strip().split()[0].strip('"')
    if tok.isdigit():
        return int(tok), None
    if len(tok) == 32 and all(c in "0123456789abcdefABCDEF" for c in tok):
        return None, tok.lower()
    return None, None


def _parse_blueprints(kv: dict[str, str], owner_id: int | None, owner_guid: str) -> tuple[BlueprintSpec, ...]:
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


def _extract_localization(folder: Path) -> tuple[str, str, str, str, Path | None, Path | None]:
    en_path = folder / "English.dat"
    zh_path = folder / "Schinese.dat"
    en_name = en_desc = zh_name = zh_desc = ""
    has_en = en_path.is_file()
    has_zh = zh_path.is_file()

    if has_en:
        try:
            en_doc = read_dat(en_path)
            en_map = en_doc.by_key()
            en_name = en_map["name"].value.strip() if "name" in en_map else (
                en_map["character"].value.strip() if "character" in en_map else ""
            )
            en_desc = en_map["description"].value.strip() if "description" in en_map else ""
        except (OSError, ValueError):
            pass

    if has_zh:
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
) -> list[Path]:
    base = Path(root)
    if not base.is_dir():
        return []
    found: list[Path] = []
    stack: list[str] = [str(base)]
    visited = 0

    while stack:
        if cancel_check is not None and (visited & 31) == 0 and cancel_check():
            raise OperationCancelled("已取消资产扫描")
        cur = stack.pop()
        visited += 1
        try:
            with os.scandir(cur) as it:
                for entry in it:
                    name = entry.name
                    nl = name.lower()
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if nl not in _SKIP_DIRS:
                                stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False) and nl.endswith(".dat") and nl not in _IGNORE_DAT_NAMES:
                            found.append(Path(entry.path))
                    except OSError:
                        continue
        except OSError:
            continue
    found.sort(key=lambda p: str(p).lower())
    return found


def _parse_asset_file(dat_path: Path, root: Path, origin: str) -> AssetRecord | None:
    try:
        doc = read_dat(dat_path)
    except (OSError, ValueError):
        return None
    if not doc.entries:
        return None

    kv: dict[str, str] = {}
    fields: list[tuple[str, str]] = []
    for entry in doc.entries:
        folded = entry.key.casefold()
        if folded not in kv:
            kv[folded] = entry.value.strip()
        fields.append((entry.key, entry.value.strip()))

    raw_type = kv.get("type", "").strip()
    asset_id = _parse_int(kv.get("id"))
    guid = kv.get("guid", "").strip().lower()
    if not raw_type and asset_id is None and not guid:
        return None

    group_code, sub_code, type_label = _classify_asset_type(raw_type)
    rarity = _normalize_rarity(kv.get("rarity", ""))
    size_x = _parse_int(kv.get("size_x")) or 0
    size_y = _parse_int(kv.get("size_y")) or 0
    blueprints = _parse_blueprints(kv, asset_id, guid)

    folder = dat_path.parent
    en_name, zh_name, en_desc, zh_desc, en_dat, zh_dat = _extract_localization(folder)

    try:
        rel = dat_path.relative_to(root)
    except ValueError:
        rel = Path(dat_path.name)

    key = f"{origin}:{rel.as_posix().lower()}"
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
    )


class AssetCatalog:
    """Indexed collection of Unturned mod + optional vanilla assets with crafting & reference graphs."""

    def __init__(self, records: list[AssetRecord]) -> None:
        self.records: tuple[AssetRecord, ...] = tuple(records)
        self.by_key: dict[str, AssetRecord] = {r.key: r for r in records}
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
                    for out in bp.outputs:
                        prod = self.resolve_item(out.item_id, out.item_guid)
                        if prod is not None:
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
                children.append(
                    _expand(sub_rec, sup.item_id, sup.item_guid, sup.amount * batches, depth + 1, next_anc)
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


def scan_asset_catalog(
    primary_root: Path,
    *,
    vanilla_root: Path | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> AssetCatalog:
    """Scan mod/map folder (and optional Unturned vanilla Bundles) into an indexed AssetCatalog."""
    primary = Path(primary_root)
    if not primary.is_dir():
        raise ValueError(f"文件夹不存在：{primary}")

    if progress_cb is not None:
        progress_cb(0, 0, "正在遍历模组/地图资产文件…")
    mod_files = _find_asset_dat_files(primary, cancel_check=cancel_check)

    vanilla_files: list[Path] = []
    vanilla_base: Path | None = None
    if vanilla_root is not None:
        vr = Path(vanilla_root)
        bundles = vr / "Bundles" if (vr / "Bundles").is_dir() else vr
        if bundles.is_dir() and bundles.resolve() != primary.resolve():
            if progress_cb is not None:
                progress_cb(0, 0, "正在遍历游戏本体原版资产…")
            vanilla_base = bundles
            vanilla_files = _find_asset_dat_files(bundles, cancel_check=cancel_check)

    total = len(mod_files) + len(vanilla_files)
    records: list[AssetRecord] = []
    done = 0

    for path in mod_files:
        done += 1
        if cancel_check is not None and (done & 31) == 0 and cancel_check():
            raise OperationCancelled("已取消资产扫描")
        rec = _parse_asset_file(path, primary, "mod")
        if rec is not None:
            records.append(rec)
        if progress_cb is not None and (done == total or done % 40 == 0):
            progress_cb(done, total, f"正在解析资产数据：{done} / {total}")

    if vanilla_base is not None:
        for path in vanilla_files:
            done += 1
            if cancel_check is not None and (done & 31) == 0 and cancel_check():
                raise OperationCancelled("已取消资产扫描")
            rec = _parse_asset_file(path, vanilla_base, "vanilla")
            if rec is not None:
                records.append(rec)
            if progress_cb is not None and (done == total or done % 40 == 0):
                progress_cb(done, total, f"正在解析原版参考资产：{done} / {total}")

    if progress_cb is not None:
        progress_cb(total, total, "正在构建合成配方树与关联索引…")

    records.sort(key=lambda r: (0 if r.origin == "mod" else 1, r.asset_id if r.asset_id is not None else 9999999, r.display_name.casefold()))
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


def unturned_richtext_to_html(text: str) -> str:
    """Safely convert Unturned <color=...> and <br> tags to QLabel-compatible HTML."""
    if not text:
        return ""
    escaped = html.escape(text)
    escaped = _BR_ESCAPED_RE.sub("<br>", escaped)

    def _repl_color(match: re.Match[str]) -> str:
        raw = match.group(1).strip()
        color = raw if raw.startswith("#") and len(raw) in (4, 7, 9) else _NAMED_COLORS.get(raw.lower(), "#3b82f6")
        return f'<span style="color:{color}; font-weight:600;">'

    escaped = _COLOR_OPEN_RE.sub(_repl_color, escaped)
    escaped = _COLOR_CLOSE_RE.sub("</span>", escaped)
    return escaped
