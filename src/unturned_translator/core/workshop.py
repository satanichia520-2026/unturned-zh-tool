"""Workshop scanning, translation status inspection, and safe Schinese cleanup."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from enum import StrEnum
import os
from pathlib import Path
import shutil
import tempfile
from typing import TYPE_CHECKING, Callable
import zipfile

from . import _SKIP_DIRS, OperationCancelled, fast_find_files
from .dat import read_dat

if TYPE_CHECKING:
    from .map_locations import MapNodeFileInfo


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


_UNSET_PATH = object()


def inspect_workshop_file(
    source: Path,
    relative_path: Path,
    *,
    chinese_path: Path | None | object = _UNSET_PATH,
) -> WorkshopEntry:
    """Classify one English.dat and its sibling Schinese.dat without modifying files."""
    source = Path(source)
    if chinese_path is _UNSET_PATH:
        zh_file = source.with_name("Schinese.dat")
        has_zh = zh_file.is_file()
    else:
        zh_file = chinese_path  # type: ignore[assignment]
        has_zh = zh_file is not None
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

    if not has_zh or zh_file is None:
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
        chinese = read_dat(zh_file)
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


def _fast_find_english_pairs(
    root: Path,
    *,
    cancel_check: Callable[[], bool] | None = None,
) -> list[tuple[Path, Path | None]]:
    """Single-pass os.scandir finding all English.dat together with any sibling Schinese.dat."""
    base = Path(root)
    if not base.is_dir():
        raise ValueError(f"文件夹不存在：{base}")

    pairs: list[tuple[Path, Path | None]] = []
    stack: list[str] = [str(base)]
    visited_dirs = 0

    while stack:
        if cancel_check is not None and (visited_dirs & 31) == 0 and cancel_check():
            raise OperationCancelled("已取消扫描")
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
            pairs.append((en_path, zh_path))

    pairs.sort(key=lambda pair: str(pair[0]).lower())
    return pairs


def scan_workshop_entries(
    root: Path,
    *,
    progress_cb: Callable[[int, int, str], None] | None = None,
    cancel_check: Callable[[], bool] | None = None,
) -> list[WorkshopEntry]:
    """Scan all English.dat files under root and inspect their translation statuses."""
    root = Path(root)
    if not root.is_dir():
        raise ValueError(f"文件夹不存在：{root}")
    if progress_cb is not None:
        progress_cb(0, 0, "正在遍历目录查找 English.dat…")
    pairs = _fast_find_english_pairs(root, cancel_check=cancel_check)
    total = len(pairs)
    if total == 0:
        return []

    if total < 48:
        entries: list[WorkshopEntry] = []
        for idx, (source, zh_path) in enumerate(pairs, 1):
            if cancel_check is not None and (idx & 15) == 0 and cancel_check():
                raise OperationCancelled("已取消扫描")
            entries.append(inspect_workshop_file(source, source.relative_to(root), chinese_path=zh_path))
            if progress_cb is not None and (idx == total or idx % 20 == 0):
                progress_cb(idx, total, f"正在解析翻译状态：{idx} / {total}")
        return entries

    # Parallel small-file reading significantly improves cold NTFS / AV-scanned throughput on Windows
    workers = min(8, max(2, os.cpu_count() or 4))
    chunk_size = 32
    chunks = [pairs[i : i + chunk_size] for i in range(0, total, chunk_size)]
    ordered_chunks: list[list[WorkshopEntry] | None] = [None] * len(chunks)

    def _process_chunk(chunk_idx: int, chunk: list[tuple[Path, Path | None]]) -> tuple[int, list[WorkshopEntry]]:
        out: list[WorkshopEntry] = []
        for i, (src, zh) in enumerate(chunk):
            if cancel_check is not None and (i & 7) == 0 and cancel_check():
                raise OperationCancelled("已取消扫描")
            out.append(inspect_workshop_file(src, src.relative_to(root), chinese_path=zh))
        return chunk_idx, out

    done = 0
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(_process_chunk, idx, ch) for idx, ch in enumerate(chunks)]
        for fut in as_completed(futures):
            if cancel_check is not None and cancel_check():
                for pending in futures:
                    pending.cancel()
                raise OperationCancelled("已取消扫描")
            cidx, res = fut.result()
            ordered_chunks[cidx] = res
            done += len(res)
            if progress_cb is not None:
                progress_cb(done, total, f"正在解析翻译状态：{done} / {total}")

    entries = []
    for part in ordered_chunks:
        if part:
            entries.extend(part)
    return entries


def find_schinese_files(
    root: Path,
    *,
    cancel_check: Callable[[], bool] | None = None,
) -> list[Path]:
    """Find all Schinese.dat files under root (including orphan ones without English.dat)."""
    return fast_find_files(Path(root), "schinese.dat", cancel_check=cancel_check)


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


@dataclass(frozen=True, slots=True)
class SchineseExportItem:
    source: Path
    relative_path: Path
    size_bytes: int
    is_orphan: bool = False
    is_placeholder: bool = False


@dataclass(frozen=True, slots=True)
class SchineseExportCollection:
    items: tuple[SchineseExportItem, ...]
    skipped_placeholders: int = 0
    skipped_orphans: int = 0

    @property
    def total_bytes(self) -> int:
        return sum(item.size_bytes for item in self.items)


@dataclass(frozen=True, slots=True)
class SchineseExportResult:
    output_path: Path
    mode: str
    created_count: int
    overwritten_count: int
    skipped_existing_count: int
    total_bytes: int
    map_node_count: int = 0
    errors: tuple[tuple[Path, str], ...] = ()

    @property
    def exported_count(self) -> int:
        return self.created_count + self.overwritten_count


def _find_sibling_case_insensitive(folder: Path, filename_lower: str) -> Path | None:
    preferred = folder / ("English.dat" if filename_lower == "english.dat" else "Schinese.dat")
    if preferred.is_file():
        return preferred
    try:
        for child in folder.iterdir():
            if child.is_file() and child.name.lower() == filename_lower:
                return child
    except OSError:
        return None
    return None


def collect_schinese_export_items(
    source_root: Path,
    *,
    scope: str = "all",
    subfolder: Path | None = None,
    entries: list[WorkshopEntry] | None = None,
    entry_status_by_source: dict[Path, TranslationStatus] | None = None,
    skip_placeholders: bool = True,
    include_orphans: bool = True,
) -> SchineseExportCollection:
    """Collect Schinese.dat files to export while preserving paths relative to source_root."""
    root = Path(source_root)
    if not root.is_dir():
        raise ValueError(f"源父文件夹不存在：{root}")
    root_resolved = root.resolve()

    status_map: dict[Path, TranslationStatus] = {}
    if entry_status_by_source:
        for eng_path, status in entry_status_by_source.items():
            status_map[Path(eng_path).resolve()] = status

    candidates: list[tuple[Path, Path | None, TranslationStatus | None]] = []
    seen: set[Path] = set()

    if scope == "entries":
        for entry in entries or []:
            zh_path = _find_sibling_case_insensitive(entry.source.parent, "schinese.dat")
            if zh_path is None:
                continue
            zh_resolved = zh_path.resolve()
            try:
                zh_resolved.relative_to(root_resolved)
            except ValueError:
                continue
            if zh_resolved in seen:
                continue
            seen.add(zh_resolved)
            candidates.append((zh_resolved, entry.source.resolve(), entry.status))
    elif scope in {"all", "subfolder"}:
        scan_dir = root_resolved
        if scope == "subfolder" and subfolder is not None and subfolder != Path("."):
            if subfolder.is_absolute() or ".." in subfolder.parts:
                raise ValueError(f"非法子目录路径：{subfolder}")
            scan_dir = (root_resolved / subfolder).resolve()
            try:
                scan_dir.relative_to(root_resolved)
            except ValueError as exc:
                raise ValueError(f"子目录超出父文件夹范围：{subfolder}") from exc
        for zh_path in find_schinese_files(scan_dir):
            zh_resolved = zh_path.resolve()
            if zh_resolved in seen:
                continue
            seen.add(zh_resolved)
            english_path = _find_sibling_case_insensitive(zh_resolved.parent, "english.dat")
            eng_resolved = english_path.resolve() if english_path is not None else None
            candidates.append((zh_resolved, eng_resolved, status_map.get(eng_resolved) if eng_resolved else None))
    else:
        raise ValueError(f"不支持的导出范围：{scope}")

    items: list[SchineseExportItem] = []
    skipped_placeholders = 0
    skipped_orphans = 0

    for zh_resolved, eng_resolved, known_status in candidates:
        is_orphan = eng_resolved is None
        if is_orphan and not include_orphans:
            skipped_orphans += 1
            continue

        is_placeholder = False
        if not is_orphan:
            status = known_status
            if status is None:
                eng_rel = eng_resolved.relative_to(root_resolved)
                status = inspect_workshop_file(eng_resolved, eng_rel).status
            is_placeholder = status is TranslationStatus.UNTRANSLATED_PLACEHOLDER
            if skip_placeholders and is_placeholder:
                skipped_placeholders += 1
                continue

        rel_path = zh_resolved.relative_to(root_resolved)
        try:
            size_bytes = zh_resolved.stat().st_size
        except OSError:
            size_bytes = 0
        items.append(
            SchineseExportItem(
                source=zh_resolved,
                relative_path=rel_path,
                size_bytes=size_bytes,
                is_orphan=is_orphan,
                is_placeholder=is_placeholder,
            )
        )

    items.sort(key=lambda item: str(item.relative_path).lower())
    return SchineseExportCollection(
        items=tuple(items),
        skipped_placeholders=skipped_placeholders,
        skipped_orphans=skipped_orphans,
    )


def _is_allowed_map_node_file(path: Path) -> bool:
    name_lower = path.name.lower()
    if name_lower == "level.hierarchy":
        return True
    if name_lower == "nodes.dat" and path.parent.name.lower() == "environment":
        return True
    return False


def export_schinese_pack(
    source_root: Path,
    items: list[SchineseExportItem] | tuple[SchineseExportItem, ...],
    destination: Path,
    *,
    extra_map_files: list[MapNodeFileInfo] | tuple[MapNodeFileInfo, ...] = (),
    mode: str = "folder",
    wrap_with_root_name: bool = True,
    overwrite: bool = True,
) -> SchineseExportResult:
    """Export Schinese.dat files (and optional opted-in map node files) preserving directory structure."""
    if mode not in {"folder", "zip"}:
        raise ValueError(f"不支持的导出模式：{mode}")
    if not items and not extra_map_files:
        raise ValueError("没有可导出的 Schinese.dat 或地图节点文件。")

    src_root = Path(source_root).resolve()
    if not src_root.is_dir():
        raise ValueError(f"源父文件夹不存在：{source_root}")

    validated: list[tuple[Path, Path, bool]] = []
    seen_sources: set[Path] = set()

    for item in items:
        src_file = Path(item.source).resolve()
        if src_file.name.lower() != "schinese.dat":
            raise ValueError(f"安全拦截：仅允许导出 Schinese.dat 文件（收到 {item.source.name}）。")
        try:
            src_file.relative_to(src_root)
        except ValueError as exc:
            raise ValueError(f"安全拦截：源文件超出父文件夹范围：{item.source}") from exc
        if item.relative_path.is_absolute() or ".." in item.relative_path.parts:
            raise ValueError(f"安全拦截：非法的相对路径：{item.relative_path}")
        if not src_file.is_file() or src_file in seen_sources:
            continue
        seen_sources.add(src_file)
        validated.append((src_file, item.relative_path, False))

    for mf in extra_map_files:
        src_file = Path(mf.source).resolve()
        if not _is_allowed_map_node_file(src_file):
            raise ValueError(
                f"安全拦截：附带地图节点仅允许 Level.hierarchy 或 Environment/Nodes.dat（收到 {mf.source.name}）。"
            )
        try:
            src_file.relative_to(src_root)
        except ValueError as exc:
            raise ValueError(f"安全拦截：地图节点文件超出父文件夹范围：{mf.source}") from exc
        if mf.relative_path.is_absolute() or ".." in mf.relative_path.parts:
            raise ValueError(f"安全拦截：非法的地图节点相对路径：{mf.relative_path}")
        if not src_file.is_file() or src_file in seen_sources:
            continue
        seen_sources.add(src_file)
        validated.append((src_file, mf.relative_path, True))

    if not validated:
        raise ValueError("没有可导出的有效文件。")

    root_folder_name = src_root.name or "Schinese_Pack"

    if mode == "folder":
        dest_base = Path(destination)
        target_root = (dest_base / root_folder_name) if wrap_with_root_name else dest_base
        target_resolved = target_root.resolve()
        if target_resolved == src_root or src_root in target_resolved.parents:
            raise ValueError("导出目标目录不能是源父文件夹本身或其子目录，请另选外部目录。")
        if target_root.exists() and not target_root.is_dir():
            raise ValueError(f"目标路径不是文件夹：{target_root}")

        target_root.mkdir(parents=True, exist_ok=True)
        created = 0
        overwritten = 0
        skipped_existing = 0
        map_node_written = 0
        total_bytes = 0
        errors: list[tuple[Path, str]] = []

        for src_file, rel_path, is_map_node in validated:
            dest_file = target_root / rel_path
            try:
                dest_resolved = dest_file.resolve()
                dest_resolved.relative_to(target_resolved)
                if dest_resolved == src_file:
                    raise ValueError("安全拦截：目标文件与源文件相同。")
                existed = dest_file.exists()
                if existed and not overwrite:
                    skipped_existing += 1
                    continue
                dest_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src_file, dest_file)
                if existed:
                    overwritten += 1
                else:
                    created += 1
                if is_map_node:
                    map_node_written += 1
                total_bytes += src_file.stat().st_size
            except (OSError, ValueError) as exc:
                errors.append((rel_path, str(exc)))

        return SchineseExportResult(
            output_path=target_root,
            mode="folder",
            created_count=created,
            overwritten_count=overwritten,
            skipped_existing_count=skipped_existing,
            total_bytes=total_bytes,
            map_node_count=map_node_written,
            errors=tuple(errors),
        )

    # mode == "zip"
    zip_path = Path(destination)
    if zip_path.suffix.lower() != ".zip":
        zip_path = zip_path.with_suffix(".zip")
    if zip_path.exists() and not overwrite:
        raise FileExistsError(f"目标压缩包已存在：{zip_path}")
    zip_path.parent.mkdir(parents=True, exist_ok=True)

    created = 0
    map_node_written = 0
    total_bytes = 0
    temporary: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=zip_path.parent,
            suffix=".tmp",
            delete=False,
        ) as tmp_file:
            temporary = tmp_file.name
        with zipfile.ZipFile(temporary, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            for src_file, rel_path, is_map_node in validated:
                arc_rel = (Path(root_folder_name) / rel_path) if wrap_with_root_name else rel_path
                zf.write(src_file, arcname=arc_rel.as_posix())
                created += 1
                if is_map_node:
                    map_node_written += 1
                total_bytes += src_file.stat().st_size
        os.replace(temporary, zip_path)
    finally:
        if temporary and os.path.exists(temporary):
            os.unlink(temporary)

    return SchineseExportResult(
        output_path=zip_path,
        mode="zip",
        created_count=created,
        overwritten_count=0,
        skipped_existing_count=0,
        total_bytes=total_bytes,
        map_node_count=map_node_written,
    )
