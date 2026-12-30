"""Make the ready-made download for the system this runs on: python readymade/build.py

The result is in dist/. Needs the exact tools of readymade/requirements.txt.
"""

import os
import shutil
import subprocess
import sys
import tarfile
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
# Encryption is not used: LastSwitch only talks to devices at home and to your own browser.
UNUSED = ("ssl", "_ssl", "_hashlib", "tkinter", "unittest", "pydoc")


def licences() -> str:
    """Python itself is inside the download, so its licence has to come along."""
    places = (Path(os.__file__).parent / "LICENSE.txt", Path(sys.base_prefix) / "LICENSE.txt")
    python = next(place for place in places if place.is_file()).read_text(encoding="utf-8")
    ours = (ROOT / "LICENSE").read_text(encoding="utf-8")
    return f"LASTSWITCH\n\n{ours}\n\nPYTHON (included in this program)\n\n{python}"


def main() -> None:
    shutil.rmtree(DIST, ignore_errors=True)
    name = "LastSwitch"
    options = ["--onefile", "--name", name, "--paths", str(ROOT / "src"), "--log-level", "WARN",
               "--distpath", str(DIST), "--workpath", str(ROOT / "build"), "--specpath", str(ROOT / "build")]
    if sys.platform == "win32":
        options += ["--icon", str(ROOT / "readymade" / "icon.ico")]
    for module in UNUSED:
        options += ["--exclude-module", module]
    if sys.platform == "darwin":
        options += ["--target-arch", "universal2"]  # new and old Macs
    start = str(ROOT / "readymade" / "start.py")
    subprocess.run([sys.executable, "-m", "PyInstaller", *options, start], check=True)

    text = DIST / "LICENCES.txt"
    text.write_text(licences(), encoding="utf-8")
    # A browser drops the mark that says "this is a program" on Mac and Linux. Inside an archive it survives.
    if sys.platform == "win32":
        (DIST / f"{name}.exe").rename(DIST / f"{name}-Windows.exe")
    elif sys.platform == "darwin":
        with zipfile.ZipFile(DIST / f"{name}-Mac.zip", "w", zipfile.ZIP_DEFLATED) as archive:
            for file in (DIST / name, text):
                archive.write(file, f"{name}/{file.name}")
    else:
        with tarfile.open(DIST / f"{name}-Linux.tar.gz", "w:gz") as archive:
            for file in (DIST / name, text):
                archive.add(file, f"{name}/{file.name}")
    print("\n".join(sorted(f"{file.name}: {file.stat().st_size / 1e6:.1f} MB" for file in DIST.iterdir())))


if __name__ == "__main__":
    main()
