# Out-of-Process Reader — Status Report (30/11/2026)

Goal: read battle state **without writing anything into the game process** (no hooks, no `dlopen`, no `LD_PRELOAD`, no threads, no sockets inside the game). Only a root binary reads `/proc/<pid>/mem`. This is the `mumu-live-reader-v2` approach, and it is the only one that survives memory integrity checks.

Nothing is written to the game: this document records what is **proven** on build 160635013 x86_64 and what remains to be done. Everything is read-only.

## Battle Manager Discovery: Validated

There is **no global pointer** to the battle manager in `libg`, and its address changes on every launch (ASLR). Discovery is therefore done by structural signature, not by RVA.

`probe/cr_find.c` (read-only) searches `rw-p` regions for a value `V` such that:

| Condition | Meaning |
|---|---|
| `*(V+0x08)` non-null and `*(*(V+0x08))` inside `libg` | vtable object header |
| `u32(V+0x60) > 0`, `<= u32(V+0x64)`, `<= 60000` | battle tick ≤ server tick |
| `u32(V+0x68) == 1000` | tick duration |
| `W = *(V+0xa8)` non-null, `*(W+0x08) == V` | world pointer, with backlink to `V` |
| `*(W+0xe0) != 0` | world King Tower |

Measured result in battle: **a single candidate**, matching the manager captured by the hooked probe (`manager` from `live-status`). Stale managers left over from previous battles are eliminated by the `*(W+0x08) == V` backlink and clock consistency checks.

Cost: ~12 s for 990 MB of `rw-p` regions. Done **once per battle**, then revalidated in place (re-reading `*(V+0x08)` and the vtable) on every cycle; rescans if revalidation fails.

Other useful fields confirmed at the same location:

- `+0x60` / `+0x64`: tick / server tick; `+0x70`: mirrored tick.
- `+0xa8`: world. `+0xb0` / `+0xb8`: same pointer (duplicate).
- `+0x80`, `+0x84`: card index / entity count.
- The manager **does not have a vtable at +0**: `+0x00` is 0, `+0x08` holds the object header. Do not confuse with the old `manager+0x90 = object` layout.

## Measured Pitfalls

- `BattleManager` (vtable `libg+0x1A66D10`, single instance, `+0x90` → manager) does **not exist in all battle modes**: absent in Clan Boat battles, present in standard battles. Good shortcut when present, bad as a sole anchor.
- Worlds from finished battles remain readable for a long time: `+0xe0` and the graph may still look valid while nothing advances. Hence the `*(W+0x08) == V` backlink requirement.
- `ro.debuggable=0` + MuMu tracer: `PTRACE_ATTACH` is denied. Only `/proc/<pid>/mem` is usable (`pread`/`pwrite`), and `chmod` on `/proc/<pid>/mem` is also denied.
- `/proc/<pid>/environ` has size 0: unusable as a marker.

## Observation Port: Done, Parity Measured

`probe/cr_reader.c` serves the same protocol (`status`, `live-status`, `attest`, `observe`, `observe-atomic`) on the probe port (26789 for the launcher, 26790 for comparisons) and produces the bridge JSON. Measurements:

- finished battle: tick, `ended`, `finalized`, `winner`, `crownsRaw`, players, hands, decks, and objects **identical** to the hooked probe, field for field;
- live battle (30/11): `live_diff.py` 12/12 identical frames (0 diffs), `cmp_fields.py` 0 diffs across 8 frames (6 on the exact same tick), `cmp_readers.py` identical on the same tick (348) including `crownsRaw` and player order;
- remaining differences are documented below.

Implementation details:

