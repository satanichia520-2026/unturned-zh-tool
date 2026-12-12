"""Offline parser and safe saver for Unturned GPS/Chart map location nodes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import os
from pathlib import Path
import re
import struct
import tempfile

from .excel import read_xlsx, write_xlsx
from .export import backup_file


class LocationCategory(StrEnum):
    MAIN_MAP = "主地图区域"
    OTHER = "其他地名"


@dataclass(frozen=True, slots=True)
class MapSizeInfo:
    code: int
    name: str
    size: int

    @property
    def half_extent(self) -> float:
        return self.size / 2.0

    @property
    def label(self) -> str:
        return f"{self.name} ({self.size}×{self.size})"


_LEVEL_SIZES: dict[int, tuple[str, int]] = {
    0: ("Tiny", 512),
    1: ("Small", 1024),
    2: ("Medium", 2048),
    3: ("Large", 4096),
    4: ("Insane", 8192),
}


@dataclass(frozen=True, slots=True)
class MapLocationNode:
    node_id: str
    instance_id: str | None
    source_kind: str  # "hierarchy", "both", "nodes_only"
    name: str
    is_visible_on_map: bool
    position: tuple[float, float, float]
    category: LocationCategory
    category_reason: str
    legacy_index: int | None = None

    @property
    def display_id(self) -> str:
        if self.instance_id is not None:
            return self.instance_id
        if self.legacy_index is not None:
            return f"旧版#{self.legacy_index + 1}"
        return self.node_id

    @property
    def position_xz_text(self) -> str:
        return f"({self.position[0]:.1f}, {self.position[2]:.1f})"


@dataclass(frozen=True, slots=True)
class _ParsedHierarchyLocation:
    instance_id: str
    name: str
    is_visible_on_map: bool
    position: tuple[float, float, float]
    value_span: tuple[int, int]  # span of raw quoted value content inside quotes


@dataclass(frozen=True, slots=True)
class _ParsedLegacyNode:
    node_type: int
    position: tuple[float, float, float]
    prefix_bytes: bytes  # 13 bytes: float32*3 + uint8 type
    name: str | None
    payload_bytes: bytes  # for non-location nodes, exact trailing bytes


@dataclass(frozen=True, slots=True)
class MapLocationDocument:
    map_root: Path
    hierarchy_path: Path | None
    nodes_dat_path: Path | None
    level_dat_path: Path | None
    map_size: MapSizeInfo | None
    nodes: tuple[MapLocationNode, ...]
    nodes_dat_version: int | None = None
    nodes_dat_parsed: bool = False

    @property
    def main_count(self) -> int:
        return sum(1 for n in self.nodes if n.category is LocationCategory.MAIN_MAP)

    @property
    def other_count(self) -> int:
        return sum(1 for n in self.nodes if n.category is LocationCategory.OTHER)


@dataclass(frozen=True, slots=True)
class MapLocationSaveResult:
    updated_count: int
    hierarchy_written: bool
    nodes_dat_written: bool
    hierarchy_backup: Path | None = None
    nodes_backup: Path | None = None


@dataclass(frozen=True, slots=True)
class MapNodeFileInfo:
    source: Path
    relative_path: Path
    size_bytes: int
    kind: str  # "hierarchy" or "nodes_dat"
    location_count: int


def read_level_size(level_dat: Path) -> MapSizeInfo | None:
    """Read Unturned Level.dat binary header to obtain playable map size."""
    path = Path(level_dat)
    if not path.is_file():
        return None
    try:
        raw = path.read_bytes()
    except OSError:
        return None
    if len(raw) < 10:
        return None
    size_code = raw[9]
    entry = _LEVEL_SIZES.get(size_code)
    if entry is None:
        return None
    return MapSizeInfo(code=size_code, name=entry[0], size=entry[1])


def _unescape_hierarchy_string(raw: str) -> str:
    result: list[str] = []
    i = 0
    length = len(raw)
    while i < length:
        ch = raw[i]
        if ch == "\\" and i + 1 < length:
            nxt = raw[i + 1]
            if nxt in {'"', "\\"}:
                result.append(nxt)
                i += 2
                continue
        result.append(ch)
        i += 1
    return "".join(result)


def _escape_hierarchy_string(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _find_matching_brace(text: str, open_index: int) -> int:
    depth = 0
    in_quotes = False
    escaped = False
    for idx in range(open_index, len(text)):
        ch = text[idx]
        if in_quotes:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_quotes = False
            continue
        if ch == '"':
            in_quotes = True
        elif ch == "{":
            depth += 1
        elif ch == "}":
            depth -= 1
            if depth == 0:
                return idx
    return -1


_LOCATION_TYPE_RE = re.compile(
    r'"Type"\s+"SDG\.Unturned\.LocationDevkitNode(?:,[^"]*)?"'
)
_INSTANCE_ID_RE = re.compile(r'"Instance_ID"\s+"([^"]*)"')
_ITEM_OPEN_RE = re.compile(r'"Item"\s*\{')
_POSITION_BLOCK_RE = re.compile(
    r'"Position"\s*\{[^}]*"X"\s+"([^"]*)"[^}]*"Y"\s+"([^"]*)"[^}]*"Z"\s+"([^"]*)"',
    re.S,
)
_LOCATION_NAME_RE = re.compile(r'"LocationName"\s+"((?:\\.|[^"\\])*)"')
_VISIBLE_RE = re.compile(r'"IsVisibleOnMap"\s+"([^"]*)"')


def _parse_hierarchy_text(text: str) -> list[_ParsedHierarchyLocation]:
    parsed: list[_ParsedHierarchyLocation] = []
    for match in _LOCATION_TYPE_RE.finditer(text):
        # Find enclosing item block brace before "Type"
        open_brace = text.rfind("{", 0, match.start())
        if open_brace == -1:
            continue
        close_brace = _find_matching_brace(text, open_brace)
        if close_brace == -1:
            continue

        block = text[open_brace : close_brace + 1]
        id_match = _INSTANCE_ID_RE.search(block)
        instance_id = id_match.group(1) if id_match else str(len(parsed))

        item_match = _ITEM_OPEN_RE.search(block)
        if item_match is None:
            continue
        item_open = open_brace + item_match.end() - 1
        item_close = _find_matching_brace(text, item_open)
        if item_close == -1:
            continue

        item_body = text[item_open : item_close + 1]
        name_match = _LOCATION_NAME_RE.search(item_body)
        if name_match is None:
            continue

        raw_name = name_match.group(1)
        val_start = item_open + name_match.start(1)
        val_end = item_open + name_match.end(1)

        vis_match = _VISIBLE_RE.search(item_body)
        is_visible = True if vis_match is None else vis_match.group(1).strip().lower() != "false"

        pos_match = _POSITION_BLOCK_RE.search(item_body)
        if pos_match:
            try:
                pos = (float(pos_match.group(1)), float(pos_match.group(2)), float(pos_match.group(3)))
            except ValueError:
                pos = (0.0, 0.0, 0.0)
        else:
            pos = (0.0, 0.0, 0.0)

        parsed.append(
            _ParsedHierarchyLocation(
                instance_id=instance_id,
                name=_unescape_hierarchy_string(raw_name),
                is_visible_on_map=is_visible,
                position=pos,
                value_span=(val_start, val_end),
            )
        )
    return parsed


def _parse_nodes_dat_bytes(raw: bytes) -> tuple[int, list[_ParsedLegacyNode]] | None:
    """Parse Unturned legacy Environment/Nodes.dat cleanly; return None if format doesn't align."""
    if len(raw) < 2:
        return None
    version = raw[0]
    count = raw[1]
    pos = 2
    nodes: list[_ParsedLegacyNode] = []

    try:
        for _ in range(count):
            if pos + 13 > len(raw):
                return None
            prefix = raw[pos : pos + 13]
            x, y, z = struct.unpack_from("<fff", raw, pos)
            ntype = raw[pos + 12]
            pos += 13

            if ntype == 0:  # LOCATION
                if pos >= len(raw):
                    return None
                slen = raw[pos]
                pos += 1
                if pos + slen > len(raw):
                    return None
                name = raw[pos : pos + slen].decode("utf-8", errors="replace")
                pos += slen
                nodes.append(_ParsedLegacyNode(0, (x, y, z), prefix, name, b""))
            elif ntype == 1:  # SAFEZONE
                size = 4
                if version >= 2:
                    size += 1  # isHeight
                if version >= 5:
                    size += 2  # noWeapons, noBuildables
                if pos + size > len(raw):
                    return None
                payload = raw[pos : pos + size]
                pos += size
                nodes.append(_ParsedLegacyNode(1, (x, y, z), prefix, None, payload))
            elif ntype == 2:  # PURCHASE
                size = 4 + 2 + 4  # radius, id, cost
                if pos + size > len(raw):
                    return None
                payload = raw[pos : pos + size]
                pos += size
                nodes.append(_ParsedLegacyNode(2, (x, y, z), prefix, None, payload))
            elif ntype == 3:  # ARENA
                size = 4  # radius
                if pos + size > len(raw):
                    return None
                payload = raw[pos : pos + size]
                pos += size
                nodes.append(_ParsedLegacyNode(3, (x, y, z), prefix, None, payload))
            elif ntype == 4:  # DEADZONE
                size = 4 + (1 if version >= 8 else 0)
                if pos + size > len(raw):
                    return None
                payload = raw[pos : pos + size]
                pos += size
                nodes.append(_ParsedLegacyNode(4, (x, y, z), prefix, None, payload))
            elif ntype == 5:  # AIRDROP
                size = 2  # id
                if pos + size > len(raw):
                    return None
                payload = raw[pos : pos + size]
                pos += size
                nodes.append(_ParsedLegacyNode(5, (x, y, z), prefix, None, payload))
            elif ntype == 6:  # EFFECT
                size = 0
                if version >= 6:
                    size += 1  # shape
                size += 4  # radius
                if version >= 6:
                    size += 12  # bounds vector3
                size += 2  # effect id
                if version >= 4:
                    size += 1  # noWater
                if version >= 7:
                    size += 1  # noLighting
                if pos + size > len(raw):
                    return None
                payload = raw[pos : pos + size]
                pos += size
                nodes.append(_ParsedLegacyNode(6, (x, y, z), prefix, None, payload))
            else:
                return None
    except (IndexError, struct.error):
        return None

    if pos != len(raw):
        return None
    return version, nodes


