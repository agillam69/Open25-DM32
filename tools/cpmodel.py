#!/usr/bin/env python3
# SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
# Copyright (c) 2026 Open25-DM32 Contributors
"""A codeplug image as the editor sees it: channels, contacts and zones (open-firmware-cps.md 7) and the trunked
systems, their control channels, sites and plan rows and the channel tags of the settings area
(codeplug-settings.md, channel-modes.md 2 and 7, p25-codeplug.md).

The image is the flat file cps_client.py reads and writes (file offset = flash address, the EEPROM image at 0).
Saving lays the settings area over its two 4 KB blocks the way rfkv_pack.py does: everything but the system entries
in the first block, the entries in the second (r15-trunk-dev5 firmware and later), any overflow back in the first.

Nothing here turns transmitting on: new systems are listen only and new trunked channels receive only.
"""
import struct
import zlib

# ── the image ──
IMAGE_SIZE = 0x120000
CHANNEL_SIZE = 56
CHANNELS_PER_BANK = 128
CHANNELS_MAX = 1024
CONTACT_BASE = 0xA7620          # contact 1: flash image 0x87620 + the 128 KB offset
CONTACT_SIZE = 24
CONTACTS_MAX = 1024
ZONE_BITMAP = 0x8010
ZONE_DATA = 0x8030
ZONES_MAX = 68
RXL_COUNTS = 0xAD620            # RX group lists: flash image 0x8D620 + the 128 KB offset
RXL_DATA = 0xAD6A0

# ── the settings area ──
AREA, CONT, SECTOR, HDR = 0xE000, 0xF000, 0x1000, 16

# Side keys (firmware core/input/keyassign.h): the open-firmware codeplug's ten quick-key slots at EEPROM 0x7524, ten
# u16 LE. Slot 0 the marker (layout 2), slot 1 + role: the press function in the low byte, the long press in the high.
# DM-32UV roles: its side keys SK1, SK2, then the arrow keys P1 (left) and P2 (right), which act on Home only.
QUICK_KEYS, KEYASSIGN_MARKER = 0x7524, 0x4B02
KEY_ROLES = ("SK1", "SK2", "P1", "P2")
# The functions offered (stored values: append only in the firmware). Listen only: the transmit ones (Talk target,
# Emergency, Tone burst, Call back) are left out
KEY_FNS = {0: "Default", 1: "Nothing", 2: "Monitor", 4: "Power level", 5: "Next zone", 6: "Prev zone", 7: "Scan",
           11: "Key lock", 13: "Home zone", 14: "Copy to VFO", 15: "Dual watch", 16: "A/B", 17: "VFO/Channel",
           19: "TG name / number", 20: "Lock out TG", 21: "Hold TG",
           22: "Night mode", 23: "Scan: list / zone", 24: "Bright / Dark mode",
           25: "Quick jump 1", 26: "Quick jump 2", 27: "Quick jump 3", 28: "Quick jump 4",
           30: "Channel Announce"}
KEY_BOOT = 0x8101        # Open25 (dev53): the boot picture (boot_picture.py), kept in the second block
KEY_JUMPS = 0x8100       # Open25 (dev53): 4 x (zone index + 1, position in the zone + 1); 0 0 not set
KEY_PRESS_ONLY = {2}        # Monitor needs the key held: a press only
KEY_NOT_HOME = {2}          # ... and never on an arrow key
ROOM = SECTOR - HDR
K_SYS, K_ENT, K_SEC, K_TAG = 0x0100, 0x0200, 0x0300, 0x0400
ENTRY_KEYS = 256
T3_TABLE_MAX = 64     # RADIO_T3_CHANS (channels per Tier III system the radio takes)
T3_CTRL_MAX = 4       # control channels among them it hunts

KIND_NAMES = {2: "P25 conv", 3: "P25 trunk", 4: "NXDN", 1: "DMR trunk"}
SYS_TYPES = {1: "DMR Tier III", 2: "NXDN", 3: "P25 trunked", 4: "P25"}
CLS_CHANNEL, CLS_SITE, CLS_PLAN = 0, 1, 2
KIND_P25_TRUNK = 3
KIND_P25_CONV = 2
KIND_DMR_TRUNK = 1
# DMR Tier III system options (dmr-trunking-codeplug.md 1)
T3_ALL_CALLS, T3_EMERGENCY, T3_ALL_GROUPS, T3_LEARN, T3_PRIVATE = 0x0002, 0x0004, 0x0008, 0x0010, 0x0020
TAG_TX, TAG_BASE_OWN, TAG_FALLBACK = 0x01, 0x02, 0x04
FOLLOW_ALL = 0x01
OPT_SKIP_ENC, OPT_PLAN_ONLY, OPT_NO_REG, OPT_SITE_SCAN, OPT_MOTOROLA, OPT_LINGER = 0x01, 0x02, 0x04, 0x08, 0x10, 0x20
SYS_TX = 0x02


class CodeplugError(Exception):
    pass


# ── encodings ──
def name_check(name):
    """channel-modes.md 2.2: FNV-1a over the 16 stored name octets, from the first 0x00/0xFF on taken as 0"""
    raw = name.encode("ascii", "replace")[:16] if isinstance(name, str) else bytes(name[:16])
    h, end = 2166136261, False
    for i in range(16):
        c = 0 if end or i >= len(raw) else raw[i]
        if c == 0xFF:
            c = 0
        end = end or c == 0
        h = ((h ^ c) * 16777619) & 0xFFFFFFFF
    return (h ^ (h >> 16)) & 0xFFFF


def name_bytes(name, n=16):
    raw = name.encode("ascii", "replace")[:n]
    return raw + b"\xff" * (n - len(raw))


def name_str(b):
    return bytes(b).split(b"\xff")[0].split(b"\0")[0].decode("ascii", "replace")


def bcd_freq(hz):
    units = int(round(hz / 10))
    if not 0 < units < 10 ** 8:
        raise CodeplugError(f"frequency {hz} Hz out of range")
    return int(str(units), 16).to_bytes(4, "little")