- **Consistent snapshot, reset buffer.** The engine advances while reading: `observe` re-reads the tick afterward and retries if it changed. Every attempt starts from an empty buffer: otherwise `observe-atomic` stacked attempts in the same response when no battle was found and produced invalid JSON (`{"ok":true,"ordinary":{"ok":false…{"ok":false…`). Fixed, and the loop aborts immediately when no tick is readable.
- **Targeted discovery.** Scans by increasing region size (the manager lives in small native heap regions), checking the last manager's region first, and native heap before Java heap. A full 4 GB scan takes ~30 s; this approach takes under 1 second.
- **End-of-match detachment.** A manager's memory remains readable after the result: as soon as the world is finalized, the manager is marked dead and discovery is restarted every 1.5 s without stopping reads, so the finished match stays served (`ended`). The scanner skips it afterward, and if the same pointer reappears it is reactivated (new generation).
- **Consistent snapshot.** The engine advances during reads: `observe` re-reads the tick afterward and retries if it moved. `observe-atomic` also requires the exact same tick for both views.
- **Local side without virtual call.** The engine flag is `virtual(deck, +0x68)` = `getter(+0x78) == 0`; the getter counts non-null slots in the deck (falling back to `+0x3c` when the count is `<= 0`). The reader replays this getter read-only, then falls back to the cached count, then to hand readability. The selected count is **shared** with the probe via `/data/local/tmp/liveread_account`.
- **Card cost and descriptor.** Cost is `card_data + 0x148` (verified against displayed values). The compact descriptor is reconstructed: cost in bits 28+, `slot+1` in 22+, level in 11+, form in 0..3 (matching `rich_telemetry_adapter.py`).
- **Card name.** `libg` SSO string at `card_data + 0x28` (`{ptr, length +0x04, buffer +0x08}`), validated as UTF-8 before emission.
- **Compliant rich telemetry.** `observe-atomic` serves `native-rich-telemetry.v3` with the exact field set expected by `rich_telemetry_adapter.py`: `provenance`, `capabilities`, `combatEvents` envelope (advertised `unavailable`, no hooks), players indexed by owner, and `entityKey`/shield/projectile/effects objects. `bind_rich_telemetry` accepts the ordinary/rich pair so the AI no longer falls back. Entity keys follow `[side, -2, id]`.
- **Area effect.** Detected via vtable `libg+0x1b163a0` and data family `dataGlobalId / 1e6 == 22`, then described by `followMode` (`data+0x1a0`), `radius` (`data+0x14c`), `hitSpeed` (`data+0x100`), damage flag (`data+0x1e0`), `lifetime` (`object+0x100`), and the three references `+0x120`/`+0x128`/`+0x130`. A null reference is emitted as "validated, absent" (`key: null`, `validated: true`); present references are resolved against the vector only if the ID is unique.

Area measurement (Freeze, `28000005` / `22000001`, played three times): both readers return **field-for-field identical** objects and descriptions, including on **strictly equal ticks** (`1103`/`1103` and `1109`/`1109`, `0` diffs, no ignored fields; identical payload sizes, 15455 and 15454 bytes). Duration decreases as expected (1100 → 800 → 500). The only possible difference is `lifetimeMs`, and only when two reads cannot land on the same tick: `probe/catch_zone.py` aligns reads and otherwise excludes that field with a notice.

## Known Differences

- Missing `0x20000` bit in descriptor: present on some cards (observed on two common opponent cards); it is neither cost, slot, nor form. Neither the bridge nor `rich_telemetry_adapter.py` validates it; impact is cosmetic.
- Intentionally partial rich telemetry (hookless): `activeEffects`, `attackSequenceStage`, `invisibleCount`/`visibilityState`, component runtimes (resource, periodic modifier, capture, relocate), player abilities/evolutions, and `combatEvents` remain `null`/`false`. Object targets (`targetEntityKey`) are `null`; `targetX/targetY` coordinates remain in the ordinary view. `zone` is emitted only in the ordinary view (the rich contract does not accept it yet).
- `hp`/`maxHp`/`shield` rely on the same helpers as the hooked probe (verified offsets), not yet compared across a battle where they vary.
- A zone's `terminal` only becomes `true` if remaining duration becomes **negative** (matching `cr_replay_probe.cpp`); at zero, the object disappears first. An AI checking `terminal` on an expired effect must therefore treat `lifetimeMs <= 0` as finished.
- **A restarted reader does not rediscover an already-finished battle**: discovery only keeps managers whose world is alive. Started on the result screen, it replies `no battle manager`; the bridge waits for the next match. Start the reader before or during battle.
- **`input tap` is ignored on the result screen** (`InputManager` injection is ignored by that view). `agent/assets/tapdev.sh` writes raw touch events directly (`/dev/input/event4`, 900x1600 space) and works: `su 0 sh /data/local/tmp/tapdev.sh X Y`. During battle, `input tap` still works. The launcher pushes the script and the bridge automator (`MatchAutomator`) uses it for "OK" and "Battle": **chaining matches no longer requires restarting the game**. Closing the game remains useful to reset from a clean state.

