# Light AI v1.2.0

- Probe: fixed the 3 s stalls (the battle playback rate field is no longer required to be exactly 1000), atomic ordinary/rich reads, auto-refresh of memory maps.
- Bridge: tolerant to short probe drop-outs (no more "AI exited (code 2)" on a brief loss), clamped enemy positions (no more "source point outside arena" spam).
- Auto replay in every mode: taps OK then Battle when there is no Play Again button (classic, challenges, Null's Royale).
- cr-rl / ppo: abilities are drawn from the model's own probability (they were crushed to 0 by the low temperature).
- Two ability buttons: each hero/champion ability is tapped on its own button (the hero that comes first in the deck uses the left button, the second one the right button); before, button 2 was tapped on button 1.
- New "Show unit names on board" switch: transparent, click-through overlay over MuMu with names, team colors and HP bars, smoothed for fast troops.
- Null's Royale: cards placed behind the King no longer tap the fence; a spot that keeps failing is now skipped for longer instead of being retried forever.
- Null's Royale: the heavy probe read (7-8 MB each time) is only used when the deck has a hero or champion (every 3 s), so the AI decides as fast as on Clash Royale.
- Null's Royale: troops, buildings and spells are now recognised (the Null's probe sends no object type, so the AI saw every unit as unknown objects).
- Each run folder now keeps the full AI log (bridge.log) to make problems easier to report.
- Null's Royale: new external reader (probe/out/nulls_reader). It reads the game from outside like cr_reader does for Clash Royale: no Frida, no injection, fast small reads (hero/champion abilities, evolutions, Mirror cost, projectiles, spell zones, deploy timers and unit effects included, read on every decision).
- Null's Royale: Frida is no longer needed or installed. install.bat only installs the Python dependencies; the launcher uses the external reader and shows a clear message if it does not answer.
- Null's Royale: the AI knows its side from the first second by reading the logged-in account in the game (any account, any deck); the elixir-bar check stays as a safety net.
- Fixed: "entity hitpoints must be non-negative" crash when a unit died with overkill damage.
- Logs translated to English; per-match defense report.
- New app window (LightAI.exe, Edge WebView2) with worlds, live neural decision view and session stats.

Read-only probe, ADB taps only, local friendly battles / private test server.
