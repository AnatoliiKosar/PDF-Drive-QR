# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for PDF Drive QR v2 (Python + pywebview macOS .app)."""

from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_data_files

ROOT = Path(SPECPATH).resolve()

datas = [
    (str(ROOT / "src" / "pdf_drive_qr" / "ui"), "pdf_drive_qr/ui"),
]
if (ROOT / "credentials.json").is_file():
    datas.append((str(ROOT / "credentials.json"), "."))

binaries = []
hiddenimports = [
    "AppKit",
    "Foundation",
    "WebKit",
    "Quartz",
    "UniformTypeIdentifiers",
]

datas += collect_data_files("googleapiclient")
for pkg in ("webview",):
    pkg_datas, pkg_bins, pkg_hidden = collect_all(pkg)
    datas += pkg_datas
    binaries += pkg_bins
    hiddenimports += pkg_hidden

icon_file = str(ROOT / "AppIcon.icns") if (ROOT / "AppIcon.icns").is_file() else None

a = Analysis(
    [str(ROOT / "pdf_to_drive_qr_ui.py")],
    pathex=[str(ROOT / "src")],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["customtkinter", "tkinter"],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="PDF Drive QR",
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
    icon=icon_file,
)
coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    upx_exclude=[],
    name="PDF Drive QR",
)
app = BUNDLE(
    coll,
    name="PDF Drive QR.app",
    icon=icon_file,
    bundle_identifier="com.pdfdriveqr.studio",
    info_plist={
        "CFBundleShortVersionString": "2.0.0",
        "CFBundleVersion": "2.0.0",
        "NSHighResolutionCapable": True,
    },
)