## Build 160635013 Update (01/12/2026) — Verified Offsets & Diagnostics

Binary `probe/out/cr_reader` (`sha256: 5893cb71d974e6ec41a632d41fa9edd292d28d407baa9eb92ce473e02b690293`).

### `libg.so` Vtables (relative to `g_base`)
- `kCharacterVtable = 0x01cac170`
- `kKingTowerVtable = 0x01cace08`
- `kProjectileVtable = 0x01cac908`
- `kAreaEffectVtable = 0x01cabf58`
- `kAuxiliaryVtable = 0x01cac398`
- `kTypeSixVtable = 0x01cac6f0`
- `kCompType0Vtable = 0x01cb3108` (movement/target/attack), `kCompType3Vtable = 0x01cb3090` (buffs/invisibility)

### Rich Components (`Character` / `Tower`, validated via `compdiag`)
- `object+0x18`: component vector (`cap +0x20`, `count +0x24`, backlink `+0x08 == object`).
- **Slot 0 (`kCompType0Vtable`)**: `+0x10` = pointer to target entity (`targetEntityKey` / `targetEntityValidated`), `+0x20` = `attackSequenceStage`.
- **Slot 3 (`kCompType3Vtable`)**: `+0x18` = `entries`, `+0x20` = `cap`, `+0x24` = `count`, `+0x34` = `invisibleCount` (`visibilityState`), and each `0x70` entry provides `remainingMs` (`+0x08`), `BuffAsset` (`+0x18`, `buffGlobalId` family `9xxxxxx` + name `+0x28`), and `sourceEntityKey` (`+0x38`).

### Player / Deck / Hand Offsets
- Players on `world`: `0x360` (with `0x148` / `0x150` for slots/hand/cycle).

### Deploy Delay (`Deploy`)
- `obj+0x188`: `deployRemainingMs` (ms, counts down `1000 → 0`, `-50` per tick).
- `obj+0x184`: same counter offset by 1 tick.
- `charData+0x4a4`: static `deployTimeMs` (`1000` ms for a building).
- Old offsets `0x174/0x178/0x198/0x19c/data+0x490/0x494` are invalid on this build.

### Area (`AreaEffect`, e.g., Freeze `28000005` / `22000001`)
- `data+0x44`: `dataGlobalId` (family `22xxxxxx`).
- `data+0x154`: actual radius (`3000` for Freeze; `data+0x150` and `data+0x16c` are `3500`, secondary range).
- `obj+0x128`: remaining time in ms (`lifetimeMs`, decreases by 1 ms/ms; `obj+0x124` is the level).
- `data+0x1a4`: `followMode` (`0..4`), `data+0x104`: `hitSpeed`, `data+0x1e4`: `canDamage`.
- `obj+0x144` / `+0x14c` / `+0x154`: `creator` / `follow` / `target` pointers.

### Projectile (`kProjectileVtable`)
- `data+0x40`: `projectileDataGlobalId` (`136` = `ElectroSpiritProjectile`, etc.).
- `obj+0x120`: source entity native ID (resolved via `resolve_ref_id`, pointer fallback `obj+0x140`).
- `obj+0x130`: pointer to target entity (proven by `pscan` on tower shots; `0` for ground spells like Goblin Barrel → `targetEntityKey: null, targetEntityValidated: true`).
- `obj+0x148` / `+0x14c`: `destinationX` / `destinationY` (`obj+0x154`/`+0x158` = start point, not exposed).
- `data+0x194`: `guided`, `data+0x20c`/`+0x210`: `homingTimeMs`/`homingMinDistance`, `data+0x1b0` + `obj+0x189`: `dragStage`, `obj+0x194`: `terminal`.

### Unit Extras, Commands on Their Way, Ability Timers (measured 2026-12-11 on a full battle, Clash Royale only)

