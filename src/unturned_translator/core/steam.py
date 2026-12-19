"""Auto-detection and validation of Unturned game and Steam Workshop paths on Windows."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import re
import sys

UNTURNED_APP_ID = "304930"
UNTURNED_GAME_DIR_NAME = "Unturned"


@dataclass(frozen=True, slots=True)
class SteamDetectionResult:
    steam_root: Path | None
    game_path: Path | None
    workshop_path: Path | None
    library_roots: tuple[Path, ...] = ()


@dataclass(frozen=True, slots=True)
class PathValidation:
    valid: bool
    message: str
    item_count: int = 0


_VDF_PATH_RE = re.compile(r'"path"\s+"([^"]+)"', re.IGNORECASE)
_VDF_LEGACY_LIB_RE = re.compile(r'"\d+"\s+"([A-Za-z]:[^"]+)"')


def parse_library_folders_vdf(vdf_path: Path) -> list[Path]:
    """Extract all Steam library root folders from steamapps/libraryfolders.vdf."""
    path = Path(vdf_path)
    if not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []

    raw_paths = _VDF_PATH_RE.findall(text)
    if not raw_paths:
        raw_paths = _VDF_LEGACY_LIB_RE.findall(text)

    libraries: list[Path] = []
    seen: set[str] = set()
    for raw in raw_paths:
        cleaned = raw.replace("\\\\", "\\").strip()
        if not cleaned:
            continue
        candidate = Path(cleaned)
        key = str(candidate).casefold()
        if key not in seen:
            seen.add(key)
            libraries.append(candidate)
    return libraries


def _detect_steam_roots_windows() -> list[Path]:
    candidates: list[Path] = []
    if sys.platform == "win32":
        try:
            import winreg

            reg_locations = (
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamPath"),
                (winreg.HKEY_CURRENT_USER, r"Software\Valve\Steam", "SteamExe"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Valve\Steam", "InstallPath"),
                (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Valve\Steam", "InstallPath"),
            )
            for hive, subkey, value_name in reg_locations:
                try:
                    with winreg.OpenKey(hive, subkey) as key:
                        val, _ = winreg.QueryValueEx(key, value_name)
                        if isinstance(val, str) and val.strip():
                            p = Path(val.strip())
                            if value_name == "SteamExe":
                                p = p.parent
                            candidates.append(p)
                except OSError:
                    continue
        except ImportError:
            pass

    for fallback in (
        Path(r"C:\Program Files (x86)\Steam"),
        Path(r"C:\Program Files\Steam"),
        Path(r"D:\Steam"),
        Path(r"E:\Steam"),
        Path(r"D:\SteamLibrary"),
        Path(r"E:\SteamLibrary"),
    ):
        candidates.append(fallback)

    unique: list[Path] = []
    seen: set[str] = set()
    for path in candidates:
        key = str(path).casefold()
        if key not in seen and path.is_dir():
            seen.add(key)
            unique.append(path)
    return unique


def detect_unturned_paths(extra_steam_roots: list[Path] | None = None) -> SteamDetectionResult:
    """Locate Steam, Unturned game installation, and Unturned Workshop (304930) directories."""
    steam_roots = list(extra_steam_roots or [])
    if not steam_roots:
        steam_roots = _detect_steam_roots_windows()

    primary_steam: Path | None = None
    libraries: list[Path] = []
    seen_libs: set[str] = set()

    def _add_lib(path: Path) -> None:
        key = str(path).casefold()
        if key not in seen_libs and path.is_dir():
            seen_libs.add(key)
            libraries.append(path)

    for root in steam_roots:
        if root.is_dir():
            if primary_steam is None and (root / "steamapps").is_dir():
                primary_steam = root
            _add_lib(root)
            vdf = root / "steamapps" / "libraryfolders.vdf"
            for lib in parse_library_folders_vdf(vdf):
                _add_lib(lib)

    game_path: Path | None = None
    workshop_path: Path | None = None

    for lib in libraries:
        steamapps = lib / "steamapps" if (lib / "steamapps").is_dir() else lib
        candidate_game = steamapps / "common" / UNTURNED_GAME_DIR_NAME
        if game_path is None and candidate_game.is_dir():
            if (candidate_game / "Unturned.exe").is_file() or (candidate_game / "Maps").is_dir():
                game_path = candidate_game
        candidate_ws = steamapps / "workshop" / "content" / UNTURNED_APP_ID
        if workshop_path is None and candidate_ws.is_dir():
            workshop_path = candidate_ws

    # Fallback: if game was found, check sibling workshop folder even if empty/not yet populated
    if workshop_path is None and game_path is not None:
        sibling_ws = game_path.parent.parent / "workshop" / "content" / UNTURNED_APP_ID
        if sibling_ws.is_dir():
            workshop_path = sibling_ws

    return SteamDetectionResult(
        steam_root=primary_steam,
        game_path=game_path,
        workshop_path=workshop_path,
        library_roots=tuple(libraries),
    )


def validate_game_path(path_text: str) -> PathValidation:
    text = path_text.strip()
    if not text:
        return PathValidation(False, "未配置（可点击“一键自动识别”或手动浏览）")
    path = Path(text)
    if not path.is_dir():
        return PathValidation(False, "目录不存在")
    has_exe = (path / "Unturned.exe").is_file()
    maps_dir = path / "Maps"
    map_count = sum(1 for p in maps_dir.iterdir() if p.is_dir()) if maps_dir.is_dir() else 0
    if has_exe or maps_dir.is_dir():
        detail = f"含 {map_count} 个内置/官方地图目录" if maps_dir.is_dir() else "已找到 Unturned.exe"
        return PathValidation(True, f"有效游戏目录（{detail}）", map_count)
    return PathValidation(False, "未找到 Unturned.exe 或 Maps 目录，请确认是否选到了 Unturned 根目录")


def validate_workshop_path(path_text: str) -> PathValidation:
    text = path_text.strip()
    if not text:
        return PathValidation(False, "未配置（通常为 steamapps\\workshop\\content\\304930）")
    path = Path(text)
    if not path.is_dir():
        return PathValidation(False, "目录不存在")
    mod_count = sum(1 for p in path.iterdir() if p.is_dir() and p.name.isdigit())
    if path.name == UNTURNED_APP_ID or mod_count > 0:
        return PathValidation(True, f"有效工坊目录（检测到 {mod_count} 个已订阅模组）", mod_count)
    return PathValidation(True, "目录存在（当前未检测到数字编号模组子目录）", 0)


def default_icons_save_dir(*, app_dir: Path | None = None, create: bool = False) -> Path:
    """Return default Icons save directory (sibling 'Icons' folder next to the app)."""
    if app_dir is None:
        base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path.cwd()
    else:
        base = Path(app_dir)
    target = base / "Icons"
    if create:
        try:
            target.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
    return target


def detect_icons_path(game_path: Path | None = None, *, app_dir: Path | None = None) -> Path | None:
    """Return preferred Icons save directory (always sibling app Icons folder)."""
    return default_icons_save_dir(app_dir=app_dir)


def validate_icons_path(path_text: str) -> PathValidation:
    text = path_text.strip()
    if not text:
        return PathValidation(False, "未配置（默认在程序同级自动新建 Icons 目录，按 GUID 命名保存）")
    path = Path(text)
    if not path.is_dir():
        return PathValidation(True, "目录尚未创建（保存 2D 图标时将自动创建，并按 GUID 扁平命名）", 0)
    from .icons import count_saved_icons

    png_count, guid_count = count_saved_icons(path)
    if png_count > 0:
        if guid_count == png_count:
            return PathValidation(
                True,
                f"有效图标保存目录（已保存 {png_count} 张 GUID 命名 PNG）",
                png_count,
            )
        return PathValidation(
            True,
            f"有效图标保存目录（已保存 {png_count} 张 PNG，其中 {guid_count} 张为 GUID 命名）",
            png_count,
        )
    return PathValidation(True, "有效图标保存目录（当前为空，扫描资产后将自动流式生成并按 GUID 保存）", 0)
