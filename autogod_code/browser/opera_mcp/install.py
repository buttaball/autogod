"""Make this computer's key, and the add-on's folder with that key in it. python3 -m opera_mcp.install [folder]"""
from __future__ import annotations

import os
import secrets
import shutil
import sys
from pathlib import Path

from .link import key_file, read_key

HERE = Path(__file__).resolve().parent.parent / "extension"
FLATPAK = Path.home() / ".var/app/com.opera.opera-gx"        # an Opera from Flathub sees little else of the home folder


def install(to: Path | None = None) -> Path:
    kf = key_file()
    kf.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if len(read_key()) < 32:
        with os.fdopen(os.open(kf, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
            f.write(secrets.token_hex(32))
    os.chmod(kf, 0o600)
    lib = kf.parent / "lib" / "opera_mcp"                    # for other programs of theirs that use the link themselves
    lib.mkdir(mode=0o700, parents=True, exist_ok=True)
    for f in Path(__file__).resolve().parent.glob("*.py"):
        if f.resolve() != (lib / f.name).resolve():
            shutil.copy2(f, lib / f.name)
    to = to or (FLATPAK / "opera-mcp" if FLATPAK.is_dir() else kf.parent / "extension")
    to.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(to, 0o700)
    for f in HERE.iterdir():
        if f.name != "key.js":
            shutil.copy2(f, to / f.name)
    with os.fdopen(os.open(to / "key.js", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
        f.write(f'self.OPERA_MCP_KEY = "{read_key()}";\n')
    return to


if __name__ == "__main__":
    print(f"The add-on is in {install(Path(sys.argv[1]) if len(sys.argv) > 1 else None)}")
    print("In Opera: open opera://extensions, turn on Developer mode, press Load unpacked, and pick that folder.")
