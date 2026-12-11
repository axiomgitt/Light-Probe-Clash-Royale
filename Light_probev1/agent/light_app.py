"""Light AI — desktop launcher (pywebview front-end).

The window shows agent/ui/index.html (Edge WebView2). All game / probe / bridge logic
is reused from light_launcher.py; this file only exposes it to the page through a small
JS API. The page polls `poll()` a few times per second (paused while minimised), so the
UI never blocks the AI process and costs almost nothing when idle.
"""
from __future__ import annotations

import ctypes
import datetime as dt
import functools
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
from ctypes import wintypes
from pathlib import Path

FROZEN = getattr(sys, "frozen", False)

# A windowed .exe has no console: give Python somewhere to write, and keep a crash log.
_CRASH_LOG = None


def _setup_crash_log(agent_dir: Path) -> None:
    global _CRASH_LOG
    try:
        _CRASH_LOG = open(agent_dir / "light_app.log", "a", encoding="utf-8", buffering=1)
    except Exception:
        _CRASH_LOG = open(os.devnull, "w")
    if sys.stdout is None:
        sys.stdout = _CRASH_LOG
    if sys.stderr is None:
        sys.stderr = _CRASH_LOG

    def _hook(exc_type, exc, tb):
        _crash_write("".join(traceback.format_exception(exc_type, exc, tb)))
    sys.excepthook = _hook
    threading.excepthook = lambda a: _hook(a.exc_type, a.exc_value, a.exc_traceback)


def _crash_write(text: str) -> None:
    try:
        if _CRASH_LOG is not None:
            _CRASH_LOG.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {text.rstrip()}\n")
    except Exception:
        pass


import light_launcher as L  # noqa: E402


# ---------------------------------------------------------------------------
# Paths: when packaged as an .exe, the project lives next to the .exe, not in
# the PyInstaller temp folder. Re-point every path constant of light_launcher.
# ---------------------------------------------------------------------------
def _find_agent_dir() -> Path:
    if not FROZEN:
        return Path(__file__).resolve().parent
    start = Path(sys.executable).resolve().parent
    for d in (start, *start.parents):
        for cand in (d, d / "agent"):
            if (cand / "light_bridge.py").is_file():
                return cand
    return start


AGENT_DIR = _find_agent_dir()
_setup_crash_log(AGENT_DIR)
UI_DIR = (Path(sys._MEIPASS) if FROZEN else AGENT_DIR) / "ui"  # type: ignore[attr-defined]
if FROZEN:
    L.AGENT_DIR = AGENT_DIR
    L.SONDE_DIR = AGENT_DIR.parent
    L.MODELE_DIR = L.SONDE_DIR / "modele"
    L.NULLS_MODEL_DIR = L.MODELE_DIR
    L.RUNS_DIR = AGENT_DIR / "runs"
    L.BRIDGE_SCRIPT = AGENT_DIR / "light_bridge.py"
    L.PREFS_PATH = AGENT_DIR / "launcher_prefs.json"
    venv_py = L.SONDE_DIR / ".venv" / "Scripts" / "python.exe"
    L.PYTHON_EXE = venv_py if venv_py.exists() else Path(shutil.which("python") or "python")
    L.FIRSTLIGHT_ROOT = str(L.SONDE_DIR)
    L.ADB_EXE = L.SONDE_DIR / "outils" / "adb" / "adb.exe"
    L.NULLS_PROBE_PATH = L.SONDE_DIR / "probe" / "out" / "libcrprobe.so"
    L.NULLS_READER_PATH = L.SONDE_DIR / "probe" / "out" / "nulls_reader"
    L.NULLS_FRIDA_SERVER = L.SONDE_DIR / "outils" / "frida" / "frida-server"
    L.NULLS_FRIDA_PY = L.SONDE_DIR / "outils" / "frida_env" / "Scripts" / "python.exe"
    L.NULLS_INJECT_JS = AGENT_DIR / "nulls_inject.js"

WORLD_KEYS = {"cr": L.GAME_CR, "nr": L.GAME_NULLS}
KEY_OF = {v: k for k, v in WORLD_KEYS.items()}
WORLD_MAP_PATH = lambda: L.RUNS_DIR / "worlds.json"  # noqa: E731
BRIDGES = (L.BRIDGE_ALL, L.BRIDGE_LIGHT_V4, L.BRIDGE_CR_RL, L.BRIDGE_BUTTERCUP, L.BRIDGE_GOLEMSMASH, L.BRIDGE_SFNET)
DECKS = (L.DECK_AUTO, L.DECK_GRAVEYARD, L.DECK_ANY)

DEFAULT_CFG = {
    "world": "cr", "bridge": L.BRIDGE_ALL, "deck": L.DECK_AUTO,
    "adb": L.DEFAULT_ADB_SERIAL, "port": L.DEFAULT_PROBE_PORT,
    "attest": True, "prep": True, "rich": True, "safe": True,
    "dev": "auto", "mode": "Hybrid", "auto": True, "matches": 10,
    "stop3": False, "top": False, "sound": True,
    "overlay": False,
}


