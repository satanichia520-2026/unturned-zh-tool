"""Version-comparison inspection and safe old-translation migration (draft-free)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
import os
import tempfile
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Callable

from . import OperationCancelled
from .comparison import Change, FileDifference, compare_files
from .dat import DatDocument, read_dat
from .export import backup_file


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


def inspect_difference(difference: FileDifference) -> ComparisonInspection:
    """Inspect one file difference read-only to classify translation/migration action."""
    old_zh_path = difference.old_path.with_name("Schinese.dat") if difference.old_path else None
    new_zh_path = difference.new_path.with_name("Schinese.dat") if difference.new_path else None
    has_old_zh = bool(old_zh_path and old_zh_path.is_file())
    has_new_zh = bool(new_zh_path and new_zh_path.is_file())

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
        # For UNCHANGED files, old English.dat is byte-identical to new English.dat — avoid parsing twice!
        if difference.change is Change.UNCHANGED and difference.old_path is not None:
            old_en = new_en
        else:
            old_en = read_dat(difference.old_path) if difference.old_path else None
        old_zh = read_dat(old_zh_path) if has_old_zh else None
        new_zh = read_dat(new_zh_path) if has_new_zh else None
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


def inspect_differences(
    differences: list[FileDifference],
    *,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> list[ComparisonInspection]:
    total = len(differences)
    if total == 0:
        return []
    if total < 48:
        results: list[ComparisonInspection] = []
        for idx, difference in enumerate(differences, 1):
            if cancel_check is not None and (idx & 15) == 0 and cancel_check():
                raise OperationCancelled("已取消对照分析")
            results.append(inspect_difference(difference))
            if progress_cb is not None and (idx == total or idx % 20 == 0):
                progress_cb(idx, total, f"正在分析译文差异：{idx} / {total}")
        return results

    workers = min(8, max(2, os.cpu_count() or 4))
    chunk_size = 32
    chunks = [differences[i : i + chunk_size] for i in range(0, total, chunk_size)]
    ordered: list[list[ComparisonInspection] | None] = [None] * len(chunks)

    def _run_chunk(cidx: int, chunk: list[FileDifference]) -> tuple[int, list[ComparisonInspection]]:
        out: list[ComparisonInspection] = []
        for i, diff in enumerate(chunk):
            if cancel_check is not None and (i & 7) == 0 and cancel_check():
                raise OperationCancelled("已取消对照分析")
            out.append(inspect_difference(diff))
        return cidx, out

    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_run_chunk, idx, ch) for idx, ch in enumerate(chunks)]
        for fut in as_completed(futures):
            if cancel_check is not None and cancel_check():
                for pending in futures:
                    pending.cancel()
                raise OperationCancelled("已取消对照分析")
            cidx, res = fut.result()
            ordered[cidx] = res
            done += len(res)
            if progress_cb is not None:
                progress_cb(done, total, f"正在分析译文差异：{done} / {total}")

    results = []
    for part in ordered:
        if part:
            results.extend(part)
    return results


def direct_copy_candidates(
    differences: list[FileDifference],
    *,
    include_untranslated_placeholder: bool = False,
) -> list[FileDifference]:
    """Return unchanged files eligible for safe one-click copy (no target Schinese.dat)."""
    candidates: list[FileDifference] = []
    for difference in differences:
        if difference.change is not Change.UNCHANGED or not difference.old_path or not difference.new_path:
            continue
        old_chinese = difference.old_path.with_name("Schinese.dat")
        new_chinese = difference.new_path.with_name("Schinese.dat")
        if not old_chinese.is_file() or new_chinese.exists():
            continue
        try:
            if compare_files(difference.old_path, difference.new_path).change is not Change.UNCHANGED:
                continue
            english = read_dat(difference.new_path)
            chinese = read_dat(old_chinese)
        except (OSError, ValueError):
            continue
        if english.duplicate_keys or chinese.duplicate_keys:
            continue
        if set(english.by_key()) != set(chinese.by_key()):
            continue
        if not include_untranslated_placeholder and not _has_real_translation(english, chinese):
            continue
        candidates.append(difference)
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
    if compare_files(difference.old_path, difference.new_path).change is not Change.UNCHANGED:
        raise ValueError("新旧版 English.dat 内容有变化，不能直接复制旧译。")
    source = difference.old_path.with_name("Schinese.dat")
    target = difference.new_path.with_name("Schinese.dat")
    if not source.is_file():
        raise ValueError("旧版目录中没有 Schinese.dat。")
    english = read_dat(difference.new_path)
    chinese = read_dat(source)
    if english.duplicate_keys or chinese.duplicate_keys:
        raise ValueError("文件含重复键，请先人工核对。")
    if not allow_placeholder and not _has_real_translation(english, chinese):
        raise ValueError("旧版 Schinese.dat 仅含未翻译的英文原文，已跳过复制。")
    if target.exists() and not overwrite:
        raise FileExistsError(f"新版已存在 Schinese.dat：{target}")

    data = source.read_bytes()
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile("wb", dir=target.parent, suffix=".tmp", delete=False) as output:
            temporary = output.name
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
        if target.exists():
            if not overwrite:
                raise FileExistsError(f"新版已存在 Schinese.dat：{target}")
            backup_file(target)
        os.replace(temporary, target)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    return target
