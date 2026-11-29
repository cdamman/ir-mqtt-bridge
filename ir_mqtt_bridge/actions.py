"""Commands exposed for a device: IR codes plus Bluetooth power actions."""

from __future__ import annotations

import logging
import time
from typing import Callable, List, NamedTuple, Optional

from .bluetooth import Bluetooth
from .config import BT_ACTION_IDS, Device
from .transmitter import Transmitter

log = logging.getLogger(__name__)

# Actions added when a device has a ``bluetooth`` section.
BT_ACTIONS = {
    "power_on": ("Power on", "mdi:power-on"),
    "power_off": ("Power off", "mdi:power-off"),
}
assert tuple(BT_ACTIONS) == BT_ACTION_IDS


class Entity(NamedTuple):
    id: str
    name: str
    icon: Optional[str]


def entities(device: Device) -> List[Entity]:
    """Buttons to expose for ``device``."""
    out = [Entity(c.id, c.name, c.icon) for c in device.commands.values()]
    if device.bluetooth:
        out += [Entity(k, name, icon) for k, (name, icon) in BT_ACTIONS.items()]
    return out


def _bt_wake(device: Device, bt: Bluetooth) -> None:
    """Connect over Bluetooth so the appliance powers on, then disconnect."""
    cfg = device.bluetooth
    start = time.monotonic()
    bt.connect(cfg.mac)
    remaining = cfg.power_on_delay - (time.monotonic() - start)
    if remaining > 0:
        time.sleep(remaining)
    try:
        bt.disconnect(cfg.mac)
    except Exception as e:  # the appliance is on, that is what matters
        log.warning("%s: bluetooth disconnect failed: %s", device.id, e)


def make_job(device: Device, command_id: str, tx: Transmitter,
             bt: Bluetooth) -> Optional[Callable[[], None]]:
    """Return a callable performing ``command_id``, or None if unknown."""
    command = device.commands.get(command_id)
    if command is not None:
        carrier = device.carrier_for(command)
        return lambda: tx.send(command.code, carrier)

    if device.bluetooth is None or command_id not in BT_ACTIONS:
        return None
    if command_id == "power_on":
        return lambda: _bt_wake(device, bt)

    power = device.commands[device.bluetooth.power_command]

    def power_off() -> None:
        # Bluetooth guarantees the appliance is on, so the IR toggle turns it off.
        _bt_wake(device, bt)
        tx.send(power.code, device.carrier_for(power))

    return power_off

