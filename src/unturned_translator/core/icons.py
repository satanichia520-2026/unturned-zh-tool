"""Flat GUID-based 2D item icon storage, fast indexing, and legacy fallback lookup."""

from __future__ import annotations

import hashlib
import os
import re
from pathlib import Path


_ID_LINE = re.compile(rb"(?m)^ID[ \t]+([0-9]+)(?:[ \t]|\r?$)")
_GUID_LINE = re.compile(rb"(?mi)^GUID[ \t]+([0-9a-fA-F\-]{32,38})(?:[ \t]|\r?$)")
_GUID_HEX_RE = re.compile(r"^[0-9a-f]{32}$")
_GUID_PNG_RE = re.compile(r"^([0-9a-f]{32})\.png$", re.IGNORECASE)
_ICON_NAME = re.compile(r"_([0-9]+)\.(?:png|jpg|jpeg)$", re.IGNORECASE)
_WORKSHOP_ID_RE = re.compile(r"^[0-9]{6,12}$")
_SAFE_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')

VANILLA_CATEGORY = "原版"


def sanitize_path_segment(name: str, fallback: str = "未分类") -> str:
    cleaned = _SAFE_NAME_RE.sub("_", (name or "").strip()).strip(". ")
    return cleaned or fallback


def normalize_guid(guid: str | None) -> str:
    """Normalize an Unturned GUID to 32 lowercase hex characters, or '' if invalid."""
    if not guid:
        return ""
    cleaned = guid.strip().strip("{}").replace("-", "").lower()
    return cleaned if _GUID_HEX_RE.match(cleaned) else ""


def item_id_for_localization(english_path: Path) -> int | None:
    """Find an item ID in a sibling asset DAT, leaving all files untouched."""
    english_path = Path(english_path)
    ids: set[int] = set()
    for candidate in english_path.parent.glob("*.dat"):
        if candidate.name.lower() in {"english.dat", "schinese.dat"}:
            continue
        try:
            raw = candidate.read_bytes()
        except OSError:
            continue
        for match in _ID_LINE.finditer(raw):
            ids.add(int(match.group(1)))
    return next(iter(ids)) if len(ids) == 1 else None


def item_guid_for_localization(english_path: Path) -> str:
    """Find a normalized 32-hex GUID in a sibling asset DAT, leaving all files untouched."""
    english_path = Path(english_path)
    folder = english_path.parent
    candidates = [folder / f"{folder.name}.dat", folder / "Asset.dat"]
    try:
        for child in folder.glob("*.dat"):
            if child.name.lower() not in {"english.dat", "schinese.dat"} and child not in candidates:
                candidates.append(child)
    except OSError:
        pass
    for candidate in candidates:
        if not candidate.is_file():
            continue
        try:
            raw = candidate.read_bytes()
        except OSError:
            continue
        match = _GUID_LINE.search(raw)
        if match is not None:
            norm = normalize_guid(match.group(1).decode("ascii", errors="ignore"))
            if norm:
                return norm
    return ""


