#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
# Copyright (c) 2026 RadioFoundry Down Under
"""Generate a single synthetic POCSAG page or transmit it via the raw air bench."""
import argparse
from pathlib import Path
import sys
import time

SYNC = 0x7CD215D8
IDLE = 0x7A89C197
MODEM_RATE = 4800
MAX_TEXT = 160


def codeword(data):
    """Systematic extended BCH(31,21), even parity (ITU-R M.584-2 Annex I)."""
    if not 0 <= data < 1 << 21:
        raise ValueError("codeword payload must be 21 bits")
    rem = data << 10
    for i in range(30, 9, -1):
        if rem & (1 << i):
            rem ^= 0x769 << (i - 10)
    w = (data << 11) | (rem << 1)
    return w | (w.bit_count() & 1)


def page_words(ric, text, function=3):
    if not 0 <= ric <= 0x1FFFFF or not 0 <= function <= 3:
        raise ValueError("RIC must be 0..2097151 and function 0..3")
    if not 1 <= len(text) <= MAX_TEXT or any(not 32 <= ord(c) <= 126 for c in text):
        raise ValueError("text must contain 1..160 printable ASCII characters")
    if not text.strip():
        raise ValueError("message must contain non-space text")
    address = codeword(((ric >> 3) << 2) | function)
    if address == IDLE:
        raise ValueError("address/function collides with the reserved idle word")
    bits = [(ord(c) >> k) & 1 for c in text + "\x04" for k in range(7)]
    bits.extend([0] * (-len(bits) % 20))
    payload = []
    for i in range(0, len(bits), 20):
        value = 0
        for b in bits[i:i+20]:
            value = (value << 1) | b
        payload.append(codeword((1 << 20) | value))
    slots = [IDLE] * ((ric & 7) * 2) + [address] + payload + [IDLE]
    slots.extend([IDLE] * (-len(slots) % 16))
    words = [0xAAAAAAAA] * 18
    for i in range(0, len(slots), 16):
        words.extend([SYNC, *slots[i:i+16]])
    return words


def page_bits(ric, text, function=3):
    return [((w >> i) & 1) for w in page_words(ric, text, function)
            for i in range(31, -1, -1)]


def pack_symbols(bits, baud, inverted=False):
    """Two outer dibit levels at 4800 symbols/s; 1 is negative normally."""
    if baud not in (1200, 2400):
        raise ValueError("raw modem TX supports experimental 1200/2400 only")
    repeat = MODEM_RATE // baud
    out = bytearray()
    acc = count = 0
    for bit in bits:
        dibit = 3 if bool(bit) ^ inverted else 1
        for _ in range(repeat):
            acc = (acc << 2) | dibit
            count += 1
            if count == 4:
                out.append(acc)
                acc = count = 0
    if count:
        out.append(acc << (2 * (4 - count)))
    return bytes(out), len(bits) * repeat


def profile(deviation, inverted=False):
    if not 100 <= deviation <= 6000:
        raise ValueError("deviation must be 100..6000 Hz")
    return dict(sym_rate=MODEM_RATE, levels=2, shape=3, shape_param=0,
                dev_outer_hz=deviation, timing=0, bw=0, slot_syms=0,
                sync_every_syms=0, idle=0x55 if inverted else 0xFF, syncs=[])


def check_channel(link, hz):
    _, _, v = link.view_section("core")
    if (v.get("tx_hz") != str(hz) or v.get("rx_hz") != str(hz)
            or v.get("mode") != "fm" or v.get("state") != "idle"
            or v.get("can_tx") != "1" or v.get("satellite.tracking", "0") != "0"):
        raise ValueError("select an authorized simplex FM test channel matching --frequency-hz; TX must be available")