def _classify_location(
    *,
    name: str,
    is_visible_on_map: bool,
    position: tuple[float, float, float],
    map_size: MapSizeInfo | None,
    source_kind: str,
) -> tuple[LocationCategory, str]:
    reasons: list[str] = []
    is_other = False

    if not is_visible_on_map:
        is_other = True
        reasons.append("地图隐藏 (IsVisibleOnMap=false)")

    if map_size is not None:
        half = map_size.half_extent
        if abs(position[0]) > half or abs(position[2]) > half:
            is_other = True
            reasons.append(f"超出主地图边界 (±{int(half)})")

    if source_kind == "nodes_only":
        is_other = True
        reasons.append("仅旧版 Environment/Nodes.dat 存在")

    if is_other:
        return LocationCategory.OTHER, "；".join(reasons)

    note = "主地图范围内且可见"
    if "_" in name and " " not in name:
        note += "（含下划线，建议核对是否为内部节点）"
    return LocationCategory.MAIN_MAP, note


def _distance_sq(a: tuple[float, float, float], b: tuple[float, float, float]) -> float:
    return (a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2 + (a[2] - b[2]) ** 2


def load_map_locations(map_root: Path) -> MapLocationDocument:
    """Load and classify all GPS/Chart location nodes from a map directory."""
    root = Path(map_root)
    if not root.is_dir():
        raise ValueError(f"地图文件夹不存在：{root}")

    hierarchy_path = root / "Level.hierarchy"
    nodes_dat_path = root / "Environment" / "Nodes.dat"
    level_dat_path = root / "Level.dat"

    has_hierarchy = hierarchy_path.is_file()
    has_nodes_dat = nodes_dat_path.is_file()
    if not has_hierarchy and not has_nodes_dat:
        raise ValueError(f"未在 {root} 找到 Level.hierarchy 或 Environment/Nodes.dat，请选择地图根目录。")

    map_size = read_level_size(level_dat_path) if level_dat_path.is_file() else None

    h_locs: list[_ParsedHierarchyLocation] = []
    if has_hierarchy:
        h_text = hierarchy_path.read_text(encoding="utf-8", errors="replace")
        h_locs = _parse_hierarchy_text(h_text)

    legacy_parsed: tuple[int, list[_ParsedLegacyNode]] | None = None
    if has_nodes_dat:
        try:
            legacy_parsed = _parse_nodes_dat_bytes(nodes_dat_path.read_bytes())
        except OSError:
            legacy_parsed = None

    legacy_loc_indices: list[tuple[int, _ParsedLegacyNode]] = []
    if legacy_parsed is not None:
        for idx, lnode in enumerate(legacy_parsed[1]):
            if lnode.node_type == 0:
                legacy_loc_indices.append((idx, lnode))

    matched_legacy: set[int] = set()
    nodes: list[MapLocationNode] = []

    for hloc in h_locs:
        best_legacy_idx: int | None = None
        best_score = float("inf")
        for l_idx, lnode in legacy_loc_indices:
            if l_idx in matched_legacy:
                continue
            dist2 = _distance_sq(hloc.position, lnode.position)
            if dist2 <= 1.0:
                score = dist2 + (0.0 if (lnode.name or "") == hloc.name else 0.25)
                if score < best_score:
                    best_score = score
                    best_legacy_idx = l_idx

        source_kind = "both" if best_legacy_idx is not None else "hierarchy"
        if best_legacy_idx is not None:
            matched_legacy.add(best_legacy_idx)

        category, reason = _classify_location(
            name=hloc.name,
            is_visible_on_map=hloc.is_visible_on_map,
            position=hloc.position,
            map_size=map_size,
            source_kind=source_kind,
        )
        nodes.append(
            MapLocationNode(
                node_id=f"hierarchy:{hloc.instance_id}",
                instance_id=hloc.instance_id,
                source_kind=source_kind,
                name=hloc.name,
                is_visible_on_map=hloc.is_visible_on_map,
                position=hloc.position,
                category=category,
                category_reason=reason,
                legacy_index=best_legacy_idx,
            )
        )

    # Append any legacy-only Nodes.dat location nodes not present in Level.hierarchy
    for l_idx, lnode in legacy_loc_indices:
        if l_idx in matched_legacy:
            continue
        source_kind = "nodes_only" if has_hierarchy else "nodes_only"
        # If there is NO Level.hierarchy at all, this is a pure legacy map: classify by bounds!
        if not has_hierarchy:
            category, reason = _classify_location(
                name=lnode.name or "",
                is_visible_on_map=True,
                position=lnode.position,
                map_size=map_size,
                source_kind="legacy_primary",
            )
            reason = f"{reason}（旧版 Nodes.dat）"
        else:
            category, reason = _classify_location(
                name=lnode.name or "",
                is_visible_on_map=True,
                position=lnode.position,
                map_size=map_size,
                source_kind="nodes_only",
            )
        nodes.append(
            MapLocationNode(
                node_id=f"nodes:{l_idx}",
                instance_id=None,
                source_kind=source_kind,
                name=lnode.name or "",
                is_visible_on_map=True,
                position=lnode.position,
                category=category,
                category_reason=reason,
                legacy_index=l_idx,
            )
        )

    # Sort: MAIN_MAP first, then OTHER (preserving original order inside each group)
    nodes.sort(key=lambda item: 0 if item.category is LocationCategory.MAIN_MAP else 1)

    return MapLocationDocument(
        map_root=root,
        hierarchy_path=hierarchy_path if has_hierarchy else None,
        nodes_dat_path=nodes_dat_path if has_nodes_dat else None,
        level_dat_path=level_dat_path if level_dat_path.is_file() else None,
        map_size=map_size,
        nodes=tuple(nodes),
        nodes_dat_version=legacy_parsed[0] if legacy_parsed is not None else None,
        nodes_dat_parsed=legacy_parsed is not None,
    )


def _atomic_write_bytes(target: Path, data: bytes) -> Path:
    backup = backup_file(target)
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=target.parent, suffix=".tmp", delete=False) as tmp:
            temporary = tmp.name
            tmp.write(data)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(temporary, target)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    return backup


