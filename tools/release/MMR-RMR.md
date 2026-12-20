<!-- SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 -->
<!-- Copyright (c) 2026 Open25-DM32 Contributors -->

# Adding MMR and RMR (Victoria, Australia)

How to program Victoria's two government P25 networks. You need Open25 on the radio first (SETUP.md).

| Network | Where | Band | RadioReference |
|---|---|---|---|
| **MMR**, Metropolitan Mobile Radio | Greater Melbourne | around 420 MHz | [sid 7197](https://www.radioreference.com/db/sid/7197) |
| **RMR**, Regional Mobile Radio | Regional Victoria | around 163-166 MHz | [sid 7679](https://www.radioreference.com/db/sid/7679) |

**Before you start**

- **Encrypted talk groups can't be heard.** That includes most police ones. The radio skips them.
- **Both networks use Phase 2 calls**, which are experimental here. They need a good signal, and the radio only plays
  them for talk groups in a channel's **RX group list**, not through Follow all.
- **The two networks share one WACN and System ID.** Keep them as two systems in the editor. When a download offers to
  add control channels to a system, answer **No**, or it will mix them together.

## 1. Get the talk groups

1. Connect the radio, then **Codeplug > Read from radio**.
2. **Talk groups > Download from RadioReference...**, with system id `7197` for MMR or `7679` for RMR.
   [RADIO-REFERENCE.md](RADIO-REFERENCE.md) explains this, and what to do without a Premium account.
3. When it offers to add the system or its control channels, answer **No**: each network has more than the radio's
   limit of 64.
4. Type in the filter box to find a service, such as `SES` or `CFA`, and pick the talk groups you want.
5. Answer **Yes** to the RX group list and give it a name, such as `MMR SES`.

Do the same for the other network. Use separate lists for MMR and RMR.

## 2. Add the system

1. Open the network's RadioReference page and find the sites nearest you. The control channels are marked `CTRL` on the
   page (a `c` after the frequency in a downloaded file).
2. **Trunked systems > New system...**
   - **Name:** `MMR` or `RMR`.
   - **WACN** and **System ID:** leave both blank. The control channels keep the networks apart.
   - **Control channels:** your nearest sites' control channels, closest first. Two to six sites is plenty, and a short
     list is found faster.
3. Say **No** to adding a channel for now.
4. Tick **Skip encrypted calls**, **Motorola system: grants, patches** and **Stay on the voice channel for replies**.
   Leave **Don't register** as it is. Click **Apply**.

## 3. Make a channel

1. **Channels > New trunked channel...** Give it a name, pick the system, turn **Follow every talk group** off, and
   add it to a zone.
2. Select the new channel, click **RX group list...** and choose the list from step 1.
3. Repeat for each group of services you want on its own channel.

**Write to radio** when you are done. The editor backs up the radio first and checks what it wrote.

## 4. Listen

Choose the channel on the radio, or start a scan with **OK, 6, 1**. All of one system's channels in a zone are scanned
together, up to 128 talk groups.

## If you hear nothing

- **It keeps searching:** no control channel is in range. Check the frequencies, move closer to a window or go
  outside, and use the right antenna: MMR is UHF, RMR is VHF.
- **It finds the system but plays no calls:** the talk groups may be quiet, encrypted or missing from the RX group list.
- **Calls break up:** usually a weak Phase 2 voice channel. Put a closer site first.

Listen only. Follow the law where you are about what you hear and what you pass on.
