"""AI-friendly grouped JSON (.json) Transfer Package codec adapter for Unturned localization."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from . import atomic_write_json
from .comparison import FileDifference
from .transfer import (
    ExcelImportPlan,
    TransferUpdate,
    apply_transfer_plan,
    build_transfer_plan,
    extract_transfer_groups,
)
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
    """Export localization entries as AI-friendly per-file grouped JSON via Localization Transfer."""
    groups, _skipped = extract_transfer_groups(
        entries,
        row_filter=row_filter,
        review_differences=differences,
        include_item_id=include_item_id,
    )

    file_blocks: list[dict[str, object]] = []
    total_entry_count = 0
    for group in groups:
        entries_obj: dict[str, dict[str, str]] = {}
        for row in group.rows:
            rec: dict[str, str] = {"en": row.english, "zh": row.chinese}
            if include_review_context:
                if row.old_english:
                    rec["old_en"] = row.old_english
                if row.old_chinese:
                    rec["old_zh"] = row.old_chinese
            entries_obj[row.key] = rec

        block: dict[str, object] = {"path": group.relative_path}
        if include_item_id and group.item_id is not None:
            block["item_id"] = group.item_id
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
        atomic_write_json(target_path, payload)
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
    """Parse one or more grouped JSON files into TransferUpdates and delegate planning to core.transfer."""
    paths = [Path(json_paths)] if isinstance(json_paths, (str, Path)) else [Path(p) for p in json_paths]
    if not paths:
        raise ValueError("未选择任何 JSON 文件。")

    updates: list[TransferUpdate] = []
    pre_errors: list[str] = []

    for jp in paths:
        if not jp.is_file():
            raise ValueError(f"JSON 文件不存在：{jp}")
        raw_text = jp.read_text(encoding="utf-8-sig", errors="replace")
        data = loads_tolerant_json(raw_text, source_name=jp.name)

        if isinstance(data, dict) and isinstance(data.get("files"), list):
            for f_idx, file_obj in enumerate(data["files"], start=1):
                if not isinstance(file_obj, dict):
                    pre_errors.append(f"{jp.name} 第 {f_idx} 个文件项格式无效（应为对象）。")
                    continue
                rel_raw = str(file_obj.get("path") or file_obj.get("relative_path") or "").strip()
                entries_obj = file_obj.get("entries")
                if not rel_raw or not isinstance(entries_obj, dict):
                    pre_errors.append(f"{jp.name} 第 {f_idx} 个文件项缺少有效的 path 或 entries。")
                    continue
                for key_raw, entry_val in entries_obj.items():
                    key_str = str(key_raw).strip()
                    zh_val, err = _extract_zh_from_entry(entry_val)
                    if err is not None:
                        pre_errors.append(f"{jp.name}（{rel_raw} / {key_str}）：{err}。")
                        continue
                    assert zh_val is not None
                    updates.append(TransferUpdate(jp.name, rel_raw, key_str, zh_val))
        elif isinstance(data, list):
            for idx, row_obj in enumerate(data, start=1):
                if not isinstance(row_obj, dict):
                    pre_errors.append(f"{jp.name} 第 {idx} 条格式无效（应为对象）。")
                    continue
                rel_raw = str(row_obj.get("path") or row_obj.get("relative_path") or row_obj.get("相对路径") or "").strip()
                key_raw = str(row_obj.get("key") or row_obj.get("键名") or "").strip()
                zh_val, err = _extract_zh_from_entry(row_obj)
                if err is not None:
                    pre_errors.append(f"{jp.name} 第 {idx} 条（{rel_raw} / {key_raw}）：{err}。")
                    continue
                assert zh_val is not None
                updates.append(TransferUpdate(f"{jp.name} 第 {idx} 条", rel_raw, key_raw, zh_val))
        else:
            raise ValueError(
                f"{jp.name} 顶层结构不符合要求：缺少 files 数组。\n"
                f"请确认导入的是由本工具导出的分组 JSON 文件（或包含 path/key/zh 的 JSON 数组）。"
            )

    return build_transfer_plan(
        root,
        paths[0],
        updates,
        pre_errors=pre_errors,
        overwrite_existing_values=overwrite_existing_values,
    )


apply_json_import = apply_transfer_plan
