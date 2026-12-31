"""Read-only parser for Unturned GPS/Chart map location nodes + native Schinese.dat saver.

Unturned natively localizes GPS / Paper Chart location labels via
``SDG.Unturned.PlayerDashboardInformationUI.createLocationNameLabels``:
each ``LocationDevkitNode.locationName`` has spaces replaced with underscores
(``locationName.Replace(' ', '_')``) and is looked up case-insensitively in
``Level.info.getLocalization()`` (``<MapRoot>/Schinese.dat``).

Writing translations exclusively to ``<MapRoot>/Schinese.dat`` leaves
``Level.hierarchy`` and ``Environment/Nodes.dat`` completely untouched, so
teleporters / quests / commands never break and multiplayer file-hash
verification stays 100% intact.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import math
from pathlib import Path
import re
import struct

from . import atomic_write_json, atomic_write_text
from .dat import extract_dat_line_key, read_dat
from .excel import read_xlsx, write_xlsx
from .export import format_dat_entry
from .json_io import loads_tolerant_json


class LocationCategory(StrEnum):
    MAIN_MAP = "主地图区域"
    OTHER = "其他地名"


@dataclass(frozen=True, slots=True)
class MapSizeInfo:
    code: int
    name: str
    size: int
    border: int = 64

    @property
    def half_extent(self) -> float:
        return self.size / 2.0

    @property
    def playable_span(self) -> float:
        return float(max(1, self.size - self.border * 2))

    @property
    def label(self) -> str:
        return f"{self.name} ({self.size}×{self.size})"


# Verified against SDG.Unturned.Level static constructor in Assembly-CSharp.dll
_LEVEL_SIZES: dict[int, tuple[str, int, int]] = {
    0: ("Tiny", 512, 16),
    1: ("Small", 1024, 64),
    2: ("Medium", 2048, 64),
    3: ("Large", 4096, 64),
    4: ("Insane", 8192, 128),
}


def border_for_map_size(size: int) -> int:
    """Return Unturned's exact Level.border for a given playable map size."""
    if size <= 512:
        return 16
    if size >= 8192:
        return 128
    return 64


def _quat_rotate(
    q: tuple[float, float, float, float],
    v: tuple[float, float, float],
) -> tuple[float, float, float]:
    """Rotate 3D vector ``v`` by Unity quaternion ``q = (x, y, z, w)``."""
    qx, qy, qz, qw = q
    norm = math.sqrt(qx * qx + qy * qy + qz * qz + qw * qw)
    if norm <= 1e-12:
        return v
    qx /= norm
    qy /= norm
    qz /= norm
    qw /= norm
    vx, vy, vz = v
    tx = 2.0 * (qy * vz - qz * vy)
    ty = 2.0 * (qz * vx - qx * vz)
    tz = 2.0 * (qx * vy - qy * vx)
    return (
        vx + qw * tx + (qy * tz - qz * ty),
        vy + qw * ty + (qz * tx - qx * tz),
        vz + qw * tz + (qx * ty - qy * tx),
    )


@dataclass(frozen=True, slots=True)
class CartographyVolume:
    """Unturned ``SDG.Unturned.CartographyVolume`` transform defining GPS/Chart projection bounds."""

    position: tuple[float, float, float]
    rotation: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 1.0)
    scale: tuple[float, float, float] = (1.0, 1.0, 1.0)
    instance_id: str | None = None

    @property
    def size_label(self) -> str:
        return f"{int(round(abs(self.scale[0])))}×{int(round(abs(self.scale[2])))}"

    def world_to_uv(self, x: float, y: float, z: float) -> tuple[float, float]:
        """Mirror ``PlayerDashboardInformationUI.ProjectWorldPositionToMap`` using InverseTransformPoint."""
        dx = x - self.position[0]
        dy = y - self.position[1]
        dz = z - self.position[2]
        qx, qy, qz, qw = self.rotation
        rx, _ry, rz = _quat_rotate((-qx, -qy, -qz, qw), (dx, dy, dz))
        sx = self.scale[0] if abs(self.scale[0]) > 1e-6 else 1.0
        sz = self.scale[2] if abs(self.scale[2]) > 1e-6 else 1.0
        local_x = rx / sx
        local_z = rz / sz
        return (local_x + 0.5, 0.5 - local_z)

    def uv_to_world_xz(self, u: float, v: float) -> tuple[float, float]:
        """Mirror ``PlayerDashboardInformationUI.DeprojectMapToWorld`` using TransformPoint."""
        lx = (u - 0.5) * self.scale[0]
        lz = (0.5 - v) * self.scale[2]
        wx, _wy, wz = _quat_rotate(self.rotation, (lx, 0.0, lz))
        return (self.position[0] + wx, self.position[2] + wz)

    def contains_world(self, x: float, y: float, z: float) -> bool:
        u, v = self.world_to_uv(x, y, z)
        return 0.0 <= u <= 1.0 and 0.0 <= v <= 1.0


