"""Build a standalone Windows .exe release for Unturned Chinese localization tool."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from unturned_translator import __version__  # noqa: E402


EXCLUDED_MODULES = (
    "tkinter",
    "unittest",
    "pydoc",
    "doctest",
    "openai",
    "httpx",
    "httpcore",
    "anyio",
    "tqdm",
    "numpy",
    "imageio_ffmpeg",
    "PySide6.Qt3DAnimation",
    "PySide6.Qt3DCore",
    "PySide6.Qt3DExtras",
    "PySide6.Qt3DInput",
    "PySide6.Qt3DLogic",
    "PySide6.Qt3DRender",
    "PySide6.QtBluetooth",
    "PySide6.QtCharts",
    "PySide6.QtConcurrent",
    "PySide6.QtDataVisualization",
    "PySide6.QtDBus",
    "PySide6.QtDesigner",
    "PySide6.QtGraphs",
    "PySide6.QtGraphsWidgets",
    "PySide6.QtHelp",
    "PySide6.QtHttpServer",
    "PySide6.QtLocation",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtNetwork",
    "PySide6.QtNetworkAuth",
    "PySide6.QtNfc",
    "PySide6.QtPdf",
    "PySide6.QtPdfWidgets",
    "PySide6.QtPositioning",
    "PySide6.QtPrintSupport",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuick3D",
    "PySide6.QtQuickControls2",
    "PySide6.QtQuickWidgets",
    "PySide6.QtRemoteObjects",
    "PySide6.QtScxml",
    "PySide6.QtSensors",
    "PySide6.QtSerialBus",
    "PySide6.QtSerialPort",
    "PySide6.QtSpatialAudio",
    "PySide6.QtSql",
    "PySide6.QtStateMachine",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
    "PySide6.QtTest",
    "PySide6.QtTextToSpeech",
    "PySide6.QtUiTools",
    "PySide6.QtWebChannel",
    "PySide6.QtWebEngineCore",
    "PySide6.QtWebEngineQuick",
    "PySide6.QtWebEngineWidgets",
    "PySide6.QtWebSockets",
    "PySide6.QtWebView",
    "PySide6.QtXml",
)


def write_version_info(path: Path, exe_name: str) -> None:
    parts = [int(x) for x in __version__.split(".")]
    while len(parts) < 4:
        parts.append(0)
    ver_tuple = tuple(parts[:4])
    content = f"""VSVersionInfo(
  ffi=FixedFileInfo(
    filevers={ver_tuple},
    prodvers={ver_tuple},
    mask=0x3f,
    flags=0x0,
    OS=0x40004,
    fileType=0x1,
    subtype=0x0,
    date=(0, 0)
  ),
  kids=[
    StringFileInfo(
      [
        StringTable(
          '080404B0',
          [
            StringStruct('CompanyName', 'unturned-zh-tool'),
            StringStruct('FileDescription', '未转变者汉化工具 (Unturned Workshop Localization Tool)'),
            StringStruct('FileVersion', '{__version__}'),
            StringStruct('InternalName', 'unturned-zh-tool'),
            StringStruct('OriginalFilename', '{exe_name}.exe'),
            StringStruct('ProductName', '未转变者汉化'),
            StringStruct('ProductVersion', '{__version__}'),
          ]
        )
      ]
    ),
    VarFileInfo([VarStruct('Translation', [2052, 1200])])
  ]
)
"""
    path.write_text(content, encoding="utf-8")


def main() -> int:
    packaging_dir = ROOT / "packaging"
    icon_path = packaging_dir / "app.ico"
    if not icon_path.is_file():
        subprocess.run([sys.executable, str(packaging_dir / "make_icon.py")], check=True)

    exe_name = f"unturned-zh-tool-v{__version__}"
    version_file = packaging_dir / "version_info.txt"
    write_version_info(version_file, exe_name)

    cmd = [
        sys.executable,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--onefile",
        "--windowed",
        "--name",
        exe_name,
        "--icon",
        str(icon_path),
        "--version-file",
        str(version_file),
        "--paths",
        str(ROOT / "src"),
        "--add-data",
        f"{icon_path};packaging",
        "--collect-data",
        "UnityPy",
        "--collect-data",
        "archspec",
        "--collect-binaries",
        "fmod_toolkit",
        "--collect-binaries",
        "etcpak",
        "--collect-binaries",
        "astc_encoder",
        "--collect-binaries",
        "texture2ddecoder",
        "--hidden-import",
        "OpenGL.platform.win32",
        "--collect-submodules",
        "OpenGL.arrays",
        "--specpath",
        str(ROOT / "build"),
    ]
    for mod in EXCLUDED_MODULES:
        cmd.extend(["--exclude-module", mod])
    cmd.append(str(packaging_dir / "run_app.py"))

    print("Building:", exe_name + ".exe")
    result = subprocess.run(cmd, cwd=ROOT)
    if result.returncode == 0:
        out = ROOT / "dist" / f"{exe_name}.exe"
        size_mb = out.stat().st_size / (1024 * 1024)
        print(f"SUCCESS: {out} ({size_mb:.2f} MB)")
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
