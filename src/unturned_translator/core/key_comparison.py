"""Review source and translation keys for one localization file pair."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path

from .dat import DatDocument, read_dat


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


def _optional_chinese(english_path: Path | None) -> DatDocument | None:
    if english_path is None:
        return None
    target = english_path.with_name("Schinese.dat")
    return read_dat(target) if target.is_file() else None


def compare_keys(old_path: Path | None, new_path: Path | None) -> list[KeyDifference]:
    """Show English changes alongside any old and current Schinese values."""
    old_en = read_dat(old_path) if old_path else None
    new_en = read_dat(new_path) if new_path else None
    old_zh = _optional_chinese(old_path)
    new_zh = _optional_chinese(new_path)
    documents = [doc for doc in (old_en, new_en, old_zh, new_zh) if doc]
    for doc in documents:
        if doc.duplicate_keys:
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
