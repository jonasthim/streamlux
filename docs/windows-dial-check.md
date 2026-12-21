# Windows dial profile check

These checks use the Stream Deck Plus or Plus XL as the import target in Elgato Stream Deck for Windows. The standard and fitted profiles use built-in actions. The optional volume preset profile uses Elgato's Volume Controller plugin. Open a blank text document in Notepad for the text checks and the Windows volume flyout or Sound settings for the volume check.

Download the Windows dial check ZIP from the Streamlux release under review and extract it on Windows. The included README records the Streamlux version and source commit. Record the Elgato Stream Deck version and which model you use.

Use the newly imported profile if Elgato adds a copy suffix to its name. The verifier identifies the export by its device model, source marker, pages, and assignments.

The Rust migration candidate supplies the same six release-bound profiles and native verification commands. Its fitted check uses the established destination layout directly while the general profile fitter remains in migration. Historical results below record earlier releases.

## Standard profile

1. Connect the matching deck and select it in Elgato Stream Deck. Open `plus.streamDeckProfile` for a Plus or `plus-xl.streamDeckProfile` for a Plus XL and complete installation on that deck. Select **Dial check** in the imported profile.
2. Focus a blank text document in Notepad. Press the first key and look for `[test key]` followed by `[source …]`. The source commit should match the included README.
3. Turn the first dial one detent left, one detent right, and press it. The document should show `123` after the source marker.
4. Turn the last dial one detent left, one detent right, and press it. The document should gain `[dial left][dial right][dial press]` in that order. On a Plus this is dial four, and on a Plus XL it is dial six.
5. Press **Next page** on the deck. Press the last dial again and look for `[page two]`. Use **Previous page** to return and confirm that the original press action is available again.
6. With **Dial check** active, note the current volume and mute state. Set the default Windows output to an unmuted level around 50%. Turn dial two clockwise and then counterclockwise by one detent each. Check that the volume rises and returns to the starting level. The built-in Multimedia action uses the Windows volume increment. Press dial two to mute, then tap the strip above it to unmute. Record the observed levels and mute states, then restore the original settings.
7. Export the installed profile from Elgato Stream Deck into a new file. Save it as `windows-reexport.streamDeckProfile`.

