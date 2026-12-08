#!/usr/bin/env python3
"""Windows GUI to control the Clash Royale AI (SONDELIGHT).

High-fidelity dark neon redesign (Light AI — Clash Royale Multi-Bridge):
- Exact design tokens: #0C0916 window, #0F0B1C sidebar/inputs, #151125 cards, #09060F log
- Cyan (#3FE0FF), Violet (#7B5CFF), Purple (#C05BFF), Magenta (#E055FF -> #D24BFF)
- PIL-rendered gradient primary buttons, radial-masked hero logo glow & circular icon
- Global F5 Start/Stop hotkey, 4 screens (Play, Models & Bridges, Match history, Setup & settings)
- Multi-bridge (.pt auto-detection), deck mismatch guard, model comparison & full probe setup
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import os
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
import zipfile
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

try:
    from PIL import Image, ImageDraw, ImageFilter, ImageTk
    _HAS_PIL = True
except Exception:
    _HAS_PIL = False

try:
    import winsound
    _HAS_WINSOUND = True
except Exception:
    _HAS_WINSOUND = False

AGENT_DIR = Path(__file__).resolve().parent
SONDE_DIR = AGENT_DIR.parent
MODELE_DIR = SONDE_DIR / "modele"
RUNS_DIR = AGENT_DIR / "runs"
BRIDGE_SCRIPT = AGENT_DIR / "light_bridge.py"
LOGO_PATH = AGENT_DIR / "assets" / "light_logo.jpg"
PREFS_PATH = AGENT_DIR / "launcher_prefs.json"

_LOCAL_VENV_PY = SONDE_DIR / ".venv" / "Scripts" / "python.exe"
PYTHON_EXE = _LOCAL_VENV_PY if _LOCAL_VENV_PY.exists() else Path(sys.executable)
FIRSTLIGHT_ROOT = str(SONDE_DIR)
ADB_EXE = SONDE_DIR / "outils" / "adb" / "adb.exe"
DEFAULT_ADB_SERIAL = "127.0.0.1:16384"
PROBE_HOST = "127.0.0.1"
DEFAULT_PROBE_PORT = 26789

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

BRIDGE_ALL = "All bridges"
BRIDGE_LIGHT_V4 = "Light V4 (PolicySessionV4)"
BRIDGE_CR_RL = "cr-rl-public (Net)"
BRIDGE_BUTTERCUP = "Buttercup by B) (v3)"

DECK_AUTO = "Auto (match model)"
DECK_GRAVEYARD = "Graveyard"
DECK_ANY = "Any / Custom"
GRAVEYARD_CID = 28000010

# ---- Exact Handoff Design Tokens ----
BG_BASE = "#0c0916"         # Window bg
BG_TITLEBAR = "#08060f"     # Title bar
BG_SIDEBAR = "#0f0b1c"      # Sidebar & inputs
BG_TOPBAR = "#0c0916"       # Main header
BG_SURFACE = "#151125"      # Surface / cards
BG_SURFACE_ALT = "#20193c"  # Active nav / active table row (rgba(123,92,255,.14) over #0F0B1C)
BG_INPUT = "#0f0b1c"
BG_INPUT_HOVER = "#1d1734"
BG_LOG = "#09060f"          # Log bg

BG_TINT_CYAN = "#102230"    # rgba(63,224,255,.08) over #151125
BG_TINT_MAGENTA = "#291433" # rgba(224,85,255,.10) over #151125
BG_TINT_RED = "#2b1222"     # rgba(255,92,122,.10) over #151125

BORDER = "#221d33"          # rgba(255,255,255,.07) over #151125
BORDER_SUBTLE = "#1c172b"   # rgba(255,255,255,.05)
BORDER_BRIGHT = "#2d2642"   # rgba(255,255,255,.10)

FG_TEXT = "#eeeaf8"         # Primary text
FG_SEC = "#c9c3dd"          # Secondary text
FG_MUTED = "#a59ec0"        # Muted text
FG_SUB = "#8a83a6"          # Subtle text
FG_FAINT = "#5e577a"        # Faint / timestamp
FG_SEP = "#4d4766"          # Breadcrumb "/"

ACCENT_CYAN = "#3fe0ff"
ACCENT_VIOLET = "#7b5cff"
ACCENT_VIOLET_SOFT = "#8b6cff"
ACCENT_VIOLET_TAG = "#bba8ff"
ACCENT_PURPLE = "#c05bff"
ACCENT_MAGENTA = "#e055ff"
ACCENT_MAGENTA_END = "#d24bff"
ACCENT_MAGENTA_TXT = "#eba0ff"
ACCENT_MAGENTA_BTN_TXT = "#f3c8ff"
ACCENT_WARN = "#ff8ba0"
ACCENT_AMBER = "#fbbf24"
ACCENT_RED = "#fb4e6d"


def detect_checkpoint_bridge(path: Path) -> str:
    """Fast detection (< 5 ms) of whether a .pt file is Buttercup, cr-rl-public, or Light V4."""
    try:
        with zipfile.ZipFile(path, "r") as zf:
            for name in zf.namelist():
                if name.endswith("data.pkl"):
                    blob = zf.read(name)
                    if b"gate_window_ms" in blob and b"gate_actions" in blob:
                        return BRIDGE_BUTTERCUP
                    if b"noop_bias" in blob and b"unit_emb.weight" in blob:
                        return BRIDGE_CR_RL
                    break
    except Exception:
        pass
    return BRIDGE_LIGHT_V4


def bridge_meta(bridge: str) -> tuple[str, str, str]:
    """Return (short_tag, cls_name, color) for a bridge."""
    if bridge == BRIDGE_BUTTERCUP:
        return "Buttercup", "ButtercupSession", ACCENT_MAGENTA
    if bridge == BRIDGE_CR_RL:
        return "cr-rl", "CrRlSession", ACCENT_VIOLET_SOFT
    return "Light V4", "PolicySessionV4", ACCENT_CYAN


def expected_deck_for_model(name: str, bridge: str) -> tuple[str, set[int]]:
    """Return (archetype label, required card_ids) for a model checkpoint."""
    low = name.lower()
    if "v3" in low or "v7" in low or "graveyard" in low:
        return "Graveyard", {GRAVEYARD_CID}
    if bridge == BRIDGE_BUTTERCUP:
        return "Evo Ebarbs / Battle Ram", set()
    if bridge == BRIDGE_CR_RL:
        return "General / Meta", set()
    return "General", set()


def _hex_to_rgb(h: str) -> tuple[int, int, int]:
    h = h.lstrip("#")
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def _load_circular_logo(size: int, glow: bool = False) -> tk.PhotoImage | None:
    """Load agent/assets/light_logo.jpg cropped in a circle (128% zoom) with optional violet glow."""
    if not _HAS_PIL or not LOGO_PATH.is_file():
        return None
    try:
        im = Image.open(LOGO_PATH).convert("RGBA")
        w, h = im.size
        side = min(w, h)
        # 128% zoom centered
        half = int(side / (2.0 * 1.28))
        cx, cy = w // 2, h // 2
        im = im.crop((cx - half, cy - half, cx + half, cy + half)).resize((size, size), Image.Resampling.LANCZOS)
        mask = Image.new("L", (size, size), 0)
        ImageDraw.Draw(mask).ellipse((0, 0, size - 1, size - 1), fill=255)
        circ = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        circ.paste(im, (0, 0), mask)
        if not glow:
            return ImageTk.PhotoImage(circ)

        pad = 6
        canvas_sz = size + pad * 2
        glow_layer = Image.new("RGBA", (canvas_sz, canvas_sz), (0, 0, 0, 0))
        ImageDraw.Draw(glow_layer).ellipse(
            (pad - 1, pad - 1, pad + size, pad + size),
            fill=(160, 80, 255, 115),
        )
        glow_layer = glow_layer.filter(ImageFilter.GaussianBlur(4))
        glow_layer.paste(circ, (pad, pad), circ)
        return ImageTk.PhotoImage(glow_layer)
    except Exception:
        return None


def _load_hero_glow() -> tk.PhotoImage | None:
    """Render 400x400 circular-cropped radial-masked logo glow screen-blended onto #151125."""
    if not _HAS_PIL or not LOGO_PATH.is_file():
        return None
    try:
        raw = Image.open(LOGO_PATH).convert("RGB")
        w, h = raw.size
        side = min(w, h)
        cx, cy = w // 2, h // 2
        half = side // 2
        square = raw.crop((cx - half, cy - half, cx + half, cy + half))
        logo = square.resize((400, 400), Image.Resampling.LANCZOS)

        bg_r, bg_g, bg_b = _hex_to_rgb(BG_SURFACE)
        l_px = logo.load()
        out = Image.new("RGB", (400, 400), (bg_r, bg_g, bg_b))
        o_px = out.load()

        for y in range(400):
            dy = (y - 200) / 200.0
            for x in range(400):
                dx = (x - 200) / 200.0
                r = math.sqrt(dx * dx + dy * dy)
                if r <= 0.45:
                    a = 0.42
                elif r >= 0.70:
                    a = 0.0
                else:
                    a = 0.42 * (1.0 - (r - 0.45) / 0.25)
                if a <= 0.0:
                    continue
                lr, lg, lb = l_px[x, y]
                # Screen blend: 1 - (1 - bg)*(1 - fg)
                sr = 255 - ((255 - bg_r) * (255 - lr)) // 255
                sg = 255 - ((255 - bg_g) * (255 - lg)) // 255
                sb = 255 - ((255 - bg_b) * (255 - lb)) // 255
                o_px[x, y] = (
                    int(bg_r + (sr - bg_r) * a),
                    int(bg_g + (sg - bg_g) * a),
                    int(bg_b + (sb - bg_b) * a),
                )

        # Composite frosted-glass ELAPSED box (rgba(12,9,22,.70) + backdrop blur 8px)
        # Position inside 400x400 glow at (gx = w-310, gy = -70) -> box (w-178, 26) to (w-28, 102)
        ex0, ey0, ex1, ey1 = 132, 96, 282, 172
        crop = out.crop((ex0, ey0, ex1, ey1)).filter(ImageFilter.GaussianBlur(8))
        tint = Image.new("RGB", (ex1 - ex0, ey1 - ey0), _hex_to_rgb(BG_BASE))
        frosted = Image.blend(crop, tint, 0.70)
        box_mask = Image.new("L", (ex1 - ex0, ey1 - ey0), 0)
        ImageDraw.Draw(box_mask).rounded_rectangle((0, 0, ex1 - ex0 - 1, ey1 - ey0 - 1), radius=12, fill=255)
        out.paste(frosted, (ex0, ey0), box_mask)
        rgba_out = out.convert("RGBA")
        ImageDraw.Draw(rgba_out).rounded_rectangle(
            (ex0, ey0, ex1 - 1, ey1 - 1), radius=12, outline=(255, 255, 255, 22), width=1
        )
        return ImageTk.PhotoImage(rgba_out)
    except Exception:
        return None


def _make_gradient_bg(width: int, height: int, c1: str, c2: str, radius: int = 10, bg_parent: str = BG_SURFACE) -> tk.PhotoImage | None:
    """Create a horizontal gradient rounded pill image for primary buttons."""
    if not _HAS_PIL:
        return None
    try:
        r1, g1, b1 = _hex_to_rgb(c1)
        r2, g2, b2 = _hex_to_rgb(c2)
        grad = Image.new("RGBA", (width, height), (0, 0, 0, 0))
        draw = ImageDraw.Draw(grad)
        for x in range(width):
            t = x / max(1, width - 1)
            col = (int(r1 + (r2 - r1) * t), int(g1 + (g2 - g1) * t), int(b1 + (b2 - b1) * t), 255)
            draw.line([(x, 0), (x, height - 1)], fill=col)

        mask = Image.new("L", (width, height), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, width - 1, height - 1), radius=radius, fill=255)

        out = Image.new("RGBA", (width, height), _hex_to_rgb(bg_parent) + (255,))
        out.paste(grad, (0, 0), mask)
        # Subtle top/inner highlight (inset 1px rgba(255,255,255,.14))
        ImageDraw.Draw(out).rounded_rectangle(
            (0, 0, width - 1, height - 1), radius=radius, outline=(255, 255, 255, 38), width=1
        )
        return ImageTk.PhotoImage(out)
    except Exception:
        return None


def _create_fallback_icon() -> tk.PhotoImage:
    img = tk.PhotoImage(width=32, height=32)
    img.put(BG_BASE, to=(0, 0, 32, 32))
    img.put(ACCENT_CYAN, to=(11, 8, 15, 24))
    img.put(ACCENT_MAGENTA, to=(11, 20, 22, 24))
    return img