Only in the ordinary view (`READ_EXTRAS`; off in `nulls_reader.c`, whose offsets differ).

- Object: `z` +0xb0, `previousZ` +0xb4, `landTick` +0xcc, `headingX/Y` +0x120/+0x124 (norm 256), `stateRaw` +0x144 (4 deploying, 6 underground), `levelRaw` +0x148 (level - 1). `targetX/targetY` (+0xa8/+0xac) are the position one tick earlier. `secondaryIndex` is the owner's play number, from 0.
- `tags` +0xd8 (64 bits, checked 2026-12-11 on live units): 3 CHARGING (battle ram), 2 DASHING (bandit), 5 ATTACKING, 20 INACTIVE (sleeping king tower), 23 TAKING_DAMAGE, 25 ABILITY_DISABLED, 38 COMBAT_DISABLED, 45 CAPTURED, 50 CASTING_ABILITY, 59 ABILITY_PENDING (the last two never seen yet).
- `commands`: manager +0x38 -> list (data +0x08, count +0x14). Command: tap tick +0x10, account +0x14/+0x18, caster object +0x28 (ability), x/y +0x2c/+0x30, card data +0x38, card parameter +0x48, play number +0x50 (from 1). A card lands 20 ticks after its tap; the client knows it about 10 ticks before.
- `abilityTimers`: both players' ability controllers (same fields as `abilityRuntime`).
- `observe-atomic` reads both views again when a unit changed between them without the tick moving (`seal`); this was the cause of `rich object authoritative identity fields mismatch`.

### Built-in Diagnostic Commands in `cr_reader`
- `vtables`: lists active object vtables (quick recalibration after a game update).
- `proj`: inspects projectile objects (`4M..5M`) and `read_projectile` control fields.
- `pscan`: scans pointers in `[0..0x400)` of a projectile and its data to locate `source`/`target`.
- `deploy`: compares deploy delay offsets (`+0x184/+0x188`, `charData+0x4a4`).
- `dump`: raw memory dump for offline diffing.

## Remaining Work

1. **Live battle parity.** Automated comparison is ready (`probe/live_diff.py`, `probe/cmp_readers.py`, `probe/cmp_hand.py`); remaining work is running across more battles and addressing any discrepancies outside the known list.
2. **Area effects.** Validated, including on equal ticks (`catch_zone.py`, captures in `probe/zone_capture/`).
3. **Hookless richness.** Gradually lift the `null` fields above (active effects, deploy, targets, component runtimes) without introducing any writes into the game.
4. **Launcher switchover.** Done: `LIGHT_PROBE_KIND=reader` by default, `_ensure_reader_ready` (copy, attestation, three retries), and `Gate.verify_start` validated cold with the artifact SHA. Full flow replayed with the bridge: rich telemetry accepted 26/26 frames, 2/2 plays confirmed, 0 failures.
5. **Logging.** `attest` emits an `attestation_digest` (artifact `sha256` + build + pid + base), recorded in `result.json`.

## Measurement Tools (Read-Only)

| File | Role |
|---|---|
| `probe/mgrscan.c` | searches for an 8-byte value in a PID's memory |
| `probe/mempeek.c` | reads N bytes at an address |
| `probe/cr_find.c` | locates the battle manager by signature |
| `probe/cr_reader.c` | standalone reader (full protocol, port 26790) |
| `probe/cmp_readers.py` | compares probe and reader (summary) |
| `probe/cmp_hand.py` | compares hands/decks, costs, and descriptors |
| `probe/live_diff.py` | compares in live battle while playing cards |
| `probe/catch_zone.py` | records every area/projectile, compares both readers |
| `agent/assets/tapdev.sh` | raw input event tap (`/dev/input/event4`) for muted screens |

Build (NDK 27.3):

```
%LOCALAPPDATA%\Android\Sdk\ndk\<version>\toolchains\llvm\prebuilt\windows-x86_64\bin\x86_64-linux-android24-clang.cmd -O2 -o out\<tool> <source>.c
```

Then `adb push out\<tool> /data/local/tmp/`, `chmod 755`, run as `su 0`.
