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
  send({ ok: false, erreur: 'Java bridge unavailable' });
} else {
  injecter();
}
