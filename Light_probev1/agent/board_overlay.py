"""Board overlay: draws a box and the name of every unit on the battlefield over the MuMu window.

Read-only and Windows-side only: it reads overlay_board.json (written by light_bridge.py while
overlay.flag exists) and draws on a transparent, click-through window placed over MuMu's game
view. It never touches the game or the emulator.

Run: python board_overlay.py   (started/stopped by the Light AI app switch "Show unit names")
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as W
import json
import re
import sys
import time
import tkinter as tk
from pathlib import Path

HERE = Path(__file__).resolve().parent
BOARD_FILE = HERE / "overlay_board.json"
FLAG_FILE = HERE / "overlay.flag"
PROFILES = HERE / "geometry_profiles.json"

KEY = "#ff00fe"          # transparent colour key
ENEMY = "#ff4040"
MINE = "#3d8bff"
STALE_S = 2.0            # no fresh board for this long -> draw nothing
REFRESH_MS = 33          # ~30 images/s : les cadres avancent entre deux lectures
MAX_AHEAD_TICKS = 10     # on ne predit pas plus de 0,5 s en avant
MAX_SPEED = 150.0        # unites/tick ; au-dela = apparition ou teleportation, pas un deplacement

user32 = ctypes.windll.user32
GWL_EXSTYLE = -20
WS_EX_LAYERED, WS_EX_TRANSPARENT = 0x80000, 0x20
WS_EX_TOOLWINDOW, WS_EX_NOACTIVATE = 0x80, 0x08000000
_ENUM = ctypes.WINFUNCTYPE(ctypes.c_bool, W.HWND, W.LPARAM)


def _class(h) -> str:
    b = ctypes.create_unicode_buffer(256)
    user32.GetClassNameW(h, b, 256)
    return b.value


def _rect(h) -> tuple[int, int, int, int]:
    r = W.RECT()
    user32.GetWindowRect(h, ctypes.byref(r))
    return r.left, r.top, r.right - r.left, r.bottom - r.top


def find_game_view():
    """MuMu draws the game in a child window of class 'nemuwin' ('nemudisplay')."""
    found = []

    def child(h, _):
        if _class(h) == "nemuwin" and user32.IsWindowVisible(h):
            found.append(h)
        return True

    def top(h, _):
        if user32.IsWindowVisible(h) and not user32.IsIconic(h):
            user32.EnumChildWindows(h, _ENUM(child), 0)
        return True

    user32.EnumWindows(_ENUM(top), 0)
    best = None
    for h in found:
        x, y, w, hh = _rect(h)
        if w > 50 and hh > 50 and (best is None or w * hh > best[2] * best[3]):
            best = (x, y, w, hh)
    return best


def load_geometry() -> dict:
    try:
        data = json.loads(PROFILES.read_text("utf-8"))
        return data["profiles"][data.get("default", "900x2000")]
    except Exception:
        return {"width": 900, "height": 2000, "arena_top": 226, "arena_bottom": 1490,
                "arena_left": 40, "arena_right": 860}


def pretty(name: str) -> str:
    name = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(name or "?")).replace("_", " ")
    return name.strip() or "?"


class Overlay:
    def __init__(self) -> None:
        self.geo = load_geometry()
        self.root = tk.Tk()
        self.root.title("Light AI board overlay")
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=KEY)
        self.root.attributes("-transparentcolor", KEY)
        self.canvas = tk.Canvas(self.root, bg=KEY, highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)
        self.root.geometry("10x10+0+0")
        self.root.update_idletasks()
        self._click_through()
        self.view = None
        self.last_view_check = 0.0
        self.board_mtime = 0.0
        self.board = None
        self.last_tick = None
        self.track: dict[int, tuple[int, float, float]] = {}   # id -> (tick, x, y) de la lecture precedente
        self.vel: dict[int, tuple[float, float]] = {}          # id -> vitesse lissee (unites/tick)
        self.root.after(50, self.tick)

    def _click_through(self) -> None:
        hwnd = user32.GetParent(self.root.winfo_id()) or self.root.winfo_id()
        style = user32.GetWindowLongW(hwnd, GWL_EXSTYLE)
        user32.SetWindowLongW(hwnd, GWL_EXSTYLE,
                              style | WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_TOOLWINDOW | WS_EX_NOACTIVATE)

    def to_screen(self, x: float, y: float, owner: int) -> tuple[float, float]:
        """World units (x 0..18000, y 0..32000) -> pixel inside MuMu's game view.
        Same convention as light_bridge.Geometry.arena_point: side 0 sees x and y mirrored."""
        g = self.geo
        if owner == 0:
            fx, fy = (18000.0 - x) / 18000.0, (32000.0 - y) / 32000.0
        else:
            fx, fy = x / 18000.0, y / 32000.0
        dx = g["arena_left"] + fx * (g["arena_right"] - g["arena_left"])
        dy = g["arena_top"] + fy * (g["arena_bottom"] - g["arena_top"])
        vx, vy, vw, vh = self.view
        return dx * vw / g["width"], dy * vh / g["height"]

    def read_board(self):
        try:
            m = BOARD_FILE.stat().st_mtime
        except OSError:
            return None
        if m != self.board_mtime:
            try:
                self.board = json.loads(BOARD_FILE.read_text("utf-8"))
                self.board_mtime = m
                self._update_velocities(self.board)
            except Exception:
                pass
        if self.board is None or time.time() - float(self.board.get("t", 0)) > STALE_S:
            return None
        return self.board

    def _update_velocities(self, board: dict) -> None:
        """Vitesse de chaque unite a partir de deux lectures successives (meme identifiant)."""
        tick = board.get("tick")
        if tick is None or tick == self.last_tick:
            return
        tick = int(tick)
        if self.last_tick is not None and tick < self.last_tick:   # nouvelle partie
            self.track.clear()
            self.vel.clear()
        self.last_tick = tick
        seen = set()
        for u in board.get("units", ()):
            uid = u.get("id")
            if uid is None:
                continue
            uid = int(uid)
            seen.add(uid)
            x, y = float(u["x"]), float(u["y"])
            prev = self.track.get(uid)
            if prev is not None and tick > prev[0]:
                dt = tick - prev[0]
                vx, vy = (x - prev[1]) / dt, (y - prev[2]) / dt
                if (vx * vx + vy * vy) ** 0.5 > MAX_SPEED:
                    self.vel[uid] = (0.0, 0.0)   # saut : on repart de zero, sans melanger
                else:
                    ox, oy = self.vel.get(uid, (vx, vy))
                    self.vel[uid] = (0.5 * ox + 0.5 * vx, 0.5 * oy + 0.5 * vy)
            self.track[uid] = (tick, x, y)
        for uid in list(self.track):
            if uid not in seen:
                self.track.pop(uid, None)
                self.vel.pop(uid, None)

    def predicted(self, u: dict, board: dict) -> tuple[float, float]:
        """Position predite maintenant : derniere position lue + vitesse x temps ecoule."""
        x, y = float(u["x"]), float(u["y"])
        v = self.vel.get(int(u.get("id", -1)))
        if v is None:
            return x, y
        tick_s = float(board.get("tick_ms", 50)) / 1000.0
        ahead = min(MAX_AHEAD_TICKS, max(0.0, (time.time() - float(board.get("t", 0))) / tick_s))
        return x + v[0] * ahead, y + v[1] * ahead

    def tick(self) -> None:
        try:
            if not FLAG_FILE.exists():   # switched off in the app
                self.root.destroy()
                return
            now = time.monotonic()
            if self.view is None or now - self.last_view_check > 0.5:
                self.last_view_check = now
                view = find_game_view()
                if view != self.view:
                    self.view = view
                    if view:
                        x, y, w, h = view
                        self.root.geometry(f"{w}x{h}+{x}+{y}")
                        self.root.deiconify()
                    else:
                        self.root.withdraw()
            self.draw()
        except Exception as err:  # never crash the overlay on one bad frame
            print(f"overlay: {err}", file=sys.stderr, flush=True)
        self.root.after(REFRESH_MS, self.tick)

    def draw(self) -> None:
        c = self.canvas
        c.delete("all")
        if not self.view:
            return
        board = self.read_board()
        if not board:
            return
        owner = int(board.get("owner", 0))
        vw = self.view[2]
        scale = vw / 450.0
        half = max(7, int(14 * scale))
        font = ("Segoe UI", max(7, int(8 * scale)), "bold")
        for u in board.get("units", ()):
            try:
                px, py = self.predicted(u, board)
                sx, sy = self.to_screen(px, py, owner)
            except Exception:
                continue
            col = ENEMY if u.get("enemy") else MINE
            c.create_rectangle(sx - half, sy - half, sx + half, sy + half, outline=col, width=2)
            raw_name = u.get("name")
            if raw_name and str(raw_name).lower() not in ("troop", "building", "unit", "?"):
                tid = c.create_text(sx, sy - half - 2, text=pretty(raw_name), fill="white", font=font, anchor="s")
                x0, y0, x1, y1 = c.bbox(tid)
                bg = c.create_rectangle(x0 - 3, y0 - 1, x1 + 3, y1 + 1, fill="#141414", outline=col)
                c.tag_lower(bg, tid)
            hp, mhp = u.get("hp"), u.get("mhp")
            if hp is not None and mhp:
                frac = max(0.0, min(1.0, float(hp) / float(mhp)))
                c.create_rectangle(sx - half, sy + half + 2, sx - half + 2 * half * frac, sy + half + 5,
                                   fill=col, outline="")


def main() -> int:
    if not FLAG_FILE.exists():
        FLAG_FILE.write_text("on", "utf-8")
    Overlay().root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
