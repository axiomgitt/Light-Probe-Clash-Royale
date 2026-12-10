# Light AI v1.3.0

## New: GolemSmash (ONNX)

- New bridge for GolemSmash by willyy5 (https://huggingface.co/willyy5/GolemSmash, MIT license), a Golem specialist. It works on Clash Royale and Null's Royale.
- `.onnx` models are now listed next to `.pt` models; the right bridge is picked automatically.
- Full observation: hand, queue, elixir, towers, troops, buildings, spells, projectiles, zones and unit effects, plus the opponent's played cards and an estimate of their elixir.
- Evolutions: the model sees the game's own evolution counter, so it knows when its card will come out evolved. Opponent evolutions and heroes are recognised too.
- Enemy information stays what a player can see: hidden health bars stay hidden until the first hit, and the target of a launched enemy spell is not shown before it lands.

## Fixed

- Auto-play: the next battle did not start on other PCs. The taps on Play Again / OK / Battle relied on a small script that was never shipped, and failed silently. Nothing has to be installed in MuMu any more.
- The touch screen of the emulator is found automatically, with plain ADB taps as a fallback.
- A clear warning is shown when the MuMu resolution is not supported (900x2000, 1080x2400 or 720x1600).

## How to update

1. Replace the files with the ones in this archive.
2. Run `install.bat` once (it installs `onnxruntime`; without it GolemSmash does not start).
3. Download `golemsmash.onnx` from this release and put it in the `modele` folder.
4. Start `LightAI.exe`, choose GolemSmash and press Play.

Recommended deck: Golem, Mini P.E.K.K.A (hero), Phoenix, Bomber, Fireball, Zap (evolution), Elite Barbarians (evolution), Night Witch.

## Known limits

- The model was trained at level 11. On Null's Royale towers have about 60% more HP, so its level there may differ.
- The time left before a unit's next hit is not available and is sent as 0.
- Units released after the model's data version (16.635.8) are unknown to it, for example the two rangers of the evolved Archer Queen.

Read-only probe, ADB taps only, local friendly battles / private test server.
