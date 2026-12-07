# IA en ligne (combat amical Null's) — mode d'emploi

Règle : **combat amical Null's seulement, contre une personne d'accord** (jury, tests). Jamais en classé, jamais
contre des inconnus, jamais sur le jeu officiel Supercell. **Chaque connexion en ligne demande l'accord de
l'utilisateur.** IA=CLASH reste hors ligne : rien de ce qui suit ne s'y fait. On ne cache pas l'IA aux contrôles
de Null's : s'ils refusent, on arrête.

## Voie retenue (23/11/2026) : jeu ORIGINAL + sonde injectée
L'APK re-signé (`build/cr-ai-live.apk`) est **refusé par Null's** : le chargeur `xyz/daniillnull/WildCat` compare
le certificat de l'APK à celui de Null's (`7107a093…`) et s'arrête sinon (journal : `WildcatLoader: Loaded with
status: The1001`). On ne contourne pas. Décision de l'utilisateur : **ne pas re-signer**, sonde **injectée** dans le
jeu original non modifié (`nr_16.635.1_release_951fe421.apk`, `1657dadc…`).

| Pièce | Fichier | État |
| --- | --- | --- |
| Sonde lecture seule | `probe/cr_replay_probe.cpp` avec `-DCR_PROBE_LIVE_OBSERVER=1` → `C:\analyse_sonde\build\live_on\libcrprobe.so` (`f44e2bae…`) | compilée ; **jamais lancée en ligne** |
| Injection | `native_runner/live/injection/inject_sonde.js` (Frida) | écrit, **jamais lancé** |
| Boucle en direct | `native_runner/live/live_agent.py` | testée hors ligne sur IA=CLASH (touchers simulés) |
| Touchers | `native_runner/live/touch.py` | positions **à vérifier** (étape 7.6) |

Frida (licence wxWindows, permissive) — versions choisies (publiées le 06–07/11/2026), empreintes officielles :
- `frida-server-17.26.2-android-x86_64.xz` (44 915 484 octets),
  `sha256:1f03e1bd3800618f6e6b4a978b84a7d093a2bdefd42722eb3f27e4c3bbfd2139` (GitHub frida/frida, release 17.26.2) ;
- PyPI `frida==17.26.2` (`frida-17.26.2-cp37-abi3-win_amd64.whl`, 61 254 364 octets,
  `60a77e5ff364cee68ee627fe1833bf872e28cb8bff966b62208ca7828fdaa34f`) et `frida-tools==14.13.0`
  (`7dbf25e52b5308e0c3e10f922a61207a35a74a92555b84c08e1b537604d0ce77`), dans un environnement séparé
  `C:\outils\frida-venv` (pas dans le `.venv` du projet).

La sonde ne fait que lire : pas de contrôle du temps, pas d'injection de commande, pas d'interception des touchers ;
son port (127.0.0.1:26789 dans l'instance) refuse tout sauf la lecture. L'IA joue par **deux touchers adb**.

## Étapes (une par une ; chaque « moi » = accord de l'utilisateur à ce moment-là)
1. **Toi** : activer le root sur l'instance « device » (réglages MuMu), la redémarrer.
2. **Moi** : désinstaller l'app re-signée de « device » ; installer l'APK original (`1657dadc…`), vérifier son
   empreinte et son certificat.
3. **Moi** : télécharger Frida (fichiers ci-dessus), vérifier les empreintes ; pousser `frida-server` dans
   `/data/local/tmp` et le démarrer en root ; copier la sonde dans `/data/data/nullsroyale.rel.free/files/`
   (propriétaire = l'appli, `chmod 755`, `restorecon`).
4. **Toi** : lancer le jeu (connexion en ligne), mise à jour, créer le **compte Null's dédié**, noter son tag.
5. **Moi** : au menu, `frida -D 127.0.0.1:16416 -N nullsroyale.rel.free -l inject_sonde.js -q`, puis
   `adb logcat -s CRNativeProbe` : attendre `live observer hooks installed=1`. Arrêter frida-server ensuite.
6. **7.6** : capture d'un vrai combat amical → positions des cartes / cases, sens gauche-droite, ordre des cartes.
7. **7.7 — observation (aucun toucher)** :
   ```
   adb -s 127.0.0.1:16416 forward tcp:26790 tcp:26789
   python -m native_runner.live.live_agent --serial 127.0.0.1:16416 --account-tag <#TAG> --observe-only --artifact-dir runs/live/obs1
   ```
8. **7.8 — l'IA joue** : même commande sans `--observe-only`.
9. **Après chaque combat** : ne **pas** toucher « OK » (le client 16.635.1 plante) ; fermer et relancer l'appli.
   La sonde est à réinjecter à chaque relance (étape 5).

## Risques et limites
- Jamais testé : Frida voit le processus x86_64 (ART) ; la sonde ARM est chargée par le traducteur houdini via
  `Runtime.load0`. Si `load0` est refusé ou si le chemin n'est pas permis, autre essai : `System.load` depuis la
  classe du jeu.
- Null's (WildCat) contacte ses serveurs et connaît `ERR_UNSUPPORTED_EMULATOR` ; la sonde modifie le code de libg
  en mémoire (crochets). S'ils le détectent et refusent : on arrête (plan de secours f).
- Capacité des champions non touchée (refus propre). Délai : touchers + réseau, en plus des 20 ticks du jeu.
- Si `GameStateManager::step` n'est pas appelé en vrai combat, `live-status` reste `active:false` → arrêt.
- Ancien APK re-signé : `build/cr-ai-live.apk` et `build_live_apk.py` gardés pour l'historique, **à ne plus
  utiliser**.