Elgato documents how to install profiles and use the dials. [Profile installation](https://help.elgato.com/hc/en-us/articles/33556495589905-Elgato-Stream-Deck-Download-and-use-Profiles) · [Dial controls](https://help.elgato.com/hc/en-us/articles/10715833118989-Elgato-Stream-Deck-Dials-Introduction)

## Fitted profile

Use `plus-fitted.streamDeckProfile` for a Plus or `plus-xl-fitted.streamDeckProfile` for a Plus XL. Import it as a separate profile on Windows and select **Fitting check**. This profile tests a relocated pin and override, a dial moved into a folder, and the Back keys.

1. Press the bottom-right key and check for `[global cue]` followed by the same source marker in Notepad. Press the top-left key to open **Utilities**.
2. Press the bottom-right key again and check for `[local cue]`. Use **Cue bank**, the third key from the right in the bottom row. Press **Nested cue** to get `[nested cue]`, then briefly tap the top-left **Back** key to return to **Utilities**.
3. Use **More**, the second key from the right in the bottom row of **Utilities**. Turn dial one left and right by one detent each, then press it. Check for `[fitted left][fitted right][fitted press]`. Press the bottom-right key again to get `[global cue]` and the source marker.
4. Tap **Back** twice and confirm you return to **Fitting check**. Export the installed profile as `windows-fitted-reexport.streamDeckProfile`. Holding **Back** exits to the top level. [Elgato folder controls](https://help.elgato.com/hc/en-us/articles/360027957912-Elgato-Stream-Deck-Using-Folders)

## Verify the Windows exports

Keep the observed markers, the volume and mute observations, the Elgato version, and both exported profiles together. Copy the exports to Linux and run the installed Streamlux command from the release that supplied the profiles. Substitute `plus-xl` for `plus` when testing a Plus XL. If you use an AppImage or portable build, run its executable with the same arguments.

```sh
streamlux --verify-windows-dial-check plus windows-reexport.streamDeckProfile windows-fitted-reexport.streamDeckProfile
```

The standard verifier checks the saved device model, page order, both volume turns and mute, and the text actions. The fitted verifier follows folder shortcuts and checks the Back keys, pin, override, and fitted dial. The packaged verifier checks the source marker in each export against its own source commit. Use the README from the same ZIP as the profiles. Record both results alongside the Windows observations.

## Optional volume preset profile

Import `plus-volume-preset.streamDeckProfile` for a Plus or `plus-xl-volume-preset.streamDeckProfile` for a Plus XL. Select **Volume preset check** and install Elgato's Volume Controller plugin if prompted. [Elgato Volume Controller](https://marketplace.elgato.com/product/volume-controller-34d9aa59-a41a-4a4c-a853-202ca91409e1)

1. Focus a blank document in Notepad and press the first key. Check that `[volume check]` is followed by the source marker in the release README.
2. Record your default Windows output volume and mute state. Unmute it, press **Reset to 50%**, and check that Windows shows 50%.
3. Turn dial one clockwise by one detent. Windows should show 59%. Turn it counterclockwise by one detent to return to 50%, then press it to set 45%.
4. Turn dial one clockwise again to reach 54%. Tap the strip above it to return to 45%. Press **Reset to 50%** and confirm 50%. Restore your original volume and mute state after recording the results.
5. Export the installed profile as `windows-volume-preset-reexport.streamDeckProfile`. On Linux, run the matching release's verifier. Substitute `plus-xl` if you tested the Plus XL.

```sh
streamlux --verify-windows-volume-check plus windows-volume-preset-reexport.streamDeckProfile
```

The verifier checks the model, release marker, default output, signed step for each turn, and the 45% and 50% presets. Keep the Windows volume readings with the archive and verifier output.

## RC 217 import and export results

Elgato Stream Deck 8.0.0.24582 on a Windows 11 Pro guest imported the published RC 217 standard and fitted profiles with a physical Stream Deck + attached by USB. Both profiles retained model `20GBD9901`. The packaged RC 217 verifier accepted both files exported from **Preferences → Profiles**, including the source marker, both directions and the press assignment, the fitted folder links, and the pin and override. The hands-on input sequence and the Plus XL run remain open. [Published RC 217 test profiles](https://github.com/jonasthim/streamlux/releases/download/v1.0.0-rc.217/streamlux-windows-dial-check-1.0.0-rc.217.zip) · [Elgato profile export instructions](https://docs.elgato.com/stream-deck/profiles/packaging/)

The RC 217 Debian and Arch builds on X11 and the AppImage on KDE Wayland imported those exact Windows exports and ran them with simulated Stream Deck + USB reports. Both turn directions, dial presses, and a touch-strip tap produced the expected markers in a separate GTK text window. Page changes, nested folders, Back, and the pin and override worked, and Streamlux restored the clipboard after pasting.

## RC 239 Windows runtime results

Elgato Stream Deck 8.0.0.24582 in a Windows 11 guest ran the published RC 239 Plus profiles against a simulated USB Stream Deck +. The guest confirmed the SHA-256 of both imported files. The standard profile entered the source marker, the digits `123`, and the left, right, and press markers in a Windows text box. The first-page press action worked again after returning from the second page and also ran from a strip tap. [Published RC 239 profiles](https://github.com/jonasthim/streamlux/releases/download/v1.0.0-rc.239/streamlux-windows-dial-check-1.0.0-rc.239.zip)

The fitted profile produced the global cue, local override, nested cue, and all three relocated dial markers. Short Back taps returned through each parent. A held Back returned directly to the top-level page.

The same Windows build also ran the RC 239 Plus XL profiles using simulated USB. The standard profile exercised the first and sixth dials and tapped the strip above the sixth dial. The fitted profile exercised the bottom-right pin and override, nested Back steps, and the relocated dial. Elgato exported both profiles from **Preferences → Profiles**, and the packaged RC 239 verifier accepted both exports. The RC 239 Debian payload on X11 and AppImage payload on KDE Wayland imported those exact exports and ran the same key, dial, strip, and navigation checks, including clipboard restoration. [Elgato Plus XL input reports](https://docs.elgato.com/streamdeck/hid/stream-deck-plus-xl/)

## Local 1.0.0 Windows runtime results

Elgato Stream Deck 8.0.0.24582 in Windows 11 ran all four profiles bundled with the local 1.0.0 rehearsal from `624e805cca30eb74cd436eebeb7834973ac34c06`. The guest verified each file's SHA-256 before import. On both simulated Plus models, the standard profile recorded both turn directions, dial presses, the strip tap, and both page changes. The fitted profiles recorded the expected folder navigation, relocated dial, pin, and override.

A separate Plus XL profile exported by the 1.0.0 build used the built-in Multimedia volume action. Windows reported 50%, 52% after one clockwise detent, and 50% after one counterclockwise detent. A dial press muted the endpoint and a strip tap unmuted it. The built-in export uses the Windows volume increment. [Windows endpoint volume API](https://learn.microsoft.com/en-us/windows/win32/api/endpointvolume/nf-endpointvolume-iaudioendpointvolume-getmastervolumelevelscalar)

A custom seven-point Plus XL dial used Volume Controller 2.0.0.25. After Elgato downloaded its Node.js 20 runtime, one clockwise detent raised the Windows output from 50% to 57%, and one counterclockwise detent returned it to 50%. Pressing muted the output and tapping the strip unmuted it. Elgato's profile export preserved the setting. The packaged Streamlux 1.0.0 importer ran both seven-point turns and both mute inputs from that archive against a private WirePlumber output. [Elgato plugin runtime](https://docs.elgato.com/streamdeck/sdk/introduction/plugin-environment/)

### Action Trigger volume preset

Stream Deck 8.0.0.24582 imported and re-exported a profile from the local 1.0.0 candidate at `f4a25ddc2f2dc82e82f911ca816a283c888df046`. The Windows export retained the System target, a nine-point change per detent in each direction, and a separate 45% preset. Streamlux's Debian package on X11 and AppImage on Wayland ran that exact export with simulated Plus XL USB. The private output went from 50% to 59%, back to 50%, then to 45% on press. Another clockwise turn raised it to 54%, and a strip tap restored 45%. Editing the imported dial to eleven points changed both turns and kept the preset.

On the Windows guest, Volume Controller 2.0.0.25 ran the seven-point Output Device Control dial. The Action Trigger profile declared Volume Controller 2.0.3.187 and opened a missing-plugin prompt. After import, both turns, the press, and the strip tap left the Windows endpoint at 50%. A diagnostic copy declaring 2.0.0.25 imported directly. Its clockwise turn also left the endpoint at 50%. Running the Action Trigger preset with the current Marketplace plugin remains open. [Elgato Volume Controller](https://marketplace.elgato.com/product/volume-controller-34d9aa59-a41a-4a4c-a853-202ca91409e1)

## RC 246 volume dial results

Elgato Stream Deck 8.0.0.24582 in Windows 11 imported the exact RC 246 standard profiles with simulated Plus and Plus XL USB. Each guest confirmed its profile checksum. On both models, dial two raised the default output from 50% to 52% clockwise and restored 50% counterclockwise. Press muted the output and a strip tap unmuted it. The standard text and page tests passed on both models. [RC 246 test profiles](https://github.com/jonasthim/streamlux/releases/download/v1.0.0-rc.246/streamlux-windows-dial-check-1.0.0-rc.246.zip)

Elgato added copy suffixes to the imported names. The RC 246 verifier accepted both standard profiles exported from **Preferences → Profiles**, including the source marker, both turns, and mute. The RC 246 Arch payload on Wayland imported the Plus XL re-export and replayed the same volume dial with a private WirePlumber output. The Linux output went from 50% to 55% and back to 50%. Press and strip tap toggled mute.

## RC 248 volume preset results

The RC 248 exporter generated a new Plus XL profile with a nine-point volume step in each direction and a 45% preset on press. Elgato Stream Deck 8.0.0.24582 in Windows 11 imported the exact archive with Volume Controller 2.0.0.25 installed. With simulated USB input, the default output went from 50% to 59% clockwise, back to 50% counterclockwise, and to 45% on press. A second clockwise turn reached 54%. The touch strip called the same 45% preset, and a separate key restored 50%. [Elgato Volume Controller](https://marketplace.elgato.com/product/volume-controller-34d9aa59-a41a-4a4c-a853-202ca91409e1)

Hands-on checks of the current build with physical hardware remain open.

## Generate profiles from the Rust source

Build with the current source identity so the verification markers match the candidate. A release package generates all six profiles alongside its checksums.

```sh
STREAMLUX_SOURCE_COMMIT=$(git rev-parse HEAD) cargo build --release --locked -p streamlux
target/release/streamlux --create-windows-dial-check plus standard plus.streamDeckProfile
target/release/streamlux --create-windows-dial-check plus fitted plus-fitted.streamDeckProfile
target/release/streamlux --create-windows-dial-check plus volume plus-volume-preset.streamDeckProfile
```

Substitute `plus-xl` for the six-encoder deck. The native generator imports and verifies each archive after export.