def location_dat_key(location_name: str) -> str:
    """Convert LocationDevkitNode.locationName into the exact Unturned Schinese.dat key."""
    return location_name.replace(" ", "_")


def _format_location_entry(key: str, value: str) -> str:
    formatted_key = key
    if formatted_key.startswith("//"):
        formatted_key = '"' + formatted_key.replace("\\", "\\\\").replace('"', '\\"') + '"'
        formatted_val = value
        if formatted_val.startswith('"') or formatted_val != formatted_val.strip():
            formatted_val = '"' + formatted_val.replace("\\", "\\\\").replace('"', '\\"') + '"'
        return f"{formatted_key} {formatted_val}" if formatted_val else formatted_key
    return format_dat_entry(formatted_key, value)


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
    translated_name: str = ""

    @property
    def dat_key(self) -> str:
        return location_dat_key(self.name)

    @property
    def effective_name(self) -> str:
        return self.translated_name or self.name

    @property
    def is_translated(self) -> bool:
        return bool(self.translated_name.strip())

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
    value_span: tuple[int, int]


@dataclass(frozen=True, slots=True)
class _ParsedLegacyNode:
    node_type: int
    position: tuple[float, float, float]
    prefix_bytes: bytes  # 13 bytes: float32*3 + uint8 type
    name: str | None
    payload_bytes: bytes


@dataclass(frozen=True, slots=True)
class MapLocationDocument:
    map_root: Path
    hierarchy_path: Path | None
    nodes_dat_path: Path | None
    level_dat_path: Path | None
    map_size: MapSizeInfo | None
    nodes: tuple[MapLocationNode, ...]
    schinese_path: Path
    schinese_exists: bool
    english_path: Path | None = None
    nodes_dat_version: int | None = None
    nodes_dat_parsed: bool = False
    cartography_volume: CartographyVolume | None = None

    def project_world_to_uv(self, x: float, z: float, y: float = 0.0) -> tuple[float, float]:
        """Project Unity world coordinates into normalized [0, 1] GPS/Chart UV matching Unturned."""
        if self.cartography_volume is not None:
            return self.cartography_volume.world_to_uv(x, y, z)
        if self.map_size is not None:
            span = self.map_size.playable_span
        else:
            span = float(4096 - border_for_map_size(4096) * 2)
        return (x / span + 0.5, 0.5 - z / span)

    def deproject_uv_to_world_xz(self, u: float, v: float) -> tuple[float, float]:
        """Convert normalized [0, 1] GPS/Chart UV back to world XZ coordinates matching Unturned."""
        if self.cartography_volume is not None:
            return self.cartography_volume.uv_to_world_xz(u, v)
        if self.map_size is not None:
            span = self.map_size.playable_span
        else:
            span = float(4096 - border_for_map_size(4096) * 2)
        return ((u - 0.5) * span, (0.5 - v) * span)

    @property
    def main_count(self) -> int:
        return sum(1 for n in self.nodes if n.category is LocationCategory.MAIN_MAP)

    @property
    def other_count(self) -> int:
        return sum(1 for n in self.nodes if n.category is LocationCategory.OTHER)

    @property
    def translated_count(self) -> int:
        return sum(1 for n in self.nodes if n.is_translated)

    @property
    def main_translated_count(self) -> int:
        return sum(1 for n in self.nodes if n.category is LocationCategory.MAIN_MAP and n.is_translated)

    @property
    def other_translated_count(self) -> int:
        return sum(1 for n in self.nodes if n.category is LocationCategory.OTHER and n.is_translated)


