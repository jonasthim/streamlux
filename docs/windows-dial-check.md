# Windows dial profile check

These checks use the Stream Deck Plus or Plus XL as the import target in Elgato Stream Deck for Windows. Both use built-in actions and a blank text document in Notepad.

Download the Windows dial check ZIP from the Streamlux release under review and extract it on Windows. The included README records the Streamlux version and source commit. Record the Elgato Stream Deck version and which model you use.

## Standard profile

1. Connect the matching deck and select it in Elgato Stream Deck. Open `plus.streamDeckProfile` for a Plus or `plus-xl.streamDeckProfile` for a Plus XL and complete installation on that deck. Select **Dial check** in the imported profile.
2. Focus a blank text document in Notepad. Press the first key and look for `[test key]`.
3. Turn the first dial one detent left, one detent right, and press it. The document should show `123` after the key marker.
4. Turn the last dial one detent left, one detent right, and press it. The document should gain `[dial left][dial right][dial press]` in that order. On a Plus this is dial four, and on a Plus XL it is dial six.
5. Press **Next page** on the deck. Press the last dial again and look for `[page two]`. Use **Previous page** to return and confirm that the original press action is available again.
6. Export the installed profile from Elgato Stream Deck into a new file. Save it as `windows-reexport.streamDeckProfile`.

Elgato documents how to install profiles and use the dials. [Profile installation](https://help.elgato.com/hc/en-us/articles/33556495589905-Elgato-Stream-Deck-Download-and-use-Profiles) · [Dial controls](https://help.elgato.com/hc/en-us/articles/10715833118989-Elgato-Stream-Deck-Dials-Introduction)

## Fitted profile

Use `plus-fitted.streamDeckProfile` for a Plus or `plus-xl-fitted.streamDeckProfile` for a Plus XL. Import it as a separate profile on Windows and select **Fitting check**. This profile tests a relocated pin and override, a dial moved into a folder, and the Back keys.

1. Press the bottom-right key and check for `[global cue]` in Notepad. Press the top-left key to open **Utilities**.
2. Press the bottom-right key again and check for `[local cue]`. Use **Cue bank**, the third key from the right in the bottom row. Press **Nested cue** to get `[nested cue]`, then use the top-left **Back** key to return.
3. Use **More**, the second key from the right in the bottom row of **Utilities**. Turn dial one left and right by one detent each, then press it. Check for `[fitted left][fitted right][fitted press]`. Press the bottom-right key again to get `[global cue]`.
4. Use **Back** twice and confirm you return to **Fitting check**. Export the installed profile as `windows-fitted-reexport.streamDeckProfile`.

## Verify the Windows exports

Keep the observed markers, the Elgato version, and both exported profiles together. Copy the exports to Linux and run these commands from the Streamlux source tree at the release tag. Substitute `plus-xl` for `plus` when testing a Plus XL.

```sh
python3 scripts/windows_dial_check.py verify plus windows-reexport.streamDeckProfile
python3 scripts/windows_dial_check.py --fitted verify plus windows-fitted-reexport.streamDeckProfile
```

The standard verifier checks the saved device model, page order, and key and dial actions. The fitted verifier follows folder shortcuts and checks the Back keys, pin, override, and fitted dial. Record both results alongside the Windows observations.

## Generate profiles from source

For development builds, use `create` instead of `verify` and give each profile a new output path. To use the Python files from an extracted package, pass `--payload` before `create` or `verify`. For an extracted Debian package, that directory is `usr/lib/streamlux`.

```sh
python3 scripts/windows_dial_check.py create plus plus.streamDeckProfile
python3 scripts/windows_dial_check.py --fitted create plus plus-fitted.streamDeckProfile
```
