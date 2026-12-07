#!/usr/bin/env python3
"""Windows GUI to control the Clash Royale AI (SONDELIGHT).

Features:
- Select .pt model from modele/
- "+ Add model (.pt)" button (copies to modele/) and "Models folder"
- Automatic probe setup on MuMu (adb forward + cr_reader + attest)
- Start / Stop light_bridge.py with live logs and Wins / Losses counter
"""
from __future__ import annotations

import json
import os
import queue
import shutil
import socket
import subprocess
import sys
import threading
import time
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

AGENT_DIR = Path(__file__).resolve().parent
SONDE_DIR = AGENT_DIR.parent
MODELE_DIR = SONDE_DIR / "modele"
RUNS_DIR = AGENT_DIR / "runs"
BRIDGE_SCRIPT = AGENT_DIR / "light_bridge.py"

_LOCAL_VENV_PY = SONDE_DIR / ".venv" / "Scripts" / "python.exe"
PYTHON_EXE = _LOCAL_VENV_PY if _LOCAL_VENV_PY.exists() else Path(sys.executable)
FIRSTLIGHT_ROOT = str(SONDE_DIR)
ADB_EXE = SONDE_DIR / "outils" / "adb" / "adb.exe"
ADB_SERIAL = "127.0.0.1:16384"
PROBE_HOST = "127.0.0.1"
PROBE_PORT = 26789

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

# Palette sombre moderne — Light AI (Cyan & Or)
BG_DARK = "#090d16"
BG_CARD = "#111827"
BG_CARD_ALT = "#162033"
BG_INPUT = "#1c273d"
BG_INPUT_HOVER = "#263552"
BG_LOG = "#070a11"
FG_TEXT = "#f1f5f9"
FG_MUTED = "#94a3b8"
ACCENT_BLUE = "#38bdf8"
ACCENT_BLUE_HOVER = "#0ea5e9"
ACCENT_GOLD = "#facc15"
ACCENT_GREEN = "#22c55e"
ACCENT_GREEN_HOVER = "#16a34a"
ACCENT_RED = "#ef4444"
ACCENT_RED_HOVER = "#dc2626"
ACCENT_AMBER = "#f59e0b"
BORDER = "#1f2d47"


def probe_attest_ok(timeout: float = 1.5) -> tuple[bool, str]:
    """Teste si la sonde repond `ok: true` a `attest` sur 127.0.0.1:26789."""
    try:
        with socket.create_connection((PROBE_HOST, PROBE_PORT), timeout=timeout) as sock:
            sock.sendall(b"attest\n")
            data = b""
            while not data.endswith(b"\n"):
                chunk = sock.recv(65536)
                if not chunk:
                    break
                data += chunk
        payload = json.loads(data.decode("utf-8", errors="replace"))
        if payload.get("ok"):
            att = payload.get("attestation") or payload
            build_id = str(att.get("libg_build_id") or att.get("libgBuildId") or "ok")[:12]
            return True, build_id
        return False, str(payload.get("error") or "refus")
    except Exception:
        return False, "hors ligne"


def _adb_get_state(serial: str) -> bool:
    try:
        proc = subprocess.run(
            [str(ADB_EXE), "-s", serial, "get-state"],
            capture_output=True, text=True, timeout=2,
            creationflags=CREATE_NO_WINDOW,
        )
        return proc.returncode == 0 and "device" in (proc.stdout or "")
    except Exception:
        return False