@dataclass(frozen=True, slots=True)
class MapLocationSaveResult:
    updated_count: int
    removed_count: int
    schinese_path: Path
    created: bool = False
    backup_path: Path | None = None

    @property
    def total_changes(self) -> int:
        return self.updated_count + self.removed_count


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
    return MapSizeInfo(code=size_code, name=entry[0], size=entry[1], border=entry[2])


def _find_case_insensitive_file(folder: Path, filename_lower: str) -> Path | None:
    default_name = "Schinese.dat" if filename_lower == "schinese.dat" else "English.dat"
    preferred = folder / default_name
    if preferred.is_file():
        return preferred
    try:
        for child in folder.iterdir():
            if child.is_file() and child.name.lower() == filename_lower:
                return child
    except OSError:
        return None
    return None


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
_CARTOGRAPHY_TYPE_RE = re.compile(
    r'"Type"\s+"SDG\.Unturned\.CartographyVolume(?:,[^"]*)?"'
)
_INSTANCE_ID_RE = re.compile(r'"Instance_ID"\s+"([^"]*)"')
_ITEM_OPEN_RE = re.compile(r'"Item"\s*\{')
_POSITION_BLOCK_RE = re.compile(
    r'"Position"\s*\{[^}]*"X"\s+"([^"]*)"[^}]*"Y"\s+"([^"]*)"[^}]*"Z"\s+"([^"]*)"',
    re.S,
)
_ROTATION_BLOCK_RE = re.compile(
    r'"Rotation"\s*\{[^}]*"X"\s+"([^"]*)"[^}]*"Y"\s+"([^"]*)"[^}]*"Z"\s+"([^"]*)"[^}]*"W"\s+"([^"]*)"',
    re.S,
)
_SCALE_BLOCK_RE = re.compile(
    r'"Scale"\s*\{[^}]*"X"\s+"([^"]*)"[^}]*"Y"\s+"([^"]*)"[^}]*"Z"\s+"([^"]*)"',
    re.S,
)
_LOCATION_NAME_RE = re.compile(r'"LocationName"\s+"((?:\\.|[^"\\])*)"')
_VISIBLE_RE = re.compile(r'"IsVisibleOnMap"\s+"([^"]*)"')


def _parse_hierarchy_cartography_volume(text: str) -> CartographyVolume | None:
    """Return the main (first) SDG.Unturned.CartographyVolume in Level.hierarchy, if present."""
    for match in _CARTOGRAPHY_TYPE_RE.finditer(text):
        open_brace = text.rfind("{", 0, match.start())
        if open_brace == -1:
            continue
        close_brace = _find_matching_brace(text, open_brace)
        if close_brace == -1:
            continue
        block = text[open_brace : close_brace + 1]
        id_match = _INSTANCE_ID_RE.search(block)
        instance_id = id_match.group(1) if id_match else None

        item_match = _ITEM_OPEN_RE.search(block)
        if item_match is None:
            continue
        item_open = open_brace + item_match.end() - 1
        item_close = _find_matching_brace(text, item_open)
        if item_close == -1:
            continue
        item_body = text[item_open : item_close + 1]

        pos = (0.0, 0.0, 0.0)
        pos_match = _POSITION_BLOCK_RE.search(item_body)
        if pos_match:
            try:
                pos = (float(pos_match.group(1)), float(pos_match.group(2)), float(pos_match.group(3)))
            except ValueError:
                pass

        rot = (0.0, 0.0, 0.0, 1.0)
        rot_match = _ROTATION_BLOCK_RE.search(item_body)
        if rot_match:
            try:
                rot = (
                    float(rot_match.group(1)),
                    float(rot_match.group(2)),
                    float(rot_match.group(3)),
                    float(rot_match.group(4)),
                )
            except ValueError:
                pass

        scale = (1.0, 1.0, 1.0)
        scale_match = _SCALE_BLOCK_RE.search(item_body)
        if scale_match:
            try:
                scale = (float(scale_match.group(1)), float(scale_match.group(2)), float(scale_match.group(3)))
            except ValueError:
                pass

        if abs(scale[0]) > 1e-6 and abs(scale[2]) > 1e-6:
            return CartographyVolume(position=pos, rotation=rot, scale=scale, instance_id=instance_id)
    return None


