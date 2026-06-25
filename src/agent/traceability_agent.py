#!/usr/bin/env python3
"""
traceability_agent.py
=====================
Main Traceability Agent for IIoT HLS Traceability Solution.

This agent runs on a Raspberry Pi 4 edge device at a single workstation
in an automotive wire harness assembly plant. It:
  - Authenticates operators via badge scan (USB HID barcode/RFID reader)
  - Polls the plant production system REST API for workstation assignments
  - Tracks production cycle start/end timestamps
  - Links harness serial numbers to operator + workstation + cycle time
  - Buffers data locally in SQLite when offline
  - Syncs data to the production API with exponential-backoff retry
  - Controls GPIO LEDs and buzzer for in-station feedback
  - Drives a Tkinter touchscreen HMI

Developed during internship at LEAR Corporation, 2025.
Author: Anass Krim
"""

import argparse
import logging
import os
import queue
import signal
import sys
import threading
import time
from datetime import datetime, timezone
from logging.handlers import RotatingFileHandler
from typing import Optional

import yaml

# Local modules (same package)
sys.path.insert(0, os.path.dirname(__file__))
from database import TraceabilityDatabase
from gpio_controller import GPIOController, LEDColor
from http_client import ProductionAPIClient

# ---------------------------------------------------------------------------
# Logging setup
# ---------------------------------------------------------------------------

LOG_FORMAT = "%(asctime)s [%(levelname)-8s] %(name)s — %(message)s"
DATE_FORMAT = "%Y-%m-%d %H:%M:%S"


def setup_logging(log_level: str = "INFO", log_file: Optional[str] = None) -> None:
    """Configure root logger with console and optional rotating file handler."""
    level = getattr(logging, log_level.upper(), logging.INFO)
    handlers = [logging.StreamHandler(sys.stdout)]
    if log_file:
        os.makedirs(os.path.dirname(log_file), exist_ok=True)
        handlers.append(
            RotatingFileHandler(
                log_file,
                maxBytes=5 * 1024 * 1024,  # 5 MB
                backupCount=5,
                encoding="utf-8",
            )
        )
    logging.basicConfig(level=level, format=LOG_FORMAT, datefmt=DATE_FORMAT, handlers=handlers)


logger = logging.getLogger("traceability_agent")


# ---------------------------------------------------------------------------
# Agent states
# ---------------------------------------------------------------------------

class AgentState:
    IDLE = "IDLE"
    AUTHENTICATING = "AUTHENTICATING"
    ACTIVE = "ACTIVE"
    IN_CYCLE = "IN_CYCLE"
    ALERT = "ALERT"
    OFFLINE = "OFFLINE"
    SHUTDOWN = "SHUTDOWN"


# ---------------------------------------------------------------------------
# Production Cycle record
# ---------------------------------------------------------------------------

class ProductionCycle:
    """Represents a single wire-harness assembly production cycle."""

    def __init__(
        self,
        workstation_id: str,
        operator_id: str,
        operator_name: str,
        shift: str,
    ):
        self.workstation_id = workstation_id
        self.operator_id = operator_id
        self.operator_name = operator_name
        self.shift = shift
        self.serial_number: Optional[str] = None
        self.start_time: Optional[datetime] = None
        self.end_time: Optional[datetime] = None
        self.cycle_duration_seconds: Optional[float] = None
        self.takt_exceeded: bool = False

    def start(self) -> None:
        self.start_time = datetime.now(timezone.utc)
        logger.info(
            "Cycle started | WS=%s | Operator=%s | Start=%s",
            self.workstation_id,
            self.operator_id,
            self.start_time.isoformat(),
        )

    def complete(self, serial_number: str, takt_time_seconds: float) -> None:
        self.end_time = datetime.now(timezone.utc)
        self.serial_number = serial_number
        if self.start_time:
            delta = (self.end_time - self.start_time).total_seconds()
            self.cycle_duration_seconds = round(delta, 2)
            self.takt_exceeded = self.cycle_duration_seconds > takt_time_seconds
        logger.info(
            "Cycle complete | WS=%s | Serial=%s | Duration=%.1fs | TaktExceeded=%s",
            self.workstation_id,
            serial_number,
            self.cycle_duration_seconds or 0,
            self.takt_exceeded,
        )

    def to_dict(self) -> dict:
        return {
            "workstation_id": self.workstation_id,
            "operator_id": self.operator_id,
            "operator_name": self.operator_name,
            "shift": self.shift,
            "serial_number": self.serial_number,
            "start_time": self.start_time.isoformat() if self.start_time else None,
            "end_time": self.end_time.isoformat() if self.end_time else None,
            "cycle_duration_seconds": self.cycle_duration_seconds,
            "takt_exceeded": self.takt_exceeded,
        }


