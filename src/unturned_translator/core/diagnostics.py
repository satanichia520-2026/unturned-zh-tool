"""Structured runtime logging, path sanitization, troubleshooting hints, and .log report export."""

from __future__ import annotations

from collections import deque
from datetime import datetime
import logging
from logging.handlers import RotatingFileHandler
import os
from pathlib import Path
import platform
import re
import sys
import tempfile
import threading
import traceback
from typing import Any

from .. import __version__

_LOCK = threading.RLock()
_INITIALIZED = False
_LOG_FILE_PATH: Path | None = None
_RECENT_LOGS: deque[str] = deque(maxlen=600)
_LAST_BG_TRACEBACK: str = ""
_LOGGER = logging.getLogger("unturned_translator")

_WIN_USER_RE = re.compile(r"([A-Za-z]:[\\/]+Users[\\/]+)([^\\/\r\n\"'<>]+)", re.IGNORECASE)
_MAC_USER_RE = re.compile(r"(/Users/)([^/\r\n\"'<>]+)")
_LINUX_USER_RE = re.compile(r"(/home/)([^/\r\n\"'<>]+)")


class _RingBufferHandler(logging.Handler):
    def emit(self, record: logging.LogRecord) -> None:
        try:
            line = self.format(record)
        except Exception:  # noqa: BLE001
            line = record.getMessage()
        with _LOCK:
            _RECENT_LOGS.append(line)


def default_log_dir() -> Path:
    """Prefer portable <app_dir>/logs when writable; fall back to LocalAppData/UnturnedTranslator/logs."""
    if getattr(sys, "frozen", False):
        app_dir = Path(sys.executable).resolve().parent
    else:
        app_dir = Path(__file__).resolve().parents[3]
    preferred = app_dir / "logs"
    try:
        preferred.mkdir(parents=True, exist_ok=True)
        probe = preferred / ".write_probe"
        probe.write_text("ok", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return preferred
    except OSError:
        local_app = Path(os.environ.get("LOCALAPPDATA") or Path.home())
        fallback = local_app / "UnturnedTranslator" / "logs"
        fallback.mkdir(parents=True, exist_ok=True)
        return fallback


def init_logging() -> Path | None:
    """Initialize in-memory + rotating file logging once."""
    global _INITIALIZED, _LOG_FILE_PATH
    with _LOCK:
        if _INITIALIZED:
            return _LOG_FILE_PATH
        _INITIALIZED = True
        _LOGGER.setLevel(logging.INFO)
        _LOGGER.propagate = False

        fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%Y-%m-%d %H:%M:%S")
        ring = _RingBufferHandler()
        ring.setFormatter(fmt)
        _LOGGER.addHandler(ring)

        try:
            log_path = default_log_dir() / "unturned-zh-tool.log"
            fh = RotatingFileHandler(
                str(log_path),
                maxBytes=2 * 1024 * 1024,
                backupCount=3,
                encoding="utf-8",
            )
            fh.setFormatter(fmt)
            _LOGGER.addHandler(fh)
            _LOG_FILE_PATH = log_path
        except OSError:
            _LOG_FILE_PATH = None

        _LOGGER.info(
            "[Startup] unturned-zh-tool v%s | Python %s | OS %s | frozen=%s",
            __version__,
            platform.python_version(),
            platform.platform(),
            getattr(sys, "frozen", False),
        )
        return _LOG_FILE_PATH


def get_log_file_path() -> Path | None:
    init_logging()
    return _LOG_FILE_PATH


def set_last_background_traceback(tb_text: str) -> None:
    global _LAST_BG_TRACEBACK
    with _LOCK:
        _LAST_BG_TRACEBACK = tb_text.strip()


def consume_last_background_traceback() -> str:
    global _LAST_BG_TRACEBACK
    with _LOCK:
        tb = _LAST_BG_TRACEBACK
        _LAST_BG_TRACEBACK = ""
        return tb


def _format_context(context: dict[str, Any] | None) -> str:
    if not context:
        return ""
    parts = [f"{k}={v}" for k, v in context.items() if v is not None and str(v).strip() != ""]
    return " | ".join(parts)


def log_info(area: str, message: str, *, context: dict[str, Any] | None = None) -> None:
    init_logging()
    ctx = _format_context(context)
    _LOGGER.info("[%s] %s%s", area, message, f" ({ctx})" if ctx else "")


def log_warning(area: str, message: str, *, context: dict[str, Any] | None = None) -> None:
    init_logging()
    ctx = _format_context(context)
    _LOGGER.warning("[%s] %s%s", area, message, f" ({ctx})" if ctx else "")


def log_error(
    area: str,
    message: str,
    *,
    exc: BaseException | None = None,
    tb_text: str = "",
    context: dict[str, Any] | None = None,
) -> str:
    """Log an error with optional exception/traceback and return the formatted traceback string."""
    init_logging()
    ctx = _format_context(context)
    resolved_tb = tb_text.strip()
    if not resolved_tb and exc is not None:
        resolved_tb = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)).strip()
    header = f"[{area}] {message}" + (f" ({ctx})" if ctx else "")
    if resolved_tb:
        _LOGGER.error("%s\n%s", header, resolved_tb)
    else:
        _LOGGER.error("%s", header)
    return resolved_tb