def detect_icon_category(
    asset_path: Path,
    *,
    game_root: Path | None = None,
    workshop_root: Path | None = None,
    origin: str = "",
) -> str:
    """Classify an asset path into a Workshop ID label, '原版' for vanilla, or local mod/map name."""
    if origin == "vanilla":
        return VANILLA_CATEGORY

    try:
        resolved = Path(asset_path).resolve()
    except OSError:
        resolved = Path(asset_path)

    if workshop_root is not None:
        try:
            ws_res = Path(workshop_root).resolve()
            rel = resolved.relative_to(ws_res)
            if rel.parts and _WORKSHOP_ID_RE.match(rel.parts[0]):
                return rel.parts[0]
        except (OSError, ValueError):
            pass

    parts = resolved.parts
    lower_parts = [p.lower() for p in parts]
    for idx in range(len(lower_parts) - 3):
        if (
            lower_parts[idx] == "workshop"
            and lower_parts[idx + 1] == "content"
            and lower_parts[idx + 2] == "304930"
            and _WORKSHOP_ID_RE.match(parts[idx + 3])
        ):
            return parts[idx + 3]

    if game_root is not None:
        try:
            gp_res = Path(game_root).resolve()
            rel = resolved.relative_to(gp_res)
            if rel.parts:
                first = rel.parts[0].lower()
                if first == "bundles":
                    return VANILLA_CATEGORY
                if first == "maps" and len(rel.parts) >= 2:
                    return sanitize_path_segment(rel.parts[1])
        except (OSError, ValueError):
            pass

    cur = resolved if resolved.is_dir() else resolved.parent
    for _ in range(10):
        if _WORKSHOP_ID_RE.match(cur.name):
            return cur.name
        if cur.parent == cur:
            break
        cur = cur.parent

    for idx in range(len(lower_parts) - 1):
        if lower_parts[idx] == "unturned":
            nxt = lower_parts[idx + 1]
            if nxt == "bundles":
                return VANILLA_CATEGORY
            if nxt == "maps" and idx + 2 < len(parts):
                return sanitize_path_segment(parts[idx + 2])

    for idx in range(len(lower_parts) - 1, 0, -1):
        if lower_parts[idx] == "bundles":
            parent_name = parts[idx - 1]
            if parent_name.lower() == "unturned":
                return VANILLA_CATEGORY
            return sanitize_path_segment(parent_name)

    base = resolved.parent if resolved.is_file() else resolved
    return sanitize_path_segment(base.name)


def icon_save_path(
    icons_root: Path,
    *,
    asset_guid: str | None = None,
    asset_folder_name: str = "",
    asset_id: int | None = None,
    asset_path: Path | None = None,
    category: str = "",
) -> Path:
    """Build flat GUID-based output path: ``<icons_root>/<guid>.png``.

    For rare legacy assets lacking a GUID in their ``.dat`` file, falls back to a
    deterministic collision-free filename directly inside ``icons_root``.
    """
    norm_guid = normalize_guid(asset_guid)
    if norm_guid:
        return Path(icons_root) / f"{norm_guid}.png"

    safe_stem = sanitize_path_segment(asset_folder_name, fallback="Asset")
    id_part = f"_{asset_id}" if (asset_id is not None and asset_id > 0) else ""
    seed_parts = [category or "", safe_stem, str(asset_id or 0)]
    if asset_path is not None:
        seed_parts.append(str(asset_path).casefold())
    short_hash = hashlib.sha1("|".join(seed_parts).encode("utf-8")).hexdigest()[:8]
    return Path(icons_root) / f"noguid_{safe_stem}{id_part}_{short_hash}.png"


def index_icons_by_guid(folder: Path) -> dict[str, Path]:
    """Fast O(N) scan indexing flat ``<32-hex-guid>.png`` files in ``folder``."""
    folder = Path(folder)
    if not folder.is_dir():
        return {}
    by_guid: dict[str, Path] = {}
    try:
        for entry in os.scandir(folder):
            if not entry.is_file():
                continue
            m = _GUID_PNG_RE.match(entry.name)
            if m is not None:
                by_guid[m.group(1).lower()] = Path(entry.path)
    except OSError:
        return {}
    return by_guid


def _scan_flat_dir(directory: Path) -> dict[int, Path]:
    icons: dict[int, Path] = {}
    ambiguous: set[int] = set()
    try:
        entries = list(os.scandir(directory))
    except OSError:
        return {}
    for entry in entries:
        if not entry.is_file():
            continue
        match = _ICON_NAME.search(entry.name)
        if match is None:
            continue
        item_id = int(match.group(1))
        if item_id == 0:
            continue
        if item_id in icons:
            ambiguous.add(item_id)
        else:
            icons[item_id] = Path(entry.path)
    for item_id in ambiguous:
        icons.pop(item_id, None)
    return icons


