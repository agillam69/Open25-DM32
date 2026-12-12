# SPDX-License-Identifier: MIT
# Copyright (c) 2026 RadioFoundry Down Under
"""Offline encoder and mocked debug-link transmitter tests. No radio is opened."""
import sys
from pathlib import Path
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "tools"))
import pocsag_tx as tx


class FakeLink:
    def __init__(self, fit=("tx", "shape_approx"), frequency=435000000, underruns=0):
        self.fit = fit
        self.frequency = frequency
        self.underruns = underruns
        self.events = []
        self.chunks = []
        self.keyed = False

    def view_section(self, section):
        return 0, 0, dict(tx_hz=str(self.frequency), rx_hz=str(self.frequency),
                          mode="fm", state="idle", can_tx="1")

    def air_status(self):
        return {"air.state": "idle", "air.keyed": "0", "air.tx_done": int(self.keyed),
                "air.tx_started": int(self.keyed), "air.tx_underruns": self.underruns,
                "air.tx_started_us": 0, "air.tx_done_us": 9000000}

    def air_open(self, profile, soft):
        self.events.append("open")
        return dict(fit=self.fit, tx_chunk_syms=144, tx_queue_depth=4)

    def air_tx_data(self, data, n, last=False):
        self.chunks.append((data, n, last))
        return 0 if len(self.chunks) == 4 else 3

    def air_tx_key(self, ms):
        self.events.append("key")
        self.keyed = True
        assert 0 < ms <= 10000

    def air_tx_abort(self):
        self.events.append("abort")

    def air_close(self):
        self.events.append("close")


class Test(unittest.TestCase):
    def test_codewords(self):
        self.assertEqual(tx.codeword(0), 0)
        self.assertEqual(tx.codeword(tx.IDLE >> 11), tx.IDLE)
        for frame in range(8):
            for function in range(4):
                ric = 1234560 + frame
                w = tx.page_words(ric, "A" * 160, function)
                self.assertEqual(w[:18], [0xAAAAAAAA]*18)
                self.assertEqual((len(w)-18)%17, 0)
                self.assertTrue(all(w[i] == tx.SYNC for i in range(18,len(w),17)))
                self.assertEqual(w[19+2*frame], tx.codeword(((ric>>3)<<2)|function))
                self.assertEqual(w[-1], tx.IDLE)
                for x in w[19:]:
                    if x != tx.SYNC:
                        self.assertEqual(x, tx.codeword(x>>11))

    def test_polarity(self):
        self.assertEqual(tx.pack_symbols([0,1],1200), (b"\x55\xff",8))
        self.assertEqual(tx.pack_symbols([0,1],2400), (b"\x5f",4))
        self.assertEqual(tx.pack_symbols([0,1],2400,True), (b"\xf5",4))
        with self.assertRaises(ValueError):
            tx.pack_symbols([0],512)

    def test_validation(self):
        for ric, text in [(-1,"TEST"),(1<<21,"TEST"),(1,""),(1,"\n"),(1,"x"*161)]:
            with self.assertRaises(ValueError):
                tx.page_bits(ric,text)

    def test_send(self):
        d,n = tx.pack_symbols(tx.page_bits(1234567,"TEST MESSAGE"),1200)
        f = FakeLink()
        tx.send(f,d,n,435000000)
        self.assertEqual(f.events,["open","key","close"])
        self.assertEqual(b"".join(c[0] for c in f.chunks),d)
        self.assertEqual(sum(c[1] for c in f.chunks),n)
        self.assertEqual(sum(c[2] for c in f.chunks),1)
        self.assertTrue(f.chunks[-1][2])

    def test_refusal(self):
        d,n = tx.pack_symbols(tx.page_bits(1,"TEST"),2400)
        f = FakeLink(fit=("rx",))
        with self.assertRaises(ValueError):
            tx.send(f,d,n,435000000)
        self.assertEqual(f.events,["open","abort","close"])
        f = FakeLink(frequency=435000001)
        with self.assertRaises(ValueError):
            tx.send(f,d,n,435000000)
        self.assertEqual(f.events,[])
        f = FakeLink(underruns=1)
        with self.assertRaises(ValueError):
            tx.send(f,d,n,435000000)
        self.assertEqual(f.events,["open","key","abort","close"])


if __name__ == "__main__":
    unittest.main()