def send(link, data, nsyms, hz, deviation=4500, inverted=False):
    """One burst using the existing radio core's bounded raw-air TX permission."""
    check_channel(link, hz)
    st = link.air_status()
    if st.get("air.state") != "idle" or st.get("air.keyed") != "0":
        raise ValueError("raw air service is not idle")
    opened = False
    complete = False
    try:
        r = link.air_open(profile(deviation, inverted), soft=False)
        opened = True
        if "tx" not in r["fit"] or "rate_doubled" in r["fit"]:
            raise ValueError("provider does not support the requested 4800-symbol/s transmit profile")
        per = r["tx_chunk_syms"]
        if not 4 <= per <= 144 or per % 4 or not r["tx_queue_depth"]:
            raise ValueError("unsupported raw air queue geometry")
        check_channel(link, hz)
        chunks = [(data[i//4:(min(i+per,nsyms)+3)//4], min(per,nsyms-i))
                  for i in range(0, nsyms, per)]
        max_ms = (nsyms * 1000 + MODEM_RATE - 1) // MODEM_RATE + 1000
        if max_ms > 10000:
            raise ValueError("burst exceeds the bench duration limit")
        deadline = time.monotonic() + max_ms / 1000 + 2
        sent = 0
        keyed = False
        while sent < len(chunks):
            if time.monotonic() >= deadline:
                raise TimeoutError("raw air queue timed out")
            payload, n = chunks[sent]
            space = link.air_tx_data(payload, n, last=sent == len(chunks)-1)
            if space is not None:
                sent += 1
            if not keyed and (space in (None, 0) or sent == len(chunks)):
                if not sent:
                    raise ValueError("provider did not accept the first chunk")
                link.air_tx_key(max_ms)
                keyed = True
            if space is None:
                time.sleep(0.003)
        while time.monotonic() < deadline:
            final = link.air_status()
            if int(final["air.tx_done"]):
                if int(final["air.tx_started"]) != 1 or int(final["air.tx_underruns"]) != 0:
                    raise ValueError("burst failed: missing start or raw-symbol underrun")
                elapsed = (int(final["air.tx_done_us"]) - int(final["air.tx_started_us"])) & 0xFFFFFFFF
                if elapsed < nsyms * 1000000 // MODEM_RATE:
                    raise ValueError("burst ended before all symbols could be sent")
                complete = True
                return final
            time.sleep(0.02)
        raise TimeoutError("no TX_DONE received")
    finally:
        if opened:
            try:
                if not complete:
                    link.air_tx_abort()
            finally:
                link.air_close()


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ric", type=int, required=True)
    p.add_argument("--text", required=True)
    p.add_argument("--function", type=int, choices=range(4), default=3)
    p.add_argument("--baud", type=int, choices=(512, 1200, 2400), default=1200)
    p.add_argument("--bits-out", type=Path, help="write packed POCSAG bits (offline)")
    p.add_argument("--symbols-out", type=Path, help="write raw modem dibits (1200/2400 only)")
    p.add_argument("--inverted", action="store_true")
    p.add_argument("--deviation", type=int, default=4500)
    p.add_argument("--allow-rf", action="store_true", help="explicitly transmit one bench burst")
    p.add_argument("--frequency-hz", type=int, help="required confirmation of the selected simplex channel")
    p.add_argument("--port", help="explicit local serial port required for RF")
    a = p.parse_args(argv)
    try:
        bits = page_bits(a.ric, a.text, a.function)
        if a.allow_rf and (not a.port or not a.port.startswith("/dev/") or not a.frequency_hz):
            raise ValueError("RF requires an explicit local serial port and --frequency-hz")
        if a.allow_rf or a.symbols_out:
            data, n = pack_symbols(bits, a.baud, a.inverted)
            profile(a.deviation, a.inverted)
        if a.bits_out:
            a.bits_out.write_bytes(bytes(sum(bits[i+j] << (7-j) for j in range(8))
                                         for i in range(0, len(bits), 8)))
        if a.symbols_out:
            a.symbols_out.write_bytes(data)
        print(f"{len(bits)} POCSAG bits, {len(bits)/a.baud:.3f} s at {a.baud} baud")
        if a.allow_rf:
            from rfoundry_debug import DebugLink, DebugLinkError
            try:
                with DebugLink(a.port) as link:
                    st = send(link, data, n, a.frequency_hz, a.deviation, a.inverted)
            except DebugLinkError as e:
                raise RuntimeError(str(e)) from e
            print(f"Modem TX completed: {st['air.tx_underruns']} underruns; verify RF independently")
        else:
            print("Offline only; no radio opened")
        return 0
    except (ValueError, OSError, RuntimeError, TimeoutError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
