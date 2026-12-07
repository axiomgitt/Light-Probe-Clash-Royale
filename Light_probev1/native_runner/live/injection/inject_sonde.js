// Chantier 7.5 (voie « injection », decision de l'utilisateur du 23/11/2026).
//
// Fait charger la sonde LECTURE SEULE (libcrprobe.so compilee avec -DCR_PROBE_LIVE_OBSERVER=1) dans le jeu
// Null's Royale ORIGINAL (APK signe Null's, non modifie), comme le jeu charge lui-meme ses bibliotheques :
// Runtime.load0(<classe du jeu>, <chemin>) => le chargeur d'Android choisit le traducteur ARM (houdini) et l'espace de
// bibliotheques du jeu.  La sonde fait le reste dans JNI_OnLoad (libg deja chargee => initialisation directe ; sinon
// demarrage differe).
//
// Ce script NE fait RIEN d'autre : pas de crochet Frida, pas de modification du jeu, rien de cache.
// Usage (frida-tools 14.x, le REPL fournit le pont Java) :
//   frida -D 127.0.0.1:16416 -N nullsroyale.rel.free -l inject_sonde.js -q
'use strict';

const SONDE = '/data/data/nullsroyale.rel.free/files/libcrprobe.so';

function injecter() {
  Java.perform(() => {
    try {
      const GameApp = Java.use('com.supercell.titan.GameApp');
      const Runtime = Java.use('java.lang.Runtime');
      Runtime.getRuntime().load0(GameApp.class, SONDE);
      send({ ok: true, sonde: SONDE });
    } catch (e) {
      send({ ok: false, erreur: String(e), pile: e.stack || null });
    }
  });
}

if (typeof Java === 'undefined' || !Java.available) {
  send({ ok: false, erreur: 'pont Java indisponible (lancer ce script avec le CLI frida de frida-tools)' });
} else {
  injecter();
}
