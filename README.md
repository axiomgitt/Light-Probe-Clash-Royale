# Light Probe — Clash Royale Graveyard AI & Out-of-Process Probe
[![CI](https://github.com/axiomgitt/Light-Probe-Clash-Royale-AI/actions/workflows/ci.yml/badge.svg)](https://github.com/axiomgitt/Light-Probe-Clash-Royale-AI/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Hugging Face](https://img.shields.io/badge/Hugging%20Face-Weights-yellow)](https://huggingface.co/axiomgitt/clash-royale-graveyard-ai)
[![Discord](https://img.shields.io/badge/Discord-Join-5865F2)](https://discord.gg/cQN77Ngv7)
> ⚠️ **Educational & Research Disclaimer**
> This repository is strictly for **educational and learning purposes**.
> **Do NOT use it on Ladder or in online matchmaking.** It is intended solely for **Training Camp** or **Friendly Battles** against willing participants.

Open-source Windows package featuring a **Clash Royale AI with free weights for Graveyard**, trained via **imitation learning on replays** followed by **PPO on RoyaleSIM**, paired with a **read-only x86_64 memory probe** (`cr_reader`).

> **Note:** The AI is not perfect yet — if you know RL / Clash Royale AI and want to help improve the models, probe, or bridge, contributions and feedback are very welcome!
>
> 💬 **Discord:** https://discord.gg/cQN77Ngv7

### Model Weights (Hugging Face)
👉 Download the free Light `.pt` weights (`v7_upd_300.pt` and `v3_upd_300.pt`) here:
**[https://huggingface.co/axiomgitt/clash-royale-graveyard-ai](https://huggingface.co/axiomgitt/clash-royale-graveyard-ai)**

> 🎯 **Level:** these free weights play at an **intermediate level**.
> 💪 **Want stronger models?** Join us on **[Discord](https://discord.gg/cQN77Ngv7)**.

**Other compatible models:** [GolemSmash](https://huggingface.co/willyy5/GolemSmash) by willyy5 (download `model.onnx`, no need to rename it), cr-rl / PPO, Buttercup and SF-Net (Clash AI). Light AI picks the right bridge by itself.

> **SF-Net:** the bridge and its code are included, but the model file is not public, at its author's request.

<p align="center">
  <img width="80%" alt="Light AI and MuMu with unit names overlay" src="https://github.com/user-attachments/assets/c3cb1e16-4fce-4937-8ddb-50f92beb4f44" />
</p>

### What's Included
- **Out-of-process probes (`probe/cr_reader.c` for Clash Royale, `probe/nulls_reader.c` for Null's Royale)**:
  - Reads live battle state directly via `/proc/<pid>/mem` without injecting hooks, `dlopen`, `LD_PRELOAD`, or writing into the game process (Clash Royale build `160635013` x86_64, Null's Royale `16.635`).
  - Extracts players, elixir, hands/cycles, troops, towers, projectiles, area effects, and rich telemetry (`native-rich-telemetry.v3`).
- **Light AI app (`LightAI.exe`) & AI bridge (`agent/light_bridge.py`)**:
  - Windows app to pick the world (Clash Royale / Null's Royale), the model and bridge (V4, cr-rl / PPO, Buttercup, GolemSmash, SF-Net), the device (`auto` / `cuda` / `cpu`) and the mode (`Hybrid` / `Deterministic` / `Stochastic`). It prepares the probe on MuMu and shows the live neural decision, logs and Win/Loss stats.
    - Plays cards and hero / champion abilities via screen taps only (`fast_tap`, or ADB taps as a fallback), with play confirmation and match automation (auto replay in every mode).
  - Optional **"Show unit names on board"** overlay over MuMu: names, team colors and HP bars (display only, click-through).
- **Bundled runtime & tools**: `native_runner/`, `outils/adb/`, `requirements.txt`, and `install.bat`.

### One launcher, two worlds: Clash Royale & Null's Royale
`LightAI.exe` runs the same AI on two games. Pick the world in the left sidebar (**Ctrl+1** / **Ctrl+2**):

| | 🟡 Clash Royale | 🟣 Null's Royale |
| --- | --- | --- |
| Where to play | Training Camp / Friendly Battles | Private test server |
| Probe | `cr_reader`: out-of-process, read-only (`/proc/<pid>/mem`), nothing loaded into the game | `nulls_reader`: out-of-process, read-only (`/proc/<pid>/mem`), no Frida, nothing loaded into the game |
| Game build | Clash Royale `160635013` (x86_64) | `nullsroyale.rel.free` (`16.635`) |
| Inputs | Screen taps only | Screen taps only |

- **Each world keeps its own settings**: model, bridge, device, mode and match count are saved per world.
- **Same models, same bridge**: every bridge works in both worlds. The models were trained on game data `16.635`, the version used by Null's Royale.
- **Prepare probe** installs the right probe for the selected world: `cr_reader` for Clash Royale, `nulls_reader` for Null's Royale.
- **Auto replay** works in both: *Play Again* when it exists, otherwise *OK* then *Battle*.

> Null's Royale mode needs Null's Royale `16.635` installed in MuMu. Frida is no longer needed.

### Requirements & Quick Start (Windows)
1. **Python 3.12+** installed (with *Add Python to PATH* checked).
2. **MuMu Player** (rooted Android x86_64, default ADB `127.0.0.1:16384`) running Clash Royale build `160635013` (and/or Null's Royale). Set the MuMu resolution to **900x2000**, **1080x2400** or **720x1600**.
3. Download/clone this repository, then put your model (`.pt` or `.onnx`, see above) into the `Light_probev1/modele/` folder.
4. Run `install.bat` once to create `.venv` and install PyTorch, ONNX Runtime & the other dependencies.
5. Launch `LightAI.exe`, pick a world, click **Prepare probe (MuMu)**, then **PLAY**.

### Architecture & Internal Protocol
```text
Clash Royale (x86_64, MuMu)          Null's Royale (MuMu)
  └─ /proc/<pid>/mem (read-only)       └─ /proc/<pid>/mem (read-only)
       │                                    │
       ▼                                    ▼
probe/out/cr_reader ──► TCP 127.0.0.1:26789 ◄── probe/out/nulls_reader
  ├─ JSON protocol: status | live-status | attest | observe | observe-atomic
  ├─ Rich telemetry: native-rich-telemetry.v3 (players, elixir, hands, entities, areas, projectiles)
  └─ Attestation: SHA-256 + libg.so build-id pinning
       │
       ▼
agent/light_bridge.py
  ├─ ObservationV1 -> model session (V4 / cr-rl PPO / Buttercup / GolemSmash / SF-Net) -> ActionV1
  └─ Executes card plays and abilities via ADB taps with play confirmation
       │
       ▼
LightAI.exe (agent/light_app.py) + agent/board_overlay.py (unit names overlay)
```
For memory offsets, vtables, and full protocol details, see [READER.md](Light_probev1/probe/READER.md) and [NULLS_READER.md](Light_probev1/probe/NULLS_READER.md).

### Automated Tests
Unit tests cover geometry profiles, pending-elixir tracking, rich telemetry events, and automator guards:
```bash
python -m unittest discover -s Light_probev1/agent -p "test_light_bridge.py" -v
```

### License
Light AI is released under the [MIT License](LICENSE). Third-party models keep their author's terms: GolemSmash is MIT, and the SF-Net code in `third_party/sfnet` is shared with its author's agreement and is not covered by Light AI's license.
