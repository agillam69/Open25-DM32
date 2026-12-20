<!-- SPDX-License-Identifier: PolyForm-Noncommercial-1.0.0 -->
<!-- Copyright (c) 2026 Open25-DM32 Contributors -->

# Downloading a system from RadioReference

The codeplug editor can fetch a trunked system's talk groups and control channels from
[RadioReference](https://www.radioreference.com/), so you don't have to type them in.

## What you need

- A RadioReference account with a **Premium** subscription. You sign in with your own; your password is never saved.
- The **system id**: the number in the system's page address. For `radioreference.com/db/sid/7197` it is `7197`.
- An **application key**, only if the window asks for one. The exe in a release may have it built in. If you run the
  console from source, apply for your own key on RadioReference's account pages.

## Download

1. Connect the radio, then **Codeplug > Read from radio**.
2. On the **Talk groups** tab, click **Download from RadioReference...**
3. Enter the system id, your user name and your password.
4. For a P25 system, the editor asks whether to add the system with **every** site's control channels.
   - **Small system:** Yes.
   - **Large system (more than 64 control channels):** No. The radio only searches the first 64. Add just your local
     sites by hand, as in [MMR-RMR.md](MMR-RMR.md).
5. Pick the talk groups you want. Encrypted ones are hidden, because the radio can't play them.
6. Say **Yes** to putting them in an RX group list. A list holds 32; more go on into new lists.

Then make a channel for the system and choose **Write to radio**. SETUP.md, step 3, has the details.

The files are saved in the `data` folder beside the console, which uses them to name talk groups and sites.

## Without the download

Premium members can also save a system's talk groups as a CSV file on the RadioReference website:
**Talk groups > Import RadioReference CSV...** takes it. Or read the system's page and type in what you need.

The data belongs to RadioReference and the people who contribute to it. Keep it for your own radio; don't republish it.