def save_map_locations(
    doc: MapLocationDocument,
    updated_names: dict[str, str],
    *,
    sync_nodes_dat: bool = True,
) -> MapLocationSaveResult:
    """Safely update LocationName in Level.hierarchy (and optionally Environment/Nodes.dat) with .bak backups."""
    node_by_id = {node.node_id: node for node in doc.nodes}
    changes: dict[str, str] = {}
    for node_id, new_name in updated_names.items():
        node = node_by_id.get(node_id)
        if node is None:
            continue
        if not isinstance(new_name, str) or "\n" in new_name or "\r" in new_name:
            raise ValueError(f"地名必须是单行文本：{node.name}")
        if new_name != node.name:
            changes[node_id] = new_name

    if not changes:
        return MapLocationSaveResult(0, False, False)

    hierarchy_written = False
    nodes_dat_written = False
    hierarchy_backup: Path | None = None
    nodes_backup: Path | None = None

    # 1. Update Level.hierarchy using exact value spans
    hierarchy_changes = {
        node_by_id[nid].instance_id: new_name
        for nid, new_name in changes.items()
        if node_by_id[nid].instance_id is not None
    }
    if hierarchy_changes and doc.hierarchy_path is not None and doc.hierarchy_path.is_file():
        raw_bytes = doc.hierarchy_path.read_bytes()
        has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
        text = raw_bytes[3:].decode("utf-8") if has_bom else raw_bytes.decode("utf-8")
        h_locs = _parse_hierarchy_text(text)

        replacements: list[tuple[int, int, str]] = []
        for hloc in h_locs:
            if hloc.instance_id in hierarchy_changes:
                escaped = _escape_hierarchy_string(hierarchy_changes[hloc.instance_id])
                replacements.append((hloc.value_span[0], hloc.value_span[1], escaped))

        if replacements:
            replacements.sort(key=lambda r: r[0], reverse=True)
            pieces = text
            for start, end, repl in replacements:
                pieces = pieces[:start] + repl + pieces[end:]
            out_bytes = (b"\xef\xbb\xbf" if has_bom else b"") + pieces.encode("utf-8")
            hierarchy_backup = _atomic_write_bytes(doc.hierarchy_path, out_bytes)
            hierarchy_written = True

    # 2. Optionally update Environment/Nodes.dat
    legacy_changes: dict[int, str] = {}
    for nid, new_name in changes.items():
        node = node_by_id[nid]
        if node.legacy_index is not None and (sync_nodes_dat or node.instance_id is None):
            encoded = new_name.encode("utf-8")
            if len(encoded) > 255:
                raise ValueError(f"地名 UTF-8 字节长度超过旧版 Nodes.dat 上限（255 字节）：{new_name}")
            legacy_changes[node.legacy_index] = new_name

    if legacy_changes and doc.nodes_dat_path is not None and doc.nodes_dat_path.is_file() and doc.nodes_dat_parsed:
        parsed = _parse_nodes_dat_bytes(doc.nodes_dat_path.read_bytes())
        if parsed is not None:
            version, lnodes = parsed
            out = bytearray([version, len(lnodes)])
            for idx, lnode in enumerate(lnodes):
                out.extend(lnode.prefix_bytes)
                if lnode.node_type == 0:
                    name_text = legacy_changes.get(idx, lnode.name or "")
                    encoded = name_text.encode("utf-8")
                    out.append(len(encoded))
                    out.extend(encoded)
                else:
                    out.extend(lnode.payload_bytes)
            nodes_backup = _atomic_write_bytes(doc.nodes_dat_path, bytes(out))
            nodes_dat_written = True

    return MapLocationSaveResult(
        updated_count=len(changes),
        hierarchy_written=hierarchy_written,
        nodes_dat_written=nodes_dat_written,
        hierarchy_backup=hierarchy_backup,
        nodes_backup=nodes_backup,
    )


