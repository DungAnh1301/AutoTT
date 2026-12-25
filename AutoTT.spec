# -*- mode: python ; coding: utf-8 -*-

import os
from PyInstaller.utils.hooks import collect_submodules, collect_data_files

block_cipher = None
project_dir = os.path.abspath(".")

added_datas = [
    (os.path.join(project_dir, "assets"), "assets"),
    (os.path.join(project_dir, "config", "__init__.py"), "config"),
    (os.path.join(project_dir, "config", "settings.py"), "config"),
]
if os.path.isfile(os.path.join(project_dir, "countries.txt")):
    added_datas.append((os.path.join(project_dir, "countries.txt"), "."))

# yt-dlp-ejs (JS challenge solver scripts) is required by new yt-dlp for YouTube formats/PO tokens
try:
    added_datas += collect_data_files("yt_dlp_ejs", includes=["**/*.js"])
except Exception:
    pass

hidden_imports = (
    [
        "PySide6",
        "PySide6.QtCore",
        "PySide6.QtGui",
        "PySide6.QtWidgets",
        "requests",
        "curl_cffi",
        "psutil",
        "yt_dlp",
        "yt_dlp_ejs",
        "PIL",
        "PIL.Image",
        "PIL.ImageDraw",
        "PIL.ImageFont",
        "PIL.ImageColor",
        "selenium",
        "selenium.webdriver",
        "selenium.webdriver.chrome.service",
        "selenium.webdriver.chrome.options",
        "selenium.webdriver.common.by",
        "selenium.webdriver.support.ui",
        "selenium.webdriver.support.expected_conditions",
        "selenium.webdriver.common.keys",
        "sqlite3",
        "json",
        "html",
        "shutil",
        "subprocess",
        "datetime",
    ]
    + collect_submodules("selenium")
    + collect_submodules("yt_dlp")
    + collect_submodules("core")
    + collect_submodules("data")
    + collect_submodules("ui")
)

excluded_modules = [
    "scipy",
    "pandas",
    "matplotlib",
    "tkinter",
    "IPython",
    "jupyter",
    "notebook",
    "tornado",
    "pytest",
    "unittest",
]

a = Analysis(
    ["main.py"],
    pathex=[project_dir],
    binaries=[],
    datas=added_datas,
    hiddenimports=hidden_imports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=excluded_modules,
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="AutoTT",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    console=False,
    uac_admin=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=os.path.join(project_dir, "assets", "app_icon.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.zipfiles,
    a.datas,
    strip=False,
    upx=True,
    upx_exclude=[],
    name="AutoTT",
)
