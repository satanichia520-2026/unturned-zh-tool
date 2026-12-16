"""Centralized customizable keyboard shortcut definitions, persistence, and conflict detection."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QSettings
from PySide6.QtGui import QKeySequence


@dataclass(frozen=True, slots=True)
class ShortcutSpec:
    action_id: str
    group: str
    label: str
    default_key: str
    scope: str  # "global" | "manual" | "workshop_compare" | "map" | "browser"
    description: str


SHORTCUT_GROUPS: tuple[tuple[str, str], ...] = (
    ("global", "全局通用与页面切换"),
    ("manual", "人工汉化工作台"),
    ("pages", "批量处理 / 地图 / 资产浏览器"),
)

SHORTCUT_SPECS: tuple[ShortcutSpec, ...] = (
    # Global common actions
    ShortcutSpec(
        "global.save",
        "global",
        "保存当前修改",
        "Ctrl+S",
        "global",
        "人工汉化保存 Schinese.dat；地图地名汉化保存地名修改",
    ),
    ShortcutSpec(
        "global.scan_refresh",
        "global",
        "扫描 / 刷新当前页",
        "F5",
        "global",
        "重新扫描或重载当前所在功能页的数据",
    ),
    ShortcutSpec(
        "global.focus_search",
        "global",
        "聚焦搜索框",
        "Ctrl+F",
        "global",
        "快速定位到当前页面的关键词搜索输入框",
    ),
    ShortcutSpec("global.tab_1", "global", "切换到「批量处理」", "Alt+1", "global", "跳转到第 1 个标签页"),
    ShortcutSpec("global.tab_2", "global", "切换到「人工汉化」", "Alt+2", "global", "跳转到第 2 个标签页"),
    ShortcutSpec("global.tab_3", "global", "切换到「版本对照」", "Alt+3", "global", "跳转到第 3 个标签页"),
    ShortcutSpec("global.tab_4", "global", "切换到「地图地名汉化」", "Alt+4", "global", "跳转到第 4 个标签页"),
    ShortcutSpec("global.tab_5", "global", "切换到「资产浏览器」", "Alt+5", "global", "跳转到第 5 个标签页"),
    ShortcutSpec("global.tab_6", "global", "切换到「设置」", "Alt+6", "global", "跳转到第 6 个标签页"),
    # Manual page actions
    ShortcutSpec(
        "manual.save_next",
        "manual",
        "保存并下一份",
        "Ctrl+Shift+S",
        "manual",
        "保存当前 Schinese.dat 并自动切入队列中的下一份文件",
    ),
    ShortcutSpec(
        "manual.prev_file",
        "manual",
        "上一份文件",
        "Alt+Left",
        "manual",
        "切换到当前翻译队列中的上一份文件",
    ),
    ShortcutSpec(
        "manual.next_file",
        "manual",
        "下一份文件",
        "Alt+Right",
        "manual",
        "切换到当前翻译队列中的下一份文件",
    ),
    ShortcutSpec(
        "manual.prev_entry",
        "manual",
        "上一条键",
        "Alt+Up",
        "manual",
        "在当前文件的条目键列表中向上移动一行",
    ),
    ShortcutSpec(
        "manual.next_entry",
        "manual",
        "下一条键",
        "Alt+Down",
        "manual",
        "在当前文件的条目键列表中向下移动一行",
    ),
    ShortcutSpec(
        "manual.toggle_preview",
        "manual",
        "切换 3D / 2D 预览",
        "Ctrl+P",
        "global",
        "在人工汉化页与资产详情页的 3D 模型与 2D 图标之间快速切换",
    ),
    # Page-specific productivity actions
    ShortcutSpec(
        "pages.open_manual",
        "pages",
        "打开人工汉化",
        "Ctrl+Return",
        "workshop_compare",
        "在批量处理或版本对照页将已勾选（或当前选中）项送入人工汉化",
    ),
    ShortcutSpec(
        "map.open_radar",
        "pages",
        "打开地图雷达预览",
        "Ctrl+M",
        "map",
        "在地图地名汉化页弹出独立地图雷达预览窗口",
    ),
    ShortcutSpec(
        "browser.toggle_filter",
        "pages",
        "开关筛选与选项抽屉",
        "Ctrl+L",
        "browser",
        "在资产浏览器页滑出或收起右侧筛选与选项抽屉",
    ),
    ShortcutSpec(
        "browser.generate_icons",
        "pages",
        "生成 2D 图标",
        "Ctrl+G",
        "browser",
        "在资产浏览器页离线批量渲染当前列表资产的 2D 图标",
    ),
)

SPEC_BY_ID: dict[str, ShortcutSpec] = {spec.action_id: spec for spec in SHORTCUT_SPECS}


def normalize_sequence(seq: str | QKeySequence) -> str:
    """Normalize any key sequence into portable text (empty string if unset)."""
    qseq = seq if isinstance(seq, QKeySequence) else QKeySequence(str(seq or "").strip())
    if qseq.isEmpty():
        return ""
    return qseq.toString(QKeySequence.SequenceFormat.PortableText).strip()


def display_sequence(seq: str) -> str:
    """Format a portable key sequence for UI labels/tooltips."""
    if not seq:
        return ""
    return QKeySequence(seq).toString(QKeySequence.SequenceFormat.NativeText).strip()


def load_shortcuts(settings: QSettings) -> dict[str, str]:
    """Load effective key bindings from QSettings (empty string = explicitly disabled)."""
    bindings: dict[str, str] = {}
    for spec in SHORTCUT_SPECS:
        key = f"shortcuts/{spec.action_id}"
        if settings.contains(key):
            raw = str(settings.value(key, "") or "")
            bindings[spec.action_id] = normalize_sequence(raw)
        else:
            bindings[spec.action_id] = normalize_sequence(spec.default_key)
    return bindings


def save_shortcut(settings: QSettings, action_id: str, sequence: str) -> str:
    """Persist a single shortcut binding and return its normalized sequence."""
    norm = normalize_sequence(sequence)
    settings.setValue(f"shortcuts/{action_id}", norm)
    settings.sync()
    return norm


def reset_all_shortcuts(settings: QSettings) -> dict[str, str]:
    """Remove all custom shortcut overrides and return default bindings."""
    for spec in SHORTCUT_SPECS:
        settings.remove(f"shortcuts/{spec.action_id}")
    settings.sync()
    return {spec.action_id: normalize_sequence(spec.default_key) for spec in SHORTCUT_SPECS}


def scopes_can_conflict(scope_a: str, scope_b: str) -> bool:
    """Two shortcuts conflict if they share a scope or either is global."""
    return scope_a == scope_b or scope_a == "global" or scope_b == "global"


def find_conflict(bindings: dict[str, str], action_id: str, new_sequence: str) -> ShortcutSpec | None:
    """Return the conflicting ShortcutSpec if new_sequence collides in an overlapping scope."""
    norm = normalize_sequence(new_sequence)
    if not norm:
        return None
    target_spec = SPEC_BY_ID.get(action_id)
    if target_spec is None:
        return None
    for other_id, other_seq in bindings.items():
        if other_id == action_id or not other_seq:
            continue
        if other_seq.casefold() != norm.casefold():
            continue
        other_spec = SPEC_BY_ID.get(other_id)
        if other_spec is not None and scopes_can_conflict(target_spec.scope, other_spec.scope):
            return other_spec
    return None
