"""Shared DAT, translation, comparison, map-location, and export utilities."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable


class OperationCancelled(Exception):
    """Raised when a cancellable background scan/operation is cancelled by the user."""


_SKIP_DIRS = {".git", "__pycache__", ".venv", "node_modules"}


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
