# -*- mode: python ; coding: utf-8 -*-
# Build: uv run pyinstaller packaging/aiswap.spec --noconfirm
# One folder, two programs: aiswap.exe (CLI) and aiswapw.exe (tray and autostart, no console).
from PyInstaller.utils.hooks import collect_data_files, collect_submodules, copy_metadata

datas = [
    *collect_data_files("aiswap", includes=["static/**"]),
    *collect_data_files("litellm"),
    *collect_data_files("tzdata"),
    *copy_metadata("litellm"),
]
# LiteLLM and tiktoken import by name at run time, which static analysis cannot see.
hiddenimports = [
    *collect_submodules("litellm"),
    *collect_submodules("tiktoken_ext"),
    "aiosqlite",
]

analysis = Analysis(
    ["entry.py"],
    datas=datas,
    hiddenimports=hiddenimports,
    excludes=["pytest", "mypy", "keyrings.alt"],  # keyrings.alt stores secrets in plain text: CI only
)
pyz = PYZ(analysis.pure)

programs = [
    EXE(pyz, analysis.scripts, [], exclude_binaries=True, name=name, console=console, upx=False)
    for name, console in (("aiswap", True), ("aiswapw", False))
]

COLLECT(*programs, analysis.binaries, analysis.datas, name="aiswap", upx=False)
