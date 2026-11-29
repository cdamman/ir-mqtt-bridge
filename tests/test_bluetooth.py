import subprocess
import textwrap

import pytest

from ir_mqtt_bridge import actions, config, discovery
from ir_mqtt_bridge.bluetooth import Bluetooth, BluetoothError


def _write(tmp_path, bluetooth_yaml, files=("power", "cd")):
    codes = tmp_path / "codes"
    codes.mkdir()
    for name in files:
        (codes / f"{name}.txt").write_text("pulse 100\nspace 200\npulse 100\n")
    (tmp_path / "config.yaml").write_text(
        "mqtt: {host: broker}\ndevices:\n  denon:\n    codes_dir: codes\n"
        + textwrap.indent(bluetooth_yaml, "    ")
    )
    return tmp_path / "config.yaml"


@pytest.fixture
def device(tmp_path):
    path = _write(tmp_path, 'bluetooth: {mac: "00:19:01:cd:4c:44", power_on_delay: 0}\n')
    return config.load(path).devices["denon"]


def test_config(device):
    assert device.bluetooth.mac == "00:19:01:CD:4C:44"
    assert device.bluetooth.power_command == "power"
    assert [e.id for e in actions.entities(device)] == ["cd", "power", "power_on", "power_off"]


@pytest.mark.parametrize("yaml, match", [
    ("bluetooth: {mac: nope}\n", "invalid mac"),
    ('bluetooth: {mac: "00:19:01:CD:4C:44", power_command: vol_up}\n', "power_command"),
    ('bluetooth: {mac: "00:19:01:CD:4C:44", foo: 1}\n', "unknown"),
])
def test_config_errors(tmp_path, yaml, match):
    with pytest.raises(config.ConfigError, match=match):
        config.load(_write(tmp_path, yaml))


def test_config_clash(tmp_path):
    path = _write(tmp_path, 'bluetooth: {mac: "00:19:01:CD:4C:44"}\n',
                  files=("power", "power_on"))
    with pytest.raises(config.ConfigError, match="clash"):
        config.load(path)


def test_discovery(device, tmp_path):
    cfg = config.load(tmp_path / "config.yaml")
    cmps = discovery.device_payload(cfg, device)["cmps"]
    assert cmps["power_off"]["command_topic"] == "ir-mqtt-bridge/denon/power_off"
    assert cmps["power_on"]["icon"] == "mdi:power-on"


class FakeBt:
    def __init__(self, fail=False):
        self.calls = []
        self.fail = fail

    def connect(self, mac):
        self.calls.append(("connect", mac))
        if self.fail:
            raise BluetoothError("busy")

    def disconnect(self, mac):
        self.calls.append(("disconnect", mac))


class FakeTx:
    def __init__(self, log):
        self.log = log

    def send(self, code, carrier):
        self.log.append(("ir", code.durations, carrier))


def test_power_on(device):
    bt = FakeBt()
    actions.make_job(device, "power_on", FakeTx(bt.calls), bt)()
    assert bt.calls == [("connect", "00:19:01:CD:4C:44"), ("disconnect", "00:19:01:CD:4C:44")]


def test_power_off_sends_toggle_after_wake(device):
    bt = FakeBt()
    actions.make_job(device, "power_off", FakeTx(bt.calls), bt)()
    assert [c[0] for c in bt.calls] == ["connect", "disconnect", "ir"]
    assert bt.calls[2][1:] == ((100, 200, 100), 38000)


def test_power_off_no_toggle_if_connect_fails(device):
    bt = FakeBt(fail=True)
    with pytest.raises(BluetoothError):
        actions.make_job(device, "power_off", FakeTx(bt.calls), bt)()
    assert bt.calls == [("connect", "00:19:01:CD:4C:44")]


def test_unknown_and_ir_jobs(device):
    tx_log = []
    assert actions.make_job(device, "nope", FakeTx(tx_log), FakeBt()) is None
    actions.make_job(device, "cd", FakeTx(tx_log), FakeBt())()
    assert tx_log == [("ir", (100, 200, 100), 38000)]


def _runner(outputs):
    calls = []

    def run(argv, **kwargs):
        calls.append(argv[1:])
        return subprocess.CompletedProcess(argv, 0, outputs.pop(0), "")
    return run, calls


def test_bluetoothctl_connect_ok():
    run, calls = _runner(["Changing power on succeeded\n",
                          "Attempting to connect to X\nConnection successful\n"])
    Bluetooth(runner=run).connect("00:19:01:CD:4C:44")
    assert calls == [["power", "on"], ["connect", "00:19:01:CD:4C:44"]]


def test_bluetoothctl_connect_failure():
    run, _ = _runner(["", "Attempting to connect to X\n"
                          "Failed to connect: org.bluez.Error.Failed\n"])
    with pytest.raises(BluetoothError, match="org.bluez.Error.Failed"):
        Bluetooth(runner=run).connect("00:19:01:CD:4C:44")


def _with_sequences(tmp_path, sequences_yaml):
    path = _write(tmp_path, 'bluetooth: {mac: "00:19:01:CD:4C:44", power_on_delay: 0}\n'
                  + sequences_yaml)
    return config.load(path).devices["denon"]


def test_sequence(tmp_path):
    device = _with_sequences(
        tmp_path, "sequences:\n  power_on_cd: {name: On CD, steps: [power_on, 0.01, cd]}\n")
    assert actions.entities(device)[-1] == actions.Entity("power_on_cd", "On CD", None)
    bt = FakeBt()
    actions.make_job(device, "power_on_cd", FakeTx(bt.calls), bt)()
    assert [c[0] for c in bt.calls] == ["connect", "disconnect", "ir"]


def test_sequence_stops_on_failure(tmp_path):
    device = _with_sequences(tmp_path, "sequences:\n  on_cd: {steps: [power_on, cd]}\n")
    bt = FakeBt(fail=True)
    with pytest.raises(BluetoothError):
        actions.make_job(device, "on_cd", FakeTx(bt.calls), bt)()
    assert [c[0] for c in bt.calls] == ["connect"]


@pytest.mark.parametrize("yaml, match", [
    ("sequences:\n  s: {steps: [power_on, nope]}\n", "unknown step"),
    ("sequences:\n  s: {steps: [on]}\n", "boolean"),
    ("sequences:\n  s: {steps: []}\n", "non-empty"),
    ("sequences:\n  cd: {steps: [power]}\n", "already used"),
    ("sequences:\n  s: {steps: [power, -1]}\n", "negative"),
])
def test_sequence_errors(tmp_path, yaml, match):
    with pytest.raises(config.ConfigError, match=match):
        _with_sequences(tmp_path, yaml)


def test_bt_action_names_overridable(tmp_path):
    path = _write(tmp_path, 'bluetooth: {mac: "00:19:01:CD:4C:44"}\n'
                  "commands:\n  power_on: Allumer\n"
                  "  power_off: {name: Eteindre, icon: mdi:power-standby}\n")
    ents = {e.id: e for e in actions.entities(config.load(path).devices["denon"])}
    assert ents["power_on"] == actions.Entity("power_on", "Allumer", "mdi:power-on")
    assert ents["power_off"] == actions.Entity("power_off", "Eteindre", "mdi:power-standby")


def test_bt_action_override_without_bluetooth(tmp_path):
    path = _write(tmp_path, "commands: {power_on: Allumer}\n")
    with pytest.raises(config.ConfigError, match="no file"):
        config.load(path)

