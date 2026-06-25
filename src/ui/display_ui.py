#!/usr/bin/env python3
"""
display_ui.py
=============
Touchscreen HMI for the IIoT HLS Traceability Agent.

Built with Python's standard tkinter library for compatibility with
Raspberry Pi OS without additional install overhead.

Layout:
  ┌─────────────────────────────────────┐
  │   LEAR Corporation  |  WS-01        │  ← Header bar
  ├─────────────────────────────────────┤
  │   Operator: FATIMA ZAHRA BENALI     │  ← Operator info
  │   Shift: Morning  |  09:12 — Now    │
  ├─────────────────────────────────────┤
  │   Assignment: Harness HN-4472       │  ← Current assignment
  │   Zone: Line A – Board 3            │
  ├─────────────────────────────────────┤
  │   Cycle Count: 14 / 20 target       │  ← Cycle progress
  │   [████████████░░░░░░░░]  70%       │
  ├─────────────────────────────────────┤
  │   ● SYNCED  |  Pending: 0 records   │  ← Sync status
  ├─────────────────────────────────────┤
  │   [ Manual Serial Entry  ]  [SCAN]  │  ← Manual input fallback
  └─────────────────────────────────────┘

Author: Anass Krim — LEAR Corporation Internship 2025
"""

import logging
import queue
import threading
import tkinter as tk
from datetime import datetime, timezone
from tkinter import font as tkfont
from tkinter import ttk
from typing import Callable, Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Colour palette (industrial dark theme)
# ---------------------------------------------------------------------------

COLORS = {
    "bg_dark":      "#1A1A2E",
    "bg_panel":     "#16213E",
    "bg_header":    "#0F3460",
    "accent_blue":  "#1A73E8",
    "accent_green": "#00C853",
    "accent_yellow":"#FFD600",
    "accent_red":   "#D50000",
    "text_primary": "#FFFFFF",
    "text_secondary":"#B0BEC5",
    "text_dim":     "#546E7A",
    "border":       "#263238",
}

STATE_COLORS = {
    "IDLE":           COLORS["text_dim"],
    "AUTHENTICATING": COLORS["accent_yellow"],
    "ACTIVE":         COLORS["accent_green"],
    "IN_CYCLE":       COLORS["accent_blue"],
    "ALERT":          COLORS["accent_red"],
    "OFFLINE":        COLORS["accent_yellow"],
    "SHUTDOWN":       COLORS["accent_red"],
}

# ---------------------------------------------------------------------------
# TraceabilityHMI
# ---------------------------------------------------------------------------


