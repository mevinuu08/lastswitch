# How the scanner decides

1. **Open the app** in memory. Nothing is unpacked to disk or run. Size limits guard against hostile files.
2. **Collect clues** from program code, web pages inside the app, and native libraries: UPnP service names and
   commands, SSDP and mDNS searches, direct addresses, MQTT topics, Bluetooth IDs, servers, encryption.
   Each clue keeps its file, class and method, and what function the text is handed to.
3. **Sort out who wrote it.** Clues that only occur in well-known libraries (ads, casting to TVs, crash
   reports) are kept in the full report but do not count.
4. **Decide**, by fixed rules in [`verdict.py`](../src/device_reviver/verdict.py):

| Answer | All of this is needed |
|---|---|
| Likely (UPnP) | a service name of this maker + commands looked up by name + a network search |
| Likely (web address) | a search for something only this maker uses + a direct address with a control-like path |
| Locked | signs of a direct link + encryption or a device key **in the same class** |
| Needs the cloud | an online device service + the app sets up devices + no sign of a direct link + everything was readable |
| Not enough evidence | anything else |

**Scrambled apps.** Most apps have their function names replaced by letters. A function that looks up a device
command still has a recognisable shape: one text in, one object out, and it is handed many words like `SetThis`
and `GetThat`. The scanner looks for the shape, not the name.

**Which service?** Many apps never say which service a command belongs to; they look through the device's own
list. The scanner names the most likely one and says why. The controller then reads the device's list and uses
the service that really has the commands.

**What is assumed.** That on is `1` and off is `0`, as UPnP devices usually do. The profile says so.
