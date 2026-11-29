"""YAML configuration loading and validation."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from . import ircode
from .bluetooth import MAC_RE
from .transmitter import DEFAULT_CARRIER

log = logging.getLogger(__name__)

ID_RE = re.compile(r"^[A-Za-z0-9_-]+$")

# Bluetooth power actions: id -> default (name, icon). The name and icon can
# be overridden under ``commands`` like those of IR codes.
BT_ACTIONS = {
    "power_on": ("Power on", "mdi:power-on"),
    "power_off": ("Power off", "mdi:power-off"),
}
BT_ACTION_IDS = tuple(BT_ACTIONS)

# Default icons for common command ids.
DEFAULT_ICONS = {
    "power": "mdi:power",
    "power_on": "mdi:power-on",
    "power_off": "mdi:power-off",
    "vol_up": "mdi:volume-plus",
    "volume_up": "mdi:volume-plus",
    "vol_down": "mdi:volume-minus",
    "volume_down": "mdi:volume-minus",
    "mute": "mdi:volume-mute",
}


class ConfigError(ValueError):
    pass


@dataclass
class MqttConfig:
    host: str
    port: int = 1883
    username: str | None = None
    password: str | None = None
    client_id: str | None = None
    keepalive: int = 60
    base_topic: str = "ir-mqtt-bridge"
    discovery_prefix: str = "homeassistant"


@dataclass
class Command:
    id: str
    name: str
    file: Path
    code: ircode.IRCode
    icon: str | None = None


@dataclass
class BluetoothConfig:
    mac: str
    # Seconds from the connect command until the appliance accepts IR.
    power_on_delay: float = 14
    # IR command toggling power, used by power_off.
    power_command: str = "power"


@dataclass
class Sequence:
    id: str
    name: str
    # Command ids (IR or bluetooth actions) and delays in seconds.
    steps: list
    icon: str | None = None


@dataclass
class Device:
    id: str
    name: str
    manufacturer: str | None = None
    model: str | None = None
    carrier: int = DEFAULT_CARRIER
    commands: dict[str, Command] = field(default_factory=dict)
    bluetooth: BluetoothConfig | None = None
    sequences: dict[str, Sequence] = field(default_factory=dict)
    # Bluetooth action id -> (name, icon), set when bluetooth is configured.
    bt_actions: dict[str, tuple] = field(default_factory=dict)

    def carrier_for(self, command: Command) -> int:
        return command.code.carrier or self.carrier


@dataclass
class Config:
    mqtt: MqttConfig
    transmitter: str = "/dev/lirc0"
    sender: str = "lirc"
    name: str = "IR MQTT Bridge"
    devices: dict[str, Device] = field(default_factory=dict)


def _default_name(command_id: str) -> str:
    return command_id.replace("_", " ").replace("-", " ").capitalize()


def _check_id(kind: str, value: str) -> str:
    if not isinstance(value, str) or not ID_RE.match(value):
        raise ConfigError(f"invalid {kind} id '{value}' (allowed: letters, digits, _ and -)")
    return value


def _override(overrides: dict, cmd_id: str) -> dict:
    opts = overrides.get(cmd_id) or {}
    return {"name": opts} if isinstance(opts, str) else opts


def _load_device(dev_id: str, raw: dict, base_dir: Path) -> Device:
    if not isinstance(raw, dict):
        raise ConfigError(f"device '{dev_id}': expected a mapping")
    if "codes_dir" not in raw:
        raise ConfigError(f"device '{dev_id}': 'codes_dir' is required")

    device = Device(
        id=dev_id,
        name=str(raw.get("name", dev_id)),
        manufacturer=raw.get("manufacturer"),
        model=raw.get("model"),
        carrier=int(raw.get("carrier", DEFAULT_CARRIER)),
    )
    frame_gap = raw.get("frame_gap")
    codes_dir = base_dir / raw["codes_dir"]
    if not codes_dir.is_dir():
        raise ConfigError(f"device '{dev_id}': codes_dir {codes_dir} not found")

    overrides = raw.get("commands") or {}
    if not isinstance(overrides, dict):
        raise ConfigError(f"device '{dev_id}': 'commands' must be a mapping")

    has_bt = raw.get("bluetooth") is not None
    files = {p.stem: p for p in sorted(codes_dir.glob("*.txt"))}
    for cmd_id in overrides:
        if cmd_id not in files and not (has_bt and cmd_id in BT_ACTIONS):
            raise ConfigError(
                f"device '{dev_id}': command '{cmd_id}' has no file {codes_dir / (cmd_id + '.txt')}"
            )

    for cmd_id, path in files.items():
        _check_id(f"command ({path})", cmd_id)
        opts = _override(overrides, cmd_id)
        try:
            code = ircode.load(path, frame_gap=frame_gap)
        except ircode.IRCodeError as e:
            raise ConfigError(str(e)) from None
        device.commands[cmd_id] = Command(
            id=cmd_id,
            name=str(opts.get("name", _default_name(cmd_id))),
            file=path,
            code=code,
            icon=opts.get("icon", DEFAULT_ICONS.get(cmd_id)),
        )

    if not device.commands:
        log.warning("device '%s': no .txt code in %s", dev_id, codes_dir)

    if has_bt:
        device.bluetooth = _load_bluetooth(dev_id, raw["bluetooth"], device)
        for action_id, (name, icon) in BT_ACTIONS.items():
            opts = _override(overrides, action_id)
            device.bt_actions[action_id] = (str(opts.get("name", name)),
                                            opts.get("icon", icon))

    sequences = raw.get("sequences") or {}
    if not isinstance(sequences, dict):
        raise ConfigError(f"device '{dev_id}': 'sequences' must be a mapping")
    for seq_id, seq_raw in sequences.items():
        device.sequences[seq_id] = _load_sequence(dev_id, seq_id, seq_raw, device)
    return device


def _load_sequence(dev_id: str, seq_id: str, raw, device: Device) -> Sequence:
    where = f"device '{dev_id}': sequence '{seq_id}'"
    _check_id("sequence", seq_id)
    if not isinstance(raw, dict) or not isinstance(raw.get("steps"), list) or not raw["steps"]:
        raise ConfigError(f"{where}: expected a mapping with a non-empty 'steps' list")
    unknown = set(raw) - {"name", "icon", "steps"}
    if unknown:
        raise ConfigError(f"{where}: unknown option(s): {', '.join(sorted(unknown))}")

    available = set(device.commands)
    if device.bluetooth:
        available.update(BT_ACTION_IDS)
    if seq_id in available:
        raise ConfigError(f"{where}: id already used by a command")

    for step in raw["steps"]:
        if isinstance(step, bool):  # YAML turns bare on/off/yes/no into booleans
            raise ConfigError(f"{where}: step {step!r} is a boolean, quote it")
        if isinstance(step, (int, float)):
            if step < 0:
                raise ConfigError(f"{where}: negative delay {step}")
        elif step not in available:
            raise ConfigError(f"{where}: unknown step '{step}' "
                              f"(available: {', '.join(sorted(available))})")

    return Sequence(
        id=seq_id,
        name=str(raw.get("name", _default_name(seq_id))),
        steps=list(raw["steps"]),
        icon=raw.get("icon"),
    )


def _load_bluetooth(dev_id: str, raw, device: Device) -> BluetoothConfig:
    where = f"device '{dev_id}': bluetooth"
    if not isinstance(raw, dict) or "mac" not in raw:
        raise ConfigError(f"{where}: expected a mapping with 'mac'")
    unknown = set(raw) - set(BluetoothConfig.__dataclass_fields__)
    if unknown:
        raise ConfigError(f"{where}: unknown option(s): {', '.join(sorted(unknown))}")
    cfg = BluetoothConfig(**raw)
    if not isinstance(cfg.mac, str) or not MAC_RE.match(cfg.mac):
        raise ConfigError(f"{where}: invalid mac '{cfg.mac}' (quote it in the YAML)")
    cfg.mac = cfg.mac.upper()
    try:
        cfg.power_on_delay = float(cfg.power_on_delay)
    except (TypeError, ValueError):
        raise ConfigError(f"{where}: power_on_delay must be a number") from None
    if cfg.power_command not in device.commands:
        raise ConfigError(
            f"{where}: power_command '{cfg.power_command}' is not an IR command"
        )
    clash = [c for c in BT_ACTION_IDS if c in device.commands]
    if clash:
        raise ConfigError(f"{where}: code file(s) {', '.join(clash)} clash with "
                          "the bluetooth actions")
    return cfg


def load(path: str | Path) -> Config:
    path = Path(path)
    try:
        raw = yaml.safe_load(path.read_text()) or {}
    except (OSError, yaml.YAMLError) as e:
        raise ConfigError(f"cannot read {path}: {e}") from None

    mqtt_raw = raw.get("mqtt") or {}
    if "host" not in mqtt_raw:
        raise ConfigError("mqtt.host is required")
    known = MqttConfig.__dataclass_fields__
    unknown = set(mqtt_raw) - set(known)
    if unknown:
        raise ConfigError(f"unknown mqtt option(s): {', '.join(sorted(unknown))}")
    mqtt = MqttConfig(**mqtt_raw)

    devices_raw = raw.get("devices") or {}
    if not isinstance(devices_raw, dict) or not devices_raw:
        raise ConfigError("at least one device must be declared under 'devices'")

    base_dir = path.parent
    devices = {
        _check_id("device", dev_id): _load_device(dev_id, dev_raw, base_dir)
        for dev_id, dev_raw in devices_raw.items()
    }

    sender = raw.get("sender", "lirc")
    if sender not in ("lirc", "ir-ctl"):
        raise ConfigError("sender must be 'lirc' or 'ir-ctl'")

    return Config(
        mqtt=mqtt,
        transmitter=raw.get("transmitter", "/dev/lirc0"),
        sender=sender,
        name=raw.get("name", "IR MQTT Bridge"),
        devices=devices,
    )

