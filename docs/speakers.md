# Speakers

Made for the Pure Jongo family (S3, T2, T4, T6, A2 and the X versions). Other makers' network speakers and TVs that
use the same public standard (UPnP / DLNA) can be used by adding `--any-maker`.

**Not yet tried on a real speaker.** See [where this comes from](#where-this-comes-from).

## Getting a Jongo onto your Wi-Fi without the app

These are [Pure's own steps](https://support.pure-audio.com/en/kb/articles/connecting-jongo-to-your-home-network),
shortened. LastSwitch is not involved.

1. Switch the speaker on and wait for the green light. Press its Wi-Fi button.
2. On your phone or computer, join the Wi-Fi network whose name starts with "Jongo".
3. Open `http://192.168.1.1` in a browser, choose your home Wi-Fi, enter its password and save.
4. Join your home Wi-Fi again yourself.

One owner reports that Jongo speakers only work with 2.4 GHz Wi-Fi.

## Commands

| Command | What it does |
|---|---|
| `speaker find` | Lists the speakers. Changes nothing. |
| `speaker status` | Playing, paused or stopped, and how loud. |
| `speaker play song.mp3` | Plays a file from this computer. Keep the window open; Ctrl+C stops the music. |
| `speaker play my-folder` | Plays all the music in a folder, one song after another. |
| `speaker play http://...` | Plays an internet radio stream. The speaker goes on by itself. |
| `speaker pause`, `resume`, `stop` | As they say. |
| `speaker volume 30` | 0 to 100. |
| `speaker web my-music-folder` | Opens a page with buttons. The folder is optional; without it you get radio only. |

If you have the [ready-made download](../README.md#speakers), a double-click opens the page and you need none of these.

Put `python3 lastswitch.py` before each (`py lastswitch.py` on Windows).

- `--device "Kitchen"` picks a speaker by name. Repeat it to play on several together; the first one leads.
- `--everywhere` means all speakers that are found.
- After the first search, commands no longer search for a day. `speaker find` and `--everywhere` always do. If you
  add a speaker, run `speaker find` once.
- On the page, songs from this computer play as long as LastSwitch keeps running. Closing it (Quit, or Ctrl+C) stops them.
- On the page, the song you choose is followed by the rest of the list. If somebody stops the speaker, with its own
  buttons or another app, nothing follows. LastSwitch cannot always tell: a stop in the last ten seconds of a song looks
  like its end, and so may any stop on a speaker that does not say how long its songs are.
- When a song should be over, the page loads itself again to show the next one. What you were typing or ticking at that
  moment is lost.
- For radio, use the address of the *stream*, not of the station's web page. Old speakers often cannot open
  `https://` addresses.

## If it does not work

- **Nothing found:** the speaker and the computer must be on the same Wi-Fi, not a guest network. Try again with
  `--seconds 30`; some speakers answer slowly.
- **"It could not reach the music":** your computer's firewall may be blocking the speaker. If it asks whether
  LastSwitch or Python may use the *private* network, allow it.

## What happens to your file

A speaker fetches its music itself. So while a file plays, your computer offers that one file, at a secret address,
only to the chosen speakers. Nothing else can be fetched, and it ends with the music. The file's name is sent to the
speaker as the title.

## What is remembered

Only the id and home address of each device found, for one day, in a file on your computer that only you can read:
`~/.cache/lastswitch` (Linux), `~/Library/Caches/lastswitch` (Mac) or `%LOCALAPPDATA%\lastswitch` (Windows). You can
delete it at any time.

## Where this comes from

| Part | Source |
|---|---|
| The speaker's services and addresses | [devicecast](https://github.com/jamesmorgan/devicecast) (MIT), recorded from a real Jongo S3, T4 and T6 |
| Play, pause, stop, volume | The public UPnP standard, checked against [Rygel](https://github.com/GNOME/rygel), the player inside a Jongo |
| Playing together | The order of commands in [FHEM's DLNARenderer module](https://github.com/fhem/fhem-mirror/blob/master/fhem/FHEM/98_DLNARenderer.pm), and [an owner's notes](https://kingdonjon.blogspot.com/2020/10/more-jongo-music.html). No code was copied. |

How a Jongo names the values of its "playing together" commands was not recorded anywhere we could find. So
LastSwitch reads the names from the speaker itself, and stops if they do not fit what it expects.
