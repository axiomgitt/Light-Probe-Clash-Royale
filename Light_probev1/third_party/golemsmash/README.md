---
license: mit
pipeline_tag: reinforcement-learning
tags:
  - clash-royale
  - crforge
  - towerbench
  - onnx
  - game-ai
  - reinforcement-learning
  - golem
---

# GolemSmash

Strong Golem specialist. Standalone ONNX policy (`16.635.8`, Level 11) — also plays all 200 decks from the same checkpoint.

## Deck

| Card | Form | Slot |
|---|---|---:|
| `Golem` | Normal | `0` |
| `MiniPekka` | Hero | `2` |
| `Phoenix` | Normal | `0` |
| `Bomber` | Normal | `0` |
| `Fireball` | Normal | `0` |
| `Zap` | Evolution | `1` |
| `AngryBarbarians` | Evolution | `1` |
| `DarkWitch` | Normal | `0` |

- **Tower:** `King_PrincessTowers`
- **Level:** `11` (`tower_level=11`)

## Usage

### `towerbench-eval`

```python
from bot import make

bot = make()  # device="cpu", temperature=0.25, intra_threads=1
```

Roster entry (`sys_path` pointing to this repo):

```json
{
  "factory": "bot:make",
  "args": {
    "device": "cpu",
    "temperature": 0.25,
    "sha256": "8553771c3d9bf231cba6f3b5c396ee3f4988f56d858e7ad414d32f3da4031514"
  }
}
```

### Play Locally

```bash
./gradlew :desktop:run --args="--model /path/to/model.onnx --level 11"
```

## Checksums (`SHA-256`)

- `model.onnx`: `8553771c3d9bf231cba6f3b5c396ee3f4988f56d858e7ad414d32f3da4031514`
- `bot.py`: `f7c27e4ac4c664f093a23158aff8425f62d184a66283a7d29eb03f74c533e0ff`
