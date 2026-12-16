"""Categorized 2D item icon storage, Workshop-ID classification, and lookup."""

from __future__ import annotations

import os
import re
from pathlib import Path


_ID_LINE = re.compile(rb"(?m)^ID[ \t]+([0-9]+)(?:[ \t]|\r?$)")
_ICON_NAME = re.compile(r"_([0-9]+)\.(?:png|jpg|jpeg)$", re.IGNORECASE)
_WORKSHOP_ID_RE = re.compile(r"^[0-9]{6,12}$")
_SAFE_NAME_RE = re.compile(r'[<>:"/\\|?*\x00-\x1f]+')

VANILLA_CATEGORY = "原版"


def sanitize_path_segment(name: str, fallback: str = "未分类") -> str:
    cleaned = _SAFE_NAME_RE.sub("_", (name or "").strip()).strip(". ")
    return cleaned or fallback


def item_id_for_localization(english_path: Path) -> int | None:
    """Find an item ID in a sibling asset DAT, leaving all files untouched."""
    english_path = Path(english_path)
    ids: set[int] = set()
    for candidate in english_path.parent.glob("*.dat"):
        if candidate.name.lower() in {"english.dat", "schinese.dat"}:
            continue
        for match in _ID_LINE.finditer(candidate.read_bytes()):
            ids.add(int(match.group(1)))
    return next(iter(ids)) if len(ids) == 1 else None


def detect_icon_category(
    asset_path: Path,
    *,
    game_root: Path | None = None,
    workshop_root: Path | None = None,
    origin: str = "",
) -> str:
    """Classify an asset path into a Workshop ID folder, '原版' for vanilla, or local mod/map name."""
    if origin == "vanilla":
        return VANILLA_CATEGORY

    try:
        resolved = Path(asset_path).resolve()
    except OSError:
        resolved = Path(asset_path)

    # 1. Check configured Steam Workshop root (<workshop_root>/<WorkshopID>/...)
    if workshop_root is not None:
        try:
            ws_res = Path(workshop_root).resolve()
            rel = resolved.relative_to(ws_res)
            if rel.parts and _WORKSHOP_ID_RE.match(rel.parts[0]):
                return rel.parts[0]
        except (OSError, ValueError):
            pass

    # 2. Check standard Steam Workshop layout (.../workshop/content/304930/<WorkshopID>/...)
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

    # 3. Check configured Unturned game installation root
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

    # 4. Walk ancestors for a numeric Workshop ID folder (e.g. copied 2483365750 folder)
    cur = resolved if resolved.is_dir() else resolved.parent
    for _ in range(10):
        if _WORKSHOP_ID_RE.match(cur.name):
            return cur.name
        if cur.parent == cur:
            break
        cur = cur.parent

    # 5. Check standard Unturned game layout even when game_root wasn't configured
    for idx in range(len(lower_parts) - 1):
        if lower_parts[idx] == "unturned":
            nxt = lower_parts[idx + 1]
            if nxt == "bundles":
                return VANILLA_CATEGORY
            if nxt == "maps" and idx + 2 < len(parts):
                return sanitize_path_segment(parts[idx + 2])

    # 6. Fallback: parent directory of 'Bundles' (e.g. 样本/Kuwait/Bundles/... -> 'Kuwait')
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
    category: str,
    asset_folder_name: str,
    asset_id: int | None,
) -> Path:
    """Build categorized output path: <icons_root>/<category>/<FolderName>_<ID>.png."""
    safe_cat = sanitize_path_segment(category)
    safe_stem = sanitize_path_segment(asset_folder_name, fallback="Asset")
    if asset_id is not None and asset_id > 0:
        filename = f"{safe_stem}_{asset_id}.png"
    else:
        filename = f"{safe_stem}.png"
    return Path(icons_root) / safe_cat / filename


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
    """Index icons in both categorized subdirectories (<folder>/<category>/*.png) and root (<folder>/*.png).

    Returns (by_category_and_id, flat_fallback_by_id).
    """
    folder = Path(folder)
    if not folder.is_dir():
        return {}, {}

    by_cat: dict[tuple[str, int], Path] = {}
    flat = _scan_flat_dir(folder)

    # Also scan 1-level category subdirectories (e.g. 原版/, 2483365750/, Kuwait/)
    cat_dirs: list[Path] = []
    try:
        for entry in os.scandir(folder):
            if entry.is_dir():
                cat_dirs.append(Path(entry.path))
    except OSError:
        cat_dirs = []

    # Process 原版 first so flat fallback prefers vanilla when a root file is absent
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
    """Index unique numeric filename suffixes (supports both root PNGs and categorized subdirs)."""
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
    category: str,
    asset_folder_name: str,
    asset_id: int | None,
    by_cat: dict[tuple[str, int], Path] | None = None,
    flat: dict[int, Path] | None = None,
) -> Path | None:
    """Resolve an icon path for a specific asset, checking exact categorized path first."""
    exact = icon_save_path(
        icons_root,
        category=category,
        asset_folder_name=asset_folder_name,
        asset_id=asset_id,
    )
    if exact.is_file():
        return exact
    if asset_id is not None and asset_id > 0:
        if by_cat is not None:
            hit = by_cat.get((category, asset_id))
            if hit is not None and hit.is_file():
                return hit
        if flat is not None:
            hit = flat.get(asset_id)
            if hit is not None and hit.is_file():
                return hit
    return None


def count_saved_icons(folder: Path) -> tuple[int, int]:
    """Return (total_png_count, category_dir_count) for a configured Icons save directory."""
    folder = Path(folder)
    if not folder.is_dir():
        return 0, 0
    total = 0
    cats = 0
    try:
        for entry in os.scandir(folder):
            if entry.is_file() and entry.name.lower().endswith(".png"):
                total += 1
            elif entry.is_dir():
                sub_cnt = 0
                try:
                    for sub in os.scandir(entry.path):
                        if sub.is_file() and sub.name.lower().endswith(".png"):
                            sub_cnt += 1
                except OSError:
                    sub_cnt = 0
                if sub_cnt > 0:
                    cats += 1
                    total += sub_cnt
    except OSError:
        return 0, 0
    return total, cats
