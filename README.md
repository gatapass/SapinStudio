# Sapin Studio

Free Android app to control your **Twinkly** lights over your local Wi-Fi, with 3D effects that follow the real shape of your tree.

> Unofficial project. Not affiliated with, endorsed by or sponsored by Twinkly / LEDWORKS.

## Features

- **80+ volumetric effects** (shapes, Christmas, magic, parties, crazy 3D, nightclub, music), using the 3D map of your lights from the Twinkly app
- **Stackable layers**, custom colors, adjustable sliders, direction, starting point and background
- **Random mode**: one-tap random effects or whole random shows, filtered by family
- **Playlists** with durations, transitions, shuffle and loop
- **Schedule and night mode**: set time slots with Day, Night (lower brightness) or Off, and the tree turns on and off by itself
- **Music mode**: the phone listens through its microphone, and effects follow the beat
- **Automatic DJ mode** that picks effects by itself from the volume and tempo, and turns the microphone on for you
- **Favorites** and saved effects
- **Several garlands combined** into a single tree
- Built-in help, available in **English, French, Spanish, German, Brazilian Portuguese and Italian**
- Works fully **offline on your local network**: no account, no cloud, no ads, no tracking

## Install

1. Download the latest `.apk` from the [Releases](../../releases) page.
2. Open it on your Android phone (Android 7.0 or later). If asked, allow installing apps from this source.
3. Play Protect may show a warning because the app is not distributed through the Play Store. This is expected.

To update, install the new APK over the old one. Your settings are kept.

## Connect your lights

Before using Sapin Studio, set up your lights once with the **official Twinkly app** (Wi-Fi connection and, for the 3D effects, the 3D layout of your tree). Sapin Studio reuses that layout.

1. Connect your phone to the **same Wi-Fi network as your lights**, and close the official Twinkly app.
2. Open Sapin Studio, go to the **Garlands** tab and tap **Search for my garlands**. Discovery takes up to 20 seconds.
3. Your lights appear in the list. If you have several garlands, they are combined into one tree.
4. Tap the big **Turn on the tree** button. Until it turns green, you only see the preview in the app.

**If nothing is found:**
- Check that the phone and the lights are on the same Wi-Fi (not a guest network, and not mobile data).
- Make sure the lights are powered on and the official Twinkly app is closed.
- Some routers block device discovery. In that case, find the lights' IP address in your router's device list and type it in the **or IP address** field, then tap **Add**.

## How it works (important)

Sapin Studio **streams the show live** to your lights over your local Wi-Fi, frame by frame. **Nothing is stored in the lights' memory.**

This means:
- The phone running Sapin Studio must **stay on, with the app running, and connected to the same Wi-Fi network as the lights** for as long as you want the show to play.
- If you close the app, turn off the phone, lose the Wi-Fi connection or the phone goes to sleep, the lights **freeze** on the last frame they received. After some time they may go back to their own mode saved in the Twinkly app, but this depends on the lights and is not guaranteed.
- A dedicated old phone left plugged in near the tree is the ideal setup.
- Because the effects are computed on the phone, a weak Wi-Fi signal can cause stutter. Keep the phone and the lights close to your router if possible.
- Your effects, lists and settings are saved on the phone, but the lights themselves only play what the phone sends them in real time.

## Schedule and night mode

In the **Garlands** tab, the **Schedule** card lets you program your tree.

- Add time slots "from this time to that time" in **Day** mode (normal brightness), **Night** mode (brightness set with the **Night brightness** slider) or **Off** (the tree stays dark).
- Example: 18:00–23:00 Day, 23:00–07:00 Night, 07:00–18:00 Off. Slots that cross midnight are supported.
- Once enabled, the slots turn the tree on and off by themselves. Outside any slot, day mode applies.
- The schedule follows your phone's clock. The phone must stay on and plugged in, with the app running.

## Music mode tips

Music mode listens through the phone's microphone, so the app has to stay open with the screen on. **DJ mode turns the microphone on by itself and turns it off when you stop it**, with the **Sensitivity** slider right under its button. A few ways to keep the phone awake while it plays:

- **Developer option "Stay awake"**: enable Developer options (Settings → About phone → tap "Build number" 7 times), then turn on **Stay awake**. The screen stays on whenever the phone is charging.
- **A keep-awake app** from the Play Store, if you prefer not to use developer options.
- Put the phone **near the speaker** and keep it plugged in.
- If the effects react too little or too much, adjust the **Sensitivity** slider.

## Permissions

- **Network / Wi-Fi**: to talk to your lights on your local network.
- **Microphone**: only for music mode and DJ mode, and only while you use them. Audio is analyzed on the phone and never recorded or sent anywhere.
- **Foreground service / notifications**: keeps the effects running with the screen off.

## Health warning

Some effects (strobe, fast flashes) can trigger discomfort or seizures in people with photosensitive epilepsy. Use with care.

## Known limitations

- The show is streamed live: the phone must stay on and connected to the same Wi-Fi as the lights (see "How it works").
- Music mode needs the app open, the screen on and the microphone allowed (see the tips above).
- Android only. There is no iPhone version.
- Works with Twinkly lights that support the local API; other brands are not supported.

## License

[CC BY-NC-ND 4.0](https://creativecommons.org/licenses/by-nc-nd/4.0/): you may share the unmodified app, with credit, for non-commercial use only. No modified versions. The software is provided "as is", without warranty of any kind.
