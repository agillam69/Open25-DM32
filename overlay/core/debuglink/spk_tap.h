// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Copyright (c) 2026 Open25-DM32 Contributors
// The speaker tap (CONFIG_SPK_TAP): what the radio plays through its PCM stream (P25 and DMR voice, beeps), IMA ADPCM
// coded per 20 ms block, read by a host over the debug link. 4 kB/s, so it fits a 115200 baud K1 cable beside screen
// reads. FM audio the RF chip routes itself never passes the PCM stream and is not heard here.
#ifndef SPK_TAP_H
#define SPK_TAP_H

#include <stddef.h>
#include <stdint.h>
#include "hal_audio.h"

#define DL_CMD_SPK_TAP	0x60

// Operations (first payload byte). Little endian
enum {
	SPK_TAP_STATUS = 0,	// -> armed u8, blocks written u32, dropped u32
	SPK_TAP_START = 1,	// -> rate Hz u16, samples per block u16
	SPK_TAP_READ = 2,	// -> blocks written u32, dropped u32, n u8, then n x (seq u32, predictor i16, index u8,
				//    80 bytes: 160 IMA ADPCM codes, low nibble first). Starts the tap when it is off
	SPK_TAP_STOP = 3,
};

#define SPK_TAP_BLOCK_BYTES	(AUDIO_BLOCK_SAMPLES / 2)
#define SPK_TAP_IDLE_MS		3000u	// no READ for this long: the tap stops by itself

// The stream the radio's users take, with the tap behind their block callback (the same wrapper on every call)
const hal_audio_t *spk_tap_wrap(const hal_audio_t *hw);
size_t spk_tap_cmd(const uint8_t *req, uint16_t len, uint8_t *out, size_t cap);

// Open25: command 0x27, the Motorola grants' switch (p25_tsbk_motorola). Request: op (0 status, 1 on, 2 off).
// Reply: status, on (1), seen (8: two LE words, bit n opcode n), Motorola blocks (4), grants read (4), then the
// regroup table: rows of supergroup (2) and six talk groups (2 each), LE, 0 none. dev50rw: only the rows in use, as many
// as fit, and a supergroup of more than six talk groups has several
#define DL_CMD_P25_MOT	0x62
size_t p25_mot_cmd(const uint8_t *req, uint16_t len, uint8_t *out, size_t cap);

#endif
