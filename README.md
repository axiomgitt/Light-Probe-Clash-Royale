# Light Probe — Clash Royale Graveyard AI & Out-of-Process Probe
[![CI](https://github.com/axiomgitt/Light-Probe-Clash-Royale/actions/workflows/ci.yml/badge.svg)](https://github.com/axiomgitt/Light-Probe-Clash-Royale/actions/workflows/ci.yml)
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
👉 Download the free `.pt` weights (`v7_upd_300.pt` and `v3_upd_300.pt`) here:
**[https://huggingface.co/axiomgitt/clash-royale-graveyard-ai](https://huggingface.co/axiomgitt/clash-royale-graveyard-ai)**



<p align="center">
  <img width="48%" alt="Light AI Interface 1" src="https://github.com/user-attachments/assets/05ae975c-d158-41c2-989f-a69e797b4abe" />
  <img width="48%" alt="Light AI Interface 2" src="https://github.com/user-attachments/assets/cbbf7e37-09f4-4be9-bfa7-e3919a391da2" />
</p>


https://github.com/user-attachments/assets/11195712-b86d-48a4-8a3e-d65e62beb88a



### What's Included
- **Out-of-process probe (`probe/out/cr_reader` & `probe/cr_reader.c`)**:
  - Reads live battle state directly via `/proc/<pid>/mem` without injecting hooks, `dlopen`, `LD_PRELOAD`, or writing into the game process (Clash Royale build `160635013` x86_64).
  - Extracts players, elixir, hands/cycles, troops, towers, projectiles, area effects, and rich telemetry (`native-rich-telemetry.v3`).
- **AI Bridge & GUI (`agent/light_bridge.py`, `agent/light_launcher.py`)**:
  - Windows GUI to select models, configure device (`auto` / `cuda` / `cpu`) and mode (`Hybrid` / `Deterministic` / `Stochastic`), auto-start the probe on MuMu, and track live logs and Win/Loss stats.
  - Plays cards via ADB / raw touch input with play confirmation and match automation.
- **Bundled runtime & tools**: `native_runner/`, `outils/adb/`, `requirements.txt`, and `install.bat`.

### Requirements & Quick Start (Windows)
1. **Python 3.12+** installed (with *Add Python to PATH* checked).
2. **MuMu Player** (rooted Android x86_64, default ADB `127.0.0.1:16384`) running Clash Royale build `160635013`.
3. Download/clone this repository, then place `v7_upd_300.pt` and `v3_upd_300.pt` from **[Hugging Face](https://huggingface.co/axiomgitt/clash-royale-graveyard-ai)** into the `modele/` folder.
4. Run `install.bat` once to create `.venv` and install PyTorch & dependencies.
5. Launch `.venv\Scripts\pythonw.exe agent\light_launcher.py` (or `Light_AI_Launcher.exe`), click **Prepare probe (MuMu)**, then **Start Light AI**.
### Architecture & Internal Protocol
```text
Clash Royale (x86_64, MuMu)
  └─ /proc/<pid>/mem (read-only, no hooks)
       │
       ▼
probe/out/cr_reader (TCP 127.0.0.1:26789)
  ├─ JSON protocol: status | live-status | attest | observe | observe-atomic
  ├─ Rich telemetry: native-rich-telemetry.v3 (players, elixir, hands, entities, areas, projectiles)
  └─ Attestation: SHA-256 + libg.so build-id pinning
       │
       ▼
agent/light_bridge.py
  ├─ ObservationV1 -> PolicySessionV4 (LSTM + PPO) -> ActionV1
  └─ Executes card plays via ADB / raw touch input (tapdev.sh) with play confirmation
       │
       ▼
agent/light_launcher.py (Windows Tkinter GUI)
```
For memory offsets, vtables, and full protocol details, see [probe/READER.md](Light_probev1/probe/READER.md).

### Automated Tests
Unit tests cover geometry profiles, pending-elixir tracking, rich telemetry events, and automator guards:
```bash
python -m unittest discover -s Light_probev1/agent -p "test_light_bridge.py" -v
```
### License
Released under the [MIT License](LICENSE) (open source).

