"""AI-friendly grouped JSON (.json) export and validated multi-part import for Unturned localization."""

from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from .comparison import FileDifference
from .dat import read_dat
from .excel import ExcelImportPlan, FileImportPlan, apply_xlsx_import
from .export import required_tokens
from .icons import item_id_for_localization
from .key_comparison import KeyChange, compare_keys
from .workshop import WorkshopEntry

JSON_FORMAT_VERSION = "unturned-zh-grouped-v1"

# Detailed, foolproof instructions embedded at the top of exported JSON files so general-purpose
# chat AIs (e.g. Doubao, Kimi, DeepSeek, ChatGPT, Gemini) do not corrupt structure or Unturned tags.
AI_TRANSLATION_INSTRUCTIONS: dict[str, object] = {
    "role": "你是《Unturned（未转变者）》游戏的专业简体中文本地化译者。",
    "task": (
        "请逐条阅读下方 files 数组中每个文件的 entries，将每条英文原文 (en) 翻译为自然地道的简体中文，"
        "并仅把译文填入对应的 zh 字段。同一个文件内的词条属于同一件物品、NPC 对话或任务，请务必结合上下条语境保持称呼与术语统一。"
    ),
    "strict_rules": [
        "1.【只填 zh 字段】严禁修改、删除或翻译 format、ai_instructions、part、files、path、item_id、entries 以及 entries 下的任何英文键名（如 Name、Description、Message_0、Response_0、Interactability_Text_Line_1）。",
        "2.【严禁改动原文与结构】严禁修改 en 原文，严禁增删任何文件或条目，严禁省略或合并条目，严禁输出“……其余省略”等截断占位内容。",
        "3.【换行必须用 <br>】zh 译文中绝对不能包含真实回车换行符（\\n 或 \\r），如需换行必须使用 <br>（允许按中文阅读习惯自由增加或调整 <br> 的位置）。",
        "4.【严格保留占位符与游戏标签】原文中的数字占位符（如 {0}、{1}）以及游戏富文本/对话标签（如 <color=...>、</color>、<b>、</b>、<i>、</i>、<size=...>、</size>、<pause>、<name_char>、<name_npc>、<location>）必须原样保留并成对闭合；严禁翻译标签名或颜色代码（如 #FF69B4、rare、legendary），严禁把尖括号或花括号改成中文全角符号。",
        "5.【输出必须为合法 JSON】必须保持严格的 UTF-8 JSON 语法：中文引语优先使用中文引号“”，若译文必须出现英文双引号请转义为 \\\"；不要在 JSON 中夹杂注释或尾随逗号。",
        "6.【参考字段说明】若条目中带有 old_en / old_zh（来自版本对照），仅供你参考旧版术语与语气，请勿修改或删除这两个参考字段；若某条 zh 已有准确译文可保持不变或按需润色。",
    ],
    "terminology_tips": [
        "贴合末日生存与射击游戏风格：物品名简练好记，物品描述简洁清晰，NPC 对话与纸条文本自然口语化。",
        "Unturned 社区常见译名约定：Ranger 弹药/武器体系惯译为「俄制」；Horde Beacon 译为「尸潮信标」；枪械型号与弹药口径（如 M4、AK、7.62mm、5.56mm）保留原样。",
        "若原文明显是十六进制密文、莫尔斯电码、外语歌词彩蛋或技术占位符，请保留原样不要强行意译。",
    ],
    "output_requirement": (
        "请直接返回完整的翻译后 JSON（保持相同的根结构与全部 files 条目），以便用户保存后一键导回「未转变者汉化」工具。"
    ),
}

_FENCE_RE = re.compile(r"^\s*```(?:json|jsonc)?\s*\r?\n(.*?)\r?\n\s*```\s*$", re.DOTALL | re.IGNORECASE)
_TRAILING_COMMA_RE = re.compile(r",(\s*[}\]])")


@dataclass(frozen=True, slots=True)
class JsonExportResult:
    output_paths: tuple[Path, ...]
    file_count: int
    entry_count: int

    @property
    def primary_path(self) -> Path:
        return self.output_paths[0]


