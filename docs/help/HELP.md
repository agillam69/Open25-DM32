<!-- SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 -->
<!-- Copyright (c) 2026 Open25-DM32 Contributors -->

# Open25 for the Baofeng DM-32UV: help

This is the help for the Open25 firmware on the radio and for the Windows program that goes with it,
`Open25Console.exe`: the **console** (the radio on your PC) and its **codeplug editor**.

In the console, **Help > Help contents** (or **F1**) opens this page. Press **F1** in the codeplug editor to jump to
its section.

The screenshots use a made-up demo codeplug. Your channels, zones and talk groups will be your own.

## Contents

1. [What Open25 is](#1-what-open25-is)
2. [Installing and updating the firmware](#2-installing-and-updating-the-firmware)
3. [Using the radio on its own](#3-using-the-radio-on-its-own)
4. [The console](#4-the-console)
5. [Console menus and windows](#5-console-menus-and-windows)
6. [The codeplug editor](#6-the-codeplug-editor)
7. [Scanning, dual watch, lockout and hold](#7-scanning-dual-watch-lockout-and-hold)
8. [Recording calls](#8-recording-calls)
9. [Systems from RadioReference](#9-systems-from-radioreference)
10. [Troubleshooting](#10-troubleshooting)
11. [Where files are kept](#11-where-files-are-kept)

---

## 1. What Open25 is

Open25 turns a Baofeng DM-32UV into a scanner for digital trunked radio systems:

- **P25 Phase 1 trunking.** The radio follows a system's control channel and plays the talk groups you choose.
- **P25 Phase 2 (two-slot TDMA), experimental.** Calls play on the radio itself. They're fine on a strong signal but
  can break up on a weak one.
- **DMR Tier III trunking, experimental.** Each system has a table of up to 64 channels (LCNs).
- **Conventional channels:** FM, DMR, P25 and NXDN. A zone can mix them with trunked channels and be scanned as one.
- **Air band AM receive, GPS, dual watch across zones, scan lists, screen styles and a boot picture.**

On trunked systems the radio **only listens**. It never registers, affiliates or calls. **Encrypted calls are always
skipped**, and nothing in Open25 decrypts them.

The radio works on its own with no PC. Plug in the programming cable and the console adds:
- the radio's screen, keys and audio on the PC
- a list of every call, with talk group names and who is talking
- recording
- the codeplug editor

> Flashing firmware can leave a radio unusable until it is flashed again. You do it at your own risk, and there is no
> warranty.

## 2. Installing and updating the firmware

You need:
- the radio, charged
- the DM-32 USB programming cable
- a Windows 10 or 11 PC
- for a **first install** only, Baofeng's own firmware file `DM32.01.01.049.bin` from Baofeng's website. The radio's
  voice codec is taken from it on your PC. Keep the file: flashing it back is how you return the radio to stock.

Open the wizard with **Console > Install or update firmware...**

![The firmware wizard](images/firmware-wizard.png)

1. **The radio runs:**
   - Choose **Open25 (or RadioFoundry) already: update it** for an update. Your codeplug is backed up to `backup/`
     and kept.
   - Choose **Baofeng's stock firmware: first install** the first time. The wizard then asks for `DM32.01.01.049.bin`
     and merges the codec into the image on your PC.
2. **Cable port:** the programming cable's COM port.
3. **Firmware:** in a release download this is `firmware/rfoundry_dm32.bin`, already filled in.
4. Put the radio in **update mode**:
   1. Switch it off.
   2. Hold **PTT** and **SK1** (the side key just below PTT) and switch it on.
   3. The green LED lights and the screen stays dark. Let go of the keys.
5. Click **Write the firmware**. The old firmware is erased (up to 15 seconds), the new one is written, and the radio
   restarts.
6. When the Open25 home screen shows, click **Check the radio**.

The console lets go of the cable while the wizard uses it, and connects again afterwards.

**Going back to stock:** flash `DM32.01.01.049.bin` with Baofeng's own update tool. Open25 never writes the stock
codeplug, the factory calibration or the bootloader, so your stock settings come back as they were.

## 3. Using the radio on its own

### The home screen

![The radio's home screen](images/radio-home.png)

From the top:
- **Status bar:** the state (IDLE, RX, SCAN), the mode (FM, DMR, P25), the signal and the battery.
- **Zone and position:** "UHF CB REPEATER", channel 1 of 16.
- **Channel:** its number and name, big.
- **Frequency:** the arrow means a repeater (transmit offset).
- **Settings line:** tone, bandwidth, power and squelch.
- **Activity area:** while a call plays it shows the talk group and the caller (with a name from the contacts or ID
  database). When it's quiet, it shows the last call.
- **Bottom line:** what the keys do here. OK opens the menu and * opens the Quick menu.

On a trunked channel the talk line shows the talk group and its name, for example "TG 1001 Fire Dispatch".

### Keys

| Key | What it does |
|---|---|
| Up / Down | The next or previous channel in the zone |
| OK | The main menu |
| * | The Quick menu |
| Back | Back one screen; on Home it clears a message |
| 0-9 on Home | Find a channel, zone or setting by typing |
| SK1, SK2 | What you set under Settings > Keys (or in the editor's Side keys tab) |
| PTT | Unused on trunked channels: the radio never transmits on them |

### The main menu

![The main menu](images/radio-menu.png)

| Item | Use |
|---|---|
| 1 Contacts | The codeplug's contacts and talk groups |
| 2 Messages | DMR text messages received |
| 3 Recent | The calls heard most recently |
| 4 Zones | Pick a zone. The current one is shown on the right |
| 5 Channels | The channels of the current zone |
| 6 Tools | Scan, position (GPS), diagnostics, satellite passes |
| 7 Settings | Everything else |
| 8 Custom Tools | P25 Site Finder, SmartScan and Pager RX (below) |

Press the item's number to go straight to it.

### Tools and Settings

![Tools](images/radio-tools.png) ![Settings](images/radio-settings.png)

- **Tools > Scan** starts or stops a scan of the zone (or of its scan list). **OK, 6, 1** does it from Home.
- **Settings:**
  - Sound, Display, Talk & listen, Privacy, Location, Connections and Power saving: the radio's options.
  - **Keys:** what the side keys do. You can also set them in the editor.
  - **Key lock**.
  - **My radio:** the radio's DMR ID and name.
  - **Settings > P25 trunking:** shown on a trunked channel. It sets Skip encrypted, Motorola, Scan sites and Stay
    for replies for that channel's system.

### The APX-style talk permit tone

With firmware dev70 or later, the radio can play four quick pips before every transmission, on analog and digital
channels. Start talking after them. It is off until you turn it on.

- On the radio: **Settings > Sound > APX-style permit**.
- In the console: tick **APX-style talk permit tone** in the Audio box. It changes the same setting, and the radio keeps
  it when switched off.
- Nothing plays if the radio's beeps are off, or on a channel that has no beeps.

### Custom Tools

**Main menu > 8 Custom Tools** holds three tools, from RadioFoundry Down Under:

- **P25 Site Finder** looks for P25 control channels in a frequency range and shows what each one says about its
  system and site. **Back** ends it.
- **SmartScan** scans the zones you pick and stays on the busy channels.
- **Pager RX** receives POCSAG pages on one frequency (512, 1200 or 2400 baud) and keeps the last ten in an inbox.
  **Range scan** steps through a band and stops where a pager channel is busy; quiet channels are skipped. The
  frequencies are kept when the radio is turned off.

Starting a tool with **OK** goes back to Home with the tool running. Open the tool again to stop it.

### The Quick menu

![The Quick menu](images/radio-quick.png)

Press **\*** on Home. Each tile changes one thing on the current channel: **1** power, **2** squelch, **3** tone,
**4** copy the channel to the VFO, **5** monitor, **7** dual watch, **8** bandwidth, **9** screen brightness.
**0** opens all settings.

## 4. The console

Start `Open25Console.exe`, pick the cable's COM port and click **Connect**. To connect at start-up, run
`Open25Console.exe --port auto`, which uses the first programming cable found.

![The console](images/console-main.png)

### Top row

| Control | Use |
|---|---|
| Port | The cable's COM port |
| Refresh | Look for COM ports again |
| Find radios | Try each port for a radio running Open25 |
| Connect / Disconnect | Take the cable, or let it go so another program can use it |
| New window | A second console window, for a second radio on another cable |

### The radio's screen

The left side is a live copy of the radio's screen. Under it are:
- the channel and the signal strength in dBm
- the connection state
- **Show P25 scan:** a frequency sweep looking for P25 control channels

### Keypad

These buttons press the radio's keys: Menu/OK, Up, Down, Left, Right, Back, 0-9, \* and #. **Monitor** opens the
squelch while held. **Right click** any key for a long press.

### Quick actions

| Button | What it does |
|---|---|
| SK1, SK1 long, SK2, SK2 long | Press the side keys, as you set them in the codeplug |
| Scan on/off | Start or stop a scan |
| Lock out TG | Never follow the last call's talk group again (press again on its next call to let it back in) |
| Hold TG | Follow only the last call's talk group |
| Release hold | Go back to following every talk group |
| Prev zone, Next zone, Home zone | Change zone (Home zone is the first zone in the codeplug) |
| Name talker... | Give the last caller's radio ID a name |
| Mark for dual | Mark this channel as the second channel for dual watch |
| Dual on/off | Watch the marked channel and the current channel in turn |
| Dual A/B | Swap which of the two is selected |

### Audio

**PC volume** and **Mute** change only what the PC plays, not the radio's own speaker. The line under it names the
log file for this session. **Recording off/on** shows whether calls are being saved. The line under it says
what happens to FM calls; **FM recording OFF** in orange means FM calls are only logged.

When the window would be taller than the screen, it stops at the screen's height and gets a scroll bar (the mouse
wheel scrolls it too).

**APX-style talk permit tone** turns the radio's own setting on or off (see section 3). It is grey when the radio's
firmware is older than dev70.

### The Calls panel

Every call is listed with:
- **Time** and **TG** (talk group)
- **Name:** from the codeplug or your RadioReference download
- **Channel**
- **From:** the caller's radio ID, with its name if you have one
- **Sec:** how long the call lasted
- **Rec:** what became of the call: "yes" (recorded; double click to play), "log" (logged only), "no audio"
  (recording was on but no sound reached the PC, so no file was kept) or "enc" (encrypted)

**Double click** a call to play its recording. **Right click** a call for more:
- Play, or Name this recording
- Name unit NNN (the caller)
- Add the talk group to the codeplug
- Lock out the talk group, let it back in, hold on it, or release the hold
- Always or never record this talk group, or this channel

**Play** and **Name...** work on the selected call, **Recordings...** opens the recordings window, and **Clear**
empties the list. Clear doesn't delete any recordings.

## 5. Console menus and windows

### Menus

| Menu | Items |
|---|---|
| Console | Settings...; Install or update firmware...; Open recordings folder; Open logs folder; New window; Close window |
| View | Keypad; Call history; Always on top; Show / hide P25 scan |
| Record | Record calls; Recordings: play, name, export...; Recording options...; Open recordings folder |
| Radio | Scan options (on the radio)...; Locked-out talk groups...; Scan activity... |
| Phase 2 | Decode Phase 2 on the PC; Phase 2 options...; Capture raw Phase 2 signal (next call); Keep capturing every Phase 2 call |
| Codeplug | Codeplug editor...; Read from radio...; Add the selected call's talk group... |
| Help | Help contents (F1); About |

### Settings

**Console > Settings...** has four tabs. **Save** keeps the changes.

![Settings: Recording](images/settings-recording.png)

**Recording:**
- **Record calls:** on or off. On to start with.
- **Folder:** where recordings go. Leave it empty for `recordings/` beside the program.
- **Talk group rule** and **Talk groups:**
  - "all" records every talk group.
  - "only" records just the talk groups listed (for example `30584, 30580-30589`).
  - "except" records all but those.
- **Channel rule** and **Channels:** the same, by channel name or number.
- **Record when:**
  - "both" saves a call only if both rules allow it.
  - "either" saves it if one rule does.
- **Shortest kept (s):** shorter calls are thrown away.
- **Call ends after (s):** a reply within this many seconds of silence goes in the same file.
- **File names:** a pattern made from `{date} {time} {tg} {name} {channel} {from} {who} {kind}`.
- **Log calls without audio:** calls that are not recorded are still listed in the call log (section 8). On to start with.
- **Log FM calls:** lists FM calls too. On to start with.
- **Record FM calls:** saves FM calls as WAV files as well. On to start with. It needs **Record calls** and
  **Log FM calls** on, and is greyed out without them. The orange line under it says when FM calls are only logged.
  The DM-32 plays FM on its own speaker path, which the programming cable does not carry, so an FM call usually
  reaches the PC without sound: it is then logged with Rec "no audio" and keeps no file. Any call with no sound at
  all keeps no file.

![Settings: Audio](images/settings-audio.png)

**Audio:** the PC's output device and the buffer. A bigger buffer means fewer dropouts but more delay. Changes apply at
the next Connect.

![Settings: Interface](images/settings-interface.png)

**Interface:**
- **Screen zoom:** "auto" fits your display.
- **Screen refresh:** "slow" or "off" leaves more of the cable for audio and Phase 2.
- **Keypad**, **Call history** and **Always on top:** show or hide these.

![Settings: Phase 2](images/settings-phase2.png)

**Phase 2:**
- Decode Phase 2 (two-slot) voice on the PC instead of the radio.
- **Both time slots** plays both slots, not only the granted one.
- **Voice library** is the voice decoder. The public download doesn't include it, so Phase 2 on the PC needs one you
  provide. The radio plays Phase 2 on its own without it.

### Recordings

![Recordings](images/saved-calls.png)

**Record > Recordings: play, name, export...**
- **Find** searches the title, talk group, name, channel and caller. **Day** limits the list to one day.
- **Play** and **Stop** play the selected recording.
- **Name...** gives a recording a title.
- **Export selected** saves the selected calls one of three ways:
  - as separate WAV files
  - as one joined WAV
  - as a zip
- **Select all** and **Refresh** work on the whole list.

### Scan options, Scan activity and Locked-out talk groups

**Radio > Scan options (on the radio)...** sets the radio's own scan:
- **Listen time per channel:** how long a quiet channel is listened to (50-1000 ms).
- **Priority:** go back to the start channel after every two others.
- **Move on:** after the hold time, when the signal ends, or never (stop on the first signal).
- **Hold time on a signal** and **Wait after a signal ends**.

**Radio > Scan activity...** lists the channels the scan stopped on for calls, with:
- how often and for how long
- when each was last heard
- the stops it is leaving out as interference: a steady carrier with nothing on it is skipped for 5 minutes

It updates every 10 seconds.

**Radio > Locked-out talk groups...** shows the talk groups that are never followed. The console keeps this list and
sends it to the radio every time it connects, because the radio forgets it when switched off. Select one and remove
it to let it back in.

## 6. The codeplug editor

**Codeplug > Codeplug editor...** opens the editor. **Codeplug > Read from radio...** opens it and reads the radio
first. The editor works on a copy on your PC. Nothing changes on the radio until you click **Write to radio**.

### The top of the window

| Control | Use |
|---|---|
| Port | The cable. The console lets go of it during a read or write and connects again after |
| Read from radio | Read the radio's codeplug into the editor |
| Write to radio | Write the editor's codeplug to the radio. It is checked against the radio afterwards |
| Back up radio first | On by default: the radio's codeplug is saved to `backup/` before every write |
| Open..., Save, Save as... | Codeplug files (`.bin`) on the PC |
| Import | Add from a codeplug `.bin`, an Open25 CSV (channels, zones, talk groups), a RadioReference talk group CSV or download, or a ProScan export (Uniden favorites). Imports only add; they never delete. Motorola CPS import is planned |
| Boot screen... | The picture shown when the radio starts |
| Export | An Open25 CSV (channels, zones, talk groups) to edit in a spreadsheet and import again, or a codeplug `.bin` |
| Close editor (back to console) | Close the editor |

The two bars show how full the codeplug's two settings blocks are, and how many of the 256 system entries are in use.

### Trunked systems

![Trunked systems](images/editor-trunked-systems.png)

On the left is the list of systems. Use **New system...** (P25) or **New DMR system...** (DMR Tier III) to add one,
and **Delete** to remove one.

For a **P25 system**:
- **Name, WACN, System ID** and **Control channel NAC.** Leave a box blank to accept any value. RadioReference gives
  these.
- **Hold after a call (s):** how long the radio stays on a talk group after a call, waiting for a reply.
- **Change site below (dBm):** with site scan, the signal at which the radio looks for a better site. 0 uses the
  radio's own setting.
- **Unit ID on this system:** 0 uses the radio's DMR ID.
- **Skip encrypted calls:** on by default, and recommended.
- **Use only the programmed channel plan:** ignore the plan the control channel announces.
- **Don't register:** the radio never registers in any case. This box is kept for older codeplugs.
- **Scan sites while idle:** move between the system's sites to find a good one.
- **Motorola system:** decodes Motorola grants and patches (for example on Motorola-built state networks).
- **Stay on the voice channel for replies.**
- Click **Apply** after changing any of these.

**Control channels** are hunted in order, and the first is the primary.
- **Add...** adds one, and **Paste list...** takes a list of frequencies.
- **Edit..., Remove, Up** and **Down** work on the selected one.

**Channel plan** is optional, because the radio learns it from the control channel. Fill it in only if a system needs
it.

For a **DMR Tier III system**:
- **LCN table...** holds up to 64 rows of logical channel number and frequency. Mark at least one row as a control
  channel with a "c" after its frequency. Type or paste the table.
- **Add found channels** adds the channels the radio found for itself while following calls.

**Channels on this system** lists the codeplug channels that use the system. **New channel...** makes another.

### Channels

![Channels](images/editor-channels.png)

Every channel, with its mode, frequency, system, Follow all, talk group, RX group list and zones. The buttons:
- **New trunked channel...**, **New FM...**, **New P25...**, **New DMR...** add a channel. New conventional channels
  are receive only.
- **Rename...**, **Edit...** and **Delete** change the selected channel.
- **Follow all on** / **Follow all off:** a trunked channel with Follow all plays every talk group of its system.
  Without it, it plays only its talk group and RX group list.
- **Make trunked...** turns the channel into a trunked one.
- **Talk group...** and **RX group list...** set what a trunked channel listens to.
- **Add to zone** puts the channel in a zone.

### Talk groups

![Talk groups](images/editor-talk-groups.png)

The codeplug's contacts: name, ID, type and what uses each one.
- **New..., Edit..., Delete.**
- **Add to RX group list...**
- **Import RadioReference CSV...** takes a talk group export from RadioReference.
- **Download from RadioReference...** gets them straight from RadioReference (see section 9).

The radio and the console show these names on calls.

### RX group lists

![RX group lists](images/editor-rx-group-lists.png)

A list holds up to 32 talk groups. A trunked channel without Follow all plays its talk group and its list's talk
groups.
- **New list..., Rename..., Delete list** work on the lists on the left.
- **Add talk groups..., Remove, Up** and **Down** work on the talk groups on the right.
- **Use on channels...** sets the list on several channels at once.

Phase 2 calls are followed only for talk groups in a channel's talk group or RX group list, not through Follow all.

### Zones

![Zones](images/editor-zones.png)

On the left are the zones. In the middle are all the channels (type in **Find** to filter them). On the right are the
channels of the selected zone.
- **Drag** channels between the boxes, or **double click** a channel, or use **Add →** and **← Remove**.
- **Move up** and **Move down** (or dragging inside the zone) change the order.
- A zone holds up to 80 channels. Taking a channel out of a zone doesn't delete the channel.
- **New..., Rename..., Delete** work on the zones. The first zone is the Home zone.

### Unit IDs

![Unit IDs](images/editor-unit-ids.png)

Names for radio (unit) IDs. The console uses them to name callers, and so can the radio once they are written to it.
- **Add..., Edit..., Delete.**
- **Import CSV..., Export CSV...**
- Right clicking a call in the console and choosing **Name unit...** adds to this list too.

The list is kept in `data/radio_ids.csv` on your PC.

### Side keys

![Side keys](images/editor-side-keys.png)

What each key does on a **press** and on a **long press**:
- **SK1** is the side key just below PTT, and **SK2** the one below it.
- **P1** and **P2** are the left and right arrow keys. They act on the Home screen only.

| Function | What it does |
|---|---|
| Default | What the key does without Open25's setting (SK1: Monitor) |
| Nothing | Nothing |
| Monitor | Opens the squelch while held (press only) |
| Power level | The next power level |
| Next zone, Prev zone | Change zone |
| Scan | Scan on or off |
| Key lock | Lock or unlock the keys |
| Home zone | The first zone |
| Copy to VFO | The channel into the VFO |
| Dual watch | Dual watch on or off |
| A/B | The other dual watch channel |
| VFO/Channel | Between the channel and the VFO |
| TG name / number | Show the talk group's name or its number first |
| Lock out TG | Lock out the talk group of the trunked call followed now (or last) |
| Hold TG | Hold on that talk group, or release it |
| Night mode | Night mode on or off |
| Scan: list / zone | Scan the zone's scan list, or its own channels |
| Bright / Dark mode | The screen style |
| Quick jump 1-4 | Go straight to a zone and channel, set under **Quick jumps** below |

**Quick jumps:** pick a zone and a channel for each of the four. **Clear** removes one.

Changes go to the radio with **Write to radio**.

### Boot screen

**Boot screen...** sets the picture the radio shows while it starts. A PNG or GIF with flat colours works best. It
is cut to three colours, and black or transparent parts show the screen's background. You see a preview, and the
picture goes to the radio with **Write to radio**. With no picture, the radio shows its built-in mark.

## 7. Scanning, dual watch, lockout and hold

**Scanning a zone**
- Start it with **OK, 6, 1**, with a side key set to **Scan**, or with **Scan on/off** in the console.
- A zone can mix FM, DMR, P25 and trunked channels.
- The trunked channels of one system make **one stop**, which listens for all their talk groups at once and holds on
  a call it follows.
- If one system's trunked channels are the zone's only stop, the radio stays on its control channel and follows calls
  as they come.
- **Scan: list / zone** switches between the zone's scan list and its own channels.
- Steady interference with nothing on it is skipped for 5 minutes. **Radio > Scan activity** shows what was skipped.

**Dual watch** watches two channels in turn. They can be in different zones.
1. Go to the first channel and press **Mark for dual**.
2. Go to the second channel and press **Dual on/off**.
3. **Dual A/B** swaps which one is selected.

Trunked channels can't be used for dual watch.

> **Scan and dual watch:** pressing Scan while dual watch is on turns dual watch off first. The radio is then left on
> dual watch's *selected* channel, and the scan runs in **that channel's zone**. If the selected channel is in
> another zone, the radio seems to jump zones when you press Scan. Turn dual watch off first to scan the zone you are
> looking at.

**Lockout and hold** (trunked calls):
- **Lock out TG** skips the talk group from then on. Press it again on its next call to let it back in.
- **Hold TG** follows only that talk group until you press it again.
- Both are on the side keys, in the console's Quick actions and on the Calls panel's right click menu.
- The console sends its lockout list to the radio every time it connects.

## 8. Recording calls

1. Turn it on with **Record > Record calls**.
2. Each call is saved as its own WAV file in `recordings/<date>/`, with an index in `recordings/calls.csv`.
3. Rules by talk group and by channel are in **Record > Recording options...** (section 5). Right click a call to
   always or never record its talk group or channel.

Encrypted calls are never followed, so they are never recorded.

### The call log

`recordings/calls.csv` lists every P25, DMR and FM call the console hears, recorded or not. A call that was not recorded
has no file name.

- An FM call has no talk group or caller, so it shows the channel, the frequency, its length and the strongest signal.
- The console asks the radio about twice a second, so a very short FM call can be missed.
- Nothing is logged for FM while the monitor is on or the squelch is 0, because the radio then never goes quiet.
- FM calls are recorded only with **Record calls**, **Log FM calls** and **Record FM calls** on, and only when sound
  reached the PC (see Record FM calls above). They have no talk group, so a
  talk group rule of "only" leaves them out unless **Record when** is "either" and the channel rule allows them.

## 9. Systems from RadioReference

![Download from RadioReference](images/editor-rr-download.png)

With a RadioReference **Premium** subscription:
1. Open **Talk groups > Download from RadioReference...**
2. Enter the system id: the number in the system's page address, `radioreference.com/db/sid/NNNN`.
3. Enter your user name and password, and the application key if asked.
   - **Remember** keeps the user name and key on this PC, never the password.
4. The talk groups are offered for import, with encrypted ones hidden. They are also saved in `data/` for the console
   to name calls.
5. For a P25 system, the editor then offers to add the system under **Trunked systems**, with its WACN, System ID
   and every site's control channels. If the system is already there, it offers to add the control channels it lacks.

Without an account, export the talk groups from RadioReference's website as CSV and use **Import RadioReference
CSV...**, or type them in.

## 10. Troubleshooting

| Problem | What to do |
|---|---|
| No COM port in the list | Plug in the cable and click **Refresh**. Device Manager > Ports should show it. Install the cable's driver if it doesn't |
| "Access denied" on the port | Another program has the cable: another console window, the editor, the firmware wizard or a CPS. Close it, or click **Disconnect** there |
| Connected but no sound | Check **PC volume**, **Mute** and Settings > Audio > Output. The console needs firmware of its own version or newer: an older radio gets no sound, only a hint to update |
| The editor's **Write to radio** fails ("Write failed", "reply b'Di'" or similar) | A burst of noise on the cable spoiled one request. Click **Write to radio** again. If it keeps failing, close the console windows, unplug and replug the cable, read the radio and write again. Your backup is in `backup/` |
| Verify fails just after a write | The radio restarts after a write. Wait a few seconds and read it again |
| Side key does something else | Check **Side keys** for both **Press** and **Long press**, then **Write to radio**. Scan with dual watch on: see section 7 |
| The radio won't enter update mode | Switch it fully off. Hold PTT and SK1, switch on, and keep holding until the green LED lights |
| A trunked system plays nothing | Check the WACN, System ID and control channels. Check the channel has Follow all or a talk group / RX group list. Encrypted talk groups are skipped by design |
| Phase 2 calls break up | Phase 2 is experimental: a stronger signal (a better antenna, or a nearer site) helps |
| The console closes unexpectedly | Send `logs/console-errors.txt` and `logs/console-crash.txt` with your report |

## 11. Where files are kept

The console keeps its files in `C:\o25` if that folder exists, otherwise beside `Open25Console.exe`:

| Folder or file | What |
|---|---|
| `backup/` | The radio's codeplug from before every write and every firmware update |
| `codeplugs/` | Codeplugs read from the radio |
| `recordings/` | Recorded calls, by date, with `calls.csv` |
| `logs/` | Trunk logs, errors, crash reports |
| `data/` | Talk group names (`trs_tg_<sid>.csv`) and unit names (`radio_ids.csv`) |
| `console_settings.json` | The console's settings |

Keep `backup/` safe: it is how you put a codeplug back.
