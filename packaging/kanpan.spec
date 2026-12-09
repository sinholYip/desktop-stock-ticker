# -*- mode: python ; coding: utf-8 -*-
"""
看盘小助手 PyInstaller 深度裁剪配置（--onedir 秒开模式）
剔除未使用的 Qt 模块、opengl32sw.dll、近百个多语言翻译文件与多余图像/平台插件，
免去 --onefile 每次启动解压 93 MB 与杀软反复扫描的耗时。
"""

from pathlib import Path, PurePath

ROOT_DIR = Path(SPECPATH).resolve().parent
SRC_DIR = ROOT_DIR / "src"
ASSETS_DIR = ROOT_DIR / "assets"

EXCLUDED_MODULES = [
    "PySide6.QtNetwork",
    "PySide6.QtQml",
    "PySide6.QtQuick",
    "PySide6.QtQuickWidgets",
    "PySide6.QtSql",
    "PySide6.QtOpenGL",
    "PySide6.QtOpenGLWidgets",
    "PySide6.QtPrintSupport",
    "PySide6.QtTest",
    "PySide6.QtXml",
    "PySide6.QtDBus",
    "PySide6.QtConcurrent",
    "PySide6.QtSvg",
    "PySide6.QtSvgWidgets",
    "PySide6.QtMultimedia",
    "PySide6.QtMultimediaWidgets",
    "PySide6.QtWebEngine",
    "PySide6.QtWebEngineWidgets",
    "tkinter",
    "unittest",
    "pydoc",
    "doctest",
    "pdb",
    "decimal",
    "_decimal",
    "lzma",
    "_lzma",
    "bz2",
    "_bz2",
    "xml",
    "xmlrpc",
    "pyexpat",
    "sqlite3",
    "multiprocessing",
    "setuptools",
    "pkg_resources",
    "pip",
]

# 需要从 binaries / datas 中剔除的冗余文件路径特征（小写匹配）
DROP_BINARY_NAMES = {
    "opengl32sw.dll",
    "qt6network.dll",
    "qt6svg.dll",
    "qt6opengl.dll",
    "qt6qml.dll",
    "qt6quick.dll",
    "qt6pdf.dll",
    "qt6virtualkeyboard.dll",
    "qdirect2d.dll",
    "qminimal.dll",
    "qoffscreen.dll",
    "qtuiotouchplugin.dll",
    "qsvgicon.dll",
    "_decimal.pyd",
    "pyexpat.pyd",
    "_lzma.pyd",
    "_bz2.pyd",
}

DROP_PATH_SUBSTRINGS = (
    "/translations/",
    "/plugins/imageformats/",
    "/plugins/iconengines/",
    "/plugins/generic/",
    "/plugins/networkinformation/",
    "/plugins/tls/",
)


def _should_keep(entry) -> bool:
    dest = str(entry[0]).replace("\\", "/").lower()
    name = PurePath(dest).name
    if name in DROP_BINARY_NAMES:
        return False
    for sub in DROP_PATH_SUBSTRINGS:
        if sub in dest:
            return False
    return True


a = Analysis(
    [str(SRC_DIR / "app.py")],
    pathex=[str(SRC_DIR)],
    binaries=[],
    datas=[],
    hiddenimports=[],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=EXCLUDED_MODULES,
    noarchive=False,
    optimize=1,
)

a.binaries = [b for b in a.binaries if _should_keep(b)]
a.datas = [d for d in a.datas if _should_keep(d)]

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="看盘小助手",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=str(ASSETS_DIR / "app.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="看盘小助手",
)
