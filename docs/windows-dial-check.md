# Windows dial profile check

This check uses the Stream Deck Plus or Plus XL as the import target in Elgato Stream Deck for Windows. It verifies the first and last dial, two pages, and key navigation without installing any plugins.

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