def _draw_gradient_bar(
    parent: tk.Widget, ratio: float | None, *, width: int = 180, height: int = 4, bg: str = BG_SURFACE
) -> tk.Canvas:
    """Draw a 4px cyan->magenta progress bar matching the Win rate stat card."""
    c = tk.Canvas(parent, width=width, height=height, bg=bg, highlightthickness=0, bd=0)
    c.create_rectangle(0, 0, width, height, fill="#241f35", outline="")
    if ratio is not None and ratio > 0:
        fill_w = max(4, int(round(width * min(1.0, max(0.0, ratio)))))
        steps = max(1, fill_w // 4)
        for i in range(steps):
            x0 = int(i * fill_w / steps)
            x1 = int((i + 1) * fill_w / steps)
            t = i / max(1, steps - 1)
            r = int(63 + (224 - 63) * t)
            g = int(224 + (85 - 224) * t)
            b = 255
            c.create_rectangle(x0, 0, max(x0 + 1, x1), height, fill=f"#{r:02x}{g:02x}{b:02x}", outline="")
    return c


def probe_attest_ok(port: int = DEFAULT_PROBE_PORT, timeout: float = 1.5) -> tuple[bool, str]:
    """Query cr_reader attestation on localhost:<port>."""
    try:
        with socket.create_connection((PROBE_HOST, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall(b"attest\n")
            data = b""
            while b"\n" not in data:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
        if not data:
            return False, "empty"
        payload = json.loads(data.decode("utf-8", errors="replace").splitlines()[0])
        att = payload.get("attestation") if isinstance(payload.get("attestation"), dict) else payload
        if payload.get("ok") and att.get("libg_build_id") and att.get("hook_install_ok", True):
            return True, att["libg_build_id"][:12]
        return False, "unattested"
    except Exception:
        return False, "offline"


def adb_connected(serial: str = DEFAULT_ADB_SERIAL) -> bool:
    if not ADB_EXE.is_file():
        return False
    try:
        r = subprocess.run(
            [str(ADB_EXE), "devices"],
            capture_output=True, text=True, timeout=3, creationflags=CREATE_NO_WINDOW,
        )
        for line in r.stdout.splitlines():
            if serial in line and "\tdevice" in line:
                return True
        subprocess.run(
            [str(ADB_EXE), "connect", serial],
            capture_output=True, text=True, timeout=3, creationflags=CREATE_NO_WINDOW,
        )
        r2 = subprocess.run(
            [str(ADB_EXE), "devices"],
            capture_output=True, text=True, timeout=3, creationflags=CREATE_NO_WINDOW,
        )
        return any(serial in ln and "\tdevice" in ln for ln in r2.stdout.splitlines())
    except Exception:
        return False


class _ToggleSwitch(tk.Canvas):
    """38x22 pill toggle switch with #7B5CFF -> #D24BFF active track."""

    def __init__(self, parent: tk.Widget, variable: tk.BooleanVar, command=None, bg: str = BG_SURFACE, locked: bool = False):
        super().__init__(parent, width=38, height=22, bg=bg, highlightthickness=0, bd=0, cursor="arrow" if locked else "hand2")
        self._var = variable
        self._cmd = command
        self._locked = locked
        if not locked:
            self.bind("<Button-1>", self._toggle)
        self._var.trace_add("write", lambda *_: self._redraw())
        self._redraw()

    def _toggle(self, _e=None) -> None:
        self._var.set(not self._var.get())
        if self._cmd:
            self._cmd()

    def _redraw(self) -> None:
        self.delete("all")
        on = bool(self._var.get())
        track_col = ACCENT_VIOLET if on else "#2a253d"
        if on:
            self.create_oval(0, 0, 21, 21, fill=ACCENT_VIOLET, outline="")
            self.create_oval(17, 0, 37, 21, fill=ACCENT_MAGENTA_END, outline="")
            self.create_rectangle(10, 0, 28, 22, fill="#a454ff", outline="")
        else:
            self.create_oval(0, 0, 21, 21, fill=track_col, outline="")
            self.create_oval(17, 0, 37, 21, fill=track_col, outline="")
            self.create_rectangle(10, 0, 28, 22, fill=track_col, outline="")
        kx = 19 if on else 3
        self.create_oval(kx, 3, kx + 15, 18, fill="#ffffff" if on else FG_SEC, outline="")


class LightLauncherApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("Light AI — Clash Royale")
        self.minsize(960, 660)
        self._save_geom_after_id: str | None = None
        self._restore_window_geometry()
        self.configure(bg=BG_BASE)

        self._sidebar_logo = _load_circular_logo(44, glow=True)
        self._hero_glow = _load_hero_glow()
        self._app_icon = _load_circular_logo(32, glow=False) or _create_fallback_icon()
        self._grad_primary_lg = _make_gradient_bg(238, 50, ACCENT_VIOLET, ACCENT_MAGENTA_END, radius=12, bg_parent=BG_SURFACE)
        self._grad_primary_sm = _make_gradient_bg(116, 32, ACCENT_VIOLET, ACCENT_MAGENTA_END, radius=8, bg_parent=BG_TOPBAR)
        self._grad_import_btn = _make_gradient_bg(144, 36, ACCENT_VIOLET, ACCENT_MAGENTA_END, radius=9, bg_parent=BG_BASE)
        try:
            self.iconphoto(True, self._app_icon)
        except Exception:
            pass

        self._log_queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self._log_lines: list[tuple[str, str]] = []
        self._ai_proc: subprocess.Popen | None = None
        self._busy_probe = False
        self._session_start_ts: float | None = None
        self._pulse_state = False
        self._current_match_num = 1

        self._wins = 0
        self._losses = 0
        self._confirmed_plays = 0
        self._streak = 0
        self._best_streak = 0
        self._session_history: list[dict] = []

        self._all_models: list[dict] = []
        self._filtered_map: dict[str, dict] = {}
        self._selected_model_info: dict | None = None

        self._active_page = "play"
        self._nav_buttons: dict[str, tk.Button] = {}
        self._nav_rows: dict[str, tk.Frame] = {}
        self._nav_indicators: dict[str, tk.Frame] = {}
        self._pages: dict[str, tk.Frame] = {}
        self._hist_filter = "all"

        # Runtime & Settings vars
        self._bridge_var = tk.StringVar(value=BRIDGE_ALL)
        self._model_var = tk.StringVar()
        self._deck_profile_var = tk.StringVar(value=DECK_AUTO)
        self._active_deck_cids: list[int] = []
        self._model_stats: dict[str, dict] = {}

        self._adb_serial_var = tk.StringVar(value=DEFAULT_ADB_SERIAL)
        self._probe_port_var = tk.IntVar(value=DEFAULT_PROBE_PORT)
        self._verify_attest_var = tk.BooleanVar(value=True)
        self._prepare_on_start_var = tk.BooleanVar(value=True)

        self._matches_var = tk.IntVar(value=10)
        self._device_var = tk.StringVar(value="auto")
        self._mode_var = tk.StringVar(value="Hybrid")
        self._rich_var = tk.BooleanVar(value=True)
        self._safe_sem_var = tk.BooleanVar(value=True)

        self._stop_3loss_var = tk.BooleanVar(value=False)
        self._topmost_var = tk.BooleanVar(value=False)
        self._sound_end_var = tk.BooleanVar(value=True)

        self._seg_device_btns: dict[str, tk.Button] = {}
        self._seg_mode_btns: dict[str, tk.Button] = {}
        self._hist_filter_btns: dict[str, tk.Button] = {}

        self._configure_styles()
        self._build_layout()
        self._refresh_models()
        self._show_page("play")

        self.bind("<F5>", lambda _e: self._toggle_ai_clicked())
        self.bind("<Configure>", self._on_root_configure)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(120, self._drain_log_queue)
        self.after(300, self._poll_status_async)
        self.after(1000, self._tick_elapsed)
        self.after(700, self._pulse_live)

    def _configure_styles(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure(
            "Dark.TCombobox",
            fieldbackground=BG_INPUT,
            background=BG_INPUT,
            foreground=FG_TEXT,
            arrowcolor=FG_SUB,
            bordercolor=BORDER_BRIGHT,
            lightcolor=BORDER,
            darkcolor=BORDER,
            padding=7,
        )
        style.map(
            "Dark.TCombobox",
            fieldbackground=[("readonly", BG_INPUT)],
            foreground=[("readonly", FG_TEXT)],
            selectbackground=[("readonly", BG_INPUT)],
            selectforeground=[("readonly", FG_TEXT)],
        )

    def _make_btn(
        self, parent: tk.Widget, text: str, command, *,
        bg: str = BG_INPUT, hover_bg: str | None = None, fg: str = FG_TEXT,
        font=("Segoe UI", 9, "bold"), padx: int = 14, pady: int = 8,
        anchor: str = "center", border: str | None = None,
        image: tk.PhotoImage | None = None,
    ) -> tk.Button:
        hbg = hover_bg or (BG_INPUT_HOVER if bg == BG_INPUT else bg)
        kw = dict(
            text=text, command=command,
            bg=bg, fg=fg, activebackground=hbg, activeforeground=fg,
            relief=tk.FLAT, bd=0, cursor="hand2", font=font,
            padx=padx, pady=pady, anchor=anchor,
        )
        if image is not None:
            kw["image"] = image
            kw["compound"] = tk.CENTER
            kw["padx"] = 0
            kw["pady"] = 0
        btn = tk.Button(parent, **kw)
        if border:
            btn.config(highlightbackground=border, highlightthickness=1)
        if image is None:
            btn.bind("<Enter>", lambda _e: btn.cget("state") != tk.DISABLED and btn.config(bg=hbg))
            btn.bind("<Leave>", lambda _e: btn.cget("state") != tk.DISABLED and btn.config(bg=bg))
        return btn

    def _build_layout(self) -> None:
        # ---- Left Sidebar (252px fixed) ----
        sidebar = tk.Frame(self, bg=BG_SIDEBAR, width=252)
        sidebar.pack(side=tk.LEFT, fill=tk.Y)
        sidebar.pack_propagate(False)
        tk.Frame(self, bg=BORDER_SUBTLE, width=1).pack(side=tk.LEFT, fill=tk.Y)

        # 1. Brand Header
        brand = tk.Frame(sidebar, bg=BG_SIDEBAR, padx=18, pady=22)
        brand.pack(fill=tk.X)
        if self._sidebar_logo is not None:
            tk.Label(brand, image=self._sidebar_logo, bg=BG_SIDEBAR, bd=0).pack(side=tk.LEFT, padx=(0, 8))
        else:
            c = tk.Canvas(brand, width=44, height=44, bg=BG_SIDEBAR, highlightthickness=0)
            c.create_oval(2, 2, 42, 42, outline=ACCENT_MAGENTA, width=2)
            c.create_text(22, 22, text="L", fill=ACCENT_CYAN, font=("Segoe UI", 16, "bold"))
            c.pack(side=tk.LEFT, padx=(0, 10))

        btxt = tk.Frame(brand, bg=BG_SIDEBAR)
        btxt.pack(side=tk.LEFT)
        tline = tk.Frame(btxt, bg=BG_SIDEBAR)
        tline.pack(anchor="w")
        tk.Label(tline, text="Light ", font=("Segoe UI", 15, "bold"),
                 bg=BG_SIDEBAR, fg=FG_TEXT).pack(side=tk.LEFT)
        tk.Label(tline, text="AI", font=("Segoe UI", 15, "bold"),
                 bg=BG_SIDEBAR, fg=ACCENT_CYAN).pack(side=tk.LEFT)
        tk.Label(btxt, text="Clash Royale Multi-Bridge", font=("Segoe UI", 8),
                 bg=BG_SIDEBAR, fg=FG_SUB).pack(anchor="w", pady=(1, 0))

        # 2. Navigation
        nav_wrap = tk.Frame(sidebar, bg=BG_SIDEBAR, padx=14, pady=4)
        nav_wrap.pack(fill=tk.X)

        nav_items = [
            ("play", "▷   Play"),
            ("models", "◫   Models & Bridges"),
            ("history", "◷   Match history"),
            ("settings", "⚙   Setup & settings"),
        ]
        for key, label in nav_items:
            row = tk.Frame(nav_wrap, bg=BG_SIDEBAR)
            row.pack(fill=tk.X, pady=1)
            self._nav_rows[key] = row
            ind = tk.Canvas(row, width=3, height=36, bg=BG_SIDEBAR, highlightthickness=0, bd=0)
            ind.pack(side=tk.LEFT, pady=2)
            self._nav_indicators[key] = ind
            btn = tk.Button(
                row, text=label, command=lambda k=key: self._show_page(k),
                bg=BG_SIDEBAR, fg=FG_MUTED, activebackground=BG_SURFACE_ALT,
                activeforeground=FG_TEXT, relief=tk.FLAT, bd=0, cursor="hand2",
                font=("Segoe UI", 10), padx=12, pady=8, anchor="w",
            )
            btn.pack(side=tk.LEFT, fill=tk.X, expand=True)
            self._nav_buttons[key] = btn

        # 3. System Status
        tk.Frame(sidebar, bg=BORDER_SUBTLE, height=1).pack(fill=tk.X, padx=22, pady=(22, 18))
        st_wrap = tk.Frame(sidebar, bg=BG_SIDEBAR, padx=22)
        st_wrap.pack(fill=tk.X)
        tk.Label(st_wrap, text="SYSTEM STATUS", font=("Segoe UI", 8, "bold"),
                 bg=BG_SIDEBAR, fg=FG_SUB).pack(anchor="w", pady=(0, 10))

        def _status_row(icon: str, title: str) -> tuple[tk.Label, tk.Label]:
            r = tk.Frame(st_wrap, bg=BG_SIDEBAR)
            r.pack(fill=tk.X, pady=4)
            tk.Label(r, text=icon, font=("Segoe UI", 9), bg=BG_SIDEBAR, fg=FG_SUB, width=2).pack(side=tk.LEFT)
            tk.Label(r, text=title, font=("Segoe UI", 9), bg=BG_SIDEBAR, fg=FG_SEC).pack(side=tk.LEFT)
            val = tk.Label(r, text="...", font=("Segoe UI", 9, "bold"), bg=BG_SIDEBAR, fg=FG_SUB)
            val.pack(side=tk.RIGHT)
            dot = tk.Label(r, text="●", font=("Segoe UI", 7), bg=BG_SIDEBAR, fg=FG_SUB)
            dot.pack(side=tk.RIGHT, padx=(0, 5))
            return dot, val

        self._dot_ai, self._val_ai = _status_row("⚡", "AI model")
        self._dot_mumu, self._val_mumu = _status_row("🖥", "MuMu")
        self._dot_probe, self._val_probe = _status_row("🔍", "Probe")

        # 4. Session Footer Card
        mini = tk.Frame(sidebar, bg=BG_SURFACE, padx=14, pady=12,
                        highlightbackground=BORDER, highlightthickness=1)
        mini.pack(side=tk.BOTTOM, fill=tk.X, padx=14, pady=16)
        mini_row = tk.Frame(mini, bg=BG_SURFACE)
        mini_row.pack(fill=tk.X)

        self._mini_dot = tk.Label(mini_row, text="●", font=("Segoe UI", 8), bg=BG_SURFACE, fg=ACCENT_CYAN)
        self._mini_dot.pack(side=tk.LEFT, padx=(0, 8))
        mini_txt = tk.Frame(mini_row, bg=BG_SURFACE)
        mini_txt.pack(side=tk.LEFT, fill=tk.X, expand=True)
        self._mini_title = tk.Label(
            mini_txt, text="Idle — Ready to start",
            font=("Segoe UI", 9, "bold"), bg=BG_SURFACE, fg=FG_TEXT, anchor="w",
        )
        self._mini_title.pack(fill=tk.X)
        self._mini_sub = tk.Label(
            mini_txt, text="0 games · 0W 0L",
            font=("Segoe UI", 8), bg=BG_SURFACE, fg=FG_SUB, anchor="w",
        )
        self._mini_sub.pack(fill=tk.X, pady=(1, 0))

        self._make_btn(
            mini_row, "F5", self._toggle_ai_clicked,
            bg=BG_SURFACE, hover_bg=BG_INPUT_HOVER, fg=FG_SUB,
            font=("Consolas", 8, "bold"), padx=6, pady=2, border=BORDER_BRIGHT,
        ).pack(side=tk.RIGHT)

        # ---- Right Main Area ----
        right = tk.Frame(self, bg=BG_BASE)
        right.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # Header (64px)
        topbar = tk.Frame(right, bg=BG_TOPBAR, height=64, padx=32)
        topbar.pack(fill=tk.X)
        topbar.pack_propagate(False)
        tk.Frame(right, bg=BORDER_SUBTLE, height=1).pack(fill=tk.X)

        bc_box = tk.Frame(topbar, bg=BG_TOPBAR)
        bc_box.pack(side=tk.LEFT, pady=18)
        tk.Label(bc_box, text="Light AI", font=("Segoe UI", 10), bg=BG_TOPBAR, fg=FG_SUB).pack(side=tk.LEFT)
        tk.Label(bc_box, text="  /  ", font=("Segoe UI", 10), bg=BG_TOPBAR, fg=FG_SEP).pack(side=tk.LEFT)
        self._lbl_breadcrumb = tk.Label(bc_box, text="Play", font=("Segoe UI", 10, "bold"),
                                        bg=BG_TOPBAR, fg=FG_TEXT)
        self._lbl_breadcrumb.pack(side=tk.LEFT)

        top_right = tk.Frame(topbar, bg=BG_TOPBAR)
        top_right.pack(side=tk.RIGHT, pady=15)

        self._top_cfg_pill = tk.Label(
            top_right, text="⚙  auto · Hybrid", font=("Segoe UI", 9),
            bg=BG_SURFACE, fg=FG_SEC, padx=12, pady=5, cursor="hand2",
            highlightbackground=BORDER, highlightthickness=1,
        )
        self._top_cfg_pill.pack(side=tk.LEFT, padx=(0, 10))
        self._top_cfg_pill.bind("<Button-1>", lambda _e: self._show_page("settings"))

        self._top_pill = tk.Label(
            top_right, text="●  Ready", font=("Segoe UI", 9, "bold"),
            bg=BG_TINT_CYAN, fg=ACCENT_CYAN, padx=12, pady=5,
            highlightbackground="#1e4959", highlightthickness=1,
        )
        self._top_pill.pack(side=tk.LEFT)

        self._btn_top_action = self._make_btn(
            top_right, "▶  Start AI", self._toggle_ai_clicked,
            bg=BG_TOPBAR, fg="#ffffff",
            font=("Segoe UI", 9, "bold"), padx=14, pady=5,
            image=self._grad_primary_sm,
        )

        self._viewport = tk.Frame(right, bg=BG_BASE)
        self._viewport.pack(fill=tk.BOTH, expand=True)

        self._pages["play"] = self._build_play_page(self._viewport)
        self._pages["models"] = self._build_models_page(self._viewport)
        self._pages["history"] = self._build_history_page(self._viewport)
        self._pages["settings"] = self._build_settings_page(self._viewport)

    # ---------------- Page 1: Play ----------------
    def _build_play_page(self, parent: tk.Widget) -> tk.Frame:
        page = tk.Frame(parent, bg=BG_BASE, padx=32, pady=24)

        # Row 1: 1.6fr 1fr
        top_grid = tk.Frame(page, bg=BG_BASE)
        top_grid.pack(fill=tk.X, pady=(0, 20))
        top_grid.grid_columnconfigure(0, weight=16)
        top_grid.grid_columnconfigure(1, weight=10)

        # Hero Card (Canvas-backed so text floats seamlessly over the radial logo glow)
        hero_wrap = tk.Frame(
            top_grid, bg=BG_SURFACE,
            highlightbackground=BORDER, highlightthickness=1,
        )
        hero_wrap.grid(row=0, column=0, sticky="nsew", padx=(0, 16))

        self._hero_canvas = tk.Canvas(hero_wrap, bg=BG_SURFACE, highlightthickness=0, bd=0, height=300)
        self._hero_canvas.pack(fill=tk.BOTH, expand=True)

        self._hero_glow_id = None
        if self._hero_glow is not None:
            self._hero_glow_id = self._hero_canvas.create_image(400, -70, image=self._hero_glow, anchor="nw")

        self._lbl_hero_pill = tk.Label(
            self._hero_canvas, text="●  IDLE", font=("Segoe UI", 8, "bold"),
            bg=BG_TINT_CYAN, fg=ACCENT_CYAN, padx=10, pady=3,
        )
        self._hero_canvas.create_window(28, 26, window=self._lbl_hero_pill, anchor="nw")

        self._hero_elapsed_lbl_id = self._hero_canvas.create_text(
            644, 42, text="ELAPSED",
            font=("Segoe UI", 8, "bold"), fill=FG_SUB, anchor="ne",
        )
        self._hero_elapsed_id = self._hero_canvas.create_text(
            644, 60, text="0m 00s",
            font=("Consolas", 20, "bold"), fill=FG_TEXT, anchor="ne",
        )

        self._hero_title_id = self._hero_canvas.create_text(
            28, 66, text="Ready to play",
            font=("Segoe UI", 26, "bold"), fill=FG_TEXT, anchor="nw",
        )
        self._hero_sub_id = self._hero_canvas.create_text(
            28, 118, text="Bridge Light V4 (PolicySessionV4)   Model —\nHistory 0W 0L  0% WR",
            font=("Segoe UI", 9), fill=FG_MUTED, anchor="nw", justify="left",
        )

        self._btn_main_start = self._make_btn(
            self._hero_canvas, "▶   Start Light AI   [F5]", self._toggle_ai_clicked,
            bg=BG_SURFACE, fg="#ffffff",
            font=("Segoe UI", 10, "bold"), padx=22, pady=12,
            image=self._grad_primary_lg,
        )
        self._hero_canvas.create_window(28, 174, window=self._btn_main_start, anchor="nw")

        self._btn_probe = self._make_btn(
            self._hero_canvas, "⚡  Prepare probe (MuMu)", self._prepare_probe_clicked,
            bg="#1c1730", hover_bg=BG_INPUT_HOVER, fg=FG_TEXT,
            font=("Segoe UI", 10), padx=18, pady=12, border=BORDER_BRIGHT,
        )
        self._hero_canvas.create_window(280, 174, window=self._btn_probe, anchor="nw")

        self._hero_canvas.create_text(
            28, 240,
            text="Starts the selected bridge & model on MuMu.\nClick again to stop immediately.",
            font=("Segoe UI", 9), fill=FG_SUB, anchor="nw", justify="left",
        )
        self._hero_canvas.create_text(
            280, 240,
            text="Pushes cr_reader to MuMu, forwards port 26789,\nand verifies read-only attestation.",
            font=("Segoe UI", 9), fill=FG_SUB, anchor="nw", justify="left",
        )

        def _on_hero_resize(ev) -> None:
            w = max(420, ev.width)
            if self._hero_glow_id is not None:
                self._hero_canvas.coords(self._hero_glow_id, w - 310, -70)
            self._hero_canvas.coords(self._hero_elapsed_lbl_id, w - 44, 40)
            self._hero_canvas.coords(self._hero_elapsed_id, w - 44, 58)

        self._hero_canvas.bind("<Configure>", _on_hero_resize)

        # Configuration Card
        cfg_card = tk.Frame(
            top_grid, bg=BG_SURFACE, padx=20, pady=18,
            highlightbackground=BORDER, highlightthickness=1,
        )
        cfg_card.grid(row=0, column=1, sticky="nsew")

        cfg_hdr = tk.Frame(cfg_card, bg=BG_SURFACE)
        cfg_hdr.pack(fill=tk.X, pady=(0, 14))
        tk.Label(cfg_hdr, text="Configuration", font=("Segoe UI", 11, "bold"),
                 bg=BG_SURFACE, fg=FG_TEXT).pack(side=tk.LEFT)
        self._make_btn(
            cfg_hdr, "↻", self._refresh_models,
            bg=BG_SURFACE, hover_bg=BG_INPUT_HOVER, fg=FG_MUTED, font=("Segoe UI", 11, "bold"),
            padx=7, pady=1,
        ).pack(side=tk.RIGHT)

        tk.Label(cfg_card, text="Bridge", font=("Segoe UI", 8),
                 bg=BG_SURFACE, fg=FG_SUB).pack(anchor="w", pady=(0, 5))
        self._combo_bridge = ttk.Combobox(
            cfg_card, textvariable=self._bridge_var,
            values=(BRIDGE_ALL, BRIDGE_LIGHT_V4, BRIDGE_CR_RL, BRIDGE_BUTTERCUP),
            state="readonly", font=("Segoe UI", 9), style="Dark.TCombobox",
        )
        self._combo_bridge.pack(fill=tk.X, pady=(0, 12))
        self._combo_bridge.bind("<<ComboboxSelected>>", lambda _e: self._apply_bridge_filter())

        tk.Label(cfg_card, text="Model (.pt)", font=("Segoe UI", 8),
                 bg=BG_SURFACE, fg=FG_SUB).pack(anchor="w", pady=(0, 5))
        self._combo_model = ttk.Combobox(
            cfg_card, textvariable=self._model_var,
            state="readonly", font=("Segoe UI", 9), style="Dark.TCombobox",
        )
        self._combo_model.pack(fill=tk.X, pady=(0, 12))
        self._combo_model.bind("<<ComboboxSelected>>", lambda _e: self._on_model_selected())

        tk.Label(cfg_card, text="Expected deck", font=("Segoe UI", 8),
                 bg=BG_SURFACE, fg=FG_SUB).pack(anchor="w", pady=(0, 5))
        self._combo_deck = ttk.Combobox(
            cfg_card, textvariable=self._deck_profile_var,
            values=(DECK_AUTO, DECK_GRAVEYARD, DECK_ANY),
            state="readonly", font=("Segoe UI", 9), style="Dark.TCombobox",
        )
        self._combo_deck.pack(fill=tk.X, pady=(0, 10))
        self._combo_deck.bind("<<ComboboxSelected>>", lambda _e: self._update_deck_banner())

        self._lbl_deck_banner = tk.Label(
            cfg_card, text="✓  Trained deck: Graveyard",
            font=("Segoe UI", 9), bg=BG_SURFACE, fg=ACCENT_CYAN, anchor="w", justify="left", wraplength=340,
        )
        self._lbl_deck_banner.pack(fill=tk.X)

        # Row 2: This session
        kpi_hdr = tk.Frame(page, bg=BG_BASE)
        kpi_hdr.pack(fill=tk.X, pady=(0, 10))
        tk.Label(kpi_hdr, text="This session", font=("Segoe UI", 12, "bold"),
                 bg=BG_BASE, fg=FG_TEXT).pack(side=tk.LEFT)
        tk.Label(kpi_hdr, text="   Current session metrics", font=("Segoe UI", 9),
                 bg=BG_BASE, fg=FG_SUB).pack(side=tk.LEFT)

        kpi_row = tk.Frame(page, bg=BG_BASE)
        kpi_row.pack(fill=tk.X, pady=(0, 20))

        def _kpi_card(title: str, default_val: str, default_sub: str, dot_col: str, with_bar: bool = False):
            card = tk.Frame(kpi_row, bg=BG_SURFACE, padx=18, pady=14,
                            highlightbackground=BORDER, highlightthickness=1)
            card.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 12))
            trow = tk.Frame(card, bg=BG_SURFACE)
            trow.pack(fill=tk.X)
            tk.Label(trow, text="■", font=("Segoe UI", 7), bg=BG_SURFACE, fg=dot_col).pack(side=tk.LEFT, padx=(0, 7))
            tk.Label(trow, text=title, font=("Segoe UI", 9), bg=BG_SURFACE, fg=FG_MUTED).pack(side=tk.LEFT)
            v = tk.Label(card, text=default_val, font=("Segoe UI", 21, "bold"), bg=BG_SURFACE, fg=FG_TEXT)
            v.pack(anchor="w", pady=(8, 4))
            if with_bar:
                bar_holder = tk.Frame(card, bg=BG_SURFACE)
                bar_holder.pack(fill=tk.X, pady=(6, 0))
                s = tk.Label(card, text=default_sub, font=("Segoe UI", 9), bg=BG_SURFACE, fg=FG_SUB)
                return v, s, card, bar_holder
            s = tk.Label(card, text=default_sub, font=("Segoe UI", 9), bg=BG_SURFACE, fg=FG_SUB)
            s.pack(anchor="w")
            return v, s, card, None

        self._kpi_plays_v, self._kpi_plays_s, _, _ = _kpi_card("Confirmed plays", "0", "Current session", ACCENT_CYAN)
        self._kpi_games_v, self._kpi_games_s, _, _ = _kpi_card("Games played", "0", "0W · 0L", ACCENT_VIOLET_SOFT)
        self._kpi_wr_v, self._kpi_wr_s, _, self._wr_bar_holder = _kpi_card("Win rate", "—", "No games yet", ACCENT_PURPLE, with_bar=True)
        self._kpi_streak_v, self._kpi_streak_s, last_card, _ = _kpi_card("Current streak", "None", "Best: 0", ACCENT_MAGENTA)
        last_card.pack_configure(padx=(0, 0))
        self._redraw_session_wr_bar(None)

        # Row 3: Session activity
        log_card = tk.Frame(page, bg=BG_LOG, highlightbackground=BORDER, highlightthickness=1)
        log_card.pack(fill=tk.BOTH, expand=True)

        act_hdr = tk.Frame(log_card, bg=BG_LOG, padx=18, pady=10)
        act_hdr.pack(fill=tk.X)
        tk.Label(act_hdr, text="Session activity", font=("Segoe UI", 10, "bold"),
                 bg=BG_LOG, fg=FG_TEXT).pack(side=tk.LEFT)
        self._lbl_log_count = tk.Label(
            act_hdr, text="0", font=("Consolas", 8, "bold"),
            bg="#1b1729", fg=FG_SUB, padx=7, pady=2,
        )
        self._lbl_log_count.pack(side=tk.LEFT, padx=(8, 0))

        self._make_btn(
            act_hdr, "Clear", self._clear_logs,
            bg=BG_LOG, hover_bg=BG_INPUT_HOVER, fg=FG_MUTED, font=("Segoe UI", 8),
            padx=10, pady=3, border=BORDER_BRIGHT,
        ).pack(side=tk.RIGHT)
        self._make_btn(
            act_hdr, "Copy", self._copy_logs,
            bg=BG_LOG, hover_bg=BG_INPUT_HOVER, fg=FG_MUTED, font=("Segoe UI", 8),
            padx=10, pady=3,
        ).pack(side=tk.RIGHT, padx=(0, 8))

        tk.Frame(log_card, bg=BORDER_SUBTLE, height=1).pack(fill=tk.X)

        log_inner = tk.Frame(log_card, bg=BG_LOG)
        log_inner.pack(fill=tk.BOTH, expand=True)
        self._txt_log = tk.Text(
            log_inner, bg=BG_LOG, fg=FG_MUTED, insertbackground=FG_TEXT,
            font=("Consolas", 9), relief=tk.FLAT, wrap=tk.WORD, state=tk.DISABLED,
            padx=18, pady=12, spacing1=2, spacing3=2,
        )
        scroll = tk.Scrollbar(log_inner, command=self._txt_log.yview)
        self._txt_log.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self._txt_log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        # Exact Handoff log palette
        self._txt_log.tag_configure("ts", foreground=FG_FAINT)
        self._txt_log.tag_configure("info", foreground=FG_MUTED)
        self._txt_log.tag_configure("ok", foreground=ACCENT_CYAN)
        self._txt_log.tag_configure("play", foreground=FG_TEXT)
        self._txt_log.tag_configure("win", foreground=ACCENT_MAGENTA)
        self._txt_log.tag_configure("warn", foreground=ACCENT_WARN)
        self._txt_log.tag_configure("err", foreground=ACCENT_WARN)
        self._txt_log.tag_configure("system", foreground=FG_SUB)
        self._txt_log.tag_configure("raw", foreground=FG_MUTED)

        self._log("Light AI ready. Pick a bridge & model, then click '▶ START LIGHT AI'.", "ok")
        return page

    def _redraw_session_wr_bar(self, ratio: float | None) -> None:
        for w in self._wr_bar_holder.winfo_children():
            w.destroy()
        _draw_gradient_bar(self._wr_bar_holder, ratio, width=200, height=4, bg=BG_SURFACE).pack(anchor="w", fill=tk.X)

    # ---------------- Page 2: Models & Bridges ----------------
    def _build_models_page(self, parent: tk.Widget) -> tk.Frame:
        page = tk.Frame(parent, bg=BG_BASE, padx=32, pady=26)

        hdr = tk.Frame(page, bg=BG_BASE)
        hdr.pack(fill=tk.X, pady=(0, 22))
        hdr_l = tk.Frame(hdr, bg=BG_BASE)
        hdr_l.pack(side=tk.LEFT)
        tk.Label(hdr_l, text="Models & Bridges", font=("Segoe UI", 20, "bold"),
                 bg=BG_BASE, fg=FG_TEXT).pack(anchor="w")
        tk.Label(
            hdr_l,
            text="Bridges connect Light AI to the game. Models are the trained policies (.pt) a bridge runs.",
            font=("Segoe UI", 9), bg=BG_BASE, fg=FG_MUTED,
        ).pack(anchor="w", pady=(3, 0))

        btns = tk.Frame(hdr, bg=BG_BASE)
        btns.pack(side=tk.RIGHT, anchor="s")
        self._make_btn(btns, "Open folder", self._open_models_folder,
                       bg=BG_BASE, hover_bg=BG_INPUT_HOVER, fg=FG_TEXT, border=BORDER_BRIGHT,
                       padx=14, pady=7).pack(side=tk.LEFT, padx=(0, 8))
        self._make_btn(btns, "+  Import model", self._add_model,
                       bg=BG_BASE, fg="#ffffff",
                       padx=16, pady=7, image=self._grad_import_btn).pack(side=tk.LEFT)

        wrap = tk.Frame(page, bg=BG_BASE)
        wrap.pack(fill=tk.BOTH, expand=True)
        canvas = tk.Canvas(wrap, bg=BG_BASE, highlightthickness=0, bd=0)
        sb = tk.Scrollbar(wrap, orient=tk.VERTICAL, command=canvas.yview)
        self._models_list_wrap = tk.Frame(canvas, bg=BG_BASE)
        self._models_list_wrap.bind("<Configure>", lambda _e: canvas.configure(scrollregion=canvas.bbox("all")))
        win_id = canvas.create_window((0, 0), window=self._models_list_wrap, anchor="nw")
        canvas.bind("<Configure>", lambda e: canvas.itemconfig(win_id, width=e.width))
        canvas.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        return page

    def _rebuild_models_cards(self) -> None:
        for w in self._models_list_wrap.winfo_children():
            w.destroy()

        tk.Label(self._models_list_wrap, text="BRIDGES", font=("Segoe UI", 8, "bold"),
                 bg=BG_BASE, fg=FG_SUB).pack(anchor="w", pady=(0, 10))

        bridges_row = tk.Frame(self._models_list_wrap, bg=BG_BASE)
        bridges_row.pack(fill=tk.X, pady=(0, 24))

        active_bridge = self._selected_model_info["bridge"] if self._selected_model_info else BRIDGE_LIGHT_V4
        bridge_defs = [
            (BRIDGE_LIGHT_V4, "Light V4", "PolicySessionV4", "Graveyard"),
            (BRIDGE_CR_RL, "cr-rl-public", "CrRlSession", "General / Meta"),
            (BRIDGE_BUTTERCUP, "Buttercup by B)", "ButtercupSession", "Evo Ebarbs / Ram"),
        ]
        for idx, (bfull, btitle, bcls, bdeck) in enumerate(bridge_defs):
            cnt = sum(1 for m in self._all_models if m["bridge"] == bfull)
            is_act = active_bridge == bfull
            card = tk.Frame(
                bridges_row, bg=BG_SURFACE, padx=20, pady=18,
                highlightbackground="#4a3890" if is_act else BORDER, highlightthickness=1,
            )
            card.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 14 if idx < 2 else 0))

            top = tk.Frame(card, bg=BG_SURFACE)
            top.pack(fill=tk.X)
            tk.Label(top, text=btitle, font=("Segoe UI", 12, "bold"), bg=BG_SURFACE, fg=FG_TEXT).pack(side=tk.LEFT)
            st_txt = "Active" if is_act else "Available"
            st_bg = BG_TINT_CYAN if is_act else "#221d33"
            st_fg = ACCENT_CYAN if is_act else FG_MUTED
            tk.Label(top, text=st_txt, font=("Segoe UI", 8, "bold"),
                     bg=st_bg, fg=st_fg, padx=9, pady=2).pack(side=tk.RIGHT)

            tk.Label(card, text=bcls, font=("Consolas", 9), bg=BG_SURFACE, fg=FG_SUB).pack(anchor="w", pady=(2, 12))
            tk.Label(card, text=f"{cnt} model(s)     Default deck {bdeck}",
                     font=("Segoe UI", 9), bg=BG_SURFACE, fg=FG_MUTED).pack(anchor="w")

        tk.Label(self._models_list_wrap, text="MODELS", font=("Segoe UI", 8, "bold"),
                 bg=BG_BASE, fg=FG_SUB).pack(anchor="w", pady=(0, 10))

        if not self._all_models:
            tk.Label(self._models_list_wrap, text="No .pt models found in modele/.",
                     font=("Segoe UI", 10), bg=BG_BASE, fg=FG_MUTED).pack(anchor="w", pady=10)
            return

        table = tk.Frame(self._models_list_wrap, bg=BG_SURFACE, highlightbackground=BORDER, highlightthickness=1)
        table.pack(fill=tk.X)

        hdr = tk.Frame(table, bg=BG_SURFACE, padx=20, pady=12)
        hdr.pack(fill=tk.X)
        for cname, cw in (("Model", 26), ("Bridge", 14), ("Trained deck", 22), ("Size", 12), ("Record", 16)):
            tk.Label(hdr, text=cname, font=("Segoe UI", 8, "bold"), bg=BG_SURFACE, fg=FG_SUB,
                     width=cw, anchor="w").pack(side=tk.LEFT)
        tk.Frame(table, bg=BORDER_SUBTLE, height=1).pack(fill=tk.X)

        for m in self._all_models:
            is_sel = self._selected_model_info is not None and self._selected_model_info["path"] == m["path"]
            tag, _, _ = bridge_meta(m["bridge"])
            arch, _ = expected_deck_for_model(m["name"], m["bridge"])
            st = self._model_stats.get(m["name"])
            rec_txt = f"{st['wins']}W {st['losses']}L" if st and st["games"] > 0 else "—"

            rbg = "#201a3b" if is_sel else BG_SURFACE
            row = tk.Frame(table, bg=rbg, padx=20, pady=13)
            row.pack(fill=tk.X)

            tk.Label(row, text=m["name"], font=("Consolas", 9), bg=rbg, fg=FG_TEXT, width=26, anchor="w").pack(side=tk.LEFT)
            tk.Label(row, text=tag, font=("Segoe UI", 9), bg=rbg, fg=FG_SEC, width=14, anchor="w").pack(side=tk.LEFT)
            tk.Label(row, text=arch, font=("Segoe UI", 9), bg=rbg, fg=FG_SEC, width=22, anchor="w").pack(side=tk.LEFT)
            tk.Label(row, text=f"{m['mb']:.1f} MB", font=("Consolas", 9), bg=rbg, fg=FG_MUTED, width=12, anchor="w").pack(side=tk.LEFT)
            tk.Label(row, text=rec_txt, font=("Segoe UI", 9), bg=rbg, fg=FG_MUTED, width=16, anchor="w").pack(side=tk.LEFT)

            self._make_btn(
                row, "In use" if is_sel else "Use model",
                lambda info=m: self._select_model_from_card(info),
                bg=BG_TINT_CYAN if is_sel else "#221d33",
                hover_bg=BG_INPUT_HOVER,
                fg=ACCENT_CYAN if is_sel else FG_TEXT,
                font=("Segoe UI", 8, "bold"), padx=12, pady=4,
            ).pack(side=tk.RIGHT)
            tk.Frame(table, bg=BORDER_SUBTLE, height=1).pack(fill=tk.X)

    def _select_model_from_card(self, info: dict) -> None:
        self._bridge_var.set(info["bridge"])
        self._apply_bridge_filter(select_name=info["name"])
        self._show_page("play")

    # ---------------- Page 3: Match history ----------------
    def _build_history_page(self, parent: tk.Widget) -> tk.Frame:
        page = tk.Frame(parent, bg=BG_BASE, padx=32, pady=26)

        hdr = tk.Frame(page, bg=BG_BASE)
        hdr.pack(fill=tk.X, pady=(0, 20))
        hdr_l = tk.Frame(hdr, bg=BG_BASE)
        hdr_l.pack(side=tk.LEFT)
        tk.Label(hdr_l, text="Match history", font=("Segoe UI", 20, "bold"),
                 bg=BG_BASE, fg=FG_TEXT).pack(anchor="w")
        tk.Label(hdr_l, text="Every match Light AI has played on this machine.",
                 font=("Segoe UI", 9), bg=BG_BASE, fg=FG_MUTED).pack(anchor="w", pady=(3, 0))

        hdr_r = tk.Frame(hdr, bg=BG_BASE)
        hdr_r.pack(side=tk.RIGHT, anchor="s")

        seg = tk.Frame(hdr_r, bg=BG_SURFACE, padx=3, pady=3, highlightbackground=BORDER, highlightthickness=1)
        seg.pack(side=tk.LEFT, padx=(0, 10))
        for key, lbl in (("all", "All"), ("wins", "Wins"), ("losses", "Losses")):
            b = self._make_btn(
                seg, lbl, lambda k=key: self._set_hist_filter(k),
                bg="#2d2356" if key == "all" else BG_SURFACE,
                fg=FG_TEXT if key == "all" else FG_SUB,
                font=("Segoe UI", 9), padx=14, pady=4,
            )
            b.pack(side=tk.LEFT, padx=1)
            self._hist_filter_btns[key] = b

        self._make_btn(hdr_r, "Open runs", self._open_runs_folder,
                       bg=BG_SURFACE, hover_bg=BG_INPUT_HOVER, border=BORDER_BRIGHT,
                       padx=12, pady=5).pack(side=tk.LEFT, padx=(0, 6))
        self._make_btn(hdr_r, "↻", self._refresh_history,
                       bg=BG_SURFACE, hover_bg=BG_INPUT_HOVER, border=BORDER_BRIGHT,
                       padx=9, pady=5).pack(side=tk.LEFT)

        wrap = tk.Frame(page, bg=BG_BASE)
        wrap.pack(fill=tk.BOTH, expand=True)
        self._hist_canvas = tk.Canvas(wrap, bg=BG_BASE, highlightthickness=0, bd=0)
        sb = tk.Scrollbar(wrap, orient=tk.VERTICAL, command=self._hist_canvas.yview)
        self._hist_inner = tk.Frame(self._hist_canvas, bg=BG_BASE)
        self._hist_inner.bind("<Configure>", lambda _e: self._hist_canvas.configure(scrollregion=self._hist_canvas.bbox("all")))
        self._hist_win_id = self._hist_canvas.create_window((0, 0), window=self._hist_inner, anchor="nw")
        self._hist_canvas.bind("<Configure>", lambda e: self._hist_canvas.itemconfig(self._hist_win_id, width=e.width))
        self._hist_canvas.configure(yscrollcommand=sb.set)
        sb.pack(side=tk.RIGHT, fill=tk.Y)
        self._hist_canvas.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self._refresh_history()
        return page

    def _set_hist_filter(self, key: str) -> None:
        self._hist_filter = key
        for k, btn in self._hist_filter_btns.items():
            act = k == key
            btn.config(bg="#2d2356" if act else BG_SURFACE, fg=FG_TEXT if act else FG_SUB)
        self._refresh_history()

    def _compute_model_stats(self) -> dict[str, dict]:
        sha_to_name = {m["sha256"]: m["name"] for m in self._all_models if m.get("sha256")}
        stats: dict[str, dict] = {}
        if not RUNS_DIR.is_dir():
            return stats
        for rp in RUNS_DIR.rglob("result.json"):
            try:
                d = json.loads(rp.read_text("utf-8"))
                won = d.get("won")
                if won is None:
                    continue
                mname = d.get("checkpoint")
                if not mname:
                    sha = d.get("checkpoint_sha256")
                    if not sha and (rp.parent / "identity.json").is_file():
                        sha = json.loads((rp.parent / "identity.json").read_text("utf-8")).get("checkpoint_sha256")
                    mname = sha_to_name.get(sha, "older / unknown")
                rec = stats.setdefault(mname, {"wins": 0, "losses": 0, "games": 0, "elixir_sum": 0.0})
                rec["games"] += 1
                if won is True:
                    rec["wins"] += 1
                else:
                    rec["losses"] += 1
                rec["elixir_sum"] += float(d.get("avg_elixir") or 0.0)
            except Exception:
                pass
        return stats

    def _refresh_history(self) -> None:
        self._model_stats = self._compute_model_stats()
        for w in self._hist_inner.winfo_children():
            w.destroy()

        sha_to_name = {m["sha256"]: m["name"] for m in self._all_models if m.get("sha256")}
        results = (
            sorted(RUNS_DIR.rglob("result.json"), key=lambda p: p.stat().st_mtime, reverse=True)
            if RUNS_DIR.is_dir() else []
        )

        tot_w, tot_l, cur_w, best_w = 0, 0, 0, 0
        parsed_rows: list[dict] = []
        for rp in results:
            try:
                d = json.loads(rp.read_text("utf-8"))
                won = d.get("won")
                if won is True:
                    tot_w += 1
                elif won is False:
                    tot_l += 1
                mname = d.get("checkpoint")
                if not mname:
                    sha = d.get("checkpoint_sha256")
                    if not sha and (rp.parent / "identity.json").is_file():
                        sha = json.loads((rp.parent / "identity.json").read_text("utf-8")).get("checkpoint_sha256")
                    mname = sha_to_name.get(sha, "unknown")
                bridge = d.get("bridge") or (detect_checkpoint_bridge(MODELE_DIR / mname) if (MODELE_DIR / mname).is_file() else BRIDGE_LIGHT_V4)
                deck_lbl, _ = expected_deck_for_model(mname, bridge)
                mtime = dt.datetime.fromtimestamp(rp.stat().st_mtime)
                parsed_rows.append({
                    "won": won,
                    "model": mname,
                    "deck": deck_lbl,
                    "plays": f"{d.get('confirmed_plays')}/{d.get('plays')}",
                    "elixir": d.get("avg_elixir"),
                    "played": mtime.strftime("%Y-%m-%d %H:%M"),
                })
            except Exception:
                pass

        for r in reversed(parsed_rows):
            if r["won"] is True:
                cur_w += 1
                best_w = max(best_w, cur_w)
            elif r["won"] is False:
                cur_w = 0

        tot_g = tot_w + tot_l
        wr_str = f"{(tot_w * 100.0 / tot_g):.0f}%" if tot_g else "—"
        kpi_row = tk.Frame(self._hist_inner, bg=BG_BASE)
        kpi_row.pack(fill=tk.X, pady=(0, 16))
        for idx, (lbl, val) in enumerate((
            ("Record", f"{tot_w}W {tot_l}L"),
            ("Win rate", wr_str),
            ("Total games", str(tot_g)),
            ("Best streak", f"{best_w}W" if best_w else "—"),
        )):
            c = tk.Frame(kpi_row, bg=BG_SURFACE, padx=18, pady=14, highlightbackground=BORDER, highlightthickness=1)
            c.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 8 if idx < 3 else 0))
            tk.Label(c, text=lbl, font=("Segoe UI", 9), bg=BG_SURFACE, fg=FG_MUTED).pack(anchor="w")
            tk.Label(c, text=val, font=("Segoe UI", 18, "bold"), bg=BG_SURFACE, fg=FG_TEXT).pack(anchor="w", pady=(6, 0))

        if self._model_stats:
            lb = tk.Frame(self._hist_inner, bg=BG_SURFACE, padx=18, pady=14,
                          highlightbackground=BORDER, highlightthickness=1)
            lb.pack(fill=tk.X, pady=(0, 16))
            tk.Label(lb, text="MODEL COMPARISON", font=("Segoe UI", 8, "bold"),
                     bg=BG_SURFACE, fg=FG_SUB).pack(anchor="w", pady=(0, 8))
            for mname, st in sorted(self._model_stats.items(), key=lambda kv: (-kv[1]["games"], kv[0])):
                g = st["games"]
                wr_ratio = (st["wins"] / g) if g else 0.0
                row = tk.Frame(lb, bg=BG_SURFACE)
                row.pack(fill=tk.X, pady=4)
                tk.Label(row, text=mname, font=("Consolas", 9), bg=BG_SURFACE, fg=FG_TEXT, width=26, anchor="w").pack(side=tk.LEFT)
                _draw_gradient_bar(row, wr_ratio, width=180, height=5, bg=BG_SURFACE).pack(side=tk.LEFT, padx=(6, 14))
                tk.Label(row, text=f"{wr_ratio * 100:.0f}% WR", font=("Segoe UI", 9, "bold"),
                         bg=BG_SURFACE, fg=ACCENT_CYAN if wr_ratio >= 0.5 else ACCENT_WARN, width=9, anchor="w").pack(side=tk.LEFT)
                tk.Label(row, text=f"{st['wins']}W {st['losses']}L ({g} games)",
                         font=("Segoe UI", 9), bg=BG_SURFACE, fg=FG_MUTED).pack(side=tk.LEFT)

        filtered = [
            r for r in parsed_rows
            if self._hist_filter == "all"
            or (self._hist_filter == "wins" and r["won"] is True)
            or (self._hist_filter == "losses" and r["won"] is False)
        ][:40]

        table = tk.Frame(self._hist_inner, bg=BG_SURFACE, highlightbackground=BORDER, highlightthickness=1)
        table.pack(fill=tk.X)
        th = tk.Frame(table, bg=BG_SURFACE, padx=20, pady=12)
        th.pack(fill=tk.X)
        for cname, cw in (("Result", 13), ("Deck", 20), ("Model", 26), ("Plays", 12), ("Avg Elixir", 10), ("Played", 16)):
            tk.Label(th, text=cname, font=("Segoe UI", 8, "bold"), bg=BG_SURFACE, fg=FG_SUB,
                     width=cw, anchor="w").pack(side=tk.LEFT)
        tk.Frame(table, bg=BORDER_SUBTLE, height=1).pack(fill=tk.X)

        if not filtered:
            tk.Label(table, text="No matching runs recorded yet.", font=("Segoe UI", 9),
                     bg=BG_SURFACE, fg=FG_SUB, pady=18).pack()
            return

        for r in filtered:
            won = r["won"]
            pill_txt = "✅ Victory" if won is True else ("❌ Defeat" if won is False else "🏁 Ended")
            pill_bg = BG_TINT_CYAN if won is True else (BG_TINT_RED if won is False else BG_INPUT)
            pill_fg = ACCENT_CYAN if won is True else (ACCENT_WARN if won is False else FG_SUB)
            row = tk.Frame(table, bg=BG_SURFACE, padx=20, pady=10)
            row.pack(fill=tk.X)
            pill_wrap = tk.Frame(row, bg=BG_SURFACE, width=112, height=26)
            pill_wrap.pack(side=tk.LEFT)
            pill_wrap.pack_propagate(False)
            tk.Label(pill_wrap, text=pill_txt, font=("Segoe UI", 8, "bold"),
                     bg=pill_bg, fg=pill_fg, padx=9, pady=2).pack(anchor="w")
            tk.Label(row, text=r["deck"], font=("Segoe UI", 9), bg=BG_SURFACE, fg=FG_SEC, width=20, anchor="w").pack(side=tk.LEFT)
            tk.Label(row, text=r["model"], font=("Consolas", 9), bg=BG_SURFACE, fg=FG_TEXT, width=26, anchor="w").pack(side=tk.LEFT)
            tk.Label(row, text=r["plays"], font=("Consolas", 9), bg=BG_SURFACE, fg=FG_MUTED, width=12, anchor="w").pack(side=tk.LEFT)
            tk.Label(row, text=str(r["elixir"] or "—"), font=("Consolas", 9), bg=BG_SURFACE, fg=FG_MUTED, width=10, anchor="w").pack(side=tk.LEFT)
            tk.Label(row, text=r["played"], font=("Segoe UI", 9), bg=BG_SURFACE, fg=FG_SUB, width=16, anchor="w").pack(side=tk.LEFT)
            tk.Frame(table, bg=BORDER_SUBTLE, height=1).pack(fill=tk.X)

    # ---------------- Page 4: Setup & settings ----------------
    def _build_settings_page(self, parent: tk.Widget) -> tk.Frame:
        page = tk.Frame(parent, bg=BG_BASE, padx=32, pady=26)

        tk.Label(page, text="Setup & settings", font=("Segoe UI", 20, "bold"),
                 bg=BG_BASE, fg=FG_TEXT).pack(anchor="w")
        tk.Label(page, text="Emulator connection, probe, AI runtime and session limits.",
                 font=("Segoe UI", 9), bg=BG_BASE, fg=FG_MUTED).pack(anchor="w", pady=(3, 20))

        grid = tk.Frame(page, bg=BG_BASE)
        grid.pack(fill=tk.BOTH, expand=True)
        grid.grid_columnconfigure(0, weight=1)
        grid.grid_columnconfigure(1, weight=1)

        def _card(r: int, c: int, title: str, status_attr: str | None = None) -> tk.Frame:
            box = tk.Frame(grid, bg=BG_SURFACE, padx=20, pady=18,
                           highlightbackground=BORDER, highlightthickness=1)
            box.grid(row=r, column=c, sticky="new", padx=(0, 16 if c == 0 else 0), pady=(0, 16 if r == 0 else 0))
            top = tk.Frame(box, bg=BG_SURFACE)
            top.pack(fill=tk.X, pady=(0, 10))
            tk.Label(top, text=title, font=("Segoe UI", 11, "bold"), bg=BG_SURFACE, fg=FG_TEXT).pack(side=tk.LEFT)
            if status_attr:
                lbl = tk.Label(top, text="● ...", font=("Segoe UI", 8, "bold"), bg=BG_SURFACE, fg=FG_SUB)
                lbl.pack(side=tk.RIGHT)
                setattr(self, status_attr, lbl)
            return box

        def _setting_row(parent_card: tk.Frame, title: str, sub: str) -> tk.Frame:
            tk.Frame(parent_card, bg=BORDER_SUBTLE, height=1).pack(fill=tk.X)
            row = tk.Frame(parent_card, bg=BG_SURFACE, pady=12)
            row.pack(fill=tk.X)
            txt = tk.Frame(row, bg=BG_SURFACE)
            txt.pack(side=tk.LEFT, fill=tk.X, expand=True)
            tk.Label(txt, text=title, font=("Segoe UI", 9, "bold"), bg=BG_SURFACE, fg=FG_TEXT).pack(anchor="w")
            tk.Label(txt, text=sub, font=("Segoe UI", 8), bg=BG_SURFACE, fg=FG_SUB).pack(anchor="w", pady=(1, 0))
            return row

        # Card 1: Emulator · MuMu
        c_emu = _card(0, 0, "Emulator · MuMu", "_set_emu_status")
        r_adb = _setting_row(c_emu, "ADB address", "Where MuMu exposes ADB")
        tk.Entry(
            r_adb, textvariable=self._adb_serial_var, width=20,
            bg=BG_INPUT, fg=FG_TEXT, insertbackground=FG_TEXT, relief=tk.FLAT,
            font=("Consolas", 9), highlightbackground=BORDER_BRIGHT, highlightthickness=1,
        ).pack(side=tk.RIGHT, ipady=5)

        r_test = tk.Frame(c_emu, bg=BG_SURFACE)
        r_test.pack(fill=tk.X, pady=(6, 0))
        self._make_btn(
            r_test, "Test connection", self._test_adb_clicked,
            bg=BG_SURFACE, hover_bg=BG_INPUT_HOVER, fg=FG_TEXT, border=BORDER_BRIGHT,
            font=("Segoe UI", 8, "bold"), padx=12, pady=5,
        ).pack(side=tk.RIGHT)
        self._make_btn(
            r_test, "⚡ Prepare probe", self._prepare_probe_clicked,
            bg=BG_INPUT, hover_bg=BG_INPUT_HOVER, fg=FG_TEXT, border=BORDER_BRIGHT,
            font=("Segoe UI", 8, "bold"), padx=12, pady=5,
        ).pack(side=tk.RIGHT, padx=(0, 8))

        # Card 2: Probe
        c_probe = _card(0, 1, "Probe", "_set_probe_status")
        r_port = _setting_row(c_probe, "Forwarded port", "cr_reader listens here")
        tk.Entry(
            r_port, textvariable=self._probe_port_var, width=10, justify="right",
            bg=BG_INPUT, fg=FG_TEXT, insertbackground=FG_TEXT, relief=tk.FLAT,
            font=("Consolas", 9), highlightbackground=BORDER_BRIGHT, highlightthickness=1,
        ).pack(side=tk.RIGHT, ipady=5)

        r_att = _setting_row(c_probe, "Verify read-only attestation", "Required before every start")
        _ToggleSwitch(r_att, self._verify_attest_var, bg=BG_SURFACE).pack(side=tk.RIGHT)

        r_prep = _setting_row(c_probe, "Prepare probe on start", "Skip the manual Prepare step")
        _ToggleSwitch(r_prep, self._prepare_on_start_var, bg=BG_SURFACE).pack(side=tk.RIGHT)

        r_rich = _setting_row(c_probe, "Rich observation (v3)", "Full spatial + elixir telemetry")
        _ToggleSwitch(r_rich, self._rich_var, bg=BG_SURFACE).pack(side=tk.RIGHT)

        r_safe = _setting_row(c_probe, "Safe mode (unknown cards)", "Allow --allow-unknown-semantics")
        _ToggleSwitch(r_safe, self._safe_sem_var, bg=BG_SURFACE).pack(side=tk.RIGHT)

        # Card 3: AI runtime
        c_rt = _card(1, 0, "AI runtime")
        r_dev = _setting_row(c_rt, "Inference device", "Auto picks CUDA when available")
        seg_dev = tk.Frame(r_dev, bg=BG_INPUT, padx=3, pady=3)
        seg_dev.pack(side=tk.RIGHT)
        for val, lbl in (("auto", "Auto"), ("cuda", "CUDA"), ("cpu", "CPU")):
            b = self._make_btn(
                seg_dev, lbl, lambda v=val: self._set_device(v),
                bg="#2d2356" if self._device_var.get() == val else BG_INPUT,
                fg=FG_TEXT if self._device_var.get() == val else FG_SUB,
                font=("Segoe UI", 8, "bold"), padx=11, pady=4,
            )
            b.pack(side=tk.LEFT, padx=1)
            self._seg_device_btns[val] = b

        r_mode = _setting_row(c_rt, "Sampling mode", "How the policy chooses actions")
        seg_mode = tk.Frame(r_mode, bg=BG_INPUT, padx=3, pady=3)
        seg_mode.pack(side=tk.RIGHT)
        for val in ("Hybrid", "Deterministic", "Stochastic"):
            b = self._make_btn(
                seg_mode, val, lambda v=val: self._set_mode(v),
                bg="#2d2356" if self._mode_var.get() == val else BG_INPUT,
                fg=FG_TEXT if self._mode_var.get() == val else FG_SUB,
                font=("Segoe UI", 8, "bold"), padx=10, pady=4,
            )
            b.pack(side=tk.LEFT, padx=1)
            self._seg_mode_btns[val] = b

        # Card 4: Session
        c_sess = _card(1, 1, "Session")
        r_max = _setting_row(c_sess, "Stop after (matches)", "Ends the session automatically")
        tk.Spinbox(
            r_max, from_=1, to=100, textvariable=self._matches_var, width=6,
            bg=BG_INPUT, fg=FG_TEXT, buttonbackground=BG_SURFACE_ALT,
            insertbackground=FG_TEXT, relief=tk.FLAT, font=("Consolas", 9),
            highlightbackground=BORDER_BRIGHT, highlightthickness=1,
        ).pack(side=tk.RIGHT, ipady=4)

        r_3l = _setting_row(c_sess, "Stop on 3-loss streak", "Safety brake after 3 consecutive losses")
        _ToggleSwitch(r_3l, self._stop_3loss_var, bg=BG_SURFACE).pack(side=tk.RIGHT)

        r_top = _setting_row(c_sess, "Keep window on top", "Pin Light AI above MuMu")
        _ToggleSwitch(
            r_top, self._topmost_var,
            command=lambda: self.attributes("-topmost", bool(self._topmost_var.get())),
            bg=BG_SURFACE,
        ).pack(side=tk.RIGHT)

        r_snd = _setting_row(c_sess, "Sound on match end", "Play notification sound after a game")
        _ToggleSwitch(r_snd, self._sound_end_var, bg=BG_SURFACE).pack(side=tk.RIGHT)

        return page

    def _set_device(self, val: str) -> None:
        self._device_var.set(val)
        for k, b in self._seg_device_btns.items():
            act = k == val
            b.config(bg="#2d2356" if act else BG_INPUT, fg=FG_TEXT if act else FG_SUB)
        self._sync_top_cfg_pill()

    def _set_mode(self, val: str) -> None:
        self._mode_var.set(val)
        for k, b in self._seg_mode_btns.items():
            act = k == val
            b.config(bg="#2d2356" if act else BG_INPUT, fg=FG_TEXT if act else FG_SUB)
        self._sync_top_cfg_pill()

    def _sync_top_cfg_pill(self) -> None:
        self._top_cfg_pill.config(text=f"⚙  {self._device_var.get()} · {self._mode_var.get()}")

    def _test_adb_clicked(self) -> None:
        serial = self._adb_serial_var.get().strip() or DEFAULT_ADB_SERIAL
        ok = adb_connected(serial)
        self._log(
            f"ADB test ({serial}): {'Connected' if ok else 'Offline'}",
            "ok" if ok else "err",
        )
        messagebox.showinfo("ADB Test", f"MuMu ({serial}): {'Connected' if ok else 'Not detected'}")

    # ---------------- Navigation ----------------
    def _show_page(self, key: str) -> None:
        self._active_page = key
        for k, frame in self._pages.items():
            if k == key:
                frame.pack(fill=tk.BOTH, expand=True)
            else:
                frame.pack_forget()
        for k, btn in self._nav_buttons.items():
            active = k == key
            bg_row = BG_SURFACE_ALT if active else BG_SIDEBAR
            self._nav_rows[k].config(bg=bg_row)
            ind = self._nav_indicators[k]
            ind.config(bg=bg_row)
            ind.delete("all")
            if active:
                # 3px vertical gradient #3FE0FF -> #E055FF
                for y in range(8, 28):
                    t = (y - 8) / 19.0
                    r = int(63 + (224 - 63) * t)
                    g = int(224 + (85 - 224) * t)
                    ind.create_line(0, y, 3, y, fill=f"#{r:02x}{g:02x}ff")
            btn.config(bg=bg_row, fg=FG_TEXT if active else FG_MUTED)

        if key == "play":
            self._btn_top_action.pack_forget()
        else:
            if not self._btn_top_action.winfo_ismapped():
                self._btn_top_action.pack(side=tk.LEFT, padx=(10, 0))

        titles = {
            "play": "Play",
            "models": "Models & Bridges",
            "history": "Match history",
            "settings": "Setup & settings",
        }
        self._lbl_breadcrumb.config(text=titles.get(key, key))
        if key == "history":
            self._refresh_history()
        elif key == "models":
            self._model_stats = self._compute_model_stats()
            self._rebuild_models_cards()

    # ---------------- Logging (capped at 200 lines) ----------------
    def _clear_logs(self) -> None:
        self._log_lines.clear()
        self._txt_log.config(state=tk.NORMAL)
        self._txt_log.delete("1.0", tk.END)
        self._txt_log.config(state=tk.DISABLED)
        self._lbl_log_count.config(text="0")

    def _copy_logs(self) -> None:
        content = self._txt_log.get("1.0", tk.END).strip()
        self.clipboard_clear()
        self.clipboard_append(content)
        self._log("Session log copied to clipboard.", "system")

    def _log(self, text: str, tag: str = "raw") -> None:
        ts = f"[{time.strftime('%H:%M:%S')}]"
        self._log_queue.put((ts, f"{text}\n", tag))

    def _drain_log_queue(self) -> None:
        changed = False
        try:
            while True:
                ts, msg, tag = self._log_queue.get_nowait()
                self._log_lines.append((ts, msg, tag))
                changed = True
        except queue.Empty:
            pass

        if changed:
            if len(self._log_lines) > 200:
                self._log_lines = self._log_lines[-200:]
            self._txt_log.config(state=tk.NORMAL)
            self._txt_log.delete("1.0", tk.END)
            for ts, msg, tag in self._log_lines:
                self._txt_log.insert(tk.END, ts + "   ", "ts")
                self._txt_log.insert(tk.END, msg, tag)
            self._txt_log.see(tk.END)
            self._txt_log.config(state=tk.DISABLED)
            self._lbl_log_count.config(text=str(len(self._log_lines)))
        self.after(120, self._drain_log_queue)

    def _pulse_live(self) -> None:
        self._pulse_state = not self._pulse_state
        if self._ai_proc is not None and self._ai_proc.poll() is None:
            col = ACCENT_MAGENTA if self._pulse_state else ACCENT_VIOLET
            self._lbl_hero_pill.config(fg=col)
            self._mini_dot.config(fg=col)
        self.after(650, self._pulse_live)

    def _tick_elapsed(self) -> None:
        if self._ai_proc is not None and self._ai_proc.poll() is None and self._session_start_ts is not None:
            secs = int(time.monotonic() - self._session_start_ts)
            el = f"{secs // 60}m {secs % 60:02d}s"
            self._hero_canvas.itemconfig(self._hero_elapsed_id, text=el)
            self._top_pill.config(text=f"●  Running · {el}")
            self._mini_sub.config(text=f"{el} · {self._wins}W {self._losses}L")
        self.after(1000, self._tick_elapsed)

    def _set_running_ui(self, running: bool) -> None:
        if running:
            self._current_match_num = self._wins + self._losses + 1
            self._lbl_hero_pill.config(text="●  LIVE", bg=BG_TINT_MAGENTA, fg=ACCENT_MAGENTA_TXT)
            self._hero_canvas.itemconfig(self._hero_title_id, text=f"Playing · Match {self._current_match_num}")
            self._btn_main_start.config(
                text="■   Stop Light AI   [F5]", image="",
                bg=BG_TINT_MAGENTA, activebackground="#3b1b49", fg=ACCENT_MAGENTA_BTN_TXT,
                padx=22, pady=12, highlightbackground=ACCENT_MAGENTA, highlightthickness=1,
            )
            self._btn_top_action.config(
                text="■  Stop AI", image="",
                bg=BG_TINT_MAGENTA, activebackground="#3b1b49", fg=ACCENT_MAGENTA_BTN_TXT,
                padx=14, pady=5, highlightbackground=ACCENT_MAGENTA, highlightthickness=1,
            )
            self._top_pill.config(text="●  Running · 0m 00s", bg=BG_TINT_MAGENTA, fg=ACCENT_MAGENTA_TXT,
                                  highlightbackground="#57266b")
            self._mini_dot.config(fg=ACCENT_MAGENTA)
            self._mini_title.config(text=f"Running — Match {self._current_match_num}")
        else:
            self._session_start_ts = None
            self._lbl_hero_pill.config(text="●  IDLE", bg=BG_TINT_CYAN, fg=ACCENT_CYAN)
            self._hero_canvas.itemconfig(self._hero_title_id, text="Ready to play")
            self._hero_canvas.itemconfig(self._hero_elapsed_id, text="0m 00s")
            if self._grad_primary_lg is not None:
                self._btn_main_start.config(
                    text="▶   Start Light AI   [F5]", image=self._grad_primary_lg,
                    bg=BG_SURFACE, fg="#ffffff", padx=0, pady=0, highlightthickness=0,
                )
            if self._grad_primary_sm is not None:
                self._btn_top_action.config(
                    text="▶  Start AI", image=self._grad_primary_sm,
                    bg=BG_TOPBAR, fg="#ffffff", padx=0, pady=0, highlightthickness=0,
                )
            self._top_pill.config(text="●  Ready", bg=BG_TINT_CYAN, fg=ACCENT_CYAN, highlightbackground="#1e4959")
            self._mini_dot.config(fg=ACCENT_CYAN)
            self._mini_title.config(text="Idle — Ready to start")

    def _poll_status_async(self) -> None:
        serial = self._adb_serial_var.get().strip() or DEFAULT_ADB_SERIAL
        try:
            port = int(self._probe_port_var.get())
        except Exception:
            port = DEFAULT_PROBE_PORT

        def _worker() -> None:
            adb_ok = adb_connected(serial)
            pr_ok, _ = probe_attest_ok(port=port, timeout=1.0)
            ai_ok = self._selected_model_info is not None

            def _apply() -> None:
                self._dot_ai.config(fg=ACCENT_CYAN if ai_ok else ACCENT_WARN)
                self._val_ai.config(text="Ready" if ai_ok else "No .pt", fg=ACCENT_CYAN if ai_ok else ACCENT_WARN)

                self._dot_mumu.config(fg=ACCENT_CYAN if adb_ok else ACCENT_WARN)
                self._val_mumu.config(text="Ready" if adb_ok else "Offline", fg=ACCENT_CYAN if adb_ok else ACCENT_WARN)

                self._dot_probe.config(fg=ACCENT_CYAN if pr_ok else ACCENT_AMBER)
                self._val_probe.config(text="Ready" if pr_ok else "Standby", fg=ACCENT_CYAN if pr_ok else ACCENT_AMBER)

                if hasattr(self, "_set_emu_status"):
                    self._set_emu_status.config(
                        text="● Connected" if adb_ok else "● Offline",
                        fg=ACCENT_CYAN if adb_ok else ACCENT_WARN,
                    )
                if hasattr(self, "_set_probe_status"):
                    self._set_probe_status.config(
                        text="● Ready" if pr_ok else "● Standby",
                        fg=ACCENT_CYAN if pr_ok else ACCENT_AMBER,
                    )

            try:
                self.after(0, _apply)
            except Exception:
                pass

        threading.Thread(target=_worker, daemon=True).start()
        self.after(4000, self._poll_status_async)

    # ---------------- Model & Deck Management ----------------
    def _refresh_models(self, select_name: str | None = None) -> None:
        prev_name = select_name or (self._selected_model_info["name"] if self._selected_model_info else None)
        MODELE_DIR.mkdir(parents=True, exist_ok=True)
        models: list[dict] = []
        for p in sorted(MODELE_DIR.glob("*.pt")):
            mb = p.stat().st_size / (1024 * 1024)
            bridge = detect_checkpoint_bridge(p)
            try:
                sha = hashlib.sha256(p.read_bytes()).hexdigest()
            except Exception:
                sha = ""
            models.append({"name": p.name, "path": p, "mb": mb, "bridge": bridge, "sha256": sha})
        self._all_models = models
        self._model_stats = self._compute_model_stats()
        self._apply_bridge_filter(select_name=prev_name)
        self._rebuild_models_cards()

    def _apply_bridge_filter(self, select_name: str | None = None) -> None:
        want_bridge = self._bridge_var.get()
        if want_bridge == BRIDGE_ALL:
            filtered = list(self._all_models)
        else:
            filtered = [m for m in self._all_models if m["bridge"] == want_bridge]

        self._filtered_map = {}
        labels: list[str] = []
        target_label: str | None = None
        for m in filtered:
            tag, _, _ = bridge_meta(m["bridge"])
            lbl = f"{tag}  ·  {m['name']}  ({m['mb']:.1f} MB)"
            self._filtered_map[lbl] = m
            labels.append(lbl)
            if select_name and m["name"] == select_name:
                target_label = lbl
            elif target_label is None and m["name"] == "v7_upd_300.pt":
                target_label = lbl

        self._combo_model["values"] = labels
        if labels:
            self._model_var.set(target_label or labels[0])
            self._on_model_selected()
        else:
            self._model_var.set("No .pt model for this bridge")
            self._selected_model_info = None
            self._update_hero_sub()
            self._update_deck_banner()

    def _on_model_selected(self) -> None:
        self._selected_model_info = self._filtered_map.get(self._model_var.get())
        self._update_hero_sub()
        self._update_deck_banner()

    def _update_hero_sub(self) -> None:
        info = self._selected_model_info
        if info is None:
            self._hero_canvas.itemconfig(self._hero_sub_id, text="No model selected  ·  Import a .pt in Models & Bridges")
            return
        tag, cls_name, _ = bridge_meta(info["bridge"])
        st = self._model_stats.get(info["name"])
        if st and st["games"] > 0:
            wr = st["wins"] * 100.0 / st["games"]
            hist_str = f"History {st['wins']}W {st['losses']}L  {wr:.0f}% WR"
        else:
            hist_str = "History No matches yet"
        self._hero_canvas.itemconfig(
            self._hero_sub_id,
            text=f"Bridge {tag} ({cls_name})   Model {info['name']} {info['mb']:.1f} MB\n{hist_str}",
        )

    def _update_deck_banner(self) -> None:
        info = self._selected_model_info
        if info is None:
            self._lbl_deck_banner.config(text="Select a model to see its trained deck", fg=FG_SUB)
            return

        prof = self._deck_profile_var.get()
        if prof == DECK_GRAVEYARD:
            arch, req_cids = "Graveyard", {GRAVEYARD_CID}
        elif prof == DECK_ANY:
            arch, req_cids = "Any / Custom", set()
        else:
            arch, req_cids = expected_deck_for_model(info["name"], info["bridge"])

        if self._active_deck_cids and req_cids:
            if req_cids.issubset(set(self._active_deck_cids)):
                self._lbl_deck_banner.config(
                    text=f"✓  Active MuMu deck matches {arch}", fg=ACCENT_CYAN,
                )
            else:
                self._lbl_deck_banner.config(
                    text=f"⚠  Deck mismatch! Model expects {arch}, switch deck in Clash Royale",
                    fg=ACCENT_WARN,
                )
        else:
            self._lbl_deck_banner.config(text=f"✓  Trained deck: {arch}", fg=FG_MUTED)

    def _add_model(self) -> None:
        src_str = filedialog.askopenfilename(
            title="Choose a PyTorch model (.pt)",
            filetypes=[("PyTorch Models", "*.pt"), ("All files", "*.*")],
        )
        if not src_str:
            return
        src = Path(src_str)
        dst = MODELE_DIR / src.name
        try:
            MODELE_DIR.mkdir(parents=True, exist_ok=True)
            if dst.resolve() != src.resolve():
                if dst.exists():
                    if not messagebox.askyesno("Replace?", f"{src.name} already exists in modele/. Replace it?"):
                        return
                shutil.copy2(src, dst)
            bridge = detect_checkpoint_bridge(dst)
            self._bridge_var.set(BRIDGE_ALL)
            self._refresh_models(select_name=dst.name)
            self._log(f"Model imported: {dst.name} (detected bridge: {bridge})", "ok")
        except Exception as err:
            messagebox.showerror("Error", f"Unable to import model:\n{err}")

    def _open_models_folder(self) -> None:
        MODELE_DIR.mkdir(parents=True, exist_ok=True)
        os.startfile(str(MODELE_DIR))

    def _open_runs_folder(self) -> None:
        RUNS_DIR.mkdir(parents=True, exist_ok=True)
        os.startfile(str(RUNS_DIR))

    # ---------------- MuMu Probe Setup ----------------
    def _ensure_probe_ready(self) -> bool:
        serial = self._adb_serial_var.get().strip() or DEFAULT_ADB_SERIAL
        try:
            port = int(self._probe_port_var.get())
        except Exception:
            port = DEFAULT_PROBE_PORT

        if not adb_connected(serial):
            self._log(f"MuMu not detected on {serial}. Launch MuMu emulator first.", "err")
            return False

        subprocess.run(
            [str(ADB_EXE), "-s", serial, "forward", f"tcp:{port}", f"tcp:{port}"],
            capture_output=True, timeout=5, creationflags=CREATE_NO_WINDOW,
        )
        ok, info = probe_attest_ok(port=port, timeout=1.5)
        if ok or not self._verify_attest_var.get():
            self._log(f"Probe attested read-only · port {port} ({info})", "ok")
            return True

        if not self._prepare_on_start_var.get():
            self._log("Probe offline and 'Prepare probe on start' is disabled.", "err")
            return False

        self._log("Probe not running — auto-starting cr_reader on MuMu...", "warn")
        subprocess.run(
            [str(ADB_EXE), "-s", serial, "shell",
             "su 0 sh -c 'killall -9 cr_reader 2>/dev/null || true' || su -c 'killall -9 cr_reader 2>/dev/null || true'"],
            capture_output=True, timeout=5, creationflags=CREATE_NO_WINDOW,
        )
        local_reader = SONDE_DIR / "probe" / "out" / "cr_reader"
        if local_reader.is_file():
            subprocess.run(
                [str(ADB_EXE), "-s", serial, "push", str(local_reader), "/data/local/tmp/cr_reader.tmp"],
                capture_output=True, timeout=15, creationflags=CREATE_NO_WINDOW,
            )
            subprocess.run(
                [str(ADB_EXE), "-s", serial, "shell",
                 "mv -f /data/local/tmp/cr_reader.tmp /data/local/tmp/cr_reader && chmod 755 /data/local/tmp/cr_reader"],
                capture_output=True, timeout=5, creationflags=CREATE_NO_WINDOW,
            )

        launch_cmd = (
            "killall -9 cr_reader 2>/dev/null || true; "
            f"nohup /data/local/tmp/cr_reader --port {port} --probe /data/local/tmp/cr_reader "
            f">/data/local/tmp/cr_reader_{port}.log 2>&1 </dev/null &"
        )
        for attempt in range(1, 4):
            self._log(f"Launching cr_reader (attempt {attempt}/3)...", "info")
            r = subprocess.run(
                [str(ADB_EXE), "-s", serial, "shell", f"su 0 sh -c '{launch_cmd}'"],
                capture_output=True, text=True, timeout=15, creationflags=CREATE_NO_WINDOW,
            )
            if r.returncode != 0:
                subprocess.run(
                    [str(ADB_EXE), "-s", serial, "shell", f"su -c '{launch_cmd}'"],
                    capture_output=True, text=True, timeout=15, creationflags=CREATE_NO_WINDOW,
                )
            subprocess.run(
                [str(ADB_EXE), "-s", serial, "forward", f"tcp:{port}", f"tcp:{port}"],
                capture_output=True, timeout=5, creationflags=CREATE_NO_WINDOW,
            )
            for _ in range(8):
                time.sleep(0.5)
                ok, info = probe_attest_ok(port=port, timeout=1.5)
                if ok:
                    self._log(f"Probe attested read-only · port {port} ({info})", "ok")
                    return True
            self._log(f"Attempt {attempt}/3 not ready, retrying...", "warn")

        diag = subprocess.run(
            [str(ADB_EXE), "-s", serial, "shell",
             f"echo pid=$(pidof com.supercell.clashroyale); tail -n 5 /data/local/tmp/cr_reader_{port}.log 2>/dev/null"],
            capture_output=True, text=True, timeout=5, creationflags=CREATE_NO_WINDOW,
        )
        detail = (diag.stdout or diag.stderr or "").strip()
        self._log(f"Failed to attest cr_reader after 3 attempts. {detail}", "err")
        return False

    def _prepare_probe_clicked(self) -> None:
        if self._busy_probe:
            return
        self._busy_probe = True
        self._btn_probe.config(state=tk.DISABLED)

        def _worker() -> None:
            try:
                self._ensure_probe_ready()
            finally:
                self._busy_probe = False
                self.after(0, lambda: self._btn_probe.config(state=tk.NORMAL))

        threading.Thread(target=_worker, daemon=True).start()

    # ---------------- Start / Stop AI ----------------
    def _toggle_ai_clicked(self) -> None:
        if self._ai_proc is not None and self._ai_proc.poll() is None:
            self._stop_ai_clicked()
        else:
            self._start_ai_clicked()

    def _start_ai_clicked(self) -> None:
        if self._ai_proc is not None and self._ai_proc.poll() is None:
            self._log("AI is already running.", "warn")
            return
        info = self._selected_model_info
        if info is None or not info["path"].is_file():
            messagebox.showwarning("Missing model", "Select or import a valid .pt model first.")
            return

        ckpt: Path = info["path"]
        serial = self._adb_serial_var.get().strip() or DEFAULT_ADB_SERIAL
        self._session_start_ts = time.monotonic()
        self._log("Start requested.", "system")
        self._set_running_ui(True)

        def _worker() -> None:
            if not self._ensure_probe_ready():
                self.after(0, lambda: self._set_running_ui(False))
                return

            cmd = [
                str(PYTHON_EXE), "-u", str(BRIDGE_SCRIPT),
                "--serial", serial,
                "--checkpoint", str(ckpt),
                "--device", self._device_var.get(),
                "--loop-matches", str(max(1, int(self._matches_var.get()))),
            ]
            mode_choice = self._mode_var.get()
            if mode_choice == "Hybrid":
                cmd.append("--hybrid")
            elif mode_choice == "Stochastic":
                cmd.append("--stochastic")
            if not self._rich_var.get():
                cmd.append("--no-rich")
            if self._safe_sem_var.get():
                cmd.append("--allow-unknown-semantics")

            env = os.environ.copy()
            env["PYTHONPATH"] = FIRSTLIGHT_ROOT
            env["PYTHONIOENCODING"] = "utf-8"

            self._log(f"Starting bridge {info['bridge']} · Model {ckpt.name} loaded ({info['mb']:.1f} MB)", "ok")
            try:
                proc = subprocess.Popen(
                    cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                    text=True, encoding="utf-8", errors="replace",
                    env=env, cwd=str(AGENT_DIR), creationflags=CREATE_NO_WINDOW,
                )
                self._ai_proc = proc
                assert proc.stdout is not None
                for raw_line in proc.stdout:
                    line = raw_line.rstrip()
                    if not line:
                        continue
                    self._handle_bridge_line(line)
                rc = proc.wait()
                self._log(f"AI exited (code {rc}).", "system" if rc == 0 else "warn")
            except Exception as err:
                self._log(f"Failed to launch AI: {err}", "err")
            finally:
                self._ai_proc = None
                self.after(0, lambda: self._set_running_ui(False))

        threading.Thread(target=_worker, daemon=True).start()

    def _handle_bridge_line(self, line: str) -> None:
        if line.startswith("DECK_ACTIVE = "):
            try:
                self._active_deck_cids = [int(x) for x in json.loads(line.split("=", 1)[1].strip())]
                self.after(0, self._update_deck_banner)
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
                    self._best_streak = max(self._best_streak, self._streak)
                    tag, status = "win", "✅ WIN"
                elif won is False:
                    self._losses += 1
                    self._streak = self._streak - 1 if self._streak <= 0 else -1
                    tag, status = "warn", "❌ LOSS"
                else:
                    tag, status = "info", "🏁 FINISHED"

                c_plays = int(res.get("confirmed_plays") or res.get("plays") or 0)
                self._confirmed_plays += c_plays
                summary = (
                    f"{status} | plays {res.get('confirmed_plays')}/{res.get('plays')} | "
                    f"avg elixir {res.get('avg_elixir')} | rich {res.get('rich_frames')}/{res.get('total_frames')}"
                )
                self._session_history.append({"status": status, "summary": summary})
                self._log(f"Match finished → {summary}", tag)

                if self._sound_end_var.get() and _HAS_WINSOUND:
                    try:
                        winsound.MessageBeep(winsound.MB_OK)
                    except Exception:
                        pass

                def _upd() -> None:
                    self._model_stats = self._compute_model_stats()
                    self._update_hero_sub()
                    total = self._wins + self._losses
                    wr_ratio = (self._wins / total) if total > 0 else None
                    wr_txt = f"{(wr_ratio * 100):.0f}%" if wr_ratio is not None else "—"
                    self._kpi_plays_v.config(text=str(self._confirmed_plays))
                    self._kpi_games_v.config(text=str(total))
                    self._kpi_games_s.config(text=f"{self._wins}W · {self._losses}L")
                    self._kpi_wr_v.config(text=wr_txt)
                    self._kpi_wr_s.config(text=f"{total} game(s)" if total else "No games yet")
                    self._redraw_session_wr_bar(wr_ratio)
                    st_txt = f"{self._streak}W" if self._streak > 0 else (f"{abs(self._streak)}L" if self._streak < 0 else "None")
                    self._kpi_streak_v.config(
                        text=st_txt,
                        fg=ACCENT_CYAN if self._streak > 0 else (ACCENT_WARN if self._streak < 0 else FG_TEXT),
                    )
                    self._kpi_streak_s.config(text=f"Best: {self._best_streak}W")
                    self._mini_sub.config(text=f"{total} games · {self._wins}W {self._losses}L")
                    self._current_match_num = total + 1
                    if self._ai_proc is not None and self._ai_proc.poll() is None:
                        self._hero_canvas.itemconfig(self._hero_title_id, text=f"Playing · Match {self._current_match_num}")
                        self._mini_title.config(text=f"Running — Match {self._current_match_num}")

                    if self._stop_3loss_var.get() and self._streak <= -3:
                        self._log("Safety brake: 3-loss streak reached — stopping AI.", "warn")
                        self._stop_ai_clicked()

                self.after(0, _upd)
                return
            except Exception:
                pass
        if "IA = camp" in line or "sonde attestee" in line:
            self._log(line, "ok")
        elif "Played" in line or "PLAY_CARD" in line:
            self._log(line, "play")
        elif "ARRET" in line or "Traceback" in line or "Error" in line:
            self._log(line, "err")
        else:
            self._log(line, "raw")

    def _stop_ai_clicked(self) -> None:
        proc = self._ai_proc
        if proc is None or proc.poll() is not None:
            self._set_running_ui(False)
            return
        self._log("Stopped by user. Bridge detached.", "system")
        try:
            proc.terminate()
        except Exception:
            pass

    def _restore_window_geometry(self) -> None:
        geom = None
        wstate = "normal"
        try:
            if PREFS_PATH.is_file():
                prefs = json.loads(PREFS_PATH.read_text("utf-8"))
                geom = prefs.get("geometry")
                wstate = prefs.get("state", "normal")
        except Exception:
            pass
        if isinstance(geom, str) and "x" in geom:
            try:
                self.geometry(geom)
            except Exception:
                geom = None
        if not geom:
            sw = self.winfo_screenwidth()
            sh = self.winfo_screenheight()
            w = min(1440, max(960, sw - 40))
            h = min(900, max(660, sh - 70))
            x = max(0, (sw - w) // 2)
            y = max(0, (sh - h) // 2)
            self.geometry(f"{w}x{h}+{x}+{y}")
        if wstate == "zoomed":
            self.after(60, lambda: self.state("zoomed"))

    def _on_root_configure(self, event) -> None:
        if event.widget is not self:
            return
        if self._save_geom_after_id is not None:
            try:
                self.after_cancel(self._save_geom_after_id)
            except Exception:
                pass
        self._save_geom_after_id = self.after(500, self._save_window_geometry)

    def _save_window_geometry(self) -> None:
        self._save_geom_after_id = None
        try:
            wstate = self.state()
            prev = {}
            if PREFS_PATH.is_file():
                try:
                    prev = json.loads(PREFS_PATH.read_text("utf-8"))
                except Exception:
                    prev = {}
            if wstate == "normal":
                prev["geometry"] = self.geometry()
            prev["state"] = "zoomed" if wstate == "zoomed" else "normal"
            PREFS_PATH.write_text(json.dumps(prev, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _on_close(self) -> None:
        self._save_window_geometry()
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
        self.destroy()


if __name__ == "__main__":
    app = LightLauncherApp()
    app.mainloop()