def freq_hz(b):
    s = f"{int.from_bytes(bytes(b), 'little'):08x}"
    return int(s) * 10 if s.isdigit() else 0


def bcd_id(n):
    return int(f"{n:08d}", 16).to_bytes(4, "big")


def id_of(b):
    s = bytes(b).hex()
    return int(s) if s.isdigit() else 0


def parse_area(b):
    """[(key, value)] of a valid settings block and its continuation offset; (None, 0) if not one"""
    b = bytes(b)
    if b[:4] != b"RFKV" or b[4] != 1:
        return None, 0
    hdr, n = b[5], struct.unpack_from("<H", b, 6)[0]
    if hdr < HDR or hdr + n > SECTOR or zlib.crc32(b[hdr:hdr + n]) != struct.unpack_from("<I", b, 8)[0]:
        return None, 0
    out, at = [], 0
    while at < n:
        if n - at < 4:
            return None, 0
        k, ln = struct.unpack_from("<HH", b, hdr + at)
        if ln > n - at - 4:
            return None, 0
        out.append((k, bytes(b[hdr + at + 4:hdr + at + 4 + ln])))
        at += 4 + ln
    return out, struct.unpack_from("<I", b, 12)[0]


def build_area(entries, cont_off):
    data = b"".join(struct.pack("<HH", k, len(v)) + v for k, v in entries)
    if len(data) > ROOM:
        raise CodeplugError(f"{len(data)} bytes of settings do not fit a block's {ROOM}")
    return b"RFKV" + bytes([1, HDR]) + struct.pack("<HII", len(data), zlib.crc32(data), cont_off) + data + \
        b"\xff" * (ROOM - len(data))


def kv_size(entries):
    return sum(4 + len(v) for _, v in entries)


# ── records ──
class System:
    """A system record (channel-modes.md 7.1); P25 trunked's block (p25-codeplug.md 3) as fields, other types raw"""

    def __init__(self, n, v=None):
        self.n = n
        v = bytearray(v or b"")
        if len(v) < 28:
            v += bytes(28 - len(v))
        self.type, self.flags, self.sharing, self.idlen = v[0], v[1], v[2], v[3]
        self.own_id = struct.unpack_from("<I", v, 4)[0]
        self.fb_chan, self.fb_check = struct.unpack_from("<HH", v, 8)
        self.name = name_str(v[12:28])
        blk = bytes(v[28:])
        self.raw_block = blk
        if self.type == KIND_P25_TRUNK:
            b = bytearray(blk) + bytes(max(0, 10 - len(blk)))
            self.wacn = int.from_bytes(b[0:3], "little")
            self.sysid = struct.unpack_from("<H", b, 3)[0]
            nac = struct.unpack_from("<H", b, 5)[0]
            self.nac = nac & 0xFFF if nac & 0x8000 else None
            self.options, self.hold_s = b[7], b[8]
            self.roam_dbm = struct.unpack_from("<b", b, 9)[0]
            self.tail = bytes(b[10:]) if len(blk) > 10 else b""

    @classmethod
    def new_p25(cls, n, name):
        s = cls(n, bytes([KIND_P25_TRUNK, 0, 0, 5]) + bytes(24))
        s.name = name
        s.wacn, s.sysid, s.nac = 0xFFFFFF, 0xFFFF, None
        s.options, s.hold_s, s.roam_dbm, s.tail = OPT_SKIP_ENC, 2, 0, b""
        return s

    @classmethod
    def new_t3(cls, n, name, cc=1, options=T3_LEARN | T3_ALL_GROUPS | T3_EMERGENCY):
        """A DMR Tier III system (dmr-trunking-codeplug.md 1), listen only: by default the identity learned from the
        first control channel heard, every talk group's grant followed, the plan learned from the control channel"""
        if not 0 <= cc <= 15:
            raise CodeplugError("color code 0-15")
        s = cls(n, bytes([KIND_DMR_TRUNK, 0, 0, 4]) + bytes(24))
        s.name = name
        s.raw_block = struct.pack("<BHBBHBIHBBIbBB", 2, 0, 1, cc, options & 0x17FE, 0, 0, 0, 0, 0, 0, 0, 0, 0)
        return s

    def t3_fields(self):
        """A Tier III block's (model, net, category, color code, options, roam dBm), None for another type"""
        b = bytes(self.raw_block) + bytes(max(0, 23 - len(self.raw_block)))
        if self.type != KIND_DMR_TRUNK:
            return None
        model, net, cat, cc, opts = struct.unpack_from("<BHBBH", b, 0)
        return model, net, cat, cc, opts, struct.unpack_from("<b", b, 20)[0]

    @property
    def listen_only(self):
        return not self.flags & SYS_TX

    def encode(self):
        head = bytes([self.type, self.flags & ~SYS_TX & 0xFF, self.sharing, self.idlen]) + \
            struct.pack("<IHH", self.own_id, self.fb_chan, self.fb_check) + name_bytes(self.name)
        if self.type != KIND_P25_TRUNK:
            return head + self.raw_block
        nac = 0 if self.nac is None else 0x8000 | (self.nac & 0xFFF)
        return head + (self.wacn & 0xFFFFFF).to_bytes(3, "little") + struct.pack(
            "<HHBBb", self.sysid & 0xFFFF, nac, self.options, self.hold_s, self.roam_dbm) + self.tail


