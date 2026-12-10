"""Download frida-server (official Frida release) for Null's Royale mode on MuMu (Android x86_64).

Run by install.bat. Skips the download if outils/frida/frida-server is already there.
The file is checked against a pinned SHA-256 before it is kept.
"""
from __future__ import annotations

import hashlib
import lzma
import sys
import urllib.request
from pathlib import Path

VERSION = "17.26.2"  # must match the frida / frida-tools versions installed by install.bat
URL = f"https://github.com/frida/frida/releases/download/{VERSION}/frida-server-{VERSION}-android-x86_64.xz"
SHA256 = "c671eee6c39d15e57782715ff22029828a68e23c51d5c571d99080a7f6564fe6"  # decompressed binary
DEST = Path(__file__).resolve().parent / "frida" / "frida-server"


def main() -> int:
    if DEST.is_file() and hashlib.sha256(DEST.read_bytes()).hexdigest() == SHA256:
        print(f"frida-server {VERSION} already present.")
        return 0
    print(f"Downloading frida-server {VERSION} (about 45 MB)...")
    try:
        with urllib.request.urlopen(URL, timeout=120) as resp:
            data = lzma.decompress(resp.read())
    except Exception as err:
        print(f"Download failed: {err}\nNull's Royale mode needs it; Clash Royale mode works without it.")
        return 1
    if hashlib.sha256(data).hexdigest() != SHA256:
        print("Downloaded frida-server has an unexpected checksum: not saved.")
        return 1
    DEST.parent.mkdir(parents=True, exist_ok=True)
    tmp = DEST.with_suffix(".tmp")
    tmp.write_bytes(data)
    tmp.replace(DEST)
    print(f"frida-server saved to {DEST}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
