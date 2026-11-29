"""Bluetooth connections through ``bluetoothctl``.

Some appliances (e.g. the Denon PMA-600NE) power on when a paired device
connects to them. Connecting gives a reliable "power on", which the IR power
toggle cannot provide.
"""

from __future__ import annotations

import logging
import re
import subprocess

log = logging.getLogger(__name__)

MAC_RE = re.compile(r"^[0-9A-Fa-f]{2}(:[0-9A-Fa-f]{2}){5}$")


class BluetoothError(RuntimeError):
    pass


class Bluetooth:
    def __init__(self, dry_run: bool = False, runner=subprocess.run):
        self.dry_run = dry_run
        self._runner = runner

    def _ctl(self, *args: str, timeout: float = 30) -> str:
        try:
            result = self._runner(
                ["bluetoothctl", *args],
                capture_output=True,
                text=True,
                timeout=timeout,
                stdin=subprocess.DEVNULL,
            )
        except FileNotFoundError:
            raise BluetoothError("bluetoothctl not found (install bluez)") from None
        except subprocess.TimeoutExpired:
            raise BluetoothError(f"bluetoothctl {' '.join(args)}: timeout") from None
        return result.stdout + result.stderr

    def connect(self, mac: str) -> None:
        if self.dry_run:
            log.info("dry-run: bluetooth connect %s", mac)
            return
        self._ctl("power", "on", timeout=10)
        out = self._ctl("connect", mac)
        if "Connection successful" not in out:
            lines = [line.strip() for line in out.splitlines() if line.strip()]
            raise BluetoothError(
                f"connect {mac} failed: {lines[-1] if lines else 'no output'}"
            )

    def disconnect(self, mac: str) -> None:
        if self.dry_run:
            log.info("dry-run: bluetooth disconnect %s", mac)
            return
        self._ctl("disconnect", mac, timeout=10)