def strip_markdown_json_fence(raw_text: str) -> str:
    """Strip BOM and optional ```json ... ``` fences that users often paste from chat AIs."""
    text = raw_text.lstrip("\ufeff").strip()
    match = _FENCE_RE.match(text)
    if match:
        return match.group(1).strip()
    return text


def loads_tolerant_json(raw_text: str, *, source_name: str = "JSON") -> object:
    """Parse JSON while tolerating BOM, ```json fences, and accidental AI trailing commas."""
    cleaned = strip_markdown_json_fence(raw_text)
    if not cleaned:
        raise ValueError(f"{source_name} 内容为空。")
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError as first_err:
        # Retry once after removing simple trailing commas like {"a": 1,}
        fixed = _TRAILING_COMMA_RE.sub(r"\1", cleaned)
        if fixed != cleaned:
            try:
                return json.loads(fixed)
            except json.JSONDecodeError:
                pass
        raise ValueError(
            f"{source_name} 不是合法的 JSON（第 {first_err.lineno} 行第 {first_err.colno} 列：{first_err.msg}）。\n"
            f"请检查 AI 输出是否被截断、缺少闭合括号，或中文译文里混入了未转义的英文双引号 \"。"
        ) from first_err


def _atomic_write_json(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    tmp_name = ""
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            newline="\n",
            dir=path.parent,
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_name = tmp.name
            tmp.write(text)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_name, path)
    finally:
        if tmp_name and os.path.exists(tmp_name):
            os.unlink(tmp_name)


def export_entries_to_json(
    entries: Sequence[WorkshopEntry],
    output_path: Path,
    *,
    row_filter: str = "all",  # "all" | "untranslated" | "translated" | "changed_or_added"
    differences: dict[Path, FileDifference] | None = None,
    include_rules: bool = True,
    include_item_id: bool = True,
    include_review_context: bool = True,
    split_max_entries: int = 0,
) -> JsonExportResult:
    """Export localization entries as AI-friendly per-file grouped JSON (optionally split into parts)."""
    diff_map = differences or {}
    file_blocks: list[dict[str, object]] = []
    total_entry_count = 0

    for item in entries:
        try:
            english = read_dat(item.source)
        except (OSError, ValueError):
            continue
        zh_map = {}
        zh_path = item.source.with_name("Schinese.dat")
        if zh_path.is_file():
            try:
                zh_map = read_dat(zh_path).by_key()
            except (OSError, ValueError):
                zh_map = {}

        diff = diff_map.get(item.source)
        review_map: dict[str, object] = {}
        if diff is not None:
            try:
                review_map = {r.key.casefold(): r for r in compare_keys(diff.old_path, diff.new_path)}
            except (OSError, ValueError):
                review_map = {}

        item_id = item_id_for_localization(item.source) if include_item_id else None
        rel_posix = item.relative_path.as_posix()
        entries_obj: dict[str, dict[str, str]] = {}

        for en_entry in english.entries:
            en_val = en_entry.value
            if not en_val.strip():
                continue
            folded = en_entry.key.casefold()
            zh_val = zh_map[folded].value if folded in zh_map else ""
            is_placeholder = bool(zh_val.strip() and zh_val.strip() == en_val.strip())
            is_translated = bool(zh_val.strip()) and not is_placeholder

            kdiff = review_map.get(folded)
            if row_filter == "untranslated" and is_translated:
                continue
            if row_filter == "translated" and not is_translated:
                continue
            if row_filter == "changed_or_added":
                if kdiff is None or getattr(kdiff, "change", None) not in {KeyChange.MODIFIED, KeyChange.ADDED}:
                    continue

            # Leave placeholder copies empty in zh so AI clearly knows it needs translation
            export_zh = "" if is_placeholder else zh_val
            rec: dict[str, str] = {"en": en_val, "zh": export_zh}
            if include_review_context and kdiff is not None:
                old_en = getattr(kdiff, "old_english", "") or ""
                old_zh = getattr(kdiff, "old_chinese", "") or ""
                if old_en:
                    rec["old_en"] = old_en
                if old_zh:
                    rec["old_zh"] = old_zh
            entries_obj[en_entry.key] = rec

        if not entries_obj:
            continue

        block: dict[str, object] = {"path": rel_posix}
        if item_id is not None:
            block["item_id"] = str(item_id)
        block["entries"] = entries_obj
        file_blocks.append(block)
        total_entry_count += len(entries_obj)

    out_base = Path(output_path)
    if out_base.suffix.lower() != ".json":
        out_base = out_base.with_suffix(".json")

    # Partition blocks into parts without ever splitting a single English.dat across two parts
    chunks: list[list[dict[str, object]]] = []
    if split_max_entries and split_max_entries > 0 and file_blocks:
        cur_chunk: list[dict[str, object]] = []
        cur_count = 0
        for blk in file_blocks:
            blk_len = len(blk["entries"])  # type: ignore[arg-type]
            if cur_chunk and cur_count + blk_len > split_max_entries:
                chunks.append(cur_chunk)
                cur_chunk = []
                cur_count = 0
            cur_chunk.append(blk)
            cur_count += blk_len
        if cur_chunk:
            chunks.append(cur_chunk)
    else:
        chunks = [file_blocks]

    written_paths: list[Path] = []
    total_parts = len(chunks)
    for part_idx, chunk in enumerate(chunks, start=1):
        chunk_entries = sum(len(blk["entries"]) for blk in chunk)  # type: ignore[arg-type]
        payload: dict[str, object] = {"format": JSON_FORMAT_VERSION}
        if include_rules:
            payload["ai_instructions"] = AI_TRANSLATION_INSTRUCTIONS
        if total_parts > 1:
            payload["part"] = {
                "index": part_idx,
                "total": total_parts,
                "file_count": len(chunk),
                "entry_count": chunk_entries,
            }
            target_path = out_base.with_name(f"{out_base.stem}_part{part_idx:02d}{out_base.suffix}")
        else:
            target_path = out_base
        payload["files"] = chunk
        _atomic_write_json(target_path, payload)
        written_paths.append(target_path)

    return JsonExportResult(
        output_paths=tuple(written_paths),
        file_count=len(file_blocks),
        entry_count=total_entry_count,
    )