def index_icons_categorized(folder: Path) -> tuple[dict[tuple[str, int], Path], dict[int, Path]]:
    """Legacy ID-based icon index (supports existing root and 1-level subdir ``<Name>_<ID>.png``)."""
    folder = Path(folder)
    if not folder.is_dir():
        return {}, {}

    by_cat: dict[tuple[str, int], Path] = {}
    flat = _scan_flat_dir(folder)

    cat_dirs: list[Path] = []
    try:
        for entry in os.scandir(folder):
            if entry.is_dir():
                cat_dirs.append(Path(entry.path))
    except OSError:
        cat_dirs = []

    cat_dirs.sort(key=lambda p: (0 if p.name == VANILLA_CATEGORY else 1, p.name.casefold()))
    sub_candidates: dict[int, list[Path]] = {}
    for subdir in cat_dirs:
        cat_name = subdir.name
        sub_map = _scan_flat_dir(subdir)
        for item_id, path in sub_map.items():
            by_cat[(cat_name, item_id)] = path
            sub_candidates.setdefault(item_id, []).append(path)

    for item_id, paths in sub_candidates.items():
        if item_id not in flat and len(paths) == 1:
            flat[item_id] = paths[0]

    return by_cat, flat


def index_icons(folder: Path, *, preferred_category: str | None = None) -> dict[int, Path]:
    """Index unique numeric filename suffixes (legacy compatibility helper)."""
    folder = Path(folder)
    if not folder.is_dir():
        raise ValueError(f"图片文件夹不存在：{folder}")

    by_cat, flat = index_icons_categorized(folder)
    if preferred_category:
        merged = dict(flat)
        for (cat, item_id), path in by_cat.items():
            if cat == preferred_category:
                merged[item_id] = path
        return merged
    return flat


def find_icon_for_asset(
    icons_root: Path,
    *,
    asset_guid: str | None = None,
    category: str = "",
    asset_folder_name: str = "",
    asset_id: int | None = None,
    asset_path: Path | None = None,
    by_guid: dict[str, Path] | None = None,
    by_cat: dict[tuple[str, int], Path] | None = None,
    flat: dict[int, Path] | None = None,
) -> Path | None:
    """Resolve an icon path for a specific asset: flat GUID PNG first, then no-GUID / legacy fallback."""
    norm_guid = normalize_guid(asset_guid)
    if norm_guid:
        if by_guid is not None:
            hit = by_guid.get(norm_guid)
            if hit is not None:
                return hit
        exact = Path(icons_root) / f"{norm_guid}.png"
        if exact.is_file():
            return exact
    else:
        noguid_path = icon_save_path(
            icons_root,
            asset_guid="",
            asset_folder_name=asset_folder_name,
            asset_id=asset_id,
            asset_path=asset_path,
            category=category,
        )
        if noguid_path.is_file():
            return noguid_path

    # Backwards-compatible fallback to any legacy <Name>_<ID>.png files
    if asset_id is not None and asset_id > 0:
        if by_cat is not None and category:
            hit = by_cat.get((category, asset_id))
            if hit is not None and hit.is_file():
                return hit
        if flat is not None:
            hit = flat.get(asset_id)
            if hit is not None and hit.is_file():
                return hit
    return None


def count_saved_icons(folder: Path) -> tuple[int, int]:
    """Return (total_png_count, guid_png_count) for a configured Icons save directory."""
    folder = Path(folder)
    if not folder.is_dir():
        return 0, 0
    total = 0
    guid_cnt = 0
    try:
        for entry in os.scandir(folder):
            if entry.is_file() and entry.name.lower().endswith(".png"):
                total += 1
                if _GUID_PNG_RE.match(entry.name):
                    guid_cnt += 1
            elif entry.is_dir():
                try:
                    for sub in os.scandir(entry.path):
                        if sub.is_file() and sub.name.lower().endswith(".png"):
                            total += 1
                except OSError:
                    pass
    except OSError:
        return 0, 0
    return total, guid_cnt
