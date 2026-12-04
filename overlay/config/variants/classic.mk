# SPDX-License-Identifier: MIT
# Copyright (c) 2026 The RadioFoundry Authors
# Copyright (c) 2026 Open25-DM32 Contributors
## title: Open25 Classic
## summary: FM, DMR, conventional and trunked (receive) P25 and NXDN; local test profile.
# P25 Phase 1 trunking: follow a system's control channel and its voice grants. Receive only by default; the
# transmit side (register, affiliate, request voice channels) needs CONFIG_P25_TRUNK_TX=y and authorization to use
# the system.
CONFIG_P25_TRUNK ?= y
CONFIG_P25_TRUNK_TX ?= n
# P25 Phase 2 (two-slot TDMA) voice channels followed and played, receive only
CONFIG_P25_PHASE2 ?= y
# The speaker heard on a PC over the K1 cable's debug link (tools/radio_console.py)
CONFIG_SPK_TAP ?= y
# DMR Tier III trunking (docs/spec/dmr-trunking.md): follow a system's control channel and its grants, receive only
CONFIG_DMR_TRUNK ?= y
CONFIG_DMR_TRUNK_TX ?= n
CONFIG_DMR_GPS ?= n
CONFIG_DMR_SMS ?= n
CONFIG_DMR_TMS ?= n
CONFIG_DMR_ARS ?= n
CONFIG_DMR_LRRP ?= n
CONFIG_DMR_SIGNALING ?= n
CONFIG_DMR_EMERGENCY ?= n
CONFIG_DMR_ROAMING ?= n
CONFIG_ZONE_SHARE ?= n
CONFIG_DMR_UDP_COMPRESS ?= n
CONFIG_DMR_CONTROL_STATION ?= n
CONFIG_NET_PPP ?= n
CONFIG_DMR_IP_GATEWAY ?= n
CONFIG_HOTSPOT ?= n
CONFIG_SFR ?= n
CONFIG_APRS ?= n
CONFIG_GPS ?= n
CONFIG_AM_RX ?= n
CONFIG_BCAST_FM ?= n
CONFIG_DUAL_WATCH ?= n
CONFIG_VOX ?= n
CONFIG_LANG_ES ?= n
CONFIG_LANG_IT ?= n
CONFIG_LANG_FR ?= n
CONFIG_LANG_ZH ?= n
CONFIG_CRASH_REPORT ?= n

# Fixed receive coverage and protocol-specific transmit policy.
CONFIG_RX_EXT_ALWAYS := y
CONFIG_P25_TX_BAND_POLICY := y
