<p align="center">
  <img src="docs/images/banner.svg" alt="LastSwitch: keep using your smart devices after their maker switches off the servers" width="100%">
</p>

Windows, Mac and Linux · free · no account needed · [MIT licence](LICENSE)

**Did the company behind your smart plug, light or speaker switch off its servers?** This tool helps you find out
whether the device can still be used at home, and lets you control it yourself.

| I have a speaker | I have a plug, a light or something else |
|---|---|
| Play songs and internet radio on a Pure Jongo or another network speaker. | Check whether it can still be used, then switch it on and off. |
| You don't need the old app. | You need the maker's old Android app. |
| **[Download for speakers](#speakers)** | **[Check my device](#1-can-my-device-be-saved)** |

Many smart devices listen on your home Wi-Fi. They only *seem* dead because the maker's app insists on the
maker's servers. LastSwitch talks to the device directly instead. It already knows the words speakers understand. For
other devices, it finds them by reading the maker's old app.

It is free, collects nothing, needs no account, and never sends anything to the internet.

> [!NOTE]
> **Early version.** It has been tested with real apps, and with a *simulated* plug and speaker, but **not yet with
> any real device**. See [What doesn't work yet](#what-doesnt-work-yet).

## Speakers

Pure closed the service behind the Pure Connect app in May 2023. Jongo speakers still take commands on your home
Wi-Fi, without a password.

| Your computer | Download | How to open it |
|---|---|---|
| Windows 10 or 11 | **[LastSwitch-Windows.exe](https://github.com/mevinuu08/lastswitch/releases/latest/download/LastSwitch-Windows.exe)** | Double-click it. |
| Mac | **[LastSwitch-Mac.zip](https://github.com/mevinuu08/lastswitch/releases/latest/download/LastSwitch-Mac.zip)** | Open the zip and the folder inside, then double-click LastSwitch. |
| Linux (ordinary PCs) | **[LastSwitch-Linux.tar.gz](https://github.com/mevinuu08/lastswitch/releases/latest/download/LastSwitch-Linux.tar.gz)** | Unpack it, open the LastSwitch folder, then run `./LastSwitch` there. |

There is nothing to install. LastSwitch looks for your speakers and opens this page in your browser, with the songs
from your Music folder. Choose one, and the rest follow. Only your own computer can reach the page.

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="docs/images/speakers-dark.png">
    <img src="docs/images/speakers.png" alt="The speaker page. Kitchen is playing and lit up, with Pause, Next, Stop and volume buttons. Next to it is a list of songs to click, and a box for internet radio." width="100%">
  </picture>
  <br>
  <sub>The speaker page, here with pretend speakers.</sub>
</p>

**Your computer will warn you the first time**, because we have not paid Microsoft or Apple to vouch for this program.

- **Windows:** choose *More info*, then *Run anyway*.
- **Mac:** close the warning, open *System Settings > Privacy & Security*, scroll down and choose *Open Anyway*.
- If it asks whether LastSwitch may use your home network, allow it. The speaker fetches its music from your computer.

You would rather not? Use [Python](#with-python) instead: then you can read everything you run.

## With Python

You need this for plugs, lights and other devices. It also gives you commands for speakers.

- A computer (Linux, Mac or Windows) with [Python](https://www.python.org/downloads/) 3.11 or newer.
- For plugs, lights and other devices, but **not for speakers**: the old Android app, as an `.apk` or `.xapk` file.
  If the app is still on your phone, a "backup APK" app can save it; if it offers to save *all parts* (`.xapk`,
  `.apks`), choose that. This project does not provide or link to company apps.

There is nothing to install. [Download the ZIP](https://github.com/mevinuu08/lastswitch/archive/refs/heads/main.zip),
unpack it, open a terminal in that folder, and type `python3 lastswitch.py` before each command. (On Windows, type
`py` instead of `python3`.) For speakers:

| Command | What it does |
|---|---|
| `speaker web my-music-folder` | Opens the page with buttons. |
| `speaker play my-song.mp3` | Plays a song, or a whole folder. It also takes the web address of an internet radio stream. |
| `speaker pause`, `resume`, `stop` | Pauses, carries on or stops the music. |
| `speaker volume 30` | Sets the volume, from 0 to 100. |
| `speaker status` | Tells you what the speaker is doing. |

With several speakers, add `--device "Kitchen"`; repeat it to let several play together (experimental).
[More about speakers](docs/speakers.md), including how to get a Jongo onto your Wi-Fi without the app.

Not a Jongo? Add `--any-maker` to each command. It then also finds other makers' network speakers and TVs.

No speaker at hand? Run `python3 lastswitch.py simulate --speaker`, and add `--this-computer` to the commands above.

## 1. Can my device be saved?

```
python3 lastswitch.py scan my-old-app.apk
```

You get one of four answers, the reasons, and where in the app each clue was found:

| Answer | Meaning |
|---|---|
| **Likely yes** | The app finds the device on your Wi-Fi and sends it commands directly. |
| **Probably not** | Everything we found goes through the maker's servers. |
| **Locked** | The app seems to need a secret key. This tool stops there, on purpose. |
| **Not enough evidence** | We could not tell. Sometimes with hints worth following up. |

The answer comes from reading the app. It is not a promise about your device. The app is never run.

## 2. Try it without a device

Start a pretend plug in one window:

```
python3 lastswitch.py simulate
```

In a second window, switch it on:

```
python3 lastswitch.py on examples/wemo-plug.json --this-computer
```

## 3. Use a real device

If the answer was "likely yes", save what was learned as a *profile*, then look for your device:

```
python3 lastswitch.py scan my-old-app.apk --profile my-device.json
```
```
python3 lastswitch.py find my-device.json
```

`find` only looks. These change something:

```
python3 lastswitch.py on my-device.json
```
```
python3 lastswitch.py off my-device.json
```

Prefer buttons? `python3 lastswitch.py web my-device.json` opens a small page that only this computer can reach.

After the first search, commands are quick: for a day, LastSwitch remembers where your devices were, and checks
that each is still the same one before using it. `find` always searches again. Bought a second device? Run `find` once.

Your computer and the device must be on the same Wi-Fi. If the search finds nothing but you know the device's
address, add for example `--address http://192.168.1.50:49153/setup.xml`.

> [!WARNING]
> Do not factory-reset a device whose servers are gone. You may not be able to connect it to Wi-Fi again.

## What it will not do

- Break locks, guess passwords, extract secret keys or get around encryption.
- Contact anything outside your home network. (If you give a speaker an internet radio address, the *speaker*
  fetches it.)
- Use a profile with plain web addresses before showing you what it will send and asking.
- Send a UPnP device a command that the device does not itself say it has. (Devices with plain web addresses cannot
  say, so they get exactly what you write in the profile.)

Use it only with devices that are yours. Be careful with profiles from strangers: a profile decides which commands
are sent, so read it first.

## What doesn't work yet

- **No real device has been tried**, neither a plug nor a speaker. The speaker commands do work with
  [Rygel](https://github.com/GNOME/rygel), the open-source player that Jongo speakers have inside, but in a
  much newer version. If you own a Jongo, please [tell us what happens](https://github.com/mevinuu08/lastswitch/issues).
- **Playing on several speakers together is a careful guess**, based on another project's code. It has only been
  tried with pretend speakers.
- **Only on and off** for plugs and lights. No dimming, colours, heating, timers or energy use.
- **A short silence between songs**, about two seconds. Songs play in the order of the list, not shuffled.
- **It cannot connect a device to a new Wi-Fi network.**

<details>
<summary><b>More limits, and how well it has been tested</b></summary>

- The pretend plug copies replies that other projects recorded from real
  Wemo plugs, and the independent [pywemo](https://github.com/pywemo/pywemo) library can control it. That is
  good evidence, not proof.
- **Automatic profiles only for UPnP devices** (the method Wemo uses). For devices with plain web addresses you
  [fill in the profile by hand](docs/profiles.md). Bluetooth, MQTT and private protocols are detected but cannot
  be controlled.
- **It misses things.** In our tests it said "not enough evidence" for several devices that are known to work
  locally, such as Logitech Harmony and Roku. It did find the right hints. [See every result](docs/tested-apps.md).
- **"Likely yes" has been confirmed on one real app only**, Wemo, plus made-up test apps.
- **"Locked" and "probably not" have only been tested with made-up apps.** A real locked device may be reported
  as "not enough evidence", or even as "likely yes" if the lock is hidden in another part of the app.
- Apps made with Flutter, .NET or compiled React Native can only be partly read. The report says so.

</details>

If you have a Wemo plug: [pywemo](https://github.com/pywemo/pywemo),
[Wemo Ops Center](https://github.com/qrussell/wemo-ops-center) and
[Dibby Wemo Manager](https://github.com/K0rb3nD4ll4S/dibby-wemo-manager) already do much more than this tool.
Wemo is here because the right answers are known, so the method can be checked.

## For developers

- [How it decides](docs/how-it-decides.md) · [Profiles](docs/profiles.md) · [Apps tested](docs/tested-apps.md)
- No dependencies beyond Python itself. `pip install .` gives you a `lastswitch` command.
- `lastswitch scan app.apk --json report.json` writes everything for other programs.
- Tests: `pip install '.[test]'`, then `pytest`. They stay on your own computer.

## Thanks

The pretend plug was written from what these projects learned about real ones: pywemo (MIT; its device folder
comes from ouimeaux, BSD) and Dibby Wemo Manager (MIT). The speaker part owes its facts to devicecast (MIT), Rygel
(LGPL), FHEM's DLNARenderer module (GPL) and the King Don Jon blog. No code was copied from any of them.

Not connected with Belkin, Pure or any other maker. Product names belong to their owners. [MIT licence](LICENSE).

Built with **[Webbinger Team](https://github.com/webbingerteam-design)**
