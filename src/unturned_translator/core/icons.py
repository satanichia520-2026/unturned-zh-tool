"""Match optional item screenshots to asset IDs."""

from __future__ import annotations

import re
from pathlib import Path


_ID_LINE = re.compile(rb"(?m)^ID[ \t]+([0-9]+)(?:[ \t]|\r?$)")
_ICON_NAME = re.compile(r"_([0-9]+)\.(?:png|jpg|jpeg)$", re.IGNORECASE)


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


def index_icons(folder: Path) -> dict[int, Path]:
    """Index unique numeric filename suffixes, explicitly ignoring ID zero."""
    folder = Path(folder)
    if not folder.is_dir():
        raise ValueError(f"图片文件夹不存在：{folder}")
    icons: dict[int, Path] = {}
    ambiguous: set[int] = set()
    for path in folder.iterdir():
        if not path.is_file():
            continue
        match = _ICON_NAME.search(path.name)
        if match is None:
            continue
        item_id = int(match.group(1))
        if item_id == 0:
            continue
        if item_id in icons:
            ambiguous.add(item_id)
        else:
            icons[item_id] = path
    for item_id in ambiguous:
        icons.pop(item_id, None)
    return icons
