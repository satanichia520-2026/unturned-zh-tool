"""Validated Schinese.dat saving with partial-translation support, <br> allowance, and backup."""

from __future__ import annotations

import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .dat import DatEntry, read_dat


_TOKENS = re.compile(
    r"\{\d+\}"
    r"|</?(?:color(?:\s*=\s*[^<>]+)?|size(?:\s*=\s*[^<>]+)?|b|i|u|s|sub|sup|mark(?:\s*=\s*[^<>]+)?|align(?:\s*=\s*[^<>]+)?|material(?:\s*=\s*[^<>]+)?|quad(?:\s+[^<>]+)?|sprite(?:\s*=\s*[^<>]+|\s+[^<>]+)?|pause|name_npc|name_char|location)>",
    re.IGNORECASE,
)
_BR_TAG = re.compile(r"^<br\s*/?>$", re.IGNORECASE)


def required_tokens(text: str) -> list[str]:
    """Return Unturned/Unity formatting & placeholder tokens that must match, excluding layout <br> tags."""
    out: list[str] = []
    for token in _TOKENS.findall(text):
        if _BR_TAG.fullmatch(token):
            continue
        out.append(token.lower() if token.startswith("<") else token)
    return sorted(out)


def format_token_mismatch(key: str, expected: list[str], actual: list[str]) -> str:
    """Format a clear plain-text explanation of placeholder/tag mismatches."""
    exp_txt = "、".join(expected) if expected else "（无）"
    act_txt = "、".join(actual) if actual else "（无）"
    return (
        f"占位符或格式标记不一致（允许自由使用 <br>）：{key}\n"
        f"英文原文包含：{exp_txt}\n"
        f"当前译文包含：{act_txt}"
    )


def format_dat_entry(key: str, value: str) -> str:
    if any(character.isspace() for character in key) or '"' in key:
        key = '"' + key.replace("\\", "\\\\").replace('"', '\\"') + '"'
    if not value:
        return key
    if value.startswith('"') or value != value.strip():
        value = '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return f"{key} {value}"


def backup_file(target: Path) -> Path:
    """Create a non-destructive .bak backup alongside target before overwriting."""
    backup = target.with_name(target.name + ".bak")
    number = 1
    while backup.exists():
        backup = target.with_name(target.name + f".bak{number}")
        number += 1
    shutil.copy2(target, backup)
    return backup


@dataclass(frozen=True, slots=True)
class SavePreview:
    destination: Path
    total_english_keys: int
    translated_keys: int
    untranslated_keys: int
    existing: bool
    extra_chinese_keys: tuple[str, ...]

    @property
    def is_partial(self) -> bool:
        return self.untranslated_keys > 0


def preview_save(
    source: Path,
    translations: dict[str, str],
    *,
    allow_partial: bool = True,
) -> SavePreview:
    source = Path(source)
    if source.name.lower() != "english.dat":
        raise ValueError("保存源必须是 English.dat。")
    english = read_dat(source)
    if english.duplicate_keys:
        raise ValueError(f"英文文件含重复键，须先人工处理：{english.duplicate_key_details()}")

    expected = set(english.by_key())
    unknown = set(translations) - expected
    if unknown:
        raise ValueError(f"存在不属于当前 English.dat 的键：{', '.join(sorted(unknown))}")

    translated = 0
    untranslated = 0
    for entry in english.entries:
        folded = entry.key.casefold()
        value = translations.get(folded, "")
        if not isinstance(value, str) or "\n" in value or "\r" in value:
            raise ValueError(f"译文必须是单行文本（请将回车换行改为 <br>）：{entry.key}（第 {entry.line_number} 行）")
        if not entry.value:
            continue
        if not value.strip():
            untranslated += 1
            if not allow_partial:
                raise ValueError(f"尚未翻译：{entry.key}（第 {entry.line_number} 行）")
            continue
        expected_tokens = required_tokens(entry.value)
        actual_tokens = required_tokens(value)
        if expected_tokens != actual_tokens:
            raise ValueError(format_token_mismatch(f"{entry.key}（第 {entry.line_number} 行）", expected_tokens, actual_tokens))
        translated += 1

    if translated == 0 and any(entry.value for entry in english.entries):
        raise ValueError("至少需要填写一条中文译文后才能保存 Schinese.dat。")

    target = source.with_name("Schinese.dat")
    extras: tuple[str, ...] = ()
    if target.is_file():
        existing_doc = read_dat(target)
        if existing_doc.duplicate_keys:
            raise ValueError(f"现有 Schinese.dat 含重复键，须先人工处理：{existing_doc.duplicate_key_details()}")
        extras = tuple(entry.key for entry in existing_doc.entries if entry.key.casefold() not in expected)

    return SavePreview(
        destination=target,
        total_english_keys=len(english.entries),
        translated_keys=translated,
        untranslated_keys=untranslated,
        existing=target.exists(),
        extra_chinese_keys=extras,
    )


def save_schinese(
    source: Path,
    translations: dict[str, str],
    *,
    allow_partial: bool = True,
    overwrite: bool = True,
    keep_extra_keys: bool = True,
) -> SavePreview:
    """Atomically write Schinese.dat (partial-safe Plan A) with .bak backup before overwrite."""
    preview = preview_save(source, translations, allow_partial=allow_partial)
    if preview.existing and not overwrite:
        raise FileExistsError(f"目标已存在：{preview.destination}")

    english = read_dat(source)
    expected = set(english.by_key())
    extra_entries: list[DatEntry] = []
    if preview.existing and keep_extra_keys and preview.destination.is_file():
        existing_doc = read_dat(preview.destination)
        extra_entries = [entry for entry in existing_doc.entries if entry.key.casefold() not in expected]

    lines: list[str] = []
    for entry in english.entries:
        value = translations.get(entry.key.casefold(), "")
        if not entry.value:
            lines.append(format_dat_entry(entry.key, value))
        elif value.strip():
            lines.append(format_dat_entry(entry.key, value))
    for extra in extra_entries:
        lines.append(format_dat_entry(extra.key, extra.value))

    newline = english.newline or "\n"
    text = newline.join(lines) + newline
    encoding = "utf-8-sig" if english.has_bom else "utf-8"

    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding=encoding,
            newline="",
            dir=preview.destination.parent,
            suffix=".tmp",
            delete=False,
        ) as output:
            temporary = output.name
            output.write(text)
            output.flush()
            os.fsync(output.fileno())
        if preview.destination.exists():
            if not overwrite:
                raise FileExistsError(f"目标已存在：{preview.destination}")
            backup_file(preview.destination)
        os.replace(temporary, preview.destination)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)
    return preview
