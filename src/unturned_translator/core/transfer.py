"""Deep Localization Transfer module: shared extraction, validation, planning, and writeback.

Format codecs (`.xlsx` in `excel.py` and grouped `.json` in `json_io.py`) act as thin adapters
over this module so filtering, `KeyChange` semantics, single-line `<br>` validation, path
confinement, token verification, and atomic `Schinese.dat` persistence live in exactly one place.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .comparison import FileDifference, KeyChange, compare_keys
from .dat import read_dat
from .export import required_tokens, save_schinese
from .icons import item_id_for_localization
from .workshop import WorkshopEntry


@dataclass(frozen=True, slots=True)
class TransferRow:
    """One extracted translatable key ready to be serialized by any Transfer Package adapter."""

    relative_path: str
    folder: str
    key: str
    item_id: str
    english: str
    chinese: str
    entry_status: str
    old_english: str
    old_chinese: str
    is_placeholder: bool
    is_translated: bool


@dataclass(frozen=True, slots=True)
class TransferFileGroup:
    """All extracted TransferRow items belonging to one English.dat Localization Entry."""

    relative_path: str
    item_id: str | None
    rows: tuple[TransferRow, ...]


@dataclass(frozen=True, slots=True)
class TransferUpdate:
    """One raw translation update parsed from an imported Transfer Package."""

    location_label: str
    relative_path_raw: str
    key_raw: str
    zh_raw: str


@dataclass(frozen=True, slots=True)
class FileImportPlan:
    source: Path
    relative_path: Path
    existing_target: bool
    merged_translations: dict[str, str]
    updated_key_count: int
    total_translated_count: int


@dataclass(frozen=True, slots=True)
class ExcelImportPlan:
    """Validated dry-run Transfer Plan (kept under ExcelImportPlan name + TransferPlan alias)."""

    xlsx_path: Path
    file_plans: tuple[FileImportPlan, ...]
    skipped_blank_rows: int
    unchanged_rows: int
    errors: tuple[str, ...]

    @property
    def source_path(self) -> Path:
        return self.xlsx_path


FileTransferPlan = FileImportPlan
TransferPlan = ExcelImportPlan


def extract_transfer_groups(
    entries: Sequence[WorkshopEntry],
    *,
    row_filter: str = "all",  # "all" | "untranslated" | "translated" | "changed_or_added"
    review_differences: dict[Path, FileDifference] | None = None,
    include_item_id: bool = False,
) -> tuple[list[TransferFileGroup], list[str]]:
    """Extract filtered localization rows grouped by English.dat file.

    Returns ``(groups, skipped_files)``. Enforces consistent placeholder detection,
    ``KeyChange.CHANGED`` / ``KeyChange.ADDED`` semantics, and duplicate-key safety across
    both Excel and JSON exports.
    """
    groups: list[TransferFileGroup] = []
    skipped: list[str] = []
    review_map = review_differences or {}

    for item in entries:
        try:
            english = read_dat(item.source)
            if english.duplicate_keys:
                raise ValueError(f"英文含重复键：{english.duplicate_key_details()}")
            zh_path = item.source.with_name("Schinese.dat")
            chinese = read_dat(zh_path) if zh_path.is_file() else None
            if chinese and chinese.duplicate_keys:
                raise ValueError(f"中文含重复键：{chinese.duplicate_key_details()}")
        except (OSError, ValueError) as exc:
            skipped.append(f"{item.relative_path}: {exc}")
            continue

        zh_by_key = chinese.by_key() if chinese else {}
        key_diffs: dict[str, object] = {}
        diff = review_map.get(item.source)
        if diff is not None:
            try:
                key_diffs = {k.key.casefold(): k for k in compare_keys(diff.old_path, diff.new_path)}
            except (OSError, ValueError):
                key_diffs = {}

        raw_item_id = item_id_for_localization(item.source) if include_item_id else None
        item_id_str = str(raw_item_id) if raw_item_id is not None else ""
        folder_str = str(item.relative_path.parent)
        rel_str = item.relative_path.as_posix()

        file_rows: list[TransferRow] = []
        for entry in english.entries:
            en_val = entry.value
            if not en_val.strip():
                continue
            folded = entry.key.casefold()
            zh_entry = zh_by_key.get(folded)
            zh_val = zh_entry.value if zh_entry else ""
            is_placeholder = bool(zh_val.strip() and zh_val.strip() == en_val.strip())
            is_translated = bool(zh_val.strip()) and not is_placeholder
            kdiff = key_diffs.get(folded)

            if row_filter == "untranslated" and is_translated:
                continue
            if row_filter == "translated" and not is_translated:
                continue
            if row_filter == "changed_or_added":
                if kdiff is None or getattr(kdiff, "change", None) not in {KeyChange.CHANGED, KeyChange.ADDED}:
                    continue

            if kdiff is not None and getattr(kdiff, "change", None) in {KeyChange.CHANGED, KeyChange.ADDED}:
                entry_status = str(getattr(kdiff, "change"))
            elif is_translated:
                entry_status = "已翻译"
            elif is_placeholder:
                entry_status = "未翻译（英文占位）"
            else:
                entry_status = "未翻译"

            file_rows.append(
                TransferRow(
                    relative_path=rel_str,
                    folder=folder_str,
                    key=entry.key,
                    item_id=item_id_str,
                    english=en_val,
                    chinese=zh_val if is_translated else "",
                    entry_status=entry_status,
                    old_english=(getattr(kdiff, "old_english", "") or "") if kdiff is not None else "",
                    old_chinese=(getattr(kdiff, "old_chinese", "") or "") if kdiff is not None else "",
                    is_placeholder=is_placeholder,
                    is_translated=is_translated,
                )
            )

        if file_rows:
            groups.append(
                TransferFileGroup(
                    relative_path=rel_str,
                    item_id=item_id_str or None,
                    rows=tuple(file_rows),
                )
            )

    return groups, skipped


def build_transfer_plan(
    root: Path,
    source_path: Path,
    updates: Sequence[TransferUpdate],
    *,
    pre_errors: Sequence[str] = (),
    overwrite_existing_values: bool = True,
) -> TransferPlan:
    """Validate raw TransferUpdate items and compute per-file Schinese.dat merge plans."""
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"父文件夹不存在：{root}")

    grouped: dict[Path, list[tuple[str, str, str]]] = {}
    errors: list[str] = list(pre_errors)
    skipped_blank = 0

    for item in updates:
        if not item.zh_raw.strip():
            skipped_blank += 1
            continue
        if "\n" in item.zh_raw or "\r" in item.zh_raw:
            errors.append(
                f"{item.location_label}（{item.relative_path_raw} / {item.key_raw}）："
                f"译文包含真实换行符，Unturned 必须使用 <br> 换行。"
            )
            continue
        zh_clean = item.zh_raw.strip()
        rel_raw = item.relative_path_raw.strip()
        key_raw = item.key_raw.strip()
        if not rel_raw or not key_raw:
            errors.append(f"{item.location_label}：缺少相对路径或键名。")
            continue
        rel_path = Path(rel_raw.replace("\\", "/"))
        if rel_path.is_absolute():
            errors.append(f"{item.location_label}：不允许绝对路径（{rel_raw}）。")
            continue
        try:
            target_en = (root / rel_path).resolve()
            target_en.relative_to(root)
        except ValueError:
            errors.append(f"{item.location_label}：路径越界（{rel_raw}）。")
            continue
        if target_en.name.lower() != "english.dat" or not target_en.is_file():
            errors.append(f"{item.location_label}：找不到对应 English.dat（{rel_raw}）。")
            continue
        grouped.setdefault(target_en, []).append((item.location_label, key_raw, zh_clean))

    file_plans: list[FileImportPlan] = []
    unchanged_rows = 0

    for source, file_updates in sorted(grouped.items(), key=lambda pair: str(pair[0]).lower()):
        rel = source.relative_to(root)
        try:
            english = read_dat(source)
            if english.duplicate_keys:
                raise ValueError(f"英文文件含重复键：{english.duplicate_key_details()}")
            zh_path = source.with_name("Schinese.dat")
            existing_zh = read_dat(zh_path) if zh_path.is_file() else None
            if existing_zh and existing_zh.duplicate_keys:
                raise ValueError(f"现有中文文件含重复键：{existing_zh.duplicate_key_details()}")
        except (OSError, ValueError) as exc:
            errors.append(f"{rel}: {exc}")
            continue

        en_map = english.by_key()
        existing_map = existing_zh.by_key() if existing_zh else {}
        merged: dict[str, str] = {}
        for entry in english.entries:
            folded = entry.key.casefold()
            existing_entry = existing_map.get(folded)
            merged[folded] = existing_entry.value if (existing_entry and existing_entry.value.strip()) else ""

        updated_keys = 0
        for label, key_raw, zh_val in file_updates:
            folded = key_raw.casefold()
            en_entry = en_map.get(folded)
            if en_entry is None:
                errors.append(f"{label}（{rel}）：键 {key_raw} 不存在于 English.dat。")
                continue
            exp_tokens = required_tokens(en_entry.value)
            act_tokens = required_tokens(zh_val)
            if exp_tokens != act_tokens:
                exp_txt = "、".join(exp_tokens) if exp_tokens else "无"
                act_txt = "、".join(act_tokens) if act_tokens else "无"
                errors.append(
                    f"{label}（{rel} / {key_raw}）：占位符或格式标记不一致（原文：{exp_txt}；译文：{act_txt}）。"
                )
                continue
            current_val = merged.get(folded, "")
            has_real_existing = bool(current_val.strip() and current_val.strip() != en_entry.value.strip())
            if has_real_existing and not overwrite_existing_values:
                unchanged_rows += 1
                continue
            if current_val == zh_val:
                unchanged_rows += 1
                continue
            merged[folded] = zh_val
            updated_keys += 1

        if updated_keys > 0:
            translated_count = sum(
                1 for e in english.entries if e.value.strip() and merged.get(e.key.casefold(), "").strip()
            )
            file_plans.append(
                FileImportPlan(
                    source=source,
                    relative_path=rel,
                    existing_target=zh_path.is_file(),
                    merged_translations=merged,
                    updated_key_count=updated_keys,
                    total_translated_count=translated_count,
                )
            )

    return ExcelImportPlan(
        xlsx_path=Path(source_path),
        file_plans=tuple(file_plans),
        skipped_blank_rows=skipped_blank,
        unchanged_rows=unchanged_rows,
        errors=tuple(errors),
    )


def apply_transfer_plan(plan: TransferPlan) -> tuple[int, list[tuple[Path, str]]]:
    """Execute a validated TransferPlan, writing Schinese.dat atomically with backup on overwrite."""
    written = 0
    failed: list[tuple[Path, str]] = []
    for item in plan.file_plans:
        try:
            save_schinese(
                item.source,
                item.merged_translations,
                allow_partial=True,
                overwrite=True,
                keep_extra_keys=True,
            )
            written += 1
        except (OSError, ValueError) as exc:
            failed.append((item.relative_path, str(exc)))
    return written, failed
