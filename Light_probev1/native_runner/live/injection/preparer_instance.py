"""Prepare une instance MuMu EN LIGNE (root actif) pour l'IA : jeu original, frida-server, sonde.

Ne lance jamais le jeu, ne touche jamais l'ecran.  Refuse IA=CLASH (127.0.0.1:16384).
  1. verifie le root (su) ;
  2. si Null's Royale est absent : installe l'APK ORIGINAL (empreinte verifiee, signature Null's intacte) ;
  3. copie frida-server dans /data/local/tmp (si absent ou different) ;
  4. copie la sonde dans le dossier de l'appli (si absente ou differente ; le jeu est ferme avant).
"""

from __future__ import annotations

import argparse
import hashlib
import subprocess
import sys
from pathlib import Path

PACKAGE = "nullsroyale.rel.free"
ORIGINAL_APK_SHA256 = "1657dadcd3fe5e7c6f5dd3ff97e7dac51dbe52e8cbf762485afabf24ac13995c"
DEVICE_PROBE = f"/data/data/{PACKAGE}/files/libcrprobe.so"
DEVICE_FRIDA = "/data/local/tmp/frida-server"


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--adb", required=True)
    parser.add_argument("--serial", required=True)
    parser.add_argument("--apk", type=Path, required=True)
    parser.add_argument("--frida-server", type=Path, required=True)
    parser.add_argument("--probe", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.serial.strip() == "127.0.0.1:16384":
        print("REFUS : 127.0.0.1:16384 est IA=CLASH (hors ligne).")
        return 2

    def adb(*items: str, timeout: float = 120.0) -> str:
        done = subprocess.run([args.adb, "-s", args.serial, *items], capture_output=True, text=True, timeout=timeout)
        return ((done.stdout or "") + (done.stderr or "")).strip()

    def su(command: str) -> str:
        return adb("shell", f"su -c '{command}'")

    subprocess.run([args.adb, "connect", args.serial], capture_output=True, text=True, timeout=30)
    if "uid=0" not in su("id"):
        print("ECHEC : pas de root sur cette instance. Activer le root dans les reglages MuMu, redemarrer l'instance.")
        return 1
    print("root : OK")

    if f"package:{PACKAGE}" not in adb("shell", "pm", "list", "packages", PACKAGE):
        if sha256(args.apk) != ORIGINAL_APK_SHA256:
            print("ECHEC : l'APK du dossier n'est pas l'original attendu (empreinte differente).")
            return 1
        print("installation du jeu original (1 a 2 minutes)...")
        print(adb("install", str(args.apk), timeout=900).splitlines()[-1:])
    else:
        print("jeu deja installe")
    installed = adb("shell", "pm", "path", PACKAGE).splitlines()[0].replace("package:", "").strip()
    print("APK installe :", "ORIGINAL" if ORIGINAL_APK_SHA256 in su(f"sha256sum {installed}") else "AUTRE (attention)")

    local_frida = sha256(args.frida_server)
    if local_frida not in su(f"sha256sum {DEVICE_FRIDA} 2>/dev/null"):
        adb("push", str(args.frida_server), DEVICE_FRIDA, timeout=300)
        su(f"chmod 755 {DEVICE_FRIDA}")
    print("frida-server :", "OK" if local_frida in su(f"sha256sum {DEVICE_FRIDA}") else "ECHEC")

    local_probe = sha256(args.probe)
    if local_probe not in su(f"sha256sum {DEVICE_PROBE} 2>/dev/null"):
        adb("shell", "am", "force-stop", PACKAGE)
        adb("push", str(args.probe), "/data/local/tmp/libcrprobe.so")
        owner = su(f"stat -c %u /data/data/{PACKAGE}").split()[0]
        su(f"mkdir -p /data/data/{PACKAGE}/files; rm -f {DEVICE_PROBE}; cp /data/local/tmp/libcrprobe.so {DEVICE_PROBE}; "
           f"chown -R {owner}:{owner} /data/data/{PACKAGE}/files; chmod 755 {DEVICE_PROBE}; "
           f"restorecon -R /data/data/{PACKAGE}/files")
    print("sonde :", "OK" if local_probe in su(f"sha256sum {DEVICE_PROBE}") else "ECHEC")
    print("Instance prete. Lancer 1_INJECTION_AUTOMATIQUE puis le jeu.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
