# PyInstaller spec for LMU PitWall.
# Build:  ..\.venv\Scripts\python.exe -m PyInstaller pitwall.spec --noconfirm
# Output: dist\PitWall.exe, copied to this folder by build_exe.ps1 so it uses the data here
#         (settings.json, tracks.json, tracks\, sessions\, races\, setups\, refs\).

a = Analysis(
    ["app.py"],
    pathex=["."],
    # read-only files the modules open relative to their own location
    datas=[("circuits.json", "."), ("laptimes_104.json", "."), ("templates", "templates")],
    hiddenimports=["win32com.client", "pythoncom", "pywintypes"],
    excludes=["tkinter", "matplotlib", "PyQt6", "PySide2", "PySide6", "IPython"],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name="PitWall",
    console=False,       # no black console window behind the app
    upx=False,
    runtime_tmpdir=None,
)
