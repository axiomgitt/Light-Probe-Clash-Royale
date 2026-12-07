"""Chantier 7.2 : APK « en ligne » = client Null's Royale 16.635.1 NORMAL + sonde en lecture seule.

Differences avec l'APK hors ligne (offline_build.py + build_engine_cluster_apk.ps1) :
- le chargeur en ligne n'est PAS coupe (GameApp.a() n'est pas modifie) : le jeu se connecte normalement ;
- pas d'EngineClusterApplication ni d'activites moteur supplementaires (manifeste d'origine) ;
- la sonde doit avoir ete compilee avec -DCR_PROBE_LIVE_OBSERVER=1 (verifie ici par la chaine « live observer ») ;
- seul ajout au code Java : charger libcrprobe.so juste apres libg.so, puis nativeBootstrapProbe().
Ne lance rien, ne se connecte a rien.  Le resultat doit etre installe UNIQUEMENT sur l'instance MuMu dediee au mode
en ligne (jamais sur IA=CLASH), avec l'accord de l'utilisateur.

Usage : python -m native_runner.live.build_live_apk --probe <libcrprobe.so live> [--out build/cr-ai-live.apk]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGE = ROOT / "native_runner"
JAVA = os.environ.get("CR_JAVA") or r"C:\Program Files\Eclipse Adoptium\jdk-17.0.21.10002-hotspot\bin\java.exe"
BUILD_TOOLS = Path(os.environ.get("CR_BUILD_TOOLS") or (Path(os.environ.get("LOCALAPPDATA", "")) / "Android" / "Sdk" / "build-tools" / "37.0.0"))
APKTOOL = PACKAGE / "probe/out/tools/apktool_2.12.1.jar"
APKTOOL_SHA256 = "66cf4524a4a45a7f56567d08b2c9b6ec237bcdd78cee69fd4a59c8a0243aeafa"
KEYSTORE = PACKAGE / "probe/crprobe-cluster.keystore"
LIVE_MARKER = b"live observer hooks installed"


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def run(*args: str) -> None:
    print("+", " ".join(str(a) for a in args[:4]), "...", flush=True)
    subprocess.run(args, check=True)


def patch_titan(decoded: Path) -> None:
    titan = decoded / "smali/com/supercell/titan/GameApp.smali"
    text = titan.read_text(encoding="utf-8")
    if '"crprobe"' in text:
        raise ValueError("arbre deja modifie ; repartir d'un decodage neuf de l'APK d'origine")
    pattern = (r'(    const-string v3, "g"\s+(?:\.line \d+\s+)*'
               r'invoke-static \{v3\}, Ljava/lang/System;->loadLibrary\(Ljava/lang/String;\)V)')
    text, count = re.subn(
        pattern,
        lambda m: m[0] + '\n\n    const-string v3, "crprobe"\n'
        "    invoke-static {v3}, Ljava/lang/System;->loadLibrary(Ljava/lang/String;)V\n"
        "    invoke-static {}, Lcom/supercell/titan/GameApp;->nativeBootstrapProbe()V",
        text,
    )
    if count != 1 or text.count("# direct methods") != 1:
        raise ValueError("chargement de libg introuvable dans titan/GameApp.smali (disposition inattendue)")
    text = text.replace("# direct methods",
                        "# direct methods\n.method private static native nativeBootstrapProbe()V\n.end method\n")
    titan.write_text(text, encoding="utf-8", newline="\n")
    game = (decoded / "smali/com/supercell/clashroyale/GameApp.smali").read_text(encoding="utf-8")
    if '"crprobe"' in game:
        raise ValueError("GameApp.smali (chargeur en ligne) ne doit pas etre modifie")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--probe", type=Path, required=True)
    parser.add_argument("--input-apk", type=Path, default=ROOT / "user-provided/nulls-royale.apk")
    parser.add_argument("--work", type=Path, default=Path(r"C:\analyse_sonde\build\live_apk"))
    parser.add_argument("--out", type=Path, default=ROOT / "build/cr-ai-live.apk")
    args = parser.parse_args()

    release = json.loads((PACKAGE / "supported_engine.json").read_text(encoding="utf-8"))
    if sha256(args.input_apk) != release["apk_sha256"]:
        raise SystemExit("APK d'entree different de l'APK 16.635.1 attendu")
    if LIVE_MARKER not in args.probe.read_bytes():
        raise SystemExit("cette sonde n'est pas la version lecture seule (-DCR_PROBE_LIVE_OBSERVER=1)")
    if sha256(APKTOOL) != APKTOOL_SHA256:
        raise SystemExit("apktool : empreinte inattendue")

    if args.work.exists():
        shutil.rmtree(args.work)
    decoded = args.work / "decoded"
    run(JAVA, "-jar", str(APKTOOL), "decode", str(args.input_apk), "--output", str(decoded))
    patch_titan(decoded)
    lib = decoded / "lib/arm64-v8a"
    if not (lib / "libg.so").exists():
        raise SystemExit("libg.so arm64 absent de l'arbre decode")
    shutil.copyfile(args.probe, lib / "libcrprobe.so")

    unsigned, aligned = args.work / "unsigned.apk", args.work / "aligned.apk"
    run(JAVA, "-jar", str(APKTOOL), "build", str(decoded), "--force", "--output", str(unsigned))
    run(str(BUILD_TOOLS / "zipalign.exe"), "-f", "-p", "4", str(unsigned), str(aligned))
    password = KEYSTORE.with_suffix(".keystore.pass").read_text(encoding="utf-8").strip()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    run(str(BUILD_TOOLS / "apksigner.bat"), "sign", "--ks", str(KEYSTORE), "--ks-key-alias", "crprobe-cluster",
        "--ks-pass", f"pass:{password}", "--key-pass", f"pass:{password}", "--out", str(args.out), str(aligned))
    run(str(BUILD_TOOLS / "apksigner.bat"), "verify", str(args.out))

    with zipfile.ZipFile(args.out) as archive:
        names = set(archive.namelist())
        if hashlib.sha256(archive.read("lib/arm64-v8a/libg.so")).hexdigest() != release["libg_sha256"]:
            raise SystemExit("libg.so modifie dans l'APK de sortie")
        if hashlib.sha256(archive.read("lib/arm64-v8a/libcrprobe.so")).hexdigest() != sha256(args.probe):
            raise SystemExit("sonde differente dans l'APK de sortie")
        manifest = archive.read("AndroidManifest.xml")
    if b"EngineClusterApplication" in manifest or any(n.startswith("assets/firstlight/") for n in names):
        raise SystemExit("l'APK en ligne ne doit contenir ni le moteur hors ligne ni ses ressources")
    receipt = {
        "schema": "firstlight-live-build.v1",
        "apk_sha256": sha256(args.out),
        "probe_sha256": sha256(args.probe),
        "libg_sha256": release["libg_sha256"],
        "online_loader": "unchanged",
        "probe_mode": "live-observer-read-only",
        "install_target": "instance MuMu dediee au mode en ligne uniquement (jamais IA=CLASH)",
    }
    args.out.with_suffix(".build.json").write_text(json.dumps(receipt, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, indent=2))


if __name__ == "__main__":
    main()
