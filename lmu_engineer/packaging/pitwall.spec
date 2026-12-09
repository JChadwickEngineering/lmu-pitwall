# PyInstaller spec for Virtual Pit Wall.
# Build with build_exe.ps1 (beside this file), which runs PyInstaller from the lmu_engineer folder and puts
# "Virtual Pit Wall.exe" there; the .exe keeps its data in userdata\ beside it.
import os

ROOT = os.path.dirname(SPECPATH)            # SPECPATH: this file's folder (packaging)

a = Analysis(
    [os.path.join(ROOT, "app.py")],
    pathex=[ROOT],
    # read-only files the app ships with (circuits, lap times, icon, workbook template)
    datas=[(os.path.join(ROOT, "resources"), "resources")],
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
    name="Virtual Pit Wall",
    icon=os.path.join(ROOT, "resources", "icon.ico"),     # drawn by tools\make_icon.py
    console=False,       # no black console window behind the app
    upx=False,
    runtime_tmpdir=None,
)
