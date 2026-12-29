# Apps tested

Tested December 2026. The apps are not included here. "Truth" is what others have documented, not what this tool
says.

| App | Version | Scanner's answer | Truth | Right? |
|---|---|---|---|---|
| Belkin Wemo | 1.30.2 | **Likely yes**: `basicevent`, `GetBinaryState`, `SetBinaryState` | Local control, [pywemo](https://github.com/pywemo/pywemo) | Yes |
| Bose SoundTouch | 27.0.2 | Not enough evidence; hint `_soundtouch._tcp` | [Local control exists](https://github.com/CharlesBlonde/libsoundtouch) | Missed |
| Sengled Home | 2.8.3 | Not enough evidence; hint UDP port 9080 | Cloud; revived with [a replacement local server](https://github.com/FalconFour/HA-Sengled-Local-Server-AddOn) | Cautious |
| Yeelight | 3.5.4 | Not enough evidence; hints | [Local control exists](https://gitlab.com/stavros/python-yeelight) | Missed |
| Logitech Harmony | 5.7.17 | Not enough evidence; hint port 8088 | [Local control exists](https://github.com/Harmony-Libs/aioharmony) | Missed |
| Roku | 8.10.2 | Not enough evidence; hint `roku-com:service:ecp` | [Local control exists](https://developer.roku.com/docs/developer-program/dev-tools/external-control-api.md) | Missed |
| Neato Robotics | 3.0.0 | Not enough evidence | Cloud; revived with [a replacement server](https://github.com/vacuula/vacuula) | Cautious |
| Flatleaf, Pip and Paper, Duolingo, CamScanner, Focus Friend | | Not enough evidence | Not device apps | Yes |

So far: **no false promises, but several misses.** That is the intended side to err on.

The rules were written while looking at Wemo, SoundTouch and Sengled. Yeelight, Harmony, Roku and Neato were
scanned for the first time after the rules were finished. Afterwards only wording and safety against damaged files
changed, plus a rule that a device key beside the commands counts as a lock, and one Apple service name was
marked as not belonging to a maker. A later review made several rules stricter (see the history); every answer in this
table stayed the same.

CamScanner also shows hints, because it really does look for other computers on your Wi-Fi.

## The Wemo app used

`com.belkin.wemoandroid` 1.30.2 (build 817), 61,538,808 bytes

- SHA-256 `64f9c496b6c81f6113c7efe51aed6de5b013f529ad9596b50d64de779cf16183`
- Signed by `CN=Belkin, OU=SWE, O=Belkin, L=LA, ST=CA, C=US`, certificate SHA-1
  `9ff0abb018332940bc71e8ee1f683ab07e1f0da1`. The signature is valid.
- Downloaded from the Aptoide app store, whose listing has the same file checksum and certificate and says it
  matches Google Play. Belkin does not publish its certificate, so this was not confirmed with Belkin.

## Repeat the checks

Put the apps in a folder (keeping the `package-version.apk` names) and run:

```
LASTSWITCH_APPS=/path/to/apps LASTSWITCH_PYWEMO_SOURCE=/path/to/pywemo pytest
```
