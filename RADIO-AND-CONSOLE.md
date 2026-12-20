# What runs on the radio, and what needs the PC

Open25 on the DM-32UV is a standalone receiver: everything in the first table works out and about, with no cable and
no PC. The PC tools add listening, names and logs while the programming cable is in, and they program the radio.

## On the radio (no PC needed)

| Feature | Since | Set where |
|---|---|---|
| P25 Phase 1 trunking: follows the control channel's voice grants | dev5 | the channel's system (codeplug) |
| Up to 64 control channels per system, a second 4 KB settings block for more systems | dev5 | codeplug |
| Follow every talk group of the system, or only the channel's talk group and RX group list | dev7 | channel: Follow all; RX group list |
| Skip encrypted calls | upstream | system option |
| Site scan: idle 2.5 s on a site, then the next site heard; tries new sites now and then | dev9-dev11 | system option "Scan sites" |
| Site preference (with site scan): a site where a wanted call was followed is kept while calls come (90 s since the last); the scan goes back to the good site heard last first and dwells there 20 s; the 4 latest good sites are remembered | dev23 | system option "Scan sites" |
| Motorola systems (RMR, MMR): Motorola grants, link control, and patches (regroups): a patch is followed when it carries a listed talk group that is not locked out; 24 patches of 16 talk groups, dropped after 90 s of control channel without being named | dev13-dev16, dev36 | system option "Motorola" (on 5 s after a control channel is held) |
| Whole transmissions: playing from the first voice frame, staying 2 s on the voice channel for the next transmission | dev16 | always |
| Dead voice channels skipped: a channel where a follow heard nothing of the site (another site's signal on it, or too weak) is skipped for 15 s; another site's voice on it neither keeps nor ends a call | dev17 | always |
| Call screen: the talk line shows the talk group and its contact name ("TG 10001 Z1 CH2"); a call that plays shows its caller big ("From 315533", with a name from the contacts or ID database), the signal under it; when quiet, the last call ("TG … From …") under "Last activity", dropping the names and "From" before cutting numbers (dev19) | dev18 | always |
| Phase 2 (TDMA) voice on the radio: the 8 kHz receive tap demodulated (equalizer), the granted slot's AMBE+2 frames played by the radio's codec; dead-channel rule counts Phase 2 as voice. dev21: only the channel's own talk groups (its talk group or RX group list, not Follow all), and a talk group whose Phase 2 call gave nothing rests 60 s | dev20-dev21 | always (when the board has the tap and codec) |
| Radio menu Settings > P25 trunking: Skip encrypted, Motorola, Scan sites, Stay for replies for the trunked channel's system, saved in the codeplug and applied at once | dev22 | on the radio |
| Phase 2: up to 2.5 s to lock onto a two-slot channel before voice counts as lost; its counters in the radio status (p25p2.sum), logged by the console with each Phase 2 call | dev22 | always |
| Talk group hold: 3 s on the last talk group after a call | upstream | system "Hold" |
| Listen only: no registration, no transmit on these systems | - | system (never turned on) |
| Explicit (multi-block) group voice grants followed | dev67 | - |
| Phase 2 through fades and weak signals: equalizer held, lock kept 720 ms, lost voice headers recovered, 2 s before a heard call is lost | dev67 | - |
| DMR Tier III channels as zone scan stops: one stop per system (its other channels' talk groups join it), the last control channel hunted first, listen only | dev68 | zone with Tier III channels |
| APX-style talk permit tone: four quick pips before every transmission, analog and digital; off until turned on (Settings > Sound, or the console's Audio box) | dev70 | radio setting |

Phase 2 (TDMA) voice (dev20): two-slot voice channels are followed and played on the radio's own AMBE+2 codec, no
PC needed (receive only; encrypted calls still skipped). Since dev21 only for talk groups in the channel's RX group list (Follow all channels stay Phase 1). RMR's SES, Police and FRV are Phase 2; CFA is Phase 1.
Checked on air 2026-12-06: whole calls play.

## Needs the PC (programming cable in)

| Feature | Tool |
|---|---|
| Hear the radio on the PC (the cable takes the speaker jack) | `radio_console.py` |
| The radio's screen and keypad on the PC | `radio_console.py` |
| Talk group names (RadioReference exports in `data/trs_tg_<sid>.csv`) | `radio_console.py` |
| Who is talking: radio ID names (`data/radio_ids.csv`) | `radio_console.py` |
| Trunk log: calls, sites, refusals, patches (`logs/`) | `radio_console.py` |
| P25 frequency scan (VFO sweep) | `radio_console.py` |
| Call history: talk group, name, talker, length; Play (or double click) plays the recording in the console, over the live audio turned down, with a progress bar; Stop ends it | `radio_console.py` (Calls panel) |
| Call recording: one WAV per call, `recordings/<date>/`, index `recordings/calls.csv` (with the channel); rules by talk group and by channel (each all / only / except a list), joined by both or either; right click a call to always or never record its talk group or channel; a call the radio finds encrypted keeps no file (history: "enc"); shortest kept; Recordings… finds, plays, names and exports them (WAVs, one joined WAV, or a zip); file name pattern in Settings | `radio_console.py` (Record menu, Settings > Recording) |
| Call log: every P25, DMR and FM call in `recordings/calls.csv`, recorded or not (FM: channel, frequency, length, strongest signal); logging and recording are on to start with; FM recording (Record menu or Settings) keeps a WAV only when sound reached the PC, which the cable does not carry for FM, and the console says "FM recording OFF" when FM calls are only logged | `radio_console.py` (Settings > Recording) |
| Settings: audio output and buffer, screen zoom and refresh (normal / slow / off), keypad, history, always on top | `radio_console.py` (Console > Settings) |
| Raw Phase 2 capture (dev24): Phase 2 > Capture raw Phase 2 signal keeps the next Phase 2 call's first 1.5 s of the radio's 8 kHz receive signal, saved as recordings/p2raw/*.wav with the system's seed; replay offline with `p2pc.py --replay FILE --tap` | `radio_console.py` (Phase 2 menu), `tools/p25p2/p2pc.py` |
| Phase 2 (TDMA) decode on the PC: plays and records like the rest; needs the Phase 2 firmware build | `radio_console.py` (Phase 2 menu), or `tools/p25p2/p2pc.py` alone |
| Dual watch (Quick actions: Mark for dual, Dual on/off): two channels in turn, of two zones with dev53, with A/B; not trunked channels | `radio_console.py` |
| Scan activity: the channels a scan stopped on, how often and how long, and steady interference it skips (dev53) | Radio > Scan activity |
| DMR Tier III channel (LCN) table, up to 64; channels the radio found by itself (dev53) | Codeplug editor > Trunked systems > LCN table, Add found channels |
| Boot picture and quick jump keys (dev53) | Codeplug editor > Boot screen; the side key settings |
| Codeplug editing in the console (Codeplug menu): trunked systems, channels, talk groups, RX group lists, zones; read and write the radio with no Python installed, the console letting go of the port meanwhile; a backup before every write, verified after | `radio_console.py` + `codeplug_editor.py` |
| Talk groups from RadioReference: import a `trs_tg_<system>.csv` export (filter, hide encrypted), into the codeplug and an RX group list | Codeplug editor > Talk groups |
| Import a Uniden scanner's favorites from a ProScan export: conventional channels the radio can receive as receive-only FM, P25 trunked sites as listen-only systems, a zone per favorites list (frequencies shared between zones) | `tools/import_proscan.py` |
| Add a call's talk group to the codeplug: right click a call in the Calls panel (named, and into an RX group list) | Calls panel |
| Errors logged: anything the console does not catch goes to `logs/console-errors.txt`, a hard crash to `logs/console-crash.txt` | `radio_console.py` |
| The console as one program, no Python needed: `Open25Console.exe` (`--selftest` checks its parts) | `tools/build_console_exe.py` |
| Codeplug: read, edit systems / channels / zones, write | `codeplug_editor.py` |
| Firmware updates | `rfoundry flash` |

Older firmware (dev13-dev15) needed the console to turn the Motorola decode on at each connect; from dev16 the codeplug
option does it on the radio.
