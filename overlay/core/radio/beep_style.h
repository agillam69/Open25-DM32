// SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0
// Copyright (c) 2026 Open25-DM32 Contributors
// Open25 (dev45rw): the radio's tone style. Standard: the beeps in beep.c's table. Motorola-style: key press, error,
// talk permit, talk prohibit, call end, scan stop and back-on-system sounds in the manner of a Motorola portable
// (short high chirps, a low "bonk"); the other tones as standard. Kept in settings_t.rs_flags (SETTINGS_RS_MOTO_TONES)
#ifndef RADIO_BEEP_STYLE_H
#define RADIO_BEEP_STYLE_H

#include <stdbool.h>
#include <stdint.h>

enum { BEEP_STYLE_STANDARD, BEEP_STYLE_MOTOROLA, BEEP_STYLES };

void beep_style_set(uint8_t style);
uint8_t beep_style(void);

// Open25 (dev70): the APX-style talk permit (radio_settings_t.apx_permit): both talk permit patterns are then four
// 911 Hz pips, whatever the style. BEEP_APX_MS: its length
#define BEEP_APX_MS	250u
void beep_apx_set(bool on);

#endif