def _extract_zh_from_entry(raw_entry: object) -> tuple[str | None, str | None]:
    """Return (zh_text, error_msg) from an entry value inside grouped JSON."""
    if isinstance(raw_entry, dict):
        for field in ("zh", "chinese", "translation", "中文译文", "译文"):
            if field in raw_entry:
                val = raw_entry[field]
                if val is None:
                    return "", None
                if not isinstance(val, str):
                    return None, f"字段 {field} 必须是字符串"
                return val, None
        return None, "缺少 zh 字段"
    return None, "条目必须是包含 zh 字段的 JSON 对象"


def plan_json_import(
    root: Path,
    json_paths: Path | Sequence[Path],
    *,
    overwrite_existing_values: bool = True,
) -> ExcelImportPlan:
    """Validate one or more grouped JSON files and compute per-file Schinese.dat write plans."""
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError(f"父文件夹不存在：{root}")

    paths = [Path(json_paths)] if isinstance(json_paths, (str, Path)) else [Path(p) for p in json_paths]
    if not paths:
        raise ValueError("未选择任何 JSON 文件。")

    grouped: dict[Path, list[tuple[str, str, str]]] = {}
    errors: list[str] = []
    skipped_blank = 0

    for jp in paths:
        if not jp.is_file():
            raise ValueError(f"JSON 文件不存在：{jp}")
        raw_text = jp.read_text(encoding="utf-8-sig", errors="replace")
        data = loads_tolerant_json(raw_text, source_name=jp.name)

        # Support primary grouped format: {"files": [{"path": ..., "entries": {...}}]}
        # Also tolerate flat array format: [{"path": ..., "key": ..., "zh": ...}]
        raw_items: list[tuple[str, str, str, str]] = []  # (label, rel_raw, key_raw, zh_raw)
        if isinstance(data, dict) and isinstance(data.get("files"), list):
            for f_idx, file_obj in enumerate(data["files"], start=1):
                if not isinstance(file_obj, dict):
                    errors.append(f"{jp.name} 第 {f_idx} 个文件项格式无效（应为对象）。")
                    continue
                rel_raw = str(file_obj.get("path") or file_obj.get("relative_path") or "").strip()
                entries_obj = file_obj.get("entries")
                if not rel_raw or not isinstance(entries_obj, dict):
                    errors.append(f"{jp.name} 第 {f_idx} 个文件项缺少有效的 path 或 entries。")
                    continue
                for key_raw, entry_val in entries_obj.items():
                    key_str = str(key_raw).strip()
                    zh_val, err = _extract_zh_from_entry(entry_val)
                    if err is not None:
                        errors.append(f"{jp.name}（{rel_raw} / {key_str}）：{err}。")
                        continue
                    assert zh_val is not None
                    raw_items.append((f"{jp.name}", rel_raw, key_str, zh_val))
        elif isinstance(data, list):
            for idx, row_obj in enumerate(data, start=1):
                if not isinstance(row_obj, dict):
                    errors.append(f"{jp.name} 第 {idx} 条格式无效（应为对象）。")
                    continue
                rel_raw = str(row_obj.get("path") or row_obj.get("relative_path") or row_obj.get("相对路径") or "").strip()
                key_raw = str(row_obj.get("key") or row_obj.get("键名") or "").strip()
                zh_val, err = _extract_zh_from_entry(row_obj)
                if err is not None:
                    errors.append(f"{jp.name} 第 {idx} 条（{rel_raw} / {key_raw}）：{err}。")
                    continue
                assert zh_val is not None
                raw_items.append((f"{jp.name} 第 {idx} 条", rel_raw, key_raw, zh_val))
        else:
            raise ValueError(
                f"{jp.name} 顶层结构不符合要求：缺少 files 数组。\n"
                f"请确认导入的是由本工具导出的分组 JSON 文件（或包含 path/key/zh 的 JSON 数组）。"
            )

        for label, rel_raw, key_raw, zh_raw in raw_items:
            if not zh_raw.strip():
                skipped_blank += 1
                continue
            if "\n" in zh_raw or "\r" in zh_raw:
                errors.append(f"{label}（{rel_raw} / {key_raw}）：译文包含真实换行符，Unturned 必须使用 <br> 换行。")
                continue
            zh_clean = zh_raw.strip()
            if not rel_raw or not key_raw:
                errors.append(f"{label}：缺少相对路径或键名。")
                continue
            rel_path = Path(rel_raw.replace("\\", "/"))
            if rel_path.is_absolute():
                errors.append(f"{label}：不允许绝对路径（{rel_raw}）。")
                continue
            try:
                target_en = (root / rel_path).resolve()
                target_en.relative_to(root)
            except ValueError:
                errors.append(f"{label}：路径越界（{rel_raw}）。")
                continue
            if target_en.name.lower() != "english.dat" or not target_en.is_file():
                errors.append(f"{label}：找不到对应 English.dat（{rel_raw}）。")
                continue
            grouped.setdefault(target_en, []).append((label, key_raw, zh_clean))

    file_plans: list[FileImportPlan] = []
    unchanged_rows = 0

    for source, updates in sorted(grouped.items(), key=lambda item: str(item[0]).lower()):
        rel = source.relative_to(root)
        try:
            english = read_dat(source)
            if english.duplicate_keys:
                raise ValueError(f"英文文件含重复键：{', '.join(english.duplicate_keys)}")
            zh_path = source.with_name("Schinese.dat")
            existing_zh = read_dat(zh_path) if zh_path.is_file() else None
            if existing_zh and existing_zh.duplicate_keys:
                raise ValueError(f"现有中文文件含重复键：{', '.join(existing_zh.duplicate_keys)}")
        except (OSError, ValueError) as exc:
            errors.append(f"{rel}: {exc}")
            continue

        en_map = english.by_key()
        merged: dict[str, str] = {}
        existing_map = existing_zh.by_key() if existing_zh else {}
        for entry in english.entries:
            folded = entry.key.casefold()
            existing_entry = existing_map.get(folded)
            merged[folded] = existing_entry.value if (existing_entry and existing_entry.value.strip()) else ""

        updated_keys = 0
        for label, key_raw, zh_val in updates:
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
        xlsx_path=paths[0],
        file_plans=tuple(file_plans),
        skipped_blank_rows=skipped_blank,
        unchanged_rows=unchanged_rows,
        errors=tuple(errors),
    )


apply_json_import = apply_xlsx_import
