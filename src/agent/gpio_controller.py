#!/usr/bin/env python3
"""
gpio_controller.py
==================
Raspberry Pi GPIO controller for the IIoT HLS Traceability Agent.

Controls:
  - Three panel-mount LEDs: Green (OK), Yellow (syncing/offline), Red (error)
  - Piezo buzzer: success and alert tone patterns
  - Manual override push-button with interrupt callback

On non-RPi hardware (development laptops), sets simulate=True in config
to enable a software-only stub that logs GPIO calls instead of raising errors.

GPIO Pin assignments (BCM numbering, configurable via YAML):
  - Green LED   : GPIO 17
  - Yellow LED  : GPIO 27
  - Red LED     : GPIO 22
  - Buzzer      : GPIO 18 (PWM capable)
  - Button      : GPIO 23 (pull-up, active-low)

Author: Anass Krim — LEAR Corporation Internship 2025
"""

import logging
import time
import threading
from enum import Enum
from typing import Callable, Optional

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# LED Color enum
# ---------------------------------------------------------------------------


class LEDColor(Enum):
    OFF = "off"
    GREEN = "green"
    YELLOW = "yellow"
    RED = "red"


# ---------------------------------------------------------------------------
# Buzzer pattern definitions  (on_ms, off_ms, repeat_count)
# ---------------------------------------------------------------------------

BUZZ_PATTERNS = {
    "success": [(100, 50, 2)],          # Two short beeps
    "alert":   [(500, 200, 3)],         # Three long beeps
    "error":   [(200, 100, 1)],         # One medium beep
    "startup": [(80, 40, 3)],           # Rising triple beep (same pattern)
}


# ---------------------------------------------------------------------------
# GPIOController
# ---------------------------------------------------------------------------


