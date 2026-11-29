"""Command line entry point."""

from __future__ import annotations

import argparse
import json
import logging
import signal
import sys
import threading

from . import __version__, actions, config, discovery
from .bluetooth import Bluetooth
from .transmitter import SendQueue, make_transmitter

log = logging.getLogger("ir_mqtt_bridge")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="ir-mqtt-bridge", description=__doc__)
    p.add_argument("-c", "--config", default="config.yaml", help="YAML config file")
    p.add_argument("-v", "--verbose", action="store_true", help="debug logging")
    p.add_argument("--dry-run", action="store_true", help="do not touch the IR device")
    p.add_argument("--version", action="version", version=__version__)
    sub = p.add_subparsers(dest="action")
    sub.add_parser("run", help="run the MQTT bridge (default)")
    sub.add_parser("check", help="validate the config and the transmitter")
    sub.add_parser("discovery", help="print the discovery payloads")
    send = sub.add_parser("send", help="send one command without MQTT")
    send.add_argument("device")
    send.add_argument("command")
    return p


def _cmd_check(cfg: config.Config, args) -> int:
    for dev in cfg.devices.values():
        print(f"{dev.id}: {dev.name} ({len(dev.commands)} commands, {dev.carrier} Hz)")
        for cmd in dev.commands.values():
            print(f"  {cmd.id:<16} {cmd.name:<20} {len(cmd.code.durations):>4} durations"
                  f"  {dev.carrier_for(cmd)} Hz")
        if dev.bluetooth:
            bt = dev.bluetooth
            print(f"  bluetooth {bt.mac}: power_on, power_off "
                  f"(delay {bt.power_on_delay:g} s, IR toggle '{bt.power_command}')")
        for seq in dev.sequences.values():
            steps = " -> ".join(f"{s:g}s" if isinstance(s, (int, float)) else s
                                for s in seq.steps)
            print(f"  {seq.id:<16} {seq.name:<20} sequence: {steps}")
    tx = make_transmitter(cfg.sender, cfg.transmitter, args.dry_run)
    try:
        print(f"transmitter: {tx.check()}")
    except OSError as e:
        print(f"transmitter: ERROR {e}", file=sys.stderr)
        return 1
    return 0


def _cmd_send(cfg: config.Config, args) -> int:
    dev = cfg.devices.get(args.device)
    if dev is None:
        print(f"unknown device '{args.device}'", file=sys.stderr)
        return 2
    tx = make_transmitter(cfg.sender, cfg.transmitter, args.dry_run)
    job = actions.make_job(dev, args.command, tx, Bluetooth(args.dry_run))
    if job is None:
        available = ", ".join(e.id for e in actions.entities(dev))
        print(f"unknown command '{args.command}' (available: {available})", file=sys.stderr)
        return 2
    try:
        job()
    except Exception as e:
        print(f"send failed: {getattr(e, 'stderr', None) or e}", file=sys.stderr)
        return 1
    return 0


def _cmd_run(cfg: config.Config, args) -> int:
    from .bridge import Bridge  # paho is only needed here

    tx = make_transmitter(cfg.sender, cfg.transmitter, args.dry_run)
    try:
        log.info("transmitter: %s", tx.check())
    except OSError as e:
        log.error("transmitter: %s", e)  # keep running, HA will see send errors in logs
    sender = SendQueue()
    sender.start()
    bridge = Bridge(cfg, sender, tx, Bluetooth(args.dry_run))

    def _stop(signum, frame):
        log.info("stopping (signal %d)", signum)
        # Do not block in the signal handler: paho's loop runs in this thread.
        threading.Thread(target=bridge.stop, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    bridge.run()
    sender.stop()
    return 0


def main(argv=None) -> int:
    args = _parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    try:
        cfg = config.load(args.config)
    except config.ConfigError as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2

    action = args.action or "run"
    if action == "check":
        return _cmd_check(cfg, args)
    if action == "send":
        return _cmd_send(cfg, args)
    if action == "discovery":
        payloads = discovery.all_payloads(cfg)
        print(json.dumps(payloads, indent=2, ensure_ascii=False))
        return 0
    return _cmd_run(cfg, args)