class TraceabilityHMI:
    """
    Main Tkinter HMI window.

    Designed for a 7" 1024×600 touchscreen (landscape).
    All text is sized for readability with gloves (min 18pt).

    The agent pushes state updates via update_state(); the UI refreshes
    itself every 500ms using Tkinter's `after()` mechanism (thread-safe).
    """

    WINDOW_TITLE = "HLS Traceability — LEAR Corporation"
    WINDOW_WIDTH = 1024
    WINDOW_HEIGHT = 600
    REFRESH_INTERVAL_MS = 500  # UI refresh rate

    def __init__(self, scan_callback: Optional[Callable[[str], None]] = None):
        """
        Args:
            scan_callback: Called with scanned/typed serial when operator
                           uses the manual input field.
        """
        self.scan_callback = scan_callback

        # Shared state (written from agent thread, read in UI thread)
        self._lock = threading.Lock()
        self._state = "IDLE"
        self._operator: Optional[dict] = None
        self._assignment: Optional[dict] = None
        self._cycle_count: int = 0
        self._cycle_target: int = 20
        self._pending_count: int = 0
        self._current_cycle = None
        self._cycle_start_time: Optional[datetime] = None

        self.root = tk.Tk()
        self._setup_window()
        self._build_fonts()
        self._build_ui()
        self._schedule_refresh()

    # ------------------------------------------------------------------
    # Window & font setup
    # ------------------------------------------------------------------

    def _setup_window(self) -> None:
        self.root.title(self.WINDOW_TITLE)
        self.root.geometry(f"{self.WINDOW_WIDTH}x{self.WINDOW_HEIGHT}")
        self.root.configure(bg=COLORS["bg_dark"])
        self.root.resizable(False, False)
        # Remove window decorations for kiosk-mode on factory floor
        self.root.overrideredirect(True)

    def _build_fonts(self) -> None:
        self.font_header    = tkfont.Font(family="Helvetica", size=16, weight="bold")
        self.font_large     = tkfont.Font(family="Helvetica", size=22, weight="bold")
        self.font_medium    = tkfont.Font(family="Helvetica", size=16)
        self.font_medium_b  = tkfont.Font(family="Helvetica", size=16, weight="bold")
        self.font_small     = tkfont.Font(family="Helvetica", size=13)
        self.font_mono      = tkfont.Font(family="Courier", size=14)
        self.font_clock     = tkfont.Font(family="Helvetica", size=20, weight="bold")

    # ------------------------------------------------------------------
    # UI layout construction
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """Construct all UI panels and widgets."""
        self._build_header()
        self._build_operator_panel()
        self._build_assignment_panel()
        self._build_cycle_panel()
        self._build_status_bar()
        self._build_manual_input()

    def _build_header(self) -> None:
        """Top header bar: company logo area, workstation ID, live clock."""
        header = tk.Frame(self.root, bg=COLORS["bg_header"], height=60)
        header.pack(fill=tk.X, side=tk.TOP)
        header.pack_propagate(False)

        tk.Label(
            header, text="⚙ LEAR Corporation — HLS Traceability",
            font=self.font_header, bg=COLORS["bg_header"], fg=COLORS["text_primary"],
        ).pack(side=tk.LEFT, padx=20, pady=15)

        self.lbl_clock = tk.Label(
            header, text="--:--:--",
            font=self.font_clock, bg=COLORS["bg_header"], fg=COLORS["accent_blue"],
        )
        self.lbl_clock.pack(side=tk.RIGHT, padx=20)

        self.lbl_ws_id = tk.Label(
            header, text="WS-??",
            font=self.font_header, bg=COLORS["bg_header"], fg=COLORS["text_secondary"],
        )
        self.lbl_ws_id.pack(side=tk.RIGHT, padx=10)

    def _build_operator_panel(self) -> None:
        """Operator identity and shift information."""
        panel = tk.Frame(self.root, bg=COLORS["bg_panel"], pady=12, padx=20)
        panel.pack(fill=tk.X, padx=10, pady=(10, 5))

        tk.Label(
            panel, text="OPERATOR", font=self.font_small,
            bg=COLORS["bg_panel"], fg=COLORS["text_dim"],
        ).grid(row=0, column=0, sticky=tk.W)

        self.lbl_operator_name = tk.Label(
            panel, text="— Scan badge to log in —",
            font=self.font_large, bg=COLORS["bg_panel"], fg=COLORS["text_secondary"],
        )
        self.lbl_operator_name.grid(row=1, column=0, sticky=tk.W)

        tk.Label(
            panel, text="SHIFT", font=self.font_small,
            bg=COLORS["bg_panel"], fg=COLORS["text_dim"],
        ).grid(row=0, column=1, sticky=tk.W, padx=(80, 0))

        self.lbl_shift = tk.Label(
            panel, text="—",
            font=self.font_medium_b, bg=COLORS["bg_panel"], fg=COLORS["text_primary"],
        )
        self.lbl_shift.grid(row=1, column=1, sticky=tk.W, padx=(80, 0))

        self.lbl_state_badge = tk.Label(
            panel, text="● IDLE", font=self.font_medium_b,
            bg=COLORS["bg_panel"], fg=STATE_COLORS["IDLE"],
        )
        self.lbl_state_badge.grid(row=0, column=2, rowspan=2, sticky=tk.E, padx=(0, 10))
        panel.columnconfigure(2, weight=1)

    def _build_assignment_panel(self) -> None:
        """Current workstation assignment (harness model, zone, task)."""
        panel = tk.Frame(self.root, bg=COLORS["bg_dark"], pady=8, padx=20)
        panel.pack(fill=tk.X, padx=10, pady=2)

        tk.Label(
            panel, text="CURRENT ASSIGNMENT", font=self.font_small,
            bg=COLORS["bg_dark"], fg=COLORS["text_dim"],
        ).pack(anchor=tk.W)

        self.lbl_assignment = tk.Label(
            panel, text="No assignment loaded",
            font=self.font_medium, bg=COLORS["bg_dark"], fg=COLORS["text_secondary"],
        )
        self.lbl_assignment.pack(anchor=tk.W)

        self.lbl_zone = tk.Label(
            panel, text="",
            font=self.font_small, bg=COLORS["bg_dark"], fg=COLORS["text_dim"],
        )
        self.lbl_zone.pack(anchor=tk.W)

    def _build_cycle_panel(self) -> None:
        """Production cycle counter, progress bar, and elapsed timer."""
        panel = tk.Frame(self.root, bg=COLORS["bg_panel"], pady=12, padx=20)
        panel.pack(fill=tk.X, padx=10, pady=5)

        # Cycle count
        count_frame = tk.Frame(panel, bg=COLORS["bg_panel"])
        count_frame.pack(fill=tk.X)

        tk.Label(
            count_frame, text="CYCLES",
            font=self.font_small, bg=COLORS["bg_panel"], fg=COLORS["text_dim"],
        ).pack(side=tk.LEFT)

        self.lbl_cycle_count = tk.Label(
            count_frame, text="0 / 20",
            font=self.font_large, bg=COLORS["bg_panel"], fg=COLORS["accent_green"],
        )
        self.lbl_cycle_count.pack(side=tk.LEFT, padx=20)

        self.lbl_elapsed = tk.Label(
            count_frame, text="⏱ --:--",
            font=self.font_medium_b, bg=COLORS["bg_panel"], fg=COLORS["accent_blue"],
        )
        self.lbl_elapsed.pack(side=tk.RIGHT)

        # Progress bar
        self.progress_var = tk.DoubleVar(value=0)
        self.progress_bar = ttk.Progressbar(
            panel, variable=self.progress_var, maximum=100,
            mode="determinate", length=960,
        )
        self.progress_bar.pack(fill=tk.X, pady=(8, 0))

    def _build_status_bar(self) -> None:
        """Sync status and pending record count."""
        bar = tk.Frame(self.root, bg=COLORS["bg_dark"], pady=6, padx=20)
        bar.pack(fill=tk.X, padx=10, pady=2)

        self.lbl_sync_status = tk.Label(
            bar, text="● SYNCED  —  0 records pending",
            font=self.font_small, bg=COLORS["bg_dark"], fg=COLORS["accent_green"],
        )
        self.lbl_sync_status.pack(side=tk.LEFT)

    def _build_manual_input(self) -> None:
        """Manual serial number entry field (fallback when scanner fails)."""
        panel = tk.Frame(self.root, bg=COLORS["bg_header"], pady=10, padx=20)
        panel.pack(fill=tk.X, side=tk.BOTTOM)

        tk.Label(
            panel, text="Manual entry:",
            font=self.font_small, bg=COLORS["bg_header"], fg=COLORS["text_secondary"],
        ).pack(side=tk.LEFT)

        self.manual_entry_var = tk.StringVar()
        entry = tk.Entry(
            panel, textvariable=self.manual_entry_var,
            font=self.font_mono, width=30,
            bg=COLORS["bg_dark"], fg=COLORS["text_primary"],
            insertbackground=COLORS["text_primary"],
            relief=tk.FLAT, bd=5,
        )
        entry.pack(side=tk.LEFT, padx=10)
        entry.bind("<Return>", self._on_manual_submit)

        tk.Button(
            panel, text="SUBMIT",
            font=self.font_medium_b, bg=COLORS["accent_blue"],
            fg=COLORS["text_primary"], relief=tk.FLAT, padx=15,
            command=self._on_manual_submit,
        ).pack(side=tk.LEFT)

    # ------------------------------------------------------------------
    # State update (called from agent thread)
    # ------------------------------------------------------------------

    def update_state(
        self,
        state: str,
        operator: Optional[dict] = None,
        assignment: Optional[dict] = None,
        cycle_count: int = 0,
        pending_count: int = 0,
        current_cycle=None,
    ) -> None:
        """Thread-safe method to push new state from the agent."""
        with self._lock:
            self._state = state
            self._operator = operator
            self._assignment = assignment
            self._cycle_count = cycle_count
            self._pending_count = pending_count
            self._current_cycle = current_cycle

    # ------------------------------------------------------------------
    # Periodic refresh
    # ------------------------------------------------------------------

    def _schedule_refresh(self) -> None:
        self.root.after(self.REFRESH_INTERVAL_MS, self._refresh)

    def _refresh(self) -> None:
        """Read shared state and update all widgets."""
        with self._lock:
            state = self._state
            operator = self._operator
            assignment = self._assignment
            cycle_count = self._cycle_count
            pending_count = self._pending_count
            current_cycle = self._current_cycle

        # Clock
        self.lbl_clock.config(
            text=datetime.now().strftime("%H:%M:%S")
        )

        # State badge
        state_color = STATE_COLORS.get(state, COLORS["text_dim"])
        self.lbl_state_badge.config(text=f"● {state}", fg=state_color)

        # Operator info
        if operator:
            self.lbl_operator_name.config(
                text=operator.get("name", "—"), fg=COLORS["text_primary"]
            )
            self.lbl_shift.config(text=operator.get("shift", "—"))
        else:
            self.lbl_operator_name.config(
                text="— Scan badge to log in —", fg=COLORS["text_secondary"]
            )
            self.lbl_shift.config(text="—")

        # Assignment
        if assignment:
            self.lbl_assignment.config(
                text=f"Harness: {assignment.get('harness_model', '—')}",
                fg=COLORS["text_primary"],
            )
            self.lbl_zone.config(
                text=f"Zone: {assignment.get('zone', '—')}  |  Task: {assignment.get('task', '—')}"
            )
        else:
            self.lbl_assignment.config(
                text="No assignment loaded", fg=COLORS["text_secondary"]
            )

        # Cycle count and progress
        target = self._cycle_target
        self.lbl_cycle_count.config(text=f"{cycle_count} / {target}")
        progress = min(100, (cycle_count / target * 100)) if target > 0 else 0
        self.progress_var.set(progress)

        # Elapsed timer
        if current_cycle and hasattr(current_cycle, "start_time") and current_cycle.start_time:
            elapsed = (datetime.now(timezone.utc) - current_cycle.start_time).total_seconds()
            mins, secs = divmod(int(elapsed), 60)
            self.lbl_elapsed.config(text=f"⏱ {mins:02d}:{secs:02d}")
        else:
            self.lbl_elapsed.config(text="⏱ --:--")

        # Sync status
        if pending_count == 0:
            self.lbl_sync_status.config(
                text="● SYNCED  —  0 records pending", fg=COLORS["accent_green"]
            )
        else:
            self.lbl_sync_status.config(
                text=f"● OFFLINE BUFFER  —  {pending_count} record(s) pending sync",
                fg=COLORS["accent_yellow"],
            )

        self._schedule_refresh()

    # ------------------------------------------------------------------
    # Manual input
    # ------------------------------------------------------------------

    def _on_manual_submit(self, event=None) -> None:
        value = self.manual_entry_var.get().strip()
        if value and self.scan_callback:
            logger.info("Manual serial entry: %s", value)
            self.scan_callback(value)
        self.manual_entry_var.set("")

    # ------------------------------------------------------------------
    # Run
    # ------------------------------------------------------------------

    def run(self) -> None:
        """Start the Tkinter main loop (blocks until window is closed)."""
        logger.info("HMI display started")
        self.root.mainloop()
