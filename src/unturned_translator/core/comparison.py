"""Deep Version Comparison module: single-pass folder/file diff, key diff, and safe old-translation migration."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from enum import StrEnum
import os
from pathlib import Path
from typing import Callable

from . import _SKIP_DIRS, OperationCancelled, atomic_write_bytes, fast_find_files, parallel_map_ordered
from .dat import DatDocument, parse_dat_bytes, read_dat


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


class KeyChange(StrEnum):
    UNCHANGED = "英文未变"
    CHANGED = "英文修改"
    ADDED = "新增键"
    DELETED = "删除键"
    TARGET_ONLY = "中文独有"


@dataclass(frozen=True, slots=True)
class KeyDifference:
    key: str
    change: KeyChange
    old_english: str | None
    new_english: str | None
    old_chinese: str | None
    new_chinese: str | None

    @property
    def review_status(self) -> str:
        if self.new_english is None and self.new_chinese is not None:
            return "中文独有，待审核"
        if self.new_english is None:
            return "英文键已删除，待审核"
        if self.change is KeyChange.CHANGED and self.old_chinese is not None:
            return "英文已变，旧译待审核"
        if self.new_chinese is None and self.old_chinese is None:
            return "未译"
        if self.new_chinese is None and self.old_chinese is not None:
            return "旧译可供审核"
        return "新版已有译文"


class RecommendedAction(StrEnum):
    DIRECT_COPY = "可直接复制旧译"
    OLD_UNTRANSLATED = "旧译仅英文占位"
    TRANSLATE_MODIFIED = "需翻译（修改）"
    TRANSLATE_ADDED = "需翻译（新增）"
    KEEP_NEW_CHINESE = "新版已有中文"
    NEEDS_CHECK = "需人工核对"
    NO_OLD_CHINESE = "未译（旧版无中文）"
    DELETED = "旧版已删除"


@dataclass(frozen=True, slots=True)
class ComparisonInspection:
    difference: FileDifference
    has_old_chinese: bool
    old_chinese_translated: bool
    has_new_chinese: bool
    changed_keys: int
    added_keys: int
    deleted_keys: int
    total_new_keys: int
    can_direct_copy: bool
    action: RecommendedAction
    issue: str | None = None

    @property
    def key_change_summary(self) -> str:
        if self.issue:
            return f"需核对：{self.issue}"
        if self.difference.change is Change.DELETED:
            return "—"
        if self.difference.change is Change.ADDED:
            return f"+{self.added_keys} 键"
        parts: list[str] = []
        if self.changed_keys:
            parts.append(f"{self.changed_keys} 改")
        if self.added_keys:
            parts.append(f"{self.added_keys} 增")
        if self.deleted_keys:
            parts.append(f"{self.deleted_keys} 删")
        return " / ".join(parts) if parts else "无键变化"


def _files_equal_bytes(old_path: Path, new_path: Path) -> bool:
    try:
        if old_path.stat().st_size != new_path.stat().st_size:
            return False
    except OSError:
        pass
    return old_path.read_bytes() == new_path.read_bytes()


def _validate_english_file(path: Path) -> Path:
    resolved = Path(path)
    if not resolved.is_file() or resolved.name.lower() != "english.dat":
        raise ValueError(f"请选择 English.dat 文件：{resolved}")
    return resolved


def _scan_english_and_sibling_chinese(
    root: Path,
    *,
    cancel_check: Callable[[], bool] | None = None,
) -> dict[Path, tuple[Path, Path | None]]:
    """Single-pass os.scandir mapping relative English.dat path -> (english_path, sibling_schinese_path)."""
    base = Path(root)
    if not base.is_dir():
        raise ValueError(f"文件夹不存在：{base}")

    mapping: dict[Path, tuple[Path, Path | None]] = {}
    stack: list[str] = [str(base)]
    visited_dirs = 0

    while stack:
        if cancel_check is not None and (visited_dirs & 31) == 0 and cancel_check():
            raise OperationCancelled("已取消对照")
        current = stack.pop()
        visited_dirs += 1
        en_path: Path | None = None
        zh_path: Path | None = None
        try:
            with os.scandir(current) as it:
                for entry in it:
                    name = entry.name
                    try:
                        if entry.is_dir(follow_symlinks=False):
                            if name.lower() not in _SKIP_DIRS:
                                stack.append(entry.path)
                        elif entry.is_file(follow_symlinks=False):
                            low = name.lower()
                            if low == "english.dat":
                                en_path = Path(entry.path)
                            elif low == "schinese.dat":
                                zh_path = Path(entry.path)
                    except OSError:
                        continue
        except OSError:
            continue
        if en_path is not None:
            mapping[en_path.relative_to(base)] = (en_path, zh_path)
    return mapping


def _has_real_translation(english: DatDocument, chinese: DatDocument) -> bool:
    """Return True if at least one non-empty English key differs in Chinese."""
    zh_map = chinese.by_key()
    non_empty = [entry for entry in english.entries if entry.value.strip()]
    if not non_empty:
        return True
    for entry in non_empty:
        zh = zh_map.get(entry.key.casefold())
        if zh is not None and zh.value.strip() and zh.value.strip() != entry.value.strip():
            return True
    return False


def _classify_pair(
    difference: FileDifference,
    *,
    old_en: DatDocument | None,
    new_en: DatDocument,
    old_zh: DatDocument | None,
    new_zh: DatDocument | None,
    has_old_zh: bool,
    has_new_zh: bool,
) -> ComparisonInspection:
    for doc in (new_en, old_en, old_zh, new_zh):
        if doc and doc.duplicate_keys:
            return ComparisonInspection(
                difference=difference,
                has_old_chinese=has_old_zh,
                old_chinese_translated=False,
                has_new_chinese=has_new_zh,
                changed_keys=0,
                added_keys=0,
                deleted_keys=0,
                total_new_keys=len(new_en.entries),
                can_direct_copy=False,
                action=RecommendedAction.NEEDS_CHECK,
                issue=f"重复键：{', '.join(doc.duplicate_keys)}",
            )

    old_translated = bool(old_en and old_zh and _has_real_translation(old_en, old_zh))
    new_map = new_en.by_key()
    total_new = len(new_en.entries)

    if difference.change is Change.ADDED:
        new_translated = bool(new_zh and _has_real_translation(new_en, new_zh))
        action = RecommendedAction.KEEP_NEW_CHINESE if new_translated else RecommendedAction.TRANSLATE_ADDED
        return ComparisonInspection(
            difference=difference,
            has_old_chinese=has_old_zh,
            old_chinese_translated=old_translated,
            has_new_chinese=has_new_zh,
            changed_keys=0,
            added_keys=total_new,
            deleted_keys=0,
            total_new_keys=total_new,
            can_direct_copy=False,
            action=action,
        )

    if difference.change is Change.MODIFIED:
        old_map = old_en.by_key() if old_en else {}
        changed = sum(1 for key, entry in new_map.items() if key in old_map and old_map[key].value != entry.value)
        added = sum(1 for key in new_map if key not in old_map)
        deleted = sum(1 for key in old_map if key not in new_map)
        return ComparisonInspection(
            difference=difference,
            has_old_chinese=has_old_zh,
            old_chinese_translated=old_translated,
            has_new_chinese=has_new_zh,
            changed_keys=changed,
            added_keys=added,
            deleted_keys=deleted,
            total_new_keys=total_new,
            can_direct_copy=False,
            action=RecommendedAction.TRANSLATE_MODIFIED,
        )

    # Change.UNCHANGED
    if has_new_zh:
        return ComparisonInspection(
            difference=difference,
            has_old_chinese=has_old_zh,
            old_chinese_translated=old_translated,
            has_new_chinese=True,
            changed_keys=0,
            added_keys=0,
            deleted_keys=0,
            total_new_keys=total_new,
            can_direct_copy=False,
            action=RecommendedAction.KEEP_NEW_CHINESE,
        )
    if has_old_zh and old_zh is not None:
        if not old_translated:
            return ComparisonInspection(
                difference=difference,
                has_old_chinese=True,
                old_chinese_translated=False,
                has_new_chinese=False,
                changed_keys=0,
                added_keys=0,
                deleted_keys=0,
                total_new_keys=total_new,
                can_direct_copy=False,
                action=RecommendedAction.OLD_UNTRANSLATED,
            )
        if set(new_map) == set(old_zh.by_key()):
            return ComparisonInspection(
                difference=difference,
                has_old_chinese=True,
                old_chinese_translated=True,
                has_new_chinese=False,
                changed_keys=0,
                added_keys=0,
                deleted_keys=0,
                total_new_keys=total_new,
                can_direct_copy=True,
                action=RecommendedAction.DIRECT_COPY,
            )
        return ComparisonInspection(
            difference=difference,
            has_old_chinese=True,
            old_chinese_translated=True,
            has_new_chinese=False,
            changed_keys=0,
            added_keys=0,
            deleted_keys=0,
            total_new_keys=total_new,
            can_direct_copy=False,
            action=RecommendedAction.NEEDS_CHECK,
            issue="旧中文键与英文不一致",
        )
    return ComparisonInspection(
        difference=difference,
        has_old_chinese=False,
        old_chinese_translated=False,
        has_new_chinese=False,
        changed_keys=0,
        added_keys=0,
        deleted_keys=0,
        total_new_keys=total_new,
        can_direct_copy=False,
        action=RecommendedAction.NO_OLD_CHINESE,
    )


def _compare_and_inspect_pair(
    relative_path: Path,
    old_path: Path | None,
    new_path: Path | None,
    old_zh_path: Path | None,
    new_zh_path: Path | None,
) -> ComparisonInspection:
    """Single-pass file comparison + inspection reading each file from disk at most once."""
    has_old_zh = old_zh_path is not None
    has_new_zh = new_zh_path is not None

    if new_path is None:
        diff = FileDifference(relative_path, Change.DELETED, old_path, None)
        return ComparisonInspection(
            difference=diff,
            has_old_chinese=has_old_zh,
            old_chinese_translated=False,
            has_new_chinese=has_new_zh,
            changed_keys=0,
            added_keys=0,
            deleted_keys=0,
            total_new_keys=0,
            can_direct_copy=False,
            action=RecommendedAction.DELETED,
        )

    if old_path is None:
        diff = FileDifference(relative_path, Change.ADDED, None, new_path)
        try:
            new_en = read_dat(new_path)
            new_zh = read_dat(new_zh_path) if new_zh_path is not None else None
        except (OSError, ValueError) as exc:
            return ComparisonInspection(
                difference=diff,
                has_old_chinese=has_old_zh,
                old_chinese_translated=False,
                has_new_chinese=has_new_zh,
                changed_keys=0,
                added_keys=0,
                deleted_keys=0,
                total_new_keys=0,
                can_direct_copy=False,
                action=RecommendedAction.NEEDS_CHECK,
                issue=str(exc),
            )
        return _classify_pair(
            diff,
            old_en=None,
            new_en=new_en,
            old_zh=None,
            new_zh=new_zh,
            has_old_zh=has_old_zh,
            has_new_zh=has_new_zh,
        )

    try:
        old_bytes = old_path.read_bytes()
        new_bytes = new_path.read_bytes()
    except OSError as exc:
        diff = FileDifference(relative_path, Change.MODIFIED, old_path, new_path)
        return ComparisonInspection(
            difference=diff,
            has_old_chinese=has_old_zh,
            old_chinese_translated=False,
            has_new_chinese=has_new_zh,
            changed_keys=0,
            added_keys=0,
            deleted_keys=0,
            total_new_keys=0,
            can_direct_copy=False,
            action=RecommendedAction.NEEDS_CHECK,
            issue=str(exc),
        )

    is_same = old_bytes == new_bytes
    diff = FileDifference(relative_path, Change.UNCHANGED if is_same else Change.MODIFIED, old_path, new_path)
    try:
        new_en = parse_dat_bytes(new_path, new_bytes)
        old_en = new_en if is_same else parse_dat_bytes(old_path, old_bytes)
        old_zh = read_dat(old_zh_path) if old_zh_path is not None else None
        new_zh = read_dat(new_zh_path) if new_zh_path is not None else None
    except (OSError, ValueError) as exc:
        return ComparisonInspection(
            difference=diff,
            has_old_chinese=has_old_zh,
            old_chinese_translated=False,
            has_new_chinese=has_new_zh,
            changed_keys=0,
            added_keys=0,
            deleted_keys=0,
            total_new_keys=0,
            can_direct_copy=False,
            action=RecommendedAction.NEEDS_CHECK,
            issue=str(exc),
        )

    return _classify_pair(
        diff,
        old_en=old_en,
        new_en=new_en,
        old_zh=old_zh,
        new_zh=new_zh,
        has_old_zh=has_old_zh,
        has_new_zh=has_new_zh,
    )


def _sibling_schinese(english_path: Path | None) -> Path | None:
    if english_path is None:
        return None
    target = english_path.with_name("Schinese.dat")
    return target if target.is_file() else None


def compare_and_inspect_files(old_file: Path, new_file: Path) -> ComparisonInspection:
    """Compare and inspect one pair of English.dat files in a single disk pass."""
    old_p = _validate_english_file(old_file)
    new_p = _validate_english_file(new_file)
    return _compare_and_inspect_pair(
        Path(new_p.name),
        old_p,
        new_p,
        _sibling_schinese(old_p),
        _sibling_schinese(new_p),
    )


def compare_and_inspect_folders(
    old_root: Path,
    new_root: Path,
    *,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> list[ComparisonInspection]:
    """Single-pass folder comparison + translation inspection without re-reading files."""
    old_root, new_root = Path(old_root), Path(new_root)
    if progress_cb is not None:
        progress_cb(0, 0, "正在扫描旧版目录…")
    old_map = _scan_english_and_sibling_chinese(old_root, cancel_check=cancel_check)
    if progress_cb is not None:
        progress_cb(0, 0, "正在扫描新版目录…")
    new_map = _scan_english_and_sibling_chinese(new_root, cancel_check=cancel_check)

    all_keys = sorted(old_map.keys() | new_map.keys(), key=lambda p: str(p).lower())
    if not all_keys:
        return []

    def _run_one(rel: Path) -> ComparisonInspection:
        old_pair = old_map.get(rel)
        new_pair = new_map.get(rel)
        return _compare_and_inspect_pair(
            rel,
            old_pair[0] if old_pair else None,
            new_pair[0] if new_pair else None,
            old_pair[1] if old_pair else None,
            new_pair[1] if new_pair else None,
        )

    return parallel_map_ordered(
        all_keys,
        _run_one,
        threshold=48,
        chunk_size=32,
        progress_cb=progress_cb,
        progress_message=lambda done, total: f"正在对照并分析译文差异：{done} / {total}",
        cancel_check=cancel_check,
        cancel_message="已取消对照",
        sequential_progress_step=25,
    )


def compare_files(old_file: Path, new_file: Path) -> FileDifference:
    """Compare one pair of English.dat files without changing either file."""
    old_p = _validate_english_file(old_file)
    new_p = _validate_english_file(new_file)
    change = Change.UNCHANGED if _files_equal_bytes(old_p, new_p) else Change.MODIFIED
    return FileDifference(Path(new_p.name), change, old_p, new_p)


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
    old_files = {p.relative_to(old_root): p for p in fast_find_files(old_root, "english.dat", cancel_check=cancel_check)}
    if progress_cb is not None:
        progress_cb(0, 0, "正在扫描新版目录…")
    new_files = {p.relative_to(new_root): p for p in fast_find_files(new_root, "english.dat", cancel_check=cancel_check)}
    all_keys = sorted(old_files.keys() | new_files.keys(), key=lambda p: str(p).lower())
    if not all_keys:
        return []

    def _compare_one(relative_path: Path) -> FileDifference:
        old_path = old_files.get(relative_path)
        new_path = new_files.get(relative_path)
        if old_path is None:
            change = Change.ADDED
        elif new_path is None:
            change = Change.DELETED
        else:
            change = Change.UNCHANGED if _files_equal_bytes(old_path, new_path) else Change.MODIFIED
        return FileDifference(relative_path, change, old_path, new_path)

    return parallel_map_ordered(
        all_keys,
        _compare_one,
        threshold=48,
        chunk_size=32,
        progress_cb=progress_cb,
        progress_message=lambda done, total: f"正在比对文件：{done} / {total}",
        cancel_check=cancel_check,
        cancel_message="已取消对照",
        sequential_progress_step=25,
    )


def compare_keys(old_path: Path | None, new_path: Path | None) -> list[KeyDifference]:
    """Show English changes alongside any old and current Schinese values."""
    old_en = read_dat(old_path) if old_path else None
    new_en = read_dat(new_path) if new_path else None
    old_zh_path = _sibling_schinese(old_path)
    new_zh_path = _sibling_schinese(new_path)
    old_zh = read_dat(old_zh_path) if old_zh_path else None
    new_zh = read_dat(new_zh_path) if new_zh_path else None

    for doc in (old_en, new_en, old_zh, new_zh):
        if doc and doc.duplicate_keys:
            raise ValueError(f"文件中有重复键，需先人工检查：{doc.path} ({', '.join(doc.duplicate_keys)})")

    old_map = old_en.by_key() if old_en else {}
    new_map = new_en.by_key() if new_en else {}
    old_zh_map = old_zh.by_key() if old_zh else {}
    new_zh_map = new_zh.by_key() if new_zh else {}
    order = list(dict.fromkeys([*new_map, *old_map, *old_zh_map, *new_zh_map]))
    result: list[KeyDifference] = []
    for folded in order:
        old = old_map.get(folded)
        new = new_map.get(folded)
        old_translation = old_zh_map.get(folded)
        new_translation = new_zh_map.get(folded)
        if new is None and old is None:
            change = KeyChange.TARGET_ONLY
        elif old is None:
            change = KeyChange.ADDED
        elif new is None:
            change = KeyChange.DELETED
        elif old.value != new.value:
            change = KeyChange.CHANGED
        else:
            change = KeyChange.UNCHANGED
        result.append(
            KeyDifference(
                key=(new or old or new_translation or old_translation).key,
                change=change,
                old_english=old.value if old else None,
                new_english=new.value if new else None,
                old_chinese=old_translation.value if old_translation else None,
                new_chinese=new_translation.value if new_translation else None,
            )
        )
    return result


def inspect_difference(difference: FileDifference) -> ComparisonInspection:
    """Inspect one already-diffed FileDifference read-only to classify translation/migration action."""
    old_zh_path = _sibling_schinese(difference.old_path)
    new_zh_path = _sibling_schinese(difference.new_path)
    has_old_zh = old_zh_path is not None
    has_new_zh = new_zh_path is not None

    if difference.change is Change.DELETED or difference.new_path is None:
        return ComparisonInspection(
            difference=difference,
            has_old_chinese=has_old_zh,
            old_chinese_translated=False,
            has_new_chinese=has_new_zh,
            changed_keys=0,
            added_keys=0,
            deleted_keys=0,
            total_new_keys=0,
            can_direct_copy=False,
            action=RecommendedAction.DELETED,
        )

    try:
        new_en = read_dat(difference.new_path)
        if difference.change is Change.UNCHANGED and difference.old_path is not None:
            old_en = new_en
        else:
            old_en = read_dat(difference.old_path) if difference.old_path else None
        old_zh = read_dat(old_zh_path) if old_zh_path is not None else None
        new_zh = read_dat(new_zh_path) if new_zh_path is not None else None
    except (OSError, ValueError) as exc:
        return ComparisonInspection(
            difference=difference,
            has_old_chinese=has_old_zh,
            old_chinese_translated=False,
            has_new_chinese=has_new_zh,
            changed_keys=0,
            added_keys=0,
            deleted_keys=0,
            total_new_keys=0,
            can_direct_copy=False,
            action=RecommendedAction.NEEDS_CHECK,
            issue=str(exc),
        )

    return _classify_pair(
        difference,
        old_en=old_en,
        new_en=new_en,
        old_zh=old_zh,
        new_zh=new_zh,
        has_old_zh=has_old_zh,
        has_new_zh=has_new_zh,
    )


def inspect_differences(
    differences: Sequence[FileDifference],
    *,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> list[ComparisonInspection]:
    """Classify a list of FileDifference items in parallel."""
    return parallel_map_ordered(
        differences,
        inspect_difference,
        threshold=48,
        chunk_size=32,
        progress_cb=progress_cb,
        progress_message=lambda done, total: f"正在分析译文差异：{done} / {total}",
        cancel_check=cancel_check,
        cancel_message="已取消对照分析",
        sequential_progress_step=20,
    )


def direct_copy_candidates(
    items: Sequence[ComparisonInspection | FileDifference],
    *,
    include_untranslated_placeholder: bool = False,
) -> list[FileDifference]:
    """Return unchanged files eligible for safe one-click copy (no target Schinese.dat).

    When passed ``ComparisonInspection`` objects from ``compare_and_inspect_folders()``,
    zero extra disk hashing or parsing is performed.
    """
    candidates: list[FileDifference] = []
    for entry in items:
        if isinstance(entry, ComparisonInspection):
            if entry.can_direct_copy:
                candidates.append(entry.difference)
            elif (
                include_untranslated_placeholder
                and entry.action is RecommendedAction.OLD_UNTRANSLATED
                and entry.issue is None
                and entry.difference.old_path is not None
                and entry.difference.new_path is not None
            ):
                try:
                    en = read_dat(entry.difference.new_path)
                    zh = read_dat(entry.difference.old_path.with_name("Schinese.dat"))
                    if not en.duplicate_keys and not zh.duplicate_keys and set(en.by_key()) == set(zh.by_key()):
                        candidates.append(entry.difference)
                except (OSError, ValueError):
                    continue
            continue

        # Fallback path when callers supply bare FileDifference instances
        if entry.change is not Change.UNCHANGED or not entry.old_path or not entry.new_path:
            continue
        insp = inspect_difference(entry)
        if insp.can_direct_copy:
            candidates.append(entry)
        elif (
            include_untranslated_placeholder
            and insp.action is RecommendedAction.OLD_UNTRANSLATED
            and insp.issue is None
        ):
            try:
                en = read_dat(entry.new_path)
                zh = read_dat(entry.old_path.with_name("Schinese.dat"))
                if not en.duplicate_keys and not zh.duplicate_keys and set(en.by_key()) == set(zh.by_key()):
                    candidates.append(entry)
            except (OSError, ValueError):
                continue
    return candidates


def copy_old_translation(
    difference: FileDifference,
    *,
    overwrite: bool = False,
    allow_placeholder: bool = False,
) -> Path:
    """Copy old Schinese.dat to new folder when English is byte-identical; backups on overwrite."""
    if not difference.old_path or not difference.new_path:
        raise ValueError("缺少旧版或新版 English.dat。")
    old_bytes = difference.old_path.read_bytes()
    new_bytes = difference.new_path.read_bytes()
    if old_bytes != new_bytes:
        raise ValueError("新旧版 English.dat 内容有变化，不能直接复制旧译。")
    source = difference.old_path.with_name("Schinese.dat")
    target = difference.new_path.with_name("Schinese.dat")
    if not source.is_file():
        raise ValueError("旧版目录中没有 Schinese.dat。")
    english = parse_dat_bytes(difference.new_path, new_bytes)
    chinese = read_dat(source)
    if english.duplicate_keys or chinese.duplicate_keys:
        raise ValueError("文件含重复键，请先人工核对。")
    if not allow_placeholder and not _has_real_translation(english, chinese):
        raise ValueError("旧版 Schinese.dat 仅含未翻译的英文原文，已跳过复制。")
    if target.exists() and not overwrite:
        raise FileExistsError(f"新版已存在 Schinese.dat：{target}")

    data = source.read_bytes()
    atomic_write_bytes(target, data, backup=True, overwrite=overwrite)
    return target