# ---------------------------------------------------------------------------
# Win32 helpers. pywebview changes some window properties from the calling
# thread (e.g. on_top), which crashes WinForms; plain Win32 calls are thread-safe.
# ---------------------------------------------------------------------------
_user32 = ctypes.WinDLL("user32", use_last_error=True) if sys.platform == "win32" else None


def _find_own_hwnd() -> int:
    if _user32 is None:
        return 0
    pid = os.getpid()
    found = []
    proc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    def _cb(hwnd, _lp):
        wpid = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(wpid))
        if wpid.value == pid and _user32.IsWindowVisible(hwnd):
            buf = ctypes.create_unicode_buffer(256)
            _user32.GetWindowTextW(hwnd, buf, 256)
            if buf.value.startswith("Light AI"):
                found.append(hwnd)
                return False
        return True
    _user32.EnumWindows(proc(_cb), 0)
    return int(found[0]) if found else 0


def _set_topmost(on: bool) -> bool:
    hwnd = _find_own_hwnd()
    if not hwnd:
        return False
    HWND_TOPMOST, HWND_NOTOPMOST = -1, -2
    SWP_NOSIZE, SWP_NOMOVE, SWP_NOACTIVATE = 0x1, 0x2, 0x10
    _user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int,
                                     ctypes.c_int, ctypes.c_int, wintypes.UINT]
    return bool(_user32.SetWindowPos(hwnd, HWND_TOPMOST if on else HWND_NOTOPMOST, 0, 0, 0, 0,
                                     SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE))


def _window_geometry() -> dict:
    """Window rect in logical pixels, read with Win32 (no cross-thread WinForms access)."""
    hwnd = _find_own_hwnd()
    if not hwnd or _user32.IsIconic(hwnd) or _user32.IsZoomed(hwnd):
        raise RuntimeError("no restorable window")
    r = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(r))
    try:
        scale = (_user32.GetDpiForWindow(hwnd) or 96) / 96.0
    except Exception:
        scale = 1.0
    return {"w": int((r.right - r.left) / scale), "h": int((r.bottom - r.top) / scale),
            "x": int(r.left / scale), "y": int(r.top / scale)}


class _OPENFILENAMEW(ctypes.Structure):
    _fields_ = [("lStructSize", wintypes.DWORD), ("hwndOwner", wintypes.HWND), ("hInstance", wintypes.HINSTANCE),
                ("lpstrFilter", wintypes.LPCWSTR), ("lpstrCustomFilter", wintypes.LPWSTR),
                ("nMaxCustFilter", wintypes.DWORD), ("nFilterIndex", wintypes.DWORD), ("lpstrFile", wintypes.LPWSTR),
                ("nMaxFile", wintypes.DWORD), ("lpstrFileTitle", wintypes.LPWSTR), ("nMaxFileTitle", wintypes.DWORD),
                ("lpstrInitialDir", wintypes.LPCWSTR), ("lpstrTitle", wintypes.LPCWSTR), ("Flags", wintypes.DWORD),
                ("nFileOffset", wintypes.WORD), ("nFileExtension", wintypes.WORD), ("lpstrDefExt", wintypes.LPCWSTR),
                ("lCustData", wintypes.LPARAM), ("lpfnHook", ctypes.c_void_p), ("lpTemplateName", wintypes.LPCWSTR),
                ("pvReserved", ctypes.c_void_p), ("dwReserved", wintypes.DWORD), ("FlagsEx", wintypes.DWORD)]


def _open_pt_dialog(initial_dir: Path) -> str | None:
    """Native 'Open file' dialog via comdlg32 (safe from any thread, unlike WinForms)."""
    if sys.platform != "win32":
        return None
    buf = ctypes.create_unicode_buffer(4096)
    ofn = _OPENFILENAMEW()
    ofn.lStructSize = ctypes.sizeof(_OPENFILENAMEW)
    ofn.hwndOwner = _find_own_hwnd() or None
    ofn.lpstrFilter = "Models (*.pt, *.onnx)\0*.pt;*.onnx\0All files (*.*)\0*.*\0\0"
    ofn.lpstrFile = ctypes.cast(buf, wintypes.LPWSTR)
    ofn.nMaxFile = 4096
    ofn.lpstrInitialDir = str(initial_dir)
    ofn.lpstrTitle = "Choose a PyTorch model (.pt)"
    ofn.Flags = 0x00001000 | 0x00000800 | 0x00080000 | 0x00000008  # FILEMUSTEXIST|PATHMUSTEXIST|EXPLORER|NOCHANGEDIR
    if ctypes.WinDLL("comdlg32").GetOpenFileNameW(ctypes.byref(ofn)):
        return buf.value or None
    return None


