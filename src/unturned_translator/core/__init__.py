"""Shared DAT, atomic persistence, scanning, translation, comparison, and export utilities."""

from __future__ import annotations

from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, as_completed
import json
import os
import shutil
import tempfile
from pathlib import Path
from typing import Callable, TypeVar

T = TypeVar("T")
R = TypeVar("R")


class OperationCancelled(Exception):
    """Raised when a cancellable background scan/operation is cancelled by the user."""


_SKIP_DIRS = {".git", "__pycache__", ".venv", "node_modules"}


def backup_file(target: Path) -> Path:
    """Create a non-destructive .bak backup alongside target before overwriting."""
    target = Path(target)
    backup = target.with_name(target.name + ".bak")
    number = 1
    while backup.exists():
        backup = target.with_name(target.name + f".bak{number}")
        number += 1
    shutil.copy2(target, backup)
    return backup


def atomic_write_with_temp_path(
    target: Path,
    writer: Callable[[Path], None],
    *,
    backup: bool = False,
    overwrite: bool = True,
) -> Path | None:
    """Run writer(tmp_path) in target's directory, optionally back up target, and os.replace atomically."""
    dest = Path(target)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists() and not overwrite:
        raise FileExistsError(f"目标已存在：{dest}")

    tmp_name: str | None = None
    backup_path: Path | None = None
    try:
        with tempfile.NamedTemporaryFile(dir=dest.parent, suffix=".tmp", delete=False) as tmp:
            tmp_name = tmp.name
        writer(Path(tmp_name))
        if dest.exists():
            if not overwrite:
                raise FileExistsError(f"目标已存在：{dest}")
            if backup:
                backup_path = backup_file(dest)
        os.replace(tmp_name, dest)
        tmp_name = None
    finally:
        if tmp_name and os.path.exists(tmp_name):
            try:
                os.unlink(tmp_name)
            except OSError:
                pass
    return backup_path


def atomic_write_text(
    target: Path,
    text: str,
    *,
    encoding: str = "utf-8",
    newline: str = "\n",
    backup: bool = False,
    overwrite: bool = True,
) -> Path | None:
    """Atomically write text to target (with fsync and optional .bak backup on overwrite)."""
    def _write(tmp_path: Path) -> None:
        with open(tmp_path, "w", encoding=encoding, newline=newline) as out:
            out.write(text)
            out.flush()
            os.fsync(out.fileno())

    return atomic_write_with_temp_path(target, _write, backup=backup, overwrite=overwrite)


def atomic_write_bytes(
    target: Path,
    data: bytes,
    *,
    backup: bool = False,
    overwrite: bool = True,
) -> Path | None:
    """Atomically write raw bytes to target (with fsync and optional .bak backup on overwrite)."""
    def _write(tmp_path: Path) -> None:
        with open(tmp_path, "wb") as out:
            out.write(data)
            out.flush()
            os.fsync(out.fileno())

    return atomic_write_with_temp_path(target, _write, backup=backup, overwrite=overwrite)


def atomic_write_json(target: Path, payload: object, *, backup: bool = False) -> Path | None:
    """Atomically serialize payload as pretty UTF-8 JSON."""
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    return atomic_write_text(target, text, encoding="utf-8", newline="\n", backup=backup, overwrite=True)


def fast_find_files(
    root: Path,
    target_name_lower: str,
    *,
    cancel_check: Callable[[], bool] | None = None,
) -> list[Path]:
    """Fast iterative os.scandir search for files matching target_name_lower."""
    base = Path(root)
    if not base.is_dir():
        raise ValueError(f"文件夹不存在：{base}")

    found: list[Path] = []
    stack: list[str] = [str(base)]
    visited_dirs = 0

    while stack:
        if cancel_check is not None and (visited_dirs & 31) == 0 and cancel_check():
            raise OperationCancelled("已取消扫描")
        current = stack.pop()
        visited_dirs += 1
        try:
            with os.scandir(current) as it:
                for entry in it:
                    name = entry.name
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if name.lower() not in _SKIP_DIRS:
                                stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False) and name.lower() == target_name_lower:
                            found.append(Path(entry.path))
                    except OSError:
                        continue
        except OSError:
            continue

    found.sort(key=lambda p: str(p).lower())
    return found


def parallel_map_ordered(
    items: Sequence[T],
    fn: Callable[[T], R],
    *,
    threshold: int = 48,
    chunk_size: int = 32,
    max_workers: int | None = None,
    progress_cb: Callable[[int, int, str], None] | None = None,
    progress_message: Callable[[int, int], str] | None = None,
    cancel_check: Callable[[], bool] | None = None,
    cancel_message: str = "已取消操作",
    sequential_progress_step: int = 20,
) -> list[R]:
    """Run ``fn`` over ``items`` preserving order, with automatic chunked ThreadPoolExecutor, cancellation, and progress."""
    total = len(items)
    if total == 0:
        return []

    def _emit_progress(done: int) -> None:
        if progress_cb is not None:
            msg = progress_message(done, total) if progress_message is not None else f"正在处理：{done} / {total}"
            progress_cb(done, total, msg)

    if total < threshold:
        out: list[R] = []
        step = max(1, sequential_progress_step)
        for idx, item in enumerate(items, 1):
            if cancel_check is not None and (idx & 15) == 0 and cancel_check():
                raise OperationCancelled(cancel_message)
            out.append(fn(item))
            if progress_cb is not None and (idx == total or idx % step == 0):
                _emit_progress(idx)
        return out

    workers = max_workers if max_workers is not None else min(8, max(2, os.cpu_count() or 4))
    csize = max(1, chunk_size)
    chunks = [items[i : i + csize] for i in range(0, total, csize)]
    ordered: list[list[R] | None] = [None] * len(chunks)

    def _run_chunk(cidx: int, chunk: Sequence[T]) -> tuple[int, list[R]]:
        res: list[R] = []
        for i, item in enumerate(chunk):
            if cancel_check is not None and (i & 7) == 0 and cancel_check():
                raise OperationCancelled(cancel_message)
            res.append(fn(item))
        return cidx, res

    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_run_chunk, idx, ch) for idx, ch in enumerate(chunks)]
        for fut in as_completed(futures):
            if cancel_check is not None and cancel_check():
                for pending in futures:
                    pending.cancel()
                raise OperationCancelled(cancel_message)
            cidx, part = fut.result()
            ordered[cidx] = part
            done += len(part)
            _emit_progress(done)

    merged: list[R] = []
    for part in ordered:
        if part:
            merged.extend(part)
    return merged
