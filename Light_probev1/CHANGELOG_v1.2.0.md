# Light AI v1.2.0

- Probe: fixed the 3 s stalls (the battle playback rate field is no longer required to be exactly 1000), atomic ordinary/rich reads, auto-refresh of memory maps.
- Bridge: tolerant to short probe drop-outs (no more "AI exited (code 2)" on a brief loss), clamped enemy positions (no more "source point outside arena" spam).
- Auto replay in every mode: taps OK then Battle when there is no Play Again button (classic, challenges, Null's Royale).
- cr-rl / ppo: abilities are drawn from the model's own probability (they were crushed to 0 by the low temperature).
- Two ability buttons: each hero/champion ability is tapped on its own button (the hero that comes first in the deck uses the left button, the second one the right button); before, button 2 was tapped on button 1.
- New "Show unit names on board" switch: transparent, click-through overlay over MuMu with names, team colors and HP bars, smoothed for fast troops.
- Null's Royale mode for everyone: install.bat now installs Frida in .venv and downloads the official frida-server (checksum pinned); the Null's probe (probe/out/libcrprobe.so) is included.
- Logs translated to English; per-match defense report.
- New app window (LightAI.exe, Edge WebView2) with worlds, live neural decision view and session stats.

Read-only probe, ADB taps only, local friendly battles / private test server.