def _parse_hierarchy_text(text: str) -> list[_ParsedHierarchyLocation]:
    parsed: list[_ParsedHierarchyLocation] = []
    for match in _LOCATION_TYPE_RE.finditer(text):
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
                    size += 1
                if version >= 5:
                    size += 2
                if pos + size > len(raw):
                    return None
                payload = raw[pos : pos + size]
                pos += size
                nodes.append(_ParsedLegacyNode(1, (x, y, z), prefix, None, payload))
            elif ntype == 2:  # PURCHASE
                size = 4 + 2 + 4
                if pos + size > len(raw):
                    return None
                payload = raw[pos : pos + size]
                pos += size
                nodes.append(_ParsedLegacyNode(2, (x, y, z), prefix, None, payload))
            elif ntype == 3:  # ARENA
                size = 4
                if pos + size > len(raw):
                    return None
                payload = raw[pos : pos + size]
                pos += size
                nodes.append(_ParsedLegacyNode(3, (x, y, z), prefix, None, payload))
            elif ntype == 4:  # DEADZONE (DeadzoneType byte added in Nodes.dat v7)
                size = 4 + (1 if version >= 7 else 0)
                if pos + size > len(raw):
                    return None
                payload = raw[pos : pos + size]
                pos += size
                nodes.append(_ParsedLegacyNode(4, (x, y, z), prefix, None, payload))
            elif ntype == 5:  # AIRDROP
                size = 2
                if pos + size > len(raw):
                    return None
                payload = raw[pos : pos + size]
                pos += size
                nodes.append(_ParsedLegacyNode(5, (x, y, z), prefix, None, payload))
            elif ntype == 6:  # EFFECT
                size = 0
                if version >= 6:
                    size += 1
                size += 4
                if version >= 6:
                    size += 12
                size += 2
                if version >= 4:
                    size += 1
                if version >= 7:
                    size += 1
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
    cartography_volume: CartographyVolume | None,
    source_kind: str,
) -> tuple[LocationCategory, str]:
    reasons: list[str] = []
    is_other = False

    if not is_visible_on_map:
        is_other = True
        reasons.append("地图隐藏 (IsVisibleOnMap=false)")

    if cartography_volume is not None:
        if not cartography_volume.contains_world(position[0], position[1], position[2]):
            is_other = True
            reasons.append(f"超出地图测绘区域 ({cartography_volume.size_label})")
    elif map_size is not None:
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
    """Read-only load of map location nodes + existing translations from <map_root>/Schinese.dat."""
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

    existing_schinese = _find_case_insensitive_file(root, "schinese.dat")
    schinese_path = existing_schinese if existing_schinese is not None else (root / "Schinese.dat")
    schinese_exists = existing_schinese is not None
    english_path = _find_case_insensitive_file(root, "english.dat")

    zh_by_key: dict[str, str] = {}
    if schinese_exists:
        try:
            zh_doc = read_dat(schinese_path)
            zh_by_key = {entry.key.casefold(): entry.value for entry in zh_doc.entries}
        except (OSError, ValueError):
            zh_by_key = {}

    h_locs: list[_ParsedHierarchyLocation] = []
    cartography_volume: CartographyVolume | None = None
    if has_hierarchy:
        h_text = hierarchy_path.read_text(encoding="utf-8", errors="replace")
        h_locs = _parse_hierarchy_text(h_text)
        cartography_volume = _parse_hierarchy_cartography_volume(h_text)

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
            cartography_volume=cartography_volume,
            source_kind=source_kind,
        )
        translated = zh_by_key.get(location_dat_key(hloc.name).casefold(), "")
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
                translated_name=translated,
            )
        )

    for l_idx, lnode in legacy_loc_indices:
        if l_idx in matched_legacy:
            continue
        loc_name = lnode.name or ""
        if not h_locs:
            category, reason = _classify_location(
                name=loc_name,
                is_visible_on_map=True,
                position=lnode.position,
                map_size=map_size,
                cartography_volume=cartography_volume,
                source_kind="legacy_primary",
            )
            reason = f"{reason}（旧版 Nodes.dat）"
        else:
            category, reason = _classify_location(
                name=loc_name,
                is_visible_on_map=True,
                position=lnode.position,
                map_size=map_size,
                cartography_volume=cartography_volume,
                source_kind="nodes_only",
            )
        translated = zh_by_key.get(location_dat_key(loc_name).casefold(), "")
        nodes.append(
            MapLocationNode(
                node_id=f"nodes:{l_idx}",
                instance_id=None,
                source_kind="nodes_only",
                name=loc_name,
                is_visible_on_map=True,
                position=lnode.position,
                category=category,
                category_reason=reason,
                legacy_index=l_idx,
                translated_name=translated,
            )
        )

    nodes.sort(key=lambda item: 0 if item.category is LocationCategory.MAIN_MAP else 1)

    return MapLocationDocument(
        map_root=root,
        hierarchy_path=hierarchy_path if has_hierarchy else None,
        nodes_dat_path=nodes_dat_path if has_nodes_dat else None,
        level_dat_path=level_dat_path if level_dat_path.is_file() else None,
        map_size=map_size,
        nodes=tuple(nodes),
        schinese_path=schinese_path,
        schinese_exists=schinese_exists,
        english_path=english_path,
        nodes_dat_version=legacy_parsed[0] if legacy_parsed is not None else None,
        nodes_dat_parsed=legacy_parsed is not None,
        cartography_volume=cartography_volume,
    )


