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
import random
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
    from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageTk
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
BRIDGE_GOLEMSMASH = "GolemSmash (ONNX)"
BRIDGE_SFNET = "SF-Net (local)"

GAME_CR = "Clash Royale"
GAME_NULLS = "Null's Royale"
NULLS_PACKAGE = "nullsroyale.rel.free"
NULLS_PROBE_PATH = SONDE_DIR / "probe" / "out" / "libcrprobe.so"
# Lecteur externe Null's (lecture seule de /proc/<pid>/mem, sans Frida ni injection) : prefere a libcrprobe.
NULLS_READER_PATH = SONDE_DIR / "probe" / "out" / "nulls_reader"
NULLS_READER_DEVICE_PORT = 26791
NULLS_FRIDA_SERVER = SONDE_DIR / "outils" / "frida" / "frida-server"
NULLS_FRIDA_PY = SONDE_DIR / "outils" / "frida_env" / "Scripts" / "python.exe"


def _frida_python() -> Path | None:
    """Python avec frida-tools : l'ancien outils/frida_env s'il existe, sinon le .venv (install.bat)."""
    for cand in (NULLS_FRIDA_PY, PYTHON_EXE):
        try:
            cand = Path(cand)
            if not cand.is_file():
                continue
            r = subprocess.run([str(cand), "-c", "import frida, frida_tools"], capture_output=True,
                               timeout=20, creationflags=CREATE_NO_WINDOW)
            if r.returncode == 0:
                return cand
        except Exception:
            continue
    return None
NULLS_MODEL_DIR = MODELE_DIR
NULLS_INJECT_JS = AGENT_DIR / "nulls_inject.js"

DECK_AUTO = "Auto (match model)"
DECK_GRAVEYARD = "Graveyard"
DECK_ANY = "Any / Custom"
GRAVEYARD_CID = 28000010

# ---- Design tokens: "Slate neon" palette ----
BG_BASE = "#0e1116"         # Window bg
BG_TITLEBAR = "#0a0c10"     # Title bar
BG_RAIL = "#07090c"         # Worlds rail
BG_SIDEBAR = "#0a0c10"      # Sidebar
BG_TOPBAR = "#0e1116"       # Main header
BG_SURFACE = "#171b23"      # Surface / cards
BG_SURFACE_ALT = "#1e2430"  # Active nav / active table row
BG_INPUT = "#0f1319"
BG_INPUT_HOVER = "#232a36"
BG_LOG = "#090b0f"          # Log bg

BG_TINT_CYAN = "#11241d"    # "Ready" tint (green)
BG_TINT_MAGENTA = "#2b1222" # "Live" tint
BG_TINT_RED = "#2b1222"

BORDER = "#252c39"
BORDER_SUBTLE = "#1c222d"
BORDER_BRIGHT = "#323b4c"

FG_TEXT = "#e8edf5"         # Primary text
FG_SEC = "#c2cad8"          # Secondary text
FG_MUTED = "#9aa4b6"        # Muted text
FG_SUB = "#7d879a"          # Subtle text
FG_FAINT = "#566074"        # Faint / timestamp
FG_SEP = "#3e4757"          # Breadcrumb "/"

ACCENT_OK = "#3ee08f"
FONT_HEAVY = "Segoe UI Black"
ASSETS_DIR = AGENT_DIR / "assets"

# One theme per world: accent colour, 3D button colours, artwork.
WORLDS: dict[str, dict] = {
    "Clash Royale": {
        "key": "cr", "short": "Clash", "accent": "#ffb020", "tint": "#2a2212",
        "btn1": "#ffd24a", "btn2": "#ff9a1a", "btnb": "#b85d00", "btn_ink": "#2a1500",
        "logo": "world_cr.png", "bg": "bg_cr.jpg", "probe": "Probe CR",
        "sub": "Local friendly battle · ADB taps only",
    },
    "Null's Royale": {
        "key": "nr", "short": "Null's", "accent": "#c45bff", "tint": "#24163a",
        "btn1": "#d977ff", "btn2": "#8a2cff", "btnb": "#4d128f", "btn_ink": "#ffffff",
        "logo": "world_nulls.png", "bg": "bg_nulls.jpg", "probe": "Probe Nulls",
        "sub": "Private test server · Null's probe",
    },
}
CURRENT_ACCENT = WORLDS["Clash Royale"]["accent"]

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
    if Path(path).suffix.lower() == ".onnx":
        return BRIDGE_GOLEMSMASH
    try:
        with zipfile.ZipFile(path, "r") as zf:
            for name in zf.namelist():
                if name.endswith("data.pkl"):
                    blob = zf.read(name)
                    if b"sf-net-v1" in blob:
                        return BRIDGE_SFNET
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
    if bridge == BRIDGE_GOLEMSMASH:
        return "GolemSmash", "GolemSmashSession", ACCENT_AMBER
    if bridge == BRIDGE_SFNET:
        return "SF-Net", "SfNetSession", ACCENT_WARN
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
    if bridge == BRIDGE_GOLEMSMASH:
        return "Golem (any deck)", set()
    if bridge == BRIDGE_SFNET:
        return "Any deck", set()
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


def _probe_cmd_json(port: int, cmd: str, timeout: float = 1.5) -> dict | None:
    try:
        with socket.create_connection((PROBE_HOST, port), timeout=timeout) as sock:
            sock.settimeout(timeout)
            sock.sendall((cmd + "\n").encode("utf-8"))
            data = b""
            while b"\n" not in data:
                chunk = sock.recv(4096)
                if not chunk:
                    break
                data += chunk
        if not data:
            return None
        return json.loads(data.decode("utf-8", errors="replace").splitlines()[0])
    except Exception:
        return None


def probe_attest_ok(
    port: int = DEFAULT_PROBE_PORT, timeout: float = 1.5, target_game: str = GAME_CR,
) -> tuple[bool, str]:
    """Query probe attestation on localhost:<port> for Clash Royale or Null's Royale."""
    payload = _probe_cmd_json(port, "attest", timeout=timeout)
    if not payload:
        return False, "offline"
    att = payload.get("attestation") if isinstance(payload.get("attestation"), dict) else payload
    if not (payload.get("ok") and att.get("libg_build_id")):
        return False, "unattested"
    if target_game == GAME_NULLS:
        ls = _probe_cmd_json(port, "live-status", timeout=timeout)
        if ls and ls.get("ok") and ls.get("mode") == "live-observer" and ls.get("readOnly") is True:
            return True, att["libg_build_id"][:12]
        return False, "wrong-target"
    if att.get("package_name") == NULLS_PACKAGE:
        return False, "wrong-target"
    if att.get("mode") == "out-of-process" and att.get("hook_install_ok", True):
        return True, att["libg_build_id"][:12]
    return False, "wrong-target"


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


def _rounded_mask(size: tuple[int, int], radius: int) -> "Image.Image":
    mask = Image.new("L", size, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, size[0] - 1, size[1] - 1), radius=radius, fill=255)
    return mask