def _safe(default=None):
    """Every call from the page goes through this: an error is logged, never fatal."""
    def deco(fn):
        @functools.wraps(fn)
        def wrapper(self, *args, **kwargs):
            try:
                return fn(self, *args, **kwargs)
            except Exception as err:
                _crash_write(f"{fn.__name__} failed:\n{traceback.format_exc()}")
                try:
                    self._log(f"Internal error in {fn.__name__}: {err}", "err")
                except Exception:
                    pass
                return default() if callable(default) else default
        return wrapper
    return deco


class _Var:
    """Tiny stand-in for tk.StringVar/BooleanVar so light_launcher's probe code can be reused as is."""

    def __init__(self, getter):
        self._getter = getter

    def get(self):
        return self._getter()


class Api:
    # Probe preparation & stats are reused verbatim from the Tk launcher.
    _cleanup_other_probe = L.LightLauncherApp._cleanup_other_probe
    _ensure_probe_ready = L.LightLauncherApp._ensure_probe_ready
    _ensure_nulls_probe_ready = L.LightLauncherApp._ensure_nulls_probe_ready
    _start_nulls_reader = L.LightLauncherApp._start_nulls_reader
    _compute_model_stats = L.LightLauncherApp._compute_model_stats

    def __init__(self) -> None:
        self._window = None
        self._lock = threading.Lock()
        self._logs: list[dict] = []
        self._log_id = 0
        self._cfg = dict(DEFAULT_CFG)
        self._world_models: dict[str, str] = {}
        self._prefs: dict = {}
        self._load_prefs()

        # Shims used by the reused light_launcher methods
        self._adb_serial_var = _Var(lambda: str(self._cfg["adb"]))
        self._probe_port_var = _Var(lambda: int(self._cfg["port"]))
        self._verify_attest_var = _Var(lambda: bool(self._cfg["attest"]))
        self._prepare_on_start_var = _Var(lambda: bool(self._cfg["prep"]))
        self._game_target_var = _Var(lambda: WORLD_KEYS[self._cfg["world"]])
        self._nulls_probe_var = _Var(lambda: str(L.NULLS_PROBE_PATH))

        self._all_models: list[dict] = []
        self._model_stats: dict[str, dict] = {}
        self._selected: dict | None = None
        self._active_deck_cids: list[int] = []

        self._ai_proc: subprocess.Popen | None = None
        self._overlay_proc: subprocess.Popen | None = None
        self._starting = False
        self._busy_probe = False
        self._session_t0: float | None = None
        self._session_world = "cr"
        self._runs_before: set[str] = set()
        self._wins = self._losses = self._plays = self._streak = self._best = 0
        self._neural = {"active": False, "act": 0.0, "chosen": None, "elixir": 0.0,
                        "slots": [{"card": f"Slot {i + 1}", "prob": 0.0, "playable": False} for i in range(4)]}
        self._status = {"ai": False, "adb": False, "probe": False}
        self._status_seq = 0

        self._scan_models()
        self._log("Light AI ready. Pick a world on the left, a model, then click PLAY (F5).", "ok")
        threading.Thread(target=self._status_loop, daemon=True).start()
        self._set_overlay(bool(self._cfg.get("overlay")))

    # ------------------------------------------------------------------ prefs
    def _load_prefs(self) -> None:
        try:
            self._prefs = json.loads(L.PREFS_PATH.read_text("utf-8")) if L.PREFS_PATH.is_file() else {}
        except Exception:
            self._prefs = {}
        app = self._prefs.get("app")
        if isinstance(app, dict):
            for k, v in app.items():
                if k in DEFAULT_CFG and type(v) is type(DEFAULT_CFG[k]):
                    self._cfg[k] = v
        if self._prefs.get("world") in KEY_OF:
            self._cfg["world"] = KEY_OF[self._prefs["world"]]
        if isinstance(self._prefs.get("world_models"), dict):
            self._world_models.update(self._prefs["world_models"])

    def _save_prefs(self, **extra) -> None:
        try:
            prev = json.loads(L.PREFS_PATH.read_text("utf-8")) if L.PREFS_PATH.is_file() else {}
        except Exception:
            prev = {}
        prev["app"] = self._cfg
        prev["world"] = WORLD_KEYS[self._cfg["world"]]
        prev["world_models"] = self._world_models
        prev.update(extra)
        try:
            L.PREFS_PATH.write_text(json.dumps(prev, indent=2), encoding="utf-8")
        except Exception:
            pass

    # ------------------------------------------------------------------ logs
    def _log(self, text: str, tag: str = "raw") -> None:
        cls = {"ok": "ok", "win": "win", "warn": "w", "err": "err", "play": "play", "system": "sys"}.get(tag, "")
        with self._lock:
            self._log_id += 1
            self._logs.append({"id": self._log_id, "t": time.strftime("%H:%M:%S"), "m": text, "c": cls})
            if len(self._logs) > 3000:
                del self._logs[:1000]

    # ------------------------------------------------------------------ models
    def _scan_models(self) -> None:
        import hashlib
        L.MODELE_DIR.mkdir(parents=True, exist_ok=True)
        models, seen = [], set()
        cache = getattr(self, "_hash_cache", {})
        self._hash_cache = cache
        for p in sorted(list(L.MODELE_DIR.glob("*.pt")) + list(L.MODELE_DIR.glob("*.onnx"))):
            if p.name in seen:
                continue
            seen.add(p.name)
            try:
                st = p.stat()
                key = (str(p), st.st_size, st.st_mtime_ns)
                if key not in cache:
                    h = hashlib.sha256()
                    with open(p, "rb") as fh:
                        for chunk in iter(lambda: fh.read(1 << 20), b""):
                            h.update(chunk)
                    cache[key] = (h.hexdigest(), L.detect_checkpoint_bridge(p))
                sha, bridge = cache[key]
                models.append({"name": p.name, "path": p, "mb": st.st_size / 1048576, "bridge": bridge, "sha256": sha})
            except Exception:
                continue
        self._all_models = models
        self._model_stats = self._compute_model_stats()
        want = self._world_models.get(WORLD_KEYS[self._cfg["world"]])
        self._pick_model(want)

    def _filtered_models(self) -> list[dict]:
        b = self._cfg["bridge"]
        return [m for m in self._all_models if b == L.BRIDGE_ALL or m["bridge"] == b]

    def _pick_model(self, name: str | None) -> None:
        pool = self._filtered_models()
        sel = next((m for m in pool if m["name"] == name), None)
        sel = sel or next((m for m in pool if m["name"] == "v7_upd_300.pt"), None) or (pool[0] if pool else None)
        self._selected = sel

    def _model_row(self, m: dict) -> dict:
        tag, cls, _ = L.bridge_meta(m["bridge"])
        deck, _ = L.expected_deck_for_model(m["name"], m["bridge"])
        st = self._model_stats.get(m["name"])
        rec = f"{st['wins']}W {st['losses']}L" if st and st["games"] else "—"
        return {"name": m["name"], "bridge": m["bridge"], "tag": tag, "cls": cls, "deck": deck,
                "mb": round(m["mb"], 1), "record": rec}

    def _deck_banner(self) -> dict:
        info = self._selected
        if info is None:
            return {"text": "Select a model to see its trained deck", "kind": "mut"}
        prof = self._cfg["deck"]
        if prof == L.DECK_GRAVEYARD:
            arch, req = "Graveyard", {L.GRAVEYARD_CID}
        elif prof == L.DECK_ANY:
            arch, req = "Any / Custom", set()
        else:
            arch, req = L.expected_deck_for_model(info["name"], info["bridge"])
        if self._active_deck_cids and req:
            if req.issubset(set(self._active_deck_cids)):
                return {"text": f"✓ Active MuMu deck matches {arch}", "kind": "ok"}
            return {"text": f"⚠ Deck mismatch — model expects {arch}", "kind": "bad"}
        return {"text": f"✓ Trained deck: {arch}", "kind": "acc"}

    # ------------------------------------------------------------------ status
    def _status_loop(self) -> None:
        while True:
            try:
                serial = str(self._cfg["adb"]) or L.DEFAULT_ADB_SERIAL
                target = WORLD_KEYS[self._cfg["world"]]
                adb_ok = L.adb_connected(serial)
                pr_ok = L.probe_attest_ok(port=int(self._cfg["port"]), timeout=1.0, target_game=target)[0] if adb_ok else False
                self._status = {"ai": self._selected is not None, "adb": adb_ok, "probe": pr_ok}
            except Exception:
                pass
            for _ in range(40):
                time.sleep(0.1)
                if self._status_seq:
                    self._status_seq = 0
                    break

    # ------------------------------------------------------------------ world/run mapping
    def _session_dirs(self) -> set[str]:
        if not L.RUNS_DIR.is_dir():
            return set()
        return {p.name for p in L.RUNS_DIR.iterdir() if p.is_dir()}

    def _tag_new_runs(self) -> None:
        new = self._session_dirs() - self._runs_before
        if not new:
            return
        try:
            m = json.loads(WORLD_MAP_PATH().read_text("utf-8")) if WORLD_MAP_PATH().is_file() else {}
        except Exception:
            m = {}
        for d in new:
            m[d] = self._session_world
        try:
            WORLD_MAP_PATH().write_text(json.dumps(m, indent=2), encoding="utf-8")
        except Exception:
            pass
        self._runs_before |= new

    def _running(self) -> bool:
        return self._starting or (self._ai_proc is not None and self._ai_proc.poll() is None)

    # ================================================================== JS API
    @_safe(dict)
    def init(self) -> dict:
        snap = self.poll(0)
        snap["cfg"] = self._cfg
        snap["models"] = [self._model_row(m) for m in self._all_models]
        snap["bridges"] = list(BRIDGES)
        snap["decks"] = list(DECKS)
        snap["version"] = "1.0"
        return snap

    @_safe(dict)
    def poll(self, since: int = 0) -> dict:
        with self._lock:
            logs = [e for e in self._logs if e["id"] > since][-400:]
        running = self._running()
        total = self._wins + self._losses
        sel = self._selected
        hero = None
        if sel is not None:
            tag, cls, _ = L.bridge_meta(sel["bridge"])
            st = self._model_stats.get(sel["name"])
            hist = (f"History {st['wins']}W {st['losses']}L · {st['wins'] * 100 // st['games']}% WR"
                    if st and st["games"] else "History: no matches yet")
            hero = {"bridge": f"{tag} ({cls})", "model": sel["name"], "mb": round(sel["mb"], 1), "hist": hist}
        return {
            "logs": logs,
            "running": running,
            "starting": self._starting,
            "busy_probe": self._busy_probe,
            "world": self._cfg["world"],
            "elapsed": int(time.monotonic() - self._session_t0) if (running and self._session_t0) else 0,
            "status": self._status,
            "session": {"wins": self._wins, "losses": self._losses, "games": total, "plays": self._plays,
                        "streak": self._streak, "best": self._best},
            "neural": self._neural,
            "selected": sel["name"] if sel else None,
            "filtered": [m["name"] for m in self._filtered_models()],
            "hero": hero,
            "deck": self._deck_banner(),
        }

    @_safe(lambda: {"ok": False})
    def set_world(self, key: str) -> dict:
        if key not in WORLD_KEYS or key == self._cfg["world"]:
            return {"ok": True}
        if self._running():
            self._log("Stop the current session before switching worlds.", "warn")
            return {"ok": False}
        old = WORLD_KEYS[self._cfg["world"]]
        if self._selected:
            self._world_models[old] = self._selected["name"]
        self._cfg["world"] = key
        target = WORLD_KEYS[key]
        self._pick_model(self._world_models.get(target) or (self._selected or {}).get("name"))
        self._save_prefs()
        self._set_title()
        self._log(f"Active world → {target} — cleaning up the other probe…", "ok")
        serial, port = str(self._cfg["adb"]), int(self._cfg["port"])

        def _bg() -> None:
            try:
                self._cleanup_other_probe(target, serial, port)
            except Exception:
                pass
            self._status_seq = 1
        threading.Thread(target=_bg, daemon=True).start()
        return {"ok": True}

    @_safe(lambda: {"ok": False})
    def set_cfg(self, key: str, value) -> dict:
        if key not in DEFAULT_CFG or key == "world":
            return {"ok": False}
        want = type(DEFAULT_CFG[key])
        if value is None or (want is not str and isinstance(value, str)):
            return {"ok": False, "value": self._cfg[key]}
        try:
            value = want(value)
        except Exception:
            return {"ok": False, "value": self._cfg[key]}
        if key == "matches":
            value = max(1, min(9999, value))
        elif key == "port":
            if not 1 <= value <= 65535:
                return {"ok": False, "value": self._cfg[key]}
        elif key == "adb":
            value = value.strip() or L.DEFAULT_ADB_SERIAL
        elif key == "dev" and value not in ("auto", "cuda", "cpu"):
            return {"ok": False}
        elif key == "mode" and value not in ("Hybrid", "Deterministic", "Stochastic"):
            return {"ok": False}
        elif key == "bridge" and value not in BRIDGES:
            return {"ok": False}
        elif key == "deck" and value not in DECKS:
            return {"ok": False}
        self._cfg[key] = value
        if key == "bridge":
            self._pick_model(self._selected["name"] if self._selected else None)
            if self._selected:  # the bridge choice can change the model: remember it for this world
                self._world_models[WORLD_KEYS[self._cfg["world"]]] = self._selected["name"]
        if key == "top":
            _set_topmost(bool(value))
        if key == "overlay":
            self._set_overlay(bool(value))
        if key in ("adb", "port"):
            self._status_seq = 1
        self._save_prefs()
        return {"ok": True, "value": value}

    @_safe(lambda: {"ok": False})
    def select_model(self, name: str) -> dict:
        m = next((m for m in self._all_models if m["name"] == name), None)
        if m is None:
            return {"ok": False}
        if self._cfg["bridge"] != L.BRIDGE_ALL and m["bridge"] != self._cfg["bridge"]:
            self._cfg["bridge"] = L.BRIDGE_ALL
        self._selected = m
        self._world_models[WORLD_KEYS[self._cfg["world"]]] = name
        self._save_prefs()
        self._log(f"Model for {WORLD_KEYS[self._cfg['world']]} → {name}", "ok")
        return {"ok": True}

    @_safe(list)
    def models(self) -> list[dict]:
        self._scan_models()
        return [self._model_row(m) for m in self._all_models]

    @_safe(lambda: {"ok": False})
    def import_model(self) -> dict:
        res = _open_pt_dialog(L.MODELE_DIR)
        if not res:
            return {"ok": False}
        src = Path(res)
        if not src.is_file():
            return {"ok": False}
        dst = L.MODELE_DIR / src.name
        try:
            L.MODELE_DIR.mkdir(parents=True, exist_ok=True)
            if dst.resolve() != src.resolve():
                shutil.copy2(src, dst)
            self._scan_models()
            self.select_model(dst.name)
            self._log(f"Model imported: {dst.name} (bridge: {L.detect_checkpoint_bridge(dst)})", "ok")
            return {"ok": True}
        except Exception as err:
            self._log(f"Unable to import model: {err}", "err")
            return {"ok": False}

    @_safe(lambda: {"ok": False})
    def open_folder(self, which: str) -> None:
        d = L.MODELE_DIR if which == "models" else L.RUNS_DIR
        d.mkdir(parents=True, exist_ok=True)
        os.startfile(str(d))
        return {"ok": True}

    @_safe(None)
    def history(self) -> dict:
        """Matches of the current world (runs without a world tag are legacy Clash Royale runs)."""
        self._model_stats = self._compute_model_stats()
        try:
            wmap = json.loads(WORLD_MAP_PATH().read_text("utf-8")) if WORLD_MAP_PATH().is_file() else {}
        except Exception:
            wmap = {}
        world = self._cfg["world"]
        sha_to_name = {m["sha256"]: m["name"] for m in self._all_models if m.get("sha256")}
        files = sorted(L.RUNS_DIR.rglob("result.json"), key=lambda p: p.stat().st_mtime, reverse=True) if L.RUNS_DIR.is_dir() else []
        rows, cmp = [], {}
        for rp in files:
            try:
                session = rp.relative_to(L.RUNS_DIR).parts[0]
                if wmap.get(session, "cr") != world:
                    continue
                d = json.loads(rp.read_text("utf-8"))
                won = d.get("won")
                mname = d.get("checkpoint")
                if not mname:
                    sha = d.get("checkpoint_sha256")
                    if not sha and (rp.parent / "identity.json").is_file():
                        sha = json.loads((rp.parent / "identity.json").read_text("utf-8")).get("checkpoint_sha256")
                    mname = sha_to_name.get(sha, "older / unknown")
                bridge = d.get("bridge") or (L.detect_checkpoint_bridge(L.MODELE_DIR / mname)
                                             if (L.MODELE_DIR / mname).is_file() else L.BRIDGE_LIGHT_V4)
                deck, _ = L.expected_deck_for_model(mname, bridge)
                rows.append({"won": won, "model": mname, "deck": deck,
                             "plays": f"{d.get('confirmed_plays')}/{d.get('plays')}",
                             "elixir": d.get("avg_elixir"),
                             "played": dt.datetime.fromtimestamp(rp.stat().st_mtime).strftime("%Y-%m-%d %H:%M")})
                if won is not None:
                    c = cmp.setdefault(mname, [0, 0])
                    c[0 if won else 1] += 1
            except Exception:
                pass
        w = sum(1 for r in rows if r["won"] is True)
        lo = sum(1 for r in rows if r["won"] is False)
        best = cur = 0
        for r in reversed(rows):
            if r["won"] is True:
                cur += 1
                best = max(best, cur)
            elif r["won"] is False:
                cur = 0
        cmp_list = sorted(([n, a, b] for n, (a, b) in cmp.items()), key=lambda x: -(x[1] + x[2]))
        return {"rows": rows[:500], "wins": w, "losses": lo, "best": best, "cmp": cmp_list}

    @_safe(lambda: {"ok": False})
    def test_adb(self) -> dict:
        ok = L.adb_connected(str(self._cfg["adb"]))
        self._log(f"ADB test ({self._cfg['adb']}): {'connected' if ok else 'offline'}", "ok" if ok else "err")
        self._status_seq = 1
        return {"ok": ok}

    @_safe(lambda: {"ok": False})
    def prepare_probe(self) -> dict:
        if self._busy_probe or self._running():
            return {"ok": False}
        self._busy_probe = True

        def _w() -> None:
            try:
                self._ensure_probe_ready()
            except Exception as err:
                self._log(f"Probe preparation failed: {err}", "err")
            finally:
                self._busy_probe = False
                self._status_seq = 1
        threading.Thread(target=_w, daemon=True).start()
        return {"ok": True}

    @_safe(lambda: {"ok": False})
    def toggle_ai(self) -> dict:
        if self._running():
            return self.stop_ai()
        return self.start_ai()

    @_safe(lambda: {"ok": False})
    def stop_ai(self) -> dict:
        proc = self._ai_proc
        if proc is not None and proc.poll() is None:
            self._log("Stopped by user. Bridge detached.", "system")
            try:
                proc.terminate()
            except Exception:
                pass
        return {"ok": True}

    @_safe(lambda: {"ok": False})
    def start_ai(self) -> dict:
        if self._running():
            return {"ok": False}
        info = self._selected
        if info is None or not info["path"].is_file():
            self._log("Select or import a valid .pt model first.", "err")
            return {"ok": False}
        self._starting = True
        self._session_t0 = time.monotonic()
        self._session_world = self._cfg["world"]
        self._runs_before = self._session_dirs()
        self._log(f"Start requested · {WORLD_KEYS[self._session_world]} · model {info['name']}", "system")
        threading.Thread(target=self._run_session, args=(info,), daemon=True).start()
        return {"ok": True}

    def _run_session(self, info: dict) -> None:
        try:
            if not self._ensure_probe_ready():
                return
            c = self._cfg
            cmd = [str(L.PYTHON_EXE), "-u", str(L.BRIDGE_SCRIPT), "--serial", str(c["adb"]),
                   "--port", str(c["port"]), "--checkpoint", str(info["path"]),
                   "--device", c["dev"], "--loop-matches", str(max(1, int(c["matches"])))]
            if c["world"] == "nr":
                if getattr(self, "_nulls_backend", "") == "reader":
                    # Lecteur externe sans Frida (lecture seule, vue riche legere)
                    cmd += ["--probe", str(L.NULLS_READER_PATH), "--no-strict-gate"]
                else:
                    cmd += ["--probe", str(L.NULLS_PROBE_PATH), "--no-strict-gate"]
            if c["mode"] == "Hybrid":
                cmd.append("--hybrid")
            elif c["mode"] == "Stochastic":
                cmd.append("--stochastic")
            if not c["rich"]:
                cmd.append("--no-rich")
            if c["safe"]:
                cmd.append("--allow-unknown-semantics")
            if c["auto"]:
                cmd.append("--auto-ui")
            # Le bridge ne s'arrete sur une serie de defaites que si l'option est cochee dans l'app.
            cmd += ["--stop-after-losses", "3" if c["stop3"] else "0"]
            env = os.environ.copy()
            env["PYTHONPATH"] = L.FIRSTLIGHT_ROOT
            env["PYTHONIOENCODING"] = "utf-8"
            self._log(f"Starting bridge {info['bridge']} · model {info['name']} ({info['mb']:.1f} MB)", "ok")
            proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                    encoding="utf-8", errors="replace", env=env, cwd=str(L.AGENT_DIR),
                                    creationflags=L.CREATE_NO_WINDOW)
            self._ai_proc = proc
            self._starting = False
            assert proc.stdout is not None
            for raw in proc.stdout:
                line = raw.rstrip()
                if line:
                    self._handle_line(line)
            rc = proc.wait()
            self._log(f"AI exited (code {rc}).", "system" if rc == 0 else "warn")
        except Exception as err:
            self._log(f"Failed to launch AI: {err}", "err")
        finally:
            self._starting = False
            self._ai_proc = None
            self._tag_new_runs()
            self._neural = {**self._neural, "active": False, "act": 0.0, "chosen": None}
            self._status_seq = 1

    def _handle_line(self, line: str) -> None:
        if line.startswith("AI_VIZ = "):
            try:
                p = json.loads(line.split("=", 1)[1].strip())
                slots = p.get("slots")
                self._neural = {
                    "active": True,
                    "act": max(0.0, min(1.0, float(p.get("act_prob", 0.0)))),
                    "chosen": p.get("chosen_slot"),
                    "elixir": float(p.get("elixir", 0.0)),
                    "slots": slots if isinstance(slots, list) and len(slots) == 4 else self._neural["slots"],
                }
            except Exception:
                pass
            return
        if line.startswith("DECK_ACTIVE = "):
            try:
                self._active_deck_cids = [int(x) for x in json.loads(line.split("=", 1)[1].strip())]
            except Exception:
                pass
            return
        if line.startswith("{") and '"terminated"' in line:
            try:
                res = json.loads(line)
                won = res.get("won")
                if won is True:
                    self._wins += 1
                    self._streak = self._streak + 1 if self._streak >= 0 else 1
                    self._best = max(self._best, self._streak)
                    tag, status = "win", "✅ WIN"
                elif won is False:
                    self._losses += 1
                    self._streak = self._streak - 1 if self._streak <= 0 else -1
                    tag, status = "warn", "❌ LOSS"
                else:
                    tag, status = "info", "🏁 FINISHED"
                self._plays += int(res.get("confirmed_plays") or res.get("plays") or 0)
                self._log(f"Match finished → {status} | plays {res.get('confirmed_plays')}/{res.get('plays')} | "
                          f"avg elixir {res.get('avg_elixir')}", tag)
                self._tag_new_runs()
                self._model_stats = self._compute_model_stats()
                if self._cfg["sound"] and L._HAS_WINSOUND:
                    try:
                        L.winsound.MessageBeep(L.winsound.MB_OK)
                    except Exception:
                        pass
                if self._cfg["stop3"] and self._streak <= -3:
                    self._log("Safety brake: 3-loss streak reached — stopping AI.", "warn")
                    self.stop_ai()
                return
            except Exception:
                pass
        if "AI side =" in line or "probe attested" in line or "IA = camp" in line or "sonde attestee" in line:
            self._log(line, "ok")
        elif "Played" in line or "PLAY_CARD" in line:
            self._log(line, "play")
        elif "STOP" in line or "ARRET" in line or "Traceback" in line or "Error" in line:
            self._log(line, "err")
        else:
            self._log(line, "raw")

    # ------------------------------------------------------------------ window
    def _set_title(self) -> None:
        if self._window is not None:
            try:
                self._window.set_title(f"Light AI — {WORLD_KEYS[self._cfg['world']]}")
            except Exception:
                pass

    # ------------------------------------------------------------------ board overlay
    def _set_overlay(self, on: bool) -> None:
        """Interrupteur "Show unit names" : fenetre transparente sur MuMu (board_overlay.py)."""
        flag = L.AGENT_DIR / "overlay.flag"
        proc = self._overlay_proc
        if on:
            try:
                flag.write_text("on", "utf-8")
            except Exception:
                pass
            if proc is None or proc.poll() is not None:
                pyw = Path(L.PYTHON_EXE).with_name("pythonw.exe")
                exe = pyw if pyw.exists() else Path(L.PYTHON_EXE)
                try:
                    self._overlay_proc = subprocess.Popen(
                        [str(exe), str(L.AGENT_DIR / "board_overlay.py")], cwd=str(L.AGENT_DIR),
                        creationflags=L.CREATE_NO_WINDOW)
                    self._log("Board overlay ON: unit names are shown over MuMu.", "ok")
                except Exception as err:
                    self._log(f"Board overlay failed to start: {err}", "err")
        else:
            try:
                flag.unlink()
            except Exception:
                pass
            if proc is not None and proc.poll() is None:
                try:
                    proc.wait(timeout=1.0)   # it closes itself when the flag disappears
                except Exception:
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                self._log("Board overlay OFF.", "system")
            self._overlay_proc = None

    def _on_closing(self) -> None:
        try:
            self._set_overlay(False)
        except Exception:
            pass
        w = self._window
        if w is not None:
            try:
                geo = _window_geometry()
                if geo["w"] >= 800 and geo["h"] >= 500 and geo["x"] > -5000 and geo["y"] > -5000:
                    self._save_prefs(app_window=geo)
            except Exception:
                pass
        proc = self._ai_proc
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass


