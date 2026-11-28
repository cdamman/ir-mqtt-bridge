import textwrap

import pytest

from ir_mqtt_bridge import config, discovery


@pytest.fixture
def cfg(tmp_path):
    codes = tmp_path / "codes" / "denon"
    codes.mkdir(parents=True)
    for name in ("power", "vol_up", "cd"):
        (codes / f"{name}.txt").write_text("pulse 100\nspace 200\npulse 100\ntimeout 9000\n")
    (tmp_path / "config.yaml").write_text(textwrap.dedent("""\
        mqtt:
          host: broker
          base_topic: ir-mqtt-bridge
        devices:
          denon:
            name: Denon PMA-600NE
            manufacturer: Denon
            model: PMA-600NE
            codes_dir: codes/denon
            commands:
              cd: CD input
              vol_up:
                name: Volume +
                icon: mdi:volume-high
        """))
    return config.load(tmp_path / "config.yaml")


def test_load(cfg):
    dev = cfg.devices["denon"]
    assert list(dev.commands) == ["cd", "power", "vol_up"]
    assert dev.commands["cd"].name == "CD input"
    assert dev.commands["power"].name == "Power"
    assert dev.commands["power"].icon == "mdi:power"
    assert dev.commands["vol_up"].icon == "mdi:volume-high"
    assert dev.commands["power"].code.durations == (100, 200, 100)


def test_unknown_command_override(tmp_path):
    (tmp_path / "c").mkdir()
    (tmp_path / "c" / "power.txt").write_text("pulse 1\n")
    (tmp_path / "config.yaml").write_text(
        "mqtt: {host: b}\ndevices:\n  d: {codes_dir: c, commands: {nope: X}}\n"
    )
    with pytest.raises(config.ConfigError, match="nope"):
        config.load(tmp_path / "config.yaml")


def test_discovery(cfg):
    payloads = discovery.all_payloads(cfg)
    assert set(payloads) == {
        "homeassistant/device/ir_mqtt_bridge/config",
        "homeassistant/device/ir_mqtt_bridge_denon/config",
    }
    dev = payloads["homeassistant/device/ir_mqtt_bridge_denon/config"]
    assert dev["dev"] == {
        "ids": ["ir_mqtt_bridge_denon"],
        "name": "Denon PMA-600NE",
        "via_device": "ir_mqtt_bridge",
        "mf": "Denon",
        "mdl": "PMA-600NE",
    }
    power = dev["cmps"]["power"]
    assert power["p"] == "button"
    assert power["unique_id"] == "ir_mqtt_bridge_denon_power"
    assert power["command_topic"] == "ir-mqtt-bridge/denon/power"
    assert power["availability"] == [{"topic": "ir-mqtt-bridge/availability"}]


def test_discovery_removed_components(cfg):
    payload = discovery.device_payload(cfg, cfg.devices["denon"], removed={"old"})
    assert payload["cmps"]["old"] == {"p": "button"}

