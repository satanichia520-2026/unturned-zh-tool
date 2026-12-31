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

    def duplicate_key_details(self) -> str:
        """Format duplicate keys together with their exact line numbers for quick fixing."""
        if not self.duplicate_keys:
            return ""
        lines_by_key: dict[str, list[int]] = {}
        display_name: dict[str, str] = {}
        for entry in self.entries:
            folded = entry.key.casefold()
            lines_by_key.setdefault(folded, []).append(entry.line_number)
            display_name.setdefault(folded, entry.key)
        parts: list[str] = []
        seen: set[str] = set()
        for dup in self.duplicate_keys:
            folded = dup.casefold()
            if folded in seen:
                continue
            seen.add(folded)
            line_nums = "、".join(str(n) for n in lines_by_key.get(folded, []))
            parts.append(f"{display_name.get(folded, dup)}（第 {line_nums} 行）")
        return "；".join(parts)


def unescape_dat_text(text: str) -> str:
    """Unescape quotes and backslashes inside quoted Unturned DAT tokens."""
    return text.replace(r'\"', '"').replace(r'\\', '\\')


def extract_dat_line_key(line: str) -> str | None:
    """Return the localization key declared on a single DAT line, or None for blanks/comments."""
    stripped = line.strip()
    if not stripped or stripped.startswith("//"):
        return None
    match = _ENTRY.fullmatch(line)
    if match is None:
        return None
    return unescape_dat_text(match.group(1)) if match.group(1) is not None else match.group(2)


_unescape = unescape_dat_text


def parse_dat_bytes(path: Path, data: bytes) -> DatDocument:
    """Parse raw UTF-8 DAT bytes into a DatDocument without re-reading disk."""
    path = Path(path)
    has_bom = data.startswith(b"\xef\xbb\xbf")
    try:
        content = data.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        raise ValueError(
            f"不是有效的 UTF-8 文件：{path}（字节偏移 {exc.start} 处无法按 UTF-8 解码，请另存为 UTF-8 后重试）"
        ) from exc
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
                snippet = line.strip()[:80]
                raise ValueError(f"无法识别的定位行：{path} 第 {line_number} 行（内容：{snippet}）")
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


def read_dat(path: Path) -> DatDocument:
    """Read flat localization entries; asset metadata is outside this reader's scope."""
    path = Path(path)
    return parse_dat_bytes(path, path.read_bytes())
