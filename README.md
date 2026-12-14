# Sapin Studio

**Volumetric light shows for Twinkly Christmas trees, on your Android phone.**

Sapin Studio finds your Twinkly garland(s) on your Wi-Fi, reuses the 3D mapping you already made in the Twinkly app, and plays effects that move *through the whole tree* (not just on a flat picture): spirals, waves, snow, fireworks, laser shows, hourglasses, Tetris, music-reactive effects and more. Everything runs on your phone, with no cloud and no account.

> Android only. Not affiliated with Twinkly / LEDWORKS.

## Features

- **Automatic discovery** of your garlands on the local network, and reuse of their 3D mapping. Several garlands can be combined into one tree, with a separate height range for each one.
- **About 90 effects** in 7 families: Shapes, Christmas, Magic, Holidays & seasons, Crazy 3D, Nightclub and Music. Each effect has its own sliders (count, size, thickness, speed...), up to 3 layers, direction, colors, background and sparkle.
- **Transitions** between effects: fades, wipes, spiral, waves, blinds, curtain, column cascade, color flash, glowing ring and more.
- **Random show**: build a list of effects by theme (calm, lively, Christmas, Halloween, nightclub...), with options for sparkle, mood and transition style. A first-launch show starts by itself.
- **My effects and lists**: save your favorites (☆ general, 🎵 music only) and your own lists, with durations and transitions.
- **DJ mode**: listens to the music through the phone microphone and chooses effects by itself from volume and tempo. It adds flashes and acceleration on the bass, and slowdowns, reverse motion and color changes on big drops. It has three simple gauges (speed, brightness, average effect duration from 5 to 90 s) plus sparkle and others. The microphone starts and stops with DJ mode.
- **Music-reactive effects**: Music-family effects follow the beat, and the "All effects" option makes any effect follow the music (brightness and/or speed). One sensitivity slider.
- **Schedule**: time slots in **Day** mode (normal brightness) or **Night** mode (reduced, adjustable). Outside all slots the tree is off. Slots can cross midnight.
- **Built-in help** (❓ button) and **6 languages**: French, English, Spanish, German, Brazilian Portuguese, Italian.
- A diagnostic card (frames per second, pauses, network errors) to track down Wi-Fi problems.

## Install

1. Open the **Releases** page and download the latest `SapinStudio-vX.XX.apk`.
2. Open the file on your phone. If Android asks, allow installation from this source.
3. To update, install the new APK over the old one. Your settings are kept.

## First use

1. Phone and garlands must be on the **same Wi-Fi**.
2. Open **Garlands** and tap **Search my lights**.
3. Tap the big red **Light up the tree** button.
4. Pick an effect in **Effects**, or let the random show run.

## How it works

Sapin Studio does **not** store the show inside the garland. It streams it live, frame by frame, to the garland over your local network (Twinkly's real-time mode). That has consequences:

- The phone must stay **on, with the app running and the screen on**, on the same Wi-Fi.
- If the stream stops or the Wi-Fi drops, the garland freezes on the last image. It may then go back to the mode stored in the Twinkly app, but this is not guaranteed.
- Keeping the screen on: Android's developer options have a "Stay awake" setting while charging. Keep the phone plugged in.
- The DJ mode and the music effects listen with the **phone microphone**: put the phone near the speaker. The first time, Android asks for the microphone permission.

## Tips

- Jerky or "light unreachable" messages: move closer to the router, close the Twinkly app, and check the Diagnostic card.
- Effects that do not follow the tree shape: redo the mapping in the Twinkly app.
- Very fast effects (strobe, flashes, DJ mode) can bother people who are photosensitive or epileptic.

## Updating the app (for contributors)

The app is a Python engine (Chaquopy) inside an Android WebView. The source is not published here. Releases contain the ready-to-install APK.

## License

[Creative Commons Attribution-NonCommercial-NoDerivatives 4.0 International (CC BY-NC-ND 4.0)](LICENCE). You may share the app unchanged, with credit, for non-commercial purposes. Modified versions may not be distributed.
