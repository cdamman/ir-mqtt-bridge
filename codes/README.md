# IR codes

One subdirectory per device, one `<command>.txt` file per command (raw
`ir-ctl` capture). The file name is the command id.

```
ir-ctl -d /dev/lirc1 -r -1 > codes/<device>/<command>.txt
```

The `timeout` lines left by `ir-ctl` are handled by the bridge: intermediate
ones become inter-frame spaces, the final one is dropped. The `sed` cleanup is
therefore no longer needed (it does no harm either).