class Entry:
    """A system entry (channel-modes.md 7.2)"""

    def __init__(self, v):
        v = bytes(v)
        self.sys, self.cls, self.group, self.flags = v[0], v[1], v[2], v[3]
        self.body = bytearray(v[4:])

    def encode(self):
        return bytes([self.sys, self.cls, self.group, self.flags]) + bytes(self.body)

    # class 0 channel
    @classmethod
    def control(cls, sysn, rx_hz, tx_hz=0, chan=0, group=0):
        return cls(bytes([sysn, CLS_CHANNEL, group, 1]) + struct.pack("<HII", chan, rx_hz, tx_hz))

    @property
    def is_control(self):
        return self.cls == CLS_CHANNEL and self.flags & 1

    def chan_fields(self):
        b = bytes(self.body) + bytes(max(0, 10 - len(self.body)))
        return struct.unpack_from("<HII", b, 0)

    def set_chan_fields(self, chan, rx_hz, tx_hz):
        tail = bytes(self.body[10:])
        self.body = bytearray(struct.pack("<HII", chan, rx_hz, tx_hz) + tail)

    # class 1 site
    def site_fields(self):
        b = bytes(self.body) + b"\xff\xff"
        return b[0], b[1]

    # class 2 plan row
    def plan_fields(self):
        b = bytes(self.body) + bytes(max(0, 18 - len(self.body)))
        base, spacing, off, bw = struct.unpack_from("<IIiI", b, 0)
        return base, spacing, off, bw, b[16], b[17]

    @classmethod
    def t3_channel(cls, sysn, rx_hz, tx_hz=0, lcn=0, cc=0xFF, control=False):
        """A Tier III system channel (dmr-trunking-codeplug.md 2): LCN, MS receive and transmit Hz, color code (0xFF
        the system's); control: hunted as a control channel"""
        return cls(bytes([sysn, CLS_CHANNEL, 0xFF, 1 if control else 0]) + struct.pack("<HIIB", lcn, rx_hz, tx_hz, cc))

    @classmethod
    def plan(cls, sysn, iden, base, spacing, off, bw, tdma=0, slots=0):
        return cls(bytes([sysn, CLS_PLAN, iden, 0]) + struct.pack("<IIiIBB", base, spacing, off, bw, tdma, slots))

    @classmethod
    def site(cls, sysn, group, rfss=0xFF, site=0xFF):
        return cls(bytes([sysn, CLS_SITE, group, 0, rfss, site]))


