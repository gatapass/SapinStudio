# Sapin Studio

Light shows for a Twinkly Christmas tree, running entirely on your Android phone. No account, no cloud, no ads, no data collected.

**[⬇ Download the latest APK](https://github.com/gatapass/SapinStudio/releases/latest)**

**[📂 Source code](https://github.com/gatapass/SapinStudio/blob/main/app/src/main/python/sapin.py)** — the whole app is one readable Python file (`app/src/main/python/sapin.py`), plus a thin Android wrapper in `app/src/main/java`. See [Trust and source code](#trust-and-source-code).

## Before you start

Set up your Twinkly garlands and **map them in the official Twinkly app first** (the "Edit / map" step that records the position of each LED). Sapin Studio reads that map to draw effects in 3D. Without it, effects still work but they will not follow the shape of the tree.

## Features

- **Quick mood**: one tap (also offered each time the app opens, with a **Skip** button) lights the tree with Christmas, New Year, Calm, Lively, Party, Random or DJ mode, with varied color palettes and a **twinkle slider**. It builds a playlist of at least 5 hours that loops by itself.
- **58 effects** in several families (shapes, Christmas, magic, 3D oddities, nightclub, music, specials), each with its own colors, speed, **brightness** and background. About twenty effects (snow, fire, rain, stage curtain…) let you choose the **direction**. The **Specials** family (countdown, northern lights, birthday cake, equalizer, gifts) is never drawn at random.
- **Solid color** effect: one color, bands or a gradient that stays perfectly still (or gently "breathes").
- **Sparkles** on top of any effect: several colors (mixed or one after another), styles (random, sweep, wave, pulses), direction and softness.
- Up to **3 layers** per effect, with blend modes.
- **Playlists** of up to 1000 effects with transitions, saved shows, shuffle, total duration. Slow effects always play at least one full cycle in generated lists.
- **Random shows** generator (draws from more than 110 color harmonies, soft and bold, with more green and red for Christmas; uses sparkle styles, up to 5 colors per effect and varied band spacing). With automatic durations, the calm/lively slider sets effect length from about 1 minute down to 30 seconds. Music-family effects (they need the microphone) are left out of random draws unless you tick them.
- **DJ mode**: reacts to the music through the phone microphone and picks effects by itself.
- **Schedule**: several time slots (they may overlap, the brightest wins), each for chosen **days of the week**, each Day or Night, each launching a playlist, DJ mode, or leaving things as they are. Slots can be duplicated; outside the slots the tree stays off.
- **Turn on automatically at startup**, resuming what was playing, and an optional **countdown on December 31** that ends on fireworks at midnight.
- **Previous / next effect** buttons always visible above the tabs, a **sleep timer** and **notification buttons** (previous, next, random mood, open the app with its logo, twinkle − / +, on / off). The twinkle level starts at 50 % in the Random tab and in the quick moods. Outside a schedule slot, the On / Off button still lights the tree until the next slot change. The notification button switches the tree on or off for real (green when lit, red when off, like the sleep timer), without closing the app, so schedules keep working.
- **Use the app as a remote control** on a second Android phone, instead of the browser (the browser remote still works for iPhones and any other device). If the other phone cannot be found, the app says so and lets you leave this mode.
- **Remote control** from another device on the same Wi-Fi, protected by a 4-digit code.
- **Full backup and restore** in one file, plus export/import of favorites, lists and shows.
- **Several garlands** combined into one tree; a garland that drops off Wi-Fi is reconnected automatically.
- **App log** (Garlands tab): records unexpected app stops and lost garland connections, with Export and Clear.
- Built-in **GIF generator** for the Twinkly app, working offline.
- Custom colors with a rainbow slider, a white slider and a live preview bubble while you drag.
- **Frames per second** setting (10 to 60, 30 by default) if your tree stutters, with a Diagnostic card showing real speed and the rate your garlands announce, and a **Test smoothness** button that tells whether the phone or the network is to blame.
- **Steady animation**: computing and sending frames comes before the screen, saving and monitoring, which all work in the background.
- **Global and night brightness** sliders.
- Collapsible sections with clear banners, a Garlands tab organized in blocks, 6 languages (French, English, Spanish, German, Portuguese, Italian).
- Update check against this releases page: automatic at launch (at most once a day, can be switched off in the Garlands tab or on the welcome card) and manual with a button. A banner tells you when a newer version exists.

## First use

1. Install the APK (allow "install unknown apps" for your browser or file manager).
2. Open the app. A welcome card searches your garlands on the network (phone and garlands must be on the **same Wi-Fi**) and reminds you about flashing lights.
3. Pick a **Quick mood**, or choose an effect in the **Effects** tab.
4. Optional: build a list in the **List** tab, set the **Schedule**, or start **DJ mode** in the **Music** tab.

## Where it comes from

Sapin Studio started as a GIF generator: a small tool that makes animated GIFs to import into the Twinkly app. It is still built in. But a GIF is a flat picture wrapped around the tree. Sapin Studio goes further: it reads the 3D map of your tree and draws effects directly in 3D, so they follow its real shape.

## How it works

The app talks to the garlands directly on your local network: it reads the LED layout through the Twinkly local API and then streams frames in real time over UDP. Everything runs on the phone.

## Keep the app alive

Phones, Samsung in particular, like to stop background apps. To keep the tree lit:

- Lock the app in the recent apps list (tap the app icon, then **Keep open**, or the padlock).
- Add it to the apps that never go to sleep (Samsung: Settings → Battery → Background usage limits).
- Set the app's battery usage to **Unrestricted**.

This greatly reduces stops without always removing them. The app log tells you if it was stopped.

## Tips

- Lower an effect's **brightness** so sparkles stand out on top of it.
- The remote control only works on a Wi-Fi you trust; keep the app open on the phone.
- Use **Full backup** before changing phones or reinstalling.
- Music effects and DJ mode need the microphone and the phone screen kept on.

## Trust and source code

- The app has **no account, no analytics and no ads**. Its only network traffic is to your garlands on your local network and one optional request to this releases page to read the latest version number (at most once a day; nothing about you is sent; you can switch it off).
- The **full source code is in this repository**: the app logic in `app/src/main/python/sapin.py`, the Android wrapper in `app/src/main/java`, and the build recipe in `.github/workflows/apk.yml`. The APKs are built from it by GitHub Actions.
- The signing key that lets a new version install over the old one is **not in the repository**: it is stored as an encrypted GitHub secret.
- The source is published for transparency and review. The license does not allow modified versions to be redistributed.

## License

CC BY-NC-ND 4.0 — see `LICENCE`. Not affiliated with Twinkly or LEDWORKS.
