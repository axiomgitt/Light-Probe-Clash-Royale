"""Injection AUTOMATIQUE de la sonde lecture seule dans Null's Royale (instance EN LIGNE seulement).

Surveille l'instance ; a chaque nouveau lancement du jeu (nouveau processus) :
  1. attend quelques secondes (chargement de libg) ;
  2. verifie que la sonde copiee dans l'appli a exactement l'empreinte du fichier local ;
  3. demarre frida-server (root), injecte ``inject_sonde.js`` par le port relaye 27042, ARRETE frida-server ;
  4. verifie ``live-status`` (mode live-observer, lecture seule).
Si la sonde repond deja (jeu non relance), il ne fait rien.  Ne touche jamais l'ecran, ne lance jamais le jeu.

Usage :
  .venv\\Scripts\\python.exe -m native_runner.live.injection.auto_injecter            (surveille jusqu'a Ctrl+C)
  .venv\\Scripts\\python.exe -m native_runner.live.injection.auto_injecter --une-fois
"""

from __future__ import annotations

import argparse
import hashlib
import json
import socket
import subprocess
import sys
import time
from pathlib import Path

PACKAGE = "nullsroyale.rel.free"
DEVICE_PROBE = f"/data/data/{PACKAGE}/files/libcrprobe.so"
FRIDA_SERVER = "/data/local/tmp/frida-server"
HERE = Path(__file__).resolve().parent


def log(message: str) -> None:
    print(time.strftime("%H:%M:%S"), message, flush=True)


class Instance:
    def __init__(self, adb: str, serial: str) -> None:
        if serial.strip() == "127.0.0.1:16384":
            raise SystemExit("127.0.0.1:16384 est IA=CLASH (hors ligne) : refus")
        self.adb, self.serial = adb, serial

    def run(self, *args: str, timeout: float = 30.0) -> str:
        done = subprocess.run([self.adb, "-s", self.serial, *args], capture_output=True, text=True,
                              timeout=timeout)
        return (done.stdout or "").strip()

    def su(self, command: str) -> str:
        return self.run("shell", f"su -c '{command}'")

    def game_pid(self) -> int | None:
        text = self.run("shell", "pidof", PACKAGE)
        return int(text.split()[0]) if text else None


def live_status(port: int) -> dict | None:
    """Meme protocole que NativeClashEnv (une ligne JSON par commande)."""
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=3.0) as sock:
            sock.sendall(b"live-status\n")
            data = b""
            while not data.endswith(b"\n"):
                chunk = sock.recv(65536)
                if not chunk:
                    break
                data += chunk
        value = json.loads(data.decode("utf-8"))
        return value if value.get("mode") == "live-observer" and value.get("readOnly") is True else None
    except (OSError, ValueError):
        return None


def inject(instance: Instance, pid: int, frida: str, local_sha: str) -> bool:
    device_sha = instance.su(f"sha256sum {DEVICE_PROBE}").split()[:1]
    if device_sha != [local_sha]:
        log(f"REFUS : sonde de l'appli {device_sha} != fichier local {local_sha[:8]}...")
        return False
    instance.su(f"nohup {FRIDA_SERVER} >/data/local/tmp/frida-server.log 2>&1 &")
    try:
        time.sleep(4)
        instance.run("forward", "tcp:27042", "tcp:27042")
        # --frida peut etre frida.exe, ou le python.exe d'un environnement Frida (dossier copie : frida.exe y garde
        # le chemin de son ancien environnement, « python -m frida_tools.repl » non).
        prefix = [frida, "-m", "frida_tools.repl"] if Path(frida).name.lower() == "python.exe" else [frida]
        done = subprocess.run([*prefix, "-H", "127.0.0.1:27042", "-p", str(pid), "-l", str(HERE / "inject_sonde.js"),
                               "-q", "-t", "15"], capture_output=True, text=True, timeout=120)
        output = (done.stdout or "") + (done.stderr or "")
        ok = "'ok': True" in output
        log("injection " + ("OK" if ok else "ECHEC : " + output.strip()[-300:]))
        return ok
    finally:
        # 23/11/2026 : le jeu est tombe dans le thread de l'agent Frida pendant son retrait (DeleteGlobalRef), juste
        # quand frida-server etait arrete, 19 s apres le lancement.  On laisse l'agent finir de se retirer.
        time.sleep(3)
        instance.su(f"kill $(pidof frida-server) 2>/dev/null")
        instance.run("forward", "--remove", "tcp:27042")
        log("frida-server arrete")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--adb", default=str(Path(__file__).resolve().parents[3] / "outils" / "adb" / "adb.exe"))
    parser.add_argument("--serial", default="127.0.0.1:16416")
    parser.add_argument("--frida", default=str(Path(__file__).resolve().parents[3] / "outils" / "frida_env" / "Scripts" / "python.exe"))
    parser.add_argument("--probe", type=Path, default=Path(__file__).resolve().parents[3] / "probe" / "out" / "libcrprobe.so")
    parser.add_argument("--port", type=int, default=26790)
    # 45 s : injecter pendant le chargement du jeu (12 s auparavant) l'a fait planter au retrait de Frida (23/11/2026).
    parser.add_argument("--wait-after-launch", type=float, default=45.0)
    parser.add_argument("--une-fois", action="store_true")
    args = parser.parse_args(argv)

    instance = Instance(args.adb, args.serial)
    local_sha = hashlib.sha256(args.probe.read_bytes()).hexdigest()
    log(f"surveillance de {args.serial} (sonde {local_sha[:8]}...) ; Ctrl+C pour arreter")
    handled: int | None = None
    seen_since: dict[int, float] = {}
    while True:
        instance.run("forward", f"tcp:{args.port}", "tcp:26789")
        pid = instance.game_pid()
        if pid is not None and pid != handled:
            status = live_status(args.port)
            if status is not None:
                log(f"jeu pid {pid} : sonde deja active (captures={status.get('captures')})")
                handled = pid
            else:
                started = seen_since.setdefault(pid, time.monotonic())
                if time.monotonic() - started >= args.wait_after_launch:
                    log(f"jeu pid {pid} lance : injection")
                    if inject(instance, pid, args.frida, local_sha):
                        time.sleep(2)
                        status = live_status(args.port)
                        log("live-status : " + (json.dumps(status) if status else "PAS DE REPONSE"))
                        handled = pid if status else None
                    else:
                        handled = pid  # pas de nouvel essai en boucle : relancer le jeu ou le programme
        if args.une_fois and handled is not None:
            return 0
        time.sleep(2)


if __name__ == "__main__":
    sys.exit(main())
