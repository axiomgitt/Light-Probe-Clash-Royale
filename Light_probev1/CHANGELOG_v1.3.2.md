# Light AI v1.3.2

## Fixed

- Clash Royale: most cards landed one tile too low. Cards now land on the tile the model picked (80 out of 80 measured at 900x2000, against 10 out of 80 before). This applies to all models.
- SF-Net waits 0.02 s after playing a card instead of 0.25 s, so it does not decide on an old frame.

## Improved

- Faster taps: cards are now played with `fast_tap` (about 0.05 s per card instead of 0.17 s). It only touches the screen. If it cannot start, Light AI goes back to normal ADB taps.
- SF-Net now reads the game every 0.05 s (every game tick) instead of every 0.10 s.

## Good to know

- 1080x2400 and 720x1600 use the same values, scaled. They have not been measured in a real battle yet. The 80 cards were all played from the same side of the arena.
- Null's Royale placement is unchanged.

## How to update

Replace the files with the new ones, then press Stop and PLAY. `LightAI.exe` and the readers have not changed since v1.3.1.