def _load_world_logo(world: str, size: int, active: bool, ring: str | None, bg: str) -> tk.PhotoImage | None:
    """Square world logo with rounded corners; greyed out when inactive, accent ring when active."""
    if not _HAS_PIL:
        return None
    path = ASSETS_DIR / WORLDS[world]["logo"]
    if not path.is_file():
        return None
    try:
        im = Image.open(path).convert("RGB")
        w, h = im.size
        side = min(w, h)
        im = im.crop(((w - side) // 2, (h - side) // 2, (w + side) // 2, (h + side) // 2))
        border = 3 if ring else 0
        inner = size - border * 2
        im = im.resize((inner, inner), Image.Resampling.LANCZOS)
        if not active:
            grey = im.convert("L").convert("RGB")
            im = Image.blend(Image.new("RGB", im.size, _hex_to_rgb(bg)), grey, 0.45)
        out = Image.new("RGBA", (size, size), _hex_to_rgb(bg) + (255,))
        if ring:
            ring_img = Image.new("RGBA", (size, size), _hex_to_rgb(ring) + (255,))
            out.paste(ring_img, (0, 0), _rounded_mask((size, size), size // 4))
        out.paste(im, (border, border), _rounded_mask((inner, inner), max(4, inner // 4 - 2)))
        return ImageTk.PhotoImage(out)
    except Exception:
        return None


def _make_3d_button(width: int, height: int, top: str, bottom: str, base: str, bg_parent: str, radius: int = 12) -> tk.PhotoImage | None:
    """Raised game-style button: vertical gradient, darker base edge, top highlight."""
    if not _HAS_PIL:
        return None
    try:
        depth = max(3, height // 12)
        face_h = height - depth
        r1, g1, b1 = _hex_to_rgb(top)
        r2, g2, b2 = _hex_to_rgb(bottom)
        out = Image.new("RGBA", (width, height), _hex_to_rgb(bg_parent) + (255,))
        base_img = Image.new("RGBA", (width, face_h), _hex_to_rgb(base) + (255,))
        out.paste(base_img, (0, depth), _rounded_mask((width, face_h), radius))
        face = Image.new("RGBA", (width, face_h))
        d = ImageDraw.Draw(face)
        for y in range(face_h):
            t = y / max(1, face_h - 1)
            d.line([(0, y), (width, y)], fill=(int(r1 + (r2 - r1) * t), int(g1 + (g2 - g1) * t), int(b1 + (b2 - b1) * t), 255))
        d.line([(radius, 2), (width - radius, 2)], fill=(255, 255, 255, 120), width=2)
        out.paste(face, (0, 0), _rounded_mask((width, face_h), radius))
        return ImageTk.PhotoImage(out)
    except Exception:
        return None


def _render_hero_bg(world: str, width: int, height: int) -> tk.PhotoImage | None:
    """World artwork cover-cropped to the banner, darkened on the left and bottom so text stays readable."""
    if not _HAS_PIL or width < 50 or height < 50:
        return None
    path = ASSETS_DIR / WORLDS[world]["bg"]
    base = _hex_to_rgb(BG_BASE)
    try:
        if path.is_file():
            im = Image.open(path).convert("RGB")
            iw, ih = im.size
            scale = max(width / iw, height / ih)
            nw, nh = int(iw * scale) + 1, int(ih * scale) + 1
            im = im.resize((nw, nh), Image.Resampling.LANCZOS)
            top = int((nh - height) * 0.28)
            left = (nw - width) // 2
            im = im.crop((left, top, left + width, top + height))
        else:
            im = Image.new("RGB", (width, height), _hex_to_rgb(WORLDS[world]["tint"]))
        shade = Image.new("L", (width, height), 0)
        sd = ImageDraw.Draw(shade)
        for x in range(width):
            t = x / max(1, width - 1)
            if t < 0.30:
                a = 0.96 - (0.14 * t / 0.30)
            elif t < 0.58:
                a = 0.82 - 0.57 * (t - 0.30) / 0.28
            elif t < 0.72:
                a = 0.25 - 0.25 * (t - 0.58) / 0.14
            else:
                a = 0.0
            sd.line([(x, 0), (x, height)], fill=int(255 * a))
        bottom = Image.new("L", (width, height), 0)
        bd = ImageDraw.Draw(bottom)
        start = int(height * 0.65)
        for y in range(start, height):
            bd.line([(0, y), (width, y)], fill=int(255 * 0.7 * (y - start) / max(1, height - start)))
        alpha = ImageChops.lighter(shade, bottom)
        dark = Image.new("RGB", (width, height), base)
        im = Image.composite(dark, im, alpha)
        return ImageTk.PhotoImage(im)
    except Exception:
        return None


class _ToggleSwitch(tk.Canvas):
    """38x22 pill toggle switch; the active track uses the current world accent."""
    instances: list["_ToggleSwitch"] = []

    def __init__(self, parent: tk.Widget, variable: tk.BooleanVar, command=None, bg: str = BG_SURFACE, locked: bool = False):
        super().__init__(parent, width=38, height=22, bg=bg, highlightthickness=0, bd=0, cursor="arrow" if locked else "hand2")
        self._var = variable
        self._cmd = command
        self._locked = locked
        if not locked:
            self.bind("<Button-1>", self._toggle)
        self._var.trace_add("write", lambda *_: self._redraw())
        _ToggleSwitch.instances.append(self)
        self._redraw()

    def _toggle(self, _e=None) -> None:
        self._var.set(not self._var.get())
        if self._cmd:
            self._cmd()

    def _redraw(self) -> None:
        self.delete("all")
        on = bool(self._var.get())
        track_col = CURRENT_ACCENT if on else "#2a313f"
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
        self._game_target_var = tk.StringVar(value=GAME_CR)
        self._nulls_probe_var = tk.StringVar(value=str(NULLS_PROBE_PATH))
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

        self._auto_play_var = tk.BooleanVar(value=True)
        self._stop_3loss_var = tk.BooleanVar(value=False)
        self._topmost_var = tk.BooleanVar(value=False)
        self._sound_end_var = tk.BooleanVar(value=True)

        self._seg_device_btns: dict[str, tk.Button] = {}
        self._seg_mode_btns: dict[str, tk.Button] = {}
        self._seg_game_btns: dict[str, tk.Button] = {}
        self._hist_filter_btns: dict[str, tk.Button] = {}

        self._neural_state: dict[str, Any] = {
            "active": False,
            "act_prob": 0.0,
            "chosen_slot": None,
            "chosen_flash": 0.0,
            "elixir": 0.0,
            "slots": [
                {"slot": i, "card": f"Slot {i + 1}", "prob": 0.0, "playable": False}
                for i in range(4)
            ],
            "smooth_act": 0.0,
            "smooth_slots": [0.0, 0.0, 0.0, 0.0],
        }
        self._neural_pulses: list[dict[str, Any]] = []
        self._neural_phase: float = 0.0

        self._world_models: dict[str, str] = {}
        try:
            _prefs = json.loads(PREFS_PATH.read_text("utf-8")) if PREFS_PATH.is_file() else {}
            if _prefs.get("world") in WORLDS:
                self._game_target_var.set(_prefs["world"])
            if isinstance(_prefs.get("world_models"), dict):
                self._world_models.update(_prefs["world_models"])
        except Exception:
            pass

        self._configure_styles()
        self._build_layout()
        self._refresh_models(select_name=self._world_models.get(self._game_target_var.get()))
        self._show_page("play")
        self._apply_world_theme()

        self.bind("<F5>", lambda _e: self._toggle_ai_clicked())
        self.bind("<Control-Key-1>", lambda _e: self._select_world(GAME_CR))
        self.bind("<Control-Key-2>", lambda _e: self._select_world(GAME_NULLS))
        self.bind("<Configure>", self._on_root_configure)
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(120, self._drain_log_queue)
        self.after(300, self._poll_status_async)
        self.after(1000, self._tick_elapsed)
        self.after(700, self._pulse_live)
        self.after(55, self._tick_neural_viz)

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
        # ---- Worlds rail (switch Clash Royale / Null's Royale) ----
        rail = tk.Frame(self, bg=BG_RAIL, width=70)
        rail.pack(side=tk.LEFT, fill=tk.Y)
        rail.pack_propagate(False)
        tk.Frame(self, bg=BORDER_SUBTLE, width=1).pack(side=tk.LEFT, fill=tk.Y)
        tk.Label(rail, text="WORLDS", font=("Segoe UI", 7, "bold"), bg=BG_RAIL, fg=FG_SUB).pack(pady=(14, 8))
        self._world_btns: dict[str, tk.Label] = {}
        self._world_lbls: dict[str, tk.Label] = {}
        self._world_imgs: dict[str, tk.PhotoImage | None] = {}
        for i, world in enumerate(WORLDS):
            b = tk.Label(rail, bg=BG_RAIL, bd=0, cursor="hand2", text=WORLDS[world]["short"][0],
                         font=(FONT_HEAVY, 16), fg=FG_SUB, width=3, height=1)
            b.pack(pady=(4, 2))
            b.bind("<Button-1>", lambda _e, w=world: self._select_world(w))
            self._world_btns[world] = b
            lbl = tk.Label(rail, text=f"{WORLDS[world]['short']}\nCtrl+{i + 1}", font=("Segoe UI", 7),
                           bg=BG_RAIL, fg=FG_SUB, justify="center")
            lbl.pack(pady=(0, 10))
            lbl.bind("<Button-1>", lambda _e, w=world: self._select_world(w))
            self._world_lbls[world] = lbl
        self._rail_lock = tk.Label(rail, text="", font=("Segoe UI", 7), bg=BG_RAIL, fg=FG_SUB, justify="center")
        self._rail_lock.pack(side=tk.BOTTOM, pady=12)

        # ---- Left Sidebar (212px fixed) ----
        sidebar = tk.Frame(self, bg=BG_SIDEBAR, width=212)
        sidebar.pack(side=tk.LEFT, fill=tk.Y)
        sidebar.pack_propagate(False)
        tk.Frame(self, bg=BORDER_SUBTLE, width=1).pack(side=tk.LEFT, fill=tk.Y)

        # 1. Brand Header
        brand = tk.Frame(sidebar, bg=BG_SIDEBAR, padx=14, pady=16)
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
        tk.Label(tline, text="Light ", font=(FONT_HEAVY, 14),
                 bg=BG_SIDEBAR, fg=FG_TEXT).pack(side=tk.LEFT)
        tk.Label(tline, text="AI", font=(FONT_HEAVY, 14),
                 bg=BG_SIDEBAR, fg="#4f8cff").pack(side=tk.LEFT)
        self._lbl_brand_world = tk.Label(btxt, text="World · Clash Royale", font=("Segoe UI", 8),
                                         bg=BG_SIDEBAR, fg=FG_SUB)
        self._lbl_brand_world.pack(anchor="w", pady=(1, 0))

        # 2. Navigation
        nav_wrap = tk.Frame(sidebar, bg=BG_SIDEBAR, padx=10, pady=2)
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
                font=("Segoe UI", 10), padx=10, pady=6, anchor="w",
            )
            btn.pack(side=tk.LEFT, fill=tk.X, expand=True)
            self._nav_buttons[key] = btn

        # 3. System Status
        tk.Frame(sidebar, bg=BORDER_SUBTLE, height=1).pack(fill=tk.X, padx=16, pady=(12, 10))
        st_wrap = tk.Frame(sidebar, bg=BG_SIDEBAR, padx=16)
        st_wrap.pack(fill=tk.X)
        tk.Label(st_wrap, text="SYSTEM STATUS", font=("Segoe UI", 8, "bold"),
                 bg=BG_SIDEBAR, fg=FG_SUB).pack(anchor="w", pady=(0, 6))
        self._status_titles: dict[str, tk.Label] = {}

        def _status_row(icon: str, title: str) -> tuple[tk.Label, tk.Label]:
            r = tk.Frame(st_wrap, bg=BG_SIDEBAR)
            r.pack(fill=tk.X, pady=2)
            tk.Label(r, text=icon, font=("Segoe UI", 9), bg=BG_SIDEBAR, fg=FG_SUB, width=2).pack(side=tk.LEFT)
            t_lbl = tk.Label(r, text=title, font=("Segoe UI", 9), bg=BG_SIDEBAR, fg=FG_SEC)
            t_lbl.pack(side=tk.LEFT)
            self._status_titles[title] = t_lbl
            val = tk.Label(r, text="...", font=("Segoe UI", 9, "bold"), bg=BG_SIDEBAR, fg=FG_SUB)
            val.pack(side=tk.RIGHT)
            dot = tk.Label(r, text="●", font=("Segoe UI", 7), bg=BG_SIDEBAR, fg=FG_SUB)
            dot.pack(side=tk.RIGHT, padx=(0, 5))
            return dot, val

        self._dot_ai, self._val_ai = _status_row("⚡", "AI model")
        self._dot_mumu, self._val_mumu = _status_row("🖥", "MuMu")
        self._dot_probe, self._val_probe = _status_row("🔍", "Probe")

        # 4. Session Footer Card
        mini = tk.Frame(sidebar, bg=BG_SURFACE, padx=10, pady=8,
                        highlightbackground=BORDER, highlightthickness=1)
        mini.pack(side=tk.BOTTOM, fill=tk.X, padx=10, pady=10)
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
        topbar = tk.Frame(right, bg=BG_TOPBAR, height=46, padx=20)
        topbar.pack(fill=tk.X)
        topbar.pack_propagate(False)
        tk.Frame(right, bg=BORDER_SUBTLE, height=1).pack(fill=tk.X)

        bc_box = tk.Frame(topbar, bg=BG_TOPBAR)
        bc_box.pack(side=tk.LEFT, pady=10)
        tk.Label(bc_box, text="Light AI", font=("Segoe UI", 10), bg=BG_TOPBAR, fg=FG_SUB).pack(side=tk.LEFT)
        tk.Label(bc_box, text="  /  ", font=("Segoe UI", 10), bg=BG_TOPBAR, fg=FG_SEP).pack(side=tk.LEFT)
        self._lbl_crumb_world = tk.Label(bc_box, text="Clash Royale", font=("Segoe UI", 10, "bold"),
                                         bg=BG_TOPBAR, fg=CURRENT_ACCENT)
        self._lbl_crumb_world.pack(side=tk.LEFT)
        tk.Label(bc_box, text="  /  ", font=("Segoe UI", 10), bg=BG_TOPBAR, fg=FG_SEP).pack(side=tk.LEFT)
        self._lbl_breadcrumb = tk.Label(bc_box, text="Play", font=("Segoe UI", 10, "bold"),
                                        bg=BG_TOPBAR, fg=FG_TEXT)
        self._lbl_breadcrumb.pack(side=tk.LEFT)

        top_right = tk.Frame(topbar, bg=BG_TOPBAR)
        top_right.pack(side=tk.RIGHT, pady=8)

        self._top_cfg_pill = tk.Label(
            top_right, text="⚙  auto · Hybrid", font=("Segoe UI", 9),
            bg=BG_SURFACE, fg=FG_SEC, padx=12, pady=5, cursor="hand2",
            highlightbackground=BORDER, highlightthickness=1,
        )
        self._top_cfg_pill.pack(side=tk.LEFT, padx=(0, 10))
        self._top_cfg_pill.bind("<Button-1>", lambda _e: self._show_page("settings"))

        self._top_pill = tk.Label(
            top_right, text="●  Ready", font=("Segoe UI", 9, "bold"),
            bg=BG_TINT_CYAN, fg=ACCENT_OK, padx=12, pady=5,
            highlightbackground="#1f4a35", highlightthickness=1,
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
        """Compact Play page: fits one window height; only the session log scrolls."""
        page = tk.Frame(parent, bg=BG_BASE, padx=18, pady=12)
        self._play_page = page

        # ---- Row 1: world banner (artwork + title + PLAY card) ----
        hero_wrap = tk.Frame(page, bg=BG_BASE, highlightbackground=BORDER, highlightthickness=1)
        hero_wrap.pack(fill=tk.X, pady=(0, 10))
        self._hero_canvas = tk.Canvas(hero_wrap, bg=BG_BASE, highlightthickness=0, bd=0, height=210)
        self._hero_canvas.pack(fill=tk.BOTH, expand=True)
        self._hero_bg_img: tk.PhotoImage | None = None
        self._hero_bg_key: tuple | None = None
        self._hero_bg_after: str | None = None
        self._hero_bg_id = self._hero_canvas.create_image(0, 0, anchor="nw")

        self._lbl_hero_pill = tk.Label(
            self._hero_canvas, text="●  IDLE · CLASH ROYALE", font=("Segoe UI", 8, "bold"),
            bg=BG_SURFACE_ALT, fg=CURRENT_ACCENT, padx=10, pady=3,
        )
        self._hero_canvas.create_window(22, 16, window=self._lbl_hero_pill, anchor="nw")
        self._hero_title_id = self._hero_canvas.create_text(
            22, 44, text="Ready to play", font=(FONT_HEAVY, 30), fill=FG_TEXT, anchor="nw",
        )
        self._hero_world_id = self._hero_canvas.create_text(
            24, 98, text=WORLDS[GAME_CR]["sub"], font=("Segoe UI", 9, "bold"), fill=FG_SEC, anchor="nw",
        )
        self._hero_sub_id = self._hero_canvas.create_text(
            24, 118, text="Bridge Light V4 (PolicySessionV4)   Model —\nHistory 0W 0L  0% WR",
            font=("Segoe UI", 9), fill=FG_MUTED, anchor="nw", justify="left",
        )
        self._hero_tags_id = self._hero_canvas.create_text(
            24, 160, text="ADB 127.0.0.1:16384   ·   Probe port 26789   ·   Read-only ✓",
            font=("Segoe UI", 8), fill=FG_SUB, anchor="nw",
        )
        self._hero_elapsed_lbl_id = self._hero_canvas.create_text(
            600, 14, text="ELAPSED", font=("Segoe UI", 7, "bold"), fill=FG_SUB, anchor="ne",
        )
        self._hero_elapsed_id = self._hero_canvas.create_text(
            600, 28, text="0m 00s", font=("Consolas", 13, "bold"), fill=FG_TEXT, anchor="ne",
        )

        # PLAY card (bottom-right of the banner)
        self._play_card = tk.Frame(self._hero_canvas, bg=BG_TITLEBAR, padx=12, pady=10,
                                   highlightbackground=CURRENT_ACCENT, highlightthickness=1)
        card_top = tk.Frame(self._play_card, bg=BG_TITLEBAR)
        card_top.pack(fill=tk.X, pady=(0, 8))
        self._card_logo = tk.Label(card_top, bg=BG_TITLEBAR, bd=0)
        self._card_logo.pack(side=tk.LEFT, padx=(0, 10))
        card_txt = tk.Frame(card_top, bg=BG_TITLEBAR)
        card_txt.pack(side=tk.LEFT, fill=tk.X)
        self._card_name = tk.Label(card_txt, text="Clash Royale", font=(FONT_HEAVY, 14),
                                   bg=BG_TITLEBAR, fg=CURRENT_ACCENT, anchor="w")
        self._card_name.pack(anchor="w")
        self._card_status = tk.Label(card_txt, text="●  Probe attested · MuMu connected", font=("Segoe UI", 8),
                                     bg=BG_TITLEBAR, fg=FG_SEC, anchor="w")
        self._card_status.pack(anchor="w")
        self._img_play: tk.PhotoImage | None = None
        self._img_stop = _make_3d_button(250, 52, "#ff6b81", "#d6284a", "#7a1024", BG_TITLEBAR)
        self._btn_main_start = tk.Button(
            self._play_card, text="PLAY   F5", command=self._toggle_ai_clicked,
            font=(FONT_HEAVY, 17), fg="#2a1500", bg=BG_TITLEBAR, activebackground=BG_TITLEBAR,
            relief=tk.FLAT, bd=0, cursor="hand2", compound=tk.CENTER, padx=0, pady=0,
        )
        self._btn_main_start.pack(fill=tk.X)
        self._play_card_id = self._hero_canvas.create_window(600, 200, window=self._play_card, anchor="se")

        def _on_hero_resize(ev) -> None:
            w, h = ev.width, ev.height
            self._hero_canvas.coords(self._play_card_id, w - 14, h - 12)
            self._hero_canvas.coords(self._hero_elapsed_lbl_id, w - 18, 12)
            self._hero_canvas.coords(self._hero_elapsed_id, w - 18, 26)
            self._schedule_hero_bg()

        self._hero_canvas.bind("<Configure>", _on_hero_resize)

        def _on_page_resize(ev) -> None:
            target = max(196, min(320, int(ev.height * 0.30)))
            if abs(int(self._hero_canvas.cget("height")) - target) > 2:
                self._hero_canvas.config(height=target)

        page.bind("<Configure>", _on_page_resize)

        # ---- Row 2: left column (KPIs, neural, log) + right column (configuration) ----
        body = tk.Frame(page, bg=BG_BASE)
        body.pack(fill=tk.BOTH, expand=True)
        body.grid_columnconfigure(0, weight=16)
        body.grid_columnconfigure(1, weight=9, minsize=300)
        body.grid_rowconfigure(0, weight=1)
        left = tk.Frame(body, bg=BG_BASE)
        left.grid(row=0, column=0, sticky="nsew", padx=(0, 10))

        kpi_row = tk.Frame(left, bg=BG_BASE)
        kpi_row.pack(fill=tk.X, pady=(0, 10))

        def _kpi_card(title: str, default_val: str, default_sub: str, with_bar: bool = False):
            card = tk.Frame(kpi_row, bg=BG_SURFACE, padx=12, pady=8,
                            highlightbackground=BORDER, highlightthickness=1)
            card.pack(side=tk.LEFT, fill=tk.BOTH, expand=True, padx=(0, 8))
            tk.Label(card, text=title, font=("Segoe UI", 8), bg=BG_SURFACE, fg=FG_MUTED).pack(anchor="w")
            v = tk.Label(card, text=default_val, font=(FONT_HEAVY, 16), bg=BG_SURFACE, fg=FG_TEXT)
            v.pack(anchor="w")
            bar_holder = None
            if with_bar:
                bar_holder = tk.Frame(card, bg=BG_SURFACE)
                bar_holder.pack(fill=tk.X, pady=(2, 2))
            s = tk.Label(card, text=default_sub, font=("Segoe UI", 8), bg=BG_SURFACE, fg=FG_SUB)
            if not with_bar:
                s.pack(anchor="w")
            return v, s, card, bar_holder

        self._kpi_plays_v, self._kpi_plays_s, _, _ = _kpi_card("Confirmed plays", "0", "Current session")
        self._kpi_games_v, self._kpi_games_s, _, _ = _kpi_card("Games played", "0", "0W · 0L")
        self._kpi_wr_v, self._kpi_wr_s, _, self._wr_bar_holder = _kpi_card("Win rate", "—", "No games yet", with_bar=True)
        self._kpi_streak_v, self._kpi_streak_s, last_card, _ = _kpi_card("Current streak", "None", "Best: 0")
        last_card.pack_configure(padx=(0, 0))
        self._redraw_session_wr_bar(None)

        # Live neural decision & 4-card probabilities
        brain_card = tk.Frame(left, bg=BG_SURFACE, highlightbackground=BORDER, highlightthickness=1)
        brain_card.pack(fill=tk.X, pady=(0, 10))
        brain_hdr = tk.Frame(brain_card, bg=BG_SURFACE, padx=12, pady=5)
        brain_hdr.pack(fill=tk.X)
        tk.Label(brain_hdr, text="Neural decision", font=("Segoe UI", 9, "bold"),
                 bg=BG_SURFACE, fg=FG_TEXT).pack(side=tk.LEFT)
        self._lbl_brain_status = tk.Label(
            brain_hdr, text="Waiting for match", font=("Consolas", 8, "bold"),
            bg=BG_INPUT_HOVER, fg=FG_SUB, padx=8, pady=1,
        )
        self._lbl_brain_status.pack(side=tk.LEFT, padx=(10, 0))
        self._lbl_brain_act = tk.Label(
            brain_hdr, text="ACT 0%  ·  WAIT 100%", font=("Consolas", 9, "bold"),
            bg=BG_SURFACE, fg=CURRENT_ACCENT,
        )
        self._lbl_brain_act.pack(side=tk.RIGHT)
        tk.Frame(brain_card, bg=BORDER_SUBTLE, height=1).pack(fill=tk.X)
        brain_body = tk.Frame(brain_card, bg=BG_SURFACE, padx=10, pady=8)
        brain_body.pack(fill=tk.X)
        self._neural_canvas = tk.Canvas(
            brain_body, width=360, height=114, bg=BG_LOG,
            highlightthickness=1, highlightbackground=BORDER_SUBTLE,
        )
        self._neural_canvas.pack(side=tk.LEFT, padx=(0, 10))
        self._init_neural_canvas()
        cards_panel = tk.Frame(brain_body, bg=BG_SURFACE)
        cards_panel.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._card_prob_rows: list[dict[str, Any]] = []
        for idx in range(4):
            row = tk.Frame(cards_panel, bg=BG_LOG, padx=8, pady=3,
                           highlightbackground=BORDER_SUBTLE, highlightthickness=1)
            row.pack(fill=tk.X, pady=(0, 4 if idx < 3 else 0))
            lbl_idx = tk.Label(row, text=f"{idx + 1}", font=("Consolas", 8, "bold"),
                               bg=BG_INPUT_HOVER, fg=FG_SUB, width=2)
            lbl_idx.pack(side=tk.LEFT, padx=(0, 8))
            lbl_name = tk.Label(row, text=f"Slot {idx + 1}", font=("Segoe UI", 9, "bold"),
                                bg=BG_LOG, fg=FG_MUTED, width=14, anchor="w")
            lbl_name.pack(side=tk.LEFT)
            bar_cv = tk.Canvas(row, height=8, bg="#1b212c", highlightthickness=0)
            bar_cv.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(8, 10))
            lbl_pct = tk.Label(row, text="0%", font=("Consolas", 9, "bold"),
                               bg=BG_LOG, fg=FG_SUB, width=5, anchor="e")
            lbl_pct.pack(side=tk.RIGHT)
            self._card_prob_rows.append({"frame": row, "idx": lbl_idx, "name": lbl_name, "bar": bar_cv, "pct": lbl_pct})

        # Session activity (the only scrolling area)
        log_card = tk.Frame(left, bg=BG_LOG, highlightbackground=BORDER, highlightthickness=1)
        log_card.pack(fill=tk.BOTH, expand=True)
        act_hdr = tk.Frame(log_card, bg=BG_LOG, padx=12, pady=5)
        act_hdr.pack(fill=tk.X)
        tk.Label(act_hdr, text="Session activity", font=("Segoe UI", 9, "bold"),
                 bg=BG_LOG, fg=FG_TEXT).pack(side=tk.LEFT)
        self._lbl_log_count = tk.Label(act_hdr, text="0", font=("Consolas", 8, "bold"),
                                       bg=BG_INPUT_HOVER, fg=FG_SUB, padx=7, pady=1)
        self._lbl_log_count.pack(side=tk.LEFT, padx=(8, 0))
        self._make_btn(act_hdr, "Clear", self._clear_logs, bg=BG_LOG, hover_bg=BG_INPUT_HOVER, fg=FG_MUTED,
                       font=("Segoe UI", 8), padx=10, pady=2, border=BORDER_BRIGHT).pack(side=tk.RIGHT)
        self._make_btn(act_hdr, "Copy", self._copy_logs, bg=BG_LOG, hover_bg=BG_INPUT_HOVER, fg=FG_MUTED,
                       font=("Segoe UI", 8), padx=10, pady=2).pack(side=tk.RIGHT, padx=(0, 8))
        tk.Frame(log_card, bg=BORDER_SUBTLE, height=1).pack(fill=tk.X)
        log_inner = tk.Frame(log_card, bg=BG_LOG)
        log_inner.pack(fill=tk.BOTH, expand=True)
        self._txt_log = tk.Text(
            log_inner, bg=BG_LOG, fg=FG_MUTED, insertbackground=FG_TEXT,
            font=("Consolas", 9), relief=tk.FLAT, wrap=tk.WORD, state=tk.DISABLED,
            padx=12, pady=6, spacing1=1, spacing3=1, height=3,
        )
        scroll = tk.Scrollbar(log_inner, command=self._txt_log.yview)
        self._txt_log.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self._txt_log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        self._txt_log.tag_configure("ts", foreground=FG_FAINT)
        self._txt_log.tag_configure("info", foreground=FG_MUTED)
        self._txt_log.tag_configure("ok", foreground=CURRENT_ACCENT)
        self._txt_log.tag_configure("play", foreground=FG_TEXT)
        self._txt_log.tag_configure("win", foreground=ACCENT_OK)
        self._txt_log.tag_configure("warn", foreground=ACCENT_WARN)
        self._txt_log.tag_configure("err", foreground=ACCENT_WARN)
        self._txt_log.tag_configure("system", foreground=FG_SUB)
        self._txt_log.tag_configure("raw", foreground=FG_MUTED)

        # ---- Configuration card (right column) ----
        cfg_card = tk.Frame(body, bg=BG_SURFACE, padx=16, pady=12,
                            highlightbackground=BORDER, highlightthickness=1)
        cfg_card.grid(row=0, column=1, sticky="nsew")
        cfg_hdr = tk.Frame(cfg_card, bg=BG_SURFACE)
        cfg_hdr.pack(fill=tk.X, pady=(0, 2))
        tk.Label(cfg_hdr, text="Configuration", font=("Segoe UI", 11, "bold"),
                 bg=BG_SURFACE, fg=FG_TEXT).pack(side=tk.LEFT)
        self._make_btn(cfg_hdr, "↻", self._refresh_models, bg=BG_SURFACE, hover_bg=BG_INPUT_HOVER, fg=FG_MUTED,
                       font=("Segoe UI", 11, "bold"), padx=7, pady=0).pack(side=tk.RIGHT)
        self._lbl_cfg_world = tk.Label(cfg_card, text="Saved for Clash Royale", font=("Segoe UI", 8),
                                       bg=BG_SURFACE, fg=CURRENT_ACCENT)
        self._lbl_cfg_world.pack(anchor="w", pady=(0, 8))

        tk.Label(cfg_card, text="Bridge", font=("Segoe UI", 8), bg=BG_SURFACE, fg=FG_SUB).pack(anchor="w", pady=(0, 3))
        self._combo_bridge = ttk.Combobox(
            cfg_card, textvariable=self._bridge_var,
            values=(BRIDGE_ALL, BRIDGE_LIGHT_V4, BRIDGE_CR_RL, BRIDGE_BUTTERCUP, BRIDGE_GOLEMSMASH, BRIDGE_SFNET),
            state="readonly", font=("Segoe UI", 9), style="Dark.TCombobox",
        )
        self._combo_bridge.pack(fill=tk.X, pady=(0, 8))
        self._combo_bridge.bind("<<ComboboxSelected>>", lambda _e: self._apply_bridge_filter())

        tk.Label(cfg_card, text="Model (.pt)", font=("Segoe UI", 8), bg=BG_SURFACE, fg=FG_SUB).pack(anchor="w", pady=(0, 3))
        self._combo_model = ttk.Combobox(cfg_card, textvariable=self._model_var, state="readonly",
                                         font=("Segoe UI", 9), style="Dark.TCombobox")
        self._combo_model.pack(fill=tk.X, pady=(0, 8))
        self._combo_model.bind("<<ComboboxSelected>>", lambda _e: self._on_model_selected())

        tk.Label(cfg_card, text="Expected deck", font=("Segoe UI", 8), bg=BG_SURFACE, fg=FG_SUB).pack(anchor="w", pady=(0, 3))
        self._combo_deck = ttk.Combobox(cfg_card, textvariable=self._deck_profile_var,
                                        values=(DECK_AUTO, DECK_GRAVEYARD, DECK_ANY), state="readonly",
                                        font=("Segoe UI", 9), style="Dark.TCombobox")
        self._combo_deck.pack(fill=tk.X, pady=(0, 6))
        self._combo_deck.bind("<<ComboboxSelected>>", lambda _e: self._update_deck_banner())
        self._lbl_deck_banner = tk.Label(cfg_card, text="✓  Trained deck: Graveyard", font=("Segoe UI", 9),
                                         bg=BG_SURFACE, fg=CURRENT_ACCENT, anchor="w", justify="left", wraplength=300)
        self._lbl_deck_banner.pack(fill=tk.X, pady=(0, 6))

        tk.Frame(cfg_card, bg=BORDER_SUBTLE, height=1).pack(fill=tk.X, pady=(0, 6))
        ap_row = tk.Frame(cfg_card, bg=BG_SURFACE)
        ap_row.pack(fill=tk.X, pady=(0, 6))
        tk.Label(ap_row, text="Auto-play (next match)", font=("Segoe UI", 9, "bold"),
                 bg=BG_SURFACE, fg=FG_TEXT).pack(side=tk.LEFT)
        _ToggleSwitch(ap_row, self._auto_play_var, bg=BG_SURFACE).pack(side=tk.RIGHT)
        mc_row = tk.Frame(cfg_card, bg=BG_SURFACE)
        mc_row.pack(fill=tk.X, pady=(0, 8))
        tk.Label(mc_row, text="Matches to play", font=("Segoe UI", 9, "bold"),
                 bg=BG_SURFACE, fg=FG_TEXT).pack(side=tk.LEFT)
        tk.Spinbox(
            mc_row, from_=1, to=9999, textvariable=self._matches_var, width=6,
            bg=BG_INPUT, fg=FG_TEXT, buttonbackground=BG_SURFACE_ALT,
            insertbackground=FG_TEXT, relief=tk.FLAT, font=("Consolas", 9),
            highlightbackground=BORDER_BRIGHT, highlightthickness=1,
        ).pack(side=tk.RIGHT, ipady=2)

        self._btn_probe = self._make_btn(
            cfg_card, "⚡  Prepare probe (MuMu)", self._prepare_probe_clicked,
            bg=BG_INPUT, hover_bg=BG_INPUT_HOVER, fg=FG_TEXT,
            font=("Segoe UI", 9, "bold"), padx=12, pady=7, border=BORDER_BRIGHT,
        )
        self._btn_probe.pack(side=tk.BOTTOM, fill=tk.X)
        tk.Label(cfg_card, text="Pushes cr_reader · forwards 26789 · read-only check",
                 font=("Segoe UI", 8), bg=BG_SURFACE, fg=FG_SUB).pack(side=tk.BOTTOM, anchor="w", pady=(0, 4))

        self._log("Light AI ready. Pick a world on the left, a bridge & model, then click PLAY (F5).", "ok")
        return page

    def _schedule_hero_bg(self) -> None:
        if self._hero_bg_after is not None:
            try:
                self.after_cancel(self._hero_bg_after)
            except Exception:
                pass
        self._hero_bg_after = self.after(60, self._render_hero_bg_now)

    def _render_hero_bg_now(self) -> None:
        self._hero_bg_after = None
        w = self._hero_canvas.winfo_width()
        h = self._hero_canvas.winfo_height()
        key = (self._game_target_var.get(), w, h)
        if key == self._hero_bg_key or w < 50 or h < 50:
            return
        img = _render_hero_bg(key[0], w, h)
        if img is not None:
            self._hero_bg_img = img
            self._hero_bg_key = key
            self._hero_canvas.itemconfig(self._hero_bg_id, image=img)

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
            (BRIDGE_GOLEMSMASH, "GolemSmash", "GolemSmashSession", "Golem (any deck)"),
            (BRIDGE_SFNET, "SF-Net", "SfNetSession", "Any deck"),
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
        page = tk.Frame(parent, bg=BG_BASE, padx=20, pady=14)

        tk.Label(page, text="Setup & settings", font=(FONT_HEAVY, 18),
                 bg=BG_BASE, fg=FG_TEXT).pack(anchor="w")
        tk.Label(page, text="Emulator connection, probe, AI runtime and session limits.",
                 font=("Segoe UI", 9), bg=BG_BASE, fg=FG_MUTED).pack(anchor="w", pady=(0, 12))

        grid = tk.Frame(page, bg=BG_BASE)
        grid.pack(fill=tk.BOTH, expand=True)
        for _c in range(3):
            grid.grid_columnconfigure(_c, weight=1, uniform="set")
        _col_frames = [tk.Frame(grid, bg=BG_BASE) for _ in range(3)]
        for _c, _f in enumerate(_col_frames):
            _f.grid(row=0, column=_c, sticky="new", padx=(0, 12 if _c < 2 else 0))

        def _card(r: int, c: int, title: str, status_attr: str | None = None) -> tk.Frame:
            col = 0 if c == 0 else (1 if r == 0 else 2)
            box = tk.Frame(_col_frames[col], bg=BG_SURFACE, padx=14, pady=10,
                           highlightbackground=BORDER, highlightthickness=1)
            box.pack(fill=tk.X, pady=(0, 12))
            top = tk.Frame(box, bg=BG_SURFACE)
            top.pack(fill=tk.X, pady=(0, 6))
            tk.Label(top, text=title, font=("Segoe UI", 11, "bold"), bg=BG_SURFACE, fg=FG_TEXT).pack(side=tk.LEFT)
            if status_attr:
                lbl = tk.Label(top, text="● ...", font=("Segoe UI", 8, "bold"), bg=BG_SURFACE, fg=FG_SUB)
                lbl.pack(side=tk.RIGHT)
                setattr(self, status_attr, lbl)
            return box

        def _setting_row(parent_card: tk.Frame, title: str, sub: str) -> tk.Frame:
            tk.Frame(parent_card, bg=BORDER_SUBTLE, height=1).pack(fill=tk.X)
            row = tk.Frame(parent_card, bg=BG_SURFACE, pady=6)
            row.pack(fill=tk.X)
            txt = tk.Frame(row, bg=BG_SURFACE)
            txt.pack(side=tk.LEFT, fill=tk.X, expand=True)
            tk.Label(txt, text=title, font=("Segoe UI", 9, "bold"), bg=BG_SURFACE, fg=FG_TEXT).pack(anchor="w")
            tk.Label(txt, text=sub, font=("Segoe UI", 8), bg=BG_SURFACE, fg=FG_SUB,
                     wraplength=230, justify="left").pack(anchor="w")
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
        seg_dev = tk.Frame(c_rt, bg=BG_INPUT, padx=3, pady=3)
        seg_dev.pack(anchor="w", pady=(0, 6))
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
        seg_mode = tk.Frame(c_rt, bg=BG_INPUT, padx=3, pady=3)
        seg_mode.pack(anchor="w", pady=(0, 2))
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
            r_max, from_=1, to=9999, textvariable=self._matches_var, width=6,
            bg=BG_INPUT, fg=FG_TEXT, buttonbackground=BG_SURFACE_ALT,
            insertbackground=FG_TEXT, relief=tk.FLAT, font=("Consolas", 9),
            highlightbackground=BORDER_BRIGHT, highlightthickness=1,
        ).pack(side=tk.RIGHT, ipady=4)

        r_auto = _setting_row(c_sess, "Auto-play (click Play Again)", "Taps OK & Battle automatically between matches")
        _ToggleSwitch(r_auto, self._auto_play_var, bg=BG_SURFACE).pack(side=tk.RIGHT)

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

    def _cleanup_other_probe(self, target: str, serial: str, port: int) -> None:
        """Stop the opposing mode's probe so port 26789 is never held by the wrong game."""
        if not adb_connected(serial):
            return
        if target == GAME_NULLS:
            subprocess.run(
                [str(ADB_EXE), "-s", serial, "shell",
                 "su 0 sh -c 'killall -9 cr_reader 2>/dev/null || true' || su -c 'killall -9 cr_reader 2>/dev/null || true'"],
                capture_output=True, timeout=5, creationflags=CREATE_NO_WINDOW,
            )
            # Also stop any offline com.supercell.clashroyale APK if it is holding port 26789
            att_p = _probe_cmd_json(port, "attest", timeout=0.8)
            ls_p = _probe_cmd_json(port, "live-status", timeout=0.8)
            if att_p and not (ls_p and ls_p.get("mode") == "live-observer"):
                subprocess.run(
                    [str(ADB_EXE), "-s", serial, "shell", "am", "force-stop", "com.supercell.clashroyale"],
                    capture_output=True, timeout=5, creationflags=CREATE_NO_WINDOW,
                )
        else:
            subprocess.run(
                [str(ADB_EXE), "-s", serial, "shell",
                 "su 0 sh -c 'killall -9 frida-server nulls_reader 2>/dev/null || true' "
                 "|| su -c 'killall -9 frida-server nulls_reader 2>/dev/null || true'"],
                capture_output=True, timeout=5, creationflags=CREATE_NO_WINDOW,
            )
            nulls_up, _ = probe_attest_ok(port=port, timeout=0.8, target_game=GAME_NULLS)
            if nulls_up:
                subprocess.run(
                    [str(ADB_EXE), "-s", serial, "shell", "am", "force-stop", NULLS_PACKAGE],
                    capture_output=True, timeout=5, creationflags=CREATE_NO_WINDOW,
                )

    def _set_game_target(self, val: str) -> None:
        self._game_target_var.set(val)
        for k, b in self._seg_game_btns.items():
            act = k == val
            b.config(
                bg="#2d2356" if act else BG_INPUT,
                fg=(ACCENT_CYAN if k == GAME_NULLS else FG_TEXT) if act else FG_SUB,
            )
        self._log(f"Target game set to {val} — cleaning up previous probe...", "info")
        serial = self._adb_serial_var.get().strip() or DEFAULT_ADB_SERIAL
        try:
            port = int(self._probe_port_var.get())
        except Exception:
            port = DEFAULT_PROBE_PORT

        def _bg() -> None:
            try:
                self._cleanup_other_probe(val, serial, port)
            except Exception:
                pass
            self.after(0, self._poll_status_async)

        threading.Thread(target=_bg, daemon=True).start()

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
                ind.create_rectangle(0, 6, 3, 30, fill=CURRENT_ACCENT, outline="")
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

    def _init_neural_canvas(self) -> None:
        cv = self._neural_canvas
        self._nn_layers: list[list[tuple[float, float]]] = [
            [(52, 20), (52, 44), (52, 68), (52, 92)],
            [(168, 16), (168, 37), (168, 57), (168, 77), (168, 98)],
            [(286, 36), (286, 78)],
        ]
        self._nn_edges: list[tuple[tuple[float, float], tuple[float, float], int]] = []
        self._nn_edge_ids: list[int] = []
        for li in range(2):
            for p1 in self._nn_layers[li]:
                for oj, p2 in enumerate(self._nn_layers[li + 1]):
                    eid = cv.create_line(p1[0], p1[1], p2[0], p2[1], fill="#1d1833", width=1)
                    self._nn_edges.append((p1, p2, oj if li == 1 else -1))
                    self._nn_edge_ids.append(eid)

        in_labels = ("Elixir", "Board", "Hand", "Time")
        for idx, (x, y) in enumerate(self._nn_layers[0]):
            cv.create_text(x - 10, y, text=in_labels[idx], fill=FG_SUB, font=("Consolas", 7), anchor="e")

        self._nn_node_halos: list[list[int]] = []
        self._nn_node_cores: list[list[int]] = []
        for li, layer in enumerate(self._nn_layers):
            halos, cores = [], []
            r = 7 if li == 2 else 4.5
            for x, y in layer:
                hid = cv.create_oval(x - r - 3, y - r - 3, x + r + 3, y + r + 3, outline="#2a214a", width=1, fill="")
                cid = cv.create_oval(x - r, y - r, x + r, y + r, fill="#241c42", outline=BORDER_BRIGHT, width=1)
                halos.append(hid)
                cores.append(cid)
            self._nn_node_halos.append(halos)
            self._nn_node_cores.append(cores)

        self._nn_act_txt = cv.create_text(302, 36, text="ACT 0%", fill=ACCENT_CYAN, font=("Consolas", 8, "bold"), anchor="w")
        self._nn_wait_txt = cv.create_text(302, 78, text="WAIT 100%", fill=FG_SUB, font=("Consolas", 8, "bold"), anchor="w")

        self._neural_pulses = [
            {
                "edge": random.randrange(len(self._nn_edges)),
                "t": random.random(),
                "speed": random.uniform(0.035, 0.075),
                "id": cv.create_oval(0, 0, 4, 4, fill=ACCENT_CYAN, outline=""),
            }
            for _ in range(14)
        ]

    def _tick_neural_viz(self) -> None:
        try:
            if getattr(self, "_current_page", "play") == "play" and hasattr(self, "_neural_canvas"):
                st = self._neural_state
                active = bool(st["active"])
                target_act = float(st["act_prob"]) if active else 0.0
                st["smooth_act"] += (target_act - st["smooth_act"]) * 0.35
                act_p = st["smooth_act"]
                st["chosen_flash"] = max(0.0, float(st["chosen_flash"]) - 0.08)
                self._neural_phase += 0.16

                cv = self._neural_canvas
                act_pct = int(round(act_p * 100))
                wait_pct = max(0, 100 - act_pct)
                cv.itemconfig(self._nn_act_txt, text=f"ACT {act_pct}%",
                              fill=ACCENT_MAGENTA if st["chosen_flash"] > 0.2 else (ACCENT_CYAN if act_p >= 0.4 else FG_MUTED))
                cv.itemconfig(self._nn_wait_txt, text=f"WAIT {wait_pct}%",
                              fill=ACCENT_VIOLET_SOFT if wait_pct > 55 else FG_SUB)

                # Update header pills
                if active:
                    self._lbl_brain_status.config(
                        text=f"LIVE · {st['elixir']:.1f} elixir",
                        bg=BG_TINT_CYAN, fg=ACCENT_CYAN,
                    )
                    self._lbl_brain_act.config(
                        text=f"ACT {act_pct}%  ·  WAIT {wait_pct}%",
                        fg=ACCENT_MAGENTA if st["chosen_flash"] > 0.2 else ACCENT_CYAN,
                    )
                else:
                    self._lbl_brain_status.config(text="Waiting for match", bg="#1b1729", fg=FG_SUB)
                    self._lbl_brain_act.config(text="ACT 0%  ·  WAIT 100%", fg=FG_SUB)

                # Pulse neuron nodes
                for li, layer in enumerate(self._nn_layers):
                    for ni, _ in enumerate(layer):
                        wave = 0.5 + 0.5 * math.sin(self._neural_phase + li * 1.1 + ni * 0.7)
                        if li == 2 and ni == 0:  # ACT node
                            core = ACCENT_MAGENTA if st["chosen_flash"] > 0.25 else (ACCENT_CYAN if act_p > 0.45 else "#263a52")
                            halo = ACCENT_MAGENTA if (act_p > 0.6 or st["chosen_flash"] > 0.25) else ("#2a5c73" if wave > 0.5 else "#1f1938")
                        elif li == 2 and ni == 1:  # WAIT node
                            core = ACCENT_VIOLET if (active and act_p < 0.45) else "#282047"
                            halo = ACCENT_VIOLET_SOFT if (active and act_p < 0.45 and wave > 0.4) else "#1f1938"
                        else:
                            if active:
                                core = ACCENT_CYAN if (wave > 0.65 and act_p > 0.35) else (ACCENT_VIOLET if wave > 0.4 else "#251d45")
                                halo = "#325878" if wave > 0.5 else "#1f1938"
                            else:
                                core = "#2d2452" if wave > 0.6 else "#1f1938"
                                halo = "#282047" if wave > 0.6 else "#17122b"
                        cv.itemconfig(self._nn_node_cores[li][ni], fill=core)
                        cv.itemconfig(self._nn_node_halos[li][ni], outline=halo)

                # Animate signal pulses along synapses
                speed_mult = (1.0 + 1.8 * act_p) if active else 0.45
                for pulse in self._neural_pulses:
                    pulse["t"] += pulse["speed"] * speed_mult
                    if pulse["t"] >= 1.0:
                        pulse["t"] = 0.0
                        pulse["edge"] = random.randrange(len(self._nn_edges))
                    p1, p2, out_idx = self._nn_edges[pulse["edge"]]
                    t = pulse["t"]
                    px = p1[0] + (p2[0] - p1[0]) * t
                    py = p1[1] + (p2[1] - p1[1]) * t
                    r = 2.6 if active else 1.8
                    if not active:
                        pcol = "#3d316b"
                    elif st["chosen_flash"] > 0.25 or (out_idx == 0 and act_p > 0.45):
                        pcol = ACCENT_MAGENTA if out_idx == 0 else ACCENT_CYAN
                    elif out_idx == 1:
                        pcol = ACCENT_VIOLET_SOFT
                    else:
                        pcol = ACCENT_CYAN if act_p > 0.35 else ACCENT_VIOLET
                    cv.coords(pulse["id"], px - r, py - r, px + r, py + r)
                    cv.itemconfig(pulse["id"], fill=pcol)

                # Update 4 card probability rows
                slots = st["slots"]
                chosen = st["chosen_slot"] if st["chosen_flash"] > 0.05 else None
                for idx in range(4):
                    row_ui = self._card_prob_rows[idx]
                    s_info = slots[idx] if idx < len(slots) else {}
                    target_p = max(0.0, min(1.0, float(s_info.get("prob", 0.0)))) if active else 0.0
                    st["smooth_slots"][idx] += (target_p - st["smooth_slots"][idx]) * 0.4
                    p_val = st["smooth_slots"][idx]
                    playable = bool(s_info.get("playable", False)) and active
                    is_chosen = (chosen == idx)
                    cname = str(s_info.get("card") or f"Slot {idx + 1}")
                    if is_chosen:
                        cname_disp = f"▶ {cname}"
                        row_ui["frame"].config(highlightbackground=ACCENT_MAGENTA)
                        row_ui["idx"].config(bg=BG_TINT_MAGENTA, fg=ACCENT_MAGENTA_TXT)
                        row_ui["name"].config(text=cname_disp, fg=FG_TEXT)
                        row_ui["pct"].config(text=f"{int(round(p_val * 100))}%", fg=ACCENT_MAGENTA_TXT)
                        bar_col = ACCENT_MAGENTA
                    elif playable:
                        row_ui["frame"].config(highlightbackground=BORDER_BRIGHT)
                        row_ui["idx"].config(bg="#1a3448", fg=ACCENT_CYAN)
                        row_ui["name"].config(text=cname, fg=FG_TEXT)
                        row_ui["pct"].config(text=f"{int(round(p_val * 100))}%", fg=ACCENT_CYAN)
                        bar_col = ACCENT_CYAN
                    else:
                        row_ui["frame"].config(highlightbackground=BORDER_SUBTLE)
                        row_ui["idx"].config(bg="#1b1729", fg=FG_SUB)
                        row_ui["name"].config(text=cname, fg=FG_SUB)
                        row_ui["pct"].config(text=f"{int(round(p_val * 100))}%", fg=FG_SUB)
                        bar_col = ACCENT_VIOLET if p_val > 0.02 else "#2b2447"

                    bcv = row_ui["bar"]
                    bw = max(40, bcv.winfo_width())
                    bcv.delete("all")
                    bcv.create_rectangle(0, 1, bw, 7, fill="#19142b", outline="")
                    fill_w = int(bw * min(1.0, max(0.0, p_val)))
                    if fill_w > 0:
                        bcv.create_rectangle(0, 1, fill_w, 7, fill=bar_col, outline="")
        except Exception:
            pass
        self.after(55, self._tick_neural_viz)

    def _set_running_ui(self, running: bool) -> None:
        theme = WORLDS.get(self._game_target_var.get(), WORLDS[GAME_CR])
        if running:
            self._current_match_num = self._wins + self._losses + 1
            self._lbl_hero_pill.config(text=f"●  LIVE · {self._game_target_var.get().upper()}",
                                       bg=BG_TINT_MAGENTA, fg="#ff8ba0")
            self._hero_canvas.itemconfig(self._hero_title_id, text=f"Playing · Match {self._current_match_num}")
            self._btn_main_start.config(text="■   STOP   F5", image=self._img_stop or "", fg="#ffffff")
            self._btn_top_action.config(
                text="■  Stop AI", image="",
                bg=BG_TINT_MAGENTA, activebackground="#3b1b49", fg="#ffc2cc",
                padx=14, pady=5, highlightbackground="#ff6b81", highlightthickness=1,
            )
            self._top_pill.config(text="●  Running · 0m 00s", bg=BG_TINT_MAGENTA, fg="#ff8ba0",
                                  highlightbackground="#5a2232")
            self._mini_dot.config(fg="#ff6b81")
            self._mini_title.config(text=f"Running — Match {self._current_match_num}")
        else:
            self._session_start_ts = None
            self._lbl_hero_pill.config(text=f"●  IDLE · {self._game_target_var.get().upper()}",
                                       bg=BG_SURFACE_ALT, fg=theme["accent"])
            self._hero_canvas.itemconfig(self._hero_title_id, text="Ready to play")
            self._hero_canvas.itemconfig(self._hero_elapsed_id, text="0m 00s")
            self._neural_state["active"] = False
            self._neural_state["act_prob"] = 0.0
            self._neural_state["chosen_slot"] = None
            for s in self._neural_state["slots"]:
                s["prob"] = 0.0
                s["playable"] = False
            self._btn_main_start.config(text="PLAY   F5", image=self._img_play or "", fg=theme["btn_ink"])
            self._btn_top_action.config(
                text="▶  Start AI", image=self._grad_primary_sm or "",
                bg=BG_TOPBAR, fg=theme["btn_ink"], padx=0, pady=0, highlightthickness=0,
            )
            self._top_pill.config(text="●  Ready", bg=BG_TINT_CYAN, fg=ACCENT_OK, highlightbackground="#1f4a35")
            self._mini_dot.config(fg=theme["accent"])
            self._mini_title.config(text="Idle — Ready to start")
        self._refresh_rail()

    # ---------------- Worlds (Clash Royale / Null's Royale) ----------------
    def _is_running(self) -> bool:
        return self._ai_proc is not None and self._ai_proc.poll() is None

    def _save_pref(self, key: str, value) -> None:
        try:
            prev = json.loads(PREFS_PATH.read_text("utf-8")) if PREFS_PATH.is_file() else {}
        except Exception:
            prev = {}
        prev[key] = value
        try:
            PREFS_PATH.write_text(json.dumps(prev, indent=2), encoding="utf-8")
        except Exception:
            pass

    def _select_world(self, world: str) -> None:
        if world not in WORLDS or world == self._game_target_var.get():
            return
        if self._is_running():
            self._log("Stop the current session before switching worlds.", "warn")
            return
        old = self._game_target_var.get()
        if self._model_var.get():
            self._world_models[old] = self._model_var.get()
        self._set_game_target(world)
        remembered = self._world_models.get(world)
        if remembered and remembered in (self._combo_model.cget("values") or ()):
            self._model_var.set(remembered)
            self._on_model_selected()
        self._save_pref("world", world)
        self._save_pref("world_models", self._world_models)
        self._apply_world_theme()
        self._log(f"Active world → {world}", "ok")

    def _refresh_rail(self) -> None:
        cur = self._game_target_var.get()
        running = self._is_running()
        for world, btn in self._world_btns.items():
            active = world == cur
            img = _load_world_logo(world, 52, active, WORLDS[world]["accent"] if active else None, BG_RAIL)
            self._world_imgs[world] = img
            if img is not None:
                btn.config(image=img, text="", width=56, height=56)
            else:
                btn.config(image="", fg=WORLDS[world]["accent"] if active else FG_FAINT)
            btn.config(cursor="arrow" if (running and not active) else "hand2")
            self._world_lbls[world].config(fg=FG_TEXT if active else FG_SUB)
        self._rail_lock.config(text="🔒\nLocked" if running else "", fg=CURRENT_ACCENT)

    def _apply_world_theme(self) -> None:
        global CURRENT_ACCENT
        world = self._game_target_var.get()
        if world not in WORLDS:
            world = GAME_CR
            self._game_target_var.set(world)
        theme = WORLDS[world]
        acc = theme["accent"]
        CURRENT_ACCENT = acc
        self.title(f"Light AI — {world}")
        self._lbl_brand_world.config(text=f"World · {world}")
        self._lbl_crumb_world.config(text=world, fg=acc)
        self._lbl_cfg_world.config(text=f"Saved for {world}", fg=acc)
        self._lbl_brain_act.config(fg=acc)
        self._update_deck_banner()
        self._txt_log.tag_configure("ok", foreground=acc)
        self._kpi_wr_v.config(fg=acc)
        probe_lbl = self._status_titles.get("Probe")
        if probe_lbl is not None:
            probe_lbl.config(text=theme["probe"])
        # Banner + PLAY card
        self._hero_canvas.itemconfig(self._hero_world_id, text=theme["sub"])
        self._play_card.config(highlightbackground=acc)
        self._card_name.config(text=world, fg=acc)
        self._card_status.config(text=f"●  {theme['probe']} · read-only · ADB taps")
        logo = _load_world_logo(world, 46, True, None, BG_TITLEBAR)
        self._card_logo_img = logo
        self._card_logo.config(image=logo or "", text="" if logo else theme["short"][0],
                               font=(FONT_HEAVY, 18), fg=acc)
        self._img_play = _make_3d_button(250, 52, theme["btn1"], theme["btn2"], theme["btnb"], BG_TITLEBAR)
        self._grad_primary_sm = _make_3d_button(116, 32, theme["btn1"], theme["btn2"], theme["btnb"], BG_TOPBAR, radius=8)
        self._hero_bg_key = None
        self._schedule_hero_bg()
        for sw in list(_ToggleSwitch.instances):
            try:
                sw._redraw()
            except Exception:
                _ToggleSwitch.instances.remove(sw)
        self._show_page(self._active_page)
        self._set_running_ui(self._is_running())

    def _poll_status_async(self) -> None:
        serial = self._adb_serial_var.get().strip() or DEFAULT_ADB_SERIAL
        try:
            port = int(self._probe_port_var.get())
        except Exception:
            port = DEFAULT_PROBE_PORT

        target = self._game_target_var.get()

        def _worker() -> None:
            adb_ok = adb_connected(serial)
            pr_ok, _ = probe_attest_ok(port=port, timeout=1.0, target_game=target)
            ai_ok = self._selected_model_info is not None

            def _apply() -> None:
                self._dot_ai.config(fg=ACCENT_OK if ai_ok else ACCENT_WARN)
                self._val_ai.config(text="Ready" if ai_ok else "No .pt", fg=ACCENT_OK if ai_ok else ACCENT_WARN)

                self._dot_mumu.config(fg=ACCENT_OK if adb_ok else ACCENT_WARN)
                self._val_mumu.config(text="Ready" if adb_ok else "Offline", fg=ACCENT_OK if adb_ok else ACCENT_WARN)

                self._dot_probe.config(fg=ACCENT_OK if pr_ok else ACCENT_AMBER)
                self._val_probe.config(text="Ready" if pr_ok else "Standby", fg=ACCENT_OK if pr_ok else ACCENT_AMBER)

                if hasattr(self, "_set_emu_status"):
                    self._set_emu_status.config(
                        text="● Connected" if adb_ok else "● Offline",
                        fg=ACCENT_OK if adb_ok else ACCENT_WARN,
                    )
                if hasattr(self, "_set_probe_status"):
                    self._set_probe_status.config(
                        text="● Ready" if pr_ok else "● Standby",
                        fg=ACCENT_OK if pr_ok else ACCENT_AMBER,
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
        seen_names: set[str] = set()
        scan_dirs = [MODELE_DIR]
        if NULLS_MODEL_DIR != MODELE_DIR and NULLS_MODEL_DIR.is_dir():
            scan_dirs.append(NULLS_MODEL_DIR)
        for mdir in scan_dirs:
            for p in sorted(list(mdir.glob("*.pt")) + list(mdir.glob("*.onnx"))):
                if p.name in seen_names:
                    continue
                seen_names.add(p.name)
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
                    text=f"✓  Active MuMu deck matches {arch}", fg=CURRENT_ACCENT,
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
            filetypes=[("Models", "*.pt *.onnx"), ("All files", "*.*")],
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

        target = self._game_target_var.get()
        if target == GAME_NULLS:
            return self._ensure_nulls_probe_ready(serial, port)
        fwd_remote = 26789 if target == GAME_NULLS else port
        subprocess.run(
            [str(ADB_EXE), "-s", serial, "forward", f"tcp:{port}", f"tcp:{fwd_remote}"],
            capture_output=True, timeout=5, creationflags=CREATE_NO_WINDOW,
        )
        ok, info = probe_attest_ok(port=port, timeout=1.5, target_game=target)
        if ok or not self._verify_attest_var.get():
            self._log(f"Probe attested read-only · port {port} ({info})", "ok")
            return True

        if not self._prepare_on_start_var.get():
            self._log("Probe offline and 'Prepare probe on start' is disabled.", "err")
            return False

        if target == GAME_NULLS:
            return self._ensure_nulls_probe_ready(serial, port)

        self._cleanup_other_probe(GAME_CR, serial, port)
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

    def _ensure_nulls_probe_ready(self, serial: str, port: int) -> bool:
        """Null's Royale : lance le lecteur externe (lecture seule, sans injection) ; repli Frida pour les developpeurs."""
        probe_local = Path(self._nulls_probe_var.get().strip() or str(NULLS_PROBE_PATH))

        def _adb(*args: str, timeout: float = 30.0) -> subprocess.CompletedProcess:
            return subprocess.run(
                [str(ADB_EXE), "-s", serial, *args],
                capture_output=True, text=True, timeout=timeout, creationflags=CREATE_NO_WINDOW,
            )

        def _su(cmd: str, timeout: float = 20.0) -> str:
            r = _adb("shell", f"su 0 sh -c '{cmd}'", timeout=timeout)
            if r.returncode != 0:
                r = _adb("shell", f"su -c '{cmd}'", timeout=timeout)
            return (r.stdout or "").strip()

        pm = _adb("shell", "pm", "path", NULLS_PACKAGE, timeout=10)
        if "base.apk" not in (pm.stdout or ""):
            self._log(f"{NULLS_PACKAGE} is not installed on MuMu ({serial}).", "err")
            return False

        # Ensure cr_reader or offline Clash Royale is not occupying port 26789
        self._cleanup_other_probe(GAME_NULLS, serial, port)

        # 1) Lecteur externe (sans Frida) : lit la memoire du jeu depuis l'exterieur, en lecture seule.
        self._nulls_backend = ""
        if NULLS_READER_PATH.is_file():
            if self._start_nulls_reader(serial, port, _adb, _su):
                self._nulls_backend = "reader"
                return True
        # 2) Repli developpeur seulement : sonde injectee par Frida, si Frida est deja installe sur ce PC.
        #    install.bat ne l'installe plus : le lecteur externe suffit.
        frida_py = _frida_python()
        if frida_py is None or not NULLS_FRIDA_SERVER.is_file():
            pid_now = (_adb("shell", "pidof", NULLS_PACKAGE, timeout=5).stdout or "").strip()
            self._log("Null's reader did not answer. Check that Null's Royale is open on MuMu "
                      f"({'running' if pid_now else 'not running'}), that MuMu has root enabled, "
                      "and that the game version is 16.635.", "err")
            return False
        self._log("Null's reader did not answer: falling back to the Frida probe (developer setup).", "warn")
        if not self._prepare_on_start_var.get():
            self._log("Probe offline and 'Prepare probe on start' is disabled.", "err")
            return False
        self._nulls_backend = "frida"
        for req_name, req_path in (
            ("libcrprobe.so", probe_local),
            ("frida-server", NULLS_FRIDA_SERVER),
            ("nulls_inject.js", NULLS_INJECT_JS),
        ):
            if not req_path.is_file():
                self._log(f"Missing Null's Royale file ({req_name}): {req_path}", "err")
                return False
        _adb("forward", f"tcp:{port}", "tcp:26789", timeout=5)
        ok, info = probe_attest_ok(port=port, timeout=1.5, target_game=GAME_NULLS)
        if ok:
            self._log(f"Null's Royale probe attested · port {port} ({info})", "ok")
            return True

        # Ensure libcrprobe.so & frida-server are staged on the emulator
        local_sha = hashlib.sha256(probe_local.read_bytes()).hexdigest()
        device_probe = f"/data/data/{NULLS_PACKAGE}/files/libcrprobe.so"
        cur_sha = (_su(f"sha256sum {device_probe} 2>/dev/null").split() or [""])[0]
        if cur_sha != local_sha:
            self._log("Pushing libcrprobe.so to Null's Royale...", "info")
            _adb("push", str(probe_local), "/data/local/tmp/libcrprobe.so.tmp", timeout=30)
            _su(f"mkdir -p /data/data/{NULLS_PACKAGE}/files && mv -f /data/local/tmp/libcrprobe.so.tmp {device_probe} && chmod 755 {device_probe}")

        frida_remote = "/data/local/tmp/frida-server"
        if "frida-server" not in _su(f"ls {frida_remote} 2>/dev/null"):
            self._log("Pushing frida-server to MuMu...", "info")
            _adb("push", str(NULLS_FRIDA_SERVER), "/data/local/tmp/frida-server.tmp", timeout=30)
            _su(f"mv -f /data/local/tmp/frida-server.tmp {frida_remote} && chmod 755 {frida_remote}")

        # Ensure Null's Royale is running; if not, launch and wait ~45s for libg.so to load
        pid_txt = (_adb("shell", "pidof", NULLS_PACKAGE, timeout=5).stdout or "").strip()
        if not pid_txt:
            self._log("Launching Null's Royale on MuMu (waiting 45s for libg.so load)...", "info")
            _adb("shell", "monkey", "-p", NULLS_PACKAGE, "-c", "android.intent.category.LAUNCHER", "1", timeout=10)
            for _ in range(45):
                time.sleep(1.0)
            pid_txt = (_adb("shell", "pidof", NULLS_PACKAGE, timeout=5).stdout or "").strip()
        if not pid_txt:
            self._log(f"Null's Royale ({NULLS_PACKAGE}) failed to start.", "err")
            return False
        pid = int(pid_txt.split()[0])

        self._log(f"Injecting Null's Royale probe via Frida (pid {pid})...", "info")
        _su("kill $(pidof frida-server) 2>/dev/null || true")
        _su(f"nohup {frida_remote} >/data/local/tmp/frida-server.log 2>&1 </dev/null &")
        try:
            time.sleep(4.0)
            _adb("forward", "tcp:27042", "tcp:27042", timeout=5)
            res = subprocess.run(
                [
                    str(frida_py), "-m", "frida_tools.repl",
                    "-H", "127.0.0.1:27042", "-p", str(pid),
                    "-l", str(NULLS_INJECT_JS), "-q", "-t", "15",
                ],
                capture_output=True, text=True, timeout=60, creationflags=CREATE_NO_WINDOW,
            )
            out_txt = (res.stdout or "") + (res.stderr or "")
            if "'ok': True" not in out_txt and '"ok": true' not in out_txt.lower():
                self._log(f"Frida injection failed: {out_txt.strip()[-240:]}", "err")
                return False
        finally:
            time.sleep(3.0)
            _su("kill $(pidof frida-server) 2>/dev/null || true")
            _adb("forward", "--remove", "tcp:27042", timeout=5)

        _adb("forward", f"tcp:{port}", "tcp:26789", timeout=5)
        for _ in range(10):
            time.sleep(0.5)
            ok, info = probe_attest_ok(port=port, timeout=1.5, target_game=GAME_NULLS)
            if ok:
                self._log(f"Null's Royale probe attested · port {port} ({info})", "ok")
                return True
        self._log("Null's Royale injected, but probe did not answer on port " + str(port), "err")
        return False

    def _start_nulls_reader(self, serial: str, port: int, _adb, _su) -> bool:
        """Lance probe/out/nulls_reader sur MuMu (root, lecture seule) et le relie au port local."""
        dev_port = NULLS_READER_DEVICE_PORT
        _adb("forward", f"tcp:{port}", f"tcp:{dev_port}", timeout=5)
        ok, info = probe_attest_ok(port=port, timeout=1.5, target_game=GAME_NULLS)
        att = (_probe_cmd_json(port, "attest", timeout=1.5) or {}).get("attestation") or {}
        pid_txt = (_adb("shell", "pidof", NULLS_PACKAGE, timeout=5).stdout or "").strip()
        local_sha = hashlib.sha256(NULLS_READER_PATH.read_bytes()).hexdigest()
        # Deja lance, attache au processus actuel du jeu ET a jour (sinon : on redemarre le lecteur)
        if (ok and att.get("reader") == "nulls_reader" and pid_txt and str(att.get("pid")) == pid_txt.split()[0]
                and att.get("probe_sha256") == local_sha):
            self._log(f"Null's reader attested read-only · port {port} ({info})", "ok")
            return True
        # Le jeu doit tourner : le lecteur s'attache a son processus au demarrage.
        if not pid_txt:
            self._log("Launching Null's Royale on MuMu (waiting 45s for the game to load)...", "info")
            _adb("shell", "monkey", "-p", NULLS_PACKAGE, "-c", "android.intent.category.LAUNCHER", "1", timeout=10)
            for _ in range(45):
                time.sleep(1.0)
            pid_txt = (_adb("shell", "pidof", NULLS_PACKAGE, timeout=5).stdout or "").strip()
        if not pid_txt:
            return False
        remote = "/data/local/tmp/nulls_reader"
        if (_su(f"sha256sum {remote} 2>/dev/null").split() or [""])[0] != local_sha:
            self._log("Pushing nulls_reader to MuMu...", "info")
            _adb("push", str(NULLS_READER_PATH), remote + ".tmp", timeout=30)
            _su(f"mv -f {remote}.tmp {remote} && chmod 755 {remote}")
        self._log("Starting the Null's reader (no Frida, read-only)...", "info")
        _su(f"killall -9 nulls_reader 2>/dev/null; nohup {remote} --port {dev_port} --probe {remote} "
            f">/data/local/tmp/nulls_reader.log 2>&1 </dev/null &")
        _adb("forward", f"tcp:{port}", f"tcp:{dev_port}", timeout=5)
        for _ in range(16):
            time.sleep(0.5)
            ok, info = probe_attest_ok(port=port, timeout=1.5, target_game=GAME_NULLS)
            if ok:
                self._log(f"Null's reader attested read-only · port {port} ({info})", "ok")
                return True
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

        try:
            matches_count = max(1, int(self._matches_var.get()))
        except Exception:
            matches_count = 10

        def _worker() -> None:
            if not self._ensure_probe_ready():
                self.after(0, lambda: self._set_running_ui(False))
                return

            try:
                port = int(self._probe_port_var.get())
            except Exception:
                port = DEFAULT_PROBE_PORT

            cmd = [
                str(PYTHON_EXE), "-u", str(BRIDGE_SCRIPT),
                "--serial", serial,
                "--port", str(port),
                "--checkpoint", str(ckpt),
                "--device", self._device_var.get(),
                "--loop-matches", str(matches_count),
            ]
            if self._game_target_var.get() == GAME_NULLS:
                if getattr(self, "_nulls_backend", "") == "reader":
                    cmd.extend(["--probe", str(NULLS_READER_PATH), "--no-strict-gate"])
                else:
                    probe_nulls = self._nulls_probe_var.get().strip() or str(NULLS_PROBE_PATH)
                    cmd.extend(["--probe", probe_nulls, "--no-strict-gate"])
            mode_choice = self._mode_var.get()
            if mode_choice == "Hybrid":
                cmd.append("--hybrid")
            elif mode_choice == "Stochastic":
                cmd.append("--stochastic")
            if not self._rich_var.get():
                cmd.append("--no-rich")
            if self._safe_sem_var.get():
                cmd.append("--allow-unknown-semantics")
            if self._auto_play_var.get():
                cmd.append("--auto-ui")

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
        if line.startswith("AI_VIZ = "):
            try:
                payload = json.loads(line.split("=", 1)[1].strip())
                self._neural_state["active"] = True
                self._neural_state["act_prob"] = max(0.0, min(1.0, float(payload.get("act_prob", 0.0))))
                chosen = payload.get("chosen_slot")
                self._neural_state["chosen_slot"] = chosen
                if chosen is not None:
                    self._neural_state["chosen_flash"] = 1.0
                self._neural_state["elixir"] = float(payload.get("elixir", 0.0))
                slots = payload.get("slots")
                if isinstance(slots, list) and len(slots) == 4:
                    self._neural_state["slots"] = slots
            except Exception:
                pass
            return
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
        if "AI side =" in line or "probe attested" in line or "IA = camp" in line or "sonde attestee" in line:
            self._log(line, "ok")
        elif "Played" in line or "PLAY_CARD" in line:
            self._log(line, "play")
        elif "STOP" in line or "ARRET" in line or "Traceback" in line or "Error" in line:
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
