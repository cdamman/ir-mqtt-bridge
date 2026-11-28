"""IR transmission backends and the serialized send queue."""

from __future__ import annotations

import array
import errno
import fcntl
import logging
import os
import queue
import struct
import subprocess
import tempfile
import threading
import time
from typing import Callable

from .ircode import IRCode

log = logging.getLogger(__name__)

# From <linux/lirc.h>
LIRC_GET_FEATURES = 0x80046900  # _IOR('i', 0x00, __u32)
LIRC_SET_SEND_CARRIER = 0x40046913  # _IOW('i', 0x13, __u32)
LIRC_CAN_SEND_PULSE = 0x00000002
LIRC_CAN_SET_SEND_CARRIER = 0x00000100

DEFAULT_CARRIER = 38000
# Pause between two consecutive transmissions so they are not merged.
INTER_SEND_DELAY = 0.1


class Transmitter:
    def send(self, code: IRCode, carrier: int) -> None:
        raise NotImplementedError

    def check(self) -> str:
        """Return a human readable status; raise OSError if unusable."""
        return "ok"


class LircTransmitter(Transmitter):
    """Writes directly to /dev/lircX (LIRC_MODE_PULSE)."""

    def __init__(self, device: str):
        self.device = device

    def _features(self, fd: int) -> int:
        buf = fcntl.ioctl(fd, LIRC_GET_FEATURES, struct.pack("I", 0))
        return struct.unpack("I", buf)[0]

    def check(self) -> str:
        fd = os.open(self.device, os.O_WRONLY)
        try:
            features = self._features(fd)
        finally:
            os.close(fd)
        if not features & LIRC_CAN_SEND_PULSE:
            raise OSError(
                errno.EINVAL,
                f"{self.device} cannot transmit (receiver?), features=0x{features:x}",
            )
        return f"{self.device} can transmit, features=0x{features:x}"

    def send(self, code: IRCode, carrier: int) -> None:
        fd = os.open(self.device, os.O_WRONLY)
        try:
            try:
                fcntl.ioctl(fd, LIRC_SET_SEND_CARRIER, struct.pack("I", carrier))
            except OSError as e:
                log.warning("%s: cannot set carrier %d Hz: %s", self.device, carrier, e)
            data = array.array("I", code.durations).tobytes()
            written = os.write(fd, data)
            if written != len(data):
                raise OSError(errno.EIO, f"short write {written}/{len(data)}")
        finally:
            os.close(fd)


class IrCtlTransmitter(Transmitter):
    """Delegates to ``ir-ctl --send``."""

    def __init__(self, device: str):
        self.device = device

    def send(self, code: IRCode, carrier: int) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".txt") as f:
            f.write(code.to_ir_ctl())
            f.flush()
            subprocess.run(
                ["ir-ctl", "-d", self.device, f"--carrier={carrier}", f"--send={f.name}"],
                check=True,
                capture_output=True,
                text=True,
            )


class DryRunTransmitter(Transmitter):
    def send(self, code: IRCode, carrier: int) -> None:
        log.info("dry-run: %d durations @ %d Hz", len(code.durations), carrier)

    def check(self) -> str:
        return "dry-run"


def make_transmitter(kind: str, device: str, dry_run: bool = False) -> Transmitter:
    if dry_run:
        return DryRunTransmitter()
    if kind == "lirc":
        return LircTransmitter(device)
    if kind == "ir-ctl":
        return IrCtlTransmitter(device)
    raise ValueError(f"unknown sender '{kind}'")


class SendQueue:
    """Serializes transmissions on the shared emitter, one frame at a time."""

    def __init__(self, transmitter: Transmitter, maxsize: int = 16):
        self.transmitter = transmitter
        self._queue: queue.Queue = queue.Queue(maxsize=maxsize)
        self._thread = threading.Thread(target=self._run, name="ir-send", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def stop(self) -> None:
        self._queue.put(None)
        self._thread.join(timeout=5)

    def submit(self, label: str, code: IRCode, carrier: int,
               done: Callable[[bool], None] | None = None) -> bool:
        try:
            self._queue.put_nowait((label, code, carrier, done))
            return True
        except queue.Full:
            log.warning("send queue full, dropping %s", label)
            return False

    def _run(self) -> None:
        while True:
            item = self._queue.get()
            if item is None:
                return
            label, code, carrier, done = item
            ok = True
            try:
                self.transmitter.send(code, carrier)
                log.info("sent %s", label)
            except (OSError, subprocess.SubprocessError) as e:
                ok = False
                detail = getattr(e, "stderr", None) or e
                log.error("failed to send %s: %s", label, detail)
            if done:
                done(ok)
            time.sleep(INTER_SEND_DELAY)