# ---------------------------------------------------------------------------
# Scanner input thread
# ---------------------------------------------------------------------------

class ScannerInputThread(threading.Thread):
    """
    Reads lines from stdin (simulating USB HID barcode scanner input).
    On real hardware the scanner appears as a keyboard device; stdin
    is redirected from the scanner's device file or a virtual terminal.
    Scanned codes are put into a thread-safe queue consumed by the agent.
    """

    def __init__(self, scan_queue: queue.Queue, stop_event: threading.Event):
        super().__init__(name="ScannerInputThread", daemon=True)
        self.scan_queue = scan_queue
        self.stop_event = stop_event

    def run(self) -> None:
        logger.info("Scanner input thread started — reading from stdin")
        while not self.stop_event.is_set():
            try:
                line = sys.stdin.readline()
                if line:
                    code = line.strip()
                    if code:
                        logger.debug("Scan received: %s", code)
                        self.scan_queue.put(code)
                else:
                    time.sleep(0.05)
            except EOFError:
                break
            except Exception as exc:
                logger.error("Scanner read error: %s", exc)
                time.sleep(1)


# ---------------------------------------------------------------------------
# Sync background thread
# ---------------------------------------------------------------------------

class SyncThread(threading.Thread):
    """
    Periodically flushes pending (unsynced) records from the local SQLite
    database to the remote production API. Implements exponential backoff
    when the API is unreachable.
    """

    def __init__(
        self,
        db: "TraceabilityDatabase",
        api: "ProductionAPIClient",
        sync_interval: int,
        stop_event: threading.Event,
    ):
        super().__init__(name="SyncThread", daemon=True)
        self.db = db
        self.api = api
        self.sync_interval = sync_interval
        self.stop_event = stop_event
        self.consecutive_failures = 0

    def run(self) -> None:
        logger.info("Sync thread started — interval=%ds", self.sync_interval)
        while not self.stop_event.is_set():
            self.stop_event.wait(self.sync_interval)
            if self.stop_event.is_set():
                break
            self._sync_pending()

    def _sync_pending(self) -> None:
        pending = self.db.get_pending_cycles()
        if not pending:
            return
        logger.info("Syncing %d pending record(s) to API", len(pending))
        synced_ids = []
        for record in pending:
            try:
                response = self.api.post_cycle(record["payload"])
                if response and response.get("status") in ("created", "ok"):
                    synced_ids.append(record["id"])
                    self.consecutive_failures = 0
            except Exception as exc:
                self.consecutive_failures += 1
                logger.warning(
                    "Sync failed for record %s: %s (failure #%d)",
                    record["id"],
                    exc,
                    self.consecutive_failures,
                )
                break  # Stop batch on first failure; retry next cycle
        if synced_ids:
            self.db.mark_cycles_synced(synced_ids)
            logger.info("Synced %d record(s) successfully", len(synced_ids))


# ---------------------------------------------------------------------------
# Polling thread
# ---------------------------------------------------------------------------

