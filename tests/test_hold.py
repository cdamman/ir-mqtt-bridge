import threading
import time
from types import SimpleNamespace

import pytest

from ir_mqtt_bridge import actions, config
from ir_mqtt_bridge.bridge import Bridge
from ir_mqtt_bridge.transmitter import SendQueue


def test_hold_job_runs_at_least_once():
    calls = []
    stop = threading.Event()
    stop.set()
    actions.hold_job(lambda: calls.append(1), stop, interval=0.01)()
    assert calls == [1]


def test_hold_job_safety_limit():
    calls = []
    actions.hold_job(lambda: calls.append(1), threading.Event(),
                     interval=0.01, max_duration=0.05)()
    assert 3 <= len(calls) <= 7


class FakeTx:
    def __init__(self):
        self.sent = []

    def send(self, code, carrier):
        self.sent.append(code.durations)


@pytest.fixture
def bridge(tmp_path, monkeypatch):
    monkeypatch.setattr(actions, "HOLD_INTERVAL", 0.02)
    monkeypatch.setattr("ir_mqtt_bridge.transmitter.INTER_SEND_DELAY", 0)
    (tmp_path / "codes").mkdir()
    (tmp_path / "codes" / "vol_down.txt").write_text("pulse 100\n")
    (tmp_path / "config.yaml").write_text(
        "mqtt: {host: broker}\ndevices:\n  denon: {codes_dir: codes}\n")
    cfg = config.load(tmp_path / "config.yaml")
    sender = SendQueue()
    sender.start()
    tx = FakeTx()
    yield Bridge(cfg, sender, tx, bt=None), tx
    sender.stop()


def _msg(payload, topic="ir-mqtt-bridge/denon/vol_down"):
    return SimpleNamespace(topic=topic, payload=payload, retain=False)


def _wait_idle(bridge):
    for _ in range(100):
        if not bridge._holds and bridge.sender._queue.empty():
            time.sleep(0.05)
            return
        time.sleep(0.01)


def test_hold_and_release(bridge):
    b, tx = bridge
    b._on_message(None, None, _msg(b"HOLD"))
    b._on_message(None, None, _msg(b"HOLD"))  # ignored, already holding
    time.sleep(0.2)
    b._on_message(None, None, _msg(b"RELEASE"))
    _wait_idle(b)
    count = len(tx.sent)
    assert 4 <= count <= 15
    time.sleep(0.1)
    assert len(tx.sent) == count  # stopped


def test_quick_tap_sends_once(bridge):
    b, tx = bridge
    b._on_message(None, None, _msg(b"HOLD"))
    b._on_message(None, None, _msg(b"RELEASE"))
    _wait_idle(b)
    assert len(tx.sent) == 1


def test_hold_restartable_after_safety_limit(bridge, monkeypatch):
    b, tx = bridge
    monkeypatch.setattr(actions, "HOLD_MAX", 0.05)
    b._on_message(None, None, _msg(b"HOLD"))
    _wait_idle(b)
    assert b._holds == {}
    first = len(tx.sent)
    b._on_message(None, None, _msg(b"HOLD"))
    b._on_message(None, None, _msg(b"RELEASE"))
    _wait_idle(b)
    assert len(tx.sent) > first

