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
| Motorola systems (RMR, MMR): Motorola grants, link control, and patches (regroups): a patch is followed when it carries a listed talk group | dev13-dev16 | system option "Motorola" (on 5 s after a control channel is held) |
| Earlier voice playback: no initial talkgroup-label gate; optional 2 s voice-channel linger | dev16 | playback change in firmware; linger requires system option bit 5 |
| Talk group hold: 3 s on the last talk group after a call | upstream | system "Hold" |
| Listen only: no registration, no transmit on these systems | - | system (never turned on) |

Phase 2 (TDMA) voice is not decoded by the current radio implementation: those calls are refused and shown as such.
Do not assign a voice mode to an entire agency. The supplied MMR export lists several FRV dispatch talkgroups as
Phase 1 (`D`), and FRV Northern was followed during console testing. Check each talkgroup's database entry and the
actual on-air grant. CSV mode labels alone are not an interoperability test.

The current loader accepts up to 64 control-channel entries per system configuration, not 64 sites. A trunked
channel follows its own talkgroup plus up to 32 RX-list talkgroups, or follows all eligible groups. Both MMR and RMR
can be stored, but one receiver does not hear simultaneous calls on both. Statewide site banks and arbitrary
PC-controlled talkgroup selection remain unfinished.

## Needs the PC (programming cable in)

| Feature | Tool |
|---|---|
| Hear the radio on the PC (the cable takes the speaker jack) | `radio_console.py` |
| The radio's screen and keypad on the PC | `radio_console.py` |
| Talk group names (RadioReference exports in `data/trs_tg_<sid>.csv`) | `radio_console.py` |
| Who is talking: radio ID names (`data/radio_ids.csv`) | `radio_console.py` |
| Trunk log: calls, sites, refusals, patches (`logs/`) | `radio_console.py` |
| P25 frequency scan (VFO sweep, not talkgroup scan) | `radio_console.py` |
| Select an existing receive-only trunking profile from a matching codeplug snapshot | `radio_console.py`, Listening menu |
| Optional encryption metadata (no decryption; no algorithm/key IDs) | `radio_console.py` |
| Optional audio transport and playback diagnostics | `radio_console.py` |
| Optional P25 WAV recording with medium saved speech level, independent of PC volume/mute | `radio_console.py`, `audio_recording.py` |
| Automatic screen fitting, manual zoom, retained screenshots, and scrollable controls; visual bugs remain open | `radio_console.py` |
| Phase 2 PC decoding research, not integrated with this console | separate Phase 2 development branches |
| Codeplug: read, edit systems / channels / zones, write | `codeplug_editor.py` |
| Firmware updates | `rfoundry flash` |

Older firmware (dev13-dev15) needed the console to turn the Motorola decode on at each connect; from dev16 the codeplug
option does it on the radio.
