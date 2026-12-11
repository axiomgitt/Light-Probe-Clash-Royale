# Null's Reader: feasibility notes (10/12/2026)

Goal: read a Null's Royale battle **from outside the game** (root `pread` on `/proc/<pid>/mem`, nothing written, no Frida, no injection), the same way `cr_reader` reads Clash Royale.

## Target

| | Clash Royale (cr_reader) | Null's Royale |
|---|---|---|
| Package | com.supercell.clashroyale | nullsroyale.rel.free |
| Version | 17.456 | 16.635.1 (content 16.635.93) |
| libg ABI | x86_64 | **arm64-v8a** (run through MuMu's ARM translation) |
| libg build-id | (see `attest`) | 179ac4bd38c205bc5041d372a79f1c2f929b1c30 |

The ARM translation does not get in the way: the game's ARM memory is readable as-is via `/proc/<pid>/mem` (little-endian, 64-bit pointers).

## Verified live (manager address taken from `libcrprobe` `live-status`, then read from outside)

Battle manager `V`: **same layout as CR**
- `+0x00` = 0, `+0x08` object header pointer
- `+0x60` tick, `+0x64` server tick, `+0x68` = 1000 (tick duration), `+0x70` mirrored tick
- `+0xa8` world `W`, with backlink `*(W+0x08) == V`. Unlike CR, `+0xb0`/`+0xb8` are **not** the world.

World `W`: **same as CR**
- `+0xe0 + owner*8` player, `+0x30 + owner*8` identity (account id hi/lo at +0/+4, matching the probe's accountId), `+0x88 + owner*8` deck
- deck `+0x20` slot vector (8 slots), slot `+0x10` card data
- king `W+0xe0` -> `+0x10` object manager -> `+0x08` object vector (data, cap, count)

**Different from CR (16.635 vs 17.456):**
- elixir: player **+0x2f8** (CR: +0x360), same 10000 = 1 elixir unit
- card id: card data **+0x40** (CR: +0x44)
- object: x **+0x7c**, y **+0x80**, cardId **+0xac** (CR: +0xa0 / +0xa4 / +0xd0, i.e. shifted by -0x24); owner +0x78 (confirmed)
- the object vector also holds entries that are not board objects (native ids 0 / 0xFFFFFF01): filter them, as cr_reader does with vtables

## Status (10/12/2026, evening): working

`probe/nulls_reader.c` is **generated** from `cr_reader.c` by `nulls_proto/make_nulls_reader.py` (do not edit it by hand: rerun the script after any cr_reader change). Build:

```
<ndk>/toolchains/llvm/prebuilt/windows-x86_64/bin/clang.exe --target=x86_64-linux-android24 --sysroot=<ndk>/toolchains/llvm/prebuilt/windows-x86_64/sysroot -O2 -o out/nulls_reader nulls_reader.c -lm
```

The offsets come from the Null's probe source (`cr_replay_probe.cpp`, NR16.635 build): player elixir +0x2f8, hand +0x210, cycle +0x220, card id data+0x40, cost data+0x148, form slot+0x1c; object owner +0x78, x/y +0x7c/+0x80, target +0x84/+0x88, objectIndex/secondaryIndex +0x94/+0x98, cardId +0xac; HP in component 2 (+0x10/+0x14, validated by the component->object backlink).

Field-by-field comparison with libcrprobe (`nulls_proto/compare.py`, 15 frames on the same tick): **0 differences** on 14 frames (players, hands, decks, cycles, elixir, crowns, objects, HP, positions). The only difference was one frame read while a card was being played (sub-tick); cr_reader behaves the same way on CR.

The launcher starts it first for Null's (device port 26791, forwarded to the probe port), and falls back to the Frida probe if it does not answer. The rich view (`observe-atomic`, about 19 KB) is read on every decision: hero/champion abilities (controllers at player+0x3a0, ability data at character+0x710, max charges +0xb0, cooldown +0xb8), evolution progress (player+0x2e8) and object names / dataGlobalId (object+0x48 -> +0x40). Checked live against libcrprobe: 20/20 rich frames accepted by the bridge, 0 differences (no hero/champion was in either deck, so ability values are still to be confirmed in a match that has one).

## Unit details (rich view), evening of 10/12/2026

- Object kind from vtables (libg base = mapping at file offset 0): Character 0x1a4fbb8, KingTower 0x1a50840, Projectile 0x1a50348, AreaEffect 0x1a4f9a0; components: attack/target 0x1a558b0, HP 0x1a559a0, effects/invisibility 0x1a55838 (found live with the `vtables` and `compdiag` commands). Unknown vtables fall back to the card-id rules.
- Projectile: source +0x100, target +0x108, homing +0x110, destination +0x120/+0x124, terminal +0x170, drag stage +0x189 (data+0x1b0 > 0), data id data+0x40.
- Spell zone: remaining life +0x100, parent +0x120, followed unit +0x128, related target +0x130, radius data+0x14c. Follow mode / damage fields are not ported ("unknown").
- Deployment: countdown object+0x15c, deploy time CharacterData+0x490.
- Unit components: same layout as CR (target +0x10 and attack stage +0x20 in component 0; effects, count and invisibility in component 3).
- Live check against libcrprobe (7-9 ticks apart, the injected probe is slow): attack stage 591/591, invisibility 591/591, active effects 580/591, projectiles identical; the bridge accepted 30/30 rich views.

## Card parameter and Mirror

The injected probe calls the game function libg+0xf671a0 to build `cardParameter`; an external reader cannot call it, so the reader rebuilds it (5905/5905 identical over a recorded match, then 0 differences live):
`cost << 28 | (slot + 1) << 22 | 0x3c00 | form`, hero (slot+0x1c & 2): form 2 | 0x100000, evo slot (slot+0x1c & 1): 0x80000 | (progress + 1) << 7 and form 1 only when the evolution is ready.
Mirror: copies the last card played by its owner, pointed at player+0x258 (copy at +0x270): cost = that card's cost + 1, level 0x4000, commandCardId = that card.

## AI matches with the reader (LightAI.exe)

3 matches (2 wins), abilities used 11 times, no SLOW, no rich fallback, observation 13.6 ms on average.

## Local player (logged-in account)

The engine's hand-visibility hint used by cr_reader reports both hands as visible on Null's, so it cannot tell the players apart. The reader reads the logged-in account instead: static pointer libg+0x1b7d580 -> client profile (vtable libg+0x1a26758), account id (hi, lo) at +0x18/+0x1c, repeated at +0x24 (checked). It is emitted as `localAccountId`; the bridge picks the battle player with that account first ("game account"), then falls back to remembered accounts and the elixir-bar check. Live check: 130/130 readings on the right side over 3 matches (sides 0 and 1). Works for any account and any deck.

## Unit extras, commands on their way, ability timers (11/12/2026)

Same fields as cr_reader (see READER.md), offsets from SF-Net's `third_party/sfnet/data/client_sources_v7.json` (same 16.635 layout): z +0x8c, previous z +0x90, landing tick +0xa8, heading +0xf8/+0xfc, state +0x11c, level +0x120, tags +0xb0. Commands: manager +0x38 as on CR, but x/y at +0x28/+0x2c. Checked live: 17,308 unit readings with a valid heading, 13/13 commands (12 cards, 1 ability) with the right player and place. SF-Net won its first 3 Null's battles with it (11/12/2026).

## Robustness

- Units killed with overkill damage have negative HP in memory: the reader reports 0 (the bridge also clamps HP and shield to 0).
- CR-only diagnostic commands (`proj`, `pscan`, `deploy`) are refused instead of returning values read at CR offsets.
- The launcher restarts the reader on MuMu when the local binary is newer (attested sha256).

## Not covered (yet)

- Combat event history (left empty, marked unavailable; cr_reader does not have it either).
- Spell zone follow mode and damage type, projectile homing timers (the bridge does not use them).
