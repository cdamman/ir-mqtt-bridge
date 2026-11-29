# ir-mqtt-bridge

MQTT → IR bridge for a Raspberry Pi with a MATRIX Creator hat. It replays raw
`ir-ctl` captures and exposes each IR device to Home Assistant through
**MQTT discovery** only (no code on the HA side).

- One **HA device per appliance** (Denon PMA-600NE, Bose, …), linked through
  `via_device` to a parent "IR MQTT Bridge" device (*Status* entity).
- One **button** entity per code file (`power.txt` → *Power* button).
- Transmissions are serialized on the shared emitter (one frame at a time).
- Availability on `<base_topic>/availability` (`online` / `offline` via Last Will).

## Hardware and kernel

| Role        | BCM GPIO | Overlay                            |
|-------------|----------|------------------------------------|
| Transmitter | 13       | `dtoverlay=gpio-ir-tx,gpio_pin=13` |
| Receiver    | 16       | `dtoverlay=gpio-ir,gpio_pin=16`    |

To identify the transmitter: `ls -l /sys/class/rc/*/` or `ir-keytable`. The
`ir-mqtt-bridge check` command verifies that the configured device can
transmit (a receiver is reported as an error).

## Installation (MATRIX Pi)

Requires Python 3.7 or later. Everything runs as the `pi` user from a clone
in `/home/pi/ir-mqtt-bridge`.
The IR codes are used directly from the repository's `codes/` directory.

```sh
sudo apt install python3-venv v4l-utils
cd ~
git clone https://github.com/cdamman/ir-mqtt-bridge
cd ir-mqtt-bridge
python3 -m venv venv
venv/bin/pip install -U pip       # old pip cannot install pyproject-only projects in editable mode
venv/bin/pip install -e .
cp config.example.yaml config.yaml    # not tracked by git
chmod 600 config.yaml
```

`pi` must be able to write to the transmitter: check with
`ls -l /dev/lirc0` and `groups pi` (on Raspberry Pi OS, `pi` is normally in
the `video` group that owns the LIRC devices).

Edit `config.yaml` (broker, credentials), then:

```sh
venv/bin/ir-mqtt-bridge -c config.yaml check
venv/bin/ir-mqtt-bridge -c config.yaml send denon_pma600ne vol_up

sudo cp contrib/ir-mqtt-bridge.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now ir-mqtt-bridge
journalctl -u ir-mqtt-bridge -f
```

Update (code and codes):

```sh
cd ~/ir-mqtt-bridge && git pull && sudo systemctl restart ir-mqtt-bridge
```

On the Mosquitto side (HA Pi): create a user for the bridge
(`mosquitto_passwd`) and make sure port 1883 is reachable from the MATRIX Pi.

## Configuration

See [`config.example.yaml`](config.example.yaml).

