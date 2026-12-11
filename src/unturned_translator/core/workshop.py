"""Workshop scanning, translation status inspection, and safe Schinese cleanup."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from .dat import read_dat


class TranslationStatus(StrEnum):
    UNTRANSLATED = "未翻译（无中文文件）"
    UNTRANSLATED_PLACEHOLDER = "未翻译（仅英文占位）"
    PARTIAL = "部分翻译"
    TRANSLATED = "已翻译"
    NEEDS_CHECK = "需核对"


@dataclass(frozen=True, slots=True)
class WorkshopEntry:
    source: Path
    relative_path: Path
    status: TranslationStatus
    total_keys: int
    translated_keys: int
    untranslated_keys: int
    has_chinese_file: bool
    issue: str | None = None

    @property
    def is_untranslated(self) -> bool:
        return self.status in {TranslationStatus.UNTRANSLATED, TranslationStatus.UNTRANSLATED_PLACEHOLDER}

    @property
    def progress_text(self) -> str:
        if self.issue:
            return f"异常：{self.issue}"
        return f"{self.translated_keys}/{self.total_keys}"


def inspect_workshop_file(source: Path, relative_path: Path) -> WorkshopEntry:
    """Classify one English.dat and its sibling Schinese.dat without modifying files."""
    source = Path(source)
    chinese_path = source.with_name("Schinese.dat")
    has_zh = chinese_path.is_file()
    try:
        english = read_dat(source)
    except (OSError, ValueError) as exc:
        return WorkshopEntry(source, relative_path, TranslationStatus.NEEDS_CHECK, 0, 0, 0, has_zh, str(exc))

    if english.duplicate_keys:
        return WorkshopEntry(
            source,
            relative_path,
            TranslationStatus.NEEDS_CHECK,
            len(english.entries),
            0,
            len(english.entries),
            has_zh,
            f"英文重复键：{', '.join(english.duplicate_keys)}",
        )

    non_empty_entries = [entry for entry in english.entries if entry.value.strip()]
    total = len(non_empty_entries)

    if not has_zh:
        return WorkshopEntry(
            source,
            relative_path,
            TranslationStatus.TRANSLATED if total == 0 else TranslationStatus.UNTRANSLATED,
            total,
            0,
            total,
            False,
        )

    try:
        chinese = read_dat(chinese_path)
    except (OSError, ValueError) as exc:
        return WorkshopEntry(source, relative_path, TranslationStatus.NEEDS_CHECK, total, 0, total, True, str(exc))

    if chinese.duplicate_keys:
        return WorkshopEntry(
            source,
            relative_path,
            TranslationStatus.NEEDS_CHECK,
            total,
            0,
            total,
            True,
            f"中文重复键：{', '.join(chinese.duplicate_keys)}",
        )

    zh_map = chinese.by_key()
    translated = 0
    same_as_english = 0
    missing_or_empty = 0

    for entry in non_empty_entries:
        zh_entry = zh_map.get(entry.key.casefold())
        if zh_entry is None or not zh_entry.value.strip():
            missing_or_empty += 1
        elif zh_entry.value.strip() == entry.value.strip():
            same_as_english += 1
        else:
            translated += 1

    if total == 0:
        status = TranslationStatus.TRANSLATED
    elif translated == 0 and same_as_english > 0:
        status = TranslationStatus.UNTRANSLATED_PLACEHOLDER
    elif translated == 0:
        status = TranslationStatus.UNTRANSLATED
    elif missing_or_empty == 0 and same_as_english == 0:
        status = TranslationStatus.TRANSLATED
    elif missing_or_empty == 0 and translated > 0:
        # e.g. Name stays "CB-98" while Description is translated in Chinese
        status = TranslationStatus.TRANSLATED
        translated = total
    else:
        status = TranslationStatus.PARTIAL

    return WorkshopEntry(
        source=source,
        relative_path=relative_path,
        status=status,
        total_keys=total,
        translated_keys=translated,
        untranslated_keys=max(0, total - translated),
        has_chinese_file=True,
    )


def scan_workshop_entries(root: Path) -> list[WorkshopEntry]:
    """Scan all English.dat files under root and inspect their translation statuses."""
    root = Path(root)
    if not root.is_dir():
        raise ValueError(f"文件夹不存在：{root}")
    sources = sorted(
        (path for path in root.rglob("*") if path.is_file() and path.name.lower() == "english.dat"),
        key=lambda p: str(p).lower(),
    )
    return [inspect_workshop_file(source, source.relative_to(root)) for source in sources]


def find_schinese_files(root: Path) -> list[Path]:
    """Find all Schinese.dat files under root (including orphan ones without English.dat)."""
    root = Path(root)
    if not root.is_dir():
        raise ValueError(f"文件夹不存在：{root}")
    return sorted(
        (path for path in root.rglob("*") if path.is_file() and path.name.lower() == "schinese.dat"),
        key=lambda p: str(p).lower(),
    )


def delete_schinese_files(paths: list[Path], *, allowed_root: Path) -> tuple[int, list[tuple[Path, str]]]:
    """Delete only Schinese.dat files strictly confined inside allowed_root."""
    root_resolved = Path(allowed_root).resolve()
    deleted = 0
    errors: list[tuple[Path, str]] = []
    for raw_path in paths:
        path = Path(raw_path)
        try:
            resolved = path.resolve()
            if path.name.lower() != "schinese.dat":
                raise ValueError("安全拦截：仅允许删除 Schinese.dat 文件。")
            resolved.relative_to(root_resolved)
            if not resolved.is_file():
                continue
            resolved.unlink()
            deleted += 1
        except (OSError, ValueError) as exc:
            errors.append((path, str(exc)))
    return deleted, errors