class AssignmentPollingThread(threading.Thread):
    """
    Polls the production API at a regular interval to retrieve the current
    workstation assignment (which operator should be at this station, what
    harness model is being produced, etc.).
    """

    def __init__(
        self,
        api: "ProductionAPIClient",
        workstation_id: str,
        polling_interval: int,
        assignment_callback,
        stop_event: threading.Event,
    ):
        super().__init__(name="AssignmentPollingThread", daemon=True)
        self.api = api
        self.workstation_id = workstation_id
        self.polling_interval = polling_interval
        self.assignment_callback = assignment_callback
        self.stop_event = stop_event

    def run(self) -> None:
        logger.info(
            "Assignment polling thread started — WS=%s interval=%ds",
            self.workstation_id,
            self.polling_interval,
        )
        while not self.stop_event.is_set():
            self._poll()
            self.stop_event.wait(self.polling_interval)

    def _poll(self) -> None:
        try:
            assignments = self.api.get_assignments()
            if assignments:
                ws_assignment = next(
                    (a for a in assignments if a["workstation_id"] == self.workstation_id),
                    None,
                )
                self.assignment_callback(ws_assignment)
        except Exception as exc:
            logger.warning("Assignment poll failed: %s", exc)


# ---------------------------------------------------------------------------
# Main TraceabilityAgent class
# ---------------------------------------------------------------------------

