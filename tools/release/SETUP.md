<!-- SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 -->
<!-- Copyright (c) 2026 Open25-DM32 Contributors -->

# Setting up Open25 on a Baofeng DM-32UV ({VERSION})

From a radio on Baofeng's stock firmware to listening to a P25 trunked system, in five steps. The radio ends up
**receive only** on trunked systems: the trunked transmit side is not in this firmware.

> Flashing can leave a radio unusable until it is flashed again. Follow each step; there is no warranty (LICENSE).

## What you need

| Item | Notes |
|---|---|
| A Baofeng DM-32UV | Charged |
| The DM-32 programming cable | The USB serial cable for the radio's side connector. Windows names it a COM port (Device Manager > Ports) |
| A Windows PC | Windows 10 or 11 |
| Baofeng's firmware file `DM32.01.01.049.bin` | First install only. From Baofeng's website (DM-32UV firmware). The radio's voice codec is taken from it on your PC: it is never in this download. Keep the file: flashing it back returns the radio to stock |
| A RadioReference Premium account | Optional: to download a system's talk groups and control channels |

Nothing here contains channels, talk groups or any codeplug: the radio starts empty and you add your own systems.

## 1. Install the firmware

1. Start `Open25Console.exe`. Windows may warn about an unknown publisher: More info > Run anyway.
2. **Console > Install or update firmware...**
3. Choose **Baofeng's stock firmware: first install**, pick the cable's COM port. The firmware is
   `firmware/rfoundry_dm32.bin` in this folder (already filled in).
4. Choose your `DM32.01.01.049.bin`. The wizard checks it and merges the codec into the image on this PC.
5. Put the radio in **update mode**: switch it off, hold **PTT** and **SK1** (the side key just below PTT), switch it
   on while holding both. The green LED lights and the screen stays dark. Release the keys.
6. **Write the firmware**. The radio erases its old firmware (up to 15 s), then the blocks go in, then it restarts.
7. **Check the radio**: once the Open25 home screen shows, the wizard gives the firmware its settings area (the stock
   firmware's data there is saved to `backup/` first). The stock codeplug, the factory calibration and the bootloader
   are never written.

Later updates: the same menu, **Open25 already: update it**. The codeplug is backed up to `backup/` and kept.

## 2. Connect the console

Pick the COM port and **Connect** (or start `Open25Console.exe --port COM5`). The window shows the radio's screen and
keys, and plays its audio on the PC. The cable carries the codeplug too: the console lets go of it while the editor
or the wizard uses it, and connects again after.

## 3. Program a trunked system

**Codeplug > Read from radio** opens the codeplug editor with the radio's (empty) codeplug.

- **Talk groups > Download from RadioReference...**: your RadioReference user name and password (Premium), the
  application key if it asks for one, and the system id: the number in the system's page address, `radioreference.com/db/sid/NNNN`.
  The talk groups are offered for import (encrypted ones are hidden) and saved in `data/`, where the
  console finds their names. For a P25 system the editor then offers to add it under **Trunked systems** with its
  WACN, System ID and every site's control channels (or, if it is there already, to add the control channels it lacks).
  RADIO-REFERENCE.md has the details, and MMR-RMR.md is for Victoria's networks. Without an account: **Import RadioReference CSV...** takes the `trs_tg_<sid>.csv` export, or type them in.
- **Trunked systems**: the P25 system (from the download, or by hand: its WACN and System ID from RadioReference) and its control channels
  (paste the frequencies).
- **RX group lists**: up to 32 talk groups a list.
- **Channels**: a trunked channel on the system with an RX group list (or Follow all); add it to a zone. FM channels
  for conventional services the same way (receive only).
- **Side keys**: what SK1, SK2 and the arrow keys do: Scan, Lock out TG, Hold TG, Monitor, zones, ...

- **Zones** and **Channels** can be edited, reordered and deleted; new FM, P25 and DMR channels are receive only.
- **Import** takes a codeplug `.bin`, an Open25 CSV, a RadioReference CSV or download, or a ProScan export. Imports only
  add. **Export** writes the same CSV, to edit in a spreadsheet.

Then **Write to radio**: the editor backs the radio up first, writes, and checks what it wrote.

## 4. Scan

- A zone can mix FM, P25 conventional and **trunked** channels. The trunked channels of one system make **one stop**
  (at the first of them in the zone), which listens for the talk groups of all of them at once and holds on a call it
  follows. The radio remembers the system's control channel, so later passes find it at once. If the system's
  channels are the zone's only stop, the radio stays on its control channel and follows calls as they come.
- Phase 2 (two-slot) calls are followed only for talk groups in a channel's talk group or RX group list, not through
  **Follow all**. Put the groups you want in the channels' RX group lists (up to 128 per system across the zone).
- Start it with **OK, 6, 1** or a side key set to **Scan**. **Radio > Scan options** in the console sets the listen
  time per channel, priority (back to the start channel between the others) and when the scan moves on.
- On a trunked call: a side key set to **Lock out TG** skips that talk group from then on (press again on its next
  call to let it back in); **Hold TG** follows only it until pressed again. The console's call list does the same
  (right click), and keeps its lockout list to send to the radio each time it connects (the radio forgets it when
  switched off).

## 5. Listen and record

The **Calls** panel lists every call with its talk group name and caller. **Record > Record calls** saves each call as
a WAV (rules by talk group and channel in Recording options). Encrypted calls are never followed or recorded.
`recordings/calls.csv` lists every P25, DMR and FM call, recorded or not; **Record FM calls** in Recording options saves FM
audio too (off to start with).

**Quick actions**, under the keypad, presses the side keys, starts a scan, and locks out or holds the last talk group.
Right click a call and **Name unit...** to name its caller; the editor's **Unit IDs** tab has the whole list.

## Phase 2 (TDMA)

The radio follows Phase 2 calls of its channel's own talk groups and plays them with its own AMBE+2 codec. This is
experimental: the Phase 2 receiver is still being tuned, and calls may break up. Phase 2 voice on the PC is not in this
download.

## DMR trunking (Tier III)

**Trunked systems > New DMR system...** adds a DMR Tier III (ETSI) system: its name, the control channel's color code
and the control channel frequencies (up to 8). The radio learns the system's identity from the control channel and
follows every talk group's call, receive only. Its channels are made like P25 trunked ones. The radio needs a DMR ID
(the system's own ID or the radio's). Experimental: systems that use the standard's signaling are followed; Motorola
Connect Plus is not Tier III and is not followed.

## Going back to stock

Flash Baofeng's `DM32.01.01.049.bin` back with Baofeng's own update tool, or with RadioFoundry's
`dm32_migrate.py flash --image DM32.01.01.049.bin --stock-image` (radio in update mode). Your stock codeplug comes
back as it was: this firmware never wrote it.
