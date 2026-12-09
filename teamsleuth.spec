# -*- mode: python ; coding: utf-8 -*-
# Build with:  pyinstaller teamsleuth.spec
# Output:      dist\TeamSleuth v<version>.exe  (one file, no console window)

import re
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules
from PyQt6 import QtCore
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo,
    StringFileInfo,
    StringStruct,
    StringTable,
    VarFileInfo,
    VarStruct,
    VSVersionInfo,
)

if tuple(int(part) for part in QtCore.QT_VERSION_STR.split('.')[:2]) < (6, 11):
    raise SystemExit(
        f'TeamSleuth needs Qt 6.11 or later, but {sys.executable} has Qt {QtCore.QT_VERSION_STR} '
        f'from {Path(QtCore.__file__).parent}. Install PyQt6 6.11 or later for that Python '
        '(pip install -U "PyQt6>=6.11") and build again.'
    )

root = Path(SPECPATH)
__version__ = re.search(
    r'^__version__ = "([^"]+)"',
    (root / 'teamsleuth' / '__init__.py').read_text(encoding='utf-8'),
    re.MULTILINE,
).group(1)
numbers = ([int(part) for part in __version__.split('.')] + [0, 0, 0, 0])[:4]

version_info = VSVersionInfo(
    ffi=FixedFileInfo(
        filevers=tuple(numbers),
        prodvers=tuple(numbers),
        mask=0x3F,
        flags=0x0,
        OS=0x40004,
        fileType=0x1,
        subtype=0x0,
        date=(0, 0),
    ),
    kids=[
        StringFileInfo(
            [
                StringTable(
                    '040904B0',
                    [
                        StringStruct('CompanyName', 'Digital Sleuth'),
                        StringStruct('FileDescription', 'Parser for Microsoft Teams (new Teams / WebView2)'),
                        StringStruct('FileVersion', __version__),
                        StringStruct('InternalName', 'TeamSleuth'),
                        StringStruct('LegalCopyright', '© 2026 Digital Sleuth'),
                        StringStruct('OriginalFilename', f'TeamSleuth v{__version__}.exe'),
                        StringStruct('ProductName', f'TeamSleuth v{__version__}'),
                        StringStruct('ProductVersion', __version__),
                    ],
                )
            ]
        ),
        VarFileInfo([VarStruct('Translation', [1033, 1200])]),
    ],
)

a = Analysis(
    [str(root / 'teamsleuth.py')],
    pathex=[str(root)],
    binaries=[],
    datas=[
        (str(root / 'teamsleuth' / 'assets'), 'teamsleuth/assets'),
        (str(root / 'teamsleuth' / '_vendor' / 'qt_themes' / 'LICENSE'), 'teamsleuth/_vendor/qt_themes'),
    ],
    hiddenimports=collect_submodules('dfindexeddb', filter=lambda name: '.plugins' not in name and not name.endswith('.cli')) + ['snappy', 'cramjam', 'zstd', 'brotli'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=['tkinter', 'numpy', 'pandas', 'matplotlib', 'scipy', 'PIL', 'IPython', 'pytest'],
    noarchive=False,
)
skipped = ('opengl32sw.dll', 'ucrtbase.dll')
a.binaries = [
    item
    for item in a.binaries
    if Path(item[0]).name.lower() not in skipped and not Path(item[0]).name.lower().startswith('api-ms-win-')
]
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name=f'TeamSleuth v{__version__}',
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
    codesign_identity=None,
    entitlements_file=None,
    version=version_info,
    icon=[str(root / 'teamsleuth' / 'assets' / 'logo.ico')],
)
