# Sapin Studio

Free Android app to control your **Twinkly** lights over your local Wi-Fi, with 3D effects that follow the real shape of your tree.

> Unofficial project. Not affiliated with, endorsed by or sponsored by Twinkly / LEDWORKS.

## Features

- **80+ volumetric effects** (shapes, Christmas, magic, parties, crazy 3D, nightclub, music), using the 3D map of your lights from the Twinkly app
- **Stackable layers**, custom colors, adjustable sliders, direction, starting point and background
- **Random mode**: one-tap random effects or whole random shows, filtered by family
- **Playlists** with durations, transitions, shuffle and loop
- **Music mode**: the phone listens through its microphone, and effects follow the beat
- **Automatic DJ mode** that picks effects by itself from the volume and tempo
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

## Music mode tips

Music mode listens through the phone's microphone, so the app has to stay open with the screen on. A few ways to keep the phone awake while it plays:

- **Developer option "Stay awake"**: enable Developer options (Settings → About phone → tap "Build number" 7 times), then turn on **Stay awake**. The screen stays on whenever the phone is charging.
- **A keep-awake app** from the Play Store, if you prefer not to use developer options.
- Put the phone **near the speaker** and keep it plugged in.
- If the effects react too little or too much, adjust the **Sensitivity** slider in the Music tab.

## Permissions

- **Network / Wi-Fi**: to talk to your lights on your local network.
- **Microphone**: only for music mode, and only while you use it. Audio is analyzed on the phone and never recorded or sent anywhere.
- **Foreground service / notifications**: keeps the effects running with the screen off.

## Health warning

Some effects (strobe, fast flashes) can trigger discomfort or seizures in people with photosensitive epilepsy. Use with care.

## Known limitations

- Music mode needs the app open, the screen on and the microphone allowed (see the tips above).
- Works with Twinkly lights that support the local API; other brands are not supported.

## License

[CC BY-NC-ND 4.0](https://creativecommons.org/licenses/by-nc-nd/4.0/): you may share the unmodified app, with credit, for non-commercial use only. No modified versions. The software is provided "as is", without warranty of any kind.