def find_map_node_files(root: Path) -> list[MapNodeFileInfo]:
    """Find map location node files (Level.hierarchy / Environment/Nodes.dat) under root."""
    base = Path(root)
    if not base.is_dir():
        return []
    base_resolved = base.resolve()
    found: list[MapNodeFileInfo] = []

    for path in sorted(base.rglob("*"), key=lambda p: str(p).lower()):
        if not path.is_file():
            continue
        name_lower = path.name.lower()
        if name_lower == "level.hierarchy":
            try:
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            locs = _parse_hierarchy_text(text)
            if locs:
                resolved = path.resolve()
                found.append(
                    MapNodeFileInfo(
                        source=resolved,
                        relative_path=resolved.relative_to(base_resolved),
                        size_bytes=resolved.stat().st_size,
                        kind="hierarchy",
                        location_count=len(locs),
                    )
                )
        elif name_lower == "nodes.dat" and path.parent.name.lower() == "environment":
            try:
                parsed = _parse_nodes_dat_bytes(path.read_bytes())
            except OSError:
                continue
            if parsed is not None:
                loc_count = sum(1 for n in parsed[1] if n.node_type == 0)
                if loc_count > 0:
                    resolved = path.resolve()
                    found.append(
                        MapNodeFileInfo(
                            source=resolved,
                            relative_path=resolved.relative_to(base_resolved),
                            size_bytes=resolved.stat().st_size,
                            kind="nodes_dat",
                            location_count=loc_count,
                        )
                    )
    return found


