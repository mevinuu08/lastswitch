# Device profiles

A profile is a small text file that says how to talk to one kind of device. The scanner writes one when it can.
You can also write or fix one by hand.

## UPnP devices

See [`examples/wemo-plug.json`](../examples/wemo-plug.json).

| Line | Meaning |
|---|---|
| `format` | always `1` |
| `route` | `"upnp"` |
| `search` | names to ask for on the network; `upnp:rootdevice` means every UPnP device |
| `switch.service` | the service we expect; the device has the last word |
| `switch.get`, `switch.set` | commands that read (`Get...`) and change (`Set...`) the state |
| `switch.argument` | the value those commands use |
| `switch.on`, `switch.off` | what to send |
| `tested_on_real_device` | please change to `true` only when you have seen it work |

## Devices with plain web addresses

If you know addresses that work in a browser, this is enough:

```json
{
  "format": 1,
  "name": "Hall lamp",
  "route": "http",
  "address": "http://192.168.1.50",
  "switch": {
    "on":   {"method": "GET", "path": "/relay/0?turn=on"},
    "off":  {"method": "GET", "path": "/relay/0?turn=off"},
    "read": {"path": "/relay/0", "on_if_contains": "\"ison\":true", "off_if_contains": "\"ison\":false"}
  }
}
```

`method` can be `GET`, `POST` or `PUT`. With `POST` or `PUT` you can add `body` and `type`
(for example `"application/json"`), both as text in quotes. If the answer to `read` contains neither text, or both,
the tool says it does not know, and sends nothing. `read` is always a `GET`.
If the device asks for a password, the tool stops. Because such a device cannot say which commands it has, the tool
shows the addresses and asks before using them; `--yes` skips the question.