def _webview2_missing() -> bool:
    if sys.platform != "win32":
        return False
    try:
        import winreg
        keys = [
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
            (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
            (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
        ]
        for hive, path in keys:
            try:
                with winreg.OpenKey(hive, path) as k:
                    v, _ = winreg.QueryValueEx(k, "pv")
                    if v and v != "0.0.0.0":
                        return False
            except OSError:
                continue
        return True
    except Exception:
        return False


def main() -> None:
    import webview

    if _webview2_missing():
        import ctypes
        if ctypes.windll.user32.MessageBoxW(
            0, "Light AI needs the Microsoft Edge WebView2 Runtime (free, ~2 MB installer).\n\n"
               "Open the download page now?", "Light AI", 0x34) == 6:
            os.startfile("https://developer.microsoft.com/microsoft-edge/webview2/#download-section")
        return

    api = Api()
    geo = api._prefs.get("app_window") if isinstance(api._prefs.get("app_window"), dict) else {}
    w, h = int(geo.get("w", 1366)), int(geo.get("h", 768))
    kw = {}
    if "x" in geo and "y" in geo and int(geo["x"]) > -5000 and int(geo["y"]) > -5000:
        kw.update(x=int(geo["x"]), y=int(geo["y"]))
    window = webview.create_window(
        f"Light AI — {WORLD_KEYS[api._cfg['world']]}", url=str(UI_DIR / "index.html"), js_api=api,
        width=max(1024, w), height=max(640, h), min_size=(1024, 640),
        background_color="#0e1116", text_select=False, **kw,
    )
    api._window = window
    window.events.closing += api._on_closing
    if api._cfg["top"]:
        window.events.shown += lambda: threading.Timer(0.5, lambda: _set_topmost(True)).start()
    icon = AGENT_DIR / "assets" / "light_logo.ico"
    webview.start(http_server=True, debug=bool(os.environ.get("LIGHT_UI_DEBUG")),
                  icon=str(icon) if icon.is_file() else None)


if __name__ == "__main__":
    try:
        main()
    except Exception:
        _crash_write("Fatal error at startup:\n" + traceback.format_exc())
        try:
            ctypes.windll.user32.MessageBoxW(0, "Light AI could not start. Details were written to agent\\light_app.log.",
                                             "Light AI", 0x10)
        except Exception:
            pass