_LOC_EXCEL_HEADERS = ["节点ID", "区域分类", "地图可见", "坐标", "当前地名", "目标地名", "备注"]


def export_map_locations_to_xlsx(
    doc: MapLocationDocument,
    output_path: Path,
    *,
    current_edits: dict[str, str] | None = None,
    only_main_map: bool = False,
) -> tuple[int, Path]:
    """Export map location nodes to a round-trip editable .xlsx workbook."""
    edits = current_edits or {}
    rows: list[list[str]] = []
    for node in doc.nodes:
        if only_main_map and node.category is not LocationCategory.MAIN_MAP:
            continue
        rows.append(
            [
                node.node_id,
                str(node.category),
                "显示" if node.is_visible_on_map else "隐藏",
                node.position_xz_text,
                node.name,
                edits.get(node.node_id, node.name),
                node.category_reason,
            ]
        )
    out = Path(output_path)
    if out.suffix.lower() != ".xlsx":
        out = out.with_suffix(".xlsx")
    write_xlsx(out, _LOC_EXCEL_HEADERS, rows, sheet_name="地图地名")
    return len(rows), out


def read_map_locations_from_xlsx(xlsx_path: Path) -> dict[str, str]:
    """Read node_id -> target_name mapping from an exported map locations .xlsx."""
    headers, rows = read_xlsx(xlsx_path)
    header_map = {h.strip(): idx for idx, h in enumerate(headers) if h.strip()}
    id_col = header_map.get("节点ID")
    target_col = header_map.get("目标地名")
    if id_col is None or target_col is None:
        raise ValueError("Excel 缺少必要列：必须包含“节点ID”和“目标地名”。")
    result: dict[str, str] = {}
    for row in rows:
        node_id = row[id_col].strip() if id_col < len(row) else ""
        target = row[target_col].strip() if target_col < len(row) else ""
        if node_id and target:
            result[node_id] = target
    return result