def save_map_locations(
    doc: MapLocationDocument,
    updated_translations: dict[str, str],
) -> MapLocationSaveResult:
    """Save map location translations exclusively into <map_root>/Schinese.dat.

    - Never touches ``Level.hierarchy`` or ``Environment/Nodes.dat``.
    - Preserves all existing non-location keys (``Name``, ``Description``, ``Tip_*``, comments, etc.).
    - Creates a ``.bak`` backup before overwriting an existing ``Schinese.dat`` and replaces atomically.
    - Clearing a translation removes that location key from ``Schinese.dat`` (falling back to English).
    """
    node_by_id = {node.node_id: node for node in doc.nodes}
    node_by_key = {node.dat_key.casefold(): node for node in doc.nodes}

    # Resolve edits into folded_dat_key -> (canonical_dat_key, new_value)
    desired_by_key: dict[str, tuple[str, str]] = {}
    for identifier, new_value in updated_translations.items():
        node = node_by_id.get(identifier) or node_by_key.get(identifier.casefold())
        if node is None:
            continue
        if not isinstance(new_value, str) or "\n" in new_value or "\r" in new_value:
            raise ValueError(f"地名译文必须是单行文本：{node.name}")
        cleaned = new_value.strip()
        if cleaned == node.translated_name.strip():
            continue
        desired_by_key[node.dat_key.casefold()] = (node.dat_key, cleaned)

    if not desired_by_key:
        return MapLocationSaveResult(
            updated_count=0,
            removed_count=0,
            schinese_path=doc.schinese_path,
            created=False,
        )

    # Protect any keys that belong to English.dat (e.g. Description/Tip_*) from accidental deletion
    english_keys: set[str] = set()
    english_bom = False
    english_newline: str | None = None
    if doc.english_path is not None and doc.english_path.is_file():
        try:
            en_doc = read_dat(doc.english_path)
            english_keys = set(en_doc.by_key())
            english_bom = en_doc.has_bom
            english_newline = en_doc.newline
        except (OSError, ValueError):
            english_keys = set()

    target = doc.schinese_path
    existed = target.is_file()
    existing_lines: list[str] = []
    has_bom = english_bom
    newline = english_newline or "\n"

    if existed:
        raw_bytes = target.read_bytes()
        has_bom = raw_bytes.startswith(b"\xef\xbb\xbf")
        try:
            content = raw_bytes.decode("utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError(f"现有 Schinese.dat 不是有效的 UTF-8 文件：{target}") from exc
        newline = "\r\n" if "\r\n" in content else "\n" if "\n" in content else newline
        existing_lines = content.splitlines()

    new_lines: list[str] = []
    handled_keys: set[str] = set()
    updated_count = 0
    removed_count = 0

    for line in existing_lines:
        key = extract_dat_line_key(line)
        folded = key.casefold() if key is not None else None
        if folded is not None and folded in desired_by_key:
            canon_key, new_val = desired_by_key[folded]
            if folded in handled_keys:
                # Deduplicate any duplicate occurrences of the same location key
                continue
            handled_keys.add(folded)
            if new_val:
                new_lines.append(_format_location_entry(key or canon_key, new_val))
                updated_count += 1
            elif folded in english_keys:
                # Keep line untouched if key is owned by English.dat
                new_lines.append(line)
            else:
                removed_count += 1
        else:
            new_lines.append(line)

    # Append newly added location translations in document order
    append_lines: list[str] = []
    appended_keys: set[str] = set()
    for node in doc.nodes:
        folded = node.dat_key.casefold()
        if folded in desired_by_key and folded not in handled_keys and folded not in appended_keys:
            canon_key, new_val = desired_by_key[folded]
            if new_val:
                append_lines.append(_format_location_entry(canon_key, new_val))
                appended_keys.add(folded)
                updated_count += 1

    if append_lines:
        if new_lines and new_lines[-1].strip():
            new_lines.append("")
        new_lines.extend(append_lines)

    if updated_count == 0 and removed_count == 0:
        return MapLocationSaveResult(
            updated_count=0,
            removed_count=0,
            schinese_path=target,
            created=False,
        )

    # Trim trailing redundant blank lines while keeping single trailing newline
    while len(new_lines) > 1 and not new_lines[-1].strip() and not new_lines[-2].strip():
        new_lines.pop()

    out_text = (newline.join(new_lines) + newline) if new_lines else ""
    encoding = "utf-8-sig" if has_bom else "utf-8"

    backup_path = atomic_write_text(
        target,
        out_text,
        encoding=encoding,
        newline="",
        backup=existed,
        overwrite=True,
    )

    return MapLocationSaveResult(
        updated_count=updated_count,
        removed_count=removed_count,
        schinese_path=target,
        created=not existed,
        backup_path=backup_path,
    )


_LOC_EXCEL_HEADERS = [
    "地名键名 (Schinese.dat)",
    "区域分类",
    "地图可见",
    "坐标",
    "英文原名",
    "中文译名",
    "备注",
]


def export_map_locations_to_xlsx(
    doc: MapLocationDocument,
    output_path: Path,
    *,
    current_edits: dict[str, str] | None = None,
    only_main_map: bool = False,
) -> tuple[int, Path]:
    """Export map location nodes and their Schinese.dat translations to a round-trip editable .xlsx."""
    edits = current_edits or {}
    rows: list[list[str]] = []
    for node in doc.nodes:
        if only_main_map and node.category is not LocationCategory.MAIN_MAP:
            continue
        translated = edits.get(node.node_id, node.translated_name)
        rows.append(
            [
                node.dat_key,
                str(node.category),
                "显示" if node.is_visible_on_map else "隐藏",
                node.position_xz_text,
                node.name,
                translated,
                node.category_reason,
            ]
        )
    out = Path(output_path)
    if out.suffix.lower() != ".xlsx":
        out = out.with_suffix(".xlsx")
    write_xlsx(out, _LOC_EXCEL_HEADERS, rows, sheet_name="地图地名")
    return len(rows), out


def read_map_locations_from_xlsx(xlsx_path: Path) -> dict[str, str]:
    """Read key/id -> Chinese translation mapping from an exported map locations .xlsx.

    Supports both the new ``地名键名 (Schinese.dat)`` + ``中文译名`` format and the legacy
    ``节点ID`` + ``目标地名`` format.
    """
    headers, rows = read_xlsx(xlsx_path)
    header_map = {h.strip(): idx for idx, h in enumerate(headers) if h.strip()}

    key_col = (
        header_map.get("地名键名 (Schinese.dat)")
        if "地名键名 (Schinese.dat)" in header_map
        else header_map.get("节点ID")
    )
    if key_col is None and "英文原名" in header_map:
        key_col = header_map["英文原名"]

    val_col = (
        header_map.get("中文译名")
        if "中文译名" in header_map
        else header_map.get("目标地名")
    )

    if key_col is None or val_col is None:
        raise ValueError("Excel 缺少必要列：必须包含“地名键名 (Schinese.dat)”（或“节点ID”）和“中文译名”（或“目标地名”）。")

    using_english_col = key_col == header_map.get("英文原名")
    result: dict[str, str] = {}
    for row in rows:
        raw_key = row[key_col].strip() if key_col < len(row) else ""
        target = row[val_col].strip() if val_col < len(row) else ""
        if raw_key and target:
            key = location_dat_key(raw_key) if using_english_col else raw_key
            result[key] = target
    return result


MAP_LOCATION_JSON_FORMAT = "unturned-map-locations-zh-v1"

MAP_LOCATION_AI_INSTRUCTIONS: dict[str, object] = {
    "role": "你是《Unturned（未转变者）》游戏地图地名的专业简体中文本地化译者。",
    "task": (
        "请阅读下方 locations 数组中的每个地点，将英文原名 (en) 翻译为简洁地道的简体中文地名并填入对应的 zh 字段。"
        "这些地名会直接显示在游戏内 GPS 卫星地图与纸质地图上。"
    ),
    "strict_rules": [
        "1.【只填 zh 字段】严禁修改、删除或翻译 format、ai_instructions、map_name、locations 以及每个地点的 key、category、visible、coords、en、note 字段。",
        "2.【严禁增删条目】请保持 locations 数组条目完整，不要省略或截断任何条目。",
        "3.【简洁单行】zh 译名必须是单行纯文本，严禁包含换行符（\\n / \\r / <br>）；地名应尽量简短清晰（通常 2~8 个汉字），避免在地图上遮挡重叠。",
        "4.【主地图与隐藏节点】category 为「主地图区域」或 visible 为 true 的节点最优先翻译；若某节点明显是调试占位符（如 debug）或不需要显示在地图上的隐藏节点（visible 为 false），zh 可留空字符串 \"\"。",
        "5.【合法 JSON】必须输出严格合法的 UTF-8 JSON，不要夹杂注释或尾随逗号。",
    ],
    "output_requirement": "请直接返回完整的翻译后 JSON 内容，以便用户一键导回「未转变者汉化」工具的地图地名页。",
}


def export_map_locations_to_json(
    doc: MapLocationDocument,
    output_path: Path,
    *,
    current_edits: dict[str, str] | None = None,
    only_main_map: bool = False,
    include_rules: bool = True,
) -> tuple[int, Path]:
    """Export map location nodes as AI-friendly JSON with detailed translation instructions."""
    edits = current_edits or {}
    items: list[dict[str, object]] = []
    for node in doc.nodes:
        if only_main_map and node.category is not LocationCategory.MAIN_MAP:
            continue
        translated = edits.get(node.node_id, node.translated_name)
        items.append(
            {
                "key": node.dat_key,
                "en": node.name,
                "zh": translated,
                "category": str(node.category),
                "visible": bool(node.is_visible_on_map),
                "coords": node.position_xz_text,
                "note": node.category_reason,
            }
        )
    out = Path(output_path)
    if out.suffix.lower() != ".json":
        out = out.with_suffix(".json")

    payload: dict[str, object] = {"format": MAP_LOCATION_JSON_FORMAT, "map_name": doc.map_root.name}
    if include_rules:
        payload["ai_instructions"] = MAP_LOCATION_AI_INSTRUCTIONS
    payload["locations"] = items
    atomic_write_json(out, payload)
    return len(items), out


def read_map_locations_from_json(json_path: Path) -> dict[str, str]:
    """Read key -> Chinese translation mapping from an exported map locations .json."""
    path = Path(json_path)
    raw = path.read_text(encoding="utf-8-sig", errors="replace")
    data = loads_tolerant_json(raw, source_name=path.name)

    if isinstance(data, dict) and isinstance(data.get("locations"), list):
        rows = data["locations"]
    elif isinstance(data, list):
        rows = data
    else:
        raise ValueError(f"{path.name} 格式不符合地图地名 JSON 规范（缺少 locations 数组）。")

    result: dict[str, str] = {}
    for idx, item in enumerate(rows, start=1):
        if not isinstance(item, dict):
            continue
        raw_key = str(item.get("key") or item.get("地名键名 (Schinese.dat)") or item.get("en") or "").strip()
        zh = ""
        for field in ("zh", "chinese", "translation", "中文译名", "译名"):
            if field in item and item[field] is not None:
                if not isinstance(item[field], str):
                    raise ValueError(f"{path.name} 第 {idx} 条的 {field} 必须是字符串。")
                zh = item[field].replace("\r", " ").replace("\n", " ").strip()
                break
        if raw_key and zh:
            key = location_dat_key(raw_key) if " " in raw_key else raw_key
            result[key] = zh
    return result