def sanitize_paths_for_report(text: str) -> str:
    """Mask local OS account names in file paths before sharing logs publicly or via QQ."""
    if not text:
        return text
    out = _WIN_USER_RE.sub(r"\1<USER>", text)
    out = _MAC_USER_RE.sub(r"\1<USER>", out)
    out = _LINUX_USER_RE.sub(r"\1<USER>", out)
    return out


def suggest_troubleshooting_hint(error_text: str) -> str:
    """Return an immediate, user-friendly Chinese troubleshooting hint for common errors."""
    low = (error_text or "").casefold()
    if "占位符或格式标记不一致" in error_text or "占位符" in error_text:
        return (
            "排查建议：请核对英文原文与当前译文中的 {0}/{1} 及 <color=...>、</color>、<name_char>、<pause> 等游戏标签是否一一对应且成对闭合，"
            "避免把英文尖括号/花括号误打成中文全角符号（允许自由增删 <br> 换行）。"
        )
    if "真实换行" in error_text or "单行文本" in error_text:
        return "排查建议：Unturned 的 .dat 词条必须是单行文本，不能直接按回车换行；如需换行请统一改为 <br>。"
    if "重复键" in error_text:
        return "排查建议：对应的 .dat 文件里存在同名键重复定义（常见于模组作者手工编辑失误），请用记事本打开提示路径删除重复行后重试。"
    if "不是有效的 utf-8" in low or "unicodedecodeerror" in low:
        return "排查建议：该文件不是 UTF-8 编码（可能是 GBK/ANSI），请用记事本或 VS Code 另存为 UTF-8 编码后重新读取。"
    if "不是合法的 json" in low or "jsondecodeerror" in low:
        return (
            "排查建议：AI 输出的 JSON 存在语法错误，最常见原因是回答被截断、缺少闭合括号，或中文译文里混入了未转义的英文双引号 \"。"
            "可按提示的行列号修复，或让 AI 按分卷重新输出完整 JSON。"
        )
    if "permission" in low or "拒绝访问" in error_text or "被另一个进程" in error_text or "占用" in error_text:
        return "排查建议：目标文件可能正被 Unturned 游戏、Excel/WPS 或其他程序占用，或当前目录缺少写入权限；请关闭占用程序后重试。"
    if "未启用 opengl" in low or "opengl" in low:
        return "排查建议：当前显卡驱动或远程桌面环境可能不支持 OpenGL 离屏渲染，可在「设置」中暂时关闭 3D 预览或更新显卡驱动。"
    if "github" in low or "网络" in error_text or "超时" in error_text or "urlopen" in low:
        return "排查建议：当前网络访问 GitHub 超时或受限，可稍后再试，或直接点击按钮在浏览器中访问 Releases 页面。"
    if "找不到对应 english.dat" in low or "路径越界" in error_text:
        return "排查建议：请确认当前选中的「父文件夹」与当初导出 Excel / JSON 时的父文件夹完全一致，且未误改表格/JSON 中的相对路径列。"
    return "排查建议：你可以点击下方“复制报错信息”或“导出诊断日志 (.log)…”，直接发给开发者即可快速定位原因。"