class Channel:
    def __init__(self, cp, n):
        self.cp, self.n = cp, n
        self.bitmap, self.addr = channel_addr(n)

    @property
    def used(self):
        i = (self.n - 1) % CHANNELS_PER_BANK
        return bool(self.cp.img[self.bitmap + i // 8] >> (i % 8) & 1)

    @property
    def rec(self):
        return self.cp.img[self.addr:self.addr + CHANNEL_SIZE]

    @property
    def name(self):
        return name_str(self.rec[0:16])

    @property
    def rx_hz(self):
        return freq_hz(self.rec[0x10:0x14])

    @property
    def tx_hz(self):
        return freq_hz(self.rec[0x14:0x18])

    @property
    def dmr(self):
        return self.rec[0x18] == 1

    @property
    def rx_only(self):
        return bool(self.rec[0x33] & 0x04)

    @property
    def contact(self):
        return int.from_bytes(self.rec[0x2E:0x30], "little")

    @property
    def rx_list(self):
        return self.rec[0x2B]

    @property
    def tag(self):
        return self.cp.tags.get(self.n)

    def live_tag(self):
        """The tag when it is this channel's (its name check matches), else None"""
        t = self.tag
        if t is None or len(t) < 5 or t[0] in (0, 0xFF):
            return None
        return t if struct.unpack_from("<H", t, 2)[0] == name_check(self.name) else None

    @property
    def kind(self):
        t = self.live_tag()
        return t[0] if t else None

    @property
    def system(self):
        t = self.live_tag()
        return t[1] if t and t[1] != 0xFF else None

    def params_at(self):
        t = self.live_tag()
        return 9 if t and t[4] & TAG_FALLBACK else 5

    @property
    def follow_all(self):
        t = self.live_tag()
        at = self.params_at()
        return bool(t and len(t) > at and t[at] & FOLLOW_ALL)

    def mode_text(self):
        k = self.kind
        if k:
            return KIND_NAMES.get(k, f"kind {k}")
        return "DMR" if self.dmr else "FM"


def channel_addr(number):
    i = number - 1
    bank = i // CHANNELS_PER_BANK
    bitmap = 0x3780 if bank == 0 else 0x9B1B0 + (bank - 1) * (16 + CHANNELS_PER_BANK * CHANNEL_SIZE)
    return bitmap, bitmap + 16 + (i % CHANNELS_PER_BANK) * CHANNEL_SIZE


# ── the codeplug ──
class Codeplug:
    def __init__(self, img):
        self.img = bytearray(img)
        if len(self.img) < IMAGE_SIZE:
            self.img += b"\xff" * (IMAGE_SIZE - len(self.img))
        first, off = parse_area(self.img[AREA:AREA + SECTOR])
        if first is None:
            first, off = [], 0
            self.had_area = False
        else:
            self.had_area = True
        cont = []
        if off == CONT:
            cont, _ = parse_area(self.img[CONT:CONT + SECTOR])
            if cont is None:
                raise CodeplugError("the settings area names a second block at 0xF000 that isn't valid")
        seen, keys = set(), []
        for k, v in first + cont:          # the firmware's view: the first block's copy of a key wins
            if k not in seen:
                seen.add(k)
                keys.append((k, v))
        self.systems = {}
        self.entries = []
        self.tags = {}
        self.other = []
        for k, v in keys:
            if K_SYS <= k < K_SYS + 0xFF:
                if v and v[0] not in (0, 0xFF):
                    self.systems[k - K_SYS] = System(k - K_SYS, v)
            elif K_ENT <= k < K_ENT + ENTRY_KEYS:
                if len(v) >= 4:
                    self.entries.append(Entry(v))
            elif K_TAG <= k < K_TAG + CHANNELS_MAX:
                self.tags[k - K_TAG + 1] = bytearray(v)
            else:
                self.other.append((k, v))
        # entries of systems that are gone go (channel-modes.md 7.2)
        self.entries = [e for e in self.entries if e.sys in self.systems]
        self.dirty = False

    @classmethod
    def load(cls, path):
        with open(path, "rb") as f:
            return cls(f.read())

    # ── channels ──
    def channel(self, n):
        return Channel(self, n)

    def channels(self):
        return [c for c in (Channel(self, n) for n in range(1, CHANNELS_MAX + 1)) if c.used]

    def free_channel(self):
        for n in range(1, CHANNELS_MAX + 1):
            if not Channel(self, n).used:
                return n
        raise CodeplugError("all 1024 channels are in use")

    def _set_used(self, n, used):
        c = Channel(self, n)
        i = (n - 1) % CHANNELS_PER_BANK
        if used:
            self.img[c.bitmap + i // 8] |= 1 << (i % 8)
        else:
            self.img[c.bitmap + i // 8] &= ~(1 << (i % 8)) & 0xFF

    def _tag(self, n, kind, sysn, flags, params):
        self.tags[n] = bytearray([kind, sysn]) + struct.pack("<H", name_check(Channel(self, n).name)) + \
            bytes([flags]) + bytes(params)

    def add_trunk_channel(self, name, sysn, contact=0, zone=None, follow_all=True):
        """A new trunked channel on system sysn: the base record a receive-only DMR stand-in on the system's first
        control channel (channel-modes.md 2.3), the tag kind 3, receive only"""
        if sysn not in self.systems:
            raise CodeplugError(f"no system {sysn}")
        n = self.free_channel()
        ccs = self.control_channels(sysn)
        hz = ccs[0].chan_fields()[1] if ccs else 150000000
        r = bytearray(CHANNEL_SIZE)
        r[0:16] = name_bytes(name)
        r[0x10:0x14] = bcd_freq(hz)
        r[0x14:0x18] = bcd_freq(hz)
        r[0x18] = 1                                 # DMR
        r[0x20:0x24] = b"\xff\xff\xff\xff"
        r[0x28] = 0x16
        r[0x2C] = 1
        r[0x2E:0x30] = contact.to_bytes(2, "little")
        r[0x33] = 0x04                              # receive only
        c = Channel(self, n)
        self.img[c.addr:c.addr + CHANNEL_SIZE] = r
        self._set_used(n, True)
        self._tag(n, KIND_P25_TRUNK, sysn, 0, [FOLLOW_ALL if follow_all else 0])
        if zone is not None:
            self.zone_add(zone, n)
        self.dirty = True
        return n

    def add_t3_channel(self, name, sysn, zone=None):
        """A new DMR Tier III trunked channel on system sysn (dmr-trunking-codeplug.md 4): kind 1, transmit flag clear
        (follows the system, never transmits), no parameter block. Its number"""
        n = self.add_trunk_channel(name, sysn, zone=zone)
        s = self.systems[sysn].t3_fields()
        if s:
            self.img[Channel(self, n).addr + 0x2C] = s[3]
        self._tag(n, KIND_DMR_TRUNK, sysn, 0, [])
        return n

    def add_fm_channel(self, name, rx_hz, wide=False, zone=None):
        """A new analog FM channel, receive only (the record cps_client's test channels use: no tones, 12.5 kHz unless
        wide). Its number"""
        n = self.free_channel()
        r = bytearray(CHANNEL_SIZE)
        r[0:16] = name_bytes(name)
        r[0x10:0x14] = bcd_freq(rx_hz)
        r[0x14:0x18] = bcd_freq(rx_hz)
        r[0x18] = 0                                 # FM
        r[0x20:0x24] = b"\xff\xff\xff\xff"          # no tones
        r[0x28] = 0x16
        r[0x33] = 0x04 | (0x02 if wide else 0)      # receive only; 25 kHz when wide
        c = Channel(self, n)
        self.img[c.addr:c.addr + CHANNEL_SIZE] = r
        self._set_used(n, True)
        if zone is not None:
            self.zone_add(zone, n)
        self.dirty = True
        return n

    def add_dmr_channel(self, name, rx_hz, cc=1, ts=1, rx_list=0, zone=None):
        """A new DMR conventional channel, receive only (open-firmware-cps.md 7.3: DMR mode, color code 0-15, timeslot
        1 / 2, an RX group list or none, no TX contact). With digital monitor on (the Monitor key on a DMR channel; a
        zone scan started with it on keeps it) every call on the frequency plays: any color code, slot or talk group.
        Its number"""
        if not 0 <= cc <= 15 or ts not in (1, 2):
            raise CodeplugError(f"{name}: color code 0-15 and timeslot 1 or 2")
        n = self.free_channel()
        r = bytearray(CHANNEL_SIZE)
        r[0:16] = name_bytes(name)
        r[0x10:0x14] = bcd_freq(rx_hz)
        r[0x14:0x18] = bcd_freq(rx_hz)
        r[0x18] = 1                                 # DMR
        r[0x20:0x24] = b"\xff\xff\xff\xff"
        r[0x28] = 0x16
        r[0x2B] = rx_list
        r[0x2C] = cc
        r[0x31] = 0x40 if ts == 2 else 0
        r[0x33] = 0x04                              # receive only
        c = Channel(self, n)
        self.img[c.addr:c.addr + CHANNEL_SIZE] = r
        self._set_used(n, True)
        if zone is not None:
            self.zone_add(zone, n)
        self.dirty = True
        return n

    def make_trunked(self, n, sysn, follow_all=True):
        """An existing channel onto system sysn: its record made the receive-only DMR stand-in, a new tag"""
        c = Channel(self, n)
        a = c.addr
        self.img[a + 0x18] = 1
        self.img[a + 0x33] |= 0x04
        ccs = self.control_channels(sysn)
        if ccs:
            hz = ccs[0].chan_fields()[1]
            self.img[a + 0x10:a + 0x14] = bcd_freq(hz)
            self.img[a + 0x14:a + 0x18] = bcd_freq(hz)
        self._tag(n, KIND_P25_TRUNK, sysn, 0, [FOLLOW_ALL if follow_all else 0])
        self.dirty = True

    def set_channel_system(self, n, sysn):
        t = Channel(self, n).live_tag()
        if t is None:
            raise CodeplugError(f"channel {n} is not a trunked channel")
        t[1] = sysn
        self.dirty = True

    def set_follow_all(self, n, on):
        c = Channel(self, n)
        t = c.live_tag()
        if t is None:
            return False
        at = c.params_at()
        if len(t) <= at:
            t += bytes(at + 1 - len(t))
        t[at] = (t[at] | FOLLOW_ALL) if on else (t[at] & ~FOLLOW_ALL & 0xFF)
        t[4] &= ~TAG_TX & 0xFF                     # receive only
        self.dirty = True
        return True

    def rename_channel(self, n, name):
        c = Channel(self, n)
        live = c.live_tag() is not None
        self.img[c.addr:c.addr + 16] = name_bytes(name)
        if live:
            struct.pack_into("<H", self.tags[n], 2, name_check(name))
        self.dirty = True

    def set_channel_contact(self, n, contact):
        c = Channel(self, n)
        self.img[c.addr + 0x2E:c.addr + 0x30] = contact.to_bytes(2, "little")
        self.dirty = True

    def delete_channel(self, n):
        c = Channel(self, n)
        self.img[c.addr:c.addr + CHANNEL_SIZE] = b"\xff" * CHANNEL_SIZE
        self._set_used(n, False)
        self.tags.pop(n, None)
        for slot, _, members in self.zones():
            if n in members:
                self._zone_write(slot, [m for m in members if m != n])
        self.dirty = True

    # ── contacts ──
    def contacts(self):
        out = {}
        for i in range(CONTACTS_MAX):
            a = CONTACT_BASE + i * CONTACT_SIZE
            r = self.img[a:a + CONTACT_SIZE]
            if r[0] == 0xFF or r[0x14] == 0xFF:
                continue
            out[i + 1] = (name_str(r[0:16]), id_of(r[0x10:0x14]), r[0x14])
        return out

    def add_contact(self, name, tg, call_type=0):
        for i, (nm, ident, t) in self.contacts().items():
            if ident == tg and t == call_type:
                return i
        for i in range(CONTACTS_MAX):
            a = CONTACT_BASE + i * CONTACT_SIZE
            if self.img[a] == 0xFF or self.img[a + 0x14] == 0xFF:
                self.img[a:a + CONTACT_SIZE] = name_bytes(name) + bcd_id(tg) + bytes([call_type, 0, 0, 0xFF])
                self.dirty = True
                return i + 1
        raise CodeplugError("all 1024 contacts are in use")

    def rx_lists(self):
        """{n: (name, [contact indices])} of the RX group lists in use (open-firmware-cps.md 7.3.6)"""
        out = {}
        for i in range(76):
            cnt = self.img[RXL_COUNTS + i]
            if cnt in (0, 0xFF):
                continue
            a = RXL_DATA + 80 * i
            members = []
            for k in range(min(cnt - 1, 32)):
                v = int.from_bytes(self.img[a + 16 + 2 * k:a + 18 + 2 * k], "little")
                if v in (0, 0xFFFF):
                    break
                members.append(v)
            out[i + 1] = (name_str(self.img[a:a + 16]), members)
        return out

    def add_rx_list(self, name, contacts):
        """A new RX group list of contact indices (at most 32); its number"""
        if len(contacts) > 32:
            raise CodeplugError("an RX group list holds at most 32 contacts")
        for i in range(76):
            if self.img[RXL_COUNTS + i] in (0, 0xFF):
                a = RXL_DATA + 80 * i
                body = b"".join(c.to_bytes(2, "little") for c in contacts)
                self.img[a:a + 80] = name_bytes(name) + body + bytes(64 - len(body))
                self.img[RXL_COUNTS + i] = len(contacts) + 1
                self.dirty = True
                return i + 1
        raise CodeplugError("all 76 RX group lists are in use")

    def set_contact(self, i, name, tg, call_type=None):
        """Contact i (1-based) renamed and renumbered; its call type kept unless given"""
        a = CONTACT_BASE + (i - 1) * CONTACT_SIZE
        if not 1 <= i <= CONTACTS_MAX or self.img[a] == 0xFF or self.img[a + 0x14] == 0xFF:
            raise CodeplugError(f"contact {i} is not in use")
        t = self.img[a + 0x14] if call_type is None else call_type
        self.img[a:a + CONTACT_SIZE] = name_bytes(name) + bcd_id(tg) + bytes([t, 0, 0, 0xFF])
        self.dirty = True

    def contact_refs(self, i):
        """(channels, RX group lists) that use contact i"""
        chans = [c.n for c in self.channels() if c.contact == i]
        lists = [n for n, (_, members) in self.rx_lists().items() if i in members]
        return chans, lists

    def delete_contact(self, i):
        """Contact i erased: taken out of every RX group list, and channels that talked to it get none"""
        chans, lists = self.contact_refs(i)
        rl = self.rx_lists()
        for n in lists:
            self.set_rx_list(n, rl[n][0], [m for m in rl[n][1] if m != i])
        for n in chans:
            self.set_channel_contact(n, 0)
        a = CONTACT_BASE + (i - 1) * CONTACT_SIZE
        self.img[a:a + CONTACT_SIZE] = b"\xff" * CONTACT_SIZE
        self.dirty = True

    def set_rx_list(self, n, name, contacts):
        """RX group list n (1-based) rewritten: its name and members (at most 32 contact indices)"""
        if not 1 <= n <= 76:
            raise CodeplugError(f"no RX group list {n}")
        if len(contacts) > 32:
            raise CodeplugError("an RX group list holds at most 32 talk groups")
        a = RXL_DATA + 80 * (n - 1)
        body = b"".join(c.to_bytes(2, "little") for c in contacts)
        self.img[a:a + 80] = name_bytes(name) + body + bytes(64 - len(body))
        self.img[RXL_COUNTS + n - 1] = len(contacts) + 1
        self.dirty = True

    def delete_rx_list(self, n):
        """RX group list n erased; channels that used it get none"""
        for c in self.channels():
            if c.rx_list == n:
                self.set_channel_rx_list(c.n, 0)
        self.img[RXL_DATA + 80 * (n - 1):RXL_DATA + 80 * n] = b"\xff" * 80
        self.img[RXL_COUNTS + n - 1] = 0
        self.dirty = True

    def set_channel_rx_list(self, n, lst):
        c = Channel(self, n)
        self.img[c.addr + 0x2B] = lst
        self.dirty = True

    # ── zones ──
    def zones(self):
        if self.img[0x806F] > 4:
            return []                               # the old 16-channel layout: not edited here
        out = []
        for z in range(ZONES_MAX):
            if not self.img[ZONE_BITMAP + z // 8] & (1 << (z % 8)):
                continue
            base = ZONE_DATA + z * 0xB0
            if self.img[base] == 0xFF:
                continue
            members = []
            for k in range(80):
                v = int.from_bytes(self.img[base + 16 + 2 * k:base + 18 + 2 * k], "little")
                if v in (0, 0xFFFF):
                    break
                members.append(v)
            out.append((z, name_str(self.img[base:base + 16]), members))
        return out

    def _zone_write(self, slot, members):
        base = ZONE_DATA + slot * 0xB0
        body = b"".join(m.to_bytes(2, "little") for m in members[:80])
        self.img[base + 16:base + 0xB0] = body + bytes(160 - len(body))
        self.dirty = True

    def zone_add(self, slot, n):
        for z, _, members in self.zones():
            if z == slot:
                if n in members:
                    return
                if len(members) >= 80:
                    raise CodeplugError("that zone is full (80 channels)")
                self._zone_write(slot, members + [n])
                return
        raise CodeplugError(f"no zone in slot {slot}")

    def add_zone(self, name):
        if self.img[0x806F] > 4 and any(self.img[ZONE_BITMAP + z // 8] & (1 << (z % 8)) for z in range(ZONES_MAX)):
            raise CodeplugError("this codeplug uses the old 16-channel zone layout")
        used = {z for z, _, _ in self.zones()}
        for z in range(ZONES_MAX):
            if z not in used:
                base = ZONE_DATA + z * 0xB0
                self.img[base:base + 0xB0] = name_bytes(name) + bytes(160)
                self.img[ZONE_BITMAP + z // 8] |= 1 << (z % 8)
                self.dirty = True
                return z
        raise CodeplugError("all 68 zones are in use")

    # ── other settings-area keys ──
    def kv_get(self, key):
        return next((bytes(v) for k, v in self.other if k == key), None)

    def kv_set(self, key, value):
        self.other = [(k, v) for k, v in self.other if k != key] + ([(key, bytes(value))] if value is not None else [])
        self.dirty = True

    def quick_jumps(self):
        """Quick jumps 1-4 (dev53 side key functions): [(zone slot, position) or None]"""
        b = (self.kv_get(KEY_JUMPS) or b"") + bytes(8)
        return [(b[2 * i] - 1, b[2 * i + 1] - 1) if b[2 * i] and b[2 * i + 1] else None for i in range(4)]

    def set_quick_jump(self, n, zone=None, pos=None):
        """Quick jump n (0-3) to zone slot zone, position pos in it (0 the first channel); None clears it"""
        j = self.quick_jumps()
        j[n] = None if zone is None or pos is None else (int(zone), int(pos))
        b = bytearray(8)
        for i, t in enumerate(j):
            if t:
                b[2 * i], b[2 * i + 1] = t[0] + 1, t[1] + 1
        self.kv_set(KEY_JUMPS, bytes(b) if any(b) else None)

    # ── editing existing zones and channels (console editor, dev53) ──
    def zone_rename(self, slot, name):
        """Zone slot renamed (16 characters)"""
        if not any(z == slot for z, _, _ in self.zones()):
            raise CodeplugError(f"no zone in slot {slot}")
        base = ZONE_DATA + slot * 0xB0
        self.img[base:base + 16] = name_bytes(name)
        self.dirty = True

    def zone_set(self, slot, members):
        """Zone slot's channels replaced by members (channel numbers, in order, at most 80, each once)"""
        members = list(dict.fromkeys(int(m) for m in members))
        if len(members) > 80:
            raise CodeplugError("a zone holds at most 80 channels")
        if not any(z == slot for z, _, _ in self.zones()):
            raise CodeplugError(f"no zone in slot {slot}")
        for n in members:
            if not Channel(self, n).used:
                raise CodeplugError(f"channel {n} is not in use")
        self._zone_write(slot, members)
        self.dirty = True

    def zone_delete(self, slot):
        """Zone slot removed (its channels stay)"""
        if not any(z == slot for z, _, _ in self.zones()):
            raise CodeplugError(f"no zone in slot {slot}")
        if len(self.zones()) <= 1:
            raise CodeplugError("the radio needs at least one zone")
        base = ZONE_DATA + slot * 0xB0
        # Name 0xFF (not in use), members 0: zone 0's members hold 0x806F, the zone layout byte (0-4: 80 channels per
        # zone), and 0xFF there made the radio and this editor read every zone in the old 16-channel layout
        self.img[base:base + 0xB0] = bytes([0xFF]) * 16 + bytes(160)
        self.img[ZONE_BITMAP + slot // 8] &= ~(1 << (slot % 8)) & 0xFF
        self.dirty = True

    def set_channel_freq(self, n, rx_hz):
        """Channel n's receive frequency (transmit set the same: receive only)"""
        c = Channel(self, n)
        if not c.used:
            raise CodeplugError(f"channel {n} is not in use")
        self.img[c.addr + 0x10:c.addr + 0x14] = bcd_freq(rx_hz)
        self.img[c.addr + 0x14:c.addr + 0x18] = bcd_freq(rx_hz)
        self.dirty = True

    def move_channel_freq(self, n, rx_hz):
        """Channel n to a new receive frequency, its transmit shift (a repeater's) kept"""
        c = Channel(self, n)
        tx = c.tx_hz - c.rx_hz + rx_hz if c.tx_hz else rx_hz
        self.set_channel_freq(n, rx_hz)
        self.img[c.addr + 0x14:c.addr + 0x18] = bcd_freq(tx)

    def channel_wide(self, n):
        return bool(Channel(self, n).rec[0x33] & 0x02)

    def set_channel_wide(self, n, wide):
        c = Channel(self, n)
        self.img[c.addr + 0x33] = (self.img[c.addr + 0x33] & ~0x02 & 0xFF) | (0x02 if wide else 0)
        self.dirty = True

    def dmr_fields(self, n):
        """(color code, timeslot) of a DMR conventional channel"""
        r = Channel(self, n).rec
        return r[0x2C] & 0x0F, 2 if r[0x31] & 0x40 else 1

    def set_dmr_fields(self, n, cc, ts):
        if not 0 <= cc <= 15 or ts not in (1, 2):
            raise CodeplugError("color code 0-15 and timeslot 1 or 2")
        c = Channel(self, n)
        self.img[c.addr + 0x2C] = cc
        self.img[c.addr + 0x31] = (self.img[c.addr + 0x31] & ~0x40 & 0xFF) | (0x40 if ts == 2 else 0)
        self.dirty = True

    def p25_nac(self, n):
        """A P25 conventional channel's receive NAC: 0xF7E any, else the stored value (0x293 when the default)"""
        c = Channel(self, n)
        t = c.live_tag()
        if not t or t[0] != KIND_P25_CONV:
            return None
        at = c.params_at()
        b = bytes(t[at:at + 5]) + bytes(5)
        v = b[1] | b[2] << 8
        return (v & 0x0FFF) if v & 0x8000 else 0x293

    def add_p25_channel(self, name, rx_hz, nac=0xF7E, zone=None):
        """A new P25 conventional channel, receive only (p25_codeplug.c p25_conv_save's shape: the DMR stand-in
        record, a kind 2 tag with no system and no transmit flag). nac 0xF7E: any NAC. Its number"""
        n = self.add_dmr_channel(name, rx_hz, zone=zone)
        self._tag(n, KIND_P25_CONV, 0xFF, 0, self._conv_block(nac))
        return n

    def set_p25_nac(self, n, nac):
        c = Channel(self, n)
        t = c.live_tag()
        if not t or t[0] != KIND_P25_CONV:
            raise CodeplugError(f"channel {n} is not P25 conventional")
        at = c.params_at()
        t = bytearray(t) + bytes(max(0, at + 5 - len(t)))
        t[at:at + 5] = self._conv_block(nac)
        self.tags[n] = t
        self.dirty = True

    @staticmethod
    def _conv_block(nac):
        if not 0 <= nac <= 0xFFF:
            raise CodeplugError("NAC is 3 hex digits (F7E: any)")
        rx = 0 if nac == 0x293 else (0x8000 | nac)
        return bytes([0]) + rx.to_bytes(2, "little") + bytes(2)

    # ── systems ──
    def new_system(self, name):
        for n in range(255):
            if n not in self.systems:
                self.systems[n] = System.new_p25(n, name)
                self.dirty = True
                return n
        raise CodeplugError("all 255 systems are in use")

    def new_t3_system(self, name, cc=1):
        """A new DMR Tier III system, listen only (System.new_t3); the radio runs Tier III systems 0-7 only"""
        for n in range(8):
            if n not in self.systems:
                self.systems[n] = System.new_t3(n, name, cc)
                self.dirty = True
                return n
        raise CodeplugError("DMR trunked systems must be numbered 0-7 and those are all in use")

    def delete_system(self, n, channels_too=False):
        self.systems.pop(n, None)
        self.entries = [e for e in self.entries if e.sys != n]
        for ch in self.channels():
            if ch.system == n and ch.kind:
                if channels_too:
                    self.delete_channel(ch.n)
                else:
                    self.tags.pop(ch.n, None)
        self.dirty = True

    def system_channels(self, n):
        return [c for c in self.channels() if c.kind and c.system == n]

    def _of(self, n, cls, control=None):
        return [e for e in self.entries if e.sys == n and e.cls == cls and
                (control is None or bool(e.is_control) == control)]

    def control_channels(self, n):
        return self._of(n, CLS_CHANNEL, True)

    # ── DMR Tier III channel table (the firmware takes T3_TABLE_MAX of them) ──
    def t3_table(self, n):
        """System n's channels in entry order: [(lcn, rx_hz, tx_hz, cc, control)]"""
        out = []
        for e in self._of(n, CLS_CHANNEL):
            b = bytes(e.body) + bytes(max(0, 11 - len(e.body)))
            lcn, rx, tx = struct.unpack_from("<HII", b, 0)
            out.append((lcn, rx, tx, b[10], bool(e.is_control)))
        return out

    def set_t3_table(self, n, rows, clear_fixed=True):
        """System n's channels replaced by rows [(lcn, rx_hz, control)]: control channels first (the radio hunts the
        first T3_CTRL_MAX), then the rest; one row per LCN (the first kept). Listen only: TX Hz = RX Hz, color code the
        system's. clear_fixed: the block's fixed plan off (base 0), so a grant goes only where the table says.
        Returns (rows written, LCNs dropped as duplicates, rows past the firmware's table)"""
        s = self.systems[n]
        if s.type != KIND_DMR_TRUNK:
            raise CodeplugError("not a DMR trunked system")
        # The system's control channels so far: a row on one of their frequencies is one too; with no control channel
        # in the rows at all, they stay as they were (an LCN-less control channel is only hunted, never looked up)
        old_cc = [(t[0], t[1]) for t in self.t3_table(n) if t[4]]
        cc_hz = {hz for _, hz in old_cc}
        rows = [(lcn, hz, ctrl or hz in cc_hz) for lcn, hz, ctrl in rows]
        if not any(r[2] for r in rows):
            rows = [(lcn, hz, True) for lcn, hz in old_cc] + rows
        # Stable: controls first, then numbered channels, then LCN-less frequencies (dev53's probe tries those: the
        # first cut when the table is full). One row per LCN, and one LCN-less row per frequency
        seen, seen_hz, dup, ordered = set(), set(), [], []
        for lcn, hz, ctrl in sorted(rows, key=lambda r: (not r[2], r[0] == 0)):
            if lcn and lcn in seen:
                dup.append(lcn)
                continue
            if not lcn and hz in seen_hz:
                continue
            if lcn:
                seen.add(lcn)
            else:
                seen_hz.add(hz)
            ordered.append((lcn, hz, ctrl))
        if not any(c for _, _, c in ordered):
            raise CodeplugError("the table has no control channel: mark at least one (c after its frequency)")
        cut = ordered[T3_TABLE_MAX:]
        ordered = ordered[:T3_TABLE_MAX]
        others = sum(1 for e in self.entries if e.sys != n)
        if others + len(ordered) > ENTRY_KEYS:
            raise CodeplugError(f"{others + len(ordered)} system entries: the format has {ENTRY_KEYS}")
        self.replace(n, CLS_CHANNEL, [Entry.t3_channel(n, hz, hz, lcn, 0xFF, ctrl) for lcn, hz, ctrl in ordered])
        if clear_fixed:
            b = bytearray(s.raw_block) + bytes(max(0, 23 - len(s.raw_block)))
            b[8:12] = bytes(4)
            s.raw_block = bytes(b)
        self.dirty = True
        return len(ordered), dup, len(cut)

    def sites(self, n):
        return self._of(n, CLS_SITE)

    def plan_rows(self, n):
        return self._of(n, CLS_PLAN)

    def replace(self, n, cls, new, control=None):
        """System n's entries of a class swapped for new, kept where the first of them stood"""
        old = self._of(n, cls, control)
        rest = [e for e in self.entries if e not in old]
        at = self.entries.index(old[0]) if old else len(rest)
        self.entries = rest[:at] + list(new) + rest[at:]
        self.dirty = True

    # ── space ──
    def layout(self):
        """(first block keys, second block keys) as save() writes them"""
        rest = [(K_SYS + n, s.encode()) for n, s in sorted(self.systems.items())]
        rest += [(K_TAG + n - 1, bytes(t)) for n, t in sorted(self.tags.items())]
        rest += [kv for kv in self.other if kv[0] != KEY_BOOT]
        rest.sort(key=lambda kv: kv[0])
        ents = sorted(self.entries, key=lambda e: e.sys)       # each system's order kept (a stable sort)
        if len(ents) > ENTRY_KEYS:
            raise CodeplugError(f"{len(ents)} system entries: the format has {ENTRY_KEYS} keys for them")
        moved = [(K_ENT + i, e.encode()) for i, e in enumerate(ents)]
        boot = [kv for kv in self.other if kv[0] == KEY_BOOT]
        second = []
        for kv in moved:
            if kv_size(second) + kv_size(boot) + 4 + len(kv[1]) <= ROOM:
                second.append(kv)
            else:
                rest.append(kv)
        # Too many for the first block: the last channel tags go on to the second, which the firmware reads
        # for any key the first lacks (codeplug_kv.h, the continuation)
        tags = [kv for kv in rest if K_TAG <= kv[0] < K_TAG + CHANNELS_MAX]
        while kv_size(rest) > ROOM and tags:
            kv = tags.pop()
            if kv_size(second) + kv_size(boot) + 4 + len(kv[1]) > ROOM:
                break
            rest.remove(kv)
            second.append(kv)
        second += boot
        if kv_size(rest) > ROOM:
            raise CodeplugError(f"the settings need {kv_size(rest) + kv_size(second)} bytes; the two blocks hold "
                                f"{2 * ROOM}")
        return rest, second

    # ── side keys ──
    def side_keys(self):
        """{role name: (press fn, long press fn)}; Default (0) for keys never set or set by another firmware"""
        slots = struct.unpack_from("<10H", self.img, QUICK_KEYS)
        out = {}
        for r, name in enumerate(KEY_ROLES):
            v = slots[1 + r] if slots[0] == KEYASSIGN_MARKER else 0
            out[name] = (v & 0xFF if (v & 0xFF) in KEY_FNS else 0, v >> 8 if (v >> 8) in KEY_FNS else 0)
        return out

    def set_side_key(self, name, press, hold):
        r = KEY_ROLES.index(name)
        if press not in KEY_FNS or hold not in KEY_FNS or hold in KEY_PRESS_ONLY or                 (r >= 2 and (press in KEY_NOT_HOME or hold in KEY_NOT_HOME)):
            raise ValueError(f"{name}: {KEY_FNS.get(press, press)} / {KEY_FNS.get(hold, hold)} not allowed there")
        slots = list(struct.unpack_from("<10H", self.img, QUICK_KEYS))
        if slots[0] != KEYASSIGN_MARKER:
            slots = [KEYASSIGN_MARKER] + [0] * 9     # another firmware's (or never set): every key back to Default
        slots[1 + r] = press | hold << 8
        struct.pack_into("<10H", self.img, QUICK_KEYS, *slots)

    def usage(self):
        try:
            a, b = self.layout()
            return {"first": HDR + kv_size(a), "second": HDR + kv_size(b), "block": SECTOR,
                    "entries": len(self.entries), "entry_keys": ENTRY_KEYS, "ok": True}
        except CodeplugError as e:
            return {"ok": False, "error": str(e), "entries": len(self.entries), "entry_keys": ENTRY_KEYS}

    # ── saving ──
    def image(self):
        first, second = self.layout()
        img = bytearray(self.img)
        img[AREA:AREA + SECTOR] = build_area(first, CONT if second else 0)
        img[CONT:CONT + SECTOR] = build_area(second, 0) if second else b"\xff" * SECTOR
        # The radio's view of the result must be what was meant
        again = Codeplug(img)
        assert {n: s.encode() for n, s in again.systems.items()} == {n: s.encode() for n, s in self.systems.items()}
        assert sorted(e.encode() for e in again.entries) == sorted(e.encode() for e in self.entries)
        assert {n: bytes(t) for n, t in again.tags.items()} == {n: bytes(t) for n, t in self.tags.items()}
        return img

    def save(self, path):
        img = self.image()
        with open(path, "wb") as f:
            f.write(img)
        self.dirty = False
        return img


def mhz(hz):
    return f"{hz / 1e6:.5f}".rstrip("0").rstrip(".") if hz else ""


def parse_mhz(s):
    s = s.strip().lower().replace("mhz", "").strip()
    if not s:
        return 0
    v = float(s)
    return int(round(v * 1e6)) if v < 10000 else int(round(v))
