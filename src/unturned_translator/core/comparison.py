"""Read-only comparison of localization files and Workshop trees."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from enum import StrEnum
from hashlib import sha256
import os
from pathlib import Path
from typing import Callable

from . import OperationCancelled, fast_find_files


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


def _english_files(
    root: Path,
    *,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[Path, Path]:
    sources = fast_find_files(root, "english.dat", cancel_check=cancel_check)
    return {path.relative_to(root): path for path in sources}


def _files_equal(old_path: Path, new_path: Path) -> bool:
    try:
        if old_path.stat().st_size != new_path.stat().st_size:
            return False
    except OSError:
        pass
    return _digest(old_path) == _digest(new_path)


def compare_folders(
    old_root: Path,
    new_root: Path,
    *,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> list[FileDifference]:
    """Compare English.dat files by their relative path under two selected roots."""
    old_root, new_root = Path(old_root), Path(new_root)
    if progress_cb is not None:
        progress_cb(0, 0, "正在扫描旧版目录…")
    old_files = _english_files(old_root, cancel_check=cancel_check)
    if progress_cb is not None:
        progress_cb(0, 0, "正在扫描新版目录…")
    new_files = _english_files(new_root, cancel_check=cancel_check)
    all_keys = sorted(old_files.keys() | new_files.keys(), key=lambda p: str(p).lower())
    total = len(all_keys)
    if total == 0:
        return []

    def _compare_one(relative_path: Path) -> FileDifference:
        old_path = old_files.get(relative_path)
        new_path = new_files.get(relative_path)
        if old_path is None:
            change = Change.ADDED
        elif new_path is None:
            change = Change.DELETED
        else:
            change = Change.UNCHANGED if _files_equal(old_path, new_path) else Change.MODIFIED
        return FileDifference(relative_path, change, old_path, new_path)

    if total < 48:
        differences: list[FileDifference] = []
        for idx, relative_path in enumerate(all_keys, 1):
            if cancel_check is not None and (idx & 15) == 0 and cancel_check():
                raise OperationCancelled("已取消对照")
            differences.append(_compare_one(relative_path))
            if progress_cb is not None and (idx == total or idx % 25 == 0):
                progress_cb(idx, total, f"正在比对文件：{idx} / {total}")
        return differences

    workers = min(8, max(2, os.cpu_count() or 4))
    chunk_size = 32
    chunks = [all_keys[i : i + chunk_size] for i in range(0, total, chunk_size)]
    ordered: list[list[FileDifference] | None] = [None] * len(chunks)

    def _run_chunk(cidx: int, keys: list[Path]) -> tuple[int, list[FileDifference]]:
        out: list[FileDifference] = []
        for i, rel in enumerate(keys):
            if cancel_check is not None and (i & 7) == 0 and cancel_check():
                raise OperationCancelled("已取消对照")
            out.append(_compare_one(rel))
        return cidx, out

    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_run_chunk, idx, ch) for idx, ch in enumerate(chunks)]
        for fut in as_completed(futures):
            if cancel_check is not None and cancel_check():
                for pending in futures:
                    pending.cancel()
                raise OperationCancelled("已取消对照")
            cidx, res = fut.result()
            ordered[cidx] = res
            done += len(res)
            if progress_cb is not None:
                progress_cb(done, total, f"正在比对文件：{done} / {total}")

    differences = []
    for part in ordered:
        if part:
            differences.extend(part)
    return differences