def collect_environment_info() -> dict[str, str]:
    info: dict[str, str] = {
        "软件版本": f"unturned-zh-tool v{__version__}",
        "运行形态": "独立打包版 (.exe)" if getattr(sys, "frozen", False) else "源码运行",
        "操作系统": platform.platform(),
        "Python": platform.python_version(),
    }
    for mod_name, label in (
        ("PySide6", "PySide6"),
        ("qfluentwidgets", "PySide6-Fluent-Widgets"),
        ("UnityPy", "UnityPy"),
        ("OpenGL", "PyOpenGL"),
        ("PIL", "Pillow"),
    ):
        try:
            mod = __import__(mod_name)
            info[label] = str(getattr(mod, "__version__", "已安装"))
        except Exception:  # noqa: BLE001
            info[label] = "未安装/不可用"
    return info


def get_recent_logs(*, limit: int = 200) -> list[str]:
    init_logging()
    with _LOCK:
        items = list(_RECENT_LOGS)
    if limit > 0 and len(items) > limit:
        return items[-limit:]
    return items


def build_diagnostic_report(
    *,
    title: str = "运行诊断日志",
    summary: str = "",
    detail: str = "",
    hint: str = "",
    context: dict[str, Any] | None = None,
    tb_text: str = "",
    include_recent_logs: bool = True,
    sanitize: bool = True,
) -> str:
    """Build a complete, readable, self-contained plain-text diagnostic .log report."""
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    lines: list[str] = [
        f"未转变者汉化（unturned-zh-tool v{__version__}）诊断日志  |  {now_str}",
        "-" * 52,
    ]

    if context:
        lines.append("【操作上下文】")
        for k, v in context.items():
            if v is not None and str(v).strip() != "":
                lines.append(f"  - {k}：{v}")
        lines.append("")

    if title or summary:
        lines.append("【错误摘要】")
        if title:
            lines.append(f"  标题：{title}")
        if summary:
            for sline in summary.splitlines():
                lines.append(f"  {sline}")
        lines.append("")

    if hint:
        lines.append("【排查建议】")
        lines.append(f"  {hint}")
        lines.append("")

    if detail and detail.strip() != summary.strip():
        lines.append("【详细信息】")
        lines.append(detail.strip())
        lines.append("")

    if tb_text and tb_text.strip():
        lines.append("【异常堆栈 (Traceback)】")
        lines.append(tb_text.strip())
        lines.append("")

    lines.append("【环境信息】")
    for k, v in collect_environment_info().items():
        lines.append(f"  - {k}：{v}")
    if _LOG_FILE_PATH is not None:
        lines.append(f"  - 持久日志文件：{_LOG_FILE_PATH}")

    if include_recent_logs:
        recent = get_recent_logs(limit=220)
        lines.append("")
        lines.append(f"【最近运行日志（共 {len(recent)} 条）】")
        if recent:
            lines.extend(recent)
        else:
            lines.append("  （暂无运行日志记录）")

    lines.append("")
    report = "\n".join(lines)
    return sanitize_paths_for_report(report) if sanitize else report


def export_diagnostic_log(output_path: Path, report_text: str) -> Path:
    """Atomically write a diagnostic report to a UTF-8 .log file."""
    out = Path(output_path)
    if out.suffix.lower() not in {".log", ".txt"}:
        out = out.with_suffix(".log")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = ""
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            newline="\n",
            dir=out.parent,
            suffix=".tmp",
            delete=False,
        ) as tmp:
            tmp_name = tmp.name
            tmp.write(report_text)
            tmp.flush()
            os.fsync(tmp.fileno())
        os.replace(tmp_name, out)
    finally:
        if tmp_name and os.path.exists(tmp_name):
            os.unlink(tmp_name)
    return out


def default_export_log_filename(prefix: str = "unturned-zh-error") -> str:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return f"{prefix}-{stamp}.log"
