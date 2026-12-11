"""Read-only comparison of localization files and Workshop trees."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
from pathlib import Path


class Change(StrEnum):
    UNCHANGED = "未变"
    MODIFIED = "修改"
    ADDED = "新增"
    DELETED = "删除"


@dataclass(frozen=True, slots=True)
class FileDifference:
    relative_path: Path
    change: Change
    old_path: Path | None
    new_path: Path | None


def _digest(path: Path) -> bytes:
    hasher = sha256()
    with path.open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            hasher.update(block)
    return hasher.digest()


def compare_files(old_file: Path, new_file: Path) -> FileDifference:
    """Compare one pair of English.dat files without changing either file."""
    old_file = Path(old_file)
    new_file = Path(new_file)
    for path in (old_file, new_file):
        if not path.is_file() or path.name.lower() != "english.dat":
            raise ValueError(f"请选择 English.dat 文件：{path}")
    change = Change.UNCHANGED if _digest(old_file) == _digest(new_file) else Change.MODIFIED
    return FileDifference(Path(new_file.name), change, old_file, new_file)


def _english_files(root: Path) -> dict[Path, Path]:
    if not root.is_dir():
        raise ValueError(f"文件夹不存在：{root}")
    return {
        path.relative_to(root): path
        for path in root.rglob("*")
        if path.is_file() and path.name.lower() == "english.dat"
    }


def compare_folders(old_root: Path, new_root: Path) -> list[FileDifference]:
    """Compare English.dat files by their relative path under two selected roots."""
    old_root, new_root = Path(old_root), Path(new_root)
    old_files = _english_files(old_root)
    new_files = _english_files(new_root)
    differences: list[FileDifference] = []
    for relative_path in sorted(old_files.keys() | new_files.keys(), key=lambda p: str(p).lower()):
        old_path = old_files.get(relative_path)
        new_path = new_files.get(relative_path)
        if old_path is None:
            change = Change.ADDED
        elif new_path is None:
            change = Change.DELETED
        else:
            change = Change.UNCHANGED if _digest(old_path) == _digest(new_path) else Change.MODIFIED
        differences.append(FileDifference(relative_path, change, old_path, new_path))
    return differences