| Key                         | Description                                            |
|-----------------------------|--------------------------------------------------------|
| `mqtt.host`, `port`, `username`, `password` | Mosquitto broker                       |
| `mqtt.base_topic`           | Topic prefix (default `ir-mqtt-bridge`)                |
| `mqtt.discovery_prefix`     | HA discovery prefix (default `homeassistant`)          |
| `name`                      | Name of the parent device                              |
| `transmitter`               | LIRC transmitter device (default `/dev/lirc0`)         |
| `sender`                    | `lirc` (direct write, default) or `ir-ctl`             |
| `devices.<id>.name`, `manufacturer`, `model` | HA device metadata                    |
| `devices.<id>.codes_dir`    | Directory of `.txt` files, relative to the config file |
| `devices.<id>.carrier`      | Carrier in Hz (default 38000; a `carrier` line in a file takes precedence) |
| `devices.<id>.frame_gap`    | Minimum gap (µs) applied to `timeout` lines between frames |
| `devices.<id>.commands.<cmd>` | Display name (string) or `{name, icon}`              |
| `devices.<id>.bluetooth`    | Optional, see [Bluetooth power control](#bluetooth-power-control) |
| `devices.<id>.sequences`    | Optional, see [Sequences](#sequences)                  |

Device and command ids may only contain letters, digits, `_` and `-`. Any
change (config or codes) requires a `sudo systemctl restart ir-mqtt-bridge`.
New captures go into `codes/<device>/` and are committed to the repository.

## IR codes

Included captures:

| Device          | Commands                                      | Protocol            |
|-----------------|-----------------------------------------------|---------------------|
| Denon PMA-600NE | `power`, `vol_up`, `vol_down`, `mute`, `cd`, `bt` | Kaseikyo 48-bit, 2 frames |
| Bose            | `power`, `vol_up`, `vol_down`                 | NEC 32-bit          |

Capturing a frame:

```sh
ir-ctl -d /dev/lirc1 -r -1 > codes/<device>/<command>.txt
```

Accepted formats: `pulse N` / `space N`, raw `+N -N`, `carrier N`, `#`
comments. `timeout` lines are handled directly: intermediate ones become
inter-frame spaces, the final one is dropped, so the `sed` cleanup is no
longer needed. If the appliance ignores the second frame, set `frame_gap`
(e.g. `45000`) or fix the space by hand in the file.

## MQTT topics

| Topic                                                 | Content                       |
|-------------------------------------------------------|-------------------------------|
| `ir-mqtt-bridge/availability`                         | `online` / `offline` (retained) |
| `ir-mqtt-bridge/<device>/<command>`                   | `PRESS` → transmit            |
| `homeassistant/device/ir_mqtt_bridge/config`          | Bridge discovery              |
| `homeassistant/device/ir_mqtt_bridge_<device>/config` | Appliance discovery           |

- Button `unique_id`: `ir_mqtt_bridge_<device>_<command>`.
- Device-based discovery (HA ≥ 2024.11), published retained and republished
  when `homeassistant/status` goes `online`.
- A device or command removed from the config is deleted from HA on the next
  start (cleanup of retained discovery configs).
- Retained commands are ignored (no replay on reconnect).

The command topic of an IR code also accepts `HOLD` and `RELEASE`: `HOLD`
repeats the code (every 0.1 s after each transmission) until `RELEASE`, with
a safety stop after 10 s if the release is lost. A quick `HOLD` + `RELEASE`
sends the code once. See [Press and hold](#press-and-hold).

Manual test:

```sh
mosquitto_pub -h <broker> -u <user> -P <pass> -t ir-mqtt-bridge/denon_pma600ne/vol_up -m PRESS
```

## Bluetooth power control

Some appliances power on when a paired Bluetooth device connects to them (the
Denon PMA-600NE does, and switches to its Bluetooth input). The bridge uses
this to turn the IR power toggle into two reliable commands:

- **Power on**: connect over Bluetooth, wait `power_on_delay`, disconnect.
  Nothing changes if the appliance was already on (except the input, which
  switches to Bluetooth).
- **Power off**: same as power on, then send the IR `power_command` toggle,
  which can only turn the appliance off.

```yaml
devices:
  denon_pma600ne:
    # ...
    bluetooth:
      mac: "00:19:01:CD:4C:44"   # quoted
      power_on_delay: 14         # seconds, default 14
      power_command: power       # default power
```

Their name and icon can be changed under `commands`, like IR codes:

```yaml
    commands:
      power_on: Allumer
      power_off:
        name: Éteindre
        icon: mdi:power-standby
```

Each action blocks the queue for `power_on_delay` seconds: commands pressed
meanwhile (e.g. an input right after power on) are sent once the appliance
is ready. If the Bluetooth connection fails (for instance because a phone is
connected to the appliance), power off does not send the IR toggle.

One-time pairing as `pi` (disconnect other devices, put the appliance in
pairing mode):

```sh
bluetoothctl
power on
agent on
scan on            # wait for the appliance to appear
pair 00:19:01:CD:4C:44
trust 00:19:01:CD:4C:44
scan off
quit
```

Test: `venv/bin/ir-mqtt-bridge -c config.yaml send denon_pma600ne power_on`.
If `bluetoothctl connect` reports `br-connection-profile-unavailable`, install
an A2DP profile with `sudo apt install bluealsa` and restart `bluetooth`.

## Sequences

A sequence is a button running several commands in order. Steps are command
ids (IR codes or the Bluetooth `power_on` / `power_off` actions) or numbers,
which are delays in seconds:

```yaml
devices:
  denon_pma600ne:
    # ...
    sequences:
      power_on_cd:
        name: Power on + CD
        icon: mdi:disc-player
        steps: [power_on, cd]
      power_on_bt:
        name: Power on + Bluetooth
        icon: mdi:bluetooth-audio
        steps: [power_on, bt]
```

A sequence runs as a single job in the send queue and stops at the first
failing step (e.g. no IR input change if the Bluetooth connection fails).
Sequences cannot contain other sequences.

## Press and hold

A Home Assistant button only sends `PRESS`, without any release event, so
repeating while a button is held needs a dashboard card with press and
release actions, such as [button-card](https://github.com/custom-cards/button-card)
(HACS) with its `press_action` / `release_action`:

```yaml
type: custom:button-card
name: Volume −
icon: mdi:volume-minus
press_action:
  action: call-service
  service: mqtt.publish
  data:
    topic: ir-mqtt-bridge/denon_pma600ne/vol_down
    payload: HOLD
release_action:
  action: call-service
  service: mqtt.publish
  data:
    topic: ir-mqtt-bridge/denon_pma600ne/vol_down
    payload: RELEASE
```

Check the exact action syntax against the button-card documentation of your
version. `HOLD` / `RELEASE` only apply to IR codes, not to Bluetooth actions
or sequences. While a code repeats, other commands wait for the release.

Test from a shell:

```sh
mosquitto_pub -h <broker> -u <user> -P <pass> -t ir-mqtt-bridge/denon_pma600ne/vol_down -m HOLD
sleep 2
mosquitto_pub -h <broker> -u <user> -P <pass> -t ir-mqtt-bridge/denon_pma600ne/vol_down -m RELEASE
```

## Limitations

- Power is a **toggle** with no state feedback: no state entity, buttons only.
  Same for inputs (one button per input). Bluetooth power control gives
  reliable power on / off commands but still no state.
- The MATRIX Creator LEDs have a limited range: line of sight is required.

## Development

```sh
pip install -e . pytest
pytest
ir-mqtt-bridge -c config.yaml --dry-run         # without IR hardware
ir-mqtt-bridge -c config.yaml discovery         # print the payloads
```

## License

[MIT](LICENSE)

