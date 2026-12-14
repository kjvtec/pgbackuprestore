"""Finding and describing backup files."""
import datetime
import glob
import os
import re

from .config import FOLDER_FILE
from .util import human


def known_folders():
    try:
        with open(FOLDER_FILE, encoding="utf-8") as fh:
            return [ln.strip() for ln in fh if ln.strip()]
    except OSError:
        return []


def remember_folder(folder):
    items = [folder] + [f for f in known_folders() if f != folder]
    try:
        with open(FOLDER_FILE, "w", encoding="utf-8") as fh:
            fh.write("\n".join(items[:10]) + "\n")
    except OSError:
        pass        # only a convenience


def latest_dump(folders):
    """Newest pg_dump custom-format file (.dump/.backup) in the folders, or ''."""
    found = []
    for folder in set(f for f in folders if f):
        for pattern in ("*.dump", "*.backup"):
            for path in glob.glob(os.path.join(glob.escape(folder), pattern)):
                try:
                    with open(path, "rb") as fh:
                        if fh.read(5) == b"PGDMP":
                            found.append((os.path.getmtime(path), path))
                except OSError:
                    pass
    return os.path.normpath(max(found)[1]) if found else ""


def dump_env(path):
    """Which system a backup came from, judged by its file name."""
    m = re.search(r"_(dev|sit)_", os.path.basename(path), re.IGNORECASE)
    return m.group(1).upper() if m else "ไม่ระบุ DEV/SIT"


def dump_info(path):
    try:
        st = os.stat(path)
    except OSError:
        return ""
    when = datetime.datetime.fromtimestamp(st.st_mtime).strftime("%d/%m/%Y %H:%M")
    return f"[{dump_env(path)}]  สร้างเมื่อ {when}  •  ขนาด {human(st.st_size)}"