class GPIOController:
    """
    Abstraction layer over RPi.GPIO.

    If `simulate=True` in config (or RPi.GPIO is unavailable), all calls
    are silently stubbed so the agent can be developed and tested on a
    standard PC.
    """

    def __init__(self, config: dict):
        self.simulate: bool = config.get("simulate", False)

        # Pin assignments from config (BCM numbering)
        self.pin_green: int = int(config.get("led_green_pin", 17))
        self.pin_yellow: int = int(config.get("led_yellow_pin", 27))
        self.pin_red: int = int(config.get("led_red_pin", 22))
        self.pin_buzzer: int = int(config.get("buzzer_pin", 18))
        self.pin_button: int = int(config.get("manual_override_button_pin", 23))

        self._current_color: LEDColor = LEDColor.OFF
        self._buzzer_thread: Optional[threading.Thread] = None
        self._button_callback: Optional[Callable] = None

        self._gpio = None
        self._pwm = None

        if not self.simulate:
            self._init_gpio()
        else:
            logger.warning(
                "GPIOController running in SIMULATE mode — no hardware I/O performed"
            )

    # ------------------------------------------------------------------
    # Initialisation
    # ------------------------------------------------------------------

    def _init_gpio(self) -> None:
        """Import RPi.GPIO and configure all pins."""
        try:
            import RPi.GPIO as GPIO  # type: ignore

            self._gpio = GPIO
            GPIO.setmode(GPIO.BCM)
            GPIO.setwarnings(False)

            # Configure LED output pins
            for pin in (self.pin_green, self.pin_yellow, self.pin_red):
                GPIO.setup(pin, GPIO.OUT, initial=GPIO.LOW)

            # Configure buzzer as PWM output
            GPIO.setup(self.pin_buzzer, GPIO.OUT, initial=GPIO.LOW)
            self._pwm = GPIO.PWM(self.pin_buzzer, 1000)  # 1 kHz tone

            # Configure button as pull-up input
            GPIO.setup(self.pin_button, GPIO.IN, pull_up_down=GPIO.PUD_UP)

            logger.info(
                "GPIO initialised | Green=%d Yellow=%d Red=%d Buzzer=%d Button=%d",
                self.pin_green,
                self.pin_yellow,
                self.pin_red,
                self.pin_buzzer,
                self.pin_button,
            )
        except (ImportError, RuntimeError) as exc:
            logger.error(
                "RPi.GPIO not available: %s — switching to simulate mode", exc
            )
            self.simulate = True

    # ------------------------------------------------------------------
    # LED control
    # ------------------------------------------------------------------

    def set_led(self, color: LEDColor) -> None:
        """
        Turn on the specified LED and turn off all others.

        Args:
            color: LEDColor enum value (GREEN, YELLOW, RED, or OFF)
        """
        if color == self._current_color:
            return  # No change; avoid unnecessary GPIO writes

        logger.debug("LED → %s", color.value.upper())
        self._current_color = color

        if self.simulate:
            return  # Stub: just log the state change

        gpio = self._gpio
        # Turn all off first
        gpio.output(self.pin_green, gpio.LOW)
        gpio.output(self.pin_yellow, gpio.LOW)
        gpio.output(self.pin_red, gpio.LOW)

        # Then turn on the requested colour
        if color == LEDColor.GREEN:
            gpio.output(self.pin_green, gpio.HIGH)
        elif color == LEDColor.YELLOW:
            gpio.output(self.pin_yellow, gpio.HIGH)
        elif color == LEDColor.RED:
            gpio.output(self.pin_red, gpio.HIGH)
        # LEDColor.OFF: all remain LOW

    def flash_led(self, color: LEDColor, flashes: int = 3, interval: float = 0.2) -> None:
        """
        Flash an LED a given number of times without blocking the caller.
        Restores the previous LED state after flashing.
        """
        previous = self._current_color

        def _flash():
            for _ in range(flashes):
                self.set_led(color)
                time.sleep(interval)
                self.set_led(LEDColor.OFF)
                time.sleep(interval)
            self.set_led(previous)

        threading.Thread(target=_flash, daemon=True).start()

    # ------------------------------------------------------------------
    # Buzzer control
    # ------------------------------------------------------------------

    def buzz(self, pattern: str = "success") -> None:
        """
        Play a buzzer pattern asynchronously.

        Args:
            pattern: Key from BUZZ_PATTERNS dict ('success', 'alert', 'error', 'startup')
        """
        if self.simulate:
            logger.debug("BUZZ (simulated): pattern=%s", pattern)
            return

        if self._buzzer_thread and self._buzzer_thread.is_alive():
            return  # Don't overlap buzz patterns

        def _play():
            steps = BUZZ_PATTERNS.get(pattern, BUZZ_PATTERNS["success"])
            for on_ms, off_ms, repeats in steps:
                for _ in range(repeats):
                    if self._pwm:
                        self._pwm.start(50)  # 50% duty cycle
                    time.sleep(on_ms / 1000.0)
                    if self._pwm:
                        self._pwm.stop()
                    time.sleep(off_ms / 1000.0)

        self._buzzer_thread = threading.Thread(target=_play, daemon=True)
        self._buzzer_thread.start()

    # ------------------------------------------------------------------
    # Button input
    # ------------------------------------------------------------------

    def register_button_callback(self, callback: Callable) -> None:
        """
        Register a callback function triggered on a falling edge (button press).

        Args:
            callback: Callable accepting no arguments, called on button press.
        """
        self._button_callback = callback
        if self.simulate:
            logger.debug("Button callback registered (simulated — no interrupt)")
            return

        gpio = self._gpio
        if gpio:
            gpio.add_event_detect(
                self.pin_button,
                gpio.FALLING,
                callback=lambda _: callback(),
                bouncetime=300,  # 300ms debounce
            )
            logger.info("Button interrupt registered on GPIO %d", self.pin_button)

    def read_button(self) -> bool:
        """
        Read the current button state (polled).

        Returns:
            True if button is currently pressed (pin LOW due to pull-up), else False.
        """
        if self.simulate:
            return False
        if self._gpio:
            return self._gpio.input(self.pin_button) == self._gpio.LOW
        return False

    # ------------------------------------------------------------------
    # Cleanup
    # ------------------------------------------------------------------

    def cleanup(self) -> None:
        """Release all GPIO resources. Must be called on shutdown."""
        if self.simulate:
            logger.debug("GPIO cleanup (simulated)")
            return
        try:
            if self._pwm:
                self._pwm.stop()
            if self._gpio:
                self._gpio.cleanup()
            logger.info("GPIO cleanup complete")
        except Exception as exc:
            logger.warning("GPIO cleanup error: %s", exc)
