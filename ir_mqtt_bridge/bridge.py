"""MQTT client: discovery, availability and command dispatch."""

from __future__ import annotations

import json
import logging
import threading

import paho.mqtt.client as mqtt

from . import actions, discovery
from .bluetooth import Bluetooth
from .config import Config
from .transmitter import SendQueue, Transmitter

log = logging.getLogger(__name__)


def _make_client(client_id: str) -> mqtt.Client:
    # paho-mqtt 2.x requires the callback API version, 1.x does not know it.
    if hasattr(mqtt, "CallbackAPIVersion"):
        return mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
    return mqtt.Client(client_id=client_id)


class Bridge:
    def __init__(self, cfg: Config, sender: SendQueue, tx: Transmitter, bt: Bluetooth):
        self.cfg = cfg
        self.sender = sender
        self.tx = tx
        self.bt = bt
        # (device, command) -> stop event of the press-and-hold in progress
        self._holds: dict = {}
        self._holds_lock = threading.Lock()
        self.node_id = discovery.node_id(cfg)
        self.avail_topic = discovery.availability_topic(cfg)
        self.status_topic = f"{cfg.mqtt.discovery_prefix}/status"
        self.device_config_prefix = f"{cfg.mqtt.discovery_prefix}/device/"

        m = cfg.mqtt
        self.client = _make_client(m.client_id or self.node_id)
        if m.username:
            self.client.username_pw_set(m.username, m.password)
        self.client.will_set(self.avail_topic, "offline", qos=1, retain=True)
        self.client.reconnect_delay_set(min_delay=1, max_delay=60)
        self.client.on_connect = self._on_connect
        self.client.on_disconnect = self._on_disconnect
        self.client.on_message = self._on_message

    # -- lifecycle ---------------------------------------------------------

    def run(self) -> None:
        m = self.cfg.mqtt
        log.info("connecting to %s:%d", m.host, m.port)
        self.client.connect_async(m.host, m.port, keepalive=m.keepalive)
        self.client.loop_forever(retry_first_connection=True)

    def stop(self) -> None:
        self.client.publish(self.avail_topic, "offline", qos=1, retain=True)
        self.client.disconnect()

    # -- callbacks (signatures compatible with paho 1.x and 2.x) ----------

    def _on_connect(self, client, userdata, flags, rc, properties=None):
        if rc != 0:
            log.error("connection refused: %s", rc)
            return
        log.info("connected")
        base = self.cfg.mqtt.base_topic
        client.subscribe([
            (f"{base}/+/+", 1),
            (self.status_topic, 1),
            (f"{self.device_config_prefix}+/config", 1),
        ])
        self.publish_discovery()
        client.publish(self.avail_topic, "online", qos=1, retain=True)

    def _on_disconnect(self, client, userdata, *args):
        log.warning("disconnected from broker")

    def _on_message(self, client, userdata, msg):
        topic = msg.topic
        try:
            if topic == self.status_topic:
                if msg.payload == b"online":
                    log.info("Home Assistant online, republishing discovery")
                    self.publish_discovery()
            elif topic.startswith(self.device_config_prefix):
                self._check_stale_discovery(topic, msg.payload)
            else:
                self._handle_command(msg)
        except Exception:  # never let a bad message kill the network loop
            log.exception("error handling message on %s", topic)

    # -- discovery ---------------------------------------------------------

    def publish_discovery(self) -> None:
        for topic, payload in discovery.all_payloads(self.cfg).items():
            self.client.publish(topic, json.dumps(payload), qos=1, retain=True)

    def _check_stale_discovery(self, topic: str, payload: bytes) -> None:
        """Remove retained discovery left over from a previous configuration."""
        object_id = topic[len(self.device_config_prefix):-len("/config")]
        if object_id == self.node_id or not object_id.startswith(self.node_id + "_"):
            return
        if not payload:
            return
        try:
            data = json.loads(payload)
        except ValueError:
            return
        if (data.get("o") or data.get("origin") or {}).get("name") != discovery.ORIGIN["name"]:
            return

        device = next(
            (d for d in self.cfg.devices.values()
             if discovery.ha_device_id(self.cfg, d.id) == object_id and d.commands),
            None,
        )
        if device is None:
            log.info("removing stale discovery for %s", object_id)
            self.client.publish(topic, b"", qos=1, retain=True)
            return

        current = {e.id for e in actions.entities(device)}
        published = data.get("cmps") or data.get("components") or {}
        stale = {k for k, v in published.items()
                 if k not in current and set(v) - {"p", "platform"}}
        placeholders = {k for k in published if k not in current} - stale
        if stale:
            log.info("removing stale commands %s from %s", sorted(stale), object_id)
            payload = discovery.device_payload(self.cfg, device, removed=stale)
        elif placeholders:
            # Second pass: HA has deleted them, publish the clean config.
            payload = discovery.device_payload(self.cfg, device)
        else:
            return
        self.client.publish(topic, json.dumps(payload), qos=1, retain=True)

    # -- commands ----------------------------------------------------------

    def _handle_command(self, msg) -> None:
        parts = msg.topic.split("/")
        if len(parts) < 2:
            return
        dev_id, cmd_id = parts[-2], parts[-1]
        device = self.cfg.devices.get(dev_id)
        job = actions.make_job(device, cmd_id, self.tx, self.bt) if device else None
        if job is None:
            log.debug("ignoring %s", msg.topic)
            return
        if msg.retain:
            log.warning("ignoring retained command on %s", msg.topic)
            return
        payload = msg.payload.strip().upper()
        label = f"{dev_id}/{cmd_id}"
        if payload == b"PRESS":
            self.sender.submit(label, job)
        elif payload in (b"HOLD", b"RELEASE"):
            if not actions.is_ir_command(device, cmd_id):
                log.warning("%s: HOLD/RELEASE only apply to IR commands", label)
            elif payload == b"HOLD":
                self._start_hold(label, job)
            else:
                self._stop_hold(label)
        else:
            log.warning("ignoring payload %r on %s", msg.payload, msg.topic)

    def _start_hold(self, label: str, job) -> None:
        with self._holds_lock:
            if label in self._holds:
                return  # already repeating
        stop = threading.Event()
        repeat = actions.hold_job(job, stop)

        def run() -> None:
            try:
                repeat()
            finally:  # also when stopped by the safety limit
                with self._holds_lock:
                    if self._holds.get(label) is stop:
                        del self._holds[label]

        with self._holds_lock:
            self._holds[label] = stop
        if not self.sender.submit(f"{label} (hold)", run):
            with self._holds_lock:
                self._holds.pop(label, None)

    def _stop_hold(self, label: str) -> None:
        with self._holds_lock:
            stop = self._holds.pop(label, None)
        if stop is not None:
            stop.set()

