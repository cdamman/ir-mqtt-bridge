"""Home Assistant MQTT device-based discovery payloads (HA >= 2024.11)."""

from __future__ import annotations

import re

from . import __version__, actions
from .config import Config, Device

ORIGIN = {
    "name": "ir-mqtt-bridge",
    "sw": __version__,
    "url": "https://github.com/cdamman/ir-mqtt-bridge",
}


def node_id(cfg: Config) -> str:
    """Identifier of the bridge itself, derived from the base topic."""
    return re.sub(r"[^A-Za-z0-9_]", "_", cfg.mqtt.base_topic.strip("/"))


def availability_topic(cfg: Config) -> str:
    return f"{cfg.mqtt.base_topic}/availability"


def command_topic(cfg: Config, device_id: str, command_id: str) -> str:
    return f"{cfg.mqtt.base_topic}/{device_id}/{command_id}"


def ha_device_id(cfg: Config, device_id: str) -> str:
    return f"{node_id(cfg)}_{device_id}"


def config_topic(cfg: Config, object_id: str) -> str:
    return f"{cfg.mqtt.discovery_prefix}/device/{object_id}/config"


def _availability(cfg: Config) -> list[dict]:
    return [{"topic": availability_topic(cfg)}]


def bridge_payload(cfg: Config) -> dict:
    nid = node_id(cfg)
    return {
        "dev": {
            "ids": [nid],
            "name": cfg.name,
            "mf": "ir-mqtt-bridge",
            "mdl": "MATRIX Creator IR",
            "sw": __version__,
        },
        "o": ORIGIN,
        "cmps": {
            "status": {
                "p": "binary_sensor",
                "unique_id": f"{nid}_status",
                "name": "Status",
                "device_class": "connectivity",
                "entity_category": "diagnostic",
                "state_topic": availability_topic(cfg),
                "payload_on": "online",
                "payload_off": "offline",
            }
        },
    }


def device_payload(cfg: Config, device: Device, removed: set[str] = frozenset()) -> dict:
    """Discovery payload for one IR device.

    ``removed`` lists component ids previously published but no longer
    configured: they are sent with only their platform so HA deletes them.
    """
    dev_id = ha_device_id(cfg, device.id)
    dev = {"ids": [dev_id], "name": device.name, "via_device": node_id(cfg)}
    if device.manufacturer:
        dev["mf"] = device.manufacturer
    if device.model:
        dev["mdl"] = device.model

    cmps: dict[str, dict] = {}
    for ent in actions.entities(device):
        cmp = {
            "p": "button",
            "unique_id": f"{dev_id}_{ent.id}",
            "name": ent.name,
            "command_topic": command_topic(cfg, device.id, ent.id),
            "payload_press": "PRESS",
            "availability": _availability(cfg),
        }
        if ent.icon:
            cmp["icon"] = ent.icon
        cmps[ent.id] = cmp
    for cmp_id in removed:
        cmps[cmp_id] = {"p": "button"}

    return {"dev": dev, "o": ORIGIN, "cmps": cmps, "qos": 1}


def all_payloads(cfg: Config) -> dict[str, dict]:
    """Map discovery topic -> payload for the bridge and every device."""
    out = {config_topic(cfg, node_id(cfg)): bridge_payload(cfg)}
    for device in cfg.devices.values():
        if device.commands:
            out[config_topic(cfg, ha_device_id(cfg, device.id))] = device_payload(cfg, device)
    return out

