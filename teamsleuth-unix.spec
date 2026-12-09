# -*- mode: python ; coding: utf-8 -*-

import os
import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules
from PyQt6 import QtCore

if sys.platform not in ("darwin", "linux"):
    raise SystemExit(
        "teamsleuth-unix.spec builds for macOS and Linux; use teamsleuth.spec on Windows."
    )
if tuple(int(part) for part in QtCore.QT_VERSION_STR.split(".")[:2]) < (6, 11):
    raise SystemExit(
        f"TeamSleuth needs Qt 6.11 or later, but {sys.executable} has Qt {QtCore.QT_VERSION_STR} "
        f"from {Path(QtCore.__file__).parent}. Install PyQt6 6.11 or later for that Python "
        '(pip install -U "PyQt6>=6.11", best in a virtual environment) and build again.'
    )

root = Path(SPECPATH)
__version__ = re.search(
    r'^__version__ = "([^"]+)"',
    (root / "teamsleuth" / "__init__.py").read_text(encoding="utf-8"),
    re.MULTILINE,
).group(1)
mac = sys.platform == "darwin"

a = Analysis(
    [str(root / "teamsleuth.py")],
    pathex=[str(root)],
    binaries=[],
    datas=[
        (str(root / "teamsleuth" / "assets"), "teamsleuth/assets"),
        (
            str(root / "teamsleuth" / "_vendor" / "qt_themes" / "LICENSE"),
            "teamsleuth/_vendor/qt_themes",
        ),
    ],
    hiddenimports=collect_submodules(
        "dfindexeddb",
        filter=lambda name: ".plugins" not in name and not name.endswith(".cli"),
    )
    + ["snappy", "cramjam", "zstd", "brotli"],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        "tkinter",
        "numpy",
        "pandas",
        "matplotlib",
        "scipy",
        "PIL",
        "IPython",
        "pytest",
    ],
    noarchive=False,
)
pyz = PYZ(a.pure)

if mac:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        name="TeamSleuth",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        console=False,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
        codesign_identity=os.environ.get("TEAMSLEUTH_CODESIGN_IDENTITY"),
        entitlements_file=None,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        upx_exclude=[],
        name="TeamSleuth",
    )
    app = BUNDLE(
        coll,
        name="TeamSleuth.app",
        icon=str(root / "teamsleuth" / "assets" / "logo.png"),
        bundle_identifier="ca.digitalsleuth.teamsleuth",
        version=__version__,
        info_plist={
            "CFBundleName": "TeamSleuth",
            "CFBundleDisplayName": "TeamSleuth",
            "CFBundleShortVersionString": __version__,
            "CFBundleVersion": __version__,
            "NSHumanReadableCopyright": "© 2026 Digital Sleuth",
            "NSHighResolutionCapable": True,
            "NSRequiresAquaSystemAppearance": False,
        },
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.datas,
        [],
        name=f"teamsleuth-{__version__}",
        debug=False,
        bootloader_ignore_signals=False,
        strip=False,
        upx=False,
        upx_exclude=[],
        runtime_tmpdir=None,
        console=False,
        disable_windowed_traceback=False,
        argv_emulation=False,
        target_arch=None,
    )
