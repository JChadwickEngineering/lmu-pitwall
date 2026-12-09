"""Where the app's files live.

ROOT       the lmu_engineer folder (or the folder holding Virtual Pit Wall.exe)
RESOURCES  read-only files the app ships with: circuits, lap times, icon, workbook template
           (inside the .exe when built, unpacked by PyInstaller at run time)
USER       what the app writes and learns: settings, race files, setups, sessions, track profiles

Any of that data found beside app.py moves into USER when the app starts.
"""
import os
import shutil
import sys

FROZEN = getattr(sys, "frozen", False)
ROOT = os.path.dirname(os.path.abspath(sys.executable)) if FROZEN else \
    os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
RESOURCES = os.path.join(getattr(sys, "_MEIPASS", ROOT), "resources")
USER = os.path.join(ROOT, "userdata")

# data that belongs under USER but may be found beside app.py
_OLD = ["settings.json", "tracks.json", "tanks.json", "tracks", "refs", "races", "setups", "sessions", "logs",
        "captures"]


def resource(*parts):
    return os.path.join(RESOURCES, *parts)


def user(*parts):
    return os.path.join(USER, *parts)


def migrate_old_layout(root=ROOT, user_dir=USER):
    """Move data found beside app.py into the user folder; returns the names moved. Nothing already in
    the user folder is replaced."""
    moved = []
    for name in _OLD:
        src, dst = os.path.join(root, name), os.path.join(user_dir, name)
        if os.path.exists(src) and _merge(src, dst):
            moved.append(name)
    return moved


def _merge(src, dst):
    """Move src to dst; folders merge file by file, and a file already at dst stays (src's copy is kept)."""
    if os.path.isdir(src) and os.path.isdir(dst):
        any_moved = False
        for sub in os.listdir(src):
            any_moved |= _merge(os.path.join(src, sub), os.path.join(dst, sub))
        if not os.listdir(src):
            os.rmdir(src)
        return any_moved
    if os.path.exists(dst):
        return False
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    shutil.move(src, dst)
    return True
