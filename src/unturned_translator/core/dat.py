"""Read Unturned localization DAT files without modifying their bytes."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


_ENTRY = re.compile(r'^\s*(?:"((?:\\.|[^"\\])*)"|(\S+))(?:[ \t]+(.*))?$')
_QUOTED_VALUE = re.compile(r'^"((?:\\.|[^"\\])*)"(?:[ \t]*(?://.*)?)?$')


@dataclass(frozen=True, slots=True)
class DatEntry:
    key: str
    value: str
    line_number: int


@dataclass(frozen=True, slots=True)
class DatDocument:
    path: Path
    entries: tuple[DatEntry, ...]
    duplicate_keys: tuple[str, ...]
    has_bom: bool
    newline: str | None

    def by_key(self) -> dict[str, DatEntry]:
        return {entry.key.casefold(): entry for entry in self.entries}


def _unescape(text: str) -> str:
    return text.replace(r'\"', '"').replace(r'\\', '\\')


def read_dat(path: Path) -> DatDocument:
    """Read flat localization entries; asset metadata is outside this reader's scope."""
    path = Path(path)
    data = path.read_bytes()
    has_bom = data.startswith(b"\xef\xbb\xbf")
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(f"不是有效的 UTF-8 文件：{path}") from exc
    newline = "\r\n" if "\r\n" in content else "\n" if "\n" in content else None
    entries: list[DatEntry] = []
    duplicates: list[str] = []
    seen: set[str] = set()
    for line_number, line in enumerate(content.splitlines(), start=1):
        lstripped = line.lstrip(" \t")
        if not lstripped or lstripped.startswith("//"):
            continue
        if lstripped[0] != '"':
            sp = lstripped.find(" ")
            tb = lstripped.find("\t")
            if sp == -1 and tb == -1:
                key = lstripped.rstrip()
                value = ""
            else:
                sep = sp if (tb == -1 or (sp != -1 and sp < tb)) else tb
                key = lstripped[:sep]
                value = lstripped[sep:].lstrip(" \t")
        else:
            match = _ENTRY.fullmatch(line)
            if match is None:
                raise ValueError(f"无法识别的定位行：{path}:{line_number}")
            key = _unescape(match.group(1)) if match.group(1) is not None else match.group(2)
            value = match.group(3) or ""
        if value and value[0] == '"':
            quoted = _QUOTED_VALUE.fullmatch(value)
            if quoted is not None:
                value = _unescape(quoted.group(1))
        folded = key.casefold()
        if folded in seen:
            duplicates.append(key)
        seen.add(folded)
        entries.append(DatEntry(key, value, line_number))
    return DatDocument(path, tuple(entries), tuple(duplicates), has_bom, newline)