class TraceabilityAgent:
    """
    Core agent orchestrating all subsystems:
      - Scanner input  →  badge auth & serial capture
      - Assignment polling  →  workstation context
      - Cycle tracking  →  start/end timestamps
      - Database  →  local persistence & offline buffer
      - API client  →  remote sync
      - GPIO  →  LED/buzzer feedback
      - HMI  →  touchscreen display (runs in main thread via Tkinter)
    """

    def __init__(self, config: dict):
        self.config = config
        self.workstation_id: str = config["agent"]["workstation_id"]
        self.takt_time: float = float(config["agent"]["takt_time_seconds"])
        self.polling_interval: int = int(config["agent"]["polling_interval_seconds"])
        self.sync_interval: int = int(config["agent"].get("sync_interval_seconds", 30))

        self.state = AgentState.IDLE
        self.current_operator: Optional[dict] = None
        self.current_assignment: Optional[dict] = None
        self.current_cycle: Optional[ProductionCycle] = None
        self.cycle_count: int = 0
        self.session_start: Optional[datetime] = None

        self.scan_queue: queue.Queue = queue.Queue()
        self.stop_event = threading.Event()

        # Subsystem initialisation
        self.db = TraceabilityDatabase(config["database"]["path"])
        self.api = ProductionAPIClient(config["api"])
        self.gpio = GPIOController(config.get("gpio", {}))

        # UI reference (injected after Tkinter window is created)
        self.ui = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        """Start all background threads and enter the main event loop."""
        logger.info("=== Traceability Agent starting — WS=%s ===", self.workstation_id)
        self.db.initialise()
        self.gpio.set_led(LEDColor.YELLOW)  # Booting

        # Register signal handlers for graceful shutdown
        signal.signal(signal.SIGINT, self._signal_handler)
        signal.signal(signal.SIGTERM, self._signal_handler)

        # Launch background threads
        self._start_threads()

        self.gpio.set_led(LEDColor.GREEN)
        self._set_state(AgentState.IDLE)
        logger.info("Agent ready — waiting for badge scan")

        # Main event loop
        self._run_event_loop()

    def stop(self) -> None:
        """Signal all threads to stop and clean up resources."""
        logger.info("Shutting down traceability agent...")
        self._set_state(AgentState.SHUTDOWN)
        self.stop_event.set()
        self.gpio.set_led(LEDColor.RED)
        self.gpio.cleanup()
        self.db.close()
        logger.info("Agent stopped.")

    def _signal_handler(self, signum, frame) -> None:
        logger.info("Signal %d received — initiating shutdown", signum)
        self.stop()
        sys.exit(0)

    def _start_threads(self) -> None:
        self.scanner_thread = ScannerInputThread(self.scan_queue, self.stop_event)
        self.scanner_thread.start()

        self.sync_thread = SyncThread(
            self.db, self.api, self.sync_interval, self.stop_event
        )
        self.sync_thread.start()

        self.poll_thread = AssignmentPollingThread(
            self.api,
            self.workstation_id,
            self.polling_interval,
            self._on_assignment_update,
            self.stop_event,
        )
        self.poll_thread.start()

    # ------------------------------------------------------------------
    # Main event loop
    # ------------------------------------------------------------------

    def _run_event_loop(self) -> None:
        """Process scanner events and takt-time watchdog in a tight loop."""
        while not self.stop_event.is_set():
            # --- Process scan queue ---
            try:
                scanned_code = self.scan_queue.get(timeout=0.5)
                self._handle_scan(scanned_code)
            except queue.Empty:
                pass

            # --- Takt time watchdog ---
            if self.state == AgentState.IN_CYCLE and self.current_cycle:
                elapsed = (
                    datetime.now(timezone.utc) - self.current_cycle.start_time
                ).total_seconds()
                if elapsed > self.takt_time and self.state != AgentState.ALERT:
                    self._handle_takt_exceeded(elapsed)

            # --- Update HMI ---
            if self.ui:
                self._refresh_ui()

    # ------------------------------------------------------------------
    # Scan handling
    # ------------------------------------------------------------------

    def _handle_scan(self, code: str) -> None:
        """Route a scanned code based on current agent state."""
        logger.debug("Handling scan '%s' in state %s", code, self.state)

        if self.state == AgentState.IDLE:
            # Treat any scan as a badge authentication attempt
            self._authenticate_operator(code)

        elif self.state == AgentState.ACTIVE:
            # In ACTIVE state, a scan starts a new cycle
            self._start_cycle()

        elif self.state == AgentState.IN_CYCLE:
            # A scan completes the current cycle (harness serial number)
            self._complete_cycle(code)

        elif self.state == AgentState.ALERT:
            # Operator acknowledged alert; complete cycle with scanned serial
            self._set_state(AgentState.IN_CYCLE)
            self._complete_cycle(code)

    # ------------------------------------------------------------------
    # Operator authentication
    # ------------------------------------------------------------------

    def _authenticate_operator(self, badge_id: str) -> None:
        self._set_state(AgentState.AUTHENTICATING)
        self.gpio.set_led(LEDColor.YELLOW)
        logger.info("Authenticating badge: %s", badge_id)
        try:
            operator = self.api.get_operator(badge_id)
            if operator:
                self.current_operator = operator
                self.session_start = datetime.now(timezone.utc)
                self.cycle_count = 0
                self.db.create_operator_session(
                    badge_id, operator["name"], operator.get("shift", "—"), self.workstation_id
                )
                self._set_state(AgentState.ACTIVE)
                self.gpio.set_led(LEDColor.GREEN)
                logger.info(
                    "Operator authenticated: %s (%s)", operator["name"], badge_id
                )
            else:
                logger.warning("Unknown badge ID: %s", badge_id)
                self.gpio.buzz(pattern="error")
                self._set_state(AgentState.IDLE)
                self.gpio.set_led(LEDColor.RED)
                time.sleep(2)
                self.gpio.set_led(LEDColor.GREEN)
        except Exception as exc:
            logger.error("Authentication error: %s", exc)
            self._set_state(AgentState.IDLE)
            self.gpio.set_led(LEDColor.RED)

    # ------------------------------------------------------------------
    # Cycle management
    # ------------------------------------------------------------------

    def _start_cycle(self) -> None:
        if not self.current_operator:
            logger.error("Cannot start cycle — no operator authenticated")
            return
        self.current_cycle = ProductionCycle(
            workstation_id=self.workstation_id,
            operator_id=self.current_operator["badge_id"],
            operator_name=self.current_operator["name"],
            shift=self.current_operator.get("shift", "—"),
        )
        self.current_cycle.start()
        self._set_state(AgentState.IN_CYCLE)
        self.gpio.set_led(LEDColor.GREEN)

    def _complete_cycle(self, serial_number: str) -> None:
        if not self.current_cycle:
            logger.error("Cannot complete cycle — no cycle in progress")
            return
        self.current_cycle.complete(serial_number, self.takt_time)
        self.cycle_count += 1

        # Persist locally (always succeeds)
        record_id = self.db.insert_cycle(self.current_cycle.to_dict())

        # Attempt immediate API push
        try:
            response = self.api.post_cycle(self.current_cycle.to_dict())
            if response:
                self.db.mark_cycles_synced([record_id])
                self.gpio.set_led(LEDColor.GREEN)
                self.gpio.buzz(pattern="success")
                self._set_state(AgentState.ACTIVE)
            else:
                raise ValueError("Empty API response")
        except Exception as exc:
            logger.warning("Immediate sync failed (%s) — record buffered", exc)
            self.gpio.set_led(LEDColor.YELLOW)
            self._set_state(AgentState.OFFLINE)
            # Sync thread will retry; return to ACTIVE for next cycle
            threading.Timer(5.0, lambda: self._set_state(AgentState.ACTIVE)).start()

        self.current_cycle = None

    def _handle_takt_exceeded(self, elapsed: float) -> None:
        logger.warning(
            "TAKT EXCEEDED — WS=%s elapsed=%.1fs limit=%.1fs",
            self.workstation_id,
            elapsed,
            self.takt_time,
        )
        self._set_state(AgentState.ALERT)
        self.gpio.set_led(LEDColor.RED)
        self.gpio.buzz(pattern="alert")

    # ------------------------------------------------------------------
    # Callbacks & state management
    # ------------------------------------------------------------------

    def _on_assignment_update(self, assignment: Optional[dict]) -> None:
        self.current_assignment = assignment
        if assignment:
            logger.debug(
                "Assignment updated: %s → model=%s",
                self.workstation_id,
                assignment.get("harness_model", "—"),
            )

    def _set_state(self, new_state: str) -> None:
        if new_state != self.state:
            logger.info("State: %s → %s", self.state, new_state)
            self.state = new_state

    def _refresh_ui(self) -> None:
        """Push current state to the HMI (non-blocking)."""
        if self.ui and hasattr(self.ui, "update_state"):
            self.ui.update_state(
                state=self.state,
                operator=self.current_operator,
                assignment=self.current_assignment,
                cycle_count=self.cycle_count,
                pending_count=self.db.count_pending_cycles(),
                current_cycle=self.current_cycle,
            )


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def load_config(path: str) -> dict:
    """Load and return YAML configuration from the given path."""
    with open(path, "r", encoding="utf-8") as f:
        cfg = yaml.safe_load(f)
    logger.debug("Configuration loaded from: %s", path)
    return cfg


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="IIoT HLS Traceability Agent — LEAR Corporation"
    )
    parser.add_argument(
        "--config",
        default="config/agent_config.yml",
        help="Path to YAML configuration file (default: config/agent_config.yml)",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Logging verbosity (default: INFO)",
    )
    parser.add_argument(
        "--no-gpio",
        action="store_true",
        help="Disable GPIO (for development on non-RPi hardware)",
    )
    return parser.parse_args()


def main() -> None:
    args = parse_args()

    # Bootstrap logging before config is loaded
    setup_logging(args.log_level)

    if not os.path.exists(args.config):
        logger.error("Config file not found: %s", args.config)
        sys.exit(1)

    cfg = load_config(args.config)

    # Override GPIO usage if running on non-RPi
    if args.no_gpio:
        cfg.setdefault("gpio", {})["simulate"] = True

    # Configure file logging if specified
    log_file = cfg.get("logging", {}).get("file")
    if log_file:
        setup_logging(args.log_level, log_file)

    agent = TraceabilityAgent(cfg)

    try:
        agent.start()
    except KeyboardInterrupt:
        pass
    finally:
        agent.stop()


if __name__ == "__main__":
    main()
