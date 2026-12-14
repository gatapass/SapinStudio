# Sapin Studio

Light shows for a Twinkly Christmas tree, running entirely on your Android phone. No account, no cloud, no ads.

**[⬇ Download the latest APK](https://github.com/gatapass/SapinStudio/releases/latest)**

## Before you start

Set up your Twinkly garlands and **map them in the official Twinkly app first** (the "Edit / map" step that records the position of each LED). Sapin Studio reads that map to draw effects in 3D. Without it, effects still work but they will not follow the shape of the tree.

## Features

- **90+ effects** in several families (shapes, Christmas, magic, nightclub, music…), each with its own colors, speed, **brightness**, orientation and background.
- **Solid color** effect: one color, bands or a gradient that stays perfectly still (or gently "breathes").
- **Sparkles** on top of any effect: several colors (mixed or one after another), styles (random, sweep, wave, pulses), direction and softness.
- Up to **3 layers** per effect, with blend modes.
- **Playlists** of up to 1000 effects with transitions, saved shows, shuffle, total duration.
- **Random shows** generator and a first-run show so the tree is never dark.
- **DJ mode**: reacts to the music through the phone microphone and picks effects by itself.
- **Schedule**: several non-overlapping time slots, each Day or Night, each launching a playlist, DJ mode, or leaving things as they are. Outside the slots the tree stays off.
- **Turn on automatically at startup**, resuming what was playing.
- **Remote control** from another device on the same Wi-Fi, protected by a 4-digit code.
- **Full backup and restore** in one file, plus export/import of favorites, lists and shows.
- **Several garlands** combined into one tree; a garland that drops off Wi-Fi is reconnected automatically.
- Built-in **GIF generator** for the Twinkly app.
- Custom colors with a rainbow slider, a white slider and a live preview bubble while you drag.
- Collapsible sections and preview, bigger menus, 6 languages (French, English, Spanish, German, Portuguese, Italian).
- Update check against this releases page.

## First use

1. Install the APK (allow "install unknown apps" for your browser or file manager).
2. Open the app, go to the **Garlands** tab and tap **Search my garlands** (phone and garlands on the same Wi-Fi).
3. Tap **Turn on** at the top, pick an effect in the **Effects** tab.
4. Optional: build a list in the **List** tab, set the **Schedule**, or start **DJ mode** in the **Music** tab.

## How it works

The app talks to the garlands directly on your local network: it reads the LED layout through the Twinkly local API and then streams frames in real time over UDP. Everything runs on the phone, so keep the app open (and the phone awake) while the tree is lit.

## Tips

- Lower an effect's **brightness** so sparkles stand out on top of it.
- The remote control only works on a Wi-Fi you trust; keep the app open on the phone.
- Use **Full backup** before changing phones or reinstalling.

## License

CC BY-NC-ND 4.0 — see `LICENCE`. Not affiliated with Twinkly or LEDWORKS.
