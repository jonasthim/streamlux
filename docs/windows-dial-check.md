# Windows dial profile check

These checks use the Stream Deck Plus or Plus XL as the import target in Elgato Stream Deck for Windows. Both use built-in actions and a blank text document in Notepad.

## Standard profile

Generate the profile on Linux from the Streamlux source tree or point `--payload` at the Python payload from the build under review. For an extracted Debian package, the payload is under `usr/lib/streamlux`.

```sh
python3 scripts/windows_dial_check.py create plus plus.streamDeckProfile
```

Use `plus-xl` as the target for a Plus XL. Record the Streamlux version printed during generation and the Elgato Stream Deck version used on Windows.

1. Copy the profile to Windows, connect the matching deck, and select it in Elgato Stream Deck. Open the `.streamDeckProfile` file and complete installation on that deck. Select **Dial check** in the imported profile.
2. Focus a blank text document in Notepad. Press the first key and look for `[test key]`.
3. Turn the first dial one detent left, one detent right, and press it. The document should show `123` after the key marker.
4. Turn the last dial one detent left, one detent right, and press it. The document should gain `[dial left][dial right][dial press]` in that order. On a Plus this is dial four, and on a Plus XL it is dial six.
5. Press **Next page** on the deck. Press the last dial again and look for `[page two]`. Use **Previous page** to return and confirm that the original press action is available again.
6. Export the installed profile from Elgato Stream Deck into a new file, copy it back to Linux, and check that archive.

```sh
python3 scripts/windows_dial_check.py verify plus windows-reexport.streamDeckProfile
```

The archive check compares the saved device model, page order, and assigned key and dial actions. Record the result alongside the actions observed on the attached deck. [Elgato profile installation](https://help.elgato.com/hc/en-us/articles/33556495589905-Elgato-Stream-Deck-Download-and-use-Profiles) · [Elgato dial controls](https://help.elgato.com/hc/en-us/articles/10715833118989-Elgato-Stream-Deck-Dials-Introduction)

## Fitted profile

The fitting fixture starts with a pin, its override, and a dial beyond the selected layout. Streamlux fits those controls and makes room for Back while keeping the nested folder reachable.

```sh
python3 scripts/windows_dial_check.py --fitted create plus plus-fitted.streamDeckProfile
```

Use the same target and `--payload` as in the standard check. Import this file as a separate profile on Windows and select **Fitting check**.

1. Press the bottom-right key and check for `[global cue]` in Notepad. Press the top-left key to open **Utilities**.
2. Press the bottom-right key again and check for `[local cue]`. Use **Cue bank**, the third key from the right in the bottom row. Press **Nested cue** to get `[nested cue]`, then use the top-left **Back** key to return.
3. Use **More**, the second key from the right in the bottom row of **Utilities**. Turn dial one left and right by one detent each, then press it. Check for `[fitted left][fitted right][fitted press]`. Press the bottom-right key again to get `[global cue]`.
4. Use **Back** twice and confirm you return to **Fitting check**. Export the installed profile to a new file, then verify it on Linux.

```sh
python3 scripts/windows_dial_check.py --fitted verify plus windows-fitted-reexport.streamDeckProfile
```

Keep the observed markers, the Elgato version, and the verifier output together. The fitted verifier follows the saved folder shortcuts and checks the folder Back keys, the pin, its override, and all three fitted dial actions. Linux package acceptance generates and inspects these fixtures. The attached-deck run provides the Windows input evidence.