def adb_connected() -> bool:
    """Verifie que l'emulateur MuMu repond via ADB (auto-detecte 16384/16385/...)."""
    global ADB_SERIAL
    if not ADB_EXE.is_file():
        return False
    try:
        if _adb_get_state(ADB_SERIAL):
            return True
        # Verifie s'il y a deja un appareil connecte dans `adb devices`
        devs = subprocess.run(
            [str(ADB_EXE), "devices"],
            capture_output=True, text=True, timeout=3,
            creationflags=CREATE_NO_WINDOW,
        )
        for line in (devs.stdout or "").splitlines()[1:]:
            parts = line.split()
            if len(parts) >= 2 and parts[1] == "device":
                ADB_SERIAL = parts[0]
                return True
        # Sinon essaie les ports MuMu courants
        for candidate in ("127.0.0.1:16384", "127.0.0.1:16385", "127.0.0.1:16416", "127.0.0.1:16448", "127.0.0.1:5555"):
            subprocess.run(
                [str(ADB_EXE), "connect", candidate],
                capture_output=True, text=True, timeout=3,
                creationflags=CREATE_NO_WINDOW,
            )
            if _adb_get_state(candidate):
                ADB_SERIAL = candidate
                return True
        return False
    except Exception:
        return False


class LightLauncherApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title("LIGHT AI — Clash Royale")
        self.geometry("900x740")
        self.minsize(780, 640)
        self.configure(bg=BG_DARK)

        self._log_queue: queue.Queue[tuple[str, str]] = queue.Queue()
        self._ai_proc: subprocess.Popen | None = None
        self._busy_probe = False
        self._wins = 0
        self._losses = 0
        self._model_map: dict[str, Path] = {}

        self._configure_styles()
        self._build_ui()
        self._refresh_models()

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(150, self._drain_log_queue)
        self.after(400, self._poll_status_async)

    def _configure_styles(self) -> None:
        style = ttk.Style(self)
        style.theme_use("clam")
        style.configure("TCombobox", fieldbackground=BG_INPUT, background=BG_INPUT,
                        foreground=FG_TEXT, arrowcolor=FG_TEXT, bordercolor=BORDER)
        style.map("TCombobox", fieldbackground=[("readonly", BG_INPUT)],
                  foreground=[("readonly", FG_TEXT)],
                  selectbackground=[("readonly", BG_INPUT)],
                  selectforeground=[("readonly", FG_TEXT)])

    def _make_btn(
        self, parent: tk.Widget, text: str, command, *,
        bg: str = BG_INPUT, hover_bg: str | None = None, fg: str = FG_TEXT,
        font=("Segoe UI", 10, "bold"), padx: int = 14, pady: int = 8,
    ) -> tk.Button:
        hbg = hover_bg or (BG_INPUT_HOVER if bg == BG_INPUT else bg)
        btn = tk.Button(
            parent, text=text, command=command,
            bg=bg, fg=fg, activebackground=hbg, activeforeground=fg,
            relief=tk.FLAT, bd=0, cursor="hand2", font=font,
            padx=padx, pady=pady,
        )
        btn.bind("<Enter>", lambda _e: btn.cget("state") != tk.DISABLED and btn.config(bg=hbg))
        btn.bind("<Leave>", lambda _e: btn.cget("state") != tk.DISABLED and btn.config(bg=bg))
        return btn

    def _clear_logs(self) -> None:
        self._txt_log.config(state=tk.NORMAL)
        self._txt_log.delete("1.0", tk.END)
        self._txt_log.config(state=tk.DISABLED)

    def _build_ui(self) -> None:
        # ---- Top accent bar ----
        tk.Frame(self, bg=ACCENT_BLUE, height=3).pack(fill=tk.X)

        # ---- Header ----
        header = tk.Frame(self, bg=BG_DARK, padx=20, pady=16)
        header.pack(fill=tk.X)

        title_box = tk.Frame(header, bg=BG_DARK)
        title_box.pack(side=tk.LEFT)

        brand_row = tk.Frame(title_box, bg=BG_DARK)
        brand_row.pack(anchor="w")
        tk.Label(brand_row, text="⚡ LIGHT AI", font=("Segoe UI", 19, "bold"),
                 bg=BG_DARK, fg=ACCENT_BLUE).pack(side=tk.LEFT)
        tk.Label(brand_row, text="  CLASH ROYALE", font=("Segoe UI", 11, "bold"),
                 bg=BG_DARK, fg=ACCENT_GOLD, pady=4).pack(side=tk.LEFT, padx=(6, 0))
        tk.Label(title_box, text="x86_64 Probe • Evo & Heroes • 100% Rich Observation • CUDA GPU",
                 font=("Segoe UI", 9), bg=BG_DARK, fg=FG_MUTED).pack(anchor="w", pady=(2, 0))

        pills = tk.Frame(header, bg=BG_DARK)
        pills.pack(side=tk.RIGHT)
        self._lbl_mumu = tk.Label(pills, text="● MuMu: ...", font=("Segoe UI", 9, "bold"),
                                  bg=BG_CARD, fg=FG_MUTED, padx=11, pady=6,
                                  highlightbackground=BORDER, highlightthickness=1)
        self._lbl_mumu.pack(side=tk.LEFT, padx=4)
        self._lbl_probe = tk.Label(pills, text="● Probe: ...", font=("Segoe UI", 9, "bold"),
                                   bg=BG_CARD, fg=FG_MUTED, padx=11, pady=6,
                                   highlightbackground=BORDER, highlightthickness=1)
        self._lbl_probe.pack(side=tk.LEFT, padx=4)
        self._lbl_ai = tk.Label(pills, text="● AI: Stopped", font=("Segoe UI", 9, "bold"),
                                bg=BG_CARD, fg=FG_MUTED, padx=11, pady=6,
                                highlightbackground=BORDER, highlightthickness=1)
        self._lbl_ai.pack(side=tk.LEFT, padx=4)

        # ---- Card 1: Model ----
        card_model = tk.Frame(self, bg=BG_CARD, padx=16, pady=14,
                              highlightbackground=BORDER, highlightthickness=1)
        card_model.pack(fill=tk.X, padx=20, pady=(0, 10))

        tk.Label(card_model, text="AI MODEL (.pt)", font=("Segoe UI", 9, "bold"),
                 bg=BG_CARD, fg=ACCENT_BLUE).pack(anchor="w", pady=(0, 8))

        row_m = tk.Frame(card_model, bg=BG_CARD)
        row_m.pack(fill=tk.X)

        self._model_var = tk.StringVar()
        self._combo_model = ttk.Combobox(row_m, textvariable=self._model_var,
                                         state="readonly", font=("Segoe UI", 10))
        self._combo_model.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))

        self._make_btn(row_m, "+ Add model", self._add_model,
                       bg=ACCENT_BLUE, hover_bg=ACCENT_BLUE_HOVER, fg="#04121f",
                       padx=14, pady=6).pack(side=tk.LEFT, padx=(0, 6))
        self._make_btn(row_m, "Models folder", self._open_models_folder,
                       bg=BG_INPUT, padx=10, pady=6).pack(side=tk.LEFT, padx=(0, 6))
        self._make_btn(row_m, "↻", self._refresh_models,
                       bg=BG_INPUT, padx=10, pady=6).pack(side=tk.LEFT)

        # ---- Card 2: Options ----
        card_opt = tk.Frame(self, bg=BG_CARD, padx=16, pady=14,
                            highlightbackground=BORDER, highlightthickness=1)
        card_opt.pack(fill=tk.X, padx=20, pady=(0, 12))

        tk.Label(card_opt, text="SESSION SETTINGS", font=("Segoe UI", 9, "bold"),
                 bg=BG_CARD, fg=ACCENT_BLUE).pack(anchor="w", pady=(0, 8))

        row_o = tk.Frame(card_opt, bg=BG_CARD)
        row_o.pack(fill=tk.X)

        tk.Label(row_o, text="Matches:", bg=BG_CARD, fg=FG_TEXT,
                 font=("Segoe UI", 10)).pack(side=tk.LEFT, padx=(0, 4))
        self._matches_var = tk.IntVar(value=10)
        tk.Spinbox(row_o, from_=1, to=100, textvariable=self._matches_var, width=4,
                   bg=BG_INPUT, fg=FG_TEXT, buttonbackground=BG_INPUT,
                   insertbackground=FG_TEXT, relief=tk.FLAT, font=("Segoe UI", 10)).pack(side=tk.LEFT, padx=(0, 16))

        tk.Label(row_o, text="Device:", bg=BG_CARD, fg=FG_TEXT,
                 font=("Segoe UI", 10)).pack(side=tk.LEFT, padx=(0, 4))
        self._device_var = tk.StringVar(value="auto")
        ttk.Combobox(row_o, textvariable=self._device_var, values=("auto", "cuda", "cpu"),
                     state="readonly", width=7, font=("Segoe UI", 10)).pack(side=tk.LEFT, padx=(0, 16))

        tk.Label(row_o, text="Mode:", bg=BG_CARD, fg=FG_TEXT,
                 font=("Segoe UI", 10)).pack(side=tk.LEFT, padx=(0, 4))
        self._mode_var = tk.StringVar(value="Hybrid")
        ttk.Combobox(row_o, textvariable=self._mode_var,
                     values=("Hybrid", "Deterministic", "Stochastic"),
                     state="readonly", width=12, font=("Segoe UI", 10)).pack(side=tk.LEFT, padx=(0, 14))

        self._rich_var = tk.BooleanVar(value=True)
        tk.Checkbutton(row_o, text="Rich observation", variable=self._rich_var,
                       bg=BG_CARD, fg=FG_TEXT, selectcolor=BG_INPUT,
                       activebackground=BG_CARD, activeforeground=FG_TEXT,
                       font=("Segoe UI", 10)).pack(side=tk.LEFT, padx=(0, 12))

        self._safe_sem_var = tk.BooleanVar(value=True)
        tk.Checkbutton(row_o, text="Safe mode", variable=self._safe_sem_var,
                       bg=BG_CARD, fg=FG_TEXT, selectcolor=BG_INPUT,
                       activebackground=BG_CARD, activeforeground=FG_TEXT,
                       font=("Segoe UI", 10)).pack(side=tk.LEFT)

        # ---- Card 3: Action buttons ----
        row_act = tk.Frame(self, bg=BG_DARK, padx=20, pady=2)
        row_act.pack(fill=tk.X)

        self._btn_probe = self._make_btn(
            row_act, "⚡ Prepare probe (MuMu)", self._prepare_probe_clicked,
            bg=BG_INPUT, hover_bg=BG_INPUT_HOVER, fg=FG_TEXT,
            font=("Segoe UI", 10, "bold"), padx=14, pady=10,
        )
        self._btn_probe.pack(side=tk.LEFT, padx=(0, 8))

        self._btn_start = self._make_btn(
            row_act, "▶  Start Light AI", self._start_ai_clicked,
            bg=ACCENT_GREEN, hover_bg=ACCENT_GREEN_HOVER, fg="#052e16",
            font=("Segoe UI", 11, "bold"), padx=22, pady=10,
        )
        self._btn_start.pack(side=tk.LEFT, padx=(0, 8))

        self._btn_stop = self._make_btn(
            row_act, "■  Stop Light AI", self._stop_ai_clicked,
            bg=ACCENT_RED, hover_bg=ACCENT_RED_HOVER, fg="#ffffff",
            font=("Segoe UI", 10, "bold"), padx=14, pady=10,
        )
        self._btn_stop.pack(side=tk.LEFT, padx=(0, 8))
        self._btn_stop.config(state=tk.DISABLED)

        self._make_btn(
            row_act, "Runs folder", self._open_runs_folder,
            bg=BG_CARD, hover_bg=BG_INPUT, fg=FG_MUTED,
            font=("Segoe UI", 9, "bold"), padx=12, pady=10,
        ).pack(side=tk.RIGHT)

        # ---- KPI cards + Last match ----
        stats_wrap = tk.Frame(self, bg=BG_DARK, padx=20, pady=10)
        stats_wrap.pack(fill=tk.X)

        kpi_row = tk.Frame(stats_wrap, bg=BG_DARK)
        kpi_row.pack(fill=tk.X, pady=(0, 6))

        def _kpi(parent, title: str, color: str):
            box = tk.Frame(parent, bg=BG_CARD, padx=14, pady=8,
                           highlightbackground=BORDER, highlightthickness=1)
            box.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
            tk.Label(box, text=title, font=("Segoe UI", 8, "bold"),
                     bg=BG_CARD, fg=FG_MUTED).pack(anchor="w")
            val = tk.Label(box, text="0", font=("Segoe UI", 15, "bold"),
                           bg=BG_CARD, fg=color)
            val.pack(anchor="w")
            return val

        self._lbl_wins_val = _kpi(kpi_row, "WINS", ACCENT_GREEN)
        self._lbl_losses_val = _kpi(kpi_row, "LOSSES", ACCENT_RED)
        self._lbl_wr_val = _kpi(kpi_row, "WINRATE", ACCENT_BLUE)
        self._lbl_wr_val.master.pack_configure(padx=(0, 0))
        self._lbl_wr_val.config(text="—")

        last_bar = tk.Frame(stats_wrap, bg=BG_CARD_ALT, padx=12, pady=7,
                            highlightbackground=BORDER, highlightthickness=1)
        last_bar.pack(fill=tk.X)
        self._lbl_stats = tk.Label(
            last_bar, text="Last match: waiting...",
            font=("Segoe UI", 9, "bold"), bg=BG_CARD_ALT, fg=FG_MUTED,
        )
        self._lbl_stats.pack(anchor="w")

        # ---- Log console ----
        log_frame = tk.Frame(self, bg=BG_LOG, highlightbackground=BORDER, highlightthickness=1)
        log_frame.pack(fill=tk.BOTH, expand=True, padx=20, pady=(0, 16))

        log_hdr = tk.Frame(log_frame, bg=BG_CARD, padx=10, pady=5)
        log_hdr.pack(fill=tk.X)
        tk.Label(log_hdr, text="LIVE LOG", font=("Segoe UI", 8, "bold"),
                 bg=BG_CARD, fg=FG_MUTED).pack(side=tk.LEFT)
        self._make_btn(log_hdr, "Clear", self._clear_logs,
                       bg=BG_INPUT, fg=FG_MUTED, font=("Segoe UI", 8, "bold"),
                       padx=8, pady=2).pack(side=tk.RIGHT)

        self._txt_log = tk.Text(
            log_frame, bg=BG_LOG, fg=FG_TEXT, insertbackground=FG_TEXT,
            font=("Consolas", 9), relief=tk.FLAT, wrap=tk.WORD, state=tk.DISABLED,
            padx=12, pady=8,
        )
        scroll = tk.Scrollbar(log_frame, command=self._txt_log.yview)
        self._txt_log.configure(yscrollcommand=scroll.set)
        scroll.pack(side=tk.RIGHT, fill=tk.Y)
        self._txt_log.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)

        self._txt_log.tag_configure("info", foreground="#38bdf8")
        self._txt_log.tag_configure("ok", foreground="#4ade80")
        self._txt_log.tag_configure("warn", foreground="#fbbf24")
        self._txt_log.tag_configure("err", foreground="#f87171")
        self._txt_log.tag_configure("raw", foreground=FG_TEXT)

        self._log("Light AI ready. Select a model and click '▶ Start Light AI'.", "info")

    # ---- Logging & statut ----
    def _log(self, text: str, tag: str = "raw") -> None:
        ts = time.strftime("%H:%M:%S")
        self._log_queue.put((f"[{ts}] {text}\n", tag))

    def _drain_log_queue(self) -> None:
        try:
            while True:
                msg, tag = self._log_queue.get_nowait()
                self._txt_log.config(state=tk.NORMAL)
                self._txt_log.insert(tk.END, msg, tag)
                self._txt_log.see(tk.END)
                self._txt_log.config(state=tk.DISABLED)
        except queue.Empty:
            pass
        self.after(120, self._drain_log_queue)

    def _poll_status_async(self) -> None:
        def _worker() -> None:
            mumu_ok = adb_connected()
            probe_ok, probe_info = probe_attest_ok(timeout=1.0) if mumu_ok else (False, "MuMu offline")
            ai_alive = self._ai_proc is not None and self._ai_proc.poll() is None

            def _apply() -> None:
                self._lbl_mumu.config(
                    text="● MuMu: OK" if mumu_ok else "● MuMu: Offline",
                    fg=ACCENT_GREEN if mumu_ok else ACCENT_RED,
                )
                self._lbl_probe.config(
                    text=f"● Probe: Ready ({probe_info})" if probe_ok else f"● Probe: {probe_info}",
                    fg=ACCENT_GREEN if probe_ok else ACCENT_AMBER,
                )
                self._lbl_ai.config(
                    text="● AI: Running" if ai_alive else "● AI: Stopped",
                    fg=ACCENT_GREEN if ai_alive else FG_MUTED,
                )
                self.after(3000, self._poll_status_async)

            try:
                self.after(0, _apply)
            except tk.TclError:
                pass

        threading.Thread(target=_worker, daemon=True).start()

    # ---- Gestion des modeles ----
    def _refresh_models(self, select_name: str | None = None) -> None:
        MODELE_DIR.mkdir(parents=True, exist_ok=True)
        files = sorted(MODELE_DIR.glob("*.pt"), key=lambda p: p.name.lower())
        self._model_map.clear()
        labels: list[str] = []
        for p in files:
            mb = p.stat().st_size / (1024 * 1024)
            label = f"{p.name}  ({mb:.1f} MB)"
            self._model_map[label] = p
            labels.append(label)
        self._combo_model["values"] = labels
        if not labels:
            self._model_var.set("")
            return
        target = select_name or "v7_upd_300.pt"
        for lbl in labels:
            if lbl.startswith(target):
                self._model_var.set(lbl)
                return
        self._model_var.set(labels[0])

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
            self._refresh_models(select_name=dst.name)
            self._log(f"Model added and selected: {dst.name}", "ok")
        except Exception as err:
            messagebox.showerror("Error", f"Unable to add model:\n{err}")

    def _open_models_folder(self) -> None:
        MODELE_DIR.mkdir(parents=True, exist_ok=True)
        os.startfile(str(MODELE_DIR))

    def _open_runs_folder(self) -> None:
        RUNS_DIR.mkdir(parents=True, exist_ok=True)
        os.startfile(str(RUNS_DIR))

    # ---- MuMu probe setup ----
    def _ensure_probe_ready(self) -> bool:
        """Verify `attest`, otherwise run adb forward + cr_reader + attest (up to 3 attempts)."""
        if not adb_connected():
            self._log("MuMu not detected on 127.0.0.1:16384. Launch MuMu emulator first.", "err")
            return False

        # Ensure port forwarding
        subprocess.run(
            [str(ADB_EXE), "-s", ADB_SERIAL, "forward", f"tcp:{PROBE_PORT}", f"tcp:{PROBE_PORT}"],
            capture_output=True, timeout=5, creationflags=CREATE_NO_WINDOW,
        )
        ok, info = probe_attest_ok(timeout=1.5)
        if ok:
            self._log(f"Probe already active and attested ({info}).", "ok")
            return True

        self._log("Probe not running — auto-starting cr_reader on MuMu...", "warn")
        local_reader = SONDE_DIR / "probe" / "out" / "cr_reader"
        if local_reader.is_file():
            subprocess.run(
                [str(ADB_EXE), "-s", ADB_SERIAL, "push", str(local_reader), "/data/local/tmp/cr_reader"],
                capture_output=True, timeout=10, creationflags=CREATE_NO_WINDOW,
            )

        for attempt in range(1, 4):
            self._log(f"Launching cr_reader (attempt {attempt}/3)...", "info")
            subprocess.run(
                [str(ADB_EXE), "-s", ADB_SERIAL, "shell",
                 "chmod 755 /data/local/tmp/cr_reader && "
                 "su 0 sh -c 'killall cr_reader 2>/dev/null || true; "
                 "nohup /data/local/tmp/cr_reader --port 26789 --probe /data/local/tmp/cr_reader "
                 ">/data/local/tmp/cr_reader_26789.log 2>&1 </dev/null &'"],
                capture_output=True, text=True, timeout=15, creationflags=CREATE_NO_WINDOW,
            )
            subprocess.run(
                [str(ADB_EXE), "-s", ADB_SERIAL, "forward", f"tcp:{PROBE_PORT}", f"tcp:{PROBE_PORT}"],
                capture_output=True, timeout=5, creationflags=CREATE_NO_WINDOW,
            )
            time.sleep(1.5)
            ok, info = probe_attest_ok(timeout=2.0)
            if ok:
                self._log(f"Probe ready and attested ({info})!", "ok")
                return True
            self._log(f"Attempt {attempt}/3 not ready, retrying...", "warn")

        self._log("Failed to attest cr_reader after 3 attempts. Make sure Clash Royale is open on MuMu.", "err")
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

    # ---- Start / Stop AI ----
    def _start_ai_clicked(self) -> None:
        if self._ai_proc is not None and self._ai_proc.poll() is None:
            self._log("AI is already running.", "warn")
            return
        label = self._model_var.get()
        ckpt = self._model_map.get(label)
        if ckpt is None or not ckpt.is_file():
            messagebox.showwarning("Missing model", "Select or add a valid .pt file.")
            return

        self._btn_start.config(state=tk.DISABLED)
        self._btn_stop.config(state=tk.NORMAL)

        def _worker() -> None:
            if not self._ensure_probe_ready():
                self.after(0, lambda: (
                    self._btn_start.config(state=tk.NORMAL),
                    self._btn_stop.config(state=tk.DISABLED),
                ))
                return

            cmd = [
                str(PYTHON_EXE), "-u", str(BRIDGE_SCRIPT),
                "--serial", ADB_SERIAL,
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

            self._log(f"Starting {ckpt.name} ({self._device_var.get()}, {self._matches_var.get()} matches)...", "ok")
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
                self._log(f"AI exited (code {rc}).", "info" if rc == 0 else "warn")
            except Exception as err:
                self._log(f"Failed to launch AI: {err}", "err")
            finally:
                self._ai_proc = None
                self.after(0, lambda: (
                    self._btn_start.config(state=tk.NORMAL),
                    self._btn_stop.config(state=tk.DISABLED),
                ))

        threading.Thread(target=_worker, daemon=True).start()

    def _handle_bridge_line(self, line: str) -> None:
        if line.startswith("{") and '"terminated"' in line:
            try:
                res = json.loads(line)
                won = res.get("won")
                if won is True:
                    self._wins += 1
                    tag, status = "ok", "WIN"
                elif won is False:
                    self._losses += 1
                    tag, status = "err", "LOSS"
                else:
                    tag, status = "info", "FINISHED"
                summary = (
                    f"{status} | plays {res.get('confirmed_plays')}/{res.get('plays')} | "
                    f"avg elixir {res.get('avg_elixir')} | rich {res.get('rich_frames')}/{res.get('total_frames')}"
                )
                self._log(f"Match finished → {summary}", tag)
                def _upd(s=summary) -> None:
                    total = self._wins + self._losses
                    wr = f"{(self._wins * 100.0 / total):.0f}%" if total > 0 else "—"
                    self._lbl_wins_val.config(text=str(self._wins))
                    self._lbl_losses_val.config(text=str(self._losses))
                    self._lbl_wr_val.config(text=wr)
                    self._lbl_stats.config(text=f"Last match: {s}", fg=FG_TEXT)
                self.after(0, _upd)
                return
            except Exception:
                pass
        if "IA = camp" in line or "sonde attestee" in line:
            self._log(line, "ok")
        elif "ARRET" in line or "Traceback" in line or "Error" in line:
            self._log(line, "err")
        elif "[rich fallback]" in line:
            self._log(line, "warn")
        else:
            self._log(line, "raw")

    def _stop_ai_clicked(self) -> None:
        proc = self._ai_proc
        if proc is not None and proc.poll() is None:
            self._log("Arrêt de l'IA demandé...", "warn")
            try:
                proc.terminate()
            except Exception:
                pass

    def _on_close(self) -> None:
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
